#!/usr/bin/env python3
"""End-to-end benchmark matrix smoke/gate test for anio.

Runs:
  1. `bench/run.sh --quick --anl-mode both` to exercise every benchmark driver
     with interpreter and native anio against libuv/Asio;
  2. `bench/run.sh --matrix --reps N` (N defaults to 5) to produce
     `bench/results/<date>-<host>.json` + `.md` with the full matrix: one-shot
     timers, timer cancellation, repeating timers, TCP echo (including 4096
     connections and 64 KiB payloads), pipelined request/response echo, async
     file read/write, UDP echo, cold/warm DNS, and RSS per 1k
     timers/connections.

Then validates the generated JSON and Markdown without trusting the harness:
medians are recomputed from the raw per-repetition runs, gate ratios and
geomeans are recomputed from the metrics, Phase 1 and Phase 2 statuses are
checked for consistency with their recorded criteria, and unfabricated row/
reason rules are enforced. The test does not require Phase 1 or Phase 2 to
pass; it requires the measured conclusion to be recorded honestly and
consistently. Set BENCH_MATRIX_REPS to change repetitions (minimum 2 for a
median check is not enforced; default 5).

Run from the repository root:
    python3 tests/anio_bench_matrix_smoke.py
"""
import json
import math
import os
import re
import statistics
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUN_SH = REPO / "bench" / "run.sh"
RESULTS = REPO / "bench" / "results"


def fail(message, extra=b""):
    print(message, file=sys.stderr)
    if extra:
        if isinstance(extra, str):
            extra = extra.encode()
        sys.stderr.buffer.write(extra)
        if not extra.endswith(b"\n"):
            print(file=sys.stderr)
    sys.exit(1)


