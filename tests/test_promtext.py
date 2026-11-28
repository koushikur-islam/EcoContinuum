from __future__ import annotations

import pytest

from ecocontinuum.promtext import Snapshot, parse_text, quantile

BODY = """
# HELP ecocontinuum_request_duration_seconds Client-observed response time.
# TYPE ecocontinuum_request_duration_seconds histogram
ecocontinuum_request_duration_seconds_bucket{service="svc",le="0.5"} 10
ecocontinuum_request_duration_seconds_bucket{service="svc",le="1.0"} 18
ecocontinuum_request_duration_seconds_bucket{service="svc",le="+Inf"} 20
ecocontinuum_request_duration_seconds_count{service="svc"} 20
ecocontinuum_requests_total{service="svc"} 20
"""


def test_parses_labels_and_values():
    samples = parse_text(BODY)
    assert samples[("ecocontinuum_requests_total", (("service", "svc"),))] == 20.0
    assert samples[("ecocontinuum_request_duration_seconds_bucket",
                    (("le", "0.5"), ("service", "svc")))] == 10.0


def test_comments_and_blank_lines_are_ignored():
    assert parse_text("# just a comment\n\n") == {}


def _snap(t, buckets, count):
    return Snapshot(monotonic=t, buckets=tuple(buckets), count=count,
                    total=count, failures=0.0)


def test_quantile_uses_only_the_window():
    """Cumulative counters must be differenced, or old requests dominate."""
    before = _snap(0.0, [(0.5, 100), (1.0, 100), (float("inf"), 100)], 100)
    after = _snap(30.0, [(0.5, 100), (1.0, 100), (float("inf"), 110)], 110)
    # Everything in the window landed above 1.0 s, despite 100 fast requests
    # earlier in the counter.
    assert quantile(before, after, 0.95) == 1.0


def test_quantile_interpolates_inside_the_bucket():
    before = _snap(0.0, [(0.5, 0), (1.0, 0), (float("inf"), 0)], 0)
    after = _snap(30.0, [(0.5, 0), (1.0, 100), (float("inf"), 100)], 100)
    value = quantile(before, after, 0.95)
    assert 0.5 < value <= 1.0


def test_an_empty_window_is_unobserved_not_zero():
    """Zero latency would read as a healthy service."""
    before = _snap(0.0, [(0.5, 10), (float("inf"), 10)], 10)
    after = _snap(30.0, [(0.5, 10), (float("inf"), 10)], 10)
    assert quantile(before, after, 0.95) is None


def test_a_violation_is_detected_from_the_histogram():
    before = _snap(0.0, [(0.5, 50), (1.0, 50), (5.0, 50), (float("inf"), 50)], 50)
    after = _snap(30.0, [(0.5, 50), (1.0, 51), (5.0, 70), (float("inf"), 70)], 70)
    value = quantile(before, after, 0.95)
    assert value > 1.0, "P95 must exceed a 1 s intent when 19 of 20 are slow"
