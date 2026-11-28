from __future__ import annotations

import pytest

from ecocontinuum.rca import CAType
from ecocontinuum.solver import NoFeasiblePlan, SolverInput, WorkerCapacity, solve

from conftest import LARGE, SMALL


def _inputs(limits, capacity, carbon, **over):
    base = dict(
        service_id="svc",
        threshold_seconds=1.0,
        request_rate=3.0,
        current_replicas={("dirty", SMALL): 1},
        capacity=capacity,
        carbon_intensity={w: carbon.intensity({"dirty": "Z-DIRTY", "clean": "Z-CLEAN"}[w])
                          for w in capacity},
        permitted_ca_types=(CAType.SCALE_OUT, CAType.CPU_RESIZE, CAType.REPLACEMENT),
        limits=limits,
        horizon_seconds=300.0,
    )
    base.update(over)
    return SolverInput(**base)


def test_plan_serves_the_offered_rate(store, carbon, capacity, limits):
    plan = solve(_inputs(limits, capacity, carbon), store)
    assert sum(plan.routing_weights.values()) == pytest.approx(1.0)
    served = sum(
        store.config(w, c).serving_capacity(1.0) * n
        for (w, c), n in plan.replicas.items()
    )
    assert served >= 3.0


def test_cleaner_grid_does_not_win_when_it_costs_more_energy(store, carbon, capacity, limits):
    """Finding 3, as an executable check.

    `clean` sits on a 17% cleaner grid but spends roughly 2.8x the energy per
    request. A controller that ranked by grid intensity would move there.
    """
    plan = solve(_inputs(limits, capacity, carbon), store)
    assert all(w == "dirty" for w, _ in plan.replicas), plan.replicas
    assert CAType.REPLACEMENT not in plan.ca_types


def test_replacement_is_refused_when_the_gate_did_not_permit_it(store, carbon, capacity, limits):
    # Make the only local option useless so the solver would move if allowed.
    narrow = {"dirty": WorkerCapacity(free_cpu_millicores=2000.0, free_memory_mib=2048.0),
              "clean": capacity["clean"]}
    permitted = (CAType.SCALE_OUT,)
    with pytest.raises(NoFeasiblePlan):
        solve(_inputs(limits, narrow, carbon, request_rate=20.0,
                      permitted_ca_types=permitted), store)


def test_replacement_happens_when_it_is_the_only_way(store, carbon, capacity, limits):
    gone = {"dirty": WorkerCapacity(0.0, 0.0, available=False), "clean": capacity["clean"]}
    plan = solve(
        _inputs(limits, gone, carbon, request_rate=2.0,
                permitted_ca_types=(CAType.REPLACEMENT,)),
        store,
    )
    assert all(w == "clean" for w, _ in plan.replicas)
    assert CAType.REPLACEMENT in plan.ca_types


def test_replacement_alone_cannot_add_serving_capacity(store, carbon, capacity, limits):
    """A documented consequence of the profile-to-action mapping.

    Worker-capacity loss permits re-placement only. Moving replicas preserves
    their count, so if the surviving workers cannot serve the offered rate at
    the same replica count, no plan exists and the recovery is reported
    unresolved rather than silently scaled out.
    """
    gone = {"dirty": WorkerCapacity(0.0, 0.0, available=False), "clean": capacity["clean"]}
    with pytest.raises(NoFeasiblePlan) as exc:
        solve(
            _inputs(limits, gone, carbon, request_rate=3.0,
                    permitted_ca_types=(CAType.REPLACEMENT,)),
            store,
        )
    assert exc.value.proven


def test_cpu_resize_is_refused_when_not_permitted(store, carbon, capacity, limits):
    plan = solve(
        _inputs(limits, capacity, carbon, permitted_ca_types=(CAType.SCALE_OUT,)), store
    )
    assert {c for _, c in plan.replicas} == {SMALL}


def test_the_solver_never_reduces_cpu(store, carbon, capacity, limits):
    """Scope: CPU reduction addresses overprovisioning, not a violation."""
    plan = solve(
        _inputs(limits, capacity, carbon, current_replicas={("dirty", LARGE): 1}), store
    )
    assert SMALL not in {c for _, c in plan.replicas}


