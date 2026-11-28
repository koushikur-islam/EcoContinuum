#!/usr/bin/env bash
# Prepare a Chameleon node to run EcoContinuum, then check it.
#
# Run this ON the node, not on a laptop. On eco-tacc-controller it sets up the
# controller and the model; on the client VM it sets up Envoy and the load
# generator. It is safe to re-run.
#
#   curl -fsSL <raw-url>/scripts/remote_bootstrap.sh | bash
# or, with the repo already cloned:
#   bash scripts/remote_bootstrap.sh
set -euo pipefail

REPO="${REPO:-https://github.com/koushikur-islam/EcoContinuum.git}"
BRANCH="${BRANCH:-controller-implementation}"
DIR="${DIR:-$HOME/EcoContinuum}"
MODEL="${MODEL:-qwen2.5:3b}"

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

say "repository"
if [ -d "$DIR/.git" ]; then
    git -C "$DIR" fetch origin "$BRANCH" && git -C "$DIR" checkout "$BRANCH" \
        && git -C "$DIR" pull --ff-only origin "$BRANCH"
else
    git clone --branch "$BRANCH" "$REPO" "$DIR"
fi
cd "$DIR"
echo "at $(git rev-parse --short HEAD) on $(git branch --show-current)"

# Fail loudly rather than part way through pip: a branch without the
# controller code looks like a broken install otherwise.
if [ ! -f artifact/environment/requirements.txt ]; then
    echo
    echo "ERROR: this branch does not contain the controller code." >&2
    echo "  on branch : $(git branch --show-current)" >&2
    echo "  expected  : artifact/environment/requirements.txt" >&2
    echo >&2
    echo "Branches that have it:" >&2
    git branch -r --list 'origin/*' | sed 's/^/    /' >&2
    echo >&2
    echo "Re-run with, for example:" >&2
    echo "    BRANCH=controller-implementation bash scripts/remote_bootstrap.sh" >&2
    exit 1
fi

say "python environment"
python3 -m venv .venv 2>/dev/null || true
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r artifact/environment/requirements.txt
.venv/bin/python -m pip install --quiet kubernetes
.venv/bin/python -c "import ortools, kubernetes; print('ortools', ortools.__version__)"

say "measurement capability on this host"
.venv/bin/python - <<'PY'
import sys
sys.path.insert(0, "src")
from ecocontinuum.energy import discover_domains, read_gpu_watts
domains = [d.name for d in discover_domains() if not d.is_contained]
gpus = read_gpu_watts()
print(f"RAPL domains : {domains or 'NONE - controller energy will not be measured here'}")
print(f"GPUs         : {len(gpus)} {'(' + ', '.join(f'{v:.0f}W' for v in gpus.values()) + ')' if gpus else ''}")
PY

say "model"
if command -v ollama >/dev/null 2>&1; then
    ollama list | grep -q "${MODEL%%:*}" && echo "$MODEL already pulled" || ollama pull "$MODEL"
else
    echo "ollama not installed on this host (expected on the client VM; "
    echo "required on the controller node)"
fi

say "topology"
if [ ! -f config/backends.local.json ]; then
    cp config/backends.example.json config/backends.local.json
    echo "created config/backends.local.json from the example."
    echo "EDIT IT before running: Deployment names, NodePorts, kubeconfig"
    echo "contexts, and initial_replicas."
else
    echo "config/backends.local.json present"
fi

say "next"
cat <<'EOF'
On the controller node:
  source .venv/bin/activate
  python3 scripts/preflight.py \
      --site tacc=http://10.52.0.180:9090 --site uc=http://10.140.81.65:9090 \
      --profiles config/profiles/video-pipeline.seed.json \
      --backends config/backends.local.json \
      --service video-pipeline --threshold 1.0 \
      --ollama http://127.0.0.1:11434 --model qwen2.5:3b

On the client VM, once:
  python3 scripts/bootstrap_envoy.py --backends config/backends.local.json
  envoy -c deploy/envoy/bootstrap.json &

Then, on the controller node:
  bash scripts/run_experiment.sh
EOF
