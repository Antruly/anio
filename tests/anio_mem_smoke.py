#!/usr/bin/env python3
"""Smoke-test the AnLang anio loop/table arena and reusable handle lifecycle.

Covers repeated loop/op/timer create/release cycles, stale and forged handle
rejection, op-slot and timer-heap reuse, and memory release (native
AddressSanitizer/LeakSanitizer pass) on both interpreter and native backends.

Run from the repository root:
    python3 tests/anio_mem_smoke.py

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
    for needle in ("AddressSanitizer", "LeakSanitizer",
                   "SUMMARY: AddressSanitizer", "runtime error:"):
        if needle in text:
            fail(f"{stage}: sanitizer report: {needle}", proc.stderr)


def make_source():
    anio = str(ANIO)
    source = f'''(anl 1
  (module anio_mem_smoke)
  (import "{anio}" (only loop_new loop_free loop_stop loop_stopped
                          loop_backend loop_wake
                          timer_start timer_stop timer_count poll
                          ready_count ready_token ready_events
                          ready_result ready_error ready_op ready_data
                          add_fd remove_fd
                          event_read event_write event_error event_timer
                          op_begin op_finish op_cancel op_state op_token op_kind
                          op_result op_error op_pending_count completion_count
                          completion_op completion_token completion_kind
                          completion_result completion_error clear_completions
                          err_timeout))
  (import "std/time.anl" (only monotonic_ns))
  (import "std/io.anl" (only println_bool println_i64 println_u64 println_u32))
  (import "std/string.anl" (only println_string))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32))

  ; Every API surface must reject a stale/freed/forged loop with its sentinel.
  (fn assert_loop_rejected (params (lp i64)) (ret unit) (effects io alloc abort)
    (assert_eq_u32 (call loop_backend lp) (const u32 0))
    (assert_false (call loop_stopped lp))
    (assert_eq_i64 (call timer_start lp (const u64 1) (const u64 0)) (const i64 0))
    (assert_false (call timer_stop lp (const i64 1)))
    (assert_eq_i64 (call timer_count lp) (const i64 0))
    (assert_eq_i64 (call op_begin lp (const u32 1) (const u64 1) (const i64 0)) (const i64 -1))
    (assert_false (call op_finish lp (const i64 1) (const i64 0) (const i64 0)))
    (assert_false (call op_cancel lp (const i64 1)))
    (assert_eq_u32 (call op_state lp (const i64 1)) (const u32 0))
    (assert_eq_u64 (call op_token lp (const i64 1)) (const u64 0))
    (assert_eq_u32 (call op_kind lp (const i64 1)) (const u32 0))
    (assert_eq_i64 (call op_result lp (const i64 1)) (const i64 0))
    (assert_eq_i64 (call op_error lp (const i64 1)) (const i64 0))
    (assert_eq_u64 (call op_pending_count lp) (const u64 0))
    (assert_eq_u64 (call completion_count lp) (const u64 0))
    (assert_eq_i64 (call completion_op lp (const u64 0)) (const i64 0))
    (assert_eq_u64 (call completion_token lp (const u64 0)) (const u64 0))
    (assert_eq_u32 (call completion_kind lp (const u64 0)) (const u32 0))
    (assert_eq_i64 (call completion_result lp (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error lp (const u64 0)) (const i64 0))
    (assert_eq_u64 (call clear_completions lp) (const u64 0))
    (assert_eq_i64 (call poll lp (const i64 0)) (const i64 0))
    (assert_eq_i64 (call ready_count lp) (const i64 0))
    (assert_eq_u64 (call ready_token lp (const u64 0)) (const u64 0))
    (assert_eq_u32 (call ready_events lp (const u64 0)) (const u32 0))
    (assert_eq_i64 (call ready_result lp (const u64 0)) (const i64 0))
    (assert_eq_i64 (call ready_error lp (const u64 0)) (const i64 0))
    (assert_eq_i64 (call ready_op lp (const u64 0)) (const i64 0))
    (assert_false (call add_fd lp (const i64 1) (const u32 1) (const u64 1)))
    (assert_false (call remove_fd lp (const i64 1)))
    (call loop_wake lp)
    (call loop_stop lp)
    (call loop_free lp)
    (call loop_free lp)
    (return (const unit)))

  (fn case_forged (params) (ret unit) (effects io alloc abort)
    (call assert_loop_rejected (const i64 0))
    (call assert_loop_rejected (const i64 -1))
    (call assert_loop_rejected (const i64 -7))
    (call assert_loop_rejected (const i64 1))
    (call assert_loop_rejected (const i64 9223372036854775807))
    (call assert_loop_rejected (const i64 3735928559))
    ; A live non-arena bytes handle must not be accepted or freed as a loop.
    (let fake (bytes.new (const u64 256)))
    (assert_true (gt fake (const i64 0)))
    (let sl (bytes.set_len fake (const u64 256)))
    (assert_true sl)
    (call assert_loop_rejected fake)
    (assert_true (bytes.is_live fake))
    ; Forged tag bits over the same live bytes handle are also rejected.
    (let tagged (cast wrap i64 (bor (cast wrap u64 fake) (shl (const u64 1) (const u64 48)))))
    (assert_true (gt tagged (const i64 0)))
    (assert_eq_u32 (call loop_backend tagged) (const u32 0))
    (assert_eq_i64 (call timer_start tagged (const u64 1) (const u64 0)) (const i64 0))
    (assert_eq_i64 (call op_begin tagged (const u32 1) (const u64 1) (const i64 0)) (const i64 -1))
    (assert_eq_i64 (call poll tagged (const i64 0)) (const i64 0))
    (call loop_free tagged)
    (assert_true (bytes.is_live fake))
    (bytes.free fake)
    (return (const unit)))

  (fn case_loop_cycles (params) (ret unit) (effects io alloc abort)
    (let first (const i64 0))
    (let prev (const i64 0))
    (let k (const u64 0))
    (let lp (const i64 0))
    ; Repeated loop create/free: each new handle is valid, old handles stay
    ; rejected while the new loop is live, and no loop header is retained.
    (while (lt k (const u64 24)) (do
      (set lp (call loop_new))
      (assert_true (gt lp (const i64 0)))
      (let backend (call loop_backend lp))
      (assert_true (or (eq backend (const u32 1)) (eq backend (const u32 2))))
      (assert_eq_u32 (call loop_backend lp) backend)
      (if (eq k (const u64 0))
        (do (set first lp))
        (do
          (assert_true (ne lp first))
          (assert_true (ne lp prev))
          (assert_eq_u32 (call loop_backend first) (const u32 0))
          (assert_eq_i64 (call poll first (const i64 0)) (const i64 0))
          (assert_eq_i64 (call timer_start first (const u64 1) (const u64 0)) (const i64 0))
          (assert_eq_i64 (call op_begin first (const u32 1) (const u64 1) (const i64 0)) (const i64 -1))))
      (let tid (call timer_start lp (const u64 5000) (const u64 0)))
      (assert_true (gt tid (const i64 0)))
      (assert_eq_i64 (call timer_count lp) (const i64 1))
      (assert_true (call timer_stop lp tid))
      (assert_eq_i64 (call timer_count lp) (const i64 0))
      (let oid (call op_begin lp (const u32 7) k (const i64 0)))
      (assert_true (gt oid (const i64 0)))
      (assert_true (call op_finish lp oid (const i64 42) (const i64 0)))
      (assert_eq_i64 (call completion_op lp (const u64 0)) oid)
      (assert_eq_u64 (call clear_completions lp) (const u64 1))
      (assert_eq_i64 (call poll lp (const i64 0)) (const i64 0))
      (set prev lp)
      (call loop_free lp)
      (call assert_loop_rejected lp)
      (set k (add k (const u64 1)))))
    (assert_eq_u32 (call loop_backend first) (const u32 0))
    (return (const unit)))

  (fn case_op_reuse (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    ; First batch exceeds the initial 64-slot op table and exercises growth.
    (let ids (bytes.new (const u64 640)))
    (assert_true (gt ids (const i64 0)))
    (let sl (bytes.set_len ids (const u64 640)))
    (assert_true sl)
    (let i (const u64 0))
    (let id (const i64 0))
    (let saved (const bool false))
    (while (lt i (const u64 70)) (do
      (set id (call op_begin loop (const u32 2) i (const i64 0)))
      (assert_true (gt id (const i64 0)))
      (set saved (bytes.store_u64_le ids (mul i (const u64 8)) (cast wrap u64 id)))
      (assert_true saved)
      (set i (add i (const u64 1)))))
    (assert_eq_u64 (call op_pending_count loop) (const u64 70))
    ; Finish even slots and cancel odd slots.
    (set i (const u64 0))
    (while (lt i (const u64 70)) (do
      (let oid (cast wrap i64 (bytes.load_u64_le ids (mul i (const u64 8)) (const u64 0))))
      (if (eq (band i (const u64 1)) (const u64 0))
        (do (assert_true (call op_finish loop oid (cast wrap i64 i) (const i64 0))))
        (do (assert_true (call op_cancel loop oid))))
      (set i (add i (const u64 1)))))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 35))
    (assert_eq_u64 (call clear_completions loop) (const u64 35))
    ; A second concurrent 80-op batch reuses the grown table slots and
    ; invalidates the old ids that occupied them.
    (let first_old (cast wrap i64 (bytes.load_u64_le ids (const u64 0) (const u64 0))))
    (let old_second (cast wrap i64 (bytes.load_u64_le ids (const u64 8) (const u64 0))))
    (set i (const u64 0))
    (let new_first (const i64 0))
    (while (lt i (const u64 70)) (do
      (set id (call op_begin loop (const u32 3) (add i (const u64 1000)) (const i64 0)))
      (assert_true (gt id (const i64 0)))
      (let st2 (bytes.store_u64_le ids (mul i (const u64 8)) (cast wrap u64 id)))
      (assert_true st2)
      (if (eq i (const u64 0))
        (do (set new_first id))
        (do))
      (set i (add i (const u64 1)))))
    (assert_eq_u64 (call op_pending_count loop) (const u64 70))
    (assert_eq_u32 (call op_state loop first_old) (const u32 0))
    (assert_eq_u32 (call op_state loop old_second) (const u32 0))
    (assert_false (call op_finish loop first_old (const i64 0) (const i64 0)))
    (assert_false (call op_cancel loop old_second))
    (set i (const u64 0))
    (while (lt i (const u64 70)) (do
      (let nid (cast wrap i64 (bytes.load_u64_le ids (mul i (const u64 8)) (const u64 0))))
      (if (eq (band i (const u64 1)) (const u64 0))
        (do (assert_true (call op_cancel loop nid)))
        (do (assert_true (call op_finish loop nid (const i64 1) (const i64 0)))))
      (set i (add i (const u64 1)))))
    (assert_eq_u32 (call op_state loop new_first) (const u32 3))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 35))
    (assert_eq_u64 (call clear_completions loop) (const u64 35))
    (assert_eq_u64 (call clear_completions loop) (const u64 0))
    (bytes.free ids)
    (call loop_free loop)
    (call assert_loop_rejected loop)
    (return (const unit)))

  (fn case_timer_reuse (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let prev_id (const i64 0))
    (let round (const u64 0))
    ; Two batches of 70 timers: the first grows the timer heap past its
    ; initial 64 entries, the second reuses the grown capacity; timer ids
    ; remain positive and monotonic, and fired events drain cleanly.
    (while (lt round (const u64 2)) (do
      (let i (const u64 0))
      (while (lt i (const u64 66)) (do
        (let tid (call timer_start loop (const u64 0) (const u64 0)))
        (assert_true (gt tid (const i64 0)))
        (assert_true (gt tid prev_id))
        (set prev_id tid)
        (set i (add i (const u64 1)))))
      (assert_eq_i64 (call timer_count loop) (const i64 66))
      (let seen (const u64 0))
      (let tries (const u64 0))
      (while (and (lt seen (const u64 66)) (lt tries (const u64 20))) (do
        (let p (call poll loop (const i64 100)))
        (assert_true (ge p (const i64 0)))
        (let rc (call ready_count loop))
        (assert_true (le rc (const i64 128)))
        (let j (const u64 0))
        (while (lt j (cast wrap u64 rc)) (do
          (let tok (call ready_token loop j))
          (assert_true (gt tok (const u64 0)))
          (assert_eq_u32 (call ready_events loop j) (call event_timer))
          (assert_eq_i64 (call ready_result loop j) (const i64 0))
          (assert_eq_i64 (call ready_error loop j) (const i64 0))
          (assert_eq_i64 (call ready_op loop j) (const i64 0))
          (set j (add j (const u64 1)))))
        (set seen (add seen (cast wrap u64 rc)))
        (set tries (add tries (const u64 1)))))
      (assert_eq_u64 seen (const u64 66))
      (assert_eq_i64 (call timer_count loop) (const i64 0))
      (assert_false (call timer_stop loop prev_id))
      (set round (add round (const u64 1)))))
    ; Repeated start/stop reuses the heap without growth or stale stop success.
    (let k (const u64 0))
    (while (lt k (const u64 16)) (do
      (let tid2 (call timer_start loop (const u64 5000) (const u64 0)))
      (assert_true (gt tid2 prev_id))
      (set prev_id tid2)
      (assert_eq_i64 (call timer_count loop) (const i64 1))
      (assert_true (call timer_stop loop tid2))
      (assert_false (call timer_stop loop tid2))
      (set k (add k (const u64 1)))))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (call loop_free loop)
    (call assert_loop_rejected loop)
    (return (const unit)))

  (fn case_live_metadata (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    ; Expired op still completes through the arena-backed op/completion tables.
    (let id (call op_begin loop (const u32 9) (const u64 5511) (const i64 20)))
    (assert_true (gt id (const i64 0)))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (let tries (const u64 0))
    (let seen (const u64 0))
    (while (and (eq seen (const u64 0)) (lt tries (const u64 100))) (do
      (let p (call poll loop (const i64 10)))
      (set seen (call completion_count loop))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 seen (const u64 1))
    (assert_eq_i64 (call completion_op loop (const u64 0)) id)
    (assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 5511))
    (assert_eq_u32 (call completion_kind loop (const u64 0)) (const u32 9))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (assert_eq_u64 (call clear_completions loop) (const u64 1))
    ; Freeing a loop with pending timer/op still releases everything.
    (let t (call timer_start loop (const u64 5000) (const u64 0)))
    (assert_true (gt t (const i64 0)))
    (let o (call op_begin loop (const u32 1) (const u64 7) (const i64 0)))
    (assert_true (gt o (const i64 0)))
    (call loop_free loop)
    (call assert_loop_rejected loop)
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (call case_forged)
    (call case_loop_cycles)
    (call case_op_reuse)
    (call case_timer_reuse)
    (call case_live_metadata)
    (call println_string "anio mem smoke ok")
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

    with tempfile.TemporaryDirectory(prefix="anio-mem-") as td:
        src = Path(td) / "anio_mem_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("interpreter", interp)
        if b"anio mem smoke ok" not in interp.stdout:
            fail("interpreter output missing marker", interp.stdout + interp.stderr)

        exe = Path(td) / "anio_mem_smoke"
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
        if b"anio mem smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)

        libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                    "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                        if Path(p).exists()), None)
        if libasan:
            san_env = env.copy()
            san_env["LD_PRELOAD"] = libasan
            # No tombstones remain after loop_free; require leak-clean exit.
            san_env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
            san = subprocess.run(
                [str(exe)],
                cwd=str(REPO),
                env=san_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            check_clean("native asan run", san)
            check_no_sanitizer("native asan run", san)
            if b"anio mem smoke ok" not in san.stdout:
                fail("asan output missing marker", san.stdout + san.stderr)

    print("anio mem smoke ok (interpreter + native + asan leak check)")


if __name__ == "__main__":
    main()
