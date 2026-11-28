#!/usr/bin/env bash
# Single-site setup. Run this ON eco-controller. Nothing leaves the node.
#
#   bash scripts/setup_single_site.sh
#
# Everything cross-site is skipped: no second kubeconfig, no firewall rule,
# no TLS workaround, no Envoy, no client VM. The controller still detects
# violations, gates the LLM, solves with CP-SAT and scales replicas across
# both TACC workers, which is every metric except cross-site re-placement.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
SITE="${SITE:-tacc}"
SERVICE="${SERVICE:-video-pipeline}"
THRESHOLD="${THRESHOLD:-1.0}"
NS="${NS:-ecocontinuum}"
PY=".venv/bin/python"

step=0
say() { step=$((step+1)); printf '\n\033[1m[%d] %s\033[0m\n' "$step" "$*"; }
ok()  { printf '   \033[32mok\033[0m   %s\n' "$*"; }
bad() { printf '   \033[31mFAIL\033[0m %s\n' "$*"; }
note() { printf '        %s\n' "$*"; }
FAILED=0

say "kubeconfig (local cluster only)"
mkdir -p "$HOME/.kube"
sudo cp /etc/rancher/k3s/k3s.yaml "$HOME/.kube/config"
sudo chown "$(id -u):$(id -g)" "$HOME/.kube/config"
chmod 600 "$HOME/.kube/config"
export KUBECONFIG="$HOME/.kube/config"
# k3s names its context "default"; the generated topology refers to it as
# eco-tacc, and the Kubernetes client raises rather than guessing. Renaming
# the context keeps the single-site and two-site setups using one naming
# scheme. rename-context also moves current-context with it.
CTX="${CTX:-eco-tacc}"
if ! kubectl config get-contexts -o name 2>/dev/null | grep -qx "$CTX"; then
    kubectl config rename-context default "$CTX" >/dev/null 2>&1 \
        && ok "renamed context default -> $CTX" \
        || bad "could not rename the kubeconfig context to $CTX"
else
    ok "context $CTX present"
fi
# k3s ships kubectl as a wrapper that reads the root-owned k3s.yaml unless
# KUBECONFIG names another file, so it is exported here and by every script
# that follows.
if grep -q "DATA+OMITTED" "$HOME/.kube/config"; then
    bad "credentials redacted"; exit 1
fi
if timeout 20 kubectl --request-timeout=15s get nodes --no-headers 2>/dev/null | sed 's/^/        /'; then
    ok "cluster reachable"
else
    bad "cannot reach the local cluster"; exit 1
fi

say "expose Prometheus on the node"
# The controller runs as a host process, so a ClusterIP Service is
# unreachable to it. Worker RAPL energy, and therefore service carbon, comes
# from here.
if timeout 20 kubectl --request-timeout=15s -n ecocontinuum-monitoring patch svc prometheus \
    -p '{"spec":{"type":"NodePort","ports":[{"name":"web","port":9090,"targetPort":"web","nodePort":30090}]}}' \
    >/dev/null 2>&1; then
    ok "prometheus on NodePort 30090"
else
    bad "could not expose prometheus; worker energy will be missing"
fi
PROM="http://10.52.0.180:30090"
if timeout 15 curl -s -o /dev/null -w '%{http_code}' "$PROM/api/v1/query?query=up" 2>/dev/null \
    | grep -q 200; then
    ok "$PROM reachable"
else
    bad "$PROM not answering yet (it may need a few seconds)"
fi

say "retire the unpinned deployments"
timeout 30 kubectl --request-timeout=25s -n "$NS" scale deploy \
    video-gateway video-analysis video-transcode --replicas=0 2>/dev/null \
    && ok "scaled to 0 (kept, not deleted)" || ok "not present"

say "generate single-site manifests and topology"
$PY scripts/generate_manifests.py \
    --profiles config/profiles/video-pipeline.seed.json \
    --only-site "$SITE" --service "$SERVICE" 2>&1 | sed 's/^/        /'

say "apply"
timeout 60 kubectl --request-timeout=50s apply \
    -f "deploy/k3s/generated/${SITE}-workload.json" 2>&1 | sed 's/^/        /'

