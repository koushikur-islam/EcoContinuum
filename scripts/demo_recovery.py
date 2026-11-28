#!/usr/bin/env python3
"""End-to-end EcoContinuum recovery against the dry-run backend.

Runs the full path -- observe, gate, solve, revalidate, apply, account -- with
no cluster and no GPU, so the artifact is runnable on a laptop. The profiles
are the measured ones from the two-site sweep.

Usage: python3 scripts/demo_recovery.py
"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ecocontinuum.actuation import DryRunBackend              # noqa: E402
from ecocontinuum.carbon import CarbonModel                   # noqa: E402
from ecocontinuum.controller import Controller, ControllerConfig  # noqa: E402
from ecocontinuum.llm import ScriptedLLM                      # noqa: E402
from ecocontinuum.profiles import ProfileStore                # noqa: E402
from ecocontinuum.rca import Replica, ViolationState, Worker  # noqa: E402
from ecocontinuum.solver import OperatorLimits, WorkerCapacity  # noqa: E402

CONFIG = "as-measured"
THRESHOLD = 1.0

# Measured on the controller in the characterization runs.
CONTROLLER_IDLE_W = 156.45
LLM_CALL_JOULES = 1524.0
SOLVE_JOULES = 5.0
# Placeholder until pod-startup energy is calibrated. With startup energy at
# 0 J, re-placement costs nothing and the solver will trade replicas between
# identical workers for no gain; the margin is what stops that.
REPLACEMENT_MARGIN_G = 0.05

UNCOVERED_RESPONSE = """
{"root_cause": "shared ingress delay ahead of the service",
 "evidence": "p95 rose while replica CPU stayed below 50% and the rate was flat",
 "ca_types": ["scale_out"]}
"""


def build(profiles: ProfileStore, client=None) -> Controller:
    carbon = CarbonModel(
        controller_zone="US-TEX-ERCO",
        initial={"US-TEX-ERCO": 378.94, "US-MIDA-PJM": 314.73},
    )
    config = ControllerConfig(
        limits=OperatorLimits(
            max_replicas_total=8,
            max_replicas_per_worker=4,
            allowed_cpu_configs=(CONFIG,),
        ),
        horizon_seconds=300.0,
        replacement_margin_grams=REPLACEMENT_MARGIN_G,
        controller_idle_watts=CONTROLLER_IDLE_W,
        solve_energy_joules=SOLVE_JOULES,
        llm_call_energy_joules=LLM_CALL_JOULES,
    )
    backend = DryRunBackend({("eco-worker-tacc", CONFIG): 1})
    return Controller(profiles, carbon, backend, config, client)


def state(profiles: ProfileStore, *, rate: float | None,
          cpu: float | None = 0.42) -> ViolationState:
    return ViolationState(
        service_id="video-pipeline",
        threshold_seconds=THRESHOLD,
        observed_p95_seconds=3.4,
        request_rate=rate,
        replicas=(Replica("eco-worker-tacc", CONFIG, cpu_utilization_ratio=cpu),),
        workers=tuple(
            Worker(n, available=True, free_cpu_millicores=16000.0,
                   free_memory_mib=65536.0)
            for n in profiles.worker_names()
        ),
        serving_capacity=profiles.serving_capacity_map(THRESHOLD),
    )


def report(title: str, outcome) -> None:
    r = outcome.record
    print(f"\n--- {title} ---")
    print(f"  path            {r.path}  ({'LLM called' if r.llm_called else 'no LLM call'})")
    print(f"  root cause      {r.root_cause or '-'}")
    print(f"  outcome         {r.outcome}  {r.notes}")
    if outcome.plan:
        p = outcome.plan
        print(f"  CA types        {', '.join(r.ca_types) or '-'}")
        print(f"  target          " + ", ".join(
            f"{w}/{c} x{n}" for (w, c), n in sorted(p.replicas.items())))
        print(f"  routing         " + ", ".join(
            f"{w}={weight:.2f}" for (w, _), weight in sorted(p.routing_weights.items())))
        print(f"  solver          {p.status} in {p.solve_seconds * 1000:.1f} ms")
    print(f"  decision carbon {r.decision_carbon_grams:.4f} gCO2e")
    print(f"  service carbon  {r.service_carbon_grams:.4f} gCO2e over the horizon")


def main() -> int:
    profiles = ProfileStore.load(ROOT / "config/profiles/video-pipeline.seed.json")
    print(f"profiles: {profiles.service_id}, workers {', '.join(profiles.worker_names())}")
    print(f"per-replica capacity at T={THRESHOLD}s: "
          + ", ".join(f"{w}={profiles.config(w, CONFIG).serving_capacity(THRESHOLD):.1f}/s"
                      for w in profiles.worker_names()))

    covered = build(profiles)
    report("covered violation: replica shortfall", covered.recover(
        state(profiles, rate=3.0),
        {w: WorkerCapacity(16000.0, 65536.0) for w in profiles.worker_names()},
    ))

    escalated = build(profiles, ScriptedLLM([UNCOVERED_RESPONSE]))
    report("uncovered violation: escalated to the LLM", escalated.recover(
        state(profiles, rate=0.5, cpu=None),
        {w: WorkerCapacity(16000.0, 65536.0) for w in profiles.worker_names()},
    ))

    print("\n--- why the cleaner grid did not win ---")
    for worker in ("eco-worker-tacc", "eco-worker-uc"):
        p = profiles.config(worker, CONFIG)
        zone = profiles.worker(worker).zone
        intensity = {"US-TEX-ERCO": 378.94, "US-MIDA-PJM": 314.73}[zone]
        energy = p.energy_joules_per_request(THRESHOLD)
        print(f"  {worker} ({zone}): {energy:.2f} J/req x {intensity:.0f} gCO2e/kWh "
              f"-> {energy * intensity / 3.6e6 * 1000:.4f} mgCO2e/req")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
