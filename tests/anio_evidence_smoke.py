#!/usr/bin/env python3
"""Cross-platform consistency probe and evidence validator for anio.

Modes:
  (default)         validate committed evidence artifacts under docs/evidence/
                    and bench/results/, and run the pure-AnLang probe locally
                    through both the interpreter and native backends.
  --collect-linux   run the probe locally (interpreter + native), run the
                    existing smoke tests, and write docs/evidence/linux-epoll.log
                    with commands, environment, commit/binary hashes and raw
                    outputs.
  --vm              stage the sources and a Windows anlangc.exe on the Windows
                    10 VM share, run the probe + IOCP smoke on the guest,
                    write docs/evidence/win10-iocp.log and capture a VNC
                    screenshot to docs/evidence/win10-iocp-desktop.png.
  --emit PATH       write the generated AnLang probe source.

Environment:
  ANLANG_ROOT     AnLang tree with build/anlangc and anlang/lib
  ANLANG_WIN_EXE  Windows anlangc.exe for --vm (default
                  $ANLANG_ROOT/build-win/anlangc.exe)
  VM_SHARE        Windows guest share (default /home/zwy/vms/share)
  ANLANG_WIN_STDLIB  stdlib snapshot staged for the Windows interpreter
                  (default $ANLANG_ROOT/anlang/lib; the Windows anlangc.exe
                  must support its syntax, so point this at the matching
                  AnLangCode worktree for that binary)
  VNC_SERVER      VNC endpoint for screenshot capture (default 127.0.0.1::5900)
  VM_CONTAINER    Docker container name for HMP triggering fallback (win10)

The committed evidence files are checked for existence, key markers, JSON
schema/results/gate blocks and PNG structure. Nothing is fabricated: missing or
failed artifacts make the command fail.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import platform
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EVIDENCE = REPO / "docs" / "evidence"
RESULTS = REPO / "bench" / "results"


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
VNC_SERVER = os.environ.get("VNC_SERVER", "127.0.0.1::5900")
WIN_STDLIB = Path(os.environ.get("ANLANG_WIN_STDLIB", str(STDLIB)))
VM_CONTAINER = os.environ.get("VM_CONTAINER", "win10")

COMMON_CHECKS = [
    "backend_selected",
    "wake",
    "timer_one_shot",
    "timer_repeat",
    "timer_cancel",
    "poll_timeout",
    "loop_stop",
    "op_model",
    "op_cancel",
    "op_deadline",
    "tcp_echo",
]


def fail(message, extra=b""):
    print(message, file=sys.stderr)
    if extra:
        if isinstance(extra, str):
            extra = extra.encode()
        sys.stderr.buffer.write(extra)
        if not extra.endswith(b"\n"):
            print(file=sys.stderr)
    sys.exit(1)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_rev(repo=REPO, args=("rev-parse", "HEAD")):
    try:
        out = subprocess.run(["git", "-C", str(repo)] + list(args),
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             check=False)
        if out.returncode == 0:
            return out.stdout.decode("utf-8", "replace").strip()
    except OSError:
        pass
    return "unknown"


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def probe_source(anio_import="__ANIO__"):
    return r'''(anl 1
  (module anio_evidence_probe)
  (import "__ANIO__" (only loop_new loop_free loop_stop loop_stopped
                           loop_wake loop_backend timer_start timer_stop
                           timer_count poll ready_count ready_token ready_events
                           ready_result ready_error ready_op ready_data
                           add_fd remove_fd event_read event_write event_error
                           event_timer op_begin op_finish op_cancel op_state
                           op_token op_kind op_result op_error op_pending_count
                           completion_count completion_op completion_token
                           completion_kind completion_result completion_error
                           clear_completions err_timeout submit_recv
                           submit_send submit_accept submit_connect))
  (import "std/os.anl" (only socket_stream set_reuseaddr bind_v4 listen
                             connect_v4 accept send recv local_port af_inet
                             fd_close errno shutdown shut_write socket_error))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32 assert_eq_string))
  (import "std/io.anl" (only println_i64 println_u64 println_bool println_u32))
  (import "std/string.anl" (only println_string))
  (import "std/time.anl" (only monotonic_ns))

  (fn case_wake_and_timers
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (call assert_true (gt loop (const i64 0)))
    (call loop_wake loop)
    (let t0 (call monotonic_ns))
    (let p0 (call poll loop (const i64 1000)))
    (let t1 (call monotonic_ns))
    (call assert_eq_i64 p0 (const i64 0))
    (call assert_true (lt (sub t1 t0) (const u64 250000000)))
    (call assert_false (call loop_stopped loop))
    (call println_string "CHECK wake=pass")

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
    (call assert_eq_i64 (call timer_count loop) (const i64 0))
    (call println_string "CHECK timer_one_shot=pass")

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
    (call println_string "CHECK timer_repeat=pass")

    (let longid (call timer_start loop (const u64 5000) (const u64 0)))
    (call assert_true (gt longid (const i64 0)))
    (call assert_true (call timer_stop loop longid))
    (call assert_eq_i64 (call timer_count loop) (const i64 0))
    (call assert_eq_i64 (call poll loop (const i64 20)) (const i64 0))
    (call println_string "CHECK timer_cancel=pass")

    (let t2 (call monotonic_ns))
    (let p2 (call poll loop (const i64 40)))
    (let t3 (call monotonic_ns))
    (call assert_eq_i64 p2 (const i64 0))
    (call assert_true (ge (sub t3 t2) (const u64 20000000)))
    (call println_string "CHECK poll_timeout=pass")

    (let longid2 (call timer_start loop (const u64 5000) (const u64 0)))
    (call assert_true (gt longid2 (const i64 0)))
    (call loop_stop loop)
    (call assert_true (call loop_stopped loop))
    (let t4 (call monotonic_ns))
    (call assert_eq_i64 (call poll loop (const i64 100)) (const i64 0))
    (let t5 (call monotonic_ns))
    (call assert_true (lt (sub t5 t4) (const u64 200000000)))
    (call assert_true (call timer_stop loop longid2))
    (call loop_free loop)
    (call assert_eq_u32 (call loop_backend loop) (const u32 0))
    (call assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (call assert_false (call add_fd loop (const i64 1) (const u32 1) (const u64 1)))
    (call assert_eq_i64 (call timer_start loop (const u64 1) (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call submit_recv loop (const i64 1) (const u64 4) (const u64 1) (const i64 0)) (const i64 -1))
    (call loop_wake loop)
    (call loop_free loop)
    (call println_string "CHECK loop_stop=pass")
    (return (const unit)))

  (fn case_op_model
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (call assert_true (gt loop (const i64 0)))
    (call assert_eq_i64 (call err_timeout) (const i64 110))
    (let tok (const u64 12345678901234567890))
    (let id (call op_begin loop (const u32 7) tok (const i64 0)))
    (call assert_true (gt id (const i64 0)))
    (call assert_eq_u32 (call op_state loop id) (const u32 1))
    (call assert_eq_u64 (call op_token loop id) tok)
    (call assert_eq_u32 (call op_kind loop id) (const u32 7))
    (call assert_eq_i64 (call op_result loop id) (const i64 0))
    (call assert_eq_i64 (call op_error loop id) (const i64 0))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_true (call op_finish loop id (const i64 42) (const i64 3)))
    (call assert_eq_u32 (call op_state loop id) (const u32 2))
    (call assert_eq_i64 (call op_result loop id) (const i64 42))
    (call assert_eq_i64 (call op_error loop id) (const i64 3))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call assert_eq_u64 (call completion_count loop) (const u64 1))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) id)
    (call assert_eq_u64 (call completion_token loop (const u64 0)) tok)
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (const u32 7))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 42))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 3))
    (call assert_false (call op_finish loop id (const i64 1) (const i64 0)))
    (call assert_false (call op_cancel loop id))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 0))
    (call assert_eq_u32 (call op_state loop (const i64 999999)) (const u32 0))
    (call assert_false (call op_finish loop (const i64 999999) (const i64 0) (const i64 0)))
    (call assert_false (call op_cancel loop (const i64 999999)))
    (call loop_free loop)
    (call println_string "CHECK op_model=pass")
    (return (const unit)))

  (fn case_op_cancel
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (call assert_true (gt loop (const i64 0)))
    (let id (call op_begin loop (const u32 3) (const u64 55) (const i64 0)))
    (call assert_true (gt id (const i64 0)))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (call assert_true (call op_cancel loop id))
    (call assert_eq_u32 (call op_state loop id) (const u32 3))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_false (call op_cancel loop id))
    (call assert_false (call op_finish loop id (const i64 1) (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 0))
    (call loop_free loop)
    (call println_string "CHECK op_cancel=pass")
    (return (const unit)))

  (fn case_op_deadline
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (call assert_true (gt loop (const i64 0)))
    (let id (call op_begin loop (const u32 9) (const u64 888) (const i64 30)))
    (call assert_true (gt id (const i64 0)))
    (call assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_eq_u32 (call op_state loop id) (const u32 1))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (let t0 (call monotonic_ns))
    (let tries (const u64 0))
    (let seen (const u64 0))
    (while (and (eq seen (const u64 0)) (lt tries (const u64 200))) (do
      (let p (call poll loop (const i64 10)))
      (set seen (call completion_count loop))
      (set tries (add tries (const u64 1)))))
    (let t1 (call monotonic_ns))
    (call assert_eq_u64 seen (const u64 1))
    (call assert_true (lt (sub t1 t0) (const u64 2000000000)))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) id)
    (call assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 888))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (const u32 9))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (call assert_eq_u32 (call op_state loop id) (const u32 2))
    (call assert_eq_i64 (call op_error loop id) (call err_timeout))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (call loop_free loop)
    (call println_string "CHECK op_deadline=pass")
    (return (const unit)))

  (fn case_epoll_tcp
    (params) (ret unit) (effects io alloc abort)
    (let listener (call socket_stream (call af_inet)))
    (call assert_true (gt listener (const i64 0)))
    (call assert_true (call set_reuseaddr listener))
    (call assert_true (call bind_v4 listener "127.0.0.1" (const u32 0)))
    (let port_i (call local_port listener))
    (call assert_true (gt port_i (const i64 0)))
    (let port (cast wrap u32 port_i))
    (call assert_true (call listen listener (const u32 8)))
    (let client (call socket_stream (call af_inet)))
    (call assert_true (gt client (const i64 0)))
    (let cr (call connect_v4 client "127.0.0.1" port))
    (let loop (call loop_new))
    (call assert_true (gt loop (const i64 0)))
    (call assert_true (call add_fd loop listener (call event_read) (const u64 1)))
    (call assert_true (call add_fd loop client (call event_write) (const u64 2)))
    (call assert_eq_i64 (call submit_recv loop (const i64 0) (const u64 4) (const u64 1) (const i64 0)) (const i64 -1))
    (call assert_eq_i64 (call submit_send loop (const i64 0) "x" (const u64 1) (const i64 0)) (const i64 -1))
    (call assert_eq_i64 (call submit_accept loop (const i64 0) (const u64 1) (const i64 0)) (const i64 -1))
    (call assert_eq_i64 (call submit_connect loop (const i64 0) "127.0.0.1" (const u32 1) (const u64 1) (const i64 0)) (const i64 -1))
    (call println_string "CHECK epoll_iocp_helpers_reject=pass")

    (let writable (const bool false))
    (let accepted (const bool false))
    (let server (const i64 -1))
    (let attempts (const u64 0))
    (let n (const i64 0))
    (let rc (const i64 0))
    (let idx (const u64 0))
    (let tok (const u64 0))
    (let s (const i64 -1))
    (let am (const bool false))
    (let tries (const u64 0))
    (while (and (lt attempts (const u64 200)) (not (and writable accepted))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (call assert_eq_i64 rc n)
      (if (gt n (const i64 0))
        (do
          (set idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (set tok (call ready_token loop idx))
            (if (eq tok (const u64 2))
              (do
                (call assert_eq_i64 (call socket_error client) (const i64 0))
                (call assert_true (call remove_fd loop client))
                (set writable (const bool true)))
              (do))
            (if (eq tok (const u64 1))
              (do
                (set am (const bool true))
                (set tries (const u64 0))
                (while (and am (lt tries (const u64 64))) (do
                  (set s (call accept listener))
                  (if (gt s (const i64 0))
                    (do
                      (if (not accepted)
                        (do
                          (call assert_true (call add_fd loop s (call event_read) (const u64 3)))
                          (set server s)
                          (set accepted (const bool true)))
                        (do (let closed_s (call fd_close s)))))
                    (do (set am (const bool false))))
                  (set tries (add tries (const u64 1))))))
              (do))
            (set idx (add idx (const u64 1))))))
        (do))
      (set attempts (add attempts (const u64 1)))))
    (call assert_true writable)
    (call assert_true accepted)
    (call assert_true (gt server (const i64 0)))

    (call assert_eq_i64 (call send client "ping") (const i64 4))
    (let got_ping (const bool false))
    (let attempts2 (const u64 0))
    (while (and (not got_ping) (lt attempts2 (const u64 200))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (if (gt n (const i64 0))
        (do
          (set idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (set tok (call ready_token loop idx))
            (if (and (eq tok (const u64 3)) (not got_ping))
              (do
                (let data (call recv server (const u64 64)))
                (call assert_eq_string data "ping")
                (set got_ping (const bool true)))
              (do))
            (set idx (add idx (const u64 1))))))
        (do))
      (set attempts2 (add attempts2 (const u64 1)))))
    (call assert_true got_ping)

    (call assert_eq_i64 (call send server "pong") (const i64 4))
    (call assert_true (call add_fd loop client (call event_read) (const u64 4)))
    (let got_pong (const bool false))
    (let attempts3 (const u64 0))
    (while (and (not got_pong) (lt attempts3 (const u64 200))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (if (gt n (const i64 0))
        (do
          (set idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (set tok (call ready_token loop idx))
            (if (and (eq tok (const u64 4)) (not got_pong))
              (do
                (let data2 (call recv client (const u64 64)))
                (call assert_eq_string data2 "pong")
                (set got_pong (const bool true)))
              (do))
            (set idx (add idx (const u64 1))))))
        (do))
      (set attempts3 (add attempts3 (const u64 1)))))
    (call assert_true got_pong)

    (call assert_true (call shutdown client (call shut_write)))
    (call assert_true (call remove_fd loop listener))
    (call assert_true (call remove_fd loop server))
    (let closed1 (call fd_close server))
    (let closed2 (call fd_close client))
    (let closed3 (call fd_close listener))
    (call loop_free loop)
    (call println_string "CHECK tcp_echo=pass")
    (call println_string "CHECK epoll_readiness=pass")
    (return (const unit)))

  (fn case_iocp_tcp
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
    (call assert_false (call remove_fd lp (const i64 123456)))

    (let bad1 (call submit_connect lp c "999.1.1.1" (const u32 80) (const u64 900) (const i64 0)))
    (call assert_eq_i64 bad1 (const i64 -1))
    (call assert_eq_i64 (call errno) (const i64 22))
    (call assert_eq_u64 (call op_pending_count lp) (const u64 0))
    (let bad2 (call submit_recv lp c (const u64 0) (const u64 901) (const i64 0)))
    (call assert_eq_i64 bad2 (const i64 -1))
    (let bad4 (call submit_send lp c "" (const u64 903) (const i64 0)))
    (call assert_eq_i64 bad4 (const i64 -1))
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
            (set accepted (const bool true)))
          (do))
        (if (eq tok1 (const u64 102))
          (do
            (call assert_eq_u32 ev1 (call event_write))
            (call assert_eq_i64 err1 (const i64 0))
            (call assert_eq_i64 rop1 cop)
            (call assert_eq_i64 res1 (const i64 0))
            (set connected (const bool true)))
          (do))
        (set i1 (add i1 (const u64 1)))))
      (set attempts (add attempts (const u64 1)))))
    (call assert_true accepted)
    (call assert_true connected)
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
    (call println_string "CHECK tcp_echo=pass")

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
    (call println_string "CHECK iocp_overlapped_timeout=pass")

    (let rop4 (call submit_recv lp server (const u64 16) (const u64 108) (const i64 0)))
    (call assert_true (gt rop4 (const i64 0)))
    (call assert_true (call op_cancel lp rop4))
    (call assert_eq_u32 (call op_state lp rop4) (const u32 3))
    (let attempts5 (const u64 0))
    (while (lt attempts5 (const u64 10)) (do
      (set p4 (call poll lp (const i64 20)))
      (set attempts5 (add attempts5 (const u64 1)))))
    (call assert_eq_u64 (call completion_count lp) (const u64 0))
    (call println_string "CHECK iocp_overlapped_cancel=pass")

    (call assert_true (call remove_fd lp l))
    (call assert_true (call remove_fd lp c))
    (let removed_srv (call remove_fd lp server))
    (let closed1 (call fd_close l))
    (let closed2 (call fd_close c))
    (let closed3 (call fd_close server))
    (call loop_free lp)
    (call assert_eq_u32 (call loop_backend lp) (const u32 0))
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (call println_string "ANIO_EVIDENCE_PROBE_START")
    (let probe (call loop_new))
    (let backend (call loop_backend probe))
    (call println_string "backend")
    (call println_u32 backend)
    (call assert_true (or (eq backend (const u32 1)) (eq backend (const u32 2))))
    (call assert_eq_u32 (call loop_backend (const i64 0)) (const u32 0))
    (call loop_free probe)
    (call println_string "CHECK backend_selected=pass")
    (call case_wake_and_timers)
    (call case_op_model)
    (call case_op_cancel)
    (call case_op_deadline)
    (if (eq backend (const u32 1))
      (do (call case_epoll_tcp))
      (do (call case_iocp_tcp)))
    (call println_string "ANIO_EVIDENCE_PROBE_OK")
    (return (const u32 0))))
'''.replace("__ANIO__", str(anio_import))


def check_clean(stage, proc):
    if proc.returncode != 0:
        fail(f"{stage} failed rc={proc.returncode}", proc.stdout + proc.stderr)
    combined = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    low = combined.lower()
    if "warning" in low or "error" in low:
        fail(f"{stage} emitted diagnostics:\n{combined}")


def run_probe_local():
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
    results = []
    with tempfile.TemporaryDirectory(prefix="anio-evidence-") as td:
        src = Path(td) / "anio_evidence_probe.anl"
        src.write_text(probe_source(str(ANIO)), encoding="utf-8")
        interp_cmd = [str(ANLANG), "run", str(src)]
        interp = subprocess.run(interp_cmd, cwd=str(REPO), env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        check_clean("interpreter", interp)
        text = interp.stdout.decode("utf-8", "replace")
        require_probe_text(text, "interpreter")
        results.append(("interpreter", " ".join(interp_cmd), text, interp.returncode))
        exe = Path(td) / "anio_evidence_probe"
        build_cmd = [str(ANLANG), "build", str(src), "-o", str(exe)]
        build = subprocess.run(build_cmd, cwd=str(REPO), env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        check_clean("native build", build)
        if not exe.exists():
            fail("native build did not produce executable")
        native = subprocess.run([str(exe)], cwd=str(REPO), env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        check_clean("native run", native)
        text2 = native.stdout.decode("utf-8", "replace")
        require_probe_text(text2, "native")
        results.append(("native", " ".join([str(exe)]), text2, native.returncode))
    return results


def require_probe_text(text, label, require_backend=None):
    norm = text.replace("\r\n", "\n")
    if "ANIO_EVIDENCE_PROBE_START" not in norm or "ANIO_EVIDENCE_PROBE_OK" not in norm:
        fail(f"{label}: missing probe markers", text)
    if require_backend is not None:
        if f"\nbackend\n{require_backend}\n" not in "\n" + norm:
            fail(f"{label}: backend {require_backend} not selected:\n{text}")
    for check in COMMON_CHECKS:
        if f"CHECK {check}=pass" not in norm:
            fail(f"{label}: missing CHECK {check}=pass in output:\n{text}")
    if "SUCCESS" in norm or "FAILED" in norm:
        # not expected in probe output; keep parser strict
        pass


def collect_linux():
    out_path = EVIDENCE / "linux-epoll.log"
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    lines = [
        "== ANIO EVIDENCE LINUX EPOLL ==",
        f"collected_utc: {utc_now()}",
        f"host: {socket.gethostname()}",
        f"uname: {platform.uname()} ",
        f"kernel_release: {platform.release()}",
        f"arch: {platform.machine()}",
        f"anio_commit: {git_rev()}",
        f"anio_worktree_status: {git_rev(REPO, ('status', '--porcelain')).replace(chr(10), '; ')}",
        f"anio_src_sha256: {sha256_file(ANIO)}",
        f"anlangc: {ANLANG}",
        f"anlangc_sha256: {sha256_file(ANLANG) if ANLANG.exists() else 'missing'}",
        f"anlangcode_root: {ANLANG_ROOT}",
        f"anlangcode_commit: {git_rev(ANLANG_ROOT)}",
        "backend_expected: 1 (Linux epoll + eventfd)",
        "io_uring_status: unverified (anio has no io_uring backend in this tree; loop_new tries epoll first and falls back to IOCP only on epoll_create ENOSYS)",
        "command: ANLANG_ROOT=/home/zwy/AnLangCode python3 tests/anio_evidence_smoke.py --collect-linux",
    ]
    results = run_probe_local()
    for label, cmd, text, rc in results:
        lines.append(f"== probe {label} ==")
        lines.append(f"command: {cmd}")
        lines.append(text.rstrip("\n"))
        lines.append(f"rc={rc}")
    lines.append("== existing smoke tests ==")
    for target in ("test", "tcp-test", "op-test", "op-tcp-test",
                   "pipe-test", "udp-test", "dns-test", "iocp-test"):
        cmd = ["make", target]
        env = os.environ.copy()
        env["ANLANG_ROOT"] = str(ANLANG_ROOT)
        proc = subprocess.run(cmd, cwd=str(REPO), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        combined = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        lines.append(f"$ ANLANG_ROOT={ANLANG_ROOT} make {target}")
        if combined.strip():
            lines.append(combined.rstrip("\n"))
        lines.append(f"rc={proc.returncode}")
        if proc.returncode != 0:
            fail(f"make {target} failed", combined)
    lines.append("== END LINUX EPOLL ==")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {out_path}")
    print("\n".join(lines))


def stage_vm_dir(dest, win_exe):
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "std").mkdir(parents=True)
    for f in sorted((WIN_STDLIB / "std").glob("*.anl")):
        shutil.copy2(f, dest / "std" / f.name)
    shutil.copy2(ANIO, dest / "anio.anl")
    shutil.copy2(ANIO_TCP, dest / "anio_tcp.anl")
    (dest / "anio_evidence_probe.anl").write_text(probe_source("anio.anl"),
                                                  encoding="utf-8")
    # Reuse the existing IOCP smoke generator so the guest also runs the
    # repository's IOCP smoke test.
    spec = importlib.util.spec_from_file_location(
        "anio_iocp_smoke", REPO / "tests" / "anio_iocp_smoke.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    (dest / "anio_iocp_smoke.anl").write_text(mod.make_source("anio.anl"),
                                              encoding="utf-8")
    if not win_exe.is_file():
        fail(f"Windows anlangc.exe missing at {win_exe}; set ANLANG_WIN_EXE")
    shutil.copy2(win_exe, dest / "anlangc.exe")


def capture_vnc(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["vncdo", "-s", VNC_SERVER, "capture", str(path)]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=30)
    if proc.returncode != 0 or not path.exists():
        fail("VNC capture failed: " + proc.stderr.decode("utf-8", "replace"))
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        fail(f"VNC capture is not a PNG: {path}")
    w, h = struct.unpack(">II", data[16:24])
    if w <= 0 or h <= 0:
        fail(f"invalid PNG dimensions {w}x{h}: {path}")
    return w, h, len(data)


def hmp_trigger_run_cmd():
    """Fallback trigger through the QEMU HMP monitor when the guest agent loop
    is not consuming run.now: open Run -> cmd, copy /Y run.cmd, run.cmd."""
    def exec_cmd(args):
        proc = subprocess.run(args, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30)
        if proc.returncode != 0:
            fail(f"VM HMP trigger failed ({' '.join(args)}): "
                 + (proc.stdout + proc.stderr).decode("utf-8", "replace"))
    docker = ["docker", "exec", VM_CONTAINER, "python3"]
    exec_cmd(docker + ["/hmp.py", "sendkey meta_l-r"])
    time.sleep(1.0)
    exec_cmd(docker + ["/hmp_type.py", "cmd"])
    exec_cmd(docker + ["/hmp.py", "sendkey ret"])
    time.sleep(3.0)
    exec_cmd(docker + ["/hmp_type.py", "copy /Y \\\\host.lan\\Data\\run.cmd"])
    exec_cmd(docker + ["/hmp.py", "sendkey ret"])
    time.sleep(2.0)
    exec_cmd(docker + ["/hmp_type.py", "run.cmd"])
    exec_cmd(docker + ["/hmp.py", "sendkey ret"])


def run_vm(evidence_path, screenshot_path, win_exe):
    if not ANLANG.exists() or not STDLIB.exists() or not ANIO.exists():
        fail("local anlangc/stdlib/anio missing; cannot stage VM run")
    if not VM_SHARE.is_dir():
        fail(f"VM share directory missing: {VM_SHARE}")
    stage_name = "anio_evidence"
    stage = VM_SHARE / stage_name
    stage_vm_dir(stage, win_exe)
    out_name = "anio_evidence_out.txt"
    out = VM_SHARE / out_name
    run_out = VM_SHARE / "run.out"
    trigger = VM_SHARE / "run.now"
    try:
        out.unlink()
    except FileNotFoundError:
        pass
    try:
        trigger.unlink()
    except FileNotFoundError:
        pass
    run_cmd = VM_SHARE / "run.cmd"
    run_cmd.write_text(
        "@echo off\r\n"
        "setlocal\r\n"
        "taskkill /F /FI \"WINDOWTITLE eq anio evidence*\" >nul 2>&1\r\n"
        "taskkill /F /FI \"WINDOWTITLE eq Administrator: anio evidence*\" >nul 2>&1\r\n"
        "set OUT=\\\\host.lan\\Data\\" + out_name + "\r\n"
        "echo == WIN EVIDENCE START == > %OUT%\r\n"
        "if not exist C:\\anio-evidence mkdir C:\\anio-evidence\r\n"
        "if not exist C:\\anio-evidence\\std mkdir C:\\anio-evidence\\std\r\n"
        "for %%F in (anlangc.exe anio.anl anio_tcp.anl anio_evidence_probe.anl anio_iocp_smoke.anl) do (\r\n"
        "  copy /Y \\\\host.lan\\Data\\" + stage_name + "\\%%F C:\\anio-evidence\\%%F >nul 2>&1\r\n"
        ")\r\n"
        "for %%F in (\\\\host.lan\\Data\\" + stage_name + "\\std\\*.anl) do copy /Y \"%%F\" C:\\anio-evidence\\std\\ >nul 2>&1\r\n"
        "if not exist C:\\anio-evidence\\anlangc.exe (\r\n"
        "  echo STAGE_FAILED >> %OUT%\r\n"
        "  echo == WIN EVIDENCE END == >> %OUT%\r\n"
        "  exit /b 1\r\n"
        ")\r\n"
        "ver >> %OUT% 2>&1\r\n"
        "echo == BINARY == >> %OUT%\r\n"
        "cd /d C:\\anio-evidence\r\n"
        "C:\\anio-evidence\\anlangc.exe --version >> %OUT% 2>&1\r\n"
        "certutil -hashfile C:\\anio-evidence\\anlangc.exe SHA256 >> %OUT% 2>&1\r\n"
        "echo == PROBE == >> %OUT%\r\n"
        "C:\\anio-evidence\\anlangc.exe run C:/anio-evidence/anio_evidence_probe.anl >> %OUT% 2>&1\r\n"
        "echo PROBE_RC=%errorlevel% >> %OUT%\r\n"
        "echo == IOCP SMOKE == >> %OUT%\r\n"
        "C:\\anio-evidence\\anlangc.exe run C:/anio-evidence/anio_iocp_smoke.anl >> %OUT% 2>&1\r\n"
        "echo IOCP_SMOKE_RC=%errorlevel% >> %OUT%\r\n"
        "echo == WIN EVIDENCE END == >> %OUT%\r\n"
        "echo == ANIO EVIDENCE WIN10 IOCP == > C:\\anio-evidence\\screen.txt\r\n"
        "ver >> C:\\anio-evidence\\screen.txt\r\n"
        "C:\\anio-evidence\\anlangc.exe --version >> C:\\anio-evidence\\screen.txt 2>&1\r\n"
        "type %OUT% >> C:\\anio-evidence\\screen.txt\r\n"
        "start \"anio evidence\" /max cmd /k \"title anio evidence & mode con: cols=132 lines=55 & type C:\\anio-evidence\\screen.txt & echo == ANIO EVIDENCE SCREENSHOT == & timeout /t 180 /nobreak\"\r\n",
        encoding="ascii",
    )
    trigger.write_text("anio_evidence\n", encoding="ascii")
    t_trigger = time.time()
    agent_triggered = False
    while time.time() - t_trigger < 12:
        if not trigger.exists():
            agent_triggered = True
            break
        if out.exists():
            agent_triggered = True
            break
        time.sleep(0.5)
    trigger_method = "guest agent loop (run.now consumed)"
    if not agent_triggered:
        # The guest agent loop is not always running; drive the console through
        # the QEMU HMP monitor instead (Run -> cmd -> copy run.cmd -> run.cmd).
        hmp_trigger_run_cmd()
        trigger_method = "QEMU HMP fallback (guest agent loop did not consume run.now)"
        try:
            trigger.unlink()
        except FileNotFoundError:
            pass
    deadline = time.time() + 420
    data = b""
    while time.time() < deadline:
        if out.exists():
            data = out.read_bytes()
            if b"== WIN EVIDENCE END ==" in data:
                break
        time.sleep(0.5)
    if b"== WIN EVIDENCE END ==" not in data:
        fail("timed out waiting for Windows VM output", data)
    text = data.decode("utf-8", "replace").replace("\r\n", "\n")
    if "PROBE_RC=0" not in text or "IOCP_SMOKE_RC=0" not in text:
        fail("Windows VM test failed:\n" + text)
    if "anio iocp smoke ok" not in text:
        fail("Windows VM IOCP smoke marker missing:\n" + text)
    if "\nbackend\n2\n" not in "\n" + text:
        fail("Windows VM did not select IOCP backend:\n" + text)
    require_probe_text(text, "win10-vm", require_backend=2)
    time.sleep(3)
    w, h, nbytes = capture_vnc(screenshot_path)
    header = [
        "== ANIO EVIDENCE WIN10 IOCP ==",
        f"collected_utc: {utc_now()}",
        f"host: {socket.gethostname()}",
        f"anio_commit: {git_rev()}",
        f"anio_worktree_status: {git_rev(REPO, ('status', '--porcelain')).replace(chr(10), '; ')}",
        f"anio_src_sha256: {sha256_file(ANIO)}",
        f"win_anlangc: {win_exe}",
        f"win_anlangc_sha256: {sha256_file(win_exe)}",
        f"win_anlangc_anlangcode_commit: {git_rev(win_exe.parent.parent)}",
        f"win_stdlib: {WIN_STDLIB}",
        f"win_stdlib_anlangcode_commit: {git_rev(WIN_STDLIB.parent.parent)}",
        f"win_stdlib_submodule_commit: {git_rev(WIN_STDLIB.parent)}",
        f"win_stdlib_sha256: {sha256_file(WIN_STDLIB / 'std' / 'os.anl')}",
        f"probe_sha256: {sha256_file(stage / 'anio_evidence_probe.anl')}",
        "vm_share: " + str(VM_SHARE),
        f"guest_automation: run.cmd via \\\\host.lan\\Data\\run.now; trigger={trigger_method}",
        f"screenshot: {screenshot_path.name} ({w}x{h}, {nbytes} bytes, VNC {VNC_SERVER})",
        "command: ANLANG_ROOT=/home/zwy/AnLangCode python3 tests/anio_evidence_smoke.py --vm",
        "",
        "== guest raw output ==",
        text.rstrip("\n"),
        "== END WIN10 IOCP ==",
    ]
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.write_text("\n".join(header) + "\n", encoding="utf-8")
    print(f"wrote {evidence_path}")
    print(f"wrote {screenshot_path} ({w}x{h}, {nbytes} bytes)")
    print(text)


def parse_checks(text):
    checks = {}
    for line in text.replace("\r\n", "\n").splitlines():
        line = line.strip()
        if line.startswith("CHECK ") and "=" in line:
            key, val = line[len("CHECK "):].split("=", 1)
            checks[key.strip()] = val.strip()
    return checks


def parse_backend(text):
    lines = text.replace("\r\n", "\n").splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "backend" and i + 1 < len(lines):
            val = lines[i + 1].strip()
            if val.isdigit():
                return int(val)
    return None


def validate_png(path, min_width=640, min_height=480, min_bytes=10000):
    if not path.is_file():
        fail(f"missing screenshot: {path}")
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        fail(f"not a PNG file: {path}")
    w, h = struct.unpack(">II", data[16:24])
    if w < min_width or h < min_height:
        fail(f"screenshot too small: {path} is {w}x{h}")
    if len(data) < min_bytes:
        fail(f"screenshot suspiciously small: {path} ({len(data)} bytes)")
    return w, h, len(data)


def validate_evidence():
    doc = EVIDENCE / "ANIO_EVIDENCE.md"
    linux_log = EVIDENCE / "linux-epoll.log"
    win_log = EVIDENCE / "win10-iocp.log"
    shot = EVIDENCE / "win10-iocp-desktop.png"
    bench_log = EVIDENCE / "bench-2026-12-22.log"

    for path in (doc, linux_log, win_log, shot, bench_log):
        if not path.is_file():
            fail(f"missing evidence artifact: {path}")

    doc_text = doc.read_text(encoding="utf-8")
    for marker in ("## Capability matrix", "Linux epoll", "io_uring", "kqueue",
                   "IOCP", "## Known gaps", "## Next tasks",
                   "docs/evidence/linux-epoll.log",
                   "docs/evidence/win10-iocp.log",
                   "docs/evidence/win10-iocp-desktop.png"):
        if marker not in doc_text:
            fail(f"{doc} missing marker: {marker}")
    # Conservative status claims: platforms without evidence must not be
    # marked passed. Check the matrix lines for io_uring/kqueue/IOCP statuses.
    matrix_lines = [l for l in doc_text.splitlines() if l.startswith("|")]
    for line in matrix_lines:
        low = line.lower()
        if any(k in low for k in ("io_uring", "kqueue", "macos")):
            if "passed" in low and "unverified" not in low and "failed" not in low:
                fail(f"unsupported platform marked passed without evidence: {line}")
        if "io_uring" in low and "passed" in low:
            fail(f"io_uring marked passed without backend evidence: {line}")
        if "kqueue" in low and "passed" in low:
            fail(f"kqueue marked passed without backend evidence: {line}")

    linux_text = linux_log.read_text(encoding="utf-8")
    for marker in ("== ANIO EVIDENCE LINUX EPOLL ==", "== END LINUX EPOLL ==",
                   "ANIO_EVIDENCE_PROBE_START", "ANIO_EVIDENCE_PROBE_OK",
                   "anio_commit:", "anio_src_sha256:", "kernel_release:",
                   "anlangc_sha256:", "backend_expected: 1",
                   "io_uring_status: unverified"):
        if marker not in linux_text:
            fail(f"{linux_log} missing marker: {marker}")
    if parse_backend(linux_text) != 1:
        fail(f"{linux_log}: expected backend 1 (epoll)")
    lchecks = parse_checks(linux_text)
    for check in COMMON_CHECKS:
        if lchecks.get(check) != "pass":
            fail(f"{linux_log}: missing/pass CHECK {check}: {lchecks.get(check)}")
    for target in ("test", "tcp-test", "op-test", "op-tcp-test", "pipe-test",
                   "udp-test", "dns-test", "iocp-test"):
        if f"make {target}" not in linux_text:
            fail(f"{linux_log}: missing command record for make {target}")
    if "== probe interpreter ==" not in linux_text or "== probe native ==" not in linux_text:
        fail(f"{linux_log}: missing interpreter/native probe sections")

    win_text = win_log.read_text(encoding="utf-8")
    for marker in ("== ANIO EVIDENCE WIN10 IOCP ==", "== END WIN10 IOCP ==",
                   "Microsoft Windows [Version 10.0.", "CertUtil",
                   "anio_commit:", "anio_src_sha256:",
                   "win_anlangc_sha256:", "trigger=",
                   "PROBE_RC=0", "IOCP_SMOKE_RC=0",
                   "anio iocp smoke ok", "ANIO_EVIDENCE_PROBE_OK"):
        if marker not in win_text:
            fail(f"{win_log} missing marker: {marker}")
    if parse_backend(win_text) != 2:
        fail(f"{win_log}: expected backend 2 (IOCP)")
    wchecks = parse_checks(win_text)
    for check in COMMON_CHECKS:
        if wchecks.get(check) != "pass":
            fail(f"{win_log}: missing/pass CHECK {check}: {wchecks.get(check)}")
    for extra in ("iocp_overlapped_timeout", "iocp_overlapped_cancel"):
        if wchecks.get(extra) != "pass":
            fail(f"{win_log}: missing/pass CHECK {extra}")

    validate_png(shot)

    # Benchmark JSON + markdown + raw log.
    jsons = sorted(RESULTS.glob("*.json"))
    if not jsons:
        fail(f"no benchmark JSON under {RESULTS}")
    payload = None
    used = None
    for jp in reversed(jsons):
        try:
            p = json.loads(jp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            fail(f"invalid benchmark JSON {jp}: {exc}")
        if (p.get("schema") in (1, 2)
                and p.get("mode") in ("full", "matrix")
                and p.get("gate") and "deps" in p):
            payload = p
            used = jp
            break
    if payload is None:
        fail(f"no full/matrix benchmark JSON with gate block under {RESULTS}")
    md = used.with_suffix(".md")
    if not md.is_file():
        fail(f"missing benchmark markdown next to {used}: {md}")
    md_text = md.read_text(encoding="utf-8")
    if "Phase 1 gate" not in md_text or "anio benchmark results" not in md_text:
        fail(f"{md} missing benchmark table markers")
    for key in ("kernel", "compiler", "flags", "commits", "deps", "results"):
        if key not in payload:
            fail(f"{used} missing JSON key: {key}")
    for impl in ("anio", "libuv", "asio"):
        rows = [r for r in payload["results"] if r.get("impl") == impl]
        if not rows or any(r.get("status") != "ok" for r in rows):
            fail(f"{used}: missing or failed {impl} benchmark rows")
    if payload["deps"].get("libuv", {}).get("status") != "ok":
        fail(f"{used}: libuv dependency not ok")
    if payload["deps"].get("asio", {}).get("status") != "ok":
        fail(f"{used}: asio dependency not ok")
    gate = payload["gate"]
    if gate.get("status") not in ("PASS", "FAIL"):
        fail(f"{used}: invalid gate status: {gate.get('status')}")
    if "geomean_throughput_ratio" not in gate or "geomean_p99_ratio" not in gate:
        fail(f"{used}: missing gate geomean metrics")
    for key in ("cc_version", "cxx_version", "anlangc_version"):
        if not payload.get("compiler", {}).get(key):
            fail(f"{used}: missing compiler.{key}")
    if not payload.get("commits", {}).get("anio"):
        fail(f"{used}: missing anio commit")
    blog = bench_log.read_text(encoding="utf-8")
    for marker in ("Phase 1 gate", "Wrote ", "bench/run.sh"):
        if marker not in blog:
            fail(f"{bench_log} missing marker: {marker}")

    # Live local check: the probe must behave identically to the committed
    # Linux evidence on this machine.
    results = run_probe_local()
    for label, cmd, text, rc in results:
        if parse_backend(text) != 1:
            fail(f"live {label}: expected epoll backend")
    print("evidence validation ok")
    print(f"  linux backend={parse_backend(linux_text)} checks={len(lchecks)}")
    print(f"  win10 backend={parse_backend(win_text)} checks={len(wchecks)}")
    print(f"  screenshot={shot.name} {validate_png(shot)}")
    print(f"  benchmark={used.relative_to(REPO)} gate={gate.get('status')} "
          f"geomean_tput={gate.get('geomean_throughput_ratio')} "
          f"geomean_p99={gate.get('geomean_p99_ratio')}")
    print("anio evidence smoke ok (local probe: interpreter + native)")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--emit", help="write generated AnLang probe source")
    parser.add_argument("--collect-linux", action="store_true",
                        help="collect Linux epoll evidence log")
    parser.add_argument("--vm", action="store_true",
                        help="stage and run on the Windows 10 VM")
    parser.add_argument("--evidence",
                        default=str(EVIDENCE / "win10-iocp.log"))
    parser.add_argument("--screenshot",
                        default=str(EVIDENCE / "win10-iocp-desktop.png"))
    parser.add_argument("--win-exe", default=str(WIN_EXE))
    args = parser.parse_args()
    if args.emit:
        Path(args.emit).write_text(probe_source(str(ANIO)), encoding="utf-8")
        return
    if args.collect_linux:
        collect_linux()
        return
    if args.vm:
        run_vm(Path(args.evidence), Path(args.screenshot), Path(args.win_exe))
        return
    validate_evidence()


if __name__ == "__main__":
    main()
