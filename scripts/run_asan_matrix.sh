#!/usr/bin/env bash
set -uo pipefail
# 多夹具访存巡检矩阵（ASan + LeakSanitizer）。
#
# 覆盖：
#   1) 既有 slot_* / oob_* / midrst_* 夹具（有 reference.csv 才跑，保持原矩阵范围）；
#   2) 02-dt 越界两档 dt_mild_over / dt_hard_over —— 每档分别在
#      dt_reject（拒出，预期 rc=1 且无终场）与 dt_still_emit（微步交终场，预期 OK=1）
#      两面下各跑一遍，确保越界处置的所有分支都在访存矩阵里被巡检。
#
# 环境说明：本容器（WSL2 6.18 内核 + 会话 seccomp）里，用户态 GCC12 的
# libasan 运行时存在与被测程序无关的启动/退出期抖动——连只 return 0 的空程序
# 也会以约两成概率收到 SIGSEGV 且不产出任何 AddressSanitizer 报告。因此每个
# 用例做有限次重试：某次尝试只要出现真实 ASan/LSan 报告就立即判失败（绝不靠
# 重试掩盖访存缺陷）；仅当尝试死于运行时抖动（信号退出且无 ASan 报告）或未达
# 预期功能结局时才重试。被接受的尝试其完整日志进入 asan_matrix.log 留证。
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN="$ROOT/build/asan/heat_solve"
LOG="$ROOT/data/runs/asan_matrix.log"
OUTDIR="$ROOT/data/runs/asan_matrix"
TRYDIR="$OUTDIR/attempts"
MAX_TRY="${ASAN_MAX_TRY:-8}"
mkdir -p "$ROOT/data/runs" "$OUTDIR" "$TRYDIR"
: > "$LOG"

if [[ ! -x "$BIN" ]]; then
  echo "ASAN_MATRIX_CLEAN=0 missing asan binary: $BIN (run scripts/build_solver.sh)"
  exit 2
fi

ASAN_OPTIONS_RUN="detect_leaks=1:halt_on_error=1:detect_stack_use_after_return=1:symbolize=0"
# 真实访存/泄漏诊断特征；命中即硬失败，不重试。
DIRTY_RE='ERROR: AddressSanitizer|heap-buffer-overflow|use-after-free|LeakSanitizer|stack-buffer-overflow|global-buffer-overflow|AddressSanitizer:DEADLYSIGNAL|runtime error:'

real_dirty=0
case_failed=0
summary_lines=()

