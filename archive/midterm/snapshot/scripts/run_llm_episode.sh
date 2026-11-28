#!/usr/bin/env bash
# Run one bounded local Ollama decision while measuring controller RAPL energy.
# Run with sudo on the controller after Ollama is serving the selected model.
set -euo pipefail
export LC_ALL=C

model="qwen2.5:7b-instruct"
state_json=""
output_root="/home/cc/ecocontinuum-results"
timeout_seconds=30

usage() {
  echo "Usage: sudo bash $0 --state-json JSON [--model MODEL] [--timeout-seconds N]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --model) model="$2"; shift 2 ;;
    --state-json) state_json="$2"; shift 2 ;;
    --output-root) output_root="$2"; shift 2 ;;
    --timeout-seconds) timeout_seconds="$2"; shift 2 ;;
    --help) usage; exit 0 ;;
    *) usage; exit 2 ;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "Run this script with sudo." >&2; exit 1; }
[[ -n "$state_json" ]] || { usage; exit 2; }
[[ "$timeout_seconds" =~ ^[1-9][0-9]*$ ]] || { usage; exit 2; }
command -v ollama >/dev/null || { echo "Ollama is not installed." >&2; exit 1; }
curl --fail --silent --show-error http://127.0.0.1:11434/api/tags >/dev/null

run_id="llm-$(date -u +%Y%m%dT%H%M%SZ)"
run_dir="${output_root}/${run_id}"
mkdir -p "$run_dir"

python3 - "$run_dir/request.json" "$model" "$state_json" <<'PY'
import json
import sys

path, model, state_text = sys.argv[1:]
state = json.loads(state_text)
prompt = """You are a constrained carbon-aware scheduler. Return only JSON with two keys:
action: one of stay, cloud, edge
reason_code: one short identifier.
The controller, not you, validates feasibility and executes actions.
Choose from the allowed actions using the supplied state only.
State:\n""" + json.dumps(state, sort_keys=True)
payload = {
    "model": model,
    "prompt": prompt,
    "format": "json",
    "stream": False,
    "keep_alive": "10m",
    "options": {
        "temperature": 0,
        "seed": 42,
        "num_ctx": 2048,
        "num_predict": 96,
    },
}
with open(path, "w", encoding="utf-8") as handle:
    json.dump(payload, handle)
PY

started_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
started_ns="$(date +%s%N)"
perf stat -a -x, -o "$run_dir/rapl.csv" \
  -e power/energy-pkg/,power/energy-ram/ -- \
  curl --fail --silent --show-error --max-time "$timeout_seconds" \
    -H 'Content-Type: application/json' \
    --data-binary "@$run_dir/request.json" \
    http://127.0.0.1:11434/api/generate > "$run_dir/ollama-response.json"
finished_ns="$(date +%s%N)"
finished_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

pkg_joules="$(awk -F, '$3 ~ /power\/energy-pkg/ {gsub(/ /, "", $1); print $1; exit}' "$run_dir/rapl.csv")"
ram_joules="$(awk -F, '$3 ~ /power\/energy-ram/ {gsub(/ /, "", $1); print $1; exit}' "$run_dir/rapl.csv")"
duration_ms="$(( (finished_ns - started_ns) / 1000000 ))"

python3 - "$run_dir/result.json" "$model" "$started_at" "$finished_at" "$duration_ms" \
  "${pkg_joules:-0}" "${ram_joules:-0}" "$run_dir/ollama-response.json" <<'PY'
import json
import sys

path, model, started_at, finished_at, duration_ms, package_joules, ram_joules, response_path = sys.argv[1:]
raw = json.load(open(response_path, encoding="utf-8"))
text = raw.get("response", "")
try:
    decision = json.loads(text)
except json.JSONDecodeError:
    decision = {"action": "stay", "reason_code": "invalid_json"}
if decision.get("action") not in {"stay", "cloud", "edge"}:
    decision = {"action": "stay", "reason_code": "invalid_action"}
result = {
    "model": model,
    "started_at_utc": started_at,
    "finished_at_utc": finished_at,
    "duration_ms": int(duration_ms),
    "package_joules": float(package_joules),
    "ram_joules": float(ram_joules),
    "total_rapl_joules": float(package_joules) + float(ram_joules),
    "decision": decision,
    "prompt_eval_count": raw.get("prompt_eval_count"),
    "eval_count": raw.get("eval_count"),
}
with open(path, "w", encoding="utf-8") as handle:
    json.dump(result, handle, sort_keys=True)
    handle.write("\n")
PY

if [[ -n "${SUDO_USER:-}" ]]; then
  chown -R "$SUDO_USER":"$SUDO_USER" "$run_dir"
fi

cat "$run_dir/result.json"
