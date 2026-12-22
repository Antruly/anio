#!/usr/bin/env bash
# Reproducible anio benchmark harness against libuv and Asio.
#
# Usage: bench/run.sh [--quick|--full] [options]
#   --quick            small counts, finishes in well under 2 minutes (default)
#   --full             full matrix (100k timers, 10k cancels, TCP/UDP
#                      1/64/256 conns x 64B/4KiB, 1k DNS burst, RSS cells;
#                      5 repetitions per row by default)
#   --matrix           Phase 1/2 acceptance matrix (same full counts, mode
#                      labeled "matrix", 5 repetitions per row by default)
#   --reps N           override repetitions per row
#   --anl-mode MODE    native (default) | interpreter | both
#   --no-pin           do not pin the harness/children to one CPU
#   --timeout SEC      per-process timeout in seconds (default quick 120,
#                      full 600)
#   --results-dir DIR  write result JSON/Markdown into DIR (default
#                      bench/results)
#   -h, --help         show help
#
# Builds bench/anl drivers with the project's anlangc and bench/ref drivers
# with the same compiler and -O2 -DNDEBUG flags. Missing reference libraries
# are bootstrapped into bench/.deps/ (gitignored) from system packages or the
# pinned tarballs; if a reference still cannot be built, its rows are recorded
# as failed with a reason and anio rows still run. Results are written to
# bench/results/<yyyy-mm-dd>-<host>.json and .md.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
ORIG_ARGS="$*"

MODE="quick"
MODE_EXPLICIT="0"
REPS=""
ANL_MODE="native"
NO_PIN="0"
TIMEOUT="0"
RESULTS_DIR_ARG=""

usage() {
  sed -n '2,25p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --quick)
      MODE="quick"
      MODE_EXPLICIT="1"
      shift
      ;;
    --full)
      MODE="full"
      MODE_EXPLICIT="1"
      shift
      ;;
    --matrix)
      MODE="matrix"
      MODE_EXPLICIT="1"
      shift
      ;;
    --reps)
      if [ $# -lt 2 ]; then
        echo "bench/run.sh: --reps requires a value" >&2
        exit 2
      fi
      REPS="$2"
      shift 2
      ;;
    --anl-mode)
      if [ $# -lt 2 ]; then
        echo "bench/run.sh: --anl-mode requires a value" >&2
        exit 2
      fi
      ANL_MODE="$2"
      shift 2
      ;;
    --no-pin)
      NO_PIN="1"
      shift
      ;;
    --timeout)
      if [ $# -lt 2 ]; then
        echo "bench/run.sh: --timeout requires a value" >&2
        exit 2
      fi
      TIMEOUT="$2"
      shift 2
      ;;
    --results-dir)
      if [ $# -lt 2 ] || [ -z "$2" ]; then
        echo "bench/run.sh: --results-dir requires a value" >&2
        exit 2
      fi
      RESULTS_DIR_ARG="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "bench/run.sh: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done
[ "$MODE_EXPLICIT" = "1" ] || MODE="quick"
case "$ANL_MODE" in
  native|interpreter|both) ;;
  *)
    echo "bench/run.sh: invalid --anl-mode: $ANL_MODE (use native|interpreter|both)" >&2
    exit 2
    ;;
esac
if [ -n "$REPS" ]; then
  case "$REPS" in
    ''|*[!0-9]*)
      echo "bench/run.sh: --reps must be a non-negative integer" >&2
      exit 2
      ;;
  esac
fi

ANLANG_ROOT="${ANLANG_ROOT:-$HOME/AnLangCode}"
ANLANG="${ANLANG_ROOT}/build/anlangc"
STDLIB="${ANLANG_ROOT}/anlang/lib"
BUILD_DIR="${SCRIPT_DIR}/build"
DEPS_DIR="${SCRIPT_DIR}/.deps"
RESULTS_DIR="${RESULTS_DIR_ARG:-${SCRIPT_DIR}/results}"
STATUS_FILE="${BUILD_DIR}/build_status.tsv"
META_FILE="${BUILD_DIR}/meta.tsv"
mkdir -p "$BUILD_DIR" "$DEPS_DIR" "$RESULTS_DIR"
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

