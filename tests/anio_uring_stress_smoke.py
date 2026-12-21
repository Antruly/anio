#!/usr/bin/env python3
"""Stress and robustness smoke-test for the pure-AnLang io_uring backend.

Runs a generated AnLang program in interpreter (`anlangc run`) and native
(`anlangc build`) modes, plus an AddressSanitizer/LeakSanitizer native pass
when `libasan` is available. Both Linux loop backends (epoll id 1 and io_uring
id 3) are exercised for:

- high-frequency op begin/finish/cancel reuse and op-slot growth
- deadline expiry batches
- cancellation/deadline dead-letter reclaim (io_uring)
- timer storm (one-shot and repeating) and timer cancellation
- fd register/unregister cycles with late poll dead-lettering
- loop create/destroy cycles and stale-handle rejection
- resource/count invariants (pending requests, dead letters, harvested CQEs,
  cancels, loop timeouts) and a /proc/self/fd leak check
- invalid fd, duplicate cancel/finish, closed-fd completion and ring-full
  EAGAIN followed by recovery
- explicit ANIO_IO_URING_DISABLE=1 fallback/skip in a separate process

Profiles:
  parity  same reduced workload in interpreter and native; outputs compared
  full    high-count native-only workload (the AnLang interpreter enforces a
          fixed 1,000,000 evaluation-step budget, so full-size counts are
          native-only, matching the bench policy in docs/BENCHMARKS.md)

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
ANIO_PIPE = REPO / "src" / "anio_pipe.anl"

CASES = ("epoll", "uring", "saturation", "fallback")

PARITY_MARKERS = {
    "epoll": (
        b"case=epoll", b"profile=parity",
        b"op_reuse ok", b"op_batch ok",
        b"deadline ok", b"reject_paths ok",
        b"timer_storm ok", b"fd_register ok",
        b"loop_cycles ok", b"epoll backend ok", b"fd leak check ok",
    ),
    "uring": (
        b"case=uring", b"profile=parity",
    ),
    "saturation": (
        b"case=saturation", b"profile=parity",
        b"fd leak check ok",
    ),
    "fallback": (
        b"case=fallback", b"profile=parity",
        b"SKIP io_uring unavailable errno",
        b"fallback loop=epoll requested=3 errno=38 ok",
        b"fallback submit enosys ok",
        b"fallback epoll workload ok",
        b"fd leak check ok",
    ),
}

FULL_MARKERS = {
    "epoll": (
        b"case=epoll", b"profile=full",
        b"op_reuse ok", b"op_batch ok",
        b"deadline ok", b"reject_paths ok",
        b"timer_storm ok", b"fd_register ok",
        b"loop_cycles ok", b"epoll backend ok", b"fd leak check ok",
    ),
    "uring": (
        b"case=uring", b"profile=full",
    ),
    "saturation": (
        b"case=saturation", b"profile=full",
        b"fd leak check ok",
    ),
    "fallback": (
        b"case=fallback", b"profile=full",
        b"SKIP io_uring unavailable errno",
        b"fallback loop=epoll requested=3 errno=38 ok",
        b"fallback submit enosys ok",
        b"fallback epoll workload ok",
        b"fd leak check ok",
    ),
}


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
    anio_pipe = str(ANIO_PIPE)
    source = f'''(anl 1
  (module anio_uring_stress)
  (import "{anio}"
    (only loop_new loop_new_with_backend loop_free loop_backend
          loop_fallback_error loop_provider_requested
          timer_start timer_stop timer_count poll
          ready_count ready_token ready_events ready_result ready_error ready_op
          add_fd remove_fd event_read event_write event_error event_timer
          op_begin op_finish op_cancel op_state op_token op_kind
          op_result op_error
          op_pending_count completion_count completion_op completion_token
          completion_kind completion_result completion_error clear_completions
          err_timeout
          submit_read submit_write submit_poll submit_close submit_timeout
          submit_recv submit_send
          io_uring_probe io_uring_probe_raw io_uring_cq_harvested
          io_uring_dead_letters io_uring_pending_requests io_uring_cancels
          io_uring_loop_timeouts))
  (import "{anio_uring}"
    (only (probe uring_probe) (probe_raw uring_probe_raw)
          (available uring_available)
          (loop_new_io_uring uring_loop_new)
          (submit_timeout uring_submit_timeout)
          (dead_letters uring_dead_letters)
          (cq_harvested uring_cq_harvested)
          (pending_requests uring_pending_requests)
          (cancels uring_cancels)
          (loop_timeouts uring_loop_timeouts)))
  (import "{anio_pipe}"
    (only (create pipe_create) (read_fd pipe_read_fd) (write_fd pipe_write_fd)
          (read pipe_read) (write pipe_write) (close_pair pipe_close_pair)
          (close pipe_close)))
  (import "std/os.anl"
    (only (errno os_errno)
          (io_uring_init os_ring_init)
          (io_uring_prep_poll os_ring_prep_poll)
          (io_uring_submit os_ring_submit)
          (io_uring_peek os_ring_peek)
          (io_uring_destroy os_ring_destroy)
          (io_uring_user_data os_ring_user_data)))
  (import "std/errno.anl" (only eagain ebadf einval enosys))
  (import "std/env.anl" (only (get env_get) (set env_set)))
  (import "std/fs.anl" (only list_dir))
  (import "std/string.anl" (only println_string line_count))
  (import "std/io.anl" (only println_i64 println_u64))
  (import "std/testing.anl" (only assert_true assert_false
                                   assert_eq_i64 assert_eq_u64 assert_eq_u32))

  (fn is_full (params) (ret bool) (effects io alloc)
    (return (str.eq (call env_get "ANIO_STRESS_PROFILE") "full")))

  (fn count_fds (params) (ret u64) (effects io alloc)
    (return (call line_count (call list_dir "/proc/self/fd"))))

  ; --- operation model pressure -------------------------------------------
  (fn scen_op_reuse
    (params (backend u32) (full bool)) (ret unit) (effects io alloc abort)
    (let pairs (select full (const u64 3000) (const u64 20)))
    (let loop (call loop_new_with_backend backend))
    (assert_true (gt loop (const i64 0)))
    (assert_eq_u32 (call loop_backend loop) backend)
    (let i (const u64 0))
    (let last_id (const i64 0))
    (let op_f (const i64 0))
    (let op_c (const i64 0))
    (while (lt i pairs) (do
      (set op_f (call op_begin loop (const u32 11)
                    (add (mul i (const u64 2)) (const u64 1)) (const i64 0)))
      (assert_true (gt op_f last_id))
      (set last_id op_f)
      (assert_eq_u32 (call op_state loop op_f) (const u32 1))
      (assert_eq_u64 (call op_token loop op_f)
                     (add (mul i (const u64 2)) (const u64 1)))
      (assert_eq_u32 (call op_kind loop op_f) (const u32 11))
      (assert_eq_u64 (call op_pending_count loop) (const u64 1))
      (assert_true (call op_finish loop op_f (cast wrap i64 i) (const i64 7)))
      (assert_eq_u32 (call op_state loop op_f) (const u32 2))
      (assert_eq_i64 (call op_result loop op_f) (cast wrap i64 i))
      (assert_eq_i64 (call op_error loop op_f) (const i64 7))
      (assert_eq_u64 (call op_pending_count loop) (const u64 0))
      (assert_eq_u64 (call completion_count loop) (const u64 1))
      (assert_eq_i64 (call completion_op loop (const u64 0)) op_f)
      (assert_eq_u64 (call completion_token loop (const u64 0))
                     (add (mul i (const u64 2)) (const u64 1)))
      (assert_eq_u32 (call completion_kind loop (const u64 0)) (const u32 11))
      (assert_eq_i64 (call completion_result loop (const u64 0))
                     (cast wrap i64 i))
      (assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 7))
      (assert_eq_u64 (call clear_completions loop) (const u64 1))
      (assert_eq_u64 (call clear_completions loop) (const u64 0))
      (assert_false (call op_finish loop op_f (const i64 0) (const i64 0)))
      (assert_false (call op_cancel loop op_f))
      (set op_c (call op_begin loop (const u32 12)
                    (add (mul i (const u64 2)) (const u64 2)) (const i64 0)))
      (assert_true (gt op_c last_id))
      (set last_id op_c)
      (assert_eq_u64 (call op_pending_count loop) (const u64 1))
      (assert_true (call op_cancel loop op_c))
      (assert_eq_u32 (call op_state loop op_c) (const u32 3))
      (assert_eq_u64 (call op_pending_count loop) (const u64 0))
      (assert_eq_u64 (call completion_count loop) (const u64 0))
      (assert_false (call op_cancel loop op_c))
      (assert_false (call op_finish loop op_c (const i64 0) (const i64 0)))
      (set i (add i (const u64 1)))))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (call loop_free loop)
    (call println_string "op_reuse ok")
    (return (const unit)))

  (fn scen_op_batch
    (params (backend u32) (full bool)) (ret unit) (effects io alloc abort)
    (let batch (select full (const u64 130) (const u64 66)))
    (let loop (call loop_new_with_backend backend))
    (assert_true (gt loop (const i64 0)))
    (let ids (bytes.new (const u64 2048)))
    (assert_true (gt ids (const i64 0)))
    (let sl (bytes.set_len ids (const u64 2048)))
    (assert_true sl)
    (let i (const u64 0))
    (let op (const i64 0))
    (while (lt i batch) (do
      (set op (call op_begin loop (const u32 20) (add i (const u64 1))
                  (const i64 0)))
      (assert_true (gt op (const i64 0)))
      (let st (bytes.store_u64_le ids (mul i (const u64 8))
                  (cast wrap u64 op)))
      (assert_true st)
      (set i (add i (const u64 1)))))
    (assert_eq_u64 (call op_pending_count loop) batch)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    ;; Finish even slots and cancel odd slots while the grown table is full.
    (set i (const u64 0))
    (while (lt i batch) (do
      (let oid (cast wrap i64
                   (bytes.load_u64_le ids (mul i (const u64 8)) (const u64 0))))
      (if (eq (band i (const u64 1)) (const u64 0))
        (do
          (assert_true (call op_finish loop oid (cast wrap i64 i) (const i64 0)))
          (assert_false (call op_finish loop oid (const i64 0) (const i64 0))))
        (do
          (assert_true (call op_cancel loop oid))
          (assert_false (call op_cancel loop oid))))
      (set i (add i (const u64 1)))))
    (let finished (shr (add batch (const u64 1)) (const u64 1)))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) finished)
    ;; Completion records are in finish (even-index) order.
    (set i (const u64 0))
    (while (lt i finished) (do
      (let expect_idx (mul i (const u64 2)))
      (let expect_op (cast wrap i64
                        (bytes.load_u64_le ids (mul expect_idx (const u64 8))
                                             (const u64 0))))
      (assert_eq_i64 (call completion_op loop i) expect_op)
      (assert_eq_i64 (call completion_result loop i) (cast wrap i64 expect_idx))
      (assert_eq_i64 (call completion_error loop i) (const i64 0))
      (set i (add i (const u64 1)))))
    (assert_eq_u64 (call clear_completions loop) finished)
    (bytes.free ids)
    (call loop_free loop)
    (call println_string "op_batch ok")
    (return (const unit)))

  (fn scen_deadline
    (params (backend u32) (full bool)) (ret unit) (effects io alloc abort)
    (let rounds (select full (const u64 5) (const u64 1)))
    (let batch (select full (const u64 80) (const u64 8)))
    (let loop (call loop_new_with_backend backend))
    (assert_true (gt loop (const i64 0)))
    (let ids (bytes.new (const u64 1024)))
    (assert_true (gt ids (const i64 0)))
    (let sl (bytes.set_len ids (const u64 1024)))
    (assert_true sl)
    (let r (const u64 0))
    (while (lt r rounds) (do
      (let j (const u64 0))
      (let op (const i64 0))
      (while (lt j batch) (do
        (set op (call op_begin loop (const u32 300)
                    (add (mul r (const u64 1000)) j) (const i64 5)))
        (assert_true (gt op (const i64 0)))
        (let st2 (bytes.store_u64_le ids (mul j (const u64 8))
                    (cast wrap u64 op)))
        (assert_true st2)
        (set j (add j (const u64 1)))))
      (assert_eq_u64 (call op_pending_count loop) batch)
      (let tries (const u64 0))
      (while (and (gt (call op_pending_count loop) (const u64 0))
                  (lt tries (const u64 200))) (do
        (let pr (call poll loop (const i64 10)))
        (set tries (add tries (const u64 1)))))
      (assert_eq_u64 (call op_pending_count loop) (const u64 0))
      (assert_eq_u64 (call completion_count loop) batch)
      (let k (const u64 0))
      (while (lt k batch) (do
        (let oid (cast wrap i64
                     (bytes.load_u64_le ids (mul k (const u64 8)) (const u64 0))))
        (assert_eq_i64 (call completion_op loop k) oid)
        (assert_eq_i64 (call completion_result loop k) (const i64 0))
        (assert_eq_i64 (call completion_error loop k) (call err_timeout))
        (assert_eq_u32 (call op_state loop oid) (const u32 2))
        (assert_eq_i64 (call op_result loop oid) (const i64 0))
        (assert_eq_i64 (call op_error loop oid) (call err_timeout))
        (set k (add k (const u64 1)))))
      (assert_eq_u64 (call clear_completions loop) batch)
      (set r (add r (const u64 1)))))
    (bytes.free ids)
    (call loop_free loop)
    (call println_string "deadline ok")
    (return (const unit)))

  (fn scen_reject_paths
    (params (backend u32)) (ret unit) (effects io alloc abort)
    (let loop (call loop_new_with_backend backend))
    (assert_true (gt loop (const i64 0)))
    (assert_false (call op_finish loop (const i64 -1) (const i64 0) (const i64 0)))
    (assert_false (call op_cancel loop (const i64 0)))
    (assert_eq_u32 (call op_state loop (const i64 987654321)) (const u32 0))
    (assert_eq_i64 (call op_begin loop (const u32 1) (const u64 1)
                      (const i64 -1)) (const i64 -1))
    (assert_eq_i64 (call op_begin loop (const u32 1) (const u64 1)
                      (const i64 99999999999999)) (const i64 -1))
    (assert_false (call add_fd loop (const i64 -1) (call event_read) (const u64 1)))
    (assert_false (call add_fd loop (const i64 1) (call event_read) (const u64 0)))
    (assert_false (call add_fd loop (const i64 1) (const u32 0) (const u64 1)))
    (assert_false (call remove_fd loop (const i64 -1)))
    (assert_false (call remove_fd loop (const i64 987654)))
    (if (eq backend (const u32 1))
      (do
        (assert_eq_i64 (call submit_read loop (const i64 0) (const i64 0)
                          (const u64 1) (const u64 0) (const u64 1)
                          (const i64 0)) (const i64 -1))
        (assert_true (eq (call os_errno) (call enosys)))
        (assert_eq_i64 (call submit_timeout loop (const u64 1) (const u64 1))
                       (const i64 -1))
        (assert_true (eq (call os_errno) (call enosys)))
        (assert_eq_u64 (call uring_dead_letters loop) (const u64 0))
        (assert_eq_u64 (call uring_cq_harvested loop) (const u64 0))
        (assert_eq_u64 (call uring_pending_requests loop) (const u64 0))
        (assert_eq_u64 (call uring_cancels loop) (const u64 0))
        (assert_eq_u64 (call uring_loop_timeouts loop) (const u64 0)))
      (do
        (assert_eq_i64 (call submit_read loop (const i64 -1) (const i64 0)
                          (const u64 1) (const u64 0) (const u64 1)
                          (const i64 0)) (const i64 -1))
        (assert_true (eq (call os_errno) (call ebadf)))
        (assert_eq_i64 (call submit_write loop (const i64 -1) (const i64 0)
                          (const u64 1) (const u64 0) (const u64 1)
                          (const i64 0)) (const i64 -1))
        (assert_true (eq (call os_errno) (call ebadf)))
        (assert_eq_i64 (call submit_close loop (const i64 -1) (const u64 1)
                          (const i64 0)) (const i64 -1))
        (assert_true (eq (call os_errno) (call ebadf)))
        (assert_eq_i64 (call submit_poll loop (const i64 -1) (const u32 1)
                          (const u64 1) (const i64 0)) (const i64 -1))
        (assert_true (eq (call os_errno) (call einval)))
        (assert_eq_i64 (call submit_recv loop (const i64 -1) (const u64 16)
                          (const u64 1) (const i64 0)) (const i64 -1))
        (assert_true (eq (call os_errno) (call ebadf)))
        (assert_eq_i64 (call submit_send loop (const i64 -1) "x"
                          (const u64 1) (const i64 0)) (const i64 -1))
        (assert_true (eq (call os_errno) (call ebadf)))
        ;; A closed positive fd reaches the kernel and completes with -1/EBADF.
        (let pair (call pipe_create))
        (assert_true (gt pair (const i64 0)))
        (let bad_r (call pipe_read_fd pair))
        (let bad_w (call pipe_write_fd pair))
        (call pipe_close bad_r)
        (let buf (bytes.new (const u64 32)))
        (assert_true (gt buf (const i64 0)))
        (let bsl (bytes.set_len buf (const u64 32)))
        (assert_true bsl)
        (let bad_op (call submit_read loop bad_r buf (const u64 16)
                        (const u64 18446744073709551615) (const u64 44)
                        (const i64 0)))
        (assert_true (gt bad_op (const i64 0)))
        (let tries (const u64 0))
        (while (and (eq (call op_state loop bad_op) (const u32 1))
                    (lt tries (const u64 100))) (do
          (let pr (call poll loop (const i64 5)))
          (set tries (add tries (const u64 1)))))
        (assert_eq_u32 (call op_state loop bad_op) (const u32 2))
        (assert_eq_u64 (call completion_count loop) (const u64 1))
        (assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
        (assert_eq_i64 (call completion_error loop (const u64 0)) (call ebadf))
        (assert_eq_u64 (call clear_completions loop) (const u64 1))
        (assert_eq_u64 (call uring_pending_requests loop) (const u64 0))
        (bytes.free buf)
        (call pipe_close bad_w)
        (assert_eq_u64 (call uring_dead_letters loop) (const u64 0))))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (call loop_free loop)
    (call println_string "reject_paths ok")
    (return (const unit)))

  ; --- timer storm ---------------------------------------------------------
  (fn scen_timer_storm
    (params (backend u32) (full bool)) (ret unit) (effects io alloc abort)
    (let count (select full (const u64 2000) (const u64 20)))
    (let loop (call loop_new_with_backend backend))
    (assert_true (gt loop (const i64 0)))
    (let i (const u64 0))
    (let stopped (const u64 0))
    (let tid (const i64 0))
    (while (lt i count) (do
      (set tid (call timer_start loop (const u64 0) (const u64 0)))
      (assert_true (gt tid (const i64 0)))
      (if (eq (band i (const u64 7)) (const u64 0))
        (do
          (assert_true (call timer_stop loop tid))
          (set stopped (add stopped (const u64 1))))
        (do))
      (set i (add i (const u64 1)))))
    (let expected (sub count stopped))
    (assert_eq_i64 (call timer_count loop) (cast wrap i64 expected))
    (let fired (const u64 0))
    (let tries (const u64 0))
    (while (and (lt fired expected) (lt tries (const u64 400))) (do
      (let pr (call poll loop (const i64 0)))
      (let rc (call ready_count loop))
      (assert_eq_i64 pr rc)
      (assert_true (le rc (const i64 128)))
      (let j (const u64 0))
      (while (lt j (cast wrap u64 rc)) (do
        (assert_true (gt (call ready_token loop j) (const u64 0)))
        (assert_eq_u32 (call ready_events loop j) (call event_timer))
        (assert_eq_i64 (call ready_result loop j) (const i64 0))
        (assert_eq_i64 (call ready_error loop j) (const i64 0))
        (assert_eq_i64 (call ready_op loop j) (const i64 0))
        (set j (add j (const u64 1)))))
      (set fired (add fired (cast wrap u64 rc)))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 fired expected)
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    ;; Repeating timer storm: observe at least two firings each, then stop.
    (let rcount (select full (const u64 64) (const u64 4)))
    (let rids (bytes.new (const u64 1024)))
    (assert_true (gt rids (const i64 0)))
    (let rsl (bytes.set_len rids (const u64 1024)))
    (assert_true rsl)
    (set i (const u64 0))
    (while (lt i rcount) (do
      (let rtid (call timer_start loop (const u64 1) (const u64 1)))
      (assert_true (gt rtid (const i64 0)))
      (let st (bytes.store_u64_le rids (mul i (const u64 8))
                  (cast wrap u64 rtid)))
      (assert_true st)
      (set i (add i (const u64 1)))))
    (let seen (const u64 0))
    (set tries (const u64 0))
    (while (and (lt seen (mul rcount (const u64 2)))
                (lt tries (const u64 400))) (do
      (let pr2 (call poll loop (const i64 10)))
      (let rc2 (call ready_count loop))
      (assert_true (ge pr2 (const i64 0)))
      (assert_true (le rc2 (const i64 128)))
      (let j2 (const u64 0))
      (while (lt j2 (cast wrap u64 rc2)) (do
        (assert_true (gt (call ready_token loop j2) (const u64 0)))
        (assert_eq_u32 (call ready_events loop j2) (call event_timer))
        (set j2 (add j2 (const u64 1)))))
      (set seen (add seen (cast wrap u64 rc2)))
      (set tries (add tries (const u64 1)))))
    (assert_true (ge seen (mul rcount (const u64 2))))
    (set i (const u64 0))
    (while (lt i rcount) (do
      (let rtid2 (cast wrap i64
                     (bytes.load_u64_le rids (mul i (const u64 8)) (const u64 0))))
      (assert_true (call timer_stop loop rtid2))
      (set i (add i (const u64 1)))))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (bytes.free rids)
    (call loop_free loop)
    (call println_string "timer_storm ok")
    (return (const unit)))

  ; --- fd register/unregister reuse ---------------------------------------
  (fn scen_fd_register
    (params (backend u32) (full bool)) (ret unit) (effects io alloc abort)
    (let cycles (select full (const u64 1000)
                            (select (eq backend (const u32 3))
                                    (const u64 2) (const u64 8))))
    (let loop (call loop_new_with_backend backend))
    (assert_true (gt loop (const i64 0)))
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let dead0 (call uring_dead_letters loop))
    (let cq0 (call uring_cq_harvested loop))
    (let i (const u64 0))
    (while (lt i cycles) (do
      (let tok (add i (const u64 1)))
      (assert_eq_i64 (call pipe_write wfd "z") (const i64 1))
      (assert_true (call add_fd loop rfd (call event_read) tok))
      (assert_false (call add_fd loop rfd (call event_read)
                       (add tok (const u64 100000))))
      (let ready (const bool false))
      (let tries (const u64 0))
      (while (and (not ready) (lt tries (const u64 20))) (do
        (let pr (call poll loop (const i64 0)))
        (let rc (call ready_count loop))
        (let j (const u64 0))
        (while (lt j (cast wrap u64 rc)) (do
          (if (eq (call ready_token loop j) tok)
            (do
              (assert_true
                (ne (band (call ready_events loop j) (call event_read))
                    (const u32 0)))
              (assert_eq_i64 (call ready_result loop j) (const i64 0))
              (assert_eq_i64 (call ready_error loop j) (const i64 0))
              (assert_eq_i64 (call ready_op loop j) (const i64 0))
              (set ready (const bool true)))
            (do))
          (set j (add j (const u64 1)))))
        (set tries (add tries (const u64 1)))))
      (assert_true ready)
      (let dead_b (call uring_dead_letters loop))
      (assert_true (call remove_fd loop rfd))
      (assert_false (call remove_fd loop rfd))
      ;; Reap the re-armed poll SQE (io_uring dead-letter after remove).
      (let p2 (call poll loop (const i64 0)))
      (let tries2 (const u64 0))
      (while (and (eq backend (const u32 3))
                  (and (eq (call uring_dead_letters loop) dead_b)
                       (lt tries2 (const u64 20)))) (do
        (let p3 (call poll loop (const i64 0)))
        (set tries2 (add tries2 (const u64 1)))))
      (if (eq backend (const u32 3))
        (do (assert_eq_u64 (call uring_dead_letters loop)
                           (add dead_b (const u64 1))))
        (do))
      (let data (call pipe_read rfd (const u64 64)))
      (assert_eq_u64 (str.len data) (const u64 1))
      (set i (add i (const u64 1)))))
    (if (eq backend (const u32 1))
      (do
        (assert_eq_u64 (call uring_dead_letters loop) (const u64 0))
        (assert_eq_u64 (call uring_cq_harvested loop) (const u64 0))
        (assert_eq_u64 (call uring_pending_requests loop) (const u64 0))
        (assert_eq_u64 (call uring_cancels loop) (const u64 0)))
      (do
        (assert_eq_u64 (sub (call uring_dead_letters loop) dead0) cycles)
        (assert_true (ge (sub (call uring_cq_harvested loop) cq0)
                         (mul cycles (const u64 2))))
        (assert_eq_u64 (call uring_pending_requests loop) (const u64 0))
        (assert_eq_u64 (call uring_cancels loop) (const u64 0))))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (call pipe_close_pair pair)
    (call loop_free loop)
    (call println_string "fd_register ok")
    (return (const unit)))

  ; --- loop create/destroy cycles -----------------------------------------
  (fn scen_loop_cycles
    (params (backend u32) (full bool)) (ret unit) (effects io alloc abort)
    (let cycles (select full (const u64 96)
                            (select (eq backend (const u32 3))
                                    (const u64 2) (const u64 4))))
    (let k (const u64 0))
    (while (lt k cycles) (do
      (let lp (call loop_new_with_backend backend))
      (assert_true (gt lp (const i64 0)))
      (assert_eq_u32 (call loop_backend lp) backend)
      (assert_eq_u32 (call loop_provider_requested lp) backend)
      (assert_eq_i64 (call loop_fallback_error lp) (const i64 0))
      (let tid (call timer_start lp (const u64 0) (const u64 0)))
      (assert_true (gt tid (const i64 0)))
      (assert_eq_i64 (call poll lp (const i64 0)) (const i64 1))
      (assert_eq_i64 (call ready_count lp) (const i64 1))
      (assert_eq_u64 (call ready_token lp (const u64 0)) (cast wrap u64 tid))
      (assert_eq_u32 (call ready_events lp (const u64 0)) (call event_timer))
      (assert_eq_i64 (call timer_count lp) (const i64 0))
      (let oid (call op_begin lp (const u32 5) (add k (const u64 1))
                  (const i64 0)))
      (assert_true (gt oid (const i64 0)))
      (assert_true (call op_finish lp oid (const i64 1) (const i64 0)))
      (assert_eq_u64 (call completion_count lp) (const u64 1))
      (assert_eq_u64 (call clear_completions lp) (const u64 1))
      (if (eq (band k (const u64 15)) (const u64 0))
        (do
          (if (eq backend (const u32 3))
            (do
              ;; Leave a queued and then submitted kernel timeout pending;
              ;; loop_free must destroy the ring and release all resources.
              (let to (call submit_timeout lp (const u64 60000)
                          (add k (const u64 2))))
              (assert_true (gt to (const i64 0)))
              (assert_eq_u64 (call uring_pending_requests lp) (const u64 1))
              (assert_eq_i64 (call poll lp (const i64 0)) (const i64 0)))
            (do
              (let far (call timer_start lp (const u64 60000) (const u64 0)))
              (assert_true (gt far (const i64 0)))
              (let pop (call op_begin lp (const u32 6) k (const i64 60000)))
              (assert_true (gt pop (const i64 0))))))
        (do))
      (call loop_free lp)
      (assert_eq_u32 (call loop_backend lp) (const u32 0))
      (assert_eq_i64 (call poll lp (const i64 0)) (const i64 0))
      (assert_eq_i64 (call timer_count lp) (const i64 0))
      (assert_eq_i64 (call op_begin lp (const u32 1) (const u64 1)
                        (const i64 0)) (const i64 -1))
      (assert_eq_u64 (call uring_dead_letters lp) (const u64 0))
      (assert_eq_u64 (call uring_pending_requests lp) (const u64 0))
      (set k (add k (const u64 1)))))
    (call loop_free (const i64 0))
    (call println_string "loop_cycles ok")
    (return (const unit)))

  ; --- io_uring dead-letter reclaim ---------------------------------------
  (fn scen_deadletter
    (params (full bool)) (ret unit) (effects io alloc abort)
    (let batches (select full (const u64 8) (const u64 1)))
    (let bsize (select full (const u64 24) (const u64 2)))
    (let lrounds (select full (const u64 4) (const u64 1)))
    (let lsize (select full (const u64 16) (const u64 2)))
    (let loop (call loop_new_with_backend (const u32 3)))
    (assert_true (gt loop (const i64 0)))
    (assert_eq_u32 (call loop_backend loop) (const u32 3))
    (let ids (bytes.new (const u64 512)))
    (assert_true (gt ids (const i64 0)))
    (let isl (bytes.set_len ids (const u64 512)))
    (assert_true isl)
    (let dead0 (call uring_dead_letters loop))
    (let cq0 (call uring_cq_harvested loop))
    (let cancel0 (call uring_cancels loop))
    (let lt0 (call uring_loop_timeouts loop))
    (let total_cancel (const u64 0))
    (let r (const u64 0))
    (while (lt r batches) (do
      (let j (const u64 0))
      (let op (const i64 0))
      (while (lt j bsize) (do
        (set op (call uring_submit_timeout loop (const u64 4)
                    (add (mul r (const u64 1000)) j)))
        (assert_true (gt op (const i64 0)))
        (let st (bytes.store_u64_le ids (mul j (const u64 8))
                    (cast wrap u64 op)))
        (assert_true st)
        (set j (add j (const u64 1)))))
      (assert_eq_u64 (call op_pending_count loop) bsize)
      (assert_eq_u64 (call uring_pending_requests loop) bsize)
      (set j (const u64 0))
      (while (lt j bsize) (do
        (let op2 (cast wrap i64
                     (bytes.load_u64_le ids (mul j (const u64 8)) (const u64 0))))
        (assert_true (call op_cancel loop op2))
        (assert_false (call op_cancel loop op2))
        (assert_eq_u32 (call op_state loop op2) (const u32 3))
        (set j (add j (const u64 1)))))
      (assert_eq_u64 (call op_pending_count loop) (const u64 0))
      (assert_eq_u64 (call completion_count loop) (const u64 0))
      (assert_eq_u64 (call uring_cancels loop)
                     (add cancel0 (add total_cancel bsize)))
      (let target (add dead0 (add total_cancel bsize)))
      (let tries (const u64 0))
      (while (and (lt (call uring_dead_letters loop) target)
                  (lt tries (const u64 200))) (do
        (let pr (call poll loop (const i64 5)))
        (set tries (add tries (const u64 1)))))
      (assert_eq_u64 (call uring_dead_letters loop) target)
      (assert_eq_u64 (call uring_pending_requests loop) (const u64 0))
      (assert_eq_u64 (call completion_count loop) (const u64 0))
      (assert_eq_u64 (call op_pending_count loop) (const u64 0))
      (set total_cancel (add total_cancel bsize))
      (set r (add r (const u64 1)))))
    ;; Deadline-expired zero-copy reads: late data CQEs are dead-lettered.
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let rbuf (bytes.new (const u64 64)))
    (assert_true (gt rbuf (const i64 0)))
    (let rsl (bytes.set_len rbuf (const u64 64)))
    (assert_true rsl)
    (let total_late (const u64 0))
    (let lr (const u64 0))
    (while (lt lr lrounds) (do
      (let j2 (const u64 0))
      (let rop (const i64 0))
      (while (lt j2 lsize) (do
        (set rop (call submit_read loop rfd rbuf (const u64 16)
                    (const u64 18446744073709551615)
                    (add lr (const u64 9000)) (const i64 4)))
        (assert_true (gt rop (const i64 0)))
        (set j2 (add j2 (const u64 1)))))
      (assert_eq_u64 (call uring_pending_requests loop) lsize)
      (let tries2 (const u64 0))
      (while (and (gt (call op_pending_count loop) (const u64 0))
                  (lt tries2 (const u64 200))) (do
        (let pr2 (call poll loop (const i64 10)))
        (set tries2 (add tries2 (const u64 1)))))
      (assert_eq_u64 (call op_pending_count loop) (const u64 0))
      (assert_eq_u64 (call completion_count loop) lsize)
      (assert_eq_u64 (call uring_pending_requests loop) lsize)
      (let k (const u64 0))
      (while (lt k lsize) (do
        (assert_eq_i64 (call completion_result loop k) (const i64 0))
        (assert_eq_i64 (call completion_error loop k) (call err_timeout))
        (set k (add k (const u64 1)))))
      (assert_eq_u64 (call clear_completions loop) lsize)
      (let wj (const u64 0))
      (while (lt wj lsize) (do
        (assert_eq_i64 (call pipe_write wfd "0123456789abcdef")
                       (const i64 16))
        (set wj (add wj (const u64 1)))))
      (let target2 (add dead0 (add total_cancel (add total_late lsize))))
      (let tries3 (const u64 0))
      (while (and (lt (call uring_dead_letters loop) target2)
                  (lt tries3 (const u64 200))) (do
        (let pr3 (call poll loop (const i64 5)))
        (set tries3 (add tries3 (const u64 1)))))
      (assert_eq_u64 (call uring_dead_letters loop) target2)
      (assert_eq_u64 (call uring_pending_requests loop) (const u64 0))
      (assert_eq_u64 (call completion_count loop) (const u64 0))
      (set total_late (add total_late lsize))
      (set lr (add lr (const u64 1)))))
    (assert_true (ge (call uring_cq_harvested loop)
                     (add cq0 (add total_cancel total_late))))
    (assert_true (ge (call uring_loop_timeouts loop) lt0))
    (assert_eq_u64 (call uring_pending_requests loop) (const u64 0))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (bytes.free rbuf)
    (call pipe_close_pair pair)
    (bytes.free ids)
    (call loop_free loop)
    (call println_string "deadletter ok")
    (return (const unit)))

  ; --- combined backend cases ---------------------------------------------
  (fn run_epoll_case
    (params (full bool)) (ret unit) (effects io alloc abort)
    (call scen_op_reuse (const u32 1) full)
    (call scen_op_batch (const u32 1) full)
    (call scen_deadline (const u32 1) full)
    (call scen_reject_paths (const u32 1))
    (call scen_timer_storm (const u32 1) full)
    (call scen_fd_register (const u32 1) full)
    (call scen_loop_cycles (const u32 1) full)
    (call println_string "epoll backend ok")
    (return (const unit)))

  (fn scen_uring_suite
    (params (full bool)) (ret unit) (effects io alloc abort)
    (call scen_op_reuse (const u32 3) full)
    (call scen_op_batch (const u32 3) full)
    (call scen_deadline (const u32 3) full)
    (call scen_reject_paths (const u32 3))
    (call scen_deadletter full)
    (call scen_timer_storm (const u32 3) full)
    (call scen_fd_register (const u32 3) full)
    (call scen_loop_cycles (const u32 3) full)
    (call println_string "uring backend ok")
    (return (const unit)))

  ; --- raw ring EAGAIN and recovery (both interpreter and native) ---------
  (fn scen_raw_ring_eagain
    (params) (ret unit) (effects io alloc abort)
    (let h (call os_ring_init (const u32 256)))
    (assert_true (gt h (const i64 0)))
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (let ok (const u64 0))
    (let failed (const bool false))
    (let k (const u64 0))
    (while (and (not failed) (lt k (const u64 200))) (do
      (let ud (call os_ring_prep_poll h rfd (const u32 1)))
      (if (ne ud (const u64 0))
        (do (set ok (add ok (const u64 1))))
        (do (set failed (const bool true))))
      (set k (add k (const u64 1)))))
    (assert_true failed)
    (assert_true (eq (call os_errno) (call eagain)))
    (assert_true (ge ok (const u64 1)))
    (assert_true (le ok (const u64 128)))
    (let wr (call pipe_write wfd "x"))
    (assert_eq_i64 wr (const i64 1))
    (let sub (call os_ring_submit h (const i64 1) (const i64 1000)))
    (assert_true (ge sub (const i64 0)))
    ;; Drain CQEs in snapshots; this releases the runtime request slots.
    (let reaped (const u64 0))
    (let rounds (const u64 0))
    (let n (const i64 0))
    (while (and (lt reaped ok) (lt rounds (const u64 8))) (do
      (set n (call os_ring_peek h (const u32 64)))
      (assert_true (ge n (const i64 0)))
      (set reaped (add reaped (cast wrap u64 n)))
      (set rounds (add rounds (const u64 1)))))
    (assert_eq_u64 reaped ok)
    (assert_eq_i64 (call os_ring_peek h (const u32 64)) (const i64 0))
    ;; Recovery: the ring accepts and completes a new poll op.
    (let ud2 (call os_ring_prep_poll h rfd (const u32 1)))
    (assert_true (gt ud2 (const u64 0)))
    (let sub2 (call os_ring_submit h (const i64 1) (const i64 1000)))
    (assert_true (ge sub2 (const i64 0)))
    (let n2 (call os_ring_peek h (const u32 64)))
    (assert_true (ge n2 (const i64 1)))
    (assert_eq_u64 (call os_ring_user_data h (const u64 0)) ud2)
    (let drained (call pipe_read rfd (const u64 64)))
    (assert_eq_u64 (str.len drained) (const u64 1))
    (call pipe_close_pair pair)
    (assert_true (call os_ring_destroy h))
    (call println_string "raw_ring_eagain ok")
    (return (const unit)))

  ; --- loop request-table saturates at EAGAIN then recovers ---------------
  (fn scen_loop_request_eagain
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new_with_backend (const u32 3)))
    (assert_true (gt loop (const i64 0)))
    (let ids (bytes.new (const u64 2048)))
    (assert_true (gt ids (const i64 0)))
    (let isl (bytes.set_len ids (const u64 2048)))
    (assert_true isl)
    (let ok (const u64 0))
    (let failed (const bool false))
    (let k (const u64 0))
    (while (and (not failed) (lt k (const u64 160))) (do
      (let op (call submit_timeout loop (const u64 30)
                  (add k (const u64 1))))
      (if (gt op (const i64 0))
        (do
          (let st (bytes.store_u64_le ids (mul ok (const u64 8))
                      (cast wrap u64 op)))
          (assert_true st)
          (set ok (add ok (const u64 1))))
        (do (set failed (const bool true))))
      (set k (add k (const u64 1)))))
    (assert_true failed)
    (assert_true (eq (call os_errno) (call eagain)))
    (assert_true (ge ok (const u64 64)))
    (assert_true (le ok (const u64 128)))
    (assert_eq_u64 (call op_pending_count loop) ok)
    (assert_eq_u64 (call uring_pending_requests loop) ok)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    ;; The failed submission rolled back its op id; cancel all live requests.
    (let c (const u64 0))
    (while (lt c ok) (do
      (let op2 (cast wrap i64
                   (bytes.load_u64_le ids (mul c (const u64 8)) (const u64 0))))
      (assert_true (call op_cancel loop op2))
      (set c (add c (const u64 1)))))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call uring_cancels loop) ok)
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (let tries (const u64 0))
    (while (and (lt (call uring_dead_letters loop) ok)
                (lt tries (const u64 300))) (do
      (let pr (call poll loop (const i64 5)))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 (call uring_dead_letters loop) ok)
    (assert_eq_u64 (call uring_pending_requests loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    (bytes.free ids)
    (call loop_free loop)
    (call println_string "loop_request_eagain ok")
    (return (const unit)))

  (fn scen_fd_table_eagain
    (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new_with_backend (const u32 3)))
    (assert_true (gt loop (const i64 0)))
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (assert_eq_i64 (call pipe_write wfd "y") (const i64 1))
    (let ok (const u64 0))
    (let failed (const bool false))
    (let k (const u64 0))
    (while (and (not failed) (lt k (const u64 160))) (do
      (if (call add_fd loop rfd (call event_read) (add k (const u64 1)))
        (do
          (if (call remove_fd loop rfd)
            (do (set ok (add ok (const u64 1))))
            (do (set failed (const bool true)))))
        (do (set failed (const bool true))))
      (set k (add k (const u64 1)))))
    (assert_true failed)
    (assert_true (eq (call os_errno) (call eagain)))
    (assert_true (ge ok (const u64 64)))
    (assert_eq_u64 (call uring_dead_letters loop) (const u64 0))
    (let tries (const u64 0))
    (while (and (lt (call uring_dead_letters loop) ok)
                (lt tries (const u64 100))) (do
      (let pr (call poll loop (const i64 0)))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 (call uring_dead_letters loop) ok)
    (assert_eq_u64 (call uring_pending_requests loop) (const u64 0))
    ;; Recovery: registration and readiness work again.
    (assert_true (call add_fd loop rfd (call event_read) (const u64 7777)))
    (let ready (const bool false))
    (let tries2 (const u64 0))
    (while (and (not ready) (lt tries2 (const u64 20))) (do
      (let pr2 (call poll loop (const i64 0)))
      (let rc (call ready_count loop))
      (if (gt rc (const i64 0))
        (do (set ready (const bool true)))
        (do))
      (set tries2 (add tries2 (const u64 1)))))
    (assert_true ready)
    (assert_true (call remove_fd loop rfd))
    (let pr3 (call poll loop (const i64 0)))
    (let drained (call pipe_read rfd (const u64 64)))
    (assert_eq_u64 (str.len drained) (const u64 1))
    (call pipe_close_pair pair)
    (call loop_free loop)
    (call println_string "fd_table_eagain ok")
    (return (const unit)))

  (fn run_saturation_case
    (params (full bool)) (ret unit) (effects io alloc abort)
    (let probe (call io_uring_probe))
    (if (eq probe (const i64 0))
      (do
        (call scen_raw_ring_eagain)
        (if full
          (do
            (call scen_loop_request_eagain)
            (call scen_fd_table_eagain)
            (println_string "saturation recovery ok"))
          (do
            (println_string "SKIP loop saturation parity profile"))))
      (do
        (println_string "SKIP io_uring unavailable errno")
        (println_i64 probe)))
    (return (const unit)))

  ; --- explicit ANIO_IO_URING_DISABLE=1 fallback/skip ---------------------
  (fn run_fallback_case
    (params (full bool)) (ret unit) (effects io alloc abort)
    (let probe (call io_uring_probe))
    (let probe2 (call uring_probe))
    (let rawp (call uring_probe_raw))
    (assert_eq_i64 probe (call enosys))
    (assert_eq_i64 probe2 (call enosys))
    (assert_eq_i64 rawp (call enosys))
    (assert_false (call uring_available))
    (call println_string "SKIP io_uring unavailable errno")
    (call println_i64 probe)
    ;; Requesting io_uring falls back to epoll with the recorded errno.
    (let lf (call loop_new_with_backend (const u32 3)))
    (assert_true (gt lf (const i64 0)))
    (assert_eq_u32 (call loop_backend lf) (const u32 1))
    (assert_eq_u32 (call loop_provider_requested lf) (const u32 3))
    (assert_eq_i64 (call loop_fallback_error lf) (call enosys))
    (call println_string "fallback loop=epoll requested=3 errno=38 ok")
    ;; auto provider falls back too; loop_new_io_uring matches.
    (let la (call loop_new_with_backend (const u32 0)))
    (assert_true (gt la (const i64 0)))
    (assert_eq_u32 (call loop_backend la) (const u32 1))
    (assert_eq_u32 (call loop_provider_requested la) (const u32 0))
    (assert_eq_i64 (call loop_fallback_error la) (call enosys))
    (call loop_free la)
    (let lu (call uring_loop_new))
    (assert_true (gt lu (const i64 0)))
    (assert_eq_u32 (call loop_backend lu) (const u32 1))
    (assert_eq_i64 (call loop_fallback_error lu) (call enosys))
    (call loop_free lu)
    ;; ANIO_BACKEND=io_uring selects the same explicit fallback path.
    (let s0 (call env_set "ANIO_BACKEND" "io_uring"))
    (assert_true s0)
    (let lb (call loop_new))
    (assert_true (gt lb (const i64 0)))
    (assert_eq_u32 (call loop_backend lb) (const u32 1))
    (assert_eq_u32 (call loop_provider_requested lb) (const u32 3))
    (assert_eq_i64 (call loop_fallback_error lb) (call enosys))
    (call loop_free lb)
    ;; io_uring-only submission helpers fail with ENOSYS on the fallback loop.
    (assert_eq_i64 (call submit_timeout lf (const u64 1) (const u64 1))
                   (const i64 -1))
    (assert_true (eq (call os_errno) (call enosys)))
    (assert_eq_i64 (call uring_submit_timeout lf (const u64 1) (const u64 1))
                   (const i64 -1))
    (assert_true (eq (call os_errno) (call enosys)))
    (assert_eq_i64 (call submit_read lf (const i64 0) (const i64 0)
                      (const u64 1) (const u64 0) (const u64 1)
                      (const i64 0)) (const i64 -1))
    (assert_true (eq (call os_errno) (call enosys)))
    (assert_eq_u64 (call uring_dead_letters lf) (const u64 0))
    (assert_eq_u64 (call uring_cq_harvested lf) (const u64 0))
    (assert_eq_u64 (call uring_pending_requests lf) (const u64 0))
    (assert_eq_u64 (call uring_cancels lf) (const u64 0))
    (call println_string "fallback submit enosys ok")
    ;; The epoll fallback loop still runs timers/ops/fd readiness.
    (let tid (call timer_start lf (const u64 0) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (assert_eq_i64 (call poll lf (const i64 0)) (const i64 1))
    (assert_eq_u64 (call ready_token lf (const u64 0)) (cast wrap u64 tid))
    (assert_eq_u32 (call ready_events lf (const u64 0)) (call event_timer))
    (let pairs (select full (const u64 200) (const u64 10)))
    (let i (const u64 0))
    (while (lt i pairs) (do
      (let oid (call op_begin lf (const u32 77) i (const i64 0)))
      (assert_true (gt oid (const i64 0)))
      (if (eq (band i (const u64 1)) (const u64 0))
        (do (assert_true (call op_finish lf oid (const i64 9) (const i64 0))))
        (do (assert_true (call op_cancel lf oid))))
      (if (eq (band i (const u64 1)) (const u64 0))
        (do (assert_eq_u64 (call clear_completions lf) (const u64 1)))
        (do))
      (set i (add i (const u64 1)))))
    (assert_eq_u64 (call op_pending_count lf) (const u64 0))
    (let pair (call pipe_create))
    (assert_true (gt pair (const i64 0)))
    (let rfd (call pipe_read_fd pair))
    (let wfd (call pipe_write_fd pair))
    (assert_eq_i64 (call pipe_write wfd "f") (const i64 1))
    (assert_true (call add_fd lf rfd (call event_read) (const u64 31337)))
    (let tries (const u64 0))
    (let rcnt (const i64 0))
    (while (and (lt tries (const u64 20))
                (eq rcnt (const i64 0))) (do
      (set rcnt (call poll lf (const i64 0)))
      (set tries (add tries (const u64 1)))))
    (assert_true (gt rcnt (const i64 0)))
    (assert_true (call remove_fd lf rfd))
    (let got (call pipe_read rfd (const u64 64)))
    (assert_eq_u64 (str.len got) (const u64 1))
    (call pipe_close_pair pair)
    (call loop_free lf)
    (call println_string "fallback epoll workload ok")
    (return (const unit)))

  ; --- io_uring availability-skipping wrapper -----------------------------
  (fn run_uring_or_skip
    (params (full bool)) (ret unit) (effects io alloc abort)
    (let probe (call io_uring_probe))
    (assert_eq_i64 probe (call uring_probe))
    (if (eq probe (const i64 0))
      (do
        (assert_true (call uring_available))
        (println_string "uring probe=0 available")
        (call scen_uring_suite full)
        (call println_string "uring stats invariants ok"))
      (do
        (println_string "SKIP io_uring unavailable errno")
        (call println_i64 probe)
        (println_string "SKIP io_uring backend stress")
        (call run_epoll_case full)))
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (let full (call is_full))
    (let which (call env_get "ANIO_STRESS_CASE"))
    (let fd_start (call count_fds))
    (call println_string "anio uring stress start")
    (if full
      (do (println_string "profile=full"))
      (do (println_string "profile=parity")))
    (if (str.eq which "epoll")
      (do
        (println_string "case=epoll")
        (call run_epoll_case full))
      (do))
    (if (str.eq which "uring")
      (do
        (println_string "case=uring")
        (call run_uring_or_skip full))
      (do))
    (if (str.eq which "saturation")
      (do
        (println_string "case=saturation")
        (call run_saturation_case full))
      (do))
    (if (str.eq which "fallback")
      (do
        (println_string "case=fallback")
        (call run_fallback_case full))
      (do))
    (let fd_end (call count_fds))
    (assert_eq_u64 fd_end fd_start)
    (println_string "fd leak check ok")
    (println_string "anio uring stress ok")
    (return (const u32 0))))
'''
    source = source.replace('(println_string', '(call println_string')
    source = source.replace('(println_i64', '(call println_i64')
    source = source.replace('(println_u64', '(call println_u64')
    source = source.replace('(assert_', '(call assert_')
    return source


def strip_interp_trailer(out):
    if out.endswith(b"\n0\n"):
        return out[:-2]
    if out == b"0\n":
        return b""
    return out


def check_markers(stage, out, markers):
    for marker in markers:
        if marker not in out:
            fail(f"{stage} output missing marker {marker.decode()}", out)


def find_libasan():
    return next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                             "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                 if Path(p).exists()), None)


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path in (ANIO, ANIO_URING, ANIO_PIPE):
        if not path.exists():
            fail(f"anio module missing at {path}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )
    env.pop("ANIO_BACKEND", None)
    env.pop("ANIO_IO_URING_DISABLE", None)
    env.pop("ANIO_STRESS_CASE", None)
    env.pop("ANIO_STRESS_PROFILE", None)

    libasan = find_libasan()

    with tempfile.TemporaryDirectory(prefix="anio-uring-stress-") as td:
        src = Path(td) / "anio_uring_stress.anl"
        src.write_text(make_source(), encoding="utf-8")

        exe = Path(td) / "anio_uring_stress"
        build = subprocess.run(
            [str(ANLANG), "build", str(src), "-o", str(exe)],
            cwd=str(REPO), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        check_clean("native build", build)
        if not exe.exists():
            fail("native build did not produce executable")

        seen_probe_skip = False

        for case in CASES:
            case_env = dict(env)
            case_env["ANIO_STRESS_CASE"] = case
            if case == "fallback":
                case_env["ANIO_IO_URING_DISABLE"] = "1"

            # Parity: interpreter and native run the same reduced workload.
            parity_env = dict(case_env)
            parity_env["ANIO_STRESS_PROFILE"] = "parity"
            interp = subprocess.run(
                [str(ANLANG), "run", str(src)],
                cwd=str(REPO), env=parity_env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            check_clean(f"interpreter {case}/parity", interp)
            iout = strip_interp_trailer(interp.stdout)
            check_markers(f"interpreter {case}/parity", iout,
                          PARITY_MARKERS[case] + (b"anio uring stress ok",))
            if case == "uring":
                if b"uring probe=0 available" in iout:
                    for marker in (b"op_reuse ok", b"op_batch ok",
                                   b"deadline ok", b"reject_paths ok",
                                   b"deadletter ok", b"timer_storm ok",
                                   b"fd_register ok", b"loop_cycles ok",
                                   b"uring backend ok",
                                   b"uring stats invariants ok"):
                        check_markers(f"interpreter {case}/parity", iout, (marker,))
                elif b"SKIP io_uring unavailable errno" in iout:
                    seen_probe_skip = True
                    check_markers(f"interpreter {case}/parity", iout,
                                  (b"SKIP io_uring backend stress",
                                   b"epoll backend ok"))
                else:
                    fail("interpreter uring/parity has neither probe nor SKIP",
                         iout + interp.stderr)
            if case == "saturation":
                if b"SKIP io_uring unavailable errno" in iout:
                    seen_probe_skip = True
                else:
                    check_markers(f"interpreter {case}/parity", iout,
                                  (b"raw_ring_eagain ok",
                                   b"SKIP loop saturation parity profile"))

            native = subprocess.run(
                [str(exe)],
                cwd=str(REPO), env=parity_env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            check_clean(f"native {case}/parity", native)
            check_no_sanitizer(f"native {case}/parity", native)
            if native.stdout != iout:
                fail(f"interpreter/native output mismatch ({case}/parity)",
                     f"interpreter:\\n{iout.decode('utf-8', 'replace')}\\n"
                     f"native:\\n{native.stdout.decode('utf-8', 'replace')}")

            # Full profile: high counts, native-only, normal + ASan/LSan.
            full_env = dict(case_env)
            full_env["ANIO_STRESS_PROFILE"] = "full"
            full_native = subprocess.run(
                [str(exe)],
                cwd=str(REPO), env=full_env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            check_clean(f"native {case}/full", full_native)
            check_no_sanitizer(f"native {case}/full", full_native)
            check_markers(f"native {case}/full", full_native.stdout,
                          FULL_MARKERS[case] + (b"anio uring stress ok",))
            if case == "uring":
                if b"uring probe=0 available" in full_native.stdout:
                    for marker in (b"op_reuse ok", b"op_batch ok",
                                   b"deadline ok", b"reject_paths ok",
                                   b"deadletter ok", b"timer_storm ok",
                                   b"fd_register ok", b"loop_cycles ok",
                                   b"uring backend ok",
                                   b"uring stats invariants ok"):
                        check_markers(f"native {case}/full", full_native.stdout,
                                      (marker,))
                elif b"SKIP io_uring unavailable errno" in full_native.stdout:
                    seen_probe_skip = True
                    check_markers(f"native {case}/full", full_native.stdout,
                                  (b"SKIP io_uring backend stress",
                                   b"epoll backend ok"))
                else:
                    fail("native uring/full has neither probe nor SKIP",
                         full_native.stdout + full_native.stderr)
            if case == "saturation":
                if b"SKIP io_uring unavailable errno" in full_native.stdout:
                    seen_probe_skip = True
                else:
                    check_markers(f"native {case}/full", full_native.stdout,
                                  (b"raw_ring_eagain ok",
                                   b"loop_request_eagain ok",
                                   b"fd_table_eagain ok",
                                   b"saturation recovery ok"))

            if libasan:
                san_env = dict(full_env)
                san_env["LD_PRELOAD"] = libasan
                san_env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
                san = subprocess.run(
                    [str(exe)],
                    cwd=str(REPO), env=san_env,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
                check_clean(f"native {case}/full asan", san)
                check_no_sanitizer(f"native {case}/full asan", san)
                if san.stdout != full_native.stdout:
                    fail(f"asan output mismatch ({case}/full)",
                         f"native:\\n{full_native.stdout.decode('utf-8', 'replace')}\\n"
                         f"asan:\\n{san.stdout.decode('utf-8', 'replace')}")

        summary = (
            "anio uring stress ok (interpreter + native parity; "
            "native full stress"
            + (" + asan/lsan" if libasan else "")
            + (", io_uring unavailable fallback" if seen_probe_skip else
               ", io_uring + epoll dual backend")
            + ")"
        )
        print(summary)


if __name__ == "__main__":
    main()
