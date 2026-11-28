"""End-to-end loop test against a fake Prometheus.

The loop is driven by a scripted telemetry source rather than a live cluster,
so the timing rules, the gate switch and the run record are all exercised
without one. The solver, matcher, ledger and run store are the real ones.
"""
from __future__ import annotations

import dataclasses
import json

import pytest

from ecocontinuum import escalation
from ecocontinuum.actuation import DryRunBackend
from ecocontinuum.controller import Controller, ControllerConfig
from ecocontinuum.detector import DetectorConfig
from ecocontinuum.llm import ScriptedLLM
from ecocontinuum.loop import ControlLoop, LoopConfig
from ecocontinuum.rca import Replica, ViolationState, Worker
from ecocontinuum.runstore import RunStore

from conftest import SMALL

GOOD = json.dumps({
    "root_cause": "shared ingress delay",
    "evidence": "p95 rose while replica CPU stayed low",
    "ca_types": ["scale_out"],
})


class FakeTelemetry:
    """Replays a scripted sequence of P95 values."""

    def __init__(self, p95_sequence, rate=3.0, capacity_map=None):
        self.p95_sequence = list(p95_sequence)
        self.rate = rate
        self.capacity_map = capacity_map or {("dirty", SMALL): 2.0}
        self.last_errors: list[str] = []
        self.index = 0

    def _next_p95(self):
        if self.index < len(self.p95_sequence):
            value = self.p95_sequence[self.index]
            self.index += 1
            return value
        return self.p95_sequence[-1] if self.p95_sequence else None

    def snapshot(self, window_seconds, serving_capacity=None):
        self.last_errors = []
        p95 = self._next_p95()
        if p95 is None:
            self.last_errors.append("scripted gap")
            return None
        return ViolationState(
            service_id="svc", threshold_seconds=1.0, observed_p95_seconds=p95,
            request_rate=self.rate,
            replicas=(Replica("dirty", SMALL, cpu_utilization_ratio=0.5),),
            workers=(Worker("dirty", True, 8000.0, 8192.0),
                     Worker("clean", True, 8000.0, 8192.0)),
            serving_capacity=self.capacity_map,
        )

    def observe_completions(self, window_seconds):
        return self.rate * window_seconds


def _loop(tmp_path, store_profiles, carbon, limits, p95_sequence, mode, client=None):
    controller = Controller(
        profiles=store_profiles,
        carbon=carbon,
        backend=DryRunBackend({("dirty", SMALL): 1}),
        config=ControllerConfig(
            limits=limits, horizon_seconds=300.0,
            controller_idle_watts=156.45, solve_energy_joules=5.0,
            llm_call_energy_joules=1524.0, escalation_mode=mode,
        ),
        llm_client=client,
    )
    store = RunStore.create(tmp_path, {"gate": mode.value, "threshold_seconds": 1.0})
    loop = ControlLoop(
        controller=controller,
        telemetry=FakeTelemetry(p95_sequence),
        config=LoopConfig(
            detector=DetectorConfig(threshold_seconds=1.0, tick_seconds=0.0,
                                    window_seconds=30),
            escalation_mode=mode, duration_seconds=0.6, settle_seconds=0.0,
        ),
        store=store,
        sampler=None,
        clock=_FakeClock(step=0.01),
        sleep=lambda _s: None,
    )
    return loop, store, controller


class _FakeClock:
    """Advances a fixed step per call so the loop terminates deterministically.

    The step is far smaller than the run duration, so the loop gets enough
    ticks to consume the scripted P95 sequence and still ends on its own.
    """

    def __init__(self, step=0.01):
        self.now = 0.0
        self.step = step

    def __call__(self):
        self.now += self.step
        return self.now


