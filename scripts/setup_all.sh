#!/usr/bin/env bash
# Configure the whole testbed from your laptop, in one command.
#
# Run this ON YOUR MAC, not on a node. The Mac is the only machine with
# routes to every host: the controller cannot reach UC, and UC cannot reach
# TACC's private network. Anything that spans sites has to be driven from
# here.
#
#   bash scripts/setup_all.sh
#
# It is idempotent. Re-run it after any cluster change.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The ssh alias and the Kubernetes node name differ: the node calls itself
# eco-controller, while the laptop reaches it as eco-tacc-controller. Resolve
# the alias by trying, rather than assuming either.
CTRL="${CTRL:-}"
UC="${UC:-eco-worker-uc}"               # ssh alias of the UC control plane
REMOTE_DIR="${REMOTE_DIR:-EcoContinuum}"
WORKERS=(eco-worker-tacc eco-worker-tacc-2 eco-worker-uc eco-worker-uc-2)
UC_ENDPOINT="${UC_ENDPOINT:-192.5.86.242}"

resolve_ctrl() {
    for alias in eco-tacc-controller eco-controller; do
        if ssh -o BatchMode=yes -o ConnectTimeout=8 "$alias" true 2>/dev/null; then
            echo "$alias"; return 0
        fi
    done
    return 1
}

step=0
say() { step=$((step+1)); printf '\n\033[1m[%d] %s\033[0m\n' "$step" "$*"; }
ok()   { printf '   \033[32mok\033[0m   %s\n' "$*"; }
bad()  { printf '   \033[31mFAIL\033[0m %s\n' "$*"; }
note() { printf '        %s\n' "$*"; }

FAILED=0

say "locate the control plane"
if [ -z "$CTRL" ]; then
    CTRL="$(resolve_ctrl)" || {
        bad "no reachable ssh alias among: eco-tacc-controller, eco-controller"
        note "set it explicitly:  CTRL=<alias> bash scripts/setup_all.sh"
        exit 1
    }
fi
ok "control plane via ssh alias '$CTRL'"
note "node name on that host: $(ssh "$CTRL" hostname 2>/dev/null)"

say "ssh reachability from this laptop"
HOSTS=("$CTRL" "$UC")
for w in "${WORKERS[@]}"; do
    case " ${HOSTS[*]} " in *" $w "*) continue;; esac
    HOSTS+=("$w")
done
for h in "${HOSTS[@]}"; do
    if ssh -o BatchMode=yes -o ConnectTimeout=8 "$h" true 2>/dev/null; then
        ok "$h"
    else
        bad "$h unreachable over ssh"; FAILED=1
    fi
done
[ "$FAILED" -eq 1 ] && { echo; echo "Fix ssh access before continuing."; exit 1; }

say "the address UC sees when the controller connects"
MY_IP="$(ssh "$CTRL" 'curl -s --max-time 6 https://api.ipify.org 2>/dev/null' || true)"
CANDIDATES=("$MY_IP" 129.114.109.244 192.5.87.209)
SEEN=()
for ip in "${CANDIDATES[@]}"; do
    [ -n "$ip" ] || continue
    case " ${SEEN[*]:-} " in *" $ip "*) continue;; esac
    SEEN+=("$ip")
done
if [ -n "$MY_IP" ]; then ok "controller reports $MY_IP"
else note "controller has no outbound lookup; allowing known candidates"; fi
note "allowing: ${SEEN[*]}"

say "open UC's API port to the controller"
# configure_firewall.sh scoped 6443 to each site's own subnet and added a
# cross-site rule for NCAR only. Allowing every candidate is cheap and saves
# a round trip when the floating IP has changed between leases.
for ip in "${SEEN[@]}"; do
    ssh "$UC" "sudo firewall-cmd --permanent --zone=public --add-rich-rule=\
'rule family=ipv4 source address=$ip/32 port port=6443 protocol=tcp accept'" \
        >/dev/null 2>&1 && ok "allowed $ip" || note "rule for $ip already present or firewalld absent"
done
ssh "$UC" 'sudo firewall-cmd --reload' >/dev/null 2>&1 && ok "firewalld reloaded"

say "verify the controller can now reach UC's API"
if ssh "$CTRL" "timeout 6 bash -c '</dev/tcp/$UC_ENDPOINT/6443'" 2>/dev/null; then
    ok "$UC_ENDPOINT:6443 reachable from $CTRL"
else
    bad "$UC_ENDPOINT:6443 still unreachable"
    note "The run can still proceed single-site; see the end of this output."
    FAILED=1
fi

say "assemble the kubeconfig on the controller"
# Fetched here rather than on the controller: the controller has no ssh keys
# for UC, so only this laptop can collect both.
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
ssh "$CTRL" 'sudo cat /etc/rancher/k3s/k3s.yaml' > "$TMP/tacc.yaml" 2>/dev/null \
    && ok "fetched TACC kubeconfig" || { bad "could not read TACC kubeconfig"; exit 1; }
ssh "$UC" 'sudo cat /etc/rancher/k3s/k3s.yaml' > "$TMP/uc.yaml" 2>/dev/null \
    && ok "fetched UC kubeconfig" || bad "could not read UC kubeconfig"

python3 - "$TMP" "$UC_ENDPOINT" <<'PY'
import pathlib, re, sys
tmp, uc_endpoint = pathlib.Path(sys.argv[1]), sys.argv[2]

