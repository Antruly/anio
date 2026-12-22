#!/usr/bin/env python3
"""Smoke-test iosqe_io_link chains and IOSQE_CQE_SKIP_SUCCESS.

Runs a generated AnLang program in interpreter (`anlangc run`) and native
(`anlangc build`) modes with identical output, plus an AddressSanitizer/
LeakSanitizer native pass when libasan is available. Covers:

- linked write->shutdown->close success on io_uring, epoll and explicit epoll
  fallback (ANIO_IO_URING_DISABLE=1), including CQE_SKIP_SUCCESS on write and
  shutdown (only the terminal close completion is reported);
- chain failure short-circuit at op 0 (bad write) and op 1 (shutdown on a pipe)
  with stable chain error/index/completed/cancelled status and
  err_chain_cancelled() (125) for skipped follow-up ops, and with the
  follow-up close confirmed not executed;
- standalone IOSQE_CQE_SKIP_SUCCESS success (no CQE/completion/ready entry) and
  failure (EBADF reported), with skip-success counters and armed op state;
- boundary/negative validation (bad loop, fd, buffer/len, how, skip mask, SQE
  flags, deadlines, chain status lookups, capability probe arguments);
- provider facade forwarders from module anio.uring.

Run from the repository root:
    python3 tests/anio_uring_link_smoke.py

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
ANIO_TCP = REPO / "src" / "anio_tcp.anl"
ANIO_PIPE = REPO / "src" / "anio_pipe.anl"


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


def make_source():
    anio = str(ANIO)
    anio_uring = str(ANIO_URING)
    anio_tcp = str(ANIO_TCP)
    anio_pipe = str(ANIO_PIPE)
    source = f'''(anl 1
  (module anio_uring_link_smoke)
  (import "{anio}"
    (only loop_new_with_backend loop_free loop_backend
          loop_fallback_error loop_provider_requested
          poll ready_count ready_token ready_events ready_result ready_error
          ready_op add_fd remove_fd event_read event_write event_error
          op_state op_result op_error
          completion_count completion_op completion_result completion_error
          clear_completions
          submit_write_ex submit_shutdown submit_close_ex
          submit_write_shutdown_close uring_flush
          iosqe_io_link iosqe_cqe_skip_success err_chain_cancelled
          uring_chain_state uring_chain_state_pending uring_chain_state_completed
          uring_chain_state_failed uring_chain_error uring_chain_failed_index
          uring_chain_ops uring_chain_completed uring_chain_cancelled
          uring_chain_op_id
          uring_link_chains uring_link_chains_completed uring_link_chains_failed
          uring_link_cancelled_ops uring_skip_success_submits
          uring_skip_success_errors
          uring_link_feature_link uring_link_feature_skip_success
          io_uring_link_probe io_uring_link_capabilities
          io_uring_link_capability_error))
  (import "{anio_uring}"
    (only (iosqe_io_link u_iosqe_link)
          (err_chain_cancelled u_err_chain_cancelled)
          (submit_write_shutdown_close u_submit_chain)
          (uring_chain_state u_chain_state)
          (io_uring_link_probe u_link_probe)))
  (import "{anio_tcp}"
    (only listen_v4 socket_v4 local_port accept recv send close))
  (import "{anio_pipe}"
    (only (create pipe_create) (read_fd pipe_read_fd) (write_fd pipe_write_fd)
          (read pipe_read) (write pipe_write) (close_pair pipe_close_pair)
          (close pipe_close)))
  (import "std/os.anl"
    (only connect_v4 socket_error fd_close (errno os_errno)))
  (import "std/errno.anl"
    (only ebadf einval enosys enotsock eopnotsupp))
  (import "std/env.anl" (only (set env_set)))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32
          assert_eq_string))
  (import "std/string.anl" (only println_string))

  (fn make_tcp_pair (params (loop i64)) (ret i64) (effects io alloc abort)
    (let lfd (call listen_v4 "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (call local_port lfd))
    (assert_true (gt port (const i64 0)))
    (let cfd (call socket_v4))
    (assert_true (gt cfd (const i64 0)))
    (let cr (call connect_v4 cfd "127.0.0.1" (cast wrap u32 port)))
    (if (ne cr (const i64 0))
      (do
        (call assert_true (call add_fd loop cfd (call event_write) (const u64 7001)))
        (let gotw (const bool false))
        (let tw (const u64 0))
        (while (and (not gotw) (lt tw (const u64 200))) (do
          (let pw (call poll loop (const i64 10)))
          (let ri (const u64 0))
          (while (lt ri (cast wrap u64 (call ready_count loop))) (do
            (if (eq (call ready_token loop ri) (const u64 7001))
              (do (set gotw (const bool true)))
              (do (const unit)))
            (set ri (add ri (const u64 1)))))
          (set tw (add tw (const u64 1)))))
        (call assert_true gotw)
        (call assert_true (call remove_fd loop cfd)))
      (do (const unit)))
    (let se (call socket_error cfd))
    (assert_eq_i64 se (const i64 0))
    (call assert_true (call add_fd loop lfd (call event_read) (const u64 7002)))
    (let gotr (const bool false))
    (let tr (const u64 0))
    (while (and (not gotr) (lt tr (const u64 200))) (do
      (let pr (call poll loop (const i64 10)))
      (let ri2 (const u64 0))
      (while (lt ri2 (cast wrap u64 (call ready_count loop))) (do
        (if (eq (call ready_token loop ri2) (const u64 7002))
          (do (set gotr (const bool true)))
          (do (const unit)))
        (set ri2 (add ri2 (const u64 1)))))
      (set tr (add tr (const u64 1)))))
    (call assert_true gotr)
    (let ra (call remove_fd loop lfd))
    (assert_true ra)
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

  (fn wait_chain_success (params (loop i64) (chain i64)) (ret unit)
    (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (eq (call uring_chain_state loop chain) (const u32 1))
                (lt tries (const u64 300))) (do
      (let p (call poll loop (const i64 10)))
      (set tries (add tries (const u64 1)))))
    (return (const unit)))

  (fn wait_chain_failed (params (loop i64) (chain i64) (want_cancel u32))
    (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (or (ne (call uring_chain_state loop chain) (const u32 3))
                    (ne (call uring_chain_cancelled loop chain) want_cancel))
                (lt tries (const u64 300))) (do
      (let p (call poll loop (const i64 10)))
      (set tries (add tries (const u64 1)))))
    (return (const unit)))

  (fn chain_success_body
    (params (loop i64) (actual u32) (label string)) (ret unit)
    (effects io alloc abort)
    (let pair (call make_tcp_pair loop))
    (let cfd (call pair_client pair))
    (let afd (call pair_peer pair))
    (let b (bytes.new (const u64 64)))
    (let bl (bytes.set_len b (const u64 64)))
    (assert_true bl)
    (let bc (bytes.copy_from_str b (const u64 0) "chain-payload"
                                 (const u64 0) (const u64 13)))
    (assert_true bc)
    (let chain (call submit_write_shutdown_close loop cfd b (const u64 13)
                      (const u64 18446744073709551615) (const u32 1)
                      (const u32 3) (const u64 101) (const i64 5000)))
    (assert_true (gt chain (const i64 0)))
    (if (eq actual (const u32 3))
      (do (let fl (call uring_flush loop))
          (assert_true (ge fl (const i64 0))))
      (do (const unit)))
    (call wait_chain_success loop chain)
    (assert_eq_u32 (call uring_chain_state loop chain) (const u32 2))
    (assert_eq_u32 (call uring_chain_state_completed) (const u32 2))
    (assert_eq_i64 (call uring_chain_error loop chain) (const i64 0))
    (assert_eq_i64 (call uring_chain_failed_index loop chain) (const i64 -1))
    (assert_eq_u32 (call uring_chain_ops loop chain) (const u32 3))
    (assert_eq_u32 (call uring_chain_completed loop chain) (const u32 3))
    (assert_eq_u32 (call uring_chain_cancelled loop chain) (const u32 0))
    (let op0 (call uring_chain_op_id loop chain (const u32 0)))
    (let op1 (call uring_chain_op_id loop chain (const u32 1)))
    (let op2 (call uring_chain_op_id loop chain (const u32 2)))
    (assert_true (gt op0 (const i64 0)))
    (assert_true (gt op1 (const i64 0)))
    (assert_true (gt op2 (const i64 0)))
    (assert_eq_i64 (call uring_chain_op_id loop chain (const u32 3)) (const i64 0))
    (assert_eq_u32 (call op_state loop op0) (const u32 2))
    (assert_eq_u32 (call op_state loop op1) (const u32 2))
    (assert_eq_u32 (call op_state loop op2) (const u32 2))
    ; write/shutdown used CQE_SKIP_SUCCESS: only the terminal close reports.
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_i64 (call completion_op loop (const u64 0)) op2)
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (assert_eq_u64 (call uring_link_chains loop) (const u64 1))
    (assert_eq_u64 (call uring_link_chains_completed loop) (const u64 1))
    (assert_eq_u64 (call uring_link_chains_failed loop) (const u64 0))
    (assert_eq_u64 (call uring_link_cancelled_ops loop) (const u64 0))
    (assert_eq_u64 (call uring_skip_success_submits loop) (const u64 2))
    (assert_eq_u64 (call uring_skip_success_errors loop) (const u64 0))
    (let got (const bool false))
    (let tries (const u64 0))
    (let data "")
    (while (and (not got) (lt tries (const u64 100))) (do
      (set data (call recv afd (const u64 64)))
      (if (eq (str.len data) (const u64 13))
        (do (set got (const bool true)))
        (do (let pp (call poll loop (const i64 5)))))
      (set tries (add tries (const u64 1)))))
    (assert_true got)
    (assert_eq_string data "chain-payload")
    (let cc (call clear_completions loop))
    (call close afd)
    (bytes.free b)
    (call println_string (str.concat "chain success ok " label))
    (return (const unit)))

  (fn chain_fail_first_body
    (params (loop i64) (actual u32) (label string)) (ret unit)
    (effects io alloc abort)
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let b (bytes.new (const u64 16)))
    (let bl (bytes.set_len b (const u64 16)))
    (assert_true bl)
    (let bc (bytes.copy_from_str b (const u64 0) "bad" (const u64 0) (const u64 3)))
    (assert_true bc)
    (let chain (call submit_write_shutdown_close loop rfd b (const u64 3)
                      (const u64 18446744073709551615) (const u32 1)
                      (const u32 0) (const u64 201) (const i64 5000)))
    (assert_true (gt chain (const i64 0)))
    (call wait_chain_failed loop chain (const u32 2))
    (assert_eq_u32 (call uring_chain_state loop chain) (const u32 3))
    (assert_eq_i64 (call uring_chain_error loop chain) (call ebadf))
    (assert_eq_i64 (call uring_chain_failed_index loop chain) (const i64 0))
    (assert_eq_u32 (call uring_chain_ops loop chain) (const u32 3))
    (assert_eq_u32 (call uring_chain_completed loop chain) (const u32 0))
    (assert_eq_u32 (call uring_chain_cancelled loop chain) (const u32 2))
    (let op0 (call uring_chain_op_id loop chain (const u32 0)))
    (let op1 (call uring_chain_op_id loop chain (const u32 1)))
    (let op2 (call uring_chain_op_id loop chain (const u32 2)))
    (assert_eq_u64 (call completion_count loop) (const u64 3))
    (assert_eq_i64 (call completion_op loop (const u64 0)) op0)
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call ebadf))
    (assert_eq_i64 (call completion_op loop (const u64 1)) op1)
    (assert_eq_i64 (call completion_result loop (const u64 1)) (const i64 -1))
    (assert_eq_i64 (call completion_error loop (const u64 1)) (call err_chain_cancelled))
    (assert_eq_i64 (call completion_op loop (const u64 2)) op2)
    (assert_eq_i64 (call completion_result loop (const u64 2)) (const i64 -1))
    (assert_eq_i64 (call completion_error loop (const u64 2)) (call err_chain_cancelled))
    (assert_eq_u64 (call uring_link_chains loop) (const u64 1))
    (assert_eq_u64 (call uring_link_chains_failed loop) (const u64 1))
    (assert_eq_u64 (call uring_link_cancelled_ops loop) (const u64 2))
    ; close was short-circuited, so the descriptor is still open.
    (assert_true (call fd_close rfd))
    (assert_true (call fd_close wfd))
    (let cc (call clear_completions loop))
    (bytes.free b)
    (call println_string (str.concat "chain failure first ok " label))
    (return (const unit)))

  (fn chain_fail_middle_body
    (params (loop i64) (actual u32) (label string)) (ret unit)
    (effects io alloc abort)
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let b (bytes.new (const u64 16)))
    (let bl (bytes.set_len b (const u64 16)))
    (assert_true bl)
    (let bc (bytes.copy_from_str b (const u64 0) "part" (const u64 0) (const u64 4)))
    (assert_true bc)
    (let chain (call submit_write_shutdown_close loop wfd b (const u64 4)
                      (const u64 18446744073709551615) (const u32 1)
                      (const u32 0) (const u64 202) (const i64 5000)))
    (assert_true (gt chain (const i64 0)))
    (call wait_chain_failed loop chain (const u32 1))
    (assert_eq_u32 (call uring_chain_state loop chain) (const u32 3))
    (assert_eq_i64 (call uring_chain_error loop chain) (call enotsock))
    (assert_eq_i64 (call uring_chain_failed_index loop chain) (const i64 1))
    (assert_eq_u32 (call uring_chain_ops loop chain) (const u32 3))
    (assert_eq_u32 (call uring_chain_completed loop chain) (const u32 1))
    (assert_eq_u32 (call uring_chain_cancelled loop chain) (const u32 1))
    (let op0 (call uring_chain_op_id loop chain (const u32 0)))
    (let op1 (call uring_chain_op_id loop chain (const u32 1)))
    (let op2 (call uring_chain_op_id loop chain (const u32 2)))
    (assert_eq_u64 (call completion_count loop) (const u64 3))
    (assert_eq_i64 (call completion_op loop (const u64 0)) op0)
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 4))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_op loop (const u64 1)) op1)
    (assert_eq_i64 (call completion_result loop (const u64 1)) (const i64 -1))
    (assert_eq_i64 (call completion_error loop (const u64 1)) (call enotsock))
    (assert_eq_i64 (call completion_op loop (const u64 2)) op2)
    (assert_eq_i64 (call completion_result loop (const u64 2)) (const i64 -1))
    (assert_eq_i64 (call completion_error loop (const u64 2)) (call err_chain_cancelled))
    (assert_eq_string (call pipe_read rfd (const u64 32)) "part")
    ; close was short-circuited, so wfd is still open.
    (assert_true (call fd_close wfd))
    (assert_true (call fd_close rfd))
    (let cc (call clear_completions loop))
    (bytes.free b)
    (call println_string (str.concat "chain failure middle ok " label))
    (return (const unit)))

  (fn skip_success_body
    (params (loop i64) (actual u32) (label string)) (ret unit)
    (effects io alloc abort)
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let b (bytes.new (const u64 16)))
    (let bl (bytes.set_len b (const u64 16)))
    (assert_true bl)
    (let bc (bytes.copy_from_str b (const u64 0) "skipdata"
                                 (const u64 0) (const u64 8)))
    (assert_true bc)
    (let op (call submit_write_ex loop wfd b (const u64 8)
                   (const u64 18446744073709551615) (const u64 301)
                   (const i64 5000) (call iosqe_cqe_skip_success)))
    (assert_true (gt op (const i64 0)))
    (assert_eq_u64 (call uring_skip_success_submits loop) (const u64 1))
    (assert_eq_u64 (call uring_skip_success_errors loop) (const u64 0))
    (let got (const bool false))
    (let tries (const u64 0))
    (let data "")
    (while (and (not got) (lt tries (const u64 100))) (do
      (let pp (call poll loop (const i64 5)))
      (set data (call pipe_read rfd (const u64 32)))
      (if (eq (str.len data) (const u64 8))
        (do (set got (const bool true)))
        (do (const unit)))
      (set tries (add tries (const u64 1)))))
    (assert_true got)
    (assert_eq_string data "skipdata")
    ; CQE_SKIP_SUCCESS: no success completion or ready entry is reported.
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (assert_eq_u32 (call op_state loop op) (const u32 1))
    (let opf (call submit_write_ex loop rfd b (const u64 8)
                    (const u64 18446744073709551615) (const u64 302)
                    (const i64 5000) (call iosqe_cqe_skip_success)))
    (assert_true (gt opf (const i64 0)))
    (assert_eq_u64 (call uring_skip_success_submits loop) (const u64 2))
    (let tries2 (const u64 0))
    (while (and (eq (call op_state loop opf) (const u32 1))
                (lt tries2 (const u64 150))) (do
      (let pp2 (call poll loop (const i64 5)))
      (set tries2 (add tries2 (const u64 1)))))
    ; Failures are always reported, even with CQE_SKIP_SUCCESS.
    (assert_eq_u32 (call op_state loop opf) (const u32 2))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_i64 (call completion_op loop (const u64 0)) opf)
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call ebadf))
    (assert_eq_u64 (call uring_skip_success_errors loop) (const u64 1))
    (let cc (call clear_completions loop))
    (call pipe_close_pair pair)
    (bytes.free b)
    (call println_string (str.concat "cqe skip ok " label))
    (return (const unit)))

  (fn expect_err
    (params (want i64) (label string)) (ret unit) (effects io alloc abort)
    (let e (call os_errno))
    (if (ne e want)
      (do
        (call assert_eq_i64 e want))
      (do (const unit)))
    (return (const unit)))

  (fn negative_body
    (params (loop i64) (actual u32) (label string)) (ret unit)
    (effects io alloc abort)
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let b (bytes.new (const u64 16)))
    (let bl (bytes.set_len b (const u64 16)))
    (assert_true bl)
    (let bc (bytes.copy_from_str b (const u64 0) "neg" (const u64 0) (const u64 3)))
    (assert_true bc)
    (let badloop (call submit_write_shutdown_close (const i64 0) wfd b
                        (const u64 3) (const u64 0) (const u32 1) (const u32 0)
                        (const u64 1) (const i64 1000)))
    (assert_eq_i64 badloop (const i64 -1))
    (call expect_err (call ebadf) "badloop")
    (let c1 (call submit_write_shutdown_close loop wfd b (const u64 3)
                 (const u64 0) (const u32 1) (const u32 4) (const u64 1)
                 (const i64 1000)))
    (assert_eq_i64 c1 (const i64 -1))
    (call expect_err (call einval) "skipmask4")
    (let c2 (call submit_write_shutdown_close loop wfd b (const u64 3)
                 (const u64 0) (const u32 1) (const u32 8) (const u64 1)
                 (const i64 1000)))
    (assert_eq_i64 c2 (const i64 -1))
    (call expect_err (call einval) "skipmask8")
    (let c3 (call submit_write_shutdown_close loop wfd b (const u64 3)
                 (const u64 0) (const u32 3) (const u32 0) (const u64 1)
                 (const i64 1000)))
    (assert_eq_i64 c3 (const i64 -1))
    (call expect_err (call einval) "how3")
    (let c4 (call submit_write_shutdown_close loop (const i64 -1) b
                 (const u64 3) (const u64 0) (const u32 1) (const u32 0)
                 (const u64 1) (const i64 1000)))
    (assert_eq_i64 c4 (const i64 -1))
    (call expect_err (call ebadf) "negfd")
    (let c5 (call submit_write_shutdown_close loop wfd b (const u64 0)
                 (const u64 0) (const u32 1) (const u32 0) (const u64 1)
                 (const i64 1000)))
    (assert_eq_i64 c5 (const i64 -1))
    (call expect_err (call einval) "len0")
    (let c6 (call submit_write_shutdown_close loop wfd (const i64 0)
                 (const u64 3) (const u64 0) (const u32 1) (const u32 0)
                 (const u64 1) (const i64 1000)))
    (assert_eq_i64 c6 (const i64 -1))
    (call expect_err (call einval) "badbuf")
    (let c7 (call submit_write_shutdown_close loop wfd b (const u64 17)
                 (const u64 0) (const u32 1) (const u32 0) (const u64 1)
                 (const i64 1000)))
    (assert_eq_i64 c7 (const i64 -1))
    (call expect_err (call einval) "lenover")
    (let c8 (call submit_write_shutdown_close loop wfd b (const u64 3)
                 (const u64 0) (const u32 1) (const u32 0) (const u64 1)
                 (const i64 -1)))
    (assert_eq_i64 c8 (const i64 -1))
    (call expect_err (call einval) "negdeadline")
    (let we1 (call submit_write_ex loop wfd b (const u64 3)
                   (const u64 0) (const u64 1) (const i64 1000)
                   (const u32 1)))
    (assert_eq_i64 we1 (const i64 -1))
    (call expect_err (call einval) "badexflags1")
    (let we2 (call submit_write_ex loop wfd b (const u64 3)
                   (const u64 0) (const u64 1) (const i64 1000)
                   (const u32 128)))
    (assert_eq_i64 we2 (const i64 -1))
    (call expect_err (call einval) "badexflags128")
    (if (eq actual (const u32 1))
      (do
        (let we3 (call submit_write_ex loop wfd b (const u64 3)
                       (const u64 0) (const u64 1) (const i64 1000)
                       (call iosqe_io_link)))
        (assert_eq_i64 we3 (const i64 -1))
        (call expect_err (call enosys) "epoll standalone link"))
      (do (const unit)))
    (let sd1 (call submit_shutdown loop wfd (const u32 3) (const u64 1)
                  (const i64 1000) (const u32 0)))
    (assert_eq_i64 sd1 (const i64 -1))
    (call expect_err (call einval) "shuthow3")
    (let sd2 (call submit_shutdown loop (const i64 -1) (const u32 1)
                  (const u64 1) (const i64 1000) (const u32 0)))
    (assert_eq_i64 sd2 (const i64 -1))
    (call expect_err (call ebadf) "shutfdbad")
    (let cl1 (call submit_close_ex loop (const i64 -1) (const u64 1)
                  (const i64 1000) (const u32 0)))
    (assert_eq_i64 cl1 (const i64 -1))
    (call expect_err (call ebadf) "closefdbad")
    (let cl2 (call submit_close_ex loop wfd (const u64 1) (const i64 1000)
                  (const u32 2)))
    (assert_eq_i64 cl2 (const i64 -1))
    (call expect_err (call einval) "closeflags")
    (assert_eq_u32 (call uring_chain_state loop (const i64 0)) (const u32 0))
    (assert_eq_i64 (call uring_chain_error loop (const i64 0)) (const i64 0))
    (assert_eq_i64 (call uring_chain_failed_index loop (const i64 0)) (const i64 -1))
    (assert_eq_u32 (call uring_chain_ops loop (const i64 0)) (const u32 0))
    (assert_eq_u32 (call uring_chain_completed loop (const i64 0)) (const u32 0))
    (assert_eq_u32 (call uring_chain_cancelled loop (const i64 0)) (const u32 0))
    (assert_eq_i64 (call uring_chain_op_id loop (const i64 0) (const u32 0))
                   (const i64 0))
    (assert_eq_u64 (call uring_link_chains loop) (const u64 0))
    (assert_eq_u64 (call uring_skip_success_submits loop) (const u64 0))
    (assert_eq_i64 (call io_uring_link_capability_error (const u32 0))
                   (call einval))
    (assert_eq_i64 (call io_uring_link_capability_error (const u32 3))
                   (call einval))
    (assert_eq_i64 (call io_uring_link_capability_error (const u32 4))
                   (call einval))
    (assert_eq_u32 (call uring_link_feature_link) (const u32 1))
    (assert_eq_u32 (call uring_link_feature_skip_success) (const u32 2))
    (call pipe_close_pair pair)
    (bytes.free b)
    (call println_string (str.concat "negative ok " label))
    (return (const unit)))

  (fn run_backend_suite
    (params (backend u32) (actual u32) (label string)) (ret unit)
    (effects io alloc abort)
    (let l1 (call loop_new_with_backend backend))
    (assert_true (gt l1 (const i64 0)))
    (assert_eq_u32 (call loop_backend l1) actual)
    (call chain_success_body l1 actual label)
    (call loop_free l1)
    (let l2 (call loop_new_with_backend backend))
    (assert_true (gt l2 (const i64 0)))
    (call chain_fail_first_body l2 actual label)
    (call loop_free l2)
    (let l3 (call loop_new_with_backend backend))
    (assert_true (gt l3 (const i64 0)))
    (call chain_fail_middle_body l3 actual label)
    (call loop_free l3)
    (let l4 (call loop_new_with_backend backend))
    (assert_true (gt l4 (const i64 0)))
    (call skip_success_body l4 actual label)
    (call loop_free l4)
    (let l5 (call loop_new_with_backend backend))
    (assert_true (gt l5 (const i64 0)))
    (call negative_body l5 actual label)
    (call loop_free l5)
    (return (const unit)))

  (fn facade_check (params) (ret unit) (effects io alloc abort)
    (assert_eq_u32 (call u_iosqe_link) (call iosqe_io_link))
    (assert_eq_i64 (call u_err_chain_cancelled) (call err_chain_cancelled))
    (assert_eq_i64 (call u_link_probe) (call io_uring_link_probe))
    (let l (call loop_new_with_backend (const u32 1)))
    (assert_true (gt l (const i64 0)))
    (let pair (call pipe_create))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let b (bytes.new (const u64 16)))
    (let bl (bytes.set_len b (const u64 16)))
    (let bc (bytes.copy_from_str b (const u64 0) "facade" (const u64 0) (const u64 6)))
    (let chain (call u_submit_chain l rfd b (const u64 6)
                      (const u64 18446744073709551615) (const u32 1)
                      (const u32 0) (const u64 401) (const i64 5000)))
    (assert_true (gt chain (const i64 0)))
    (assert_eq_u32 (call u_chain_state l chain) (const u32 3))
    (assert_eq_i64 (call uring_chain_error l chain) (call ebadf))
    (assert_true (call fd_close rfd))
    (assert_true (call fd_close wfd))
    (bytes.free b)
    (call loop_free l)
    (call println_string "facade ok")
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let probe (call io_uring_link_probe))
    (let caps (call io_uring_link_capabilities))
    (call println_string (str.concat "LINK_PROBE rc="
                      (str.concat (str.from_i64 probe)
                        (str.concat " caps=" (str.from_u64 caps)))))
    (call run_backend_suite (const u32 1) (const u32 1) "epoll")
    (if (eq probe (const i64 0))
      (do
        (assert_eq_u64 caps (const u64 3))
        (assert_eq_i64 (call io_uring_link_capability_error (const u32 1))
                       (const i64 0))
        (assert_eq_i64 (call io_uring_link_capability_error (const u32 2))
                       (const i64 0))
        (call run_backend_suite (const u32 3) (const u32 3) "io_uring"))
      (do
        (call println_string (str.concat "SKIP io_uring link unavailable reason="
                          (str.from_i64 probe)))))
    ; Explicit epoll fallback requested via io_uring provider.
    (let s0 (call env_set "ANIO_IO_URING_DISABLE" "1"))
    (let lf1 (call loop_new_with_backend (const u32 3)))
    (assert_true (gt lf1 (const i64 0)))
    (assert_eq_u32 (call loop_backend lf1) (const u32 1))
    (assert_eq_u32 (call loop_provider_requested lf1) (const u32 3))
    (assert_eq_i64 (call loop_fallback_error lf1) (call enosys))
    (call chain_success_body lf1 (const u32 1) "fallback")
    (call loop_free lf1)
    (let lf2 (call loop_new_with_backend (const u32 3)))
    (assert_true (gt lf2 (const i64 0)))
    (assert_eq_u32 (call loop_backend lf2) (const u32 1))
    (call chain_fail_first_body lf2 (const u32 1) "fallback")
    (call loop_free lf2)
    (let s1 (call env_set "ANIO_IO_URING_DISABLE" "0"))
    (call facade_check)
    (call println_string "anio uring link smoke ok")
    (return (const u32 0))))
'''
    return source.replace('(assert_', '(call assert_')


def run_functional(tmp):
    source = make_source()
    src = tmp / "anio_uring_link_smoke.anl"
    src.write_text(source, encoding="utf-8")
    env = base_env()
    interp = subprocess.run(
        [str(ANLANG), "run", str(src)],
        cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean("interpreter", interp)
    iout = interp.stdout
    if iout.endswith(b"\n0\n"):
        iout = iout[:-2]
    elif iout == b"0\n":
        iout = b""
    if b"anio uring link smoke ok" not in iout:
        fail("interpreter output missing final marker", iout + interp.stderr)

    exe = tmp / "anio_uring_link_smoke"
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

    probe_line = next((l for l in text.splitlines()
                       if l.startswith("LINK_PROBE ")), None)
    if probe_line is None:
        fail("missing LINK_PROBE line", text)
    kv = dict(p.split("=", 1) for p in probe_line.split()[1:])
    probe = int(kv["rc"])
    caps = int(kv["caps"])
    backends = [("epoll", "epoll")]
    if probe == 0:
        if caps != 3:
            fail(f"probe=0 but caps={caps}")
        backends.append(("io_uring", "io_uring"))
        if "SKIP io_uring link unavailable" in text:
            fail("io_uring probe succeeded but emitted SKIP", text)
    else:
        if caps != 0:
            fail(f"probe={probe} but caps={caps}")
        if f"SKIP io_uring link unavailable reason={probe}" not in text:
            fail("unsupported io_uring missing SKIP marker", text)
    for backend, label in backends:
        for marker in ("chain success ok", "chain failure first ok",
                       "chain failure middle ok", "cqe skip ok",
                       "negative ok"):
            line = f"{marker} {label}"
            if line not in text:
                fail(f"missing marker: {line}", text)
    for marker in ("chain success ok fallback",
                   "chain failure first ok fallback", "facade ok"):
        if marker not in text:
            fail(f"missing marker: {marker}", text)
    print("sanitizer check:", "LSan/ASan preload" if libasan else "libasan not found (skipped)")
    return text


def main():
    if not ANLANG.is_file():
        fail(f"anlangc not found at {ANLANG}; set ANLANG_ROOT")
    with tempfile.TemporaryDirectory(prefix="anio_uring_link_") as td:
        run_functional(Path(td))
    print("anio uring link smoke ok")


if __name__ == "__main__":
    main()
