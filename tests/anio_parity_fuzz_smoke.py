#!/usr/bin/env python3
"""Smoke-test the deterministic op-model parity fuzzer across loop backends.

Runs `bench/anl/anio_parity_fuzz.anl` natively for the full fixed-seed corpus
(16 seeds x 104 steps = 1664 steps) on the epoll and io_uring backends (or the
explicit epoll fallback when io_uring is unavailable), then checks that the
interpreter and native modes produce identical trace output for a bounded
prefix corpus. The interpreter evaluator caps execution at 1,000,000 steps, so
the interpreter run uses 4 seeds x 12 steps while the native run covers the full
corpus; both are checked for the `PARITY_FUZZ ... mismatches=0` scoreboard and
the `ANIO_IO_URING_DISABLE=1` epoll fallback path. The driver itself checks op
counter invariants and fd-count delta per side.

Run from the repository root:
    python3 tests/anio_parity_fuzz_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DRIVER = REPO / "bench" / "anl" / "anio_parity_fuzz.anl"

FULL_SEEDS = 16
FULL_STEPS = 104
REDUCED_ENV = {
    "ANIO_PARITY_SEED_COUNT": "4",
    "ANIO_PARITY_STEPS": "12",
}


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
    """Drop the interpreter's trailing return-value line, if present."""
    if out.endswith(b"\n0\n"):
        return out[:-2]
    if out == b"0\n":
        return b""
    return out


def parse_backend(text):
    m = re.search(r"^PARITY_BACKEND requested=(\d+) actual=(\d+) "
                  r"fallback_errno=(-?\d+)$", text, re.MULTILINE)
    if not m:
        fail("missing PARITY_BACKEND line", text)
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def check_scoreboard(stage, text, seeds, steps):
    expected = f"PARITY_FUZZ seeds={seeds} steps={steps} mismatches=0"
    if expected not in text:
        fail(f"{stage}: missing scoreboard '{expected}'", text)
    if "PARITY_MISMATCH" in text or "PARITY_BACKEND_ERROR" in text:
        fail(f"{stage}: mismatch/backend error in output", text)
    seed_lines = re.findall(r"^PARITY_SEED seed=(\d+) steps=(\d+) "
                            r"mismatches=(\d+)$", text, re.MULTILINE)
    if len(seed_lines) != seeds:
        fail(f"{stage}: expected {seeds} PARITY_SEED lines, "
             f"got {len(seed_lines)}", text)
    per_seed = steps // seeds
    for _, got_steps, mm in seed_lines:
        if int(got_steps) != per_seed or int(mm) != 0:
            fail(f"{stage}: bad PARITY_SEED line", text)