def test_the_loop_writes_a_complete_run_record(tmp_path, store, carbon, limits):
    loop, run, _ = _loop(tmp_path, store, carbon, limits,
                         [4.0, 4.0, 0.5], escalation.Mode.COVERAGE)
    summary = loop.run()
    assert summary["ticks"] > 0
    assert (run.directory / "manifest.json").exists()
    assert (run.directory / "summary.json").exists()
    assert "standing_carbon_grams" in summary
    manifest = json.loads((run.directory / "manifest.json").read_text())
    assert manifest["config"]["gate"] == "coverage"
    # git provenance is recorded whether or not the tree is clean
    assert "git_dirty" in manifest


def test_the_gate_switch_is_the_only_difference_between_the_arms(
    tmp_path, store, carbon, limits
):
    """Same telemetry, same solver; only the escalation decision changes."""
    covered = [4.0, 4.0, 0.5, 0.5]
    gated, gated_run, gated_ctl = _loop(
        tmp_path / "a", store, carbon, limits, covered,
        escalation.Mode.COVERAGE, ScriptedLLM([GOOD] * 5))
    always, always_run, always_ctl = _loop(
        tmp_path / "b", store, carbon, limits, covered,
        escalation.Mode.ALWAYS, ScriptedLLM([GOOD] * 5))
    gated.run()
    always.run()
    gated_calls = sum(r.llm_called for r in gated_ctl.ledger)
    always_calls = sum(r.llm_called for r in always_ctl.ledger)
    # The violation is profile-covered, so the gate skips the model entirely
    # while the always arm pays for it.
    assert gated_calls == 0
    assert always_calls >= 1


def test_standing_carbon_is_reported_separately_from_per_call(
    tmp_path, store, carbon, limits
):
    """Finding 2: the standing term must not be folded into the call totals."""
    loop, run, _ = _loop(tmp_path, store, carbon, limits,
                         [4.0, 4.0, 0.5], escalation.Mode.COVERAGE)
    summary = loop.run()
    assert summary["standing_carbon_grams"] > 0.0
    assert summary["total_with_standing_grams"] >= summary["total_carbon_grams"]


def test_a_telemetry_gap_is_recorded_rather_than_treated_as_healthy(
    tmp_path, store, carbon, limits
):
    loop, run, _ = _loop(tmp_path, store, carbon, limits,
                         [None, 4.0, 4.0], escalation.Mode.COVERAGE)
    loop.run()
    rows = [json.loads(l) for l in
            (run.directory / "observations.jsonl").read_text().splitlines()]
    assert rows[0]["signal"] == "no_observation"
    assert rows[0]["telemetry_errors"]

class _TelemetryWithUnprofiledNode(FakeTelemetry):
    """Adds a node that has no measured profile, as a real cluster does.

    Every node listing includes the k3s server, which hosts no replica of the
    service and was never characterized.
    """

    def snapshot(self, window_seconds, serving_capacity=None):
        state = super().snapshot(window_seconds, serving_capacity)
        if state is None:
            return None
        return dataclasses.replace(
            state,
            workers=tuple(state.workers) + (Worker("eco-controller", True, 8000.0, 8192.0),),
        )


def test_an_unprofiled_node_is_dropped_rather_than_handed_to_the_solver(
    tmp_path, store, carbon, limits
):
    """A node with no profile has no zone, no idle power and no capacity.

    It also has no Deployment pinned to it, so it cannot be actuated. A live
    run died on its first recovery with a bare KeyError on the k3s server's
    name; the loop now drops such a node and says so once.
    """
    loop, run, controller = _loop(tmp_path, store, carbon, limits,
                                  [4.0, 4.0, 0.5], escalation.Mode.COVERAGE)
    loop.telemetry = _TelemetryWithUnprofiledNode([4.0, 4.0, 0.5])
    summary = loop.run()

    assert summary["recoveries"] >= 1
    # The recovery ran to a plan instead of raising.
    assert any(r.solver_status for r in controller.ledger)
    log = (run.directory / "events.log").read_text()
    assert "eco-controller" in log
    assert log.count("no measured profile") == 1
