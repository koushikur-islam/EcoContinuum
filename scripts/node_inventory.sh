#!/usr/bin/env bash
# Read-only inventory for a Chameleon node. Run as the SSH user.
set -u

section() { printf '\n=== %s ===\n' "$1"; }

section 'Timestamp and host'
date -u '+%Y-%m-%dT%H:%M:%SZ'
hostname
uname -a
if [ -r /etc/os-release ]; then cat /etc/os-release; fi

section 'CPU and memory'
lscpu
free -h

section 'Storage'
df -h /

section 'Tools'
for tool in docker ffmpeg python3 perf ipmi-dcmi nvidia-smi nvidia-ctk; do
    if command -v "$tool" >/dev/null 2>&1; then
        printf '%s: %s\n' "$tool" "$(command -v "$tool")"
    else
        printf '%s: unavailable\n' "$tool"
    fi
done
if command -v docker >/dev/null 2>&1; then docker --version; fi
if command -v python3 >/dev/null 2>&1; then python3 --version; fi
if command -v perf >/dev/null 2>&1; then perf --version 2>&1 || true; fi

section 'GPU'
if command -v nvidia-smi >/dev/null 2>&1; then
    nvidia-smi --query-gpu=name,driver_version,memory.total,power.draw,power.limit --format=csv 2>&1 || true
else
    printf 'nvidia-smi unavailable; GPU capability has not been verified.\n'
fi

section 'Energy counters'
if [ -d /sys/class/powercap ]; then
    for counter in /sys/class/powercap/*/name /sys/class/powercap/*/*/name; do
        if [ -r "$counter" ]; then printf '%s: %s\n' "$counter" "$(cat "$counter")"; fi
    done
else
    printf 'No powercap directory found.\n'
fi
if sudo -n true 2>/dev/null; then
    printf 'Passwordless sudo: available\n'
    if command -v ipmi-dcmi >/dev/null 2>&1; then
        sudo -n timeout 10 ipmi-dcmi --get-system-power-statistics 2>&1 || true
    fi
else
    printf 'Passwordless sudo: unavailable or requires interaction\n'
fi
