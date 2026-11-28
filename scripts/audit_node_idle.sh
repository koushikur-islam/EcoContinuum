#!/usr/bin/env bash
# Audit what runs on each node before measuring idle power.
#
# Run from a host with kubectl access to all three site clusters.
# Finding D of reports/pilot-analysis-20261128.md: identical workers idled at
# 1.44x and 2.92x different package power, so idle baselines must be checked
# before they are used to compute incremental energy.
#
# Usage: scripts/audit_node_idle.sh [OUT_DIR]
set -euo pipefail

OUT_DIR="${1:-runs/node-idle-audit-$(date -u +%Y%m%dT%H%M%SZ)}"
mkdir -p "$OUT_DIR"

for SITE in tacc uc ncar; do
  CTX="${SITE}"
  echo "== ${SITE} =="

  # Every non-system pod and the node it runs on.
  kubectl --context "$CTX" get pods -A -o wide \
    --field-selector status.phase=Running \
    > "${OUT_DIR}/${SITE}-running-pods.txt" 2>&1 || true

  # Node-level CPU usage; a quiet node should be near zero.
  kubectl --context "$CTX" top nodes \
    > "${OUT_DIR}/${SITE}-node-usage.txt" 2>&1 || true

  # Per-pod CPU, to attribute any residual load.
  kubectl --context "$CTX" top pods -A --sort-by=cpu \
    > "${OUT_DIR}/${SITE}-pod-usage.txt" 2>&1 || true

  echo "  nodes:"
  sed -n '2,$p' "${OUT_DIR}/${SITE}-node-usage.txt" 2>/dev/null | awk '{printf "    %-22s cpu=%-8s mem=%s\n", $1, $2, $4}'
  echo "  non-kube-system pods:"
  awk 'NR>1 && $1 != "kube-system" {printf "    %-28s %-22s %s\n", $2, $8, $1}' \
    "${OUT_DIR}/${SITE}-running-pods.txt" 2>/dev/null | head -20
done

echo
echo "Audit written to ${OUT_DIR}"
echo "A worker is ready for idle measurement when it runs only kube-system,"
echo "the RAPL exporter, and monitoring pods, and 'top nodes' CPU is near zero."
