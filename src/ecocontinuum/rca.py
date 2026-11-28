"""Deterministic root-cause analysis profiles for EcoContinuum.

Three profiles are evaluated in a fixed order and the first match is taken.
A violation that matches no profile is uncovered and is escalated to the LLM.

This module also defines the telemetry contract: the fields an experiment must
capture for a violation to be classifiable at all. A field that is None means
"not observed", which is distinct from a field that is observed and does not
satisfy a rule. Unobserved evidence can never produce a match, so missing
telemetry shows up as uncovered rather than as a silent misclassification.
"""
from __future__ import annotations

import dataclasses
import enum
from typing import Sequence


class CAType(str, enum.Enum):
    SCALE_OUT = "scale_out"
    CPU_RESIZE = "cpu_resize"
    REPLACEMENT = "replacement"


class Profile(str, enum.Enum):
    WORKER_CAPACITY_LOSS = "worker_capacity_loss"
    REPLICA_SHORTFALL = "replica_shortfall"
    CPU_SATURATION = "cpu_saturation"


#: CA types each profile permits, per the design section.
PERMITTED: dict[Profile, tuple[CAType, ...]] = {
    Profile.WORKER_CAPACITY_LOSS: (CAType.REPLACEMENT,),
    Profile.REPLICA_SHORTFALL: (CAType.SCALE_OUT, CAType.REPLACEMENT),
    Profile.CPU_SATURATION: (CAType.CPU_RESIZE, CAType.SCALE_OUT, CAType.REPLACEMENT),
}

#: Evaluation order. First match wins.
ORDER: tuple[Profile, ...] = (
    Profile.WORKER_CAPACITY_LOSS,
    Profile.REPLICA_SHORTFALL,
    Profile.CPU_SATURATION,
)

#: A replica is treated as CPU saturated at or above this fraction of its
#: CPU allocation. Fixed before evaluation; varied in sensitivity analysis.
CPU_SATURATION_RATIO = 0.90


@dataclasses.dataclass(frozen=True)
class Replica:
    """One running replica of the managed service."""

    worker: str
    cpu_config: str
    #: Mean CPU use over the detection window divided by the replica's CPU
    #: allocation. None when not observed.
    cpu_utilization_ratio: float | None = None
    ready: bool = True
    #: True while the replica is still coming up and has never been ready.
    #: A starting replica is not a fault: it is usually the visible part of
    #: the controller's own last corrective action. Treating it as capacity
    #: loss makes the controller diagnose itself, and since that profile
    #: permits only re-placement, the follow-up is an infeasible solve rather
    #: than a correction.
    starting: bool = False


@dataclasses.dataclass(frozen=True)
class Worker:
    """A worker that currently hosts, or could host, the service."""

    name: str
    available: bool = True
    #: CPU and memory the worker can still give the service, in millicores and
    #: MiB. None when not observed.
    free_cpu_millicores: float | None = None
    free_memory_mib: float | None = None


@dataclasses.dataclass(frozen=True)
class ViolationState:
    """Everything the matcher is allowed to see about one violation."""

    service_id: str
    #: P95 response-time intent and the observed P95, both in seconds.
    threshold_seconds: float
    observed_p95_seconds: float
    #: Offered request rate during the detection window, requests/s.
    request_rate: float | None
    replicas: Sequence[Replica]
    workers: Sequence[Worker]
    #: Profiled serving capacity in requests/s for one replica of a given
    #: (worker, cpu_config). Measured in calibration.
    serving_capacity: dict[tuple[str, str], float] = dataclasses.field(default_factory=dict)
    #: CPU and memory each replica requests, by cpu_config.
    cpu_request_millicores: dict[str, float] = dataclasses.field(default_factory=dict)
    memory_request_mib: dict[str, float] = dataclasses.field(default_factory=dict)

    def is_violating(self) -> bool:
        return self.observed_p95_seconds > self.threshold_seconds

    def total_serving_capacity(self) -> float | None:
        """Summed profiled capacity of the current replicas, or None if any is
        unprofiled."""
        total = 0.0
        for replica in self.replicas:
            capacity = self.serving_capacity.get((replica.worker, replica.cpu_config))
            if capacity is None:
                return None
            total += capacity
        return total


