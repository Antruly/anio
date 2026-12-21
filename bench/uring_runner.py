#!/usr/bin/env python3
"""Run the Linux io_uring vs epoll benchmark harness and evaluate its gate.

Invoked by bench/run_uring.sh after it has built the pure-AnLang AnLang
drivers. Each row runs one driver with ANIO_BACKEND=epoll or io_uring (and,
optionally, in interpreter mode), captures wall time, CPU and max RSS with
wait4(2)/GNU time, parses the driver's BENCH_RESULT line, takes medians across
repetitions and writes:

  bench/results/linux-<yyyy-mm-dd>-<host>.json
  bench/results/linux-<yyyy-mm-dd>-<host>.md

No numbers are synthesized. If io_uring is unavailable (for example
ANIO_IO_URING_DISABLE=1) or a requested io_uring loop falls back to epoll, the
io_uring rows are recorded as "skip" with an explicit SKIP/fallback reason and
the epoll rows still run. The gate compares io_uring against epoll per cell;
exceeding the configured thresholds prints the measured values and exits
non-zero. The Phase 2 +30-50% evaluation is recorded as measured, never
assumed.
"""
import argparse
import datetime
import json
import math
import os
import platform
import re
import socket
import statistics
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import runner as base_runner  # noqa: E402

MODE_CONFIG = {
    "quick": {
        "reps": 1,
        "timer": {"timers": 20, "delay_ms": 0},
        "tcp": {
            "connections": [1],
            "payloads": [64],
            "messages": 1,
        },
        "op": {"ops": 20, "batch": 8},
    },
    "full": {
        "reps": 5,
        "timer": {"timers": 100000, "delay_ms": 0},
        "tcp": {
            "connections": [1, 16],
            "payloads": [64, 4096],
            "messages": 200,
        },
        "op": {"ops": 100000, "batch": 2048},
    },
}

BACKENDS = [("epoll", 1), ("io_uring", 3)]


def read_meta(path):
    return base_runner.read_meta(path)


def read_status(path):
    return base_runner.read_status(path)


def probe_code_name(code):
    names = {38: "ENOSYS", 22: "EINVAL", 1: "EPERM", 13: "EACCES"}
    return f"{names[code]}({code})" if code in names else str(code)


def run_probe(status_map, meta, env, timeout_s):
    info = {
        "available": False,
        "probe_code": None,
        "probe_raw_code": None,
        "disable_env": bool(os.environ.get("ANIO_IO_URING_DISABLE", "") not in ("", "0")),
        "exec_mode": None,
        "probe_line": "",
    }
    for mode in ("native", "interpreter"):
        st = status_map.get((mode, "probe"))
        if not st or st["status"] != "ok" or not st.get("path"):
            continue
        path = st["path"]
        if mode == "native":
            if not os.path.exists(path):
                continue
            argv = [path]
            child_env = dict(env)
        else:
            anlang_bin = meta.get("anlang_bin", "")
            if not anlang_bin or not os.path.exists(path):
                continue
            argv = [anlang_bin, "run", path]
            child_env = dict(env)
            stdlib = meta.get("stdlib", "")
            if stdlib:
                old = child_env.get("ANLANG_INCLUDE_PATH", "")
                child_env["ANLANG_INCLUDE_PATH"] = (
                    f"{stdlib}:{old}" if old else stdlib
                )
        res = base_runner.run_child(argv, child_env, timeout_s, None)
        line = ""
        for candidate in res["stdout"].splitlines():
            if candidate.startswith("URING_PROBE "):
                line = candidate.strip()
                break
        if not line:
            continue
        parsed = {}
        for token in line.split()[1:]:
            if "=" in token:
                k, v = token.split("=", 1)
                try:
                    parsed[k] = int(v)
                except ValueError:
                    parsed[k] = v
        info["exec_mode"] = mode
        info["probe_line"] = line
        info["probe_code"] = parsed.get("probe")
        info["probe_raw_code"] = parsed.get("raw")
        info["available"] = parsed.get("probe") == 0 and parsed.get("raw") == 0
        break
    if info["probe_code"] is None:
        info["probe_code"] = -1
        info["probe_raw_code"] = -1
    if not info["available"]:
        if info["disable_env"]:
            info["skip_reason"] = (
                "SKIP io_uring unavailable: ANIO_IO_URING_DISABLE=1 "
                f"(probe={probe_code_name(info['probe_code'])}, fallback=epoll)"
            )
        else:
            info["skip_reason"] = (
                "SKIP io_uring unavailable "
                f"(probe={probe_code_name(info['probe_code'])}, fallback=epoll)"
            )
    return info


