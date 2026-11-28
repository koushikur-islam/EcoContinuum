"""The closed control loop.

EcoContinuum is a runtime controller, so it runs continuously: observe, detect,
recover, verify, record, repeat. This module is that loop. It owns no policy
of its own -- the gate decides whether to escalate, CP-SAT decides the action,
the detector decides what counts as a violation -- it owns the timing and the
record.

What it measures, per recovery, is what the evaluation needs:

* **decision time**, split by path, so solver and LLM can be compared directly
* **time to recovery**, from detection to the intent being met again
* **carbon**, decomposed into decision, reconfiguration and service, with the
  controller's standing power charged across the whole run rather than only
  while it is busy

The energy sampler runs for the life of the loop, and a window is opened at
each decision. Standing power is therefore measured, not assumed, which is
what makes the Finding 2 crossover testable instead of derived.
"""
from __future__ import annotations

import dataclasses
import time
from typing import Callable

from . import escalation
from .controller import Controller
from .detector import DetectorConfig, Observation, Signal, ViolationDetector
from .energy import EnergySampler
from .ledger import operational_carbon_grams
from .runstore import RunStore
from .solver import WorkerCapacity
from .telemetry import TelemetrySource


@dataclasses.dataclass(frozen=True)
class LoopConfig:
    detector: DetectorConfig
    #: coverage (EcoContinuum) or always (Always-LLM arm).
    escalation_mode: escalation.Mode = escalation.Mode.COVERAGE
    duration_seconds: float = 600.0
    #: Seconds to wait after actuation before checking whether T was restored.
    settle_seconds: float = 20.0
    #: Give up on a recovery that has not restored the intent after this long.
    recovery_timeout_seconds: float = 180.0


