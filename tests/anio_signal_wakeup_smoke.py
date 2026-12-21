#!/usr/bin/env python3
"""Smoke-test anio cross-thread wakeup/post and POSIX signal integration.

Covers:
  - thread-safe loop_post/loop_post_cancel/loop_post_stop/loop_wake on epoll
    and (when available) io_uring, including burst posts beyond the 128-entry
    ready cap and spurious eventfd wakeups;
  - multi-thread post stress with four workers per round, cross-thread timer
    wakeup that preserves the pending timer, and stop/cancel races;
  - POSIX self-pipe signal watches (SIGINT/SIGTERM/SIGUSR1): op-model
    completion (kind 4120), signal ready events (event_signal = 16),
    callbacks via anio.signal.dispatch, cancellation before/after raise,
    `loop_shutdown` cancellation and idempotent close;
  - interpreter (`anlangc run`) and native (`anlangc build`) parity, plus an
    optional native AddressSanitizer/LeakSanitizer pass.

Non-Linux platforms and hosts where io_uring is unavailable are reported with
an explicit SKIP marker instead of being faked.

Run from the repository root:
    python3 tests/anio_signal_wakeup_smoke.py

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
ANIO_SIGNAL = REPO / "src" / "anio_signal.anl"
ANIO_URING = REPO / "src" / "anio_uring.anl"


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


def make_source(part="all"):
    anio = str(ANIO)
    anio_signal = str(ANIO_SIGNAL)
    anio_uring = str(ANIO_URING)
    source = f'''(anl 1
  (module anio_signal_wakeup_smoke)
  (import "{anio}"
    (only loop_new loop_new_with_backend loop_free loop_backend
          loop_wake loop_stop loop_stopped loop_shutdown
          loop_post loop_post_cancel loop_post_stop
          poll ready_count ready_token ready_events ready_result ready_op
          timer_start timer_stop timer_count
          op_begin op_cancel op_state op_kind op_token op_aux
          op_pending_count completion_count completion_op completion_token
          completion_kind completion_result completion_error clear_completions
          event_read event_write event_error event_timer event_signal
          signal_kind signal_start signal_stop signal_count))
  (import "{anio_signal}"
    (only (kind sig_kind) (event_signal sig_event)
          (sig_int sig_sig_int) (sig_term sig_sig_term) (sig_usr1 sig_sig_usr1)
          (start sig_start) (stop sig_stop) (cancel sig_cancel)
          (count sig_count) (dispatch sig_dispatch)))
  (import "{anio_uring}" (only (available uring_available)))
  (import "std/process.anl" (only raise_signal signal_ignore signal_default))
  (import "std/thread.anl" (only spawn_io_alloc join))
  (import "std/time.anl" (only monotonic_ns sleep_ms))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32))
  (import "std/string.anl" (only println_string))
  (import "std/io.anl" (only println_i64 println_u64))

  ; --- worker entry points (static fnref + u64 arg) ---

  (fn worker_posts
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let cfg (cast wrap i64 arg))
    (let wloop (cast wrap i64 (bytes.load_u64_le cfg (const u64 0) (const u64 0))))
    (let base (bytes.load_u64_le cfg (const u64 8) (const u64 0)))
    (let count (bytes.load_u64_le cfg (const u64 16) (const u64 0)))
    (let ev (cast wrap u32 (bytes.load_u64_le cfg (const u64 24) (const u64 0))))
    (let wok (const u64 0))
    (let wi (const u64 0))
    (while (lt wi count) (do
      (if (call loop_post wloop (add base wi) ev)
        (do (set wok (add wok (const u64 1))))
        (do))
      (set wi (add wi (const u64 1)))))
    (return wok))

  (fn worker_wake_only
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let wloop (cast wrap i64 arg))
    (call sleep_ms (const u64 25))
    (call loop_wake wloop)
    (return (const u64 1)))

  (fn worker_wake_post
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let wloop (cast wrap i64 arg))
    (call sleep_ms (const u64 25))
    (call loop_wake wloop)
    (if (call loop_post wloop (const u64 4242) (call event_read))
      (do (return (const u64 1)))
      (do))
    (return (const u64 0)))

  (fn worker_cancel_stop
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let cfg (cast wrap i64 arg))
    (let wloop (cast wrap i64 (bytes.load_u64_le cfg (const u64 0) (const u64 0))))
    (let wop (cast wrap i64 (bytes.load_u64_le cfg (const u64 8) (const u64 0))))
    (call sleep_ms (const u64 20))
    (let c1 (call loop_post_cancel wloop wop))
    (let c2 (call loop_post_stop wloop))
    (return (select (and c1 c2) (const u64 2) (const u64 0))))

  (fn worker_stop_posts
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let cfg (cast wrap i64 arg))
    (let wloop (cast wrap i64 (bytes.load_u64_le cfg (const u64 0) (const u64 0))))
    (let base (bytes.load_u64_le cfg (const u64 8) (const u64 0)))
    (let count (bytes.load_u64_le cfg (const u64 16) (const u64 0)))
    (let wok (const u64 0))
    (let wi (const u64 0))
    (while (lt wi count) (do
      (if (call loop_post wloop (add base wi) (call event_read))
        (do (set wok (add wok (const u64 1))))
        (do))
      (set wi (add wi (const u64 1)))))
    (return wok))

  (fn worker_raise
    (params (arg u64)) (ret u64) (effects io alloc task)
    (let cfg (cast wrap i64 arg))
    (let wsig (cast wrap i64 (bytes.load_u64_le cfg (const u64 0) (const u64 0))))
    (call sleep_ms (const u64 20))
    (if (call raise_signal wsig)
      (do (return (const u64 1)))
      (do))
    (return (const u64 0)))

  (fn cb_record
    (params (sig i64) (ctx u64))
    (ret unit) (effects io alloc task abort)
    (let h (cast wrap i64 ctx))
    (let n (bytes.load_u64_le h (const u64 0) (const u64 0)))
    (let w1 (bytes.store_u64_le h (const u64 0) (add n (const u64 1))))
    (let off (add (const u64 8) (mul n (const u64 8))))
    (let w2 (bytes.store_u64_le h off (cast wrap u64 sig)))
    (return (const unit)))

  ; --- helpers ---

  (fn make_cfg3
    (params (a u64) (b u64) (c u64)) (ret i64) (effects io alloc abort)
    (let h (bytes.new (const u64 64)))
    (assert_true (gt h (const i64 0)))
    (let sl (bytes.set_len h (const u64 64)))
    (assert_true sl)
    (let s1 (bytes.store_u64_le h (const u64 0) a))
    (let s2 (bytes.store_u64_le h (const u64 8) b))
    (let s3 (bytes.store_u64_le h (const u64 16) c))
    (let s4 (bytes.store_u64_le h (const u64 24) (const u64 1)))
    (return h))

  (fn make_cb_buf
    (params) (ret i64) (effects io alloc abort)
    (let h (bytes.new (const u64 256)))
    (assert_true (gt h (const i64 0)))
    (let sl (bytes.set_len h (const u64 256)))
    (assert_true sl)
    (let z (bytes.store_u64_le h (const u64 0) (const u64 0)))
    (return h))

  (fn cb_count
    (params (h i64)) (ret u64) (effects io alloc)
    (return (bytes.load_u64_le h (const u64 0) (const u64 0))))

  (fn cb_sig
    (params (h i64) (idx u64)) (ret i64) (effects io alloc)
    (return (cast wrap i64
      (bytes.load_u64_le h (add (const u64 8) (mul idx (const u64 8)))
                          (const u64 0)))))

  ; --- shared cases (run on epoll and io_uring loops) ---

  (fn case_post_basic
    (params (loop i64)) (ret unit) (effects io alloc task abort)
    (assert_true (gt loop (const i64 0)))
    (assert_false (call loop_post loop (const u64 0) (const u32 1)))
    (assert_false (call loop_post loop (const u64 7) (const u32 0)))
    (assert_false (call loop_post_cancel loop (const i64 0)))
    (assert_false (call loop_post (const i64 0) (const u64 1) (const u32 1)))
    (assert_false (call loop_post_stop (const i64 0)))
    ; Spurious wakeups must not report events or stop the loop.
    (call loop_wake loop)
    (call loop_wake loop)
    (call loop_wake loop)
    (let p0 (call poll loop (const i64 100)))
    (assert_eq_i64 p0 (const i64 0))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (assert_false (call loop_stopped loop))
    ; One posted event is delivered with its token and event mask.
    (assert_true (call loop_post loop (const u64 42) (call event_read)))
    (let p1 (call poll loop (const i64 1000)))
    (assert_eq_i64 p1 (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (const u64 42))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (call event_read))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    ; Burst beyond the 128-entry ready cap must be preserved across polls.
    (let bi (const u64 0))
    (let posted (const u64 0))
    (while (lt bi (const u64 140)) (do
      (if (call loop_post loop (add (const u64 1000) bi) (call event_read))
        (do (set posted (add posted (const u64 1))))
        (do))
      (set bi (add bi (const u64 1)))))
    (assert_eq_u64 posted (const u64 140))
    (let seen (const u64 0))
    (let rounds (const u64 0))
    (while (and (lt seen (const u64 140)) (lt rounds (const u64 50))) (do
      (let pr (call poll loop (const i64 100)))
      (let rc (call ready_count loop))
      (let ri (const u64 0))
      (while (lt ri (cast wrap u64 rc)) (do
        (assert_eq_u64 (call ready_token loop ri)
                       (add (const u64 1000) seen))
        (assert_eq_u32 (call ready_events loop ri) (call event_read))
        (set seen (add seen (const u64 1)))
        (set ri (add ri (const u64 1)))))
      (set rounds (add rounds (const u64 1)))))
    (assert_eq_u64 seen (const u64 140))
    (assert_eq_i64 (call poll loop (const i64 20)) (const i64 0)))

  (fn case_post_stress
    (params (loop i64) (rounds u64)) (ret unit) (effects io alloc task abort)
    (let round (const u64 0))
    (while (lt round rounds) (do
      (let rnum (add round (const u64 1)))
      (let round_base (mul (add round (const u64 1)) (const u64 10000)))
      (let mark (bytes.new (const u64 1024)))
      (assert_true (gt mark (const i64 0)))
      (let sl (bytes.set_len mark (const u64 1024)))
      (assert_true sl)
      (let h0 (call make_cfg3 (cast wrap u64 loop) round_base (const u64 32)))
      (let h1 (call make_cfg3 (cast wrap u64 loop)
                (add round_base (const u64 32)) (const u64 32)))
      (let h2 (call make_cfg3 (cast wrap u64 loop)
                (add round_base (const u64 64)) (const u64 32)))
      (let h3 (call make_cfg3 (cast wrap u64 loop)
                (add round_base (const u64 96)) (const u64 32)))
      (let s0 (bytes.store_u64_le h0 (const u64 24) (const u64 1)))
      (let s1 (bytes.store_u64_le h1 (const u64 24) (const u64 2)))
      (let s2 (bytes.store_u64_le h2 (const u64 24) (const u64 3)))
      (let s3 (bytes.store_u64_le h3 (const u64 24) (const u64 4)))
      (let th0 (call spawn_io_alloc (fnref worker_posts) (cast wrap u64 h0)))
      (let th1 (call spawn_io_alloc (fnref worker_posts) (cast wrap u64 h1)))
      (let th2 (call spawn_io_alloc (fnref worker_posts) (cast wrap u64 h2)))
      (let th3 (call spawn_io_alloc (fnref worker_posts) (cast wrap u64 h3)))
      (assert_true (gt th0 (const i64 0)))
      (assert_true (gt th1 (const i64 0)))
      (assert_true (gt th2 (const i64 0)))
      (assert_true (gt th3 (const i64 0)))
      (let seen (const u64 0))
      (let tries (const u64 0))
      (while (and (lt seen (const u64 128)) (lt tries (const u64 4000))) (do
        (let pr (call poll loop (const i64 5)))
        (let rc (call ready_count loop))
        (let ri (const u64 0))
        (while (lt ri (cast wrap u64 rc)) (do
          (let tok (call ready_token loop ri))
          (assert_true (ge tok round_base))
          (assert_true (lt tok (add round_base (const u64 128))))
          (let off (sub tok round_base))
          (let widx (match (div off (const u64 32)) (ok wv) wv (err) (const u64 0)))
          (let woff (match (rem off (const u64 32)) (ok wrv) wrv (err) (const u64 0)))
          (assert_eq_u32 (call ready_events loop ri)
                         (cast wrap u32 (add widx (const u64 1))))
          (let moff (mul off (const u64 8)))
          (let prev (bytes.load_u64_le mark moff (const u64 0)))
          (assert_eq_u64 prev (const u64 0))
          (let mset (bytes.store_u64_le mark moff (const u64 1)))
          (assert_true mset)
          (set seen (add seen (const u64 1)))
          (assert_true (lt woff (const u64 32))
            )
          (set ri (add ri (const u64 1)))))
        (set tries (add tries (const u64 1)))))
      (assert_eq_u64 seen (const u64 128))
      (let r0 (call join th0))
      (let r1 (call join th1))
      (let r2 (call join th2))
      (let r3 (call join th3))
      (assert_eq_u64 r0 (const u64 32))
      (assert_eq_u64 r1 (const u64 32))
      (assert_eq_u64 r2 (const u64 32))
      (assert_eq_u64 r3 (const u64 32))
      (bytes.free h0)
      (bytes.free h1)
      (bytes.free h2)
      (bytes.free h3)
      (bytes.free mark)
      (set round (add round (const u64 1))))))

  (fn case_cross_thread_wake
    (params (loop i64)) (ret unit) (effects io alloc task abort)
    ; A cross-thread loop_wake alone must interrupt poll early without
    ; producing ready events or stopping the loop.
    (let t0 (call monotonic_ns))
    (let h (call spawn_io_alloc (fnref worker_wake_only) (cast wrap u64 loop)))
    (assert_true (gt h (const i64 0)))
    (let p (call poll loop (const i64 6000)))
    (assert_eq_i64 p (const i64 0))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (assert_false (call loop_stopped loop))
    (assert_eq_u64 (call join h) (const u64 1))
    (let t1 (call monotonic_ns))
    (assert_true (lt (sub t1 t0) (const u64 3500000000))))

  (fn case_cross_thread_timer
    (params (loop i64)) (ret unit) (effects io alloc task abort)
    ; Use a 1200 ms timer so the interpreter's per-poll io_uring setup cost
    ; cannot race the 25 ms worker wakeup before the timer deadline.
    (let tid (call timer_start loop (const u64 1200) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (let t0 (call monotonic_ns))
    (let h (call spawn_io_alloc (fnref worker_wake_post) (cast wrap u64 loop)))
    (assert_true (gt h (const i64 0)))
    ; The worker signals the eventfd and then posts a ready event; either
    ; wakeup may return from poll first, so poll until the posted token is
    ; observed while asserting the pending timer does not fire early.
    (let got_post (const bool false))
    (let tries1 (const u64 0))
    (while (and (not got_post) (lt tries1 (const u64 16))) (do
      (let p1 (call poll loop (const i64 2000)))
      (let rc1 (call ready_count loop))
      (let ri1 (const u64 0))
      (while (lt ri1 (cast wrap u64 rc1)) (do
        (let tok1 (call ready_token loop ri1))
        (if (eq tok1 (const u64 4242))
          (do
            (set got_post (const bool true))
            (assert_eq_u32 (call ready_events loop ri1) (call event_read)))
          (do
            (assert_true (ne tok1 (cast wrap u64 tid)))))
        (set ri1 (add ri1 (const u64 1)))))
      (set tries1 (add tries1 (const u64 1)))))
    (assert_true got_post)
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (assert_false (call loop_stopped loop))
    (let jr (call join h))
    (assert_eq_u64 jr (const u64 1))
    (let got_timer (const bool false))
    (let tries2 (const u64 0))
    (while (and (not got_timer) (lt tries2 (const u64 16))) (do
      (let p2 (call poll loop (const i64 2000)))
      (let rc2 (call ready_count loop))
      (let ri2 (const u64 0))
      (while (lt ri2 (cast wrap u64 rc2)) (do
        (let tok2 (call ready_token loop ri2))
        (if (eq tok2 (cast wrap u64 tid))
          (do
            (set got_timer (const bool true))
            (assert_eq_u32 (call ready_events loop ri2) (call event_timer)))
          (do))
        (set ri2 (add ri2 (const u64 1)))))
      (set tries2 (add tries2 (const u64 1)))))
    (assert_true got_timer)
    (let t2 (call monotonic_ns))
    (assert_true (ge (sub t2 t0) (const u64 1000000000)))
    (assert_eq_i64 (call timer_count loop) (const i64 0)))

  (fn case_cancel_stop
    (params (loop i64)) (ret unit) (effects io alloc task abort)
    (let op (call op_begin loop (const u32 99) (const u64 555) (const i64 0)))
    (assert_true (gt op (const i64 0)))
    (let cfg (bytes.new (const u64 32)))
    (assert_true (gt cfg (const i64 0)))
    (let sl (bytes.set_len cfg (const u64 32)))
    (assert_true sl)
    (let s1 (bytes.store_u64_le cfg (const u64 0) (cast wrap u64 loop)))
    (let s2 (bytes.store_u64_le cfg (const u64 8) (cast wrap u64 op)))
    (let h (call spawn_io_alloc (fnref worker_cancel_stop) (cast wrap u64 cfg)))
    (assert_true (gt h (const i64 0)))
    ; Cancel and stop are separate pipe records; poll until the loop thread
    ; observes the stop record even if the first wakeup only read cancel.
    (let p (const i64 0))
    (let tries (const u64 0))
    (while (and (not (call loop_stopped loop)) (lt tries (const u64 16))) (do
      (set p (call poll loop (const i64 3000)))
      (assert_eq_i64 p (const i64 0))
      (set tries (add tries (const u64 1)))))
    (assert_true (call loop_stopped loop))
    (assert_eq_u32 (call op_state loop op) (const u32 3))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u64 (call join h) (const u64 2))
    (assert_false (call loop_post loop (const u64 1) (call event_read)))
    (assert_false (call loop_post_cancel loop op))
    (assert_false (call loop_post_stop loop))
    (bytes.free cfg))

  (fn case_shutdown_idempotent
    (params) (ret unit) (effects io alloc task abort)
    (let loop (call loop_new_with_backend (const u32 1)))
    (assert_true (gt loop (const i64 0)))
    (let op (call op_begin loop (const u32 77) (const u64 444) (const i64 0)))
    (assert_true (gt op (const i64 0)))
    (let tid (call timer_start loop (const u64 5000) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (assert_eq_u64 (call loop_shutdown loop) (const u64 1))
    (assert_true (call loop_stopped loop))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call loop_shutdown loop) (const u64 0))
    (let pz (call poll loop (const i64 0)))
    (assert_eq_i64 pz (const i64 0))
    (call loop_free loop)
    (call loop_free loop)
    (assert_eq_u64 (call loop_shutdown loop) (const u64 0))
    (assert_false (call loop_post loop (const u64 1) (call event_read)))
    (assert_eq_i64 (call timer_start loop (const u64 10) (const u64 0))
                   (const i64 0)))

  (fn case_stop_race_posts
    (params) (ret unit) (effects io alloc task abort)
    (let loop (call loop_new_with_backend (const u32 1)))
    (assert_true (gt loop (const i64 0)))
    (let cfg (bytes.new (const u64 32)))
    (assert_true (gt cfg (const i64 0)))
    (let sl (bytes.set_len cfg (const u64 32)))
    (assert_true sl)
    (let s1 (bytes.store_u64_le cfg (const u64 0) (cast wrap u64 loop)))
    (let s2 (bytes.store_u64_le cfg (const u64 8) (const u64 9000)))
    (let s3 (bytes.store_u64_le cfg (const u64 16) (const u64 128)))
    (let h1 (call spawn_io_alloc (fnref worker_stop_posts) (cast wrap u64 cfg)))
    (let h2 (call spawn_io_alloc (fnref worker_stop_posts) (cast wrap u64 cfg)))
    (assert_true (gt h1 (const i64 0)))
    (assert_true (gt h2 (const i64 0)))
    ; Request stop while producers may still be posting (native race). The
    ; stop request shares the bounded post pipe with ready events, so poll
    ; until the loop thread observes it (up to the ready cap per poll).
    (let stopped_req (call loop_post_stop loop))
    (let r1 (call join h1))
    (let r2 (call join h2))
    (let tries (const u64 0))
    (while (and (not (call loop_stopped loop)) (lt tries (const u64 16))) (do
      (let pi (call poll loop (const i64 100)))
      (set tries (add tries (const u64 1)))))
    (assert_true (call loop_stopped loop))
    (let p (call poll loop (const i64 0)))
    (assert_eq_i64 p (const i64 0))
    (assert_true (le r1 (const u64 128)))
    (assert_true (le r2 (const u64 128)))
    (assert_false (call loop_post loop (const u64 1) (call event_read)))
    (bytes.free cfg)
    (call loop_free loop)
    (call loop_free loop))

  ; --- signal cases ---

  (fn signal_ignore_all
    (params) (ret unit) (effects io alloc)
    (let i0 (call signal_ignore (call sig_sig_int)))
    (let i1 (call signal_ignore (call sig_sig_term)))
    (let i2 (call signal_ignore (call sig_sig_usr1))))

  (fn signal_default_all
    (params) (ret unit) (effects io alloc)
    (let d0 (call signal_default (call sig_sig_int)))
    (let d1 (call signal_default (call sig_sig_term)))
    (let d2 (call signal_default (call sig_sig_usr1))))

  (fn find_signal_ready
    (params (loop i64)) (ret u64) (effects io alloc)
    (let rc (call ready_count loop))
    (let i (const u64 0))
    (let found (const u64 0))
    (while (lt i (cast wrap u64 rc)) (do
      (let ev (call ready_events loop i))
      (if (ne (band ev (call sig_event)) (const u32 0))
        (do (set found (add found (const u64 1))))
        (do (const unit)))
      (set i (add i (const u64 1)))))
    (return found))

  (fn case_signal_basic
    (params (loop i64) (sig i64))
    (ret unit) (effects io alloc task abort)
    (let ig (call signal_ignore sig))
    (assert_true ig)
    (assert_eq_u32 (call sig_kind) (const u32 4120))
    (assert_eq_u32 (call sig_event) (const u32 16))
    (assert_eq_u32 (call event_signal) (const u32 16))
    (assert_eq_i64 (call signal_start loop (const i64 0) (const u64 1) (const u64 0))
                   (const i64 0))
    (assert_eq_i64 (call signal_start loop (const i64 65) (const u64 1) (const u64 0))
                   (const i64 0))
    (assert_eq_i64 (call signal_start loop (const i64 9) (const u64 1) (const u64 0))
                   (const i64 0))
    (let cb (call make_cb_buf))
    (let ctx (cast wrap u64 cb))
    (let w (call signal_start loop sig (const u64 111) ctx))
    (assert_true (gt w (const i64 0)))
    (assert_eq_u32 (call op_state loop w) (const u32 1))
    (assert_eq_u32 (call op_kind loop w) (call signal_kind))
    (assert_eq_u64 (call op_token loop w) (const u64 111))
    (assert_eq_u64 (call op_aux loop w (const u64 0)) (cast wrap u64 sig))
    (assert_eq_u64 (call op_aux loop w (const u64 1)) ctx)
    (assert_eq_u64 (call signal_count loop) (const u64 1))
    (let r (call raise_signal sig))
    (assert_true r)
    (let p (call poll loop (const i64 1000)))
    (assert_true (gt p (const i64 0)))
    (assert_eq_u64 (call signal_count loop) (const u64 0))
    (assert_eq_u64 (call find_signal_ready loop) (const u64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 w))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (call event_signal))
    (assert_eq_i64 (call ready_result loop (const u64 0)) sig)
    (assert_eq_i64 (call ready_op loop (const u64 0)) w)
    (assert_eq_u64 (call completion_count loop) (const u64 1))
    (assert_eq_i64 (call completion_op loop (const u64 0)) w)
    (assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 111))
    (assert_eq_u32 (call completion_kind loop (const u64 0)) (call signal_kind))
    (assert_eq_i64 (call completion_result loop (const u64 0)) sig)
    (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (assert_eq_u64 (call clear_completions loop) (const u64 1))
    (assert_eq_u32 (call op_state loop w) (const u32 2))
    (let ncb (call sig_dispatch loop (fnref cb_record)))
    (assert_eq_u64 ncb (const u64 1))
    (assert_eq_u64 (call cb_count cb) (const u64 1))
    (assert_eq_i64 (call cb_sig cb (const u64 0)) sig)
    (assert_false (call sig_stop loop w))
    (assert_false (call signal_stop loop (const i64 0)))
    (bytes.free cb))

  (fn case_signal_multi_cancel
    (params (loop i64))
    (ret unit) (effects io alloc task abort)
    (let b1 (call make_cb_buf))
    (let b2 (call make_cb_buf))
    (let b3 (call make_cb_buf))
    (let b4 (call make_cb_buf))
    (let w1 (call signal_start loop (call sig_sig_int) (const u64 201) (cast wrap u64 b1)))
    (let w2 (call signal_start loop (call sig_sig_term) (const u64 202) (cast wrap u64 b2)))
    (let w3 (call signal_start loop (call sig_sig_usr1) (const u64 203) (cast wrap u64 b3)))
    (let w4 (call signal_start loop (call sig_sig_usr1) (const u64 204) (cast wrap u64 b4)))
    (assert_true (gt w1 (const i64 0)))
    (assert_true (gt w2 (const i64 0)))
    (assert_true (gt w3 (const i64 0)))
    (assert_true (gt w4 (const i64 0)))
    (assert_eq_u64 (call sig_count loop) (const u64 4))
    (assert_true (call sig_cancel loop w4))
    (assert_false (call sig_stop loop w4))
    (assert_eq_u32 (call op_state loop w4) (const u32 3))
    (assert_eq_u64 (call sig_count loop) (const u64 3))
    ; stop/cancel on a non-signal op must be rejected.
    (let plain (call op_begin loop (const u32 5) (const u64 9) (const i64 0)))
    (assert_false (call sig_stop loop plain))
    (assert_true (call op_cancel loop plain))
    (let r1 (call raise_signal (call sig_sig_int)))
    (let r2 (call raise_signal (call sig_sig_term)))
    (let r3 (call raise_signal (call sig_sig_usr1)))
    (assert_true r1)
    (assert_true r2)
    (assert_true r3)
    (let p (call poll loop (const i64 1000)))
    (assert_true (gt p (const i64 0)))
    (assert_eq_u64 (call find_signal_ready loop) (const u64 3))
    (assert_eq_u64 (call sig_count loop) (const u64 0))
    (assert_eq_u32 (call op_state loop w1) (const u32 2))
    (assert_eq_u32 (call op_state loop w2) (const u32 2))
    (assert_eq_u32 (call op_state loop w3) (const u32 2))
    (assert_eq_u64 (call completion_count loop) (const u64 3))
    (let ck (const u64 0))
    (let ok_results (const bool true))
    (while (lt ck (const u64 3)) (do
      (if (ne (call completion_kind loop ck) (call signal_kind))
        (do (set ok_results (const bool false)))
        (do))
      (if (ne (call completion_error loop ck) (const i64 0))
        (do (set ok_results (const bool false)))
        (do))
      (let cr (call completion_result loop ck))
      (if (and (ne cr (call sig_sig_int))
               (and (ne cr (call sig_sig_term))
                    (ne cr (call sig_sig_usr1))))
        (do (set ok_results (const bool false)))
        (do))
      (set ck (add ck (const u64 1)))))
    (assert_true ok_results)
    (let cclr (call clear_completions loop))
    (assert_eq_u64 cclr (const u64 3))
    (let dn (call sig_dispatch loop (fnref cb_record)))
    (assert_eq_u64 dn (const u64 3))
    (assert_eq_u64 (call cb_count b1) (const u64 1))
    (assert_eq_u64 (call cb_count b2) (const u64 1))
    (assert_eq_u64 (call cb_count b3) (const u64 1))
    (assert_eq_u64 (call cb_count b4) (const u64 0))
    (assert_eq_i64 (call cb_sig b1 (const u64 0)) (call sig_sig_int))
    (assert_eq_i64 (call cb_sig b2 (const u64 0)) (call sig_sig_term))
    (assert_eq_i64 (call cb_sig b3 (const u64 0)) (call sig_sig_usr1))
    ; Raise-then-cancel: the byte is already in the self-pipe but cancellation
    ; must suppress completion/callback for the canceled watch.
    (let w5 (call signal_start loop (call sig_sig_usr1) (const u64 205) (const u64 0)))
    (assert_true (gt w5 (const i64 0)))
    (let r5 (call raise_signal (call sig_sig_usr1)))
    (assert_true r5)
    (assert_true (call sig_cancel loop w5))
    (let p5 (call poll loop (const i64 100)))
    (assert_eq_i64 p5 (const i64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_u64 (call sig_count loop) (const u64 0))
    (assert_eq_u32 (call op_state loop w5) (const u32 3))
    ; Cancel-before-raise: handler is removed and the signal stays ignored.
    (let w6 (call signal_start loop (call sig_sig_usr1) (const u64 206) (const u64 0)))
    (assert_true (gt w6 (const i64 0)))
    (assert_true (call sig_stop loop w6))
    (assert_eq_u64 (call sig_count loop) (const u64 0))
    (let r6 (call raise_signal (call sig_sig_usr1)))
    (assert_true r6)
    (let p6 (call poll loop (const i64 50)))
    (assert_eq_i64 p6 (const i64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (bytes.free b1)
    (bytes.free b2)
    (bytes.free b3)
    (bytes.free b4))

  (fn case_signal_shutdown
    (params (loop i64) (sig i64))
    (ret unit) (effects io alloc task abort)
    (let ig (call signal_ignore sig))
    (assert_true ig)
    (let w (call signal_start loop sig (const u64 301) (const u64 0)))
    (assert_true (gt w (const i64 0)))
    (assert_eq_u64 (call sig_count loop) (const u64 1))
    (assert_eq_u64 (call loop_shutdown loop) (const u64 1))
    (assert_true (call loop_stopped loop))
    (assert_eq_u64 (call sig_count loop) (const u64 0))
    (assert_eq_u32 (call op_state loop w) (const u32 3))
    ; Handler is removed on shutdown; process remains alive because sig was
    ; set to SIG_IGN before the watch was installed.
    (let rr (call raise_signal sig))
    (assert_true rr)
    (let p (call poll loop (const i64 0)))
    (assert_eq_i64 p (const i64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_false (call sig_stop loop w))
    (call loop_free loop)
    (call loop_free loop)
    (assert_eq_i64 (call signal_start loop sig (const u64 1) (const u64 0))
                   (const i64 0))
    (assert_eq_u64 (call sig_count loop) (const u64 0))
    (assert_eq_u64 (call loop_shutdown loop) (const u64 0))
    (assert_false (call loop_post loop (const u64 1) (call event_read)))
    (let d (call signal_default sig))
    (assert_true d))

  (fn run_backend_suite
    (params (backend u32) (rounds u64) (do_signal bool))
    (ret unit) (effects io alloc task abort)
    (let loop (call loop_new_with_backend backend))
    (assert_true (gt loop (const i64 0)))
    (assert_eq_u32 (call loop_backend loop) backend)
    (call case_post_basic loop)
    (call case_post_stress loop rounds)
    (call case_cross_thread_wake loop)
    (call case_cross_thread_timer loop)
    (call case_cancel_stop loop)
    (call loop_free loop)
    (call loop_free loop)
    (if do_signal
      (do
        (let sl (call loop_new_with_backend backend))
        (assert_true (gt sl (const i64 0)))
        (assert_eq_u32 (call loop_backend sl) backend)
        (call case_signal_basic sl (call sig_sig_int))
        (call case_signal_multi_cancel sl)
        (call loop_free sl)
        (call loop_free sl)
        (let sl2 (call loop_new_with_backend backend))
        (assert_true (gt sl2 (const i64 0)))
        (let sh (call sig_start sl2 (call sig_sig_usr1) (const u64 777) (const u64 0)))
        (assert_true (gt sh (const i64 0)))
        (let ra (call raise_signal (call sig_sig_usr1)))
        (assert_true ra)
        (let pb (call poll sl2 (const i64 1000)))
        (assert_true (gt pb (const i64 0)))
        (call loop_free sl2)
        (call loop_free sl2)
        (let sl3 (call loop_new_with_backend backend))
        (assert_true (gt sl3 (const i64 0)))
        (call case_signal_shutdown sl3 (call sig_sig_term)))
      (do (const unit))))

  (fn main (params) (ret u32) (effects io alloc task abort)
    (call signal_ignore_all)
__MAIN_SUITES__
    (call signal_default_all)
    (call println_string "anio signal wakeup smoke ok")
    (return (const u32 0))))
'''
    epoll_suite = """    (call run_backend_suite (const u32 1) (const u64 1) (const bool true))
    (call case_shutdown_idempotent)
    (call case_stop_race_posts)"""
    uring_suite = """    (if (call uring_available)
      (do
        (let ul (call loop_new_with_backend (const u32 3)))
        (assert_true (gt ul (const i64 0)))
        (let ub (call loop_backend ul))
        (call loop_free ul)
        (if (eq ub (const u32 3))
          (do
            (call run_backend_suite (const u32 3) (const u64 1) (const bool true))
            (call println_string "anio signal wakeup: io_uring parity ok"))
          (do (call println_string "anio signal wakeup: SKIP io_uring unavailable"))))
      (do (call println_string "anio signal wakeup: SKIP io_uring unavailable")))"""
    if part == "epoll":
        suites = epoll_suite
    elif part == "uring":
        suites = uring_suite
    else:
        suites = epoll_suite + "\n" + uring_suite
    return source.replace("__MAIN_SUITES__", suites).replace(
        "(assert_", "(call assert_")


def main():
    if sys.platform != "linux":
        print(f"SKIP anio signal/wakeup smoke: platform {sys.platform} lacks "
              "POSIX epoll/eventfd/self-pipe primitives")
        return
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path in (ANIO, ANIO_SIGNAL, ANIO_URING):
        if not path.exists():
            fail(f"anio module missing at {path}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )

    with tempfile.TemporaryDirectory(prefix="anio-signal-wakeup-") as td:
        # The interpreter has a fixed 1,000,000-step budget; run the epoll
        # suite and the io_uring suite in separate interpreter processes so
        # both backends still execute in full without exceeding that budget.
        # Native runs (below) execute the combined source in one process.
        for part in ("epoll", "uring"):
            psrc = Path(td) / f"anio_signal_wakeup_smoke_{part}.anl"
            psrc.write_text(make_source(part), encoding="utf-8")
            interp = subprocess.run(
                [str(ANLANG), "run", str(psrc)],
                cwd=str(REPO),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=180,
            )
            check_clean(f"interpreter {part}", interp)
            if b"anio signal wakeup smoke ok" not in interp.stdout:
                fail(f"interpreter {part} output missing marker",
                     interp.stdout + interp.stderr)
            if part == "uring" and b"SKIP io_uring" in interp.stdout:
                print("interpreter: SKIP io_uring unavailable")

        src = Path(td) / "anio_signal_wakeup_smoke.anl"
        src.write_text(make_source("all"), encoding="utf-8")
        exe = Path(td) / "anio_signal_wakeup_smoke"
        build = subprocess.run(
            [str(ANLANG), "build", str(src), "-o", str(exe)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=180,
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
            timeout=180,
        )
        check_clean("native run", native)
        if b"anio signal wakeup smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)
        if b"SKIP io_uring" in native.stdout:
            print("native: SKIP io_uring unavailable")

        libasan = next((p for p in [
            "/usr/lib/x86_64-linux-gnu/libasan.so.8",
            "/usr/lib/x86_64-linux-gnu/libasan.so.6",
        ] if Path(p).exists()), None)
        if libasan:
            san_env = env.copy()
            san_env["LD_PRELOAD"] = libasan
            san_env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
            san = subprocess.run(
                [str(exe)],
                cwd=str(REPO),
                env=san_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=240,
            )
            check_clean("native asan run", san)
            check_no_sanitizer("native asan run", san)
            if b"anio signal wakeup smoke ok" not in san.stdout:
                fail("asan output missing marker", san.stdout + san.stderr)
        else:
            print("SKIP native ASan/LSan pass: libasan not found")

    print("anio signal wakeup smoke ok (interpreter + native)")


if __name__ == "__main__":
    main()