def driver_args(workload, params):
    if workload == "timer":
        return [
            "--timers", str(params["timers"]),
            "--delay-ms", str(params["delay_ms"]),
        ]
    if workload == "tcp":
        return [
            "--connections", str(params["connections"]),
            "--messages", str(params["messages"]),
            "--payload", str(params["payload"]),
        ]
    if workload == "op":
        return [
            "--ops", str(params["ops"]),
            "--batch", str(params.get("batch", 2048)),
        ]
    raise ValueError(f"unknown workload: {workload}")


def expected_count(workload, params):
    if workload == "timer":
        return "fired", params["timers"]
    if workload == "tcp":
        return "completed", params["connections"] * params["messages"]
    if workload == "op":
        return "completed", params["ops"]
    raise ValueError(f"unknown workload: {workload}")


def build_argv(exec_mode, path, args, meta, base_env):
    if exec_mode == "interpreter":
        argv = [meta.get("anlang_bin", ""), "run", path, "--"] + args
        env = dict(base_env)
        stdlib = meta.get("stdlib", "")
        if stdlib:
            old = env.get("ANLANG_INCLUDE_PATH", "")
            env["ANLANG_INCLUDE_PATH"] = f"{stdlib}:{old}" if old else stdlib
        return argv, env
    return [path] + args, dict(base_env)


def make_skip_row(workload, params, exec_mode, backend, backend_id, reason,
                  probe_info):
    return {
        "workload": workload,
        "impl": "anio",
        "exec_mode": exec_mode,
        "backend": backend,
        "backend_id": backend_id,
        "params": dict(params),
        "reps": 0,
        "status": "skip",
        "reason": reason,
        "fallback": True,
        "probe_code": probe_info.get("probe_code"),
        "runs": [],
    }


