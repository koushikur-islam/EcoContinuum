#!/usr/bin/env python3
"""Write the Envoy bootstrap and the initial cluster set for a run.

Run once on the client VM before starting Envoy. The controller then changes
routing weights by rewriting the listener file in the same directory, which
Envoy picks up without a restart.

Usage:
  python3 scripts/bootstrap_envoy.py --backends config/backends.local.json
  envoy -c deploy/envoy/bootstrap.json &
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ecocontinuum.routing import Backend, EnvoyFileRouter  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backends", type=pathlib.Path, required=True)
    ap.add_argument("--config-dir", type=pathlib.Path, default=ROOT / "deploy/envoy")
    ap.add_argument("--admin-port", type=int, default=9901)
    args = ap.parse_args()

    if not args.backends.exists():
        print(f"{args.backends} does not exist; copy config/backends.example.json",
              file=sys.stderr)
        return 1
    topology = json.loads(args.backends.read_text())

    router = EnvoyFileRouter(
        backends=[
            Backend(b["worker"], b["cpu_config"], b["address"], int(b["port"]))
            for b in topology["backends"]
        ],
        config_dir=args.config_dir,
        listener_port=int(topology.get("listener_port", 10000)),
    )
    router.write_clusters()

    # A listener must exist before Envoy starts, or it comes up with nothing
    # to serve. The initial split matches the initial placement.
    initial = {
        (i["worker"], i["cpu_config"]): int(i["replicas"])
        for i in topology.get("initial_replicas", [])
        if int(i["replicas"]) > 0
    }
    if not initial:
        print("topology has no non-zero initial_replicas; cannot write an "
              "initial listener", file=sys.stderr)
        return 1
    total = sum(initial.values())
    router.set_weights(
        topology.get("service", "ecocontinuum"),
        {k: v / total for k, v in initial.items()},
    )

    bootstrap = args.config_dir / "bootstrap.json"
    config = router.bootstrap_config()
    config["admin"]["address"]["socket_address"]["port_value"] = args.admin_port
    bootstrap.write_text(json.dumps(config, indent=2) + "\n")

    print(f"clusters  {router.cds_path}  ({len(router.backends)} backends)")
    print(f"listener  {router.lds_path}  (weights {router.history[-1]})")
    print(f"bootstrap {bootstrap}")
    print(f"\nStart Envoy:  envoy -c {bootstrap}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
