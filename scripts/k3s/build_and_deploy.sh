#!/usr/bin/env bash
# Build local images once, import them on every node, and deploy the testbed.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=/dev/null
source "$REPO_ROOT/deploy/k3s/topology.env"

BUILD_HOST="$TACC_SERVER"
REMOTE_BUILD=/tmp/ecocontinuum-k3s-build
LOCAL_TMP="$(mktemp -d)"
trap 'rm -rf "$LOCAL_TMP"' EXIT

COPYFILE_DISABLE=1 tar -C "$REPO_ROOT/workloads/continuum-video" -czf "$LOCAL_TMP/video-context.tar.gz" .
COPYFILE_DISABLE=1 tar -C "$REPO_ROOT/deploy/monitoring" -czf "$LOCAL_TMP/monitor-context.tar.gz" .
ssh "$BUILD_HOST" "rm -rf '$REMOTE_BUILD' && mkdir -p '$REMOTE_BUILD/video' '$REMOTE_BUILD/monitoring'"
scp "$LOCAL_TMP/video-context.tar.gz" "$BUILD_HOST:$REMOTE_BUILD/"
scp "$LOCAL_TMP/monitor-context.tar.gz" "$BUILD_HOST:$REMOTE_BUILD/"
ssh "$BUILD_HOST" "tar -xzf '$REMOTE_BUILD/video-context.tar.gz' -C '$REMOTE_BUILD/video' && tar -xzf '$REMOTE_BUILD/monitor-context.tar.gz' -C '$REMOTE_BUILD/monitoring' && sudo docker build -t ecocontinuum/video-pipeline:0.1.0 '$REMOTE_BUILD/video' && sudo docker build -f '$REMOTE_BUILD/monitoring/Dockerfile.rapl-exporter' -t ecocontinuum/rapl-exporter:0.1.0 '$REMOTE_BUILD/monitoring' && sudo docker save -o '$REMOTE_BUILD/ecocontinuum-images.tar' ecocontinuum/video-pipeline:0.1.0 ecocontinuum/rapl-exporter:0.1.0 && sudo chmod 0644 '$REMOTE_BUILD/ecocontinuum-images.tar'"
scp "$BUILD_HOST:$REMOTE_BUILD/ecocontinuum-images.tar" "$LOCAL_TMP/"

ALL_NODES=("$TACC_SERVER" "$UC_SERVER" "$NCAR_SERVER")
for entry in $TACC_AGENTS $UC_AGENTS $NCAR_AGENTS; do ALL_NODES+=("${entry%%:*}"); done
for host in "${ALL_NODES[@]}"; do
    scp "$LOCAL_TMP/ecocontinuum-images.tar" "$host:/tmp/ecocontinuum-images.tar"
    ssh "$host" 'sudo k3s ctr images import /tmp/ecocontinuum-images.tar >/dev/null'
done

for server in "$TACC_SERVER" "$UC_SERVER" "$NCAR_SERVER"; do
    ssh "$server" 'sudo k3s kubectl apply -f -' < "$REPO_ROOT/deploy/monitoring/monitoring.yaml"
    ssh "$server" 'sudo k3s kubectl apply -f -' < "$REPO_ROOT/workloads/continuum-video/k8s/workload.yaml"
    # Development images use fixed local tags. Restart consumers explicitly so
    # containerd's newly imported digest is used after every rebuild.
    ssh "$server" 'sudo k3s kubectl -n ecocontinuum-monitoring rollout restart daemonset/rapl-exporter'
    ssh "$server" 'sudo k3s kubectl -n ecocontinuum rollout restart deployment/video-analysis deployment/video-transcode deployment/video-gateway'
    ssh "$server" 'sudo k3s kubectl -n ecocontinuum-monitoring rollout status daemonset/rapl-exporter --timeout=240s'
    ssh "$server" 'sudo k3s kubectl -n ecocontinuum rollout status deployment/video-analysis --timeout=240s'
    ssh "$server" 'sudo k3s kubectl -n ecocontinuum rollout status deployment/video-transcode --timeout=240s'
    ssh "$server" 'sudo k3s kubectl -n ecocontinuum rollout status deployment/video-gateway --timeout=240s'
    ssh "$server" 'sudo k3s kubectl -n ecocontinuum-monitoring rollout status deployment/prometheus --timeout=240s'
    ssh "$server" 'sudo k3s kubectl get pods -A -o wide'
done
