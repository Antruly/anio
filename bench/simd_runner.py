#!/usr/bin/env python3
"""Reproducible pure-AnLang anio.simd before/after benchmark harness.

Builds and runs ``bench/anl/anio_simd_bench.anl`` in native mode for one or
more ``anlangc build --cpu`` profiles, once with the SIMD dispatch path active
(``ANIO_SIMD_DISABLE`` unset) and once with the scalar reference path forced
(``ANIO_SIMD_DISABLE=1``). Every workload row carries its canonical scalar
parity check; the harness also requires identical ``SIMD_BENCH_DIGEST`` values
and per-row ``result``/``sink`` values across paths, repetitions and CPU
profiles.

Writes ``<results-dir>/<yyyy-mm-dd>-simd-<tag>.json`` (schema 1) and a
companion ``.md`` summary. Exits non-zero on invalid output, parity mismatch
or a throughput-gate failure. The default throughput gate is a no-regression
check: every ``(cpu, workload)`` cell must satisfy ``throughput_ratio >=
0.97`` (SIMD throughput divided by scalar throughput), which allows at most 3%
measurement noise. ``--min-throughput-ratio`` overrides the threshold (it must
be greater than zero), and the active criterion is recorded in the JSON gate
block and Markdown summary.

Usage:
    python3 bench/simd_runner.py --mode full --reps 5 \
        --cpus baseline,native --tag <host> --results-dir bench/results
    python3 bench/simd_runner.py --mode quick --results-dir /tmp/out \
        --tag smoke

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
"""
import argparse
import datetime
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DRIVER = REPO / "bench" / "anl" / "anio_simd_bench.anl"

WORKLOADS = (
    "find_byte",
    "find_any",
    "count_byte",
    "find_newline",
    "find_header_end",
    "classify_mask",
    "find_class",
    "utf8_valid",
    "copy_bytes",
    "fill_bytes",
    "fnv1a64",
    "adler32",
)

MODE_CONFIG = {
    "quick": {"bytes": 8192, "iterations": 16, "reps": 1},
    "full": {"bytes": 262144, "iterations": 128, "reps": 5},
}

VALID_CPUS = ("baseline", "x86-64-v2", "x86-64-v3", "native")

DEFAULT_MIN_THROUGHPUT_RATIO = 0.97
CRITERION_TEXT = (
    "throughput_ratio = candidate_throughput_bytes_per_s / "
    "baseline_throughput_bytes_per_s; throughput_pass = "
    "throughput_ratio >= min_throughput_ratio per (cpu, workload) cell"
)


def _default_anlang_root():
    for candidate in (Path.home() / "AnLangCode", REPO.parent / "AnLangCode"):
        if (candidate / "build" / "anlangc").is_file():
            return candidate
    return Path.home() / "AnLangCode"


ANLANG_ROOT = Path(os.environ.get("ANLANG_ROOT", str(_default_anlang_root())))
ANLANG = ANLANG_ROOT / "build" / "anlangc"
STDLIB = ANLANG_ROOT / "anlang" / "lib"


def fail(message, extra=b""):
    print(message, file=sys.stderr)
    if isinstance(extra, str):
        extra = extra.encode("utf-8")
    if extra:
        sys.stderr.buffer.write(extra)
        if not extra.endswith(b"\n"):
            print(file=sys.stderr)
    sys.exit(1)


def base_env():
    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )
    env.pop("ANIO_SIMD_DISABLE", None)
    return env


def pin_single_cpu():
    """Pin this process (and inherited children) to one allowed CPU when
    supported, so scalar/SIMD repetitions do not migrate between cores."""
    getter = getattr(os, "sched_getaffinity", None)
    setter = getattr(os, "sched_setaffinity", None)
    if getter is None or setter is None:
        return None
    try:
        allowed = sorted(getter(0))
    except OSError:
        return None
    if not allowed:
        return None
    try:
        setter(0, {allowed[0]})
        return allowed[0]
    except OSError:
        return None


def check_clean(stage, proc):
    if proc.returncode != 0:
        fail(f"{stage} failed rc={proc.returncode}",
             proc.stdout + proc.stderr)
    combined = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    low = combined.lower()
    if "warning" in low or "error" in low:
        fail(f"{stage} emitted diagnostics:\n{combined}")


