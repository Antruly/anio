#!/usr/bin/env python3
"""Correctness and microbenchmark smoke test for the anio timer wheel/expiry path.

Covers one-shot/repeating timers, cancellation, large timer counts, expiry
ordering across timing-wheel levels, saturation of arbitrarily large deadlines
and interpreter/native parity.  It also runs a fixed deterministic
microbenchmark (one-shot storm, cancel storm and repeating timer storm) in
interpreter and native modes and, when the pre-wheel baseline source is
reachable in git, builds and runs the same workload against it to print
before/after numbers.  When history is unavailable (for example a shallow CI
checkout) it falls back to printing the archived benchmark baseline from
bench/results/.

All temporary files live under tempfile.TemporaryDirectory.  Timing uses
monotonic_ns with deliberately loose regression floors to tolerate shared-host
jitter.

Run from the repository root:
    python3 tests/anio_perf_timer_smoke.py
    make perf-timer-test

Environment:
    ANLANG_ROOT               AnLang tree containing build/anlangc and
                              anlang/lib (default: ~/AnLangCode or sibling)
    ANIO_TIMER_BASELINE_COMMIT  git commit with the pre-wheel src/anio.anl
                              (default: 98aa81c380fcc0e5340c439e2c7fd9fe716e9a51)
"""
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ARCHIVED_BEFORE = REPO / "bench" / "results" / "2026-12-22-zwy-unbuntu26-perf-before.json"
ARCHIVED_AFTER = REPO / "bench" / "results" / "2026-12-22-zwy-unbuntu26-perf-after.json"
BASELINE_COMMIT = "98aa81c380fcc0e5340c439e2c7fd9fe716e9a51"

CORR_ZERO_TIMERS = 96
CORR_CANCEL_TIMERS = 96

PARITY_ONE_TIMERS = 64
PARITY_CANCEL_TIMERS = 32
PARITY_REPEAT_TIMERS = 3
PARITY_REPEAT_FIRES = 2

ONE_TIMERS = 5000
CANCEL_TIMERS = 5000
REPEAT_TIMERS = 32
REPEAT_FIRES = 3
REPEAT_MS = 2

NATIVE_ONE_RATE_FLOOR = 20_000.0
NATIVE_CANCEL_RATE_FLOOR = 20_000.0
NATIVE_REPEAT_MAX_NS = 30_000_000_000


def _default_anlang_root():
    for candidate in (Path.home() / "AnLangCode", REPO.parent / "AnLangCode"):
        if (candidate / "build" / "anlangc").is_file():
            return candidate
    return Path.home() / "AnLangCode"


ANLANG_ROOT = Path(os.environ.get("ANLANG_ROOT", str(_default_anlang_root())))
ANLANG = ANLANG_ROOT / "build" / "anlangc"
STDLIB = ANLANG_ROOT / "anlang" / "lib"
ANIO = REPO / "src" / "anio.anl"


def fail(message, extra=b""):
    print(message, file=sys.stderr)
    if extra:
        if isinstance(extra, str):
            extra = extra.encode("utf-8", "replace")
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


def base_env():
    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )
    return env


