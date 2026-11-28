#!/usr/bin/env bash
# Create an isolated environment for the EcoContinuum artifact.
# Run from the repository root:  bash artifact/environment/setup.sh
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r artifact/environment/requirements.txt
.venv/bin/python -m pip install -e .
echo
echo "Environment ready. Activate with:  source .venv/bin/activate"
.venv/bin/python -c "import ortools; print('ortools', ortools.__version__)"