def execute_row(workload, params, exec_mode, backend, backend_id, status_map,
                meta, reps, timeout_s, base_env, time_bin, probe_info):
    row = {
        "workload": workload,
        "impl": "anio",
        "exec_mode": exec_mode,
        "backend": backend,
        "backend_id": backend_id,
        "params": dict(params),
        "reps": 0,
        "status": "failed",
        "reason": "",
    }
    if backend == "io_uring" and not probe_info.get("available", False):
        return make_skip_row(
            workload, params, exec_mode, backend, backend_id,
            probe_info.get("skip_reason", "SKIP io_uring unavailable"),
            probe_info,
        )
    status_info = status_map.get((exec_mode, workload))
    if status_info is None:
        row["reason"] = "driver status not recorded by bench/run_uring.sh"
        return row
    if status_info["status"] != "ok":
        row["reason"] = status_info["reason"] or "driver unavailable"
        return row
    path = status_info.get("path", "")
    if not path or not os.path.exists(path):
        row["reason"] = f"driver binary/module missing: {path or '(empty path)'}"
        return row

    args = driver_args(workload, params)
    env = dict(base_env)
    env.pop("ANIO_BACKEND", None)
    env["ANIO_BACKEND"] = backend
    argv, env = build_argv(exec_mode, path, args, meta, env)
    expected_key, expected_val = expected_count(workload, params)

    run_records = []
    for rep in range(reps):
        res = base_runner.run_child(argv, env, timeout_s, time_bin)
        if res["timed_out"]:
            row["reason"] = f"timed out after {timeout_s:.0f}s on rep {rep + 1}"
            return row
        if res["returncode"] != 0:
            detail = base_runner.shorten(res["stderr"] or res["stdout"])
            row["reason"] = (
                f"exit {res['returncode']} on rep {rep + 1}"
                + (f": {detail}" if detail else "")
            )
            return row
        parsed = base_runner.parse_kv_line(res["stdout"])
        if parsed is None:
            detail = base_runner.shorten(res["stderr"] or res["stdout"])
            row["reason"] = (
                f"missing BENCH_RESULT line on rep {rep + 1}"
                + (f": {detail}" if detail else "")
            )
            return row
        if parsed.get(expected_key) != expected_val:
            row["reason"] = (
                f"incomplete workload on rep {rep + 1}: "
                f"{expected_key}={parsed.get(expected_key)} expected {expected_val}"
            )
            return row
        if workload == "op" and parsed.get("ops") != params["ops"]:
            row["reason"] = (
                f"incomplete op workload on rep {rep + 1}: "
                f"ops={parsed.get('ops')} expected {params['ops']}"
            )
            return row

        reported_backend = parsed.get("backend")
        fallback_errno = parsed.get("fallback_errno", 0)
        if backend == "io_uring" and reported_backend == 1 and fallback_errno:
            return make_skip_row(
                workload, params, exec_mode, backend, backend_id,
                "SKIP io_uring fell back to epoll: "
                f"fallback_errno={fallback_errno} "
                f"({probe_code_name(fallback_errno)})",
                probe_info,
            )
        if reported_backend != backend_id:
            row["reason"] = (
                f"backend mismatch on rep {rep + 1}: requested "
                f"{backend}({backend_id}) but driver reported "
                f"backend={reported_backend} fallback_errno={fallback_errno}"
            )
            return row
        if backend == "epoll" and fallback_errno:
            row["reason"] = (
                f"unexpected fallback_errno={fallback_errno} on epoll rep {rep + 1}"
            )
            return row
        if backend == "io_uring" and fallback_errno:
            row["reason"] = (
                f"unexpected fallback_errno={fallback_errno} on io_uring rep {rep + 1}"
            )
            return row

        elapsed_ns = parsed.get("elapsed_ns", 0)
        if not isinstance(elapsed_ns, int) or elapsed_ns <= 0:
            row["reason"] = f"invalid elapsed_ns on rep {rep + 1}"
            return row
        throughput = expected_val / (elapsed_ns / 1e9)
        record = {
            "run": rep + 1,
            "count": parsed.get(expected_key),
            "expected_count": expected_val,
            "elapsed_ns": elapsed_ns,
            "throughput_per_s": round(throughput, 3),
            "p50_ns": parsed.get("p50_ns"),
            "p99_ns": parsed.get("p99_ns"),
            "max_ns": parsed.get("max_ns"),
            "backend_reported": reported_backend,
            "fallback_errno": fallback_errno,
            "cpu_seconds": round(res["cpu_seconds"], 6),
            "cpu_percent": round(res["cpu_percent"], 3),
            "max_rss_kb": res["max_rss_kb"],
            "wall_ns": res["wall_ns"],
        }
        if workload == "timer":
            record["schedule_ns"] = parsed.get("schedule_ns")
        run_records.append(record)

    row["reps"] = len(run_records)
    row["runs"] = run_records
    row["status"] = "ok"
    metrics = {
        "count": expected_val,
        "throughput_per_s": base_runner.median_float(
            [r["throughput_per_s"] for r in run_records], 3
        ),
        "p50_ns": base_runner.median_int([r["p50_ns"] for r in run_records]),
        "p99_ns": base_runner.median_int([r["p99_ns"] for r in run_records]),
        "max_ns": base_runner.median_int([r["max_ns"] for r in run_records]),
        "elapsed_ns": base_runner.median_int([r["elapsed_ns"] for r in run_records]),
        "cpu_seconds": base_runner.median_float(
            [r["cpu_seconds"] for r in run_records], 6
        ),
        "cpu_percent": base_runner.median_float(
            [r["cpu_percent"] for r in run_records], 3
        ),
        "max_rss_kb": base_runner.median_int([r["max_rss_kb"] for r in run_records]),
    }
    if workload == "timer":
        metrics["schedule_ns"] = base_runner.median_int(
            [r["schedule_ns"] for r in run_records]
        )
    row["metrics"] = metrics
    return row


def geomean(values):
    if not values:
        return None
    return math.exp(sum(math.log(v) for v in values) / len(values))