def make_correctness_source(anio):
    source = f'''(anl 1
  (module anio_perf_timer_correctness)
  (import "{anio}" (only loop_new loop_free timer_start timer_stop timer_count
                          poll ready_count ready_token ready_events
                          event_timer))
  (import "std/string.anl" (only println_string))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32))

  (fn case_many_zero (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let seen (bytes.new (const u64 1024)))
    (assert_true (gt seen (const i64 0)))
    (assert_true (bytes.set_len seen (const u64 1024)))
    (let i (const u64 0))
    (let id (const i64 0))
    (let want (const i64 0))
    (while (lt i (const u64 {CORR_ZERO_TIMERS})) (do
      (set id (call timer_start loop (const u64 0) (const u64 0)))
      (set want (cast wrap i64 (add i (const u64 1))))
      (assert_eq_i64 id want)
      (set i (add i (const u64 1)))))
    (assert_eq_i64 (call timer_count loop) (const i64 {CORR_ZERO_TIMERS}))
    (let left (const u64 {CORR_ZERO_TIMERS}))
    (let tok (const u64 0))
    (let off (const u64 0))
    (while (gt left (const u64 0)) (do
      (let p (call poll loop (const i64 0)))
      (let rc (call ready_count loop))
      (assert_eq_i64 p (select (gt left (const u64 64)) (const i64 64)
                         (cast wrap i64 left)))
      (assert_eq_i64 rc p)
      (let idx (const u64 0))
      (while (lt idx (cast wrap u64 rc)) (do
        (assert_eq_u32 (call ready_events loop idx) (call event_timer))
        (set tok (call ready_token loop idx))
        (assert_true (and (gt tok (const u64 0))
                          (le tok (const u64 {CORR_ZERO_TIMERS}))))
        (set off (mul (sub tok (const u64 1)) (const u64 8)))
        (assert_eq_u64 (bytes.load_u64_le seen off (const u64 0))
                       (const u64 0))
        (assert_true (bytes.store_u64_le seen off (const u64 1)))
        (set idx (add idx (const u64 1)))))
      (set left (sub left (cast wrap u64 rc)))))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (bytes.free seen)
    (call loop_free loop)
    (return (const unit)))

  (fn case_many_cancel (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let i (const u64 0))
    (while (lt i (const u64 {CORR_CANCEL_TIMERS})) (do
      (let id (call timer_start loop (const u64 600000) (const u64 0)))
      (assert_eq_i64 id (cast wrap i64 (add i (const u64 1))))
      (set i (add i (const u64 1)))))
    (assert_eq_i64 (call timer_count loop) (const i64 {CORR_CANCEL_TIMERS}))
    (set i (const u64 0))
    (while (lt i (const u64 {CORR_CANCEL_TIMERS // 2})) (do
      (let odd (add (mul i (const u64 2)) (const u64 1)))
      (assert_true (call timer_stop loop (cast wrap i64 odd)))
      (assert_false (call timer_stop loop (cast wrap i64 odd)))
      (set i (add i (const u64 1)))))
    (assert_eq_i64 (call timer_count loop) (const i64 {CORR_CANCEL_TIMERS // 2}))
    (set i (const u64 0))
    (while (lt i (const u64 {CORR_CANCEL_TIMERS // 2})) (do
      (let even (add (mul i (const u64 2)) (const u64 2)))
      (assert_true (call timer_stop loop (cast wrap i64 even)))
      (set i (add i (const u64 1)))))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_false (call timer_stop loop (const i64 1)))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (call loop_free loop)
    (return (const unit)))

  (fn case_order_cascade (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    ; Schedule ascending deadlines; the 90 ms timer sits beyond the level-0
    ; 64-bucket span and must cascade before firing in deadline order.
    (let id5 (call timer_start loop (const u64 5) (const u64 0)))
    (let id35 (call timer_start loop (const u64 35) (const u64 0)))
    (let id90 (call timer_start loop (const u64 90) (const u64 0)))
    (assert_true (and (gt id5 (const i64 0))
                      (and (gt id35 (const i64 0)) (gt id90 (const i64 0)))))
    (let expect (bytes.new (const u64 24)))
    (assert_true (gt expect (const i64 0)))
    (assert_true (bytes.set_len expect (const u64 24)))
    (assert_true (bytes.store_u64_le expect (const u64 0) (cast wrap u64 id5)))
    (assert_true (bytes.store_u64_le expect (const u64 8) (cast wrap u64 id35)))
    (assert_true (bytes.store_u64_le expect (const u64 16) (cast wrap u64 id90)))
    (let fired (const u64 0))
    (let attempts (const u64 0))
    (let rc (const i64 0))
    (let idx (const u64 0))
    (let tok (const u64 0))
    (while (and (lt fired (const u64 3)) (lt attempts (const u64 100))) (do
      (let p (call poll loop (const i64 1000)))
      (assert_true (ge p (const i64 0)))
      (set rc (call ready_count loop))
      (set idx (const u64 0))
      (while (lt idx (cast wrap u64 rc)) (do
        (assert_eq_u32 (call ready_events loop idx) (call event_timer))
        (set tok (call ready_token loop idx))
        (assert_true (lt fired (const u64 3)))
        (assert_eq_u64 tok
          (bytes.load_u64_le expect (mul fired (const u64 8)) (const u64 0)))
        (set fired (add fired (const u64 1)))
        (set idx (add idx (const u64 1)))))
      (set attempts (add attempts (const u64 1)))))
    (assert_eq_u64 fired (const u64 3))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (bytes.free expect)
    (call loop_free loop)
    (return (const unit)))

  (fn case_deadline_order (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let ids (bytes.new (const u64 64)))
    (assert_true (gt ids (const i64 0)))
    (assert_true (bytes.set_len ids (const u64 64)))
    (let i (const u64 0))
    (let delay (const u64 3))
    (while (lt i (const u64 8)) (do
      (let id (call timer_start loop delay (const u64 0)))
      (assert_true (gt id (const i64 0)))
      (assert_true (bytes.store_u64_le ids (mul i (const u64 8))
                      (cast wrap u64 id)))
      (set delay (add delay (const u64 3)))
      (set i (add i (const u64 1)))))
    (assert_eq_i64 (call timer_count loop) (const i64 8))
    (let fired (const u64 0))
    (let attempts (const u64 0))
    (let rc (const i64 0))
    (let idx (const u64 0))
    (let tok (const u64 0))
    (let expect (const u64 0))
    (while (and (lt fired (const u64 8)) (lt attempts (const u64 100))) (do
      (let p (call poll loop (const i64 1000)))
      (assert_true (ge p (const i64 0)))
      (set rc (call ready_count loop))
      (set idx (const u64 0))
      (while (lt idx (cast wrap u64 rc)) (do
        (assert_eq_u32 (call ready_events loop idx) (call event_timer))
        (set tok (call ready_token loop idx))
        (assert_true (lt fired (const u64 8)))
        (set expect (bytes.load_u64_le ids (mul fired (const u64 8))
                       (const u64 0)))
        (assert_eq_u64 tok expect)
        (set fired (add fired (const u64 1)))
        (set idx (add idx (const u64 1)))))
      (set attempts (add attempts (const u64 1)))))
    (assert_eq_u64 fired (const u64 8))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (bytes.free ids)
    (call loop_free loop)
    (return (const unit)))

  (fn case_repeat_cancel (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let rid (call timer_start loop (const u64 3) (const u64 3)))
    (assert_true (gt rid (const i64 0)))
    (let k (const u64 0))
    (let attempts (const u64 0))
    (let p (const i64 0))
    (while (and (lt k (const u64 3)) (lt attempts (const u64 100))) (do
      (set p (call poll loop (const i64 100)))
      (if (gt p (const i64 0))
        (do
          (assert_eq_u64 (call ready_token loop (const u64 0))
                         (cast wrap u64 rid))
          (assert_eq_u32 (call ready_events loop (const u64 0))
                         (call event_timer))
          (set k (add k (const u64 1))))
        (do))
      (set attempts (add attempts (const u64 1)))))
    (assert_eq_u64 k (const u64 3))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (assert_true (call timer_stop loop rid))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_false (call timer_stop loop rid))
    (assert_eq_i64 (call poll loop (const i64 20)) (const i64 0))
    (call loop_free loop)
    (return (const unit)))

  (fn case_large_deadlines (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let a (call timer_start loop (const u64 18446744073709) (const u64 0)))
    (let b (call timer_start loop (const u64 18446744073710) (const u64 0)))
    (let c (call timer_start loop (const u64 18446744073709551615) (const u64 0)))
    (let d (call timer_start loop (const u64 4294967296) (const u64 0)))
    (let e (call timer_start loop (const u64 9223372036854775807) (const u64 0)))
    (assert_true (and (gt a (const i64 0))
                      (and (gt b (const i64 0))
                           (and (gt c (const i64 0))
                                (and (gt d (const i64 0))
                                     (gt e (const i64 0)))))))
    (assert_true (and (ne a b)
                      (and (ne b c) (and (ne c d) (ne d e)))))
    (assert_eq_i64 (call timer_count loop) (const i64 5))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (assert_eq_i64 (call poll loop (const i64 2)) (const i64 0))
    (assert_eq_i64 (call timer_count loop) (const i64 5))
    (assert_true (call timer_stop loop a))
    (assert_true (call timer_stop loop b))
    (assert_true (call timer_stop loop c))
    (assert_true (call timer_stop loop d))
    (assert_true (call timer_stop loop e))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_false (call timer_stop loop c))
    (call loop_free loop)
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (call case_many_zero)
    (call case_many_cancel)
    (call case_order_cascade)
    (call case_deadline_order)
    (call case_repeat_cancel)
    (call case_large_deadlines)
    (call println_string "PERF_TIMER_CORR fired=96 canceled=96 order=8 repeat=3 big=5")
    (call println_string "PERF_TIMER_CORRECTNESS_OK")
    (return (const u32 0))))
'''
    return source.replace("(assert_", "(call assert_")


