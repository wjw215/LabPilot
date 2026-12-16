#!/bin/bash
set -eu
cd "$(dirname "$0")"
PY=python3
for candidate in .venv/bin/python ../.venv/bin/python ../globex/.venv/bin/python; do
    if [ -x "$candidate" ]; then PY="$candidate"; break; fi
done
if [ "${1:-}" = "--ablation" ]; then
    shift
    exec "$PY" -m evals.ablation "$@"
fi
if [ -d ../globex/.cache/retrieval-models ]; then
    export LAB_MODEL_CACHE="${LAB_MODEL_CACHE:-$PWD/../globex/.cache/retrieval-models}"
fi
exec "$PY" -m evals.run "$@"
