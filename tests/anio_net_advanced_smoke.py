#!/usr/bin/env python3
"""Smoke-test anio network-advanced capabilities.

Covers:
  - multiple independent listeners on distinct ephemeral ports (port 0
    allocation), each served by its own loop + `std.thread` worker;
    SO_REUSEPORT is not exposed by `std.os`, so same-port sharing is recorded
    as a documented gap and never referenced here;
  - multiple independent loops driven by `std.thread` workers doing loopback
    connect/send stress through `anio.op_tcp`;
  - thread-safe cross-thread `loop_post`, `loop_wake`, `loop_post_cancel` and
    `loop_post_stop` paths (FIFO posted ready events, blocked-poll wakeup,
    cancellation of pending ops, stop requests);
  - graceful shutdown (`loop_shutdown` / `anio.worker.shutdown`) cancelling
    pending ops, clearing timers, unregistering action fds and stopping;
  - `anio.worker` helpers (`poll_bounded`, `run_until_stopped`, `shutdown`).

Runs the generated AnLang program in interpreter (`anlangc run`) and native
(`anlangc build`) modes and prints `anio net advanced smoke ok` on success.

Run from the repository root:
    python3 tests/anio_net_advanced_smoke.py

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
ANIO_TCP = REPO / "src" / "anio_tcp.anl"
ANIO_OP_TCP = REPO / "src" / "anio_op_tcp.anl"
ANIO_WORKER = REPO / "src" / "anio_worker.anl"


def fail(message, extra=b""):
    print(message, file=sys.stderr)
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


def make_source():
    anio = str(ANIO)
    anio_tcp = str(ANIO_TCP)
    op_tcp = str(ANIO_OP_TCP)
    worker = str(ANIO_WORKER)
    source = '''(anl 1
  (module anio_net_advanced_smoke)
  (import "@ANIO@"
    (only loop_new loop_free loop_wake loop_stopped loop_shutdown
          loop_post loop_post_cancel loop_post_stop
          poll ready_count ready_token ready_events
          add_fd remove_fd event_read event_write event_error
          op_begin op_state op_pending_count
          completion_count completion_op completion_token completion_kind
          completion_result completion_error clear_completions
          timer_start timer_count))
  (import "@ANIO_TCP@"
    (only socket_v4 listen_v4 local_port accept send recv close last_errno))
  (import "@OP_TCP@"
    (only submit_connect submit_accept submit_send kind_connect))
  (import "@WORKER@" (only poll_bounded run_until_stopped shutdown))
  (import "std/thread.anl" (only spawn_io_alloc join))
  (import "std/sync.anl" (only thread_id))
  (import "std/time.anl" (only monotonic_ns sleep_ms))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64
          assert_eq_u32 assert_eq_string))
  (import "std/string.anl" (only println_string is_empty length))
  (import "std/errno.anl" (only eagain))

  ; --- worker thread entry points (static fnref + u64 arg) ---

  (fn worker_posts
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let cfg (cast wrap i64 arg))
    (let loop (cast wrap i64 (bytes.load_u64_le cfg (const u64 0) (const u64 0))))
    (let base (bytes.load_u64_le cfg (const u64 8) (const u64 0)))
    (let count (bytes.load_u64_le cfg (const u64 16) (const u64 0)))
    (let ev (cast wrap u32 (bytes.load_u64_le cfg (const u64 24) (const u64 0))))
    (let ok (const u64 0))
    (let i (const u64 0))
    (while (lt i count) (do
      (if (call loop_post loop (add base i) ev)
        (do (set ok (add ok (const u64 1))))
        (do))
      (set i (add i (const u64 1)))))
    (return ok))

  (fn worker_wake
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let loop (cast wrap i64 arg))
    (call sleep_ms (const u64 20))
    (call loop_wake loop)
    (return (const u64 1)))

  (fn worker_stop_later
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let loop (cast wrap i64 arg))
    (call sleep_ms (const u64 20))
    (if (call loop_post_stop loop)
      (do (return (const u64 1)))
      (do))
    (return (const u64 0)))

  (fn worker_cancel_stop
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let cfg (cast wrap i64 arg))
    (let loop (cast wrap i64 (bytes.load_u64_le cfg (const u64 0) (const u64 0))))
    (let op (cast wrap i64 (bytes.load_u64_le cfg (const u64 8) (const u64 0))))
    (let ok (const u64 0))
    (if (call loop_post_cancel loop op)
      (do (set ok (add ok (const u64 1))))
      (do))
    (if (call loop_post_stop loop)
      (do (set ok (add ok (const u64 1))))
      (do))
    (return ok))

  (fn worker_loopback_client
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let cfg (cast wrap i64 arg))
    (let port (cast wrap u32 (bytes.load_u64_le cfg (const u64 0) (const u64 0))))
    (let jobs (bytes.load_u64_le cfg (const u64 8) (const u64 0)))
    (let tid (call thread_id))
    (let loop (call loop_new))
    (if (le loop (const i64 0))
      (do (return (bor (shl tid (const u64 32)) (const u64 99))))
      (do))
    (let fds (bytes.new (mul jobs (const u64 8))))
    (if (le fds (const i64 0))
      (do
        (call loop_free loop)
        (return (bor (shl tid (const u64 32)) (const u64 99))))
      (do))
    (if (not (bytes.set_len fds (mul jobs (const u64 8))))
      (do
        (bytes.free fds)
        (call loop_free loop)
        (return (bor (shl tid (const u64 32)) (const u64 99))))
      (do))
    (let failed (const bool false))
    (let j (const u64 0))
    (while (and (not failed) (lt j jobs)) (do
      (let s0 (bytes.store_u64_le fds (mul j (const u64 8)) (const u64 0)))
      (let fd_c (call socket_v4))
      (if (le fd_c (const i64 0))
        (do (set failed (const bool true)))
        (do
          (let sf (bytes.store_u64_le fds (mul j (const u64 8))
                                    (cast wrap u64 fd_c)))
          (let op_c (call submit_connect loop fd_c "127.0.0.1" port
                           (add (const u64 1000) j) (const i64 5000)))
          (if (le op_c (const i64 0))
            (do (set failed (const bool true)))
            (do))))
      (set j (add j (const u64 1)))))
    (let tries (const u64 0))
    (while (and (not failed)
                (and (lt (call completion_count loop) jobs)
                     (lt tries (const u64 4000)))) (do
      (let p_c (call poll_bounded loop (const u64 1) (const i64 5)))
      (if (lt p_c (const i64 0))
        (do (set failed (const bool true)))
        (do))
      (set tries (add tries (const u64 1)))))
    (if (lt (call completion_count loop) jobs)
      (do (set failed (const bool true)))
      (do))
    (if (not failed)
      (do
        (let cc (call completion_count loop))
        (let ci (const u64 0))
        (while (lt ci cc) (do
          (if (or (ne (call completion_error loop ci) (const i64 0))
                  (ne (call completion_kind loop ci) (call kind_connect)))
            (do (set failed (const bool true)))
            (do))
          (set ci (add ci (const u64 1)))))
        (let cleared (call clear_completions loop)))
      (do))
    (if (not failed)
      (do
        (let k (const u64 0))
        (while (and (not failed) (lt k jobs)) (do
          (let fdu_s (bytes.load_u64_le fds (mul k (const u64 8))
                                      (const u64 0)))
          (let fd_s (cast wrap i64 fdu_s))
          (let op_s (call submit_send loop fd_s "worker-loopback!"
                           (add (const u64 2000) k) (const i64 5000)))
          (if (le op_s (const i64 0))
            (do (set failed (const bool true)))
            (do))
          (set k (add k (const u64 1)))))
        (let tries2 (const u64 0))
        (while (and (not failed)
                    (and (lt (call completion_count loop) jobs)
                         (lt tries2 (const u64 4000)))) (do
          (let p_s (call poll_bounded loop (const u64 1) (const i64 5)))
          (if (lt p_s (const i64 0))
            (do (set failed (const bool true)))
            (do))
          (set tries2 (add tries2 (const u64 1)))))
        (if (lt (call completion_count loop) jobs)
          (do (set failed (const bool true)))
          (do))
        (if (not failed)
          (do
            (let cc2 (call completion_count loop))
            (let ci2 (const u64 0))
            (while (lt ci2 cc2) (do
              (if (or (ne (call completion_error loop ci2) (const i64 0))
                      (ne (call completion_result loop ci2) (const i64 16)))
                (do (set failed (const bool true)))
                (do))
              (set ci2 (add ci2 (const u64 1)))))
            (let cleared2 (call clear_completions loop)))
          (do)))
      (do))
    (let cj (const u64 0))
    (while (lt cj jobs) (do
      (let fdu_c (bytes.load_u64_le fds (mul cj (const u64 8)) (const u64 0)))
      (if (gt fdu_c (const u64 0))
        (do
          (let fd_z (cast wrap i64 fdu_c))
          (call close fd_z))
        (do))
      (set cj (add cj (const u64 1)))))
    (bytes.free fds)
    (call loop_free loop)
    (let done (select failed (const u64 101) jobs))
    (return (bor (shl tid (const u64 32)) done)))

  (fn find_free_slot
    (params (fds i64) (expected u64)) (ret u64) (effects io alloc)
    (let i (const u64 0))
    (let found (const u64 65535))
    (while (and (eq found (const u64 65535)) (lt i expected)) (do
      (let v (bytes.load_u64_le fds (mul i (const u64 8)) (const u64 0)))
      (if (eq v (const u64 0))
        (do (set found i))
        (do))
      (set i (add i (const u64 1)))))
    (return found))

  (fn handle_client_slot
    (params (loop i64) (fds i64) (slot u64)) (ret u64) (effects io alloc)
    (let fdu (bytes.load_u64_le fds (mul slot (const u64 8)) (const u64 0)))
    (if (le fdu (const u64 0))
      (do (return (const u64 0)))
      (do))
    (let cfd (cast wrap i64 fdu))
    (let data (call recv cfd (const u64 64)))
    (if (gt (call length data) (const u64 0))
      (do
        (let sent (call send cfd data))
        (if (eq sent (cast wrap i64 (call length data)))
          (do
            (let rem (call remove_fd loop cfd))
            (let stc (bytes.store_u64_le fds (mul slot (const u64 8))
                                       (const u64 0)))
            (call close cfd)
            (return (const u64 1)))
          (do (return (const u64 2)))))
      (do
        (if (ne (call last_errno) (call eagain))
          (do (return (const u64 2)))
          (do))
        (return (const u64 0)))))

  (fn accept_ready
    (params (loop i64) (fds i64) (lfd i64) (expected u64))
    (ret u64) (effects io alloc)
    (let draining (const bool true))
    (let res (const u64 0))
    (while draining (do
      (let afd (call accept lfd))
      (if (le afd (const i64 0))
        (do (set draining (const bool false)))
        (do
          (let slot (call find_free_slot fds expected))
          (if (eq slot (const u64 65535))
            (do (call close afd))
            (do
              (let s1 (bytes.store_u64_le fds (mul slot (const u64 8))
                                         (cast wrap u64 afd)))
              (let atok (add (const u64 128) slot))
              (if (not (call add_fd loop afd (call event_read) atok))
                (do
                  (let s0 (bytes.store_u64_le fds (mul slot (const u64 8))
                                             (const u64 0)))
                  (call close afd)
                  (set res (const u64 2)))
                (do))))))))
    (return res))

  (fn worker_listener_accept
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let cfg (cast wrap i64 arg))
    (let lfd (cast wrap i64 (bytes.load_u64_le cfg (const u64 0) (const u64 0))))
    (let expected (bytes.load_u64_le cfg (const u64 8) (const u64 0)))
    (let tid (call thread_id))
    (let loop (call loop_new))
    (if (le loop (const i64 0))
      (do (return (bor (shl tid (const u64 32)) (const u64 65535))))
      (do))
    (if (not (call add_fd loop lfd (call event_read) (const u64 1)))
      (do
        (call loop_free loop)
        (return (bor (shl tid (const u64 32)) (const u64 65535))))
      (do))
    (let nbytes (mul expected (const u64 8)))
    (let fds (bytes.new nbytes))
    (if (le fds (const i64 0))
      (do
        (let rl0 (call remove_fd loop lfd))
        (call loop_free loop)
        (return (bor (shl tid (const u64 32)) (const u64 65535))))
      (do))
    (if (not (bytes.set_len fds nbytes))
      (do
        (bytes.free fds)
        (let rl1 (call remove_fd loop lfd))
        (call loop_free loop)
        (return (bor (shl tid (const u64 32)) (const u64 65535))))
      (do))
    (let init (const u64 0))
    (while (lt init expected) (do
      (let sz (bytes.store_u64_le fds (mul init (const u64 8)) (const u64 0)))
      (set init (add init (const u64 1)))))
    (let failed (const bool false))
    (let served (const u64 0))
    (let iters (const u64 0))
    (while (and (not failed)
                (and (lt served expected) (lt iters (const u64 6000)))) (do
      (let pb (call poll_bounded loop (const u64 1) (const i64 5)))
      (if (lt pb (const i64 0))
        (do (set failed (const bool true)))
        (do
          (let rc (call ready_count loop))
          (let idx (const u64 0))
          (while (lt idx (cast wrap u64 rc)) (do
            (let tok (call ready_token loop idx))
            (if (eq tok (const u64 1))
              (do
                (let ar (call accept_ready loop fds lfd expected))
                (if (eq ar (const u64 2))
                  (do (set failed (const bool true)))
                  (do)))
              (do))
            (if (and (ge tok (const u64 128))
                     (lt tok (add (const u64 128) expected)))
              (do
                (let res (call handle_client_slot loop fds
                                (sub tok (const u64 128))))
                (if (eq res (const u64 1))
                  (do (set served (add served (const u64 1))))
                  (do))
                (if (eq res (const u64 2))
                  (do (set failed (const bool true)))
                  (do)))
              (do))
            (set idx (add idx (const u64 1)))))))
      (set iters (add iters (const u64 1)))))
    (let ci (const u64 0))
    (while (lt ci expected) (do
      (let fdu2 (bytes.load_u64_le fds (mul ci (const u64 8)) (const u64 0)))
      (if (gt fdu2 (const u64 0))
        (do
          (let cfd2 (cast wrap i64 fdu2))
          (let rf2 (call remove_fd loop cfd2))
          (call close cfd2))
        (do))
      (set ci (add ci (const u64 1)))))
    (let rl (call remove_fd loop lfd))
    (bytes.free fds)
    (call loop_free loop)
    (let done (select failed (const u64 65535) served))
    (return (bor (shl tid (const u64 32)) done)))

  ; --- test cases ---

  (fn case_multi_listener_basic
    (params) (ret unit) (effects io alloc abort)
    (let l0 (call listen_v4 "127.0.0.1" (const u32 0) (const u32 16)))
    (assert_true (gt l0 (const i64 0)))
    (let p0 (call local_port l0))
    (assert_true (gt p0 (const i64 0)))
    (let l1 (call listen_v4 "127.0.0.1" (const u32 0) (const u32 16)))
    (assert_true (gt l1 (const i64 0)))
    (let p1 (call local_port l1))
    (assert_true (gt p1 (const i64 0)))
    (assert_false (eq p0 p1))
    ; Without SO_REUSEPORT a second listener cannot bind the same port.
    (let dup (call listen_v4 "127.0.0.1" (cast wrap u32 p0) (const u32 16)))
    (assert_eq_i64 dup (const i64 -1))
    (assert_eq_i64 (call local_port (const i64 -1)) (const i64 -1))
    (call close l0)
    (call close l1)
    (return (const unit)))

  (fn case_worker_helpers
    (params) (ret unit) (effects io alloc task abort)
    (let l (call loop_new))
    (assert_true (gt l (const i64 0)))
    (assert_eq_i64 (call poll_bounded l (const u64 3) (const i64 0)) (const i64 0))
    (assert_eq_i64 (call run_until_stopped (const i64 0) (const i64 5))
                   (const i64 -1))
    (assert_eq_i64 (call poll_bounded (const i64 12345) (const u64 2)
                                     (const i64 0))
                   (const i64 -1))
    ; worker shutdown cancels pending ops and clears pending timers.
    (let l2 (call loop_new))
    (assert_true (gt l2 (const i64 0)))
    (let lst (call listen_v4 "127.0.0.1" (const u32 0) (const u32 16)))
    (assert_true (gt lst (const i64 0)))
    (let op (call submit_accept l2 lst (const u64 12) (const i64 0)))
    (assert_true (gt op (const i64 0)))
    (let tid (call timer_start l2 (const u64 5000) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (assert_eq_u64 (call shutdown l2) (const u64 1))
    (assert_true (call loop_stopped l2))
    (assert_eq_i64 (call timer_count l2) (const i64 0))
    (assert_eq_u64 (call op_pending_count l2) (const u64 0))
    (assert_eq_i64 (call run_until_stopped l2 (const i64 5)) (const i64 0))
    (call loop_free l2)
    (call close lst)
    ; run_until_stopped blocks in poll until a worker posts stop.
    (let l3 (call loop_new))
    (assert_true (gt l3 (const i64 0)))
    (let h3 (call spawn_io_alloc (fnref worker_stop_later)
                                 (cast wrap u64 l3)))
    (assert_true (gt h3 (const i64 0)))
    (assert_eq_i64 (call run_until_stopped l3 (const i64 50)) (const i64 0))
    (assert_true (call loop_stopped l3))
    (assert_eq_u64 (call join h3) (const u64 1))
    (call loop_free l3)
    (call loop_free l)
    (return (const unit)))

  (fn case_cross_thread_post
    (params) (ret unit) (effects io alloc task abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (assert_false (call loop_post loop (const u64 0) (const u32 1)))
    (assert_false (call loop_post loop (const u64 10) (const u32 0)))
    (assert_false (call loop_post_cancel loop (const i64 0)))
    (assert_false (call loop_post (const i64 0) (const u64 1) (const u32 1)))
    (assert_false (call loop_post_stop (const i64 0)))
    (assert_false (call loop_post_stop (const i64 -7)))
    (let cfg_a (bytes.new (const u64 32)))
    (let cfg_b (bytes.new (const u64 32)))
    (assert_true (gt cfg_a (const i64 0)))
    (assert_true (gt cfg_b (const i64 0)))
    (let sl_ca (bytes.set_len cfg_a (const u64 32)))
    (let sl_cb (bytes.set_len cfg_b (const u64 32)))
    (let s1 (bytes.store_u64_le cfg_a (const u64 0) (cast wrap u64 loop)))
    (let s2 (bytes.store_u64_le cfg_a (const u64 8) (const u64 600)))
    (let s3 (bytes.store_u64_le cfg_a (const u64 16) (const u64 4)))
    (let s4 (bytes.store_u64_le cfg_a (const u64 24) (const u64 1)))
    (let s5 (bytes.store_u64_le cfg_b (const u64 0) (cast wrap u64 loop)))
    (let s6 (bytes.store_u64_le cfg_b (const u64 8) (const u64 700)))
    (let s7 (bytes.store_u64_le cfg_b (const u64 16) (const u64 4)))
    (let s8 (bytes.store_u64_le cfg_b (const u64 24) (const u64 2)))
    (let h1 (call spawn_io_alloc (fnref worker_posts) (cast wrap u64 cfg_a)))
    (let h2 (call spawn_io_alloc (fnref worker_posts) (cast wrap u64 cfg_b)))
    (assert_true (gt h1 (const i64 0)))
    (assert_true (gt h2 (const i64 0)))
    (let r1 (call join h1))
    (let r2 (call join h2))
    (assert_eq_u64 r1 (const u64 4))
    (assert_eq_u64 r2 (const u64 4))
    (let seen (const u64 0))
    (let events_ok (const bool true))
    (let tries (const u64 0))
    (while (and (ne seen (const u64 255)) (lt tries (const u64 100))) (do
      (let p (call poll loop (const i64 20)))
      (let rc (call ready_count loop))
      (let idx (const u64 0))
      (while (lt idx (cast wrap u64 rc)) (do
        (let tok (call ready_token loop idx))
        (let evs (call ready_events loop idx))
        (if (and (ge tok (const u64 600)) (lt tok (const u64 604)))
          (do
            (if (ne evs (const u32 1))
              (do (set events_ok (const bool false)))
              (do))
            (set seen (bor seen (shl (const u64 1)
                                     (sub tok (const u64 600))))))
          (do))
        (if (and (ge tok (const u64 700)) (lt tok (const u64 704)))
          (do
            (if (ne evs (const u32 2))
              (do (set events_ok (const bool false)))
              (do))
            (set seen (bor seen (shl (const u64 1)
                                     (add (sub tok (const u64 700))
                                          (const u64 4))))))
          (do))
        (set idx (add idx (const u64 1)))))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 seen (const u64 255))
    (assert_true events_ok)
    (assert_false (call loop_stopped loop))
    (assert_eq_u64 (call ready_token loop (const u64 99)) (const u64 0))
    (bytes.free cfg_a)
    (bytes.free cfg_b)
    (call loop_free loop)
    (return (const unit)))

  (fn case_cross_thread_wakeup
    (params) (ret unit) (effects io alloc task abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let t0 (call monotonic_ns))
    (let h (call spawn_io_alloc (fnref worker_wake) (cast wrap u64 loop)))
    (assert_true (gt h (const i64 0)))
    (let p (call poll loop (const i64 5000)))
    (let t1 (call monotonic_ns))
    (assert_eq_i64 p (const i64 0))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (assert_false (call loop_stopped loop))
    (assert_true (lt (sub t1 t0) (const u64 1500000000)))
    (let w (call join h))
    (assert_eq_u64 w (const u64 1))
    ; Wakeup must not stop the loop: a posted event is still delivered.
    (assert_true (call loop_post loop (const u64 55) (call event_read)))
    (let p2 (call poll loop (const i64 5000)))
    (assert_eq_i64 p2 (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (const u64 55))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (call event_read))
    (call loop_free loop)
    (return (const unit)))

  (fn case_cross_thread_cancel_stop
    (params) (ret unit) (effects io alloc task abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let lst (call listen_v4 "127.0.0.1" (const u32 0) (const u32 16)))
    (assert_true (gt lst (const i64 0)))
    (let op (call submit_accept loop lst (const u64 42) (const i64 0)))
    (assert_true (gt op (const i64 0)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 1))
    (let cfg (bytes.new (const u64 32)))
    (assert_true (gt cfg (const i64 0)))
    (let sl_c (bytes.set_len cfg (const u64 32)))
    (let s1 (bytes.store_u64_le cfg (const u64 0) (cast wrap u64 loop)))
    (let s2 (bytes.store_u64_le cfg (const u64 8) (cast wrap u64 op)))
    (let h (call spawn_io_alloc (fnref worker_cancel_stop) (cast wrap u64 cfg)))
    (assert_true (gt h (const i64 0)))
    (let r (call join h))
    (assert_eq_u64 r (const u64 2))
    (let p (call poll loop (const i64 5000)))
    (assert_eq_i64 p (const i64 0))
    (assert_true (call loop_stopped loop))
    (assert_eq_u32 (call op_state loop op) (const u32 3))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_false (call remove_fd loop lst))
    (assert_false (call loop_post loop (const u64 1) (call event_read)))
    (assert_eq_u64 (call shutdown loop) (const u64 0))
    (call close lst)
    (bytes.free cfg)
    (call loop_free loop)
    (return (const unit)))

  (fn case_graceful_shutdown
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let listener (call listen_v4 "127.0.0.1" (const u32 0) (const u32 16)))
    (assert_true (gt listener (const i64 0)))
    (let op_acc (call submit_accept loop listener (const u64 11) (const i64 0)))
    (assert_true (gt op_acc (const i64 0)))
    (let op_plain (call op_begin loop (const u32 5) (const u64 12) (const i64 0)))
    (assert_true (gt op_plain (const i64 0)))
    (let tid (call timer_start loop (const u64 5000) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 2))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (let cancelled (call loop_shutdown loop))
    (assert_eq_u64 cancelled (const u64 2))
    (assert_true (call loop_stopped loop))
    (assert_eq_u32 (call op_state loop op_acc) (const u32 3))
    (assert_eq_u32 (call op_state loop op_plain) (const u32 3))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (assert_eq_u64 (call loop_shutdown loop) (const u64 0))
    (assert_eq_i64 (call op_begin loop (const u32 5) (const u64 1) (const i64 0))
                   (const i64 -1))
    (assert_eq_i64 (call timer_start loop (const u64 1) (const u64 0))
                   (const i64 0))
    (assert_false (call loop_post loop (const u64 1) (call event_read)))
    (assert_false (call loop_post_cancel loop op_plain))
    (assert_false (call loop_post_stop loop))
    ; The pending accept action fd was unregistered by cancellation.
    (assert_false (call remove_fd loop listener))
    (call loop_free loop)
    ; Listener fd itself remains caller-owned and reusable in a new loop.
    (let loop2 (call loop_new))
    (assert_true (gt loop2 (const i64 0)))
    (assert_true (call add_fd loop2 listener (call event_read) (const u64 77)))
    (assert_true (call remove_fd loop2 listener))
    (call loop_free loop2)
    (call close listener)
    (return (const unit)))

  (fn case_multi_worker_loopback
    (params) (ret unit) (effects io alloc task abort)
    (let listener (call listen_v4 "127.0.0.1" (const u32 0) (const u32 128)))
    (assert_true (gt listener (const i64 0)))
    (let port_i (call local_port listener))
    (assert_true (gt port_i (const i64 0)))
    (let port (cast wrap u32 port_i))
    (let jobs (const u64 4))
    (let cfg0 (bytes.new (const u64 32)))
    (let cfg1 (bytes.new (const u64 32)))
    (let cfg2 (bytes.new (const u64 32)))
    (let cfg3 (bytes.new (const u64 32)))
    (assert_true (gt cfg0 (const i64 0)))
    (assert_true (gt cfg1 (const i64 0)))
    (assert_true (gt cfg2 (const i64 0)))
    (assert_true (gt cfg3 (const i64 0)))
    (let sl0 (bytes.set_len cfg0 (const u64 32)))
    (let sl1 (bytes.set_len cfg1 (const u64 32)))
    (let sl2 (bytes.set_len cfg2 (const u64 32)))
    (let sl3 (bytes.set_len cfg3 (const u64 32)))
    (let s00 (bytes.store_u64_le cfg0 (const u64 0) (cast wrap u64 port)))
    (let s01 (bytes.store_u64_le cfg0 (const u64 8) jobs))
    (let s10 (bytes.store_u64_le cfg1 (const u64 0) (cast wrap u64 port)))
    (let s11 (bytes.store_u64_le cfg1 (const u64 8) jobs))
    (let s20 (bytes.store_u64_le cfg2 (const u64 0) (cast wrap u64 port)))
    (let s21 (bytes.store_u64_le cfg2 (const u64 8) jobs))
    (let s30 (bytes.store_u64_le cfg3 (const u64 0) (cast wrap u64 port)))
    (let s31 (bytes.store_u64_le cfg3 (const u64 8) jobs))
    (let h0 (call spawn_io_alloc (fnref worker_loopback_client)
                  (cast wrap u64 cfg0)))
    (let h1 (call spawn_io_alloc (fnref worker_loopback_client)
                  (cast wrap u64 cfg1)))
    (let h2 (call spawn_io_alloc (fnref worker_loopback_client)
                  (cast wrap u64 cfg2)))
    (let h3 (call spawn_io_alloc (fnref worker_loopback_client)
                  (cast wrap u64 cfg3)))
    (assert_true (gt h0 (const i64 0)))
    (assert_true (gt h1 (const i64 0)))
    (assert_true (gt h2 (const i64 0)))
    (assert_true (gt h3 (const i64 0)))
    (let r0 (call join h0))
    (let r1 (call join h1))
    (let r2 (call join h2))
    (let r3 (call join h3))
    (let tid0 (shr r0 (const u64 32)))
    (let tid1 (shr r1 (const u64 32)))
    (let tid2 (shr r2 (const u64 32)))
    (let tid3 (shr r3 (const u64 32)))
    (assert_true (gt tid0 (const u64 1)))
    (assert_true (gt tid1 (const u64 1)))
    (assert_true (gt tid2 (const u64 1)))
    (assert_true (gt tid3 (const u64 1)))
    (assert_true (ne tid0 tid1))
    (assert_true (ne tid0 tid2))
    (assert_true (ne tid0 tid3))
    (assert_true (ne tid1 tid2))
    (assert_true (ne tid1 tid3))
    (assert_true (ne tid2 tid3))
    (assert_eq_u64 (band r0 (const u64 4294967295)) jobs)
    (assert_eq_u64 (band r1 (const u64 4294967295)) jobs)
    (assert_eq_u64 (band r2 (const u64 4294967295)) jobs)
    (assert_eq_u64 (band r3 (const u64 4294967295)) jobs)
    (bytes.free cfg0)
    (bytes.free cfg1)
    (bytes.free cfg2)
    (bytes.free cfg3)
    ; Accept and drain all loopback connections from the worker loops.
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (assert_true (call add_fd loop listener (call event_read) (const u64 1)))
    (let total_conns (const u64 0))
    (let total_bytes (const u64 0))
    (let tries (const u64 0))
    (while (and (lt total_conns (const u64 16)) (lt tries (const u64 400))) (do
      (let p (call poll loop (const i64 5)))
      (if (gt (call ready_count loop) (const i64 0))
        (do
          (let draining (const bool true))
          (while draining (do
            (let afd (call accept listener))
            (if (lt afd (const i64 0))
              (do (set draining (const bool false)))
              (do
                (let more (const bool true))
                (while more (do
                  (let chunk (call recv afd (const u64 256)))
                  (if (call is_empty chunk)
                    (do (set more (const bool false)))
                    (do (set total_bytes (add total_bytes (call length chunk)))))))
                (call close afd)
                (set total_conns (add total_conns (const u64 1))))))))
        (do))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 total_conns (const u64 16))
    (assert_eq_u64 total_bytes (const u64 256))
    (let removed (call remove_fd loop listener))
    (call loop_free loop)
    (call close listener)
    (return (const unit)))

  (fn case_multi_listener_workers
    (params) (ret unit) (effects io alloc task abort)
    (let l0 (call listen_v4 "127.0.0.1" (const u32 0) (const u32 64)))
    (assert_true (gt l0 (const i64 0)))
    (let l1 (call listen_v4 "127.0.0.1" (const u32 0) (const u32 64)))
    (assert_true (gt l1 (const i64 0)))
    (let p0i (call local_port l0))
    (let p1i (call local_port l1))
    (assert_true (gt p0i (const i64 0)))
    (assert_true (gt p1i (const i64 0)))
    (assert_false (eq p0i p1i))
    (let per (const u64 4))
    (let ntotal (mul per (const u64 2)))
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let cfds (bytes.new (mul ntotal (const u64 8))))
    (assert_true (gt cfds (const i64 0)))
    (let sl_cfds (bytes.set_len cfds (mul ntotal (const u64 8))))
    (let ci (const u64 0))
    (while (lt ci ntotal) (do
      (let fd_c (call socket_v4))
      (assert_true (gt fd_c (const i64 0)))
      (let sf (bytes.store_u64_le cfds (mul ci (const u64 8))
                                     (cast wrap u64 fd_c)))
      (let port_i (select (lt ci per) p0i p1i))
      (let op_c (call submit_connect loop fd_c "127.0.0.1"
                      (cast wrap u32 port_i)
                      (add (const u64 1000) ci) (const i64 5000)))
      (assert_true (gt op_c (const i64 0)))
      (set ci (add ci (const u64 1)))))
    (let tries (const u64 0))
    (while (and (lt (call completion_count loop) ntotal)
                (lt tries (const u64 4000))) (do
      (let p_conn (call poll loop (const i64 5)))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 (call completion_count loop) ntotal)
    (let ei (const u64 0))
    (while (lt ei ntotal) (do
      (assert_eq_i64 (call completion_error loop ei) (const i64 0))
      (assert_eq_u32 (call completion_kind loop ei) (call kind_connect))
      (set ei (add ei (const u64 1)))))
    (let cleared (call clear_completions loop))
    (let payload "multi-listener!")
    (let plen (cast wrap i64 (call length payload)))
    (let pi (const u64 0))
    (while (lt pi ntotal) (do
      (let fdu_p (bytes.load_u64_le cfds (mul pi (const u64 8))
                                   (const u64 0)))
      (let fd_p (cast wrap i64 fdu_p))
      (assert_eq_i64 (call send fd_p payload) plen)
      (set pi (add pi (const u64 1)))))
    (let cfg0 (bytes.new (const u64 32)))
    (let cfg1 (bytes.new (const u64 32)))
    (assert_true (gt cfg0 (const i64 0)))
    (assert_true (gt cfg1 (const i64 0)))
    (let sl_c0 (bytes.set_len cfg0 (const u64 32)))
    (let sl_c1 (bytes.set_len cfg1 (const u64 32)))
    (let s00 (bytes.store_u64_le cfg0 (const u64 0) (cast wrap u64 l0)))
    (let s01 (bytes.store_u64_le cfg0 (const u64 8) per))
    (let s10 (bytes.store_u64_le cfg1 (const u64 0) (cast wrap u64 l1)))
    (let s11 (bytes.store_u64_le cfg1 (const u64 8) per))
    (let h0 (call spawn_io_alloc (fnref worker_listener_accept)
                  (cast wrap u64 cfg0)))
    (let h1 (call spawn_io_alloc (fnref worker_listener_accept)
                  (cast wrap u64 cfg1)))
    (assert_true (gt h0 (const i64 0)))
    (assert_true (gt h1 (const i64 0)))
    (let r0 (call join h0))
    (let r1 (call join h1))
    (let tid0 (shr r0 (const u64 32)))
    (let tid1 (shr r1 (const u64 32)))
    (let a0 (band r0 (const u64 4294967295)))
    (let a1 (band r1 (const u64 4294967295)))
    (assert_true (gt tid0 (const u64 1)))
    (assert_true (gt tid1 (const u64 1)))
    (assert_true (ne tid0 tid1))
    (assert_eq_u64 a0 per)
    (assert_eq_u64 a1 per)
    (bytes.free cfg0)
    (bytes.free cfg1)
    ; Read echoed payloads back on the client sockets.
    (let ri (const u64 0))
    (while (lt ri ntotal) (do
      (let fdu_a (bytes.load_u64_le cfds (mul ri (const u64 8))
                                   (const u64 0)))
      (let fd_a (cast wrap i64 fdu_a))
      (assert_true (call add_fd loop fd_a (call event_read)
                         (add (const u64 200) ri)))
      (set ri (add ri (const u64 1)))))
    (let target (sub (shl (const u64 1) ntotal) (const u64 1)))
    (let seen (const u64 0))
    (let tries2 (const u64 0))
    (while (and (ne seen target) (lt tries2 (const u64 2000))) (do
      (let p_echo (call poll loop (const i64 5)))
      (let rc (call ready_count loop))
      (let idx (const u64 0))
      (while (lt idx (cast wrap u64 rc)) (do
        (let tok (call ready_token loop idx))
        (if (and (ge tok (const u64 200))
                 (lt tok (add (const u64 200) ntotal)))
          (do
            (let ci2 (sub tok (const u64 200)))
            (let bit (shl (const u64 1) ci2))
            (if (eq (band seen bit) (const u64 0))
              (do
                (let fdu_r (bytes.load_u64_le cfds
                              (mul ci2 (const u64 8)) (const u64 0)))
                (let fd_r (cast wrap i64 fdu_r))
                (let got (call recv fd_r (const u64 64)))
                (assert_eq_string got payload)
                (let rf (call remove_fd loop fd_r))
                (call close fd_r)
                (set seen (bor seen bit)))
              (do)))
          (do))
        (set idx (add idx (const u64 1)))))
      (set tries2 (add tries2 (const u64 1)))))
    (assert_eq_u64 seen target)
    (bytes.free cfds)
    (call loop_free loop)
    (call close l0)
    (call close l1)
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc task abort)
    (call case_multi_listener_basic)
    (call case_worker_helpers)
    (call case_cross_thread_post)
    (call case_cross_thread_wakeup)
    (call case_cross_thread_cancel_stop)
    (call case_graceful_shutdown)
    (call case_multi_worker_loopback)
    (call case_multi_listener_workers)
    (call println_string "anio net advanced smoke ok")
    (return (const u32 0))))
'''
    source = source.replace("@ANIO@", anio)
    source = source.replace("@ANIO_TCP@", anio_tcp)
    source = source.replace("@OP_TCP@", op_tcp)
    source = source.replace("@WORKER@", worker)
    return source.replace("(assert_", "(call assert_")


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path in (ANIO, ANIO_TCP, ANIO_OP_TCP, ANIO_WORKER):
        if not path.exists():
            fail(f"anio module missing at {path}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )

    with tempfile.TemporaryDirectory(prefix="anio-net-advanced-") as td:
        src = Path(td) / "anio_net_advanced_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )
        check_clean("interpreter", interp)
        if b"anio net advanced smoke ok" not in interp.stdout:
            fail("interpreter output missing marker",
                 interp.stdout + interp.stderr)

        exe = Path(td) / "anio_net_advanced_smoke"
        build = subprocess.run(
            [str(ANLANG), "build", str(src), "-o", str(exe)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("native build", build)
        if not exe.exists():
            fail("native build did not produce executable")

        native = subprocess.run(
            [str(exe)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )
        check_clean("native run", native)
        if b"anio net advanced smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)

    print("anio net advanced smoke ok (interpreter + native)")


if __name__ == "__main__":
    main()
