#!/usr/bin/env python3
"""Smoke-test the pure-AnLang anio.simd benchmark slice.

Covers:
- benchmark driver ``bench/anl/anio_simd_bench.anl`` in interpreter and
  native modes (baseline and ``--cpu native`` builds) with identical canonical
  results, sinks and ``SIMD_BENCH_DIGEST`` for every workload;
- runtime capability reporting for the default SIMD path (``path=1
  features=7 width=32``) and forced scalar path (``ANIO_SIMD_DISABLE=1``:
  ``path=0 features=1 width=0``), plus per-row scalar/SIMD parity markers;
- native AddressSanitizer/LeakSanitizer pass when libasan is available;
- invalid argument handling (``--bytes`` floor, ``--iterations`` floor);
- ``bench/simd_runner.py`` quick benchmark for ``baseline`` and ``native`` CPU
  profiles producing schema-1 JSON + Markdown with recomputed medians,
  throughput, per-repetition raw timings, parity blocks and truthful
  PASS/FAIL gate output. The positive case runs with the default no-regression
  criterion (``--min-throughput-ratio 0.97``) and prints the threshold it
  used; a strict negative gate must exit non-zero with a non-empty
  ``failed_cells`` list and measured values.

Run from the repository root:
    python3 tests/anio_simd_bench_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
"""
import datetime
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DRIVER = REPO / "bench" / "anl" / "anio_simd_bench.anl"
RUNNER = REPO / "bench" / "simd_runner.py"
ANIO_SIMD = REPO / "src" / "anio_simd.anl"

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

