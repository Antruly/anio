#!/usr/bin/env python3
"""Smoke-test the AnLang anio epoll loop and timer heap.

Builds and runs tests/../src/anio.anl through a generated AnLang program in
both the interpreter (`anlangc run`) and native (`anlangc build`) modes.

Run from the repository root:
    python3 tests/anio_timer_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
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


def make_source():
    anio = str(ANIO)
    source = f'''(anl 1
  (module anio_timer_smoke)
  (import "{anio}" (only loop_new loop_free loop_stop loop_stopped
                          timer_start timer_stop timer_count poll
                          ready_count ready_token ready_events
                          event_read event_write event_error event_timer))
  (import "std/time.anl" (only monotonic_ns))
  (import "std/io.anl" (only println_bool println_i64 println_u64 println_u32))
  (import "std/string.anl" (only println_string))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32))

  (fn case_one_shot (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let id (call timer_start loop (const u64 60) (const u64 0)))
    (assert_true (gt id (const i64 0)))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (let t0 (call monotonic_ns))
    (let n (call poll loop (const i64 1000)))
    (let t1 (call monotonic_ns))
    (assert_eq_i64 n (const i64 1))
    (let el (sub t1 t0))
    (assert_true (ge el (const u64 45000000)))
    (assert_true (lt el (const u64 2000000000)))
    (assert_eq_i64 (call ready_count loop) (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 id))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (call event_timer))
    (assert_eq_u32 (call event_read) (const u32 1))
    (assert_eq_u32 (call event_write) (const u32 2))
    (assert_eq_u32 (call event_error) (const u32 4))
    (assert_eq_u32 (call event_timer) (const u32 8))
    (assert_eq_i64 (call ready_count loop) (const i64 1))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (const u64 0))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (const u32 0))
    (call loop_free loop)
    (return (const unit)))

  (fn case_repeat (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let id (call timer_start loop (const u64 15) (const u64 15)))
    (assert_true (gt id (const i64 0)))
    (let k (const u64 0))
    (let attempts (const u64 0))
    (let p (const i64 0))
    (while (and (lt k (const u64 3)) (lt attempts (const u64 30))) (do
      (set p (call poll loop (const i64 100)))
      (if (gt p (const i64 0))
        (do
          (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 id))
          (assert_eq_u32 (call ready_events loop (const u64 0)) (call event_timer))
          (set k (add k (const u64 1))))
        (do))
      (set attempts (add attempts (const u64 1)))))
    (assert_eq_u64 k (const u64 3))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (assert_true (call timer_stop loop id))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_i64 (call poll loop (const i64 80)) (const i64 0))
    (assert_false (call timer_stop loop id))
    (call loop_free loop)
    (return (const unit)))

  (fn case_cancel (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let id (call timer_start loop (const u64 5000) (const u64 0)))
    (assert_true (gt id (const i64 0)))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (assert_true (call timer_stop loop id))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_i64 (call poll loop (const i64 40)) (const i64 0))
    (assert_false (call timer_stop loop id))
    (call loop_free loop)
    (return (const unit)))

  (fn case_timeout (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let t0 (call monotonic_ns))
    (let r (call poll loop (const i64 40)))
    (let t1 (call monotonic_ns))
    (assert_eq_i64 r (const i64 0))
    (let el (sub t1 t0))
    (assert_true (ge el (const u64 25000000)))
    (call loop_free loop)
    (return (const unit)))

  (fn case_order (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    ; Keep a wide gap (480 ms) so host preemption between timer_start calls
    ; cannot swap the relative deadlines of the reverse-scheduled timers.
    (let id_slow (call timer_start loop (const u64 500) (const u64 0)))
    (let id_fast (call timer_start loop (const u64 20) (const u64 0)))
    (assert_true (gt id_slow (const i64 0)))
    (assert_true (gt id_fast (const i64 0)))
    (assert_true (ne id_slow id_fast))
    (assert_eq_i64 (call timer_count loop) (const i64 2))
    (let p1 (call poll loop (const i64 1000)))
    (assert_eq_i64 p1 (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 id_fast))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (call event_timer))
    (let p2 (call poll loop (const i64 1000)))
    (assert_eq_i64 p2 (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 id_slow))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (call event_timer))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (call loop_free loop)
    (return (const unit)))

  (fn case_stop (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let id (call timer_start loop (const u64 1000) (const u64 0)))
    (assert_true (gt id (const i64 0)))
    (call loop_stop loop)
    (assert_true (call loop_stopped loop))
    (let t0 (call monotonic_ns))
    (let r (call poll loop (const i64 100)))
    (let t1 (call monotonic_ns))
    (assert_eq_i64 r (const i64 0))
    (let el (sub t1 t0))
    (assert_true (lt el (const u64 100000000)))
    (call loop_free loop)
    (assert_false (call timer_stop loop id))
    (assert_eq_i64 (call poll (const i64 0) (const i64 0)) (const i64 0))
    (assert_false (call timer_stop (const i64 0) (const i64 1)))
    (assert_false (call timer_stop (const i64 -5) (const i64 1)))
    (call loop_free (const i64 0))
    (return (const unit)))

  (fn case_header_layout (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let id (call timer_start loop (const u64 20) (const u64 0)))
    (assert_true (gt id (const i64 0)))
    (let arena (band loop (const i64 281474976710640)))
    (let table (cast wrap i64 (bytes.load_u64_le_unchecked arena (const u64 48))))
    (assert_true (gt table (const i64 0)))
    ; wheel_count@120, bucket0 head@128, meta_dirty@3200 and record0@3208
    ; are separate 8-byte words; a store to one must not clobber the others.
    (let wc0 (bytes.load_u64_le_unchecked table (const u64 120)))
    (assert_eq_u64 wc0 (const u64 1))
    (let b0 (bytes.load_u64_le_unchecked table (const u64 128)))
    (let meta0 (bytes.load_u64_le_unchecked table (const u64 3200)))
    (assert_eq_u64 meta0 (const u64 0))
    (assert_eq_u64 (bytes.load_u64_le_unchecked table (const u64 3208))
                   (cast wrap u64 id))
    (let sentinel (const u64 4242424242424242424))
    (let wm (bytes.store_u64_le_unchecked table (const u64 3200) sentinel))
    (assert_eq_u64 (bytes.load_u64_le_unchecked table (const u64 120)) wc0)
    (assert_eq_u64 (bytes.load_u64_le_unchecked table (const u64 128)) b0)
    (let ww (bytes.store_u64_le_unchecked table (const u64 120) wc0))
    (assert_eq_u64 (bytes.load_u64_le_unchecked table (const u64 3200)) sentinel)
    (assert_eq_u64 (bytes.load_u64_le_unchecked table (const u64 128)) b0)
    (let wm0 (bytes.store_u64_le_unchecked table (const u64 3200) meta0))
    (let p (call poll loop (const i64 1000)))
    (assert_eq_i64 p (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 id))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (call loop_free loop)
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (call case_one_shot)
    (call case_repeat)
    (call case_cancel)
    (call case_timeout)
    (call case_order)
    (call case_stop)
    (call case_header_layout)
    (call println_string "anio timer smoke ok")
    (return (const u32 0))))
'''
    return source.replace('(assert_', '(call assert_')


def check_timer_header_layout():
    src = ANIO.read_text(encoding="utf-8")
    # Regression guard for the timer table header: meta_dirty used to share
    # offset 124 with wheel_count/bucket0 and record slots started at 3200.
    for stale in ("(const u64 124)", "(const u64 5248)",
                  "(add (const u64 3200) (shl"):
        if stale in src:
            fail(f"anio.anl still contains stale timer layout offset: {stale}")
    expected = (
        ("header [0..3208):", "timer header size 3208"),
        ("3200 meta_dirty", "meta_dirty at 3200"),
        ("records start at 3208", "records start at 3208"),
    )
    for needle, label in expected:
        if needle not in src:
            fail(f"anio.anl timer layout missing {label}")
    if src.count("(const u64 5256)") != 3:
        fail("anio.anl timer table initial size must be 5256 in all backends")
    if src.count("(const u64 3208)") < 15:
        fail("anio.anl timer record base must use 3208")


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    if not ANIO.exists():
        fail(f"anio module missing at {ANIO}")
    check_timer_header_layout()

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )

    with tempfile.TemporaryDirectory(prefix="anio-timer-") as td:
        src = Path(td) / "anio_timer_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("interpreter", interp)
        if b"anio timer smoke ok" not in interp.stdout:
            fail("interpreter output missing marker", interp.stdout + interp.stderr)

        exe = Path(td) / "anio_timer_smoke"
        build = subprocess.run(
            [str(ANLANG), "build", str(src), "-o", str(exe)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("native build", build)
        if not exe.exists():
            fail("native build did not produce executable")

        native = subprocess.run(
            [str(exe)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("native run", native)
        if b"anio timer smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)

    print("anio timer smoke ok (interpreter + native)")


if __name__ == "__main__":
    main()
