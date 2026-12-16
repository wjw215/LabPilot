#!/bin/bash
set -eu
cd "$(dirname "$0")"
PY=python3
for candidate in .venv/bin/python ../.venv/bin/python ../globex/.venv/bin/python; do
    if [ -x "$candidate" ]; then PY="$candidate"; break; fi
done
if [ "$(uname)" = Darwin ] && [ ! -f .build/ocr ] && command -v swiftc >/dev/null; then
  mkdir -p .build
  swiftc -module-cache-path "$PWD/.build/cache" labpilot/ocr.swift -o .build/ocr || echo "本机 OCR 不可用，可手动校正"
fi
if [ -d ../globex/.cache/retrieval-models ]; then
  export LAB_MODEL_CACHE="${LAB_MODEL_CACHE:-$PWD/../globex/.cache/retrieval-models}"
fi
exec "$PY" -m labpilot.local.web "$@"