def compute_gate(rows, criteria):
    cells = {}
    for row in rows:
        key = (
            row["exec_mode"],
            row["workload"],
            json.dumps(row["params"], sort_keys=True),
        )
        cells.setdefault(key, {})[row["backend"]] = row

    entries = []
    tput_ratios = []
    p50_ratios = []
    p99_ratios = []
    rss_ratios = []
    skipped = False
    for (exec_mode, workload, pkey), impls in sorted(cells.items()):
        params = json.loads(pkey)
        ep = impls.get("epoll")
        ur = impls.get("io_uring")
        entry = {
            "workload": workload,
            "params": params,
            "exec_mode": exec_mode,
        }
        if (ep is not None and ep.get("status") == "skip") or (
            ur is not None and ur.get("status") == "skip"
        ):
            entry["status"] = "skip"
            entry["reason"] = (
                (ur or {}).get("reason") or (ep or {}).get("reason")
                or "SKIP io_uring unavailable"
            )
            skipped = True
            entries.append(entry)
            continue
        if (ep is None or ep.get("status") != "ok"
                or ur is None or ur.get("status") != "ok"):
            entry["status"] = "incomplete"
            reasons = []
            for label, r in (("epoll", ep), ("io_uring", ur)):
                if r is None:
                    reasons.append(f"{label}: missing row")
                elif r.get("status") != "ok":
                    reasons.append(f"{label}: {r.get('reason', r.get('status'))}")
            entry["reason"] = "; ".join(reasons)
            entries.append(entry)
            continue
        em = ep["metrics"]
        um = ur["metrics"]
        ratio_t = um["throughput_per_s"] / max(em["throughput_per_s"], 1e-9)
        ratio_p50 = um["p50_ns"] / max(em["p50_ns"], 1)
        ratio_p99 = um["p99_ns"] / max(em["p99_ns"], 1)
        ratio_rss = um["max_rss_kb"] / max(em["max_rss_kb"], 1)
        checks = {
            "throughput": ratio_t >= criteria["min_throughput_ratio"],
            "p50": ratio_p50 <= criteria["max_latency_ratio"],
            "p99": ratio_p99 <= criteria["max_latency_ratio"],
        }
        if criteria.get("max_rss_ratio") is not None:
            checks["rss"] = ratio_rss <= criteria["max_rss_ratio"]
        entry.update({
            "status": "ok" if all(checks.values()) else "fail",
            "epoll_throughput_per_s": em["throughput_per_s"],
            "io_uring_throughput_per_s": um["throughput_per_s"],
            "throughput_ratio": round(ratio_t, 4),
            "throughput_pass": checks["throughput"],
            "epoll_p50_ns": em["p50_ns"],
            "io_uring_p50_ns": um["p50_ns"],
            "p50_ratio": round(ratio_p50, 4),
            "p50_pass": checks["p50"],
            "epoll_p99_ns": em["p99_ns"],
            "io_uring_p99_ns": um["p99_ns"],
            "p99_ratio": round(ratio_p99, 4),
            "p99_pass": checks["p99"],
            "epoll_max_rss_kb": em["max_rss_kb"],
            "io_uring_max_rss_kb": um["max_rss_kb"],
            "rss_ratio": round(ratio_rss, 4),
            "epoll_cpu_percent": em["cpu_percent"],
            "io_uring_cpu_percent": um["cpu_percent"],
        })
        if "rss" in checks:
            entry["rss_pass"] = checks["rss"]
        tput_ratios.append(ratio_t)
        p50_ratios.append(ratio_p50)
        p99_ratios.append(ratio_p99)
        rss_ratios.append(ratio_rss)
        entries.append(entry)

    geo_t = geomean(tput_ratios)
    geo_p50 = geomean(p50_ratios)
    geo_p99 = geomean(p99_ratios)
    geo_rss = geomean(rss_ratios)
    ok_entries = [e for e in entries if e.get("status") in ("ok", "fail")]
    all_pass = bool(ok_entries) and all(e.get("status") == "ok" for e in ok_entries)
    if skipped and not ok_entries:
        status = "SKIP"
    elif not ok_entries:
        status = "INCOMPLETE"
    elif all_pass:
        status = "PASS"
    else:
        status = "FAIL"
    return {
        "criteria": {
            "min_throughput_ratio": criteria["min_throughput_ratio"],
            "max_latency_ratio": criteria["max_latency_ratio"],
            "max_rss_ratio": criteria.get("max_rss_ratio"),
            "comparison": "io_uring / epoll per workload cell; ratios < 1 mean io_uring is slower (throughput) or lower latency",
        },
        "rows": entries,
        "geomean_throughput_ratio": (
            round(geo_t, 4) if geo_t is not None else None
        ),
        "geomean_p50_ratio": round(geo_p50, 4) if geo_p50 is not None else None,
        "geomean_p99_ratio": round(geo_p99, 4) if geo_p99 is not None else None,
        "geomean_rss_ratio": round(geo_rss, 4) if geo_rss is not None else None,
        "skipped_cells": skipped,
        "status": status,
    }