download_archive() {
  local out="$1"
  shift
  local url
  for url in "$@"; do
    rm -f "${out}.tmp"
    if curl -fsSL --retry 2 --connect-timeout 15 --max-time 180 \
        -o "${out}.tmp" "$url" 2>/dev/null; then
      if tar -tzf "${out}.tmp" >/dev/null 2>&1; then
        mv "${out}.tmp" "$out"
        return 0
      fi
      rm -f "${out}.tmp"
    fi
  done
  return 1
}

uv_version_from_header() {
  local hdr="$1"
  if [ ! -f "$hdr" ]; then
    echo "unknown"
    return
  fi
  local maj min pat
  maj="$(awk '$1 == "#define" && $2 == "UV_VERSION_MAJOR" { print $3; exit }' "$hdr")"
  min="$(awk '$1 == "#define" && $2 == "UV_VERSION_MINOR" { print $3; exit }' "$hdr")"
  pat="$(awk '$1 == "#define" && $2 == "UV_VERSION_PATCH" { print $3; exit }' "$hdr")"
  if [ -n "$maj" ] && [ -n "$min" ] && [ -n "$pat" ]; then
    echo "${maj}.${min}.${pat}"
  else
    echo "unknown"
  fi
}

CC_BIN="${CC:-}"
if [ -z "$CC_BIN" ]; then
  CC_BIN="$(command -v clang || command -v cc || true)"
fi
CXX_BIN="${CXX:-}"
if [ -z "$CXX_BIN" ]; then
  CXX_BIN="$(command -v clang++ || command -v c++ || true)"
fi
if [ -z "$CC_BIN" ] || [ -z "$CXX_BIN" ]; then
  echo "bench/run.sh: no C/C++ compiler found (set CC/CXX)" >&2
  exit 1
fi
CC_VERSION="$("$CC_BIN" --version 2>/dev/null | head -n 1 || true)"
CXX_VERSION="$("$CXX_BIN" --version 2>/dev/null | head -n 1 || true)"
ANLANG_VERSION=""
if [ -x "$ANLANG" ]; then
  ANLANG_VERSION="$("$ANLANG" --version 2>/dev/null | head -n 1 || true)"
fi

REF_CFLAGS="-O2 -DNDEBUG"
REF_CXXFLAGS="-std=c++17 -O2 -DNDEBUG"
ANIO_FLAGS="anlangc build -O2 (emits clang -O2)"

LIBUV_STATUS="failed"
LIBUV_REASON=""
LIBUV_VERSION="unknown"
LIBUV_SOURCE="unknown"
LIBUV_TAG="unknown"
LIBUV_COMMIT="unknown"
LIBUV_CFLAGS=""
LIBUV_LIBS=""

