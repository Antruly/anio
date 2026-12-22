#!/usr/bin/env python3
"""Smoke-test the pure-AnLang io_uring registered fixed-file reuse slice.

The io_uring regular-file SQE route (`anio.file` kinds 25..29) binds
read/write file descriptors into the loop's 64-slot IORING_REGISTER_FILES
table by default and submits them with IOSQE_FIXED_FILE, reusing existing
slots and the existing slot registration/unregistration lifecycle
(`uring_register_file` / loop teardown). Covers, in interpreter and native
modes with identical output:

- fixed read/write reuse (`URING_FILE_FIXED_PASS case=fixed_read_write`):
  repeated writes/reads on one fd reuse one slot, fixed/raw counters advance,
  close releases the slot and the fd;
- slots-full fallback (`case=slots_full_fallback`): 64 occupied slots make the
  next read fall back to the worker pool with recorded reason `8`/`EMFILE`;
  clearing a slot via `uring_register_file` restores fixed routing;
- `ANIO_IO_URING_FILE_DISABLE=1` (`case=file_disable`) keeps reason `4`/
  `EOPNOTSUPP` worker fallback with zero fixed ops;
- `ANIO_IO_URING_DISABLE=1` (`case=ring_disable`) keeps epoll fallback reason
  `1`/`ENOSYS` with zero fixed ops;
- fixed-table diagnostic disable (`case=fixed_unsupported`,
  `ANIO_IO_URING_FILE_FIXED_DISABLE=1`) records reason `7`/`EOPNOTSUPP`;
- `/proc/self/fd` leak checks (`case=fd_leak`) per case and
  interpreter/native output parity (`case=interpreter_native_parity`).

Raw markers: `URING_FILE_FIXED_CAP` (probe and 64-slot capacity) and
`URING_FILE_FIXED_PASS case=...` / `URING_FILE_FIXED_SKIP case=...`.

Run from the repository root:
    python3 tests/anio_uring_file_fixed_smoke.py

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

ENV_KEYS = (
    "ANIO_BACKEND",
    "ANIO_IO_URING_DISABLE",
    "ANIO_IO_URING_FILE_DISABLE",
    "ANIO_IO_URING_FILE_FIXED_DISABLE",
    "ANIO_IO_URING_OPT_DISABLE",
    "ANIO_IO_URING_PBUF_LEGACY",
)

CASES = (
    "capability",
    "fixed_read_write",
    "slots_full_fallback",
    "file_disable",
    "ring_disable",
    "fixed_unsupported",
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
        "write": fx / "fixed_write.txt",
        "slots": fx / "fixed_slots.txt",
        "file_disable": fx / "fixed_file_disable.txt",
        "ring_disable": fx / "fixed_ring_disable.txt",
        "fixed_unsupported": fx / "fixed_unsupported.txt",
    }


def reset_fixtures(fx, paths):
    import shutil
    shutil.rmtree(fx, ignore_errors=True)
    fx.mkdir(parents=True)
    paths["slots"].write_text("slot-data", encoding="utf-8")


def make_source(paths):
    p_write = anl_str(paths["write"])
    p_slots = anl_str(paths["slots"])
    p_file_disable = anl_str(paths["file_disable"])
    p_ring_disable = anl_str(paths["ring_disable"])
    p_fixed_unsupported = anl_str(paths["fixed_unsupported"])
    source = f'''(anl 1
  (module anio_uring_file_fixed_smoke)
  (import "{ANIO}"
    (only loop_new_with_backend loop_free loop_backend loop_fallback_error
          loop_fallback_reason loop_provider_requested
          completion_count completion_op completion_token completion_kind
          completion_result completion_error clear_completions
          io_uring_file_probe io_uring_file_fixed_probe
          uring_file_check uring_file_ops uring_file_fallback_count
          uring_file_fallback_error uring_file_fallback_reason
          uring_file_fixed_active uring_file_fixed_slots_used
          uring_file_fixed_slots uring_file_fixed_ops
          uring_registered_file_ops uring_register_file
          io_uring_pending_requests))
  (import "{ANIO_FILE}"
    (only pool_new pool_free pool_valid pool_loop pool_live_jobs
          pool_file_route pool_file_uring_ops pool_file_fallback_count
          pool_file_fallback_error pool_file_fallback_reason
          submit_open submit_read submit_write submit_close
          (poll file_poll) kind_open kind_write kind_read kind_close))
  (import "{ANIO_URING}"
    (only (io_uring_file_fixed_probe u_io_uring_file_fixed_probe)
          (uring_file_fixed_slots u_uring_file_fixed_slots)))
  (import "std/errno.anl"
    (only eopnotsupp emfile ebadf einval enosys))
  (import "std/env.anl" (only (get env_get) (set env_set)))
  (import "std/os.anl" (only file_open_read fd_close seek))
  (import "std/string.anl" (only println_string line_count))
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
    (call println_string (str.concat "URING_FILE_FIXED_PASS case=" name))
    (return (const unit)))

  (fn print_skip
    (params (name string) (why i64)) (ret unit) (effects io alloc)
    (call println_string (str.concat "URING_FILE_FIXED_SKIP case="
      (str.concat name (str.concat " reason=" (str.from_i64 why)))))
    (return (const unit)))

  (fn check_fd_leak
    (params (before u64) (case_name string)) (ret unit)
    (effects io alloc task abort)
    (let after (call count_fds))
    (call assert_eq_u64 after before)
    (call print_pass "fd_leak")
    (return (const unit)))

  (fn run_capability
    (params) (ret unit) (effects io alloc task abort)
    (let before (call count_fds))
    (let fp (call io_uring_file_fixed_probe))
    (let fp_uring (call u_io_uring_file_fixed_probe))
    (call assert_eq_i64 fp fp_uring)
    (let slots (call uring_file_fixed_slots))
    (let slots_uring (call u_uring_file_fixed_slots))
    (call assert_eq_u32 slots (const u32 64))
    (call assert_eq_u32 slots_uring (const u32 64))
    (call println_string (str.concat "URING_FILE_FIXED_CAP name=probe supported="
      (str.concat (select (eq fp (const i64 0)) "true" "false")
        (str.concat " rc="
          (str.concat (str.from_i64 fp)
            (str.concat " errno="
              (str.concat (str.from_i64 fp)
                (str.concat " slots="
                  (str.from_u64 (cast wrap u64 slots))))))))))
    (call println_string (str.concat "URING_FILE_FIXED_CAP name=slots slots="
      (str.from_u64 (cast wrap u64 slots))))
    (if (eq fp (const i64 0))
      (do (call print_pass "capability"))
      (do (call print_skip "capability" fp)))
    (call check_fd_leak before "capability")
    (return (const unit)))

  (fn run_fixed_read_write
    (params (probe i64) (fp i64)) (ret unit) (effects io alloc task abort)
    (if (and (eq probe (const i64 0)) (eq fp (const i64 0)))
      (do
        (let before (call count_fds))
        (let l (call loop_new_with_backend (const u32 3)))
        (call assert_true (gt l (const i64 0)))
        (if (ne (call loop_backend l) (const u32 3))
          (do
            (call loop_free l)
            (call print_skip "fixed_read_write" (call uring_file_fallback_error l)))
          (do
            (call assert_eq_i64 (call uring_file_check l) (const i64 0))
            (call assert_true (call uring_file_fixed_active l))
            (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 0))
            (let p (call pool_new l (const u32 2) (const u32 16)))
            (call assert_true (gt p (const i64 0)))
            (let oo (call submit_open l p {p_write} "w" (const u64 1) (const i64 0)))
            (call assert_true (gt oo (const i64 0)))
            (call wait_comp l p (const u64 1))
            (let fd1 (call completion_result l (const u64 0)))
            (call assert_true (gt fd1 (const i64 0)))
            (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
            (call assert_eq_u32 (call completion_kind l (const u64 0)) (call kind_open))
            (let cc0 (call clear_completions l))
            (let ow1 (call submit_write l p fd1 "abcde" (const u64 2) (const i64 0)))
            (call assert_true (gt ow1 (const i64 0)))
            (call wait_comp l p (const u64 1))
            (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 5))
            (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
            (call assert_eq_u32 (call completion_kind l (const u64 0)) (call kind_write))
            (let cc1 (call clear_completions l))
            (call assert_true (gt (call uring_file_fixed_ops l) (const u64 0)))
            (call assert_true (gt (call uring_registered_file_ops l) (const u64 0)))
            (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 1))
            (let fops1 (call uring_file_fixed_ops l))
            (let ow2 (call submit_write l p fd1 "fghij" (const u64 3) (const i64 0)))
            (call assert_true (gt ow2 (const i64 0)))
            (call wait_comp l p (const u64 1))
            (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 5))
            (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
            (let cc2 (call clear_completions l))
            (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 1))
            (call assert_eq_u64 (call uring_file_fixed_ops l)
                              (add fops1 (const u64 1)))
            (let oc (call submit_close l p fd1 (const u64 4) (const i64 0)))
            (call assert_true (gt oc (const i64 0)))
            (call wait_comp l p (const u64 1))
            (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 0))
            (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
            (call assert_eq_u32 (call completion_kind l (const u64 0)) (call kind_close))
            (let cc3 (call clear_completions l))
            (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 0))
            (let ora (call submit_open l p {p_write} "r" (const u64 5) (const i64 0)))
            (call assert_true (gt ora (const i64 0)))
            (call wait_comp l p (const u64 1))
            (let rfd (call completion_result l (const u64 0)))
            (call assert_true (gt rfd (const i64 0)))
            (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
            (let cc4 (call clear_completions l))
            (let rb (bytes.new (const u64 16)))
            (call assert_true (bytes.set_len rb (const u64 16)))
            (let or1 (call submit_read l p rfd rb (const u64 0) (const u64 5)
                           (const u64 6) (const i64 0)))
            (call assert_true (gt or1 (const i64 0)))
            (call wait_comp l p (const u64 1))
            (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 5))
            (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
            (call assert_eq_u32 (call completion_kind l (const u64 0)) (call kind_read))
            (call assert_eq_string (bytes.slice_to_string rb (const u64 0) (const u64 5))
                                   "abcde")
            (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 1))
            (let cc5 (call clear_completions l))
            (let fops2 (call uring_file_fixed_ops l))
            (let or2 (call submit_read l p rfd rb (const u64 5) (const u64 5)
                           (const u64 7) (const i64 0)))
            (call assert_true (gt or2 (const i64 0)))
            (call wait_comp l p (const u64 1))
            (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 5))
            (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
            (call assert_eq_string (bytes.slice_to_string rb (const u64 0) (const u64 10))
                                   "abcdefghij")
            (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 1))
            (call assert_eq_u64 (call uring_file_fixed_ops l)
                              (add fops2 (const u64 1)))
            (let cc6 (call clear_completions l))
            (let orc (call submit_close l p rfd (const u64 8) (const i64 0)))
            (call assert_true (gt orc (const i64 0)))
            (call wait_comp l p (const u64 1))
            (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 0))
            (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
            (let cc7 (call clear_completions l))
            (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 0))
            (call assert_eq_u64 (call uring_file_fallback_count l) (const u64 0))
            (call assert_eq_i64 (call uring_file_fallback_error l) (const i64 0))
            (call assert_eq_u32 (call uring_file_fallback_reason l) (const u32 0))
            (call assert_eq_u64 (call uring_file_ops l) (const u64 8))
            (call assert_eq_u32 (call pool_file_route p) (const u32 2))
            (call assert_eq_u64 (call pool_file_fallback_count p) (const u64 0))
            (call assert_true (gt (call pool_file_uring_ops p) (const u64 0)))
            (call assert_eq_u64 (call pool_live_jobs p) (const u64 0))
            (call assert_eq_u64 (call io_uring_pending_requests l) (const u64 0))
            (bytes.free rb)
            (call assert_true (call pool_free p))
            (call loop_free l)
            (call check_fd_leak before "fixed_read_write")
            (call print_pass "fixed_read_write"))))
      (do
        (if (ne probe (const i64 0))
          (do (call print_skip "fixed_read_write" probe))
          (do (call print_skip "fixed_read_write" fp)))))
    (return (const unit)))

  (fn run_slots_full_fallback
    (params (probe i64) (fp i64)) (ret unit) (effects io alloc task abort)
    (if (and (eq probe (const i64 0)) (eq fp (const i64 0)))
      (do
        (let before (call count_fds))
        (let l (call loop_new_with_backend (const u32 3)))
        (call assert_true (gt l (const i64 0)))
        (call assert_eq_u32 (call loop_backend l) (const u32 3))
        (call assert_eq_i64 (call uring_file_check l) (const i64 0))
        (call assert_true (call uring_file_fixed_active l))
        (let fds (bytes.new (const u64 512)))
        (call assert_true (bytes.set_len fds (const u64 512)))
        (let i (const u64 0))
        (while (lt i (const u64 64)) (do
          (let fd (call file_open_read {p_slots}))
          (call assert_true (gt fd (const i64 0)))
          (call assert_true (call uring_register_file l (cast wrap u32 i) fd))
          (let w (bytes.store_u64_le fds (mul i (const u64 8)) (cast wrap u64 fd)))
          (set i (add i (const u64 1)))))
        (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 64))
        (let p (call pool_new l (const u32 2) (const u32 8)))
        (call assert_true (gt p (const i64 0)))
        (let extra (call file_open_read {p_slots}))
        (call assert_true (gt extra (const i64 0)))
        (let b1 (bytes.new (const u64 32)))
        (call assert_true (bytes.set_len b1 (const u64 32)))
        (let o1 (call submit_read l p extra b1 (const u64 0) (const u64 9)
                      (const u64 10) (const i64 0)))
        (call assert_true (gt o1 (const i64 0)))
        (call wait_comp l p (const u64 1))
        (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 9))
        (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
        (call assert_eq_string (bytes.slice_to_string b1 (const u64 0) (const u64 9))
                               "slot-data")
        (let cc0 (call clear_completions l))
        (call assert_true (gt (call uring_file_fallback_count l) (const u64 0)))
        (call assert_eq_u32 (call uring_file_fallback_reason l) (const u32 8))
        (call assert_eq_i64 (call uring_file_fallback_error l) (call emfile))
        (call assert_eq_u32 (call pool_file_route p) (const u32 1))
        (call assert_true (gt (call pool_file_fallback_count p) (const u64 0)))
        (call assert_eq_u32 (call pool_file_fallback_reason p) (const u32 8))
        (call assert_eq_i64 (call pool_file_fallback_error p) (call emfile))
        (let fb_before (call uring_file_fallback_count l))
        (let sk1 (call seek extra (const i64 0) (const u32 0)))
        (call assert_eq_i64 sk1 (const i64 0))
        (call assert_true (call uring_register_file l (const u32 0) (const i64 -1)))
        (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 63))
        (let b2 (bytes.new (const u64 32)))
        (call assert_true (bytes.set_len b2 (const u64 32)))
        (let o2 (call submit_read l p extra b2 (const u64 0) (const u64 9)
                      (const u64 11) (const i64 0)))
        (call assert_true (gt o2 (const i64 0)))
        (call wait_comp l p (const u64 1))
        (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 9))
        (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
        (call assert_eq_string (bytes.slice_to_string b2 (const u64 0) (const u64 9))
                               "slot-data")
        (let cc1 (call clear_completions l))
        (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 64))
        (call assert_true (gt (call uring_file_fixed_ops l) (const u64 0)))
        (call assert_eq_u64 (call uring_file_fallback_count l) fb_before)
        (call assert_eq_u32 (call pool_file_route p) (const u32 2))
        (let oct (call submit_close l p extra (const u64 12) (const i64 0)))
        (call assert_true (gt oct (const i64 0)))
        (call wait_comp l p (const u64 1))
        (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 0))
        (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
        (let cc2 (call clear_completions l))
        (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 63))
        (call assert_eq_u64 (call pool_live_jobs p) (const u64 0))
        (call assert_eq_u64 (call io_uring_pending_requests l) (const u64 0))
        (call assert_true (call pool_free p))
        (call loop_free l)
        (let j (const u64 0))
        (while (lt j (const u64 64)) (do
          (let fdv (cast wrap i64 (bytes.load_u64_le fds (mul j (const u64 8)) (const u64 0))))
          (if (gt fdv (const i64 0))
            (do (let cl (call fd_close fdv)) (do (const unit)))
            (do (const unit)))
          (set j (add j (const u64 1)))))
        (bytes.free fds)
        (bytes.free b1)
        (bytes.free b2)
        (call check_fd_leak before "slots_full_fallback")
        (call print_pass "slots_full_fallback"))
      (do
        (if (ne probe (const i64 0))
          (do (call print_skip "slots_full_fallback" probe))
          (do (call print_skip "slots_full_fallback" fp)))))
    (return (const unit)))

  (fn run_file_disable
    (params (probe i64)) (ret unit) (effects io alloc task abort)
    (if (eq probe (const i64 0))
      (do
        (let before (call count_fds))
        (let set0 (call env_set "ANIO_IO_URING_FILE_DISABLE" "1"))
        (call assert_eq_i64 (call io_uring_file_fixed_probe) (call eopnotsupp))
        (let l (call loop_new_with_backend (const u32 3)))
        (call assert_true (gt l (const i64 0)))
        (call assert_eq_u32 (call loop_backend l) (const u32 3))
        (call assert_false (call uring_file_fixed_active l))
        (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 0))
        (call assert_eq_u64 (call uring_file_fixed_ops l) (const u64 0))
        (call assert_eq_i64 (call uring_file_check l) (call eopnotsupp))
        (call assert_eq_u32 (call uring_file_fallback_reason l) (const u32 4))
        (call assert_eq_i64 (call uring_file_fallback_error l) (call eopnotsupp))
        (let p (call pool_new l (const u32 2) (const u32 8)))
        (call assert_true (gt p (const i64 0)))
        (let oo (call submit_open l p {p_file_disable} "w" (const u64 1) (const i64 0)))
        (call assert_true (gt oo (const i64 0)))
        (call wait_comp l p (const u64 1))
        (let fd (call completion_result l (const u64 0)))
        (call assert_true (gt fd (const i64 0)))
        (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
        (let cc0 (call clear_completions l))
        (let ow (call submit_write l p fd "x" (const u64 2) (const i64 0)))
        (call assert_true (gt ow (const i64 0)))
        (call wait_comp l p (const u64 1))
        (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 1))
        (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
        (let cc1 (call clear_completions l))
        (let oc (call submit_close l p fd (const u64 3) (const i64 0)))
        (call assert_true (gt oc (const i64 0)))
        (call wait_comp l p (const u64 1))
        (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 0))
        (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
        (let cc2 (call clear_completions l))
        (call assert_eq_u64 (call uring_file_ops l) (const u64 0))
        (call assert_eq_u64 (call uring_file_fixed_ops l) (const u64 0))
        (call assert_true (gt (call uring_file_fallback_count l) (const u64 0)))
        (call assert_eq_u32 (call uring_file_fallback_reason l) (const u32 4))
        (call assert_eq_i64 (call uring_file_fallback_error l) (call eopnotsupp))
        (call assert_eq_u32 (call pool_file_route p) (const u32 1))
        (call assert_true (gt (call pool_file_fallback_count p) (const u64 0)))
        (call assert_eq_u32 (call pool_file_fallback_reason p) (const u32 4))
        (call assert_eq_i64 (call pool_file_fallback_error p) (call eopnotsupp))
        (call assert_eq_u64 (call pool_live_jobs p) (const u64 0))
        (call assert_true (call pool_free p))
        (call loop_free l)
        (let set1 (call env_set "ANIO_IO_URING_FILE_DISABLE" "0"))
        (call check_fd_leak before "file_disable")
        (call print_pass "file_disable"))
      (do (call print_skip "file_disable" probe)))
    (return (const unit)))

  (fn run_ring_disable
    (params) (ret unit) (effects io alloc task abort)
    (let before (call count_fds))
    (let set0 (call env_set "ANIO_IO_URING_DISABLE" "1"))
    (call assert_eq_i64 (call io_uring_file_fixed_probe) (call enosys))
    (let l (call loop_new_with_backend (const u32 3)))
    (call assert_true (gt l (const i64 0)))
    (call assert_eq_u32 (call loop_backend l) (const u32 1))
    (call assert_eq_u32 (call loop_provider_requested l) (const u32 3))
    (call assert_eq_i64 (call loop_fallback_error l) (call enosys))
    (call assert_eq_u32 (call loop_fallback_reason l) (const u32 1))
    (call assert_false (call uring_file_fixed_active l))
    (call assert_eq_u32 (call uring_file_fixed_slots_used l) (const u32 0))
    (call assert_eq_u64 (call uring_file_fixed_ops l) (const u64 0))
    (let p (call pool_new l (const u32 2) (const u32 8)))
    (call assert_true (gt p (const i64 0)))
    (let oo (call submit_open l p {p_ring_disable} "w" (const u64 1) (const i64 0)))
    (call assert_true (gt oo (const i64 0)))
    (call wait_comp l p (const u64 1))
    (let fd (call completion_result l (const u64 0)))
    (call assert_true (gt fd (const i64 0)))
    (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
    (let cc0 (call clear_completions l))
    (let ow (call submit_write l p fd "y" (const u64 2) (const i64 0)))
    (call assert_true (gt ow (const i64 0)))
    (call wait_comp l p (const u64 1))
    (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 1))
    (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
    (let cc1 (call clear_completions l))
    (let oc (call submit_close l p fd (const u64 3) (const i64 0)))
    (call assert_true (gt oc (const i64 0)))
    (call wait_comp l p (const u64 1))
    (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 0))
    (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
    (let cc2 (call clear_completions l))
    (call assert_eq_u64 (call uring_file_ops l) (const u64 0))
    (call assert_eq_u64 (call uring_file_fixed_ops l) (const u64 0))
    (call assert_true (gt (call uring_file_fallback_count l) (const u64 0)))
    (call assert_eq_u32 (call uring_file_fallback_reason l) (const u32 1))
    (call assert_eq_i64 (call uring_file_fallback_error l) (call enosys))
    (call assert_eq_u32 (call pool_file_route p) (const u32 1))
    (call assert_eq_u32 (call pool_file_fallback_reason p) (const u32 1))
    (call assert_eq_i64 (call pool_file_fallback_error p) (call enosys))
    (call assert_eq_u64 (call pool_live_jobs p) (const u64 0))
    (call assert_true (call pool_free p))
    (call loop_free l)
    (let set1 (call env_set "ANIO_IO_URING_DISABLE" "0"))
    (call check_fd_leak before "ring_disable")
    (call print_pass "ring_disable")
    (return (const unit)))

  (fn run_fixed_unsupported
    (params (probe i64)) (ret unit) (effects io alloc task abort)
    (if (eq probe (const i64 0))
      (do
        (let before (call count_fds))
        (let set0 (call env_set "ANIO_IO_URING_FILE_FIXED_DISABLE" "1"))
        (call assert_eq_i64 (call io_uring_file_fixed_probe) (call eopnotsupp))
        (let l (call loop_new_with_backend (const u32 3)))
        (call assert_true (gt l (const i64 0)))
        (call assert_eq_u32 (call loop_backend l) (const u32 3))
        (call assert_false (call uring_file_fixed_active l))
        (call assert_eq_i64 (call uring_file_check l) (call eopnotsupp))
        (call assert_eq_u32 (call uring_file_fallback_reason l) (const u32 7))
        (call assert_eq_i64 (call uring_file_fallback_error l) (call eopnotsupp))
        (let p (call pool_new l (const u32 2) (const u32 8)))
        (call assert_true (gt p (const i64 0)))
        (let oo (call submit_open l p {p_fixed_unsupported} "w"
                      (const u64 1) (const i64 0)))
        (call assert_true (gt oo (const i64 0)))
        (call wait_comp l p (const u64 1))
        (let fd (call completion_result l (const u64 0)))
        (call assert_true (gt fd (const i64 0)))
        (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
        (let cc0 (call clear_completions l))
        (let ow (call submit_write l p fd "z" (const u64 2) (const i64 0)))
        (call assert_true (gt ow (const i64 0)))
        (call wait_comp l p (const u64 1))
        (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 1))
        (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
        (let cc1 (call clear_completions l))
        (let oc (call submit_close l p fd (const u64 3) (const i64 0)))
        (call assert_true (gt oc (const i64 0)))
        (call wait_comp l p (const u64 1))
        (call assert_eq_i64 (call completion_result l (const u64 0)) (const i64 0))
        (call assert_eq_i64 (call completion_error l (const u64 0)) (const i64 0))
        (let cc2 (call clear_completions l))
        (call assert_eq_u64 (call uring_file_ops l) (const u64 0))
        (call assert_eq_u64 (call uring_file_fixed_ops l) (const u64 0))
        (call assert_true (gt (call uring_file_fallback_count l) (const u64 0)))
        (call assert_eq_u32 (call uring_file_fallback_reason l) (const u32 7))
        (call assert_eq_i64 (call uring_file_fallback_error l) (call eopnotsupp))
        (call assert_eq_u32 (call pool_file_route p) (const u32 1))
        (call assert_true (gt (call pool_file_fallback_count p) (const u64 0)))
        (call assert_eq_u32 (call pool_file_fallback_reason p) (const u32 7))
        (call assert_eq_i64 (call pool_file_fallback_error p) (call eopnotsupp))
        (call assert_eq_u64 (call pool_live_jobs p) (const u64 0))
        (call assert_true (call pool_free p))
        (call loop_free l)
        (let set1 (call env_set "ANIO_IO_URING_FILE_FIXED_DISABLE" "0"))
        (call check_fd_leak before "fixed_unsupported")
        (call print_pass "fixed_unsupported"))
      (do (call print_skip "fixed_unsupported" probe)))
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc task abort)
    (let which (call env_get "URING_FILE_FIXED_CASE"))
    (let probe (call io_uring_file_probe))
    (let fp (call io_uring_file_fixed_probe))
    (if (str.eq which "capability")
      (do (call run_capability))
      (do))
    (if (str.eq which "fixed_read_write")
      (do (call run_fixed_read_write probe fp))
      (do))
    (if (str.eq which "slots_full_fallback")
      (do (call run_slots_full_fallback probe fp))
      (do))
    (if (str.eq which "file_disable")
      (do (call run_file_disable probe))
      (do))
    (if (str.eq which "ring_disable")
      (do (call run_ring_disable))
      (do))
    (if (str.eq which "fixed_unsupported")
      (do (call run_fixed_unsupported probe))
      (do))
    (call println_string "anio uring file fixed smoke ok")
    (return (const u32 0))))
'''
    return source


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
    src = tmp / "anio_uring_file_fixed_smoke.anl"
    src.write_text(source, encoding="utf-8")
    env = base_env()

    exe = tmp / "anio_uring_file_fixed_smoke"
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
        case_env["URING_FILE_FIXED_CASE"] = case
        interp = subprocess.run(
            [str(ANLANG), "run", str(src)],
            cwd=str(REPO), env=case_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
        )
        check_clean(f"interpreter/{case}", interp)
        iout = strip_interp_rc(interp.stdout)
        if b"anio uring file fixed smoke ok" not in iout:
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
    print("URING_FILE_FIXED_PASS case=interpreter_native_parity")
    return texts, combined, libasan is not None


def parse_kv(line):
    return dict(p.split("=", 1) for p in line.split()[1:])


def validate_markers(texts):
    cap_text = texts["capability"]
    cap = None
    slot_line = None
    for line in cap_text.splitlines():
        if line.startswith("URING_FILE_FIXED_CAP name=probe "):
            parts = parse_kv(line)
            cap = parts
        if line.startswith("URING_FILE_FIXED_CAP name=slots "):
            slot_line = parse_kv(line)
    if cap is None:
        fail("missing URING_FILE_FIXED_CAP probe line", cap_text)
    if slot_line is None or int(slot_line["slots"]) != 64:
        fail(f"missing/bad URING_FILE_FIXED_CAP slots line: {slot_line}",
             cap_text)
    rc = int(cap["rc"])
    errno = int(cap["errno"])
    supported = cap["supported"] == "true"
    slots = int(cap["slots"])
    if slots != 64:
        fail(f"URING_FILE_FIXED_CAP slots != 64: {cap}", cap_text)
    if rc == 0:
        if not supported or errno != 0:
            fail(f"fixed probe rc=0 inconsistent: {cap}", cap_text)
    else:
        if supported or errno != rc or errno <= 0:
            fail(f"fixed probe rc={rc} inconsistent: {cap}", cap_text)

    passed = {case: set() for case in CASES}
    skipped = {case: set() for case in CASES}
    for case in CASES:
        for line in texts[case].splitlines():
            if line.startswith("URING_FILE_FIXED_PASS case="):
                passed[case].add(line.split("case=", 1)[1].strip())
            if line.startswith("URING_FILE_FIXED_SKIP case="):
                skipped[case].add(line.split("case=", 1)[1].strip().split()[0])
        if "fd_leak" not in passed[case]:
            fail(f"case={case} missing URING_FILE_FIXED_PASS case=fd_leak",
                 texts[case])
    if rc == 0:
        required = {
            "capability": "capability",
            "fixed_read_write": "fixed_read_write",
            "slots_full_fallback": "slots_full_fallback",
            "file_disable": "file_disable",
            "ring_disable": "ring_disable",
            "fixed_unsupported": "fixed_unsupported",
        }
        for case, marker in required.items():
            if marker not in passed[case]:
                fail(f"missing URING_FILE_FIXED_PASS case={marker}",
                     texts[case])
        if any(skipped.values()):
            fail(f"fixed probe succeeded but emitted SKIP: {skipped}")
    else:
        for name in ("fixed_read_write", "slots_full_fallback",
                     "file_disable", "fixed_unsupported"):
            if name not in skipped[name]:
                fail(f"fixed probe failed but missing SKIP case={name}",
                     texts[name])
        if "ring_disable" not in passed["ring_disable"]:
            fail("ring_disable should pass with ANIO_IO_URING_DISABLE=1",
                 texts["ring_disable"])


def main():
    if not ANLANG.exists():
        fail(f"anlangc missing at {ANLANG}; build {ANLANG_ROOT} first")
    if not STDLIB.exists():
        fail(f"AnLang stdlib missing at {STDLIB}")
    for path in (ANIO, ANIO_FILE, ANIO_URING):
        if not path.exists():
            fail(f"anio module missing at {path}")
    with tempfile.TemporaryDirectory(prefix="anio-uring-file-fixed-") as td:
        texts, combined, asan = run_functional(Path(td))
    validate_markers(texts)
    print("sanitizer check:",
          "LSan/ASan preload" if asan else "libasan not found (skipped)")
    print("anio uring file fixed smoke ok (interpreter + native parity, raw "
          "URING_FILE_FIXED_CAP/URING_FILE_FIXED_PASS markers)")


if __name__ == "__main__":
    main()