def compute_phase2(gate):
    ok = [
        e for e in gate["rows"]
        if e.get("status") in ("ok", "fail")
        and "throughput_ratio" in e
    ]
    if not ok:
        return {
            "target_geomean_uplift_pct": 30.0,
            "target_single_workload_uplift_pct": 50.0,
            "met": False,
            "status": "UNKNOWN",
            "reason": "no io_uring vs epoll cells were measured",
        }
    geo_t = geomean([e["throughput_ratio"] for e in ok])
    geo_p99 = geomean([e["p99_ratio"] for e in ok])
    geo_p50 = geomean([e["p50_ratio"] for e in ok])
    max_t = max(e["throughput_ratio"] for e in ok)
    min_p99 = min(e["p99_ratio"] for e in ok)
    uplift_pct = (geo_t - 1.0) * 100.0
    max_uplift_pct = (max_t - 1.0) * 100.0
    p99_reduction_pct = (1.0 - geo_p99) * 100.0
    p50_reduction_pct = (1.0 - geo_p50) * 100.0
    met_throughput = uplift_pct >= 30.0 and max_uplift_pct >= 50.0
    met_latency = p99_reduction_pct >= 30.0 and geo_t >= 0.97
    met = bool(met_throughput or met_latency)
    reasons = []
    if not met_throughput:
        reasons.append(
            f"geomean throughput uplift {uplift_pct:.1f}% < +30% "
            f"or best cell uplift {max_uplift_pct:.1f}% < +50%"
        )
    if not met_latency:
        reasons.append(
            f"geomean p99 reduction {p99_reduction_pct:.1f}% < 30%"
        )
    return {
        "target_geomean_uplift_pct": 30.0,
        "target_single_workload_uplift_pct": 50.0,
        "geomean_throughput_ratio": round(geo_t, 4),
        "geomean_throughput_uplift_pct": round(uplift_pct, 2),
        "best_cell_throughput_ratio": round(max_t, 4),
        "best_cell_throughput_uplift_pct": round(max_uplift_pct, 2),
        "geomean_p50_ratio": round(geo_p50, 4),
        "geomean_p50_reduction_pct": round(p50_reduction_pct, 2),
        "geomean_p99_ratio": round(geo_p99, 4),
        "geomean_p99_reduction_pct": round(p99_reduction_pct, 2),
        "best_cell_p99_ratio": round(min_p99, 4),
        "met": met,
        "status": "MET" if met else "NOT_MET",
        "reason": "; ".join(reasons) if reasons else "target criteria met",
    }