ensure_libuv() {
  if command -v pkg-config >/dev/null 2>&1 && pkg-config --exists libuv 2>/dev/null; then
    LIBUV_VERSION="$(pkg-config --modversion libuv 2>/dev/null || echo unknown)"
    LIBUV_TAG="system-${LIBUV_VERSION}"
    LIBUV_COMMIT="system-package-${LIBUV_VERSION}"
    LIBUV_SOURCE="system pkg-config libuv"
    LIBUV_CFLAGS="$(pkg-config --cflags libuv 2>/dev/null || true)"
    LIBUV_LIBS="$(pkg-config --libs libuv 2>/dev/null || echo -luv) -lpthread -ldl -lrt -lm"
    LIBUV_STATUS="ok"
    return 0
  fi
  if [ -f /usr/include/uv.h ] && ldconfig -p 2>/dev/null | grep -q 'libuv\.so'; then
    LIBUV_VERSION="$(uv_version_from_header /usr/include/uv/version.h)"
    LIBUV_TAG="system-${LIBUV_VERSION}"
    LIBUV_COMMIT="system-package-${LIBUV_VERSION}"
    LIBUV_SOURCE="system /usr/include/uv.h + libuv"
    LIBUV_CFLAGS=""
    LIBUV_LIBS="-luv -lpthread -ldl -lrt -lm"
    LIBUV_STATUS="ok"
    return 0
  fi

  local tag src build lib hdr
  for tag in v1.51.0 v1.48.0; do
    src="${DEPS_DIR}/libuv-${tag}"
    build="${src}/build"
    if [ -f "${src}/include/uv.h" ] && [ -f "${build}/libuv.a" ]; then
      LIBUV_VERSION="$(uv_version_from_header "${src}/include/uv/version.h")"
      LIBUV_TAG="$tag"
      case "$tag" in
        v1.51.0) LIBUV_COMMIT="5152db2cbfeb5582e9c27c5ea1dba2cd9e10759b" ;;
        v1.48.0) LIBUV_COMMIT="e9f29cb984231524e3931aa0ae2c5dae1a32884e" ;;
        *) LIBUV_COMMIT="unknown" ;;
      esac
      LIBUV_SOURCE="bench/.deps/libuv-${tag}"
      LIBUV_CFLAGS="-I${src}/include"
      LIBUV_LIBS="${build}/libuv.a -lpthread -ldl -lrt -lm"
      LIBUV_STATUS="ok"
      return 0
    fi
  done

  local archive log
  for tag in v1.51.0 v1.48.0; do
    src="${DEPS_DIR}/libuv-${tag}"
    build="${src}/build"
    archive="${DEPS_DIR}/archives/libuv-${tag}.tar.gz"
    log="${BUILD_DIR}/bootstrap_libuv.log"
    mkdir -p "${DEPS_DIR}/archives"
    if [ ! -f "${src}/include/uv.h" ]; then
      if ! download_archive "$archive" \
          "https://gh-proxy.com/https://github.com/libuv/libuv/archive/refs/tags/${tag}.tar.gz" \
          "https://github.com/libuv/libuv/archive/refs/tags/${tag}.tar.gz"; then
        LIBUV_REASON="libuv ${tag} download failed (gh-proxy and direct GitHub unreachable)"
        continue
      fi
      rm -rf "$src"
      mkdir -p "$src"
      if ! tar -xzf "$archive" -C "$src" --strip-components=1 --no-same-owner >/dev/null 2>&1; then
        LIBUV_REASON="libuv ${tag} archive extraction failed"
        rm -rf "$src"
        continue
      fi
    fi
    if [ ! -f "${build}/libuv.a" ]; then
      local gen_args=()
      if command -v ninja >/dev/null 2>&1; then
        gen_args=(-G Ninja)
      fi
      if ! cmake -S "$src" -B "$build" "${gen_args[@]}" \
          -DCMAKE_BUILD_TYPE=Release \
          -DCMAKE_C_COMPILER="$CC_BIN" \
          -DCMAKE_C_FLAGS="$REF_CFLAGS" \
          -DLIBUV_BUILD_TESTS=OFF \
          -DLIBUV_BUILD_BENCH=OFF \
          -DBUILD_TESTING=OFF >"$log" 2>&1; then
        LIBUV_REASON="libuv ${tag} cmake configure failed: $(tail -n 3 "$log")"
        continue
      fi
      if ! cmake --build "$build" -j "$(nproc 2>/dev/null || echo 2)" >>"$log" 2>&1; then
        LIBUV_REASON="libuv ${tag} build failed: $(tail -n 3 "$log")"
        continue
      fi
    fi
    lib="$(find "$build" -maxdepth 3 -name 'libuv.a' -type f 2>/dev/null | head -n 1)"
    if [ -n "$lib" ] && [ -f "${src}/include/uv.h" ]; then
      LIBUV_VERSION="$(uv_version_from_header "${src}/include/uv/version.h")"
      LIBUV_TAG="$tag"
      case "$tag" in
        v1.51.0) LIBUV_COMMIT="5152db2cbfeb5582e9c27c5ea1dba2cd9e10759b" ;;
        v1.48.0) LIBUV_COMMIT="e9f29cb984231524e3931aa0ae2c5dae1a32884e" ;;
        *) LIBUV_COMMIT="unknown" ;;
      esac
      LIBUV_SOURCE="bench/.deps/libuv-${tag}"
      LIBUV_CFLAGS="-I${src}/include"
      LIBUV_LIBS="${lib} -lpthread -ldl -lrt -lm"
      LIBUV_STATUS="ok"
      return 0
    fi
    LIBUV_REASON="libuv ${tag} build produced no libuv.a"
  done
  return 1
}

