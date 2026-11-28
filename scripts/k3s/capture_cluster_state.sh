#!/usr/bin/env bash
# Save a timestamped, secret-free inventory of all site-local clusters.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=/dev/null
source "$REPO_ROOT/deploy/k3s/topology.env"
RUN_ID="${1:-$(date -u +%Y%m%dT%H%M%SZ)}"
OUTPUT="$REPO_ROOT/runs/k3s-$RUN_ID"
mkdir -p "$OUTPUT"

for item in "tacc:$TACC_SERVER" "uc:$UC_SERVER" "ncar:$NCAR_SERVER"; do
    site="${item%%:*}"
    server="${item##*:}"
    ssh "$server" 'sudo k3s kubectl version -o yaml' > "$OUTPUT/$site-version.yaml"
    ssh "$server" 'sudo k3s kubectl get nodes -o wide' > "$OUTPUT/$site-nodes.txt"
    ssh "$server" 'sudo k3s kubectl top nodes' > "$OUTPUT/$site-node-usage.txt"
    ssh "$server" 'sudo k3s kubectl get pods -A -o wide' > "$OUTPUT/$site-pods.txt"
    ssh "$server" 'sudo k3s kubectl get deployments,daemonsets,services -A -o wide' > "$OUTPUT/$site-workloads.txt"
    ssh "$server" "sudo k3s ctr images list | grep -E 'ecocontinuum/(video-pipeline|rapl-exporter)'" \
        > "$OUTPUT/$site-images.txt"
done
printf '%s\n' "$OUTPUT"