def render_markdown(payload):
    lines = []
    lines.append(
        f"# anio Linux io_uring vs epoll benchmark — {payload['date']} on {payload['host']}"
    )
    lines.append("")
    lines.append(
        f"- Mode: `{payload['mode']}` ({payload['reps']} repetition(s) per row); "
        f"AnLang modes: {', '.join(payload['anl_modes'])}"
    )
    lines.append(f"- Kernel: `{payload['kernel']}`")
    lines.append(f"- CPU: {payload['cpu_model']} ({payload['cpu_count']} logical CPUs)")
    lines.append(
        "- Pinned CPU: "
        f"{payload['pinned_cpu'] if payload['pinned_cpu'] is not None else 'not pinned'}"
    )
    lines.append(f"- Compiler: {payload['compiler'].get('anlangc_version', 'unknown')}")
    lines.append(f"- Flags: `{payload['flags']['anio']}`")
    lines.append(f"- anio commit: `{payload['commits'].get('anio', 'unknown')}`")
    lines.append(f"- Command: `{payload['command']}`")
    probes = payload["probes"]
    lines.append(
        f"- io_uring probe: code={probes.get('probe_code')} "
        f"raw={probes.get('probe_raw_code')} available={probes.get('available')}"
    )
    if probes.get("skip_reason"):
        lines.append(f"- Marker: `{probes['skip_reason']}`")
    lines.append("")

    for workload, title in (
        ("timer", "Timer storm (one-shot)"),
        ("tcp", "Loopback TCP echo"),
        ("op", "Operation model lifecycle"),
    ):
        wrows = [r for r in payload["results"] if r["workload"] == workload]
        if not wrows:
            continue
        lines.append(f"## {title}")
        lines.append("")
        if workload == "timer":
            lines.append(
                "| Exec | Backend | Timers | Status | Throughput (timers/s) | "
                "p50 | p99 | Max | CPU% | Max RSS | Notes |"
            )
            lines.append(
                "| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |"
            )
            for r in wrows:
                p = r["params"]
                if r["status"] == "ok":
                    m = r["metrics"]
                    lines.append(
                        f"| {r['exec_mode']} | {r['backend']} | {p['timers']} | ok | "
                        f"{base_runner.fmt_rate(m['throughput_per_s'])} | "
                        f"{base_runner.fmt_ns(m['p50_ns'])} | "
                        f"{base_runner.fmt_ns(m['p99_ns'])} | "
                        f"{base_runner.fmt_ns(m['max_ns'])} | "
                        f"{m['cpu_percent']:.1f}% | "
                        f"{base_runner.fmt_rss(m['max_rss_kb'])} | |"
                    )
                else:
                    lines.append(
                        f"| {r['exec_mode']} | {r['backend']} | {p['timers']} | "
                        f"{r['status']} | - | - | - | - | - | - | {r['reason']} |"
                    )
            lines.append("")
        elif workload == "tcp":
            lines.append(
                "| Exec | Backend | Conns | Payload | Msgs/conn | Status | "
                "Throughput (msg/s) | p50 RTT | p99 RTT | CPU% | Max RSS | Notes |"
            )
            lines.append(
                "| --- | --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- |"
            )
            for r in wrows:
                p = r["params"]
                if r["status"] == "ok":
                    m = r["metrics"]
                    lines.append(
                        f"| {r['exec_mode']} | {r['backend']} | {p['connections']} | "
                        f"{p['payload']} B | {p['messages']} | ok | "
                        f"{base_runner.fmt_rate(m['throughput_per_s'])} | "
                        f"{base_runner.fmt_ns(m['p50_ns'])} | "
                        f"{base_runner.fmt_ns(m['p99_ns'])} | "
                        f"{m['cpu_percent']:.1f}% | "
                        f"{base_runner.fmt_rss(m['max_rss_kb'])} | |"
                    )
                else:
                    lines.append(
                        f"| {r['exec_mode']} | {r['backend']} | {p['connections']} | "
                        f"{p['payload']} B | {p['messages']} | {r['status']} | "
                        f"- | - | - | - | - | {r['reason']} |"
                    )
            lines.append("")
        else:
            lines.append(
                "| Exec | Backend | Ops | Status | Throughput (ops/s) | "
                "p50 | p99 | Max | CPU% | Max RSS | Notes |"
            )
            lines.append(
                "| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |"
            )
            for r in wrows:
                p = r["params"]
                if r["status"] == "ok":
                    m = r["metrics"]
                    lines.append(
                        f"| {r['exec_mode']} | {r['backend']} | {p['ops']} | ok | "
                        f"{base_runner.fmt_rate(m['throughput_per_s'])} | "
                        f"{base_runner.fmt_ns(m['p50_ns'])} | "
                        f"{base_runner.fmt_ns(m['p99_ns'])} | "
                        f"{base_runner.fmt_ns(m['max_ns'])} | "
                        f"{m['cpu_percent']:.1f}% | "
                        f"{base_runner.fmt_rss(m['max_rss_kb'])} | |"
                    )
                else:
                    lines.append(
                        f"| {r['exec_mode']} | {r['backend']} | {p['ops']} | "
                        f"{r['status']} | - | - | - | - | - | - | {r['reason']} |"
                    )
            lines.append("")

    gate = payload["gate"]
    lines.append("## Gate (io_uring vs epoll)")
    lines.append("")
    c = gate["criteria"]
    lines.append(
        f"Overall: **{gate['status']}** — per-cell io_uring/epoll throughput >= "
        f"{c['min_throughput_ratio']}x, p50/p99 ratio <= {c['max_latency_ratio']}x"
        + (
            f", max RSS ratio <= {c['max_rss_ratio']}x"
            if c.get("max_rss_ratio") is not None else ""
        )
        + "."
    )
    lines.append("")
    if gate.get("geomean_throughput_ratio") is not None:
        lines.append(
            f"Geomean throughput ratio: {gate['geomean_throughput_ratio']}x; "
            f"geomean p50 ratio: {gate['geomean_p50_ratio']}x; "
            f"geomean p99 ratio: {gate['geomean_p99_ratio']}x; "
            f"geomean RSS ratio: {gate['geomean_rss_ratio']}x."
        )
        lines.append("")
    lines.append(
        "| Exec | Workload | Params | Status | Tput epoll | Tput io_uring | "
        "Tput ratio | p50 epoll | p50 io_uring | p50 ratio | "
        "p99 epoll | p99 io_uring | p99 ratio | RSS epoll | RSS io_uring | RSS ratio |"
    )
    lines.append(
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | "
        "---: | ---: | ---: | ---: | ---: | ---: |"
    )
    for e in gate["rows"]:
        if e.get("status") in ("skip", "incomplete"):
            lines.append(
                f"| {e.get('exec_mode', '-')} | {e['workload']} | "
                f"`{e['params']}` | {e['status']} | - | - | - | - | - | - | "
                f"- | - | - | - | - | - |"
            )
            continue
        lines.append(
            f"| {e['exec_mode']} | {e['workload']} | `{e['params']}` | {e['status']} | "
            f"{base_runner.fmt_rate(e['epoll_throughput_per_s'])} | "
            f"{base_runner.fmt_rate(e['io_uring_throughput_per_s'])} | "
            f"{e['throughput_ratio']:.4f}x | "
            f"{base_runner.fmt_ns(e['epoll_p50_ns'])} | "
            f"{base_runner.fmt_ns(e['io_uring_p50_ns'])} | "
            f"{e['p50_ratio']:.4f}x | "
            f"{base_runner.fmt_ns(e['epoll_p99_ns'])} | "
            f"{base_runner.fmt_ns(e['io_uring_p99_ns'])} | "
            f"{e['p99_ratio']:.4f}x | "
            f"{base_runner.fmt_rss(e['epoll_max_rss_kb'])} | "
            f"{base_runner.fmt_rss(e['io_uring_max_rss_kb'])} | "
            f"{e['rss_ratio']:.4f}x |"
        )
    lines.append("")

    p2 = payload["phase2"]
    lines.append("## Phase 2 evaluation (+30–50%)")
    lines.append("")
    lines.append(f"Status: **{p2['status']}** — {p2['reason']}")
    if p2.get("status") != "UNKNOWN":
        lines.append("")
        lines.append(
            f"- Geomean throughput uplift: {p2['geomean_throughput_uplift_pct']:+.2f}% "
            f"(ratio {p2['geomean_throughput_ratio']:.4f}x)"
        )
        lines.append(
            f"- Best cell throughput uplift: {p2['best_cell_throughput_uplift_pct']:+.2f}% "
            f"(ratio {p2['best_cell_throughput_ratio']:.4f}x)"
        )
        lines.append(
            f"- Geomean p50 ratio: {p2['geomean_p50_ratio']:.4f}x "
            f"({p2['geomean_p50_reduction_pct']:+.2f}% reduction)"
        )
        lines.append(
            f"- Geomean p99 ratio: {p2['geomean_p99_ratio']:.4f}x "
            f"({p2['geomean_p99_reduction_pct']:+.2f}% reduction)"
        )
        lines.append(f"- Target met: {p2['met']}")
    lines.append("")
    return "\n".join(lines)


