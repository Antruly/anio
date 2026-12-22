#!/usr/bin/env python3
"""Smoke-test the pure-AnLang loop idle/prepare/check hook slice.

Runs a generated AnLang program in interpreter (`anlangc run`) and native
(`anlangc build`) modes with line-by-line identical output, plus an optional
native AddressSanitizer/LeakSanitizer pass when libasan is available. The
program exercises the same cases on an explicit epoll loop and on an io_uring
loop (falling back to epoll with a recorded errno when io_uring is unavailable
or `ANIO_IO_URING_DISABLE=1` is set), and the driver repeats the pair of runs
with `ANIO_IO_URING_DISABLE=1`:

- prepare hooks run in registration order at iteration start, idle hooks run
  in registration order only when no pending timers and no ready events exist
  (non-blocking poll), and check hooks run in registration order after poll;
- idle non-blocking skip vs pending-timer timeout vs ready-event timeout vs
  plain timeout_ms wait;
- registration, duplicate `(kind, ctx)` rejection, invalid kind/loop/handle
  rejection, handle/ctx/kind/valid/count/order queries, unregister of stale
  handles, slot reuse with registration-order iteration, and freed-loop
  rejection;
- hook reentrancy (nested run/run_once rejected, register/unregister during a
  phase applies to the next phase/iteration), stop from prepare/idle/check and
  run looping until stop, and wakeup interrupting the poll wait;
- raw `LOOP_HOOKS_PASS case=...` markers, final `LOOP_HOOKS_OK` marker and a
  `/proc/self/fd` leak check.

Run from the repository root:
    python3 tests/anio_loop_hooks_smoke.py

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
ANIO = REPO / "src" / "anio.anl"


def _default_anlang_root():
    for candidate in (Path.home() / "AnLangCode", REPO.parent / "AnLangCode"):
        if (candidate / "build" / "anlangc").is_file():
            return candidate
    return Path.home() / "AnLangCode"


ANLANG_ROOT = Path(os.environ.get("ANLANG_ROOT", str(_default_anlang_root())))
ANLANG = ANLANG_ROOT / "build" / "anlangc"
STDLIB = ANLANG_ROOT / "anlang" / "lib"

CASES = (
    "prepare_check_order",
    "idle_nonblocking",
    "idle_skipped_by_timer",
    "idle_skipped_by_ready",
    "timeout_wait",
    "unregister_queries",
    "reentrancy",
    "stop_hooks",
    "wakeup_hooks",
    "fd_leak",
)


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
    for key in ("ANIO_BACKEND", "ANIO_IO_URING_DISABLE",
                "ANIO_IO_URING_OPT_DISABLE"):
        env.pop(key, None)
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
    """Drop the interpreter's trailing return-value line, if present."""
    if out.endswith(b"\n0\n"):
        return out[:-2]
    if out == b"0\n":
        return b""
    return out