CASES = (
    "capabilities",
    "parity",
    "asan",
    "arguments",
    "runner_artifacts",
    "gate_negative",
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


def check_clean(stage, proc):
    if proc.returncode != 0:
        fail(f"{stage} failed rc={proc.returncode}", proc.stdout + proc.stderr)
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


def normalize_output(out):
    if out.endswith(b"\n0\n"):
        return out[:-2]
    if out == b"0\n":
        return b""
    return out


def parse_kv(tokens):
    out = {}
    for token in tokens:
        if "=" in token:
            key, value = token.split("=", 1)
            out[key] = value
    return out


def parse_output(out, label):
    text = out.decode("utf-8", "replace")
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
        elif line.startswith("SIMD_BENCH_CAPS "):
            if caps is not None:
                fail(f"{label}: duplicate caps line", text)
            caps = parse_kv(line.split()[1:])
        elif line.startswith("SIMD_BENCH "):
            kv = parse_kv(line.split()[1:])
            name = kv.get("workload")
            if name is None or name in rows:
                fail(f"{label}: bad/duplicate workload row: {line}", text)
            rows[name] = kv
        elif line.startswith("SIMD_BENCH_DIGEST "):
            if digest is not None:
                fail(f"{label}: duplicate digest line", text)
            digest = parse_kv(line.split()[1:])
    if not saw_ok:
        fail(f"{label}: missing SIMD_BENCH_OK", text)
    if caps is None or digest is None:
        fail(f"{label}: missing caps/digest", text)
    if tuple(sorted(rows)) != tuple(sorted(WORKLOADS)):
        fail(f"{label}: workload set mismatch: {sorted(rows)}", text)
    if digest.get("parity") != "ok":
        fail(f"{label}: digest parity not ok: {digest}", text)
    if int(digest["rows"]) != len(WORKLOADS):
        fail(f"{label}: digest row count mismatch: {digest}", text)
    for name in WORKLOADS:
        kv = rows[name]
        if kv.get("parity") != "ok":
            fail(f"{label}: row {name} parity not ok: {kv}", text)
        if int(kv["elapsed_ns"]) <= 0:
            fail(f"{label}: row {name} non-positive elapsed: {kv}", text)
        if int(kv["bytes"]) <= 0 or int(kv["iterations"]) <= 0:
            fail(f"{label}: row {name} bad bytes/iterations: {kv}", text)
    return {
        "caps": caps,
        "rows": rows,
        "digest": int(digest["digest"]),
        "digest_line": digest,
    }


def check_caps(parsed, expected_path, label):
    caps = parsed["caps"]
    if expected_path == "simd":
        expected = {"path": "1", "features": "7", "width": "32",
                    "available": "1", "scalar_forced": "0"}
    else:
        expected = {"path": "0", "features": "1", "width": "0",
                    "available": "0", "scalar_forced": "1"}
    for key, value in expected.items():
        if caps.get(key) != value:
            fail(f"{label}: caps {key}={caps.get(key)} != {value}", str(caps))
    if parsed["digest_line"].get("path") != expected["path"]:
        fail(f"{label}: digest path mismatch", str(parsed["digest_line"]))
    for name in WORKLOADS:
        if parsed["rows"][name].get("path") != expected["path"]:
            fail(f"{label}: {name} path mismatch", str(parsed["rows"][name]))


def compare_canonical(base, other, label):
    if base["digest"] != other["digest"]:
        fail(f"{label}: digest differs: {base['digest']} vs "
             f"{other['digest']}")
    for name in WORKLOADS:
        a = base["rows"][name]
        b = other["rows"][name]
        for key in ("bytes", "iterations", "result", "sink"):
            if a[key] != b[key]:
                fail(f"{label}: {name} {key} differs: {a[key]} vs {b[key]}")


def run_interpreter(env, byte_count, iterations, stage):
    proc = subprocess.run(
        [str(ANLANG), "run", str(DRIVER), "--",
         "--bytes", str(byte_count), "--iterations", str(iterations)],
        cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
    )
    check_clean(stage, proc)
    return normalize_output(proc.stdout)


def build_native(src, exe, env, stage, cpu=None):
    cmd = [str(ANLANG), "build", str(src), "-O2", "-o", str(exe)]
    if cpu:
        cmd += ["--cpu", cpu]
    proc = subprocess.run(
        cmd, cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean(stage, proc)
    if not exe.exists():
        fail(f"{stage}: did not produce executable")


def run_native(exe, env, byte_count, iterations, stage, san_env=None):
    run_env = dict(env)
    if san_env:
        run_env.update(san_env)
    proc = subprocess.run(
        [str(exe), "--bytes", str(byte_count),
         "--iterations", str(iterations)],
        cwd=str(REPO), env=run_env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
    )
    check_clean(stage, proc)
    check_no_sanitizer(stage, proc)
    return proc.stdout


def validate_runner_payload(payload, json_path, md_path, stem, cpus, reps,
                            byte_count, iterations, tag, label,
                            expected_min_ratio=None):
    if payload.get("schema") != 1:
        fail(f"{label}: schema must be 1")
    if payload.get("mode") != "quick":
        fail(f"{label}: mode mismatch")
    if payload.get("tag") != tag:
        fail(f"{label}: tag mismatch")
    for key in ("date", "host", "kernel", "arch", "anlang_version",
                "driver_sha256", "flags", "command"):
        if not payload.get(key):
            fail(f"{label}: missing metadata {key}")
    if payload.get("cpus") != cpus:
        fail(f"{label}: cpus mismatch: {payload.get('cpus')}")
    cfg = payload.get("config", {})
    if (cfg.get("bytes"), cfg.get("iterations"), cfg.get("reps")) != \
            (byte_count, iterations, reps):
        fail(f"{label}: config mismatch: {cfg}")
    rows = payload.get("results", [])
    if len(rows) != len(cpus) * 2 * len(WORKLOADS):
        fail(f"{label}: unexpected result row count {len(rows)}")
    by_key = {}
    for row in rows:
        key = (row["cpu"], row["path"], row["workload"])
        if key in by_key:
            fail(f"{label}: duplicate row {key}")
        by_key[key] = row
        if row.get("status") != "ok":
            fail(f"{label}: row not ok: {row}")
        m = row["metrics"]
        raw = m.get("raw_elapsed_ns")
        if not isinstance(raw, list) or len(raw) != reps:
            fail(f"{label}: raw reps mismatch: {row}")
        if any(not isinstance(v, int) or v <= 0 for v in raw):
            fail(f"{label}: bad raw elapsed values: {row}")
        ordered = sorted(raw)
        mid = reps // 2
        med = (ordered[mid] if reps % 2 == 1 else
               (ordered[mid - 1] + ordered[mid]) // 2)
        if m["median_elapsed_ns"] != med:
            fail(f"{label}: median not recomputed from raw reps: {row}")
        expected_tput = m["bytes"] * m["iterations"] * 1e9 / med
        if not math.isfinite(m["throughput_bytes_per_s"]) or \
                m["throughput_bytes_per_s"] <= 0:
            fail(f"{label}: non-finite/zero throughput: {row}")
        if abs(m["throughput_bytes_per_s"] - expected_tput) > 1e-3:
            fail(f"{label}: throughput not recomputed: {row}")
        if m.get("parity") != "ok":
            fail(f"{label}: row parity not ok: {row}")
    for cpu in cpus:
        for path in ("scalar", "simd"):
            for name in WORKLOADS:
                key = (cpu, path, name)
                if key not in by_key:
                    fail(f"{label}: missing row {key}")
                row = by_key[key]
                if row["metrics"]["result"] is None:
                    fail(f"{label}: missing result: {row}")
    parity = payload.get("parity", {})
    if parity.get("status") != "pass" or parity.get("errors"):
        fail(f"{label}: parity block failed: {parity}")
    if int(parity.get("rows", 0)) != len(cpus) * len(WORKLOADS):
        fail(f"{label}: parity row count mismatch: {parity}")
    if parity.get("digest") is None:
        fail(f"{label}: parity digest missing")
    if len(payload.get("comparisons", [])) != len(cpus) * len(WORKLOADS):
        fail(f"{label}: comparisons count mismatch")
    raw_runs = payload.get("raw_runs", [])
    if len(raw_runs) != len(cpus) * 2 * reps:
        fail(f"{label}: raw_runs count mismatch")
    raw_by = {}
    for run in raw_runs:
        key = (run["cpu"], run["path"])
        bucket = raw_by.setdefault(key, {})
        for name in WORKLOADS:
            row = run["rows"][name]
            entry = bucket.setdefault(name, {"elapsed_ns": [],
                                             "result": set(),
                                             "sink": set()})
            entry["elapsed_ns"].append(row["elapsed_ns"])
            entry["result"].add(row["result"])
            entry["sink"].add(row["sink"])
    for key, bucket in raw_by.items():
        cpu, path = key
        for name in WORKLOADS:
            entry = bucket[name]
            metrics = by_key[(cpu, path, name)]["metrics"]
            if sorted(entry["elapsed_ns"]) != sorted(
                    metrics["raw_elapsed_ns"]):
                fail(f"{label}: raw_runs timings mismatch for {key}/{name}")
            if len(entry["result"]) != 1 or len(entry["sink"]) != 1:
                fail(f"{label}: unstable raw result/sink for {key}/{name}")
            if entry["result"].pop() != metrics["result"] or \
                    entry["sink"].pop() != metrics["sink"]:
                fail(f"{label}: raw_runs result/sink mismatch for {key}/{name}")
    if len(raw_by) != len(cpus) * 2:
        fail(f"{label}: raw_runs cpu/path coverage mismatch")
    gate = payload.get("gate", {})
    if gate.get("status") not in ("PASS", "FAIL", "SKIP"):
        fail(f"{label}: bad gate status: {gate}")
    min_ratio = gate.get("criteria", {}).get("min_throughput_ratio")
    if min_ratio is None:
        fail(f"{label}: gate criteria missing")
    if gate.get("min_throughput_ratio") != min_ratio:
        fail(f"{label}: gate top-level min_throughput_ratio missing/mismatch")
    if min_ratio <= 0.0:
        fail(f"{label}: gate threshold must be > 0, got {min_ratio}")
    if expected_min_ratio is not None and min_ratio != expected_min_ratio:
        fail(f"{label}: gate threshold {min_ratio} != expected "
             f"{expected_min_ratio}")
    if not gate.get("criterion"):
        fail(f"{label}: gate criterion text missing")
    if len(gate.get("rows", [])) != len(cpus) * len(WORKLOADS):
        fail(f"{label}: gate rows mismatch")
    failed_cells = gate.get("failed_cells")
    if not isinstance(failed_cells, list):
        fail(f"{label}: gate failed_cells list missing")
    expected_failed = []
    for cell in gate.get("rows", []):
        if cell.get("status") not in ("pass", "fail", "skip"):
            fail(f"{label}: bad gate cell: {cell}")
        if "throughput_ratio" not in cell:
            fail(f"{label}: gate cell missing ratio: {cell}")
        if not isinstance(cell.get("throughput_pass"), bool):
            fail(f"{label}: gate cell throughput_pass must be bool: {cell}")
        cpu = cell["cpu"]
        name = cell["workload"]
        sm = by_key[(cpu, "scalar", name)]["metrics"]
        dm = by_key[(cpu, "simd", name)]["metrics"]
        ratio = (dm["throughput_bytes_per_s"] /
                 sm["throughput_bytes_per_s"])
        if abs(ratio - cell["throughput_ratio"]) > 1e-6:
            fail(f"{label}: gate ratio not recomputed for {cpu}/{name}")
        expected_ok = ratio >= min_ratio
        expected_status = "pass" if expected_ok else "fail"
        if cell["throughput_pass"] is not expected_ok:
            fail(f"{label}: gate throughput_pass inconsistent for "
                 f"{cpu}/{name}")
        if cell["status"] != expected_status:
            fail(f"{label}: gate cell status inconsistent for {cpu}/{name}")
        if not expected_ok:
            expected_failed.append((cpu, name))
    failed_keys = [(f.get("cpu"), f.get("workload")) for f in failed_cells]
    if failed_keys != expected_failed:
        fail(f"{label}: gate failed_cells mismatch: {failed_keys} != "
             f"{expected_failed}")
    expected_overall = "FAIL" if expected_failed else "PASS"
    if gate.get("status") != expected_overall:
        fail(f"{label}: gate status {gate.get('status')} != {expected_overall}")
    if not md_path.is_file():
        fail(f"{label}: Markdown missing at {md_path}")
    md = md_path.read_text(encoding="utf-8")
    for needle in ("# anio.simd benchmark", "Parity: **pass**",
                   f"Gate: **{gate['status']}**",
                   "Scalar MB/s", "SIMD MB/s"):
        if needle not in md:
            fail(f"{label}: Markdown missing {needle!r}")
    for cpu, name in expected_failed:
        if f"`{cpu}/{name}`" not in md:
            fail(f"{label}: Markdown missing failed cell {cpu}/{name}")
    for name in WORKLOADS:
        if f"`{name}`" not in md:
            fail(f"{label}: Markdown missing workload {name}")
    if json_path.name != f"{stem}.json":
        fail(f"{label}: unexpected JSON name {json_path.name}")
    if not json_path.read_text(encoding="utf-8").endswith("\n"):
        fail(f"{label}: JSON missing trailing newline")
    return by_key, gate


def main():
    if not ANLANG.is_file():
        fail(f"anlangc not found at {ANLANG}; set ANLANG_ROOT")
    for path in (DRIVER, RUNNER, ANIO_SIMD):
        if not path.is_file():
            fail(f"required file missing: {path}")

    env = base_env()
    disabled_env = dict(env)
    disabled_env["ANIO_SIMD_DISABLE"] = "1"
    libasan = next(
        (p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                     "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
         if Path(p).exists()), None)
    san_env = None
    if libasan:
        san_env = {
            "LD_PRELOAD": libasan,
            "ASAN_OPTIONS": "detect_leaks=1:halt_on_error=0",
        }

    with tempfile.TemporaryDirectory(prefix="anio_simd_bench_") as td:
        tmp = Path(td)
        small_bytes = 512
        small_iters = 1

        # Interpreter default and scalar-forced paths.
        interp_default_raw = run_interpreter(
            env, small_bytes, small_iters, "interpreter default")
        interp_default = parse_output(interp_default_raw,
                                      "interpreter default")
        interp_disabled_raw = run_interpreter(
            disabled_env, small_bytes, small_iters, "interpreter disabled")
        interp_disabled = parse_output(interp_disabled_raw,
                                       "interpreter disabled")
        check_caps(interp_default, "simd", "interpreter default")
        check_caps(interp_disabled, "scalar", "interpreter disabled")

        # Native baseline and --cpu native builds.
        exe_base = tmp / "anio_simd_bench_base"
        build_native(DRIVER, exe_base, env, "native baseline build")
        native_default_raw = run_native(
            exe_base, env, small_bytes, small_iters, "native baseline default")
        native_default = parse_output(native_default_raw,
                                      "native baseline default")
        check_caps(native_default, "simd", "native baseline default")
        native_disabled_raw = run_native(
            exe_base, disabled_env, small_bytes, small_iters,
            "native baseline disabled")
        native_disabled = parse_output(native_disabled_raw,
                                       "native baseline disabled")
        check_caps(native_disabled, "scalar", "native baseline disabled")

        exe_native = tmp / "anio_simd_bench_cpu_native"
        build_native(DRIVER, exe_native, env, "native --cpu native build",
                     cpu="native")
        native_cpu_raw = run_native(
            exe_native, env, small_bytes, small_iters,
            "native --cpu native default")
        native_cpu = parse_output(native_cpu_raw, "native --cpu native default")
        check_caps(native_cpu, "simd", "native --cpu native default")
        native_cpu_disabled_raw = run_native(
            exe_native, disabled_env, small_bytes, small_iters,
            "native --cpu native disabled")
        native_cpu_disabled = parse_output(
            native_cpu_disabled_raw, "native --cpu native disabled")
        check_caps(native_cpu_disabled, "scalar",
                   "native --cpu native disabled")

        compare_canonical(interp_default, interp_disabled,
                          "interpreter default vs scalar")
        compare_canonical(interp_default, native_default,
                          "interpreter vs native baseline")
        compare_canonical(interp_default, native_disabled,
                          "interpreter vs native scalar")
        compare_canonical(interp_default, native_cpu,
                          "interpreter vs native --cpu native")
        compare_canonical(interp_default, native_cpu_disabled,
                          "interpreter vs native --cpu native scalar")
        for text in (native_default_raw, native_cpu_raw,
                     native_disabled_raw, native_cpu_disabled_raw):
            if b"SIMD_BENCH_OK" not in text:
                fail("native output missing SIMD_BENCH_OK", text)
        print("SIMD_BENCH_PASS case=capabilities")
        print("SIMD_BENCH_PASS case=parity")

        # Invalid arguments must fail non-zero with a diagnostic.
        for args, needle in (
            (["--bytes", "32", "--iterations", "1"], "--bytes"),
            (["--bytes", "512", "--iterations", "0"], "--iterations"),
        ):
            proc = subprocess.run(
                [str(exe_base)] + args, cwd=str(REPO), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
            )
            if proc.returncode == 0:
                fail(f"invalid args {args} unexpectedly succeeded",
                     proc.stdout + proc.stderr)
            if needle.encode() not in proc.stderr:
                fail(f"invalid args {args} missing {needle} diagnostic",
                     proc.stderr)
        print("SIMD_BENCH_PASS case=arguments")

        # Native ASan/LSan pass on both paths.
        if libasan:
            san_simd_raw = run_native(
                exe_base, env, small_bytes, small_iters,
                "native asan simd", san_env=san_env)
            san_scalar_raw = run_native(
                exe_base, disabled_env, small_bytes, small_iters,
                "native asan scalar", san_env=san_env)
            compare_canonical(
                interp_default, parse_output(san_simd_raw, "asan simd"),
                "asan simd parity")
            compare_canonical(
                interp_default, parse_output(san_scalar_raw, "asan scalar"),
                "asan scalar parity")
        else:
            print("sanitizer check: libasan not found (skipped)")
        print("SIMD_BENCH_PASS case=asan")

        # Runner quick benchmark across baseline and native profiles.
        cpus = ["baseline", "native"]
        reps = 5
        bench_bytes = 16384
        bench_iters = 128
        tag = "smoke"
        pos_dir = tmp / "positive"
        # Positive case deliberately omits --min-throughput-ratio so the
        # default no-regression criterion (0.97) is what is exercised.
        pos = subprocess.run(
            [sys.executable, str(RUNNER), "--mode", "quick",
             "--bytes", str(bench_bytes),
             "--iterations", str(bench_iters),
             "--reps", str(reps), "--cpus", ",".join(cpus),
             "--results-dir", str(pos_dir), "--tag", tag],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
        )
        if pos.returncode != 0:
            fail(f"runner positive failed rc={pos.returncode}",
                 pos.stdout + pos.stderr)
        pos_text = pos.stdout.decode("utf-8", "replace")
        for needle in ("GATE status=PASS min_throughput_ratio=0.97 "
                       "failed_cells=0",
                       "PARITY status=PASS",
                       "GATE CELL cpu=baseline workload=find_byte",
                       "GATE CELL cpu=native workload=adler32",
                       "throughput_pass=true",
                       "anio simd bench ok"):
            if needle not in pos_text:
                fail(f"runner positive output missing {needle!r}", pos_text)
        today = datetime.date.today().isoformat()
        stem = f"{today}-simd-{tag}"
        json_path = pos_dir / f"{stem}.json"
        md_path = pos_dir / f"{stem}.md"
        if not json_path.is_file() or not md_path.is_file():
            fail("runner positive did not write JSON/Markdown",
                 pos.stdout + pos.stderr)
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        by_key, gate = validate_runner_payload(
            payload, json_path, md_path, stem, cpus, reps, bench_bytes,
            bench_iters, tag, "positive", expected_min_ratio=0.97)
        if gate["status"] != "PASS":
            fail(f"positive gate status {gate['status']} != PASS")
        if gate["failed_cells"]:
            fail(f"positive gate has failed cells: {gate['failed_cells']}")
        print("SIMD_BENCH_GATE positive source=default "
              f"min_throughput_ratio={gate['min_throughput_ratio']} "
              f"status={gate['status']} failed_cells=0")
        # Caps path semantics recorded in result rows.
        for cpu in cpus:
            srow = by_key[(cpu, "scalar", "find_byte")]
            drow = by_key[(cpu, "simd", "find_byte")]
            if srow["path"] != "scalar" or drow["path"] != "simd":
                fail("result path labels wrong")
            # Canonical result/sink parity across paths for each workload.
            for name in WORKLOADS:
                s = by_key[(cpu, "scalar", name)]["metrics"]
                d = by_key[(cpu, "simd", name)]["metrics"]
                for key in ("result", "sink", "bytes", "iterations"):
                    if s[key] != d[key]:
                        fail(f"runner row parity mismatch {cpu}/{name}/{key}")
        print("SIMD_BENCH_PASS case=runner_artifacts")

        # Strict negative gate must exit non-zero and report measured cells.
        neg_dir = tmp / "negative"
        neg = subprocess.run(
            [sys.executable, str(RUNNER), "--mode", "quick",
             "--bytes", "2048", "--iterations", "4", "--reps", "1",
             "--cpus", "baseline", "--results-dir", str(neg_dir),
             "--tag", "gatefail", "--min-throughput-ratio", "999999.0"],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
        )
        neg_text = neg.stdout.decode("utf-8", "replace")
        if neg.returncode == 0:
            fail("negative gate unexpectedly succeeded", neg_text)
        for needle in ("GATE status=FAIL", "GATE FAIL cpu=baseline",
                       "throughput_ratio=", "PARITY status=PASS"):
            if needle not in neg_text:
                fail(f"negative gate output missing {needle!r}", neg_text)
        neg_json = neg_dir / f"{today}-simd-gatefail.json"
        if not neg_json.is_file():
            fail("negative gate JSON missing", neg_text)
        neg_payload = json.loads(neg_json.read_text(encoding="utf-8"))
        neg_gate = neg_payload["gate"]
        if neg_gate["status"] != "FAIL":
            fail("negative gate JSON status must be FAIL")
        if neg_gate["min_throughput_ratio"] != 999999.0:
            fail("negative gate threshold not recorded")
        if not neg_gate.get("failed_cells"):
            fail("negative gate failed_cells must be non-empty")
        if len(neg_gate["failed_cells"]) != len(WORKLOADS):
            fail(f"negative gate expected {len(WORKLOADS)} failed cells, "
                 f"got {len(neg_gate['failed_cells'])}")
        for cell in neg_gate["rows"]:
            if cell.get("throughput_pass") is not False:
                fail(f"negative gate cell throughput_pass must be false: "
                     f"{cell}")
        if not any(f.get("workload") == "find_byte" and
                   f.get("cpu") == "baseline"
                   for f in neg_gate["failed_cells"]):
            fail("negative gate failed_cells missing baseline/find_byte")
        if neg_payload["parity"]["status"] != "pass":
            fail("negative gate parity must still pass")
        print("SIMD_BENCH_GATE negative source=explicit "
              f"min_throughput_ratio={neg_gate['min_throughput_ratio']} "
              f"status={neg_gate['status']} "
              f"failed_cells={len(neg_gate['failed_cells'])}")
        # Zero/negative thresholds are rejected instead of bypassing the gate.
        for bad_ratio in ("0.0", "-1.0"):
            zero = subprocess.run(
                [sys.executable, str(RUNNER), "--mode", "quick",
                 "--cpus", "baseline", "--results-dir",
                 str(tmp / "zero-gate"),
                 "--min-throughput-ratio", bad_ratio],
                cwd=str(REPO), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
            )
            if zero.returncode == 0:
                fail(f"--min-throughput-ratio {bad_ratio} unexpectedly "
                     "accepted")
            if b"--min-throughput-ratio" not in zero.stderr:
                fail(f"--min-throughput-ratio {bad_ratio} missing "
                     "diagnostic", zero.stderr)
        # Invalid CPU profile rejected before running.
        bad = subprocess.run(
            [sys.executable, str(RUNNER), "--cpus", "bogus",
             "--results-dir", str(tmp / "bad")],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
        )
        if bad.returncode == 0:
            fail("invalid --cpus unexpectedly succeeded")
        print("SIMD_BENCH_PASS case=gate_negative")

        print("interpreter == native results/digest:",
              f"digest={interp_default['digest']} bytes={small_bytes} "
              f"iterations={small_iters}")
        print("runner positive JSON:", json_path)
        print("runner negative JSON:", neg_json)
        print("sanitizer check:",
              "LSan/ASan preload" if libasan else "libasan not found (skipped)")
        print("anio simd bench smoke ok (interpreter + native + --cpu native, "
              "scalar/SIMD parity, schema-1 JSON/Markdown gate)")


if __name__ == "__main__":
    main()
