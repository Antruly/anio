#!/usr/bin/env python3
"""Run anio benchmark workloads, aggregate stats, write JSON + Markdown.

Invoked by bench/run.sh after it has built drivers and recorded build status
and dependency metadata in TSV files. Each driver prints one BENCH_RESULT
key=value line; this script spawns it `reps` times, captures per-process
rusage with wait4(2), takes medians, and writes:

  bench/results/<yyyy-mm-dd>-<host>.json
  bench/results/<yyyy-mm-dd>-<host>.md

No numbers are synthesized: unavailable or failing drivers become rows with
status "failed" and an explicit reason, while other rows still run.

The Phase 1 parity gate and the Phase 2 +30-50% target evaluation are both
recorded explicitly. Missing workload classes are listed as unverified rather
than reported as passing.
"""
import argparse
import copy
import datetime
import json
import math
import os
import platform
import re
import select
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time

FULL_CONFIG = {
    "reps": 5,
    "timer": {"timers": 100000, "delay_ms": 0},
    "timer_cancel": {"timers": 10000},
    "timer_repeat": {"timers": 10000, "repeat_ms": 10, "fires": 10},
    "tcp": {
        "connections": [1, 64, 256],
        "payloads": [64, 4096],
        "messages": 200,
        "extra_cells": [
            {"connections": 4096, "messages": 20, "payload": 64},
            {"connections": 1, "messages": 50, "payload": 65536},
            {"connections": 64, "messages": 20, "payload": 65536},
        ],
    },
    "pipeline": {
        "connections": 1000,
        "depth": 256,
        "messages": 256,
        "payload": 64,
    },
    "file": {
        "sizes": [4096, 65536, 1048576],
        "patterns": ["seq", "rand"],
        "ops": ["read", "write"],
        "counts": {"4096": 1024, "65536": 256, "1048576": 64},
        "workers": 4,
        "inflight": 16,
    },
    "udp": {
        "connections": [1, 64, 256],
        "payloads": [64, 4096],
        "messages": 200,
    },
    "dns": {"lookups": 1000},
    "dns_cache": {"lookups": 1000, "entries": 64},
    "rss": {"timers": 1000, "connections": 1000, "payload": 64},
}

MODE_CONFIG = {
    "quick": {
        "reps": 1,
        "timer": {"timers": 200, "delay_ms": 0},
        "timer_cancel": {"timers": 200},
        "timer_repeat": {"timers": 50, "repeat_ms": 2, "fires": 3},
        "tcp": {
            "connections": [1, 64, 256],
            "payloads": [64, 4096],
            "messages": 1,
            "extra_cells": [
                {"connections": 16, "messages": 1, "payload": 64},
                {"connections": 1, "messages": 1, "payload": 65536},
            ],
        },
        "pipeline": {
            "connections": 4,
            "depth": 8,
            "messages": 8,
            "payload": 64,
        },
        "file": {
            "sizes": [4096],
            "patterns": ["seq", "rand"],
            "ops": ["read", "write"],
            "counts": {"4096": 16},
            "workers": 4,
            "inflight": 4,
        },
        "udp": {
            "connections": [1, 16],
            "payloads": [64],
            "messages": 1,
        },
        "dns": {"lookups": 16},
        "dns_cache": {"lookups": 16, "entries": 8},
        "rss": {"timers": 200, "connections": 64, "payload": 64},
    },
    "full": copy.deepcopy(FULL_CONFIG),
    "matrix": copy.deepcopy(FULL_CONFIG),
}

IMPL_ORDER = ["anio", "anio-interp", "libuv", "asio"]
IMPL_META = {
    "anio": {
        "backend": "anlang-native",
        "status_key": "anio-native",
    },
    "anio-interp": {
        "backend": "anlang-interpreter",
        "status_key": "anio-interp",
    },
    "libuv": {
        "backend": "libuv-c",
        "status_key": "libuv",
    },
    "asio": {
        "backend": "asio-cpp",
        "status_key": "asio",
    },
}

WORKLOAD_LABELS = {
    "timer": "Loop/timer storm (one-shot timers)",
    "timer_cancel": "Timer cancellation",
    "timer_repeat": "Repeating timer storm",
    "tcp": "TCP echo",
    "pipeline": "Pipelined request/response echo",
    "file": "Async file read/write",
    "udp": "UDP echo",
    "dns": "DNS burst (local mock resolver)",
    "dns_cache": "DNS warm-cache lookups",
    "rss": "RSS per 1k timers/connections",
}


def read_tsv(path, fields):
    rows = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if not line:
                    continue
                parts = line.split("\t")
                while len(parts) < fields:
                    parts.append("")
                rows.append(parts[:fields])
    except OSError:
        return []
    return rows


def read_meta(path):
    meta = {}
    for parts in read_tsv(path, 2):
        meta[parts[0]] = parts[1]
    return meta


def read_status(path):
    status = {}
    for parts in read_tsv(path, 5):
        impl, workload, st, path_or_empty, reason = parts
        status[(impl, workload)] = {
            "status": st or "failed",
            "path": path_or_empty,
            "reason": reason,
        }
    return status


