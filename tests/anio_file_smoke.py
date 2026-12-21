#!/usr/bin/env python3
"""Smoke-test AnLang anio async file operations on the operation model.

Builds and runs generated AnLang programs through the interpreter
(`anlangc run`) and native (`anlangc build`) modes, plus an AddressSanitizer
pass of the native binary when libasan is available.  A separate native-only
program exercises blocked FIFO workers for deadline expiry and deterministic
queued/running cancellation (the interpreter runs spawned workers
synchronously, so blocking-file timing scenarios are native-only).

Run from the repository root:
    python3 tests/anio_file_smoke.py

Environment:
    ANLANG_ROOT  AnLang tree containing build/anlangc and anlang/lib
                 (default: ~/AnLangCode, or a sibling AnLangCode checkout)
"""
import os
import shutil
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
ANIO_FILE = REPO / "src" / "anio_file.anl"

LARGE_REPEAT = 18000
PATTERN = bytes(range(64))
LARGE_TAIL = b"TAIL"
FD_BIG_PATTERN = b"0123456789abcdef"
FD_BIG_REPEAT = 9000
CONCURRENT_JOBS = 12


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


def check_no_sanitizer(stage, proc):
    text = proc.stderr.decode("utf-8", "replace")
    for needle in ("AddressSanitizer", "runtime error:", "SUMMARY: AddressSanitizer"):
        if needle in text:
            fail(f"{stage}: sanitizer report: {needle}", proc.stderr)


def anl_str(value):
    text = str(value)
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def payload_for(j):
    return f"concurrent-{j}------------"


def make_paths(fx):
    return {
        "small": fx / "small.txt",
        "dir": fx / "adir",
        "locked": fx / "locked.txt",
        "ok": fx / "ok.txt",
        "out": fx / "out.txt",
        "fdout": fx / "fd.txt",
        "append": fx / "append.txt",
        "big": fx / "big.bin",
        "fdbig": fx / "fd_big.bin",
        "missing": fx / "missing.txt",
        "missing_dir_file": fx / "nodir" / "file.txt",
        "conc_prefix": fx / "c",
        "fifo": fx / "block.fifo",
    }


def reset_fixtures(fx, paths, perm_test):
    locked = paths["locked"]
    if locked.exists():
        try:
            os.chmod(locked, 0o644)
        except OSError:
            pass
    shutil.rmtree(fx, ignore_errors=True)
    fx.mkdir(parents=True)
    paths["dir"].mkdir()
    paths["small"].write_text("hello async file io")
    paths["ok"].write_text("ok")
    locked.write_text("secret")
    if perm_test:
        os.chmod(locked, 0)
    for name in ("out", "fdout", "append", "big", "fdbig"):
        p = paths[name]
        if p.exists():
            p.unlink()
    for i in range(CONCURRENT_JOBS):
        p = Path(str(paths["conc_prefix"]) + str(i) + ".txt")
        if p.exists():
            p.unlink()


def verify_outputs(label, fx, paths):
    out = paths["out"]
    if not out.exists() or out.read_bytes() != b"abcdefghijkl":
        fail(f"{label}: out.txt mismatch: {out.read_bytes() if out.exists() else None!r}")
    fdout = paths["fdout"]
    if not fdout.exists() or fdout.read_bytes() != b"fd-payload":
        fail(f"{label}: fd.txt mismatch")
    big = paths["big"]
    expected_big = PATTERN * LARGE_REPEAT + LARGE_TAIL
    if not big.exists() or big.read_bytes() != expected_big:
        fail(f"{label}: big.bin mismatch ({big.stat().st_size if big.exists() else None})")
    fdbig = paths["fdbig"]
    expected_fdbig = FD_BIG_PATTERN * FD_BIG_REPEAT
    if not fdbig.exists() or fdbig.read_bytes() != expected_fdbig:
        fail(f"{label}: fd_big.bin mismatch ({fdbig.stat().st_size if fdbig.exists() else None})")
    if paths["append"].exists():
        fail(f"{label}: append.txt should not exist (append_file creates/updates existing only here)")
    for i in range(CONCURRENT_JOBS):
        p = Path(str(paths["conc_prefix"]) + str(i) + ".txt")
        want = payload_for(i).encode()
        if not p.exists() or p.read_bytes() != want:
            fail(f"{label}: concurrent file {i} mismatch")


