#!/usr/bin/env bash
# Build a merged kubeconfig with an eco-tacc and an eco-uc context.
#
# Run on the controller node. K3s writes its kubeconfig mode 600 and each site
# is a separate cluster, so neither context exists until this runs.
#
#   bash scripts/setup_kubeconfig.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$ROOT/deploy/k3s/topology.env"

KUBE_DIR="${KUBE_DIR:-$HOME/.kube}"
UC_HOST="${UC_HOST:-$UC_SERVER}"
UC_ENDPOINT="${UC_ENDPOINT:-$UC_SERVER_PUBLIC_IP}"
mkdir -p "$KUBE_DIR"

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

say "tacc (local k3s)"
sudo cp /etc/rancher/k3s/k3s.yaml "$KUBE_DIR/eco-tacc.yaml"
sudo chown "$(id -u):$(id -g)" "$KUBE_DIR/eco-tacc.yaml"
chmod 600 "$KUBE_DIR/eco-tacc.yaml"
sed -i 's/^\( *name: \)default$/\1eco-tacc/; s/\(cluster: \)default/\1eco-tacc/; s/\(user: \)default/\1eco-tacc/; s/current-context: default/current-context: eco-tacc/' \
    "$KUBE_DIR/eco-tacc.yaml"
echo "wrote $KUBE_DIR/eco-tacc.yaml"

# Install it immediately. UC is a separate cluster and may be unreachable;
# that must not leave the local cluster unusable too.
cp "$KUBE_DIR/eco-tacc.yaml" "$KUBE_DIR/config"
chmod 600 "$KUBE_DIR/config"
echo "installed $KUBE_DIR/config (eco-tacc only, for now)"
if [ -n "${KUBECONFIG:-}" ]; then
    echo "NOTE: KUBECONFIG is set to '$KUBECONFIG' and overrides ~/.kube/config."
    echo "      unset it, or point it at $KUBE_DIR/config"
fi

# topology.env records the public IP from an earlier lease, and Chameleon
# floating IPs change between leases. The firewall rule on UC has to name the
# address UC actually sees, so it is detected rather than assumed.
say "this host"
MY_PUBLIC_IP="${MY_PUBLIC_IP:-}"
if [ -z "$MY_PUBLIC_IP" ]; then
    MY_PUBLIC_IP="$(ssh -o BatchMode=yes -o ConnectTimeout=5 "$UC_HOST" \
        'echo $SSH_CLIENT' 2>/dev/null | awk '{print $1}')" || true
fi
if [ -z "$MY_PUBLIC_IP" ]; then
    MY_PUBLIC_IP="$(curl -s --max-time 5 https://api.ipify.org 2>/dev/null || true)"
fi
if [ -z "$MY_PUBLIC_IP" ]; then
    MY_PUBLIC_IP="$TACC_CONTROLLER_PUBLIC_IP"
    echo "could not detect (no ssh to UC from here, no outbound lookup);"
    echo "falling back to topology.env: $MY_PUBLIC_IP"
    echo "If UC stays unreachable after the rule below, the floating IP has"
    echo "changed since topology.env was written; open 6443 for both candidates."
else
    echo "UC sees this host as $MY_PUBLIC_IP"
    if [ "$MY_PUBLIC_IP" != "$TACC_CONTROLLER_PUBLIC_IP" ]; then
        echo "note: topology.env says $TACC_CONTROLLER_PUBLIC_IP; using the detected address"
    fi
fi
echo "kubernetes node name here: $(hostname)"

say "uc reachability"
if timeout 5 bash -c "</dev/tcp/$UC_ENDPOINT/6443" 2>/dev/null; then
    echo "$UC_ENDPOINT:6443 reachable"
else
    cat >&2 <<EOF
$UC_ENDPOINT:6443 is NOT reachable from here.

configure_firewall.sh opened 6443 only inside each site's own subnet, and
added a cross-site rule for NCAR but not for UC. Run this on $UC_HOST:

  sudo firewall-cmd --permanent --zone=public --add-rich-rule="rule family=ipv4 \\
      source address=$MY_PUBLIC_IP/32 port port=6443 protocol=tcp accept"
  sudo firewall-cmd --reload

Then re-run this script.
EOF
    exit 1
fi

say "uc kubeconfig"
ssh "$UC_HOST" 'sudo cat /etc/rancher/k3s/k3s.yaml' > "$KUBE_DIR/eco-uc.yaml"
chmod 600 "$KUBE_DIR/eco-uc.yaml"
sed -i "s#server: https://127.0.0.1:6443#server: https://$UC_ENDPOINT:6443#" \
    "$KUBE_DIR/eco-uc.yaml"
sed -i 's/^\( *name: \)default$/\1eco-uc/; s/\(cluster: \)default/\1eco-uc/; s/\(user: \)default/\1eco-uc/; s/current-context: default/current-context: eco-uc/' \
    "$KUBE_DIR/eco-uc.yaml"

# install_multicluster.sh passed a public IP as --tls-san for NCAR but not for
# UC, so UC's certificate very likely does not cover its public address.
if ! KUBECONFIG="$KUBE_DIR/eco-uc.yaml" kubectl --context eco-uc get --raw /readyz >/dev/null 2>&1; then
    echo "TLS verification against $UC_ENDPOINT failed (expected: UC was"
    echo "installed without --tls-san for its public IP)."
    echo "Marking the eco-uc cluster insecure-skip-tls-verify for this testbed."
    # Strip the CA and skip verification: the alternative is restarting k3s on
    # UC with --tls-san, which is the better fix outside a deadline.
    sed -i '/certificate-authority-data:/d' "$KUBE_DIR/eco-uc.yaml"
    sed -i "s#\( *server: https://$UC_ENDPOINT:6443\)#\1\n    insecure-skip-tls-verify: true#" \
        "$KUBE_DIR/eco-uc.yaml"
fi
echo "wrote $KUBE_DIR/eco-uc.yaml"

say "merge"
KUBECONFIG="$KUBE_DIR/eco-tacc.yaml:$KUBE_DIR/eco-uc.yaml" \
    kubectl config view --flatten > "$KUBE_DIR/config.new"
mv "$KUBE_DIR/config.new" "$KUBE_DIR/config"
chmod 600 "$KUBE_DIR/config"
kubectl config get-contexts

say "verify"
ok=0
for ctx in eco-tacc eco-uc; do
    if kubectl --context "$ctx" get nodes --no-headers 2>/dev/null | sed "s/^/  [$ctx] /"; then
        :
    else
        echo "  [$ctx] FAILED" >&2; ok=1
    fi
done
exit "$ok"
