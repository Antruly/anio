#!/usr/bin/env python3
"""Smoke-test the pure-AnLang io_uring fire-and-forget CQE_SKIP_SUCCESS slice.

Runs a generated AnLang program in interpreter (`anlangc run`) and native
(`anlangc build`) modes with identical output, plus an AddressSanitizer/
LeakSanitizer native pass when libasan is available. Covers:

- explicit opt-in switch (`uring_set_cqe_skip`) on epoll/io_uring loops,
  enable/disable queries, facade forwarders and capability flag bit 2
  (`uring_link_feature_skip_success` / `iosqe_cqe_skip_success` = 64);
- fire-and-forget NOP marker, write and close submissions with
  `IOSQE_CQE_SKIP_SUCCESS`: no completion/ready entry, no pending op and no
  request-slot leak, payload delivered on write, fd closed on close;
- kernel-unsupported rejection degradation (diagnostic force-errno and
  disable env switches): requested/submitted/rejected counters and recorded
  errno with normal non-skip submission semantics and silent CQE reaping;
- exact epoll and `ANIO_IO_URING_DISABLE=1` fallback parity (identical
  counters, results and zero pending/completion state);
- boundary/negative validation (disabled switch, invalid/freed loops, bad
  fd/buffer/len/deadline/enabled values, metadata-table wrap with 70 NOPs);
- `/proc/self/fd` leak checks and raw `URING_CQE_SKIP_PASS case=...` plus
  `URING_CQE_SKIP_OK` markers.

Run from the repository root:
    python3 tests/anio_uring_cqe_skip_smoke.py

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
ANIO_URING = REPO / "src" / "anio_uring.anl"
ANIO_PIPE = REPO / "src" / "anio_pipe.anl"

CASES = (
    "opt_in_switch",
    "nop_marker",
    "write_fire_and_forget",
    "close_fire_and_forget",
    "kernel_rejection_degrade",
    "epoll_fallback_parity",
    "boundaries_negatives",
    "fd_leak",
)

ENV_KEYS = (
    "ANIO_BACKEND",
    "ANIO_IO_URING_DISABLE",
    "ANIO_IO_URING_OPT_DISABLE",
    "ANIO_IO_URING_CQE_SKIP_DISABLE",
    "ANIO_IO_URING_CQE_SKIP_FORCE_ERRNO",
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


def make_source():
    anio = str(ANIO)
    anio_uring = str(ANIO_URING)
    anio_pipe = str(ANIO_PIPE)
    source = f'''(anl 1
  (module anio_uring_cqe_skip_smoke)
  (import "{anio}"
    (only loop_new_with_backend loop_new_uring_opts loop_free loop_backend
          loop_provider_requested loop_fallback_error loop_fallback_reason
          loop_opt_features
          poll ready_count completion_count clear_completions op_pending_count
          io_uring_pending_requests io_uring_dead_letters io_uring_cq_harvested
          uring_flush submit_nop
          uring_set_cqe_skip uring_cqe_skip_enabled
          uring_cqe_skip_requested uring_cqe_skip_submitted
          uring_cqe_skip_rejected uring_cqe_skip_error
          uring_cqe_skip_last_error io_uring_cqe_skip_probe
          submit_nop_cqe_skip submit_write_cqe_skip submit_close_cqe_skip
          iosqe_cqe_skip_success uring_link_feature_skip_success
          uring_skip_success_submits uring_skip_success_errors))
  (import "{anio_uring}"
    (only (set_cqe_skip u_set_cqe_skip)
          (cqe_skip_enabled u_cqe_skip_enabled)
          (cqe_skip_requested u_cqe_skip_requested)
          (cqe_skip_submitted u_cqe_skip_submitted)
          (cqe_skip_rejected u_cqe_skip_rejected)
          (cqe_skip_error u_cqe_skip_error)
          (cqe_skip_last_error u_cqe_skip_last_error)
          (io_uring_cqe_skip_probe u_probe)
          (submit_nop_cqe_skip u_submit_nop_skip)
          (submit_write_cqe_skip u_submit_write_skip)
          (submit_close_cqe_skip u_submit_close_skip)))
  (import "{anio_pipe}"
    (only (create pipe_create) (read_fd pipe_read_fd) (write_fd pipe_write_fd)
          (read pipe_read) (write pipe_write) (close_pair pipe_close_pair)
          (close pipe_close)))
  (import "std/os.anl" (only fd_close (errno os_errno)))
  (import "std/errno.anl"
    (only ebadf einval enosys eopnotsupp))
  (import "std/env.anl" (only (set env_set) (get env_get)))
  (import "std/fs.anl" (only list_dir))
  (import "std/string.anl" (only println_string line_count))
  (import "std/io.anl" (only println_i64 println_u64 println_u32 println_bool))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32
          assert_eq_string))

  (fn count_fds (params) (ret u64) (effects io alloc)
    (return (call line_count (call list_dir "/proc/self/fd"))))

  (fn pass_case
    (params (case_name string)) (ret unit) (effects io alloc)
    (call println_string (str.concat "URING_CQE_SKIP_PASS case=" case_name))
    (return (const unit)))

  (fn skip_target
    (params (target string) (why i64)) (ret unit) (effects io alloc)
    (let line "URING_CQE_SKIP_SKIP target=")
    (set line (str.concat line target))
    (set line (str.concat line " errno="))
    (set line (str.concat line (str.from_i64 why)))
    (call println_string line)
    (return (const unit)))

  (fn clear_env
    (params) (ret unit) (effects io alloc)
    (let e0 (call env_set "ANIO_IO_URING_CQE_SKIP_DISABLE" "0"))
    (let e1 (call env_set "ANIO_IO_URING_CQE_SKIP_FORCE_ERRNO" "0"))
    (return (const unit)))

  (fn make_buf
    (params (text string)) (ret i64) (effects io alloc)
    (let n (str.len text))
    (let b (bytes.new (const u64 64)))
    (let sl (bytes.set_len b (const u64 64)))
    (let cp (bytes.copy_from_str b (const u64 0) text (const u64 0) n))
    (return b))

  (fn try_uring_loop
    (params) (ret i64) (effects io alloc)
    (let l (call loop_new_with_backend (const u32 3)))
    (if (gt l (const i64 0))
      (do
        (if (eq (call loop_backend l) (const u32 3))
          (do (return l))
          (do (call loop_free l))))
      (do))
    (return (const i64 0)))

  (fn expect_err
    (params (want i64) (what string)) (ret unit) (effects io alloc abort)
    (let e (call os_errno))
    (if (ne e want)
      (do
        (call assert_eq_i64 e want))
      (do (const unit)))
    (return (const unit)))

  (fn assert_zero_pending
    (params (loop i64) (label string)) (ret unit) (effects io alloc abort)
    (call assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call assert_eq_u64 (call io_uring_pending_requests loop) (const u64 0))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_eq_i64 (call ready_count loop) (const i64 0))
    (return (const unit)))

  (fn test_opt_in_switch
    (params) (ret unit) (effects io alloc abort)
    ;; Pure constants: SQE flag 64 and capability feature bit 2.
    (call assert_eq_u32 (call iosqe_cqe_skip_success) (const u32 64))
    (call assert_eq_u32 (call uring_link_feature_skip_success) (const u32 2))
    ;; Invalid/freed loop validation.
    (call assert_false (call uring_set_cqe_skip (const i64 0) (const u32 1)))
    (call expect_err (call ebadf) "set-badloop")
    (call assert_false (call uring_cqe_skip_enabled (const i64 0)))
    (call assert_eq_u64 (call uring_cqe_skip_requested (const i64 0)) (const u64 0))
    (call assert_eq_u64 (call uring_cqe_skip_submitted (const i64 0)) (const u64 0))
    (call assert_eq_u64 (call uring_cqe_skip_rejected (const i64 0)) (const u64 0))
    (call assert_eq_i64 (call uring_cqe_skip_error (const i64 0)) (const i64 0))
    (call assert_eq_i64 (call uring_cqe_skip_last_error (const i64 0)) (const i64 0))
    ;; Epoll loop: explicit switch and facade forwarders.
    (let le (call loop_new_with_backend (const u32 1)))
    (call assert_true (gt le (const i64 0)))
    (call assert_false (call uring_cqe_skip_enabled le))
    (call assert_false (call uring_set_cqe_skip le (const u32 2)))
    (call expect_err (call einval) "set-value2")
    (call assert_false (call uring_set_cqe_skip le (const u32 4294967295)))
    (call expect_err (call einval) "set-value-max")
    (call assert_true (call uring_set_cqe_skip le (const u32 1)))
    (call assert_true (call uring_cqe_skip_enabled le))
    (call assert_true (call uring_set_cqe_skip le (const u32 0)))
    (call assert_false (call uring_cqe_skip_enabled le))
    (call assert_true (call u_set_cqe_skip le (const u32 1)))
    (call assert_true (call u_cqe_skip_enabled le))
    (call assert_eq_u64 (call u_cqe_skip_requested le) (const u64 0))
    (call assert_eq_u64 (call u_cqe_skip_submitted le) (const u64 0))
    (call assert_eq_u64 (call u_cqe_skip_rejected le) (const u64 0))
    (call assert_eq_i64 (call u_cqe_skip_error le) (const i64 0))
    (call assert_eq_i64 (call u_cqe_skip_last_error le) (const i64 0))
    (call loop_free le)
    (call assert_false (call uring_set_cqe_skip le (const u32 1)))
    (call expect_err (call ebadf) "set-freed")
    (call assert_eq_u64 (call uring_cqe_skip_requested le) (const u64 0))
    ;; io_uring loop (truthfully skipped when the backend is unavailable).
    (let lu (call try_uring_loop))
    (if (le lu (const i64 0))
      (do (call skip_target "io_uring_switch" (call enosys)))
      (do
        (call assert_false (call uring_set_cqe_skip lu (const u32 2)))
        (call expect_err (call einval) "uring-set2")
        (call assert_true (call uring_set_cqe_skip lu (const u32 1)))
        (call assert_true (call uring_cqe_skip_enabled lu))
        (call assert_true (call uring_set_cqe_skip lu (const u32 0)))
        (call assert_false (call uring_cqe_skip_enabled lu))
        (call loop_free lu)
        (call assert_false (call uring_set_cqe_skip lu (const u32 1)))
        (call expect_err (call ebadf) "uring-set-freed")))
    (call pass_case "opt_in_switch")
    (return (const unit)))

  (fn nop_case
    (params (loop i64) (label string)) (ret unit) (effects io alloc abort)
    (call assert_true (call uring_set_cqe_skip loop (const u32 1)))
    (let id (call submit_nop_cqe_skip loop (const u64 101) (const i64 5000)))
    (call assert_true (gt id (const i64 0)))
    (let id2 (call u_submit_nop_skip loop (const u64 102) (const i64 5000)))
    (call assert_true (gt id2 id))
    (if (eq (call loop_backend loop) (const u32 3))
      (do
        (let fl (call uring_flush loop))
        (call assert_true (ge fl (const i64 0))))
      (do))
    (let tries (const u64 0))
    (while (lt tries (const u64 3)) (do
      (let p (call poll loop (const i64 5)))
      (set tries (add tries (const u64 1)))))
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) (const u64 2))
    (call assert_eq_u64 (call uring_cqe_skip_submitted loop) (const u64 2))
    (call assert_eq_u64 (call uring_cqe_skip_rejected loop) (const u64 0))
    (call assert_eq_i64 (call uring_cqe_skip_error loop) (const i64 0))
    (call assert_eq_u64 (call u_cqe_skip_requested loop) (const u64 2))
    (call assert_eq_u64 (call u_cqe_skip_submitted loop) (const u64 2))
    (call assert_eq_u64 (call io_uring_dead_letters loop) (const u64 0))
    (call assert_zero_pending loop label)
    (call println_string (str.concat "nop marker ok " label))
    (return (const unit)))

  (fn test_nop_marker
    (params) (ret unit) (effects io alloc abort)
    (let le (call loop_new_with_backend (const u32 1)))
    (call assert_true (gt le (const i64 0)))
    (call nop_case le "epoll")
    (call loop_free le)
    (let lu (call try_uring_loop))
    (if (le lu (const i64 0))
      (do (call skip_target "io_uring_nop" (call enosys)))
      (do
        (call nop_case lu "io_uring")
        (call loop_free lu)))
    (call pass_case "nop_marker")
    (return (const unit)))

  (fn write_case
    (params (loop i64) (label string)) (ret unit) (effects io alloc abort)
    (let pair (call pipe_create))
    (call assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let b (call make_buf "skipdata"))
    (let sl (bytes.set_len b (const u64 8)))
    (call assert_true (call uring_set_cqe_skip loop (const u32 1)))
    (let id (call submit_write_cqe_skip loop wfd b (const u64 8)
                   (const u64 18446744073709551615) (const u64 301)
                   (const i64 5000)))
    (call assert_true (gt id (const i64 0)))
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) (const u64 1))
    (call assert_eq_u64 (call uring_cqe_skip_submitted loop) (const u64 1))
    (call assert_eq_u64 (call uring_cqe_skip_rejected loop) (const u64 0))
    (call assert_eq_i64 (call uring_cqe_skip_error loop) (const i64 0))
    (if (eq (call loop_backend loop) (const u32 3))
      (do
        (call assert_zero_pending loop label)
        (let fl (call uring_flush loop))
        (call assert_true (ge fl (const i64 0))))
      (do))
    (let got (const bool false))
    (let tries (const u64 0))
    (let data "")
    (while (and (not got) (lt tries (const u64 50))) (do
      (let pw1 (call poll loop (const i64 5)))
      (set data (str.concat data (call pipe_read rfd (const u64 32))))
      (if (eq (str.len data) (const u64 8))
        (do (set got (const bool true)))
        (do (const unit)))
      (set tries (add tries (const u64 1)))))
    (call assert_true got)
    (call assert_eq_string data "skipdata")
    (call assert_zero_pending loop label)
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) (const u64 1))
    (call assert_eq_u64 (call uring_cqe_skip_submitted loop) (const u64 1))
    ;; Facade forwarder writes a second payload.
    (let b2 (call make_buf "again"))
    (let sl2 (bytes.set_len b2 (const u64 5)))
    (let id2 (call u_submit_write_skip loop wfd b2 (const u64 5)
                    (const u64 18446744073709551615) (const u64 302)
                    (const i64 5000)))
    (call assert_true (gt id2 id))
    (let got2 (const bool false))
    (let tries2 (const u64 0))
    (let data2 "")
    (while (and (not got2) (lt tries2 (const u64 50))) (do
      (let pw2 (call poll loop (const i64 5)))
      (set data2 (str.concat data2 (call pipe_read rfd (const u64 32))))
      (if (eq (str.len data2) (const u64 5))
        (do (set got2 (const bool true)))
        (do (const unit)))
      (set tries2 (add tries2 (const u64 1)))))
    (call assert_true got2)
    (call assert_eq_string data2 "again")
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) (const u64 2))
    (call assert_eq_u64 (call uring_cqe_skip_submitted loop) (const u64 2))
    (call assert_zero_pending loop label)
    (call pipe_close_pair pair)
    (bytes.free b)
    (bytes.free b2)
    (call println_string (str.concat "write skip ok " label))
    (return (const unit)))

  (fn test_write_fire_and_forget
    (params) (ret unit) (effects io alloc abort)
    (call clear_env)
    (let le (call loop_new_with_backend (const u32 1)))
    (call assert_true (gt le (const i64 0)))
    (call write_case le "epoll")
    (call loop_free le)
    (let lu (call try_uring_loop))
    (if (le lu (const i64 0))
      (do (call skip_target "io_uring_write" (call enosys)))
      (do
        (call write_case lu "io_uring")
        (call loop_free lu)))
    (call pass_case "write_fire_and_forget")
    (return (const unit)))

  (fn close_case
    (params (loop i64) (label string)) (ret unit) (effects io alloc abort)
    (call assert_true (call uring_set_cqe_skip loop (const u32 1)))
    ;; Warm the lazy raw ring on standard io_uring loops (allocates its ring
    ;; and /dev/zero host fd once) so fd deltas below are only the pipe fds.
    (if (eq (call loop_backend loop) (const u32 3))
      (do
        (let w (call submit_nop_cqe_skip loop (const u64 400) (const i64 5000)))
        (call assert_true (gt w (const i64 0)))
        (let wf (call uring_flush loop))
        (call assert_true (ge wf (const i64 0)))
        (let wt (call poll loop (const i64 5)))
        (let wc (call clear_completions loop)))
      (do))
    (let r0 (call uring_cqe_skip_requested loop))
    (let s0 (call uring_cqe_skip_submitted loop))
    (let base (call count_fds))
    (let pair (call pipe_create))
    (call assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (call assert_eq_u64 (call count_fds) (add base (const u64 2)))
    (let bad (call submit_close_cqe_skip loop (const i64 -1)
                    (const u64 401) (const i64 5000)))
    (call assert_eq_i64 bad (const i64 -1))
    (call expect_err (call ebadf) "close-badfd")
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) r0)
    (let id (call submit_close_cqe_skip loop wfd (const u64 402) (const i64 5000)))
    (call assert_true (gt id (const i64 0)))
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) (add r0 (const u64 1)))
    (call assert_eq_u64 (call uring_cqe_skip_submitted loop) (add s0 (const u64 1)))
    (call assert_eq_u64 (call uring_cqe_skip_rejected loop) (const u64 0))
    (if (eq (call loop_backend loop) (const u32 3))
      (do
        (call assert_zero_pending loop label)
        (let fl (call uring_flush loop))
        (call assert_true (ge fl (const i64 0))))
      (do))
    (let tries (const u64 0))
    (while (lt tries (const u64 5)) (do
      (let pc1 (call poll loop (const i64 5)))
      (set tries (add tries (const u64 1)))))
    (call assert_eq_u64 (call count_fds) (add base (const u64 1)))
    (call assert_zero_pending loop label)
    (call pipe_close rfd)
    (call assert_eq_u64 (call count_fds) base)
    ;; Facade close forwarder on a fresh pipe pair.
    (let pair2 (call pipe_create))
    (let rfd2 (call pipe_read_fd pair2))
    (let wfd2 (call pipe_write_fd pair2))
    (let id2 (call u_submit_close_skip loop wfd2 (const u64 403) (const i64 5000)))
    (call assert_true (gt id2 id))
    (if (eq (call loop_backend loop) (const u32 3))
      (do (let fl2 (call uring_flush loop)))
      (do))
    (let tries2 (const u64 0))
    (while (lt tries2 (const u64 5)) (do
      (let pc2 (call poll loop (const i64 5)))
      (set tries2 (add tries2 (const u64 1)))))
    (call assert_eq_u64 (call count_fds) (add base (const u64 1)))
    (call pipe_close rfd2)
    (call assert_eq_u64 (call count_fds) base)
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) (add r0 (const u64 2)))
    (call assert_eq_u64 (call uring_cqe_skip_submitted loop) (add s0 (const u64 2)))
    (call assert_zero_pending loop label)
    (call println_string (str.concat "close skip ok " label))
    (return (const unit)))

  (fn test_close_fire_and_forget
    (params) (ret unit) (effects io alloc abort)
    (call clear_env)
    (let le (call loop_new_with_backend (const u32 1)))
    (call assert_true (gt le (const i64 0)))
    (call close_case le "epoll")
    (call loop_free le)
    (let lu (call try_uring_loop))
    (if (le lu (const i64 0))
      (do (call skip_target "io_uring_close" (call enosys)))
      (do
        (call close_case lu "io_uring")
        (call loop_free lu)))
    (call pass_case "close_fire_and_forget")
    (return (const unit)))

  (fn reject_case
    (params (loop i64) (label string)) (ret unit) (effects io alloc abort)
    (let pair (call pipe_create))
    (call assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let b (call make_buf "degrade!"))
    (let sl (bytes.set_len b (const u64 8)))
    (call assert_true (call uring_set_cqe_skip loop (const u32 1)))
    ;; Diagnostic kernel-rejection switch: degrade to normal submission.
    (let e0 (call env_set "ANIO_IO_URING_CQE_SKIP_FORCE_ERRNO"
                  (str.from_i64 (call einval))))
    (let id (call submit_write_cqe_skip loop wfd b (const u64 8)
                   (const u64 18446744073709551615) (const u64 501)
                   (const i64 5000)))
    (call assert_true (gt id (const i64 0)))
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) (const u64 1))
    (call assert_eq_u64 (call uring_cqe_skip_submitted loop) (const u64 0))
    (call assert_eq_u64 (call uring_cqe_skip_rejected loop) (const u64 1))
    (call assert_eq_i64 (call uring_cqe_skip_error loop) (call einval))
    (call assert_eq_i64 (call u_cqe_skip_last_error loop) (call einval))
    (let got (const bool false))
    (let tries (const u64 0))
    (let data "")
    (while (and (not got) (lt tries (const u64 50))) (do
      (let pr1 (call poll loop (const i64 5)))
      (set data (str.concat data (call pipe_read rfd (const u64 32))))
      (if (eq (str.len data) (const u64 8))
        (do (set got (const bool true)))
        (do (const unit)))
      (set tries (add tries (const u64 1)))))
    (call assert_true got)
    (call assert_eq_string data "degrade!")
    ;; Degraded normal CQE is silently reaped: no completion/dead-letter.
    (call assert_eq_u64 (call io_uring_dead_letters loop) (const u64 0))
    (call assert_zero_pending loop label)
    ;; Second forced rejection via NOP; last error persists after clearing.
    (let id2 (call submit_nop_cqe_skip loop (const u64 502) (const i64 5000)))
    (call assert_true (gt id2 (const i64 0)))
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) (const u64 2))
    (call assert_eq_u64 (call uring_cqe_skip_rejected loop) (const u64 2))
    (let e1 (call env_set "ANIO_IO_URING_CQE_SKIP_FORCE_ERRNO" "0"))
    (let id3 (call submit_nop_cqe_skip loop (const u64 503) (const i64 5000)))
    (call assert_true (gt id3 id2))
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) (const u64 3))
    (call assert_eq_u64 (call uring_cqe_skip_submitted loop) (const u64 1))
    (call assert_eq_u64 (call uring_cqe_skip_rejected loop) (const u64 2))
    (call assert_eq_i64 (call uring_cqe_skip_error loop) (call einval))
    (if (eq (call loop_backend loop) (const u32 3))
      (do (let fl (call uring_flush loop)))
      (do))
    (let tries2 (const u64 0))
    (while (lt tries2 (const u64 3)) (do
      (let pr2 (call poll loop (const i64 5)))
      (set tries2 (add tries2 (const u64 1)))))
    (call assert_zero_pending loop label)
    ;; Disable switch simulates EOPNOTSUPP degradation.
    (let e2 (call env_set "ANIO_IO_URING_CQE_SKIP_DISABLE" "1"))
    (let id4 (call submit_nop_cqe_skip loop (const u64 504) (const i64 5000)))
    (call assert_true (gt id4 id3))
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) (const u64 4))
    (call assert_eq_u64 (call uring_cqe_skip_rejected loop) (const u64 3))
    (call assert_eq_i64 (call uring_cqe_skip_error loop) (call eopnotsupp))
    (if (eq (call loop_backend loop) (const u32 3))
      (do (let fl2 (call uring_flush loop)))
      (do))
    (let tries3 (const u64 0))
    (while (lt tries3 (const u64 3)) (do
      (let pr3 (call poll loop (const i64 5)))
      (set tries3 (add tries3 (const u64 1)))))
    (call clear_env)
    (call assert_zero_pending loop label)
    (call pipe_close_pair pair)
    (bytes.free b)
    (call println_string (str.concat "rejection degrade ok " label))
    (return (const unit)))

  (fn test_kernel_rejection_degrade
    (params) (ret unit) (effects io alloc abort)
    (call clear_env)
    (let le (call loop_new_with_backend (const u32 1)))
    (call assert_true (gt le (const i64 0)))
    (call reject_case le "epoll")
    (call loop_free le)
    (let lu (call try_uring_loop))
    (if (le lu (const i64 0))
      (do (call skip_target "io_uring_reject" (call enosys)))
      (do
        (call reject_case lu "io_uring")
        (call loop_free lu)))
    (call pass_case "kernel_rejection_degrade")
    (return (const unit)))

  (fn parity_body
    (params (loop i64) (label string)) (ret unit) (effects io alloc abort)
    (call assert_true (call uring_set_cqe_skip loop (const u32 1)))
    (let pair (call pipe_create))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let b (call make_buf "parity"))
    (let sl (bytes.set_len b (const u64 6)))
    (let w (call submit_write_cqe_skip loop wfd b (const u64 6)
                  (const u64 18446744073709551615) (const u64 601)
                  (const i64 5000)))
    (let n (call submit_nop_cqe_skip loop (const u64 602) (const i64 5000)))
    (call assert_true (gt w (const i64 0)))
    (call assert_true (gt n w))
    (let got (const bool false))
    (let tries (const u64 0))
    (let data "")
    (while (and (not got) (lt tries (const u64 50))) (do
      (let p (call poll loop (const i64 5)))
      (set data (str.concat data (call pipe_read rfd (const u64 32))))
      (if (eq (str.len data) (const u64 6))
        (do (set got (const bool true)))
        (do (const unit)))
      (set tries (add tries (const u64 1)))))
    (call assert_true got)
    (call assert_eq_string data "parity")
    (call assert_eq_u64 (call uring_cqe_skip_requested loop) (const u64 2))
    (call assert_eq_u64 (call uring_cqe_skip_submitted loop) (const u64 2))
    (call assert_eq_u64 (call uring_cqe_skip_rejected loop) (const u64 0))
    (call assert_eq_i64 (call uring_cqe_skip_error loop) (const i64 0))
    (call assert_zero_pending loop label)
    (call pipe_close_pair pair)
    (bytes.free b)
    (call println_string (str.concat "parity ok " label))
    (return (const unit)))

  (fn test_epoll_fallback_parity
    (params) (ret unit) (effects io alloc abort)
    (call clear_env)
    (let prev (call env_get "ANIO_IO_URING_DISABLE"))
    (let le (call loop_new_with_backend (const u32 1)))
    (call assert_true (gt le (const i64 0)))
    (call parity_body le "epoll")
    (call loop_free le)
    (let s0 (call env_set "ANIO_IO_URING_DISABLE" "1"))
    (let lf (call loop_new_uring_opts (const u32 65) (const u32 8)))
    (call assert_true (gt lf (const i64 0)))
    (call assert_eq_u32 (call loop_backend lf) (const u32 1))
    (call assert_eq_u32 (call loop_provider_requested lf) (const u32 3))
    (call assert_eq_i64 (call loop_fallback_error lf) (call enosys))
    (call assert_eq_u32 (call loop_fallback_reason lf) (const u32 1))
    (call assert_eq_u32 (call loop_opt_features lf) (const u32 0))
    (call parity_body lf "fallback")
    (call loop_free lf)
    (let lf2 (call loop_new_with_backend (const u32 3)))
    (call assert_true (gt lf2 (const i64 0)))
    (call assert_eq_u32 (call loop_backend lf2) (const u32 1))
    (call assert_eq_u32 (call loop_provider_requested lf2) (const u32 3))
    (call assert_eq_i64 (call loop_fallback_error lf2) (call enosys))
    (call parity_body lf2 "fallback-direct")
    (call loop_free lf2)
    (if (and (ne (str.len prev) (const u64 0)) (not (str.eq prev "0")))
      (do (let s1 (call env_set "ANIO_IO_URING_DISABLE" prev)))
      (do (let s2 (call env_set "ANIO_IO_URING_DISABLE" "0"))))
    (call println_string "uring-cqe-skip fallback parity ok")
    (call pass_case "epoll_fallback_parity")
    (return (const unit)))

  (fn test_boundaries_negatives
    (params) (ret unit) (effects io alloc abort)
    (call clear_env)
    ;; Disabled switch rejects all fire-and-forget submissions with ENOSYS.
    (let le (call loop_new_with_backend (const u32 1)))
    (call assert_true (gt le (const i64 0)))
    (let b (call make_buf "abc"))
    (call assert_eq_i64 (call submit_nop_cqe_skip le (const u64 1)
                               (const i64 100)) (const i64 -1))
    (call expect_err (call enosys) "off-nop")
    (let pair (call pipe_create))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (call assert_eq_i64 (call submit_write_cqe_skip le wfd b (const u64 3)
                               (const u64 18446744073709551615)
                               (const u64 2) (const i64 100)) (const i64 -1))
    (call expect_err (call enosys) "off-write")
    (call assert_eq_i64 (call submit_close_cqe_skip le wfd (const u64 3)
                               (const i64 100)) (const i64 -1))
    (call expect_err (call enosys) "off-close")
    (call assert_eq_u64 (call uring_cqe_skip_requested le) (const u64 0))
    (call assert_eq_u64 (call uring_cqe_skip_submitted le) (const u64 0))
    (call assert_eq_u64 (call uring_cqe_skip_rejected le) (const u64 0))
    ;; Validation failures do not touch counters.
    (call assert_true (call uring_set_cqe_skip le (const u32 1)))
    (call assert_eq_i64 (call submit_nop_cqe_skip le (const u64 4)
                               (const i64 -1)) (const i64 -1))
    (call expect_err (call einval) "neg-deadline")
    (call assert_eq_i64 (call submit_write_cqe_skip le (const i64 -1) b
                               (const u64 3) (const u64 0) (const u64 5)
                               (const i64 100)) (const i64 -1))
    (call expect_err (call ebadf) "write-neg-fd")
    (call assert_eq_i64 (call submit_write_cqe_skip le wfd b (const u64 0)
                               (const u64 0) (const u64 6) (const i64 100))
                        (const i64 -1))
    (call expect_err (call einval) "write-len0")
    (call assert_eq_i64 (call submit_write_cqe_skip le wfd b (const u64 65)
                               (const u64 0) (const u64 7) (const i64 100))
                        (const i64 -1))
    (call expect_err (call einval) "write-len-over")
    (call assert_eq_i64 (call submit_write_cqe_skip le wfd b
                               (const u64 16777217)
                               (const u64 0) (const u64 8) (const i64 100))
                        (const i64 -1))
    (call expect_err (call einval) "write-len-max")
    (call assert_eq_i64 (call submit_write_cqe_skip le wfd (const i64 0)
                               (const u64 3) (const u64 0) (const u64 9)
                               (const i64 100)) (const i64 -1))
    (call expect_err (call einval) "write-badbuf")
    (call assert_eq_i64 (call submit_close_cqe_skip le (const i64 -1)
                               (const u64 10) (const i64 100)) (const i64 -1))
    (call expect_err (call ebadf) "close-neg-fd")
    (call assert_eq_i64 (call submit_close_cqe_skip le wfd (const u64 11)
                               (const i64 -1)) (const i64 -1))
    (call expect_err (call einval) "close-neg-deadline")
    (call assert_eq_u64 (call uring_cqe_skip_requested le) (const u64 0))
    (call assert_eq_u64 (call uring_cqe_skip_submitted le) (const u64 0))
    (call assert_eq_u64 (call uring_cqe_skip_rejected le) (const u64 0))
    (call assert_zero_pending le "boundaries-epoll")
    ;; 70 NOP markers exercise metadata table wrap on both backends.
    (let n (const u64 0))
    (while (lt n (const u64 70)) (do
      (let id (call submit_nop_cqe_skip le (add (const u64 100) n)
                    (const i64 5000)))
      (if (le id (const i64 0))
        (do
          (call assert_false (const bool true)))
        (do (const unit)))
      (set n (add n (const u64 1)))))
    (call assert_eq_u64 (call uring_cqe_skip_requested le) (const u64 70))
    (call assert_eq_u64 (call uring_cqe_skip_submitted le) (const u64 70))
    (call assert_zero_pending le "boundaries-wrap")
    (call pipe_close_pair pair)
    (call loop_free le)
    ;; Freed loop rejects submissions and reads zero counters.
    (call assert_eq_i64 (call submit_nop_cqe_skip le (const u64 12)
                               (const i64 100)) (const i64 -1))
    (call expect_err (call ebadf) "freed-nop")
    (call assert_eq_u64 (call uring_cqe_skip_requested le) (const u64 0))
    (call assert_false (call uring_cqe_skip_enabled le))
    ;; Same wrap check on io_uring when available.
    (let lu (call try_uring_loop))
    (if (le lu (const i64 0))
      (do (call skip_target "io_uring_boundaries" (call enosys)))
      (do
        (call assert_true (call uring_set_cqe_skip lu (const u32 1)))
        (let n2 (const u64 0))
        (while (lt n2 (const u64 70)) (do
          (let id2 (call submit_nop_cqe_skip lu (add (const u64 300) n2)
                         (const i64 5000)))
          (call assert_true (gt id2 (const i64 0)))
          (set n2 (add n2 (const u64 1)))))
        (call assert_eq_u64 (call uring_cqe_skip_requested lu) (const u64 70))
        (call assert_eq_u64 (call uring_cqe_skip_submitted lu) (const u64 70))
        (call assert_eq_u64 (call uring_cqe_skip_rejected lu) (const u64 0))
        (call assert_zero_pending lu "boundaries-uring")
        (let fl (call uring_flush lu))
        (call assert_true (ge fl (const i64 0)))
        (let tries (const u64 0))
        (while (lt tries (const u64 2)) (do
          (let p (call poll lu (const i64 2)))
          (set tries (add tries (const u64 1)))))
        (call assert_eq_u64 (call io_uring_dead_letters lu) (const u64 0))
        (call assert_zero_pending lu "boundaries-uring-drained")
        (call loop_free lu)))
    (bytes.free b)
    (call pass_case "boundaries_negatives")
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc abort)
    (let fd0 (call count_fds))
    (call clear_env)
    (call test_opt_in_switch)
    (call test_nop_marker)
    (call test_write_fire_and_forget)
    (call test_close_fire_and_forget)
    (call test_kernel_rejection_degrade)
    (call test_epoll_fallback_parity)
    (call test_boundaries_negatives)
    (let fd1 (call count_fds))
    (call assert_eq_u64 fd1 fd0)
    (call pass_case "fd_leak")
    (call println_string "URING_CQE_SKIP_OK")
    (return (const u32 0))))
'''
    return source.replace('(assert_', '(call assert_')


def run_impl(anlang, src, tmp, tag, env, extra_env=None):
    run_env = dict(env)
    if extra_env:
        run_env.update(extra_env)
    proc = subprocess.run(
        [str(anlang), "run", str(src)],
        cwd=str(REPO), env=run_env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean(tag, proc)
    out = proc.stdout
    if out.endswith(b"\n0\n"):
        out = out[:-2]
    elif out == b"0\n":
        out = b""
    return out, run_env


def run_functional(tmp):
    source = make_source()
    src = tmp / "anio_uring_cqe_skip_smoke.anl"
    src.write_text(source, encoding="utf-8")
    env = base_env()
    iout, _ = run_impl(ANLANG, src, tmp, "interpreter", env)
    if b"URING_CQE_SKIP_OK" not in iout:
        fail("interpreter output missing URING_CQE_SKIP_OK", iout)

    exe = tmp / "anio_uring_cqe_skip_smoke"
    build = subprocess.run(
        [str(ANLANG), "build", str(src), "-o", str(exe)],
        cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean("native build", build)
    if not exe.exists():
        fail("native build did not produce executable")
    run_env = dict(env)
    libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                    if Path(p).exists()), None)
    if libasan:
        run_env["LD_PRELOAD"] = libasan
        run_env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=0"
    native = subprocess.run(
        [str(exe)], cwd=str(REPO), env=run_env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean("native run", native)
    check_no_sanitizer("native run", native)
    nout = native.stdout
    if nout != iout:
        fail("interpreter/native output mismatch",
             f"interpreter:\n{iout.decode('utf-8', 'replace')}\n"
             f"native:\n{nout.decode('utf-8', 'replace')}")

    text = iout.decode("utf-8", "replace")
    print("functional output (interpreter == native):")
    sys.stdout.write(text)
    if not text.endswith("\n"):
        print()

    for case in CASES:
        if f"URING_CQE_SKIP_PASS case={case}" not in text:
            fail(f"missing per-case marker for {case}", text)
    for required in ("URING_CQE_SKIP_OK", "parity ok epoll",
                     "parity ok fallback", "uring-cqe-skip fallback parity ok"):
        if required not in text:
            fail(f"missing marker: {required}", text)
    for target in ("io_uring_nop", "io_uring_write", "io_uring_close",
                   "io_uring_reject"):
        if (f"nop marker ok io_uring" not in text and target == "io_uring_nop") or \
           (f"write skip ok io_uring" not in text and target == "io_uring_write") or \
           (f"close skip ok io_uring" not in text and target == "io_uring_close") or \
           (f"rejection degrade ok io_uring" not in text and target == "io_uring_reject"):
            if f"URING_CQE_SKIP_SKIP target={target}" not in text:
                fail(f"missing io_uring marker or skip note for {target}", text)

    # Explicit ANIO_IO_URING_DISABLE=1 process: fallback epoll loops keep exact
    # parity/counters; io_uring-only positive subcases are truthfully skipped.
    disabled_env = dict(env)
    disabled_env["ANIO_IO_URING_DISABLE"] = "1"
    dout_i, _ = run_impl(ANLANG, src, tmp, "interpreter disabled",
                         disabled_env)
    nout_d = subprocess.run(
        [str(exe)], cwd=str(REPO), env=run_env | {"ANIO_IO_URING_DISABLE": "1"},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean("native disabled", nout_d)
    check_no_sanitizer("native disabled", nout_d)
    if nout_d.stdout != dout_i:
        fail("disabled interpreter/native output mismatch",
             f"interpreter:\n{dout_i.decode('utf-8', 'replace')}\n"
             f"native:\n{nout_d.stdout.decode('utf-8', 'replace')}")
    dtext = dout_i.decode("utf-8", "replace")
    print("ANIO_IO_URING_DISABLE=1 output (interpreter == native):")
    sys.stdout.write(dtext)
    if not dtext.endswith("\n"):
        print()
    for case in CASES:
        if f"URING_CQE_SKIP_PASS case={case}" not in dtext:
            fail(f"disabled output missing per-case marker for {case}", dtext)
    for required in ("URING_CQE_SKIP_OK", "URING_CQE_SKIP_SKIP target=io_uring_nop",
                     "parity ok fallback", "uring-cqe-skip fallback parity ok"):
        if required not in dtext:
            fail(f"disabled output missing marker: {required}", dtext)
    print("sanitizer check:",
          "LSan/ASan preload" if libasan else "libasan not found (skipped)")
    return text


def main():
    if not ANLANG.is_file():
        fail(f"anlangc not found at {ANLANG}; set ANLANG_ROOT")
    for path in (ANIO, ANIO_URING, ANIO_PIPE):
        if not path.is_file():
            fail(f"anio module missing at {path}")
    with tempfile.TemporaryDirectory(prefix="anio_uring_cqe_skip_") as td:
        run_functional(Path(td))
    print("anio uring cqe skip smoke ok")


if __name__ == "__main__":
    main()
