#!/usr/bin/env python3
"""Smoke/validation test for the expanded anio benchmark workloads.

Covers:
  - `anio.file` positional read/write API (`submit_read_at` / `submit_write_at`,
    kinds 8201/8202) in interpreter and native modes (offset correctness,
    buffer offsets, EOF, invalid offset EINVAL and bad-fd EBADF);
  - `bench/run.sh --quick --anl-mode native` with the new repeating-timer,
    pipelined request/response, async file read/write, large TCP (4096
    connections / 64 KiB payloads) and DNS warm-cache workloads: every row
    completes, JSON schema/medians/metrics are consistent, Markdown sections
    exist and implemented workloads are no longer listed as unverified;
  - interpreter/native parity of the four new pure-AnLang benchmark drivers on
    small counts (timer repeat, pipeline echo, file bench, DNS warm cache).

Run from the repository root:
    python3 tests/anio_bench_workloads_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
"""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUN_SH = REPO / "bench" / "run.sh"
BUILD_DIR = REPO / "bench" / "build"
ANL_DIR = REPO / "bench" / "anl"


def _default_anlang_root():
    for candidate in (Path.home() / "AnLangCode", REPO.parent / "AnLangCode"):
        if (candidate / "build" / "anlangc").is_file():
            return candidate
    return Path.home() / "AnLangCode"


ANLANG_ROOT = Path(os.environ.get("ANLANG_ROOT", str(_default_anlang_root())))
ANLANG = ANLANG_ROOT / "build" / "anlangc"
STDLIB = ANLANG_ROOT / "anlang" / "lib"
ANIO = REPO / "src" / "anio.anl"
ANIO_FILE = REPO / "src" / "anio_file.anl"


def fail(message, extra=""):
    print(message, file=sys.stderr)
    if extra:
        if isinstance(extra, bytes):
            extra = extra.decode("utf-8", "replace")
        sys.stderr.write(extra)
        if not extra.endswith("\n"):
            sys.stderr.write("\n")
    sys.exit(1)


def base_env():
    env = os.environ.copy()
    env["ANLANG_ROOT"] = str(ANLANG_ROOT)
    env["ANLANG_INCLUDE_PATH"] = str(STDLIB)
    env.pop("ANIO_BACKEND", None)
    env.pop("ANIO_IO_URING_DISABLE", None)
    env.pop("ANIO_IO_URING_OPT_DISABLE", None)
    return env


def parse_bench_result(text):
    for line in reversed(text.splitlines()):
        if not line.startswith("BENCH_RESULT "):
            continue
        row = {}
        for token in line[len("BENCH_RESULT "):].strip().split():
            if "=" not in token:
                continue
            key, value = token.split("=", 1)
            try:
                row[key] = int(value)
            except ValueError:
                row[key] = value
        return row
    return None