def print_summary(payload):
    gate = payload["gate"]
    probes = payload["probes"]
    if not probes.get("available"):
        print(probes.get("skip_reason", "SKIP io_uring unavailable"))
    for row in payload["results"]:
        p = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            print(
                f"RESULT exec={row['exec_mode']} backend={row['backend']} "
                f"workload={row['workload']} params={json.dumps(p, sort_keys=True)} "
                f"throughput={m['throughput_per_s']:.3f}/s "
                f"p50_ns={m['p50_ns']} p99_ns={m['p99_ns']} "
                f"max_ns={m['max_ns']} max_rss_kb={m['max_rss_kb']} "
                f"cpu_percent={m['cpu_percent']:.1f}"
            )
        else:
            print(
                f"RESULT exec={row['exec_mode']} backend={row['backend']} "
                f"workload={row['workload']} params={json.dumps(p, sort_keys=True)} "
                f"status={row['status']} reason={row['reason']}"
            )
    print(
        f"GATE status={gate['status']} "
        f"geomean_throughput_ratio={gate.get('geomean_throughput_ratio')} "
        f"geomean_p50_ratio={gate.get('geomean_p50_ratio')} "
        f"geomean_p99_ratio={gate.get('geomean_p99_ratio')} "
        f"geomean_rss_ratio={gate.get('geomean_rss_ratio')}"
    )
    if gate["status"] == "FAIL":
        for e in gate["rows"]:
            if e.get("status") in ("ok", "fail") and e.get("status") != "ok":
                print(
                    f"GATE FAIL exec={e['exec_mode']} workload={e['workload']} "
                    f"params={json.dumps(e['params'], sort_keys=True)} "
                    f"throughput_epoll={e['epoll_throughput_per_s']} "
                    f"throughput_io_uring={e['io_uring_throughput_per_s']} "
                    f"throughput_ratio={e['throughput_ratio']} "
                    f"p50_ratio={e['p50_ratio']} p99_ratio={e['p99_ratio']} "
                    f"rss_ratio={e['rss_ratio']} "
                    f"p50_epoll_ns={e['epoll_p50_ns']} "
                    f"p50_io_uring_ns={e['io_uring_p50_ns']} "
                    f"p99_epoll_ns={e['epoll_p99_ns']} "
                    f"p99_io_uring_ns={e['io_uring_p99_ns']} "
                    f"measured_rss_kb_epoll={e['epoll_max_rss_kb']} "
                    f"measured_rss_kb_io_uring={e['io_uring_max_rss_kb']}"
                )
        if gate["status"] == "FAIL" and any(
            e.get("status") == "fail" for e in gate["rows"]
        ):
            pass
    elif gate["status"] == "SKIP":
        print("SKIP io_uring unavailable: only epoll rows measured")
    p2 = payload["phase2"]
    print(
        f"PHASE2 status={p2['status']} "
        f"geomean_uplift_pct={p2.get('geomean_throughput_uplift_pct')} "
        f"geomean_p99_reduction_pct={p2.get('geomean_p99_reduction_pct')}"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=sorted(MODE_CONFIG), required=True)
    parser.add_argument("--reps", type=int, default=0)
    parser.add_argument(
        "--anl-mode",
        choices=["native", "interpreter", "both"],
        default="native",
    )
    parser.add_argument("--status-file", required=True)
    parser.add_argument("--meta-file", required=True)
    parser.add_argument("--results-dir", required=True)
    parser.add_argument("--tag", default="")
    parser.add_argument("--no-pin", action="store_true")
    parser.add_argument("--timeout", type=float, default=0.0)
    parser.add_argument("--min-throughput-ratio", type=float, default=0.97)
    parser.add_argument("--max-latency-ratio", type=float, default=1.05)
    parser.add_argument("--max-rss-ratio", type=float, default=0.0)
    args = parser.parse_args()

    cfg = MODE_CONFIG[args.mode]
    reps = args.reps if args.reps > 0 else cfg["reps"]
    timeout_s = args.timeout if args.timeout > 0 else (
        120.0 if args.mode == "quick" else 600.0
    )
    meta = read_meta(args.meta_file)
    status_map = read_status(args.status_file)
    time_bin = base_runner.find_gnu_time()
    repo = meta.get("repo", os.getcwd())

    pinned_cpu = None
    if not args.no_pin:
        try:
            allowed = sorted(os.sched_getaffinity(0))
            if allowed:
                os.sched_setaffinity(0, {allowed[0]})
                pinned_cpu = allowed[0]
        except (AttributeError, OSError):
            pinned_cpu = None

    base_env = os.environ.copy()
    exec_modes = []
    if args.anl_mode in ("native", "both"):
        exec_modes.append("native")
    if args.anl_mode in ("interpreter", "both"):
        exec_modes.append("interpreter")

    probe_info = run_probe(status_map, meta, base_env, timeout_s)
    rows = []

    cells = []
    cells.append(("timer", dict(cfg["timer"])))
    for connections in cfg["tcp"]["connections"]:
        for payload in cfg["tcp"]["payloads"]:
            cells.append((
                "tcp",
                {
                    "connections": connections,
                    "messages": cfg["tcp"]["messages"],
                    "payload": payload,
                },
            ))
    cells.append(("op", dict(cfg["op"])))

    for workload, params in cells:
        for exec_mode in exec_modes:
            for backend, backend_id in BACKENDS:
                rows.append(
                    execute_row(
                        workload, params, exec_mode, backend, backend_id,
                        status_map, meta, reps, timeout_s, base_env, time_bin,
                        probe_info,
                    )
                )

    criteria = {
        "min_throughput_ratio": args.min_throughput_ratio,
        "max_latency_ratio": args.max_latency_ratio,
        "max_rss_ratio": args.max_rss_ratio if args.max_rss_ratio > 0 else None,
    }
    gate = compute_gate(rows, criteria)
    phase2 = compute_phase2(gate)

    now = datetime.datetime.now()
    date_str = now.date().isoformat()
    host_raw = socket.gethostname() or "unknown-host"
    host = re.sub(r"[^A-Za-z0-9._-]+", "-", host_raw).strip("-") or "host"
    tag = re.sub(r"[^A-Za-z0-9._-]+", "-", args.tag).strip("-")
    uname = platform.uname()
    payload = {
        "schema": 1,
        "date": date_str,
        "timestamp": now.isoformat(timespec="seconds"),
        "mode": args.mode,
        "reps": reps,
        "anl_modes": exec_modes,
        "host": host,
        "kernel": f"{uname.system} {uname.release} {uname.version}",
        "arch": uname.machine,
        "cpu_model": base_runner.read_cpu_model(),
        "cpu_count": os.cpu_count(),
        "pinned_cpu": pinned_cpu,
        "compiler": {
            "anlangc_path": meta.get("anlangc_path", ""),
            "anlangc_version": meta.get("anlangc_version", ""),
        },
        "flags": {
            "anio": meta.get("flags_anio", ""),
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
        },
        "commits": {"anio": base_runner.git_head(repo)},
        "probes": probe_info,
        "results": rows,
        "gate": gate,
        "phase2": phase2,
    }

    os.makedirs(args.results_dir, exist_ok=True)
    stem = f"linux-{date_str}-{tag or host}"
    json_path = os.path.join(args.results_dir, stem + ".json")
    md_path = os.path.join(args.results_dir, stem + ".md")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=False)
        f.write("\n")
    markdown = render_markdown(payload)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(markdown + "\n")

    print_summary(payload)
    print(f"Wrote {json_path}")
    print(f"Wrote {md_path}")

    failed_rows = [r for r in rows if r["status"] == "failed"]
    if failed_rows:
        for r in failed_rows:
            print(
                f"ROW FAILED workload={r['workload']} backend={r['backend']} "
                f"exec={r['exec_mode']} reason={r['reason']}",
                file=sys.stderr,
            )
        return 1
    if gate["status"] in ("FAIL", "INCOMPLETE"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
