#!/usr/bin/env bash
# 02-dt 整笔核验：拒出/交出两档换面对调、幅度不翻脸、冷启贴边、
# 邻签槽不串、ASan 访存矩阵含越界夹具且干净。退出码 0 即全条互证通过。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-python3}"
export HEATGRID_ROOT="$ROOT"
exec "$PY" -I "$ROOT/harness/dt_edge.py" verify
