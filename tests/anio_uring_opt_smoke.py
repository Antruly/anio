#!/usr/bin/env python3
"""Smoke-test the pure-AnLang io_uring Phase 2 optimization slice.

Covers, in interpreter and native modes with identical output:
- capability probing for batch submit/harvest, registered files, registered
  buffers, SQPOLL, multishot accept and multishot recv, with truthful
  SKIP lines for any feature the kernel or ANIO_IO_URING_OPT_DISABLE rejects;
- explicit epoll fallback with recorded loop_fallback_error/reason when
  io_uring or a requested opt-in feature is unavailable;
- batched submit/harvest (submit_nop + uring_flush + batch counters);
- fixed-file and registered-buffer pool reuse (IO_URING_OP_READ/WRITE with
  IOSQE_FIXED_FILE, READ_FIXED/WRITE_FIXED, caller bytes copyback and ready_data);
- optional SQPOLL, multishot accept and multishot recv with provided buffer
  ring, cancellation via IORING_OP_ASYNC_CANCEL and honest unavailability;
- a reproducible pure-AnLang throughput/latency benchmark driver
  (bench/anl/anio_uring_opt_bench.anl) producing schema-1 comparison JSON and
  truthful PASS/FAIL/SKIP gate output (lenient smoke gate, strict negative gate
  and disabled-environment SKIP/fallback run).

Run from the repository root:
    python3 tests/anio_uring_opt_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BENCH_SRC = REPO / "bench" / "anl" / "anio_uring_opt_bench.anl"
ANIO = REPO / "src" / "anio.anl"
ANIO_URING = REPO / "src" / "anio_uring.anl"
ANIO_TCP = REPO / "src" / "anio_tcp.anl"


def _default_anlang_root():
    for candidate in (Path.home() / "AnLangCode", REPO.parent / "AnLangCode"):
        if (candidate / "build" / "anlangc").is_file():
            return candidate
    return Path.home() / "AnLangCode"


ANLANG_ROOT = Path(os.environ.get("ANLANG_ROOT", str(_default_anlang_root())))
ANLANG = ANLANG_ROOT / "build" / "anlangc"
STDLIB = ANLANG_ROOT / "anlang" / "lib"

FEATURES = [
    ("batch", 1),
    ("files", 2),
    ("buffers", 4),
    ("sqpoll", 8),
    ("multishot_accept", 16),
    ("multishot_recv", 32),
    ("single_issuer", 64),
    ("defer_taskrun", 128),
]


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


def make_functional_source(fixed_path):
    source = f'''(anl 1
  (module anio_uring_opt_smoke)
  (import "{ANIO}"
    (only loop_new_with_backend loop_new_uring_opts loop_free loop_backend
          loop_fallback_error loop_fallback_reason loop_provider_requested
          loop_opt_features loop_batch_size poll ready_count ready_token
          ready_events ready_result ready_error ready_op ready_data
          timer_start timer_stop timer_count
          op_begin op_finish op_cancel op_state
          completion_count completion_op completion_token completion_kind completion_result completion_error clear_completions
          err_timeout add_fd remove_fd event_read event_write event_error event_timer
          submit_connect submit_accept submit_send submit_recv submit_nop
          submit_read_file_fixed submit_write_file_fixed
          submit_read_fixed submit_write_fixed
          submit_accept_multi submit_recv_multi
          uring_flush uring_set_batch_size
          uring_batch_submits uring_batch_harvests uring_batch_cqes
          uring_register_file uring_register_buffers uring_unregister_buffers
          uring_setup_buf_ring uring_sqpoll_active
          uring_registered_file_ops uring_registered_buf_ops
          uring_multishot_accept_cqes uring_multishot_recv_cqes
          uring_async_cancels
          io_uring_opt_capabilities io_uring_opt_capability_error))
  (import "{ANIO_TCP}" (only listen_v4 socket_v4 local_port send close))
  (import "{REPO}/src/anio_pipe.anl"
    (only (create pipe_create) (read_fd pipe_read_fd) (write_fd pipe_write_fd)
          (read pipe_read) (close_pair pipe_close_pair)))
  (import "std/os.anl" (only file_open_rw fd_close write))
  (import "std/env.anl" (only (set env_set)))
  (import "std/errno.anl" (only enosys eopnotsupp einval))
  (import "std/io.anl" (only println_i64 println_u64 println_u32))
  (import "std/string.anl" (only println_string))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32 assert_eq_string))

  (fn wait_op (params (loop i64) (op i64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (eq (call op_state loop op) (const u32 1))
                (lt tries (const u64 200))) (do
      (let p (call poll loop (const i64 50)))
      (set tries (add tries (const u64 1)))))
    (call assert_true (ne (call op_state loop op) (const u32 1)))
    (return (const unit)))

  (fn feature_line
    (params (name string) (bit u32)) (ret unit) (effects io alloc abort)
    (let err (call io_uring_opt_capability_error bit))
    (let supported (eq err (const i64 0)))
    (let line "CAP name=")
    (set line (str.concat line name))
    (set line (str.concat line " supported="))
    (if supported (do (set line (str.concat line "true"))) (do (set line (str.concat line "false"))))
    (set line (str.concat line " errno="))
    (set line (str.concat line (str.from_i64 err)))
    (call println_string line)
    (if (not supported)
      (do
        (let skip "SKIP io_uring opt feature=")
        (set skip (str.concat skip name))
        (set skip (str.concat skip " reason="))
        (set skip (str.concat skip (str.from_i64 err)))
        (call println_string skip))
      (do))
    (return (const unit)))

  (fn shared_scenario
    (params (loop i64) (expected u32) (label string)) (ret unit) (effects io alloc abort)
    (call assert_eq_u32 (call loop_backend loop) expected)
    (let tid (call timer_start loop (const u64 5) (const u64 0)))
    (call assert_true (gt tid (const i64 0)))
    (call assert_eq_i64 (call timer_count loop) (const i64 1))
    (let p1 (call poll loop (const i64 1000)))
    (call assert_eq_i64 p1 (const i64 1))
    (call assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 tid))
    (call assert_eq_u32 (call ready_events loop (const u64 0)) (call event_timer))
    (call assert_eq_i64 (call timer_count loop) (const i64 0))
    (let op1 (call op_begin loop (const u32 77) (const u64 123) (const i64 0)))
    (call assert_true (gt op1 (const i64 0)))
    (call assert_true (call op_finish loop op1 (const i64 42) (const i64 3)))
    (call assert_eq_u32 (call op_state loop op1) (const u32 2))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 42))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 3))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let op2 (call op_begin loop (const u32 78) (const u64 124) (const i64 0)))
    (call assert_true (call op_cancel loop op2))
    (call assert_eq_u32 (call op_state loop op2) (const u32 3))
    (let pair (call pipe_create))
    (call assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (call assert_true (call add_fd loop rfd (call event_read) (const u64 9)))
    (call assert_eq_i64 (call write wfd "opt-data") (const i64 8))
    (let got (const bool false))
    (let tries (const u64 0))
    (while (and (not got) (lt tries (const u64 30))) (do
      (let pr (call poll loop (const i64 50)))
      (let ri (const u64 0))
      (while (lt ri (cast wrap u64 (call ready_count loop))) (do
        (if (eq (call ready_token loop ri) (const u64 9))
          (do (set got (const bool true))) (do))
        (set ri (add ri (const u64 1)))))
      (set tries (add tries (const u64 1)))))
    (call assert_true got)
    (call assert_eq_string (call pipe_read rfd (const u64 64)) "opt-data")
    (call assert_true (call remove_fd loop rfd))
    (call pipe_close_pair pair)
    (call println_string label)
    (return (const unit)))

  (fn test_batch (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_uring_opts (const u32 1) (const u32 8)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (call assert_eq_u32 (call loop_provider_requested l) (const u32 3))
    (call assert_eq_i64 (call loop_fallback_error l) (const i64 0))
    (call assert_eq_u32 (call loop_opt_features l) (const u32 1))
    (call assert_eq_u32 (call loop_batch_size l) (const u32 8))
    (call assert_true (call uring_set_batch_size l (const u32 4)))
    (call assert_eq_u32 (call loop_batch_size l) (const u32 4))
    (call assert_false (call uring_set_batch_size l (const u32 65)))
    (let ops (const u64 5))
    (let i (const u64 0))
    (while (lt i ops) (do
      (let op (call submit_nop l (add (const u64 100) i) (const i64 5000)))
      (call assert_true (gt op (const i64 0)))
      (set i (add i (const u64 1)))))
    (let fl (call uring_flush l))
    (call assert_eq_i64 fl (cast wrap i64 ops))
    (let tries (const u64 0))
    (while (and (lt (call completion_count l) ops) (lt tries (const u64 100))) (do
      (let p (call poll l (const i64 10)))
      (set tries (add tries (const u64 1)))))
    (call assert_eq_u64 (call completion_count l) ops)
    (let oi (const u64 0))
    (while (lt oi ops) (do
      (let opid (call completion_op l oi))
      (call assert_true (gt opid (const i64 0)))
      (call assert_eq_i64 (call completion_result l oi) (const i64 0))
      (call assert_eq_i64 (call completion_error l oi) (const i64 0))
      (set oi (add oi (const u64 1)))))
    (call assert_true (ge (call uring_batch_submits l) (const u64 1)))
    (call assert_true (ge (call uring_batch_harvests l) (const u64 1)))
    (call assert_true (ge (call uring_batch_cqes l) (const u64 2)))
    (let cc (call clear_completions l))
    (call assert_eq_u64 cc ops)
    (call loop_free l)
    (call println_string "batch ok")
    (return (const unit)))

  (fn test_fixed_file (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_uring_opts (const u32 2) (const u32 16)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (let fd (call file_open_rw "{fixed_path}"))
    (call assert_true (gt fd (const i64 0)))
    (call assert_true (call uring_register_file l (const u32 0) fd))
    (let b (bytes.new (const u64 32)))
    (let bl (bytes.set_len b (const u64 32)))
    (call assert_true (bytes.copy_from_str b (const u64 0) "file-fixed-data" (const u64 0) (const u64 15)))
    (let ow (call submit_write_file_fixed l (const u32 0) b (const u64 15)
                  (const u64 0) (const u64 11) (const i64 5000)))
    (call assert_true (gt ow (const i64 0)))
    (call wait_op l ow)
    (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 15))
    (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
    (let c0 (call clear_completions l))
    (let rb (bytes.new (const u64 32)))
    (let rbl (bytes.set_len rb (const u64 32)))
    (let orr (call submit_read_file_fixed l (const u32 0) rb (const u64 15)
                   (const u64 0) (const u64 12) (const i64 5000)))
    (call assert_true (gt orr (const i64 0)))
    (call wait_op l orr)
    (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 15))
    (call assert_eq_string (bytes.slice_to_string rb (const u64 0) (const u64 15))
                           "file-fixed-data")
    (call assert_true (gt (call uring_registered_file_ops l) (const u64 0)))
    (call loop_free l)
    (let cfd (call fd_close fd))
    (bytes.free b)
    (bytes.free rb)
    (call println_string "fixed_file ok")
    (return (const unit)))

  (fn test_fixed_buffer (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_uring_opts (const u32 6) (const u32 16)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (let fd (call file_open_rw "{fixed_path}"))
    (call assert_true (gt fd (const i64 0)))
    (call assert_true (call uring_register_file l (const u32 0) fd))
    (call assert_true (call uring_register_buffers l (const u32 2) (const u64 4096)))
    (let ow (call submit_write_fixed l (const u32 0) (const u32 0)
                  "fixed-buffer-data" (const u64 0) (const u64 21) (const i64 5000)))
    (call assert_true (gt ow (const i64 0)))
    (call wait_op l ow)
    (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 17))
    (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
    (let c0 (call clear_completions l))
    (let orr (call submit_read_fixed l (const u32 0) (const u32 1) (const u64 17)
                   (const u64 0) (const u64 22) (const i64 5000)))
    (call assert_true (gt orr (const i64 0)))
    (call wait_op l orr)
    (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 17))
    (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
    (let rc (call ready_count l))
    (let found (const bool false))
    (let idx (const u64 0))
    (while (lt idx (cast wrap u64 rc)) (do
      (if (and (eq (call ready_op l idx) orr) (eq (call ready_result l idx) (const i64 17)))
        (do
          (call assert_eq_string (call ready_data l idx) "fixed-buffer-data")
          (set found (const bool true)))
        (do))
      (set idx (add idx (const u64 1)))))
    (call assert_true found)
    (call assert_true (gt (call uring_registered_file_ops l) (const u64 0)))
    (call assert_true (gt (call uring_registered_buf_ops l) (const u64 0)))
    (call assert_true (call uring_unregister_buffers l))
    (call loop_free l)
    (let cfd2 (call fd_close fd))
    (call println_string "fixed_buffer ok")
    (return (const unit)))

  (fn test_sqpoll (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_uring_opts (const u32 9) (const u32 8)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (call assert_eq_u32 (call loop_opt_features l) (const u32 9))
    (call assert_true (call uring_sqpoll_active l))
    (let o1 (call submit_nop l (const u64 1) (const i64 5000)))
    (let o2 (call submit_nop l (const u64 2) (const i64 5000)))
    (call assert_true (gt o1 (const i64 0)))
    (call assert_true (gt o2 (const i64 0)))
    (let fl (call uring_flush l))
    (call assert_true (ge fl (const i64 0)))
    (call wait_op l o1)
    (call wait_op l o2)
    (call assert_eq_u64 (call completion_count l) (const u64 2))
    (let cc (call clear_completions l))
    (call loop_free l)
    (call println_string "sqpoll ok")
    (return (const unit)))

  (fn test_ms_accept (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_uring_opts (const u32 17) (const u32 16)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (let lfd (call listen_v4 "127.0.0.1" (const u32 0) (const u32 8)))
    (call assert_true (gt lfd (const i64 0)))
    (let port (call local_port lfd))
    (let c1 (call socket_v4))
    (let c2 (call socket_v4))
    (let oc1 (call submit_connect l c1 "127.0.0.1" (cast wrap u32 port)
                   (const u64 21) (const i64 5000)))
    (call assert_true (gt oc1 (const i64 0)))
    (call wait_op l oc1)
    (let ccl0 (call clear_completions l))
    (let oc2 (call submit_connect l c2 "127.0.0.1" (cast wrap u32 port)
                   (const u64 22) (const i64 5000)))
    (call assert_true (gt oc2 (const i64 0)))
    (call wait_op l oc2)
    (let ccl1 (call clear_completions l))
    (let oa (call submit_accept_multi l lfd (const u64 23) (const i64 5000)))
    (call assert_true (gt oa (const i64 0)))
    (let got (const u64 0))
    (let tries (const u64 0))
    (while (and (lt got (const u64 2)) (lt tries (const u64 100))) (do
      (let p (call poll l (const i64 50)))
      (let rc (cast wrap u64 (call ready_count l)))
      (let idx (const u64 0))
      (while (lt idx rc) (do
        (if (and (eq (call ready_token l idx) (const u64 23))
                 (gt (call ready_result l idx) (const i64 0)))
          (do
            (set got (add got (const u64 1)))
            (let afd (call ready_result l idx))
            (call close afd))
          (do))
        (set idx (add idx (const u64 1)))))
      (set tries (add tries (const u64 1)))))
    (call assert_eq_u64 got (const u64 2))
    (call assert_eq_u32 (call op_state l oa) (const u32 1))
    (call assert_true (call op_cancel l oa))
    (call assert_eq_u32 (call op_state l oa) (const u32 3))
    (let pcan (call poll l (const i64 20)))
    (call assert_true (ge (call uring_multishot_accept_cqes l) (const u64 2)))
    (call close c1)
    (call close c2)
    (call close lfd)
    (call loop_free l)
    (call println_string "multishot_accept ok")
    (return (const unit)))

  (fn test_ms_recv (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_uring_opts (const u32 49) (const u32 16)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 3))
    (call assert_true (call uring_setup_buf_ring l (const u32 0) (const u32 8) (const u64 256)))
    (let lfd (call listen_v4 "127.0.0.1" (const u32 0) (const u32 8)))
    (let port (call local_port lfd))
    (let cfd (call socket_v4))
    (let oc (call submit_connect l cfd "127.0.0.1" (cast wrap u32 port)
                  (const u64 31) (const i64 5000)))
    (call wait_op l oc)
    (let ccl0 (call clear_completions l))
    (let oa (call submit_accept l lfd (const u64 32) (const i64 5000)))
    (call wait_op l oa)
    (let afd (call completion_result l (const u64 0)))
    (call assert_true (gt afd (const i64 0)))
    (let ccl1 (call clear_completions l))
    (let orm (call submit_recv_multi l afd (const u64 33) (const i64 5000)))
    (call assert_true (gt orm (const i64 0)))
    (let s1 (call send cfd "alpha"))
    (call assert_eq_i64 s1 (const i64 5))
    (let got1 (const bool false))
    (let tries1 (const u64 0))
    (while (and (not got1) (lt tries1 (const u64 100))) (do
      (let p (call poll l (const i64 50)))
      (let rc (cast wrap u64 (call ready_count l)))
      (let idx (const u64 0))
      (while (lt idx rc) (do
        (if (eq (call ready_token l idx) (const u64 33))
          (do
            (if (eq (call ready_result l idx) (const i64 5))
              (do
                (call assert_eq_string (call ready_data l idx) "alpha")
                (set got1 (const bool true)))
              (do)))
          (do))
        (set idx (add idx (const u64 1)))))
      (set tries1 (add tries1 (const u64 1)))))
    (call assert_true got1)
    (let s2 (call send cfd "beta"))
    (call assert_eq_i64 s2 (const i64 4))
    (let got2 (const bool false))
    (let tries2 (const u64 0))
    (while (and (not got2) (lt tries2 (const u64 100))) (do
      (let p2 (call poll l (const i64 50)))
      (let rc2 (cast wrap u64 (call ready_count l)))
      (let idx2 (const u64 0))
      (while (lt idx2 rc2) (do
        (if (eq (call ready_token l idx2) (const u64 33))
          (do
            (if (eq (call ready_result l idx2) (const i64 4))
              (do
                (call assert_eq_string (call ready_data l idx2) "beta")
                (set got2 (const bool true)))
              (do)))
          (do))
        (set idx2 (add idx2 (const u64 1)))))
      (set tries2 (add tries2 (const u64 1)))))
    (call assert_true got2)
    (call assert_eq_u32 (call op_state l orm) (const u32 1))
    (call assert_true (call op_cancel l orm))
    (call assert_eq_u32 (call op_state l orm) (const u32 3))
    (let pcan (call poll l (const i64 20)))
    (call assert_true (ge (call uring_multishot_recv_cqes l) (const u64 2)))
    (call assert_true (ge (call uring_async_cancels l) (const u64 1)))
    (call close afd)
    (call close cfd)
    (call close lfd)
    (call loop_free l)
    (call println_string "multishot_recv ok")
    (return (const unit)))

  (fn test_fallback (params) (ret unit) (effects io alloc abort)
    (let s0 (call env_set "ANIO_IO_URING_DISABLE" "1"))
    (let l (call loop_new_uring_opts (const u32 63) (const u32 8)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 1))
    (call assert_eq_u32 (call loop_provider_requested l) (const u32 3))
    (call assert_eq_i64 (call loop_fallback_error l) (call enosys))
    (call assert_eq_u32 (call loop_fallback_reason l) (const u32 1))
    (call assert_eq_u32 (call loop_opt_features l) (const u32 0))
    (call assert_eq_u32 (call loop_batch_size l) (const u32 0))
    (let tid (call timer_start l (const u64 5) (const u64 0)))
    (call assert_true (gt tid (const i64 0)))
    (call assert_eq_i64 (call poll l (const i64 1000)) (const i64 1))
    (call assert_eq_u32 (call ready_events l (const u64 0)) (call event_timer))
    (call loop_free l)
    (call println_string "fallback disable ok")
    (let s1 (call env_set "ANIO_IO_URING_DISABLE" "0"))
    (let s2 (call env_set "ANIO_IO_URING_OPT_DISABLE" "8"))
    (let e8 (call io_uring_opt_capability_error (const u32 8)))
    (call assert_eq_i64 e8 (call eopnotsupp))
    (let l2 (call loop_new_uring_opts (const u32 8) (const u32 8)))
    (call assert_true (gt l2 (const i64 0)))
    (call assert_eq_u32 (call loop_backend l2) (const u32 1))
    (call assert_eq_u32 (call loop_fallback_reason l2) (const u32 10))
    (call assert_eq_i64 (call loop_fallback_error l2) (call eopnotsupp))
    (call assert_eq_u32 (call loop_opt_features l2) (const u32 0))
    (call loop_free l2)
    (let s3 (call env_set "ANIO_IO_URING_OPT_DISABLE" "0"))
    (let bad (call loop_new_uring_opts (const u32 256) (const u32 8)))
    (call assert_eq_i64 bad (const i64 0))
    (let ebad (call io_uring_opt_capability_error (const u32 256)))
    (call assert_eq_i64 ebad (call einval))
    (call println_string "fallback optdisable ok")
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let caps (call io_uring_opt_capabilities))
    (call println_string (str.concat "CAPS mask=" (str.from_u64 caps)))
    (call feature_line "batch" (const u32 1))
    (call feature_line "files" (const u32 2))
    (call feature_line "buffers" (const u32 4))
    (call feature_line "sqpoll" (const u32 8))
    (call feature_line "multishot_accept" (const u32 16))
    (call feature_line "multishot_recv" (const u32 32))
    (call feature_line "single_issuer" (const u32 64))
    (call feature_line "defer_taskrun" (const u32 128))
    (let le (call loop_new_with_backend (const u32 1)))
    (call assert_true (gt le (const i64 0)))
    (call shared_scenario le (const u32 1) "epoll shared ok")
    (call loop_free le)
    (if (ne (band caps (const u64 1)) (const u64 0))
      (do
        (let lo (call loop_new_uring_opts (const u32 1) (const u32 8)))
        (call shared_scenario lo (const u32 3) "io_uring opt shared ok")
        (call loop_free lo)
        (call test_batch)
        (let bits (band caps (const u64 2)))
        (if (ne bits (const u64 0))
          (do (call test_fixed_file))
          (do))
        (if (eq (band caps (const u64 6)) (const u64 6))
          (do (call test_fixed_buffer))
          (do))
        (if (ne (band caps (const u64 8)) (const u64 0))
          (do (call test_sqpoll))
          (do))
        (if (ne (band caps (const u64 16)) (const u64 0))
          (do (call test_ms_accept))
          (do))
        (if (ne (band caps (const u64 32)) (const u64 0))
          (do (call test_ms_recv))
          (do)))
      (do (call println_string "SKIP io_uring opt unavailable")))
    (call test_fallback)
    (call println_string "anio uring opt smoke ok")
    (return (const u32 0))))
'''
    return source.replace('(assert_', '(call assert_')


def run_functional(tmp):
    source = make_functional_source(str(tmp / "fixed.dat"))
    src = tmp / "anio_uring_opt_smoke.anl"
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
    if b"anio uring opt smoke ok" not in iout:
        fail("interpreter output missing final marker", iout + interp.stderr)
    for marker in (b"epoll shared ok", b"fallback disable ok",
                   b"fallback optdisable ok"):
        if marker not in iout:
            fail(f"interpreter output missing {marker.decode()}",
                 iout + interp.stderr)

    exe = tmp / "anio_uring_opt_smoke"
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
    caps = None
    cap_errors = {}
    for line in text.splitlines():
        if line.startswith("CAPS mask="):
            caps = int(line.split("=", 1)[1])
        if line.startswith("CAP name="):
            parts = dict(p.split("=", 1) for p in line.split()[1:])
            cap_errors[parts["name"]] = (parts["supported"] == "true",
                                         int(parts["errno"]))
    if caps is None:
        fail("missing CAPS line", text)
    markers = {
        "batch": "batch ok",
        "files": "fixed_file ok",
        "sqpoll": "sqpoll ok",
        "multishot_accept": "multishot_accept ok",
        "multishot_recv": "multishot_recv ok",
    }
    for name, bit in FEATURES:
        supported, err = cap_errors.get(name, (False, -1))
        if supported and (caps & bit) != 0:
            if err != 0:
                fail(f"feature {name} supported but errno={err}")
            if name in markers and markers[name] not in text:
                fail(f"supported feature {name} missing marker {markers[name]}",
                     text)
            if name in ("files", "buffers") and (caps & 6) == 6:
                if "fixed_buffer ok" not in text:
                    fail("mixed fixed-file/fixed-buffer marker missing", text)
        else:
            if err <= 0:
                fail(f"unsupported feature {name} missing positive errno: {err}")
            if f"SKIP io_uring opt feature={name} reason={err}" not in text:
                fail(f"unsupported feature {name} missing SKIP marker", text)
            if name in markers and markers[name] in text:
                fail(f"unsupported feature {name} claimed ok marker", text)
    print("functional output (interpreter == native):")
    sys.stdout.write(text)
    if not text.endswith("\n"):
        print()
    return {"caps": caps, "cap_errors": cap_errors, "output": text}


def parse_bench_output(text):
    rows = {}
    config = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if not parts or parts[0] != "OPT_BENCH":
            continue
        kv = {}
        for p in parts[1:]:
            if "=" in p:
                k, v = p.split("=", 1)
                kv[k] = v
        backend = kv.get("backend")
        workload = kv.get("workload")
        if backend is None or workload is None:
            continue
        if backend not in rows:
            rows[backend] = {}
        rows[backend][workload] = kv
    return rows


def build_row(exec_mode, backend, workload, kv):
    status = kv.get("status", "unknown")
    row = {
        "exec_mode": exec_mode,
        "backend": backend,
        "workload": workload,
        "status": status,
    }
    if status == "ok":
        count = int(kv["count"])
        elapsed = int(kv["elapsed_ns"])
        lats = [int(x) for x in kv.get("latencies_ns", "").split(",") if x]
        row["metrics"] = {
            "count": count,
            "throughput_per_s": (count * 1e9 / elapsed) if elapsed > 0 else 0.0,
            "p50_ns": int(kv["p50_ns"]),
            "p99_ns": int(kv["p99_ns"]),
            "max_ns": int(kv["max_ns"]),
            "elapsed_ns": elapsed,
            "batch_latencies_ns": lats,
            "batches": len(lats),
        }
    else:
        row["reason"] = kv.get("reason", "SKIP io_uring fallback=epoll")
        if "fallback_reason" in kv:
            row["fallback_reason"] = int(kv["fallback_reason"])
        if "fallback_errno" in kv:
            row["fallback_errno"] = int(kv["fallback_errno"])
    return row


def validate_rows(rows, exec_modes, caps):
    expected_backends = ["epoll", "io_uring", "io_uring_batch1",
                         "io_uring_batch16", "io_uring_fixed"]
    expected_workloads = {
        "epoll": ["op"],
        "io_uring": ["op"],
        "io_uring_batch1": ["nop_batch"],
        "io_uring_batch16": ["nop_batch"],
        "io_uring_fixed": ["fixed_io"],
    }
    for mode in exec_modes:
        if mode not in rows:
            fail(f"benchmark missing exec mode {mode}")
        for backend in expected_backends:
            if backend not in rows[mode]:
                fail(f"benchmark missing backend {backend} in {mode}")
            for workload in expected_workloads[backend]:
                kv = rows[mode][backend].get(workload)
                if kv is None:
                    fail(f"benchmark missing {mode}/{backend}/{workload}")
                status = kv["status"]
                if backend == "epoll":
                    if status != "ok":
                        fail(f"epoll {workload} row must be ok: {kv}")
                elif (caps & 1) == 0:
                    if status != "skip":
                        fail(f"io_uring unavailable must skip {backend}: {kv}")
                    if "SKIP" not in kv.get("reason", "") or \
                       "fallback" not in kv.get("reason", ""):
                        fail(f"skip row missing SKIP/fallback: {kv}")
                elif backend == "io_uring_fixed" and (caps & 6) != 6:
                    if status != "skip":
                        fail(f"fixed feature unavailable must skip: {kv}")
                if status == "ok":
                    row = build_row(mode, backend, workload, kv)
                    m = row["metrics"]
                    if m["count"] <= 0 or m["throughput_per_s"] <= 0:
                        fail(f"bad count/throughput: {row}")
                    if not (0 <= m["p50_ns"] <= m["p99_ns"] <= m["max_ns"]):
                        fail(f"bad latency ordering: {row}")
                    if len(m["batch_latencies_ns"]) != m["batches"] or \
                       m["batches"] <= 0:
                        fail(f"raw batch latencies missing: {row}")
                elif status != "skip":
                    fail(f"unexpected benchmark row status: {kv}")


def evaluate_gate(payload, min_tput, max_lat, label="GATE"):
    lines = []
    cells = []
    for cmp_def in payload["comparisons"]:
        base_key = (cmp_def["exec_mode"], cmp_def["baseline"],
                    cmp_def["workload"])
        cand_key = (cmp_def["exec_mode"], cmp_def["candidate"],
                    cmp_def["workload"])
        base = payload["_row_index"].get(base_key)
        cand = payload["_row_index"].get(cand_key)
        if base is None or cand is None or base["status"] != "ok" or \
           cand["status"] != "ok":
            cell = {
                "exec_mode": cmp_def["exec_mode"],
                "comparison": cmp_def["name"],
                "baseline": cmp_def["baseline"],
                "candidate": cmp_def["candidate"],
                "workload": cmp_def["workload"],
                "status": "skip",
                "reason": "SKIP missing/skipped row",
            }
            cells.append(cell)
            lines.append(
                f"{label} CELL exec={cell['exec_mode']} comparison={cell['comparison']} "
                f"status=skip reason=\"SKIP missing/skipped row\""
            )
            continue
        bm = base["metrics"]
        cm = cand["metrics"]
        tput_ratio = cm["throughput_per_s"] / bm["throughput_per_s"]
        p50_ratio = cm["p50_ns"] / bm["p50_ns"] if bm["p50_ns"] > 0 else 0.0
        p99_ratio = cm["p99_ns"] / bm["p99_ns"] if bm["p99_ns"] > 0 else 0.0
        ok = (tput_ratio >= min_tput and p50_ratio <= max_lat and
              p99_ratio <= max_lat)
        status = "pass" if ok else "fail"
        cell = {
            "exec_mode": cmp_def["exec_mode"],
            "comparison": cmp_def["name"],
            "baseline": cmp_def["baseline"],
            "candidate": cmp_def["candidate"],
            "workload": cmp_def["workload"],
            "status": status,
            "throughput_ratio": tput_ratio,
            "p50_ratio": p50_ratio,
            "p99_ratio": p99_ratio,
            "baseline_throughput_per_s": bm["throughput_per_s"],
            "candidate_throughput_per_s": cm["throughput_per_s"],
            "baseline_p50_ns": bm["p50_ns"],
            "candidate_p50_ns": cm["p50_ns"],
            "baseline_p99_ns": bm["p99_ns"],
            "candidate_p99_ns": cm["p99_ns"],
        }
        cells.append(cell)
        lines.append(
            f"{label} CELL exec={cell['exec_mode']} comparison={cell['comparison']} "
            f"status={status} throughput_ratio={tput_ratio:.6f} "
            f"p50_ratio={p50_ratio:.6f} p99_ratio={p99_ratio:.6f} "
            f"throughput_baseline={bm['throughput_per_s']:.3f} "
            f"throughput_candidate={cm['throughput_per_s']:.3f} "
            f"p50_baseline_ns={bm['p50_ns']} p50_candidate_ns={cm['p50_ns']} "
            f"p99_baseline_ns={bm['p99_ns']} p99_candidate_ns={cm['p99_ns']}"
        )
        if not ok:
            lines.append(
                f"{label} FAIL exec={cell['exec_mode']} comparison={cell['comparison']} "
                f"throughput_ratio={tput_ratio:.6f} p50_ratio={p50_ratio:.6f} "
                f"p99_ratio={p99_ratio:.6f} throughput_baseline={bm['throughput_per_s']:.3f} "
                f"throughput_candidate={cm['throughput_per_s']:.3f} "
                f"p99_baseline_ns={bm['p99_ns']} p99_candidate_ns={cm['p99_ns']}"
            )
    if any(c["status"] == "fail" for c in cells):
        overall = "FAIL"
    elif any(c["status"] == "pass" for c in cells):
        overall = "PASS"
    else:
        overall = "SKIP"
    gate = {
        "status": overall,
        "criteria": {
            "min_throughput_ratio": min_tput,
            "max_latency_ratio": max_lat,
        },
        "rows": cells,
    }
    lines.insert(
        0,
        f"{label} status={overall} min_throughput_ratio={min_tput} "
        f"max_latency_ratio={max_lat}"
    )
    return gate, lines


def run_benchmark(tmp, results_dir, tag, exec_modes, batches, min_tput,
                  max_lat, probe_info, extra_env=None):
    if not BENCH_SRC.exists():
        fail(f"missing benchmark driver source: {BENCH_SRC}")
    bench_file = tmp / "anio_uring_opt_bench.dat"
    env = base_env()
    env["ANIO_OPT_BENCH_BATCHES"] = str(batches)
    env["ANIO_OPT_BENCH_FILE"] = str(bench_file)
    if extra_env:
        env.update(extra_env)
    rows_by_mode = {}
    raw_outputs = []
    if "native" in exec_modes:
        exe = tmp / "anio_uring_opt_bench"
        build = subprocess.run(
            [str(ANLANG), "build", str(BENCH_SRC), "-O2", "-o", str(exe)],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean("bench native build", build)
        if not exe.exists():
            fail("benchmark native build did not produce executable")
        run_env = dict(env)
        libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                    "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                        if Path(p).exists()), None)
        if libasan:
            run_env["LD_PRELOAD"] = libasan
            run_env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=0"
        proc = subprocess.run(
            [str(exe)], cwd=str(REPO), env=run_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
        )
        check_no_sanitizer("bench native", proc)
        if proc.returncode != 0 or proc.stderr.strip():
            fail(f"bench native failed rc={proc.returncode}",
                 proc.stdout + proc.stderr)
        out = proc.stdout.decode("utf-8", "replace")
        raw_outputs.append(out)
        rows_by_mode["native"] = parse_bench_output(out)
    if "interpreter" in exec_modes:
        proc = subprocess.run(
            [str(ANLANG), "run", str(BENCH_SRC)],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600,
        )
        if proc.returncode != 0 or proc.stderr.strip():
            fail(f"bench interpreter failed rc={proc.returncode}",
                 proc.stdout + proc.stderr)
        out = proc.stdout.decode("utf-8", "replace")
        raw_outputs.append(out)
        rows_by_mode["interpreter"] = parse_bench_output(out)
    caps = probe_info["caps"]
    validate_rows(rows_by_mode, exec_modes, caps)
    results = []
    for mode in exec_modes:
        for backend in ["epoll", "io_uring", "io_uring_batch1",
                        "io_uring_batch16", "io_uring_fixed"]:
            for workload, kv in rows_by_mode[mode][backend].items():
                results.append(build_row(mode, backend, workload, kv))
    comparisons = []
    for mode in exec_modes:
        comparisons.append({
            "name": "op_io_uring_vs_epoll",
            "exec_mode": mode,
            "workload": "op",
            "baseline": "epoll",
            "candidate": "io_uring",
        })
        comparisons.append({
            "name": "nop_batch16_vs_batch1",
            "exec_mode": mode,
            "workload": "nop_batch",
            "baseline": "io_uring_batch1",
            "candidate": "io_uring_batch16",
        })
    row_index = {(r["exec_mode"], r["backend"], r["workload"]): r
                 for r in results}
    today = datetime.date.today().isoformat()
    payload = {
        "schema": 1,
        "date": today,
        "mode": "quick",
        "exec_modes": exec_modes,
        "host": os.uname().nodename,
        "kernel": os.uname().release,
        "arch": os.uname().machine,
        "anlang_root": str(ANLANG_ROOT),
        "command": "python3 tests/anio_uring_opt_smoke.py",
        "probes": {
            "available": (caps & 1) != 0,
            "capabilities": caps,
            "capability_errors": {
                k: {"supported": v[0], "errno": v[1]}
                for k, v in probe_info["cap_errors"].items()
            },
        },
        "results": results,
        "comparisons": comparisons,
        "raw_outputs": raw_outputs,
        "_row_index": row_index,
    }
    gate, gate_lines = evaluate_gate(payload, min_tput, max_lat, "GATE")
    parity_gate, parity_lines = evaluate_gate(payload, 0.97, 1.05, "PARITY")
    payload["gate"] = gate
    payload["parity_gate"] = parity_gate
    del payload["_row_index"]
    results_dir.mkdir(parents=True, exist_ok=True)
    out_path = results_dir / f"linux-uring-opt-{today}-{tag}.json"
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n",
                        encoding="utf-8")
    if not out_path.exists():
        fail("benchmark result JSON not written")
    try:
        reloaded = json.loads(out_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail(f"invalid benchmark JSON {out_path}: {exc}")
    if reloaded.get("schema") != 1:
        fail("benchmark JSON schema must be 1")
    return payload, gate_lines, parity_lines, out_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", default=None)
    parser.add_argument("--tag", default="smoke")
    parser.add_argument("--min-throughput-ratio", type=float, default=0.0)
    parser.add_argument("--max-latency-ratio", type=float, default=1000000.0)
    parser.add_argument("--bench-batches", type=int, default=16)
    parser.add_argument("--skip-functional", action="store_true")
    parser.add_argument("--bench-only-native", action="store_true")
    args = parser.parse_args()
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path in (ANIO, ANIO_URING, ANIO_TCP, BENCH_SRC):
        if not path.exists():
            fail(f"anio file missing at {path}")
    with tempfile.TemporaryDirectory(prefix="anio-uring-opt-") as td:
        tmp = Path(td)
        if args.skip_functional:
            caps = 255
            cap_errors = {name: (True, 0) for name, _ in FEATURES}
            functional_text = ""
        else:
            probe_info = run_functional(tmp)
            caps = probe_info["caps"]
            cap_errors = probe_info["cap_errors"]
            functional_text = probe_info["output"]
        probe_info = {
            "caps": caps,
            "cap_errors": cap_errors,
            "output": functional_text,
        }
        if args.results_dir:
            results_root = Path(args.results_dir)
        else:
            results_root = tmp / "results"
        exec_modes = ["native"]
        payload, gate_lines, parity_lines, out_path = run_benchmark(
            tmp, results_root / "positive", args.tag, exec_modes,
            max(1, min(64, args.bench_batches)), args.min_throughput_ratio,
            args.max_latency_ratio, probe_info
        )
        for line in gate_lines:
            print(line)
        for line in parity_lines:
            print(line)
        print(f"benchmark JSON: {out_path}")
        if payload["gate"]["status"] == "FAIL":
            fail("threshold gate FAILED (measured values above)",
                 "\n".join(gate_lines))
        # Strict negative gate: must report FAIL with measured values when
        # comparable rows exist; on hosts with no io_uring comparisons it is
        # truthfully SKIP.
        neg_payload, neg_lines, _, neg_path = run_benchmark(
            tmp, results_root / "negative", "gatefail", exec_modes,
            max(1, min(64, args.bench_batches)), 999999.0, 1000000.0,
            probe_info
        )
        for line in neg_lines:
            print(line)
        has_cmp = any(r["status"] in ("pass", "fail")
                      for r in neg_payload["gate"]["rows"])
        if has_cmp:
            if neg_payload["gate"]["status"] != "FAIL":
                fail("strict negative gate did not report FAIL",
                     "\n".join(neg_lines))
            if "GATE FAIL exec=" not in "\n".join(neg_lines):
                fail("negative gate missing measured GATE FAIL line",
                     "\n".join(neg_lines))
        else:
            if neg_payload["gate"]["status"] != "SKIP":
                fail("unavailable host negative gate should SKIP",
                     "\n".join(neg_lines))
        print(f"negative gate JSON: {neg_path}")
        # Explicit disabled/fallback run: io_uring/opt rows must be SKIP with
        # fallback marker, epoll rows still run, gate SKIP.
        dis_payload, dis_lines, _, dis_path = run_benchmark(
            tmp, results_root / "disabled", "disabled", exec_modes,
            max(1, min(64, args.bench_batches)), args.min_throughput_ratio,
            args.max_latency_ratio, probe_info,
            extra_env={"ANIO_IO_URING_DISABLE": "1"}
        )
        for line in dis_lines:
            print(line)
        if dis_payload["gate"]["status"] != "SKIP":
            fail("disabled gate status must be SKIP",
                 "\n".join(dis_lines))
        for row in dis_payload["results"]:
            if row["backend"] == "epoll":
                if row["status"] != "ok":
                    fail(f"disabled epoll row must still run: {row}")
            else:
                if row["status"] != "skip":
                    fail(f"disabled {row['backend']} row must be skip: {row}")
                if "SKIP" not in row.get("reason", "") or \
                   "fallback=epoll" not in row.get("reason", ""):
                    fail(f"disabled row missing SKIP/fallback reason: {row}")
                if "metrics" in row:
                    fail(f"disabled row must not fabricate metrics: {row}")
        print(f"disabled JSON: {dis_path}")
        if not args.skip_functional and "SKIP io_uring opt unavailable" in \
                functional_text:
            print("SKIP io_uring unavailable on this host (explicit epoll fallback verified)")
        print("anio uring opt smoke ok (interpreter + native functional parity, "
              "benchmark JSON + truthful gate)")


if __name__ == "__main__":
    main()
