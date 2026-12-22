#!/usr/bin/env python3
"""Smoke-test the pure-AnLang io_uring multishot accept/recv slice.

Covers, in interpreter and native modes with identical output:
- multishot accept (`IORING_ACCEPT_MULTISHOT`) and multishot recv
  (`IORING_RECV_MULTISHOT` + `IOSQE_BUFFER_SELECT`) with CQE F_MORE reuse:
  a single armed operation keeps producing completions without re-arming;
- provided buffer ring selection (`IORING_REGISTER_PBUF_RING` on kernels that
  support it, legacy `IORING_OP_PROVIDE_BUFFERS` fallback when PBUF_RING is
  rejected or ANIO_IO_URING_PBUF_LEGACY=1 forces it), buffer recycling and
  exhaustion (`-ENOBUFS`);
- per-operation submit fallback with recorded
  uring_multishot_fallback_count/error when multishot is unavailable
  (ENOSYS/EINVAL) on an io_uring loop, and explicit epoll fallback parity;
- cancellation and close cleanup (op_cancel, async cancel CQE reclamation,
  pending request count back to zero, fd leak check, freed-loop rejection);
- negative cases: duplicate arm (EBUSY), closed loop (EBADF), invalid ring
  sizes / bgid (EINVAL), missing buffer ring (EINVAL), buffer exhaustion
  (ENOBUFS);
- optional native benchmark (bench/anl/anio_uring_multishot_bench.anl)
  producing a results JSON with before/after throughput comparison.

Run from the repository root:
    python3 tests/anio_uring_multishot_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
"""
import argparse
import datetime
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BENCH_SRC = REPO / "bench" / "anl" / "anio_uring_multishot_bench.anl"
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
                "ANIO_IO_URING_OPT_DISABLE", "ANIO_IO_URING_PBUF_LEGACY"):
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
  (module anio_uring_multishot_smoke)
  (import "{ANIO}"
    (only loop_new_with_backend loop_new_uring_opts loop_free loop_backend
          loop_fallback_error loop_fallback_reason loop_provider_requested
          loop_opt_features
          poll ready_count ready_token ready_events ready_result ready_error
          ready_op ready_data
          timer_start timer_stop timer_count
          op_begin op_finish op_cancel op_state op_pending_count
          completion_count completion_op completion_token completion_result
          completion_error clear_completions
          err_timeout add_fd remove_fd event_read event_write event_error event_timer
          submit_connect submit_accept submit_recv submit_send
          submit_accept_multi submit_recv_multi
          uring_setup_buf_ring uring_pbuf_mode
          uring_multishot_fallback_count uring_multishot_fallback_error
          uring_multishot_accept_cqes uring_multishot_recv_cqes
          uring_async_cancels uring_flush
          io_uring_opt_capabilities io_uring_opt_capability_error
          io_uring_pending_requests io_uring_dead_letters io_uring_cancels
          io_uring_cq_harvested))
  (import "{ANIO_URING}"
    (only (submit_accept_multi ms_submit_accept_multi)
          (submit_recv_multi ms_submit_recv_multi)
          (setup_buf_ring ms_setup_buf_ring)
          (buf_ring_mode ms_buf_ring_mode)
          (multishot_fallback_count ms_fallback_count)
          (multishot_fallback_error ms_fallback_error)
          (multishot_accept_cqes ms_accept_cqes)
          (multishot_recv_cqes ms_recv_cqes)
          (async_cancels ms_async_cancels)))
  (import "{ANIO_TCP}"
    (only listen_v4 socket_v4 local_port send close connect_start))
  (import "{ANIO_PIPE}"
    (only (create pipe_create) (read_fd pipe_read_fd) (write_fd pipe_write_fd)
          (read pipe_read) (write pipe_write) (close_pair pipe_close_pair)))
  (import "std/os.anl" (only (errno os_errno)))
  (import "std/errno.anl" (only enosys einval ebusy enobufs eopnotsupp ebadf))
  (import "std/env.anl" (only (get env_get) (set env_set)))
  (import "std/fs.anl" (only list_dir))
  (import "std/string.anl" (only println_string line_count))
  (import "std/io.anl" (only println_i64 println_u64 println_u32))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32 assert_eq_string))

  (fn count_fds (params) (ret u64) (effects io alloc)
    (return (call line_count (call list_dir "/proc/self/fd"))))

  (fn wait_op
    (params (loop i64) (op i64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (eq (call op_state loop op) (const u32 1))
                (lt tries (const u64 20))) (do
      (let p (call poll loop (const i64 10)))
      (set tries (add tries (const u64 1)))))
    (assert_true (ne (call op_state loop op) (const u32 1)))
    (return (const unit)))

  (fn drain_pending
    (params (loop i64)) (ret u64) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (gt (call io_uring_pending_requests loop) (const u64 0))
                (lt tries (const u64 20))) (do
      (let p (call poll loop (const i64 10)))
      (set tries (add tries (const u64 1)))))
    (return (call io_uring_pending_requests loop)))

  (fn shared_scenario
    (params (loop i64) (expected u32) (label string)) (ret unit) (effects io alloc abort)
    (assert_eq_u32 (call loop_backend loop) expected)
    (let tid (call timer_start loop (const u64 5) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (let p1 (call poll loop (const i64 1000)))
    (assert_eq_i64 p1 (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 tid))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (call event_timer))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (let op1 (call op_begin loop (const u32 77) (const u64 123) (const i64 0)))
    (assert_true (gt op1 (const i64 0)))
    (assert_true (call op_finish loop op1 (const i64 42) (const i64 3)))
    (assert_eq_u32 (call op_state loop op1) (const u32 2))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 42))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 3))
    (assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let op2 (call op_begin loop (const u32 78) (const u64 124) (const i64 0)))
    (assert_true (call op_cancel loop op2))
    (assert_eq_u32 (call op_state loop op2) (const u32 3))
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (assert_true (call add_fd loop rfd (call event_read) (const u64 9)))
    (assert_eq_i64 (call pipe_write wfd "ms-data") (const i64 7))
    (let got (const bool false))
    (let tries (const u64 0))
    (while (and (not got) (lt tries (const u64 15))) (do
      (let pr (call poll loop (const i64 50)))
      (let ri (const u64 0))
      (while (lt ri (cast wrap u64 (call ready_count loop))) (do
        (if (eq (call ready_token loop ri) (const u64 9))
          (do (set got (const bool true)))
          (do))
        (set ri (add ri (const u64 1)))))
      (set tries (add tries (const u64 1)))))
    (assert_true got)
    (assert_eq_string (call pipe_read rfd (const u64 64)) "ms-data")
    (assert_true (call remove_fd loop rfd))
    (call pipe_close_pair pair)
    (call println_string label)
    (return (const unit)))

  (fn accept_once
    (params (l i64) (lfd i64) (tok u64)) (ret i64) (effects io alloc abort)
    (let cc (call clear_completions l))
    (let op (call submit_accept l lfd tok (const i64 5000)))
    (assert_true (gt op (const i64 0)))
    (call wait_op l op)
    (assert_true (gt (call completion_count l) (const u64 0)))
    (assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
    (let r (call completion_result l (const u64 0)))
    (let cc2 (call clear_completions l))
    (return r))

  (fn collect_accepts
    (params (l i64) (tok u64) (want u64)) (ret u64) (effects io alloc abort)
    (let got (const u64 0))
    (let tries (const u64 0))
    (while (and (lt got want) (lt tries (const u64 20))) (do
      (let pr (call poll l (const i64 10)))
      (let rc (cast wrap u64 (call ready_count l)))
      (let idx (const u64 0))
      (while (lt idx rc) (do
        (if (eq (call ready_token l idx) tok)
          (do
            (assert_eq_u32 (call ready_events l idx) (call event_read))
            (let afd (call ready_result l idx))
            (assert_true (gt afd (const i64 0)))
            (if (lt got want)
              (do (set got (add got (const u64 1))))
              (do))
            (call close afd))
          (do))
        (set idx (add idx (const u64 1)))))
      (set tries (add tries (const u64 1)))))
    (return got))

  (fn collect_recv_data
    (params (l i64) (tok u64) (want u64) (expect string)) (ret bool) (effects io alloc abort)
    (let found (const bool false))
    (let tries (const u64 0))
    (while (and (not found) (lt tries (const u64 20))) (do
      (let pr (call poll l (const i64 10)))
      (let rc (cast wrap u64 (call ready_count l)))
      (let idx (const u64 0))
      (while (and (not found) (lt idx rc)) (do
        (if (and (eq (call ready_token l idx) tok)
                 (eq (call ready_result l idx)
                     (cast wrap i64 (str.len expect))))
          (do
            (assert_eq_u32 (call ready_events l idx) (call event_read))
            (assert_eq_i64 (call ready_error l idx) (const i64 0))
            (assert_eq_string (call ready_data l idx) expect)
            (set found (const bool true)))
          (do))
        (set idx (add idx (const u64 1)))))
      (set tries (add tries (const u64 1)))))
    (return found))

  (fn feature_line
    (params (name string) (err i64)) (ret unit) (effects io alloc abort)
    (let supported (eq err (const i64 0)))
    (let line "MS_CAP name=")
    (set line (str.concat line name))
    (set line (str.concat line " supported="))
    (if supported (do (set line (str.concat line "true"))) (do (set line (str.concat line "false"))))
    (set line (str.concat line " errno="))
    (set line (str.concat line (str.from_i64 err)))
    (call println_string line)
    (return (const unit)))

  ; --- multishot accept: single arm, repeated F_MORE completions -----------
  (fn test_ms_accept
    (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_uring_opts (const u32 17) (const u32 16)))
    (assert_true (gt l (const i64 0)))
    (if (ne (call loop_backend l) (const u32 3))
      (do
        (call println_string "SKIP multishot accept loop fell back to epoll")
        (call loop_free l)
        (return (const unit)))
      (do))
    (assert_eq_u32 (call loop_opt_features l) (const u32 17))
    (assert_eq_i64 (call loop_fallback_error l) (const i64 0))
    (let lfd (call listen_v4 "127.0.0.1" (const u32 0) (const u32 16)))
    (assert_true (gt lfd (const i64 0)))
    (let port (call local_port lfd))
    (assert_true (gt port (const i64 0)))
    (let c1 (call socket_v4))
    (let c2 (call socket_v4))
    (assert_true (gt c1 (const i64 0)))
    (assert_true (gt c2 (const i64 0)))
    (assert_true (call connect_start c1 "127.0.0.1" (cast wrap u32 port)))
    (assert_true (call connect_start c2 "127.0.0.1" (cast wrap u32 port)))
    (let oa (call submit_accept_multi l lfd (const u64 111) (const i64 5000)))
    (assert_true (gt oa (const i64 0)))
    (let g1 (call collect_accepts l (const u64 111) (const u64 2)))
    (assert_eq_u64 g1 (const u64 2))
    (assert_eq_u32 (call op_state l oa) (const u32 1))
    ;; Connect two more after the first harvest; same armed op must deliver.
    (let c3 (call socket_v4))
    (let c4 (call socket_v4))
    (assert_true (gt c3 (const i64 0)))
    (assert_true (gt c4 (const i64 0)))
    (assert_true (call connect_start c3 "127.0.0.1" (cast wrap u32 port)))
    (assert_true (call connect_start c4 "127.0.0.1" (cast wrap u32 port)))
    (let g2 (call collect_accepts l (const u64 111) (const u64 2)))
    (assert_eq_u64 g2 (const u64 2))
    (assert_eq_u32 (call op_state l oa) (const u32 1))
    (assert_true (ge (call uring_multishot_accept_cqes l) (const u64 4)))
    (assert_eq_u64 (call ms_accept_cqes l) (call uring_multishot_accept_cqes l))
    ;; Duplicate arm on the same listening fd is rejected with EBUSY.
    (let dup (call submit_accept_multi l lfd (const u64 112) (const i64 5000)))
    (assert_eq_i64 dup (const i64 -1))
    (assert_eq_i64 (call os_errno) (call ebusy))
    (let dup2 (call ms_submit_accept_multi l lfd (const u64 112) (const i64 5000)))
    (assert_eq_i64 dup2 (const i64 -1))
    (assert_eq_i64 (call os_errno) (call ebusy))
    ;; Cancel and reap the async cancel CQE.
    (assert_true (call op_cancel l oa))
    (assert_eq_u32 (call op_state l oa) (const u32 3))
    (assert_false (call op_cancel l oa))
    (let pend (call drain_pending l))
    (assert_eq_u64 pend (const u64 0))
    (assert_true (ge (call uring_async_cancels l) (const u64 1)))
    (assert_true (ge (call ms_async_cancels l) (const u64 1)))
    (assert_true (ge (call io_uring_dead_letters l) (const u64 1)))
    (assert_eq_u64 (call op_pending_count l) (const u64 0))
    (call close c1)
    (call close c2)
    (call close c3)
    (call close c4)
    (call close lfd)
    (call loop_free l)
    (call println_string "multishot_accept ok")
    (return (const unit)))

  ; --- multishot recv + provided buffer ring --------------------------------
  (fn test_ms_recv
    (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_uring_opts (const u32 33) (const u32 16)))
    (assert_true (gt l (const i64 0)))
    (if (ne (call loop_backend l) (const u32 3))
      (do
        (call println_string "SKIP multishot recv loop fell back to epoll")
        (call loop_free l)
        (return (const unit)))
      (do))
    (assert_eq_u32 (call loop_opt_features l) (const u32 33))
    ;; Missing buffer ring is explicit EINVAL.
    (assert_eq_i64 (call submit_recv_multi l (const i64 0) (const u64 1)
                      (const i64 0)) (const i64 -1))
    (assert_eq_i64 (call os_errno) (call einval))
    (assert_true (call uring_setup_buf_ring l (const u32 0) (const u32 8)
                       (const u64 64)))
    (let mode (call uring_pbuf_mode l))
    (assert_true (or (eq mode (const u32 1)) (eq mode (const u32 2))))
    (call println_string (str.concat "MS_PBUF mode=" (str.from_u64 (cast wrap u64 mode))))
    (assert_eq_u32 (call ms_buf_ring_mode l) mode)
    ;; Duplicate ring setup arm is rejected with EBUSY.
    (assert_false (call uring_setup_buf_ring l (const u32 0) (const u32 8)
                        (const u64 64)))
    (assert_eq_i64 (call os_errno) (call ebusy))
    (let lfd (call listen_v4 "127.0.0.1" (const u32 0) (const u32 16)))
    (assert_true (gt lfd (const i64 0)))
    (let port (call local_port lfd))
    (let cfd (call socket_v4))
    (assert_true (gt cfd (const i64 0)))
    (assert_true (call connect_start cfd "127.0.0.1" (cast wrap u32 port)))
    (let afd (call accept_once l lfd (const u64 31)))
    (assert_true (gt afd (const i64 0)))
    (let orm (call submit_recv_multi l afd (const u64 222) (const i64 5000)))
    (assert_true (gt orm (const i64 0)))
    (assert_eq_i64 (call send cfd "alpha") (const i64 5))
    (assert_true (call collect_recv_data l (const u64 222) (const u64 1) "alpha"))
    (assert_eq_u32 (call op_state l orm) (const u32 1))
    (assert_eq_i64 (call send cfd "beta") (const i64 4))
    (assert_true (call collect_recv_data l (const u64 222) (const u64 1) "beta"))
    (assert_eq_u32 (call op_state l orm) (const u32 1))
    (assert_true (ge (call uring_multishot_recv_cqes l) (const u64 2)))
    (assert_eq_u64 (call ms_recv_cqes l) (call uring_multishot_recv_cqes l))
    ;; Duplicate recv arm on the same fd is rejected with EBUSY.
    (let dup (call submit_recv_multi l afd (const u64 223) (const i64 5000)))
    (assert_eq_i64 dup (const i64 -1))
    (assert_eq_i64 (call os_errno) (call ebusy))
    (assert_true (call op_cancel l orm))
    (assert_eq_u32 (call op_state l orm) (const u32 3))
    (assert_false (call op_cancel l orm))
    (assert_eq_u64 (call drain_pending l) (const u64 0))
    (assert_true (ge (call uring_async_cancels l) (const u64 1)))
    (assert_true (ge (call io_uring_dead_letters l) (const u64 1)))
    (call close afd)
    (call close cfd)
    (call close lfd)
    (call loop_free l)
    (call println_string "multishot_recv ok")
    (return (const unit)))

  ; --- legacy IORING_OP_PROVIDE_BUFFERS mode --------------------------------
  (fn test_legacy_pbuf
    (params) (ret unit) (effects io alloc abort)
    (let s0 (call env_set "ANIO_IO_URING_PBUF_LEGACY" "1"))
    (assert_true s0)
    (let l (call loop_new_uring_opts (const u32 33) (const u32 16)))
    (assert_true (gt l (const i64 0)))
    (if (ne (call loop_backend l) (const u32 3))
      (do
        (call println_string "SKIP multishot legacy loop fell back to epoll")
        (call loop_free l)
        (let s1 (call env_set "ANIO_IO_URING_PBUF_LEGACY" "0"))
        (return (const unit)))
      (do))
    (assert_true (call ms_setup_buf_ring l (const u32 0) (const u32 4)
                       (const u64 64)))
    (assert_eq_u32 (call uring_pbuf_mode l) (const u32 2))
    (assert_eq_u32 (call ms_buf_ring_mode l) (const u32 2))
    (call println_string "MS_LEGACY_PBUF mode=2")
    (assert_false (call uring_setup_buf_ring l (const u32 0) (const u32 4)
                        (const u64 64)))
    (assert_eq_i64 (call os_errno) (call ebusy))
    (let lfd (call listen_v4 "127.0.0.1" (const u32 0) (const u32 16)))
    (assert_true (gt lfd (const i64 0)))
    (let port (call local_port lfd))
    (let cfd (call socket_v4))
    (assert_true (gt cfd (const i64 0)))
    (assert_true (call connect_start cfd "127.0.0.1" (cast wrap u32 port)))
    (let afd (call accept_once l lfd (const u64 32)))
    (assert_true (gt afd (const i64 0)))
    (let orm (call submit_recv_multi l afd (const u64 333) (const i64 5000)))
    (assert_true (gt orm (const i64 0)))
    (assert_eq_i64 (call send cfd "one") (const i64 3))
    (assert_true (call collect_recv_data l (const u64 333) (const u64 1) "one"))
    (assert_eq_i64 (call send cfd "two") (const i64 3))
    (assert_true (call collect_recv_data l (const u64 333) (const u64 1) "two"))
    (assert_eq_i64 (call send cfd "three") (const i64 5))
    (assert_true (call collect_recv_data l (const u64 333) (const u64 1) "three"))
    (assert_eq_u32 (call op_state l orm) (const u32 1))
    (assert_true (ge (call uring_multishot_recv_cqes l) (const u64 3)))
    (assert_true (call op_cancel l orm))
    (assert_eq_u64 (call drain_pending l) (const u64 0))
    (call close afd)
    (call close cfd)
    (call close lfd)
    (call loop_free l)
    (let s2 (call env_set "ANIO_IO_URING_PBUF_LEGACY" "0"))
    (assert_true s2)
    (call println_string "legacy_pbuf ok")
    (return (const unit)))

  ; --- provided buffer exhaustion -> ENOBUFS --------------------------------
  (fn test_exhaustion
    (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_uring_opts (const u32 33) (const u32 16)))
    (assert_true (gt l (const i64 0)))
    (if (ne (call loop_backend l) (const u32 3))
      (do
        (call println_string "SKIP multishot exhaustion loop fell back to epoll")
        (call loop_free l)
        (return (const unit)))
      (do))
    (assert_true (call uring_setup_buf_ring l (const u32 0) (const u32 1)
                       (const u64 4)))
    (let lfd (call listen_v4 "127.0.0.1" (const u32 0) (const u32 16)))
    (assert_true (gt lfd (const i64 0)))
    (let port (call local_port lfd))
    (let c1 (call socket_v4))
    (let c2 (call socket_v4))
    (assert_true (gt c1 (const i64 0)))
    (assert_true (gt c2 (const i64 0)))
    (assert_true (call connect_start c1 "127.0.0.1" (cast wrap u32 port)))
    (assert_true (call connect_start c2 "127.0.0.1" (cast wrap u32 port)))
    (let a1 (call accept_once l lfd (const u64 41)))
    (let a2 (call accept_once l lfd (const u64 42)))
    (assert_true (gt a1 (const i64 0)))
    (assert_true (gt a2 (const i64 0)))
    (let r1 (call submit_recv_multi l a1 (const u64 301) (const i64 5000)))
    (let r2 (call submit_recv_multi l a2 (const u64 302) (const i64 5000)))
    (assert_true (gt r1 (const i64 0)))
    (assert_true (gt r2 (const i64 0)))
    (let fl (call uring_flush l))
    (assert_true (ge fl (const i64 0)))
    (assert_eq_i64 (call send c1 "abcd") (const i64 4))
    (assert_eq_i64 (call send c2 "efgh") (const i64 4))
    (let seen_err (const bool false))
    (let tries (const u64 0))
    (while (and (not seen_err) (lt tries (const u64 20))) (do
      (let pr (call poll l (const i64 10)))
      (let rc (cast wrap u64 (call ready_count l)))
      (let idx (const u64 0))
      (while (lt idx rc) (do
        (let tok (call ready_token l idx))
        (if (or (eq tok (const u64 301)) (eq tok (const u64 302)))
          (do
            (if (eq (call ready_error l idx) (call enobufs))
              (do (set seen_err (const bool true)))
              (do)))
          (do))
        (set idx (add idx (const u64 1)))))
      (set tries (add tries (const u64 1)))))
    (assert_true seen_err)
    (if (eq (call op_state l r1) (const u32 1))
      (do (assert_true (call op_cancel l r1)))
      (do))
    (if (eq (call op_state l r2) (const u32 1))
      (do (assert_true (call op_cancel l r2)))
      (do))
    (assert_eq_u64 (call drain_pending l) (const u64 0))
    (call close a1)
    (call close a2)
    (call close c1)
    (call close c2)
    (call close lfd)
    (call loop_free l)
    (call println_string "buffer_exhaustion ok")
    (return (const unit)))

  ; --- per-operation fallback when multishot is unavailable -----------------
  (fn test_fallback_ops
    (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_uring_opts (const u32 1) (const u32 8)))
    (assert_true (gt l (const i64 0)))
    (if (ne (call loop_backend l) (const u32 3))
      (do
        (call println_string "SKIP multishot fallback loop is epoll")
        (call loop_free l)
        (return (const unit)))
      (do))
    (assert_eq_u32 (call loop_opt_features l) (const u32 1))
    (assert_eq_u64 (call uring_multishot_fallback_count l) (const u64 0))
    (assert_eq_i64 (call uring_multishot_fallback_error l) (const i64 0))
    (let lfd (call listen_v4 "127.0.0.1" (const u32 0) (const u32 16)))
    (assert_true (gt lfd (const i64 0)))
    (let port (call local_port lfd))
    (let c1 (call socket_v4))
    (assert_true (gt c1 (const i64 0)))
    (assert_true (call connect_start c1 "127.0.0.1" (cast wrap u32 port)))
    (let cc0 (call clear_completions l))
    (let oa (call submit_accept_multi l lfd (const u64 401) (const i64 5000)))
    (assert_true (gt oa (const i64 0)))
    (assert_eq_u64 (call uring_multishot_fallback_count l) (const u64 1))
    (assert_eq_i64 (call uring_multishot_fallback_error l) (call enosys))
    (assert_eq_u64 (call ms_fallback_count l) (const u64 1))
    (assert_eq_i64 (call ms_fallback_error l) (call enosys))
    (call wait_op l oa)
    (assert_eq_u32 (call op_state l oa) (const u32 2))
    (assert_true (gt (call completion_count l) (const u64 0)))
    (let afd1 (call completion_result l (const u64 0)))
    (assert_true (gt afd1 (const i64 0)))
    (let cc1 (call clear_completions l))
    ;; Second arm also degrades per operation via the anio.uring facade.
    (let c2 (call socket_v4))
    (assert_true (gt c2 (const i64 0)))
    (assert_true (call connect_start c2 "127.0.0.1" (cast wrap u32 port)))
    (let oa2 (call ms_submit_accept_multi l lfd (const u64 402) (const i64 5000)))
    (assert_true (gt oa2 (const i64 0)))
    (assert_eq_u64 (call uring_multishot_fallback_count l) (const u64 2))
    (call wait_op l oa2)
    (assert_true (gt (call completion_count l) (const u64 0)))
    (let afd2 (call completion_result l (const u64 0)))
    (assert_true (gt afd2 (const i64 0)))
    (let cc2 (call clear_completions l))
    (assert_eq_i64 (call send c2 "fb-data") (const i64 7))
    (let orm (call submit_recv_multi l afd2 (const u64 403) (const i64 5000)))
    (assert_true (gt orm (const i64 0)))
    (assert_eq_u64 (call uring_multishot_fallback_count l) (const u64 3))
    (assert_eq_i64 (call uring_multishot_fallback_error l) (call enosys))
    (assert_true (call collect_recv_data l (const u64 403) (const u64 1) "fb-data"))
    (call wait_op l orm)
    (assert_eq_u32 (call op_state l orm) (const u32 2))
    (let cc3 (call clear_completions l))
    (call close afd1)
    (call close afd2)
    (call close c1)
    (call close c2)
    (call close lfd)
    (call loop_free l)
    (call println_string "fallback_per_op ok")
    (return (const unit)))

  ; --- epoll fallback consistency -------------------------------------------
  (fn test_epoll_fallback
    (params) (ret unit) (effects io alloc abort)
    (let s0 (call env_set "ANIO_IO_URING_DISABLE" "1"))
    (assert_true s0)
    (let l (call loop_new_uring_opts (const u32 49) (const u32 8)))
    (assert_true (gt l (const i64 0)))
    (assert_eq_u32 (call loop_backend l) (const u32 1))
    (assert_eq_u32 (call loop_provider_requested l) (const u32 3))
    (assert_eq_i64 (call loop_fallback_error l) (call enosys))
    (assert_eq_u32 (call loop_fallback_reason l) (const u32 1))
    (assert_eq_u32 (call loop_opt_features l) (const u32 0))
    (assert_eq_u32 (call uring_pbuf_mode l) (const u32 0))
    (assert_eq_u64 (call uring_multishot_fallback_count l) (const u64 0))
    (assert_eq_i64 (call uring_multishot_fallback_error l) (const i64 0))
    (assert_eq_u32 (call ms_buf_ring_mode l) (const u32 0))
    (assert_false (call uring_setup_buf_ring l (const u32 0) (const u32 4)
                        (const u64 64)))
    (assert_eq_i64 (call os_errno) (call enosys))
    (assert_false (call ms_setup_buf_ring l (const u32 0) (const u32 4)
                        (const u64 64)))
    (assert_eq_i64 (call os_errno) (call enosys))
    (assert_eq_i64 (call submit_accept_multi l (const i64 0) (const u64 1)
                      (const i64 0)) (const i64 -1))
    (assert_eq_i64 (call os_errno) (call enosys))
    (assert_eq_i64 (call submit_recv_multi l (const i64 0) (const u64 1)
                      (const i64 0)) (const i64 -1))
    (assert_eq_i64 (call os_errno) (call enosys))
    (assert_eq_i64 (call ms_submit_recv_multi l (const i64 0) (const u64 1)
                      (const i64 0)) (const i64 -1))
    (assert_eq_i64 (call os_errno) (call enosys))
    (call shared_scenario l (const u32 1) "fallback epoll shared ok")
    (call loop_free l)
    (let s1 (call env_set "ANIO_IO_URING_DISABLE" "0"))
    (assert_true s1)
    ;; Feature bit disabled by env -> explicit epoll fallback with reason 10.
    (let s2 (call env_set "ANIO_IO_URING_OPT_DISABLE" "32"))
    (assert_true s2)
    (assert_eq_i64 (call io_uring_opt_capability_error (const u32 32))
                   (call eopnotsupp))
    (let l2 (call loop_new_uring_opts (const u32 32) (const u32 8)))
    (assert_true (gt l2 (const i64 0)))
    (assert_eq_u32 (call loop_backend l2) (const u32 1))
    (assert_eq_u32 (call loop_provider_requested l2) (const u32 3))
    (assert_eq_i64 (call loop_fallback_error l2) (call eopnotsupp))
    (assert_eq_u32 (call loop_fallback_reason l2) (const u32 10))
    (assert_eq_u32 (call loop_opt_features l2) (const u32 0))
    (call loop_free l2)
    (let s3 (call env_set "ANIO_IO_URING_OPT_DISABLE" "0"))
    (assert_true s3)
    (let bad (call loop_new_uring_opts (const u32 256) (const u32 8)))
    (assert_eq_i64 bad (const i64 0))
    (call println_string "fallback_epoll ok")
    (return (const unit)))

  ; --- negative cases and closed-loop cleanup -------------------------------
  (fn test_negatives
    (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_uring_opts (const u32 33) (const u32 16)))
    (assert_true (gt l (const i64 0)))
    (if (eq (call loop_backend l) (const u32 3))
      (do
        ;; Invalid ring sizes and bgid.
        (assert_false (call uring_setup_buf_ring l (const u32 0) (const u32 0)
                            (const u64 64)))
        (assert_eq_i64 (call os_errno) (call einval))
        (assert_false (call uring_setup_buf_ring l (const u32 0) (const u32 3)
                            (const u64 64)))
        (assert_eq_i64 (call os_errno) (call einval))
        (assert_false (call uring_setup_buf_ring l (const u32 0) (const u32 128)
                            (const u64 64)))
        (assert_eq_i64 (call os_errno) (call einval))
        (assert_false (call uring_setup_buf_ring l (const u32 0) (const u32 4)
                            (const u64 0)))
        (assert_eq_i64 (call os_errno) (call einval))
        (assert_false (call uring_setup_buf_ring l (const u32 0) (const u32 4)
                            (const u64 65537)))
        (assert_eq_i64 (call os_errno) (call einval))
        (assert_false (call uring_setup_buf_ring l (const u32 70000)
                            (const u32 4) (const u64 64)))
        (assert_eq_i64 (call os_errno) (call einval))
        (assert_true (call uring_setup_buf_ring l (const u32 0) (const u32 4)
                          (const u64 64))))
      (do))
    (call loop_free l)
    ;; Every API rejects the freed/stale handle without touching memory.
    (assert_eq_u32 (call uring_pbuf_mode l) (const u32 0))
    (assert_eq_u64 (call uring_multishot_fallback_count l) (const u64 0))
    (assert_eq_i64 (call uring_multishot_fallback_error l) (const i64 0))
    (assert_eq_u32 (call ms_buf_ring_mode l) (const u32 0))
    (assert_eq_u64 (call uring_multishot_accept_cqes l) (const u64 0))
    (assert_eq_u64 (call uring_multishot_recv_cqes l) (const u64 0))
    (assert_eq_u64 (call uring_async_cancels l) (const u64 0))
    (assert_false (call uring_setup_buf_ring l (const u32 0) (const u32 4)
                        (const u64 64)))
    (assert_eq_i64 (call os_errno) (call ebadf))
    (assert_false (call ms_setup_buf_ring l (const u32 0) (const u32 4)
                        (const u64 64)))
    (assert_eq_i64 (call os_errno) (call ebadf))
    (assert_eq_i64 (call submit_accept_multi l (const i64 0) (const u64 1)
                      (const i64 0)) (const i64 -1))
    (assert_eq_i64 (call os_errno) (call ebadf))
    (assert_eq_i64 (call submit_recv_multi l (const i64 0) (const u64 1)
                      (const i64 0)) (const i64 -1))
    (assert_eq_i64 (call os_errno) (call ebadf))
    (assert_eq_i64 (call ms_submit_accept_multi l (const i64 0) (const u64 1)
                      (const i64 0)) (const i64 -1))
    (assert_eq_i64 (call os_errno) (call ebadf))
    (call println_string "negatives ok")
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc abort)
    (let which (call env_get "ANIO_MS_CASE"))
    (call println_string (str.concat "case=" which))
    (let fd0 (call count_fds))
    (if (str.eq which "accept")
      (do
        (let e16 (call io_uring_opt_capability_error (const u32 16)))
        (call feature_line "multishot_accept" e16)
        (if (eq e16 (const i64 0))
          (do (call test_ms_accept))
          (do (call println_string "SKIP multishot_accept unsupported"))))
      (do))
    (if (str.eq which "recv")
      (do
        (let e32 (call io_uring_opt_capability_error (const u32 32)))
        (call feature_line "multishot_recv" e32)
        (if (eq e32 (const i64 0))
          (do (call test_ms_recv))
          (do (call println_string "SKIP multishot_recv unsupported"))))
      (do))
    (if (str.eq which "exhaustion")
      (do
        (let e32x (call io_uring_opt_capability_error (const u32 32)))
        (if (eq e32x (const i64 0))
          (do (call test_exhaustion))
          (do (call println_string "SKIP multishot_recv unsupported"))))
      (do))
    (if (str.eq which "legacy")
      (do
        (let e32l (call io_uring_opt_capability_error (const u32 32)))
        (if (eq e32l (const i64 0))
          (do (call test_legacy_pbuf))
          (do (call println_string "SKIP multishot_recv unsupported"))))
      (do))
    (if (str.eq which "fallback_ops")
      (do (call test_fallback_ops))
      (do))
    (if (str.eq which "epoll_fallback")
      (do
        (let le (call loop_new_with_backend (const u32 1)))
        (assert_true (gt le (const i64 0)))
        (call shared_scenario le (const u32 1) "epoll shared ok")
        (call loop_free le)
        (call test_epoll_fallback))
      (do))
    (if (str.eq which "negatives")
      (do (call test_negatives))
      (do))
    (let fd1 (call count_fds))
    (assert_eq_u64 fd1 fd0)
    (call println_string "fd leak check ok")
    (call println_string "anio uring multishot smoke ok")
    (return (const u32 0))))