def make_source(which):
    if which == "epoll":
        suite_body = """    (call run_suite (const u32 1))"""
    elif which == "uring":
        suite_body = """    (call run_suite (const u32 3))"""
    else:
        raise ValueError(which)
    source = f'''(anl 1
  (module anio_loop_hooks_smoke)
  (import "{ANIO}"
    (only loop_new_with_backend loop_free loop_backend loop_fallback_error
          loop_provider_requested loop_stop loop_stopped loop_wake
          timer_start timer_stop timer_count poll ready_count ready_token
          ready_events event_timer
          hook_prepare hook_idle hook_check
          loop_hook_register loop_hook_unregister loop_hook_count
          loop_hook_total loop_hook_handle loop_hook_ctx loop_hook_kind
          loop_hook_valid run_once run))
  (import "std/fs.anl" (only list_dir))
  (import "std/string.anl" (only println_string line_count))
  (import "std/time.anl" (only monotonic_ns))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32))

  ; --- shared log/descriptor helpers ---
  ; Log bytes layout: count@0, event tags u64 at 64 + index*8 (512 max).
  ; Descriptor bytes layout: log@0, tag@8, loop@16, action@24, target@32,
  ; status@40, aux@48.

  (fn count_fds (params) (ret u64) (effects io alloc)
    (return (call line_count (call list_dir "/proc/self/fd"))))

  (fn log_new (params) (ret i64) (effects io alloc abort)
    (let h (bytes.new (const u64 4160)))
    (call assert_true (gt h (const i64 0)))
    (call assert_true (bytes.set_len h (const u64 4160)))
    (return h))

  (fn log_len (params (log i64)) (ret u64) (effects io alloc)
    (return (bytes.load_u64_le log (const u64 0) (const u64 0))))

  (fn log_ev (params (log i64) (idx u64)) (ret u64) (effects io alloc)
    (return (bytes.load_u64_le log
              (add (const u64 64) (mul idx (const u64 8))) (const u64 0))))

  (fn log_reset (params (log i64)) (ret unit) (effects io alloc)
    (let w (bytes.store_u64_le log (const u64 0) (const u64 0)))
    (return (const unit)))

  (fn log_append (params (log i64) (tag u64)) (ret unit) (effects io alloc)
    (let n (call log_len log))
    (let off (add (const u64 64) (mul n (const u64 8))))
    (let w1 (bytes.store_u64_le log off tag))
    (let w2 (bytes.store_u64_le log (const u64 0) (add n (const u64 1))))
    (return (const unit)))

  (fn desc_new
    (params (log i64) (tag u64) (loop i64) (action u64) (target u64) (aux u64))
    (ret i64) (effects io alloc abort)
    (let h (bytes.new (const u64 64)))
    (call assert_true (gt h (const i64 0)))
    (call assert_true (bytes.set_len h (const u64 64)))
    (let w1 (bytes.store_u64_le h (const u64 0) (cast wrap u64 log)))
    (let w2 (bytes.store_u64_le h (const u64 8) tag))
    (let w3 (bytes.store_u64_le h (const u64 16) (cast wrap u64 loop)))
    (let w4 (bytes.store_u64_le h (const u64 24) action))
    (let w5 (bytes.store_u64_le h (const u64 32) target))
    (let w6 (bytes.store_u64_le h (const u64 40) (const u64 0)))
    (let w7 (bytes.store_u64_le h (const u64 48) aux))
    (return h))

  (fn desc_set_target
    (params (d i64) (target u64)) (ret unit) (effects io alloc)
    (let w (bytes.store_u64_le d (const u64 32) target))
    (return (const unit)))

  (fn desc_status (params (d i64)) (ret u64) (effects io alloc)
    (return (bytes.load_u64_le d (const u64 40) (const u64 0))))

  (fn desc_free (params (d i64)) (ret unit) (effects io alloc)
    (bytes.free d)
    (return (const unit)))

  (fn reg
    (params (l i64) (kind u32) (ctx i64)) (ret i64) (effects io alloc)
    (return (call loop_hook_register l kind (cast wrap u64 ctx))))

  (fn nop_cb
    (params (ctx u64)) (ret unit) (effects io alloc abort)
    (return (const unit)))

  (fn hook_cb
    (params (ctx u64)) (ret unit) (effects io alloc abort)
    (let d (cast wrap i64 ctx))
    (let log (cast wrap i64 (bytes.load_u64_le d (const u64 0) (const u64 0))))
    (let tag (bytes.load_u64_le d (const u64 8) (const u64 0)))
    (let loop (cast wrap i64 (bytes.load_u64_le d (const u64 16) (const u64 0))))
    (let action (bytes.load_u64_le d (const u64 24) (const u64 0)))
    (call log_append log tag)
    (if (eq action (const u64 1))
      (do (call loop_stop loop))
      (do (const unit)))
    (if (eq action (const u64 2))
      (do
        (let tgt (cast wrap i64 (bytes.load_u64_le d (const u64 32) (const u64 0))))
        (let ok (call loop_hook_unregister loop tgt))
        (let st (select ok (const u64 1) (const u64 0)))
        (let w_st (bytes.store_u64_le d (const u64 40) st)))
      (do (const unit)))
    (if (eq action (const u64 3))
      (do
        (let r_once (call run_once loop (const i64 0) (fnref nop_cb) (fnref nop_cb) (fnref nop_cb)))
        (let w_once (bytes.store_u64_le d (const u64 40) (cast wrap u64 r_once))))
      (do (const unit)))
    (if (eq action (const u64 4))
      (do
        (let cur (bytes.load_u64_le d (const u64 40) (const u64 0)))
        (if (eq cur (const u64 0))
          (do
            (let newctx (cast wrap i64 (bytes.load_u64_le d (const u64 32) (const u64 0))))
            (let nh (call loop_hook_register loop (call hook_prepare) (cast wrap u64 newctx)))
            (let w_reg (bytes.store_u64_le d (const u64 40) (cast wrap u64 nh))))
          (do (const unit))))
      (do (const unit)))
    (if (eq action (const u64 5))
      (do
        (let r_run (call run loop (const i64 0) (fnref nop_cb) (fnref nop_cb) (fnref nop_cb)))
        (let w_run (bytes.store_u64_le d (const u64 40) (cast wrap u64 r_run))))
      (do (const unit)))
    (if (eq action (const u64 6))
      (do
        (let cnt (add (bytes.load_u64_le d (const u64 40) (const u64 0)) (const u64 1)))
        (let w_cnt (bytes.store_u64_le d (const u64 40) cnt))
        (let aux (bytes.load_u64_le d (const u64 48) (const u64 0)))
        (if (ge cnt aux)
          (do (call loop_stop loop))
          (do (const unit))))
      (do (const unit)))
    (if (eq action (const u64 7))
      (do (call loop_wake loop))
      (do (const unit)))
    (return (const unit)))

  (fn emit_pass
    (params (name string) (req u32) (actual u32)) (ret unit) (effects io alloc)
    (call println_string
      (str.concat "LOOP_HOOKS_PASS case="
        (str.concat name
          (str.concat " provider="
            (str.concat (str.from_u64 (cast wrap u64 req))
              (str.concat " backend=" (str.from_u64 (cast wrap u64 actual))))))))
    (return (const unit)))

  (fn expect_log3
    (params (log i64) (a u64) (b u64) (c u64)) (ret unit) (effects io alloc abort)
    (call assert_eq_u64 (call log_len log) (const u64 3))
    (call assert_eq_u64 (call log_ev log (const u64 0)) a)
    (call assert_eq_u64 (call log_ev log (const u64 1)) b)
    (call assert_eq_u64 (call log_ev log (const u64 2)) c)
    (return (const unit)))

  (fn elapsed_ns (params (t0 u64)) (ret u64) (effects io alloc)
    (return (sub (call monotonic_ns) t0)))

  ; --- cases ---

  (fn case_prepare_check_order
    (params (req u32) (actual u32)) (ret unit) (effects io alloc abort)
    (let l (call loop_new_with_backend req))
    (call assert_true (gt l (const i64 0)))
    (let log (call log_new))
    (let d1 (call desc_new log (const u64 101) l (const u64 0) (const u64 0) (const u64 0)))
    (let d2 (call desc_new log (const u64 102) l (const u64 0) (const u64 0) (const u64 0)))
    (let d3 (call desc_new log (const u64 103) l (const u64 0) (const u64 0) (const u64 0)))
    (let d4 (call desc_new log (const u64 201) l (const u64 0) (const u64 0) (const u64 0)))
    (let d5 (call desc_new log (const u64 202) l (const u64 0) (const u64 0) (const u64 0)))
    (let h1 (call reg l (call hook_prepare) d1))
    (let h2 (call reg l (call hook_prepare) d2))
    (let h3 (call reg l (call hook_prepare) d3))
    (let h4 (call reg l (call hook_check) d4))
    (let h5 (call reg l (call hook_check) d5))
    (call assert_true (gt h1 (const i64 0)))
    (call assert_true (gt h2 (const i64 0)))
    (call assert_true (gt h3 (const i64 0)))
    (call assert_true (gt h4 (const i64 0)))
    (call assert_true (gt h5 (const i64 0)))
    (call assert_eq_u64 (call loop_hook_count l (call hook_prepare)) (const u64 3))
    (call assert_eq_u64 (call loop_hook_count l (call hook_idle)) (const u64 0))
    (call assert_eq_u64 (call loop_hook_count l (call hook_check)) (const u64 2))
    (call assert_eq_u64 (call loop_hook_total l) (const u64 5))
    (call assert_eq_i64 (call loop_hook_handle l (call hook_prepare) (const u64 0)) h1)
    (call assert_eq_i64 (call loop_hook_handle l (call hook_prepare) (const u64 1)) h2)
    (call assert_eq_i64 (call loop_hook_handle l (call hook_prepare) (const u64 2)) h3)
    (call assert_eq_i64 (call loop_hook_handle l (call hook_prepare) (const u64 3)) (const i64 0))
    (call assert_eq_u64 (call loop_hook_ctx l h2) (cast wrap u64 d2))
    (call assert_eq_u32 (call loop_hook_kind l h2) (call hook_prepare))
    (call assert_eq_u32 (call loop_hook_kind l h4) (call hook_check))
    (call assert_true (call loop_hook_valid l h5))
    (let r (call run_once l (const i64 0) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (call assert_eq_i64 r (const i64 0))
    (call assert_eq_u64 (call log_len log) (const u64 5))
    (call assert_eq_u64 (call log_ev log (const u64 0)) (const u64 101))
    (call assert_eq_u64 (call log_ev log (const u64 1)) (const u64 102))
    (call assert_eq_u64 (call log_ev log (const u64 2)) (const u64 103))
    (call assert_eq_u64 (call log_ev log (const u64 3)) (const u64 201))
    (call assert_eq_u64 (call log_ev log (const u64 4)) (const u64 202))
    (call desc_free d1) (call desc_free d2) (call desc_free d3)
    (call desc_free d4) (call desc_free d5)
    (bytes.free log)
    (call loop_free l)
    (call emit_pass "prepare_check_order" req actual)
    (return (const unit)))

  (fn case_idle_nonblocking
    (params (req u32) (actual u32)) (ret unit) (effects io alloc abort)
    (let l (call loop_new_with_backend req))
    (call assert_true (gt l (const i64 0)))
    (let log (call log_new))
    (let dp (call desc_new log (const u64 111) l (const u64 0) (const u64 0) (const u64 0)))
    (let di1 (call desc_new log (const u64 112) l (const u64 0) (const u64 0) (const u64 0)))
    (let di2 (call desc_new log (const u64 113) l (const u64 0) (const u64 0) (const u64 0)))
    (let dc (call desc_new log (const u64 114) l (const u64 0) (const u64 0) (const u64 0)))
    (let hp (call reg l (call hook_prepare) dp))
    (let hi1 (call reg l (call hook_idle) di1))
    (let hi2 (call reg l (call hook_idle) di2))
    (let hc (call reg l (call hook_check) dc))
    (call assert_true (gt hp (const i64 0)))
    (call assert_true (gt hi1 (const i64 0)))
    (call assert_true (gt hi2 (const i64 0)))
    (call assert_true (gt hc (const i64 0)))
    (let t0 (call monotonic_ns))
    (let r (call run_once l (const i64 10000) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (let el (call elapsed_ns t0))
    (call assert_eq_i64 r (const i64 0))
    (call assert_true (lt el (const u64 4000000000)))
    (call assert_eq_u64 (call log_len log) (const u64 4))
    (call assert_eq_u64 (call log_ev log (const u64 0)) (const u64 111))
    (call assert_eq_u64 (call log_ev log (const u64 1)) (const u64 112))
    (call assert_eq_u64 (call log_ev log (const u64 2)) (const u64 113))
    (call assert_eq_u64 (call log_ev log (const u64 3)) (const u64 114))
    (call desc_free dp) (call desc_free di1) (call desc_free di2) (call desc_free dc)
    (bytes.free log)
    (call loop_free l)
    (call emit_pass "idle_nonblocking" req actual)
    (return (const unit)))

  (fn case_idle_skipped_by_timer
    (params (req u32) (actual u32)) (ret unit) (effects io alloc abort)
    (let l (call loop_new_with_backend req))
    (call assert_true (gt l (const i64 0)))
    (let log (call log_new))
    (let dp (call desc_new log (const u64 121) l (const u64 0) (const u64 0) (const u64 0)))
    (let di (call desc_new log (const u64 122) l (const u64 0) (const u64 0) (const u64 0)))
    (let dc (call desc_new log (const u64 123) l (const u64 0) (const u64 0) (const u64 0)))
    (let hp (call reg l (call hook_prepare) dp))
    (let hi (call reg l (call hook_idle) di))
    (let hc (call reg l (call hook_check) dc))
    (call assert_true (gt hp (const i64 0)))
    (call assert_true (gt hi (const i64 0)))
    (call assert_true (gt hc (const i64 0)))
    (let tid (call timer_start l (const u64 20) (const u64 0)))
    (call assert_true (gt tid (const i64 0)))
    (call assert_eq_i64 (call timer_count l) (const i64 1))
    (let t0 (call monotonic_ns))
    (let r (call run_once l (const i64 10000) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (let el (call elapsed_ns t0))
    (call assert_eq_i64 r (const i64 1))
    (call assert_eq_i64 (call ready_count l) (const i64 1))
    (call assert_eq_u64 (call ready_token l (const u64 0)) (cast wrap u64 tid))
    (call assert_eq_u32 (call ready_events l (const u64 0)) (call event_timer))
    (call assert_eq_i64 (call timer_count l) (const i64 0))
    (call assert_true (ge el (const u64 10000000)))
    (call assert_true (lt el (const u64 4000000000)))
    (call assert_eq_u64 (call log_len log) (const u64 2))
    (call assert_eq_u64 (call log_ev log (const u64 0)) (const u64 121))
    (call assert_eq_u64 (call log_ev log (const u64 1)) (const u64 123))
    (call desc_free dp) (call desc_free di) (call desc_free dc)
    (bytes.free log)
    (call loop_free l)
    (call emit_pass "idle_skipped_by_timer" req actual)
    (return (const unit)))

  (fn case_idle_skipped_by_ready
    (params (req u32) (actual u32)) (ret unit) (effects io alloc abort)
    (let l (call loop_new_with_backend req))
    (call assert_true (gt l (const i64 0)))
    (let log (call log_new))
    (let dp (call desc_new log (const u64 131) l (const u64 0) (const u64 0) (const u64 0)))
    (let di (call desc_new log (const u64 132) l (const u64 0) (const u64 0) (const u64 0)))
    (let dc (call desc_new log (const u64 133) l (const u64 0) (const u64 0) (const u64 0)))
    (let hp (call reg l (call hook_prepare) dp))
    (let hi (call reg l (call hook_idle) di))
    (let hc (call reg l (call hook_check) dc))
    (call assert_true (gt hp (const i64 0)))
    (call assert_true (gt hi (const i64 0)))
    (call assert_true (gt hc (const i64 0)))
    ;; First run_once leaves one ready timer event visible.
    (let tid (call timer_start l (const u64 0) (const u64 0)))
    (call assert_true (gt tid (const i64 0)))
    (let r0 (call run_once l (const i64 100) (fnref nop_cb) (fnref nop_cb) (fnref nop_cb)))
    (call assert_eq_i64 r0 (const i64 1))
    (call assert_eq_i64 (call ready_count l) (const i64 1))
    (call log_reset log)
    ;; With a ready event present, the idle hook is skipped and timeout_ms applies.
    (let t0 (call monotonic_ns))
    (let r1 (call run_once l (const i64 25) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (let el (call elapsed_ns t0))
    (call assert_eq_i64 r1 (const i64 0))
    (call assert_true (ge el (const u64 10000000)))
    (call assert_true (lt el (const u64 4000000000)))
    (call assert_eq_u64 (call log_len log) (const u64 2))
    (call assert_eq_u64 (call log_ev log (const u64 0)) (const u64 131))
    (call assert_eq_u64 (call log_ev log (const u64 1)) (const u64 133))
    (call desc_free dp) (call desc_free di) (call desc_free dc)
    (bytes.free log)
    (call loop_free l)
    (call emit_pass "idle_skipped_by_ready" req actual)
    (return (const unit)))

  (fn case_timeout_wait
    (params (req u32) (actual u32)) (ret unit) (effects io alloc abort)
    (let l (call loop_new_with_backend req))
    (call assert_true (gt l (const i64 0)))
    ;; No hooks registered: callbacks are not invoked, timeout_ms is honored.
    (let t0 (call monotonic_ns))
    (let r0 (call run_once l (const i64 25) (fnref nop_cb) (fnref nop_cb) (fnref nop_cb)))
    (let el0 (call elapsed_ns t0))
    (call assert_eq_i64 r0 (const i64 0))
    (call assert_true (ge el0 (const u64 10000000)))
    (call assert_true (lt el0 (const u64 4000000000)))
    (let log (call log_new))
    (let dp (call desc_new log (const u64 141) l (const u64 0) (const u64 0) (const u64 0)))
    (let dc (call desc_new log (const u64 142) l (const u64 0) (const u64 0) (const u64 0)))
    (let hp (call reg l (call hook_prepare) dp))
    (let hc (call reg l (call hook_check) dc))
    (call assert_true (gt hp (const i64 0)))
    (call assert_true (gt hc (const i64 0)))
    (let tid (call timer_start l (const u64 20) (const u64 0)))
    (call assert_true (gt tid (const i64 0)))
    (let t1 (call monotonic_ns))
    (let r1 (call run_once l (const i64 10000) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (let el1 (call elapsed_ns t1))
    (call assert_eq_i64 r1 (const i64 1))
    (call assert_true (ge el1 (const u64 10000000)))
    (call assert_true (lt el1 (const u64 4000000000)))
    (call assert_eq_u64 (call log_len log) (const u64 2))
    (call assert_eq_u64 (call log_ev log (const u64 0)) (const u64 141))
    (call assert_eq_u64 (call log_ev log (const u64 1)) (const u64 142))
    (call log_reset log)
    ;; Zero-delay timer fires without blocking even with a large timeout_ms.
    (let tid0 (call timer_start l (const u64 0) (const u64 0)))
    (call assert_true (gt tid0 (const i64 0)))
    (let t2 (call monotonic_ns))
    (let r2 (call run_once l (const i64 10000) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (let el2 (call elapsed_ns t2))
    (call assert_eq_i64 r2 (const i64 1))
    (call assert_true (lt el2 (const u64 4000000000)))
    (call assert_eq_u64 (call ready_token l (const u64 0)) (cast wrap u64 tid0))
    (call desc_free dp) (call desc_free dc)
    (bytes.free log)
    (call loop_free l)
    (call emit_pass "timeout_wait" req actual)
    (return (const unit)))

  (fn case_unregister_queries
    (params (req u32) (actual u32)) (ret unit) (effects io alloc abort)
    (let l (call loop_new_with_backend req))
    (let l2 (call loop_new_with_backend req))
    (call assert_true (gt l (const i64 0)))
    (call assert_true (gt l2 (const i64 0)))
    (let log (call log_new))
    (let d1 (call desc_new log (const u64 401) l (const u64 0) (const u64 0) (const u64 0)))
    (let d2 (call desc_new log (const u64 402) l (const u64 0) (const u64 0) (const u64 0)))
    (let d3 (call desc_new log (const u64 403) l (const u64 0) (const u64 0) (const u64 0)))
    (let d4 (call desc_new log (const u64 410) l (const u64 0) (const u64 0) (const u64 0)))
    (let d5 (call desc_new log (const u64 420) l (const u64 0) (const u64 0) (const u64 0)))
    (let d6 (call desc_new log (const u64 404) l (const u64 0) (const u64 0) (const u64 0)))
    (let h1 (call reg l (call hook_prepare) d1))
    (let h2 (call reg l (call hook_prepare) d2))
    (let h3 (call reg l (call hook_prepare) d3))
    (let h4 (call reg l (call hook_idle) d4))
    (let h5 (call reg l (call hook_check) d5))
    (call assert_true (gt h1 (const i64 0)))
    (call assert_true (gt h2 (const i64 0)))
    (call assert_true (gt h3 (const i64 0)))
    (call assert_true (gt h4 (const i64 0)))
    (call assert_true (gt h5 (const i64 0)))
    ;; Duplicate (kind, ctx), invalid kind, and invalid loops are rejected.
    (call assert_eq_i64 (call reg l (call hook_prepare) d2) (const i64 0))
    (call assert_eq_i64 (call reg l (const u32 0) d6) (const i64 0))
    (call assert_eq_i64 (call reg l (const u32 4) d6) (const i64 0))
    (call assert_eq_i64 (call reg (const i64 0) (call hook_prepare) d6) (const i64 0))
    (call assert_eq_i64 (call reg (const i64 -7) (call hook_prepare) d6) (const i64 0))
    (call assert_eq_i64 (call reg (add l (const i64 1)) (call hook_prepare) d6) (const i64 0))
    ;; Same ctx with a different kind is allowed.
    (let h2c (call reg l (call hook_check) d2))
    (call assert_true (gt h2c (const i64 0)))
    (call assert_eq_i64 (call reg l (call hook_check) d2) (const i64 0))
    (call assert_eq_u64 (call loop_hook_count l (call hook_check)) (const u64 2))
    (call assert_eq_u64 (call loop_hook_total l) (const u64 6))
    ;; Unregister the middle prepare hook; handle becomes stale.
    (call assert_true (call loop_hook_unregister l h2))
    (call assert_false (call loop_hook_valid l h2))
    (call assert_eq_u64 (call loop_hook_ctx l h2) (const u64 0))
    (call assert_eq_u32 (call loop_hook_kind l h2) (const u32 0))
    (call assert_false (call loop_hook_unregister l h2))
    (call assert_eq_u64 (call loop_hook_count l (call hook_prepare)) (const u64 2))
    (call assert_eq_u64 (call loop_hook_count l (const u32 0)) (const u64 0))
    (call assert_eq_i64 (call loop_hook_handle l (call hook_prepare) (const u64 0)) h1)
    (call assert_eq_i64 (call loop_hook_handle l (call hook_prepare) (const u64 1)) h3)
    (call assert_eq_i64 (call loop_hook_handle l (call hook_prepare) (const u64 2)) (const i64 0))
    (call assert_eq_i64 (call loop_hook_handle l (const u32 4) (const u64 0)) (const i64 0))
    (call assert_true (call loop_hook_unregister l h2c))
    (call assert_true (call loop_hook_unregister l h4))
    ;; Forged handles and handles from another loop are rejected.
    (call assert_false (call loop_hook_valid l (add h2 (const i64 65536))))
    (call assert_false (call loop_hook_valid l (const i64 -1)))
    (call assert_false (call loop_hook_unregister l (const i64 0)))
    (let h_other (call reg l2 (call hook_prepare) d6))
    (call assert_true (gt h_other (const i64 0)))
    (call assert_false (call loop_hook_valid l h_other))
    (call assert_false (call loop_hook_unregister l h_other))
    (call assert_true (call loop_hook_unregister l2 h_other))
    ;; New registration reuses the free slot but keeps registration order.
    (let h6 (call reg l (call hook_prepare) d6))
    (call assert_true (gt h6 (const i64 0)))
    (call assert_false (call loop_hook_valid l h2))
    (call assert_false (call loop_hook_unregister l h2))
    (call assert_eq_u64 (call loop_hook_ctx l h2) (const u64 0))
    (call assert_eq_i64 (call loop_hook_handle l (call hook_prepare) (const u64 2)) h6)
    (call assert_false (call loop_hook_valid l (add h2 (const i64 274877906944))))
    (let r (call run_once l (const i64 0) (fnref hook_cb) (fnref nop_cb) (fnref hook_cb)))
    (call assert_eq_i64 r (const i64 0))
    (call assert_eq_u64 (call log_len log) (const u64 4))
    (call assert_eq_u64 (call log_ev log (const u64 0)) (const u64 401))
    (call assert_eq_u64 (call log_ev log (const u64 1)) (const u64 403))
    (call assert_eq_u64 (call log_ev log (const u64 2)) (const u64 404))
    (call assert_eq_u64 (call log_ev log (const u64 3)) (const u64 420))
    ;; Stopped loops reject registration; freed/stale loops reject every call.
    (call loop_stop l)
    (call assert_eq_i64 (call reg l (call hook_prepare) d1) (const i64 0))
    (call desc_free d1) (call desc_free d2) (call desc_free d3)
    (call desc_free d4) (call desc_free d5) (call desc_free d6)
    (bytes.free log)
    (call loop_free l)
    (call loop_free l2)
    (call assert_eq_i64 (call reg l (call hook_prepare) d1) (const i64 0))
    (call assert_false (call loop_hook_unregister l h1))
    (call assert_false (call loop_hook_valid l h1))
    (call assert_eq_u64 (call loop_hook_count l (call hook_prepare)) (const u64 0))
    (call assert_eq_u64 (call loop_hook_total l) (const u64 0))
    (call assert_eq_i64 (call loop_hook_handle l (call hook_prepare) (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call loop_hook_ctx l h1) (const u64 0))
    (call assert_eq_u32 (call loop_hook_kind l h1) (const u32 0))
    (call assert_eq_i64 (call run_once l (const i64 0) (fnref nop_cb) (fnref nop_cb) (fnref nop_cb)) (const i64 -1))
    (call assert_eq_i64 (call run l (const i64 0) (fnref nop_cb) (fnref nop_cb) (fnref nop_cb)) (const i64 -1))
    (call emit_pass "unregister_queries" req actual)
    (return (const unit)))

  (fn case_reentrancy
    (params (req u32) (actual u32)) (ret unit) (effects io alloc abort)
    (let l (call loop_new_with_backend req))
    (call assert_true (gt l (const i64 0)))
    (let log (call log_new))
    (let d3 (call desc_new log (const u64 501) l (const u64 3) (const u64 0) (const u64 0)))
    (let d5 (call desc_new log (const u64 502) l (const u64 5) (const u64 0) (const u64 0)))
    (let h3 (call reg l (call hook_prepare) d3))
    (let h5 (call reg l (call hook_prepare) d5))
    (call assert_true (gt h3 (const i64 0)))
    (call assert_true (gt h5 (const i64 0)))
    (let r0 (call run_once l (const i64 0) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (call assert_eq_i64 r0 (const i64 0))
    (call assert_eq_u64 (call log_len log) (const u64 2))
    (call assert_eq_u64 (call log_ev log (const u64 0)) (const u64 501))
    (call assert_eq_u64 (call log_ev log (const u64 1)) (const u64 502))
    (call assert_eq_u64 (call desc_status d3) (const u64 18446744073709551615))
    (call assert_eq_u64 (call desc_status d5) (const u64 18446744073709551615))
    (call assert_true (call loop_hook_unregister l h3))
    (call assert_true (call loop_hook_unregister l h5))
    ;; Registering a prepare hook inside prepare defers it to the next phase/iteration.
    (call log_reset log)
    (let dnew (call desc_new log (const u64 512) l (const u64 0) (const u64 0) (const u64 0)))
    (let dreg (call desc_new log (const u64 511) l (const u64 4) (cast wrap u64 dnew) (const u64 0)))
    (let hreg (call reg l (call hook_prepare) dreg))
    (call assert_true (gt hreg (const i64 0)))
    (let r1 (call run_once l (const i64 0) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (call assert_eq_i64 r1 (const i64 0))
    (call assert_eq_u64 (call log_len log) (const u64 1))
    (call assert_eq_u64 (call log_ev log (const u64 0)) (const u64 511))
    (let hnew (cast wrap i64 (call desc_status dreg)))
    (call assert_true (gt hnew (const i64 0)))
    (call assert_true (call loop_hook_valid l hnew))
    (let r2 (call run_once l (const i64 0) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (call assert_eq_i64 r2 (const i64 0))
    (call assert_eq_u64 (call log_len log) (const u64 3))
    (call assert_eq_u64 (call log_ev log (const u64 1)) (const u64 511))
    (call assert_eq_u64 (call log_ev log (const u64 2)) (const u64 512))
    (call assert_true (call loop_hook_unregister l hreg))
    (call assert_true (call loop_hook_unregister l hnew))
    ;; Unregistering a later hook inside prepare skips it in this phase.
    (call log_reset log)
    (let dkill (call desc_new log (const u64 521) l (const u64 2) (const u64 0) (const u64 0)))
    (let dvictim (call desc_new log (const u64 522) l (const u64 0) (const u64 0) (const u64 0)))
    (let hkill (call reg l (call hook_prepare) dkill))
    (let hvictim (call reg l (call hook_prepare) dvictim))
    (call assert_true (gt hkill (const i64 0)))
    (call assert_true (gt hvictim (const i64 0)))
    (call desc_set_target dkill (cast wrap u64 hvictim))
    (let r3 (call run_once l (const i64 0) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (call assert_eq_i64 r3 (const i64 0))
    (call assert_eq_u64 (call log_len log) (const u64 1))
    (call assert_eq_u64 (call log_ev log (const u64 0)) (const u64 521))
    (call assert_eq_u64 (call desc_status dkill) (const u64 1))
    (call assert_false (call loop_hook_valid l hvictim))
    (call assert_false (call loop_hook_unregister l hvictim))
    (call assert_true (call loop_hook_unregister l hkill))
    ;; A hook may unregister itself while executing; it is skipped next time.
    (call log_reset log)
    (let dself (call desc_new log (const u64 523) l (const u64 2) (const u64 0) (const u64 0)))
    (let hself (call reg l (call hook_prepare) dself))
    (call assert_true (gt hself (const i64 0)))
    (call desc_set_target dself (cast wrap u64 hself))
    (let r4 (call run_once l (const i64 0) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (call assert_eq_i64 r4 (const i64 0))
    (call assert_eq_u64 (call log_len log) (const u64 1))
    (call assert_eq_u64 (call log_ev log (const u64 0)) (const u64 523))
    (call assert_eq_u64 (call desc_status dself) (const u64 1))
    (call assert_false (call loop_hook_valid l hself))
    (let r5 (call run_once l (const i64 0) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (call assert_eq_i64 r5 (const i64 0))
    (call assert_eq_u64 (call log_len log) (const u64 1))
    (call desc_free d3) (call desc_free d5) (call desc_free dnew)
    (call desc_free dreg) (call desc_free dkill) (call desc_free dvictim)
    (call desc_free dself)
    (bytes.free log)
    (call loop_free l)
    (call emit_pass "reentrancy" req actual)
    (return (const unit)))

  (fn case_stop_hooks
    (params (req u32) (actual u32)) (ret unit) (effects io alloc abort)
    ;; Stop in prepare: poll/check are skipped.
    (let l1 (call loop_new_with_backend req))
    (call assert_true (gt l1 (const i64 0)))
    (let log1 (call log_new))
    (let dp1 (call desc_new log1 (const u64 601) l1 (const u64 1) (const u64 0) (const u64 0)))
    (let dc1 (call desc_new log1 (const u64 602) l1 (const u64 0) (const u64 0) (const u64 0)))
    (let hp1 (call reg l1 (call hook_prepare) dp1))
    (let hc1 (call reg l1 (call hook_check) dc1))
    (call assert_true (gt hp1 (const i64 0)))
    (call assert_true (gt hc1 (const i64 0)))
    (let t0 (call monotonic_ns))
    (let r0 (call run_once l1 (const i64 10000) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (let el0 (call elapsed_ns t0))
    (call assert_eq_i64 r0 (const i64 0))
    (call assert_true (lt el0 (const u64 4000000000)))
    (call assert_true (call loop_stopped l1))
    (call assert_eq_u64 (call log_len log1) (const u64 1))
    (call assert_eq_u64 (call log_ev log1 (const u64 0)) (const u64 601))
    (let r0b (call run_once l1 (const i64 0) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (call assert_eq_i64 r0b (const i64 0))
    (call assert_eq_u64 (call log_len log1) (const u64 1))
    (call assert_eq_i64 (call reg l1 (call hook_prepare) dp1) (const i64 0))
    (call desc_free dp1) (call desc_free dc1)
    (bytes.free log1)
    (call loop_free l1)
    ;; Stop in idle: remaining idle hooks run, poll/check are skipped.
    (let l2 (call loop_new_with_backend req))
    (call assert_true (gt l2 (const i64 0)))
    (let log2 (call log_new))
    (let dp2 (call desc_new log2 (const u64 611) l2 (const u64 0) (const u64 0) (const u64 0)))
    (let di2a (call desc_new log2 (const u64 612) l2 (const u64 1) (const u64 0) (const u64 0)))
    (let di2b (call desc_new log2 (const u64 613) l2 (const u64 0) (const u64 0) (const u64 0)))
    (let dc2 (call desc_new log2 (const u64 614) l2 (const u64 0) (const u64 0) (const u64 0)))
    (call assert_true (gt (call reg l2 (call hook_prepare) dp2) (const i64 0)))
    (call assert_true (gt (call reg l2 (call hook_idle) di2a) (const i64 0)))
    (call assert_true (gt (call reg l2 (call hook_idle) di2b) (const i64 0)))
    (call assert_true (gt (call reg l2 (call hook_check) dc2) (const i64 0)))
    (let r1 (call run_once l2 (const i64 10000) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (call assert_eq_i64 r1 (const i64 0))
    (call assert_true (call loop_stopped l2))
    (call expect_log3 log2 (const u64 611) (const u64 612) (const u64 613))
    (call assert_eq_u64 (call log_len log2) (const u64 3))
    (call desc_free dp2) (call desc_free di2a) (call desc_free di2b) (call desc_free dc2)
    (bytes.free log2)
    (call loop_free l2)
    ;; Stop in check: check runs after poll and subsequent calls short-circuit.
    (let l3 (call loop_new_with_backend req))
    (call assert_true (gt l3 (const i64 0)))
    (let log3 (call log_new))
    (let dp3 (call desc_new log3 (const u64 621) l3 (const u64 0) (const u64 0) (const u64 0)))
    (let dc3 (call desc_new log3 (const u64 622) l3 (const u64 1) (const u64 0) (const u64 0)))
    (call assert_true (gt (call reg l3 (call hook_prepare) dp3) (const i64 0)))
    (call assert_true (gt (call reg l3 (call hook_check) dc3) (const i64 0)))
    (let r2 (call run_once l3 (const i64 0) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (call assert_eq_i64 r2 (const i64 0))
    (call assert_true (call loop_stopped l3))
    (call assert_eq_u64 (call log_len log3) (const u64 2))
    (call assert_eq_u64 (call log_ev log3 (const u64 0)) (const u64 621))
    (call assert_eq_u64 (call log_ev log3 (const u64 1)) (const u64 622))
    (let r2b (call run_once l3 (const i64 0) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (call assert_eq_i64 r2b (const i64 0))
    (call assert_eq_u64 (call log_len log3) (const u64 2))
    (call desc_free dp3) (call desc_free dc3)
    (bytes.free log3)
    (call loop_free l3)
    ;; run() polls with timeout_ms until a check hook stops it on the timer event.
    (let l4 (call loop_new_with_backend req))
    (call assert_true (gt l4 (const i64 0)))
    (let log4 (call log_new))
    (let dp4 (call desc_new log4 (const u64 631) l4 (const u64 0) (const u64 0) (const u64 0)))
    (let dc4 (call desc_new log4 (const u64 632) l4 (const u64 6) (const u64 0) (const u64 1)))
    (call assert_true (gt (call reg l4 (call hook_prepare) dp4) (const i64 0)))
    (call assert_true (gt (call reg l4 (call hook_check) dc4) (const i64 0)))
    (let tid4 (call timer_start l4 (const u64 20) (const u64 0)))
    (call assert_true (gt tid4 (const i64 0)))
    (let t4 (call monotonic_ns))
    (let r4 (call run l4 (const i64 10000) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (let el4 (call elapsed_ns t4))
    (call assert_eq_i64 r4 (const i64 1))
    (call assert_true (ge el4 (const u64 10000000)))
    (call assert_true (lt el4 (const u64 4000000000)))
    (call assert_true (call loop_stopped l4))
    (call assert_eq_i64 (call ready_count l4) (const i64 1))
    (call assert_eq_u64 (call ready_token l4 (const u64 0)) (cast wrap u64 tid4))
    (call assert_eq_u64 (call log_len log4) (const u64 2))
    (call assert_eq_u64 (call log_ev log4 (const u64 0)) (const u64 631))
    (call assert_eq_u64 (call log_ev log4 (const u64 1)) (const u64 632))
    (call desc_free dp4) (call desc_free dc4)
    (bytes.free log4)
    (call loop_free l4)
    (call emit_pass "stop_hooks" req actual)
    (return (const unit)))

  (fn case_wakeup_hooks
    (params (req u32) (actual u32)) (ret unit) (effects io alloc abort)
    (let l (call loop_new_with_backend req))
    (call assert_true (gt l (const i64 0)))
    (let log (call log_new))
    (let dp (call desc_new log (const u64 701) l (const u64 7) (const u64 0) (const u64 0)))
    (let dc (call desc_new log (const u64 702) l (const u64 0) (const u64 0) (const u64 0)))
    (call assert_true (gt (call reg l (call hook_prepare) dp) (const i64 0)))
    (call assert_true (gt (call reg l (call hook_check) dc) (const i64 0)))
    (let t0 (call monotonic_ns))
    (let r (call run_once l (const i64 10000) (fnref hook_cb) (fnref hook_cb) (fnref hook_cb)))
    (let el (call elapsed_ns t0))
    (call assert_eq_i64 r (const i64 0))
    (call assert_true (lt el (const u64 4000000000)))
    (call assert_eq_u64 (call log_len log) (const u64 2))
    (call assert_eq_u64 (call log_ev log (const u64 0)) (const u64 701))
    (call assert_eq_u64 (call log_ev log (const u64 1)) (const u64 702))
    (call desc_free dp) (call desc_free dc)
    (bytes.free log)
    (call loop_free l)
    (call emit_pass "wakeup_hooks" req actual)
    (return (const unit)))

  (fn run_suite
    (params (req u32)) (ret unit) (effects io alloc abort)
    (let l (call loop_new_with_backend req))
    (call assert_true (gt l (const i64 0)))
    (let actual (call loop_backend l))
    (let fb (call loop_fallback_error l))
    (call assert_eq_u32 (call loop_provider_requested l) req)
    (call assert_true (or (eq actual (const u32 1)) (eq actual (const u32 3))))
    (if (and (eq req (const u32 3)) (ne actual (const u32 3)))
      (do
        (call assert_true (gt fb (const i64 0)))
        (call println_string
          (str.concat "LOOP_HOOKS_SKIP io_uring fallback_errno="
            (str.from_i64 fb))))
      (do))
    (call println_string
      (str.concat "LOOP_HOOKS_BACKEND provider="
        (str.concat (str.from_u64 (cast wrap u64 req))
          (str.concat " actual="
            (str.concat (str.from_u64 (cast wrap u64 actual))
              (str.concat " fallback_errno=" (str.from_i64 fb)))))))
    (call loop_free l)
    (call case_prepare_check_order req actual)
    (call case_idle_nonblocking req actual)
    (call case_idle_skipped_by_timer req actual)
    (call case_idle_skipped_by_ready req actual)
    (call case_timeout_wait req actual)
    (call case_unregister_queries req actual)
    (call case_reentrancy req actual)
    (call case_stop_hooks req actual)
    (call case_wakeup_hooks req actual)
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let fd0 (call count_fds))
__SUITE_BODY__
    (let fd1 (call count_fds))
    (call assert_eq_u64 fd1 fd0)
    (call emit_pass "fd_leak" (const u32 0) (const u32 0))
    (call println_string "LOOP_HOOKS_OK")
    (return (const u32 0))))
'''
    return source.replace("__SUITE_BODY__", suite_body)


