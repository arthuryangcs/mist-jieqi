#!/usr/bin/env bash
# One launcher per host. Keep the standalone runner and its directories separate.
set -euo pipefail
base=$(cd "$(dirname "$0")" && pwd)
if [[ ! -x "$base/.runtime/venv/bin/python" || ! -x "$base/.runtime/ab-cpu" || ! -f "$base/.runtime/features.so" ]]; then
  bash "$base/setup.sh"
fi
export PYTHONDONTWRITEBYTECODE=1
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-1}"
export OPENBLAS_NUM_THREADS="${OPENBLAS_NUM_THREADS:-1}"
python="$base/.runtime/venv/bin/python"
if [[ ${1:-} == --local ]]; then
  n=${2:?number of local processes required}
  shift 2
  if [[ $(uname) == Darwin ]]; then export GLOO_SOCKET_IFNAME="${GLOO_SOCKET_IFNAME:-lo0}"
  else export GLOO_SOCKET_IFNAME="${GLOO_SOCKET_IFNAME:-lo}"; fi
  exec "$python" -Bu "$base/local_cluster.py" "$n" "$@"
fi
if [[ ${1:-} == --help ]]; then exec "$python" -Bu "$base/cluster.py" --help; fi
export MASTER_ADDR="${MASTER_ADDR:?set MASTER_ADDR to the private IP of node 0}"
export MASTER_PORT="${MASTER_PORT:-29500}"
export WORLD_SIZE="${NODES:?set NODES to the number of hosts}"
export RANK="${NODE_RANK:?set NODE_RANK to 0, 1, ...}"
# No agent, scheduler, shared filesystem or external service is required.
exec "$python" -Bu "$base/cluster.py" "$@"