def check_no_sanitizer(stage, proc):
    text = proc.stderr.decode("utf-8", "replace")
    for needle in ("AddressSanitizer", "LeakSanitizer",
                   "SUMMARY: AddressSanitizer", "runtime error:"):
        if needle in text:
            fail(f"{stage}: sanitizer report: {needle}", proc.stderr)


def parse_kv(tokens):
    out = {}
    for token in tokens:
        if "=" in token:
            key, value = token.split("=", 1)
            out[key] = value
    return out


def parse_output(text, label):
    caps = None
    rows = {}
    digest = None
    saw_ok = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line == "SIMD_BENCH_OK":
            saw_ok = True
            continue
        if line.startswith("SIMD_BENCH_CAPS "):
            if caps is not None:
                fail(f"{label}: duplicate SIMD_BENCH_CAPS", text)
            caps = parse_kv(line.split()[1:])
            continue
        if line.startswith("SIMD_BENCH "):
            kv = parse_kv(line.split()[1:])
            workload = kv.get("workload")
            if workload is None:
                fail(f"{label}: SIMD_BENCH row missing workload", text)
            if workload in rows:
                fail(f"{label}: duplicate workload {workload}", text)
            rows[workload] = kv
            continue
        if line.startswith("SIMD_BENCH_DIGEST "):
            if digest is not None:
                fail(f"{label}: duplicate SIMD_BENCH_DIGEST", text)
            digest = parse_kv(line.split()[1:])
            continue
    if not saw_ok:
        fail(f"{label}: missing SIMD_BENCH_OK", text)
    if caps is None:
        fail(f"{label}: missing SIMD_BENCH_CAPS", text)
    if digest is None:
        fail(f"{label}: missing SIMD_BENCH_DIGEST", text)
    if tuple(sorted(rows)) != tuple(sorted(WORKLOADS)):
        fail(f"{label}: workloads mismatch: {sorted(rows)}", text)
    return caps, rows, digest


def validate_output(caps, rows, digest, expected_path, expected_bytes,
                    expected_iters, label):
    path_v = int(caps["path"])
    features = int(caps["features"])
    width = int(caps["width"])
    available = int(caps["available"])
    forced = int(caps["scalar_forced"])
    if expected_path == "simd":
        if (path_v, features, width, available, forced) != (1, 7, 32, 1, 0):
            fail(f"{label}: bad SIMD caps: {caps}")
    else:
        if (path_v, features, width, available, forced) != (0, 1, 0, 0, 1):
            fail(f"{label}: bad scalar caps: {caps}")
    if int(caps["bytes"]) != expected_bytes or \
       int(caps["iterations"]) != expected_iters:
        fail(f"{label}: caps bytes/iterations mismatch: {caps}")
    if digest.get("parity") != "ok":
        fail(f"{label}: digest parity not ok: {digest}")
    if int(digest.get("rows", "-1")) != len(WORKLOADS):
        fail(f"{label}: digest rows mismatch: {digest}")
    if int(digest.get("path", "-1")) != path_v:
        fail(f"{label}: digest path mismatch: {digest}")
    parsed = {}
    for name in WORKLOADS:
        kv = rows[name]
        if kv.get("parity") != "ok":
            fail(f"{label}: workload {name} parity not ok: {kv}")
        if int(kv["path"]) != path_v:
            fail(f"{label}: workload {name} path mismatch: {kv}")
        elapsed = int(kv["elapsed_ns"])
        if elapsed <= 0:
            fail(f"{label}: workload {name} non-positive elapsed: {kv}")
        if int(kv["bytes"]) <= 0 or int(kv["iterations"]) != expected_iters:
            fail(f"{label}: workload {name} bad bytes/iterations: {kv}")
        parsed[name] = {
            "bytes": int(kv["bytes"]),
            "iterations": int(kv["iterations"]),
            "elapsed_ns": elapsed,
            "result": int(kv["result"]),
            "sink": int(kv["sink"]),
        }
    return {
        "path": path_v,
        "features": features,
        "width": width,
        "available": available,
        "scalar_forced": forced,
        "digest": int(digest["digest"]),
        "rows": parsed,
    }


