from __future__ import annotations

import pytest

from ecocontinuum.profiles import ConfigProfile, ProfileSample, ProfileStore


def _profile(samples):
    return ConfigProfile("w", "c", 1000.0, 1024.0, tuple(samples))


def test_capacity_is_the_highest_rate_meeting_the_intent():
    p = _profile([
        ProfileSample(1.0, 0.5, 10.0),
        ProfileSample(2.0, 0.9, 11.0),
        ProfileSample(4.0, 3.0, 12.0),
    ])
    assert p.serving_capacity(1.0) == 2.0
    assert p.serving_capacity(3.0) == 4.0
    assert p.serving_capacity(0.6) == 1.0


def test_capacity_is_zero_when_no_sample_meets_the_intent():
    """Not extrapolated downward: an unprofiled region yields no capacity."""
    p = _profile([ProfileSample(1.0, 0.5, 10.0)])
    assert p.serving_capacity(0.2) == 0.0


def test_a_sample_that_dropped_requests_does_not_count_as_capacity():
    p = _profile([
        ProfileSample(1.0, 0.5, 10.0),
        ProfileSample(4.0, 0.8, 9.0, completion_ratio=0.84),
    ])
    assert p.serving_capacity(1.0) == 1.0


def test_energy_coefficient_is_taken_at_the_operating_point():
    p = _profile([ProfileSample(1.0, 0.5, 10.0), ProfileSample(2.0, 0.9, 20.0)])
    assert p.linearization_rate(1.0) == 2.0
    assert p.energy_joules_per_request(1.0) == 20.0
    assert p.energy_joules_per_request(0.6) == 10.0


def test_loader_rejects_a_profile_referencing_an_unknown_worker():
    payload = {
        "service_id": "svc",
        "workers": [{"name": "a", "site": "s", "zone": "z",
                     "pod_startup_joules": 0.0, "idle_watts": 1.0}],
        "configs": [{"worker": "ghost", "cpu_config": "c",
                     "cpu_request_millicores": 1.0, "memory_request_mib": 1.0,
                     "samples": [{"request_rate": 1.0, "p95_seconds": 1.0,
                                  "energy_joules_per_request": 1.0}]}],
    }
    with pytest.raises(ValueError, match="unknown workers"):
        ProfileStore.from_dict(payload)


def test_loader_names_the_bad_field():
    with pytest.raises(ValueError, match="service_id"):
        ProfileStore.from_dict({"workers": [], "configs": []})


def test_seed_profile_file_loads(tmp_path):
    import pathlib
    seed = pathlib.Path(__file__).resolve().parent.parent / "config/profiles/video-pipeline.seed.json"
    if not seed.exists():
        pytest.skip("seed profile not generated")
    store = ProfileStore.load(seed)
    assert store.service_id == "video-pipeline"
    assert len(store.worker_names()) == 4
    # Measured: a TACC worker meets a 1 s intent at 1 req/s, UC does too, and
    # UC spends more energy per request at that point.
    assert store.config("eco-worker-tacc", "as-measured").serving_capacity(1.0) >= 1.0
    assert (
        store.config("eco-worker-uc", "as-measured").energy_joules_per_request(1.0)
        > store.config("eco-worker-tacc", "as-measured").energy_joules_per_request(1.0)
    )