@dataclasses.dataclass(frozen=True)
class Match:
    profile: Profile | None
    permitted_ca_types: tuple[CAType, ...]
    evidence: str
    #: Why each earlier profile in the order did not match. Recorded so that a
    #: classification can be audited after the fact.
    rejected: tuple[tuple[Profile, str], ...] = ()

    @property
    def covered(self) -> bool:
        return self.profile is not None


def _worker_capacity_loss(state: ViolationState) -> tuple[bool, str]:
    by_name = {worker.name: worker for worker in state.workers}
    hosting = {replica.worker for replica in state.replicas}
    for name in sorted(hosting):
        worker = by_name.get(name)
        if worker is None:
            return True, f"hosting worker {name} is absent from the worker set"
        if not worker.available:
            return True, f"hosting worker {name} is unavailable"
    # A worker still present but no longer able to supply what its replicas request.
    for replica in state.replicas:
        worker = by_name.get(replica.worker)
        if worker is None:
            continue
        needed_cpu = state.cpu_request_millicores.get(replica.cpu_config)
        if (
            needed_cpu is not None
            and worker.free_cpu_millicores is not None
            and worker.free_cpu_millicores < 0
        ):
            return True, (
                f"worker {worker.name} is oversubscribed, free CPU "
                f"{worker.free_cpu_millicores:.0f}m"
            )
        if not replica.ready and not replica.starting and worker.available:
            return True, (
                f"replica on {worker.name} stopped being ready while the "
                "worker is available"
            )
    starting = sum(1 for r in state.replicas if r.starting)
    if starting:
        return False, (
            f"all hosting workers available; {starting} replica(s) still "
            "starting, which is not a capacity loss"
        )
    return False, "all hosting workers available and able to supply their replicas"


def _replica_shortfall(state: ViolationState) -> tuple[bool, str]:
    if state.request_rate is None:
        return False, "request rate not observed"
    capacity = state.total_serving_capacity()
    if capacity is None:
        return False, "serving capacity unprofiled for at least one replica"
    if state.request_rate > capacity:
        return True, (
            f"request rate {state.request_rate:.2f}/s exceeds profiled capacity "
            f"{capacity:.2f}/s over {len(state.replicas)} replicas"
        )
    return False, (
        f"request rate {state.request_rate:.2f}/s is within profiled capacity {capacity:.2f}/s"
    )


def _cpu_saturation(state: ViolationState) -> tuple[bool, str]:
    observed = [
        replica.cpu_utilization_ratio
        for replica in state.replicas
        if replica.cpu_utilization_ratio is not None
    ]
    if not observed:
        return False, "replica CPU utilization not observed"
    saturated = [ratio for ratio in observed if ratio >= CPU_SATURATION_RATIO]
    if saturated:
        return True, (
            f"{len(saturated)} of {len(observed)} replicas at or above "
            f"{CPU_SATURATION_RATIO:.0%} of their CPU allocation "
            f"(max {max(observed):.2f})"
        )
    return False, f"no replica reached {CPU_SATURATION_RATIO:.0%} of its CPU allocation (max {max(observed):.2f})"


_RULES = {
    Profile.WORKER_CAPACITY_LOSS: _worker_capacity_loss,
    Profile.REPLICA_SHORTFALL: _replica_shortfall,
    Profile.CPU_SATURATION: _cpu_saturation,
}


def match_profile(state: ViolationState) -> Match:
    """Evaluate the profiles in order and return the first match."""
    rejected: list[tuple[Profile, str]] = []
    for profile in ORDER:
        matched, evidence = _RULES[profile](state)
        if matched:
            return Match(
                profile=profile,
                permitted_ca_types=PERMITTED[profile],
                evidence=evidence,
                rejected=tuple(rejected),
            )
        rejected.append((profile, evidence))
    return Match(
        profile=None,
        permitted_ca_types=(),
        evidence="no profile matched the observed evidence",
        rejected=tuple(rejected),
    )