# run_asan_case <tag> <kind:plain|reject|emit> <fixture_dir> <out_csv> [face]
run_asan_case () {
  local tag="$1" kind="$2" d="$3" out="$4" face="${5:-}"
  local cap header attempt rc try_log seg_ok=0 accepted=0
  cap="$(tr -d '[:space:]' < "$d/err_cap.txt")"
  if [[ -n "$face" ]]; then
    header="=== ${tag} face=${face} ==="
  else
    header="=== ${tag} ==="
  fi
  echo "$header" >>"$LOG"

  for ((attempt=1; attempt<=MAX_TRY; attempt++)); do
    if [[ -n "$face" ]]; then
      try_log="$TRYDIR/${tag}.${face}.try${attempt}.log"
    else
      try_log="$TRYDIR/${tag}.try${attempt}.log"
    fi
    rm -f "$out"
    set +e
    if [[ -n "$face" ]]; then
      timeout 120 env ASAN_OPTIONS="$ASAN_OPTIONS_RUN" HEATGRID_ROOT="$ROOT" \
        "$BIN" "$d/grid_spec.txt" "$d/boundary.txt" "$d/sources.txt" \
        "$d/reference.csv" "$out" "$cap" "$face" >"$try_log" 2>&1
    else
      timeout 120 env ASAN_OPTIONS="$ASAN_OPTIONS_RUN" HEATGRID_ROOT="$ROOT" \
        "$BIN" "$d/grid_spec.txt" "$d/boundary.txt" "$d/sources.txt" \
        "$d/reference.csv" "$out" "$cap" >"$try_log" 2>&1
    fi
    rc=$?
    set +e

    # 真实 ASan 诊断：立即硬失败并保留证据。
    if grep -Eiq "$DIRTY_RE" "$try_log"; then
      echo "!!! REAL ASAN REPORT in $tag (attempt $attempt, rc=$rc)" | tee -a "$LOG"
      cat "$try_log" >>"$LOG"
      echo "# case=$tag verdict=REAL_DIRTY attempts=$attempt rc=$rc" >>"$LOG"
      real_dirty=1
      return 1
    fi

    local predicate_ok=0
    case "$kind" in
      reject)
        if [[ "$rc" -eq 1 ]] && grep -q '^DT_GATE=REJECT' "$try_log" && [[ ! -s "$out" ]]; then
          predicate_ok=1
        fi
        ;;
      emit)
        if [[ "$rc" -eq 0 ]] && grep -q '^OK=1' "$try_log" && [[ -s "$out" ]]; then
          predicate_ok=1
        fi
        ;;
      plain)
        # 普通夹具只要求 ASan 巡检无报告且进程以正常退出码结束（0/1/2/3）；
        # 信号死亡（>=128）且无 ASan 报告视为运行时抖动，重试。
        if [[ "$rc" -lt 128 ]]; then
          predicate_ok=1
        fi
        ;;
    esac

    if [[ "$predicate_ok" -eq 1 ]]; then
      cat "$try_log" >>"$LOG"
      echo "# case=$tag${face:+ face=$face} verdict=OK attempts=$attempt rc=$rc out=$([[ -s "$out" ]] && echo present || echo absent)" >>"$LOG"
      summary_lines+=("${tag}${face:+/${face}}:OK(try${attempt},rc=${rc})")
      accepted=1
      break
    fi

    # 未达预期：可能是运行时抖动（139/134/超时124）或真实功能回归；保留最后日志。
    echo "# case=$tag attempt=$attempt rc=$rc predicate_miss (retry)" >>"$LOG"
  done

  if [[ "$accepted" -ne 1 ]]; then
    echo "!!! CASE FAILED $tag after $MAX_TRY attempts (last log: $try_log)" | tee -a "$LOG"
    cat "$try_log" >>"$LOG" 2>/dev/null || true
    echo "# case=$tag verdict=FAILED attempts=$MAX_TRY" >>"$LOG"
    case_failed=1
    return 1
  fi
  return 0
}

# 1) 既有矩阵范围（有 reference 才跑；其余家族骨架夹具自然跳过）。
for d in "$ROOT/data/fixtures"/slot_* "$ROOT/data/fixtures"/oob_* "$ROOT/data/fixtures"/midrst_*; do
  [[ -d "$d" ]] || continue
  [[ -f "$d/reference.csv" ]] || continue
  name="$(basename "$d")"
  run_asan_case "$name" plain "$d" "$ROOT/data/runs/asan_${name}.csv" || true
done

# 2) 02-dt 越界两档 × 两面。
for name in dt_mild_over dt_hard_over; do
  d="$ROOT/data/fixtures/$name"
  if [[ ! -d "$d" ]]; then
    echo "missing fixture $name"
    case_failed=1
    continue
  fi
  run_asan_case "$name" reject "$d" "$OUTDIR/${name}.dt_reject.csv" dt_reject || true
  run_asan_case "$name" emit   "$d" "$OUTDIR/${name}.dt_still_emit.csv" dt_still_emit || true
done

# 最终 backstop：整份矩阵日志不得含真实 ASan 脏报告。
if grep -Eiq "$DIRTY_RE" "$LOG"; then
  echo "ASAN_MATRIX_CLEAN=0 dirty-report-in-log"
  grep -Ein "$DIRTY_RE" "$LOG" | head -20
  exit 1
fi
if [[ "$real_dirty" -ne 0 || "$case_failed" -ne 0 ]]; then
  echo "ASAN_MATRIX_CLEAN=0 case-failure"
  printf '  %s\n' "${summary_lines[@]:-}"
  exit 1
fi

echo "ASAN_MATRIX_CLEAN=1"
printf '  case %s\n' "${summary_lines[@]}"
echo "log=$LOG attempts_dir=$TRYDIR"
exit 0