def build_profile(cpu, build_dir, env):
    out = build_dir / f"anio_simd_bench_{cpu.replace('-', '_')}"
    cmd = [str(ANLANG), "build", str(DRIVER), "-O2", "--cpu", cpu,
           "-o", str(out)]
    proc = subprocess.run(
        cmd, cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean(f"build --cpu {cpu}", proc)
    if not out.exists():
        fail(f"build --cpu {cpu}: did not produce executable")
    return out, " ".join(cmd)


def run_driver(exe, env, path_kind, byte_count, iterations, timeout, label):
    run_env = dict(env)
    if path_kind == "scalar":
        run_env["ANIO_SIMD_DISABLE"] = "1"
    else:
        run_env.pop("ANIO_SIMD_DISABLE", None)
    proc = subprocess.run(
        [str(exe), "--bytes", str(byte_count),
         "--iterations", str(iterations)],
        cwd=str(REPO), env=run_env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
    )
    if proc.returncode != 0 or proc.stderr.strip():
        fail(f"{label} failed rc={proc.returncode}",
             proc.stdout + proc.stderr)
    check_no_sanitizer(label, proc)
    text = proc.stdout.decode("utf-8", "replace")
    caps, rows, digest = parse_output(text, label)
    return validate_output(caps, rows, digest, path_kind, byte_count,
                           iterations, label), text


def median_u64(values):
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) // 2


def compute_metrics(sample, reps_count):
    elapsed_list = sample["elapsed_ns"]
    if len(elapsed_list) != reps_count:
        fail(f"expected {reps_count} raw repetitions, got {len(elapsed_list)}")
    med = median_u64(elapsed_list)
    byte_count = sample["bytes"]
    iterations = sample["iterations"]
    throughput = ((byte_count * iterations * 1e9 / med) if med > 0 else 0.0)
    return {
        "bytes": byte_count,
        "iterations": iterations,
        "raw_elapsed_ns": list(elapsed_list),
        "median_elapsed_ns": med,
        "throughput_bytes_per_s": throughput,
        "mb_per_s": throughput / 1e6,
        "ns_per_iteration": med / iterations,
        "result": sample["result"],
        "sink": sample["sink"],
        "parity": "ok",
    }