say "state"
timeout 20 kubectl --request-timeout=15s -n "$NS" get deploy,svc 2>/dev/null \
    | grep -E "video-pipeline|NAME" | sed 's/^/        /'

say "smoke test one replica end to end"
# Nothing downstream is meaningful if a single pod cannot serve a request.
FIRST="$($PY - <<'PY'
import json, pathlib
t = json.loads(pathlib.Path("config/backends.local.json").read_text())
print(t["deployments"][0]["name"])
PY
)"
timeout 30 kubectl --request-timeout=25s -n "$NS" scale deploy "$FIRST" --replicas=1 >/dev/null 2>&1
if timeout 180 kubectl -n "$NS" rollout status deploy "$FIRST" --timeout=170s 2>&1 | sed 's/^/        /'; then
    NODE_IP="$(timeout 15 kubectl get node -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}' 2>/dev/null)"
    if [ -z "$NODE_IP" ]; then
        bad "could not read any node InternalIP; cannot reach the NodePort"
        FAILED=1
    fi
    for _ in $(seq 1 30); do
        eps="$(timeout 10 kubectl --request-timeout=8s -n "$NS" get endpoints "$SERVICE" \
               -o jsonpath='{.subsets[*].addresses[*].ip}' 2>/dev/null)"
        [ -n "$eps" ] && break
        sleep 1
    done
    if [ -z "${eps:-}" ]; then
        bad "Service $SERVICE still has no endpoints after 30s"
        note "check: kubectl -n $NS get pods -o wide"
        FAILED=1
    fi
    note "endpoints: ${eps:-none}"

    code=""; secs=""
    for attempt in 1 2 3; do
        read -r code secs < <(timeout 60 curl -s -o /dev/null \
            -w '%{http_code} %{time_total}' -X POST \
            -H 'Content-Type: application/json' \
            -d '{"service_id":"video-pipeline","clip_seconds":3,"analysis_frames":12,"preset":"veryfast"}' \
            "http://${NODE_IP}:30200/process" 2>/dev/null)
        [ "$code" = "200" ] && break
        [ "$attempt" -lt 3 ] && sleep 3
    done
    if [ "$code" = "000" ]; then
        bad "no connection to http://${NODE_IP:-<empty>}:30200/process"
        note "check: kubectl -n $NS get endpoints $SERVICE"
        note "an empty ENDPOINTS column means no ready pod carries the label"
        FAILED=1
    elif [ "$code" != "200" ]; then
        bad "POST http://${NODE_IP}:30200/process returned '${code:-no response}' after ${secs:-?}s"
        FAILED=1
    elif awk "BEGIN{exit !($secs > ${THRESHOLD:-1.0})}"; then
        # A single request to an idle pod must be far under the intent. If it
        # is not, the pod is starved and the run will be all timeouts, which
        # a bare status check would not have caught.
        bad "POST /process took ${secs}s on an idle pod; the intent is ${THRESHOLD:-1.0}s"
        note "an idle pod must be well under the intent, or every state"
        note "violates and the controller can never record a recovery."
        note "check the work parameters and the Deployment's CPU limits."
        FAILED=1
    else
        ok "POST http://${NODE_IP}:30200/process -> 200 in ${secs}s"
    fi
else
    bad "the replica never became Ready"; FAILED=1
fi

say "next"
if [ "$FAILED" -eq 0 ]; then
cat <<EOF
Ready to measure. Two terminals on this node:

  A)  export KUBECONFIG=\$HOME/.kube/config
      $PY scripts/run_loadgen.py \\
          --url http://${NODE_IP:-10.52.0.180}:30200/process \\
          --service $SERVICE --linear 1 12 6 100 --label ramp-1

  B)  export KUBECONFIG=\$HOME/.kube/config
      $PY scripts/run_ecocontinuum.py --gate coverage \\
          --service $SERVICE --threshold 1.0 \\
          --site tacc=http://10.52.0.180:30090 \\
          --profiles config/profiles/video-pipeline.seed.json \\
          --backends config/backends.local.json \\
          --duration 600 --label coverage-1

Then repeat B with --gate always --label always-1, and compare:

  $PY scripts/analyze_recovery_runs.py runs/*coverage-1* runs/*always-1*
EOF
else
    echo "Fix the failures above first."
fi
