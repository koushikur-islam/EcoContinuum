"""The recovery loop: Algorithm 1, end to end.

One violation in, one corrective action out, one ledger entry either way.

    observe -> select CA types -> solve -> revalidate -> apply -> verify -> account

Revalidation between solve and apply is not defensive padding. An LLM call can
take tens of seconds (Finding 1), and in that time a worker can fill up or a
grid intensity can move. Applying a plan chosen against state that has since
changed is how a carbon-aware controller makes things worse, so the plan is
checked against fresh state and discarded as stale if it no longer holds.
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import time
from typing import Callable, Mapping

from . import escalation, ledger as ledger_mod
from .actuation import ActuationBackend
from .carbon import CarbonModel
from .profiles import ProfileStore
from .rca import CAType, ViolationState
from .solver import NoFeasiblePlan, OperatorLimits, Plan, SolverInput, WorkerCapacity, solve


@dataclasses.dataclass(frozen=True)
class ControllerConfig:
    """Parameters fixed before any technique is compared."""

    limits: OperatorLimits
    #: Carbon horizon shared by all candidates in one recovery, seconds.
    horizon_seconds: float = 300.0
    #: Re-placement must beat the best local plan by this margin, gCO2e.
    replacement_margin_grams: float = 0.0
    #: CP-SAT wall-clock budget, seconds.
    solver_time_limit_seconds: float = 0.5
    #: Controller standing power, charged to decision carbon.
    controller_idle_watts: float = 0.0
    #: Energy one CP-SAT solve costs above controller idle, joules.
    solve_energy_joules: float = 0.0
    #: Energy one LLM control call costs above idle, joules.
    llm_call_energy_joules: float = 0.0
    #: Gate mode. COVERAGE is EcoContinuum; ALWAYS is the Always-LLM arm.
    escalation_mode: escalation.Mode = escalation.Mode.COVERAGE


@dataclasses.dataclass(frozen=True)
class RecoveryOutcome:
    """What the controller did, and what it cost."""

    record: ledger_mod.RecoveryRecord
    plan: Plan | None
    decision: escalation.Decision


class Controller:
    """Coverage-gated, intent-constrained, carbon-minimizing recovery."""

    def __init__(
        self,
        profiles: ProfileStore,
        carbon: CarbonModel,
        backend: ActuationBackend,
        config: ControllerConfig,
        llm_client=None,
        recovery_ledger: ledger_mod.RecoveryLedger | None = None,
        clock: Callable[[], float] = time.perf_counter,
        decision_clock: Callable[[], float] | None = None,
    ) -> None:
        self.profiles = profiles
        self.carbon = carbon
        self.backend = backend
        self.config = config
        self.llm_client = llm_client
        self.ledger = recovery_ledger or ledger_mod.RecoveryLedger(
            controller_idle_watts=config.controller_idle_watts
        )
        self._clock = clock
        # Two clocks, because the two quantities are not the same kind of
        # thing. Decision time is how long the solver and the model really
        # took, so it is always real. Recovery time is how long the service
        # was out of intent, which is the caller's time base: under the
        # replay harness that is virtual time, and measuring it on the real
        # clock reported a 60-second recovery as 14 milliseconds.
        self._decision_clock = decision_clock or time.perf_counter
        #: Solve each violation a second time under the carbon-greedy rule and
        #: record whether it agrees. Off the timed path: it is analysis, not
        #: the controller's work, and must not enter decision latency.
        self.shadow_objective: str | None = None

    # -- Algorithm 1 -----------------------------------------------------
    def recover(
        self,
        state: ViolationState,
        capacity: Mapping[str, WorkerCapacity],
        *,
        observe_again: Callable[[], tuple[ViolationState, Mapping[str, WorkerCapacity]]] | None = None,
        verify: Callable[[], bool] | None = None,
    ) -> RecoveryOutcome:
        """Run one recovery for one violating service."""
        started_wall = self._clock()
        started_decision = self._decision_clock()
        started_utc = _dt.datetime.now(_dt.timezone.utc).isoformat()

        decision = escalation.select_ca_types(
            state, self.llm_client, mode=self.config.escalation_mode
        )
        gate_seconds = self._decision_clock() - started_decision
        # Decision latency is the gate plus the solve. The solve was being
        # timed by CP-SAT and then discarded, so every decision time the
        # evaluation reported was the gate alone -- which flatters the solver
        # path, whose gate is a dictionary lookup.
        solve_seconds = 0.0

        if state.request_rate is None:
            # Substituting zero here would hand the solver a service with no
            # load, which it can "fix" by changing nothing meaningful. An
            # unobserved rate is missing evidence, not an idle service.
            return self._finish(
                state, decision, None, "unresolved", started_utc,
                gate_seconds + solve_seconds, self._clock() - started_wall,
                notes="request rate was not observed, so no plan can be checked",
                gate_seconds=gate_seconds, solve_seconds=solve_seconds,
            )

        if not decision.ca_types:
            return self._finish(
                state, decision, None, "unresolved", started_utc,
                gate_seconds + solve_seconds, self._clock() - started_wall,
                notes=decision.rejection_reason or "no CA types available",
                gate_seconds=gate_seconds, solve_seconds=solve_seconds,
            )

        try:
            plan = self._solve(state, capacity, decision.ca_types)
            solve_seconds = plan.solve_seconds
        except NoFeasiblePlan as exc:
            # A proof of infeasibility is a decision too, and it is not free.
            solve_seconds = exc.solve_seconds
            return self._finish(
                state, decision, None, "no_plan", started_utc,
                gate_seconds + solve_seconds, self._clock() - started_wall,
                notes=("no plan exists" if exc.proven
                       else "no plan found within the recovery budget"),
                solver_status="INFEASIBLE" if exc.proven else "UNKNOWN",
                gate_seconds=gate_seconds, solve_seconds=solve_seconds,
            )

        shadow = None
        if self.shadow_objective is not None:
            try:
                shadow = self._solve(state, capacity, decision.ca_types,
                                     objective=self.shadow_objective)
            except NoFeasiblePlan:
                shadow = None

        if not plan.ca_types:
            # The solver's answer is the deployment we already have: every
            # constraint it knows about is satisfied. The intent is violated
            # anyway, so the cause is outside what a corrective action can
            # reach -- the capacity model is wrong about this worker, or the
            # latency is not coming from capacity at all. Recorded as its own
            # outcome, because actuating a no-op and then verifying it would
            # report a recovery that never happened, and calling it
            # infeasible would claim no plan exists when one plainly does.
            return self._finish(
                state, decision, plan, "no_action", started_utc,
                gate_seconds + solve_seconds, self._clock() - started_wall,
                notes=("the capacity model considers the current deployment "
                       "sufficient, so no corrective action changes it"),
                solver_status=plan.status,
                gate_seconds=gate_seconds, solve_seconds=solve_seconds,
            )

        # Revalidate against fresh state before touching the cluster.
        if observe_again is not None:
            fresh_state, fresh_capacity = observe_again()
            if not self._still_valid(plan, fresh_state, fresh_capacity):
                return self._finish(
                    state, decision, plan, "stale", started_utc,
                    gate_seconds + solve_seconds, self._clock() - started_wall,
                    notes="state changed between solve and actuation",
                    solver_status=plan.status,
                    gate_seconds=gate_seconds, solve_seconds=solve_seconds,
                )

        self.backend.apply(state.service_id, plan)
        recovered = verify() if verify is not None else True
        return self._finish(
            state, decision, plan, "recovered" if recovered else "unresolved",
            started_utc, gate_seconds + solve_seconds,
            self._clock() - started_wall,
            notes="" if recovered else "intent not restored after settling",
            solver_status=plan.status,
            gate_seconds=gate_seconds, solve_seconds=solve_seconds,
            shadow=shadow,
        )

    # -- internals -------------------------------------------------------
    def _solve(
        self,
        state: ViolationState,
        capacity: Mapping[str, WorkerCapacity],
        ca_types: tuple[CAType, ...],
        objective: str = "ledger",
    ) -> Plan:
        unprofiled = [w for w in capacity if w not in set(self.profiles.worker_names())]
        if unprofiled:
            # Reached only by a caller that did not filter the worker set. The
            # message names the workers, because the bare KeyError this used
            # to raise gave no clue which node was unprofiled.
            raise ValueError(
                "capacity includes workers with no measured profile: "
                f"{sorted(unprofiled)}; profiled workers are "
                f"{list(self.profiles.worker_names())}"
            )
        current = dict(self.backend.current_replicas(state.service_id))
        if not current:
            # The backend has no record yet, so count the observed replicas.
            for replica in state.replicas:
                key = (replica.worker, replica.cpu_config)
                current[key] = current.get(key, 0) + 1
        inputs = SolverInput(
            service_id=state.service_id,
            threshold_seconds=state.threshold_seconds,
            request_rate=state.request_rate or 0.0,
            current_replicas=current,
            capacity=capacity,
            carbon_intensity={
                w: self.carbon.intensity(self.profiles.worker(w).zone)
                for w in capacity
            },
            permitted_ca_types=ca_types,
            limits=self.config.limits,
            horizon_seconds=self.config.horizon_seconds,
            replacement_margin_grams=self.config.replacement_margin_grams,
            time_limit_seconds=self.config.solver_time_limit_seconds,
        )
        return solve(inputs, self.profiles, objective=objective)

    def _still_valid(
        self,
        plan: Plan,
        state: ViolationState,
        capacity: Mapping[str, WorkerCapacity],
    ) -> bool:
        """Re-check the plan's feasibility against fresh state."""
        served = 0.0
        for (worker, cpu_config), count in plan.replicas.items():
            cap = capacity.get(worker)
            if cap is None or not cap.available:
                return False
            profile = self.profiles.config(worker, cpu_config)
            if profile.cpu_request_millicores * count > cap.free_cpu_millicores:
                return False
            if profile.memory_request_mib * count > cap.free_memory_mib:
                return False
            served += profile.serving_capacity(state.threshold_seconds) * count
        return served >= (state.request_rate or 0.0)

    def _decision_carbon(self, decision: escalation.Decision) -> float:
        """Charge the solve, and the LLM call when one was made.

        A rejected response is charged too: the inference ran.
        """
        zone = self.carbon.controller_zone
        energy = self.config.solve_energy_joules
        if decision.called_llm:
            energy += self.config.llm_call_energy_joules
        return ledger_mod.operational_carbon_grams(energy, self.carbon.intensity(zone))

    def _finish(
        self,
        state: ViolationState,
        decision: escalation.Decision,
        plan: Plan | None,
        outcome: str,
        started_utc: str,
        decision_seconds: float,
        recovery_seconds: float,
        *,
        notes: str = "",
        solver_status: str = "",
        gate_seconds: float = 0.0,
        solve_seconds: float = 0.0,
        shadow: Plan | None = None,
    ) -> RecoveryOutcome:
        response = decision.llm_response
        record = ledger_mod.RecoveryRecord(
            service_id=state.service_id,
            started_utc=started_utc,
            path=decision.path.value,
            root_cause=decision.root_cause,
            outcome=outcome,
            ca_types=tuple(t.value for t in (plan.ca_types if plan else ())),
            decision_carbon_grams=self._decision_carbon(decision),
            reconfig_carbon_grams=plan.reconfig_carbon_grams if plan and outcome == "recovered" else 0.0,
            service_carbon_grams=plan.service_carbon_grams if plan and outcome == "recovered" else 0.0,
            decision_seconds=decision_seconds,
            recovery_seconds=recovery_seconds,
            llm_called=decision.called_llm,
            llm_truncated=decision.llm_truncated,
            llm_prompt_tokens=response.prompt_tokens if response else 0,
            llm_output_tokens=response.output_tokens if response else 0,
            solver_status=solver_status,
            gate_seconds=gate_seconds,
            solve_seconds=solve_seconds,
            # Both carbon figures use the true measured coefficients, whatever
            # rule chose the plan, so the comparison is of outcomes and not of
            # the two objectives' own units.
            shadow_agrees=(None if shadow is None or plan is None
                           else dict(shadow.replicas) == dict(plan.replicas)),
            shadow_carbon_grams=(shadow.carbon_grams if shadow is not None else 0.0),
            plan_carbon_grams=(plan.carbon_grams if plan is not None else 0.0),
            notes=notes,
        )
        self.ledger.append(record)
        return RecoveryOutcome(record=record, plan=plan, decision=decision)