ASIO_STATUS="failed"
ASIO_REASON=""
ASIO_VERSION="unknown"
ASIO_SOURCE="unknown"
ASIO_TAG="unknown"
ASIO_COMMIT="unknown"
ASIO_INC=""
ASIO_DEFINE=""

ensure_asio() {
  if [ -f /usr/include/asio.hpp ]; then
    ASIO_VERSION="system"
    ASIO_TAG="system"
    ASIO_COMMIT="system-package"
    ASIO_SOURCE="system /usr/include/asio.hpp"
    ASIO_INC="/usr/include"
    ASIO_DEFINE="-DASIO_STANDALONE"
    ASIO_STATUS="ok"
    return 0
  fi
  if [ -f /usr/include/boost/asio.hpp ]; then
    ASIO_VERSION="boost-system"
    ASIO_TAG="boost-system"
    ASIO_COMMIT="system-package-boost-asio"
    ASIO_SOURCE="system /usr/include/boost/asio.hpp"
    ASIO_INC="/usr/include"
    ASIO_DEFINE="-DANIO_USE_BOOST_ASIO"
    ASIO_STATUS="ok"
    return 0
  fi

  local tag src inc archive
  for tag in asio-1-30-2 asio-1-28-0; do
    src="${DEPS_DIR}/${tag}"
    inc="${src}/asio/include"
    if [ -f "${inc}/asio.hpp" ]; then
      ASIO_VERSION="$tag"
      ASIO_TAG="$tag"
      case "$tag" in
        asio-1-30-2) ASIO_COMMIT="12e0ce9e0500bf0f247dbd1ae894272656456079" ;;
        asio-1-28-0) ASIO_COMMIT="c465349fa5cd91a64bb369f5131ceacab2c0c1c3" ;;
        *) ASIO_COMMIT="unknown" ;;
      esac
      ASIO_SOURCE="bench/.deps/${tag}"
      ASIO_INC="$inc"
      ASIO_DEFINE="-DASIO_STANDALONE"
      ASIO_STATUS="ok"
      return 0
    fi
  done

  for tag in asio-1-30-2 asio-1-28-0; do
    src="${DEPS_DIR}/${tag}"
    inc="${src}/asio/include"
    archive="${DEPS_DIR}/archives/${tag}.tar.gz"
    mkdir -p "${DEPS_DIR}/archives"
    if [ ! -f "${inc}/asio.hpp" ]; then
      if ! download_archive "$archive" \
          "https://gh-proxy.com/https://github.com/chriskohlhoff/asio/archive/refs/tags/${tag}.tar.gz" \
          "https://github.com/chriskohlhoff/asio/archive/refs/tags/${tag}.tar.gz"; then
        ASIO_REASON="Asio ${tag} download failed (gh-proxy and direct GitHub unreachable)"
        continue
      fi
      rm -rf "$src"
      mkdir -p "$src"
      if ! tar -xzf "$archive" -C "$src" --strip-components=1 --no-same-owner >/dev/null 2>&1; then
        ASIO_REASON="Asio ${tag} archive extraction failed"
        rm -rf "$src"
        continue
      fi
    fi
    if [ -f "${inc}/asio.hpp" ]; then
      ASIO_VERSION="$tag"
      ASIO_TAG="$tag"
      case "$tag" in
        asio-1-30-2) ASIO_COMMIT="12e0ce9e0500bf0f247dbd1ae894272656456079" ;;
        asio-1-28-0) ASIO_COMMIT="c465349fa5cd91a64bb369f5131ceacab2c0c1c3" ;;
        *) ASIO_COMMIT="unknown" ;;
      esac
      ASIO_SOURCE="bench/.deps/${tag}"
      ASIO_INC="$inc"
      ASIO_DEFINE="-DASIO_STANDALONE"
      ASIO_STATUS="ok"
      return 0
    fi
    ASIO_REASON="Asio ${tag} archive missing asio/include/asio.hpp"
  done
  return 1
}

