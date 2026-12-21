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
"""
import argparse
import datetime
import json
import math
import os
import platform
import re
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time

MODE_CONFIG = {
    "quick": {
        "reps": 1,
        "timer": {"timers": 200, "delay_ms": 0},
        "tcp": {
            "connections": [1, 64, 256],
            "payloads": [64, 4096],
            "messages": 1,
        },
    },
    "full": {
        "reps": 5,
        "timer": {"timers": 100000, "delay_ms": 0},
        "tcp": {
            "connections": [1, 64, 256],
            "payloads": [64, 4096],
            "messages": 200,
        },
    },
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
    if kb >= 1024:
        return f"{kb / 1024:.1f} MiB"
    return f"{kb} KiB"


def build_argv(impl, workload, path, params, meta, base_env):
    args = []
    if workload == "timer":
        args = [
            "--timers", str(params["timers"]),
            "--delay-ms", str(params["delay_ms"]),
        ]
    else:
        args = [
            "--connections", str(params["connections"]),
            "--messages", str(params["messages"]),
            "--payload", str(params["payload"]),
        ]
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


def execute_row(impl, workload, params, status_info, meta, reps, timeout_s, base_env, time_bin=None):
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
        expected_key = "fired" if workload == "timer" else "completed"
        expected_count = (
            params["timers"] if workload == "timer"
            else params["connections"] * params["messages"]
        )
        if parsed.get(expected_key) != expected_count:
            row["reason"] = (
                f"incomplete workload on rep {rep + 1}: "
                f"{expected_key}={parsed.get(expected_key)} expected {expected_count}"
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
        if workload == "timer":
            record["schedule_ns"] = parsed.get("schedule_ns")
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
    if workload == "timer":
        metrics["schedule_ns"] = median_int(
            [r["schedule_ns"] for r in run_records]
        )
    else:
        metrics["bytes_per_s"] = round(
            metrics["throughput_per_s"] * params["payload"] * 2.0, 3
        )
    row["metrics"] = metrics
    return row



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
        if (anio is None or anio["status"] != "ok" or not refs_ok):
            entry["status"] = "incomplete"
            entry["reason"] = "missing ok anio or reference row"
            entries.append(entry)
            continue
        am = anio["metrics"]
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

    def geomean(vals):
        if not vals:
            return None
        return round(math.exp(sum(math.log(v) for v in vals) / len(vals)), 4)

    geo_t = geomean(tput_ratios)
    geo_p99 = geomean(p99_ratios)
    all_cells = bool(entries) and all(e.get("status") == "ok" for e in entries)
    geo_ok = geo_t is not None and geo_t >= 1.0
    return {
        "criteria": {
            "throughput_min_ratio": 0.97,
            "latency_max_ratio": 1.05,
            "geomean_throughput_min_ratio": 1.00,
        },
        "rows": entries,
        "geomean_throughput_ratio": geo_t,
        "geomean_p99_ratio": geo_p99,
        "all_cells_pass": all_cells,
        "geomean_pass": geo_ok,
        "status": "PASS" if (all_cells and geo_ok) else "FAIL",
    }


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
    lines.append("")

    timer_rows = [r for r in payload["results"] if r["workload"] == "timer"]
    lines.append("## Loop/timer storm (one-shot timers)")
    lines.append("")
    lines.append("| Impl | Backend | Timers | Status | Throughput (timers/s) | p50 latency | p99 latency | Max latency | CPU% | Max RSS | Notes |")
    lines.append("| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in timer_rows:
        params = row["params"]
        if row["status"] == "ok":
            m = row["metrics"]
            lines.append(
                f"| {row['impl']} | {row['backend']} | {params['timers']} | ok | "
                f"{fmt_rate(m['throughput_per_s'])} | {fmt_ns(m['p50_ns'])} | "
                f"{fmt_ns(m['p99_ns'])} | {fmt_ns(m['max_ns'])} | "
                f"{m['cpu_percent']:.1f}% | {fmt_rss(m['max_rss_kb'])} | |"
            )
        else:
            lines.append(
                f"| {row['impl']} | {row['backend']} | {params['timers']} | failed | "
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

    gate = payload.get("gate")
    if gate:
        lines.append("## Phase 1 gate")
        lines.append("")
        lines.append(
            f"Overall: **{gate['status']}** — per-cell throughput >= "
            f"{gate['criteria']['throughput_min_ratio']}x, p50/p99 latency <= "
            f"{gate['criteria']['latency_max_ratio']}x of the better reference, "
            f"geomean throughput >= {gate['criteria']['geomean_throughput_min_ratio']}x."
        )
        lines.append("")
        lines.append(
            f"Geomean throughput ratio: {gate['geomean_throughput_ratio']}; "
            f"geomean p99 ratio: {gate['geomean_p99_ratio']}."
        )
        lines.append("")
        lines.append("| Workload | Params | Status | Throughput ratio (better ref) | p50 ratio | p99 ratio |")
        lines.append("| --- | --- | --- | ---: | ---: | ---: |")
        for e in gate["rows"]:
            if e.get("status") == "incomplete":
                lines.append(
                    f"| {e['workload']} | `{e['params']}` | incomplete | - | - | - |"
                )
                continue
            lines.append(
                f"| {e['workload']} | `{e['params']}` | {e['status']} | "
                f"{e['throughput_ratio']:.4f}x ({e['best_ref_throughput_impl']}) | "
                f"{e['p50_ratio']:.4f}x ({e['best_ref_p50_impl']}) | "
                f"{e['p99_ratio']:.4f}x ({e['best_ref_p99_impl']}) |"
            )
        lines.append("")
    return "\n".join(lines)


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
    if not args.no_pin:
        try:
            allowed = sorted(os.sched_getaffinity(0))
            if allowed:
                os.sched_setaffinity(0, {allowed[0]})
                pinned_cpu = allowed[0]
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

    timer_cells = [dict(cfg["timer"])]
    for cell in timer_cells:
        for impl in impls:
            status_key = IMPL_META[impl]["status_key"]
            rows.append(
                execute_row(
                    impl,
                    "timer",
                    cell,
                    status_map.get((status_key, "timer")),
                    meta,
                    reps,
                    timeout_s,
                    base_env,
                    time_bin,
                )
            )

    for connections in cfg["tcp"]["connections"]:
        for payload in cfg["tcp"]["payloads"]:
            cell = {
                "connections": connections,
                "messages": cfg["tcp"]["messages"],
                "payload": payload,
            }
            for impl in impls:
                status_key = IMPL_META[impl]["status_key"]
                rows.append(
                    execute_row(
                        impl,
                        "tcp",
                        cell,
                        status_map.get((status_key, "tcp")),
                        meta,
                        reps,
                        timeout_s,
                        base_env,
                        time_bin,
                    )
                )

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
    payload = {
        "schema": 1,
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
        },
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
        "gate": compute_gate(rows),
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
