#!/usr/bin/env bash
set -uo pipefail
# 基准场单场访存巡检（ASan + LSan），供 harness.suite.asan_view 调用。
# 契约：成功时 stdout 打印 ASAN_CLEAN=1 并退出 0；发现真实 ASan/LSan 报告时
# 打印 ASAN_CLEAN=0 并退出非零。
#
# 本容器的用户态 libasan 运行时存在与被测程序无关的环境性启动/退出抖动
# （空程序也会偶发 SIGSEGV 且无 ASan 报告），故对“无报告的信号死亡”做有限
# 重试；一旦日志出现真实 AddressSanitizer/LeakSanitizer 诊断立即判失败。
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN="$ROOT/build/asan/heat_solve"
OUT="$ROOT/data/runs/out_asan.csv"
LOG="$ROOT/data/runs/asan.log"
TRYDIR="$ROOT/data/runs/asan_attempts"
MAX_TRY="${ASAN_MAX_TRY:-8}"
mkdir -p "$ROOT/data/runs" "$TRYDIR"

if [[ ! -x "$BIN" ]]; then
  echo "ASAN_CLEAN=0 missing asan binary: $BIN"
  exit 2
fi

CAP="$(tr -d '[:space:]' < "$ROOT/data/fixtures/err_cap.txt")"
DIRTY_RE='ERROR: AddressSanitizer|heap-buffer-overflow|use-after-free|LeakSanitizer|stack-buffer-overflow|global-buffer-overflow|AddressSanitizer:DEADLYSIGNAL'

for ((attempt=1; attempt<=MAX_TRY; attempt++)); do
  try_log="$TRYDIR/base.try${attempt}.log"
  rm -f "$OUT"
  set +e
  ASAN_OPTIONS="detect_leaks=1:halt_on_error=1:symbolize=0" \
    timeout 120 "$BIN" \
    "$ROOT/data/fixtures/grid_spec.txt" \
    "$ROOT/data/fixtures/boundary.txt" \
    "$ROOT/data/fixtures/sources.txt" \
    "$ROOT/data/fixtures/reference.csv" \
    "$OUT" "$CAP" >"$try_log" 2>&1
  code=$?
  set +e

  if grep -Eiq "$DIRTY_RE" "$try_log"; then
    cp "$try_log" "$LOG"
    echo "ASAN_CLEAN=0 real-ASan-report attempt=$attempt"
    grep -Ein "$DIRTY_RE" "$try_log" | head -20
    exit 1
  fi

  # 基准场合法且参考齐备：正常结局为 rc=0 且 OK=1；rc=1（帽外）也算求解器
  # 正常返回，沿用旧脚本语义；信号死亡(>=128)/超时(124) 且无报告 → 抖动重试。
  if [[ "$code" -eq 0 || "$code" -eq 1 ]]; then
    cp "$try_log" "$LOG"
    echo "ASAN_CLEAN=1 attempts=$attempt rc=$code"
    exit 0
  fi
  echo "asan base attempt=$attempt rc=$code runtime-flake-or-error; retrying" >&2
done

cp "$try_log" "$LOG" 2>/dev/null || true
echo "ASAN_CLEAN=0 exhausted-$MAX_TRY attempts last_rc=$code"
exit 1