ensure_libuv || true
ensure_asio || true
if [ "$LIBUV_STATUS" != "ok" ] && [ -z "$LIBUV_REASON" ]; then
  LIBUV_REASON="libuv unavailable"
fi
if [ "$ASIO_STATUS" != "ok" ] && [ -z "$ASIO_REASON" ]; then
  ASIO_REASON="Asio unavailable"
fi

# Build AnLang drivers.
ANL_WORKLOADS=(timer timer_cancel timer_repeat tcp pipeline file udp dns dns_cache)
declare -A ANL_SRC
ANL_SRC[timer]="${SCRIPT_DIR}/anl/anio_timer_bench.anl"
ANL_SRC[timer_cancel]="${SCRIPT_DIR}/anl/anio_timer_cancel_bench.anl"
ANL_SRC[timer_repeat]="${SCRIPT_DIR}/anl/anio_timer_repeat_bench.anl"
ANL_SRC[tcp]="${SCRIPT_DIR}/anl/anio_tcp_echo.anl"
ANL_SRC[pipeline]="${SCRIPT_DIR}/anl/anio_pipeline_echo.anl"
ANL_SRC[file]="${SCRIPT_DIR}/anl/anio_file_bench.anl"
ANL_SRC[udp]="${SCRIPT_DIR}/anl/anio_udp_echo.anl"
ANL_SRC[dns]="${SCRIPT_DIR}/anl/anio_dns_burst.anl"
ANL_SRC[dns_cache]="${SCRIPT_DIR}/anl/anio_dns_cache_bench.anl"
declare -A ANL_OUT
ANL_OUT[timer]="anio_timer_bench"
ANL_OUT[timer_cancel]="anio_timer_cancel_bench"
ANL_OUT[timer_repeat]="anio_timer_repeat_bench"
ANL_OUT[tcp]="anio_tcp_echo"
ANL_OUT[pipeline]="anio_pipeline_echo"
ANL_OUT[file]="anio_file_bench"
ANL_OUT[udp]="anio_udp_echo"
ANL_OUT[dns]="anio_dns_burst"
ANL_OUT[dns_cache]="anio_dns_cache_bench"
if [ -x "$ANLANG" ] && [ -d "$STDLIB" ]; then
  for workload in "${ANL_WORKLOADS[@]}"; do
    src="${ANL_SRC[$workload]}"
    out="${BUILD_DIR}/${ANL_OUT[$workload]}"
    log="${BUILD_DIR}/build_anio_${workload}.log"
    if [ ! -f "$src" ]; then
      record_status anio-native "$workload" failed "" "missing AnLang driver source: $src"
      record_status anio-interp "$workload" failed "" "missing AnLang driver source: $src"
      continue
    fi
    up_to_date="0"
    if [ "${ANIO_BENCH_REBUILD:-0}" != "1" ] && [ -x "$out" ] && \
       [ ! "$src" -nt "$out" ] && \
       [ -z "$(find "$ROOT/src" -maxdepth 1 -name '*.anl' -newer "$out" -print -quit 2>/dev/null)" ]; then
      up_to_date="1"
    fi
    if [ "$up_to_date" = "1" ]; then
      record_status anio-native "$workload" ok "$out" ""
    else
      rm -f "$out"
      if "$ANLANG" build "$src" -O2 -o "$out" >"$log" 2>&1 && [ -x "$out" ]; then
        record_status anio-native "$workload" ok "$out" ""
      else
        record_status anio-native "$workload" failed "$out" "$(tail -n 5 "$log")"
      fi
    fi
    record_status anio-interp "$workload" ok "$src" ""
  done