class ControlLoop:
    """Runs one technique against one service for a fixed window."""

    def __init__(
        self,
        controller: Controller,
        telemetry: TelemetrySource,
        config: LoopConfig,
        store: RunStore,
        sampler: EnergySampler | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.controller = controller
        self.telemetry = telemetry
        self.config = config
        self.store = store
        self.sampler = sampler
        self.detector = ViolationDetector(config.detector)
        self._clock = clock
        self._sleep = sleep
        self._window = config.detector.window_seconds
        self._recoveries = 0
        self._violation_detected_at: float | None = None
        self._warned_unprofiled = False

    def run(self) -> dict:
        """Tick until the run window closes. Returns the run summary."""
        if self.sampler is not None and self.sampler.available:
            self.sampler.start()
            self.store.log("energy sampler started")
        run_mark = self.sampler.mark() if self.sampler is not None else None

        started = self._clock()
        deadline = started + self.config.duration_seconds
        ticks = 0
        self.store.log(
            f"loop start: mode={self.config.escalation_mode.value} "
            f"T={self.config.detector.threshold_seconds}s "
            f"duration={self.config.duration_seconds}s"
        )
        if self.config.settle_seconds < self.config.detector.window_seconds:
            self.store.log(
                "WARNING: settle_seconds "
                f"({self.config.settle_seconds:.0f}s) is shorter than the "
                f"detection window ({self.config.detector.window_seconds}s), "
                "so verification reads requests from before the action and "
                "a recovery that worked will be recorded as unresolved"
            )

        while self._clock() < deadline:
            tick_started = self._clock()
            ticks += 1
            self._tick(tick_started - started)
            elapsed = self._clock() - tick_started
            self._sleep(max(0.0, self.config.detector.tick_seconds - elapsed))

        summary = self._summarize(ticks, self._clock() - started, run_mark)
        if self.sampler is not None:
            self.sampler.stop()
        self.store.finish(summary)
        self.store.log(f"loop end: {self._recoveries} recoveries over {ticks} ticks")
        return summary

    # -- one tick --------------------------------------------------------
    def _tick(self, run_seconds: float) -> None:
        # The matcher needs profiled per-replica capacity to test replica
        # shortfall. Without it every violation reads as uncovered and the
        # gate escalates unconditionally, which silently turns coverage mode
        # into the always arm.
        capacity_map = self.controller.profiles.serving_capacity_map(
            self.config.detector.threshold_seconds
        )
        state = self.telemetry.snapshot(self._window, serving_capacity=capacity_map)
        completions = self.telemetry.observe_completions(self._window)

        if state is None:
            self._record_observation(
                run_seconds,
                Observation(Signal.NO_OBSERVATION, None, completions,
                            self._window, 0, 0.0),
                errors=self.telemetry.last_errors,
            )
            return

        observation = self.detector.observe(
            state.observed_p95_seconds, completions, run_seconds, self._window
        )
        # Widen the window when the service is too quiet to support a P95,
        # and narrow it back once it is busy again.
        self._window = self.detector.widen_window(completions, self._window)
        if (completions or 0) >= 2 * self.config.detector.minimum_completions:
            self._window = self.config.detector.window_seconds

        self._record_observation(run_seconds, observation,
                                 errors=self.telemetry.last_errors)

        if observation.signal is Signal.VIOLATION:
            self._violation_detected_at = self._clock()
            self._recover(state, run_seconds, observation)
        elif observation.signal is Signal.RECOVERED and self._violation_detected_at:
            self.store.log(
                f"intent restored after "
                f"{self._clock() - self._violation_detected_at:.1f}s"
            )
            self._violation_detected_at = None

    def _recover(self, state, run_seconds: float, observation: Observation) -> None:
        # Every node in the cluster appears in the worker set, the k3s server
        # among them, but only a profiled worker can be reasoned about: the
        # solver needs its zone, its idle power and its per-replica capacity,
        # and only a worker named in the topology has a Deployment pinned to
        # it to actuate. An unprofiled node is therefore dropped rather than
        # offered to the solver, and said once so the omission is auditable.
        profiled = set(self.controller.profiles.worker_names())
        capacity = {
            w.name: WorkerCapacity(
                free_cpu_millicores=w.free_cpu_millicores or 0.0,
                free_memory_mib=w.free_memory_mib or 0.0,
                available=w.available,
            )
            for w in state.workers
            if w.name in profiled
        }
        dropped = sorted({w.name for w in state.workers} - profiled)
        if dropped and not self._warned_unprofiled:
            self._warned_unprofiled = True
            self.store.log(
                "not a placement target (no measured profile): "
                + ", ".join(dropped)
            )
        if not capacity:
            self.store.log(
                "no profiled worker is present in the cluster; "
                "no recovery can be planned"
            )
            return
        mark = self.sampler.mark() if self.sampler is not None else None
        decided_at = self._clock()

        outcome = self.controller.recover(
            state,
            capacity,
            observe_again=lambda: (
                self.telemetry.snapshot(
                    self._window,
                    serving_capacity=self.controller.profiles.serving_capacity_map(
                        self.config.detector.threshold_seconds
                    ),
                ) or state,
                capacity,
            ),
            verify=lambda: self._verify(),
        )

        window = (
            self.sampler.window_since(mark) if self.sampler is not None and mark is not None
            else None
        )
        self._recoveries += 1
        record = outcome.record.to_dict()
        record.update(
            {
                "run_seconds": run_seconds,
                "escalation_mode": self.config.escalation_mode.value,
                "detected_p95_seconds": observation.p95_seconds,
                "wall_decision_seconds": self._clock() - decided_at,
                # Where the plan sent the load, not just how many replicas it
                # asked for. A carbon-aware objective can satisfy a replica
                # count and still route most of the rate at the slowest site.
                "routing_weights": {
                    f"{w}/{c}": round(v, 4)
                    for (w, c), v in (outcome.plan.routing_weights.items()
                                      if outcome.plan else [])
                },
                "planned_replicas": {
                    f"{w}/{c}": n
                    for (w, c), n in (outcome.plan.replicas.items()
                                      if outcome.plan else [])
                },
            }
        )
        if window is not None:
            record["measured_decision_joules"] = window.total_joules
            self.store.append("energy", {
                "run_seconds": run_seconds, "phase": "decision", **window.to_dict(),
            })
        self.store.append("decisions", record)
        self.store.log(
            f"recovery #{self._recoveries}: path={record['path']} "
            f"outcome={record['outcome']} "
            f"decision={record['decision_seconds']:.3f}s "
            f"ca={','.join(record['ca_types']) or '-'}"
        )
        if record["outcome"] != "recovered":
            # The attempt ran past the tick that started it, verification
            # included, so the backoff is measured from when it ended.
            self.detector.abandon_recovery(
                run_seconds + (self._clock() - decided_at)
            )

    def _verify(self) -> bool:
        """Wait for the action to take effect, then watch until it has.

        Two waits, and they measure different things. The settling floor is
        how long the action needs before it could possibly show up: the pods
        have to be serving, and P95 is read over a trailing window, so a
        verification sooner than `window_seconds` after actuation reads mostly
        requests from before the action and reports a recovery that worked as
        unresolved.

        After that floor the intent is polled rather than read once. A single
        read at a fixed deadline cannot distinguish an action that failed from
        one that is still draining the queue the violation built: a replay run
        read 4.94 s at the deadline and 0.81 s ten seconds later, and recorded
        the recovery it had just completed as a failure. Polling also makes
        time to recovery a measurement. Read once, the recovery time was the
        decision time -- 14 milliseconds for a recovery that took a minute.
        """
        self._sleep(self.config.settle_seconds)
        deadline = self._clock() + self.config.recovery_timeout_seconds
        while True:
            state = self.telemetry.snapshot(self._window)
            if (state is not None
                    and state.observed_p95_seconds
                    <= self.config.detector.threshold_seconds):
                return True
            if self._clock() >= deadline:
                return False
            self._sleep(self.config.detector.tick_seconds)

    # -- records ---------------------------------------------------------
    def _record_observation(self, run_seconds: float, observation: Observation,
                            errors: list[str]) -> None:
        self.store.append("observations", {
            "run_seconds": run_seconds,
            "signal": observation.signal.value,
            "p95_seconds": observation.p95_seconds,
            "completions": observation.completions,
            "window_seconds": observation.window_seconds,
            "consecutive_above": observation.consecutive_above,
            "telemetry_errors": errors,
        })

    def _summarize(self, ticks: int, elapsed: float, run_mark: int | None) -> dict:
        totals = self.controller.ledger.totals()
        standing_joules = (
            self.controller.config.controller_idle_watts * elapsed
        )
        controller_zone = self.controller.carbon.controller_zone
        standing_grams = operational_carbon_grams(
            standing_joules, self.controller.carbon.intensity(controller_zone)
        )
        summary = {
            "escalation_mode": self.config.escalation_mode.value,
            "elapsed_seconds": elapsed,
            "ticks": ticks,
            "recoveries": self._recoveries,
            "violations_per_minute": self._recoveries / (elapsed / 60) if elapsed else 0.0,
            "standing_carbon_grams": standing_grams,
            **totals,
        }
        # Standing power is the dominant control-plane term at low violation
        # rates (Finding 2), so it is reported beside the per-call totals
        # rather than folded into them.
        summary["total_with_standing_grams"] = (
            totals["total_carbon_grams"] + standing_grams
        )
        if self.sampler is not None and run_mark is not None:
            measured = self.sampler.window_since(run_mark)
            summary["measured_controller_joules"] = measured.total_joules
            summary["measured_controller_watts"] = measured.average_watts
        self.controller.ledger.write_jsonl(self.store.directory / "ledger.jsonl")
        return summary