def evaluate_gate(payload, min_ratio, label="GATE"):
    lines = []
    cells = []
    failed_cells = []
    for cmp_def in payload["comparisons"]:
        base_key = (cmp_def["cpu"], cmp_def["baseline"], cmp_def["workload"])
        cand_key = (cmp_def["cpu"], cmp_def["candidate"], cmp_def["workload"])
        base = payload["_row_index"].get(base_key)
        cand = payload["_row_index"].get(cand_key)
        if base is None or cand is None or base["status"] != "ok" or \
           cand["status"] != "ok":
            cell = {
                "cpu": cmp_def["cpu"],
                "workload": cmp_def["workload"],
                "status": "skip",
                "throughput_pass": False,
                "reason": "SKIP missing row",
            }
            cells.append(cell)
            lines.append(
                f"{label} CELL cpu={cell['cpu']} workload={cell['workload']} "
                f"status=skip throughput_pass=false reason=\"SKIP missing row\""
            )
            continue
        bm = base["metrics"]
        cm = cand["metrics"]
        ratio = (cm["throughput_bytes_per_s"] / bm["throughput_bytes_per_s"]
                 if bm["throughput_bytes_per_s"] > 0 else 0.0)
        ok = ratio >= min_ratio
        status = "pass" if ok else "fail"
        cell = {
            "cpu": cmp_def["cpu"],
            "workload": cmp_def["workload"],
            "baseline": cmp_def["baseline"],
            "candidate": cmp_def["candidate"],
            "status": status,
            "throughput_ratio": ratio,
            "throughput_pass": ok,
            "speedup": ratio,
            "baseline_throughput_bytes_per_s": bm["throughput_bytes_per_s"],
            "candidate_throughput_bytes_per_s": cm["throughput_bytes_per_s"],
            "baseline_median_elapsed_ns": bm["median_elapsed_ns"],
            "candidate_median_elapsed_ns": cm["median_elapsed_ns"],
        }
        cells.append(cell)
        lines.append(
            f"{label} CELL cpu={cell['cpu']} workload={cell['workload']} "
            f"status={status} throughput_pass={'true' if ok else 'false'} "
            f"throughput_ratio={ratio:.6f} "
            f"speedup={cell['speedup']:.6f} "
            f"throughput_scalar={bm['throughput_bytes_per_s']:.3f} "
            f"throughput_simd={cm['throughput_bytes_per_s']:.3f} "
            f"elapsed_scalar_ns={bm['median_elapsed_ns']} "
            f"elapsed_simd_ns={cm['median_elapsed_ns']}"
        )
        if not ok:
            failed = {
                "cpu": cell["cpu"],
                "workload": cell["workload"],
                "throughput_ratio": ratio,
                "min_throughput_ratio": min_ratio,
                "throughput_scalar": bm["throughput_bytes_per_s"],
                "throughput_simd": cm["throughput_bytes_per_s"],
            }
            failed_cells.append(failed)
            lines.append(
                f"{label} FAIL cpu={cell['cpu']} workload={cell['workload']} "
                f"throughput_ratio={ratio:.6f} "
                f"min_throughput_ratio={min_ratio} "
                f"throughput_scalar={bm['throughput_bytes_per_s']:.3f} "
                f"throughput_simd={cm['throughput_bytes_per_s']:.3f}"
            )
    parity_ok = payload["parity"]["status"] == "pass"
    if not parity_ok:
        overall = "FAIL"
    elif failed_cells:
        overall = "FAIL"
    elif any(c["status"] == "pass" for c in cells):
        overall = "PASS"
    else:
        overall = "SKIP"
    gate = {
        "status": overall,
        "min_throughput_ratio": min_ratio,
        "criterion": CRITERION_TEXT,
        "criteria": {
            "min_throughput_ratio": min_ratio,
            "criterion": CRITERION_TEXT,
        },
        "parity_ok": parity_ok,
        "failed_cells": failed_cells,
        "rows": cells,
    }
    lines.insert(
        0,
        f"{label} status={overall} min_throughput_ratio={min_ratio} "
        f"failed_cells={len(failed_cells)} "
        f"parity={'ok' if parity_ok else 'mismatch'}"
    )
    return gate, lines