else
  reason="anlangc missing at $ANLANG or stdlib missing at $STDLIB"
  for workload in "${ANL_WORKLOADS[@]}"; do
    record_status anio-native "$workload" failed "" "$reason"
    record_status anio-interp "$workload" failed "" "$reason"
  done
fi

compile_ref() {
  local impl="$1" workload="$2" out="$3" log="$4"
  shift 4
  rm -f "$out"
  if "$@" >"$log" 2>&1 && [ -x "$out" ]; then
    record_status "$impl" "$workload" ok "$out" ""
  elif [ -f "$log" ]; then
    record_status "$impl" "$workload" failed "$out" "$(tail -n 5 "$log")"
  else
    record_status "$impl" "$workload" failed "$out" "compile failed"
  fi
}

if [ "$LIBUV_STATUS" = "ok" ]; then
  compile_ref libuv timer "${BUILD_DIR}/uv_timer_bench" "${BUILD_DIR}/compile_uv_timer.log" \
    "$CC_BIN" $REF_CFLAGS $LIBUV_CFLAGS \
    "${SCRIPT_DIR}/ref/uv_timer_bench.c" $LIBUV_LIBS \
    -o "${BUILD_DIR}/uv_timer_bench"
  compile_ref libuv timer_cancel "${BUILD_DIR}/uv_timer_cancel" "${BUILD_DIR}/compile_uv_timer_cancel.log" \
    "$CC_BIN" $REF_CFLAGS $LIBUV_CFLAGS \
    "${SCRIPT_DIR}/ref/uv_timer_cancel.c" $LIBUV_LIBS \
    -o "${BUILD_DIR}/uv_timer_cancel"
  compile_ref libuv tcp "${BUILD_DIR}/uv_tcp_echo" "${BUILD_DIR}/compile_uv_tcp.log" \
    "$CC_BIN" $REF_CFLAGS $LIBUV_CFLAGS \
    "${SCRIPT_DIR}/ref/uv_tcp_echo.c" $LIBUV_LIBS \
    -o "${BUILD_DIR}/uv_tcp_echo"
  compile_ref libuv udp "${BUILD_DIR}/uv_udp_echo" "${BUILD_DIR}/compile_uv_udp.log" \
    "$CC_BIN" $REF_CFLAGS $LIBUV_CFLAGS \
    "${SCRIPT_DIR}/ref/uv_udp_echo.c" $LIBUV_LIBS \
    -o "${BUILD_DIR}/uv_udp_echo"
  compile_ref libuv dns "${BUILD_DIR}/uv_dns_burst" "${BUILD_DIR}/compile_uv_dns.log" \
    "$CC_BIN" $REF_CFLAGS $LIBUV_CFLAGS \
    "${SCRIPT_DIR}/ref/uv_dns_burst.c" $LIBUV_LIBS \
    -o "${BUILD_DIR}/uv_dns_burst"
  compile_ref libuv timer_repeat "${BUILD_DIR}/uv_timer_repeat" "${BUILD_DIR}/compile_uv_timer_repeat.log" \
    "$CC_BIN" $REF_CFLAGS $LIBUV_CFLAGS \
    "${SCRIPT_DIR}/ref/uv_timer_repeat.c" $LIBUV_LIBS \
    -o "${BUILD_DIR}/uv_timer_repeat"
  compile_ref libuv pipeline "${BUILD_DIR}/uv_pipeline_echo" "${BUILD_DIR}/compile_uv_pipeline.log" \
    "$CC_BIN" $REF_CFLAGS $LIBUV_CFLAGS \
    "${SCRIPT_DIR}/ref/uv_pipeline_echo.c" $LIBUV_LIBS \
    -o "${BUILD_DIR}/uv_pipeline_echo"
  compile_ref libuv file "${BUILD_DIR}/uv_file_bench" "${BUILD_DIR}/compile_uv_file.log" \
    "$CC_BIN" $REF_CFLAGS $LIBUV_CFLAGS \
    "${SCRIPT_DIR}/ref/uv_file_bench.c" $LIBUV_LIBS \
    -o "${BUILD_DIR}/uv_file_bench"
  compile_ref libuv dns_cache "${BUILD_DIR}/uv_dns_cache_bench" "${BUILD_DIR}/compile_uv_dns_cache.log" \
    "$CC_BIN" $REF_CFLAGS $LIBUV_CFLAGS \
    "${SCRIPT_DIR}/ref/uv_dns_cache_bench.c" $LIBUV_LIBS \
    -o "${BUILD_DIR}/uv_dns_cache_bench"
