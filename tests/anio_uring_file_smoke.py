#!/usr/bin/env python3
"""Smoke-test the pure-AnLang io_uring regular-file SQE slice.

Covers, in interpreter and native modes with identical output:
- capability probing: `io_uring_file_probe`, `io_uring_file_capabilities`,
  `io_uring_file_capability_error`/`uring_file_feature_*` consistency and
  truthful SKIP markers when io_uring is unavailable;
- epoll and io_uring parity for open/read/write/close/stat through
  `anio.file` with the same completion results, errors, tokens and kinds:
  positive lifecycle, buffer offset preservation, EOF/zero-length reads,
  multi-chunk 1.15 MiB write/read, stat size/mode/mtime/kind, negative errno
  mapping (`ENOENT`/`EISDIR`/`EBADF`/`EINVAL`/`ENAMETOOLONG`), boundary and
  validation cases, cancellation/deadline cleanup, and whole-file helpers;
- recorded routing/fallback counters: io_uring loops submit raw SQEs
  (`uring_file_ops`, `pool_file_route == 2`) with zero fallback, epoll loops
  record reason `1`/`ENOSYS`, `ANIO_IO_URING_DISABLE=1` falls back to epoll
  with `loop_fallback_error`/`loop_fallback_reason == 1`, and
  `ANIO_IO_URING_FILE_DISABLE=1` forces worker fallback on an io_uring loop
  with recorded reason `4`/`EOPNOTSUPP`;
- raw `URING_FILE_CAP` / `URING_FILE_PASS` markers, per-backend
  `/proc/self/fd` leak check, and a native AddressSanitizer/LeakSanitizer pass
  when `libasan` is available.

Run from the repository root:
    python3 tests/anio_uring_file_smoke.py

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
ANIO_FILE = REPO / "src" / "anio_file.anl"
ANIO_URING = REPO / "src" / "anio_uring.anl"

FEATURE_NAMES = (
    ("open", 1),
    ("read", 2),
    ("write", 4),
    ("close", 8),
    ("stat", 16),
)

ENV_KEYS = (
    "ANIO_BACKEND",
    "ANIO_IO_URING_DISABLE",
    "ANIO_IO_URING_FILE_DISABLE",
    "ANIO_IO_URING_OPT_DISABLE",
    "ANIO_IO_URING_PBUF_LEGACY",
)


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
    for key in ENV_KEYS:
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


def anl_str(value):
    text = str(value)
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def make_paths(fx):
    return {
        "small": fx / "small.txt",
        "dir": fx / "adir",
        "missing": fx / "missing.txt",
        "nodir": fx / "nodir" / "file.txt",
        "prefix": str(fx) + "/run_",
    }


def reset_fixtures(fx, paths):
    import shutil
    shutil.rmtree(fx, ignore_errors=True)
    fx.mkdir(parents=True)
    paths["dir"].mkdir()
    paths["small"].write_text("hello async file io", encoding="utf-8")


def make_source(paths):
    p_small = anl_str(paths["small"])
    p_dir = anl_str(paths["dir"])
    p_missing = anl_str(paths["missing"])
    p_nodir = anl_str(paths["nodir"])
    p_prefix = anl_str(paths["prefix"])
    source = f'''(anl 1
  (module anio_uring_file_smoke)
  (import "{ANIO}"
    (only loop_new_with_backend loop_free loop_backend loop_fallback_error
          loop_fallback_reason loop_provider_requested op_state op_result
          op_error op_kind completion_count completion_op completion_token
          completion_kind completion_result completion_error
          clear_completions err_timeout
          io_uring_file_probe io_uring_file_capabilities
          io_uring_file_capability_error uring_file_feature_open
          uring_file_feature_read uring_file_feature_write
          uring_file_feature_close uring_file_feature_stat uring_file_all
          uring_file_check uring_file_ops uring_file_fallback_count
          uring_file_fallback_error uring_file_fallback_reason
          io_uring_pending_requests io_uring_dead_letters))
  (import "{ANIO_FILE}"
    (only pool_new pool_free pool_valid pool_loop pool_live_jobs
          pool_file_route pool_file_uring_ops pool_file_fallback_count
          pool_file_fallback_error pool_file_fallback_reason
          submit_open submit_read submit_write submit_close submit_stat
          submit_read_file submit_write_file submit_append_file cancel
          (poll file_poll) op_data
          kind_open kind_read kind_write kind_append kind_close
          kind_read_file kind_write_file kind_stat max_bytes
          op_stat_mode op_stat_mtime op_stat_kind))
  (import "{ANIO_URING}"
    (only (io_uring_file_probe u_io_uring_file_probe)))
  (import "std/errno.anl"
    (only enoent einval ebadf eisdir enametoolong enosys eopnotsupp))
  (import "std/env.anl" (only (get env_get) (set env_set)))
  (import "std/string.anl" (only println_string line_count))
  (import "std/io.anl" (only println_i64 println_u64 println_u32))
  (import "std/time.anl" (only sleep_ms))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32
          assert_eq_string))

  (fn count_fds
    (params) (ret u64) (effects io alloc)
    (return (call line_count (file.list_dir_or "/proc/self/fd" "/"))))

  (fn wait_comp
    (params (loop i64) (pool i64) (target u64)) (ret unit)
    (effects io alloc task abort)
    (let tries (const u64 0))
    (while (and (lt (call completion_count loop) target)
                (lt tries (const u64 2000))) (do
      (let r (call file_poll loop pool (const i64 5)))
      (call assert_true (ge r (const i64 0)))
      (set tries (add tries (const u64 1)))))
    (call assert_true (lt tries (const u64 2000)))
    (call assert_eq_u64 (call completion_count loop) target)
    (return (const unit)))

  (fn wait_no_pending
    (params (loop i64) (pool i64)) (ret unit)
    (effects io alloc task abort)
    (let tries (const u64 0))
    (while (and (gt (call io_uring_pending_requests loop) (const u64 0))
                (lt tries (const u64 2000))) (do
      (let r (call file_poll loop pool (const i64 5)))
      (call assert_true (ge r (const i64 0)))
      (set tries (add tries (const u64 1)))))
    (call assert_eq_u64 (call io_uring_pending_requests loop) (const u64 0))
    (return (const unit)))

  (fn print_pass
    (params (name string)) (ret unit) (effects io alloc)
    (call println_string (str.concat "URING_FILE_PASS case=" name))
    (return (const unit)))

  (fn print_skip
    (params (name string) (why i64)) (ret unit) (effects io alloc)
    (call println_string (str.concat "URING_FILE_SKIP case="
      (str.concat name (str.concat " reason=" (str.from_i64 why)))))
    (return (const unit)))

  (fn case_positive
    (params (loop i64) (pool i64) (label string) (prefix string))
    (ret unit) (effects io alloc task abort)
    (let p_out (str.concat prefix "out.txt"))
    ; kinds and constants
    (call assert_eq_u32 (call kind_open) (const u32 8193))
    (call assert_eq_u32 (call kind_read) (const u32 8194))
    (call assert_eq_u32 (call kind_write) (const u32 8195))
    (call assert_eq_u32 (call kind_append) (const u32 8196))
    (call assert_eq_u32 (call kind_close) (const u32 8197))
    (call assert_eq_u32 (call kind_read_file) (const u32 8198))
    (call assert_eq_u32 (call kind_write_file) (const u32 8199))
    (call assert_eq_u32 (call kind_stat) (const u32 8200))
    (call assert_eq_u64 (call max_bytes) (const u64 67108864))

    ; open(w) -> write -> empty write -> close
    (let oo (call submit_open loop pool p_out "w" (const u64 101) (const i64 0)))
    (call assert_true (gt oo (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fd1 (call completion_result loop (const u64 0)))
    (call assert_true (gt fd1 (const i64 0)))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) oo)
    (call assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 101))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_open))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call op_error loop oo) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    (let ow (call submit_write loop pool fd1 "hello" (const u64 102) (const i64 0)))
    (call assert_true (gt ow (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 5))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 102))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_write))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    (let owe (call submit_write loop pool fd1 "" (const u64 103) (const i64 0)))
    (call assert_true (gt owe (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    (let oc1 (call submit_close loop pool fd1 (const u64 104) (const i64 0)))
    (call assert_true (gt oc1 (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_close))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    ; open(r) -> read -> EOF -> zero-length read -> close
    (let oo2 (call submit_open loop pool p_out "r" (const u64 105) (const i64 0)))
    (call assert_true (gt oo2 (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fd2 (call completion_result loop (const u64 0)))
    (call assert_true (gt fd2 (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let buf (bytes.new (const u64 32)))
    (call assert_true (bytes.set_len buf (const u64 32)))
    (let ord (call submit_read loop pool fd2 buf (const u64 0) (const u64 32)
                 (const u64 106) (const i64 0)))
    (call assert_true (gt ord (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 5))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_read))
    (call assert_eq_string (bytes.slice_to_string buf (const u64 0) (const u64 5)) "hello")
    (call assert_eq_u64 (bytes.len buf) (const u64 32))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oref (call submit_read loop pool fd2 buf (const u64 0) (const u64 32)
                  (const u64 107) (const i64 0)))
    (call assert_true (gt oref (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oz (call submit_read loop pool fd2 buf (const u64 0) (const u64 0)
                 (const u64 108) (const i64 0)))
    (call assert_true (gt oz (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oc2 (call submit_close loop pool fd2 (const u64 109) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (bytes.free buf)

    ; read into buffer offset preserves surrounding bytes and logical length
    (let p_off (str.concat prefix "off.txt"))
    (let oft (call submit_open loop pool p_off "w" (const u64 111) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fd_t (call completion_result loop (const u64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let owt (call submit_write loop pool fd_t "abc" (const u64 112) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oct (call submit_close loop pool fd_t (const u64 113) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ofr (call submit_open loop pool p_off "rb" (const u64 114) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fd_r (call completion_result loop (const u64 0)))
    (call assert_true (gt fd_r (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let buf2 (bytes.new (const u64 8)))
    (call assert_true (bytes.set_len buf2 (const u64 8)))
    (call assert_true (bytes.copy_from_str buf2 (const u64 0) "ZZZZZZZZ"
                         (const u64 0) (const u64 8)))
    (let orf (call submit_read loop pool fd_r buf2 (const u64 2) (const u64 3)
                 (const u64 115) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 3))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_string (bytes.slice_to_string buf2 (const u64 0) (const u64 2)) "ZZ")
    (call assert_eq_string (bytes.slice_to_string buf2 (const u64 2) (const u64 3)) "abc")
    (call assert_eq_string (bytes.slice_to_string buf2 (const u64 5) (const u64 3)) "ZZZ")
    (call assert_eq_u64 (bytes.len buf2) (const u64 8))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ocr (call submit_close loop pool fd_r (const u64 116) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (bytes.free buf2)

    ; append mode open and "w" truncation
    (let p_ap (str.concat prefix "app.txt"))
    (let oa1 (call submit_open loop pool p_ap "a" (const u64 117) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fd_a1 (call completion_result loop (const u64 0)))
    (call assert_true (gt fd_a1 (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oaw (call submit_write loop pool fd_a1 "one" (const u64 118) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oac (call submit_close loop pool fd_a1 (const u64 119) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oa2 (call submit_open loop pool p_ap "a" (const u64 120) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fd_a2 (call completion_result loop (const u64 0)))
    (call assert_true (gt fd_a2 (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oaw2 (call submit_write loop pool fd_a2 "two" (const u64 121) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oac2 (call submit_close loop pool fd_a2 (const u64 122) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oa3 (call submit_open loop pool p_ap "r" (const u64 123) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fd_a3 (call completion_result loop (const u64 0)))
    (call assert_true (gt fd_a3 (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let buf_a (bytes.new (const u64 16)))
    (call assert_true (bytes.set_len buf_a (const u64 16)))
    (let oar (call submit_read loop pool fd_a3 buf_a (const u64 0) (const u64 16)
                  (const u64 124) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 6))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_string (bytes.slice_to_string buf_a (const u64 0) (const u64 6))
                           "onetwo")
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oa4 (call submit_close loop pool fd_a3 (const u64 125) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (bytes.free buf_a)
    (call print_pass (str.concat "positive_" label))
    (return (const unit)))

  (fn case_stat
    (params (loop i64) (pool i64) (label string) (prefix string))
    (ret unit) (effects io alloc task abort)
    (let p_st (str.concat prefix "stat.txt"))
    (let oo (call submit_open loop pool p_st "w" (const u64 201) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fd (call completion_result loop (const u64 0)))
    (call assert_true (gt fd (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ow (call submit_write loop pool fd "hello" (const u64 202) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oc (call submit_close loop pool fd (const u64 203) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let os (call submit_stat loop pool p_st (const u64 204) (const i64 0)))
    (call assert_true (gt os (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 5))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_stat))
    (call assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 204))
    (call assert_eq_u32 (call op_stat_kind loop os) (const u32 1))
    (call assert_eq_i64 (call op_stat_mode loop os) (const i64 420))
    (call assert_true (gt (call op_stat_mtime loop os) (const i64 1000000)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    (let od (call submit_stat loop pool {p_dir} (const u64 205) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_stat))
    (call assert_eq_u32 (call op_stat_kind loop od) (const u32 2))
    (call assert_true (ge (call completion_result loop (const u64 0)) (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    (let om (call submit_stat loop pool {p_missing} (const u64 206) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call enoent))
    (call assert_eq_i64 (call op_stat_mode loop om) (const i64 -1))
    (call assert_eq_i64 (call op_stat_mtime loop om) (const i64 -1))
    (call assert_eq_u32 (call op_stat_kind loop om) (const u32 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (call print_pass (str.concat "stat_" label))
    (return (const unit)))

  (fn case_negative
    (params (loop i64) (pool i64) (label string) (prefix string))
    (ret unit) (effects io alloc task abort)
    (let p_small {p_small})
    (let p_missing {p_missing})
    (let p_dir {p_dir})
    ; open missing
    (let o1 (call submit_open loop pool p_missing "r" (const u64 301) (const i64 0)))
    (call assert_true (gt o1 (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call enoent))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    ; open invalid mode / empty path / NUL path / long path
    (let o2 (call submit_open loop pool p_small "bogus" (const u64 302) (const i64 0)))
    (call assert_true (gt o2 (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call einval))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let o3 (call submit_open loop pool "" "r" (const u64 303) (const i64 0)))
    (call assert_true (gt o3 (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call einval))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let nb (bytes.new (const u64 4)))
    (let nbok (bytes.append_str nb "a"))
    (let nbok2 (bytes.append_u8 nb (const u32 0)))
    (let nbok3 (bytes.append_str nb "b"))
    (let nulpath (bytes.to_string nb))
    (bytes.free nb)
    (let o4 (call submit_open loop pool nulpath "r" (const u64 304) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call einval))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let longp (str.repeat "a" (const u64 4097)))
    (let o5 (call submit_open loop pool longp "r" (const u64 305) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call enametoolong))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    ; directory read maps EISDIR
    (let od (call submit_open loop pool p_dir "r" (const u64 306) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fdd (call completion_result loop (const u64 0)))
    (call assert_true (gt fdd (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let bdir (bytes.new (const u64 8)))
    (call assert_true (bytes.set_len bdir (const u64 8)))
    (let ordir (call submit_read loop pool fdd bdir (const u64 0) (const u64 8)
                   (const u64 307) (const i64 0)))
    (call assert_true (gt ordir (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call eisdir))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ocd (call submit_close loop pool fdd (const u64 308) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (bytes.free bdir)
    ; invalid read buffer/range
    (let bv (bytes.new (const u64 4)))
    (call assert_true (bytes.set_len bv (const u64 4)))
    (let or1 (call submit_read loop pool (const i64 1) (const i64 0)
                  (const u64 0) (const u64 4) (const u64 310) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call einval))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let or2 (call submit_read loop pool (const i64 1) bv (const u64 2)
                  (const u64 4) (const u64 311) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call einval))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    ; bad fds for read/write/close
    (let or3 (call submit_read loop pool (const i64 -1) bv (const u64 0)
                  (const u64 4) (const u64 312) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call ebadf))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let or4 (call submit_read loop pool (const i64 999999) bv (const u64 0)
                  (const u64 4) (const u64 313) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call ebadf))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ow1 (call submit_write loop pool (const i64 -1) "x" (const u64 314)
                  (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call ebadf))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ow2 (call submit_write loop pool (const i64 999999) "x" (const u64 315)
                  (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call ebadf))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oc1 (call submit_close loop pool (const i64 -1) (const u64 316)
                  (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call ebadf))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oc2 (call submit_close loop pool (const i64 999999) (const u64 317)
                  (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call ebadf))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    ; write on read-only fd fails EBADF
    (let orfd (call submit_open loop pool p_small "r" (const u64 318) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fro (call completion_result loop (const u64 0)))
    (call assert_true (gt fro (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let owr (call submit_write loop pool fro "x" (const u64 319) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call ebadf))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ocr (call submit_close loop pool fro (const u64 320) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    ; stat errors
    (let os1 (call submit_stat loop pool "" (const u64 321) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call einval))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let os2 (call submit_stat loop pool p_missing (const u64 322) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call enoent))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let os3 (call submit_stat loop pool longp (const u64 323) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call enametoolong))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (bytes.free bv)
    (call print_pass (str.concat "negative_" label))
    (return (const unit)))

  (fn case_boundary
    (params (loop i64) (pool i64) (label string) (prefix string))
    (ret unit) (effects io alloc task abort)
    (let p_big (str.concat prefix "big.bin"))
    (let blockb (bytes.new (const u64 64)))
    (let bi (const u64 0))
    (while (lt bi (const u64 64)) (do
      (let bok (bytes.append_u8 blockb (cast wrap u32 bi)))
      (set bi (add bi (const u64 1)))))
    (let block (bytes.to_string blockb))
    (bytes.free blockb)
    (let big (str.repeat block (const u64 18000)))
    (let blen (str.len big))
    (call assert_eq_u64 blen (const u64 1152000))
    (let oo (call submit_open loop pool p_big "w" (const u64 401) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fdw (call completion_result loop (const u64 0)))
    (call assert_true (gt fdw (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ow (call submit_write loop pool fdw big (const u64 402) (const i64 0)))
    (call assert_true (gt ow (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (cast wrap i64 blen))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oc (call submit_close loop pool fdw (const u64 403) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oor (call submit_open loop pool p_big "r" (const u64 404) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (let fdr (call completion_result loop (const u64 0)))
    (call assert_true (gt fdr (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let fbuf (bytes.new blen))
    (call assert_true (bytes.set_len fbuf blen))
    (let ord (call submit_read loop pool fdr fbuf (const u64 0) blen
                 (const u64 405) (const i64 0)))
    (call assert_true (gt ord (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (cast wrap i64 blen))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_true (str.eq
      (bytes.slice_to_string fbuf (const u64 0) (const u64 64)) block))
    (call assert_true (str.eq
      (bytes.slice_to_string fbuf (sub blen (const u64 64)) (const u64 64)) block))
    (call assert_eq_u64 (bytes.len fbuf) blen)
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ocr (call submit_close loop pool fdr (const u64 406) (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (bytes.free fbuf)
    (call print_pass (str.concat "boundary_" label))
    (return (const unit)))

  (fn case_whole_file
    (params (loop i64) (pool i64) (label string) (prefix string))
    (ret unit) (effects io alloc task abort)
    ; whole-file helpers (composed worker path)
    (let p_wf (str.concat prefix "whole.txt"))
    (let owf (call submit_write_file loop pool p_wf "abcdef" (const u64 410)
                  (const i64 0)))
    (call assert_true (gt owf (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 6))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_write_file))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oaf (call submit_append_file loop pool p_wf "gh" (const u64 411)
                  (const i64 0)))
    (call assert_true (gt oaf (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 2))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_append))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let osf (call submit_read_file loop pool p_wf (const u64 412) (const i64 0)))
    (call assert_true (gt osf (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_read_file))
    (call assert_eq_string (call op_data loop osf) "abcdefgh")
    (let rhf (call completion_result loop (const u64 0)))
    (call assert_true (gt rhf (const i64 0)))
    (bytes.free rhf)
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (call print_pass (str.concat "whole_file_" label))
    (return (const unit)))

  (fn case_cancel_deadline
    (params (loop i64) (pool i64) (label string) (prefix string))
    (ret unit) (effects io alloc task abort)
    (let p_cancel (str.concat prefix "cancel.txt"))
    (let oc (call submit_open loop pool p_cancel "w" (const u64 501) (const i64 0)))
    (call assert_true (gt oc (const i64 0)))
    (call assert_true (call cancel loop pool oc))
    (call assert_eq_u32 (call op_state loop oc) (const u32 3))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call wait_no_pending loop pool)
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_eq_u32 (call op_state loop oc) (const u32 3))
    (call assert_false (call cancel loop pool oc))

    (let od (call submit_stat loop pool {p_small} (const u64 502) (const i64 5)))
    (call assert_true (gt od (const i64 0)))
    (call sleep_ms (const u64 25))
    (let p0 (call file_poll loop pool (const i64 0)))
    (call assert_true (ge p0 (const i64 0)))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) od)
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 110))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (call wait_no_pending loop pool)
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call print_pass (str.concat "cancel_deadline_" label))
    (return (const unit)))

  (fn run_backends_checks
    (params (loop i64) (pool i64) (label string) (expect_uring bool))
    (ret unit) (effects io alloc task abort)
    (if expect_uring
      (do
        (call assert_true (gt (call uring_file_ops loop) (const u64 0)))
        (call assert_eq_u64 (call uring_file_fallback_count loop) (const u64 0))
        (call assert_eq_i64 (call uring_file_fallback_error loop) (const i64 0))
        (call assert_eq_u32 (call uring_file_fallback_reason loop) (const u32 0))
        (call assert_eq_u32 (call pool_file_route pool) (const u32 2))
        (call assert_true (gt (call pool_file_uring_ops pool) (const u64 0)))
        (call assert_eq_u64 (call pool_file_fallback_count pool) (const u64 0))
        (call assert_eq_u64 (call io_uring_pending_requests loop) (const u64 0)))
      (do
        (call assert_eq_u64 (call uring_file_ops loop) (const u64 0))
        (call assert_true (gt (call uring_file_fallback_count loop) (const u64 0)))
        (call assert_eq_i64 (call uring_file_fallback_error loop) (call enosys))
        (call assert_eq_u32 (call uring_file_fallback_reason loop) (const u32 1))
        (call assert_eq_u32 (call pool_file_route pool) (const u32 1))
        (call assert_eq_u64 (call pool_file_uring_ops pool) (const u64 0))
        (call assert_true (gt (call pool_file_fallback_count pool) (const u64 0)))
        (call assert_eq_i64 (call pool_file_fallback_error pool) (call enosys))
        (call assert_eq_u32 (call pool_file_fallback_reason pool) (const u32 1))))
    (call assert_eq_u64 (call pool_live_jobs pool) (const u64 0))
    (return (const unit)))

  (fn run_capability
    (params) (ret unit) (effects io alloc task abort)
    (let probe (call io_uring_file_probe))
    (let caps (call io_uring_file_capabilities))
    (call println_string (str.concat "URING_FILE_CAPS rc="
      (str.concat (str.from_i64 probe) (str.concat " mask=" (str.from_u64 caps)))))
    (call assert_eq_i64 (call u_io_uring_file_probe) probe)
    (call assert_eq_u32 (call uring_file_feature_open) (const u32 1))
    (call assert_eq_u32 (call uring_file_feature_read) (const u32 2))
    (call assert_eq_u32 (call uring_file_feature_write) (const u32 4))
    (call assert_eq_u32 (call uring_file_feature_close) (const u32 8))
    (call assert_eq_u32 (call uring_file_feature_stat) (const u32 16))
    (call assert_eq_u32 (call uring_file_all) (const u32 31))
    (call assert_eq_i64 (call io_uring_file_capability_error (const u32 0))
                        (const i64 22))
    (call assert_eq_i64 (call io_uring_file_capability_error (const u32 3))
                        (const i64 22))
    (call assert_eq_i64 (call io_uring_file_capability_error (const u32 32))
                        (const i64 22))
    (let eo (call io_uring_file_capability_error (const u32 1)))
    (let er (call io_uring_file_capability_error (const u32 2)))
    (let ew (call io_uring_file_capability_error (const u32 4)))
    (let ec (call io_uring_file_capability_error (const u32 8)))
    (let es (call io_uring_file_capability_error (const u32 16)))
    (call println_string (str.concat "URING_FILE_CAP name=open supported="
      (str.concat (select (eq eo (const i64 0)) "true" "false")
        (str.concat " errno=" (str.from_i64 eo)))))
    (call println_string (str.concat "URING_FILE_CAP name=read supported="
      (str.concat (select (eq er (const i64 0)) "true" "false")
        (str.concat " errno=" (str.from_i64 er)))))
    (call println_string (str.concat "URING_FILE_CAP name=write supported="
      (str.concat (select (eq ew (const i64 0)) "true" "false")
        (str.concat " errno=" (str.from_i64 ew)))))
    (call println_string (str.concat "URING_FILE_CAP name=close supported="
      (str.concat (select (eq ec (const i64 0)) "true" "false")
        (str.concat " errno=" (str.from_i64 ec)))))
    (call println_string (str.concat "URING_FILE_CAP name=stat supported="
      (str.concat (select (eq es (const i64 0)) "true" "false")
        (str.concat " errno=" (str.from_i64 es)))))
    (if (eq probe (const i64 0))
      (do
        (call assert_eq_u64 caps (const u64 31))
        (call assert_eq_i64 eo (const i64 0))
        (call assert_eq_i64 er (const i64 0))
        (call assert_eq_i64 ew (const i64 0))
        (call assert_eq_i64 ec (const i64 0))
        (call assert_eq_i64 es (const i64 0))
        (call print_pass "capability"))
      (do
        (call assert_eq_u64 caps (const u64 0))
        (call print_skip "capability" probe)))
    (return (const unit)))

  (fn run_epoll
    (params) (ret unit) (effects io alloc task abort)
    (let le (call loop_new_with_backend (const u32 1)))
    (call assert_true (gt le (const i64 0)))
    (call assert_eq_u32 (call loop_backend le) (const u32 1))
    (call assert_eq_u32 (call loop_provider_requested le) (const u32 1))
    (let pe (call pool_new le (const u32 2) (const u32 16)))
    (call assert_true (gt pe (const i64 0)))
    (call assert_true (call pool_valid pe))
    (call assert_eq_i64 (call pool_loop pe) le)
    (let pre_e (str.concat {p_prefix} "epoll_"))
    (call case_positive le pe "epoll" pre_e)
    (call case_stat le pe "epoll" pre_e)
    (call case_negative le pe "epoll" pre_e)
    (call case_cancel_deadline le pe "epoll" pre_e)
    (call run_backends_checks le pe "epoll" (const bool false))
    (call case_boundary le pe "epoll" pre_e)
    (call run_backends_checks le pe "epoll" (const bool false))
    (call case_whole_file le pe "epoll" pre_e)
    (call assert_eq_u32 (call pool_file_fallback_reason pe) (const u32 1))
    (call assert_true (call pool_free pe))
    (call loop_free le)
    (call print_pass "epoll")
    (return (const unit)))

  (fn run_io_uring_ops
    (params (probe i64)) (ret unit) (effects io alloc task abort)
    (if (eq probe (const i64 0))
      (do
        (let li (call loop_new_with_backend (const u32 3)))
        (call assert_true (gt li (const i64 0)))
        (if (eq (call loop_backend li) (const u32 3))
          (do
            (call assert_eq_i64 (call uring_file_check li) (const i64 0))
            (let pi (call pool_new li (const u32 2) (const u32 16)))
            (call assert_true (gt pi (const i64 0)))
            (let pre_i (str.concat {p_prefix} "uring_"))
            (call case_positive li pi "io_uring" pre_i)
            (call case_stat li pi "io_uring" pre_i)
            (call case_cancel_deadline li pi "io_uring" pre_i)
            (call run_backends_checks li pi "io_uring" (const bool true))
            (call assert_eq_u64 (call io_uring_pending_requests li) (const u64 0))
            (call assert_eq_u64 (call pool_live_jobs pi) (const u64 0))
            (call assert_true (call pool_free pi))
            (call print_pass "io_uring")
            (call loop_free li))
          (do
            (call print_skip "io_uring_ops" (call uring_file_fallback_error li))
            (call loop_free li))))
      (do (call print_skip "io_uring_ops" probe)))
    (return (const unit)))

  (fn run_io_uring_neg
    (params (probe i64)) (ret unit) (effects io alloc task abort)
    (if (eq probe (const i64 0))
      (do
        (let ln (call loop_new_with_backend (const u32 3)))
        (call assert_true (gt ln (const i64 0)))
        (let pn (call pool_new ln (const u32 2) (const u32 8)))
        (call assert_true (gt pn (const i64 0)))
        (let pre_n (str.concat {p_prefix} "uringneg_"))
        (call case_negative ln pn "io_uring" pre_n)
        (call run_backends_checks ln pn "io_uring" (const bool true))
        (call assert_true (call pool_free pn))
        (call loop_free ln))
      (do (call print_skip "io_uring_neg" probe)))
    (return (const unit)))

  (fn run_io_uring_big
    (params (probe i64)) (ret unit) (effects io alloc task abort)
    (if (eq probe (const i64 0))
      (do
        (let lb (call loop_new_with_backend (const u32 3)))
        (call assert_true (gt lb (const i64 0)))
        (let pb (call pool_new lb (const u32 2) (const u32 8)))
        (call assert_true (gt pb (const i64 0)))
        (let pre_b (str.concat {p_prefix} "uringbig_"))
        (call case_boundary lb pb "io_uring" pre_b)
        (call run_backends_checks lb pb "io_uring" (const bool true))
        (call assert_true (call pool_free pb))
        (call loop_free lb))
      (do (call print_skip "io_uring_big" probe)))
    (return (const unit)))

  (fn run_io_uring_whole
    (params (probe i64)) (ret unit) (effects io alloc task abort)
    (if (eq probe (const i64 0))
      (do
        (let lw (call loop_new_with_backend (const u32 3)))
        (call assert_true (gt lw (const i64 0)))
        (let pw (call pool_new lw (const u32 2) (const u32 8)))
        (call assert_true (gt pw (const i64 0)))
        (let pre_w (str.concat {p_prefix} "uringwhole_"))
        (call case_whole_file lw pw "io_uring" pre_w)
        (call assert_eq_u64 (call uring_file_ops lw) (const u64 0))
        (call assert_true (gt (call pool_file_fallback_count pw) (const u64 0)))
        (call assert_eq_u32 (call pool_file_fallback_reason pw) (const u32 6))
        (call assert_eq_i64 (call pool_file_fallback_error pw) (call eopnotsupp))
        (call assert_eq_u32 (call uring_file_fallback_reason lw) (const u32 6))
        (call assert_eq_i64 (call uring_file_fallback_error lw) (call eopnotsupp))
        (call assert_eq_u64 (call pool_live_jobs pw) (const u64 0))
        (call assert_true (call pool_free pw))
        (call loop_free lw))
      (do (call print_skip "io_uring_whole" probe)))
    (return (const unit)))

  (fn run_fallback
    (params) (ret unit) (effects io alloc task abort)
    (let set1 (call env_set "ANIO_IO_URING_DISABLE" "1"))
    (let lf (call loop_new_with_backend (const u32 3)))
    (call assert_true (gt lf (const i64 0)))
    (call assert_eq_u32 (call loop_backend lf) (const u32 1))
    (call assert_eq_u32 (call loop_provider_requested lf) (const u32 3))
    (call assert_eq_i64 (call loop_fallback_error lf) (call enosys))
    (call assert_eq_u32 (call loop_fallback_reason lf) (const u32 1))
    (let pf (call pool_new lf (const u32 2) (const u32 8)))
    (call assert_true (gt pf (const i64 0)))
    (let pre_f (str.concat {p_prefix} "fallback_"))
    (call case_positive lf pf "fallback" pre_f)
    (call case_stat lf pf "fallback" pre_f)
    (call case_negative lf pf "fallback" pre_f)
    (call case_cancel_deadline lf pf "fallback" pre_f)
    (call run_backends_checks lf pf "fallback" (const bool false))
    (call case_boundary lf pf "fallback" pre_f)
    (call case_whole_file lf pf "fallback" pre_f)
    (call assert_true (call pool_free pf))
    (call loop_free lf)
    (let set2 (call env_set "ANIO_IO_URING_DISABLE" "0"))
    (call print_pass "fallback")
    (return (const unit)))

  (fn run_file_disable_ops
    (params (probe i64)) (ret unit) (effects io alloc task abort)
    (if (eq probe (const i64 0))
      (do
        (let set3 (call env_set "ANIO_IO_URING_FILE_DISABLE" "1"))
        (let lfd (call loop_new_with_backend (const u32 3)))
        (call assert_true (gt lfd (const i64 0)))
        (call assert_eq_u32 (call loop_backend lfd) (const u32 3))
        (let pfd (call pool_new lfd (const u32 2) (const u32 8)))
        (call assert_true (gt pfd (const i64 0)))
        (let pre_d (str.concat {p_prefix} "filedisable_"))
        (call case_positive lfd pfd "file_disable" pre_d)
        (call case_stat lfd pfd "file_disable" pre_d)
        (call case_cancel_deadline lfd pfd "file_disable" pre_d)
        (call assert_eq_u64 (call uring_file_ops lfd) (const u64 0))
        (call assert_true (gt (call uring_file_fallback_count lfd) (const u64 0)))
        (call assert_eq_u32 (call uring_file_fallback_reason lfd) (const u32 4))
        (call assert_eq_i64 (call uring_file_fallback_error lfd) (call eopnotsupp))
        (call assert_eq_u32 (call pool_file_route pfd) (const u32 1))
        (call assert_true (gt (call pool_file_fallback_count pfd) (const u64 0)))
        (call assert_eq_u32 (call pool_file_fallback_reason pfd) (const u32 4))
        (call assert_eq_i64 (call pool_file_fallback_error pfd) (call eopnotsupp))
        (call assert_true (call pool_free pfd))
        (call loop_free lfd)
        (let set4 (call env_set "ANIO_IO_URING_FILE_DISABLE" "0"))
        (call print_pass "file_disable"))
      (do
        (call print_skip "file_disable_ops" probe)))
    (return (const unit)))

  (fn run_file_disable_neg
    (params (probe i64)) (ret unit) (effects io alloc task abort)
    (if (eq probe (const i64 0))
      (do
        (let set5 (call env_set "ANIO_IO_URING_FILE_DISABLE" "1"))
        (let lfn (call loop_new_with_backend (const u32 3)))
        (call assert_true (gt lfn (const i64 0)))
        (call assert_eq_u32 (call loop_backend lfn) (const u32 3))
        (let pfn (call pool_new lfn (const u32 2) (const u32 8)))
        (call assert_true (gt pfn (const i64 0)))
        (let pre_n (str.concat {p_prefix} "filedisableneg_"))
        (call case_negative lfn pfn "file_disable" pre_n)
        (call assert_eq_u64 (call uring_file_ops lfn) (const u64 0))
        (call assert_true (gt (call uring_file_fallback_count lfn) (const u64 0)))
        (call assert_eq_u32 (call uring_file_fallback_reason lfn) (const u32 4))
        (call assert_eq_i64 (call uring_file_fallback_error lfn) (call eopnotsupp))
        (call assert_true (call pool_free pfn))
        (call loop_free lfn)
        (let set6 (call env_set "ANIO_IO_URING_FILE_DISABLE" "0")))
      (do
        (call print_skip "file_disable_neg" probe)))
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc task abort)
    (let before (call count_fds))
    (let which (call env_get "URING_FILE_CASE"))
    (let probe (call io_uring_file_probe))
    (if (str.eq which "capability")
      (do (call run_capability))
      (do))
    (if (str.eq which "epoll")
      (do (call run_epoll))
      (do))
    (if (str.eq which "io_uring_ops")
      (do (call run_io_uring_ops probe))
      (do))
    (if (str.eq which "io_uring_neg")
      (do (call run_io_uring_neg probe))
      (do))
    (if (str.eq which "io_uring_big")
      (do (call run_io_uring_big probe))
      (do))
    (if (str.eq which "io_uring_whole")
      (do (call run_io_uring_whole probe))
      (do))
    (if (str.eq which "fallback")
      (do (call run_fallback))
      (do))
    (if (str.eq which "file_disable_ops")
      (do (call run_file_disable_ops probe))
      (do))
    (if (str.eq which "file_disable_neg")
      (do (call run_file_disable_neg probe))
      (do))
    (let after (call count_fds))
    (call assert_eq_u64 after before)
    (call print_pass (str.concat "fd_leak_" which))
    (call println_string "anio uring file smoke ok")
    (return (const u32 0))))
'''
    return source


CASES = ("capability", "epoll", "io_uring_ops", "io_uring_neg",
         "io_uring_big", "io_uring_whole", "fallback",
         "file_disable_ops", "file_disable_neg")


def strip_interp_rc(data):
    if data.endswith(b"\n0\n"):
        return data[:-2]
    if data == b"0\n":
        return b""
    return data


def run_functional(tmp):
    fx = tmp / "fx"
    paths = make_paths(fx)
    reset_fixtures(fx, paths)
    source = make_source(paths)
    src = tmp / "anio_uring_file_smoke.anl"
    src.write_text(source, encoding="utf-8")
    env = base_env()

    exe = tmp / "anio_uring_file_smoke"
    build = subprocess.run(
        [str(ANLANG), "build", str(src), "-o", str(exe)],
        cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
    )
    check_clean("native build", build)
    if not exe.exists():
        fail("native build did not produce executable")

    libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                    if Path(p).exists()), None)
    texts = {}
    for case in CASES:
        reset_fixtures(fx, paths)
        case_env = dict(env)
        case_env["URING_FILE_CASE"] = case
        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO), env=case_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
        )
        check_clean(f"interpreter/{case}", interp)
        iout = strip_interp_rc(interp.stdout)
        if b"anio uring file smoke ok" not in iout:
            fail(f"interpreter/{case} missing final marker",
                 iout + interp.stderr)
        reset_fixtures(fx, paths)
        run_env = dict(case_env)
        if libasan:
            run_env["LD_PRELOAD"] = libasan
            run_env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=0"
        native = subprocess.run(
            [str(exe)], cwd=str(REPO), env=run_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
        )
        check_clean(f"native/{case}", native)
        check_no_sanitizer(f"native/{case}", native)
        nout = native.stdout
        if nout != iout:
            fail(f"interpreter/native output mismatch ({case})",
                 f"interpreter:\n{iout.decode('utf-8', 'replace')}\n"
                 f"native:\n{nout.decode('utf-8', 'replace')}")
        texts[case] = iout.decode("utf-8", "replace")
    combined = "".join(
        t + ("\n" if not t.endswith("\n") else "") for t in texts.values())
    print("functional output (interpreter == native per case):")
    sys.stdout.write(combined)
    if not combined.endswith("\n"):
        print()
    return texts, combined, libasan is not None


def validate_markers(texts, combined):
    cap_text = texts["capability"]
    caps = None
    cap_lines = {}
    for line in cap_text.splitlines():
        if line.startswith("URING_FILE_CAPS "):
            parts = dict(p.split("=", 1) for p in line.split()[1:])
            caps = (int(parts["rc"]), int(parts["mask"]))
        if line.startswith("URING_FILE_CAP "):
            parts = dict(p.split("=", 1) for p in line.split()[1:])
            cap_lines[parts["name"]] = (
                parts["supported"] == "true", int(parts["errno"]))
    if caps is None:
        fail("missing URING_FILE_CAPS line", cap_text)
    rc, mask = caps
    for name, bit in FEATURE_NAMES:
        if name not in cap_lines:
            fail(f"missing URING_FILE_CAP {name}", cap_text)
        supported, err = cap_lines[name]
        if rc == 0:
            if not supported or err != 0 or (mask & bit) == 0:
                fail(f"capability {name} inconsistent with rc=0", cap_text)
        else:
            if supported or err <= 0 or (mask & bit) != 0:
                fail(f"capability {name} inconsistent with rc={rc}", cap_text)
    if rc == 0 and mask != 31:
        fail(f"rc=0 but mask={mask}", cap_text)
    if rc != 0 and mask != 0:
        fail(f"rc={rc} but mask={mask}", cap_text)

    passed = set()
    skipped = set()
    for line in combined.splitlines():
        if line.startswith("URING_FILE_PASS case="):
            passed.add(line.split("case=", 1)[1].strip())
        if line.startswith("URING_FILE_SKIP case="):
            name = line.split("case=", 1)[1].strip().split()[0]
            skipped.add(name)

    for case in CASES:
        name = f"fd_leak_{case}"
        if name not in passed:
            fail(f"missing raw fd leak marker URING_FILE_PASS case={name}",
                 combined)
    if rc == 0:
        required = {
            "capability", "epoll", "fallback", "file_disable",
            "positive_epoll", "stat_epoll", "negative_epoll",
            "boundary_epoll", "cancel_deadline_epoll", "whole_file_epoll",
            "positive_fallback", "stat_fallback", "negative_fallback",
            "boundary_fallback", "cancel_deadline_fallback",
            "whole_file_fallback",
            "io_uring", "positive_io_uring", "stat_io_uring",
            "negative_io_uring", "boundary_io_uring",
            "cancel_deadline_io_uring", "whole_file_io_uring",
            "positive_file_disable", "stat_file_disable",
            "negative_file_disable",
        }
        for name in sorted(required):
            if name not in passed:
                fail(f"missing raw marker URING_FILE_PASS case={name}",
                     combined)
        if skipped:
            fail(f"io_uring probe succeeded but emitted SKIP: {skipped}",
                 combined)
    else:
        required = {
            "epoll", "fallback",
            "positive_epoll", "stat_epoll", "negative_epoll",
            "boundary_epoll", "cancel_deadline_epoll", "whole_file_epoll",
            "positive_fallback", "stat_fallback", "negative_fallback",
            "boundary_fallback", "cancel_deadline_fallback",
            "whole_file_fallback",
        }
        for name in sorted(required):
            if name not in passed:
                fail(f"missing raw marker URING_FILE_PASS case={name}",
                     combined)
        for name in ("capability", "io_uring_ops", "io_uring_neg",
                     "io_uring_big", "io_uring_whole",
                     "file_disable_ops", "file_disable_neg"):
            if name not in skipped:
                fail(f"io_uring probe failed but missing SKIP for {name}",
                     combined)
        if "URING_FILE_PASS case=io_uring" in combined:
            fail("io_uring probe failed but reported io_uring PASS", combined)
    if "URING_FILE_PASS" not in combined:
        fail("no raw URING_FILE_PASS marker in output", combined)


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path in (ANIO, ANIO_FILE, ANIO_URING):
        if not path.exists():
            fail(f"anio module missing at {path}")
    with tempfile.TemporaryDirectory(prefix="anio-uring-file-") as td:
        texts, combined, asan = run_functional(Path(td))
    validate_markers(texts, combined)
    print("sanitizer check:",
          "LSan/ASan preload" if asan else "libasan not found (skipped)")
    print("anio uring file smoke ok (interpreter + native parity, raw "
          "URING_FILE_CAP/URING_FILE_PASS markers)")


if __name__ == "__main__":
    main()
