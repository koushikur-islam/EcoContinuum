#!/usr/bin/env bash
# Execute one restartable FFmpeg segment and record host RAPL energy.
# This is intentionally a checkpoint-boundary handoff primitive, not live
# migration. Run with sudo on a worker node.
set -euo pipefail
export LC_ALL=C

site=""
job_id=""
segment_index=""
duration_seconds=60
resolution="1920x1080"
threads=12
preset="slow"
image="jrottenberg/ffmpeg:6.1-ubuntu"
output_root="/home/cc/ecocontinuum-results"
checkpoint=""

usage() {
  echo "Usage: sudo bash $0 --site <cloud|edge> --job-id ID --segment-index N [options]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --site) site="$2"; shift 2 ;;
    --job-id) job_id="$2"; shift 2 ;;
    --segment-index) segment_index="$2"; shift 2 ;;
    --duration-seconds) duration_seconds="$2"; shift 2 ;;
    --resolution) resolution="$2"; shift 2 ;;
    --threads) threads="$2"; shift 2 ;;
    --preset) preset="$2"; shift 2 ;;
    --image) image="$2"; shift 2 ;;
    --output-root) output_root="$2"; shift 2 ;;
    --checkpoint) checkpoint="$2"; shift 2 ;;
    --help) usage; exit 0 ;;
    *) usage; exit 2 ;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "Run this script with sudo." >&2; exit 1; }
[[ "$site" =~ ^(cloud|edge)$ ]] || { usage; exit 2; }
[[ -n "$job_id" ]] || { usage; exit 2; }
[[ "$segment_index" =~ ^[0-9]+$ ]] || { usage; exit 2; }
[[ "$duration_seconds" =~ ^[1-9][0-9]*$ ]] || { usage; exit 2; }
[[ "$threads" =~ ^[1-9][0-9]*$ ]] || { usage; exit 2; }
[[ "$resolution" =~ ^[0-9]+x[0-9]+$ ]] || { usage; exit 2; }
[[ -z "$checkpoint" || -f "$checkpoint" ]] || {
  echo "Checkpoint does not exist: $checkpoint" >&2; exit 2;
}

run_dir="${output_root}/${job_id}/segment-${segment_index}-${site}"
mkdir -p "$run_dir"
docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image" >/dev/null

if [[ -n "$checkpoint" ]]; then
  cp "$checkpoint" "$run_dir/input-checkpoint.json"
fi

started_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
started_ns="$(date +%s%N)"
perf stat -a -x, -o "$run_dir/rapl.csv" \
  -e power/energy-pkg/,power/energy-ram/ -- \
  docker run --rm --name "eco-${job_id}-${segment_index}" \
    -v "$run_dir:/out" "$image" \
    -hide_banner -nostdin -loglevel error \
    -f lavfi -i "testsrc2=size=${resolution}:rate=30" \
    -t "$duration_seconds" -an -c:v libx264 -preset "$preset" -threads "$threads" \
    "/out/segment-${segment_index}.mp4"
finished_ns="$(date +%s%N)"
finished_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

checkpoint_path="$run_dir/checkpoint.json"
python3 - "$checkpoint_path" "$job_id" "$segment_index" "$site" "$duration_seconds" <<'PY'
import json
import sys

path, job_id, segment_index, site, duration = sys.argv[1:]
with open(path, "w", encoding="utf-8") as handle:
    json.dump(
        {
            "job_id": job_id,
            "completed_segment": int(segment_index),
            "next_segment": int(segment_index) + 1,
            "site": site,
            "segment_duration_seconds": int(duration),
        },
        handle,
        sort_keys=True,
    )
    handle.write("\n")
PY

pkg_joules="$(awk -F, '$3 ~ /power\/energy-pkg/ {gsub(/ /, "", $1); print $1; exit}' "$run_dir/rapl.csv")"
ram_joules="$(awk -F, '$3 ~ /power\/energy-ram/ {gsub(/ /, "", $1); print $1; exit}' "$run_dir/rapl.csv")"
duration_ms="$(( (finished_ns - started_ns) / 1000000 ))"
image_id="$(docker image inspect --format '{{.Id}}' "$image")"

python3 - "$run_dir/result.json" "$job_id" "$segment_index" "$site" "$started_at" "$finished_at" \
  "$duration_ms" "${pkg_joules:-0}" "${ram_joules:-0}" "$checkpoint_path" "$image" "$image_id" <<'PY'
import json
import sys

(
    path, job_id, segment_index, site, started_at, finished_at,
    duration_ms, package_joules, ram_joules, checkpoint_path, image, image_id,
) = sys.argv[1:]
with open(path, "w", encoding="utf-8") as handle:
    json.dump(
        {
            "job_id": job_id,
            "segment_index": int(segment_index),
            "site": site,
            "started_at_utc": started_at,
            "finished_at_utc": finished_at,
            "duration_ms": int(duration_ms),
            "package_joules": float(package_joules),
            "ram_joules": float(ram_joules),
            "total_rapl_joules": float(package_joules) + float(ram_joules),
            "checkpoint_path": checkpoint_path,
            "image": image,
            "image_id": image_id,
        },
        handle,
        sort_keys=True,
    )
    handle.write("\n")
PY

if [[ -n "${SUDO_USER:-}" ]]; then
  chown -R "$SUDO_USER":"$SUDO_USER" "$run_dir"
fi

cat "$run_dir/result.json"
