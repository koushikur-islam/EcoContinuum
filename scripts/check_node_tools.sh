#!/usr/bin/env bash
# Basic, read-only readiness checks; energy samples are host-wide.
set -u
printf 'UTC: '; date -u '+%Y-%m-%dT%H:%M:%SZ'
printf 'Host: '; hostname
printf 'Kernel: '; uname -r
printf '\nDocker daemon:\n'
sudo -n docker info --format 'server={{.ServerVersion}}' 2>&1 || true
printf '\nFFmpeg:\n'
if command -v ffmpeg >/dev/null 2>&1; then ffmpeg -version | head -n 1; else echo 'unavailable'; fi
printf '\nRAPL energy counters (microjoules):\n'
sudo -n sh -c 'for f in /sys/class/powercap/intel-rapl:*/energy_uj; do if [ -r "$f" ]; then printf "%s: " "$f"; cat "$f"; fi; done' 2>&1 || true
printf '\nDCMI power:\n'
sudo -n timeout 10 ipmi-dcmi --get-system-power-statistics 2>&1 || true
printf '\nPerf wrapper:\n'
perf --version 2>&1 || true
printf '\nInstalled perf binaries:\n'
find /usr/lib/linux-tools \( -type f -o -type l \) -name perf -print 2>/dev/null || true
printf '\nGPU:\n'
if command -v nvidia-smi >/dev/null 2>&1; then nvidia-smi --query-gpu=index,name,driver_version,power.draw,power.limit --format=csv 2>&1 || true; else echo 'not installed'; fi
