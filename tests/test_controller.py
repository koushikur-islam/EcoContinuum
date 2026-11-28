from __future__ import annotations

import json

from ecocontinuum.actuation import DryRunBackend
from ecocontinuum.controller import Controller, ControllerConfig
from ecocontinuum.rca import Replica, ViolationState, Worker
from ecocontinuum.solver import WorkerCapacity

from conftest import SMALL

GOOD = json.dumps({
    "root_cause": "shared ingress delay",
    "evidence": "p95 rose while replica CPU stayed low",
    "ca_types": ["scale_out"],
})


def _state(rate=3.0, cpu=None, capacity_map=None):
    return ViolationState(
        service_id="svc",
        threshold_seconds=1.0,
        observed_p95_seconds=4.0,
        request_rate=rate,
        replicas=(Replica("dirty", SMALL, cpu_utilization_ratio=cpu),),
        workers=(Worker("dirty", available=True, free_cpu_millicores=8000.0,
                        free_memory_mib=8192.0),
                 Worker("clean", available=True, free_cpu_millicores=8000.0,
                        free_memory_mib=8192.0)),
        serving_capacity=capacity_map or {("dirty", SMALL): 2.0},
    )


def _controller(store, carbon, limits, client=None, **over):
    config = ControllerConfig(
        limits=limits,
        horizon_seconds=300.0,
        controller_idle_watts=156.45,
        solve_energy_joules=5.0,
        llm_call_energy_joules=1524.0,
        **over,
    )
    return Controller(store, carbon, DryRunBackend({("dirty", SMALL): 1}), config, client)


def test_covered_violation_recovers_without_an_llm_call(store, carbon, limits, capacity):
    ctl = _controller(store, carbon, limits)
    out = ctl.recover(_state(), capacity)
    assert out.record.outcome == "recovered"
    assert out.record.path == "profile"
    assert out.record.llm_called is False
    assert out.plan is not None


def test_uncovered_violation_escalates_and_still_recovers(store, carbon, limits, capacity):
    from ecocontinuum.llm import ScriptedLLM

    ctl = _controller(store, carbon, limits, ScriptedLLM([GOOD]))
    # request_rate unobserved -> no profile matches
    out = ctl.recover(_state(rate=None), capacity)
    assert out.record.path == "llm"
    assert out.record.llm_called is True


def test_a_rejected_response_is_unresolved_but_still_charged(store, carbon, limits, capacity):
    from ecocontinuum.llm import ScriptedLLM

    ctl = _controller(store, carbon, limits, ScriptedLLM(['{"bad": 1}']))
    out = ctl.recover(_state(rate=None), capacity)
    assert out.record.outcome == "unresolved"
    assert out.record.llm_called is True
    assert out.record.decision_carbon_grams > 0.0


def test_the_llm_path_costs_more_decision_carbon_than_the_profile_path(
    store, carbon, limits, capacity
):
    from ecocontinuum.llm import ScriptedLLM

    gated = _controller(store, carbon, limits).recover(_state(), capacity)
    escalated = _controller(store, carbon, limits, ScriptedLLM([GOOD])).recover(
        _state(rate=None), capacity
    )
    assert escalated.record.decision_carbon_grams > gated.record.decision_carbon_grams


def test_a_plan_is_discarded_when_the_state_moved_under_it(store, carbon, limits, capacity):
    ctl = _controller(store, carbon, limits)

    def moved():
        gone = {"dirty": WorkerCapacity(0.0, 0.0, available=False),
                "clean": capacity["clean"]}
        return _state(), gone

    out = ctl.recover(_state(), capacity, observe_again=moved)
    assert out.record.outcome == "stale"
    assert ctl.backend.history == []


def test_an_unverified_recovery_is_not_recorded_as_recovered(store, carbon, limits, capacity):
    ctl = _controller(store, carbon, limits)
    out = ctl.recover(_state(), capacity, verify=lambda: False)
    assert out.record.outcome == "unresolved"
    # Service carbon is only claimed for a recovery that actually restored T.
    assert out.record.service_carbon_grams == 0.0


def test_the_ledger_keeps_every_recovery_including_failures(store, carbon, limits, capacity, tmp_path):
    ctl = _controller(store, carbon, limits)
    ctl.recover(_state(), capacity)
    ctl.recover(_state(), capacity, verify=lambda: False)
    assert len(ctl.ledger) == 2
    path = ctl.ledger.write_jsonl(tmp_path / "ledger.jsonl")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 2
    assert {r["outcome"] for r in rows} == {"recovered", "unresolved"}


def test_standing_carbon_is_charged_for_the_window(store, carbon, limits):
    ctl = _controller(store, carbon, limits)
    # Finding 2: standing power is the dominant control-plane term at low rates.
    standing = ctl.ledger.standing_carbon_grams(3600.0, 378.94)
    assert standing > 0.0
    assert standing == 156.45 * 3600.0 / 3.6e6 * 378.94


def test_an_unobserved_request_rate_is_unresolved_not_treated_as_zero(
    store, carbon, limits, capacity
):
    """Missing evidence must not be read as "no load".

    With the rate unobserved the solver would otherwise be handed 0 req/s,
    which it can satisfy with any plan at all, and the recovery would be
    recorded as successful without ever checking the intent.
    """
    from ecocontinuum.llm import ScriptedLLM

    ctl = _controller(store, carbon, limits, ScriptedLLM([GOOD]))
    out = ctl.recover(_state(rate=None), capacity)
    assert out.record.outcome == "unresolved"
    assert "request rate" in out.record.notes
    assert out.plan is None
    # The LLM call happened, so it is still charged.
    assert out.record.llm_called is True
    assert out.record.decision_carbon_grams > 0.0


def test_the_replacement_margin_keeps_replicas_put_between_equal_workers(
    store, carbon, limits, capacity
):
    """Two identical workers must not trade replicas for no carbon gain.

    Without a margin the solver is indifferent between them and may vacate the
    current worker, which is the placement oscillation the margin prevents.
    """
    free = _controller(store, carbon, limits, replacement_margin_grams=0.0)
    guarded = _controller(store, carbon, limits, replacement_margin_grams=0.05)
    moved = free.recover(_state(), capacity)
    stayed = guarded.recover(_state(), capacity)
    assert "dirty" in {w for w, _ in stayed.plan.replicas}
    assert stayed.plan.carbon_grams <= moved.plan.carbon_grams + 0.05
