#!/usr/bin/env python3
"""Smoke-test the pure-AnLang io_uring batch submit/harvest slice.

Runs a generated AnLang program in interpreter (`anlangc run`) and native
(`anlangc build`) modes with identical output, plus an AddressSanitizer/
LeakSanitizer native pass when libasan is available. Covers:

- high-level ring batch submission/coalescing: multiple queued SQEs flushed by
  a single `io_uring_enter` (`uring_batch_enters`/`uring_batch_submitted`/
  `uring_batch_coalesced`/`uring_batch_rejected` deltas), no per-op submit on
  `submit_nop` queueing, single-SQE flush unchanged, and one harvest call
  collecting multiple CQEs (`uring_batch_harvests`/`uring_batch_cqes`);
- raw opt ring batch submission/coalescing (feature bit 1 + SINGLE_ISSUER),
  including linked `IOSQE_IO_LINK` write->shutdown->close chains submitted in
  one enter (success and failure/short-circuit), and SQE coalescing counters;
- partial submission (diagnostic `ANIO_IO_URING_BATCH_MAX_SUBMIT` cap), EINTR
  and EBUSY retry semantics (diagnostic `ANIO_IO_URING_BATCH_FORCE_ERRNO`/
  `_FORCE_COUNT`), fatal rejection recovery, and `uring_batch_rejected`;
- boundary/negative validation: batch-size bounds/reset, empty flush, invalid
  and freed loops (`0` counters, `-1`/`EBADF` flush), epoll `uring_flush == 0`
  and `ENOSYS` submit, capability/feature fallback loops never claiming
  coalesced enters;
- epoll and explicit `ANIO_IO_URING_DISABLE=1` fallback parity with recorded
  fallback errno/reason and shared timer/op/pipe behavior;
- `/proc/self/fd` leak checks and raw `URING_BATCH_OK` plus per-case
  `URING_BATCH_PASS case=<name>` markers.

Run from the repository root:
    python3 tests/anio_uring_batch_smoke.py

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
ANIO_TCP = REPO / "src" / "anio_tcp.anl"
ANIO_PIPE = REPO / "src" / "anio_pipe.anl"

CASES = (
    "high_batch",
    "high_retry",
    "raw_batch",
    "raw_partial_retry",
    "linked_chain_batch",
    "epoll_fallback_parity",
    "boundaries_negatives",
    "fd_leak",
)

ENV_KEYS = (
    "ANIO_BACKEND",
    "ANIO_IO_URING_DISABLE",
    "ANIO_IO_URING_OPT_DISABLE",
    "ANIO_IO_URING_BATCH_FORCE_ERRNO",
    "ANIO_IO_URING_BATCH_FORCE_COUNT",
    "ANIO_IO_URING_BATCH_MAX_SUBMIT",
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
    anio_tcp = str(ANIO_TCP)
    anio_pipe = str(ANIO_PIPE)
    source = f'''(anl 1
  (module anio_uring_batch_smoke)
  (import "{anio}"
    (only loop_new_with_backend loop_new_uring_opts loop_free loop_backend
          loop_provider_requested loop_fallback_error loop_fallback_reason
          loop_opt_features loop_batch_size uring_set_batch_size
          poll ready_count ready_token ready_events ready_result ready_error
          ready_op ready_data
          event_read event_write event_error event_timer
          timer_start timer_stop timer_count
          op_begin op_finish op_cancel op_state
          completion_count completion_op completion_token completion_kind
          completion_result completion_error clear_completions
          add_fd remove_fd
          submit_nop uring_flush
          uring_batch_submits uring_batch_harvests uring_batch_cqes
          uring_batch_enters uring_batch_submitted uring_batch_coalesced
          uring_batch_rejected
          submit_write_shutdown_close
          uring_chain_state uring_chain_error uring_chain_failed_index
          uring_chain_ops uring_chain_completed uring_chain_cancelled
          uring_chain_op_id uring_link_chains uring_link_chains_completed
          uring_link_chains_failed uring_link_cancelled_ops
          uring_skip_success_submits uring_skip_success_errors
          io_uring_pending_requests io_uring_cq_harvested))
  (import "{anio_tcp}"
    (only listen_v4 socket_v4 local_port accept recv send close))
  (import "{anio_pipe}"
    (only (create pipe_create) (read_fd pipe_read_fd) (write_fd pipe_write_fd)
          (read pipe_read) (write pipe_write) (close_pair pipe_close_pair)))
  (import "std/os.anl"
    (only connect_v4 socket_error fd_close (errno os_errno)))
  (import "std/errno.anl"
    (only enosys einval ebadf eintr ebusy eopnotsupp enotsock))
  (import "std/env.anl" (only (set env_set) (unset env_unset)))
  (import "std/fs.anl" (only list_dir))
  (import "std/string.anl" (only println_string line_count))
  (import "std/io.anl" (only println_i64 println_u64))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32
          assert_eq_string))

  (fn count_fds (params) (ret u64) (effects io alloc)
    (return (call line_count (call list_dir "/proc/self/fd"))))

  (fn pass_case
    (params (case_name string)) (ret unit) (effects io alloc)
    (call println_string (str.concat "URING_BATCH_PASS case=" case_name))
    (return (const unit)))

  (fn skip_case
    (params (case_name string) (why i64)) (ret unit) (effects io alloc)
    (let line "URING_BATCH_SKIP case=")
    (set line (str.concat line case_name))
    (set line (str.concat line " errno="))
    (set line (str.concat line (str.from_i64 why)))
    (call println_string line)
    (return (const unit)))

  (fn clear_fault_env
    (params) (ret unit) (effects io alloc)
    (let f0 (call env_set "ANIO_IO_URING_BATCH_FORCE_ERRNO" "0"))
    (let f1 (call env_set "ANIO_IO_URING_BATCH_FORCE_COUNT" "0"))
    (let f2 (call env_set "ANIO_IO_URING_BATCH_MAX_SUBMIT" "0"))
    (return (const unit)))

  (fn try_opt_loop
    (params (features u32)) (ret i64) (effects io alloc)
    (let l (call loop_new_uring_opts features (const u32 8)))
    (if (gt l (const i64 0))
      (do
        (if (eq (call loop_backend l) (const u32 3))
          (do (return l))
          (do (call loop_free l))))
      (do))
    (return (const i64 0)))

  (fn ready_has_nop
    (params (loop i64) (tok u64)) (ret bool) (effects io alloc)
    (let ri (const u64 0))
    (let found (const bool false))
    (let rc (cast wrap u64 (call ready_count loop)))
    (while (and (not found) (lt ri rc)) (do
      (if (and (eq (call ready_token loop ri) tok)
               (and (eq (call ready_events loop ri) (const u32 2))
                    (and (eq (call ready_result loop ri) (const i64 0))
                         (eq (call ready_error loop ri) (const i64 0)))))
        (do (set found (const bool true)))
        (do))
      (set ri (add ri (const u64 1)))))
    (return found))

  (fn wait_nops
    (params (loop i64) (want u64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (lt (call completion_count loop) want)
                (lt tries (const u64 300))) (do
      (let p (call poll loop (const i64 20)))
      (set tries (add tries (const u64 1)))))
    (assert_true (ge (call completion_count loop) want))
    (return (const unit)))

  (fn wait_chain_done
    (params (loop i64) (chain i64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (eq (call uring_chain_state loop chain) (const u32 1))
                (lt tries (const u64 300))) (do
      (let p (call poll loop (const i64 20)))
      (set tries (add tries (const u64 1)))))
    (assert_true (ne (call uring_chain_state loop chain) (const u32 1)))
    (return (const unit)))

  (fn make_tcp_pair
    (params (loop i64)) (ret i64) (effects io alloc abort)
    (let lfd (call listen_v4 "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (call local_port lfd))
    (assert_true (gt port (const i64 0)))
    (let cfd (call socket_v4))
    (assert_true (gt cfd (const i64 0)))
    (let cr (call connect_v4 cfd "127.0.0.1" (cast wrap u32 port)))
    (if (ne cr (const i64 0))
      (do
        (assert_true (call add_fd loop cfd (call event_write) (const u64 7101)))
        (let gotw (const bool false))
        (let tw (const u64 0))
        (while (and (not gotw) (lt tw (const u64 200))) (do
          (let pw (call poll loop (const i64 10)))
          (let ri (const u64 0))
          (while (lt ri (cast wrap u64 (call ready_count loop))) (do
            (if (eq (call ready_token loop ri) (const u64 7101))
              (do (set gotw (const bool true)))
              (do (const unit)))
            (set ri (add ri (const u64 1)))))
          (set tw (add tw (const u64 1)))))
        (assert_true gotw)
        (assert_true (call remove_fd loop cfd)))
      (do (const unit)))
    (let se (call socket_error cfd))
    (assert_eq_i64 se (const i64 0))
    (assert_true (call add_fd loop lfd (call event_read) (const u64 7102)))
    (let gotr (const bool false))
    (let tr (const u64 0))
    (while (and (not gotr) (lt tr (const u64 200))) (do
      (let pr (call poll loop (const i64 10)))
      (let ri2 (const u64 0))
      (while (lt ri2 (cast wrap u64 (call ready_count loop))) (do
        (if (eq (call ready_token loop ri2) (const u64 7102))
          (do (set gotr (const bool true)))
          (do (const unit)))
        (set ri2 (add ri2 (const u64 1)))))
      (set tr (add tr (const u64 1)))))
    (assert_true gotr)
    (assert_true (call remove_fd loop lfd))
    (let afd (call accept lfd))
    (assert_true (gt afd (const i64 0)))
    (call close lfd)
    (let cu (cast wrap u64 cfd))
    (let au (cast wrap u64 afd))
    (return (cast wrap i64 (bor (shl cu (const u64 32))
                                (band au (const u64 4294967295))))))

  (fn pair_client (params (pair i64)) (ret i64) (effects)
    (let u (cast wrap u64 pair))
    (return (cast wrap i64 (shr u (const u64 32)))))

  (fn pair_peer (params (pair i64)) (ret i64) (effects)
    (let u (cast wrap u64 pair))
    (return (cast wrap i64 (band u (const u64 4294967295)))))

  (fn shared_parity
    (params (loop i64) (expected u32) (label string))
    (ret unit) (effects io alloc abort)
    (assert_eq_u32 (call loop_backend loop) expected)
    (let tid (call timer_start loop (const u64 2) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (let pt (call poll loop (const i64 500)))
    (assert_eq_i64 pt (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0))
                   (cast wrap u64 tid))
    (let op1 (call op_begin loop (const u32 77) (const u64 501) (const i64 0)))
    (assert_true (gt op1 (const i64 0)))
    (assert_true (call op_finish loop op1 (const i64 9) (const i64 0)))
    (assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let op2 (call op_begin loop (const u32 78) (const u64 502) (const i64 0)))
    (assert_true (call op_cancel loop op2))
    (assert_eq_u32 (call op_state loop op2) (const u32 3))
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (assert_true (call add_fd loop rfd (call event_read) (const u64 503)))
    (let wr (call pipe_write wfd "batch-pipe"))
    (assert_eq_i64 wr (const i64 10))
    (let got (const bool false))
    (let tries (const u64 0))
    (while (and (not got) (lt tries (const u64 60))) (do
      (let pp (call poll loop (const i64 20)))
      (let ri (const u64 0))
      (while (lt ri (cast wrap u64 (call ready_count loop))) (do
        (if (eq (call ready_token loop ri) (const u64 503))
          (do (set got (const bool true)))
          (do))
        (set ri (add ri (const u64 1)))))
      (set tries (add tries (const u64 1)))))
    (assert_true got)
    (assert_eq_string (call pipe_read rfd (const u64 64)) "batch-pipe")
    (assert_true (call remove_fd loop rfd))
    (call pipe_close_pair pair)
    (call println_string label)
    (return (const unit)))

  (fn test_high_batch
    (params) (ret unit) (effects io alloc abort)
    (let l (call try_opt_loop (const u32 1)))
    (if (le l (const i64 0))
      (do
        (call skip_case "high_batch" (call enosys))
        (return (const unit)))
      (do))
    (assert_eq_u32 (call loop_backend l) (const u32 3))
    (assert_eq_u32 (call loop_provider_requested l) (const u32 3))
    (assert_eq_i64 (call loop_fallback_error l) (const i64 0))
    (assert_eq_u32 (call loop_opt_features l) (const u32 1))
    (assert_eq_u32 (call loop_batch_size l) (const u32 8))
    (assert_eq_u64 (call uring_batch_enters l) (const u64 0))
    (assert_eq_u64 (call uring_batch_submitted l) (const u64 0))
    (assert_eq_u64 (call uring_batch_coalesced l) (const u64 0))
    (assert_eq_u64 (call uring_batch_rejected l) (const u64 0))
    (assert_eq_u64 (call uring_batch_submits l) (const u64 0))
    (assert_eq_u64 (call uring_batch_harvests l) (const u64 0))
    (assert_eq_u64 (call uring_batch_cqes l) (const u64 0))
    (let i (const u64 0))
    (while (lt i (const u64 5)) (do
      (let op (call submit_nop l (add (const u64 100) i) (const i64 5000)))
      (assert_true (gt op (const i64 0)))
      (set i (add i (const u64 1)))))
    ;; Queueing SQEs must not issue per-operation io_uring_enter calls.
    (assert_eq_u64 (call uring_batch_enters l) (const u64 0))
    (assert_eq_u64 (call uring_batch_submitted l) (const u64 0))
    (let fl (call uring_flush l))
    (assert_eq_i64 fl (const i64 5))
    (assert_eq_u64 (call uring_batch_enters l) (const u64 1))
    (assert_eq_u64 (call uring_batch_submitted l) (const u64 5))
    (assert_eq_u64 (call uring_batch_coalesced l) (const u64 4))
    (assert_eq_u64 (call uring_batch_rejected l) (const u64 0))
    (assert_eq_u64 (call uring_batch_submits l) (const u64 1))
    (assert_eq_u64 (call uring_batch_harvests l) (const u64 0))
    (call wait_nops l (const u64 5))
    (assert_eq_u64 (call completion_count l) (const u64 5))
    (let ci (const u64 0))
    (while (lt ci (const u64 5)) (do
      (let ctoken (call completion_token l ci))
      (assert_true (and (ge ctoken (const u64 100))
                        (lt ctoken (const u64 105))))
      (assert_eq_i64 (call completion_result l ci) (const i64 0))
      (assert_eq_i64 (call completion_error l ci) (const i64 0))
      (set ci (add ci (const u64 1)))))
    (assert_true (ge (call uring_batch_harvests l) (const u64 1)))
    (assert_true (ge (call uring_batch_cqes l) (const u64 5)))
    (assert_eq_u64 (call io_uring_pending_requests l) (const u64 0))
    ;; Single-SQE flush keeps the existing flow and does not claim coalescing.
    (let ccl0 (call clear_completions l))
    (assert_eq_u64 ccl0 (const u64 5))
    (let e0 (call uring_batch_enters l))
    (let s0 (call uring_batch_submitted l))
    (let k0 (call uring_batch_coalesced l))
    (let b0 (call uring_batch_submits l))
    (let one (call submit_nop l (const u64 105) (const i64 5000)))
    (assert_true (gt one (const i64 0)))
    (let fl1 (call uring_flush l))
    (assert_eq_i64 fl1 (const i64 1))
    (assert_eq_u64 (call uring_batch_enters l) (add e0 (const u64 1)))
    (assert_eq_u64 (call uring_batch_submitted l) (add s0 (const u64 1)))
    (assert_eq_u64 (call uring_batch_coalesced l) k0)
    (assert_eq_u64 (call uring_batch_submits l) b0)
    (call wait_nops l (const u64 1))
    (let ccl1 (call clear_completions l))
    (assert_eq_u64 ccl1 (const u64 1))
    (call loop_free l)
    (call pass_case "high_batch")
    (return (const unit)))

  (fn test_high_retry
    (params) (ret unit) (effects io alloc abort)
    (let l (call try_opt_loop (const u32 1)))
    (if (le l (const i64 0))
      (do
        (call skip_case "high_retry" (call enosys))
        (return (const unit)))
      (do))
    (call clear_fault_env)
    ;; EINTR once, then the real enter submits all three queued SQEs.
    (let q0 (call submit_nop l (const u64 110) (const i64 5000)))
    (let q1 (call submit_nop l (const u64 111) (const i64 5000)))
    (let q2 (call submit_nop l (const u64 112) (const i64 5000)))
    (assert_true (gt q0 (const i64 0)))
    (assert_true (gt q1 (const i64 0)))
    (assert_true (gt q2 (const i64 0)))
    (let se1 (call env_set "ANIO_IO_URING_BATCH_FORCE_ERRNO"
                 (str.from_i64 (call eintr))))
    (let sc1 (call env_set "ANIO_IO_URING_BATCH_FORCE_COUNT" "1"))
    (let fe1 (call uring_flush l))
    (assert_eq_i64 fe1 (const i64 3))
    (assert_eq_u64 (call uring_batch_enters l) (const u64 2))
    (assert_eq_u64 (call uring_batch_submitted l) (const u64 3))
    (assert_eq_u64 (call uring_batch_coalesced l) (const u64 2))
    (assert_eq_u64 (call uring_batch_rejected l) (const u64 1))
    (call clear_fault_env)
    (call wait_nops l (const u64 3))
    (let cc0 (call clear_completions l))
    (assert_eq_u64 cc0 (const u64 3))
    ;; EBUSY twice, then success.
    (let e0 (call uring_batch_enters l))
    (let s0 (call uring_batch_submitted l))
    (let k0 (call uring_batch_coalesced l))
    (let r0 (call uring_batch_rejected l))
    (let b0 (call submit_nop l (const u64 113) (const i64 5000)))
    (let b1 (call submit_nop l (const u64 114) (const i64 5000)))
    (assert_true (gt b0 (const i64 0)))
    (assert_true (gt b1 (const i64 0)))
    (let se2 (call env_set "ANIO_IO_URING_BATCH_FORCE_ERRNO"
                 (str.from_i64 (call ebusy))))
    (let sc2 (call env_set "ANIO_IO_URING_BATCH_FORCE_COUNT" "2"))
    (let fe2 (call uring_flush l))
    (assert_eq_i64 fe2 (const i64 2))
    (assert_eq_u64 (call uring_batch_enters l) (add e0 (const u64 3)))
    (assert_eq_u64 (call uring_batch_submitted l) (add s0 (const u64 2)))
    (assert_eq_u64 (call uring_batch_coalesced l) (add k0 (const u64 1)))
    (assert_eq_u64 (call uring_batch_rejected l) (add r0 (const u64 2)))
    (call clear_fault_env)
    (call wait_nops l (const u64 2))
    (let cc1 (call clear_completions l))
    (assert_eq_u64 cc1 (const u64 2))
    (call loop_free l)
    (call pass_case "high_retry")
    (return (const unit)))

  (fn test_raw_batch
    (params) (ret unit) (effects io alloc abort)
    (let l (call try_opt_loop (const u32 65)))
    (if (le l (const i64 0))
      (do
        (call skip_case "raw_batch" (call enosys))
        (return (const unit)))
      (do))
    (assert_eq_u32 (call loop_backend l) (const u32 3))
    ;; Internal raw wake-arming submits at setup are not counted.
    (assert_eq_u64 (call uring_batch_enters l) (const u64 0))
    (assert_eq_u64 (call uring_batch_submitted l) (const u64 0))
    (assert_eq_u64 (call uring_batch_coalesced l) (const u64 0))
    (assert_eq_u64 (call uring_batch_rejected l) (const u64 0))
    (let i (const u64 0))
    (while (lt i (const u64 4)) (do
      (let op (call submit_nop l (add (const u64 200) i) (const i64 5000)))
      (assert_true (gt op (const i64 0)))
      (set i (add i (const u64 1)))))
    (assert_eq_u64 (call uring_batch_enters l) (const u64 0))
    (let fl (call uring_flush l))
    (assert_eq_i64 fl (const i64 4))
    (assert_eq_u64 (call uring_batch_enters l) (const u64 1))
    (assert_eq_u64 (call uring_batch_submitted l) (const u64 4))
    (assert_eq_u64 (call uring_batch_coalesced l) (const u64 3))
    (assert_eq_u64 (call uring_batch_rejected l) (const u64 0))
    (assert_eq_u64 (call uring_batch_submits l) (const u64 1))
    (call wait_nops l (const u64 4))
    (assert_true (ge (call uring_batch_harvests l) (const u64 1)))
    (assert_true (ge (call uring_batch_cqes l) (const u64 4)))
    (let ci (const u64 0))
    (while (lt ci (const u64 4)) (do
      (assert_eq_i64 (call completion_result l ci) (const i64 0))
      (assert_eq_i64 (call completion_error l ci) (const i64 0))
      (set ci (add ci (const u64 1)))))
    (let cc0 (call clear_completions l))
    (assert_eq_u64 cc0 (const u64 4))
    ;; Single raw SQE flush: enters +1, submitted +1, no coalescing.
    (let e0 (call uring_batch_enters l))
    (let s0 (call uring_batch_submitted l))
    (let k0 (call uring_batch_coalesced l))
    (let r0 (call uring_batch_rejected l))
    (let one (call submit_nop l (const u64 204) (const i64 5000)))
    (assert_true (gt one (const i64 0)))
    (let fl1 (call uring_flush l))
    (assert_eq_i64 fl1 (const i64 1))
    (assert_eq_u64 (call uring_batch_enters l) (add e0 (const u64 1)))
    (assert_eq_u64 (call uring_batch_submitted l) (add s0 (const u64 1)))
    (assert_eq_u64 (call uring_batch_coalesced l) k0)
    (assert_eq_u64 (call uring_batch_rejected l) r0)
    (call wait_nops l (const u64 1))
    (let cc1 (call clear_completions l))
    (assert_eq_u64 cc1 (const u64 1))
    (assert_eq_u64 (call io_uring_pending_requests l) (const u64 0))
    (call loop_free l)
    (call pass_case "raw_batch")
    (return (const unit)))

  (fn test_raw_partial_retry
    (params) (ret unit) (effects io alloc abort)
    (let l (call try_opt_loop (const u32 65)))
    (if (le l (const i64 0))
      (do
        (call skip_case "raw_partial_retry" (call enosys))
        (return (const unit)))
      (do))
    (call clear_fault_env)
    ;; Cap each raw enter at 2 SQEs: 3 queued -> enters 2, coalesced 1,
    ;; one partial-submission rejection, all 3 accepted.
    (let sm (call env_set "ANIO_IO_URING_BATCH_MAX_SUBMIT" "2"))
    (let p0 (call submit_nop l (const u64 210) (const i64 5000)))
    (let p1 (call submit_nop l (const u64 211) (const i64 5000)))
    (let p2 (call submit_nop l (const u64 212) (const i64 5000)))
    (assert_true (gt p0 (const i64 0)))
    (assert_true (gt p1 (const i64 0)))
    (assert_true (gt p2 (const i64 0)))
    (let fp (call uring_flush l))
    (assert_eq_i64 fp (const i64 3))
    (assert_eq_u64 (call uring_batch_enters l) (const u64 2))
    (assert_eq_u64 (call uring_batch_submitted l) (const u64 3))
    (assert_eq_u64 (call uring_batch_coalesced l) (const u64 1))
    (assert_eq_u64 (call uring_batch_rejected l) (const u64 1))
    (call clear_fault_env)
    (call wait_nops l (const u64 3))
    (let cc0 (call clear_completions l))
    (assert_eq_u64 cc0 (const u64 3))
    ;; EINTR on the raw ring is retried.
    (let e0 (call uring_batch_enters l))
    (let s0 (call uring_batch_submitted l))
    (let k0 (call uring_batch_coalesced l))
    (let r0 (call uring_batch_rejected l))
    (let q0 (call submit_nop l (const u64 213) (const i64 5000)))
    (let q1 (call submit_nop l (const u64 214) (const i64 5000)))
    (assert_true (gt q0 (const i64 0)))
    (assert_true (gt q1 (const i64 0)))
    (let se1 (call env_set "ANIO_IO_URING_BATCH_FORCE_ERRNO"
                 (str.from_i64 (call eintr))))
    (let sc1 (call env_set "ANIO_IO_URING_BATCH_FORCE_COUNT" "1"))
    (let fe (call uring_flush l))
    (assert_eq_i64 fe (const i64 2))
    (assert_eq_u64 (call uring_batch_enters l) (add e0 (const u64 2)))
    (assert_eq_u64 (call uring_batch_submitted l) (add s0 (const u64 2)))
    (assert_eq_u64 (call uring_batch_coalesced l) (add k0 (const u64 1)))
    (assert_eq_u64 (call uring_batch_rejected l) (add r0 (const u64 1)))
    (call clear_fault_env)
    (call wait_nops l (const u64 2))
    (let cc1 (call clear_completions l))
    (assert_eq_u64 cc1 (const u64 2))
    ;; EBUSY on the raw ring is retried.
    (let e1 (call uring_batch_enters l))
    (let s1 (call uring_batch_submitted l))
    (let k1 (call uring_batch_coalesced l))
    (let r1 (call uring_batch_rejected l))
    (let u0 (call submit_nop l (const u64 215) (const i64 5000)))
    (let u1 (call submit_nop l (const u64 216) (const i64 5000)))
    (assert_true (gt u0 (const i64 0)))
    (assert_true (gt u1 (const i64 0)))
    (let se2 (call env_set "ANIO_IO_URING_BATCH_FORCE_ERRNO"
                 (str.from_i64 (call ebusy))))
    (let sc2 (call env_set "ANIO_IO_URING_BATCH_FORCE_COUNT" "1"))
    (let fbusy (call uring_flush l))
    (assert_eq_i64 fbusy (const i64 2))
    (assert_eq_u64 (call uring_batch_enters l) (add e1 (const u64 2)))
    (assert_eq_u64 (call uring_batch_submitted l) (add s1 (const u64 2)))
    (assert_eq_u64 (call uring_batch_coalesced l) (add k1 (const u64 1)))
    (assert_eq_u64 (call uring_batch_rejected l) (add r1 (const u64 1)))
    (call clear_fault_env)
    (call wait_nops l (const u64 2))
    (let cc2 (call clear_completions l))
    (assert_eq_u64 cc2 (const u64 2))
    (assert_eq_u64 (call io_uring_pending_requests l) (const u64 0))
    (call loop_free l)
    (call pass_case "raw_partial_retry")
    (return (const unit)))

  (fn test_linked_chain_batch
    (params) (ret unit) (effects io alloc abort)
    (let l (call try_opt_loop (const u32 65)))
    (if (le l (const i64 0))
      (do
        (call skip_case "linked_chain_batch" (call enosys))
        (return (const unit)))
      (do))
    (let pair (call make_tcp_pair l))
    (let cfd (call pair_client pair))
    (let afd (call pair_peer pair))
    (let buf (bytes.new (const u64 64)))
    (let bl (bytes.set_len buf (const u64 64)))
    (assert_true bl)
    (let bc (bytes.copy_from_str buf (const u64 0) "batch-chain-payload"
                                 (const u64 0) (const u64 19)))
    (assert_true bc)
    ;; Drain any internal wake/poll SQEs queued by pair setup before measuring
    ;; the linked-chain batch deltas.
    (let drain0 (call uring_flush l))
    (assert_true (ge drain0 (const i64 0)))
    (let e0 (call uring_batch_enters l))
    (let s0 (call uring_batch_submitted l))
    (let k0 (call uring_batch_coalesced l))
    (let r0 (call uring_batch_rejected l))
    (let chain (call submit_write_shutdown_close l cfd buf (const u64 19)
                      (const u64 18446744073709551615) (const u32 1)
                      (const u32 0) (const u64 310) (const i64 5000)))
    (assert_true (gt chain (const i64 0)))
    (let nop (call submit_nop l (const u64 311) (const i64 5000)))
    (assert_true (gt nop (const i64 0)))
    (let fl (call uring_flush l))
    (assert_eq_i64 fl (const i64 4))
    (assert_eq_u64 (call uring_batch_enters l) (add e0 (const u64 1)))
    (assert_eq_u64 (call uring_batch_submitted l) (add s0 (const u64 4)))
    (assert_eq_u64 (call uring_batch_coalesced l) (add k0 (const u64 3)))
    (assert_eq_u64 (call uring_batch_rejected l) r0)
    (call wait_chain_done l chain)
    (assert_eq_u32 (call uring_chain_state l chain) (const u32 2))
    (assert_eq_i64 (call uring_chain_error l chain) (const i64 0))
    (assert_eq_i64 (call uring_chain_failed_index l chain) (const i64 -1))
    (assert_eq_u32 (call uring_chain_ops l chain) (const u32 3))
    (assert_eq_u32 (call uring_chain_completed l chain) (const u32 3))
    (assert_eq_u32 (call uring_chain_cancelled l chain) (const u32 0))
    (assert_eq_u64 (call uring_link_chains l) (const u64 1))
    (assert_eq_u64 (call uring_link_chains_completed l) (const u64 1))
    (assert_eq_u64 (call uring_link_chains_failed l) (const u64 0))
    (let tries (const u64 0))
    (while (and (lt (call completion_count l) (const u64 4))
                (lt tries (const u64 200))) (do
      (let p (call poll l (const i64 10)))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 (call completion_count l) (const u64 4))
    (let ci (const u64 0))
    (while (lt ci (const u64 4)) (do
      (assert_eq_i64 (call completion_error l ci) (const i64 0))
      (set ci (add ci (const u64 1)))))
    (let got (const bool false))
    (let rd (const u64 0))
    (let data "")
    (while (and (not got) (lt rd (const u64 100))) (do
      (set data (call recv afd (const u64 64)))
      (if (eq (str.len data) (const u64 19))
        (do (set got (const bool true)))
        (do (let pp (call poll l (const i64 5)))))
      (set rd (add rd (const u64 1)))))
    (assert_true got)
    (assert_eq_string data "batch-chain-payload")
    (call close afd)
    (let cc0 (call clear_completions l))
    (assert_eq_u64 cc0 (const u64 4))
    ;; Linked chain failure inside a batch: write succeeds, shutdown fails on
    ;; a pipe with ENOTSOCK, close is cancelled with 125; the batched NOP
    ;; still completes.
    (let ppair (call pipe_create))
    (assert_true (gt ppair (const i64 0)))
    (let pwfd (call pipe_write_fd ppair))
    (let drain1 (call uring_flush l))
    (assert_true (ge drain1 (const i64 0)))
    (let be0 (call uring_batch_enters l))
    (let bs0 (call uring_batch_submitted l))
    (let bk0 (call uring_batch_coalesced l))
    (let br0 (call uring_batch_rejected l))
    (let badchain (call submit_write_shutdown_close l pwfd buf (const u64 5)
                         (const u64 18446744073709551615) (const u32 1)
                         (const u32 0) (const u64 312) (const i64 5000)))
    (assert_true (gt badchain (const i64 0)))
    (let nop2 (call submit_nop l (const u64 313) (const i64 5000)))
    (assert_true (gt nop2 (const i64 0)))
    (let fl2 (call uring_flush l))
    (assert_eq_i64 fl2 (const i64 4))
    (assert_eq_u64 (call uring_batch_enters l) (add be0 (const u64 1)))
    (assert_eq_u64 (call uring_batch_submitted l) (add bs0 (const u64 4)))
    (assert_eq_u64 (call uring_batch_coalesced l) (add bk0 (const u64 3)))
    (assert_eq_u64 (call uring_batch_rejected l) br0)
    (call wait_chain_done l badchain)
    (assert_eq_u32 (call uring_chain_state l badchain) (const u32 3))
    (assert_eq_i64 (call uring_chain_error l badchain) (call enotsock))
    (assert_eq_i64 (call uring_chain_failed_index l badchain) (const i64 1))
    (assert_eq_u32 (call uring_chain_ops l badchain) (const u32 3))
    (assert_eq_u32 (call uring_chain_cancelled l badchain) (const u32 1))
    (assert_eq_u64 (call uring_link_chains_failed l) (const u64 1))
    (assert_eq_u64 (call uring_link_chains_completed l) (const u64 1))
    (assert_eq_u64 (call uring_link_cancelled_ops l) (const u64 1))
    (assert_eq_u64 (call uring_skip_success_submits l) (const u64 0))
    (assert_eq_u64 (call uring_skip_success_errors l) (const u64 0))
    (call pipe_close_pair ppair)
    (let cc1 (call clear_completions l))
    (assert_true (ge cc1 (const u64 4)))
    (bytes.free buf)
    (assert_eq_u64 (call io_uring_pending_requests l) (const u64 0))
    (call loop_free l)
    (call pass_case "linked_chain_batch")
    (return (const unit)))

  (fn assert_zero_batch_counters
    (params (loop i64)) (ret unit) (effects io alloc abort)
    (assert_eq_u64 (call uring_batch_enters loop) (const u64 0))
    (assert_eq_u64 (call uring_batch_submitted loop) (const u64 0))
    (assert_eq_u64 (call uring_batch_coalesced loop) (const u64 0))
    (assert_eq_u64 (call uring_batch_rejected loop) (const u64 0))
    (assert_eq_u64 (call uring_batch_submits loop) (const u64 0))
    (assert_eq_u64 (call uring_batch_harvests loop) (const u64 0))
    (assert_eq_u64 (call uring_batch_cqes loop) (const u64 0))
    (return (const unit)))

  (fn test_epoll_fallback_parity
    (params) (ret unit) (effects io alloc abort)
    ;; Plain epoll loop: batch APIs report zero and flush is not coalescing.
    (let le (call loop_new_with_backend (const u32 1)))
    (assert_true (gt le (const i64 0)))
    (call assert_zero_batch_counters le)
    (assert_eq_u32 (call loop_opt_features le) (const u32 0))
    (assert_eq_u32 (call loop_batch_size le) (const u32 0))
    (let fl (call uring_flush le))
    (assert_eq_i64 fl (const i64 0))
    (assert_false (call uring_set_batch_size le (const u32 8)))
    (assert_eq_i64 (call submit_nop le (const u64 400) (const i64 100))
                   (const i64 -1))
    (assert_eq_i64 (call os_errno) (call enosys))
    (call assert_zero_batch_counters le)
    (call shared_parity le (const u32 1) "epoll parity ok")
    (call assert_zero_batch_counters le)
    (call loop_free le)
    ;; ANIO_IO_URING_DISABLE=1 fallback loop records ENOSYS/reason 1.
    (let sd (call env_set "ANIO_IO_URING_DISABLE" "1"))
    (let lf (call loop_new_uring_opts (const u32 65) (const u32 8)))
    (assert_true (gt lf (const i64 0)))
    (assert_eq_u32 (call loop_backend lf) (const u32 1))
    (assert_eq_u32 (call loop_provider_requested lf) (const u32 3))
    (assert_eq_i64 (call loop_fallback_error lf) (call enosys))
    (assert_eq_u32 (call loop_fallback_reason lf) (const u32 1))
    (assert_eq_u32 (call loop_opt_features lf) (const u32 0))
    (assert_eq_u32 (call loop_batch_size lf) (const u32 0))
    (call assert_zero_batch_counters lf)
    (let flf (call uring_flush lf))
    (assert_eq_i64 flf (const i64 0))
    (assert_eq_i64 (call submit_nop lf (const u64 401) (const i64 100))
                   (const i64 -1))
    (assert_eq_i64 (call os_errno) (call enosys))
    (assert_false (call uring_set_batch_size lf (const u32 8)))
    (call assert_zero_batch_counters lf)
    (call shared_parity lf (const u32 1) "uring-batch fallback parity ok")
    (call assert_zero_batch_counters lf)
    (call loop_free lf)
    (let su (call env_set "ANIO_IO_URING_DISABLE" "0"))
    ;; Feature-disabled opt loop falls back with reason 10 and zero coalescing.
    (let so (call env_set "ANIO_IO_URING_OPT_DISABLE" "1"))
    (let lo (call loop_new_uring_opts (const u32 1) (const u32 8)))
    (assert_true (gt lo (const i64 0)))
    (assert_eq_u32 (call loop_backend lo) (const u32 1))
    (assert_eq_i64 (call loop_fallback_error lo) (call eopnotsupp))
    (assert_eq_u32 (call loop_fallback_reason lo) (const u32 10))
    (call assert_zero_batch_counters lo)
    (call loop_free lo)
    (let sr (call env_set "ANIO_IO_URING_OPT_DISABLE" "0"))
    (call pass_case "epoll_fallback_parity")
    (return (const unit)))

  (fn test_boundaries_negatives
    (params) (ret unit) (effects io alloc abort)
    ;; Invalid/freed loops.
    (assert_eq_u64 (call uring_batch_enters (const i64 0)) (const u64 0))
    (assert_eq_u64 (call uring_batch_submitted (const i64 0)) (const u64 0))
    (assert_eq_u64 (call uring_batch_coalesced (const i64 0)) (const u64 0))
    (assert_eq_u64 (call uring_batch_rejected (const i64 0)) (const u64 0))
    (assert_eq_u64 (call uring_batch_submits (const i64 0)) (const u64 0))
    (assert_eq_i64 (call uring_flush (const i64 0)) (const i64 -1))
    (assert_eq_i64 (call os_errno) (call ebadf))
    (assert_false (call uring_set_batch_size (const i64 0) (const u32 4)))
    (let lbt (call try_opt_loop (const u32 1)))
    (if (le lbt (const i64 0))
      (do
        (call skip_case "boundaries_negatives" (call enosys))
        (return (const unit)))
      (do))
    ;; Batch size bounds and reset.
    (assert_true (call uring_set_batch_size lbt (const u32 1)))
    (assert_eq_u32 (call loop_batch_size lbt) (const u32 1))
    (assert_true (call uring_set_batch_size lbt (const u32 64)))
    (assert_eq_u32 (call loop_batch_size lbt) (const u32 64))
    (assert_true (call uring_set_batch_size lbt (const u32 0)))
    (assert_eq_u32 (call loop_batch_size lbt) (const u32 64))
    (assert_false (call uring_set_batch_size lbt (const u32 65)))
    (assert_eq_i64 (call os_errno) (call einval))
    (assert_false (call uring_set_batch_size lbt (const u32 4294967295)))
    (assert_eq_i64 (call os_errno) (call einval))
    ;; Empty flush leaves the counters untouched.
    (let fe (call uring_flush lbt))
    (assert_eq_i64 fe (const i64 0))
    (assert_eq_u64 (call uring_batch_enters lbt) (const u64 0))
    (assert_eq_u64 (call uring_batch_submitted lbt) (const u64 0))
    (assert_eq_u64 (call uring_batch_coalesced lbt) (const u64 0))
    (assert_eq_u64 (call uring_batch_rejected lbt) (const u64 0))
    ;; Fatal (non-retryable) rejection records rejected and leaves SQEs queued
    ;; so the next flush submits them without losing work.
    (call clear_fault_env)
    (let n0 (call submit_nop lbt (const u64 120) (const i64 5000)))
    (let n1 (call submit_nop lbt (const u64 121) (const i64 5000)))
    (let n2 (call submit_nop lbt (const u64 122) (const i64 5000)))
    (assert_true (gt n0 (const i64 0)))
    (assert_true (gt n1 (const i64 0)))
    (assert_true (gt n2 (const i64 0)))
    (let se0 (call env_set "ANIO_IO_URING_BATCH_FORCE_ERRNO"
                  (str.from_i64 (call einval))))
    (let sc0 (call env_set "ANIO_IO_URING_BATCH_FORCE_COUNT" "1"))
    (let ff (call uring_flush lbt))
    (assert_eq_i64 ff (const i64 -1))
    (assert_eq_i64 (call os_errno) (call einval))
    (assert_eq_u64 (call uring_batch_enters lbt) (const u64 1))
    (assert_eq_u64 (call uring_batch_submitted lbt) (const u64 0))
    (assert_eq_u64 (call uring_batch_coalesced lbt) (const u64 0))
    (assert_eq_u64 (call uring_batch_rejected lbt) (const u64 1))
    (call clear_fault_env)
    (let fr (call uring_flush lbt))
    (assert_eq_i64 fr (const i64 3))
    (assert_eq_u64 (call uring_batch_enters lbt) (const u64 2))
    (assert_eq_u64 (call uring_batch_submitted lbt) (const u64 3))
    (assert_eq_u64 (call uring_batch_coalesced lbt) (const u64 2))
    (assert_eq_u64 (call uring_batch_rejected lbt) (const u64 1))
    (call wait_nops lbt (const u64 3))
    (let cc (call clear_completions lbt))
    (assert_eq_u64 cc (const u64 3))
    (call loop_free lbt)
    ;; Freed handle is rejected and counters read zero.
    (assert_eq_u64 (call uring_batch_enters lbt) (const u64 0))
    (assert_eq_u64 (call uring_batch_submitted lbt) (const u64 0))
    (assert_eq_u64 (call uring_batch_coalesced lbt) (const u64 0))
    (assert_eq_u64 (call uring_batch_rejected lbt) (const u64 0))
    (assert_eq_i64 (call uring_flush lbt) (const i64 -1))
    (assert_eq_i64 (call os_errno) (call ebadf))
    (assert_false (call uring_set_batch_size lbt (const u32 4)))
    (call pass_case "boundaries_negatives")
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc abort)
    (let fd0 (call count_fds))
    (call clear_fault_env)
    (call test_high_batch)
    (call test_high_retry)
    (call test_raw_batch)
    (call test_raw_partial_retry)
    (call test_linked_chain_batch)
    (call test_epoll_fallback_parity)
    (call test_boundaries_negatives)
    (let fd1 (call count_fds))
    (assert_eq_u64 fd1 fd0)
    (call pass_case "fd_leak")
    (call println_string "URING_BATCH_OK")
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
    src = tmp / "anio_uring_batch_smoke.anl"
    src.write_text(source, encoding="utf-8")
    env = base_env()
    iout, _ = run_impl(ANLANG, src, tmp, "interpreter", env)
    if b"URING_BATCH_OK" not in iout:
        fail("interpreter output missing URING_BATCH_OK", iout)

    exe = tmp / "anio_uring_batch_smoke"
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
        if f"URING_BATCH_PASS case={case}" not in text and \
                f"URING_BATCH_SKIP case={case}" not in text:
            fail(f"missing per-case marker for {case}", text)
    for required in ("epoll parity ok", "uring-batch fallback parity ok",
                     "URING_BATCH_OK"):
        if required not in text:
            fail(f"missing marker: {required}", text)

    # Explicit ANIO_IO_URING_DISABLE=1 process: positive io_uring cases are
    # truthfully skipped and the fallback path still reports parity/zero
    # coalescing counters. Compare interpreter and native output.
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
    for required in ("URING_BATCH_SKIP case=high_batch",
                     "URING_BATCH_SKIP case=raw_batch",
                     "URING_BATCH_PASS case=epoll_fallback_parity",
                     "URING_BATCH_PASS case=boundaries_negatives",
                     "uring-batch fallback parity ok",
                     "URING_BATCH_OK"):
        if required not in dtext:
            fail(f"disabled output missing marker: {required}", dtext)
    print("sanitizer check:",
          "LSan/ASan preload" if libasan else "libasan not found (skipped)")
    return text


def main():
    if not ANLANG.is_file():
        fail(f"anlangc not found at {ANLANG}; set ANLANG_ROOT")
    for path in (ANIO, ANIO_TCP, ANIO_PIPE):
        if not path.is_file():
            fail(f"anio module missing at {path}")
    with tempfile.TemporaryDirectory(prefix="anio_uring_batch_") as td:
        run_functional(Path(td))
    print("anio uring batch smoke ok")


if __name__ == "__main__":
    main()
