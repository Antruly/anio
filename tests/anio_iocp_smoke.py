#!/usr/bin/env python3
"""Smoke-test the anio IOCP backend path and registration/op-model helpers.

Local mode (Linux default) runs the generated AnLang program through the
interpreter and native backend against the epoll backend, checking that the
shared API still behaves and that the IOCP-only submit helpers fail cleanly.
Windows VM mode (`--vm`) stages the sources plus a Windows anlangc.exe on the
win10 guest share, runs the program on the real IOCP backend, and prints the
raw guest output.

Run from the repository root:
    python3 tests/anio_iocp_smoke.py
    python3 tests/anio_iocp_smoke.py --vm --evidence docs/evidence/iocp_win10.txt

Environment:
    ANLANG_ROOT      AnLang tree with build/anlangc and anlang/lib
    ANLANG_WIN_EXE   Windows anlangc.exe used by --vm (default
                     $ANLANG_ROOT/build-win/anlangc.exe)
    VM_SHARE         guest share directory (default /home/zwy/vms/share)
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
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
ANIO_TCP = REPO / "src" / "anio_tcp.anl"
WIN_EXE = Path(os.environ.get("ANLANG_WIN_EXE",
                              str(ANLANG_ROOT / "build-win" / "anlangc.exe")))
VM_SHARE = Path(os.environ.get("VM_SHARE", "/home/zwy/vms/share"))


def fail(message, extra=b""):
    print(message, file=sys.stderr)
    if extra:
        sys.stderr.buffer.write(extra)
        if not extra.endswith(b"\n"):
            print(file=sys.stderr)
    sys.exit(1)


def make_source(anio_import):
    source = f'''(anl 1
  (module anio_iocp_smoke)
  (import "{anio_import}" (only loop_new loop_free loop_stop loop_stopped
                               loop_wake loop_backend timer_start timer_stop
                               timer_count poll ready_count ready_token
                               ready_events ready_result ready_error ready_op
                               ready_data add_fd remove_fd event_read
                               event_write event_error event_timer op_state
                               op_pending_count op_cancel completion_count
                               completion_op completion_token completion_kind
                               completion_result completion_error
                               clear_completions err_timeout submit_recv
                               submit_send submit_accept submit_connect))
  (import "std/os.anl" (only socket_stream set_reuseaddr bind_v4 listen
                             local_port af_inet fd_close errno))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32 assert_eq_string))
  (import "std/io.anl" (only println_i64 println_u64 println_bool println_u32))
  (import "std/string.anl" (only println_string))
  (import "std/time.anl" (only monotonic_ns))

  (fn case_wake_and_timers
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (call assert_true (gt loop (const i64 0)))
    (call assert_true (ne (call loop_backend loop) (const u32 0)))
    (call loop_wake loop)
    (let t0 (call monotonic_ns))
    (let p0 (call poll loop (const i64 1000)))
    (let t1 (call monotonic_ns))
    (call assert_eq_i64 p0 (const i64 0))
    (call assert_true (lt (sub t1 t0) (const u64 250000000)))
    (call assert_false (call loop_stopped loop))

    ; Windows interpreter clock_gettime granularity can be ~15 ms; retry poll
    ; iterations until the 80 ms timer is observed due (still bounded).
    (let tid (call timer_start loop (const u64 80) (const u64 0)))
    (call assert_true (gt tid (const i64 0)))
    (call assert_eq_i64 (call timer_count loop) (const i64 1))
    (let p1 (const i64 0))
    (let tatt (const u64 0))
    (while (and (eq p1 (const i64 0)) (lt tatt (const u64 50))) (do
      (set p1 (call poll loop (const i64 50)))
      (set tatt (add tatt (const u64 1)))))
    (call assert_eq_i64 p1 (const i64 1))
    (call assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 tid))
    (call assert_eq_u32 (call ready_events loop (const u64 0)) (call event_timer))
    (call assert_eq_i64 (call ready_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call ready_error loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call ready_op loop (const u64 0)) (const i64 0))
    (call assert_eq_string (call ready_data loop (const u64 0)) "")

    (let rid (call timer_start loop (const u64 10) (const u64 10)))
    (call assert_true (gt rid (const i64 0)))
    (let fired (const u64 0))
    (let att (const u64 0))
    (let n (const i64 0))
    (while (and (lt fired (const u64 3)) (lt att (const u64 50))) (do
      (set n (call poll loop (const i64 50)))
      (if (gt n (const i64 0)) (do (set fired (add fired (const u64 1)))) (do))
      (set att (add att (const u64 1)))))
    (call assert_eq_u64 fired (const u64 3))
    (call assert_true (call timer_stop loop rid))
    (call assert_eq_i64 (call poll loop (const i64 20)) (const i64 0))

    (let t2 (call monotonic_ns))
    (let p2 (call poll loop (const i64 40)))
    (let t3 (call monotonic_ns))
    (call assert_eq_i64 p2 (const i64 0))
    (call assert_true (ge (sub t3 t2) (const u64 20000000)))

    (let longid (call timer_start loop (const u64 5000) (const u64 0)))
    (call assert_true (gt longid (const i64 0)))
    (call loop_stop loop)
    (call assert_true (call loop_stopped loop))
    (let t4 (call monotonic_ns))
    (call assert_eq_i64 (call poll loop (const i64 100)) (const i64 0))
    (let t5 (call monotonic_ns))
    (call assert_true (lt (sub t5 t4) (const u64 100000000)))
    (call assert_true (call timer_stop loop longid))

    (call loop_free loop)
    (call assert_eq_u32 (call loop_backend loop) (const u32 0))
    (call assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (call assert_false (call add_fd loop (const i64 1) (const u32 1) (const u64 1)))
    (call assert_eq_i64 (call timer_start loop (const u64 1) (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call submit_recv loop (const i64 1) (const u64 4) (const u64 1) (const i64 0)) (const i64 -1))
    (call loop_wake loop)
    (call loop_free loop)
    (return (const unit)))

  (fn case_epoll_compat
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (call assert_eq_u32 (call loop_backend loop) (const u32 1))
    (call assert_eq_i64 (call submit_recv loop (const i64 0) (const u64 4) (const u64 1) (const i64 0)) (const i64 -1))
    (call assert_eq_i64 (call submit_send loop (const i64 0) "x" (const u64 1) (const i64 0)) (const i64 -1))
    (call assert_eq_i64 (call submit_accept loop (const i64 0) (const u64 1) (const i64 0)) (const i64 -1))
    (call assert_eq_i64 (call submit_connect loop (const i64 0) "127.0.0.1" (const u32 1) (const u64 1) (const i64 0)) (const i64 -1))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call loop_free loop)
    (return (const unit)))

  (fn case_iocp_sockets
    (params) (ret unit) (effects io alloc abort)
    (let l (call socket_stream (call af_inet)))
    (call assert_true (gt l (const i64 0)))
    (call assert_true (call set_reuseaddr l))
    (call assert_true (call bind_v4 l "127.0.0.1" (const u32 0)))
    (let port_i (call local_port l))
    (call assert_true (gt port_i (const i64 0)))
    (let port (cast wrap u32 port_i))
    (call assert_true (call listen l (const u32 8)))
    (let c (call socket_stream (call af_inet)))
    (call assert_true (gt c (const i64 0)))
    (call assert_true (call bind_v4 c "127.0.0.1" (const u32 0)))

    (let lp (call loop_new))
    (call assert_true (gt lp (const i64 0)))
    (call assert_eq_u32 (call loop_backend lp) (const u32 2))
    (call assert_true (call add_fd lp l (call event_read) (const u64 11)))
    (call assert_false (call add_fd lp l (call event_read) (const u64 11)))
    (call assert_true (call add_fd lp c (const u32 3) (const u64 12)))
    (call assert_false (call add_fd lp c (const u32 1) (const u64 0)))
    (call assert_false (call add_fd lp (const i64 -1) (const u32 1) (const u64 7)))
    (call assert_false (call add_fd lp c (const u32 0) (const u64 7)))
    (call assert_false (call remove_fd lp (const i64 123456)))

    (let bad1 (call submit_connect lp c "999.1.1.1" (const u32 80) (const u64 900) (const i64 0)))
    (call assert_eq_i64 bad1 (const i64 -1))
    (call assert_eq_i64 (call errno) (const i64 22))
    (call assert_eq_u64 (call op_pending_count lp) (const u64 0))
    (let bad2 (call submit_recv lp c (const u64 0) (const u64 901) (const i64 0)))
    (call assert_eq_i64 bad2 (const i64 -1))
    (call assert_eq_i64 (call errno) (const i64 22))
    (let bad3 (call submit_recv lp c (const u64 16777217) (const u64 902) (const i64 0)))
    (call assert_eq_i64 bad3 (const i64 -1))
    (call assert_eq_i64 (call errno) (const i64 22))
    (let bad4 (call submit_send lp c "" (const u64 903) (const i64 0)))
    (call assert_eq_i64 bad4 (const i64 -1))
    (call assert_eq_i64 (call errno) (const i64 22))
    (call assert_eq_u64 (call op_pending_count lp) (const u64 0))

    (let aop (call submit_accept lp l (const u64 101) (const i64 0)))
    (let cop (call submit_connect lp c "127.0.0.1" port (const u64 102) (const i64 0)))
    (call assert_true (gt aop (const i64 0)))
    (call assert_true (gt cop (const i64 0)))
    (call assert_eq_u64 (call op_pending_count lp) (const u64 2))

    (let accepted (const bool false))
    (let connected (const bool false))
    (let server (const i64 -1))
    (let attempts (const u64 0))
    (let saw_accept (const bool false))
    (let saw_connect (const bool false))
    (let n1 (const i64 0))
    (let i1 (const u64 0))
    (let tok1 (const u64 0))
    (let ev1 (const u32 0))
    (let res1 (const i64 0))
    (let err1 (const i64 0))
    (let rop1 (const i64 0))
    (while (and (lt attempts (const u64 100)) (not (and accepted connected))) (do
      (set n1 (call poll lp (const i64 50)))
      (set i1 (const u64 0))
      (while (lt i1 (cast wrap u64 (select (gt n1 (const i64 0)) n1 (const i64 0)))) (do
        (set tok1 (call ready_token lp i1))
        (set ev1 (call ready_events lp i1))
        (set res1 (call ready_result lp i1))
        (set err1 (call ready_error lp i1))
        (set rop1 (call ready_op lp i1))
        (if (eq tok1 (const u64 101))
          (do
            (call assert_eq_u32 ev1 (call event_read))
            (call assert_eq_i64 err1 (const i64 0))
            (call assert_eq_i64 rop1 aop)
            (call assert_true (gt res1 (const i64 0)))
            (set server res1)
            (set accepted (const bool true))
            (set saw_accept (const bool true)))
          (do))
        (if (eq tok1 (const u64 102))
          (do
            (call assert_eq_u32 ev1 (call event_write))
            (call assert_eq_i64 err1 (const i64 0))
            (call assert_eq_i64 rop1 cop)
            (call assert_eq_i64 res1 (const i64 0))
            (set connected (const bool true))
            (set saw_connect (const bool true)))
          (do))
        (set i1 (add i1 (const u64 1)))))
      (set attempts (add attempts (const u64 1)))))
    (call assert_true accepted)
    (call assert_true connected)
    (call assert_true saw_accept)
    (call assert_true saw_connect)
    (call assert_true (gt server (const i64 0)))
    (call assert_eq_u64 (call op_pending_count lp) (const u64 0))
    (call assert_eq_u64 (call completion_count lp) (const u64 2))
    (let ci (const u64 0))
    (let ctok (const u64 0))
    (let ckind (const u32 0))
    (let copid (const i64 0))
    (let cresult (const i64 0))
    (let cerr (const i64 0))
    (let ca (const bool false))
    (let cb (const bool false))
    (while (lt ci (const u64 2)) (do
      (set ctok (call completion_token lp ci))
      (set ckind (call completion_kind lp ci))
      (set copid (call completion_op lp ci))
      (set cresult (call completion_result lp ci))
      (set cerr (call completion_error lp ci))
      (if (eq ctok (const u64 101))
        (do
          (call assert_eq_i64 copid aop)
          (call assert_eq_u32 ckind (const u32 3))
          (call assert_eq_i64 cresult server)
          (call assert_eq_i64 cerr (const i64 0))
          (set ca (const bool true)))
        (do))
      (if (eq ctok (const u64 102))
        (do
          (call assert_eq_i64 copid cop)
          (call assert_eq_u32 ckind (const u32 4))
          (call assert_eq_i64 cresult (const i64 0))
          (call assert_eq_i64 cerr (const i64 0))
          (set cb (const bool true)))
        (do))
      (set ci (add ci (const u64 1)))))
    (call assert_true ca)
    (call assert_true cb)
    (call assert_eq_u64 (call clear_completions lp) (const u64 2))
    (call assert_eq_u64 (call completion_count lp) (const u64 0))

    (call assert_true (call add_fd lp server (const u32 3) (const u64 13)))
    (let sop (call submit_send lp c "ping" (const u64 103) (const i64 0)))
    (let rop2 (call submit_recv lp server (const u64 16) (const u64 104) (const i64 0)))
    (call assert_true (gt sop (const i64 0)))
    (call assert_true (gt rop2 (const i64 0)))

    (let got_ping (const bool false))
    (let sent (const bool false))
    (let attempts2 (const u64 0))
    (let n2 (const i64 0))
    (let i2 (const u64 0))
    (let tok2 (const u64 0))
    (let ev2 (const u32 0))
    (let res2 (const i64 0))
    (let err2 (const i64 0))
    (while (and (lt attempts2 (const u64 100)) (not (and got_ping sent))) (do
      (set n2 (call poll lp (const i64 50)))
      (set i2 (const u64 0))
      (while (lt i2 (cast wrap u64 (select (gt n2 (const i64 0)) n2 (const i64 0)))) (do
        (set tok2 (call ready_token lp i2))
        (set ev2 (call ready_events lp i2))
        (set res2 (call ready_result lp i2))
        (set err2 (call ready_error lp i2))
        (if (eq tok2 (const u64 103))
          (do
            (call assert_eq_u32 ev2 (call event_write))
            (call assert_eq_i64 res2 (const i64 4))
            (call assert_eq_i64 err2 (const i64 0))
            (set sent (const bool true)))
          (do))
        (if (eq tok2 (const u64 104))
          (do
            (call assert_eq_u32 ev2 (call event_read))
            (call assert_eq_i64 res2 (const i64 4))
            (call assert_eq_i64 err2 (const i64 0))
            (call assert_eq_string (call ready_data lp i2) "ping")
            (set got_ping (const bool true)))
          (do))
        (set i2 (add i2 (const u64 1)))))
      (set attempts2 (add attempts2 (const u64 1)))))
    (call assert_true sent)
    (call assert_true got_ping)
    (call assert_eq_u64 (call clear_completions lp) (const u64 2))

    (let sop2 (call submit_send lp server "pong" (const u64 105) (const i64 0)))
    (let rop3 (call submit_recv lp c (const u64 16) (const u64 106) (const i64 0)))
    (call assert_true (gt sop2 (const i64 0)))
    (call assert_true (gt rop3 (const i64 0)))
    (let got_pong (const bool false))
    (let sent2 (const bool false))
    (let attempts3 (const u64 0))
    (let n3 (const i64 0))
    (let i3 (const u64 0))
    (let tok3 (const u64 0))
    (let res3 (const i64 0))
    (let err3 (const i64 0))
    (while (and (lt attempts3 (const u64 100)) (not (and got_pong sent2))) (do
      (set n3 (call poll lp (const i64 50)))
      (set i3 (const u64 0))
      (while (lt i3 (cast wrap u64 (select (gt n3 (const i64 0)) n3 (const i64 0)))) (do
        (set tok3 (call ready_token lp i3))
        (set res3 (call ready_result lp i3))
        (set err3 (call ready_error lp i3))
        (if (eq tok3 (const u64 105))
          (do
            (call assert_eq_i64 res3 (const i64 4))
            (call assert_eq_i64 err3 (const i64 0))
            (set sent2 (const bool true)))
          (do))
        (if (eq tok3 (const u64 106))
          (do
            (call assert_eq_i64 res3 (const i64 4))
            (call assert_eq_i64 err3 (const i64 0))
            (call assert_eq_string (call ready_data lp i3) "pong")
            (set got_pong (const bool true)))
          (do))
        (set i3 (add i3 (const u64 1)))))
      (set attempts3 (add attempts3 (const u64 1)))))
    (call assert_true sent2)
    (call assert_true got_pong)
    (call assert_eq_u64 (call clear_completions lp) (const u64 2))

    (let dop (call submit_recv lp server (const u64 16) (const u64 107) (const i64 40)))
    (call assert_true (gt dop (const i64 0)))
    (let attempts4 (const u64 0))
    (let timed (const bool false))
    (let p4 (const i64 0))
    (while (and (lt attempts4 (const u64 20)) (not timed)) (do
      (set p4 (call poll lp (const i64 30)))
      (if (gt (call completion_count lp) (const u64 0))
        (do
          (call assert_eq_i64 (call completion_op lp (const u64 0)) dop)
          (call assert_eq_u64 (call completion_token lp (const u64 0)) (const u64 107))
          (call assert_eq_u32 (call completion_kind lp (const u64 0)) (const u32 1))
          (call assert_eq_i64 (call completion_result lp (const u64 0)) (const i64 0))
          (call assert_eq_i64 (call completion_error lp (const u64 0)) (call err_timeout))
          (call assert_eq_u32 (call op_state lp dop) (const u32 2))
          (set timed (const bool true)))
        (do))
      (set attempts4 (add attempts4 (const u64 1)))))
    (call assert_true timed)
    (call assert_eq_u64 (call clear_completions lp) (const u64 1))
    (call assert_eq_i64 (call poll lp (const i64 60)) (const i64 0))

    (let rop4 (call submit_recv lp server (const u64 16) (const u64 108) (const i64 0)))
    (call assert_true (gt rop4 (const i64 0)))
    (call assert_true (call op_cancel lp rop4))
    (call assert_eq_u32 (call op_state lp rop4) (const u32 3))
    (let attempts5 (const u64 0))
    (while (lt attempts5 (const u64 10)) (do
      (set p4 (call poll lp (const i64 20)))
      (set attempts5 (add attempts5 (const u64 1)))))
    (call assert_eq_u64 (call completion_count lp) (const u64 0))

    (let rop5 (call submit_recv lp server (const u64 16) (const u64 109) (const i64 0)))
    (call assert_true (gt rop5 (const i64 0)))
    (call assert_true (call remove_fd lp server))
    (call assert_eq_u32 (call op_state lp rop5) (const u32 3))
    (let attempts6 (const u64 0))
    (while (lt attempts6 (const u64 10)) (do
      (set p4 (call poll lp (const i64 20)))
      (set attempts6 (add attempts6 (const u64 1)))))
    (call assert_eq_u64 (call completion_count lp) (const u64 0))

    (call assert_true (call remove_fd lp l))
    (call assert_true (call remove_fd lp c))
    (call assert_false (call remove_fd lp server))
    (let close1 (call fd_close l))
    (let close2 (call fd_close c))
    (let close3 (call fd_close server))
    (call loop_free lp)
    (call assert_eq_u32 (call loop_backend lp) (const u32 0))
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let probe (call loop_new))
    (let backend (call loop_backend probe))
    (call println_string "backend")
    (call println_u32 backend)
    (call assert_true (or (eq backend (const u32 1)) (eq backend (const u32 2))))
    (call loop_free probe)
    (call case_wake_and_timers)
    (if (eq backend (const u32 2))
      (do (call case_iocp_sockets))
      (do (call case_epoll_compat)))
    (call println_string "anio iocp smoke ok")
    (return (const u32 0))))
'''
    return source


def check_clean(stage, proc):
    if proc.returncode != 0:
        fail(f"{stage} failed rc={proc.returncode}", proc.stdout + proc.stderr)
    combined = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    low = combined.lower()
    if "warning" in low or "error" in low:
        fail(f"{stage} emitted diagnostics:\n{combined}")


def run_local():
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
    with tempfile.TemporaryDirectory(prefix="anio-iocp-") as td:
        src = Path(td) / "anio_iocp_smoke.anl"
        src.write_text(make_source(str(ANIO)), encoding="utf-8")
        interp = subprocess.run([str(ANLANG), "run", str(src)], cwd=str(REPO),
                                env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        check_clean("interpreter", interp)
        if b"anio iocp smoke ok" not in interp.stdout:
            fail("interpreter output missing marker", interp.stdout + interp.stderr)
        if b"backend\n1\n" not in interp.stdout:
            fail("interpreter did not select epoll backend", interp.stdout)
        exe = Path(td) / "anio_iocp_smoke"
        build = subprocess.run([str(ANLANG), "build", str(src), "-o", str(exe)],
                               cwd=str(REPO), env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
        check_clean("native build", build)
        native = subprocess.run([str(exe)], cwd=str(REPO), env=env,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        check_clean("native run", native)
        if b"anio iocp smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)
    print("anio iocp smoke ok (epoll compat: interpreter + native)")


def stage_vm_dir(dest):
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "std").mkdir(parents=True)
    for f in sorted((STDLIB / "std").glob("*.anl")):
        shutil.copy2(f, dest / "std" / f.name)
    shutil.copy2(ANIO, dest / "anio.anl")
    shutil.copy2(ANIO_TCP, dest / "anio_tcp.anl")
    (dest / "anio_iocp_smoke.anl").write_text(make_source("anio.anl"),
                                               encoding="utf-8")
    if not WIN_EXE.is_file():
        fail(f"Windows anlangc.exe missing at {WIN_EXE}; set ANLANG_WIN_EXE")
    shutil.copy2(WIN_EXE, dest / "anlangc.exe")


def run_vm(evidence_path=None):
    if not VM_SHARE.is_dir():
        fail(f"VM share directory missing: {VM_SHARE}")
    stage = VM_SHARE / "iocp_win"
    stage_vm_dir(stage)
    out = VM_SHARE / "iocp_out.txt"
    try:
        out.unlink()
    except FileNotFoundError:
        pass
    run_cmd = VM_SHARE / "run.cmd"
    run_cmd.write_text(
        "@echo off\r\n"
        "mkdir C:\\anio-iocp 2>nul\r\n"
        "xcopy /E /I /Y /Q \\\\host.lan\\Data\\iocp_win C:\\anio-iocp >nul 2>&1\r\n"
        "echo == IOCP START == > \\\\host.lan\\Data\\iocp_out.txt\r\n"
        "cd /d C:\\anio-iocp\r\n"
        "C:\\anio-iocp\\anlangc.exe --version >> \\\\host.lan\\Data\\iocp_out.txt 2>&1\r\n"
        "C:\\anio-iocp\\anlangc.exe run C:/anio-iocp/anio_iocp_smoke.anl >> \\\\host.lan\\Data\\iocp_out.txt 2>&1\r\n"
        "echo IOCP_RC=%errorlevel% >> \\\\host.lan\\Data\\iocp_out.txt\r\n"
        "echo == IOCP END == >> \\\\host.lan\\Data\\iocp_out.txt\r\n",
        encoding="ascii",
    )
    trigger = VM_SHARE / "run.now"
    trigger.write_text("iocp\n", encoding="ascii")
    deadline = time.time() + 300
    data = b""
    while time.time() < deadline:
        if out.exists():
            data = out.read_bytes()
            if b"== IOCP END ==" in data:
                break
        time.sleep(0.5)
    if b"== IOCP END ==" not in data:
        fail("timed out waiting for Windows VM output", data)
    text = data.decode("utf-8", "replace")
    if "IOCP_RC=0" not in text or "anio iocp smoke ok" not in text:
        fail("Windows VM test failed:\n" + text)
    if "\nbackend\n2\n" not in text.replace("\r\n", "\n"):
        fail("Windows VM did not select IOCP backend:\n" + text)
    if evidence_path is not None:
        Path(evidence_path).parent.mkdir(parents=True, exist_ok=True)
        Path(evidence_path).write_text(text.replace("\r\n", "\n"),
                                       encoding="utf-8")
    print(text)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--emit", help="write the generated AnLang test source")
    parser.add_argument("--vm", action="store_true",
                        help="stage and run on the Windows VM share")
    parser.add_argument("--evidence",
                        help="path to save raw Windows VM output")
    args = parser.parse_args()
    if args.emit:
        Path(args.emit).write_text(make_source(str(ANIO)), encoding="utf-8")
        return
    if args.vm:
        run_vm(args.evidence)
        return
    run_local()


if __name__ == "__main__":
    main()
