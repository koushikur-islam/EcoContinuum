"""CP-SAT model that selects one corrective action.

The model takes the CA types the escalation gate permits, the observed state,
and the measured profiles, and returns the target deployment: how many replicas
of which CPU configuration on which workers, and the share of the request rate
routed to each. Among the deployments that keep P95 within the intent, it picks
the one with the lowest estimated carbon.

Why a solver rather than a rule. Recovery is a joint choice over a replica
count, a CPU configuration, and a placement, under capacity and operator
limits, where the CA type decides which of those may change at all. That is a
small constrained integer problem, which CP-SAT states directly and solves to
proven optimality inside a bounded time. A greedy rule would have to fix an
order between the three choices and would miss the cheapest feasible plan when
that order is wrong.

Integer encoding. CP-SAT is an integer solver, so request rates are carried in
milli-requests per second and carbon in micrograms of CO2e. Both scales are far
finer than the measurement error in the profiles they come from -- rates are
profiled to roughly 0.1 req/s and energy to roughly 0.1 J/request -- so the
quantization is not a source of decision error. `Plan.carbon_grams` converts
back for reporting.
"""
from __future__ import annotations

import dataclasses
import time
from typing import Mapping, Sequence

from ortools.sat.python import cp_model

from .profiles import ProfileStore
from .rca import CAType

#: Request rates are carried as integers in milli-requests per second.
RATE_SCALE = 1_000
#: Carbon is carried as integers in micrograms of CO2e.
CARBON_SCALE = 1_000_000
#: Joules per kilowatt-hour.
JOULES_PER_KWH = 3_600_000.0
#: Per-mille scale for the balance tie-break's utilization figures.
UTIL_SCALE = 1_000


@dataclasses.dataclass(frozen=True)
class OperatorLimits:
    """Bounds the operator sets, independent of any one recovery."""

    max_replicas_total: int
    max_replicas_per_worker: int
    #: CPU configurations the operator allows, smallest first. The solver never
    #: proposes a configuration outside this list.
    allowed_cpu_configs: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.max_replicas_total < 1:
            raise ValueError("max_replicas_total must be at least 1")
        if self.max_replicas_per_worker < 1:
            raise ValueError("max_replicas_per_worker must be at least 1")
        if not self.allowed_cpu_configs:
            raise ValueError("allowed_cpu_configs must not be empty")


@dataclasses.dataclass(frozen=True)
class WorkerCapacity:
    """CPU and memory on a worker that are free or already held by the service."""

    free_cpu_millicores: float
    free_memory_mib: float
    available: bool = True


@dataclasses.dataclass(frozen=True)
class SolverInput:
    """Everything the model reads. Assembled by the controller, never by the solver."""

    service_id: str
    #: P95 response-time intent, seconds.
    threshold_seconds: float
    #: Offered request rate to be served, requests/s.
    request_rate: float
    #: Current replica count per (worker, cpu_config).
    current_replicas: Mapping[tuple[str, str], int]
    #: Capacity per candidate worker.
    capacity: Mapping[str, WorkerCapacity]
    #: Grid carbon intensity per worker, gCO2e/kWh. Smoothed by the caller.
    carbon_intensity: Mapping[str, float]
    permitted_ca_types: Sequence[CAType]
    limits: OperatorLimits
    #: Carbon horizon shared by all candidates in one recovery, seconds.
    horizon_seconds: float = 300.0
    #: Re-placement must beat the best local plan by this margin, gCO2e.
    replacement_margin_grams: float = 0.0
    #: Wall-clock budget for the solve, seconds.
    time_limit_seconds: float = 0.5

    def current_total(self) -> int:
        return sum(self.current_replicas.values())

    def current_configs(self) -> frozenset[str]:
        return frozenset(c for _, c in self.current_replicas)

    def hosting_workers(self) -> frozenset[str]:
        return frozenset(w for w, _ in self.current_replicas)


@dataclasses.dataclass(frozen=True)
class Plan:
    """The corrective action the solver chose."""

    #: Target replica count per (worker, cpu_config). Zeros are omitted.
    replicas: Mapping[tuple[str, str], int]
    #: Share of the request rate to route to each (worker, cpu_config), 0.0-1.0.
    routing_weights: Mapping[tuple[str, str], float]
    #: CA types this plan actually uses, derived from the diff rather than read
    #: back from the model's Booleans.
    ca_types: tuple[CAType, ...]
    #: Pods this plan starts, per (worker, cpu_config).
    started_pods: Mapping[tuple[str, str], int]
    service_carbon_grams: float
    reconfig_carbon_grams: float
    status: str
    #: True when CP-SAT proved no better plan exists within the model.
    proven_optimal: bool
    solve_seconds: float

    @property
    def carbon_grams(self) -> float:
        """Reconfiguration plus service carbon over the horizon."""
        return self.service_carbon_grams + self.reconfig_carbon_grams


