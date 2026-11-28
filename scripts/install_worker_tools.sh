#!/usr/bin/env bash
# Install baseline worker tools on Ubuntu; run locally on the target node.
set -euo pipefail
if ! command -v apt-get >/dev/null 2>&1; then
    echo 'This setup script requires an apt-based Ubuntu image.' >&2
    exit 1
fi
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
sudo -n --preserve-env=DEBIAN_FRONTEND,NEEDRESTART_MODE apt-get update
sudo -n --preserve-env=DEBIAN_FRONTEND,NEEDRESTART_MODE apt-get install -y --no-install-recommends \
    docker.io ffmpeg freeipmi-tools linux-tools-common "linux-tools-$(uname -r)" \
    python3-venv curl jq git
printf '\nInstalled tools. Verify them using scripts/check_node_tools.sh.\n'
