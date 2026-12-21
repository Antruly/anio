#!/usr/bin/env python3
"""Test the Linux io_uring vs epoll benchmark harness and its gate.

Covers:
- positive run (`bench/run_uring.sh --quick --anl-mode both`): results JSON is
  written with the required `linux-` prefix and validates as schema-1 JSON with
  epoll + io_uring rows for timer, loopback TCP and op workloads in interpreter
  and native modes, including p50/p99/RSS metrics and raw repetitions;
- negative threshold gate: `--min-throughput-ratio` set above the measured
  value makes the harness exit non-zero and print the measured values;
- `ANIO_IO_URING_DISABLE=1`: io_uring rows are truthfully marked `skip` with
  SKIP/fallback markers, epoll rows still run, and the gate reports SKIP;
- correctness assertions for timer/op workloads on both backends in both
  interpreter and native modes (driver-reported counts and backend ids).

Run from the repository root:
    python3 tests/anio_uring_bench_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree with build/anlangc and anlang/lib
                 (default: ~/AnLangCode)
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUN_URING = REPO / "bench" / "run_uring.sh"


def _default_anlang_root():
    for candidate in (Path.home() / "AnLangCode", REPO.parent / "AnLangCode"):
        if (candidate / "build" / "anlangc").is_file():
            return candidate
    return Path.home() / "AnLangCode"


ANLANG_ROOT = Path(os.environ.get("ANLANG_ROOT", str(_default_anlang_root())))


def fail(message, extra=""):
    print(message, file=sys.stderr)
    if extra:
        if isinstance(extra, bytes):
            extra = extra.decode("utf-8", "replace")
        sys.stderr.write(extra)
        if not extra.endswith("\n"):
            sys.stderr.write("\n")
    sys.exit(1)


def check(cond, message, extra=""):
    if not cond:
        fail(message, extra)


def base_env():
    env = os.environ.copy()
    env["ANLANG_ROOT"] = str(ANLANG_ROOT)
    env.pop("ANIO_BACKEND", None)
    env.pop("ANIO_IO_URING_DISABLE", None)
    return env


def run_harness(args, env, timeout=300):
    proc = subprocess.run(
        ["bash", str(RUN_URING)] + args,
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    return proc.returncode, out, err


def find_result_json(results_dir):
    files = sorted(results_dir.glob("*.json"))
    check(len(files) == 1,
          f"expected exactly one JSON result in {results_dir}, got {files}")
    path = files[0]
    check(path.name.startswith("linux-"),
          f"result JSON must use linux- prefix: {path.name}")
    check(path.name.endswith(".json"),
          f"result JSON must end with .json: {path.name}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail(f"invalid result JSON {path}: {exc}")
    return path, payload


def validate_common_payload(payload, date_re=r"^\d{4}-\d{2}-\d{2}$"):
    check(payload.get("schema") == 1, "payload schema must be 1")
    check(re.match(date_re, payload.get("date", "")) is not None,
          f"payload date missing/invalid: {payload.get('date')}")
    for key in ("host", "kernel", "arch", "cpu_model", "compiler", "flags",
                "command", "measurement", "commits", "probes", "results",
                "gate", "phase2"):
        check(key in payload, f"payload missing required key: {key}")
    check(isinstance(payload["results"], list) and payload["results"],
          "payload results must be a non-empty list")
    check(isinstance(payload["commits"].get("anio"), str),
          "payload commits.anio missing")
    check(isinstance(payload["gate"].get("rows"), list),
          "payload gate.rows missing")


def expected_count(workload, params):
    if workload == "timer":
        return params["timers"]
    if workload == "tcp":
        return params["connections"] * params["messages"]
    if workload == "op":
        return params["ops"]
    fail(f"unknown workload in result: {workload}")


def assert_ok_row(row, exec_mode, backend, workload):
    backend_id = 1 if backend == "epoll" else 3
    check(row["exec_mode"] == exec_mode,
          f"row exec_mode mismatch: {row}")
    check(row["backend"] == backend, f"row backend mismatch: {row}")
    check(row["status"] == "ok",
          f"{exec_mode}/{backend}/{workload} row not ok: {row.get('reason')}")
    check(row["backend_id"] == backend_id, f"backend_id mismatch: {row}")
    m = row["metrics"]
    for key in ("count", "throughput_per_s", "p50_ns", "p99_ns", "max_ns",
                "max_rss_kb", "elapsed_ns"):
        check(key in m, f"{exec_mode}/{backend}/{workload} metrics missing {key}")
    count = expected_count(workload, row["params"])
    check(m["count"] == count,
          f"{exec_mode}/{backend}/{workload} count {m['count']} != {count}")
    check(m["throughput_per_s"] > 0, "throughput must be positive")
    check(m["p99_ns"] >= m["p50_ns"] >= 0, "p99 must be >= p50")
    check(m["max_rss_kb"] > 0, "max_rss_kb must be positive")
    check(row["reps"] == len(row["runs"]) and row["reps"] >= 1,
          f"{exec_mode}/{backend}/{workload} raw runs missing")
    for run in row["runs"]:
        check(run.get("count") == count,
              f"raw run count {run.get('count')} != {count}")
        check(run.get("expected_count") == count,
              "raw run expected_count mismatch")
        check(run.get("backend_reported") == backend_id,
              f"raw run reported backend {run.get('backend_reported')} != {backend_id}")
        check(run.get("fallback_errno") == 0,
              f"raw run fallback_errno nonzero: {run.get('fallback_errno')}")


def test_positive(tmp):
    res_dir = tmp / "positive"
    res_dir.mkdir()
    rc, out, err = run_harness(
        [
            "--quick", "--anl-mode", "both",
            "--results-dir", str(res_dir),
            "--tag", "smoke",
            "--min-throughput-ratio", "0",
            "--max-latency-ratio", "1000000",
        ],
        base_env(),
    )
    check(rc == 0,
          f"positive harness run failed rc={rc}\nstdout:\n{out}\nstderr:\n{err}")
    path, payload = find_result_json(res_dir)
    validate_common_payload(payload)
    check(payload["mode"] == "quick", "mode should be quick")
    check(payload["anl_modes"] == ["native", "interpreter"],
          f"anl_modes mismatch: {payload['anl_modes']}")
    check(f"Wrote {path}" in out, "stdout missing Wrote result path")
    probes = payload["probes"]
    rows = payload["results"]
    index = {
        (r["exec_mode"], r["backend"], r["workload"]): r
        for r in rows
    }
    if probes.get("available") is True:
        check(probes.get("probe_code") == 0 and probes.get("probe_raw_code") == 0,
              f"expected zero probe codes: {probes}")
        check(payload["gate"]["status"] == "PASS",
              f"lenient gate should PASS: {payload['gate']['status']}")
        check(payload["phase2"]["status"] in ("MET", "NOT_MET"),
              f"phase2 status invalid: {payload['phase2']}")
        check(isinstance(payload["phase2"].get("met"), bool),
              "phase2.met must be boolean")
        for exec_mode in ("native", "interpreter"):
            for backend in ("epoll", "io_uring"):
                for workload in ("timer", "tcp", "op"):
                    key = (exec_mode, backend, workload)
                    check(key in index, f"missing result row {key}")
                    assert_ok_row(index[key], exec_mode, backend, workload)
        # Explicit timer/op correctness assertions in both exec modes/backends.
        for exec_mode in ("native", "interpreter"):
            for backend in ("epoll", "io_uring"):
                timer_row = index[(exec_mode, backend, "timer")]
                op_row = index[(exec_mode, backend, "op")]
                check(timer_row["runs"][0]["count"] == timer_row["params"]["timers"],
                      f"{exec_mode}/{backend} timer correctness count mismatch")
                check(op_row["runs"][0]["count"] == op_row["params"]["ops"],
                      f"{exec_mode}/{backend} op correctness count mismatch")
        check(len(payload["gate"]["rows"]) == 6,
              f"expected 6 gate cells (3 workloads x 2 exec modes), got "
              f"{len(payload['gate']['rows'])}")
        print(f"positive case ok ({path.name})")
    else:
        # Hosts where io_uring is rejected by kernel/qemu must report SKIP
        # truthfully while still running epoll rows in both exec modes.
        check("SKIP io_uring unavailable" in out + err,
              f"unavailable host missing SKIP marker:\n{out}\n{err}")
        check(payload["gate"]["status"] == "SKIP",
              f"unavailable host gate should be SKIP: {payload['gate']['status']}")
        for exec_mode in ("native", "interpreter"):
            for backend in ("epoll", "io_uring"):
                for workload in ("timer", "tcp", "op"):
                    key = (exec_mode, backend, workload)
                    check(key in index, f"missing result row {key}")
                    if backend == "io_uring":
                        check(index[key]["status"] == "skip",
                              f"unavailable io_uring row must be skip: {key}")
                        check("fallback" in index[key].get("reason", ""),
                              f"unavailable io_uring row missing fallback: {key}")
                    else:
                        assert_ok_row(index[key], exec_mode, backend, workload)
        print(f"positive case ok with SKIP marker ({path.name})")


def test_negative_gate(tmp):
    res_dir = tmp / "negative"
    res_dir.mkdir()
    rc, out, err = run_harness(
        [
            "--quick", "--anl-mode", "native",
            "--results-dir", str(res_dir),
            "--tag", "gatefail",
            "--no-build",
            "--min-throughput-ratio", "999999",
        ],
        base_env(),
    )
    check(rc != 0,
          f"threshold gate should exit non-zero, got rc={rc}\nstdout:\n{out}")
    combined = out + "\n" + err
    check("GATE status=FAIL" in combined,
          f"negative run missing GATE FAIL status:\n{combined}")
    check("GATE FAIL exec=" in combined,
          f"negative run missing measured per-cell failure line:\n{combined}")
    for pattern in (r"throughput_ratio=[0-9.]+",
                    r"p50_ratio=[0-9.]+",
                    r"p99_ratio=[0-9.]+",
                    r"throughput_epoll=[0-9.]+",
                    r"throughput_io_uring=[0-9.]+",
                    r"p99_epoll_ns=\d+",
                    r"p99_io_uring_ns=\d+"):
        check(re.search(pattern, combined) is not None,
              f"negative run missing measured value matching {pattern}:\n{combined}")
    path, payload = find_result_json(res_dir)
    validate_common_payload(payload)
    check(payload["gate"]["status"] == "FAIL",
          f"JSON gate should be FAIL, got {payload['gate']['status']}")
    check(any(e.get("status") == "fail" for e in payload["gate"]["rows"]),
          "JSON gate rows should contain fail entries")
    check(payload["probes"]["available"] is True,
          "negative gate run should have io_uring available")
    print(f"negative gate case ok ({path.name}, rc={rc} printed measured values)")


def test_disabled(tmp):
    res_dir = tmp / "disabled"
    res_dir.mkdir()
    env = base_env()
    env["ANIO_IO_URING_DISABLE"] = "1"
    rc, out, err = run_harness(
        [
            "--quick", "--anl-mode", "native",
            "--results-dir", str(res_dir),
            "--tag", "disabled",
            "--no-build",
        ],
        env,
    )
    check(rc == 0,
          f"disabled run should succeed with SKIP markers rc={rc}\n"
          f"stdout:\n{out}\nstderr:\n{err}")
    combined = out + "\n" + err
    check("SKIP io_uring unavailable" in combined,
          f"disabled run missing SKIP marker:\n{combined}")
    check("fallback=epoll" in combined,
          f"disabled run missing fallback marker:\n{combined}")
    check("ANIO_IO_URING_DISABLE=1" in combined,
          f"disabled run missing disable env marker:\n{combined}")
    path, payload = find_result_json(res_dir)
    validate_common_payload(payload)
    probes = payload["probes"]
    check(probes["available"] is False, "disabled probe must be unavailable")
    check(probes["disable_env"] is True, "disable_env marker must be true")
    check(isinstance(probes.get("probe_code"), int) and probes["probe_code"] > 0,
          f"disabled probe code must be positive errno: {probes}")
    check("SKIP" in probes.get("skip_reason", "")
          and "fallback=epoll" in probes.get("skip_reason", ""),
          f"probes.skip_reason missing SKIP/fallback: {probes}")
    check(payload["gate"]["status"] == "SKIP",
          f"disabled gate status should be SKIP: {payload['gate']['status']}")
    check(payload["phase2"]["status"] == "UNKNOWN",
          f"disabled phase2 status should be UNKNOWN: {payload['phase2']}")
    for row in payload["results"]:
        if row["backend"] == "io_uring":
            check(row["status"] == "skip",
                  f"disabled io_uring row must be skip: {row}")
            check("SKIP" in row.get("reason", "")
                  and "fallback" in row.get("reason", ""),
                  f"disabled io_uring row missing SKIP/fallback reason: {row}")
            check("metrics" not in row,
                  f"disabled io_uring row must not fabricate metrics: {row}")
        else:
            check(row["status"] == "ok",
                  f"disabled epoll row should still run: {row}")
    print(f"disabled/fallback case ok ({path.name})")


def main():
    if not RUN_URING.exists():
        fail(f"missing benchmark harness: {RUN_URING}")
    if not (ANLANG_ROOT / "build" / "anlangc").is_file():
        fail(f"anlangc missing under ANLANG_ROOT={ANLANG_ROOT}")
    with tempfile.TemporaryDirectory(prefix="anio-uring-bench-") as td:
        tmp = Path(td)
        test_positive(tmp)
        test_negative_gate(tmp)
        test_disabled(tmp)
    print("anio uring bench smoke ok")


if __name__ == "__main__":
    main()
