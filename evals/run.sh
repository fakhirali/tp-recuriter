#!/usr/bin/env bash
# Run Pipecat Evals from the repo root. `python -m` keeps the root on
# sys.path so scenario `factory:` paths such as eval_support.judge resolve.
set -euo pipefail
cd "$(dirname "$0")/.."
exec uv run python -m pipecat.evals "$@"