def make_source(paths, perm_test, proc_fd):
    anio = str(ANIO)
    anio_file = str(ANIO_FILE)
    p_small = anl_str(paths["small"])
    p_dir = anl_str(paths["dir"])
    p_locked = anl_str(paths["locked"])
    p_ok = anl_str(paths["ok"])
    p_out = anl_str(paths["out"])
    p_fdout = anl_str(paths["fdout"])
    p_big = anl_str(paths["big"])
    p_fdbig = anl_str(paths["fdbig"])
    p_missing = anl_str(paths["missing"])
    p_nodir = anl_str(paths["missing_dir_file"])
    p_cprefix = anl_str(str(paths["conc_prefix"]))
    perm_lit = "true" if perm_test else "false"
    fd_lit = "true" if proc_fd else "false"
    source = f'''(anl 1
  (module anio_file_smoke)
  (import "{anio}" (only loop_new loop_free op_state op_result op_error op_kind
                          op_finish op_cancel op_pending_count completion_count
                          completion_op completion_token completion_kind
                          completion_result completion_error clear_completions
                          err_timeout))
  (import "{anio_file}"
    (only pool_new pool_free pool_shutdown pool_valid pool_loop pool_poll
          pool_active_workers pool_live_jobs submit_open submit_read
          submit_write submit_close submit_read_file submit_write_file
          submit_append_file submit_append cancel harvest (poll file_poll)
          op_data kind_open kind_read kind_write kind_append kind_close
          kind_read_file kind_write_file))
  (import "std/errno.anl"
    (only enoent eacces eisdir einval ebadf))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32
          assert_eq_string))
  (import "std/string.anl" (only println_string))
  (import "std/time.anl" (only sleep_ms monotonic_ns))

  (fn wait_completions
    (params (loop i64) (pool i64) (target u64)) (ret unit)
    (effects io alloc task abort)
    (let tries (const u64 0))
    (while (and (lt (call completion_count loop) target)
                (lt tries (const u64 3000))) (do
      (let r (call file_poll loop pool (const i64 5)))
      (call assert_true (ge r (const i64 0)))
      (set tries (add tries (const u64 1)))))
    (call assert_true (lt tries (const u64 3000)))
    (call assert_eq_u64 (call completion_count loop) target)
    (return (const unit)))

  (fn wait_idle
    (params (loop i64) (pool i64)) (ret unit)
    (effects io alloc task abort)
    (let tries (const u64 0))
    (while (and (or (gt (call pool_live_jobs pool) (const u64 0))
                    (gt (call pool_active_workers pool) (const u64 0)))
                (lt tries (const u64 3000))) (do
      (let r (call file_poll loop pool (const i64 5)))
      (set tries (add tries (const u64 1)))))
    (call assert_eq_u64 (call pool_live_jobs pool) (const u64 0))
    (call assert_eq_u64 (call pool_active_workers pool) (const u64 0))
    (return (const unit)))

  (fn find_token
    (params (loop i64) (tok u64)) (ret u64) (effects io alloc abort)
    (let cc (call completion_count loop))
    (let i (const u64 0))
    (let found (const u64 18446744073709551615))
    (while (and (lt i cc) (eq found (const u64 18446744073709551615))) (do
      (if (eq (call completion_token loop i) tok)
        (do (set found i))
        (do))
      (set i (add i (const u64 1)))))
    (call assert_true (ne found (const u64 18446744073709551615)))
    (return found))

  (fn expect_err
    (params (loop i64) (pool i64) (op i64) (err i64)) (ret unit)
    (effects io alloc task abort)
    (call assert_true (gt op (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) op)
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 -1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) err)
    (call assert_eq_i64 (call op_error loop op) err)
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (return (const unit)))

  (fn payload_for
    (params (j u64)) (ret string) (effects alloc)
    (return (str.concat "concurrent-"
              (str.concat (str.from_u64 j) "------------"))))

  (fn conc_path
    (params (j u64)) (ret string) (effects alloc)
    (return (str.concat {p_cprefix} (str.concat (str.from_u64 j) ".txt"))))

  (fn case_basic
    (params (loop i64) (pool i64)) (ret unit) (effects io alloc task abort)
    ; kinds
    (call assert_eq_u32 (call kind_open) (const u32 8193))
    (call assert_eq_u32 (call kind_read) (const u32 8194))
    (call assert_eq_u32 (call kind_write) (const u32 8195))
    (call assert_eq_u32 (call kind_append) (const u32 8196))
    (call assert_eq_u32 (call kind_close) (const u32 8197))
    (call assert_eq_u32 (call kind_read_file) (const u32 8198))
    (call assert_eq_u32 (call kind_write_file) (const u32 8199))

    ; read_file + op_data
    (let orf (call submit_read_file loop pool {p_small} (const u64 101) (const i64 0)))
    (call assert_true (gt orf (const i64 0)))
    (call assert_eq_u32 (call op_kind loop orf) (call kind_read_file))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) orf)
    (call assert_eq_u64 (call completion_token loop (const u64 0)) (const u64 101))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_read_file))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (let rh (call op_result loop orf))
    (call assert_true (gt rh (const i64 0)))
    (call assert_eq_u64 (bytes.len rh) (const u64 19))
    (call assert_eq_string (call op_data loop orf) "hello async file io")
    (bytes.free rh)
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    ; write_file + append_file + submit_append alias
    (let owf (call submit_write_file loop pool {p_out} "abcdef" (const u64 102) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 6))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_write_file))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oap (call submit_append_file loop pool {p_out} "gh" (const u64 103) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 2))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_append))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oap2 (call submit_append loop pool {p_out} "ij" (const u64 104) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 2))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    ; open append fd + write + close
    (let oa (call submit_open loop pool {p_out} "ab" (const u64 105) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (let afd (call completion_result loop (const u64 0)))
    (call assert_true (gt afd (const i64 0)))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ow (call submit_write loop pool afd "kl" (const u64 106) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 2))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_write))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oc (call submit_close loop pool afd (const u64 107) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u32 (call completion_kind loop (const u64 0)) (call kind_close))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    ; fd write/read/close on fd.txt
    (let oo (call submit_open loop pool {p_fdout} "w" (const u64 108) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (let fd (call completion_result loop (const u64 0)))
    (call assert_true (gt fd (const i64 0)))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ow2 (call submit_write loop pool fd "fd-payload" (const u64 109) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 10))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oc2 (call submit_close loop pool fd (const u64 110) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oo2 (call submit_open loop pool {p_fdout} "rb" (const u64 111) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (let fd2 (call completion_result loop (const u64 0)))
    (call assert_true (gt fd2 (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let buf (bytes.new (const u64 32)))
    (call assert_true (bytes.set_len buf (const u64 32)))
    (let ord (call submit_read loop pool fd2 buf (const u64 0) (const u64 32)
                 (const u64 112) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 10))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_string (bytes.slice_to_string buf (const u64 0) (const u64 10)) "fd-payload")
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ord2 (call submit_read loop pool fd2 buf (const u64 0) (const u64 32)
                  (const u64 113) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ord3 (call submit_read loop pool fd2 buf (const u64 0) (const u64 0)
                  (const u64 114) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oc3 (call submit_close loop pool fd2 (const u64 115) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (bytes.free buf)
    (call assert_eq_u64 (call pool_live_jobs pool) (const u64 0))
    (return (const unit)))

  (fn case_large
    (params (loop i64) (pool i64)) (ret unit) (effects io alloc task abort)
    (let blockb (bytes.new (const u64 64)))
    (let i (const u64 0))
    (while (lt i (const u64 64)) (do
      (let ok (bytes.append_u8 blockb (cast wrap u32 i)))
      (set i (add i (const u64 1)))))
    (let block (bytes.to_string blockb))
    (bytes.free blockb)
    (let big (str.repeat block (const u64 18000)))
    (let blen (str.len big))
    (call assert_eq_u64 blen (const u64 1152000))

    (let ow (call submit_write_file loop pool {p_big} big (const u64 201) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (cast wrap i64 blen))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    (let orf (call submit_read_file loop pool {p_big} (const u64 202) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (let h (call op_result loop orf))
    (call assert_true (gt h (const i64 0)))
    (call assert_eq_u64 (bytes.len h) blen)
    (call assert_true (str.eq (bytes.slice_to_string h (const u64 0) (const u64 64)) block))
    (call assert_true (str.eq (bytes.slice_to_string h (const u64 576000) (const u64 64)) block))
    (call assert_true (str.eq (bytes.slice_to_string h (const u64 1151936) (const u64 64)) block))
    (bytes.free h)
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    ; append tail
    (let oap (call submit_append_file loop pool {p_big} "TAIL" (const u64 203) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 4))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let orf2 (call submit_read_file loop pool {p_big} (const u64 204) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (let h2 (call op_result loop orf2))
    (call assert_eq_u64 (bytes.len h2) (add blen (const u64 4)))
    (call assert_eq_string (bytes.slice_to_string h2 (sub (bytes.len h2) (const u64 4))
                              (const u64 4)) "TAIL")
    (bytes.free h2)
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    ; fd bulk write/read (144000 bytes)
    (let fdata (str.repeat "0123456789abcdef" (const u64 9000)))
    (let flen (str.len fdata))
    (call assert_eq_u64 flen (const u64 144000))
    (let oo (call submit_open loop pool {p_fdbig} "w" (const u64 205) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (let fd (call completion_result loop (const u64 0)))
    (call assert_true (gt fd (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let owf (call submit_write loop pool fd fdata (const u64 206) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (cast wrap i64 flen))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ocl (call submit_close loop pool fd (const u64 207) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let oo2 (call submit_open loop pool {p_fdbig} "r" (const u64 208) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (let fd2 (call completion_result loop (const u64 0)))
    (call assert_true (gt fd2 (const i64 0)))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let fbuf (bytes.new flen))
    (call assert_true (bytes.set_len fbuf flen))
    (let ord (call submit_read loop pool fd2 fbuf (const u64 0) flen
                 (const u64 209) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (cast wrap i64 flen))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (let head (str.slice fdata (const u64 0) (const u64 64)))
    (let tail (str.slice fdata (sub flen (const u64 64)) (const u64 64)))
    (call assert_true (str.eq (bytes.slice_to_string fbuf (const u64 0) (const u64 64)) head))
    (call assert_true (str.eq (bytes.slice_to_string fbuf (sub flen (const u64 64))
                                 (const u64 64)) tail))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (let ocl2 (call submit_close loop pool fd2 (const u64 210) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (bytes.free fbuf)
    (call assert_eq_u64 (call pool_live_jobs pool) (const u64 0))
    (return (const unit)))

  (fn case_concurrent
    (params (loop i64) (pool i64)) (ret unit) (effects io alloc task abort)
    (let j (const u64 0))
    (while (lt j (const u64 {CONCURRENT_JOBS})) (do
      (let op (call submit_write_file loop pool (call conc_path j)
                 (call payload_for j) (add (const u64 1000) j) (const i64 0)))
      (call assert_true (gt op (const i64 0)))
      (set j (add j (const u64 1)))))
    (call wait_completions loop pool (const u64 {CONCURRENT_JOBS}))
    (let k (const u64 0))
    (while (lt k (const u64 {CONCURRENT_JOBS})) (do
      (let tok (call completion_token loop k))
      (call assert_true (ge tok (const u64 1000)))
      (call assert_true (lt tok (const u64 1012)))
      (call assert_eq_i64 (call completion_error loop k) (const i64 0))
      (call assert_eq_i64 (call completion_result loop k)
        (cast wrap i64 (str.len (call payload_for (sub tok (const u64 1000))))))
      (set k (add k (const u64 1)))))
    (call assert_eq_u64 (call clear_completions loop) (const u64 {CONCURRENT_JOBS}))

    (let r (const u64 0))
    (let rops (bytes.new (const u64 128)))
    (call assert_true (bytes.set_len rops (const u64 128)))
    (while (lt r (const u64 {CONCURRENT_JOBS})) (do
      (let rop (call submit_read_file loop pool (call conc_path r)
                  (add (const u64 2000) r) (const i64 0)))
      (call assert_true (gt rop (const i64 0)))
      (call assert_true (bytes.store_u64_le rops (mul r (const u64 8))
                           (cast wrap u64 rop)))
      (set r (add r (const u64 1)))))
    (call wait_completions loop pool (const u64 {CONCURRENT_JOBS}))
    (let q (const u64 0))
    (while (lt q (const u64 {CONCURRENT_JOBS})) (do
      (let rtok (call completion_token loop q))
      (let jj (sub rtok (const u64 2000)))
      (call assert_true (ge rtok (const u64 2000)))
      (call assert_true (lt rtok (const u64 2012)))
      (call assert_eq_i64 (call completion_error loop q) (const i64 0))
      (let rop2 (cast wrap i64 (bytes.load_u64_le rops (mul jj (const u64 8))
                              (const u64 0))))
      (call assert_eq_string (call op_data loop rop2) (call payload_for jj))
      (let h (call op_result loop rop2))
      (call assert_true (gt h (const i64 0)))
      (call assert_eq_u64 (bytes.len h) (str.len (call payload_for jj)))
      (bytes.free h)
      (set q (add q (const u64 1)))))
    (bytes.free rops)
    (call assert_eq_u64 (call clear_completions loop) (const u64 {CONCURRENT_JOBS}))
    (call assert_eq_u64 (call pool_live_jobs pool) (const u64 0))
    (return (const unit)))

  (fn case_errors
    (params (loop i64) (pool i64) (perm bool)) (ret unit)
    (effects io alloc task abort)
    (call expect_err loop pool
      (call submit_read_file loop pool {p_missing} (const u64 301) (const i64 0))
      (call enoent))
    (call expect_err loop pool
      (call submit_open loop pool {p_missing} "r" (const u64 302) (const i64 0))
      (call enoent))
    (call expect_err loop pool
      (call submit_write_file loop pool {p_nodir} "x" (const u64 303) (const i64 0))
      (call enoent))
    (call expect_err loop pool
      (call submit_read_file loop pool {p_dir} (const u64 304) (const i64 0))
      (call eisdir))
    (call expect_err loop pool
      (call submit_write_file loop pool {p_dir} "x" (const u64 305) (const i64 0))
      (call eisdir))
    (call expect_err loop pool
      (call submit_append_file loop pool {p_dir} "x" (const u64 306) (const i64 0))
      (call eisdir))
    (if perm
      (do
        (call expect_err loop pool
          (call submit_read_file loop pool {p_locked} (const u64 307) (const i64 0))
          (call eacces))
        (call expect_err loop pool
          (call submit_open loop pool {p_locked} "r" (const u64 308) (const i64 0))
          (call eacces)))
      (do))
    (call expect_err loop pool
      (call submit_read_file loop pool "" (const u64 309) (const i64 0))
      (call einval))
    (call expect_err loop pool
      (call submit_open loop pool {p_ok} "bogus" (const u64 310) (const i64 0))
      (call einval))
    ; path containing NUL is rejected before any syscall
    (let nb (bytes.new (const u64 4)))
    (let nbok (bytes.append_str nb "a"))
    (set nbok (bytes.append_u8 nb (const u32 0)))
    (set nbok (bytes.append_str nb "b"))
    (let nulpath (bytes.to_string nb))
    (bytes.free nb)
    (call expect_err loop pool
      (call submit_read_file loop pool nulpath (const u64 311) (const i64 0))
      (call einval))

    ; invalid submit_read buffer/range
    (call expect_err loop pool
      (call submit_read loop pool (const i64 1) (const i64 0) (const u64 0)
        (const u64 4) (const u64 312) (const i64 0))
      (call einval))
    (call expect_err loop pool
      (call submit_read loop pool (const i64 1) (const i64 12345) (const u64 0)
        (const u64 4) (const u64 313) (const i64 0))
      (call einval))
    (let bh (bytes.new (const u64 4)))
    (call assert_true (bytes.set_len bh (const u64 4)))
    (call expect_err loop pool
      (call submit_read loop pool (const i64 1) bh (const u64 2) (const u64 4)
        (const u64 314) (const i64 0))
      (call einval))
    (bytes.free bh)

    ; bad fds
    (call expect_err loop pool
      (call submit_close loop pool (const i64 -1) (const u64 315) (const i64 0))
      (call ebadf))
    (call expect_err loop pool
      (call submit_close loop pool (const i64 999999) (const u64 316) (const i64 0))
      (call ebadf))
    (let ub (bytes.new (const u64 4)))
    (call assert_true (bytes.set_len ub (const u64 4)))
    (call expect_err loop pool
      (call submit_read loop pool (const i64 999999) ub (const u64 0) (const u64 4)
        (const u64 317) (const i64 0))
      (call ebadf))
    (call expect_err loop pool
      (call submit_write loop pool (const i64 999999) "data" (const u64 318) (const i64 0))
      (call ebadf))
    (bytes.free ub)
    (call assert_eq_u64 (call pool_live_jobs pool) (const u64 0))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (return (const unit)))

  (fn case_deadline_cancel
    (params (loop i64) (pool i64)) (ret unit) (effects io alloc task abort)
    ; deadline expiry: no harvest while sleeping, then poll expires op
    (let od (call submit_read_file loop pool {p_small} (const u64 401) (const i64 5)))
    (call assert_true (gt od (const i64 0)))
    (call sleep_ms (const u64 25))
    (call assert_eq_i64 (call file_poll loop pool (const i64 0)) (const i64 0))
    (call assert_eq_u64 (call completion_count loop) (const u64 1))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) od)
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 110))
    (call assert_eq_i64 (call op_error loop od) (const i64 110))
    (call assert_eq_u32 (call op_state loop od) (const u32 2))
    (call assert_false (call op_finish loop od (const i64 1) (const i64 0)))
    (call wait_idle loop pool)
    (call assert_eq_u64 (call completion_count loop) (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 110))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))

    ; cancel a pending file op
    (let oc (call submit_read_file loop pool {p_big} (const u64 402) (const i64 0)))
    (call assert_true (gt oc (const i64 0)))
    (call assert_eq_u32 (call op_state loop oc) (const u32 1))
    (call assert_true (call cancel loop pool oc))
    (call assert_eq_u32 (call op_state loop oc) (const u32 3))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_false (call cancel loop pool oc))
    (call assert_false (call op_finish loop oc (const i64 1) (const i64 0)))
    (call wait_idle loop pool)
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_eq_u32 (call op_state loop oc) (const u32 3))

    ; direct anio op_cancel: pool discards late result
    (let odc (call submit_read_file loop pool {p_big} (const u64 403) (const i64 0)))
    (call assert_true (gt odc (const i64 0)))
    (call assert_true (call op_cancel loop odc))
    (call assert_eq_u32 (call op_state loop odc) (const u32 3))
    (call wait_idle loop pool)
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 0))

    ; cancel after completion is rejected deterministically
    (let ocomp (call submit_write_file loop pool {p_ok} "ok" (const u64 404) (const i64 0)))
    (call wait_completions loop pool (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (call assert_false (call cancel loop pool ocomp))
    (call assert_false (call op_cancel loop ocomp))
    (call assert_eq_u32 (call op_state loop ocomp) (const u32 2))
    (return (const unit)))

  (fn case_capacity
    (params (loop i64)) (ret unit) (effects io alloc task abort)
    (let p2 (call pool_new loop (const u32 1) (const u32 2)))
    (call assert_true (gt p2 (const i64 0)))
    (let i (const u64 0))
    (let ops (const u64 0))
    (let refused (const bool false))
    (while (lt i (const u64 5)) (do
      (let op (call submit_read_file loop p2 {p_small}
                 (add (const u64 500) i) (const i64 0)))
      (if (gt op (const i64 0))
        (do (set ops (add ops (const u64 1))))
        (do (set refused (const bool true))))
      (set i (add i (const u64 1)))))
    (call assert_true (ge ops (const u64 2)))
    (call assert_true (le ops (const u64 3)))
    (call assert_true refused)
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call wait_completions loop p2 ops)
    (let k (const u64 0))
    (while (lt k ops) (do
      (call assert_eq_i64 (call completion_error loop k) (const i64 0))
      (let h (call completion_result loop k))
      (call assert_true (gt h (const i64 0)))
      (bytes.free h)
      (set k (add k (const u64 1)))))
    (call assert_eq_u64 (call clear_completions loop) ops)
    (call assert_eq_u64 (call pool_live_jobs p2) (const u64 0))
    ; pool accepts work again after harvesting
    (let okop (call submit_read_file loop p2 {p_small} (const u64 510) (const i64 0)))
    (call assert_true (gt okop (const i64 0)))
    (call wait_completions loop p2 (const u64 1))
    (let h2 (call completion_result loop (const u64 0)))
    (bytes.free h2)
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (call assert_true (call pool_free p2))
    (call assert_false (call pool_valid p2))
    (return (const unit)))

  (fn case_pool_lifecycle
    (params (loop i64)) (ret unit) (effects io alloc task abort)
    (call assert_eq_i64 (call pool_new (const i64 0) (const u32 2) (const u32 8)) (const i64 0))
    (call assert_eq_i64 (call pool_new (const i64 -3) (const u32 2) (const u32 8)) (const i64 0))
    (call assert_eq_i64 (call pool_new loop (const u32 17) (const u32 8)) (const i64 0))
    (call assert_eq_i64 (call pool_new loop (const u32 2) (const u32 2000)) (const i64 0))
    (call assert_false (call pool_valid (const i64 999999)))
    (call assert_eq_i64 (call pool_loop (const i64 999999)) (const i64 0))
    (call assert_eq_u64 (call pool_live_jobs (const i64 999999)) (const u64 0))
    (call assert_eq_u64 (call pool_active_workers (const i64 999999)) (const u64 0))
    (call assert_false (call pool_poll (const i64 999999)))
    (call assert_false (call pool_shutdown (const i64 999999)))
    (call assert_false (call pool_free (const i64 999999)))
    (call assert_eq_i64 (call pool_loop (const i64 0)) (const i64 0))
    (call assert_eq_u64 (call harvest loop (const i64 999999)) (const u64 0))

    ; defaults and cross-loop rejection
    (let pd (call pool_new loop (const u32 0) (const u32 0)))
    (call assert_true (gt pd (const i64 0)))
    (call assert_eq_i64 (call pool_loop pd) loop)
    (let loop2 (call loop_new))
    (call assert_true (gt loop2 (const i64 0)))
    (call assert_eq_i64
      (call submit_read_file loop2 pd {p_small} (const u64 601) (const i64 0))
      (const i64 -1))
    (call assert_eq_u64 (call harvest loop2 pd) (const u64 0))
    (call assert_eq_u64 (call op_pending_count loop2) (const u64 0))
    (call loop_free loop2)
    (call assert_true (call pool_shutdown pd))
    (call assert_true (call pool_shutdown pd))
    (call assert_eq_i64
      (call submit_read_file loop pd {p_small} (const u64 602) (const i64 0))
      (const i64 -1))
    (call assert_true (call pool_free pd))
    (call assert_false (call pool_valid pd))
    (call assert_false (call pool_free pd))
    (call assert_eq_i64 (call pool_loop pd) (const i64 0))
    (call assert_eq_i64
      (call submit_read_file loop pd {p_small} (const u64 603) (const i64 0))
      (const i64 -1))

    ; repeated create/use/free cycles
    (let cyc (const u64 0))
    (while (lt cyc (const u64 3)) (do
      (let pc (call pool_new loop (const u32 1) (const u32 4)))
      (call assert_true (gt pc (const i64 0)))
      (let op (call submit_read_file loop pc {p_small} (add (const u64 700) cyc) (const i64 0)))
      (call assert_true (gt op (const i64 0)))
      (call wait_completions loop pc (const u64 1))
      (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
      (let h (call completion_result loop (const u64 0)))
      (call assert_true (gt h (const i64 0)))
      (bytes.free h)
      (call assert_eq_u64 (call clear_completions loop) (const u64 1))
      (call assert_eq_u64 (call pool_live_jobs pc) (const u64 0))
      (call assert_true (call pool_free pc))
      (set cyc (add cyc (const u64 1)))))
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc task abort)
    (let check_fds (const bool {fd_lit}))
    (let before "")
    (if check_fds
      (do (set before (file.list_dir_or "/proc/self/fd" "/")))
      (do))
    (let loop (call loop_new))
    (call assert_true (gt loop (const i64 0)))
    (let pool (call pool_new loop (const u32 4) (const u32 64)))
    (call assert_true (gt pool (const i64 0)))
    (call assert_true (call pool_valid pool))
    (call assert_eq_i64 (call pool_loop pool) loop)
    (call case_basic loop pool)
    (call case_large loop pool)
    (call case_concurrent loop pool)
    (call case_errors loop pool (const bool {perm_lit}))
    (call case_deadline_cancel loop pool)
    (call case_capacity loop)
    (call case_pool_lifecycle loop)
    (call wait_idle loop pool)
    (call assert_eq_u64 (call pool_live_jobs pool) (const u64 0))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call assert_eq_u64 (call clear_completions loop) (const u64 0))
    (call assert_true (call pool_free pool))
    (call assert_false (call pool_valid pool))
    (call loop_free loop)
    (if check_fds
      (do
        (let after (file.list_dir_or "/proc/self/fd" "/"))
        (call assert_true (str.eq after before)))
      (do))
    (call println_string "anio file smoke ok")
    (return (const u32 0))))
'''
    return source


