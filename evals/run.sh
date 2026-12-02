#!/usr/bin/env bash
# Run Pipecat Evals from the repo root. `python -m` keeps the root on
# sys.path so scenario `factory:` paths such as eval_support.judge resolve.
#
# For `run`, default to a timestamped artifact directory:
#   recordings/evals/<timestamp>/<scenario>.wav
#   logs/evals/<timestamp>/run.log + <scenario>.eval.log
# Override with EVAL_RECORD_DIR / EVAL_LOGS_DIR, or pass --record-dir /
# --logs-dir yourself.
set -euo pipefail
cd "$(dirname "$0")/.."

args=("$@")
if [ "${1:-}" = "run" ]; then
  stamp=$(date +%Y%m%d-%H%M%S)-$$
  has_audio=false
  has_record_dir=false
  has_logs_dir=false
  for arg in "$@"; do
    case "$arg" in
      --audio|-a) has_audio=true ;;
      --record-dir|--record-dir=*) has_record_dir=true ;;
      --logs-dir|--logs-dir=*) has_logs_dir=true ;;
    esac
  done

  record_dir="${EVAL_RECORD_DIR:-recordings/evals}/$stamp"
  logs_dir="${EVAL_LOGS_DIR:-logs/evals}/$stamp"

  [ "$has_audio" = false ] && args+=(--audio)
  [ "$has_record_dir" = false ] && args+=(--record-dir "$record_dir")
  [ "$has_logs_dir" = false ] && args+=(--logs-dir "$logs_dir")

  mkdir -p "$logs_dir"
  uv run python -m pipecat.evals "${args[@]}" 2>&1 | tee "$logs_dir/run.log"
else
  exec uv run python -m pipecat.evals "${args[@]}"
fi
