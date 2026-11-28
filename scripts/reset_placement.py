#!/usr/bin/env python3
"""Restore the initial placement between experiment arms.

The first arm scales out and may move replicas across sites. If the second
arm starts from that end state it is not running the same experiment: it
begins with more capacity, sees fewer violations, and its numbers cannot be
compared with the first arm's. Every arm therefore starts from the same
placement, and this script puts the cluster back there.

It also resets Envoy's weights, because routing is part of the placement.

Usage:
  python3 scripts/reset_placement.py --backends config/backends.local.json \\
      --service video-pipeline --envoy-config-dir deploy/envoy
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ecocontinuum.actuation import DeploymentRef, KubernetesBackend  # noqa: E402
from ecocontinuum.routing import Backend, EnvoyFileRouter            # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backends", type=pathlib.Path, required=True)
    ap.add_argument("--service", required=True)
    ap.add_argument("--envoy-config-dir", type=pathlib.Path,
                    default=ROOT / "deploy/envoy")
    ap.add_argument("--kubeconfig", default=None)
    ap.add_argument("--timeout", type=float, default=180.0)
    ap.add_argument("--settle", type=float, default=10.0,
                    help="pause after reset so the next arm starts from a "
                         "steady state rather than mid-rollout")
    args = ap.parse_args()

    topology = json.loads(args.backends.read_text())
    initial = {
        (item["worker"], item["cpu_config"]): int(item["replicas"])
        for item in topology.get("initial_replicas", [])
    }
    if not initial:
        ap.error("topology has no 'initial_replicas'; the arms would start "
                 "from whatever the previous run left behind")

    router = EnvoyFileRouter(
        backends=[
            Backend(b["worker"], b["cpu_config"], b["address"], int(b["port"]))
            for b in topology["backends"]
        ],
        config_dir=args.envoy_config_dir,
        listener_port=int(topology.get("listener_port", 10000)),
    )
    router.write_clusters()

    backend = KubernetesBackend(
        deployments=[
            DeploymentRef(d["worker"], d["cpu_config"], d["site"], d["name"],
                          d.get("namespace", "default"))
            for d in topology["deployments"]
        ],
        router=router,
        contexts=topology["contexts"],
        kubeconfig=args.kubeconfig,
        ready_timeout_seconds=args.timeout,
    )

    before = dict(backend.current_replicas(args.service))
    print(f"current:  {before or '{}'}")
    print(f"target:   {initial}")

    # Scale every deployment, including the ones that must go to zero.
    for key in backend.deployments:
        backend._scale(key, initial.get(key, 0))
    unready = backend._wait_ready({k: v for k, v in initial.items() if v > 0})
    if unready:
        print(f"WARNING: not Ready within {args.timeout:.0f}s: {sorted(unready)}",
              file=sys.stderr)

    total = sum(initial.values())
    router.set_weights(
        args.service,
        {k: v / total for k, v in initial.items() if v > 0},
    )
    print(f"weights:  {router.history[-1]}")

    time.sleep(args.settle)
    after = dict(backend.current_replicas(args.service))
    print(f"restored: {after}")
    if after != {k: v for k, v in initial.items() if v > 0}:
        print("ERROR: placement did not converge to the initial state",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
