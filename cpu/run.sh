#!/usr/bin/env bash
set -euo pipefail
base=$(cd "$(dirname "$0")" && pwd)
if [[ ! -x "$base/.runtime/venv/bin/python" || ! -x "$base/.runtime/ab-cpu" || ! -f "$base/.runtime/features.so" ]]; then
  bash "$base/setup.sh"
fi
export PYTHONDONTWRITEBYTECODE=1
exec "$base/.runtime/venv/bin/python" -Bu "$base/train.py" "$@"