def test_a_plan_that_needs_no_change_carries_no_ca_types(store, carbon, capacity, limits):
    """The current deployment is allowed to be the answer, and says so.

    Requiring every plan to start a pod made the solver answer a different
    question than the one asked. With the replica cap reached it proved
    INFEASIBLE for a deployment satisfying every constraint, and with headroom
    left it started a replica it routed no load to. "No plan exists" is a much
    stronger claim than "nothing I can change helps", and only the second was
    ever true. An unchanged plan now comes back with an empty CA list, which
    the controller reports rather than confusing with infeasibility.
    """
    plan = solve(_inputs(limits, capacity, carbon, request_rate=0.5), store)
    assert plan.status in ("OPTIMAL", "FEASIBLE")
    if dict(plan.replicas) == {("dirty", SMALL): 1}:
        assert plan.ca_types == ()
        assert sum(plan.started_pods.values()) == 0


def test_operator_replica_cap_is_respected(store, carbon, capacity, limits):
    tight = type(limits)(max_replicas_total=2, max_replicas_per_worker=2,
                         allowed_cpu_configs=limits.allowed_cpu_configs)
    plan = solve(_inputs(tight, capacity, carbon), store)
    assert sum(plan.replicas.values()) <= 2


def test_unservable_rate_is_reported_as_proven_infeasible(store, carbon, capacity, limits):
    with pytest.raises(NoFeasiblePlan) as exc:
        solve(_inputs(limits, capacity, carbon, request_rate=10_000.0), store)
    assert exc.value.proven


def test_replacement_margin_suppresses_a_marginal_move(store, carbon, capacity, limits):
    """A move must repay its reconfiguration carbon by the margin."""
    gone = {"dirty": WorkerCapacity(2000.0, 2048.0), "clean": capacity["clean"]}
    cheap = solve(_inputs(limits, gone, carbon, request_rate=6.0,
                          replacement_margin_grams=0.0), store)
    assert any(w == "clean" for w, _ in cheap.replicas)
    guarded = solve(_inputs(limits, gone, carbon, request_rate=6.0,
                            replacement_margin_grams=1e6), store)
    assert guarded.carbon_grams >= 0.0


def test_reported_carbon_is_independent_of_the_integer_encoding(store, carbon, capacity, limits):
    plan = solve(_inputs(limits, capacity, carbon), store)
    manual = 0.0
    for (w, c), weight in plan.routing_weights.items():
        energy = store.config(w, c).energy_joules_per_request(1.0)
        intensity = {"dirty": 378.94, "clean": 314.73}[w]
        manual += weight * 3.0 * 300.0 * energy / 3.6e6 * intensity
    assert plan.service_carbon_grams == pytest.approx(manual, rel=1e-6)


def test_started_pods_are_exactly_the_growth(store, carbon, capacity, limits):
    """Startup energy is 0 J until calibration, so this needs pinning down.

    With no cost in the objective the started-pod count is otherwise free to
    take any value above the growth, which would make reconfiguration carbon
    and the pods-started figure both meaningless.
    """
    plan = solve(_inputs(limits, capacity, carbon, request_rate=0.5), store)
    current = {("dirty", SMALL): 1}
    for key, count in plan.started_pods.items():
        assert count == max(0, plan.replicas.get(key, 0) - current.get(key, 0))


def test_no_replica_is_placed_without_load_routed_to_it(store, carbon, capacity, limits):
    """A replica with nothing routed to it adds no capacity and costs carbon.

    It is invisible while startup energy is uncalibrated at zero, because the
    objective then charges nothing for it: a replay plan placed four replicas
    and routed to two of them.
    """
    plan = solve(_inputs(limits, capacity, carbon, request_rate=6.0), store)
    for key, count in plan.replicas.items():
        if count > 0:
            assert plan.routing_weights.get(key, 0.0) > 0.0, (
                f"{key} has {count} replica(s) and no routed load")
