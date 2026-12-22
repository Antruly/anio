#!/usr/bin/env python3
"""Smoke-test the pure-AnLang io_uring adaptive busy-poll slice.

Runs a generated AnLang program in interpreter (`anlangc run`) and native
(`anlangc build`) modes with identical output, plus an AddressSanitizer/
LeakSanitizer native pass when libasan is available. Covers:

- positive busy-poll window on an io_uring loop (raw ring when a raw feature is
  supported, otherwise the high-level ring): a completed NOP is observed by
  the bounded non-blocking completion spin, the blocking wait is skipped
  (internal loop timeout SQE not submitted) and the hit counter increments;
- timeout miss: a timer-only poll spins for the bounded window without a
  completion, increments the miss counter and then follows the normal blocking
  wait path and delivers the timer event;
- window 0 / unset window keep the existing behavior and do not count spins;
- window clamping records the requested value and bounds the effective window;
- negative validation: negative and > u32 max spin_us -> EINVAL, invalid /
  freed loop -> EBADF, freed getters return 0;
- epoll loop returns ENOSYS with all counters 0 and unchanged timer behavior;
- explicit ANIO_IO_URING_DISABLE=1 fallback loop returns ENOSYS with zero
  counters and unchanged epoll semantics;
- provider facade forwarders from module anio.uring;
- `/proc/self/fd` leak check and io_uring pending request count back to zero.

Run from the repository root:
    python3 tests/anio_uring_busypoll_smoke.py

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
    source = f'''(anl 1
  (module anio_uring_busypoll_smoke)
  (import "{ANIO}"
    (only loop_new_with_backend loop_new_uring_opts loop_free loop_backend
          loop_provider_requested loop_fallback_error loop_fallback_reason
          poll ready_count ready_token ready_events ready_result ready_error
          event_timer event_write event_read
          timer_start timer_count clear_completions completion_count
          completion_result completion_error
          submit_nop submit_timeout uring_flush err_timeout
          io_uring_pending_requests io_uring_loop_timeouts
          io_uring_cq_harvested
          uring_busy_poll_max_us uring_set_busy_poll
          uring_busy_poll_window uring_busy_poll_requested
          uring_busy_poll_spins uring_busy_poll_hits uring_busy_poll_misses))
  (import "{ANIO_URING}"
    (only (busy_poll_max_us u_bp_max)
          (set_busy_poll u_bp_set)
          (busy_poll_window u_bp_window)
          (busy_poll_requested u_bp_requested)
          (busy_poll_spins u_bp_spins)
          (busy_poll_hits u_bp_hits)
          (busy_poll_misses u_bp_misses)))
  (import "std/os.anl" (only (errno os_errno)))
  (import "std/errno.anl" (only enosys einval ebadf))
  (import "std/env.anl" (only (set env_set)))
  (import "std/fs.anl" (only list_dir))
  (import "std/string.anl" (only println_string line_count))
  (import "std/time.anl" (only sleep_ms))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32
          assert_eq_string))

  (fn count_fds (params) (ret u64) (effects io alloc)
    (return (call line_count (call list_dir "/proc/self/fd"))))

  (fn ready_has_token
    (params (loop i64) (tok u64)) (ret bool) (effects io alloc)
    (let i (const u64 0))
    (let found (const bool false))
    (let rc (cast wrap u64 (call ready_count loop)))
    (while (and (not found) (lt i rc)) (do
      (if (eq (call ready_token loop i) tok)
        (do (set found (const bool true)))
        (do (const unit)))
      (set i (add i (const u64 1)))))
    (return found))

  (fn ready_is_nop
    (params (loop i64) (tok u64)) (ret bool) (effects io alloc)
    (let i (const u64 0))
    (let found (const bool false))
    (let rc (cast wrap u64 (call ready_count loop)))
    (while (and (not found) (lt i rc)) (do
      (if (and (eq (call ready_token loop i) tok)
               (and (eq (call ready_events loop i) (const u32 2))
                    (and (eq (call ready_result loop i) (const i64 0))
                         (eq (call ready_error loop i) (const i64 0)))))
        (do (set found (const bool true)))
        (do (const unit)))
      (set i (add i (const u64 1)))))
    (return found))

  (fn try_uring_opts
    (params (features u32)) (ret i64) (effects io alloc)
    (let l (call loop_new_uring_opts features (const u32 8)))
    (if (gt l (const i64 0))
      (do
        (if (eq (call loop_backend l) (const u32 3))
          (do (return l))
          (do (call loop_free l))))
      (do))
    (return (const i64 0)))

  (fn new_io_uring_loop
    (params) (ret i64) (effects io alloc)
    (let l (call try_uring_opts (const u32 3)))
    (if (gt l (const i64 0)) (do (return l)) (do))
    (set l (call try_uring_opts (const u32 5)))
    (if (gt l (const i64 0)) (do (return l)) (do))
    (set l (call try_uring_opts (const u32 17)))
    (if (gt l (const i64 0)) (do (return l)) (do))
    (set l (call try_uring_opts (const u32 33)))
    (if (gt l (const i64 0)) (do (return l)) (do))
    (set l (call try_uring_opts (const u32 1)))
    (return l))

  (fn test_io_uring_busy_poll
    (params (l i64)) (ret unit) (effects io alloc abort)
    (let maxu (call uring_busy_poll_max_us))
    (assert_eq_u32 maxu (const u32 1000))
    (assert_eq_u32 (call u_bp_max) maxu)
    (assert_eq_u32 (call uring_busy_poll_window l) (const u32 0))
    (assert_eq_u32 (call uring_busy_poll_requested l) (const u32 0))
    (assert_eq_u64 (call uring_busy_poll_spins l) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_hits l) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_misses l) (const u64 0))
    ;; Unset window keeps existing behavior and never counts a spin.
    (let nop0 (call submit_nop l (const u64 700) (const i64 0)))
    (assert_true (gt nop0 (const i64 0)))
    (assert_true (ge (call uring_flush l) (const i64 0)))
    (call sleep_ms (const u64 1))
    (let p0 (call poll l (const i64 0)))
    (assert_eq_i64 p0 (const i64 1))
    (assert_true (call ready_is_nop l (const u64 700)))
    (let ccx (call clear_completions l))
    (assert_eq_u64 (call uring_busy_poll_spins l) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_hits l) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_misses l) (const u64 0))
    ;; Positive hit: completed NOP is found by the busy-poll window, the
    ;; blocking wait (and its internal timeout SQE) is skipped.
    (assert_true (call uring_set_busy_poll l (const i64 500)))
    (assert_eq_u32 (call uring_busy_poll_window l) (const u32 500))
    (assert_eq_u32 (call uring_busy_poll_requested l) (const u32 500))
    (let cc0 (call clear_completions l))
    (let t0 (call io_uring_loop_timeouts l))
    (let nop (call submit_nop l (const u64 701) (const i64 0)))
    (assert_true (gt nop (const i64 0)))
    (assert_true (ge (call uring_flush l) (const i64 0)))
    (call sleep_ms (const u64 1))
    (let p1 (call poll l (const i64 -1)))
    (assert_eq_i64 p1 (const i64 1))
    (assert_true (call ready_is_nop l (const u64 701)))
    (assert_eq_u64 (call uring_busy_poll_spins l) (const u64 1))
    (assert_eq_u64 (call uring_busy_poll_hits l) (const u64 1))
    (assert_eq_u64 (call uring_busy_poll_misses l) (const u64 0))
    (assert_eq_u64 (call io_uring_loop_timeouts l) t0)
    (assert_eq_u64 (call io_uring_pending_requests l) (const u64 0))
    (assert_true (ge (call completion_count l) (const u64 1)))
    (assert_eq_i64 (call completion_result l (const u64 0)) (const i64 0))
    (assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
    (let cc1 (call clear_completions l))
    (call println_string "busy_poll hit ok")
    ;; Timeout miss: a kernel timeout op that cannot complete during the
    ;; bounded window makes the loop record a miss and fall through to the
    ;; normal blocking wait (timeout_ms < 0) which then delivers its event.
    (assert_true (call uring_set_busy_poll l (const i64 200)))
    (let tmiss0 (call io_uring_loop_timeouts l))
    (let top (call submit_timeout l (const u64 50) (const u64 703)))
    (assert_true (gt top (const i64 0)))
    (let p2 (call poll l (const i64 -1)))
    (assert_eq_i64 p2 (const i64 1))
    (assert_true (call ready_has_token l (const u64 703)))
    (assert_eq_u64 (call uring_busy_poll_spins l) (const u64 2))
    (assert_eq_u64 (call uring_busy_poll_hits l) (const u64 1))
    (assert_eq_u64 (call uring_busy_poll_misses l) (const u64 1))
    (assert_eq_u64 (call io_uring_loop_timeouts l) tmiss0)
    (assert_eq_u64 (call io_uring_pending_requests l) (const u64 0))
    (assert_true (ge (call completion_count l) (const u64 1)))
    (assert_eq_i64 (call completion_error l (const u64 0)) (call err_timeout))
    (let cc1m (call clear_completions l))
    (call println_string "busy_poll miss ok")
    ;; Window 0 disables busy polling and preserves non-blocking poll(0).
    (assert_true (call uring_set_busy_poll l (const i64 0)))
    (assert_eq_u32 (call uring_busy_poll_window l) (const u32 0))
    (assert_eq_u32 (call uring_busy_poll_requested l) (const u32 0))
    (let nop2 (call submit_nop l (const u64 702) (const i64 0)))
    (assert_true (gt nop2 (const i64 0)))
    (let p3 (call poll l (const i64 0)))
    (assert_eq_i64 p3 (const i64 1))
    (assert_true (call ready_is_nop l (const u64 702)))
    (assert_eq_u64 (call uring_busy_poll_spins l) (const u64 2))
    (assert_eq_u64 (call uring_busy_poll_hits l) (const u64 1))
    (assert_eq_u64 (call uring_busy_poll_misses l) (const u64 1))
    (let cc2 (call clear_completions l))
    (assert_eq_u64 (call io_uring_pending_requests l) (const u64 0))
    (call println_string "busy_poll window0 ok")
    ;; Clamping records the requested value in microseconds.
    (assert_true (call uring_set_busy_poll l (const i64 5000000)))
    (assert_eq_u32 (call uring_busy_poll_window l) maxu)
    (assert_eq_u32 (call uring_busy_poll_requested l) (const u32 5000000))
    (assert_true (call uring_set_busy_poll l (const i64 4294967295)))
    (assert_eq_u32 (call uring_busy_poll_window l) maxu)
    (assert_eq_u32 (call uring_busy_poll_requested l) (const u32 4294967295))
    (assert_true (call uring_set_busy_poll l (const i64 0)))
    ;; Negative validation.
    (assert_false (call uring_set_busy_poll l (const i64 -1)))
    (assert_eq_i64 (call os_errno) (call einval))
    (assert_eq_u32 (call uring_busy_poll_window l) (const u32 0))
    (assert_false (call uring_set_busy_poll l (const i64 4294967296)))
    (assert_eq_i64 (call os_errno) (call einval))
    (assert_false (call uring_set_busy_poll (const i64 0) (const i64 100)))
    (assert_eq_i64 (call os_errno) (call ebadf))
    (assert_eq_u32 (call uring_busy_poll_window (const i64 0)) (const u32 0))
    (assert_eq_u32 (call uring_busy_poll_requested (const i64 0)) (const u32 0))
    (assert_eq_u64 (call uring_busy_poll_spins (const i64 0)) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_hits (const i64 0)) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_misses (const i64 0)) (const u64 0))
    ;; Provider facade forwarders.
    (assert_true (call u_bp_set l (const i64 250)))
    (assert_eq_u32 (call u_bp_window l) (const u32 250))
    (assert_eq_u32 (call u_bp_requested l) (const u32 250))
    (assert_eq_u64 (call u_bp_spins l) (call uring_busy_poll_spins l))
    (assert_eq_u64 (call u_bp_hits l) (call uring_busy_poll_hits l))
    (assert_eq_u64 (call u_bp_misses l) (call uring_busy_poll_misses l))
    (assert_true (call u_bp_set l (const i64 0)))
    (assert_eq_u64 (call io_uring_pending_requests l) (const u64 0))
    (call println_string "busy_poll clamp/negatives/facade ok")
    (return (const unit)))

  (fn test_epoll_busy_poll
    (params) (ret unit) (effects io alloc abort)
    (let l (call loop_new_with_backend (const u32 1)))
    (assert_true (gt l (const i64 0)))
    (assert_eq_u32 (call loop_backend l) (const u32 1))
    (assert_false (call uring_set_busy_poll l (const i64 100)))
    (assert_eq_i64 (call os_errno) (call enosys))
    (assert_eq_u32 (call uring_busy_poll_window l) (const u32 0))
    (assert_eq_u32 (call uring_busy_poll_requested l) (const u32 0))
    (assert_eq_u64 (call uring_busy_poll_spins l) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_hits l) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_misses l) (const u64 0))
    (assert_false (call u_bp_set l (const i64 100)))
    (assert_eq_i64 (call os_errno) (call enosys))
    (assert_eq_u32 (call u_bp_window l) (const u32 0))
    (assert_eq_u64 (call u_bp_spins l) (const u64 0))
    (let tid (call timer_start l (const u64 2) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (let p (call poll l (const i64 500)))
    (assert_eq_i64 p (const i64 1))
    (assert_true (call ready_has_token l (cast wrap u64 tid)))
    (assert_eq_u64 (call uring_busy_poll_spins l) (const u64 0))
    (call loop_free l)
    (assert_false (call uring_set_busy_poll l (const i64 100)))
    (assert_eq_i64 (call os_errno) (call ebadf))
    (assert_eq_u32 (call uring_busy_poll_window l) (const u32 0))
    (assert_eq_u64 (call uring_busy_poll_spins l) (const u64 0))
    (call println_string "busy_poll epoll ok")
    (return (const unit)))

  (fn test_fallback_busy_poll
    (params) (ret unit) (effects io alloc abort)
    (assert_true (call env_set "ANIO_IO_URING_DISABLE" "1"))
    (let l (call loop_new_uring_opts (const u32 3) (const u32 8)))
    (assert_true (gt l (const i64 0)))
    (assert_eq_u32 (call loop_backend l) (const u32 1))
    (assert_eq_u32 (call loop_provider_requested l) (const u32 3))
    (assert_eq_i64 (call loop_fallback_error l) (call enosys))
    (assert_eq_u32 (call loop_fallback_reason l) (const u32 1))
    (assert_false (call uring_set_busy_poll l (const i64 100)))
    (assert_eq_i64 (call os_errno) (call enosys))
    (assert_eq_u32 (call uring_busy_poll_window l) (const u32 0))
    (assert_eq_u32 (call uring_busy_poll_requested l) (const u32 0))
    (assert_eq_u64 (call uring_busy_poll_spins l) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_hits l) (const u64 0))
    (assert_eq_u64 (call uring_busy_poll_misses l) (const u64 0))
    (let tid (call timer_start l (const u64 2) (const u64 0)))
    (assert_true (gt tid (const i64 0)))
    (let p (call poll l (const i64 500)))
    (assert_eq_i64 p (const i64 1))
    (assert_true (call ready_has_token l (cast wrap u64 tid)))
    (assert_eq_u64 (call uring_busy_poll_spins l) (const u64 0))
    (call loop_free l)
    (assert_false (call uring_set_busy_poll l (const i64 100)))
    (assert_eq_i64 (call os_errno) (call ebadf))
    (assert_true (call env_set "ANIO_IO_URING_DISABLE" "0"))
    (call println_string "busy_poll fallback ok")
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc abort)
    (let fd0 (call count_fds))
    (let l (call new_io_uring_loop))
    (if (gt l (const i64 0))
      (do
        (assert_eq_u32 (call loop_backend l) (const u32 3))
        (call test_io_uring_busy_poll l)
        (call loop_free l)
        (assert_false (call uring_set_busy_poll l (const i64 100)))
        (assert_eq_i64 (call os_errno) (call ebadf))
        (assert_eq_u32 (call uring_busy_poll_window l) (const u32 0))
        (assert_eq_u32 (call uring_busy_poll_requested l) (const u32 0))
        (assert_eq_u64 (call uring_busy_poll_spins l) (const u64 0))
        (assert_eq_u64 (call uring_busy_poll_hits l) (const u64 0))
        (assert_eq_u64 (call uring_busy_poll_misses l) (const u64 0))
        (call println_string "busy_poll io_uring ok"))
      (do (call println_string "SKIP io_uring busy poll unavailable")))
    (call test_epoll_busy_poll)
    (call test_fallback_busy_poll)
    (let fd1 (call count_fds))
    (assert_eq_u64 fd1 fd0)
    (call println_string "fd leak check ok")
    (call println_string "anio uring busypoll smoke ok")
    (return (const u32 0))))
'''
    return source.replace('(assert_', '(call assert_')


def run_functional(tmp):
    source = make_source()
    src = tmp / "anio_uring_busypoll_smoke.anl"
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
    if b"anio uring busypoll smoke ok" not in iout:
        fail("interpreter output missing final marker", iout + interp.stderr)

    exe = tmp / "anio_uring_busypoll_smoke"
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

    for marker in ("busy_poll hit ok", "busy_poll miss ok",
                   "busy_poll window0 ok",
                   "busy_poll clamp/negatives/facade ok",
                   "busy_poll epoll ok", "busy_poll fallback ok",
                   "fd leak check ok"):
        if marker not in text:
            fail(f"missing marker: {marker}", text)
    if "busy_poll io_uring ok" not in text and \
            "SKIP io_uring busy poll unavailable" not in text:
        fail("missing io_uring busy-poll result marker", text)
    print("sanitizer check:",
          "LSan/ASan preload" if libasan else "libasan not found (skipped)")
    return text


def main():
    if not ANLANG.is_file():
        fail(f"anlangc not found at {ANLANG}; set ANLANG_ROOT")
    for path in (ANIO, ANIO_URING):
        if not path.is_file():
            fail(f"anio module missing at {path}")
    with tempfile.TemporaryDirectory(prefix="anio_uring_busypoll_") as td:
        run_functional(Path(td))
    print("anio uring busypoll smoke ok")


if __name__ == "__main__":
    main()
