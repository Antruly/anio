#!/usr/bin/env bash
# Reproducible Linux io_uring vs epoll benchmark harness (pure AnLang drivers).
#
# Usage: bench/run_uring.sh [--quick|--full] [options]
#   --quick                 small counts, finishes in seconds (default)
#   --full                  timer 100k, op 100k, TCP 1/16 conns x 64B/4KiB x 200
#   --reps N                repetitions per row
#   --anl-mode MODE         native (default) | interpreter | both
#   --no-pin                do not pin harness/children to one CPU
#   --timeout SEC           per-process timeout (default quick 120, full 600)
#   --results-dir DIR       output directory (default bench/results)
#   --tag NAME              filename tag after the date (default hostname)
#   --min-throughput-ratio R  gate: minimum io_uring/epoll throughput (0.97)
#   --max-latency-ratio R   gate: maximum io_uring/epoll p50/p99 ratio (1.05)
#   --max-rss-ratio R       gate: maximum io_uring/epoll max RSS ratio (off)
#   --no-build              reuse existing drivers under bench/build/uring
#   -h, --help              show help
#
# Results are written to <results-dir>/linux-<yyyy-mm-dd>-<tag>.json and .md.
# Rows run each AnLang driver with ANIO_BACKEND=epoll or io_uring. When
# io_uring is unavailable (including ANIO_IO_URING_DISABLE=1) or a requested
# io_uring loop falls back to epoll, io_uring rows are marked status "skip"
# with an explicit SKIP/fallback marker and the epoll rows still run. Exceeding
# a gate threshold prints the measured values and exits non-zero.

set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
ORIG_ARGS="$*"

MODE="quick"
REPS=""
ANL_MODE="native"
NO_PIN="0"
TIMEOUT="0"
RESULTS_DIR="${SCRIPT_DIR}/results"
TAG=""
MIN_TPUT_RATIO="0.97"
MAX_LAT_RATIO="1.05"
MAX_RSS_RATIO="0.0"
NO_BUILD="0"

usage() {
  sed -n '2,28p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --quick)
      MODE="quick"
      shift
      ;;
    --full)
      MODE="full"
      shift
      ;;
    --reps|--anl-mode|--timeout|--results-dir|--tag|--min-throughput-ratio|--max-latency-ratio|--max-rss-ratio)
      if [ $# -lt 2 ]; then
        echo "bench/run_uring.sh: $1 requires a value" >&2
        exit 2
      fi
      case "$1" in
        --reps) REPS="$2" ;;
        --anl-mode) ANL_MODE="$2" ;;
        --timeout) TIMEOUT="$2" ;;
        --results-dir) RESULTS_DIR="$2" ;;
        --tag) TAG="$2" ;;
        --min-throughput-ratio) MIN_TPUT_RATIO="$2" ;;
        --max-latency-ratio) MAX_LAT_RATIO="$2" ;;
        --max-rss-ratio) MAX_RSS_RATIO="$2" ;;
      esac
      shift 2
      ;;
    --no-pin)
      NO_PIN="1"
      shift
      ;;
    --no-build)
      NO_BUILD="1"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "bench/run_uring.sh: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "$ANL_MODE" in
  native|interpreter|both) ;;
  *)
    echo "bench/run_uring.sh: invalid --anl-mode: $ANL_MODE (use native|interpreter|both)" >&2
    exit 2
    ;;
esac
if [ -n "$REPS" ]; then
  case "$REPS" in
    ''|*[!0-9]*)
      echo "bench/run_uring.sh: --reps must be a non-negative integer" >&2
      exit 2
      ;;
  esac
fi

ANLANG_ROOT="${ANLANG_ROOT:-$HOME/AnLangCode}"
ANLANG="${ANLANG_ROOT}/build/anlangc"
STDLIB="${ANLANG_ROOT}/anlang/lib"
BUILD_DIR="${SCRIPT_DIR}/build/uring"
STATUS_FILE="${BUILD_DIR}/build_status.tsv"
META_FILE="${BUILD_DIR}/meta.tsv"
mkdir -p "$BUILD_DIR" "$RESULTS_DIR"
: > "$STATUS_FILE"
: > "$META_FILE"
if [ -d "$STDLIB" ]; then
  if [ -n "${ANLANG_INCLUDE_PATH:-}" ]; then
    ANLANG_INCLUDE_PATH="${STDLIB}:${ANLANG_INCLUDE_PATH}"
  else
    ANLANG_INCLUDE_PATH="${STDLIB}"
  fi