def run_cmd(argv, env, timeout, stage):
    proc = subprocess.run(
        argv, cwd=str(REPO), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=timeout, check=False,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        fail(f"{stage} failed rc={proc.returncode}", out + "\n" + err)
    return out, err


def test_positional_file_api(tmp):
    marker = "BENCH_WORKLOADS_FILE_AT_OK"
    path = tmp / "pos.bin"
    source = f'''(anl 1
  (module bench_workloads_file_at)
  (import "{ANIO}" (only loop_new loop_free op_state op_result op_error op_kind))
  (import "{ANIO_FILE}"
    (only pool_new pool_free pool_shutdown submit_open submit_read_at
          submit_write_at submit_close poll kind_read_at kind_write_at))
  (import "std/os.anl" (only unlink))
  (import "std/string.anl" (only println_string))
  (import "std/testing.anl"
    (only assert_true assert_eq_i64 assert_eq_u32 assert_eq_string))

  (fn wait_op (params (loop i64) (pool i64) (op i64)) (ret unit)
      (effects io alloc task abort)
    (let tries (const u64 0))
    (while (and (eq (call op_state loop op) (const u32 1))
                (lt tries (const u64 100000))) (do
      (let n (call poll loop pool (const i64 1000)))
      (set tries (add tries (const u64 1)))))
    (call assert_true (ne (call op_state loop op) (const u32 1)))
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc task abort)
    (call assert_eq_u32 (call kind_read_at) (const u32 8201))
    (call assert_eq_u32 (call kind_write_at) (const u32 8202))
    (let path "{path}")
    (let loop (call loop_new))
    (call assert_true (gt loop (const i64 0)))
    (let pool (call pool_new loop (const u32 2) (const u32 32)))
    (call assert_true (gt pool (const i64 0)))
    (let oo (call submit_open loop pool path "w" (const u64 1) (const i64 0)))
    (call wait_op loop pool oo)
    (call assert_eq_i64 (call op_error loop oo) (const i64 0))
    (let fd (call op_result loop oo))
    (call assert_true (gt fd (const i64 0)))
    (let ow (call submit_write_at loop pool fd "hello-world" (const u64 5)
                (const u64 11) (const i64 0)))
    (call assert_eq_u32 (call op_kind loop ow) (call kind_write_at))
    (call wait_op loop pool ow)
    (call assert_eq_i64 (call op_error loop ow) (const i64 0))
    (call assert_eq_i64 (call op_result loop ow) (const i64 11))
    (let ow2 (call submit_write_at loop pool fd "ZZ" (const u64 0)
                 (const u64 12) (const i64 0)))
    (call wait_op loop pool ow2)
    (call assert_eq_i64 (call op_result loop ow2) (const i64 2))
    (let oc (call submit_close loop pool fd (const u64 3) (const i64 0)))
    (call wait_op loop pool oc)
    (call assert_eq_i64 (call op_error loop oc) (const i64 0))
    (let oread (call submit_open loop pool path "r" (const u64 4) (const i64 0)))
    (call wait_op loop pool oread)
    (let rfd (call op_result loop oread))
    (call assert_true (gt rfd (const i64 0)))
    (let buf (bytes.new (const u64 32)))
    (call assert_true (bytes.set_len buf (const u64 32)))
    (let op1 (call submit_read_at loop pool rfd buf (const u64 0)
                 (const u64 11) (const u64 5) (const u64 5) (const i64 0)))
    (call assert_eq_u32 (call op_kind loop op1) (call kind_read_at))
    (call wait_op loop pool op1)
    (call assert_eq_i64 (call op_error loop op1) (const i64 0))
    (call assert_eq_i64 (call op_result loop op1) (const i64 11))
    (call assert_eq_string
      (bytes.slice_to_string buf (const u64 0) (const u64 11)) "hello-world")
    (let op2 (call submit_read_at loop pool rfd buf (const u64 4)
                 (const u64 2) (const u64 0) (const u64 6) (const i64 0)))
    (call wait_op loop pool op2)
    (call assert_eq_i64 (call op_result loop op2) (const i64 2))
    (call assert_eq_string
      (bytes.slice_to_string buf (const u64 4) (const u64 2)) "ZZ")
    (let op3 (call submit_read_at loop pool rfd buf (const u64 0)
                 (const u64 8) (const u64 1000) (const u64 7) (const i64 0)))
    (call wait_op loop pool op3)
    (call assert_eq_i64 (call op_error loop op3) (const i64 0))
    (call assert_eq_i64 (call op_result loop op3) (const i64 0))
    (let bad (call submit_read_at loop pool rfd buf (const u64 0)
                 (const u64 4) (const u64 9223372036854775808)
                 (const u64 8) (const i64 0)))
    (call assert_eq_i64 (call op_error loop bad) (const i64 22))
    (let badw (call submit_write_at loop pool rfd "x"
                  (const u64 9223372036854775808) (const u64 9) (const i64 0)))
    (call assert_eq_i64 (call op_error loop badw) (const i64 22))
    (let badw2 (call submit_write_at loop pool (const i64 -1) "x"
                   (const u64 0) (const u64 10) (const i64 0)))
    (call wait_op loop pool badw2)
    (call assert_eq_i64 (call op_error loop badw2) (const i64 9))
    (let oc2 (call submit_close loop pool rfd (const u64 11) (const i64 0)))
    (call wait_op loop pool oc2)
    (bytes.free buf)
    (let ps (call pool_shutdown pool))
    (let pf (call pool_free pool))
    (call loop_free loop)
    (let ul (call unlink path))
    (call println_string "{marker}")
    (return (const u32 0))))
'''
    src_path = tmp / "file_at.anl"
    src_path.write_text(source, encoding="utf-8")
    env = base_env()
    out, _ = run_cmd([str(ANLANG), "run", str(src_path)], env, 300,
                     "positional file API interpreter")
    if marker not in out:
        fail("positional file API interpreter missing marker", out)
    native_bin = tmp / "file_at_native"
    out, _ = run_cmd([str(ANLANG), "build", str(src_path), "-O2", "-o",
                      str(native_bin)], env, 300,
                     "positional file API native build")
    out, _ = run_cmd([str(native_bin)], env, 120,
                     "positional file API native")
    if marker not in out:
        fail("positional file API native missing marker", out)
    print("positional file API ok (interpreter + native)")


def validate_quick_payload(payload, json_path, md_path, out):
    if payload.get("schema", 0) < 2:
        fail(f"result JSON schema too old: {payload.get('schema')}")
    if payload.get("mode") != "quick":
        fail(f"expected quick mode, got {payload.get('mode')}")
    if not payload.get("results"):
        fail("result JSON has no rows")
    rows = payload["results"]
    by_wl = {}
    for row in rows:
        if row.get("status") != "ok":
            fail(f"quick row failed: {row.get('impl')} {row.get('workload')} "
                 f"{row.get('params')}: {row.get('reason')}")
        by_wl.setdefault(row["workload"], []).append(row)
        runs = row.get("runs") or []
        if len(runs) != payload["reps"] or not runs:
            fail(f"raw run count mismatch: {row.get('impl')} {row.get('workload')}")
        for run in runs:
            if not isinstance(run.get("throughput_per_s"), (int, float)) or \
                    run["throughput_per_s"] <= 0:
                fail(f"invalid throughput in raw run: {row.get('workload')}")
            if run.get("max_rss_kb", 0) <= 0:
                fail(f"invalid max_rss_kb in raw run: {row.get('workload')}")
    expected_workloads = {
        "timer", "timer_cancel", "timer_repeat", "tcp", "pipeline",
        "file", "udp", "dns", "dns_cache", "rss",
    }
    missing = expected_workloads - set(by_wl)
    if missing:
        fail(f"quick result missing workloads: {sorted(missing)}")
    for impl in ("anio", "libuv", "asio"):
        if not any(r["impl"] == impl for r in rows):
            fail(f"quick result missing rows for impl {impl}")
    # New workload parameter/validation checks.
    tr = [r for r in rows if r["workload"] == "timer_repeat"]
    if not any(r["params"].get("repeat_ms") == 2
               and r["params"].get("fires") == 3 for r in tr):
        fail("quick repeating timer params missing")
    pipe = [r for r in rows if r["workload"] == "pipeline"]
    if not any(r["params"].get("depth") == 8
               and r["params"].get("messages") == 8 for r in pipe):
        fail("quick pipeline params missing")
    file_rows = [r for r in rows if r["workload"] == "file"]
    if len(file_rows) < 4:
        fail(f"quick file cells missing: got {len(file_rows)} rows")
    for r in file_rows:
        m = r["metrics"]
        if m.get("validated") != r["params"]["ops"]:
            fail(f"file row validated mismatch: {r['impl']} {r['params']}")
        want_bytes = round(m["throughput_per_s"] * r["params"]["size"], 3)
        if abs(m.get("bytes_per_s", -1) - want_bytes) > 0.2:
            fail(f"file bytes_per_s mismatch: {r['impl']} {r['params']}")
    dns_cache_rows = [r for r in rows if r["workload"] == "dns_cache"]
    for r in dns_cache_rows:
        m = r["metrics"]
        if m.get("validated") != r["params"]["lookups"]:
            fail(f"dns_cache validated mismatch: {r['impl']}")
    tcp_rows = [r for r in rows if r["workload"] == "tcp"]
    if not any(r["params"].get("payload") == 65536 for r in tcp_rows):
        fail("quick TCP run missing 64 KiB payload cell")
    phase2 = payload.get("phase2", {})
    targets = phase2.get("target_classes", {})
    for key in ("tcp_echo", "pipelined_request_response", "file_io"):
        if targets.get(key) != "measured":
            fail(f"phase2 target class {key} not measured: {targets}")
    unv = " ".join(phase2.get("unverified_workloads", [])).lower()
    if "unverified" not in unv or "unix" not in unv:
        fail(f"phase2 unverified list unexpected: {unv!r}")
    for bad_marker in ("pipelined request/response (no bench driver",
                       "repeating timers 10k (driver not implemented",
                       "cells not in harness",
                       "no async file module in this tree"):
        if bad_marker in unv:
            fail(f"implemented workload still marked unverified: {bad_marker}")
    gate = payload.get("gate", {})
    if gate.get("status") not in ("PASS", "FAIL"):
        fail(f"invalid gate status: {gate.get('status')}")
    if "Wrote " not in out:
        fail("harness output missing Wrote markers")
    md_text = Path(md_path).read_text(encoding="utf-8")
    for marker in ("## Repeating timer storm",
                   "## Pipelined request/response echo",
                   "## Async file read/write",
                   "## DNS warm-cache lookups",
                   "## Phase 1 gate", "## Phase 2 target"):
        if marker not in md_text:
            fail(f"result markdown missing marker: {marker}")
    return len(rows)


def test_quick_harness():
    env = base_env()
    with tempfile.TemporaryDirectory(prefix="anio-bench-results-") as rd:
        proc = subprocess.run(
            ["bash", str(RUN_SH), "--quick", "--anl-mode", "native",
             "--results-dir", rd],
            cwd=str(REPO), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=1800, check=False,
        )
        out = proc.stdout.decode("utf-8", "replace")
        err = proc.stderr.decode("utf-8", "replace")
        if proc.returncode != 0:
            fail(f"bench/run.sh --quick --anl-mode native failed "
                 f"rc={proc.returncode}", out + "\n" + err)
        matches = re.findall(r"^Wrote (.+\.json)$", out, flags=re.M)
        if not matches:
            fail("bench/run.sh output missing Wrote <json> line", out[-2000:])
        json_path = Path(matches[-1])
        if not json_path.is_file():
            fail(f"reported JSON missing: {json_path}")
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            fail(f"invalid result JSON {json_path}: {exc}")
        rows = validate_quick_payload(payload, json_path,
                                      json_path.with_suffix(".md"), out)
        print(f"quick harness ok ({json_path.name}, rows={rows})")


def test_driver_parity():
    env = base_env()
    drivers = [
        ("timer_repeat", "anio_timer_repeat_bench",
         ["--timers", "8", "--repeat-ms", "1", "--fires", "2"],
         ["fired", "timers", "repeat_ms", "fires", "backend", "fallback_errno"],
         16),
        ("pipeline", "anio_pipeline_echo",
         ["--connections", "2", "--depth", "4", "--messages", "4",
          "--payload", "64"],
         ["completed", "connections", "depth", "messages", "payload", "backend",
          "fallback_errno"],
         8),
        ("file", "anio_file_bench",
         ["--size", "4096", "--ops", "4", "--pattern", "rand", "--op", "read"],
         ["completed", "validated", "size", "ops", "pattern", "op", "backend",
          "fallback_errno"],
         4),
        ("file_write", "anio_file_bench",
         ["--size", "4096", "--ops", "4", "--pattern", "seq", "--op", "write"],
         ["completed", "validated", "size", "ops", "pattern", "op", "backend",
          "fallback_errno"],
         4),
    ]
    for label, bin_name, args, keys, count in drivers:
        src = ANL_DIR / (bin_name + ".anl")
        native = BUILD_DIR / bin_name
        if not src.is_file() or not native.is_file():
            fail(f"missing driver source/binary for {label}: {src}, {native}")
        out_n, _ = run_cmd([str(native)] + args, env, 120,
                           f"{label} native driver")
        out_i, _ = run_cmd([str(ANLANG), "run", str(src), "--"] + args, env,
                           300, f"{label} interpreter driver")
        row_n = parse_bench_result(out_n)
        row_i = parse_bench_result(out_i)
        if row_n is None or row_i is None:
            fail(f"{label} missing BENCH_RESULT line",
                 out_n + "\n" + out_i)
        key = "fired" if label == "timer_repeat" else "completed"
        if row_n.get(key) != count or row_i.get(key) != count:
            fail(f"{label} count mismatch: native={row_n.get(key)} "
                 f"interp={row_i.get(key)} expected={count}")
        for k in keys:
            if row_n.get(k) != row_i.get(k):
                fail(f"{label} parity mismatch for {k}: "
                     f"native={row_n.get(k)} interp={row_i.get(k)}")
    # DNS warm cache parity against the local mock resolver.
    mock = subprocess.Popen(
        [sys.executable, str(REPO / "bench" / "dns_mock.py")],
        cwd=str(REPO), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = 50
        port = None
        line = ""
        while deadline > 0:
            line = mock.stdout.readline().strip()
            if line.startswith("DNS_MOCK_PORT "):
                port = int(line.split()[1])
                break
            if mock.poll() is not None:
                break
            deadline -= 1
        if port is None:
            fail("dns mock did not report port", line)
        args = ["--lookups", "8", "--port", str(port), "--entries", "4",
                "--timeout-ms", "2000"]
        src = ANL_DIR / "anio_dns_cache_bench.anl"
        native = BUILD_DIR / "anio_dns_cache_bench"
        out_n, _ = run_cmd([str(native)] + args, env, 120,
                           "dns_cache native driver")
        out_i, _ = run_cmd([str(ANLANG), "run", str(src), "--"] + args, env,
                           300, "dns_cache interpreter driver")
        row_n = parse_bench_result(out_n)
        row_i = parse_bench_result(out_i)
        if row_n is None or row_i is None:
            fail("dns_cache missing BENCH_RESULT line", out_n + "\n" + out_i)
        if row_n.get("completed") != 8 or row_i.get("completed") != 8 or \
                row_n.get("validated") != 8 or row_i.get("validated") != 8:
            fail(f"dns_cache count mismatch: native={row_n} interp={row_i}")
        for k in ("completed", "validated", "lookups", "entries", "backend",
                  "fallback_errno"):
            if row_n.get(k) != row_i.get(k):
                fail(f"dns_cache parity mismatch for {k}: "
                     f"native={row_n.get(k)} interp={row_i.get(k)}")
    finally:
        mock.terminate()
        try:
            mock.wait(timeout=3)
        except subprocess.TimeoutExpired:
            mock.kill()
    print("new driver interpreter/native parity ok (timer_repeat, pipeline, "
          "file read/write, dns_cache)")


def main():
    if not ANLANG.is_file():
        fail(f"anlangc missing under ANLANG_ROOT={ANLANG_ROOT}")
    if not ANIO_FILE.is_file():
        fail(f"missing {ANIO_FILE}")
    with tempfile.TemporaryDirectory(prefix="anio-bench-workloads-") as td:
        tmp = Path(td)
        test_positional_file_api(tmp)
    test_quick_harness()
    test_driver_parity()
    print("anio bench workloads smoke ok")


if __name__ == "__main__":
    main()
