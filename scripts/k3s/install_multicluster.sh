#!/usr/bin/env bash
# Install one independent K3s cluster at each leased Chameleon site.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=/dev/null
source "$REPO_ROOT/deploy/k3s/topology.env"

install_server() {
    local host="$1" node_ip="$2" site="$3" schedule_workloads="$4"
    local public_ip="${5:-}"
    local extra_args=""
    if [[ "$schedule_workloads" != "yes" ]]; then
        extra_args="--node-taint ecocontinuum.io/control-plane=true:NoSchedule"
    fi
    if [[ -n "$public_ip" ]]; then
        extra_args="$extra_args --tls-san $public_ip"
    fi
    ssh "$host" "if ! command -v k3s >/dev/null 2>&1; then curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION='$K3S_VERSION' sh -s - server --node-ip '$node_ip' --advertise-address '$node_ip' --disable traefik --disable servicelb --write-kubeconfig-mode 600 --node-label 'ecocontinuum.io/site=$site' $extra_args; fi"
    ssh "$host" "sudo systemctl is-active --quiet k3s"
}

install_agents() {
    local server_host="$1" server_ip="$2" site="$3" agents="$4"
    local token
    token="$(ssh "$server_host" 'sudo cat /var/lib/rancher/k3s/server/node-token')"
    for entry in $agents; do
        local host="${entry%%:*}" node_ip="${entry##*:}"
        if ! ssh "$host" "timeout 5 bash -c '</dev/tcp/$server_ip/6443'"; then
            printf 'K3s API %s:6443 is not reachable from %s. Check the site security group.\n' "$server_ip" "$host" >&2
            return 1
        fi
        ssh "$host" "if ! command -v k3s >/dev/null 2>&1; then curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION='$K3S_VERSION' K3S_URL='https://$server_ip:6443' K3S_TOKEN='$token' sh -s - agent --node-ip '$node_ip' --node-label 'ecocontinuum.io/site=$site'; fi"
        ssh "$host" "sudo systemctl is-active --quiet k3s-agent"
    done
}

install_server "$TACC_SERVER" "$TACC_SERVER_IP" tacc no
install_agents "$TACC_SERVER" "$TACC_SERVER_IP" tacc "$TACC_AGENTS"
install_server "$UC_SERVER" "$UC_SERVER_IP" uc yes
install_agents "$UC_SERVER" "$UC_SERVER_IP" uc "$UC_AGENTS"
install_server "$NCAR_SERVER" "$NCAR_SERVER_IP" ncar yes "$NCAR_SERVER_PUBLIC_IP"
install_agents "$NCAR_SERVER" "$NCAR_SERVER_IP" ncar "$NCAR_AGENTS"

for server in "$TACC_SERVER" "$UC_SERVER" "$NCAR_SERVER"; do
    for _ in {1..30}; do
        if ssh "$server" 'sudo k3s kubectl get nodes --no-headers 2>/dev/null | grep -q .'; then
            break
        fi
        sleep 2
    done
    ssh "$server" 'sudo k3s kubectl wait --for=condition=Ready nodes --all --timeout=180s'
    ssh "$server" 'sudo k3s kubectl get nodes -o wide'
done
