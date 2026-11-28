#!/usr/bin/env bash
# Open only the K3s ports required inside each Chameleon site's private subnet.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=/dev/null
source "$REPO_ROOT/deploy/k3s/topology.env"

TACC_HOSTS=("$TACC_SERVER")
UC_HOSTS=("$UC_SERVER")
NCAR_HOSTS=("$NCAR_SERVER")
for entry in $TACC_AGENTS; do TACC_HOSTS+=("${entry%%:*}"); done
for entry in $UC_AGENTS; do UC_HOSTS+=("${entry%%:*}"); done
for entry in $NCAR_AGENTS; do NCAR_HOSTS+=("${entry%%:*}"); done
K3S_POD_CIDR="10.42.0.0/16"
K3S_SERVICE_CIDR="10.43.0.0/16"

configure_site() {
    local cidr="$1"
    shift
    for host in "$@"; do
        # K3s requires its pod and service networks to be trusted when
        # firewalld remains enabled on the host.
        ssh "$host" "sudo firewall-cmd --permanent --zone=trusted --add-source=$K3S_POD_CIDR"
        ssh "$host" "sudo firewall-cmd --permanent --zone=trusted --add-source=$K3S_SERVICE_CIDR"

        for spec in tcp:6443 udp:8472 tcp:10250 tcp:30080; do
            protocol="${spec%%:*}"
            port="${spec##*:}"
            ssh "$host" "sudo firewall-cmd --permanent --zone=public --add-rich-rule='rule family=ipv4 source address=$cidr port port=$port protocol=$protocol accept'"
        done
        ssh "$host" 'sudo firewall-cmd --reload'
    done
}

configure_site "$TACC_SITE_CIDR" "${TACC_HOSTS[@]}"
configure_site "$UC_SITE_CIDR" "${UC_HOSTS[@]}"
configure_site "$NCAR_SITE_CIDR" "${NCAR_HOSTS[@]}"

# The cross-site controller needs only the NCAR Kubernetes API and workload
# endpoint. Overlay and kubelet ports remain restricted to the NCAR subnet.
for port in 6443 30080; do
    ssh "$NCAR_SERVER" "sudo firewall-cmd --permanent --zone=public --add-rich-rule='rule family=ipv4 source address=$TACC_CONTROLLER_PUBLIC_IP/32 port port=$port protocol=tcp accept'"
done
ssh "$NCAR_SERVER" 'sudo firewall-cmd --reload'

