#!/usr/bin/env python3
"""Performance regression and correctness smoke test for anio Phase 2 paths.

Checks the optimized paths in interpreter and native modes with a generated
AnLang program, then builds and runs the native timer-storm and TCP-echo
benchmark drivers with small workloads and validates their reported metrics
against conservative throughput floors.

Run from the repository root:
    python3 tests/anio_perf_smoke.py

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
TIMER_BENCH = REPO / "bench" / "anl" / "anio_timer_bench.anl"
TCP_BENCH = REPO / "bench" / "anl" / "anio_tcp_echo.anl"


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


def parse_bench_result(stdout):
    for line in reversed(stdout.splitlines()):
        if not line.startswith("BENCH_RESULT "):
            continue
        row = {}
        for token in line[len("BENCH_RESULT "):].strip().split():
            if "=" not in token:
                continue
            key, value = token.split("=", 1)
            try:
                row[key] = int(value)
            except ValueError:
                row[key] = value
        return row
    return None


def make_source():
    anio = str(ANIO)
    source = f'''(anl 1
  (module anio_perf_smoke)
  (import "{anio}" (only loop_new loop_free loop_stop loop_stopped
                          timer_start timer_stop timer_count poll
                          ready_count ready_token ready_events
                          add_fd remove_fd event_read event_write event_error
                          event_timer
                          op_begin op_finish op_cancel op_state op_token
                          op_result op_error op_set_aux op_aux
                          op_pending_count completion_count completion_op
                          completion_error clear_completions err_timeout))
  (import "std/os.anl" (only pipe pipe_write write fd_close))
  (import "std/io.anl" (only println_i64 println_u64))
  (import "std/string.anl" (only println_string))
  (import "std/testing.anl" (only assert_true assert_false assert_eq_i64
                                   assert_eq_u64 assert_eq_u32))

  ; Drain one poll batch and mark each timer token in the seen bitmap.
  (fn check_batch (params (loop i64) (seen i64) (expect u64)) (ret unit)
      (effects io alloc abort)
    (assert_eq_i64 (call ready_count loop) (cast wrap i64 expect))
    (let idx (const u64 0))
    (let tok (const u64 0))
    (let off (const u64 0))
    (let prev (const u64 0))
    (while (lt idx expect) (do
      (assert_eq_u32 (call ready_events loop idx) (call event_timer))
      (set tok (call ready_token loop idx))
      (assert_true (and (gt tok (const u64 0)) (le tok (const u64 192))))
      (set off (mul (sub tok (const u64 1)) (const u64 8)))
      (set prev (bytes.load_u64_le seen off (const u64 0)))
      (assert_eq_u64 prev (const u64 0))
      (assert_true (bytes.store_u64_le seen off (const u64 1)))
      (set idx (add idx (const u64 1)))))
    (return (const unit)))

  (fn case_timer_batch (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let seen (bytes.new (const u64 1536)))
    (assert_true (gt seen (const i64 0)))
    (assert_true (bytes.set_len seen (const u64 1536)))
    (let i (const u64 0))
    (let id (const i64 0))
    (let want (const i64 0))
    (while (lt i (const u64 192)) (do
      (set id (call timer_start loop (const u64 0) (const u64 0)))
      (set want (cast wrap i64 (add i (const u64 1))))
      (assert_eq_i64 id want)
      (set i (add i (const u64 1)))))
    (assert_eq_i64 (call timer_count loop) (const i64 192))
    ; Immediate timers fire in poll batches capped at 64 entries.
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 64))
    (call check_batch loop seen (const u64 64))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 64))
    (call check_batch loop seen (const u64 64))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 64))
    (call check_batch loop seen (const u64 64))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (assert_eq_i64 (call ready_count loop) (const i64 0))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (const u64 0))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (const u32 0))
    (bytes.free seen)
    (call loop_free loop)
    (return (const unit)))

  (fn case_timer_order_cancel (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let id60 (call timer_start loop (const u64 60) (const u64 0)))
    (let id10 (call timer_start loop (const u64 10) (const u64 0)))
    (let id30 (call timer_start loop (const u64 30) (const u64 0)))
    (let id40 (call timer_start loop (const u64 40) (const u64 0)))
    (let id20 (call timer_start loop (const u64 20) (const u64 0)))
    (assert_eq_i64 (call timer_count loop) (const i64 5))
    ; Cancel timers in the middle and at the tail of the heap.
    (assert_true (call timer_stop loop id30))
    (assert_false (call timer_stop loop id30))
    (assert_true (call timer_stop loop id40))
    (assert_eq_i64 (call timer_count loop) (const i64 3))
    (assert_eq_i64 (call poll loop (const i64 1000)) (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 id10))
    (assert_eq_u32 (call ready_events loop (const u64 0)) (call event_timer))
    (assert_eq_i64 (call poll loop (const i64 1000)) (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 id20))
    (assert_eq_i64 (call poll loop (const i64 1000)) (const i64 1))
    (assert_eq_u64 (call ready_token loop (const u64 0)) (cast wrap u64 id60))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    ; Repeating timer keeps firing once per poll until stopped.
    (let rid (call timer_start loop (const u64 5) (const u64 5)))
    (assert_true (gt rid (const i64 0)))
    (let k (const u64 0))
    (let tries (const u64 0))
    (let p (const i64 0))
    (while (and (lt k (const u64 3)) (lt tries (const u64 60))) (do
      (set p (call poll loop (const i64 50)))
      (if (gt p (const i64 0))
        (do
          (assert_eq_u64 (call ready_token loop (const u64 0))
                         (cast wrap u64 rid))
          (assert_eq_u32 (call ready_events loop (const u64 0))
                         (call event_timer))
          (set k (add k (const u64 1))))
        (do))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 k (const u64 3))
    (assert_eq_i64 (call timer_count loop) (const i64 1))
    (assert_true (call timer_stop loop rid))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_false (call timer_stop loop rid))
    (call loop_free loop)
    (return (const unit)))

  (fn case_timer_growth (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    ; Cross the initial 64-slot heap capacity and cancel from both ends.
    (let i (const u64 0))
    (let id (const i64 0))
    (let want (const i64 0))
    (while (lt i (const u64 80)) (do
      (set id (call timer_start loop (const u64 60000) (const u64 0)))
      (set want (cast wrap i64 (add i (const u64 1))))
      (assert_eq_i64 id want)
      (set i (add i (const u64 1)))))
    (assert_eq_i64 (call timer_count loop) (const i64 80))
    (set i (const u64 1))
    (while (le i (const u64 40)) (do
      (assert_true (call timer_stop loop (cast wrap i64 (add i i))))
      (set i (add i (const u64 1)))))
    (assert_eq_i64 (call timer_count loop) (const i64 40))
    (set i (const u64 1))
    (while (le i (const u64 40)) (do
      (assert_true (call timer_stop loop (cast wrap i64 (sub (mul i (const u64 2))
                                                             (const u64 1)))))
      (set i (add i (const u64 1)))))
    (assert_eq_i64 (call timer_count loop) (const i64 0))
    (assert_false (call timer_stop loop (const i64 1)))
    (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
    (call loop_free loop)
    (return (const unit)))

  (fn case_idle_and_ready (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    ; Empty loop hits the idle poll fast path with zero ready entries.
    (let k (const u64 0))
    (while (lt k (const u64 32)) (do
      (assert_eq_i64 (call poll loop (const i64 0)) (const i64 0))
      (assert_eq_i64 (call ready_count loop) (const i64 0))
      (set k (add k (const u64 1)))))
    (assert_eq_i64 (call ready_count (const i64 0)) (const i64 0))
    (assert_eq_u64 (call ready_token (const i64 0) (const u64 0)) (const u64 0))
    (assert_eq_u32 (call ready_events (const i64 0) (const u64 0)) (const u32 0))
    ; Two ready pipes exercise inline ready writes and ready accessors.
    (let rfd1 (call pipe))
    (let wfd1 (call pipe_write))
    (let rfd2 (call pipe))
    (let wfd2 (call pipe_write))
    (assert_true (and (gt rfd1 (const i64 0)) (gt rfd2 (const i64 0))))
    (assert_true (call add_fd loop rfd1 (call event_read) (const u64 101)))
    (assert_true (call add_fd loop rfd2 (call event_read) (const u64 102)))
    (assert_eq_i64 (call write wfd1 "a") (const i64 1))
    (assert_eq_i64 (call write wfd2 "b") (const i64 1))
    (let seen1 (const bool false))
    (let seen2 (const bool false))
    (let tries (const u64 0))
    (let n (const i64 0))
    (let rc (const i64 0))
    (let idx (const u64 0))
    (let tok (const u64 0))
    (let evs (const u32 0))
    (while (and (not (and seen1 seen2)) (lt tries (const u64 50))) (do
      (set n (call poll loop (const i64 50)))
      (set rc (call ready_count loop))
      (assert_eq_i64 n rc)
      (set idx (const u64 0))
      (while (lt idx (cast wrap u64 rc)) (do
        (set tok (call ready_token loop idx))
        (set evs (call ready_events loop idx))
        (assert_true (ne (band evs (call event_read)) (const u32 0)))
        (if (eq tok (const u64 101))
          (do (assert_false seen1) (set seen1 (const bool true)))
          (do))
        (if (eq tok (const u64 102))
          (do (assert_false seen2) (set seen2 (const bool true)))
          (do))
        (set idx (add idx (const u64 1)))))
      (set tries (add tries (const u64 1)))))
    (assert_true seen1)
    (assert_true seen2)
    (assert_true (call remove_fd loop rfd1))
    (assert_true (call remove_fd loop rfd2))
    (let c1 (call fd_close rfd1))
    (let c2 (call fd_close wfd1))
    (let c3 (call fd_close rfd2))
    (let c4 (call fd_close wfd2))
    (call loop_free loop)
    (return (const unit)))

  (fn case_op_reuse (params) (ret unit) (effects io alloc abort)
    (let loop (call loop_new))
    (assert_true (gt loop (const i64 0)))
    (let i (const u64 0))
    (let id (const i64 0))
    (while (lt i (const u64 256)) (do
      (set id (call op_begin loop (cast wrap u32 (add (band i (const u64 7))
                                                      (const u64 1)))
                              i (const i64 0)))
      (assert_true (gt id (const i64 0)))
      (assert_true (call op_set_aux loop id i (add i (const u64 1))
                                    (add i (const u64 2)) (add i (const u64 3))))
      (assert_eq_u64 (call op_aux loop id (const u64 0)) i)
      (assert_eq_u64 (call op_aux loop id (const u64 3))
                     (add i (const u64 3)))
      (if (eq (band i (const u64 1)) (const u64 0))
        (do (assert_true (call op_finish loop id (cast wrap i64 i) (const i64 0))))
        (do (assert_true (call op_cancel loop id))))
      (set i (add i (const u64 1)))))
    (assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (assert_eq_u64 (call completion_count loop) (const u64 128))
    (assert_false (call op_set_aux loop (const i64 0) (const u64 1) (const u64 1)
                                     (const u64 1) (const u64 1)))
    (assert_eq_u64 (call clear_completions loop) (const u64 128))
    (assert_eq_u64 (call completion_count loop) (const u64 0))
    ; Deadline expiry still works with the compact op records.
    (let did (call op_begin loop (const u32 9) (const u64 88) (const i64 5)))
    (assert_true (gt did (const i64 0)))
    (let seen (const u64 0))
    (let tries (const u64 0))
    (while (and (eq seen (const u64 0)) (lt tries (const u64 200))) (do
      (let p (call poll loop (const i64 10)))
      (set seen (call completion_count loop))
      (set tries (add tries (const u64 1)))))
    (assert_eq_u64 seen (const u64 1))
    (assert_eq_i64 (call completion_op loop (const u64 0)) did)
    (assert_eq_i64 (call completion_error loop (const u64 0))
                   (call err_timeout))
    (assert_eq_u32 (call op_state loop did) (const u32 2))
    (assert_eq_u64 (call clear_completions loop) (const u64 1))
    (call loop_free loop)
    (return (const unit)))

  (fn main (params) (ret u32) (effects io alloc abort)
    (call case_timer_batch)
    (call case_timer_order_cancel)
    (call case_timer_growth)
    (call case_idle_and_ready)
    (call case_op_reuse)
    (call println_string "anio perf smoke ok")
    (return (const u32 0))))
'''
    return source.replace('(assert_', '(call assert_')


def build_and_run_bench(exe_name, source, env, args, stage):
    with tempfile.TemporaryDirectory(prefix=f"anio-perf-{stage}-") as td:
        exe = Path(td) / exe_name
        build = subprocess.run(
            [str(ANLANG), "build", str(source), "-O2", "-o", str(exe)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean(f"{stage} native build", build)
        if not exe.exists():
            fail(f"{stage} native build did not produce executable")
        run = subprocess.run(
            [str(exe)] + args,
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean(stage, run)
        result = parse_bench_result(run.stdout.decode("utf-8", "replace"))
        if result is None:
            fail(f"{stage}: missing BENCH_RESULT line", run.stdout + run.stderr)
        return result


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    if not ANIO.exists():
        fail(f"anio module missing at {ANIO}")
    if not TIMER_BENCH.exists() or not TCP_BENCH.exists():
        fail("benchmark drivers missing under bench/anl")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )

    with tempfile.TemporaryDirectory(prefix="anio-perf-") as td:
        src = Path(td) / "anio_perf_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        check_clean("interpreter", interp)
        if b"anio perf smoke ok" not in interp.stdout:
            fail("interpreter output missing marker", interp.stdout + interp.stderr)

        exe = Path(td) / "anio_perf_smoke"
        build = subprocess.run(
            [str(ANLANG), "build", str(src), "-O2", "-o", str(exe)],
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
        )
        check_clean("native run", native)
        if b"anio perf smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)

    timer = build_and_run_bench(
        "anio_timer_bench",
        TIMER_BENCH,
        env,
        ["--timers", "20000", "--delay-ms", "0"],
        "timer bench",
    )
    if timer.get("fired") != 20000 or timer.get("timers") != 20000:
        fail(f"timer bench unexpected counts: {timer}")
    if timer.get("elapsed_ns", 0) <= 0 or timer.get("schedule_ns", -1) < 0:
        fail(f"timer bench invalid timings: {timer}")
    if timer.get("schedule_ns", 0) > timer.get("elapsed_ns", 0):
        fail(f"timer bench schedule exceeds elapsed: {timer}")
    if timer.get("p50_ns", 0) > timer.get("p99_ns", 0):
        fail(f"timer bench p50 > p99: {timer}")
    if timer.get("p99_ns", 0) > timer.get("max_ns", 0):
        fail(f"timer bench p99 > max: {timer}")
    timer_rate = 20000 * 1_000_000_000 / timer["elapsed_ns"]
    if timer_rate < 500_000:
        fail(f"timer bench throughput regression: {timer_rate:.1f} timers/s")

    tcp_cells = [
        (1, 200, 64, 50_000),
        (1, 200, 4096, 50_000),
        (64, 100, 64, 50_000),
    ]
    tcp_rows = []
    for conns, messages, payload, floor in tcp_cells:
        row = build_and_run_bench(
            "anio_tcp_echo",
            TCP_BENCH,
            env,
            [
                "--connections", str(conns),
                "--messages", str(messages),
                "--payload", str(payload),
            ],
            f"tcp {conns}x{messages}x{payload}",
        )
        want = conns * messages
        if row.get("completed") != want or row.get("connections") != conns:
            fail(f"tcp bench {conns}x{messages}x{payload} unexpected counts: {row}")
        if row.get("messages") != messages or row.get("payload") != payload:
            fail(f"tcp bench {conns}x{messages}x{payload} unexpected params: {row}")
        if row.get("elapsed_ns", 0) <= 0:
            fail(f"tcp bench {conns}x{messages}x{payload} invalid elapsed: {row}")
        if row.get("p50_ns", 0) > row.get("p99_ns", 0):
            fail(f"tcp bench p50 > p99: {row}")
        if row.get("p99_ns", 0) > row.get("max_ns", 0):
            fail(f"tcp bench p99 > max: {row}")
        rate = want * 1_000_000_000 / row["elapsed_ns"]
        if rate < floor:
            fail(
                f"tcp bench {conns}x{messages}x{payload} throughput regression: "
                f"{rate:.1f} msg/s < {floor}"
            )
        tcp_rows.append((conns, payload, rate, row))

    print(
        f"timer bench: {timer_rate:.0f} timers/s "
        f"schedule={timer['schedule_ns']} ns p99={timer['p99_ns']} ns"
    )
    for conns, payload, rate, row in tcp_rows:
        print(
            f"tcp bench {conns} conns x {payload} B: {rate:.0f} msg/s "
            f"p50={row['p50_ns']} ns p99={row['p99_ns']} ns"
        )
    print("anio perf smoke ok (interpreter + native + benchmarks)")


if __name__ == "__main__":
    main()