fi
export ANLANG_INCLUDE_PATH="${ANLANG_INCLUDE_PATH:-}"

sanitize() {
  printf '%s' "$1" | tr '\n\t\r' '   ' | sed 's/   */ /g; s/^ //; s/ $//'
}

record_status() {
  local impl="$1" workload="$2" st="$3" path="$4" reason="${5:-}"
  printf '%s\t%s\t%s\t%s\t%s\n' \
    "$impl" "$workload" "$st" "$path" "$(sanitize "$reason")" >> "$STATUS_FILE"
}

meta() {
  printf '%s\t%s\n' "$1" "$(sanitize "$2")" >> "$META_FILE"
}

ANLANG_VERSION=""
if [ -x "$ANLANG" ]; then
  ANLANG_VERSION="$("$ANLANG" --version 2>/dev/null | head -n 1 || true)"
fi

declare -A SRC OUTPUT NAME
SRC[timer]="${SCRIPT_DIR}/anl/anio_timer_bench.anl"
SRC[tcp]="${SCRIPT_DIR}/anl/anio_tcp_echo.anl"
SRC[op]="${SCRIPT_DIR}/anl/anio_op_bench.anl"
SRC[probe]="${SCRIPT_DIR}/anl/anio_uring_probe.anl"
OUTPUT[timer]="${BUILD_DIR}/anio_timer_bench"
OUTPUT[tcp]="${BUILD_DIR}/anio_tcp_echo"
OUTPUT[op]="${BUILD_DIR}/anio_op_bench"
OUTPUT[probe]="${BUILD_DIR}/anio_uring_probe"

for workload in timer tcp op probe; do
  src="${SRC[$workload]}"
  out="${OUTPUT[$workload]}"
  log="${BUILD_DIR}/build_${workload}.log"
  if [ ! -f "$src" ]; then
    record_status native "$workload" failed "" "missing AnLang driver source: $src"
    record_status interpreter "$workload" failed "" "missing AnLang driver source: $src"
    continue
  fi
  record_status interpreter "$workload" ok "$src" ""
  if [ ! -x "$ANLANG" ] || [ ! -d "$STDLIB" ]; then
    record_status native "$workload" failed "" \
      "anlangc missing at $ANLANG or stdlib missing at $STDLIB"
    continue
  fi
  if [ "$NO_BUILD" = "1" ]; then
    if [ -x "$out" ]; then
      record_status native "$workload" ok "$out" ""
    else
      record_status native "$workload" failed "$out" "missing prebuilt driver: $out"
    fi
    continue
  fi
  rm -f "$out"
  if "$ANLANG" build "$src" -O2 -o "$out" >"$log" 2>&1 && [ -x "$out" ]; then
    record_status native "$workload" ok "$out" ""
  else
    record_status native "$workload" failed "$out" "$(tail -n 5 "$log" 2>/dev/null || echo build failed)"
  fi
done

meta mode "$MODE"
meta repo "$ROOT"
meta command "bench/run_uring.sh ${ORIG_ARGS}"
meta anlang_bin "$ANLANG"
meta stdlib "$STDLIB"
meta anlang_root "$ANLANG_ROOT"
meta anlangc_path "$ANLANG"
meta anlangc_version "$ANLANG_VERSION"
meta flags_anio "anlangc build -O2 (emits clang -O2)"

RUNNER_ARGS=(
  --mode "$MODE"
  --anl-mode "$ANL_MODE"
  --status-file "$STATUS_FILE"
  --meta-file "$META_FILE"
  --results-dir "$RESULTS_DIR"
  --min-throughput-ratio "$MIN_TPUT_RATIO"
  --max-latency-ratio "$MAX_LAT_RATIO"
  --max-rss-ratio "$MAX_RSS_RATIO"
)
if [ -n "$REPS" ]; then
  RUNNER_ARGS+=(--reps "$REPS")
fi
if [ -n "$TAG" ]; then
  RUNNER_ARGS+=(--tag "$TAG")
fi
if [ "$NO_PIN" = "1" ]; then
  RUNNER_ARGS+=(--no-pin)
fi
if [ "$TIMEOUT" != "0" ]; then
  RUNNER_ARGS+=(--timeout "$TIMEOUT")
fi

echo "bench/run_uring.sh: mode=$MODE anl_mode=$ANL_MODE build_dir=$BUILD_DIR" >&2
python3 "${SCRIPT_DIR}/uring_runner.py" "${RUNNER_ARGS[@]}"