else
  for workload in timer timer_cancel timer_repeat tcp pipeline file udp dns dns_cache; do
    record_status libuv "$workload" failed "" "$LIBUV_REASON"
  done
fi

if [ "$ASIO_STATUS" = "ok" ]; then
  compile_ref asio timer "${BUILD_DIR}/asio_timer_bench" "${BUILD_DIR}/compile_asio_timer.log" \
    "$CXX_BIN" $REF_CXXFLAGS $ASIO_DEFINE -I"$ASIO_INC" \
    "${SCRIPT_DIR}/ref/asio_timer_bench.cpp" -lpthread \
    -o "${BUILD_DIR}/asio_timer_bench"
  compile_ref asio timer_cancel "${BUILD_DIR}/asio_timer_cancel" "${BUILD_DIR}/compile_asio_timer_cancel.log" \
    "$CXX_BIN" $REF_CXXFLAGS $ASIO_DEFINE -I"$ASIO_INC" \
    "${SCRIPT_DIR}/ref/asio_timer_cancel.cpp" -lpthread \
    -o "${BUILD_DIR}/asio_timer_cancel"
  compile_ref asio tcp "${BUILD_DIR}/asio_tcp_echo" "${BUILD_DIR}/compile_asio_tcp.log" \
    "$CXX_BIN" $REF_CXXFLAGS $ASIO_DEFINE -I"$ASIO_INC" \
    "${SCRIPT_DIR}/ref/asio_tcp_echo.cpp" -lpthread \
    -o "${BUILD_DIR}/asio_tcp_echo"
  compile_ref asio udp "${BUILD_DIR}/asio_udp_echo" "${BUILD_DIR}/compile_asio_udp.log" \
    "$CXX_BIN" $REF_CXXFLAGS $ASIO_DEFINE -I"$ASIO_INC" \
    "${SCRIPT_DIR}/ref/asio_udp_echo.cpp" -lpthread \
    -o "${BUILD_DIR}/asio_udp_echo"
  compile_ref asio dns "${BUILD_DIR}/asio_dns_burst" "${BUILD_DIR}/compile_asio_dns.log" \
    "$CXX_BIN" $REF_CXXFLAGS $ASIO_DEFINE -I"$ASIO_INC" \
    "${SCRIPT_DIR}/ref/asio_dns_burst.cpp" -lpthread \
    -o "${BUILD_DIR}/asio_dns_burst"
  compile_ref asio timer_repeat "${BUILD_DIR}/asio_timer_repeat" "${BUILD_DIR}/compile_asio_timer_repeat.log" \
    "$CXX_BIN" $REF_CXXFLAGS $ASIO_DEFINE -I"$ASIO_INC" \
    "${SCRIPT_DIR}/ref/asio_timer_repeat.cpp" -lpthread \
    -o "${BUILD_DIR}/asio_timer_repeat"
  compile_ref asio pipeline "${BUILD_DIR}/asio_pipeline_echo" "${BUILD_DIR}/compile_asio_pipeline.log" \
    "$CXX_BIN" $REF_CXXFLAGS $ASIO_DEFINE -I"$ASIO_INC" \
    "${SCRIPT_DIR}/ref/asio_pipeline_echo.cpp" -lpthread \
    -o "${BUILD_DIR}/asio_pipeline_echo"
  compile_ref asio file "${BUILD_DIR}/asio_file_bench" "${BUILD_DIR}/compile_asio_file.log" \
    "$CXX_BIN" $REF_CXXFLAGS $ASIO_DEFINE -I"$ASIO_INC" \
    "${SCRIPT_DIR}/ref/asio_file_bench.cpp" -lpthread \
    -o "${BUILD_DIR}/asio_file_bench"
  compile_ref asio dns_cache "${BUILD_DIR}/asio_dns_cache_bench" "${BUILD_DIR}/compile_asio_dns_cache.log" \
    "$CXX_BIN" $REF_CXXFLAGS $ASIO_DEFINE -I"$ASIO_INC" \
    "${SCRIPT_DIR}/ref/asio_dns_cache_bench.cpp" -lpthread \
    -o "${BUILD_DIR}/asio_dns_cache_bench"