def make_fifo_source(paths):
    anio = str(ANIO)
    anio_file = str(ANIO_FILE)
    fifo = anl_str(paths["fifo"])
    small = anl_str(paths["small"])
    source = f'''(anl 1
  (module anio_file_fifo_smoke)
  (import "{anio}" (only loop_new loop_free op_state op_result op_error op_finish
                          op_cancel completion_count completion_op completion_token
                          completion_result completion_error clear_completions
                          err_timeout op_pending_count))
  (import "{anio_file}"
    (only pool_new pool_free pool_shutdown pool_live_jobs pool_active_workers
          submit_read_file cancel (poll file_poll)))
  (import "std/os.anl" (only file_open_write fd_close))
  (import "std/errno.anl" (only ecanceled))
  (import "std/thread.anl" (only spawn_io_alloc join))
  (import "std/time.anl" (only sleep_ms monotonic_ns))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_i64 assert_eq_u64 assert_eq_u32))
  (import "std/string.anl" (only println_string))

  (fn release_fifo
    (params (delay_ms u64)) (ret u64) (effects io alloc task)
    (call sleep_ms delay_ms)
    (let fd (call file_open_write {fifo}))
    (if (gt fd (const i64 0)) (do (let c (call fd_close fd))) (do))
    (return (const u64 0)))

  (fn wait_comp
    (params (loop i64) (pool i64) (target u64)) (ret unit)
    (effects io alloc task abort)
    (let tries (const u64 0))
    (while (and (lt (call completion_count loop) target)
                (lt tries (const u64 600))) (do
      (let r (call file_poll loop pool (const i64 5)))
      (call assert_true (ge r (const i64 0)))
      (set tries (add tries (const u64 1)))))
    (call assert_eq_u64 (call completion_count loop) target)
    (return (const unit)))

  (fn wait_idle
    (params (loop i64) (pool i64)) (ret unit)
    (effects io alloc task abort)
    (let tries (const u64 0))
    (while (and (or (gt (call pool_live_jobs pool) (const u64 0))
                    (gt (call pool_active_workers pool) (const u64 0)))
                (lt tries (const u64 600))) (do
      (let r (call file_poll loop pool (const i64 5)))
      (set tries (add tries (const u64 1)))))
    (call assert_eq_u64 (call pool_live_jobs pool) (const u64 0))
    (call assert_eq_u64 (call pool_active_workers pool) (const u64 0))
    (return (const unit)))

  (fn case_deadline_fifo
    (params (loop i64) (pool i64)) (ret unit) (effects io alloc task abort)
    (let th (call spawn_io_alloc (fnref release_fifo) (const u64 250)))
    (let t0 (call monotonic_ns))
    (let op (call submit_read_file loop pool {fifo} (const u64 1) (const i64 25)))
    (let t1 (call monotonic_ns))
    (call assert_true (gt op (const i64 0)))
    (call assert_true (lt (sub t1 t0) (const u64 100000000)))
    (call wait_comp loop pool (const u64 1))
    (let t2 (call monotonic_ns))
    (call assert_true (ge (sub t2 t0) (const u64 15000000)))
    (call assert_true (lt (sub t2 t0) (const u64 2000000000)))
    (call assert_eq_i64 (call completion_result loop (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (call err_timeout))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) op)
    (let r (call join th))
    (call wait_idle loop pool)
    (call assert_eq_u64 (call completion_count loop) (const u64 1))
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 110))
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (return (const unit)))

  (fn case_cancel_queued
    (params (loop i64) (pool i64)) (ret unit) (effects io alloc task abort)
    (let th (call spawn_io_alloc (fnref release_fifo) (const u64 250)))
    (let op1 (call submit_read_file loop pool {fifo} (const u64 11) (const i64 0)))
    (call assert_true (gt op1 (const i64 0)))
    (call sleep_ms (const u64 30))
    (let op2 (call submit_read_file loop pool {small} (const u64 12) (const i64 0)))
    (call assert_true (gt op2 (const i64 0)))
    (call assert_eq_u64 (call pool_live_jobs pool) (const u64 2))
    (call assert_true (call cancel loop pool op2))
    (call assert_eq_u32 (call op_state loop op2) (const u32 3))
    (call assert_eq_u64 (call pool_live_jobs pool) (const u64 1))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_false (call cancel loop pool op2))
    (let r (call join th))
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) op1)
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (let h (call completion_result loop (const u64 0)))
    (call assert_true (gt h (const i64 0)))
    (bytes.free h)
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (call wait_idle loop pool)
    (call assert_eq_u32 (call op_state loop op2) (const u32 3))
    (return (const unit)))

  (fn case_cancel_running
    (params (loop i64) (pool i64)) (ret unit) (effects io alloc task abort)
    (let th (call spawn_io_alloc (fnref release_fifo) (const u64 250)))
    (let op (call submit_read_file loop pool {fifo} (const u64 21) (const i64 0)))
    (call assert_true (gt op (const i64 0)))
    (call sleep_ms (const u64 30))
    (call assert_true (call cancel loop pool op))
    (call assert_eq_u32 (call op_state loop op) (const u32 3))
    (let r (call join th))
    (call wait_idle loop pool)
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_eq_u32 (call op_state loop op) (const u32 3))
    (call assert_false (call op_finish loop op (const i64 0) (const i64 0)))
    (return (const unit)))

  (fn case_direct_queued
    (params (loop i64) (pool i64)) (ret unit) (effects io alloc task abort)
    (let th (call spawn_io_alloc (fnref release_fifo) (const u64 250)))
    (let op1 (call submit_read_file loop pool {fifo} (const u64 31) (const i64 0)))
    (call assert_true (gt op1 (const i64 0)))
    (call sleep_ms (const u64 30))
    (let op2 (call submit_read_file loop pool {small} (const u64 32) (const i64 0)))
    (call assert_true (gt op2 (const i64 0)))
    (call assert_true (call op_cancel loop op2))
    (call assert_eq_u32 (call op_state loop op2) (const u32 3))
    (let r (call join th))
    (call wait_idle loop pool)
    (call wait_comp loop pool (const u64 1))
    (call assert_eq_u64 (call completion_count loop) (const u64 1))
    (call assert_eq_i64 (call completion_op loop (const u64 0)) op1)
    (call assert_eq_i64 (call completion_error loop (const u64 0)) (const i64 0))
    (let h (call completion_result loop (const u64 0)))
    (call assert_true (gt h (const i64 0)))
    (bytes.free h)
    (call assert_eq_u64 (call clear_completions loop) (const u64 1))
    (return (const unit)))

  (fn find_token
    (params (loop i64) (tok u64)) (ret u64) (effects io alloc abort)
    (let cc (call completion_count loop))
    (let i (const u64 0))
    (let found (const u64 18446744073709551615))
    (while (and (lt i cc) (eq found (const u64 18446744073709551615))) (do
      (if (eq (call completion_token loop i) tok)
        (do (set found i))
        (do))
      (set i (add i (const u64 1)))))
    (call assert_true (ne found (const u64 18446744073709551615)))
    (return found))

  (fn case_shutdown_queued
    (params (loop i64)) (ret unit) (effects io alloc task abort)
    (let ps (call pool_new loop (const u32 1) (const u32 8)))
    (call assert_true (gt ps (const i64 0)))
    (let th (call spawn_io_alloc (fnref release_fifo) (const u64 250)))
    (let op1 (call submit_read_file loop ps {fifo} (const u64 41) (const i64 0)))
    (call assert_true (gt op1 (const i64 0)))
    (call sleep_ms (const u64 30))
    (let op2 (call submit_read_file loop ps {small} (const u64 42) (const i64 0)))
    (call assert_true (gt op2 (const i64 0)))
    (call assert_eq_u64 (call pool_live_jobs ps) (const u64 2))
    (call assert_true (call pool_shutdown ps))
    (let r (call join th))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call wait_comp loop ps (const u64 2))
    (let i1 (call find_token loop (const u64 41)))
    (let i2 (call find_token loop (const u64 42)))
    (call assert_eq_i64 (call completion_op loop i1) op1)
    (call assert_eq_i64 (call completion_error loop i1) (const i64 0))
    (let h (call completion_result loop i1))
    (call assert_true (gt h (const i64 0)))
    (bytes.free h)
    (call assert_eq_i64 (call completion_op loop i2) op2)
    (call assert_eq_i64 (call completion_result loop i2) (const i64 -1))
    (call assert_eq_i64 (call completion_error loop i2) (call ecanceled))
    (call assert_eq_i64 (call completion_error loop i2) (const i64 125))
    (call assert_eq_u64 (call clear_completions loop) (const u64 2))
    (call assert_eq_u64 (call pool_live_jobs ps) (const u64 0))
    (call assert_true (call pool_shutdown ps))
    (call assert_true (call pool_free ps))
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc task abort)
    (let loop (call loop_new))
    (let pool (call pool_new loop (const u32 1) (const u32 16)))
    (call assert_true (gt pool (const i64 0)))
    (call case_deadline_fifo loop pool)
    (call case_cancel_queued loop pool)
    (call case_cancel_running loop pool)
    (call case_direct_queued loop pool)
    (call case_shutdown_queued loop)
    (call assert_eq_u64 (call pool_live_jobs pool) (const u64 0))
    (call assert_eq_u64 (call op_pending_count loop) (const u64 0))
    (call assert_eq_u64 (call completion_count loop) (const u64 0))
    (call assert_true (call pool_free pool))
    (call loop_free loop)
    (call println_string "anio fifo smoke ok")
    (return (const u32 0))))
'''
    return source


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path, label in ((ANIO, "anio module"), (ANIO_FILE, "anio file module")):
        if not path.exists():
            fail(f"{label} missing at {path}")

    env = os.environ.copy()
    old_inc = env.get("ANLANG_INCLUDE_PATH", "")
    env["ANLANG_INCLUDE_PATH"] = (
        f"{STDLIB}:{old_inc}" if old_inc else str(STDLIB)
    )

    perm_test = os.geteuid() != 0
    proc_fd = Path("/proc/self/fd").is_dir()

    with tempfile.TemporaryDirectory(prefix="anio-file-") as td:
        fx = Path(td) / "fx"
        paths = make_paths(fx)
        reset_fixtures(fx, paths, perm_test)
        src = Path(td) / "anio_file_smoke.anl"
        src.write_text(make_source(paths, perm_test, proc_fd), encoding="utf-8")

        # Interpreter
        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=180,
        )
        check_clean("interpreter", interp)
        if b"anio file smoke ok" not in interp.stdout:
            fail("interpreter output missing marker", interp.stdout + interp.stderr)
        verify_outputs("interpreter", fx, paths)

        # Native build
        exe = Path(td) / "anio_file_smoke"
        build = subprocess.run(
            [str(ANLANG), "build", str(src), "-o", str(exe)],
            cwd=str(REPO), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=180,
        )
        check_clean("native build", build)
        if not exe.exists():
            fail("native build did not produce executable")

        reset_fixtures(fx, paths, perm_test)
        native = subprocess.run(
            [str(exe)], cwd=str(REPO), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=180,
        )
        check_clean("native run", native)
        if b"anio file smoke ok" not in native.stdout:
            fail("native output missing marker", native.stdout + native.stderr)
        verify_outputs("native", fx, paths)

        # Native-only FIFO scenarios (blocked worker, true async cancellation)
        fifo_src = Path(td) / "anio_file_fifo_smoke.anl"
        fifo_src.write_text(make_fifo_source(paths), encoding="utf-8")
        fifo_exe = Path(td) / "anio_file_fifo_smoke"
        fifo_build = subprocess.run(
            [str(ANLANG), "build", str(fifo_src), "-o", str(fifo_exe)],
            cwd=str(REPO), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=180,
        )
        check_clean("fifo native build", fifo_build)
        reset_fixtures(fx, paths, perm_test)
        if not paths["fifo"].exists():
            os.mkfifo(paths["fifo"])
        fifo_run = subprocess.run(
            [str(fifo_exe)], cwd=str(REPO), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=60,
        )
        check_clean("fifo native run", fifo_run)
        if b"anio fifo smoke ok" not in fifo_run.stdout:
            fail("fifo output missing marker", fifo_run.stdout + fifo_run.stderr)

        # AddressSanitizer pass on the native main program
        libasan = next((p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                                    "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
                        if Path(p).exists()), None)
        if libasan:
            reset_fixtures(fx, paths, perm_test)
            san_env = env.copy()
            san_env["LD_PRELOAD"] = libasan
            san_env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
            san = subprocess.run(
                [str(exe)], cwd=str(REPO), env=san_env, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=180,
            )
            check_clean("native asan run", san)
            check_no_sanitizer("native asan run", san)
            if b"anio file smoke ok" not in san.stdout:
                fail("asan output missing marker", san.stdout + san.stderr)
            verify_outputs("native asan", fx, paths)

        reset_fixtures(fx, paths, perm_test)

    print("anio file smoke ok (interpreter + native + asan + native fifo)")


if __name__ == "__main__":
    main()
