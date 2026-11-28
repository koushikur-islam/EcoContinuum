from __future__ import annotations

import pytest

from ecocontinuum.energy import CONTAINED_DOMAINS, EnergyWindow, counter_delta


def test_a_counter_wrap_reads_as_a_small_positive_delta():
    """RAPL counters wrap; a naive subtraction would report a huge negative."""
    assert counter_delta(before=95.0, after=5.0, maximum=100.0) == pytest.approx(10.0)


def test_a_normal_reading_is_a_plain_difference():
    assert counter_delta(before=10.0, after=25.0, maximum=100.0) == 15.0


def test_a_wrap_without_a_known_range_is_an_error_not_a_guess():
    with pytest.raises(ValueError):
        counter_delta(before=95.0, after=5.0, maximum=0.0)


def test_contained_domains_are_excluded_from_the_total():
    """core sits inside package; counting both double-counts the same silicon."""
    window = EnergyWindow(
        started_utc="a", ended_utc="b", elapsed_seconds=10.0,
        rapl_joules={"package-0": 100.0, "core": 70.0, "dram": 20.0},
        gpu_joules={"gpu-0": 50.0},
    )
    assert window.rapl_total_joules == 120.0
    assert window.total_joules == 170.0
    assert window.average_watts == pytest.approx(17.0)


def test_uncore_is_treated_as_contained_too():
    assert "uncore" in CONTAINED_DOMAINS
    window = EnergyWindow("a", "b", 1.0, {"package-0": 10.0, "uncore": 4.0}, {})
    assert window.rapl_total_joules == 10.0
