"""Tests for the deterministic RCA profile matcher."""
from __future__ import annotations

import pytest

from ecocontinuum.rca import (
    CAType,
    Profile,
    Replica,
    ViolationState,
    Worker,
    match_profile,
)


def base_state(**overrides) -> ViolationState:
    defaults = dict(
        service_id="svc-1",
        threshold_seconds=1.0,
        observed_p95_seconds=2.0,
        request_rate=1.0,
        replicas=[Replica(worker="w1", cpu_config="c1", cpu_utilization_ratio=0.3)],
        workers=[Worker(name="w1", available=True, free_cpu_millicores=4000)],
        serving_capacity={("w1", "c1"): 4.0},
        cpu_request_millicores={"c1": 1000},
        memory_request_mib={"c1": 512},
    )
    defaults.update(overrides)
    return ViolationState(**defaults)


def test_healthy_state_matches_nothing() -> None:
    match = match_profile(base_state())
    assert not match.covered
    assert len(match.rejected) == 3


def test_unavailable_worker_matches_capacity_loss_first() -> None:
    state = base_state(
        workers=[Worker(name="w1", available=False)],
        request_rate=99.0,  # would also look like shortfall
        replicas=[Replica(worker="w1", cpu_config="c1", cpu_utilization_ratio=0.99)],
    )
    match = match_profile(state)
    assert match.profile is Profile.WORKER_CAPACITY_LOSS
    assert match.permitted_ca_types == (CAType.REPLACEMENT,)


def test_rate_above_capacity_matches_shortfall() -> None:
    match = match_profile(base_state(request_rate=9.0))
    assert match.profile is Profile.REPLICA_SHORTFALL
    assert CAType.SCALE_OUT in match.permitted_ca_types
    assert CAType.CPU_RESIZE not in match.permitted_ca_types


def test_shortfall_is_ruled_out_before_cpu_saturation() -> None:
    state = base_state(
        request_rate=1.0,
        replicas=[Replica(worker="w1", cpu_config="c1", cpu_utilization_ratio=0.95)],
    )
    match = match_profile(state)
    assert match.profile is Profile.CPU_SATURATION
    assert CAType.CPU_RESIZE in match.permitted_ca_types
    # shortfall must have been evaluated and rejected first
    assert match.rejected[1][0] is Profile.REPLICA_SHORTFALL


def test_shortfall_wins_when_both_hold() -> None:
    state = base_state(
        request_rate=9.0,
        replicas=[Replica(worker="w1", cpu_config="c1", cpu_utilization_ratio=0.99)],
    )
    assert match_profile(state).profile is Profile.REPLICA_SHORTFALL


@pytest.mark.parametrize(
    "missing",
    [
        dict(request_rate=None, replicas=[Replica(worker="w1", cpu_config="c1")]),
        dict(serving_capacity={}, replicas=[Replica(worker="w1", cpu_config="c1")]),
    ],
)
def test_unobserved_telemetry_yields_uncovered_not_a_guess(missing) -> None:
    """Missing evidence must surface as uncovered, never as a silent match."""
    match = match_profile(base_state(**missing))
    assert not match.covered
    assert any("not observed" in why or "unprofiled" in why for _, why in match.rejected)


def test_match_records_why_each_earlier_profile_failed() -> None:
    match = match_profile(base_state(request_rate=9.0))
    assert match.rejected[0][0] is Profile.WORKER_CAPACITY_LOSS
    assert match.rejected[0][1]


def test_a_replica_that_is_still_starting_is_not_a_capacity_loss():
    """The controller must not diagnose its own last action as a fault.

    A scale-out leaves a replica not-ready for its whole startup. Read as
    worker capacity loss, that profile permits re-placement only, so the next
    solve has nowhere to go and the recovery ends in an infeasible plan. A
    live run and a replay run both showed exactly that sequence.
    """
    from ecocontinuum.rca import (
        Profile, Replica, ViolationState, Worker, match_profile,
    )

    state = ViolationState(
        service_id="svc", threshold_seconds=2.0, observed_p95_seconds=5.0,
        request_rate=3.0,
        replicas=(
            Replica("w1", "as-measured", cpu_utilization_ratio=0.4, ready=True),
            Replica("w2", "as-measured", cpu_utilization_ratio=None,
                    ready=False, starting=True),
        ),
        workers=(Worker("w1", True, 8000.0, 8192.0),
                 Worker("w2", True, 8000.0, 8192.0)),
        serving_capacity={("w1", "as-measured"): 1.0, ("w2", "as-measured"): 1.0},
    )
    match = match_profile(state)
    assert match.profile is not Profile.WORKER_CAPACITY_LOSS
    # The rate exceeds what the two profiled replicas can serve, so the
    # correct diagnosis is the one that permits scaling out.
    assert match.profile is Profile.REPLICA_SHORTFALL
    rejected = dict(match.rejected)
    assert "still starting" in rejected[Profile.WORKER_CAPACITY_LOSS]


def test_a_replica_that_stopped_being_ready_is_still_a_capacity_loss():
    """The grace only covers starting; a ready replica going down is a fault."""
    from ecocontinuum.rca import (
        CAType, Profile, Replica, ViolationState, Worker, match_profile,
    )

    state = ViolationState(
        service_id="svc", threshold_seconds=2.0, observed_p95_seconds=5.0,
        request_rate=0.5,
        replicas=(Replica("w1", "as-measured", cpu_utilization_ratio=0.2,
                          ready=False, starting=False),),
        workers=(Worker("w1", True, 8000.0, 8192.0),),
        serving_capacity={("w1", "as-measured"): 4.0},
    )
    match = match_profile(state)
    assert match.profile is Profile.WORKER_CAPACITY_LOSS
    assert match.permitted_ca_types == (CAType.REPLACEMENT,)
    assert "stopped being ready" in match.evidence
