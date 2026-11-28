from __future__ import annotations

import pytest

from ecocontinuum.detector import DetectorConfig, Signal, ViolationDetector


def _detector(**over):
    base = dict(threshold_seconds=1.0, tick_seconds=5.0, window_seconds=30,
                minimum_completions=20, consecutive_windows=2,
                recovery_hold_seconds=30.0)
    base.update(over)
    return ViolationDetector(DetectorConfig(**base))


def test_one_bad_window_is_not_a_violation():
    d = _detector()
    assert d.observe(4.0, 100, 0.0).signal is Signal.SUSPECTED


def test_two_consecutive_bad_windows_are():
    d = _detector()
    d.observe(4.0, 100, 0.0)
    assert d.observe(4.0, 100, 5.0).signal is Signal.VIOLATION


def test_a_good_window_between_two_bad_ones_resets_the_counter():
    """A spike must not accumulate into a violation across a healthy period."""
    d = _detector()
    d.observe(4.0, 100, 0.0)
    assert d.observe(0.5, 100, 5.0).signal is Signal.HEALTHY
    assert d.observe(4.0, 100, 10.0).signal is Signal.SUSPECTED


def test_an_unobservable_tick_does_not_count_as_healthy():
    """A scrape gap is not evidence that the service is fine."""
    d = _detector()
    d.observe(4.0, 100, 0.0)
    assert d.observe(None, None, 5.0).signal is Signal.NO_OBSERVATION
    # The counter survived the gap, so the next bad window still fires.
    assert d.observe(4.0, 100, 10.0).signal is Signal.VIOLATION


def test_a_quiet_window_is_widened_before_it_is_trusted():
    d = _detector()
    assert d.widen_window(3, 30) == 60
    assert d.widen_window(3, 60) == 120
    assert d.widen_window(3, 120) == 120      # capped
    assert d.widen_window(100, 30) == 30      # busy enough, left alone


def test_too_few_completions_at_the_maximum_window_yields_no_observation():
    d = _detector()
    assert d.observe(4.0, 3, 0.0, window_seconds=120).signal is Signal.NO_OBSERVATION


def test_violations_during_an_active_recovery_are_coalesced():
    d = _detector()
    d.observe(4.0, 100, 0.0)
    d.observe(4.0, 100, 5.0)
    assert d.recovery_active
    assert d.observe(4.0, 100, 10.0).signal is Signal.COALESCED


def test_recovery_needs_the_hold_period_not_one_good_window():
    d = _detector()
    d.observe(4.0, 100, 0.0)
    d.observe(4.0, 100, 5.0)
    assert d.observe(0.5, 100, 10.0).signal is Signal.COALESCED
    assert d.observe(0.5, 100, 20.0).signal is Signal.COALESCED
    assert d.observe(0.5, 100, 41.0).signal is Signal.RECOVERED
    assert not d.recovery_active


def test_a_dip_during_the_hold_period_restarts_it():
    d = _detector()
    d.observe(4.0, 100, 0.0)
    d.observe(4.0, 100, 5.0)
    d.observe(0.5, 100, 10.0)
    d.observe(4.0, 100, 20.0)          # back above: hold restarts
    assert d.observe(0.5, 100, 45.0).signal is Signal.COALESCED


def test_abandoning_a_failed_recovery_frees_the_detector():
    d = _detector()
    d.observe(4.0, 100, 0.0)
    d.observe(4.0, 100, 5.0)
    d.abandon_recovery()
    d.observe(4.0, 100, 10.0)
    assert d.observe(4.0, 100, 15.0).signal is Signal.VIOLATION


def test_a_failed_attempt_is_not_retried_until_its_backoff_expires():
    """One violation episode must not become a stream of attempts.

    A live run produced 13 recoveries and 10 LLM calls in 264 seconds for a
    single episode, because abandon_recovery cleared the coalescing state and
    the next two windows above the intent started another attempt.
    """
    from ecocontinuum.detector import DetectorConfig, Signal, ViolationDetector

    detector = ViolationDetector(DetectorConfig(
        threshold_seconds=2.0, tick_seconds=5.0, window_seconds=30,
        minimum_completions=1, consecutive_windows=2,
        retry_backoff_seconds=60.0,
    ))

    assert detector.observe(3.0, 100, 0.0).signal is Signal.SUSPECTED
    assert detector.observe(3.0, 100, 5.0).signal is Signal.VIOLATION
    detector.abandon_recovery(20.0)          # attempt ended, unresolved

    # Still violating, but inside the backoff: no new attempt.
    for now in (25.0, 35.0, 55.0, 79.0):
        assert detector.observe(3.0, 100, now).signal is Signal.BACKOFF

    # Once it expires, two fresh windows are required again.
    assert detector.observe(3.0, 100, 85.0).signal is Signal.SUSPECTED
    assert detector.observe(3.0, 100, 90.0).signal is Signal.VIOLATION


def test_the_service_recovering_on_its_own_clears_the_backoff():
    from ecocontinuum.detector import DetectorConfig, Signal, ViolationDetector

    detector = ViolationDetector(DetectorConfig(
        threshold_seconds=2.0, minimum_completions=1, consecutive_windows=2,
        retry_backoff_seconds=60.0,
    ))
    detector.observe(3.0, 100, 0.0)
    detector.observe(3.0, 100, 5.0)
    detector.abandon_recovery(10.0)
    assert detector.observe(3.0, 100, 15.0).signal is Signal.BACKOFF
    # Back inside the intent while the backoff is still nominally running.
    assert detector.observe(1.0, 100, 20.0).signal is Signal.HEALTHY
    # A later violation is treated on its own evidence, not held off.
    assert detector.observe(3.0, 100, 25.0).signal is Signal.SUSPECTED
    assert detector.observe(3.0, 100, 30.0).signal is Signal.VIOLATION


def test_a_backoff_observation_does_not_ask_for_a_recovery():
    from ecocontinuum.detector import DetectorConfig, Signal, ViolationDetector

    detector = ViolationDetector(DetectorConfig(
        threshold_seconds=2.0, minimum_completions=1, consecutive_windows=2,
        retry_backoff_seconds=30.0,
    ))
    detector.observe(3.0, 100, 0.0)
    detector.observe(3.0, 100, 5.0)
    detector.abandon_recovery(5.0)
    observation = detector.observe(3.0, 100, 10.0)
    assert observation.signal is Signal.BACKOFF
    assert not observation.should_recover
