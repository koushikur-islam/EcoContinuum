#!/usr/bin/env bash
# Run a reproducible synthetic video-transcoding trial in Docker with host energy sampling.
set -euo pipefail

site=""
duration_seconds=300
resolution="1280x720"
threads=8
preset="medium"
image="jrottenberg/ffmpeg:6.1-ubuntu"
output_root="/home/cc/ecocontinuum-results"
sample_interval_seconds=5

usage() {
  echo "Usage: sudo bash $0 --site <cloud|edge> [--duration-seconds N] [--resolution WxH] [--threads N] [--preset NAME]"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --site) site="$2"; shift 2 ;;
    --duration-seconds) duration_seconds="$2"; shift 2 ;;
    --resolution) resolution="$2"; shift 2 ;;
    --threads) threads="$2"; shift 2 ;;
    --preset) preset="$2"; shift 2 ;;
    --image) image="$2"; shift 2 ;;
    --output-root) output_root="$2"; shift 2 ;;
    --sample-interval-seconds) sample_interval_seconds="$2"; shift 2 ;;
    --help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "Run this script with sudo." >&2; exit 1; }
[[ "$site" =~ ^(cloud|edge)$ ]] || { usage >&2; exit 2; }
[[ "$duration_seconds" =~ ^[1-9][0-9]*$ ]] || { echo "Duration must be a positive integer." >&2; exit 2; }
[[ "$threads" =~ ^[1-9][0-9]*$ ]] || { echo "Threads must be a positive integer." >&2; exit 2; }
[[ "$resolution" =~ ^[0-9]+x[0-9]+$ ]] || { echo "Resolution must look like 1280x720." >&2; exit 2; }
[[ "$sample_interval_seconds" =~ ^[1-9][0-9]*$ ]] || { echo "Sample interval must be a positive integer." >&2; exit 2; }

run_id="video-${site}-$(date -u +%Y%m%dT%H%M%SZ)"
run_dir="${output_root}/${run_id}"
mkdir -p "$run_dir"

docker pull "$image" > "${run_dir}/image-pull.log" 2>&1

{
  echo "run_id=${run_id}"
  echo "site=${site}"
  echo "started_at_utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "image=${image}"
  echo "image_id=$(docker image inspect --format '{{.Id}}' "$image")"
  echo "source=synthetic testsrc2"
  echo "duration_seconds=${duration_seconds}"
  echo "resolution=${resolution}"
  echo "encoder=libx264"
  echo "preset=${preset}"
  echo "threads=${threads}"
  uname -a
  lscpu
} > "${run_dir}/metadata.txt"

echo "timestamp_utc,current_power_watts,average_power_watts" > "${run_dir}/dcmi.csv"
sample_dcmi() {
  local snapshot current average timestamp
  timestamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  snapshot="$(ipmi-dcmi --get-system-power-statistics 2>&1 || true)"
  current="$(awk -F: '/^Current Power/ {gsub(/[^0-9.]/, "", $2); print $2}' <<<"$snapshot")"
  average="$(awk -F: '/^Average Power/ {gsub(/[^0-9.]/, "", $2); print $2}' <<<"$snapshot")"
  printf '%s,%s,%s\n' "$timestamp" "${current:-NA}" "${average:-NA}" >> "${run_dir}/dcmi.csv"
}

(
  while true; do
    sample_dcmi
    sleep "$sample_interval_seconds"
  done
) &
sampler_pid=$!

cleanup() {
  kill "$sampler_pid" 2>/dev/null || true
  wait "$sampler_pid" 2>/dev/null || true
}
trap cleanup EXIT

date -u +%Y-%m-%dT%H:%M:%SZ > "${run_dir}/started_at_utc.txt"
perf stat -a -x, -o "${run_dir}/rapl.csv" \
  -e power/energy-pkg/,power/energy-ram/ -- \
  docker run --rm --name "${run_id}" -v "${run_dir}:/out" "$image" \
    -hide_banner -nostdin -loglevel error \
    -f lavfi -i "testsrc2=size=${resolution}:rate=30" \
    -t "$duration_seconds" -an -c:v libx264 -preset "$preset" -threads "$threads" \
    /out/transcoded.mp4
date -u +%Y-%m-%dT%H:%M:%SZ > "${run_dir}/finished_at_utc.txt"

if [[ -n "${SUDO_USER:-}" ]]; then
  chown -R "$SUDO_USER":"$SUDO_USER" "$run_dir"
fi

echo "Saved video trial to ${run_dir}"
