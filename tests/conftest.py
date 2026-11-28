"""Shared fixtures.

The synthetic two-site store mirrors the shape of the measured result in
Finding 3: `clean` sits on a cleaner grid but spends more energy per request,
`dirty` is the reverse. Tests that rank placements use it so the ranking is
checked against the situation the paper says is the hard one.
"""
from __future__ import annotations

import pytest

from ecocontinuum.carbon import CarbonModel
from ecocontinuum.profiles import ConfigProfile, ProfileSample, ProfileStore, WorkerProfile
from ecocontinuum.solver import OperatorLimits, WorkerCapacity

SMALL = "cpu-1000m"
LARGE = "cpu-2000m"


def _samples(p95_at_rate: dict[float, float], energy: float) -> tuple[ProfileSample, ...]:
    return tuple(
        ProfileSample(request_rate=rate, p95_seconds=p95, energy_joules_per_request=energy)
        for rate, p95 in sorted(p95_at_rate.items())
    )


@pytest.fixture
def store() -> ProfileStore:
    workers = [
        WorkerProfile("dirty", site="tacc", zone="Z-DIRTY",
                      pod_startup_joules=400.0, idle_watts=150.0),
        WorkerProfile("clean", site="uc", zone="Z-CLEAN",
                      pod_startup_joules=400.0, idle_watts=150.0),
    ]
    configs = []
    for worker, energy_small, energy_large in (("dirty", 12.0, 10.0), ("clean", 32.0, 28.0)):
        configs.append(ConfigProfile(worker, SMALL, 1000.0, 1024.0,
                                     _samples({1.0: 0.7, 2.0: 0.9}, energy_small)))
        configs.append(ConfigProfile(worker, LARGE, 2000.0, 2048.0,
                                     _samples({1.0: 0.5, 4.0: 0.8}, energy_large)))
    return ProfileStore("svc", workers, configs, provenance="synthetic test fixture")


@pytest.fixture
def carbon() -> CarbonModel:
    # 17% cleaner, matching the measured gap between the two real sites.
    return CarbonModel("Z-DIRTY", initial={"Z-DIRTY": 378.94, "Z-CLEAN": 314.73})


@pytest.fixture
def capacity() -> dict[str, WorkerCapacity]:
    return {
        "dirty": WorkerCapacity(free_cpu_millicores=8000.0, free_memory_mib=8192.0),
        "clean": WorkerCapacity(free_cpu_millicores=8000.0, free_memory_mib=8192.0),
    }


@pytest.fixture
def limits() -> OperatorLimits:
    return OperatorLimits(
        max_replicas_total=8,
        max_replicas_per_worker=4,
        allowed_cpu_configs=(SMALL, LARGE),
    )
