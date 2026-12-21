#!/usr/bin/env python3
"""Smoke-test the pure-AnLang io_uring loop backend on Linux.

Runs a generated AnLang program through the interpreter (`anlangc run`) and
native (`anlangc build`) modes. On a real io_uring host it exercises both loop
backends (epoll and io_uring) with the shared timer/fd/op API, then covers the
io_uring-specific setup/enter/register probe and read/write/accept/connect/
poll/close/timeout operations, completion-queue mapping, cancellation and
dead-letter cleanup. The same program also checks explicit ENOSYS fallback with
ANIO_IO_URING_DISABLE=1 (and skips io_uring-specific work with a visible SKIP
marker when the host kernel/qemu rejects io_uring).

Run from the repository root:
    python3 tests/anio_uring_smoke.py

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
ANIO_URING = REPO / "src" / "anio_uring.anl"
ANIO_TCP = REPO / "src" / "anio_tcp.anl"
ANIO_PIPE = REPO / "src" / "anio_pipe.anl"


def fail(message, extra=b""):
    print(message, file=sys.stderr)
    if isinstance(extra, str):
        extra = extra.encode("utf-8")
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
    anio_uring = str(ANIO_URING)
    anio_tcp = str(ANIO_TCP)
    anio_pipe = str(ANIO_PIPE)
    source = f'''(anl 1
  (module anio_uring_smoke)
  (import "{anio}"
    (only loop_new loop_new_with_backend loop_free loop_backend
          loop_fallback_error loop_provider_requested
          timer_start timer_stop timer_count poll
          ready_count ready_token ready_events ready_result ready_error
          ready_op ready_data add_fd remove_fd
          event_read event_write event_error event_timer
          op_begin op_finish op_cancel op_state
          completion_count completion_op completion_token completion_kind
          completion_result completion_error clear_completions err_timeout
          submit_recv submit_send
          io_uring_probe io_uring_dead_letters))
  (import "{anio_uring}"
    (only (probe uring_probe) (probe_raw uring_probe_raw)
          (available uring_available)
          (submit_read uring_submit_read) (submit_write uring_submit_write)
          (submit_accept uring_submit_accept)
          (submit_connect uring_submit_connect)
          (submit_poll uring_submit_poll) (submit_close uring_submit_close)
          (submit_timeout uring_submit_timeout)
          (dead_letters uring_dead_letters)
          (cq_harvested uring_cq_harvested)
          (pending_requests uring_pending_requests)
          (cancels uring_cancels) (loop_timeouts uring_loop_timeouts)
          (loop_new_io_uring uring_loop_new)
          (loop_fallback_error uring_fallback_error)
          (loop_provider_requested uring_requested)))
  (import "{anio_tcp}" (only listen_v4 socket_v4 local_port close))
  (import "{anio_pipe}"
    (only (create pipe_create) (read_fd pipe_read_fd) (write_fd pipe_write_fd)
          (read pipe_read) (close_pair pipe_close_pair)))
  (import "std/os.anl" (only io_uring_setup io_uring_enter io_uring_register
                             pipe pipe_write write fd_close errno))
  (import "std/errno.anl" (only enosys einval))
  (import "std/env.anl" (only (set env_set)))
  (import "std/time.anl" (only monotonic_ns))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32 assert_eq_string))
  (import "std/io.anl" (only println_i64 println_u64 println_bool println_u32))
  (import "std/string.anl" (only println_string))

  (fn wait_op (params (loop i64) (op i64)) (ret unit) (effects io alloc abort)
    (let tries (const u64 0))
    (while (and (eq (call op_state loop op) (const u32 1))
                (lt tries (const u64 300))) (do
      (let p (call poll loop (const i64 50)))
      (set tries (add tries (const u64 1)))))
    (assert_true (ne (call op_state loop op) (const u32 1)))
    (return (const unit)))

  (fn run_loop_scenario
    (params (loop i64) (expected_backend u32)) (ret unit) (effects io alloc abort)
    (assert_eq_u32 (call loop_backend loop) expected_backend)
    ;; one-shot timer
    (let tid (call timer_start loop (const u64 25) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (let p1 (call poll loop (const i64 1000)))
    (assert_eq_i64 p1 (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 tid))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (call event_timer))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    ;; repeating timer then stop
    (let rid (call timer_start loop (const u64 10) (const u64 10)))
    (assert_true (gt rid (const i64 0)))
    (let fired (const u64 0))
    (let att (const u64 0))
    (while (and (lt fired (const u64 2)) (lt att (const u64 60))) (do
      (let pr (call poll loop (const i64 80)))
      (if (gt pr (const i64 0))
        (do (set fired (add fired (const u64 1))))
        (do (const unit)))
      (set att (add att (const u64 1)))))
    (assert_eq_u64 fired (const u64 2))
    (assert_true (call timer_stop loop rid))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_i64 (call poll loop (const i64 20)) (const i64 0))
    ;; op model basic + cancel + deadline expiry
    (let op1 (call op_begin loop (const u32 77) (const u64 123) (const i64 0)))
    (assert_true (gt op1 (const i64 0)))
    (assert_eq_u32 (call op_state loop op1) (const u32 1))
    (assert_true (call op_finish loop op1 (const i64 42) (const i64 3)))
    (assert_eq_u32 (call op_state loop op1) (const u32 2))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 42))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 3))
    (let c1 (call clear_completions loop))
    (assert_eq_u64 c1 (const u64 1))
    (let op2 (call op_begin loop (const u32 78) (const u64 124) (const i64 0)))
    (assert_true (gt op2 (const i64 0)))
    (assert_true (call op_cancel loop op2))
    (assert_eq_u32 (call op_state loop op2) (const u32 3))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (let op3 (call op_begin loop (const u32 79) (const u64 125) (const i64 20)))
    (assert_true (gt op3 (const i64 0)))
    (let pd (call poll loop (const i64 500)))
    (assert_eq_u32 (call op_state loop op3) (const u32 2))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (let c2 (call clear_completions loop))
    (assert_eq_u64 c2 (const u64 1))
    ;; fd registration / readiness via pipe
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (assert_true (call add_fd loop rfd (call event_read) (const u64 7)))
    (assert_false (call add_fd loop rfd (call event_read) (const u64 8)))
    (let n0 (call poll loop (const i64 0)))
    (assert_eq_i64 n0 (const i64 0))
    (assert_eq_i64 (call write wfd "pipe-data") (const i64 9))
    (let got (const bool false))
    (let tries2 (const u64 0))
    (while (and (not got) (lt tries2 (const u64 30))) (do
      (let pr2 (call poll loop (const i64 50)))
      (let ri (const u64 0))
      (while (lt ri (cast wrap u64 (call ready_count loop))) (do
        (if (eq (call ready_token loop ri) (const u64 7))
          (do
            (assert_true (ne (band (call ready_events loop ri) (call event_read))
                             (const u32 0)))
            (set got (const bool true)))
          (do (const unit)))
        (set ri (add ri (const u64 1)))))
      (set tries2 (add tries2 (const u64 1)))))
    (assert_true got)
    (assert_eq_string (call pipe_read rfd (const u64 64)) "pipe-data")
    (assert_true (call remove_fd loop rfd))
    (call pipe_close_pair pair)
    (return (const unit)))

  (fn run_uring_ops (params (loop i64)) (ret unit) (effects io alloc abort)
    (let lfd (call listen_v4 "127.0.0.1" (const u32 0) (const u32 8)))
    (assert_true (gt lfd (const i64 0)))
    (let port (call local_port lfd))
    (assert_true (gt port (const i64 0)))
    (let cfd (call socket_v4))
    (assert_true (gt cfd (const i64 0)))
    ;; connect / accept through io_uring SQEs
    (let opc (call uring_submit_connect loop cfd "127.0.0.1"
                (cast wrap u32 port) (const u64 11) (const i64 5000)))
    (assert_true (gt opc (const i64 0)))
    (call wait_op loop opc)
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (let cc0 (call clear_completions loop))
    (let opa (call uring_submit_accept loop lfd (const u64 12) (const i64 5000)))
    (assert_true (gt opa (const i64 0)))
    (call wait_op loop opa)
    (let afd (call completion_result loop (const u64 0)))
    (assert_true (gt afd (const i64 0)))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (let cc1 (call clear_completions loop))
    (println_string "io_uring connect/accept ok")
    ;; zero-copy write/read into caller bytes buffers
    (let wb (bytes.new (const u64 32)))
    (let ws (bytes.set_len wb (const u64 32)))
    (let wc (bytes.copy_from_str wb (const u64 0) "hello-uring"
                                 (const u64 0) (const u64 11)))
    (let opw (call uring_submit_write loop cfd wb (const u64 11)
                (const u64 18446744073709551615) (const u64 13) (const i64 5000)))
    (assert_true (gt opw (const i64 0)))
    (call wait_op loop opw)
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 11))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (let cc2 (call clear_completions loop))
    (let rb (bytes.new (const u64 64)))
    (let rs (bytes.set_len rb (const u64 64)))
    (let opr (call uring_submit_read loop afd rb (const u64 64)
                (const u64 18446744073709551615) (const u64 14) (const i64 5000)))
    (assert_true (gt opr (const i64 0)))
    (call wait_op loop opr)
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 11))
    (assert_eq_string (bytes.slice_to_string rb (const u64 0) (const u64 11))
                      "hello-uring")
    (let cc3 (call clear_completions loop))
    (println_string "io_uring read/write ok")
    ;; poll and close SQEs
    (let opp (call uring_submit_poll loop cfd (const u32 2)
                (const u64 15) (const i64 5000)))
    (assert_true (gt opp (const i64 0)))
    (call wait_op loop opp)
    (let pres (call completion_result loop (const u64 0)))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (assert_true (gt (band (cast wrap u64 pres) (const u64 4)) (const u64 0)))
    (let cc4 (call clear_completions loop))
    (let xfd (call socket_v4))
    (assert_true (gt xfd (const i64 0)))
    (let opx (call uring_submit_close loop xfd (const u64 16) (const i64 5000)))
    (assert_true (gt opx (const i64 0)))
    (call wait_op loop opx)
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (let cc5 (call clear_completions loop))
    (println_string "io_uring poll/close ok")
    ;; legacy ring-owned recv/send + ready_data completion mapping
    (let ops (call submit_send loop cfd "legacy" (const u64 17) (const i64 5000)))
    (assert_true (gt ops (const i64 0)))
    (call wait_op loop ops)
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 6))
    (let cc6 (call clear_completions loop))
    (let opq (call submit_recv loop afd (const u64 64) (const u64 18) (const i64 5000)))
    (assert_true (gt opq (const i64 0)))
    (call wait_op loop opq)
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 6))
    (let rc (call ready_count loop))
    (let idx (const u64 0))
    (let found (const bool false))
    (while (lt idx (cast wrap u64 rc)) (do
      (if (eq (call ready_op loop idx) opq)
        (do
          (set found (const bool true))
          (assert_eq_u64 (call ready_token loop idx) (const u64 18))
          (assert_eq_i64 (call ready_result loop idx) (const i64 6))
          (assert_eq_i64 (call ready_error loop idx) (const i64 0))
          (assert_eq_string (call ready_data loop idx) "legacy"))
        (do (const unit)))
      (set idx (add idx (const u64 1)))))
    (assert_true found)
    (let cc7 (call clear_completions loop))
    (println_string "io_uring completion mapping ok")
    ;; kernel timeout op
    (let opto (call uring_submit_timeout loop (const u64 15) (const u64 19)))
    (assert_true (gt opto (const i64 0)))
    (call wait_op loop opto)
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (let cc8 (call clear_completions loop))
    ;; cancel pending timeout -> late completion dead-lettered
    (let opcan (call uring_submit_timeout loop (const u64 10) (const u64 20)))
    (assert_true (gt opcan (const i64 0)))
    (assert_true (call op_cancel loop opcan))
    (assert_eq_u32 (call op_state loop opcan) (const u32 3))
    (let dl0 (call uring_dead_letters loop))
    (let tries3 (const u64 0))
    (while (and (lt (call uring_dead_letters loop) (add dl0 (const u64 1)))
                (lt tries3 (const u64 40))) (do
      (let pcan (call poll loop (const i64 50)))
      (set tries3 (add tries3 (const u64 1)))))
    (assert_true (ge (call uring_dead_letters loop) (add dl0 (const u64 1))))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u32 (call op_state loop opcan) (const u32 3))
    ;; deadline expiry of a pending read -> late data completion dead-lettered
    (let prfd (call pipe))
    (let pwfd (call pipe_write))
    (assert_true (gt prfd (const i64 0)))
    (let db (bytes.new (const u64 16)))
    (let ds (bytes.set_len db (const u64 16)))
    (let dl1 (call uring_dead_letters loop))
    (let opd (call uring_submit_read loop prfd db (const u64 8)
                (const u64 18446744073709551615) (const u64 21) (const i64 25)))
    (assert_true (gt opd (const i64 0)))
    (let pdl (call poll loop (const i64 1000)))
    (assert_eq_u32 (call op_state loop opd) (const u32 2))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (assert_eq_i64 (call write pwfd "late") (const i64 4))
    (let tries4 (const u64 0))
    (while (and (lt (call uring_dead_letters loop) (add dl1 (const u64 1)))
                (lt tries4 (const u64 50))) (do
      (let pdl2 (call poll loop (const i64 50)))
      (set tries4 (add tries4 (const u64 1)))))
    (assert_true (ge (call uring_dead_letters loop) (add dl1 (const u64 1))))
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_u32 (call op_state loop opd) (const u32 2))
    (assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (let cc9 (call clear_completions loop))
    (let cpr (call fd_close prfd))
    (let cpw (call fd_close pwfd))
    (println_string "io_uring cancel/dead-letter ok")
    (let pb (bytes.slice_to_string rb (const u64 0) (const u64 0)))
    (call close afd)
    (call close cfd)
    (call close lfd)
    (bytes.free wb)
    (bytes.free rb)
    (bytes.free db)
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let probe (call io_uring_probe))
    (let probe2 (call uring_probe))
    (assert_eq_i64 probe probe2)
    (let rawprobe (call uring_probe_raw))
    (let avail (call uring_available))
    (if (eq probe (const i64 0))
      (do
        (println_string "io_uring probe=0 available")
        (assert_true avail)
        (assert_eq_i64 rawprobe (const i64 0))
        ;; Direct raw syscall coverage: setup / enter / register.
        (let params (bytes.new (const u64 256)))
        (let ps (bytes.set_len params (const u64 256)))
        (let paddr (bytes.data_addr params))
        (let rfd (call io_uring_setup (const u32 8) paddr))
        (assert_true (gt rfd (const i64 0)))
        (let ent (call io_uring_enter rfd (const u32 0) (const u32 0) (const u32 0)))
        (assert_true (ge ent (const i64 0)))
        (let reg (call io_uring_register rfd (const u32 9) (const u64 0) (const u32 0)))
        (assert_true (ge reg (const i64 0)))
        (let cl (call fd_close rfd))
        (assert_true cl)
        (bytes.free params)
        (println_string "raw setup/enter/register ok"))
      (do
        (println_string "SKIP io_uring unavailable errno")
        (println_i64 probe)
        (assert_false avail)
        (assert_true (gt rawprobe (const i64 0)))))
    ;; Dual backend shared loop/timer/fd/op scenario.
    (let le (call loop_new_with_backend (const u32 1)))
    (assert_true (gt le (const i64 0)))
    (assert_eq_i64 (call loop_fallback_error le) (const i64 0))
    (call run_loop_scenario le (const u32 1))
    (call loop_free le)
    (println_string "epoll loop scenario ok")
    (if (eq probe (const i64 0))
      (do
        (let lu (call loop_new_with_backend (const u32 3)))
        (assert_true (gt lu (const i64 0)))
        (assert_eq_u32 (call loop_backend lu) (const u32 3))
        (assert_eq_u32 (call loop_provider_requested lu) (const u32 3))
        (assert_eq_i64 (call loop_fallback_error lu) (const i64 0))
        (call run_loop_scenario lu (const u32 3))
        (call loop_free lu)
        (println_string "io_uring loop scenario ok")
        (let la (call loop_new_with_backend (const u32 0)))
        (assert_true (gt la (const i64 0)))
        (assert_eq_u32 (call loop_backend la) (const u32 3))
        (call loop_free la)
        (let luo (call uring_loop_new))
        (assert_true (gt luo (const i64 0)))
        (assert_eq_u32 (call loop_backend luo) (const u32 3))
        (call run_uring_ops luo)
        (let pcount (call uring_pending_requests luo))
        (assert_true (ge (call uring_cq_harvested luo) (const u64 1)))
        (call loop_free luo)
        (println_string "io_uring ops suite ok"))
      (do (const unit)))
    ;; Provider selection via environment.
    (let s0 (call env_set "ANIO_BACKEND" "epoll"))
    (let lp0 (call loop_new))
    (assert_true (gt lp0 (const i64 0)))
    (assert_eq_u32 (call loop_backend lp0) (const u32 1))
    (assert_eq_u32 (call loop_provider_requested lp0) (const u32 1))
    (call loop_free lp0)
    (let s1 (call env_set "ANIO_BACKEND" "io_uring"))
    (let lp1 (call loop_new))
    (assert_true (gt lp1 (const i64 0)))
    (if (eq probe (const i64 0))
      (do
        (assert_eq_u32 (call loop_backend lp1) (const u32 3))
        (assert_eq_u32 (call loop_provider_requested lp1) (const u32 3))
        (assert_eq_i64 (call loop_fallback_error lp1) (const i64 0)))
      (do
        (assert_eq_u32 (call loop_backend lp1) (const u32 1))
        (assert_eq_u32 (call loop_provider_requested lp1) (const u32 3))
        (assert_true (gt (call loop_fallback_error lp1) (const i64 0)))))
    (call loop_free lp1)
    (let s2 (call env_set "ANIO_BACKEND" "bogus"))
    (let lp2 (call loop_new))
    (assert_eq_i64 lp2 (const i64 0))
    ;; Explicit unavailable fallback: disable io_uring -> ENOSYS recorded.
    (let s3 (call env_set "ANIO_IO_URING_DISABLE" "1"))
    (let s4 (call env_set "ANIO_BACKEND" "io_uring"))
    (let pd (call io_uring_probe))
    (assert_eq_i64 pd (call enosys))
    (let lf (call loop_new))
    (assert_true (gt lf (const i64 0)))
    (assert_eq_u32 (call loop_backend lf) (const u32 1))
    (assert_eq_u32 (call loop_provider_requested lf) (const u32 3))
    (assert_eq_i64 (call loop_fallback_error lf) (call enosys))
    (let ftid (call timer_start lf (const u64 10) (const u64 0)))
    (assert_true (gt ftid (const i64 0)))
    (assert_eq_i64 (call poll lf (const i64 1000)) (const i64 1))
    (call loop_free lf)
    (println_string "unavailable fallback ok")
    (let s5 (call env_set "ANIO_IO_URING_DISABLE" "0"))
    (println_string "anio uring smoke ok")
    (return (const u32 0))))
'''
    source = source.replace('(println_string', '(call println_string')
    source = source.replace('(println_i64', '(call println_i64')
    return source.replace('(assert_', '(call assert_')


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path in (ANIO, ANIO_URING, ANIO_TCP, ANIO_PIPE):
        if not path.exists():
            fail(f"anio module missing at {path}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )
    env.pop("ANIO_BACKEND", None)
    env.pop("ANIO_IO_URING_DISABLE", None)

    with tempfile.TemporaryDirectory(prefix="anio-uring-") as td:
        src = Path(td) / "anio_uring_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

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
        if b"anio uring smoke ok" not in iout:
            fail("interpreter output missing marker", iout + interp.stderr)
        for marker in (b"epoll loop scenario ok", b"unavailable fallback ok"):
            if marker not in iout:
                fail(f"interpreter output missing {marker.decode()}",
                     iout + interp.stderr)
        if b"io_uring probe=0 available" in iout:
            for marker in (b"raw setup/enter/register ok",
                           b"io_uring loop scenario ok",
                           b"io_uring ops suite ok",
                           b"io_uring connect/accept ok",
                           b"io_uring read/write ok",
                           b"io_uring poll/close ok",
                           b"io_uring completion mapping ok",
                           b"io_uring cancel/dead-letter ok"):
                if marker not in iout:
                    fail(f"interpreter output missing {marker.decode()}",
                         iout + interp.stderr)
            mode = "available"
        elif b"SKIP io_uring unavailable errno" in iout:
            mode = "unavailable"
        else:
            fail("interpreter output has neither io_uring probe nor SKIP",
                 iout + interp.stderr)

        exe = Path(td) / "anio_uring_smoke"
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
        print("interpreter output:")
        sys.stdout.write(iout.decode("utf-8", "replace"))
        print("native output:")
        sys.stdout.write(nout.decode("utf-8", "replace"))
        if mode == "available":
            print("anio uring smoke ok (interpreter + native, real io_uring + epoll dual backend)")
        else:
            print("anio uring smoke ok (interpreter + native, io_uring unavailable explicit fallback)")


if __name__ == "__main__":
    main()