'''
    source = source.replace('(assert_', '(call assert_')
    return source


CASES = ("accept", "recv", "exhaustion", "legacy", "fallback_ops",
         "epoll_fallback", "negatives")


def run_functional(tmp):
    source = make_functional_source()
    src = tmp / "anio_uring_multishot_smoke.anl"
    src.write_text(source, encoding="utf-8")
    env = base_env()
    exe = tmp / "anio_uring_multishot_smoke"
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
    for case in CASES:
        case_env = dict(env)
        case_env["ANIO_MS_CASE"] = case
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
                       b"anio uring multishot smoke ok",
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
        combined.append(iout.decode("utf-8", "replace"))
    text = "".join(combined)
    expected_markers = {
        "accept": ("multishot_accept ok",),
        "recv": ("multishot_recv ok", "MS_PBUF mode="),
        "exhaustion": ("buffer_exhaustion ok",),
        "legacy": ("legacy_pbuf ok", "MS_LEGACY_PBUF mode=2"),
        "fallback_ops": ("fallback_per_op ok",),
        "epoll_fallback": ("epoll shared ok", "fallback epoll shared ok",
                           "fallback_epoll ok"),
        "negatives": ("negatives ok",),
    }
    support = {}
    for line in text.splitlines():
        if line.startswith("MS_CAP name="):
            parts = dict(p.split("=", 1) for p in line.split()[1:])
            support[parts["name"]] = (parts["supported"] == "true")
    supported_accept = support.get("multishot_accept", False)
    supported_recv = support.get("multishot_recv", False)
    for case, markers in expected_markers.items():
        if case == "accept" and not supported_accept:
            continue
        if case in ("recv", "exhaustion", "legacy") and not supported_recv:
            continue
        for marker in markers:
            if marker not in text:
                fail(f"functional output missing marker {marker}", text)
    if "SKIP" in text and supported_accept and supported_recv:
        fail("unexpected SKIP on a host reporting multishot support", text)
    print("functional output (interpreter == native):")
    sys.stdout.write(text)
    if not text.endswith("\n"):
        print()
    return text


def parse_bench_output(text):
    config = {}
    pbuf_mode = None
    rows = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        if parts[0] == "MS_BENCH_CONFIG":
            for p in parts[1:]:
                if "=" in p:
                    k, v = p.split("=", 1)
                    config[k] = int(v)
        elif parts[0] == "MS_BENCH_PBUF":
            for p in parts[1:]:
                if p.startswith("mode="):
                    pbuf_mode = int(p.split("=", 1)[1])
        elif parts[0] == "MS_BENCH":
            kv = {}
            for p in parts[1:]:
                if "=" in p:
                    k, v = p.split("=", 1)
                    kv[k] = v
            variant = kv.get("variant")
            workload = kv.get("workload")
            if variant is not None and workload is not None:
                rows[(variant, workload)] = kv
    return config, pbuf_mode, rows


def run_benchmark(tmp, results_dir, tag, reps, functional_text):
    if not BENCH_SRC.exists():
        fail(f"missing benchmark driver source: {BENCH_SRC}")
    env = base_env()
    env["ANIO_MS_BENCH_REPS"] = str(max(1, min(101, reps)))
    exe = tmp / "anio_uring_multishot_bench"
    build = subprocess.run(
        [str(ANLANG), "build", str(BENCH_SRC), "-O2", "-o", str(exe)],
        cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean("bench build", build)
    if not exe.exists():
        fail("benchmark build did not produce executable")
    proc = subprocess.run(
        [str(exe)], cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
    )
    if proc.returncode != 0 or proc.stderr.strip():
        fail(f"benchmark run failed rc={proc.returncode}",
             proc.stdout + proc.stderr)
    out_text = proc.stdout.decode("utf-8", "replace")
    if "MS_BENCH_DONE" not in out_text:
        fail("benchmark output missing MS_BENCH_DONE", out_text)
    config, pbuf_mode, raw_rows = parse_bench_output(out_text)

    results = []
    metrics_by_key = {}
    for variant in ("io_uring_before", "io_uring_after"):
        for workload in ("accept", "recv"):
            kv = raw_rows.get((variant, workload))
            if kv is None:
                fail(f"benchmark missing row {variant}/{workload}", out_text)
            status = kv.get("status", "unknown")
            row = {
                "variant": variant,
                "workload": workload,
                "exec_mode": "native",
                "status": status,
            }
            if status == "ok":
                count = int(kv["count"])
                elapsed = int(kv["elapsed_ns"])
                lats = [int(x) for x in kv.get("latencies_ns", "").split(",") if x]
                rcounts = [int(x) for x in kv.get("rep_counts", "").split(",") if x]
                if count <= 0 or elapsed <= 0 or not lats or len(lats) != len(rcounts):
                    fail(f"invalid benchmark metrics for {variant}/{workload}: {kv}")
                rep_tputs = [
                    rc * 1e9 / lat for rc, lat in zip(rcounts, lats) if lat > 0
                ]
                if not rep_tputs:
                    fail(f"invalid benchmark rep throughput for {variant}/{workload}: {kv}")
                tput = statistics.median(rep_tputs)
                row["metrics"] = {
                    "count": count,
                    "elapsed_ns": elapsed,
                    "throughput_per_s": tput,
                    "throughput_basis": (
                        "median of per-repetition throughput samples"
                    ),
                    "total_throughput_per_s": count * 1e9 / elapsed,
                    "p50_ns": int(kv["p50_ns"]),
                    "p99_ns": int(kv["p99_ns"]),
                    "max_ns": int(kv["max_ns"]),
                    "latency_basis": "per-repetition elapsed (ns)",
                    "rep_latencies_ns": lats,
                    "rep_counts": rcounts,
                    "rep_throughputs_per_s": rep_tputs,
                    "reps": len(lats),
                }
                metrics_by_key[(variant, workload)] = row["metrics"]
            else:
                row["reason"] = kv.get("reason", "SKIP")
                if "fallback_reason" in kv:
                    row["fallback_reason"] = int(kv["fallback_reason"])
                if "fallback_errno" in kv:
                    row["fallback_errno"] = int(kv["fallback_errno"])
            results.append(row)

    comparisons = []
    ratios = []
    all_ok = True
    for workload in ("accept", "recv"):
        base = metrics_by_key.get(("io_uring_before", workload))
        cand = metrics_by_key.get(("io_uring_after", workload))
        if base is None or cand is None:
            comparisons.append({
                "name": f"{workload}_multishot_vs_per_op",
                "workload": workload,
                "baseline": "io_uring_before",
                "candidate": "io_uring_after",
                "status": "skip",
                "target_status": "skip",
                "reason": "SKIP io_uring benchmark rows unavailable",
            })
            all_ok = False
            continue
        ratio = cand["throughput_per_s"] / base["throughput_per_s"]
        ratios.append(ratio)
        cell_status = "pass" if ratio >= 1.30 else "miss"
        comparisons.append({
            "name": f"{workload}_multishot_vs_per_op",
            "workload": workload,
            "baseline": "io_uring_before",
            "candidate": "io_uring_after",
            "throughput_ratio": ratio,
            "p50_ratio": cand["p50_ns"] / base["p50_ns"] if base["p50_ns"] > 0 else 0.0,
            "p99_ratio": cand["p99_ns"] / base["p99_ns"] if base["p99_ns"] > 0 else 0.0,
            "baseline_throughput_per_s": base["throughput_per_s"],
            "candidate_throughput_per_s": cand["throughput_per_s"],
            "baseline_p50_ns": base["p50_ns"],
            "candidate_p50_ns": cand["p50_ns"],
            "target_status": cell_status,
        })
    if ratios and len(ratios) == 2 and all(r > 0 for r in ratios):
        geomean = math.prod(ratios) ** (1.0 / len(ratios))
        best = max(ratios)
        overall_ok = (all(r >= 1.30 for r in ratios) and
                      geomean >= 1.30 and best >= 1.50)
        overall_status = "pass" if overall_ok else "miss"
    else:
        geomean = 0.0
        best = 0.0
        overall_status = "skip"

    support = {}
    pbuf_mode_fn = None
    legacy_mode_fn = None
    for line in functional_text.splitlines():
        if line.startswith("MS_CAP name="):
            parts = dict(p.split("=", 1) for p in line.split()[1:])
            support[parts["name"]] = {
                "supported": parts["supported"] == "true",
                "errno": int(parts["errno"]),
            }
        if line.startswith("MS_PBUF mode="):
            pbuf_mode_fn = int(line.split("=", 1)[1])
        if line.startswith("MS_LEGACY_PBUF mode="):
            legacy_mode_fn = int(line.split("=", 1)[1])

    today = datetime.date.today().isoformat()
    payload = {
        "schema": 1,
        "date": today,
        "exec_mode": "native",
        "host": os.uname().nodename,
        "kernel": os.uname().release,
        "arch": os.uname().machine,
        "anlang_root": str(ANLANG_ROOT),
        "command": "python3 tests/anio_uring_multishot_smoke.py",
        "config": config,
        "probes": {
            "capabilities": support,
            "pbuf_mode_default": pbuf_mode_fn,
            "pbuf_mode_bench": pbuf_mode,
            "pbuf_mode_legacy_forced": legacy_mode_fn,
            "pbuf_mode_names": {
                "0": "none",
                "1": "IORING_REGISTER_PBUF_RING",
                "2": "IORING_OP_PROVIDE_BUFFERS (legacy)",
            },
        },
        "target": {
            "description": (
                "Phase 2 multishot slice: per-workload throughput uplift "
                ">= +30% (ratio >= 1.30), geometric mean >= 1.30, and at "
                "least one workload >= +50% (ratio >= 1.50)"
            ),
            "min_workload_throughput_ratio": 1.30,
            "min_geomean_throughput_ratio": 1.30,
            "min_best_workload_ratio": 1.50,
            "workload_classes": 2,
            "roadmap_full_phase2_requires_three_classes": True,
            "phase2_full_claim": False,
            "geomean_throughput_ratio": geomean,
            "best_workload_throughput_ratio": best,
            "status": overall_status,
            "note": (
                "Measured on this host only. The full Phase 2 acceptance "
                "also requires at least three independent workload classes; "
                "this slice covers two (accept, recv)."
            ),
        },
        "results": results,
        "comparisons": comparisons,
        "raw_output": out_text,
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    out_path = results_dir / f"linux-uring-multishot-{today}-{tag}.json"
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n",
                        encoding="utf-8")
    try:
        reloaded = json.loads(out_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail(f"invalid benchmark JSON {out_path}: {exc}")
    if reloaded.get("schema") != 1:
        fail("benchmark JSON schema must be 1")
    for cmp_row in comparisons:
        if "throughput_ratio" in cmp_row:
            print(f"MS_TARGET workload={cmp_row['workload']} "
                  f"status={cmp_row['target_status']} "
                  f"throughput_ratio={cmp_row['throughput_ratio']:.4f} "
                  f"baseline_tput={cmp_row['baseline_throughput_per_s']:.1f} "
                  f"candidate_tput={cmp_row['candidate_throughput_per_s']:.1f}")
    print(f"MS_TARGET overall status={overall_status} "
          f"geomean_throughput_ratio={geomean:.4f} "
          f"best_workload_ratio={best:.4f} "
          f"pbuf_mode={pbuf_mode if pbuf_mode is not None else pbuf_mode_fn}")
    print(f"benchmark JSON: {out_path}")
    return payload, out_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-functional", action="store_true")
    parser.add_argument("--skip-bench", action="store_true")
    parser.add_argument("--results-dir", default=None)
    parser.add_argument("--tag", default="smoke")
    parser.add_argument("--bench-reps", type=int, default=11)
    args = parser.parse_args()
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path in (ANIO, ANIO_URING, ANIO_TCP, ANIO_PIPE):
        if not path.exists():
            fail(f"anio module missing at {path}")
    with tempfile.TemporaryDirectory(prefix="anio-uring-multishot-") as td:
        tmp = Path(td)
        if args.skip_functional:
            functional_text = ""
        else:
            functional_text = run_functional(tmp)
        if not args.skip_bench:
            results_root = (Path(args.results_dir) if args.results_dir
                            else tmp / "results")
            run_benchmark(tmp, results_root, args.tag, args.bench_reps,
                          functional_text)
    print("anio uring multishot smoke ok (interpreter + native parity)")


if __name__ == "__main__":
    main()