else
  for workload in timer timer_cancel timer_repeat tcp pipeline file udp dns dns_cache; do
    record_status asio "$workload" failed "" "$ASIO_REASON"
  done
fi

meta mode "$MODE"
meta repo "$ROOT"
meta command "bench/run.sh ${ORIG_ARGS}"
meta anlang_bin "$ANLANG"
meta stdlib "$STDLIB"
meta anlang_root "$ANLANG_ROOT"
meta anlangc_path "$ANLANG"
meta anlangc_version "$ANLANG_VERSION"
meta cc_path "$CC_BIN"
meta cc_version "$CC_VERSION"
meta cxx_path "$CXX_BIN"
meta cxx_version "$CXX_VERSION"
meta flags_anio "$ANIO_FLAGS"
meta flags_ref_c "$REF_CFLAGS"
meta flags_ref_cxx "$REF_CXXFLAGS"
meta flags_libuv "cmake Release; CFLAGS=$REF_CFLAGS"
meta flags_asio "CXXFLAGS=$REF_CXXFLAGS $ASIO_DEFINE"
meta libuv_status "$LIBUV_STATUS"
meta libuv_reason "$LIBUV_REASON"
meta libuv_version "$LIBUV_VERSION"
meta libuv_source "$LIBUV_SOURCE"
meta libuv_tag "$LIBUV_TAG"
meta libuv_commit "$LIBUV_COMMIT"
meta asio_status "$ASIO_STATUS"
meta asio_reason "$ASIO_REASON"
meta asio_version "$ASIO_VERSION"
meta asio_source "$ASIO_SOURCE"
meta asio_tag "$ASIO_TAG"
meta asio_commit "$ASIO_COMMIT"

RUNNER_ARGS=(
  --mode "$MODE"
  --anl-mode "$ANL_MODE"
  --build-dir "$BUILD_DIR"
  --results-dir "$RESULTS_DIR"
  --status-file "$STATUS_FILE"
  --meta-file "$META_FILE"
)
if [ -n "$REPS" ]; then
  RUNNER_ARGS+=(--reps "$REPS")
fi
if [ "$NO_PIN" = "1" ]; then
  RUNNER_ARGS+=(--no-pin)
fi
if [ "$TIMEOUT" != "0" ]; then
  RUNNER_ARGS+=(--timeout "$TIMEOUT")
fi

echo "bench/run.sh: mode=$MODE anl_mode=$ANL_MODE build_dir=$BUILD_DIR" >&2
echo "bench/run.sh: libuv=$LIBUV_STATUS ($LIBUV_VERSION; $LIBUV_SOURCE) asio=$ASIO_STATUS ($ASIO_VERSION; $ASIO_SOURCE)" >&2
python3 "${SCRIPT_DIR}/runner.py" "${RUNNER_ARGS[@]}"