def build_sources(tmp):
    built = {}
    for which in ("epoll", "uring"):
        src = tmp / f"anio_loop_hooks_smoke_{which}.anl"
        src.write_text(make_source(which), encoding="utf-8")
        exe = tmp / f"anio_loop_hooks_smoke_{which}"
        built[which] = (src, exe)
    return built


def build_native(built, env, label):
    for which in ("epoll", "uring"):
        src, exe = built[which]
        build = subprocess.run(
            [str(ANLANG), "build", str(src), "-o", str(exe)],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean(f"{label} {which} native build", build)
        if not exe.exists():
            fail(f"{label} {which} native build did not produce executable")


def run_pair(built, env, label):
    interp_parts = []
    native_parts = []
    for which in ("epoll", "uring"):
        src, exe = built[which]
        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean(f"{label} {which} interpreter", interp)
        iout = normalize_output(interp.stdout)
        if b"LOOP_HOOKS_OK" not in iout:
            fail(f"{label} {which} interpreter missing LOOP_HOOKS_OK",
                 iout + interp.stderr)
        native = subprocess.run(
            [str(exe)], cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean(f"{label} {which} native run", native)
        check_no_sanitizer(f"{label} {which} native run", native)
        nout = native.stdout
        if nout != iout:
            fail(
                f"{label} {which}: interpreter/native output mismatch",
                f"interpreter:\n{iout.decode('utf-8', 'replace')}\n"
                f"native:\n{nout.decode('utf-8', 'replace')}",
            )
        interp_parts.append(iout)
    iout = b"".join(interp_parts)
    return iout, built


def check_markers(text, label, disabled):
    if "LOOP_HOOKS_OK" not in text.splitlines():
        fail(f"{label}: missing LOOP_HOOKS_OK line", text)
    lines = text.splitlines()
    for casename in CASES:
        hits = [ln for ln in lines
                if ln.startswith(f"LOOP_HOOKS_PASS case={casename} ")]
        if not hits:
            fail(f"{label}: missing LOOP_HOOKS_PASS case={casename}", text)
    backend_lines = [ln for ln in lines if ln.startswith("LOOP_HOOKS_BACKEND ")]
    if len(backend_lines) != 2:
        fail(f"{label}: expected 2 LOOP_HOOKS_BACKEND lines", text)
    epoll_line = [ln for ln in backend_lines if "provider=1 " in ln]
    uring_line = [ln for ln in backend_lines if "provider=3 " in ln]
    if not epoll_line or "actual=1 " not in epoll_line[0]:
        fail(f"{label}: epoll provider line missing actual=1", text)
    if not uring_line:
        fail(f"{label}: io_uring provider line missing", text)
    if disabled:
        if "actual=1 " not in uring_line[0]:
            fail(f"{label}: ANIO_IO_URING_DISABLE=1 did not fall back to epoll",
                 text)
        if "fallback_errno=38" not in uring_line[0]:
            fail(f"{label}: fallback errno is not ENOSYS (38)", text)
        if "LOOP_HOOKS_SKIP io_uring fallback_errno=38" not in lines:
            fail(f"{label}: missing explicit io_uring fallback skip line", text)
    else:
        actual = "3" if "actual=3 " in uring_line[0] else "1"
        if actual == "1":
            if "fallback_errno=0" in uring_line[0]:
                fail(f"{label}: epoll fallback without recorded errno", text)
            if "LOOP_HOOKS_SKIP io_uring fallback_errno=" not in text:
                fail(f"{label}: unannounced io_uring fallback", text)


def sanitizer_pass(exe, env, label):
    libasan = next(
        (p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                     "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
         if Path(p).exists()),
        None,
    )
    if not libasan:
        print(f"{label} sanitizer check: libasan not found (skipped)")
        return
    san_env = dict(env)
    san_env["LD_PRELOAD"] = libasan
    san_env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=0"
    san = subprocess.run(
        [str(exe)], cwd=str(REPO), env=san_env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean(f"{label} native asan run", san)
    check_no_sanitizer(f"{label} native asan run", san)
    if b"LOOP_HOOKS_OK" not in san.stdout:
        fail(f"{label} native asan output missing LOOP_HOOKS_OK",
             san.stdout + san.stderr)
    print(f"{label} sanitizer check: ASan/LSan clean")


def main():
    if not ANLANG.is_file():
        fail(f"anlangc not found at {ANLANG}; set ANLANG_ROOT")
    if not ANIO.is_file():
        fail(f"anio module missing at {ANIO}")
    env = base_env()
    disabled_env = dict(env)
    disabled_env["ANIO_IO_URING_DISABLE"] = "1"
    with tempfile.TemporaryDirectory(prefix="anio_loop_hooks_") as td:
        tmp = Path(td)
        built = build_sources(tmp)
        build_native(built, env, "default")
        default_out, _ = run_pair(built, env, "default")
        default_text = default_out.decode("utf-8", "replace")
        check_markers(default_text, "default", disabled=False)
        disabled_out, _ = run_pair(built, disabled_env, "uring_disabled")
        disabled_text = disabled_out.decode("utf-8", "replace")
        check_markers(disabled_text, "uring_disabled", disabled=True)
        print("default output (interpreter == native):")
        sys.stdout.write(default_text)
        if not default_text.endswith("\n"):
            print()
        print("ANIO_IO_URING_DISABLE=1 output (interpreter == native):")
        sys.stdout.write(disabled_text)
        if not disabled_text.endswith("\n"):
            print()
        for which in ("epoll", "uring"):
            exe = built[which][1]
            sanitizer_pass(exe, env, f"default/{which}")
            sanitizer_pass(exe, disabled_env, f"uring_disabled/{which}")
    print("anio loop hooks smoke ok")


if __name__ == "__main__":
    main()