class NoFeasiblePlan(Exception):
    """Raised when the model admits no deployment that meets the intent.

    `proven` distinguishes the two outcomes the paper keeps apart: CP-SAT
    proved infeasibility, or it ran out of time. Only the first means no plan
    exists.
    """

    def __init__(self, message: str, *, proven: bool, solve_seconds: float) -> None:
        super().__init__(message)
        self.proven = proven
        self.solve_seconds = solve_seconds


#: Selection rules the model can be solved under. "ledger" is EcoContinuum's
#: own: the measured energy each request costs at a worker, times that
#: worker's grid intensity, over the horizon, plus reconfiguration. "intensity"
#: is the carbon-greedy rule, which ranks workers by grid carbon intensity
#: alone. Both are solved over identical constraints, so a plan from either is
#: feasible against the intent; they differ only in which feasible plan they
#: prefer. Running the second as a shadow of the first is what makes
#: "a simple rule would have chosen the same thing" a measurement rather than
#: an assumption.
OBJECTIVES = ("ledger", "intensity")


def solve(inputs: SolverInput, profiles: ProfileStore,
          objective: str = "ledger") -> Plan:
    """Select a corrective action that meets the intent, under `objective`."""
    if objective not in OBJECTIVES:
        raise ValueError(f"objective must be one of {OBJECTIVES}")
    started = time.perf_counter()
    model = cp_model.CpModel()

    candidates = _candidate_pairs(inputs, profiles)
    if not candidates:
        raise NoFeasiblePlan(
            "no profiled (worker, CPU configuration) pair is a candidate",
            proven=True,
            solve_seconds=time.perf_counter() - started,
        )

    permitted = frozenset(inputs.permitted_ca_types)
    current = dict(inputs.current_replicas)
    n0_total = inputs.current_total()
    rate_scaled = round(inputs.request_rate * RATE_SCALE)

    # -- variables -------------------------------------------------------
    n: dict[tuple[str, str], cp_model.IntVar] = {}
    lam: dict[tuple[str, str], cp_model.IntVar] = {}
    started_pods: dict[tuple[str, str], cp_model.IntVar] = {}
    for key in candidates:
        cap = inputs.limits.max_replicas_per_worker
        n[key] = model.NewIntVar(0, cap, f"n[{key[0]},{key[1]}]")
        lam[key] = model.NewIntVar(0, rate_scaled, f"lam[{key[0]},{key[1]}]")
        started_pods[key] = model.NewIntVar(0, cap, f"d[{key[0]},{key[1]}]")

    use_scale_out = model.NewBoolVar("scale_out")
    use_cpu_resize = model.NewBoolVar("cpu_resize")
    use_replacement = model.NewBoolVar("replacement")

    # A CA type the gate did not permit is simply unavailable.
    for flag, ca_type in (
        (use_scale_out, CAType.SCALE_OUT),
        (use_cpu_resize, CAType.CPU_RESIZE),
        (use_replacement, CAType.REPLACEMENT),
    ):
        if ca_type not in permitted:
            model.Add(flag == 0)

    # -- Equation 4: routing, capacity, worker limits --------------------
    model.Add(sum(lam.values()) == rate_scaled)

    for key in candidates:
        worker, cpu_config = key
        per_replica = profiles.config(worker, cpu_config).serving_capacity(
            inputs.threshold_seconds
        )
        mu_scaled = round(per_replica * RATE_SCALE)
        # Capacity is a measured quantity: a pair that meets the intent at no
        # profiled rate carries no load, and cannot be made to by adding
        # replicas.
        model.Add(lam[key] <= mu_scaled * n[key])
        if mu_scaled >= 1:
            # And no more replicas than the load routed here needs:
            # lam > mu*(n-1), so n is exactly ceil(lam/mu). Without this a
            # replica can be placed with nothing routed to it, which costs
            # reconfiguration and adds no capacity. It is invisible while
            # pod_startup_joules is uncalibrated at zero, because then the
            # objective charges nothing for the extra pod -- one live plan
            # placed four replicas and routed to two. At n = 0 the bound is
            # negative and so vacuous, which is what should happen.
            model.Add(lam[key] >= mu_scaled * n[key] - mu_scaled + 1)
        else:
            # It cannot carry load, so it must not be placed.
            model.Add(n[key] == 0)

    for worker, cap in inputs.capacity.items():
        keys = [k for k in candidates if k[0] == worker]
        if not keys:
            continue
        if not cap.available:
            for key in keys:
                model.Add(n[key] == 0)
            continue
        model.Add(
            sum(
                round(profiles.config(*k).cpu_request_millicores) * n[k] for k in keys
            )
            <= round(cap.free_cpu_millicores)
        )
        model.Add(
            sum(round(profiles.config(*k).memory_request_mib) * n[k] for k in keys)
            <= round(cap.free_memory_mib)
        )

    model.Add(sum(n.values()) >= n0_total)
    model.Add(sum(n.values()) <= inputs.limits.max_replicas_total)

    for key in candidates:
        # Equality, not a lower bound. Under a lower bound the started-pod
        # count is only pinned down by its cost in the objective, so when
        # startup energy is zero -- which it is until that calibration runs --
        # the solver can inflate it for free and satisfy the "change
        # something" constraint below without changing anything.
        model.AddMaxEquality(started_pods[key], [0, n[key] - current.get(key, 0)])

    # No constraint forces the plan to differ from the current deployment.
    # Requiring a change (sum(started_pods) >= 1) looked prudent -- the
    # current state is violating, so it is not its own fix -- but it made the
    # solver answer the wrong question. With the replica cap already reached
    # it proved INFEASIBLE for a deployment that satisfies every constraint,
    # and with headroom left it bought feasibility by starting a replica the
    # plan had no load for. Both are reported as "no plan exists", which is a
    # different and much stronger claim than "nothing I can change helps".
    # Instead the current deployment is allowed to be the answer; the plan's
    # CA types are derived from the diff, so an unchanged plan carries none
    # and the caller can say so.

    # -- enforcement literals: what each CA type is allowed to change -----
    model.Add(sum(n.values()) == n0_total).OnlyEnforceIf(use_scale_out.Not())

    in_use = inputs.current_configs()
    for key in candidates:
        if key[1] not in in_use:
            model.Add(n[key] == 0).OnlyEnforceIf(use_cpu_resize.Not())

    hosting = inputs.hosting_workers()
    for key in candidates:
        if key[0] in hosting:
            model.Add(n[key] >= current.get(key, 0)).OnlyEnforceIf(
                use_replacement.Not()
            )
        else:
            model.Add(n[key] == 0).OnlyEnforceIf(use_replacement.Not())

    # -- Equation 3: intent-constrained carbon objective ------------------
    service_terms = []
    reconfig_terms = []
    for key in candidates:
        worker, cpu_config = key
        intensity = inputs.carbon_intensity[worker]
        energy = profiles.config(worker, cpu_config).energy_joules_per_request(
            inputs.threshold_seconds
        )
        # micrograms of CO2e per unit of scaled rate, over the horizon
        if objective == "ledger":
            service_coef = round(
                inputs.horizon_seconds * energy * intensity * CARBON_SCALE
                / (RATE_SCALE * JOULES_PER_KWH)
            )
        else:
            # Grid intensity alone: the energy each request costs at this
            # worker is not consulted. Scaled the same way so the two
            # objectives are numerically comparable in magnitude.
            service_coef = round(
                inputs.horizon_seconds * intensity * CARBON_SCALE
                / (RATE_SCALE * JOULES_PER_KWH)
            )
        service_terms.append(service_coef * lam[key])

        startup = profiles.worker(worker).pod_startup_joules
        reconfig_coef = round(startup * intensity * CARBON_SCALE / JOULES_PER_KWH)
        if objective == "intensity":
            # Carbon-greedy ignores reconfiguration carbon, as specified.
            reconfig_coef = 0
        reconfig_terms.append(reconfig_coef * started_pods[key])

    margin = round(inputs.replacement_margin_grams * CARBON_SCALE)
    if objective == "intensity":
        margin = 0   # and ignores the re-placement margin
    carbon = sum(service_terms) + sum(reconfig_terms) + margin * use_replacement
    model.Minimize(carbon)

    # -- solve -----------------------------------------------------------
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = inputs.time_limit_seconds
    # One worker keeps the solve reproducible: parallel CP-SAT may return a
    # different optimal solution between runs when several have equal cost.
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    status = solver.Solve(model)
    elapsed = time.perf_counter() - started

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise NoFeasiblePlan(
            f"CP-SAT returned {solver.StatusName(status)}",
            proven=status == cp_model.INFEASIBLE,
            solve_seconds=elapsed,
        )

    values = {
        "n": {k: solver.Value(v) for k, v in n.items()},
        "lam": {k: solver.Value(v) for k, v in lam.items()},
        "pods": {k: solver.Value(v) for k, v in started_pods.items()},
    }

    # -- break the tie among carbon-equal plans, towards balance ----------
    # The objective is indifferent between load splits across workers of
    # equal carbon cost, so the optimal face has many vertices and CP-SAT
    # returns whichever it reaches first. One replay plan split two identical
    # workers 0.945/0.055: carbon-optimal, and the proxy enforces it, so one
    # replica ran hot while its twin idled and a third of the trace timed out.
    # Among plans of equal carbon, prefer the one whose busiest pair is least
    # loaded relative to a replica's measured capacity. Carbon is pinned to
    # the value already proved optimal, so balance can never buy it away.
    #
    # The normalization is per replica rather than per pair, so with more than
    # one replica allowed on a worker the tie-break under-counts that worker's
    # headroom. It only ever chooses among carbon-equal plans, so the cost of
    # that approximation is bounded by the spread it leaves behind.
    balanced = None
    if rate_scaled > 0:
        model.Add(carbon <= round(solver.ObjectiveValue()))
        peak = model.NewIntVar(0, UTIL_SCALE * max(1, len(candidates)), "peak")
        for key in candidates:
            worker, cpu_config = key
            mu_scaled = round(
                profiles.config(worker, cpu_config).serving_capacity(
                    inputs.threshold_seconds) * RATE_SCALE
            )
            if mu_scaled >= 1:
                model.Add(peak * mu_scaled >= lam[key] * UTIL_SCALE)
        model.Minimize(peak)
        second = solver.Solve(model)
        elapsed = time.perf_counter() - started
        if second in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            balanced = {
                "n": {k: solver.Value(v) for k, v in n.items()},
                "lam": {k: solver.Value(v) for k, v in lam.items()},
                "pods": {k: solver.Value(v) for k, v in started_pods.items()},
            }
    if balanced is not None:
        values = balanced

    chosen = {k: v for k, v in values["n"].items() if v > 0}
    pods = {k: v for k, v in values["pods"].items() if v > 0}
    weights = {
        k: v / rate_scaled for k, v in values["lam"].items() if v > 0
    }
    # Report carbon in grams from the chosen values, not from the scaled
    # objective, so the reported number is independent of the integer encoding.
    service_grams = 0.0
    reconfig_grams = 0.0
    for key in candidates:
        worker, cpu_config = key
        intensity = inputs.carbon_intensity[worker]
        energy = profiles.config(worker, cpu_config).energy_joules_per_request(
            inputs.threshold_seconds
        )
        routed = values["lam"][key] / RATE_SCALE
        service_grams += (
            routed * inputs.horizon_seconds * energy / JOULES_PER_KWH * intensity
        )
        reconfig_grams += (
            values["pods"][key]
            * profiles.worker(worker).pod_startup_joules
            / JOULES_PER_KWH
            * intensity
        )

    return Plan(
        replicas=chosen,
        routing_weights=weights,
        ca_types=_derive_ca_types(current, chosen),
        started_pods=pods,
        service_carbon_grams=service_grams,
        reconfig_carbon_grams=reconfig_grams,
        status=solver.StatusName(status),
        proven_optimal=status == cp_model.OPTIMAL,
        solve_seconds=elapsed,
    )


