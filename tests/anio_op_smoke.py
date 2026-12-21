#!/usr/bin/env python3
"""Smoke-test the AnLang anio operation-id / completion / deadline model.

Builds and runs a generated AnLang program through the interpreter
(`anlangc run`) and native (`anlangc build`) modes.

Run from the repository root:
    python3 tests/anio_op_smoke.py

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


def check_no_sanitizer(stage, proc):
    text = proc.stderr.decode("utf-8", "replace")
    for needle in ("AddressSanitizer", "runtime error:", "SUMMARY: AddressSanitizer"):
        if needle in text:
            fail(f"{stage}: sanitizer report: {needle}", proc.stderr)


def make_source():
    anio = str(ANIO)
    source = f'''(anl 1
  (module anio_op_smoke)
  (import "{anio}" (only loop_new loop_free loop_stop timer_start timer_stop
                          timer_count poll ready_count ready_token ready_events
                          add_fd remove_fd event_read event_write event_error
                          event_timer
                          op_begin op_finish op_cancel op_state op_token op_kind
                          op_result op_error completion_count completion_op
                          completion_token completion_kind completion_result
                          completion_error clear_completions op_pending_count
                          err_timeout))
  (import "std/os.anl" (only pipe pipe_write write fd_close))
  (import "std/time.anl" (only monotonic_ns))
  (import "std/io.anl" (only println_bool println_i64 println_u64 println_u32))
  (import "std/string.anl" (only println_string))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32))

  (fn case_basic (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (assert_eq_i64 (call err_timeout) (const i64 110))
    (let tok (const u64 12345678901234567890))
    (let id (call op_begin loop (const u32 7) tok (const i64 0)))
    (assert_true (gt id (const i64 0)))
    (assert_eq_u32 (call op_state loop id) (const u32 1))
    (assert_eq_u64 (call op_token loop id) tok)
    (assert_eq_u32 (call op_kind loop id) (const u32 7))
    (assert_eq_i64 (call op_result loop id) (const i64 0))
    (assert_eq_i64 (call op_error loop id) (const i64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_true (call op_finish loop id (const i64 42) (const i64 3)))
    (assert_eq_u32 (call op_state loop id) (const u32 2))
    (assert_eq_i64 (call op_result loop id) (const i64 42))
    (assert_eq_i64 (call op_error loop id) (const i64 3))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_i64 (call completion_op loop (const u64 0)) id)
    (assert_eq_u64 (call completion_token loop (const u64 0)) tok)
    (assert_eq_u32 (call completion_kind loop (const u64 0)) (const u32 7))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 42))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 3))
    ; duplicate finish and cancel-after-complete are rejected deterministically
    (assert_false (call op_finish loop id (const i64 1) (const i64 0)))
    (assert_false (call op_cancel loop id))
    (assert_eq_u32 (call op_state loop id) (const u32 2))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    ; token 0 is allowed at the op layer; negative result round-trips
    (let id0 (call op_begin loop (const u32 1) (const u64 0) (const i64 0)))
    (assert_true (gt id0 (const i64 0)))
    (assert_eq_u64 (call op_token loop id0) (const u64 0))
    (assert_true (call op_finish loop id0 (const i64 -9) (const i64 0)))
    (assert_eq_u64 (call completion_count loop) (const u64 2))
    (assert_eq_i64 (call completion_op loop (const u64 1)) id0)
    (assert_eq_u64 (call completion_token loop (const u64 1)) (const u64 0))
    (assert_eq_i64 (call completion_result loop (const u64 1)) (const i64 -9))
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u64 (call clear_completions loop) (const u64 0))
    ; invalid completion indexes return 0 without touching memory
    (assert_eq_i64 (call completion_op loop (const u64 0)) (const i64 0))
    (assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 0))
    (assert_eq_u32 (call completion_kind loop (const u64 0)) (const u32 0))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_op loop (const u64 18446744073709551615)) (const i64 0))
    (call loop_free loop)
    (return (const unit)))

  (fn case_cancel (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let id (call op_begin loop (const u32 3) (const u64 55) (const i64 0)))
    (assert_true (gt id (const i64 0)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (assert_true (call op_cancel loop id))
    (assert_eq_u32 (call op_state loop id) (const u32 3))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_false (call op_cancel loop id))
    (assert_false (call op_finish loop id (const i64 1) (const i64 0)))
    (assert_eq_u32 (call op_state loop id) (const u32 3))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u64 (call clear_completions loop) (const u64 0))
    (call loop_free loop)
    (return (const unit)))

  (fn case_reject (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (let loop2 (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (assert_true (gt loop2 (const i64 0)))
    ; unknown and forged ids
    (assert_eq_u32 (call op_state loop (const i64 999999)) (const u32 0))
    (assert_eq_u64 (call op_token loop (const i64 999999)) (const u64 0))
    (assert_eq_u32 (call op_kind loop (const i64 999999)) (const u32 0))
    (assert_eq_i64 (call op_result loop (const i64 999999)) (const i64 0))
    (assert_eq_i64 (call op_error loop (const i64 999999)) (const i64 0))
    (assert_false (call op_finish loop (const i64 999999) (const i64 0) (const i64 0)))
    (assert_false (call op_cancel loop (const i64 999999)))
    (assert_eq_u32 (call op_state loop (const i64 -7)) (const u32 0))
    (assert_false (call op_finish loop (const i64 -7) (const i64 0) (const i64 0)))
    (assert_false (call op_cancel loop (const i64 0)))
    (assert_eq_u32 (call op_state loop (const i64 9223372036854775807)) (const u32 0))
    (assert_false (call op_finish loop (const i64 9223372036854775807) (const i64 0) (const i64 0)))
    ; pending cross-loop ids are rejected
    (let ida (call op_begin loop (const u32 1) (const u64 11) (const i64 0)))
    (let idb (call op_begin loop2 (const u32 1) (const u64 22) (const i64 0)))
    (assert_true (gt ida (const i64 0)))
    (assert_true (gt idb (const i64 0)))
    (assert_true (ne ida idb))
    (assert_false (call op_finish loop2 ida (const i64 1) (const i64 0)))
    (assert_false (call op_cancel loop2 ida))
    (assert_eq_u32 (call op_state loop2 ida) (const u32 0))
    (assert_eq_u64 (call op_pending_count loop2) (const u64 1))
    (assert_false (call op_finish loop idb (const i64 1) (const i64 0)))
    (assert_false (call op_cancel loop idb))
    (assert_eq_u32 (call op_state loop idb) (const u32 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (assert_true (call op_cancel loop ida))
    (assert_true (call op_cancel loop2 idb))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call op_pending_count loop2) (const u64 0))
    (assert_eq_u64 (call completion_count loop2) (const u64 0))
    ; freed loop and its pending ops are rejected
    (let loop3 (call loop_new))
    (assert_true (gt loop3 (const i64 0)))
    (let idf (call op_begin loop3 (const u32 2) (const u64 33) (const i64 0)))
    (assert_true (gt idf (const i64 0)))
    (call loop_free loop3)
    (assert_false (call op_finish loop3 idf (const i64 1) (const i64 0)))
    (assert_false (call op_cancel loop3 idf))
    (assert_eq_u32 (call op_state loop3 idf) (const u32 0))
    (assert_eq_u64 (call op_token loop3 idf) (const u64 0))
    (assert_eq_u32 (call op_kind loop3 idf) (const u32 0))
    (assert_eq_i64 (call op_result loop3 idf) (const i64 0))
    (assert_eq_i64 (call op_error loop3 idf) (const i64 0))
    (assert_eq_u64 (call op_pending_count loop3) (const u64 0))
    (assert_eq_u64 (call completion_count loop3) (const u64 0))
    (assert_eq_u64 (call clear_completions loop3) (const u64 0))
    (assert_eq_i64 (call op_begin loop3 (const u32 1) (const u64 1) (const i64 0)) (const i64 -1))
    ; an id from a freed loop cannot complete on a live loop
    (assert_false (call op_finish loop idf (const i64 1) (const i64 0)))
    (assert_false (call op_cancel loop idf))
    ; invalid loop handles
    (assert_eq_i64 (call op_begin (const i64 0) (const u32 1) (const u64 1) (const i64 0)) (const i64 -1))
    (assert_eq_i64 (call op_begin (const i64 -5) (const u32 1) (const u64 1) (const i64 0)) (const i64 -1))
    (assert_false (call op_finish (const i64 0) (const i64 1) (const i64 0) (const i64 0)))
    (assert_false (call op_cancel (const i64 0) (const i64 1)))
    (assert_eq_u32 (call op_state (const i64 0) (const i64 1)) (const u32 0))
    (assert_eq_u64 (call op_pending_count (const i64 0)) (const u64 0))
    (assert_eq_u64 (call completion_count (const i64 0)) (const u64 0))
    (assert_eq_u64 (call clear_completions (const i64 0)) (const u64 0))
    (assert_eq_i64 (call completion_op (const i64 0) (const u64 0)) (const i64 0))
    ; invalid and overflowing deadlines
    (assert_eq_i64 (call op_begin loop (const u32 1) (const u64 1) (const i64 -1)) (const i64 -1))
    (assert_eq_i64 (call op_begin loop (const u32 1) (const u64 1) (const i64 9223372036854775807)) (const i64 -1))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call loop_free loop2)
    (call loop_free loop)
    (return (const unit)))

  (fn case_deadline (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let id (call op_begin loop (const u32 9) (const u64 888) (const i64 30)))
    (assert_true (gt id (const i64 0)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    ; non-blocking poll before the deadline does not expire the operation
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u32 (call op_state loop id) (const u32 1))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (let t0 (call monotonic_ns))
    (let tries (const u64 0))
    (let seen (const u64 0))
    (while (and (eq seen (const u64 0)) (lt tries (const u64 200))) (do
      (let p (call poll loop (const i64 10)))
      (set seen (call completion_count loop))
      (set tries (add tries (const u64 1)))))
    (let t1 (call monotonic_ns))
    (assert_eq_u64 seen (const u64 1))
    (assert_true (lt (sub t1 t0) (const u64 2000000000)))
    (assert_eq_i64 (call completion_op loop (const u64 0)) id)
    (assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 888))
    (assert_eq_u32 (call completion_kind loop (const u64 0)) (const u32 9))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (assert_eq_u32 (call op_state loop id) (const u32 2))
    (assert_eq_i64 (call op_result loop id) (const i64 0))
    (assert_eq_i64 (call op_error loop id) (call err_timeout))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call clear_completions loop) (const u64 1))
    ; repeated non-blocking poll with no deadline op stays fast and empty
    (let id2 (call op_begin loop (const u32 2) (const u64 5) (const i64 0)))
    (assert_true (gt id2 (const i64 0)))
    (let u0 (call monotonic_ns))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (let u1 (call monotonic_ns))
    (assert_true (lt (sub u1 u0) (const u64 100000000)))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u32 (call op_state loop id2) (const u32 1))
    (assert_true (call op_cancel loop id2))
    (call loop_free loop)
    (return (const unit)))

  (fn case_two_deadlines (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let ida (call op_begin loop (const u32 1) (const u64 101) (const i64 70)))
    (let idb (call op_begin loop (const u32 2) (const u64 202) (const i64 15)))
    (assert_true (gt ida (const i64 0)))
    (assert_true (gt idb ida))
    (let seen (const u64 0))
    (let tries (const u64 0))
    (while (and (lt seen (const u64 2)) (lt tries (const u64 200))) (do
      (let p (call poll loop (const i64 10)))
      (set seen (call completion_count loop))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 seen (const u64 2))
    (assert_eq_i64 (call completion_op loop (const u64 0)) idb)
    (assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 202))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (assert_eq_i64 (call completion_op loop (const u64 1)) ida)
    (assert_eq_u64 (call completion_token loop (const u64 1)) (const u64 101))
    (assert_eq_i64 (call completion_error loop (const u64 1)) (call err_timeout))
    (assert_eq_u32 (call op_state loop ida) (const u32 2))
    (assert_eq_u32 (call op_state loop idb) (const u32 2))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    ; equal deadlines expire in op-id order
    (let idc (call op_begin loop (const u32 3) (const u64 303) (const i64 20)))
    (let idd (call op_begin loop (const u32 4) (const u64 404) (const i64 20)))
    (assert_true (gt idd idc))
    (let seen2 (const u64 0))
    (let tries2 (const u64 0))
    (while (and (lt seen2 (const u64 2)) (lt tries2 (const u64 200))) (do
      (let p2 (call poll loop (const i64 10)))
      (set seen2 (call completion_count loop))
      (set tries2 (add tries2 (const u64 1)))))
    (assert_eq_u64 seen2 (const u64 2))
    (assert_eq_i64 (call completion_op loop (const u64 0)) idc)
    (assert_eq_i64 (call completion_op loop (const u64 1)) idd)
    (assert_eq_u64 (call clear_completions loop) (const u64 2))
    (call loop_free loop)
    (return (const unit)))

  (fn case_monotonic (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let prev (const i64 0))
    (let first (const i64 0))
    (let k (const u64 0))
    (while (lt k (const u64 5)) (do
      (let id (call op_begin loop (const u32 5) k (const i64 0)))
      (assert_true (gt id prev))
      (if (eq k (const u64 0))
        (do (set first id))
        (do))
      (set prev id)
      (if (eq (band k (const u64 1)) (const u64 0))
        (do (assert_true (call op_finish loop id (const i64 7) (const i64 0))))
        (do (assert_true (call op_cancel loop id))))
      (set k (add k (const u64 1)))))
    ; a new id after finish/cancel is still strictly greater and never reused
    (let newid (call op_begin loop (const u32 5) (const u64 99) (const i64 0)))
    (assert_true (gt newid prev))
    (assert_true (ne newid first))
    (assert_true (call op_cancel loop newid))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 3))
    (assert_eq_u64 (call clear_completions loop) (const u64 3))
    (call loop_free loop)
    (return (const unit)))

  (fn case_integration (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let id (call op_begin loop (const u32 5) (const u64 77) (const i64 0)))
    (assert_true (gt id (const i64 0)))
    (let tid (call timer_start loop (const u64 15) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (let seen (const i64 0))
    (let tries (const u64 0))
    (while (and (le seen (const i64 0)) (lt tries (const u64 100))) (do
      (set seen (call poll loop (const i64 50)))
      (set tries (add tries (const u64 1)))))
    (assert_true (gt seen (const i64 0)))
    (assert_eq_i64 (call ready_count loop) (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 tid))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (call event_timer))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (assert_eq_u32 (call op_state loop id) (const u32 1))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    ; fd registration and readiness still work with the op table active
    (let rfd (call pipe))
    (let wfd (call pipe_write))
    (assert_true (gt rfd (const i64 0)))
    (assert_true (gt wfd (const i64 0)))
    (assert_true (call add_fd loop rfd (call event_read) (const u64 77)))
    (assert_false (call add_fd loop rfd (call event_read) (const u64 0)))
    (assert_eq_i64 (call write wfd "x") (const i64 1))
    (let rseen (const i64 0))
    (let rtries (const u64 0))
    (while (and (le rseen (const i64 0)) (lt rtries (const u64 100))) (do
      (set rseen (call poll loop (const i64 50)))
      (set rtries (add rtries (const u64 1)))))
    (assert_true (gt rseen (const i64 0)))
    (assert_eq_i64 (call ready_count loop) (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (const u64 77))
    (let ev (cast wrap u64 (call ready_events loop (const u64 0))))
    (assert_true (ne (band ev (cast wrap u64 (call event_read))) (const u64 0)))
    (assert_true (call remove_fd loop rfd))
    (let c1 (call fd_close rfd))
    (let c2 (call fd_close wfd))
    (assert_true (call op_cancel loop id))
    (call loop_free loop)
    (return (const unit)))

  (fn case_memory_bound (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let i (const u64 0))
    (while (lt i (const u64 1000)) (do
      (let id (call op_begin loop (const u32 1) i (const i64 0)))
      (assert_true (gt id (const i64 0)))
      (if (eq (band i (const u64 1)) (const u64 0))
        (do (assert_true (call op_finish loop id (const i64 7) (const i64 0))))
        (do (assert_true (call op_cancel loop id))))
      (set i (add i (const u64 1)))))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 500))
    (assert_eq_u64 (call clear_completions loop) (const u64 500))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call clear_completions loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (call loop_free loop)
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (call case_basic)
    (call case_cancel)
    (call case_reject)
    (call case_deadline)
    (call case_two_deadlines)
    (call case_monotonic)
    (call case_integration)
    (call case_memory_bound)
    (call println_string "anio op smoke ok")
    (return (const u32 0))))
'''
    return source.replace('(assert_', '(call assert_')


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    if not ANIO.exists():
        fail(f"anio module missing at {ANIO}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )

    with tempfile.TemporaryDirectory(prefix="anio-op-") as td:
        src = Path(td) / "anio_op_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("interpreter", interp)
        if b"anio op smoke ok" not in interp.stdout:
            fail("interpreter output missing marker", interp.stdout + interp.stderr)

        exe = Path(td) / "anio_op_smoke"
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
        if b"anio op smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)

        libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                    "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                        if Path(p).exists()), None)
        if libasan:
            san_env = env.copy()
            san_env["LD_PRELOAD"] = libasan
            # Loop state headers are intentionally retained as tombstones, so
            # this run checks for address/UB errors, not leak reports.
            san_env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
            san = subprocess.run(
                [str(exe)],
                cwd=str(REPO),
                env=san_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            check_clean("native asan run", san)
            check_no_sanitizer("native asan run", san)
            if b"anio op smoke ok" not in san.stdout:
                fail("asan output missing marker", san.stdout + san.stderr)

    print("anio op smoke ok (interpreter + native)")


if __name__ == "__main__":
    main()
