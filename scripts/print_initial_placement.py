#!/usr/bin/env python3
"""Print the initial placement from a backend topology, one line per deployment.

Each line is "<deployment-name> <replicas>", which is what run_arm.sh feeds to
kubectl scale to put the cluster back to the state both arms start from. A
deployment that the topology does not place gets 0 rather than being omitted,
so a scale-out left behind by a previous arm is scaled back in.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("topology", type=pathlib.Path)
    args = ap.parse_args()

    topology = json.loads(args.topology.read_text())
    wanted = {
        (item["worker"], item["cpu_config"]): item["replicas"]
        for item in topology["initial_replicas"]
    }
    for deployment in topology["deployments"]:
        key = (deployment["worker"], deployment["cpu_config"])
        print(deployment["name"], wanted.get(key, 0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