def run_bench(args, timeout):
    env = os.environ.copy()
    cmd = ["bash", str(RUN_SH)] + args
    proc = subprocess.run(
        cmd,
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        fail(f"bench/run.sh {' '.join(args)} failed rc={proc.returncode}",
             out + "\n" + err)
    return out, err


def parse_wrote_json(out):
    matches = re.findall(r"^Wrote (.+\.json)$", out, flags=re.M)
    if not matches:
        fail("bench/run.sh output missing 'Wrote <json>' line", out[-2000:])
    path = Path(matches[-1])
    if not path.is_file():
        fail(f"reported JSON result missing: {path}")
    return path


def expected_units(workload, params):
    if workload == "timer":
        return params["timers"]
    if workload == "timer_cancel":
        return params["timers"]
    if workload == "timer_repeat":
        return params["timers"] * params["fires"]
    if workload in ("tcp", "udp", "pipeline"):
        return params["connections"] * params["messages"]
    if workload == "file":
        return params["ops"]
    if workload in ("dns", "dns_cache"):
        return params["lookups"]
    if workload == "rss":
        if params.get("kind") == "timers":
            return params["timers"]
        return params["connections"] * params["messages"]
    fail(f"unknown workload {workload}")


def check_metadata(payload, expected_mode, reps):
    for key in ("schema", "date", "host", "kernel", "arch", "cpu_model",
                "cpu_count", "compiler", "flags", "command", "measurement",
                "deps", "commits", "results", "gate", "phase2"):
        if key not in payload:
            fail(f"result JSON missing key: {key}")
    if payload["schema"] < 2:
        fail(f"expected schema >= 2, got {payload['schema']}")
    if payload["mode"] != expected_mode:
        fail(f"expected mode {expected_mode}, got {payload['mode']}")
    if payload["reps"] != reps:
        fail(f"expected reps {reps}, got {payload['reps']}")
    if not payload["kernel"] or not payload["host"] or not payload["date"]:
        fail("missing kernel/host/date metadata")
    comp = payload["compiler"]
    for key in ("cc_version", "cxx_version", "anlangc_version"):
        if not comp.get(key):
            fail(f"missing compiler.{key}")
    flags = payload["flags"]
    for key in ("anio", "ref_c", "ref_cxx"):
        if not flags.get(key):
            fail(f"missing flags.{key}")
    for dep in ("libuv", "asio"):
        if payload["deps"].get(dep, {}).get("status") != "ok":
            fail(f"dependency {dep} not ok: {payload['deps'].get(dep)}")
        if payload["deps"][dep].get("version") in (None, "", "unknown"):
            fail(f"dependency {dep} version unknown")
    if payload["commits"].get("anio") in (None, "", "unknown"):
        fail("anio commit missing")
    if "repetition_aggregation" not in payload["measurement"]:
        fail("measurement block missing repetition aggregation note")


def check_rows(payload):
    rows = payload["results"]
    if not rows:
        fail("no benchmark rows")
    by_impl = {}
    for row in rows:
        if row.get("status") != "ok":
            fail(f"row failed: {row.get('impl')} {row.get('workload')} "
                 f"{row.get('params')}: {row.get('reason')}")
        if row.get("reps") != payload["reps"]:
            fail(f"row reps mismatch: {row['impl']} {row['workload']}")
        runs = row.get("runs") or []
        if len(runs) != payload["reps"]:
            fail(f"raw run count mismatch for {row['impl']} {row['workload']}")
        if [r.get("run") for r in runs] != list(range(1, len(runs) + 1)):
            fail(f"raw run numbering invalid for {row['impl']} {row['workload']}")
        units = expected_units(row["workload"], row["params"])
        tputs = []
        for run in runs:
            if not isinstance(run.get("elapsed_ns"), int) or run["elapsed_ns"] <= 0:
                fail("raw run has invalid elapsed_ns")
            t = round(units / (run["elapsed_ns"] / 1e9), 3)
            if abs(t - run.get("throughput_per_s", -1)) > 0.011:
                fail(f"raw throughput mismatch in {row['impl']} {row['workload']}: "
                     f"{run.get('throughput_per_s')} vs {t}")
            tputs.append(run["throughput_per_s"])
            if not isinstance(run.get("max_rss_kb"), int) or run["max_rss_kb"] <= 0:
                fail("raw run missing positive max_rss_kb")
        m = row.get("metrics") or {}
        checks = {
            "throughput_per_s": round(float(statistics.median(tputs)), 3),
            "p50_ns": int(round(statistics.median([r["p50_ns"] for r in runs]))),
            "p99_ns": int(round(statistics.median([r["p99_ns"] for r in runs]))),
            "max_ns": int(round(statistics.median([r["max_ns"] for r in runs]))),
            "elapsed_ns": int(round(statistics.median([r["elapsed_ns"] for r in runs]))),
            "max_rss_kb": int(round(statistics.median([r["max_rss_kb"] for r in runs]))),
        }
        for key, value in checks.items():
            if key not in m:
                fail(f"metrics missing {key} for {row['impl']} {row['workload']}")
            if key in ("throughput_per_s",) and abs(m[key] - value) > 0.011:
                fail(f"fabricated/mismatched median {key} for "
                     f"{row['impl']} {row['workload']}: {m[key]} vs {value}")
            elif key != "throughput_per_s" and m[key] != value:
                fail(f"fabricated/mismatched median {key} for "
                     f"{row['impl']} {row['workload']}: {m[key]} vs {value}")
        if row["workload"] == "rss":
            if row["params"].get("kind") == "timers":
                rss_key = "rss_kb_per_1k_timers"
                unit_count = row["params"]["timers"]
            else:
                rss_key = "rss_kb_per_1k_connections"
                unit_count = row["params"]["connections"]
            want = round(m["max_rss_kb"] * 1000.0 / unit_count, 3)
            if rss_key not in m or abs(m[rss_key] - want) > 0.02:
                fail(f"RSS metric {rss_key} wrong for {row['impl']}")
            if m.get("max_rss_kb", 0) <= 0:
                fail("RSS row missing positive max_rss_kb")
        if row["workload"] in ("timer", "timer_repeat"):
            if "rss_kb_per_1k_timers" not in m:
                fail(f"{row['workload']} row missing rss_kb_per_1k_timers")
        if row["workload"] in ("tcp", "udp", "pipeline"):
            if "rss_kb_per_1k_connections" not in m:
                fail(f"{row['workload']} row missing rss_kb_per_1k_connections")
        if row["workload"] == "file":
            if "bytes_per_s" not in m:
                fail("file row missing bytes_per_s")
        if row["workload"] in ("dns_cache", "file"):
            if m.get("validated") != expected_units(row["workload"], row["params"]):
                fail(f"{row['workload']} row missing/wrong validated metric")
        by_impl.setdefault(row["impl"], []).append(row)

    def has(workload, pred):
        return any(
            r["workload"] == workload and pred(r) for r in rows
            if r["impl"] == "anio"
        )

    if not has("timer", lambda r: r["params"].get("timers") == 100000):
        fail("missing 100k one-shot timer storm row")
    if not has("timer_cancel", lambda r: r["params"].get("timers", 0) >= 10000):
        fail("missing >=10k timer cancellation row")
    if not has("timer_repeat", lambda r:
               r["params"].get("timers") == 10000
               and r["params"].get("repeat_ms") == 10
               and r["params"].get("fires") == 10):
        fail("missing 10k repeating timer row")
    for conns in (1, 64, 256):
        for payload in (64, 4096):
            for wl in ("tcp", "udp"):
                if not has(wl, lambda r, c=conns, p=payload:
                           r["params"].get("connections") == c
                           and r["params"].get("payload") == p
                           and r["params"].get("messages") == 200):
                    fail(f"missing {wl} cell {conns}x{payload}")
    if not has("tcp", lambda r: r["params"].get("connections") == 4096
               and r["params"].get("payload") == 64):
        fail("missing 4096-connection TCP cell")
    for conns in (1, 64):
        if not has("tcp", lambda r, c=conns:
                   r["params"].get("connections") == c
                   and r["params"].get("payload") == 65536):
            fail(f"missing {conns}x65536 TCP cell")
    if not has("pipeline", lambda r:
               r["params"].get("connections") == 1000
               and r["params"].get("depth") == 256
               and r["params"].get("messages") == 256
               and r["params"].get("payload") == 64):
        fail("missing 1000-connection x 256-deep pipeline row")
    for size, count in ((4096, 1024), (65536, 256), (1048576, 64)):
        for pattern in ("seq", "rand"):
            for fop in ("read", "write"):
                if not has("file", lambda r, sz=size, cnt=count, pat=pattern, op=fop:
                           r["params"].get("size") == sz
                           and r["params"].get("ops") == cnt
                           and r["params"].get("pattern") == pat
                           and r["params"].get("op") == op):
                    fail(f"missing file cell {fop} {pattern} {size}")
    if not has("dns", lambda r: r["params"].get("lookups") == 1000):
        fail("missing 1k DNS burst row")
    if not has("dns_cache", lambda r:
               r["params"].get("lookups") == 1000
               and r["params"].get("entries") == 64):
        fail("missing 1k DNS warm-cache row")
    if not has("rss", lambda r: r["params"].get("kind") == "timers"
               and r["params"].get("timers") == 1000):
        fail("missing RSS per 1k timers row")
    if not has("rss", lambda r: r["params"].get("kind") == "connections"
               and r["params"].get("connections") == 1000):
        fail("missing RSS per 1k connections row")
    for impl in ("anio", "libuv", "asio"):
        if impl not in by_impl:
            fail(f"no rows for impl {impl}")
    return rows


def check_gate(payload):
    gate = payload["gate"]
    if gate.get("status") not in ("PASS", "FAIL"):
        fail(f"invalid gate status: {gate.get('status')}")
    if gate.get("phase") != "Phase 1 parity":
        fail("gate phase label missing/wrong")
    crit = gate.get("criteria", {})
    if crit.get("throughput_min_ratio") != 0.97 or \
       crit.get("latency_max_ratio") != 1.05 or \
       crit.get("geomean_throughput_min_ratio") != 1.0:
        fail("gate criteria differ from Phase 1 contract")
    if crit.get("rss_max_ratio") != 1.05:
        fail("gate missing rss_max_ratio 1.05")

    rows = payload["results"]
    cells = {}
    for row in rows:
        if row["impl"] not in ("anio", "libuv", "asio"):
            continue
        key = (row["workload"], json.dumps(row["params"], sort_keys=True))
        cells.setdefault(key, {})[row["impl"]] = row

    entries = {}
    for e in gate["rows"]:
        entries[(e["workload"], json.dumps(e["params"], sort_keys=True))] = e
    if len(entries) != len(cells):
        fail(f"gate entry count {len(entries)} != cell count {len(cells)}")

    tput_ratios = []
    p99_ratios = []
    for key, impls in cells.items():
        workload, pkey = key
        params = json.loads(pkey)
        e = entries.get(key)
        if e is None:
            fail(f"gate missing cell {workload} {params}")
        anio = impls.get("anio")
        refs = [impls[i] for i in ("libuv", "asio") if i in impls]
        if anio is None or anio["status"] != "ok" or not refs:
            fail(f"gate cell missing ok rows: {workload} {params}")
        if workload == "rss":
            best = min(refs, key=lambda r: r["metrics"]["max_rss_kb"])
            want_ratio = round(
                anio["metrics"]["max_rss_kb"] /
                max(best["metrics"]["max_rss_kb"], 1), 4)
            if e.get("kind") != "rss":
                fail("rss gate entry missing kind=rss")
            if abs(e["rss_ratio"] - want_ratio) > 2e-4:
                fail(f"gate rss ratio mismatch {e['rss_ratio']} vs {want_ratio}")
            want_pass = want_ratio <= 1.05
            if e["rss_pass"] != want_pass:
                fail("gate rss_pass inconsistent")
            if e["status"] != ("ok" if want_pass else "fail"):
                fail("gate rss status inconsistent")
            if e["best_ref_rss_impl"] != best["impl"]:
                fail("gate rss best ref impl mismatch")
            continue
        best_t = max(refs, key=lambda r: r["metrics"]["throughput_per_s"])
        best_p50 = min(refs, key=lambda r: r["metrics"]["p50_ns"])
        best_p99 = min(refs, key=lambda r: r["metrics"]["p99_ns"])
        rt = anio["metrics"]["throughput_per_s"] / best_t["metrics"]["throughput_per_s"]
        r50 = anio["metrics"]["p50_ns"] / max(best_p50["metrics"]["p50_ns"], 1)
        r99 = anio["metrics"]["p99_ns"] / max(best_p99["metrics"]["p99_ns"], 1)
        if abs(e["throughput_ratio"] - round(rt, 4)) > 2e-4:
            fail(f"gate throughput ratio mismatch {workload} {params}")
        if abs(e["p50_ratio"] - round(r50, 4)) > 2e-4:
            fail(f"gate p50 ratio mismatch {workload} {params}")
        if abs(e["p99_ratio"] - round(r99, 4)) > 2e-4:
            fail(f"gate p99 ratio mismatch {workload} {params}")
        checks = (rt >= 0.97, r50 <= 1.05, r99 <= 1.05)
        if (e["throughput_pass"], e["p50_pass"], e["p99_pass"]) != checks:
            fail(f"gate pass flags inconsistent {workload} {params}")
        if e["status"] != ("ok" if all(checks) else "fail"):
            fail(f"gate cell status inconsistent {workload} {params}")
        tput_ratios.append(rt)
        p99_ratios.append(r99)

    geo_t = round(math.exp(sum(math.log(v) for v in tput_ratios) /
                           len(tput_ratios)), 4)
    geo_p99 = round(math.exp(sum(math.log(v) for v in p99_ratios) /
                             len(p99_ratios)), 4)
    if abs(gate["geomean_throughput_ratio"] - geo_t) > 2e-4:
        fail(f"gate geomean throughput mismatch: "
             f"{gate['geomean_throughput_ratio']} vs {geo_t}")
    if abs(gate["geomean_p99_ratio"] - geo_p99) > 2e-4:
        fail(f"gate geomean p99 mismatch: {gate['geomean_p99_ratio']} vs {geo_p99}")
    all_ok = all(e["status"] == "ok" for e in gate["rows"])
    if gate["all_cells_pass"] != all_ok:
        fail("gate all_cells_pass inconsistent")
    if gate["geomean_pass"] != (geo_t >= 1.0):
        fail("gate geomean_pass inconsistent")
    want_status = "PASS" if (all_ok and geo_t >= 1.0) else "FAIL"
    if gate["status"] != want_status:
        fail(f"gate status inconsistent: {gate['status']} vs {want_status}")
    return gate


def check_phase2(payload, gate):
    p2 = payload["phase2"]
    if p2.get("phase") != "Phase 2 (+30-50% target)":
        fail("phase2 phase label missing/wrong")
    if p2.get("status") not in ("MET", "NOT_MET"):
        fail(f"invalid phase2 status: {p2.get('status')}")
    crit = p2.get("criteria", {})
    if crit.get("throughput_geomean_uplift_min") != 0.30 or \
       crit.get("throughput_single_workload_uplift_min") != 0.50 or \
       crit.get("p99_geomean_reduction_min") != 0.30:
        fail("phase2 criteria missing/wrong")
    if not p2.get("unverified_workloads"):
        fail("phase2 must list unverified workload classes")
    unv = " ".join(p2["unverified_workloads"]).lower()
    for marker in ("unverified", "unix"):
        if marker not in unv:
            fail(f"phase2 unverified list missing {marker}")
    targets = p2.get("target_classes", {})
    for key in ("tcp_echo", "pipelined_request_response", "file_io"):
        if targets.get(key) != "measured":
            fail(f"phase2 must mark {key} measured")

    measured = [e for e in gate["rows"]
                if e.get("kind") == "throughput" and e.get("status") in ("ok", "fail")]
    geo_t = round(math.exp(sum(math.log(e["throughput_ratio"]) for e in measured) /
                           len(measured)), 4)
    geo_p99 = round(math.exp(sum(math.log(e["p99_ratio"]) for e in measured) /
                             len(measured)), 4)
    if abs(p2["geomean_throughput_ratio"] - geo_t) > 2e-4:
        fail("phase2 geomean throughput ratio inconsistent")
    if abs(p2["geomean_p99_ratio"] - geo_p99) > 2e-4:
        fail("phase2 geomean p99 ratio inconsistent")
    uplift = round(geo_t - 1.0, 4)
    reduction = round(1.0 - geo_p99, 4)
    if abs(p2["geomean_throughput_uplift"] - uplift) > 2e-4:
        fail("phase2 uplift inconsistent")
    if abs(p2["geomean_p99_reduction"] - reduction) > 2e-4:
        fail("phase2 p99 reduction inconsistent")

    by_class = {}
    for e in measured:
        by_class.setdefault(e["workload"], []).append(e)
    class_rows = {c["workload"]: c for c in p2["classes"]}
    if set(class_rows) != set(by_class):
        fail("phase2 class set mismatch")
    classes_30 = 0
    classes_50 = 0
    for wl, cells in by_class.items():
        c = class_rows[wl]
        ct = round(math.exp(sum(math.log(x["throughput_ratio"]) for x in cells) /
                            len(cells)), 4)
        cp = round(math.exp(sum(math.log(x["p99_ratio"]) for x in cells) /
                            len(cells)), 4)
        if abs(c["geomean_throughput_ratio"] - ct) > 2e-4:
            fail(f"phase2 class {wl} throughput ratio mismatch")
        if abs(c["geomean_p99_ratio"] - cp) > 2e-4:
            fail(f"phase2 class {wl} p99 ratio mismatch")
        if abs(c["geomean_throughput_uplift"] - round(ct - 1.0, 4)) > 2e-4:
            fail(f"phase2 class {wl} uplift mismatch")
        if abs(c["geomean_p99_reduction"] - round(1.0 - cp, 4)) > 2e-4:
            fail(f"phase2 class {wl} p99 reduction mismatch")
        if c["phase1_parity"] != all(x["status"] == "ok" for x in cells):
            fail(f"phase2 class {wl} parity flag mismatch")
        if ct - 1.0 >= 0.30:
            classes_30 += 1
        if ct - 1.0 >= 0.50:
            classes_50 += 1
    if p2["classes_with_uplift_30pct"] != classes_30:
        fail("phase2 classes_with_uplift_30pct inconsistent")
    if p2["classes_with_uplift_50pct"] != classes_50:
        fail("phase2 classes_with_uplift_50pct inconsistent")
    all_parity = all(c["phase1_parity"] for c in p2["classes"])
    t_met = (uplift >= 0.30 and classes_50 >= 1 and classes_30 >= 3
             and all_parity and gate["status"] == "PASS")
    l_met = (reduction >= 0.30 and classes_30 >= 3
             and all_parity and gate["status"] == "PASS")
    if p2["throughput_target_met"] != t_met:
        fail("phase2 throughput_target_met inconsistent")
    if p2["latency_target_met"] != l_met:
        fail("phase2 latency_target_met inconsistent")
    want = "MET" if (t_met or l_met) else "NOT_MET"
    if p2["status"] != want:
        fail(f"phase2 status inconsistent: {p2['status']} vs {want}")
    if p2["status"] == "NOT_MET" and not p2.get("reason"):
        fail("phase2 NOT_MET needs an explicit reason")


def check_markdown(md_path, payload):
    if not md_path.is_file():
        fail(f"markdown result missing: {md_path}")
    text = md_path.read_text(encoding="utf-8")
    for marker in ("anio benchmark results", "Phase 1 gate", "Phase 2 target",
                   "## Loop/timer storm", "## Timer cancellation",
                   "## Repeating timer storm", "## TCP echo",
                   "## Pipelined request/response echo",
                   "## Async file read/write", "## UDP echo",
                   "## DNS burst", "## DNS warm-cache lookups",
                   "## RSS per 1k", "Unverified workloads/classes",
                   payload["gate"]["status"], payload["phase2"]["status"]):
        if marker not in text:
            fail(f"markdown missing marker: {marker}")
    if str(payload["kernel"]) not in text:
        fail("markdown missing kernel metadata")
    if str(payload["pinned_cpu"]) not in text:
        fail("markdown missing pinned CPU metadata")


def main():
    reps_env = os.environ.get("BENCH_MATRIX_REPS", "5")
    try:
        reps = int(reps_env)
    except ValueError:
        fail(f"BENCH_MATRIX_REPS must be an integer, got {reps_env!r}")
    if reps < 1:
        fail("BENCH_MATRIX_REPS must be >= 1")

    # 1. Quick smoke with both AnLang backends (interpreter + native).
    quick_out, quick_err = run_bench(["--quick", "--anl-mode", "both"], 900)
    quick_path = parse_wrote_json(quick_out)
    try:
        quick = json.loads(quick_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"invalid quick JSON {quick_path}: {exc}")
    interp_rows = [r for r in quick["results"] if r["impl"] == "anio-interp"]
    if not interp_rows:
        fail("quick both-mode run produced no anio-interp rows")
    for r in interp_rows:
        if r["status"] != "ok":
            fail(f"quick interpreter row failed: {r['workload']} {r['reason']}")
    for r in quick["results"]:
        if r["impl"] in ("anio", "libuv", "asio") and r["status"] != "ok":
            fail(f"quick row failed: {r['impl']} {r['workload']} {r['reason']}")

    # 2. Full/matrix run producing the committed result shape.
    args = ["--matrix", "--reps", str(reps)]
    out, err = run_bench(args, 1800)
    json_path = parse_wrote_json(out)
    try:
        payload = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"invalid matrix JSON {json_path}: {exc}")

    check_metadata(payload, "matrix", reps)
    check_rows(payload)
    gate = check_gate(payload)
    check_phase2(payload, gate)
    check_markdown(json_path.with_suffix(".md"), payload)

    print("anio bench matrix smoke ok")
    print(f"  json={json_path}")
    print(f"  mode=matrix reps={reps} rows={len(payload['results'])}")
    print(f"  phase1_gate={gate['status']} "
          f"geomean_tput={gate['geomean_throughput_ratio']} "
          f"geomean_p99={gate['geomean_p99_ratio']}")
    print(f"  phase2_target={payload['phase2']['status']} "
          f"uplift={payload['phase2']['geomean_throughput_uplift']:+.4f} "
          f"p99_reduction={payload['phase2']['geomean_p99_reduction']:+.4f}")
    print(f"  unverified={len(payload['phase2']['unverified_workloads'])} "
          "workload classes listed")


if __name__ == "__main__":
    main()