def write_markdown(path, payload):
    lines = []
    lines.append(f"# anio.simd benchmark — {payload['date']} — "
                 f"{payload['tag']}")
    lines.append("")
    lines.append(f"- Mode: `{payload['mode']}` "
                 f"(bytes={payload['config']['bytes']}, "
                 f"iterations={payload['config']['iterations']}, "
                 f"reps={payload['config']['reps']})")
    lines.append(f"- Host: `{payload['host']}` / `{payload['arch']}` / "
                 f"kernel `{payload['kernel']}`")
    lines.append(f"- Compiler: `{payload['anlang_version']}`; "
                 f"flags: `-O2 --cpu <profile>`; "
                 f"driver `bench/anl/anio_simd_bench.anl` "
                 f"(sha256 `{payload['driver_sha256'][:16]}…`)")
    lines.append(f"- Command: `{payload['command']}`")
    lines.append(f"- Parity: **{payload['parity']['status']}** "
                 f"(digest `{payload['parity']['digest']}`, "
                 f"rows `{payload['parity']['rows']}`)")
    gate = payload["gate"]
    failed = gate.get("failed_cells", [])
    failed_text = ", ".join(
        f"`{f['cpu']}/{f['workload']}`={f['throughput_ratio']:.3f}x"
        for f in failed
    ) if failed else "none"
    lines.append(
        f"- Gate: **{gate['status']}** (min throughput ratio "
        f"`{gate['min_throughput_ratio']}`; "
        f"cell passes when SIMD/scalar throughput ratio >= "
        f"`{gate['min_throughput_ratio']}`; "
        f"failed cells: {failed_text})"
    )
    lines.append("")
    gate_by = {(c["cpu"], c["workload"]): c for c in gate["rows"]}
    for cpu in payload["cpus"]:
        lines.append(f"## CPU profile `{cpu}`")
        lines.append("")
        lines.append("| Workload | Bytes | Iters | Scalar MB/s | SIMD MB/s | "
                     "SIMD/scalar | Gate | Parity |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |")
        rows_by = {(r["cpu"], r["path"], r["workload"]): r
                   for r in payload["results"]}
        for name in WORKLOADS:
            srow = rows_by[(cpu, "scalar", name)]
            drow = rows_by[(cpu, "simd", name)]
            sm = srow["metrics"]
            dm = drow["metrics"]
            ratio = (dm["throughput_bytes_per_s"] /
                     sm["throughput_bytes_per_s"]
                     if sm["throughput_bytes_per_s"] else 0.0)
            cell = gate_by[(cpu, name)]
            cell_status = "pass" if cell.get("throughput_pass") else "fail"
            lines.append(
                f"| `{name}` | {sm['bytes']} | {sm['iterations']} | "
                f"{sm['mb_per_s']:.2f} | {dm['mb_per_s']:.2f} | "
                f"{ratio:.3f}x | {cell_status} | ok |"
            )
        lines.append("")
    lines.append("Raw per-repetition timings, canonical results/sinks, caps and "
                 "gate cells are in the companion JSON file.")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def run_benchmark(args, cpus, byte_count, iterations, reps, results_dir,
                  tag, timeout, min_ratio, pinned_cpu=None):
    if not DRIVER.is_file():
        fail(f"missing benchmark driver source: {DRIVER}")
    env = base_env()
    driver_sha = hashlib.sha256(DRIVER.read_bytes()).hexdigest()
    anlang_version = subprocess.run(
        [str(ANLANG), "--version"], cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout.decode("utf-8", "replace").strip()
    clang_version = subprocess.run(
        ["clang", "--version"], cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    compiler = (clang_version.stdout.decode("utf-8", "replace").splitlines()[0]
                if clang_version.returncode == 0 else "unknown")

    results = []
    comparisons = []
    raw_runs = []
    build_commands = {}
    samples_by_cpu = {}
    raw_outputs = []

    with tempfile.TemporaryDirectory(prefix="anio-simd-bench-") as td:
        build_dir = Path(td)
        for cpu in cpus:
            exe, build_cmd = build_profile(cpu, build_dir, env)
            build_commands[cpu] = build_cmd
            per_path = {}
            digests_by_path = {}
            for path_kind in ("scalar", "simd"):
                per_path[path_kind] = {
                    name: {"elapsed": [], "result": None, "sink": None,
                           "bytes": None, "iterations": None}
                    for name in WORKLOADS
                }
                digests_by_path[path_kind] = []
            # Interleave scalar and SIMD repetitions so host frequency and
            # load drift affect both paths symmetrically.
            for rep in range(reps):
                for path_kind in ("scalar", "simd"):
                    label = f"{cpu}/{path_kind}/rep{rep + 1}"
                    parsed, raw_text = run_driver(
                        exe, env, path_kind, byte_count, iterations,
                        timeout, label,
                    )
                    digests_by_path[path_kind].append(parsed["digest"])
                    raw_outputs.append(
                        {"label": label, "output": raw_text}
                    )
                    raw_runs.append({
                        "cpu": cpu,
                        "path": path_kind,
                        "rep": rep + 1,
                        "digest": parsed["digest"],
                        "rows": {
                            name: {
                                "elapsed_ns": parsed["rows"][name]["elapsed_ns"],
                                "result": parsed["rows"][name]["result"],
                                "sink": parsed["rows"][name]["sink"],
                            }
                            for name in WORKLOADS
                        },
                    })
                    for name in WORKLOADS:
                        row = parsed["rows"][name]
                        target = per_path[path_kind][name]
                        if target["result"] is None:
                            target["result"] = row["result"]
                            target["sink"] = row["sink"]
                            target["bytes"] = row["bytes"]
                            target["iterations"] = row["iterations"]
                        else:
                            if (target["result"] != row["result"] or
                                    target["sink"] != row["sink"] or
                                    target["bytes"] != row["bytes"] or
                                    target["iterations"] != row["iterations"]):
                                fail(f"{label}: unstable {name} result/sink")
                        target["elapsed"].append(row["elapsed_ns"])
            samples_by_cpu[cpu] = {}
            for path_kind in ("scalar", "simd"):
                per_workload = per_path[path_kind]
                digests = digests_by_path[path_kind]
                if len(set(digests)) != 1:
                    fail(f"{cpu}/{path_kind}: digest changed across reps")
                samples_by_cpu[cpu][path_kind] = {
                    "digest": digests[0],
                    "workloads": per_workload,
                }
                for name in WORKLOADS:
                    target = per_workload[name]
                    metrics = compute_metrics({
                        "elapsed_ns": target["elapsed"],
                        "bytes": target["bytes"],
                        "iterations": target["iterations"],
                        "result": target["result"],
                        "sink": target["sink"],
                    }, reps)
                    results.append({
                        "exec_mode": "native",
                        "cpu": cpu,
                        "path": path_kind,
                        "workload": name,
                        "status": "ok",
                        "metrics": metrics,
                    })

    # Cross-path/profile parity: same canonical results, sinks and digest.
    digest_values = set()
    parity_rows = 0
    parity_errors = []
    for cpu in cpus:
        scalar = samples_by_cpu[cpu]["scalar"]
        simd = samples_by_cpu[cpu]["simd"]
        digest_values.add(scalar["digest"])
        digest_values.add(simd["digest"])
        for name in WORKLOADS:
            srow = scalar["workloads"][name]
            drow = simd["workloads"][name]
            parity_rows += 1
            if (srow["result"] != drow["result"] or
                    srow["sink"] != drow["sink"] or
                    srow["bytes"] != drow["bytes"] or
                    srow["iterations"] != drow["iterations"]):
                parity_errors.append(
                    f"{cpu}/{name}: scalar result={srow['result']} "
                    f"sink={srow['sink']} simd result={drow['result']} "
                    f"sink={drow['sink']}"
                )
    if len(digest_values) != 1:
        parity_errors.append(
            f"digest mismatch across paths/profiles: "
            f"{sorted(digest_values)}"
        )
    parity = {
        "status": "pass" if not parity_errors else "fail",
        "digest": next(iter(digest_values)) if len(digest_values) == 1 else None,
        "digests": sorted(digest_values),
        "rows": parity_rows,
        "workloads": list(WORKLOADS),
        "errors": parity_errors,
    }

    for cpu in cpus:
        for name in WORKLOADS:
            comparisons.append({
                "name": "simd_vs_scalar",
                "cpu": cpu,
                "workload": name,
                "baseline": "scalar",
                "candidate": "simd",
            })
    row_index = {(r["cpu"], r["path"], r["workload"]): r
                 for r in results}
    today = datetime.date.today().isoformat()
    command = "python3 bench/simd_runner.py " + " ".join(sys.argv[1:])
    payload = {
        "schema": 1,
        "date": today,
        "mode": args.mode,
        "tag": tag,
        "host": os.uname().nodename,
        "kernel": os.uname().release,
        "arch": os.uname().machine,
        "platform": platform.platform(),
        "anlang_root": str(ANLANG_ROOT),
        "anlang_version": anlang_version,
        "compiler": compiler,
        "driver": "bench/anl/anio_simd_bench.anl",
        "driver_sha256": driver_sha,
        "flags": "-O2 --cpu <profile>",
        "build_commands": build_commands,
        "command": command,
        "pinned_cpu": pinned_cpu,
        "config": {
            "bytes": byte_count,
            "iterations": iterations,
            "reps": reps,
        },
        "cpus": cpus,
        "results": results,
        "comparisons": comparisons,
        "parity": parity,
        "raw_runs": raw_runs,
        "raw_outputs": raw_outputs,
        "_row_index": row_index,
    }
    gate, gate_lines = evaluate_gate(payload, min_ratio, "GATE")
    payload["gate"] = gate
    del payload["_row_index"]
    # Keep parity and gate near the top of the JSON so the active criterion
    # and failing cells are easy to inspect before the bulky raw samples.
    payload = {key: payload[key] for key in (
        "schema", "date", "mode", "tag", "host", "kernel", "arch",
        "platform", "anlang_root", "anlang_version", "compiler", "driver",
        "driver_sha256", "flags", "build_commands", "command", "pinned_cpu",
        "config", "cpus", "parity", "gate", "results", "comparisons",
        "raw_runs", "raw_outputs",
    )}
    parity_lines = [
        f"PARITY status={parity['status'].upper()} rows={parity['rows']} "
        f"digest={parity['digest']} parity="
        f"{'ok' if parity['status'] == 'pass' else 'mismatch'}"
    ]

    results_dir = Path(results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{today}-simd-{tag}"
    json_path = results_dir / f"{stem}.json"
    md_path = results_dir / f"{stem}.md"
    json_path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n",
                         encoding="utf-8")
    write_markdown(md_path, payload)
    try:
        reloaded = json.loads(json_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail(f"invalid benchmark JSON {json_path}: {exc}")
    if reloaded.get("schema") != 1:
        fail("benchmark JSON schema must be 1")
    return payload, gate_lines, parity_lines, json_path, md_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("quick", "full"), default="quick")
    parser.add_argument("--bytes", type=int, default=0)
    parser.add_argument("--iterations", type=int, default=0)
    parser.add_argument("--reps", type=int, default=0)
    parser.add_argument("--cpus", default="baseline",
                        help="comma-separated --cpu profiles "
                             "(baseline,x86-64-v2,x86-64-v3,native)")
    parser.add_argument("--results-dir", default=str(REPO / "bench" / "results"))
    parser.add_argument("--tag", default=os.uname().nodename)
    parser.add_argument("--timeout", type=int, default=0)
    parser.add_argument("--min-throughput-ratio", type=float,
                        default=DEFAULT_MIN_THROUGHPUT_RATIO,
                        help="per-cell SIMD/scalar throughput floor "
                             "(default 0.97; must be > 0)")
    args = parser.parse_args()

    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    if not DRIVER.exists():
        fail(f"anio.simd benchmark driver missing at {DRIVER}")
    cfg = MODE_CONFIG[args.mode]
    byte_count = args.bytes if args.bytes > 0 else cfg["bytes"]
    iterations = args.iterations if args.iterations > 0 else cfg["iterations"]
    reps = args.reps if args.reps > 0 else cfg["reps"]
    timeout = args.timeout if args.timeout > 0 else (
        120 if args.mode == "quick" else 600)
    if byte_count < 64:
        fail("--bytes must be >= 64")
    if iterations < 1:
        fail("--iterations must be >= 1")
    if reps < 1:
        fail("--reps must be >= 1")
    if not (args.min_throughput_ratio > 0.0) or \
            args.min_throughput_ratio != args.min_throughput_ratio or \
            args.min_throughput_ratio == float("inf"):
        fail("--min-throughput-ratio must be a finite value > 0")
    cpus = [c.strip() for c in args.cpus.split(",") if c.strip()]
    if not cpus:
        fail("--cpus must name at least one profile")
    for cpu in cpus:
        if cpu not in VALID_CPUS:
            fail(f"invalid --cpu profile {cpu!r}; "
                 f"use one of {', '.join(VALID_CPUS)}")

    pinned_cpu = pin_single_cpu()
    payload, gate_lines, parity_lines, json_path, md_path = run_benchmark(
        args, cpus, byte_count, iterations, reps, args.results_dir,
        args.tag, timeout, args.min_throughput_ratio, pinned_cpu=pinned_cpu,
    )
    for line in gate_lines:
        print(line)
    for line in parity_lines:
        print(line)
    print(f"benchmark JSON: {json_path}")
    print(f"benchmark Markdown: {md_path}")
    if payload["parity"]["status"] != "pass":
        fail("scalar/SIMD parity FAILED: " +
             "; ".join(payload["parity"]["errors"]))
    if payload["gate"]["status"] == "FAIL":
        fail("throughput gate FAILED (measured values above)",
             "\n".join(gate_lines))
    print("anio simd bench ok (scalar/SIMD parity, "
          f"cpus={','.join(cpus)}, gate={payload['gate']['status']})")


if __name__ == "__main__":
    main()