def check_no_leak_line(stage, text):
    # The final per-side record encodes the fd-count delta and counter
    # invariants; a failure flips the self-check and surfaces as a mismatch.
    if "PARITY_MISMATCH" in text or "mismatches=1" in text:
        fail(f"{stage}: invariant/fd-leak check failed", text)


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    if not DRIVER.exists():
        fail(f"parity fuzz driver missing at {DRIVER}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )
    for key in list(env):
        if key in ("ANIO_BACKEND", "ANIO_IO_URING_DISABLE") or \
                key.startswith("ANIO_PARITY_"):
            env.pop(key, None)
    assert "ANIO_IO_URING_DISABLE" not in env

    with tempfile.TemporaryDirectory(prefix="anio-parity-fuzz-") as td:
        exe = Path(td) / "anio_parity_fuzz"
        build = subprocess.run(
            [str(ANLANG), "build", str(DRIVER), "-o", str(exe)],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean("native build", build)
        if not exe.exists():
            fail("native build did not produce executable")

        # Full corpus on the native binary (epoll vs io_uring, or fallback).
        full = subprocess.run(
            [str(exe)], cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean("native full run", full)
        check_no_sanitizer("native full run", full)
        full_text = full.stdout.decode("utf-8", "replace")
        req, actual, fberr = parse_backend(full_text)
        if req != 3:
            fail(f"native full run requested backend {req}, expected 3",
                 full_text)
        if actual == 3:
            if fberr != 0:
                fail("io_uring active but fallback_errno nonzero", full_text)
            mode = "io_uring"
        elif actual == 1:
            if fberr <= 0:
                fail("epoll fallback without recorded errno", full_text)
            mode = "epoll-fallback"
        else:
            fail(f"unexpected backend actual={actual}", full_text)
        check_scoreboard("native full run", full_text,
                         FULL_SEEDS, FULL_SEEDS * FULL_STEPS)
        check_no_leak_line("native full run", full_text)
        print("native full corpus output:")
        sys.stdout.write(full_text)

        # Optional sanitizer pass over the full native corpus.
        libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                    "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                        if Path(p).exists()), None)
        if libasan:
            san_env = dict(env)
            san_env["LD_PRELOAD"] = libasan
            san_env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
            san = subprocess.run(
                [str(exe)], cwd=str(REPO), env=san_env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            check_clean("native full asan run", san)
            check_no_sanitizer("native full asan run", san)
            if f"PARITY_FUZZ seeds={FULL_SEEDS} steps={FULL_SEEDS * FULL_STEPS} mismatches=0".encode() not in san.stdout:
                fail("asan output missing scoreboard", san.stdout + san.stderr)

        # Interpreter vs native parity on a bounded prefix corpus.
        red_env = dict(env)
        red_env.update(REDUCED_ENV)
        interp = subprocess.run(
            [str(ANLANG), "run", str(DRIVER)],
            cwd=str(REPO), env=red_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean("interpreter reduced run", interp)
        interp_out = normalize_output(interp.stdout)
        interp_text = interp_out.decode("utf-8", "replace")
        red_seeds = int(REDUCED_ENV["ANIO_PARITY_SEED_COUNT"])
        red_steps = int(REDUCED_ENV["ANIO_PARITY_STEPS"])
        check_scoreboard("interpreter reduced run", interp_text,
                         red_seeds, red_seeds * red_steps)
        check_no_leak_line("interpreter reduced run", interp_text)

        nat_red = subprocess.run(
            [str(exe)], cwd=str(REPO), env=red_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean("native reduced run", nat_red)
        nat_red_out = normalize_output(nat_red.stdout)
        if nat_red_out != interp_out:
            fail("interpreter/native reduced output mismatch",
                 b"interpreter:\n" + interp_out +
                 b"\nnative:\n" + nat_red_out)
        print("interpreter reduced corpus output (matches native):")
        sys.stdout.write(interp_text)

        # Explicit epoll fallback path via ANIO_IO_URING_DISABLE=1.
        fb_env = dict(env)
        fb_env["ANIO_IO_URING_DISABLE"] = "1"
        fb = subprocess.run(
            [str(exe)], cwd=str(REPO), env=fb_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean("native fallback run", fb)
        fb_text = fb.stdout.decode("utf-8", "replace")
        req2, actual2, fberr2 = parse_backend(fb_text)
        if req2 != 3 or actual2 != 1 or fberr2 <= 0:
            fail("ANIO_IO_URING_DISABLE=1 did not record epoll fallback",
                 fb_text)
        check_scoreboard("native fallback run", fb_text,
                         FULL_SEEDS, FULL_SEEDS * FULL_STEPS)
        check_no_leak_line("native fallback run", fb_text)
        print(f"fallback output: requested=3 actual={actual2} "
              f"fallback_errno={fberr2}")

        print(f"interpreter/native parity ok ({red_seeds} seeds x {red_steps} steps)")
        print(f"anio parity fuzz smoke ok (interpreter + native, "
              f"full {FULL_SEEDS}x{FULL_STEPS}, backend={mode}, "
              f"epoll fallback verified)")


if __name__ == "__main__":
    main()
