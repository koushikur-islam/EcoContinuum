#!/usr/bin/env bash
# Verify the energy-measurement boundary on the AMD NCAR worker.
#
# Finding E of reports/pilot-analysis-20261128.md: package RAPL is not
# comparable across AMD and Intel. DCMI gives whole-node power at one boundary
# for every vendor, but it is unverified on eco-worker-ncar. Run this before
# any cross-site energy claim.
#
# Usage: scripts/verify_ncar_power_boundary.sh [HOST]   (default eco-worker-ncar)
set -u
HOST="${1:-eco-worker-ncar}"

echo "== ${HOST}: CPU and platform =="
ssh "$HOST" 'lscpu | grep -E "Model name|Socket|Core\(s\)|Thread"; echo; cat /sys/class/dmi/id/product_name 2>/dev/null'

echo
echo "== RAPL domains exposed =="
ssh "$HOST" 'for d in /sys/class/powercap/intel-rapl:*/; do
  [ -r "$d/name" ] || continue
  printf "%-28s %-12s max_range=%s\n" "$d" "$(cat $d/name)" "$(cat $d/max_energy_range_uj 2>/dev/null)"
done'

echo
echo "== DCMI whole-node power (the vendor-neutral meter) =="
ssh "$HOST" 'sudo -n timeout 15 ipmi-dcmi --get-system-power-statistics 2>&1 || echo "DCMI UNAVAILABLE on this node"'

echo
echo "== DCMI stability: 10 samples at 1 Hz =="
ssh "$HOST" 'for i in $(seq 1 10); do
  sudo -n timeout 5 ipmi-dcmi --get-system-power-statistics 2>/dev/null \
    | awk -F: "/Current Power/ {gsub(/ /,\"\",\$2); print \$2}"
  sleep 1
done' | tr '\n' ' '
echo

echo
echo "DECISION RULE"
echo "  DCMI active and stable  -> use whole-node energy as the primary cross-site"
echo "                             metric; keep RAPL as a within-vendor breakdown."
echo "  DCMI unavailable        -> report NCAR energy separately with its boundary"
echo "                             stated; rest cross-site claims on service time."
