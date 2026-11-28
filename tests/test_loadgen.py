from __future__ import annotations

import pytest

from ecocontinuum.loadgen import (
    LoadGenerator, Metrics, RampStage, linear_ramp, poisson_departures,
)


def test_a_linear_ramp_spans_the_requested_range():
    stages = linear_ramp(1.0, 5.0, 5, 10.0)
    assert [s.rate_per_second for s in stages] == [1.0, 2.0, 3.0, 4.0, 5.0]
    assert all(s.duration_seconds == 10.0 for s in stages)


def test_departures_are_reproducible_across_arms():
    """Both techniques must see the same arrivals, or the comparison is noise."""
    stages = (RampStage(4.0, 5.0),)
    first = list(poisson_departures(stages, seed=7))
    second = list(poisson_departures(stages, seed=7))
    assert first == second
    assert list(poisson_departures(stages, seed=8)) != first


def test_departure_count_tracks_the_offered_rate():
    slow = list(poisson_departures((RampStage(1.0, 60.0),), seed=1))
    fast = list(poisson_departures((RampStage(8.0, 60.0),), seed=1))
    assert len(fast) > 5 * len(slow)


def test_departures_stay_inside_their_stage():
    stages = (RampStage(2.0, 10.0), RampStage(4.0, 10.0))
    offsets = [o for o, _ in poisson_departures(stages, seed=3)]
    assert max(offsets) < 20.0
    assert offsets == sorted(offsets)


def test_a_failed_request_is_counted_but_not_timed():
    """A timeout has no response time; folding it in would hide dropped work."""
    metrics = Metrics(service="svc")
    metrics.record(0.4, ok=True)
    metrics.record(30.0, ok=False)
    _, total_seconds, count = metrics.histogram.snapshot()
    assert count == 1
    assert total_seconds == pytest.approx(0.4)
    assert metrics.requests_total == 1
    assert metrics.failures_total == 1
    assert metrics.offered_total == 2


def test_the_exported_histogram_is_cumulative():
    metrics = Metrics(service="svc")
    for value in (0.05, 0.3, 0.8, 4.0):
        metrics.record(value, ok=True)
    text = metrics.render()
    assert 'le="1.0"} 3' in text
    assert 'le="+Inf"} 4' in text
    assert "ecocontinuum_requests_total" in text
    assert "ecocontinuum_request_failures_total" in text


def test_the_generator_sends_the_whole_schedule():
    sent = []

    def send():
        sent.append(1)
        return 0.01, True

    metrics = Metrics(service="svc")
    generator = LoadGenerator(
        send=send, stages=(RampStage(50.0, 0.4),), metrics=metrics,
        seed=5, clock=_instant_clock(),
    )
    summary = generator.run()
    assert summary["offered"] > 0
    assert summary["completed"] == summary["offered"] - summary["failed"]


def _instant_clock():
    """A clock that races ahead so the schedule plays out without real waiting."""
    state = {"t": 0.0}

    def clock():
        state["t"] += 0.05
        return state["t"]

    return clock