def rename(text, ctx, server=None, insecure=False):
    text = re.sub(r'(?m)^(\s*)name: default$', rf'\1name: {ctx}', text)
    text = text.replace('cluster: default', f'cluster: {ctx}')
    text = text.replace('user: default', f'user: {ctx}')
    text = text.replace('current-context: default', f'current-context: {ctx}')
    if server:
        text = text.replace('server: https://127.0.0.1:6443', f'server: https://{server}:6443')
    if insecure:
        # UC was installed without --tls-san for its public address, so the
        # certificate does not cover it. Skipping verification is acceptable
        # on a private testbed; the clean fix is restarting k3s with the SAN.
        text = re.sub(r'(?m)^\s*certificate-authority-data:.*\n', '', text)
        text = text.replace(f'server: https://{server}:6443',
                            f'server: https://{server}:6443\n    insecure-skip-tls-verify: true')
    return text

(tmp / "tacc.out").write_text(rename((tmp / "tacc.yaml").read_text(), "eco-tacc"))
uc = tmp / "uc.yaml"
if uc.exists() and uc.stat().st_size:
    (tmp / "uc.out").write_text(
        rename(uc.read_text(), "eco-uc", server=uc_endpoint, insecure=True))
print("rewrote contexts")
PY

scp -q "$TMP/tacc.out" "$CTRL:/tmp/eco-tacc.yaml"
if [ -s "$TMP/uc.out" ]; then
    scp -q "$TMP/uc.out" "$CTRL:/tmp/eco-uc.yaml"
    # --raw is required: without it `config view` redacts the client
    # certificate to DATA+OMITTED, and kubectl then falls back to prompting
    # for a username instead of failing.
    ssh "$CTRL" 'mkdir -p ~/.kube && KUBECONFIG=/tmp/eco-tacc.yaml:/tmp/eco-uc.yaml \
        kubectl config view --flatten --raw > ~/.kube/config && chmod 600 ~/.kube/config \
        && rm -f /tmp/eco-tacc.yaml /tmp/eco-uc.yaml'
else
    ssh "$CTRL" 'mkdir -p ~/.kube && cp /tmp/eco-tacc.yaml ~/.kube/config \
        && chmod 600 ~/.kube/config && rm -f /tmp/eco-tacc.yaml'
fi
# A redacted merge yields a config that prompts for a password at the first
# call, which is slow and confusing to diagnose. Check here instead.
if ssh "$CTRL" 'grep -q "DATA+OMITTED\|REDACTED" ~/.kube/config' 2>/dev/null; then
    bad "~/.kube/config has redacted credentials and will not authenticate"
    note "this build of kubectl needs --raw on 'config view'"
    exit 1
fi
ok "installed ~/.kube/config on $CTRL (credentials intact)"
ssh "$CTRL" 'export KUBECONFIG=$HOME/.kube/config; timeout 20 kubectl config get-contexts' 2>/dev/null | sed 's/^/        /'

say "cluster reachability through kubectl"
for ctx in eco-tacc eco-uc; do
    out="$(ssh -o ConnectTimeout=8 "$CTRL" \
        "export KUBECONFIG=\$HOME/.kube/config; timeout 25 kubectl --context $ctx \
         --request-timeout=20s get nodes --no-headers" 2>/dev/null)"
    if [ -n "$out" ]; then
        ok "$ctx"; echo "$out" | sed 's/^/        /'
    else
        bad "$ctx not usable"; [ "$ctx" = eco-uc ] && FAILED=1
    fi
done

say "retire the unpinned deployments"
# These predate node pinning and still hold a replica each. Left running they
# compete for CPU with the pinned pods and distort every energy number.
ssh "$CTRL" "export KUBECONFIG=\$HOME/.kube/config; timeout 30 kubectl --context eco-tacc \
    --request-timeout=25s -n ecocontinuum scale deploy \
    video-gateway video-analysis video-transcode --replicas=0" 2>/dev/null \
    && ok "scaled to 0 (kept, not deleted)" || note "not present, nothing to do"

say "apply the node-pinned manifests"
ssh "$CTRL" "cd $REMOTE_DIR && export KUBECONFIG=\$HOME/.kube/config && \
    timeout 60 kubectl --context eco-tacc --request-timeout=50s \
    apply -f deploy/k3s/generated/tacc-workload.json" 2>&1 \
    | sed 's/^/        /'
if [ "$FAILED" -eq 0 ]; then
    ssh "$CTRL" "cd $REMOTE_DIR && export KUBECONFIG=\$HOME/.kube/config && \
        timeout 60 kubectl --context eco-uc --request-timeout=50s \
        apply -f deploy/k3s/generated/uc-workload.json" 2>&1 \
        | sed 's/^/        /'
fi

say "image present on every worker (imagePullPolicy: Never)"
for h in "${WORKERS[@]}"; do
    n="$(ssh "$h" "sudo k3s ctr images ls -q 2>/dev/null | grep -c video-pipeline" 2>/dev/null || echo 0)"
    [ "${n:-0}" -gt 0 ] && ok "$h has the image" || { bad "$h MISSING video-pipeline:0.1.0"; FAILED=1; }
done

say "next"
if [ "$FAILED" -eq 0 ]; then
    cat <<EOF
Everything is in place. On $CTRL:

  cd $REMOTE_DIR && export KUBECONFIG=\$HOME/.kube/config
  .venv/bin/python scripts/preflight.py \\
      --site tacc=http://10.52.0.180:9090 --site uc=http://$UC_ENDPOINT:9090 \\
      --profiles config/profiles/video-pipeline.seed.json \\
      --backends config/backends.local.json \\
      --service video-pipeline --threshold 1.0 \\
      --ollama http://127.0.0.1:11434 --model qwen2.5:3b
EOF
else
    cat <<EOF
Some checks failed above. A single-site run is still a valid experiment:
decision time, recovery time and the carbon ledger all work with scale-out
alone, and only re-placement needs both sites. To run TACC-only, drop the
--site uc=... argument and keep only the TACC entries in
config/backends.local.json.
EOF
fi