def _candidate_pairs(
    inputs: SolverInput, profiles: ProfileStore
) -> tuple[tuple[str, str], ...]:
    """Profiled pairs the operator allows, excluding CPU downgrades.

    Scope: EcoContinuum never reduces CPU, because that addresses
    overprovisioning rather than an intent violation.
    """
    order = {c: i for i, c in enumerate(inputs.limits.allowed_cpu_configs)}
    floor = min(
        (order[c] for c in inputs.current_configs() if c in order),
        default=0,
    )
    pairs = []
    for worker, cpu_config in profiles.pairs():
        if worker not in inputs.capacity:
            continue
        rank = order.get(cpu_config)
        if rank is None or rank < floor:
            continue
        pairs.append((worker, cpu_config))
    return tuple(pairs)


def _derive_ca_types(
    current: Mapping[tuple[str, str], int], chosen: Mapping[tuple[str, str], int]
) -> tuple[CAType, ...]:
    """Read the CA types off the diff, not off the model's Booleans.

    The Booleans gate what the model may do; they can stay set when the chosen
    plan does not use them. The diff is what actually happened.
    """
    used: list[CAType] = []
    if sum(chosen.values()) > sum(current.values()):
        used.append(CAType.SCALE_OUT)
    if {c for _, c in chosen} - {c for _, c in current}:
        used.append(CAType.CPU_RESIZE)
    if {w for w, _ in chosen} - {w for w, _ in current}:
        used.append(CAType.REPLACEMENT)
    return tuple(used)
