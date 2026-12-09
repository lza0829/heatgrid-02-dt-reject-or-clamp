#!/usr/bin/env bash
# 越界时间步听边裁决入口：透传 harness/dt_edge.py 的 status|set|matrix|verify。
# 用法：scripts/dt_edge.sh status
#       scripts/dt_edge.sh set dt_still_emit
#       scripts/dt_edge.sh matrix [--face dt_reject|dt_still_emit] [--json]
#       scripts/dt_edge.sh verify
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-python3}"
export HEATGRID_ROOT="$ROOT"
exec "$PY" -I "$ROOT/harness/dt_edge.py" "$@"