def read_cpu_model():
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def git_head(repo):
    try:
        out = subprocess.run(
            ["git", "-C", repo, "rev-parse", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if out.returncode == 0:
            return out.stdout.decode("utf-8", "replace").strip()
    except OSError:
        pass
    return "unknown"


def parse_kv_line(text, prefix="BENCH_RESULT "):
    for line in reversed(text.splitlines()):
        if line.startswith(prefix):
            result = {}
            for token in line[len(prefix):].strip().split():
                if "=" in token:
                    key, value = token.split("=", 1)
                    try:
                        result[key] = int(value)
                    except ValueError:
                        result[key] = value
            return result
    return None


def find_gnu_time():
    for path in ("/usr/bin/time", "/bin/time"):
        try:
            out = subprocess.run(
                [path, "--version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=False,
            )
            if out.returncode == 0 and b"GNU" in out.stdout:
                return path
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def run_child(argv, env, timeout_s, time_bin=None):
    """Fork/exec one driver; measure CPU via wait4 and RSS via GNU time."""
    stdout_f = tempfile.TemporaryFile()
    stderr_f = tempfile.TemporaryFile()
    time_path = None
    run_argv = argv
    if time_bin is not None:
        fd, time_path = tempfile.mkstemp(prefix="anio-bench-time-")
        os.close(fd)
        run_argv = [time_bin, "-f", "BENCH_MAXRSS %M", "-o", time_path] + argv
    t0 = time.monotonic()
    pid = os.fork()
    if pid == 0:
        try:
            os.setpgid(0, 0)
            devnull = os.open(os.devnull, os.O_RDONLY)
            os.dup2(devnull, 0)
            os.dup2(stdout_f.fileno(), 1)
            os.dup2(stderr_f.fileno(), 2)
            os.execvpe(run_argv[0], run_argv, env)
        except BaseException as exc:  # noqa: BLE001 - child reports exec failure
            try:
                os.write(2, ("exec failed: %r\n" % (exc,)).encode())
            finally:
                os._exit(127)

    deadline = time.monotonic() + timeout_s
    timed_out = False
    status = 0
    rusage = None
    while True:
        wpid, status, rusage = os.wait4(pid, os.WNOHANG)
        if wpid == pid:
            break
        if time.monotonic() > deadline:
            timed_out = True
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _, status, rusage = os.wait4(pid, 0)
            break
        time.sleep(0.002)
    t1 = time.monotonic()

    stdout_f.seek(0)
    stderr_f.seek(0)
    stdout = stdout_f.read().decode("utf-8", "replace")
    stderr = stderr_f.read().decode("utf-8", "replace")
    stdout_f.close()
    stderr_f.close()

    if os.WIFEXITED(status):
        returncode = os.WEXITSTATUS(status)
    elif os.WIFSIGNALED(status):
        returncode = -os.WTERMSIG(status)
    else:
        returncode = 1
    wall_s = max(t1 - t0, 1e-9)
    ru_utime = rusage.ru_utime if rusage is not None else 0.0
    ru_stime = rusage.ru_stime if rusage is not None else 0.0
    cpu_s = ru_utime + ru_stime
    wait4_maxrss = int(rusage.ru_maxrss) if rusage is not None else 0
    max_rss_kb = wait4_maxrss
    rss_source = "wait4 ru_maxrss"
    if time_path is not None:
        try:
            with open(time_path, "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("BENCH_MAXRSS "):
                        max_rss_kb = int(line.split()[1])
                        rss_source = "gnu-time maxrss"
                        break
        except (OSError, ValueError, IndexError):
            pass
        finally:
            try:
                os.unlink(time_path)
            except OSError:
                pass
    return {
        "stdout": stdout,
        "stderr": stderr,
        "returncode": returncode,
        "timed_out": timed_out,
        "wall_ns": int(wall_s * 1e9),
        "cpu_seconds": cpu_s,
        "cpu_percent": (cpu_s / wall_s) * 100.0 if wall_s > 0 else 0.0,
        "max_rss_kb": max_rss_kb,
        "rss_source": rss_source,
    }


def shorten(text, limit=400):
    text = " ".join(text.replace("\t", " ").split())
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def median_int(values):
    return int(round(statistics.median(values)))


def median_float(values, digits=3):
    return round(float(statistics.median(values)), digits)


def fmt_ns(ns):
    if ns is None:
        return "-"
    if ns >= 1000000000:
        return f"{ns / 1e9:.3f} s"
    if ns >= 1000000:
        return f"{ns / 1e6:.3f} ms"
    if ns >= 1000:
        return f"{ns / 1e3:.2f} us"
    return f"{ns} ns"


def fmt_rate(rate):
    return f"{rate:,.1f}"


def fmt_rss(kb):
    if kb is None:
        return "-"
    if kb >= 1024:
        return f"{kb / 1024:.1f} MiB"
    return f"{kb} KiB"


def driver_workload(workload, params):
    if workload == "rss":
        return "timer" if params.get("kind") == "timers" else "tcp"
    return workload


def expected_spec(workload, params):
    driver = driver_workload(workload, params)
    if driver == "timer":
        return driver, "fired", params["timers"]
    if driver == "timer_cancel":
        return driver, "cancelled", params["timers"]
    if driver == "timer_repeat":
        return driver, "fired", params["timers"] * params["fires"]
    if driver in ("tcp", "udp", "pipeline"):
        return driver, "completed", params["connections"] * params["messages"]
    if driver == "file":
        return driver, "completed", params["ops"]
    if driver in ("dns", "dns_cache"):
        return driver, "completed", params["lookups"]
    raise ValueError(f"unknown workload {workload}")


def build_argv(impl, workload, path, params, meta, base_env):
    driver = driver_workload(workload, params)
    if driver == "timer":
        args = [
            "--timers", str(params["timers"]),
            "--delay-ms", str(params["delay_ms"]),
        ]
    elif driver == "timer_cancel":
        args = ["--timers", str(params["timers"])]
    elif driver == "timer_repeat":
        args = [
            "--timers", str(params["timers"]),
            "--repeat-ms", str(params["repeat_ms"]),
            "--fires", str(params["fires"]),
        ]
    elif driver in ("tcp", "udp"):
        args = [
            "--connections", str(params["connections"]),
            "--messages", str(params["messages"]),
            "--payload", str(params["payload"]),
        ]
    elif driver == "pipeline":
        args = [
            "--connections", str(params["connections"]),
            "--depth", str(params["depth"]),
            "--messages", str(params["messages"]),
            "--payload", str(params["payload"]),
        ]
    elif driver == "file":
        args = [
            "--size", str(params["size"]),
            "--ops", str(params["ops"]),
            "--pattern", str(params["pattern"]),
            "--op", str(params["op"]),
            "--workers", str(params["workers"]),
            "--inflight", str(params["inflight"]),
        ]
    elif driver == "dns":
        args = [
            "--lookups", str(params["lookups"]),
            "--port", str(meta.get("dns_port", "0")),
            "--timeout-ms", "5000",
        ]
    elif driver == "dns_cache":
        args = [
            "--lookups", str(params["lookups"]),
            "--port", str(meta.get("dns_port", "0")),
            "--entries", str(params["entries"]),
            "--timeout-ms", "5000",
        ]
    else:
        args = []
    if impl == "anio-interp":
        anlang_bin = meta.get("anlang_bin", "")
        argv = [anlang_bin, "run", path, "--"] + args
        env = dict(base_env)
        stdlib = meta.get("stdlib", "")
        if stdlib:
            old = env.get("ANLANG_INCLUDE_PATH", "")
            env["ANLANG_INCLUDE_PATH"] = f"{stdlib}:{old}" if old else stdlib
        return argv, env
    return [path] + args, base_env


def execute_row(impl, workload, params, status_info, meta, reps, timeout_s,
                base_env, time_bin=None):
    row = {
        "workload": workload,
        "impl": impl,
        "backend": IMPL_META[impl]["backend"],
        "params": dict(params),
        "reps": 0,
        "status": "failed",
        "reason": "",
    }
    if status_info is None:
        row["reason"] = "driver status not recorded by bench/run.sh"
        return row
    if status_info["status"] != "ok":
        row["reason"] = status_info["reason"] or "driver unavailable"
        return row
    path = status_info.get("path", "")
    if not path or not os.path.exists(path):
        row["reason"] = f"driver binary/module missing: {path or '(empty path)'}"
        return row
    driver, expected_key, expected_count = expected_spec(workload, params)
    if driver in ("dns", "dns_cache") and not meta.get("dns_port"):
        row["reason"] = (
            "DNS mock resolver unavailable: "
            + (meta.get("dns_mock_error") or "not started")
        )
        return row

    argv, env = build_argv(impl, workload, path, params, meta, base_env)
    run_records = []
    for rep in range(reps):
        res = run_child(argv, env, timeout_s, time_bin)
        if res["timed_out"]:
            row["reason"] = f"timed out after {timeout_s:.0f}s on rep {rep + 1}"
            return row
        if res["returncode"] != 0:
            detail = shorten(res["stderr"] or res["stdout"])
            row["reason"] = (
                f"exit {res['returncode']} on rep {rep + 1}"
                + (f": {detail}" if detail else "")
            )
            return row
        parsed = parse_kv_line(res["stdout"])
        if parsed is None:
            detail = shorten(res["stderr"] or res["stdout"])
            row["reason"] = (
                f"missing BENCH_RESULT line on rep {rep + 1}"
                + (f": {detail}" if detail else "")
            )
            return row
        if parsed.get(expected_key) != expected_count:
            row["reason"] = (
                f"incomplete workload on rep {rep + 1}: "
                f"{expected_key}={parsed.get(expected_key)} expected {expected_count}"
            )
            return row
        if driver in ("dns", "dns_cache", "file") and \
                parsed.get("validated") != expected_count:
            row["reason"] = (
                f"incomplete validation on rep {rep + 1}: "
                f"validated={parsed.get('validated')} expected {expected_count}"
            )
            return row
        if driver == "timer_cancel" and parsed.get("fired", 1) != 0:
            row["reason"] = (
                f"timer fired after cancellation on rep {rep + 1}: "
                f"fired={parsed.get('fired')}"
            )
            return row
        elapsed_ns = parsed.get("elapsed_ns", 0)
        if not isinstance(elapsed_ns, int) or elapsed_ns <= 0:
            row["reason"] = f"invalid elapsed_ns on rep {rep + 1}"
            return row
        throughput = expected_count / (elapsed_ns / 1e9)
        record = {
            "run": rep + 1,
            "elapsed_ns": elapsed_ns,
            "throughput_per_s": round(throughput, 3),
            "p50_ns": parsed.get("p50_ns"),
            "p99_ns": parsed.get("p99_ns"),
            "max_ns": parsed.get("max_ns"),
            "cpu_seconds": round(res["cpu_seconds"], 6),
            "cpu_percent": round(res["cpu_percent"], 3),
            "max_rss_kb": res["max_rss_kb"],
            "wall_ns": res["wall_ns"],
        }
        if parsed.get("schedule_ns") is not None:
            record["schedule_ns"] = parsed.get("schedule_ns")
        if parsed.get("drain_ns") is not None:
            record["drain_ns"] = parsed.get("drain_ns")
        if parsed.get("submit_ns") is not None:
            record["submit_ns"] = parsed.get("submit_ns")
        if parsed.get("validated") is not None:
            record["validated"] = parsed.get("validated")
        run_records.append(record)

    row["reps"] = len(run_records)
    row["runs"] = run_records
    row["status"] = "ok"
    metrics = {
        "throughput_per_s": median_float(
            [r["throughput_per_s"] for r in run_records], 3
        ),
        "p50_ns": median_int([r["p50_ns"] for r in run_records]),
        "p99_ns": median_int([r["p99_ns"] for r in run_records]),
        "max_ns": median_int([r["max_ns"] for r in run_records]),
        "elapsed_ns": median_int([r["elapsed_ns"] for r in run_records]),
        "cpu_seconds": median_float(
            [r["cpu_seconds"] for r in run_records], 6
        ),
        "cpu_percent": median_float(
            [r["cpu_percent"] for r in run_records], 3
        ),
        "max_rss_kb": median_int([r["max_rss_kb"] for r in run_records]),
    }
    for opt_key in ("schedule_ns", "drain_ns", "submit_ns", "validated"):
        if all(opt_key in r and isinstance(r[opt_key], int)
               for r in run_records):
            metrics[opt_key] = median_int([r[opt_key] for r in run_records])
    if driver in ("tcp", "udp", "pipeline"):
        metrics["bytes_per_s"] = round(
            metrics["throughput_per_s"] * params["payload"] * 2.0, 3
        )
    elif driver == "file":
        metrics["bytes_per_s"] = round(
            metrics["throughput_per_s"] * params["size"], 3
        )
    if driver in ("timer", "timer_cancel", "timer_repeat"):
        if params.get("timers", 0) > 0:
            metrics["rss_kb_per_1k_timers"] = round(
                metrics["max_rss_kb"] * 1000.0 / params["timers"], 3
            )
    elif driver in ("tcp", "udp", "pipeline"):
        if params.get("connections", 0) > 0:
            metrics["rss_kb_per_1k_connections"] = round(
                metrics["max_rss_kb"] * 1000.0 / params["connections"], 3
            )
    row["metrics"] = metrics
    return row


def geomean(vals):
    if not vals:
        return None
    return round(math.exp(sum(math.log(v) for v in vals) / len(vals)), 4)


def compute_gate(rows):
    """Evaluate the Phase 1 gate per workload cell against the better reference."""
    cells = {}
    for row in rows:
        if row["impl"] not in ("anio", "libuv", "asio"):
            continue
        key = (row["workload"], json.dumps(row["params"], sort_keys=True))
        cells.setdefault(key, {})[row["impl"]] = row
    entries = []
    tput_ratios = []
    p99_ratios = []
    for (workload, pkey), impls in cells.items():
        params = json.loads(pkey)
        anio = impls.get("anio")
        refs = [impls[i] for i in ("libuv", "asio") if i in impls]
        refs_ok = [r for r in refs if r["status"] == "ok"]
        entry = {"workload": workload, "params": params}
        if anio is None or anio["status"] != "ok" or not refs_ok:
            entry["status"] = "incomplete"
            entry["reason"] = "missing ok anio or reference row"
            entries.append(entry)
            continue
        am = anio["metrics"]
        if workload == "rss":
            best = min(refs_ok, key=lambda r: r["metrics"]["max_rss_kb"])
            ratio_rss = am["max_rss_kb"] / max(best["metrics"]["max_rss_kb"], 1)
            checks = {"rss": ratio_rss <= 1.05}
            entry.update({
                "kind": "rss",
                "status": "ok" if all(checks.values()) else "fail",
                "anio_max_rss_kb": am["max_rss_kb"],
                "best_ref_max_rss_kb": best["metrics"]["max_rss_kb"],
                "best_ref_rss_impl": best["impl"],
                "rss_ratio": round(ratio_rss, 4),
                "rss_pass": checks["rss"],
            })
            entries.append(entry)
            continue
        best_tput = max(refs_ok, key=lambda r: r["metrics"]["throughput_per_s"])
        best_p50 = min(refs_ok, key=lambda r: r["metrics"]["p50_ns"])
        best_p99 = min(refs_ok, key=lambda r: r["metrics"]["p99_ns"])
        ratio_t = am["throughput_per_s"] / best_tput["metrics"]["throughput_per_s"]
        ratio_p50 = am["p50_ns"] / max(best_p50["metrics"]["p50_ns"], 1)
        ratio_p99 = am["p99_ns"] / max(best_p99["metrics"]["p99_ns"], 1)
        checks = {
            "throughput": ratio_t >= 0.97,
            "p50": ratio_p50 <= 1.05,
            "p99": ratio_p99 <= 1.05,
        }
        entry.update({
            "kind": "throughput",
            "status": "ok" if all(checks.values()) else "fail",
            "anio_throughput_per_s": am["throughput_per_s"],
            "best_ref_throughput_per_s": best_tput["metrics"]["throughput_per_s"],
            "best_ref_throughput_impl": best_tput["impl"],
            "throughput_ratio": round(ratio_t, 4),
            "throughput_pass": checks["throughput"],
            "anio_p50_ns": am["p50_ns"],
            "best_ref_p50_ns": best_p50["metrics"]["p50_ns"],
            "best_ref_p50_impl": best_p50["impl"],
            "p50_ratio": round(ratio_p50, 4),
            "p50_pass": checks["p50"],
            "anio_p99_ns": am["p99_ns"],
            "best_ref_p99_ns": best_p99["metrics"]["p99_ns"],
            "best_ref_p99_impl": best_p99["impl"],
            "p99_ratio": round(ratio_p99, 4),
            "p99_pass": checks["p99"],
        })
        tput_ratios.append(ratio_t)
        p99_ratios.append(ratio_p99)
        entries.append(entry)

    geo_t = geomean(tput_ratios)
    geo_p99 = geomean(p99_ratios)
    all_cells = bool(entries) and all(e.get("status") == "ok" for e in entries)
    geo_ok = geo_t is not None and geo_t >= 1.0
    return {
        "phase": "Phase 1 parity",
        "criteria": {
            "throughput_min_ratio": 0.97,
            "latency_max_ratio": 1.05,
            "rss_max_ratio": 1.05,
            "geomean_throughput_min_ratio": 1.00,
        },
        "rows": entries,
        "geomean_throughput_ratio": geo_t,
        "geomean_p99_ratio": geo_p99,
        "all_cells_pass": all_cells,
        "geomean_pass": geo_ok,
        "status": "PASS" if (all_cells and geo_ok) else "FAIL",
    }


def compute_phase2(rows, gate):
    """Evaluate the Phase 2 +30-50% targets honestly on measured classes."""
    measured = [
        e for e in gate["rows"]
        if e.get("kind") == "throughput" and e.get("status") in ("ok", "fail")
    ]
    by_class = {}
    for e in measured:
        by_class.setdefault(e["workload"], []).append(e)
    classes = []
    for workload, cells in sorted(by_class.items()):
        geo_t = geomean([c["throughput_ratio"] for c in cells])
        geo_p99 = geomean([c["p99_ratio"] for c in cells])
        classes.append({
            "workload": workload,
            "cells": len(cells),
            "geomean_throughput_ratio": geo_t,
            "geomean_throughput_uplift": round(geo_t - 1.0, 4) if geo_t else None,
            "geomean_p99_ratio": geo_p99,
            "geomean_p99_reduction": round(1.0 - geo_p99, 4) if geo_p99 else None,
            "best_cell_throughput_ratio": max(
                c["throughput_ratio"] for c in cells
            ),
            "phase1_parity": all(c["status"] == "ok" for c in cells),
        })
    geo_t = geomean([c["throughput_ratio"] for c in measured])
    geo_p99 = geomean([c["p99_ratio"] for c in measured])
    uplift = round(geo_t - 1.0, 4) if geo_t is not None else None
    reduction = round(1.0 - geo_p99, 4) if geo_p99 is not None else None
    classes_30 = sum(
        1 for c in classes
        if c["geomean_throughput_uplift"] is not None
        and c["geomean_throughput_uplift"] >= 0.30
    )
    classes_50 = sum(
        1 for c in classes
        if c["geomean_throughput_uplift"] is not None
        and c["geomean_throughput_uplift"] >= 0.50
    )
    throughput_target_met = (
        uplift is not None and uplift >= 0.30
        and classes_50 >= 1
        and classes_30 >= 3
        and all(c["phase1_parity"] for c in classes)
        and gate["status"] == "PASS"
    )
    latency_target_met = (
        reduction is not None and reduction >= 0.30
        and classes_30 >= 3
        and all(c["phase1_parity"] for c in classes)
        and gate["status"] == "PASS"
    )
    unverified = [
        "Unix-domain sockets (no async Unix-socket module/workload in this tree; unverified)",
        "non-loopback / cross-host network workloads (loopback only; unverified)",
        "DNS warm-cache reference drivers use an equivalent in-process cache table because libuv/Asio expose no DNS cache API (cross-stack network cache parity unverified)",
    ]
    status = "MET" if (throughput_target_met or latency_target_met) else "NOT_MET"
    if status == "MET":
        reason = "Phase 2 target met on measured workload classes"
    elif gate["status"] != "PASS":
        reason = (
            "Phase 1 parity gate did not pass; Phase 2 cannot be claimed. "
            "Measured throughput uplift geomean="
            f"{uplift:+.4f}, p99 reduction geomean={reduction:+.4f}; "
            "unverified classes remain."
            if uplift is not None and reduction is not None
            else "Phase 1 parity gate did not pass; no Phase 2 claim."
        )
    else:
        reason = (
            "Measured throughput uplift geomean="
            f"{uplift:+.4f} (target >= +0.30 with >=1 class >= +0.50 and "
            f">=3 classes >= +0.30; got {classes_30} classes >= +0.30 and "
            f"{classes_50} >= +0.50); p99 reduction geomean="
            f"{reduction:+.4f} (target >= +0.30 with >=3 classes); "
            "Unix-domain sockets and non-loopback workloads remain unverified."
        )
    return {
        "phase": "Phase 2 (+30-50% target)",
        "criteria": {
            "throughput_geomean_uplift_min": 0.30,
            "throughput_single_workload_uplift_min": 0.50,
            "throughput_classes_gain_min": 3,
            "p99_geomean_reduction_min": 0.30,
            "no_class_below_phase1_parity": True,
        },
        "measured_cells": len(measured),
        "classes": classes,
        "geomean_throughput_ratio": geo_t,
        "geomean_throughput_uplift": uplift,
        "geomean_p99_ratio": geo_p99,
        "geomean_p99_reduction": reduction,
        "classes_with_uplift_30pct": classes_30,
        "classes_with_uplift_50pct": classes_50,
        "throughput_target_met": throughput_target_met,
        "latency_target_met": latency_target_met,
        "target_classes": {
            "tcp_echo": "measured",
            "pipelined_request_response": "measured",
            "file_io": "measured",
        },
        "unverified_workloads": unverified,
        "status": status,
        "reason": reason,
    }


def _row_line(cols):
    return "| " + " | ".join(str(c) for c in cols) + " |"


def render_markdown(payload):
    lines = []
    lines.append(f"# anio benchmark results — {payload['date']} on {payload['host']}")
    lines.append("")
    lines.append(f"- Mode: `{payload['mode']}` ({payload['reps']} repetition(s) per row)")
    lines.append(f"- Kernel: `{payload['kernel']}`")
    lines.append(f"- CPU: {payload['cpu_model']} ({payload['cpu_count']} logical CPUs)")
    lines.append(f"- Pinned CPU: {payload['pinned_cpu'] if payload['pinned_cpu'] is not None else 'not pinned'}")
    lines.append(f"- Compiler: {payload['compiler'].get('cc_version', 'unknown')}")
    lines.append(f"- Flags: anio `{payload['flags']['anio']}`; refs `{payload['flags']['ref_c']}` / `{payload['flags']['ref_cxx']}`")
    libuv = payload["deps"].get("libuv", {})
    asio = payload["deps"].get("asio", {})
    lines.append(
        f"- libuv: {libuv.get('version', 'unknown')} commit `{libuv.get('commit', 'unknown')}` "
        f"({libuv.get('source', 'unknown')})"
    )
    lines.append(
        f"- Asio: {asio.get('version', 'unknown')} commit `{asio.get('commit', 'unknown')}` "
        f"({asio.get('source', 'unknown')})"
    )
    lines.append(f"- anio commit: `{payload['commits'].get('anio', 'unknown')}`")
    lines.append(f"- Command: `{payload['command']}`")
    meas = payload.get("measurement", {})
    lines.append(f"- Measurement: CPU {meas.get('cpu', 'n/a')}; max RSS {meas.get('max_rss', 'n/a')}")
    dns_mock = payload.get("dns_mock")
    if dns_mock:
        lines.append(f"- DNS mock: local UDP 127.0.0.1 resolver (cpu {dns_mock.get('cpu', 'unknown')})")
    lines.append("")

    timer_rows = [r for r in payload["results"] if r["workload"] == "timer"]
    lines.append("## Loop/timer storm (one-shot timers)")
    lines.append("")
    lines.append("| Impl | Backend | Timers | Status | Throughput (timers/s) | p50 latency | p99 latency | Max latency | CPU% | Max RSS | RSS/1k timers | Notes |")
    lines.append("| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in timer_rows:
        params = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            lines.append(
                f"| {row['impl']} | {row['backend']} | {params['timers']} | ok | "
                f"{fmt_rate(m['throughput_per_s'])} | {fmt_ns(m['p50_ns'])} | "
                f"{fmt_ns(m['p99_ns'])} | {fmt_ns(m['max_ns'])} | "
                f"{m['cpu_percent']:.1f}% | {fmt_rss(m['max_rss_kb'])} | "
                f"{fmt_rss(m.get('rss_kb_per_1k_timers'))} | |"
            )
        else:
            lines.append(
                f"| {row['impl']} | {row['backend']} | {params['timers']} | failed | "
                f"- | - | - | - | - | - | - | {row['reason']} |"
            )
    lines.append("")

    cancel_rows = [r for r in payload["results"] if r["workload"] == "timer_cancel"]
    lines.append("## Timer cancellation")
    lines.append("")
    lines.append("| Impl | Backend | Timers | Status | Throughput (cancels/s) | p50 cancel latency | p99 cancel latency | Max latency | Drain | CPU% | Max RSS | Notes |")
    lines.append("| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in cancel_rows:
        p = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            lines.append(
                f"| {row['impl']} | {row['backend']} | {p['timers']} | ok | "
                f"{fmt_rate(m['throughput_per_s'])} | {fmt_ns(m['p50_ns'])} | "
                f"{fmt_ns(m['p99_ns'])} | {fmt_ns(m['max_ns'])} | "
                f"{fmt_ns(m.get('drain_ns'))} | {m['cpu_percent']:.1f}% | "
                f"{fmt_rss(m['max_rss_kb'])} | fired=0 |"
            )
        else:
            lines.append(
                f"| {row['impl']} | {row['backend']} | {p['timers']} | failed | "
                f"- | - | - | - | - | - | - | {row['reason']} |"
            )
    lines.append("")

    repeat_rows = [r for r in payload["results"] if r["workload"] == "timer_repeat"]
    lines.append("## Repeating timer storm")
    lines.append("")
    lines.append("| Impl | Backend | Timers | Fires | Repeat (ms) | Status | Throughput (ticks/s) | p50 latency | p99 latency | Max latency | CPU% | Max RSS | Notes |")
    lines.append("| --- | --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in repeat_rows:
        p = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            lines.append(
                f"| {row['impl']} | {row['backend']} | {p['timers']} | {p['fires']} | {p['repeat_ms']} | ok | "
                f"{fmt_rate(m['throughput_per_s'])} | {fmt_ns(m['p50_ns'])} | "
                f"{fmt_ns(m['p99_ns'])} | {fmt_ns(m['max_ns'])} | "
                f"{m['cpu_percent']:.1f}% | {fmt_rss(m['max_rss_kb'])} | |"
            )
        else:
            lines.append(
                f"| {row['impl']} | {row['backend']} | {p['timers']} | {p['fires']} | {p['repeat_ms']} | failed | "
                f"- | - | - | - | - | - | {row['reason']} |"
            )
    lines.append("")

    tcp_rows = [r for r in payload["results"] if r["workload"] == "tcp"]
    lines.append("## TCP echo")
    lines.append("")
    lines.append("| Conns | Payload | Messages/conn | Impl | Backend | Status | Throughput (msg/s) | p50 RTT | p99 RTT | CPU% | Max RSS | Notes |")
    lines.append("| ---: | ---: | ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in tcp_rows:
        p = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            lines.append(
                f"| {p['connections']} | {p['payload']} B | {p['messages']} | "
                f"{row['impl']} | {row['backend']} | ok | "
                f"{fmt_rate(m['throughput_per_s'])} | {fmt_ns(m['p50_ns'])} | "
                f"{fmt_ns(m['p99_ns'])} | {m['cpu_percent']:.1f}% | "
                f"{fmt_rss(m['max_rss_kb'])} | |"
            )
        else:
            lines.append(
                f"| {p['connections']} | {p['payload']} B | {p['messages']} | "
                f"{row['impl']} | {row['backend']} | failed | - | - | - | - | - | "
                f"{row['reason']} |"
            )
    lines.append("")

    pipeline_rows = [r for r in payload["results"] if r["workload"] == "pipeline"]
    lines.append("## Pipelined request/response echo")
    lines.append("")
    lines.append("| Conns | Depth | Payload | Impl | Backend | Status | Throughput (req/s) | p50 latency | p99 latency | Max latency | CPU% | Max RSS | Notes |")
    lines.append("| ---: | ---: | ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in pipeline_rows:
        p = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            lines.append(
                f"| {p['connections']} | {p['depth']} | {p['payload']} B | "
                f"{row['impl']} | {row['backend']} | ok | "
                f"{fmt_rate(m['throughput_per_s'])} | {fmt_ns(m['p50_ns'])} | "
                f"{fmt_ns(m['p99_ns'])} | {fmt_ns(m['max_ns'])} | "
                f"{m['cpu_percent']:.1f}% | {fmt_rss(m['max_rss_kb'])} | |"
            )
        else:
            lines.append(
                f"| {p['connections']} | {p['depth']} | {p['payload']} B | "
                f"{row['impl']} | {row['backend']} | failed | - | - | - | - | - | - | "
                f"{row['reason']} |"
            )
    lines.append("")

    file_rows = [r for r in payload["results"] if r["workload"] == "file"]
    lines.append("## Async file read/write")
    lines.append("")
    lines.append("| Op | Pattern | Size | Ops | Impl | Backend | Status | Throughput (ops/s) | MB/s | p50 latency | p99 latency | CPU% | Max RSS | Notes |")
    lines.append("| --- | --- | ---: | ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in file_rows:
        p = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            mb_s = m.get("bytes_per_s", 0.0) / 1e6
            lines.append(
                f"| {p['op']} | {p['pattern']} | {p['size']} B | {p['ops']} | "
                f"{row['impl']} | {row['backend']} | ok | "
                f"{fmt_rate(m['throughput_per_s'])} | {mb_s:,.1f} | "
                f"{fmt_ns(m['p50_ns'])} | {fmt_ns(m['p99_ns'])} | "
                f"{m['cpu_percent']:.1f}% | {fmt_rss(m['max_rss_kb'])} | |"
            )
        else:
            lines.append(
                f"| {p['op']} | {p['pattern']} | {p['size']} B | {p['ops']} | "
                f"{row['impl']} | {row['backend']} | failed | - | - | - | - | - | - | "
                f"{row['reason']} |"
            )
    lines.append("")

    udp_rows = [r for r in payload["results"] if r["workload"] == "udp"]
    lines.append("## UDP echo")
    lines.append("")
    lines.append("| Sockets/conns | Payload | Messages/conn | Impl | Backend | Status | Throughput (pkt/s) | p50 RTT | p99 RTT | CPU% | Max RSS | Notes |")
    lines.append("| ---: | ---: | ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in udp_rows:
        p = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            lines.append(
                f"| {p['connections']} | {p['payload']} B | {p['messages']} | "
                f"{row['impl']} | {row['backend']} | ok | "
                f"{fmt_rate(m['throughput_per_s'])} | {fmt_ns(m['p50_ns'])} | "
                f"{fmt_ns(m['p99_ns'])} | {m['cpu_percent']:.1f}% | "
                f"{fmt_rss(m['max_rss_kb'])} | |"
            )
        else:
            lines.append(
                f"| {p['connections']} | {p['payload']} B | {p['messages']} | "
                f"{row['impl']} | {row['backend']} | failed | - | - | - | - | - | "
                f"{row['reason']} |"
            )
    lines.append("")

    dns_rows = [r for r in payload["results"] if r["workload"] == "dns"]
    lines.append("## DNS burst (local mock resolver)")
    lines.append("")
    lines.append("| Lookups | Impl | Backend | Status | Throughput (resolves/s) | p50 latency | p99 latency | Max latency | CPU% | Max RSS | Notes |")
    lines.append("| ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in dns_rows:
        p = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            lines.append(
                f"| {p['lookups']} | {row['impl']} | {row['backend']} | ok | "
                f"{fmt_rate(m['throughput_per_s'])} | {fmt_ns(m['p50_ns'])} | "
                f"{fmt_ns(m['p99_ns'])} | {fmt_ns(m['max_ns'])} | "
                f"{m['cpu_percent']:.1f}% | {fmt_rss(m['max_rss_kb'])} | "
                f"validated={m.get('validated', '-')} |"
            )
        else:
            lines.append(
                f"| {p['lookups']} | {row['impl']} | {row['backend']} | failed | "
                f"- | - | - | - | - | - | {row['reason']} |"
            )
    lines.append("")

    dns_cache_rows = [r for r in payload["results"] if r["workload"] == "dns_cache"]
    lines.append("## DNS warm-cache lookups")
    lines.append("")
    lines.append("| Lookups | Entries | Impl | Backend | Status | Throughput (lookups/s) | p50 latency | p99 latency | Max latency | CPU% | Max RSS | Notes |")
    lines.append("| ---: | ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in dns_cache_rows:
        p = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            lines.append(
                f"| {p['lookups']} | {p['entries']} | {row['impl']} | {row['backend']} | ok | "
                f"{fmt_rate(m['throughput_per_s'])} | {fmt_ns(m['p50_ns'])} | "
                f"{fmt_ns(m['p99_ns'])} | {fmt_ns(m['max_ns'])} | "
                f"{m['cpu_percent']:.1f}% | {fmt_rss(m['max_rss_kb'])} | "
                f"validated={m.get('validated', '-')} |"
            )
        else:
            lines.append(
                f"| {p['lookups']} | {p['entries']} | {row['impl']} | {row['backend']} | failed | "
                f"- | - | - | - | - | - | {row['reason']} |"
            )
    lines.append("")

    rss_rows = [r for r in payload["results"] if r["workload"] == "rss"]
    lines.append("## RSS per 1k timers/connections")
    lines.append("")
    lines.append("| Kind | Units | Impl | Backend | Status | Max RSS | RSS/1k | CPU% | Notes |")
    lines.append("| --- | ---: | --- | --- | --- | ---: | ---: | ---: | --- |")
    for row in rss_rows:
        p = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            if p.get("kind") == "timers":
                units = p["timers"]
                per = m.get("rss_kb_per_1k_timers")
                label = "timers"
            else:
                units = p["connections"]
                per = m.get("rss_kb_per_1k_connections")
                label = "connections"
            lines.append(
                f"| {label} | {units} | {row['impl']} | {row['backend']} | ok | "
                f"{fmt_rss(m['max_rss_kb'])} | {fmt_rss(per)} | "
                f"{m['cpu_percent']:.1f}% | |"
            )
        else:
            lines.append(
                f"| {p.get('kind', '?')} | - | {row['impl']} | {row['backend']} | failed | "
                f"- | - | - | {row['reason']} |"
            )
    lines.append("")

    gate = payload.get("gate")
    if gate:
        lines.append("## Phase 1 gate")
        lines.append("")
        lines.append(
            f"Overall: **{gate['status']}** — per-cell throughput >= "
            f"{gate['criteria']['throughput_min_ratio']}x, p50/p99 latency <= "
            f"{gate['criteria']['latency_max_ratio']}x of the better reference, "
            f"RSS <= {gate['criteria'].get('rss_max_ratio', 1.05)}x of the better "
            f"reference, geomean throughput >= "
            f"{gate['criteria']['geomean_throughput_min_ratio']}x."
        )
        lines.append("")
        lines.append(
            f"Geomean throughput ratio: {gate['geomean_throughput_ratio']}; "
            f"geomean p99 ratio: {gate['geomean_p99_ratio']}."
        )
        lines.append("")
        lines.append("| Workload | Params | Status | Throughput/RSS ratio (better ref) | p50 ratio | p99 ratio |")
        lines.append("| --- | --- | --- | ---: | ---: | ---: |")
        for e in gate["rows"]:
            if e.get("status") == "incomplete":
                lines.append(
                    f"| {e['workload']} | `{e['params']}` | incomplete | - | - | - |"
                )
                continue
            if e.get("kind") == "rss":
                lines.append(
                    f"| {e['workload']} | `{e['params']}` | {e['status']} | "
                    f"rss {e['rss_ratio']:.4f}x ({e['best_ref_rss_impl']}) | - | - |"
                )
                continue
            lines.append(
                f"| {e['workload']} | `{e['params']}` | {e['status']} | "
                f"{e['throughput_ratio']:.4f}x ({e['best_ref_throughput_impl']}) | "
                f"{e['p50_ratio']:.4f}x ({e['best_ref_p50_impl']}) | "
                f"{e['p99_ratio']:.4f}x ({e['best_ref_p99_impl']}) |"
            )
        lines.append("")

    phase2 = payload.get("phase2")
    if phase2:
        lines.append("## Phase 2 target (+30-50%)")
        lines.append("")
        lines.append(f"Overall: **{phase2['status']}** — {phase2['reason']}")
        lines.append("")
        lines.append(
            f"Measured-cell geomean throughput uplift: "
            f"{phase2['geomean_throughput_uplift']:+.4f}; "
            f"geomean p99 reduction: {phase2['geomean_p99_reduction']:+.4f}. "
            f"Classes with >= +30% uplift: {phase2['classes_with_uplift_30pct']}; "
            f">= +50%: {phase2['classes_with_uplift_50pct']}."
        )
        lines.append("")
        lines.append("| Workload class | Cells | Geomean throughput ratio | Uplift | Geomean p99 ratio | p99 reduction | Phase 1 parity |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | --- |")
        for c in phase2["classes"]:
            lines.append(
                f"| {c['workload']} | {c['cells']} | {c['geomean_throughput_ratio']}x | "
                f"{c['geomean_throughput_uplift']:+.4f} | {c['geomean_p99_ratio']}x | "
                f"{c['geomean_p99_reduction']:+.4f} | "
                f"{'pass' if c['phase1_parity'] else 'fail'} |"
            )
        lines.append("")
        lines.append("Target workload classes: " + "; ".join(
            f"{k}={v}" for k, v in phase2["target_classes"].items()
        ))
        lines.append("")
        lines.append("Unverified workloads/classes:")
        for item in phase2["unverified_workloads"]:
            lines.append(f"- {item}")
        lines.append("")
    return "\n".join(lines)


def start_dns_mock(repo, allowed_cpus):
    script = os.path.join(repo, "bench", "dns_mock.py")
    if not os.path.isfile(script):
        return None, None, f"missing mock script {script}"
    other_cpu = allowed_cpus[-1] if len(allowed_cpus) > 1 else None

    def preexec():
        if other_cpu is not None:
            try:
                os.sched_setaffinity(0, {other_cpu})
            except OSError:
                pass

    try:
        proc = subprocess.Popen(
            [sys.executable, script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            preexec_fn=preexec,
        )
    except OSError as exc:
        return None, None, f"spawn failed: {exc}"
    deadline = time.monotonic() + 10.0
    line = ""
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            err = ""
            try:
                err = proc.stderr.read().strip()
            except Exception:
                pass
            return None, None, f"mock exited early rc={proc.returncode}: {shorten(err)}"
        ready, _, _ = select.select([proc.stdout], [], [], 0.1)
        if ready:
            line = proc.stdout.readline().strip()
            if line.startswith("DNS_MOCK_PORT "):
                break
            line = ""
    if not line.startswith("DNS_MOCK_PORT "):
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        return None, None, "mock did not report DNS_MOCK_PORT"
    try:
        port = int(line.split()[1])
    except (ValueError, IndexError):
        return None, None, f"invalid mock port line: {line}"
    return proc, {"port": port, "cpu": other_cpu if other_cpu is not None else "shared"}, ""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=sorted(MODE_CONFIG), required=True)
    parser.add_argument("--reps", type=int, default=0)
    parser.add_argument(
        "--anl-mode",
        choices=["native", "interpreter", "both"],
        default="native",
    )
    parser.add_argument("--build-dir", required=True)
    parser.add_argument("--results-dir", required=True)
    parser.add_argument("--status-file", required=True)
    parser.add_argument("--meta-file", required=True)
    parser.add_argument("--no-pin", action="store_true")
    parser.add_argument("--timeout", type=float, default=0.0)
    args = parser.parse_args()

    cfg = MODE_CONFIG[args.mode]
    reps = args.reps if args.reps > 0 else cfg["reps"]
    timeout_s = args.timeout if args.timeout > 0 else (
        120.0 if args.mode == "quick" else 600.0
    )

    meta = read_meta(args.meta_file)
    status_map = read_status(args.status_file)
    time_bin = find_gnu_time()
    repo = meta.get("repo", os.getcwd())

    pinned_cpu = None
    try:
        allowed_cpus = sorted(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        allowed_cpus = []
    if not args.no_pin:
        try:
            if allowed_cpus:
                os.sched_setaffinity(0, {allowed_cpus[0]})
                pinned_cpu = allowed_cpus[0]
        except (AttributeError, OSError):
            pinned_cpu = None

    impls = []
    if args.anl_mode in ("native", "both"):
        impls.append("anio")
    if args.anl_mode in ("interpreter", "both"):
        impls.append("anio-interp")
    impls.extend(["libuv", "asio"])
    impls = [i for i in IMPL_ORDER if i in impls]

    base_env = os.environ.copy()
    rows = []

    dns_mock_proc = None
    dns_mock_info = None
    dns_mock_error = ""
    need_dns = (len(cfg.get("dns", {})) > 0 or len(cfg.get("dns_cache", {})) > 0) and any(
        status_map.get((IMPL_META[i]["status_key"], w), {}).get("status") == "ok"
        for i in impls for w in ("dns", "dns_cache")
    )
    if need_dns:
        dns_mock_proc, dns_mock_info, dns_mock_error = start_dns_mock(repo, allowed_cpus)
        if dns_mock_info is not None:
            meta["dns_port"] = str(dns_mock_info["port"])
        else:
            meta["dns_mock_error"] = dns_mock_error

    cells = []
    cells.append(("timer", dict(cfg["timer"])))
    cells.append(("timer_cancel", dict(cfg["timer_cancel"])))
    cells.append(("timer_repeat", dict(cfg["timer_repeat"])))
    for connections in cfg["tcp"]["connections"]:
        for payload in cfg["tcp"]["payloads"]:
            cells.append(("tcp", {
                "connections": connections,
                "messages": cfg["tcp"]["messages"],
                "payload": payload,
            }))
    for extra in cfg["tcp"].get("extra_cells", []):
        cells.append(("tcp", dict(extra)))
    cells.append(("pipeline", dict(cfg["pipeline"])))
    for size in cfg["file"]["sizes"]:
        count = cfg["file"]["counts"][str(size)]
        for pattern in cfg["file"]["patterns"]:
            for fop in cfg["file"]["ops"]:
                cells.append(("file", {
                    "size": size,
                    "ops": count,
                    "pattern": pattern,
                    "op": fop,
                    "workers": cfg["file"]["workers"],
                    "inflight": cfg["file"]["inflight"],
                }))
    for connections in cfg["udp"]["connections"]:
        for payload in cfg["udp"]["payloads"]:
            cells.append(("udp", {
                "connections": connections,
                "messages": cfg["udp"]["messages"],
                "payload": payload,
            }))
    cells.append(("dns", dict(cfg["dns"])))
    cells.append(("dns_cache", dict(cfg["dns_cache"])))
    cells.append(("rss", {
        "kind": "timers",
        "timers": cfg["rss"]["timers"],
        "delay_ms": 0,
    }))
    cells.append(("rss", {
        "kind": "connections",
        "connections": cfg["rss"]["connections"],
        "messages": 1,
        "payload": cfg["rss"]["payload"],
    }))

    try:
        for workload, cell in cells:
            driver = driver_workload(workload, cell)
            for impl in impls:
                status_key = IMPL_META[impl]["status_key"]
                rows.append(
                    execute_row(
                        impl,
                        workload,
                        cell,
                        status_map.get((status_key, driver)),
                        meta,
                        reps,
                        timeout_s,
                        base_env,
                        time_bin,
                    )
                )
    finally:
        if dns_mock_proc is not None:
            try:
                dns_mock_proc.terminate()
                dns_mock_proc.wait(timeout=2)
            except Exception:
                try:
                    dns_mock_proc.kill()
                except Exception:
                    pass

    now = datetime.datetime.now()
    date_str = now.date().isoformat()
    host_raw = socket.gethostname() or "unknown-host"
    host = re.sub(r"[^A-Za-z0-9._-]+", "-", host_raw).strip("-") or "host"
    uname = platform.uname()

    libuv_meta = {
        "status": meta.get("libuv_status", "unknown"),
        "reason": meta.get("libuv_reason", ""),
        "version": meta.get("libuv_version", "unknown"),
        "source": meta.get("libuv_source", "unknown"),
        "tag": meta.get("libuv_tag", "unknown"),
        "commit": meta.get("libuv_commit", "unknown"),
    }
    asio_meta = {
        "status": meta.get("asio_status", "unknown"),
        "reason": meta.get("asio_reason", ""),
        "version": meta.get("asio_version", "unknown"),
        "source": meta.get("asio_source", "unknown"),
        "tag": meta.get("asio_tag", "unknown"),
        "commit": meta.get("asio_commit", "unknown"),
    }
    gate = compute_gate(rows)
    payload = {
        "schema": 2,
        "date": date_str,
        "timestamp": now.isoformat(timespec="seconds"),
        "mode": args.mode,
        "reps": reps,
        "host": host,
        "kernel": f"{uname.system} {uname.release} {uname.version}",
        "arch": uname.machine,
        "cpu_model": read_cpu_model(),
        "cpu_count": os.cpu_count(),
        "pinned_cpu": pinned_cpu,
        "compiler": {
            "cc_path": meta.get("cc_path", ""),
            "cc_version": meta.get("cc_version", ""),
            "cxx_path": meta.get("cxx_path", ""),
            "cxx_version": meta.get("cxx_version", ""),
            "anlangc_path": meta.get("anlangc_path", ""),
            "anlangc_version": meta.get("anlangc_version", ""),
        },
        "flags": {
            "anio": meta.get("flags_anio", ""),
            "ref_c": meta.get("flags_ref_c", ""),
            "ref_cxx": meta.get("flags_ref_cxx", ""),
            "libuv": meta.get("flags_libuv", ""),
            "asio": meta.get("flags_asio", ""),
        },
        "command": meta.get("command", " ".join(sys.argv)),
        "runner_args": sys.argv[1:],
        "measurement": {
            "cpu": "wait4(2) rusage of timed process tree",
            "max_rss": (
                "GNU time %M (child max RSS)"
                if time_bin is not None
                else "wait4(2) ru_maxrss (may include pre-exec parent high-water)"
            ),
            "driver_metrics": "reported by each driver's BENCH_RESULT line",
            "repetition_aggregation": "median across raw runs; raw runs retained",
        },
        "dns_mock": dns_mock_info if dns_mock_info is not None else (
            {"status": "unavailable", "reason": dns_mock_error} if dns_mock_error else None
        ),
        "deps": {"libuv": libuv_meta, "asio": asio_meta},
        "commits": {
            "anio": git_head(repo),
            "libuv": (
                libuv_meta["commit"] if libuv_meta["commit"] != "unknown"
                else libuv_meta["version"]
            ),
            "asio": (
                asio_meta["commit"] if asio_meta["commit"] != "unknown"
                else asio_meta["version"]
            ),
        },
        "results": rows,
        "gate": gate,
        "phase2": compute_phase2(rows, gate),
    }

    os.makedirs(args.results_dir, exist_ok=True)
    stem = f"{date_str}-{host}"
    json_path = os.path.join(args.results_dir, stem + ".json")
    md_path = os.path.join(args.results_dir, stem + ".md")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=False)
        f.write("\n")
    markdown = render_markdown(payload)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(markdown + "\n")

    print(markdown)
    print(f"\nWrote {json_path}")
    print(f"Wrote {md_path}")

    anio_failed = [
        r for r in rows
        if r["impl"] in ("anio", "anio-interp") and r["status"] != "ok"
    ]
    if anio_failed:
        print(
            f"ERROR: {len(anio_failed)} anio row(s) failed; see JSON reasons",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