def make_perf_source(
    anio, one_timers, cancel_timers, repeat_timers, repeat_fires, repeat_ms
):
    source = f'''(anl 1
  (module anio_perf_timer_bench)
  (import "{anio}" (only loop_new loop_free timer_start timer_stop timer_count
                          poll ready_count ready_token ready_events
                          event_timer))
  (import "std/time.anl" (only monotonic_ns))
  (import "std/string.anl" (only println_string))
  (import "std/testing.anl" (only assert_true assert_eq_i64 assert_eq_u64
                                   assert_eq_u32))

  (fn main (params) (ret u32) (effects io alloc abort)
    ; One-shot storm: schedule N zero-delay timers, drain up to 64 per poll.
    (let l1 (call loop_new))
    (assert_true (gt l1 (const i64 0)))
    (let t0 (call monotonic_ns))
    (let i (const u64 0))
    (while (lt i (const u64 {one_timers})) (do
      (let id1 (call timer_start l1 (const u64 0) (const u64 0)))
      (assert_true (gt id1 (const i64 0)))
      (set i (add i (const u64 1)))))
    (let t1 (call monotonic_ns))
    (let fired (const u64 0))
    (let guard (const u64 0))
    (while (and (lt fired (const u64 {one_timers})) (lt guard (const u64 10000))) (do
      (let p1 (call poll l1 (const i64 0)))
      (assert_true (ge p1 (const i64 0)))
      (let rc1 (call ready_count l1))
      (let idx1 (const u64 0))
      (while (lt idx1 (cast wrap u64 rc1)) (do
        (assert_eq_u32 (call ready_events l1 idx1) (call event_timer))
        (set fired (add fired (const u64 1)))
        (set idx1 (add idx1 (const u64 1)))))
      (set guard (add guard (const u64 1)))))
    (assert_eq_u64 fired (const u64 {one_timers}))
    (assert_eq_i64 (call timer_count l1) (const i64 0))
    (let t2 (call monotonic_ns))
    (call loop_free l1)

    ; Cancel storm: schedule N future timers and cancel all in creation order.
    (let l2 (call loop_new))
    (assert_true (gt l2 (const i64 0)))
    (let ids (bytes.new (const u64 {cancel_timers * 8})))
    (assert_true (gt ids (const i64 0)))
    (assert_true (bytes.set_len ids (const u64 {cancel_timers * 8})))
    (let t3 (call monotonic_ns))
    (set i (const u64 0))
    (while (lt i (const u64 {cancel_timers})) (do
      (let id2 (call timer_start l2 (const u64 3600000) (const u64 0)))
      (assert_true (gt id2 (const i64 0)))
      (assert_true (bytes.store_u64_le ids (mul i (const u64 8))
                      (cast wrap u64 id2)))
      (set i (add i (const u64 1)))))
    (let t4 (call monotonic_ns))
    (set i (const u64 0))
    (while (lt i (const u64 {cancel_timers})) (do
      (let idu (bytes.load_u64_le ids (mul i (const u64 8)) (const u64 0)))
      (assert_true (call timer_stop l2 (cast wrap i64 idu)))
      (set i (add i (const u64 1)))))
    (let t5 (call monotonic_ns))
    (assert_eq_i64 (call timer_count l2) (const i64 0))
    (assert_eq_i64 (call poll l2 (const i64 0)) (const i64 0))
    (bytes.free ids)
    (call loop_free l2)

    ; Repeating storm: N repeating timers fire K times, stop on the K-th.
    (let l3 (call loop_new))
    (assert_true (gt l3 (const i64 0)))
    (let counts (bytes.new (const u64 {repeat_timers * 8})))
    (assert_true (gt counts (const i64 0)))
    (assert_true (bytes.set_len counts (const u64 {repeat_timers * 8})))
    (set i (const u64 0))
    (while (lt i (const u64 {repeat_timers})) (do
      (assert_true (bytes.store_u64_le counts (mul i (const u64 8))
                      (const u64 0)))
      (set i (add i (const u64 1)))))
    (let t6 (call monotonic_ns))
    (set i (const u64 0))
    (while (lt i (const u64 {repeat_timers})) (do
      (let id3 (call timer_start l3 (const u64 {repeat_ms}) (const u64 {repeat_ms})))
      (assert_true (gt id3 (const i64 0)))
      (set i (add i (const u64 1)))))
    (let remaining (const u64 {repeat_timers}))
    (let total (const u64 0))
    (let attempts (const u64 0))
    (while (and (gt remaining (const u64 0)) (lt attempts (const u64 1000))) (do
      (let p3 (call poll l3 (const i64 100)))
      (assert_true (ge p3 (const i64 0)))
      (let rc3 (call ready_count l3))
      (let idx3 (const u64 0))
      (while (lt idx3 (cast wrap u64 rc3)) (do
        (assert_eq_u32 (call ready_events l3 idx3) (call event_timer))
        (let tok3 (call ready_token l3 idx3))
        (assert_true (and (gt tok3 (const u64 0))
                          (le tok3 (const u64 {repeat_timers}))))
        (let ti (sub tok3 (const u64 1)))
        (let c (bytes.load_u64_le counts (mul ti (const u64 8))
                   (const u64 0)))
        (assert_true (lt c (const u64 {repeat_fires})))
        (set c (add c (const u64 1)))
        (assert_true (bytes.store_u64_le counts (mul ti (const u64 8)) c))
        (set total (add total (const u64 1)))
        (if (eq c (const u64 {repeat_fires}))
          (do
            (assert_true (call timer_stop l3 (cast wrap i64 tok3)))
            (set remaining (sub remaining (const u64 1))))
          (do))
        (set idx3 (add idx3 (const u64 1)))))
      (set attempts (add attempts (const u64 1)))))
    (let t7 (call monotonic_ns))
    (assert_eq_u64 remaining (const u64 0))
    (assert_eq_u64 total (const u64 {repeat_timers * repeat_fires}))
    (assert_eq_i64 (call timer_count l3) (const i64 0))
    (bytes.free counts)
    (call loop_free l3)

    (let one_sched (sub t1 t0))
    (let one_total (sub t2 t0))
    (let cancel_sched (sub t4 t3))
    (let cancel_total (sub t5 t4))
    (let repeat_total (sub t7 t6))
    (let line "PERF_TIMER_ROW one_timers={one_timers}")
    (set line (str.concat line " one_sched_ns="))
    (set line (str.concat line (str.from_u64 one_sched)))
    (set line (str.concat line " one_total_ns="))
    (set line (str.concat line (str.from_u64 one_total)))
    (set line (str.concat line " cancel_timers={cancel_timers}"))
    (set line (str.concat line " cancel_sched_ns="))
    (set line (str.concat line (str.from_u64 cancel_sched)))
    (set line (str.concat line " cancel_ns="))
    (set line (str.concat line (str.from_u64 cancel_total)))
    (set line (str.concat line " repeat_timers={repeat_timers}"))
    (set line (str.concat line " repeat_fires={repeat_fires}"))
    (set line (str.concat line " repeat_fired="))
    (set line (str.concat line (str.from_u64 total)))
    (set line (str.concat line " repeat_total_ns="))
    (set line (str.concat line (str.from_u64 repeat_total)))
    (set line (str.concat line " check=1"))
    (call println_string line)
    (return (const u32 0))))
'''
    return source.replace("(assert_", "(call assert_")


