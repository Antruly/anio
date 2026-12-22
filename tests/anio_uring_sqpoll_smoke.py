#!/usr/bin/env python3
"""Smoke-test the pure-AnLang io_uring SQPOLL/SINGLE_ISSUER/taskrun slice.

Covers, in interpreter and native modes with identical output:
- option parsing: feature-bit constants (8 SQPOLL, 64 SINGLE_ISSUER, 128
  deferred taskrun), valid mask/invalid-bit rejection, batch defaults/clamps,
  `ANIO_IO_URING_OPT_DISABLE` env mask, and `ANIO_IO_URING_SQPOLL_IDLE`;
- capability detection: per-bit `io_uring_opt_capability_error` results
  consistent with `io_uring_opt_capabilities` and truthful SKIP lines when a
  kernel/container rejects SQPOLL/SINGLE_ISSUER/deferred taskrun;
- fallback path on restricted kernels: SQPOLL/SINGLE_ISSUER/deferred taskrun
  setup rejections (simulated EPERM/ENOSYS/EINVAL via the diagnostic
  `ANIO_IO_URING_*_FORCE_ERRNO` switches, plus real kernel rejection of the
  SQPOLL+deferred-taskrun combination where present) record errno/count via
  `loop_opt_fallback_count/error` and the per-option error queries and keep
  the io_uring loop on the standard userspace submit path instead of failing
  loop creation;
- submit/completion correctness on epoll (including explicit epoll fallback
  with recorded provider errno/reason) and io_uring loops (timers, pipe
  readiness, op begin/finish/cancel, submit_nop/flush/wait);
- interpreter + native parity with raw `SQPOLL_CAP` / `SQPOLL_PASS` markers
  and `/proc/self/fd` leak checks per case.

Run from the repository root:
    python3 tests/anio_uring_sqpoll_smoke.py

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
ANIO_PIPE = REPO / "src" / "anio_pipe.anl"


def _default_anlang_root():
    for candidate in (Path.home() / "AnLangCode", REPO.parent / "AnLangCode"):
        if (candidate / "build" / "anlangc").is_file():
            return candidate
    return Path.home() / "AnLangCode"


ANLANG_ROOT = Path(os.environ.get("ANLANG_ROOT", str(_default_anlang_root())))
ANLANG = ANLANG_ROOT / "build" / "anlangc"
STDLIB = ANLANG_ROOT / "anlang" / "lib"

CASES = (
    "options",
    "capability",
    "epoll",
    "sqpoll",
    "single_issuer",
    "defer_taskrun",
    "combo",
    "forced_sqpoll",
    "forced_single",
    "forced_defer",
    "fallback",
)

FEATURE_NAMES = (
    ("batch", 1),
    ("files", 2),
    ("buffers", 4),
    ("sqpoll", 8),
    ("multishot_accept", 16),
    ("multishot_recv", 32),
    ("single_issuer", 64),
    ("defer_taskrun", 128),
)

ENV_KEYS = (
    "ANIO_BACKEND",
    "ANIO_IO_URING_DISABLE",
    "ANIO_IO_URING_OPT_DISABLE",
    "ANIO_IO_URING_PBUF_LEGACY",
    "ANIO_IO_URING_SQPOLL_IDLE",
    "ANIO_IO_URING_SQPOLL_FORCE_ERRNO",
    "ANIO_IO_URING_SINGLE_ISSUER_FORCE_ERRNO",
    "ANIO_IO_URING_DEFER_TASKRUN_FORCE_ERRNO",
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
    for key in ENV_KEYS:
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


def make_functional_source():
    source = f'''(anl 1
  (module anio_uring_sqpoll_smoke)
  (import "{ANIO}"
    (only loop_new_with_backend loop_new_uring_opts loop_free loop_backend
          loop_fallback_error loop_fallback_reason loop_provider_requested
          loop_opt_features loop_batch_size
          loop_sqpoll_active loop_single_issuer loop_defer_taskrun
          loop_opt_fallback_count loop_opt_fallback_error
          loop_sqpoll_fallback_error loop_single_issuer_fallback_error
          loop_defer_taskrun_fallback_error
          uring_sqpoll_active
          uring_opt_sqpoll uring_opt_single_issuer uring_opt_defer_taskrun
          uring_opt_all
          io_uring_opt_capabilities io_uring_opt_capability_error
          poll ready_count ready_token ready_events
          timer_start timer_count
          op_begin op_finish op_cancel op_state
          completion_count completion_result completion_error clear_completions
          err_timeout add_fd remove_fd event_read event_timer
          submit_nop uring_flush))
  (import "{ANIO_PIPE}"
    (only (create pipe_create) (read_fd pipe_read_fd) (write_fd pipe_write_fd)
          (read pipe_read) (write pipe_write) (close_pair pipe_close_pair)))
  (import "std/os.anl" (only (errno os_errno)))
  (import "std/errno.anl" (only eperm enosys einval eopnotsupp))
  (import "std/env.anl" (only (get env_get) (set env_set)))
  (import "std/fs.anl" (only list_dir))
  (import "std/string.anl" (only println_string line_count))
  (import "std/io.anl" (only println_i64 println_u64 println_u32))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32
          assert_eq_string))

  (fn count_fds
    (params) (ret u64) (effects io alloc)
    (return (call line_count (call list_dir "/proc/self/fd"))))

  (fn wait_op
    (params (loop i64) (op i64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (eq (call op_state loop op) (const u32 1))
                (lt tries (const u64 100))) (do
      (let p (call poll loop (const i64 20)))
      (set tries (add tries (const u64 1)))))
    (call assert_true (ne (call op_state loop op) (const u32 1)))
    (return (const unit)))

  (fn cap_line
    (params (name string) (bit u32)) (ret i64) (effects io alloc abort)
    (let err (call io_uring_opt_capability_error bit))
    (let ok (eq err (const i64 0)))
    (let line "SQPOLL_CAP name=")
    (set line (str.concat line name))
    (set line (str.concat line " supported="))
    (if ok
      (do (set line (str.concat line "true")))
      (do (set line (str.concat line "false"))))
    (set line (str.concat line " errno="))
    (set line (str.concat line (str.from_i64 err)))
    (call println_string line)
    (if (not ok)
      (do
        (let skip "SQPOLL_SKIP name=")
        (set skip (str.concat skip name))
        (set skip (str.concat skip " errno="))
        (set skip (str.concat skip (str.from_i64 err)))
        (call println_string skip))
      (do))
    (return err))

  (fn shared_scenario
    (params (loop i64) (expected u32) (label string))
    (ret unit) (effects io alloc abort)
    (call assert_eq_u32 (call loop_backend loop) expected)
    (let tid (call timer_start loop (const u64 5) (const u64 0)))
    (call assert_true (gt tid (const i64 0)))
    (call assert_eq_i64 (call timer_count loop) (const i64 1))
    (let p1 (call poll loop (const i64 1000)))
    (call assert_eq_i64 p1 (const i64 1))
    (call assert_eq_u64 (call ready_token loop (const u64 0))
                        (cast wrap u64 tid))
    (call assert_eq_u32 (call ready_events loop (const u64 0))
                        (call event_timer))
    (call assert_eq_i64 (call timer_count loop) (const i64 0))
    (let op1 (call op_begin loop (const u32 77) (const u64 123)
                           (const i64 0)))
    (call assert_true (gt op1 (const i64 0)))
    (call assert_true (call op_finish loop op1 (const i64 42)
                              (const i64 3)))
    (call assert_eq_u32 (call op_state loop op1) (const u32 2))
    (call assert_eq_i64 (call completion_result loop (const u64 0))
                        (const i64 42))
    (call assert_eq_i64 (call completion_error loop (const u64 0))
                        (const i64 3))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let op2 (call op_begin loop (const u32 78) (const u64 124)
                           (const i64 0)))
    (call assert_true (call op_cancel loop op2))
    (call assert_eq_u32 (call op_state loop op2) (const u32 3))
    (let pair (call pipe_create))
    (call assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (call assert_true (call add_fd loop rfd (call event_read)
                           (const u64 9)))
    (call assert_eq_i64 (call pipe_write wfd "sq-data") (const i64 7))
    (let got (const bool false))
    (let tries (const u64 0))
    (while (and (not got) (lt tries (const u64 30))) (do
      (let pr (call poll loop (const i64 20)))
      (let ri (const u64 0))
      (while (lt ri (cast wrap u64 (call ready_count loop))) (do
        (if (eq (call ready_token loop ri) (const u64 9))
          (do (set got (const bool true)))
          (do))
        (set ri (add ri (const u64 1)))))
      (set tries (add tries (const u64 1)))))
    (call assert_true got)
    (call assert_eq_string (call pipe_read rfd (const u64 64)) "sq-data")
    (call assert_true (call remove_fd loop rfd))
    (call pipe_close_pair pair)
    (call println_string label)
    (return (const unit)))

  (fn nop_roundtrip
    (params (loop i64) (token u64)) (ret unit) (effects io alloc abort)
    (let op (call submit_nop loop token (const i64 5000)))
    (call assert_true (gt op (const i64 0)))
    (let fl (call uring_flush loop))
    (call assert_true (ge fl (const i64 0)))
    (call wait_op loop op)
    (let cc (call clear_completions loop))
    (call assert_true (ge cc (const u64 1)))
    (return (const unit)))

  (fn pass_case
    (params (case_name string)) (ret unit) (effects io alloc)
    (call println_string (str.concat "SQPOLL_PASS case=" case_name))
    (return (const unit)))

  (fn skip_case
    (params (case_name string) (why i64)) (ret unit) (effects io alloc)
    (let line "SQPOLL_RESULT case=")
    (set line (str.concat line case_name))
    (set line (str.concat line " status=SKIP errno="))
    (set line (str.concat line (str.from_i64 why)))
    (call println_string line)
    (return (const unit)))

  (fn test_options
    (params) (ret unit) (effects io alloc abort)
    (call assert_eq_u32 (call uring_opt_sqpoll) (const u32 8))
    (call assert_eq_u32 (call uring_opt_single_issuer) (const u32 64))
    (call assert_eq_u32 (call uring_opt_defer_taskrun) (const u32 128))
    (call assert_eq_u32 (call uring_opt_all) (const u32 255))
    (let bad1 (call loop_new_uring_opts (const u32 256) (const u32 8)))
    (call assert_eq_i64 bad1 (const i64 0))
    (call assert_eq_i64 (call os_errno) (call einval))
    (let bad2 (call loop_new_uring_opts (const u32 512) (const u32 8)))
    (call assert_eq_i64 bad2 (const i64 0))
    (call assert_eq_i64 (call os_errno) (call einval))
    (call assert_eq_i64 (call io_uring_opt_capability_error (const u32 0))
                        (call einval))
    (call assert_eq_i64 (call io_uring_opt_capability_error (const u32 3))
                        (call einval))
    (call assert_eq_i64 (call io_uring_opt_capability_error (const u32 256))
                        (call einval))
    (call assert_eq_i64 (call io_uring_opt_capability_error (const u32 255))
                        (call einval))
    (let l0 (call loop_new_uring_opts (const u32 0) (const u32 0)))
    (call assert_true (gt l0 (const i64 0)))
    (if (eq (call loop_backend l0) (const u32 3))
      (do
        (call assert_eq_u32 (call loop_opt_features l0) (const u32 1))
        (call assert_eq_u32 (call loop_batch_size l0) (const u32 32)))
      (do
        (call assert_eq_u32 (call loop_opt_features l0) (const u32 0))
        (call assert_eq_u32 (call loop_batch_size l0) (const u32 0))))
    (call loop_free l0)
    (let l1 (call loop_new_uring_opts (const u32 1) (const u32 200)))
    (call assert_true (gt l1 (const i64 0)))
    (if (eq (call loop_backend l1) (const u32 3))
      (do (call assert_eq_u32 (call loop_batch_size l1) (const u32 64)))
      (do (call assert_eq_u32 (call loop_batch_size l1) (const u32 0))))
    (call loop_free l1)
    (call pass_case "options")
    (return (const unit)))

  (fn test_capability
    (params) (ret unit) (effects io alloc abort)
    (let caps (call io_uring_opt_capabilities))
    (call println_string (str.concat "SQPOLL_CAPS mask=" (str.from_u64 caps)))
    (let e1 (call cap_line "batch" (const u32 1)))
    (let e2 (call cap_line "files" (const u32 2)))
    (let e4 (call cap_line "buffers" (const u32 4)))
    (let e8 (call cap_line "sqpoll" (const u32 8)))
    (let e16 (call cap_line "multishot_accept" (const u32 16)))
    (let e32 (call cap_line "multishot_recv" (const u32 32)))
    (let e64 (call cap_line "single_issuer" (const u32 64)))
    (let e128 (call cap_line "defer_taskrun" (const u32 128)))
    (if (eq e1 (const i64 0))
      (do (call assert_true (ne (band caps (const u64 1)) (const u64 0))))
      (do (call assert_eq_u64 (band caps (const u64 1)) (const u64 0))))
    (if (eq e8 (const i64 0))
      (do (call assert_true (ne (band caps (const u64 8)) (const u64 0))))
      (do (call assert_eq_u64 (band caps (const u64 8)) (const u64 0))))
    (if (eq e64 (const i64 0))
      (do (call assert_true (ne (band caps (const u64 64)) (const u64 0))))
      (do (call assert_eq_u64 (band caps (const u64 64)) (const u64 0))))
    (if (eq e128 (const i64 0))
      (do (call assert_true (ne (band caps (const u64 128)) (const u64 0))))
      (do (call assert_eq_u64 (band caps (const u64 128)) (const u64 0))))
    (call assert_false (call loop_sqpoll_active (const i64 0)))
    (call assert_false (call loop_single_issuer (const i64 0)))
    (call assert_false (call loop_defer_taskrun (const i64 0)))
    (call assert_eq_u64 (call loop_opt_fallback_count (const i64 0))
                        (const u64 0))
    (call assert_eq_i64 (call loop_opt_fallback_error (const i64 0))
                        (const i64 0))
    (call pass_case "capability")
    (return (const unit)))

  (fn test_epoll
    (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_with_backend (const u32 1)))
    (call assert_true (gt l (const i64 0)))
    (call shared_scenario l (const u32 1) "EPOLL_SHARED_PASS")
    (call assert_eq_u32 (call loop_opt_features l) (const u32 0))
    (call assert_eq_u32 (call loop_batch_size l) (const u32 0))
    (call assert_false (call loop_sqpoll_active l))
    (call assert_false (call uring_sqpoll_active l))
    (call assert_false (call loop_single_issuer l))
    (call assert_false (call loop_defer_taskrun l))
    (call assert_eq_u64 (call loop_opt_fallback_count l) (const u64 0))
    (call assert_eq_i64 (call loop_opt_fallback_error l) (const i64 0))
    (call assert_eq_i64 (call loop_sqpoll_fallback_error l) (const i64 0))
    (call assert_eq_i64 (call loop_single_issuer_fallback_error l)
                        (const i64 0))
    (call assert_eq_i64 (call loop_defer_taskrun_fallback_error l)
                        (const i64 0))
    (call assert_eq_i64 (call submit_nop l (const u64 1) (const i64 100))
                        (const i64 -1))
    (call assert_eq_i64 (call os_errno) (call enosys))
    (call loop_free l)
    (call assert_false (call loop_sqpoll_active l))
    (call assert_false (call loop_single_issuer l))
    (call assert_false (call loop_defer_taskrun l))
    (call assert_eq_u64 (call loop_opt_fallback_count l) (const u64 0))
    (call assert_eq_i64 (call loop_opt_fallback_error l) (const i64 0))
    (call pass_case "epoll")
    (return (const unit)))

  (fn test_sqpoll
    (params) (ret unit) (effects io alloc abort)
    (let cap (call cap_line "sqpoll_loop" (const u32 8)))
    (if (ne cap (const i64 0))
      (do
        (call skip_case "sqpoll" cap)
        (return (const unit)))
      (do))
    (let s0 (call env_set "ANIO_IO_URING_SQPOLL_IDLE" "250"))
    (call assert_true s0)
    (let l (call loop_new_uring_opts (const u32 9) (const u32 8)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (call assert_eq_u32 (call loop_opt_features l) (const u32 9))
    (call assert_true (call loop_sqpoll_active l))
    (call assert_true (call uring_sqpoll_active l))
    (call assert_false (call loop_single_issuer l))
    (call assert_false (call loop_defer_taskrun l))
    (call assert_eq_u64 (call loop_opt_fallback_count l) (const u64 0))
    (call assert_eq_i64 (call loop_opt_fallback_error l) (const i64 0))
    (call assert_eq_i64 (call loop_sqpoll_fallback_error l) (const i64 0))
    (call shared_scenario l (const u32 3) "SQPOLL_SHARED_PASS")
    (call nop_roundtrip l (const u64 811))
    (call nop_roundtrip l (const u64 812))
    (call loop_free l)
    (let s1 (call env_set "ANIO_IO_URING_SQPOLL_IDLE" "0"))
    (call pass_case "sqpoll")
    (return (const unit)))

  (fn test_single_issuer
    (params) (ret unit) (effects io alloc abort)
    (let cap (call cap_line "single_issuer_loop" (const u32 64)))
    (if (ne cap (const i64 0))
      (do
        (call skip_case "single_issuer" cap)
        (return (const unit)))
      (do))
    (let l (call loop_new_uring_opts (const u32 65) (const u32 8)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (call assert_eq_u32 (call loop_opt_features l) (const u32 65))
    (call assert_true (call loop_single_issuer l))
    (call assert_false (call loop_sqpoll_active l))
    (call assert_false (call loop_defer_taskrun l))
    (call assert_eq_u64 (call loop_opt_fallback_count l) (const u64 0))
    (call assert_eq_i64 (call loop_single_issuer_fallback_error l)
                        (const i64 0))
    (call shared_scenario l (const u32 3) "SINGLE_SHARED_PASS")
    (call nop_roundtrip l (const u64 821))
    (call loop_free l)
    (call pass_case "single_issuer")
    (return (const unit)))

  (fn test_defer_taskrun
    (params) (ret unit) (effects io alloc abort)
    (let cap (call cap_line "defer_taskrun_loop" (const u32 128)))
    (if (ne cap (const i64 0))
      (do
        (call skip_case "defer_taskrun" cap)
        (return (const unit)))
      (do))
    (let l (call loop_new_uring_opts (const u32 129) (const u32 8)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (call assert_eq_u32 (call loop_opt_features l) (const u32 129))
    (call assert_true (call loop_single_issuer l))
    (call assert_true (call loop_defer_taskrun l))
    (call assert_false (call loop_sqpoll_active l))
    (call assert_eq_u64 (call loop_opt_fallback_count l) (const u64 0))
    (call assert_eq_i64 (call loop_defer_taskrun_fallback_error l)
                        (const i64 0))
    (call shared_scenario l (const u32 3) "DEFER_SHARED_PASS")
    (call nop_roundtrip l (const u64 831))
    (call loop_free l)
    (call pass_case "defer_taskrun")
    (return (const unit)))

  (fn test_combo
    (params) (ret unit) (effects io alloc abort)
    (let ebase (call io_uring_opt_capability_error (const u32 1)))
    (if (ne ebase (const i64 0))
      (do
        (call skip_case "combo" ebase)
        (return (const unit)))
      (do))
    (let l (call loop_new_uring_opts (const u32 201) (const u32 16)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (let count (call loop_opt_fallback_count l))
    (let ferr (call loop_opt_fallback_error l))
    (let line "SQPOLL_COMBO case=combo features=")
    (set line (str.concat line
                (str.from_u64 (cast wrap u64 (call loop_opt_features l)))))
    (set line (str.concat line " fallback_count="))
    (set line (str.concat line (str.from_u64 count)))
    (set line (str.concat line " fallback_errno="))
    (set line (str.concat line (str.from_i64 ferr)))
    (set line (str.concat line " sqpoll="))
    (if (call loop_sqpoll_active l)
      (do (set line (str.concat line "true")))
      (do (set line (str.concat line "false"))))
    (set line (str.concat line " single_issuer="))
    (if (call loop_single_issuer l)
      (do (set line (str.concat line "true")))
      (do (set line (str.concat line "false"))))
    (set line (str.concat line " defer_taskrun="))
    (if (call loop_defer_taskrun l)
      (do (set line (str.concat line "true")))
      (do (set line (str.concat line "false"))))
    (call println_string line)
    (if (gt count (const u64 0))
      (do
        (call assert_true (gt ferr (const i64 0)))
        (call assert_true (or (eq ferr (call eperm))
                              (or (eq ferr (call enosys))
                                  (eq ferr (call einval)))))
        (call assert_false (call loop_sqpoll_active l))
        (call assert_true (gt (call loop_sqpoll_fallback_error l)
                              (const i64 0))))
      (do
        (call assert_true (call loop_sqpoll_active l))
        (call assert_true (call loop_single_issuer l))
        (call assert_true (call loop_defer_taskrun l))
        (call assert_eq_u32 (call loop_opt_features l) (const u32 201))))
    (call shared_scenario l (const u32 3) "COMBO_SHARED_PASS")
    (call nop_roundtrip l (const u64 841))
    (call loop_free l)
    (call pass_case "combo")
    (return (const unit)))

  (fn test_forced_sqpoll
    (params) (ret unit) (effects io alloc abort)
    (let ebase (call io_uring_opt_capability_error (const u32 1)))
    (if (ne ebase (const i64 0))
      (do
        (call skip_case "forced_sqpoll" ebase)
        (return (const unit)))
      (do))
    (let s0 (call env_set "ANIO_IO_URING_SQPOLL_FORCE_ERRNO" "1"))
    (call assert_true s0)
    (call assert_eq_i64 (call io_uring_opt_capability_error (const u32 8))
                        (call eperm))
    (let l (call loop_new_uring_opts (const u32 9) (const u32 8)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (call assert_eq_u32 (call loop_opt_features l) (const u32 1))
    (call assert_false (call loop_sqpoll_active l))
    (call assert_false (call uring_sqpoll_active l))
    (call assert_false (call loop_single_issuer l))
    (call assert_false (call loop_defer_taskrun l))
    (call assert_eq_u64 (call loop_opt_fallback_count l) (const u64 1))
    (call assert_eq_i64 (call loop_opt_fallback_error l) (call eperm))
    (call assert_eq_i64 (call loop_sqpoll_fallback_error l) (call eperm))
    (call assert_eq_i64 (call loop_single_issuer_fallback_error l)
                        (const i64 0))
    (call assert_eq_i64 (call loop_defer_taskrun_fallback_error l)
                        (const i64 0))
    (call shared_scenario l (const u32 3) "FORCED_SQ_SHARED_PASS")
    (call nop_roundtrip l (const u64 851))
    (call loop_free l)
    (let s1 (call env_set "ANIO_IO_URING_SQPOLL_FORCE_ERRNO" "0"))
    (call assert_true s1)
    (call pass_case "forced_sqpoll")
    (return (const unit)))

  (fn test_forced_single
    (params) (ret unit) (effects io alloc abort)
    (let ebase (call io_uring_opt_capability_error (const u32 1)))
    (if (ne ebase (const i64 0))
      (do
        (call skip_case "forced_single" ebase)
        (return (const unit)))
      (do))
    (let s0 (call env_set "ANIO_IO_URING_SINGLE_ISSUER_FORCE_ERRNO" "22"))
    (call assert_true s0)
    (call assert_eq_i64 (call io_uring_opt_capability_error (const u32 64))
                        (call einval))
    (let l (call loop_new_uring_opts (const u32 65) (const u32 8)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (call assert_eq_u32 (call loop_opt_features l) (const u32 1))
    (call assert_false (call loop_single_issuer l))
    (call assert_false (call loop_defer_taskrun l))
    (call assert_false (call loop_sqpoll_active l))
    (call assert_eq_u64 (call loop_opt_fallback_count l) (const u64 1))
    (call assert_eq_i64 (call loop_opt_fallback_error l) (call einval))
    (call assert_eq_i64 (call loop_single_issuer_fallback_error l)
                        (call einval))
    (call assert_eq_i64 (call loop_sqpoll_fallback_error l) (const i64 0))
    (call shared_scenario l (const u32 3) "FORCED_SINGLE_SHARED_PASS")
    (call nop_roundtrip l (const u64 861))
    (call loop_free l)
    (let s1 (call env_set "ANIO_IO_URING_SINGLE_ISSUER_FORCE_ERRNO" "0"))
    (call assert_true s1)
    (call pass_case "forced_single")
    (return (const unit)))

  (fn test_forced_defer
    (params) (ret unit) (effects io alloc abort)
    (let ebase (call io_uring_opt_capability_error (const u32 1)))
    (if (ne ebase (const i64 0))
      (do
        (call skip_case "forced_defer" ebase)
        (return (const unit)))
      (do))
    (let esi (call io_uring_opt_capability_error (const u32 64)))
    (if (ne esi (const i64 0))
      (do
        (call skip_case "forced_defer" esi)
        (return (const unit)))
      (do))
    (let s0 (call env_set "ANIO_IO_URING_DEFER_TASKRUN_FORCE_ERRNO" "38"))
    (call assert_true s0)
    (call assert_eq_i64 (call io_uring_opt_capability_error (const u32 128))
                        (call enosys))
    (let l (call loop_new_uring_opts (const u32 129) (const u32 8)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (call assert_eq_u32 (call loop_opt_features l) (const u32 1))
    (call assert_true (call loop_single_issuer l))
    (call assert_false (call loop_defer_taskrun l))
    (call assert_false (call loop_sqpoll_active l))
    (call assert_eq_u64 (call loop_opt_fallback_count l) (const u64 1))
    (call assert_eq_i64 (call loop_opt_fallback_error l) (call enosys))
    (call assert_eq_i64 (call loop_defer_taskrun_fallback_error l)
                        (call enosys))
    (call assert_eq_i64 (call loop_single_issuer_fallback_error l)
                        (const i64 0))
    (call shared_scenario l (const u32 3) "FORCED_DEFER_SHARED_PASS")
    (call nop_roundtrip l (const u64 871))
    (call loop_free l)
    (let s1 (call env_set "ANIO_IO_URING_DEFER_TASKRUN_FORCE_ERRNO" "0"))
    (call assert_true s1)
    (call pass_case "forced_defer")
    (return (const unit)))

  (fn test_fallback
    (params) (ret unit) (effects io alloc abort)
    (let s0 (call env_set "ANIO_IO_URING_DISABLE" "1"))
    (call assert_true s0)
    (call assert_eq_i64 (call io_uring_opt_capability_error (const u32 8))
                        (call enosys))
    (let l (call loop_new_uring_opts (const u32 255) (const u32 8)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 1))
    (call assert_eq_u32 (call loop_provider_requested l) (const u32 3))
    (call assert_eq_i64 (call loop_fallback_error l) (call enosys))
    (call assert_eq_u32 (call loop_fallback_reason l) (const u32 1))
    (call assert_eq_u32 (call loop_opt_features l) (const u32 0))
    (call assert_eq_u32 (call loop_batch_size l) (const u32 0))
    (call assert_false (call loop_sqpoll_active l))
    (call assert_false (call loop_single_issuer l))
    (call assert_false (call loop_defer_taskrun l))
    (call assert_eq_u64 (call loop_opt_fallback_count l) (const u64 0))
    (call assert_eq_i64 (call loop_opt_fallback_error l) (const i64 0))
    (call shared_scenario l (const u32 1) "FALLBACK_SHARED_PASS")
    (call assert_eq_i64 (call submit_nop l (const u64 1) (const i64 100))
                        (const i64 -1))
    (call assert_eq_i64 (call os_errno) (call enosys))
    (call loop_free l)
    (let s1 (call env_set "ANIO_IO_URING_DISABLE" "0"))
    (call assert_true s1)
    (let s2 (call env_set "ANIO_IO_URING_OPT_DISABLE" "64"))
    (call assert_true s2)
    (call assert_eq_i64 (call io_uring_opt_capability_error (const u32 64))
                        (call eopnotsupp))
    (let l2 (call loop_new_uring_opts (const u32 65) (const u32 8)))
    (call assert_true (gt l2 (const i64 0)))
    (call assert_eq_u32 (call loop_backend l2) (const u32 1))
    (call assert_eq_u32 (call loop_provider_requested l2) (const u32 3))
    (call assert_eq_i64 (call loop_fallback_error l2) (call eopnotsupp))
    (call assert_eq_u32 (call loop_fallback_reason l2) (const u32 10))
    (call assert_eq_u32 (call loop_opt_features l2) (const u32 0))
    (call assert_false (call loop_sqpoll_active l2))
    (call assert_false (call loop_single_issuer l2))
    (call loop_free l2)
    (let s3 (call env_set "ANIO_IO_URING_OPT_DISABLE" "all"))
    (call assert_true s3)
    (call assert_eq_u64 (call io_uring_opt_capabilities) (const u64 0))
    (let l3 (call loop_new_uring_opts (const u32 128) (const u32 8)))
    (call assert_true (gt l3 (const i64 0)))
    (call assert_eq_u32 (call loop_backend l3) (const u32 1))
    (call assert_eq_u32 (call loop_fallback_reason l3) (const u32 10))
    (call loop_free l3)
    (let s4 (call env_set "ANIO_IO_URING_OPT_DISABLE" "0"))
    (call assert_true s4)
    (call pass_case "fallback")
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc abort)
    (let which (call env_get "ANIO_SQPOLL_CASE"))
    (call println_string (str.concat "case=" which))
    (let fd0 (call count_fds))
    (if (str.eq which "options") (do (call test_options)) (do))
    (if (str.eq which "capability") (do (call test_capability)) (do))
    (if (str.eq which "epoll") (do (call test_epoll)) (do))
    (if (str.eq which "sqpoll") (do (call test_sqpoll)) (do))
    (if (str.eq which "single_issuer") (do (call test_single_issuer)) (do))
    (if (str.eq which "defer_taskrun") (do (call test_defer_taskrun)) (do))
    (if (str.eq which "combo") (do (call test_combo)) (do))
    (if (str.eq which "forced_sqpoll") (do (call test_forced_sqpoll)) (do))
    (if (str.eq which "forced_single") (do (call test_forced_single)) (do))
    (if (str.eq which "forced_defer") (do (call test_forced_defer)) (do))
    (if (str.eq which "fallback") (do (call test_fallback)) (do))
    (let fd1 (call count_fds))
    (call assert_eq_u64 fd1 fd0)
    (call println_string "fd leak check ok")
    (call println_string "anio uring sqpoll smoke ok")
    (return (const u32 0))))
'''
    return source


def run_functional(tmp):
    source = make_functional_source()
    src = tmp / "anio_uring_sqpoll_smoke.anl"
    src.write_text(source, encoding="utf-8")
    env = base_env()
    exe = tmp / "anio_uring_sqpoll_smoke"
    build = subprocess.run(
        [str(ANLANG), "build", str(src), "-o", str(exe)],
        cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean("native build", build)
    if not exe.exists():
        fail("native build did not produce executable")
    libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                    if Path(p).exists()), None)
    combined = []
    results = {}
    for case in CASES:
        case_env = dict(env)
        case_env["ANIO_SQPOLL_CASE"] = case
        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO), env=case_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean(f"interpreter/{case}", interp)
        iout = interp.stdout
        if iout.endswith(b"\n0\n"):
            iout = iout[:-2]
        elif iout == b"0\n":
            iout = b""
        for marker in (f"case={case}".encode(),
                       b"anio uring sqpoll smoke ok",
                       b"fd leak check ok"):
            if marker not in iout:
                fail(f"interpreter/{case} missing {marker.decode()}",
                     iout + interp.stderr)
        run_env = dict(case_env)
        if libasan:
            run_env["LD_PRELOAD"] = libasan
            run_env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=0"
        native = subprocess.run(
            [str(exe)], cwd=str(REPO), env=run_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean(f"native/{case}", native)
        check_no_sanitizer(f"native/{case}", native)
        nout = native.stdout
        if nout != iout:
            fail(f"interpreter/native output mismatch ({case})",
                 f"interpreter:\n{iout.decode('utf-8', 'replace')}\n"
                 f"native:\n{nout.decode('utf-8', 'replace')}")
        text = iout.decode("utf-8", "replace")
        combined.append(text + ("\n" if not text.endswith("\n") else ""))
        status = None
        for line in text.splitlines():
            if line.startswith("SQPOLL_RESULT "):
                parts = dict(p.split("=", 1) for p in line.split()[1:])
                status = parts.get("status")
        if status is None:
            if f"SQPOLL_PASS case={case}" in text:
                status = "PASS"
            else:
                fail(f"case {case} missing PASS/SKIP result marker", text)
        if status == "PASS":
            if f"SQPOLL_PASS case={case}" not in text:
                fail(f"case {case} PASS without raw SQPOLL_PASS marker", text)
        elif status == "SKIP":
            if f"SQPOLL_SKIP" not in text and "SKIP" not in text:
                fail(f"case {case} SKIP without raw SKIP marker", text)
            if f"SQPOLL_PASS case={case}" in text:
                fail(f"case {case} claimed PASS and SKIP", text)
        else:
            fail(f"case {case} unexpected status {status}", text)
        results[case] = status
    text = "".join(combined)
    caps = None
    for line in text.splitlines():
        if line.startswith("SQPOLL_CAPS mask="):
            caps = int(line.split("=", 1)[1])
    if caps is None:
        fail("missing SQPOLL_CAPS mask line", text)
    for case in ("options", "capability", "epoll", "fallback"):
        if results.get(case) != "PASS":
            fail(f"expected {case} to PASS; got {results.get(case)}", text)
    print("functional output (interpreter == native):")
    sys.stdout.write(text)
    if not text.endswith("\n"):
        print()
    return text


def check_capability_consistency(text, results):
    caps = None
    cap_errors = {}
    for line in text.splitlines():
        if line.startswith("SQPOLL_CAPS mask="):
            caps = int(line.split("=", 1)[1])
        if line.startswith("SQPOLL_CAP "):
            parts = dict(p.split("=", 1) for p in line.split()[1:])
            cap_errors[parts["name"]] = (parts["supported"] == "true",
                                         int(parts["errno"]))
    if caps is None:
        fail("missing SQPOLL_CAPS mask line", text)
    for name, bit in FEATURE_NAMES:
        supported, err = cap_errors.get(name, (False, -1))
        if name not in ("sqpoll_loop", "single_issuer_loop",
                        "defer_taskrun_loop"):
            if supported and (caps & bit) == 0:
                fail(f"capability {name} supported but bit {bit} missing", text)
            if not supported and (caps & bit) != 0:
                fail(f"capability {name} unsupported but bit {bit} set", text)
            if supported and err != 0:
                fail(f"capability {name} supported with errno {err}", text)
            if not supported and err <= 0:
                fail(f"capability {name} unsupported without positive errno: "
                     f"{err}", text)
    for name in ("sqpoll", "single_issuer", "defer_taskrun"):
        if results.get(name) == "PASS":
            if name not in cap_errors or not cap_errors[name][0]:
                fail(f"case {name} PASS but capability line missing/false",
                     text)
        if results.get(name) == "SKIP" and name in cap_errors:
            if cap_errors[name][0]:
                fail(f"case {name} SKIP but capability reported supported", text)


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path in (ANIO, ANIO_PIPE):
        if not path.exists():
            fail(f"anio module missing at {path}")
    with tempfile.TemporaryDirectory(prefix="anio-uring-sqpoll-") as td:
        tmp = Path(td)
        text = run_functional(tmp)
    results = {}
    for line in text.splitlines():
        if line.startswith("SQPOLL_RESULT "):
            parts = dict(p.split("=", 1) for p in line.split()[1:])
            results[parts["case"]] = parts["status"]
    for line in text.splitlines():
        if line.startswith("SQPOLL_PASS case="):
            name = line.split("case=", 1)[1].strip()
            results.setdefault(name, "PASS")
    check_capability_consistency(text, results)
    print("anio uring sqpoll smoke ok (interpreter + native parity, raw "
          "SQPOLL_CAP/SQPOLL_PASS markers)")


if __name__ == "__main__":
    main()