def parse_row(stdout, prefix="PERF_TIMER_ROW "):
    for line in reversed(stdout.splitlines()):
        if not line.startswith(prefix):
            continue
        row = {}
        for token in line[len(prefix):].strip().split():
            if "=" not in token:
                continue
            key, value = token.split("=", 1)
            try:
                row[key] = int(value)
            except ValueError:
                row[key] = value
        return row
    return None


def run_proc(argv, env, timeout, stage):
    proc = subprocess.run(
        argv,
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    check_clean(stage, proc)
    return proc.stdout.decode("utf-8", "replace")


def build_native(src, exe, env, stage):
    build = subprocess.run(
        [str(ANLANG), "build", str(src), "-O2", "-o", str(exe)],
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    check_clean(f"{stage} native build", build)
    if not exe.exists():
        fail(f"{stage} native build did not produce executable")


def expected_row(one_timers, cancel_timers, repeat_timers, repeat_fires):
    return {
        "one_timers": one_timers,
        "cancel_timers": cancel_timers,
        "repeat_timers": repeat_timers,
        "repeat_fires": repeat_fires,
        "repeat_fired": repeat_timers * repeat_fires,
        "check": 1,
    }


def deterministic_row(row):
    return {
        key: row.get(key)
        for key in (
            "one_timers",
            "cancel_timers",
            "repeat_timers",
            "repeat_fires",
            "repeat_fired",
            "check",
        )
    }


def print_baseline(env, td, current_exe):
    commit = os.environ.get("ANIO_TIMER_BASELINE_COMMIT", BASELINE_COMMIT)
    proc = subprocess.run(
        ["git", "-C", str(REPO), "cat-file", "-e", f"{commit}^{{commit}}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        print(
            f"PERF_TIMER_BEFORE unavailable: baseline commit {commit} not in "
            "git history; skipping A/B source build"
        )
        for label, path in (("before", ARCHIVED_BEFORE), ("after", ARCHIVED_AFTER)):
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for result in data.get("results", []):
                if result.get("workload") == "timer" and result.get("impl") == "anio":
                    metrics = result.get("metrics", {})
                    print(
                        f"PERF_TIMER_ARCHIVED_{label.upper()} source={path.name} "
                        f"throughput_per_s={metrics.get('throughput_per_s')} "
                        f"p50_ns={metrics.get('p50_ns')} p99_ns={metrics.get('p99_ns')}"
                    )
        return None

    show = subprocess.run(
        ["git", "-C", str(REPO), "show", f"{commit}:src/anio.anl"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if show.returncode != 0:
        print(f"PERF_TIMER_BEFORE unavailable: cannot read {commit}:src/anio.anl")
        return None

    old_dir = Path(td) / "baseline_src"
    old_dir.mkdir(parents=True, exist_ok=True)
    old_anio = old_dir / "anio.anl"
    old_anio.write_bytes(show.stdout)
    shutil.copy2(REPO / "src" / "anio_uring_core.anl", old_dir / "anio_uring_core.anl")

    old_src = Path(td) / "perf_old.anl"
    old_src.write_text(
        make_perf_source(
            old_anio,
            ONE_TIMERS,
            CANCEL_TIMERS,
            REPEAT_TIMERS,
            REPEAT_FIRES,
            REPEAT_MS,
        ),
        encoding="utf-8",
    )
    old_exe = Path(td) / "perf_old"
    build_native(old_src, old_exe, env, "baseline timer bench")

    expected = expected_row(
        ONE_TIMERS, CANCEL_TIMERS, REPEAT_TIMERS, REPEAT_FIRES
    )
    before_rows = []
    after_rows = []
    for rep in range(3):
        order = (
            [(str(current_exe), "current", after_rows),
             (str(old_exe), "baseline", before_rows)]
            if rep % 2 == 0
            else [(str(old_exe), "baseline", before_rows),
                  (str(current_exe), "current", after_rows)]
        )
        for exe, label, rows in order:
            out = run_proc([exe], env, 300, f"{label} timer bench run")
            row = parse_row(out)
            if row is None:
                fail(f"{label} timer bench missing PERF_TIMER_ROW", out)
            if deterministic_row(row) != expected:
                fail(f"{label} timer bench unexpected result: {row}")
            rows.append(row)
    return commit, before_rows, after_rows


def median_row(rows):
    keys = (
        "one_sched_ns",
        "one_total_ns",
        "cancel_sched_ns",
        "cancel_ns",
        "repeat_total_ns",
    )
    return {key: int(statistics.median(row[key] for row in rows)) for key in keys}


def print_ab(commit, before_rows, after_rows):
    before = median_row(before_rows)
    after = median_row(after_rows)
    print(
        f"PERF_TIMER_BEFORE commit={commit} "
        f"one_total_ns={before['one_total_ns']} "
        f"cancel_ns={before['cancel_ns']} "
        f"repeat_total_ns={before['repeat_total_ns']}"
    )
    print(
        f"PERF_TIMER_AFTER  baseline={commit} head=HEAD "
        f"one_total_ns={after['one_total_ns']} "
        f"cancel_ns={after['cancel_ns']} "
        f"repeat_total_ns={after['repeat_total_ns']}"
    )

    def ratio(old, new):
        return f"{old / new:.3f}x" if new > 0 else "n/a"

    print(
        "PERF_TIMER_DELTA "
        f"one_total_speedup={ratio(before['one_total_ns'], after['one_total_ns'])} "
        f"cancel_speedup={ratio(before['cancel_ns'], after['cancel_ns'])} "
        f"repeat_total_speedup={ratio(before['repeat_total_ns'], after['repeat_total_ns'])}"
    )


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    if not ANIO.exists():
        fail(f"anio module missing at {ANIO}")

    env = base_env()
    with tempfile.TemporaryDirectory(prefix="anio-perf-timer-") as td:
        td = Path(td)

        corr_src = td / "perf_timer_corr.anl"
        corr_src.write_text(make_correctness_source(ANIO), encoding="utf-8")
        corr_interp = run_proc(
            [str(ANLANG), "run", str(corr_src)], env, 300, "interpreter correctness"
        )
        if "PERF_TIMER_CORRECTNESS_OK" not in corr_interp:
            fail("interpreter correctness missing marker", corr_interp)
        corr_exe = td / "perf_timer_corr"
        build_native(corr_src, corr_exe, env, "correctness")
        corr_native = run_proc([str(corr_exe)], env, 120, "native correctness")
        if "PERF_TIMER_CORRECTNESS_OK" not in corr_native:
            fail("native correctness missing marker", corr_native)

        interp_lines = [
            line for line in corr_interp.splitlines() if line.startswith("PERF_TIMER_")
        ]
        native_lines = [
            line for line in corr_native.splitlines() if line.startswith("PERF_TIMER_")
        ]
        if interp_lines != native_lines:
            fail(
                "correctness interpreter/native mismatch",
                f"interp={interp_lines}\nnative={native_lines}",
            )

        parity_src = td / "perf_timer_parity.anl"
        parity_src.write_text(
            make_perf_source(
                ANIO,
                PARITY_ONE_TIMERS,
                PARITY_CANCEL_TIMERS,
                PARITY_REPEAT_TIMERS,
                PARITY_REPEAT_FIRES,
                REPEAT_MS,
            ),
            encoding="utf-8",
        )
        parity_interp = run_proc(
            [str(ANLANG), "run", str(parity_src)],
            env,
            300,
            "interpreter timer bench",
        )
        interp_row = parse_row(parity_interp)
        if interp_row is None:
            fail("interpreter timer bench missing PERF_TIMER_ROW", parity_interp)
        if deterministic_row(interp_row) != expected_row(
            PARITY_ONE_TIMERS,
            PARITY_CANCEL_TIMERS,
            PARITY_REPEAT_TIMERS,
            PARITY_REPEAT_FIRES,
        ):
            fail(f"parity timer bench unexpected counts: {interp_row}")
        if interp_row["one_total_ns"] <= 0 or interp_row["cancel_ns"] <= 0:
            fail(f"interpreter timer bench invalid timings: {interp_row}")

        perf_src = td / "perf_timer_bench.anl"
        perf_src.write_text(
            make_perf_source(
                ANIO,
                ONE_TIMERS,
                CANCEL_TIMERS,
                REPEAT_TIMERS,
                REPEAT_FIRES,
                REPEAT_MS,
            ),
            encoding="utf-8",
        )
        perf_exe = td / "perf_timer_bench"
        build_native(perf_src, perf_exe, env, "timer bench")
        native_rows = []
        for _ in range(3):
            out = run_proc([str(perf_exe)], env, 120, "native timer bench")
            row = parse_row(out)
            if row is None:
                fail("native timer bench missing PERF_TIMER_ROW", out)
            native_rows.append(row)

        expected = expected_row(
            ONE_TIMERS, CANCEL_TIMERS, REPEAT_TIMERS, REPEAT_FIRES
        )
        if deterministic_row(native_rows[0]) != expected:
            fail(f"timer bench unexpected counts: {native_rows[0]}")
        for row in native_rows:
            if deterministic_row(row) != expected:
                fail(f"native timer bench inconsistent run: {row}")

        native = median_row(native_rows)
        if native["one_total_ns"] <= 0 or native["cancel_ns"] <= 0:
            fail(f"timer bench invalid timings: {native}")
        if native["one_sched_ns"] > native["one_total_ns"]:
            fail(f"timer bench schedule exceeds total: {native}")
        one_rate = ONE_TIMERS * 1_000_000_000.0 / native["one_total_ns"]
        cancel_rate = CANCEL_TIMERS * 1_000_000_000.0 / native["cancel_ns"]
        if one_rate < NATIVE_ONE_RATE_FLOOR:
            fail(
                f"one-shot timer rate below loose floor: {one_rate:.0f}/s "
                f"< {NATIVE_ONE_RATE_FLOOR:.0f}/s"
            )
        if cancel_rate < NATIVE_CANCEL_RATE_FLOOR:
            fail(
                f"timer cancel rate below loose floor: {cancel_rate:.0f}/s "
                f"< {NATIVE_CANCEL_RATE_FLOOR:.0f}/s"
            )
        if native["repeat_total_ns"] > NATIVE_REPEAT_MAX_NS:
            fail(f"repeating timer storm exceeded loose ceiling: {native}")

        print(
            "PERF_TIMER_CURRENT "
            f"interp_one_timers={PARITY_ONE_TIMERS} "
            f"interp_one_total_ns={interp_row['one_total_ns']} "
            f"interp_cancel_timers={PARITY_CANCEL_TIMERS} "
            f"interp_cancel_ns={interp_row['cancel_ns']} "
            f"interp_repeat_total_ns={interp_row['repeat_total_ns']}"
        )
        print(
            "PERF_TIMER_CURRENT "
            f"native_one_total_ns={native['one_total_ns']} "
            f"native_one_rate_per_s={one_rate:.1f} "
            f"native_cancel_ns={native['cancel_ns']} "
            f"native_cancel_rate_per_s={cancel_rate:.1f} "
            f"native_repeat_total_ns={native['repeat_total_ns']}"
        )

        baseline = print_baseline(env, td, perf_exe)
        if baseline is not None:
            commit, before_rows, after_rows = baseline
            print_ab(commit, before_rows, after_rows)

        print(
            "PERF_TIMER_OK correctness=interpreter+native "
            f"one_timers={ONE_TIMERS} cancel_timers={CANCEL_TIMERS} "
            f"repeat_timers={REPEAT_TIMERS} repeat_fires={REPEAT_FIRES} "
            f"gate=PASS (loose floors {NATIVE_ONE_RATE_FLOOR:.0f}/s "
            f"one-shot, {NATIVE_CANCEL_RATE_FLOOR:.0f}/s cancel)"
        )


if __name__ == "__main__":
    main()
