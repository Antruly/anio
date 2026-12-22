#!/usr/bin/env python3
"""Smoke-test the pure-AnLang anio.simd SIMD scan/copy slice.

Runs a generated AnLang program in interpreter (`anlangc run`) and native
(`anlangc build`) modes with line-by-line identical output, plus a native
`--cpu native` build and an AddressSanitizer/LeakSanitizer native pass when
libasan is available. Covers:

- runtime feature check: feature-bit constants, `features`/`available`/
  `vector_width`/`path`, runtime `ANIO_SIMD_DISABLE` toggling (1/nonzero
  forces scalar, 0/unset selects SIMD) and restore;
- scans: `find_byte`, `find_any`, `find_newline`, `count_byte`,
  `find_header_end` (CRLF/LF blank-line terminator), `classify_mask`,
  `byte_in_class`, `find_class`, with scalar-vs-SIMD parity and specific
  expected offsets across boundaries (0, 16, 32, tail, absent, from beyond end,
  set larger than 8 bytes, high bytes/zero);
- UTF-8 validation: valid ASCII/multibyte sequences, invalid vectors
  (continuation, overlong, surrogate, > U+10FFFF, truncated, bad tail) and
  cross-checking against AnLangCode `std.utf8.valid`;
- small-buffer copy/fill (`copy_bytes`, `fill_bytes`): scalar-vs-SIMD parity,
  boundary lengths/offsets, byte masking, and invalid handle/range rejection
  without modifying the destination;
- batched checksum/hash helpers (`fnv1a64`, `adler32`) matching the scalar
  references and AnLangCode `std.hash`;
- `/proc/self/fd` leak check, per-case `SIMD_SCAN_PASS case=...` markers,
  `SIMD_SCAN_CAPS`/`SIMD_SCAN_DIGEST` lines and the final `SIMD_SCAN_OK`.

The driver also runs the same program with `ANIO_SIMD_DISABLE=1` in
interpreter and native modes and verifies caps `features=1 path=0 width=0`
plus identical digest lines (scalar reference parity).

Run from the repository root:
    python3 tests/anio_simd_scan_smoke.py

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
ANIO_SIMD = REPO / "src" / "anio_simd.anl"

CASES = (
    "capabilities",
    "find_scan",
    "classify",
    "header_newline",
    "utf8",
    "copy_fill",
    "checksum",
    "fd_leak",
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
    env.pop("ANIO_SIMD_DISABLE", None)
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


def normalize_output(out):
    """Drop the interpreter's trailing return-value line, if present."""
    if out.endswith(b"\n0\n"):
        return out[:-2]
    if out == b"0\n":
        return b""
    return out


def make_source():
    simd = str(ANIO_SIMD)
    source = f'''(anl 1
  (module anio_simd_scan_smoke)
  (import "{simd}"
    (only feature_none feature_scalar feature_u8x16 feature_u8x32
          scalar_forced features available vector_width path
          find_byte scalar_find_byte find_any scalar_find_any
          count_byte scalar_count_byte find_newline scalar_find_newline
          find_header_end scalar_find_header_end
          class_control class_space class_digit class_alpha class_non_ascii
          byte_in_class classify_mask scalar_classify_mask
          find_class scalar_find_class
          utf8_valid scalar_utf8_valid utf8_invalid_index
          scalar_utf8_invalid_index
          copy_bytes scalar_copy_bytes fill_bytes scalar_fill_bytes
          fnv1a64 scalar_fnv1a64 adler32 scalar_adler32))
  (import "std/env.anl" (only (get env_get) (set env_set)))
  (import "std/fs.anl" (only list_dir))
  (import "std/hash.anl"
    (only (fnv1a_u64 hash_fnv1a_u64) (adler32 hash_adler32)))
  (import "std/utf8.anl" (only valid))
  (import "std/io.anl" (only println_u64))
  (import "std/string.anl"
    (only println_string repeat parse_u64 line_count))
  (import "std/testing.anl"
    (only assert_true assert_false assert_eq_u64 assert_eq_u32
          assert_eq_string))

  (fn pass_case
    (params (name string)) (ret unit) (effects io alloc)
    (call println_string (str.concat "SIMD_SCAN_PASS case=" name))
    (return (const unit)))

  (fn count_fds
    (params) (ret u64) (effects io alloc)
    (return (call line_count (call list_dir "/proc/self/fd"))))

  (fn hex_val
    (params (c u8)) (ret u32) (effects)
    (if (and (ge c (const u8 48)) (le c (const u8 57)))
      (do (return (cast wrap u32 (sub c (const u8 48)))))
      (do))
    (if (and (ge c (const u8 97)) (le c (const u8 102)))
      (do (return (add (const u32 10)
                       (cast wrap u32 (sub c (const u8 97))))))
      (do))
    (return (add (const u32 10) (cast wrap u32 (sub c (const u8 65))))))

  (fn hex_string
    (params (hx string)) (ret string) (effects alloc)
    (let n (str.len hx))
    (let h (bytes.new (const u64 64)))
    (let i (const u64 0))
    (while (lt i n) (do
      (let hi (call hex_val (str.byte_at hx i)))
      (let lo (call hex_val (str.byte_at hx (add i (const u64 1)))))
      (let b (add (shl hi (const u32 4)) lo))
      (let ok (bytes.append_u8 h b))
      (set i (add i (const u64 2)))))
    (let s (bytes.to_string h))
    (bytes.free h)
    (return s))

  (fn bytes_equal
    (params (a i64) (b i64)) (ret bool) (effects alloc)
    (if (not (bytes.is_live a))
      (do (return (const bool false)))
      (do))
    (if (not (bytes.is_live b))
      (do (return (const bool false)))
      (do))
    (let n (bytes.len a))
    (if (ne n (bytes.len b))
      (do (return (const bool false)))
      (do))
    (let i (const u64 0))
    (let ok (const bool true))
    (while (and ok (lt i n)) (do
      (if (ne (bytes.get_u8 a i (const u32 0))
              (bytes.get_u8 b i (const u32 0)))
        (do (set ok (const bool false)))
        (do))
      (set i (add i (const u64 1)))))
    (return ok))

  (fn expect_find_byte
    (params (s string) (b u32) (from u64) (want u64))
    (ret unit) (effects io alloc abort)
    (call assert_eq_u64 (call find_byte s b from) want)
    (call assert_eq_u64 (call scalar_find_byte s b from) want)
    (return (const unit)))

  (fn expect_find_any
    (params (s string) (set string) (from u64) (want u64))
    (ret unit) (effects io alloc abort)
    (call assert_eq_u64 (call find_any s set from) want)
    (call assert_eq_u64 (call scalar_find_any s set from) want)
    (return (const unit)))

  (fn expect_find_newline
    (params (s string) (from u64) (want u64))
    (ret unit) (effects io alloc abort)
    (call assert_eq_u64 (call find_newline s from) want)
    (call assert_eq_u64 (call scalar_find_newline s from) want)
    (return (const unit)))

  (fn expect_header_end
    (params (s string) (from u64) (want u64))
    (ret unit) (effects io alloc abort)
    (call assert_eq_u64 (call find_header_end s from) want)
    (call assert_eq_u64 (call scalar_find_header_end s from) want)
    (return (const unit)))

  (fn expect_class
    (params (b u32) (kind u32) (want bool)) (ret unit) (effects abort)
    (if want
      (do (call assert_true (call byte_in_class b kind)))
      (do (call assert_false (call byte_in_class b kind))))
    (return (const unit)))

  (fn test_capabilities
    (params) (ret unit) (effects io alloc abort)
    (call assert_eq_u32 (call feature_none) (const u32 0))
    (call assert_eq_u32 (call feature_scalar) (const u32 1))
    (call assert_eq_u32 (call feature_u8x16) (const u32 2))
    (call assert_eq_u32 (call feature_u8x32) (const u32 4))
    (let orig (call env_get "ANIO_SIMD_DISABLE"))
    (let f0 (call features))
    (let av0 (call available))
    (let w0 (call vector_width))
    (let p0 (call path))
    (if (call scalar_forced)
      (do
        (call assert_eq_u32 f0 (const u32 1))
        (call assert_false av0)
        (call assert_eq_u32 w0 (const u32 0))
        (call assert_eq_u32 p0 (const u32 0)))
      (do
        (call assert_eq_u32 f0 (const u32 7))
        (call assert_true av0)
        (call assert_eq_u32 w0 (const u32 32))
        (call assert_eq_u32 p0 (const u32 1))))
    ;; Runtime toggle: nonzero disables SIMD, "0" re-enables it.
    (let s1 (call env_set "ANIO_SIMD_DISABLE" "1"))
    (call assert_true s1)
    (call assert_eq_u32 (call features) (const u32 1))
    (call assert_false (call available))
    (call assert_eq_u32 (call vector_width) (const u32 0))
    (call assert_eq_u32 (call path) (const u32 0))
    (call expect_find_byte "abcdef" (const u32 100) (const u64 0) (const u64 3))
    (let s2 (call env_set "ANIO_SIMD_DISABLE" "2"))
    (call assert_true s2)
    (call assert_eq_u32 (call features) (const u32 1))
    (let s3 (call env_set "ANIO_SIMD_DISABLE" "0"))
    (call assert_true s3)
    (call assert_eq_u32 (call features) (const u32 7))
    (call assert_true (call available))
    (call assert_eq_u32 (call vector_width) (const u32 32))
    (call assert_eq_u32 (call path) (const u32 1))
    (call expect_find_byte "abcdef" (const u32 100) (const u64 0) (const u64 3))
    (let sr (call env_set "ANIO_SIMD_DISABLE" orig))
    (call assert_true sr)
    (call assert_eq_u32 (call features) f0)
    (call assert_eq_u32 (call vector_width) w0)
    (call assert_eq_u32 (call path) p0)
    (let line "SIMD_SCAN_CAPS features=")
    (set line (str.concat line
      (str.from_u64 (cast wrap u64 (call features)))))
    (set line (str.concat line " path="))
    (set line (str.concat line
      (str.from_u64 (cast wrap u64 (call path)))))
    (set line (str.concat line " width="))
    (set line (str.concat line
      (str.from_u64 (cast wrap u64 (call vector_width)))))
    (call println_string line)
    (call pass_case "capabilities")
    (return (const unit)))

  (fn test_find_scan
    (params) (ret unit) (effects io alloc abort)
    (let long (call repeat "0123456789abcdef" (const u64 8)))
    (let bin (call hex_string "0001020a0d0a7f80ff41"))
    (call expect_find_byte "" (const u32 97) (const u64 0)
          (const u64 18446744073709551615))
    (call expect_find_byte "hello world" (const u32 111) (const u64 0)
          (const u64 4))
    (call expect_find_byte long (const u32 102) (const u64 0)
          (const u64 15))
    (call expect_find_byte long (const u32 102) (const u64 16)
          (const u64 31))
    (call expect_find_byte long (const u32 70) (const u64 0)
          (const u64 18446744073709551615))
    (call expect_find_byte long (const u32 102) (const u64 128)
          (const u64 18446744073709551615))
    (call expect_find_byte bin (const u32 65) (const u64 0)
          (const u64 9))
    (call expect_find_byte bin (const u32 128) (const u64 0)
          (const u64 7))
    (call expect_find_byte bin (const u32 0) (const u64 1)
          (const u64 18446744073709551615))
    (call expect_find_any long "ae" (const u64 0) (const u64 10))
    (call expect_find_any long "ae" (const u64 11) (const u64 14))
    (call expect_find_any long "ae" (const u64 15) (const u64 26))
    (call expect_find_any long "0123456789" (const u64 0) (const u64 0))
    (call expect_find_any long "" (const u64 0)
          (const u64 18446744073709551615))
    (let setbin (call hex_string "000aff"))
    (call expect_find_any bin setbin (const u64 0) (const u64 0))
    (call expect_find_any bin setbin (const u64 1) (const u64 3))
    (call expect_find_any bin setbin (const u64 4) (const u64 5))
    (call expect_find_any bin setbin (const u64 6) (const u64 8))
    (call expect_find_any bin setbin (const u64 9)
          (const u64 18446744073709551615))
    (call assert_eq_u64 (call count_byte long (const u32 102))
          (const u64 8))
    (call assert_eq_u64 (call scalar_count_byte long (const u32 102))
          (const u64 8))
    (call assert_eq_u64 (call count_byte long (const u32 70))
          (const u64 0))
    (call assert_eq_u64 (call count_byte bin (const u32 10))
          (const u64 2))
    (call assert_eq_u64 (call count_byte bin (const u32 65))
          (const u64 1))
    (call assert_eq_u64 (call count_byte "" (const u32 65))
          (const u64 0))
    ;; Cross-check parity on bounded slices of the 0..255 byte alphabet.
    (let allbytes (call hex_string "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff"))
    (let lens "0:7:15:16:31:32:33:47:64:65:96:127")
    (let li (const u64 0))
    (let ln (str.len lens))
    (while (lt li ln) (do
      (let slen (call parse_u64 (str.slice lens li (const u64 2))))
      (set li (add li (const u64 3)))
      (let s (str.slice allbytes (const u64 0) slen))
      (call assert_eq_u64 (call find_byte s (const u32 65) (const u64 0))
            (call scalar_find_byte s (const u32 65) (const u64 0)))
      (call assert_eq_u64 (call find_byte s (const u32 0) slen)
            (call scalar_find_byte s (const u32 0) slen))
      (call assert_eq_u64 (call find_any s "ae" (const u64 0))
            (call scalar_find_any s "ae" (const u64 0)))
      (call assert_eq_u64 (call find_any s setbin (const u64 0))
            (call scalar_find_any s setbin (const u64 0)))
      (call assert_eq_u64 (call find_newline s (const u64 0))
            (call scalar_find_newline s (const u64 0)))
      (call assert_eq_u64 (call count_byte s (const u32 65))
            (call scalar_count_byte s (const u32 65)))))
    (call pass_case "find_scan")
    (return (const unit)))

  (fn test_classify
    (params) (ret unit) (effects io alloc abort)
    (call assert_eq_u32 (call class_control) (const u32 1))
    (call assert_eq_u32 (call class_space) (const u32 2))
    (call assert_eq_u32 (call class_digit) (const u32 3))
    (call assert_eq_u32 (call class_alpha) (const u32 4))
    (call assert_eq_u32 (call class_non_ascii) (const u32 5))
    (let kc (call class_control))
    (let ks (call class_space))
    (let kd (call class_digit))
    (let ka (call class_alpha))
    (let kn (call class_non_ascii))
    (call expect_class (const u32 0) kc (const bool true))
    (call expect_class (const u32 31) kc (const bool true))
    (call expect_class (const u32 127) kc (const bool true))
    (call expect_class (const u32 32) kc (const bool false))
    (call expect_class (const u32 128) kc (const bool false))
    (call expect_class (const u32 9) ks (const bool true))
    (call expect_class (const u32 13) ks (const bool true))
    (call expect_class (const u32 32) ks (const bool true))
    (call expect_class (const u32 8) ks (const bool false))
    (call expect_class (const u32 14) ks (const bool false))
    (call expect_class (const u32 48) kd (const bool true))
    (call expect_class (const u32 57) kd (const bool true))
    (call expect_class (const u32 47) kd (const bool false))
    (call expect_class (const u32 58) kd (const bool false))
    (call expect_class (const u32 65) ka (const bool true))
    (call expect_class (const u32 122) ka (const bool true))
    (call expect_class (const u32 64) ka (const bool false))
    (call expect_class (const u32 96) ka (const bool false))
    (call expect_class (const u32 123) ka (const bool false))
    (call expect_class (const u32 128) kn (const bool true))
    (call expect_class (const u32 255) kn (const bool true))
    (call expect_class (const u32 127) kn (const bool false))
    (call expect_class (const u32 48) (const u32 0) (const bool false))
    (call expect_class (const u32 48) (const u32 6) (const bool false))
    (let sample "abc123XYZ \\t\\r\\n")
    (call assert_eq_u32 (call classify_mask sample (const u64 0) kd)
          (const u32 56))
    (call assert_eq_u32 (call scalar_classify_mask sample (const u64 0) kd)
          (const u32 56))
    (call assert_eq_u32 (call classify_mask sample (const u64 0) ka)
          (const u32 455))
    (call assert_eq_u32 (call classify_mask sample (const u64 0) ks)
          (const u32 7680))
    (call assert_eq_u32 (call classify_mask sample (const u64 0) kc)
          (const u32 7168))
    (call assert_eq_u32 (call classify_mask sample (const u64 0) kn)
          (const u32 0))
    (call assert_eq_u32 (call classify_mask sample (const u64 13) kd)
          (const u32 0))
    (call assert_eq_u32 (call classify_mask sample (const u64 0)
          (const u32 9)) (const u32 0))
    (call assert_eq_u32 (call classify_mask "ab" (const u64 0) kc)
          (const u32 0))
    (call assert_eq_u32 (call classify_mask "1" (const u64 0) kd)
          (const u32 1))
    (call assert_eq_u32 (call classify_mask "a" (const u64 0) kc)
          (const u32 0))
    (let bin (call hex_string "6162ff"))
    (call assert_eq_u32 (call classify_mask bin (const u64 0) kn)
          (const u32 4))
    (call assert_eq_u32 (call classify_mask bin (const u64 2) kn)
          (const u32 1))
    (call assert_eq_u32 (call classify_mask bin (const u64 3) kn)
          (const u32 0))
    (call assert_eq_u64 (call find_class "abc123" kd (const u64 0))
          (const u64 3))
    (call assert_eq_u64 (call find_class "abc123" ka (const u64 0))
          (const u64 0))
    (call assert_eq_u64 (call find_class "abc123" ks (const u64 0))
          (const u64 18446744073709551615))
    (call assert_eq_u64 (call find_class "abc123" kd (const u64 4))
          (const u64 4))
    (call assert_eq_u64 (call find_class bin kn (const u64 0))
          (const u64 2))
    (call assert_eq_u64 (call find_class "abc123" (const u32 9) (const u64 0))
          (const u64 18446744073709551615))
    (let allbytes (call hex_string "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff"))
    (let cbase (str.slice allbytes (const u64 0) (const u64 70)))
    (let coff "0:1:15:31:32:33:64:70:71")
    (let on (str.len coff))
    (let oi (const u64 0))
    (let kind (const u32 1))
    (while (le kind (const u32 6)) (do
      (set oi (const u64 0))
      (while (lt oi on) (do
        (let off (call parse_u64 (str.slice coff oi (const u64 3))))
        (call assert_eq_u32 (call classify_mask cbase off kind)
              (call scalar_classify_mask cbase off kind))
        (call assert_eq_u64 (call find_class cbase kind off)
              (call scalar_find_class cbase kind off))
        (set oi (add oi (const u64 3)))))
      (set kind (add kind (const u32 1)))))
    (call pass_case "classify")
    (return (const unit)))

  (fn test_header_newline
    (params) (ret unit) (effects io alloc abort)
    (call expect_find_newline "" (const u64 0)
          (const u64 18446744073709551615))
    (call expect_find_newline "abc\\r\\ndef" (const u64 0) (const u64 3))
    (call expect_find_newline "abc\\ndef" (const u64 0) (const u64 3))
    (call expect_find_newline "abcdef\\n" (const u64 0) (const u64 6))
    (call expect_find_newline "abcdef\\n" (const u64 7)
          (const u64 18446744073709551615))
    (let long (call repeat "abcdefgh" (const u64 12)))
    (call expect_find_newline long (const u64 0)
          (const u64 18446744073709551615))
    (let nl (str.concat long "\\r\\nbody"))
    (call expect_find_newline nl (const u64 0) (const u64 96))
    (call expect_find_newline nl (const u64 97) (const u64 97))
    (call expect_find_newline nl (const u64 98)
          (const u64 18446744073709551615))
    (call expect_header_end "" (const u64 0)
          (const u64 18446744073709551615))
    (call expect_header_end "\\r\\n\\r\\n" (const u64 0) (const u64 4))
    (call expect_header_end "Host: x\\r\\n\\r\\n" (const u64 0)
          (const u64 11))
    (call expect_header_end "Host: x\\n\\n" (const u64 0) (const u64 9))
    (call expect_header_end "a\\n\\nb" (const u64 0) (const u64 3))
    (call expect_header_end "a\\n\\nb" (const u64 1) (const u64 3))
    (call expect_header_end "a\\n\\nb" (const u64 4)
          (const u64 18446744073709551615))
    (call expect_header_end "GET / HTTP/1.1\\r\\nHost: x\\r\\n\\r\\nbody"
          (const u64 0) (const u64 27))
    (call expect_header_end "GET / HTTP/1.1\\nHost: x\\n\\nbody"
          (const u64 0) (const u64 24))
    (call expect_header_end "a\\r\\n\\nb" (const u64 0) (const u64 4))
    (call expect_header_end "Host: x\\r\\n" (const u64 0)
          (const u64 18446744073709551615))
    (call expect_header_end "Host: x" (const u64 0)
          (const u64 18446744073709551615))
    (let big (str.concat (call repeat "A" (const u64 40)) "\\r\\n\\r\\nbody"))
    (call expect_header_end big (const u64 0) (const u64 44))
    (call expect_header_end big (const u64 5) (const u64 44))
    (call expect_header_end big (const u64 45)
          (const u64 18446744073709551615))
    (call expect_header_end big (const u64 50)
          (const u64 18446744073709551615))
    (let lfbig (str.concat (call repeat "B" (const u64 64)) "\\n\\n"))
    (call expect_header_end lfbig (const u64 0) (const u64 66))
    (call pass_case "header_newline")
    (return (const unit)))

  (fn check_utf8
    (params (s string) (expect_valid bool) (expect_idx u64))
    (ret unit) (effects io alloc abort)
    (if expect_valid
      (do
        (call assert_true (call utf8_valid s))
        (call assert_true (call scalar_utf8_valid s))
        (call assert_true (call valid s))
        (call assert_eq_u64 (call utf8_invalid_index s)
              (const u64 18446744073709551615))
        (call assert_eq_u64 (call scalar_utf8_invalid_index s)
              (const u64 18446744073709551615)))
      (do
        (call assert_false (call utf8_valid s))
        (call assert_false (call scalar_utf8_valid s))
        (call assert_false (call valid s))
        (call assert_eq_u64 (call utf8_invalid_index s) expect_idx)
        (call assert_eq_u64 (call scalar_utf8_invalid_index s) expect_idx)))
    (return (const unit)))

  (fn test_utf8
    (params) (ret unit) (effects io alloc abort)
    (let hx (call hex_string "c2a2e282acf09f9880"))
    (let v2 (call hex_string "c2a2"))
    (let v3 (call hex_string "e282ac"))
    (let v4 (call hex_string "f09f9880"))
    (call check_utf8 "" (const bool true) (const u64 0))
    (call check_utf8 "hello world" (const bool true) (const u64 0))
    (call check_utf8 (call repeat "abc" (const u64 20))
          (const bool true) (const u64 0))
    (call check_utf8 hx (const bool true) (const u64 0))
    (call check_utf8 (str.concat "abc" (str.concat v2 (str.concat v3 v4)))
          (const bool true) (const u64 0))
    (call check_utf8 (call hex_string "80")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "c0af")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "c1bf")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "c2")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "c241")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "e282")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "e080af")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "eda080")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "ed9fbf")
          (const bool true) (const u64 0))
    (call check_utf8 (call hex_string "f09f98")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "f0808080")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "f4908080")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "f48fbfbf")
          (const bool true) (const u64 0))
    (call check_utf8 (call hex_string "f5")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "feff")
          (const bool false) (const u64 0))
    (call check_utf8 (call hex_string "6162c241")
          (const bool false) (const u64 2))
    (let pad (call repeat "a" (const u64 31)))
    (call check_utf8 (str.concat pad v2)
          (const bool true) (const u64 0))
    (call check_utf8 (str.concat pad (call hex_string "c2"))
          (const bool false) (const u64 31))
    (let pad32 (call repeat "a" (const u64 32)))
    (call check_utf8 (str.concat pad32 v3)
          (const bool true) (const u64 0))
    (call check_utf8 (str.concat pad32 (call hex_string "f090"))
          (const bool false) (const u64 32))
    (let pad40 (call repeat "a" (const u64 40)))
    (call check_utf8 (str.concat pad40 (call hex_string "c241"))
          (const bool false) (const u64 40))
    (let allbytes (call hex_string "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff"))
    (call check_utf8 allbytes (const bool false) (const u64 128))
    (call pass_case "utf8")
    (return (const unit)))

  (fn test_copy_fill
    (params) (ret unit) (effects io alloc abort)
    (let base (call repeat "hello world 0123456789 " (const u64 8)))
    (let d1 (bytes.new (const u64 96)))
    (let d2 (bytes.new (const u64 96)))
    (call assert_true (bytes.set_len d1 (const u64 96)))
    (call assert_true (bytes.set_len d2 (const u64 96)))
    (let lens "0:1:7:8:15:16:31:32:33:47:64:65")
    (let li (const u64 0))
    (let ln (str.len lens))
    (while (lt li ln) (do
      (let cl (call parse_u64 (str.slice lens li (const u64 3))))
      (set li (add li (const u64 3)))
      (call assert_true (call copy_bytes d1 (const u64 3) base
            (const u64 2) cl))
      (call assert_true (call scalar_copy_bytes d2 (const u64 3) base
            (const u64 2) cl))
      (call assert_true (call bytes_equal d1 d2))
      (call assert_eq_string (bytes.slice_to_string d1 (const u64 3) cl)
            (str.slice base (const u64 2) cl))
      (call assert_true (call fill_bytes d1 (const u64 5) cl (const u32 91)))
      (call assert_true (call scalar_fill_bytes d2 (const u64 5) cl
            (const u32 91)))
      (call assert_true (call bytes_equal d1 d2))
      (if (gt cl (const u64 0))
        (do
          (call assert_eq_u32 (bytes.get_u8 d1 (const u64 5) (const u32 0))
                (const u32 91))
          (call assert_eq_u32
                (bytes.get_u8 d1 (add (const u64 4) cl) (const u32 0))
                (const u32 91)))
        (do))))
    ;; Zero-length fill with masked byte value and boundary checks.
    (let f1 (bytes.new (const u64 80)))
    (let f2 (bytes.new (const u64 80)))
    (call assert_true (bytes.set_len f1 (const u64 80)))
    (call assert_true (bytes.set_len f2 (const u64 80)))
    (call assert_true (call fill_bytes f1 (const u64 7) (const u64 33)
          (const u32 321)))
    (call assert_true (call scalar_fill_bytes f2 (const u64 7) (const u64 33)
          (const u32 321)))
    (call assert_true (call bytes_equal f1 f2))
    (call assert_eq_u32 (bytes.get_u8 f1 (const u64 6) (const u32 7))
          (const u32 0))
    (call assert_eq_u32 (bytes.get_u8 f1 (const u64 7) (const u32 0))
          (const u32 65))
    (call assert_eq_u32 (bytes.get_u8 f1 (const u64 39) (const u32 0))
          (const u32 65))
    (call assert_eq_u32 (bytes.get_u8 f1 (const u64 40) (const u32 7))
          (const u32 0))
    ;; Invalid handles and ranges return false without writing.
    (call assert_eq_u32 (bytes.get_u8 f1 (const u64 0) (const u32 9))
          (const u32 0))
    (call assert_false (call copy_bytes f1 (const u64 80) base (const u64 0)
          (const u64 1)))
    (call assert_false (call copy_bytes f1 (const u64 70) base (const u64 0)
          (const u64 11)))
    (call assert_false (call copy_bytes f1 (const u64 0) base
          (str.len base) (const u64 1)))
    (call assert_false (call copy_bytes f1 (const u64 0) "abc"
          (const u64 2) (const u64 2)))
    (call assert_false (call fill_bytes f1 (const u64 80) (const u64 1)
          (const u32 65)))
    (call assert_false (call fill_bytes f1 (const u64 70) (const u64 11)
          (const u32 65)))
    (call assert_true (call fill_bytes f1 (const u64 80) (const u64 0)
          (const u32 65)))
    (call assert_true (call copy_bytes f1 (const u64 80) base
          (str.len base) (const u64 0)))
    (call assert_false (call copy_bytes f1 (const u64 81) base
          (str.len base) (const u64 0)))
    (call assert_false (call fill_bytes f1 (const u64 81) (const u64 0)
          (const u32 65)))
    (call assert_false (call copy_bytes (const i64 0) (const u64 0) "a"
          (const u64 0) (const u64 1)))
    (call assert_false (call copy_bytes (const i64 -1) (const u64 0) "a"
          (const u64 0) (const u64 1)))
    (call assert_false (call fill_bytes (const i64 0) (const u64 0)
          (const u64 1) (const u32 1)))
    (let dead (bytes.new (const u64 8)))
    (call assert_true (bytes.set_len dead (const u64 8)))
    (bytes.free dead)
    (call assert_false (call copy_bytes dead (const u64 0) "a"
          (const u64 0) (const u64 1)))
    (call assert_false (call fill_bytes dead (const u64 0) (const u64 1)
          (const u32 1)))
    (call assert_eq_u32 (bytes.get_u8 f1 (const u64 7) (const u32 0))
          (const u32 65))
    (bytes.free d1)
    (bytes.free d2)
    (bytes.free f1)
    (bytes.free f2)
    (call pass_case "copy_fill")
    (return (const unit)))

  (fn test_checksum
    (params) (ret unit) (effects io alloc abort)
    (call assert_eq_u64 (call fnv1a64 "hello")
          (const u64 11831194018420276491))
    (call assert_eq_u64 (call scalar_fnv1a64 "hello")
          (const u64 11831194018420276491))
    (call assert_eq_u32 (call adler32 "hello") (const u32 103547413))
    (call assert_eq_u32 (call scalar_adler32 "hello")
          (const u32 103547413))
    (let base (call repeat "hello world 0123456789 " (const u64 8)))
    (let lens "0:1:7:8:9:15:16:17:31:32:33:47:64")
    (let li (const u64 0))
    (let ln (str.len lens))
    (while (lt li ln) (do
      (let hs (str.slice base (const u64 0)
            (call parse_u64 (str.slice lens li (const u64 3)))))
      (set li (add li (const u64 3)))
      (call assert_eq_u64 (call fnv1a64 hs)
            (call scalar_fnv1a64 hs))
      (call assert_eq_u64 (call fnv1a64 hs)
            (call hash_fnv1a_u64 hs))
      (call assert_eq_u32 (call adler32 hs)
            (call scalar_adler32 hs))
      (call assert_eq_u32 (call adler32 hs)
            (call hash_adler32 hs))))
    (let bin (call hex_string "0001027f80ff0102030405060708090a0b0c0d0e0f"))
    (call assert_eq_u64 (call fnv1a64 bin)
          (call hash_fnv1a_u64 bin))
    (call assert_eq_u32 (call adler32 bin)
          (call hash_adler32 bin))
    (let digest (str.concat "SIMD_SCAN_DIGEST fnv="
          (str.concat (str.from_u64 (call fnv1a64 base))
            (str.concat " adler="
              (str.from_u64 (cast wrap u64 (call adler32 base)))))))
    (call println_string digest)
    (call pass_case "checksum")
    (return (const unit)))

  (fn main
    (params) (ret u32) (effects io alloc abort)
    (let fd0 (call count_fds))
    (call test_capabilities)
    (call test_find_scan)
    (call test_classify)
    (call test_header_newline)
    (call test_utf8)
    (call test_copy_fill)
    (call test_checksum)
    (let fd1 (call count_fds))
    (call assert_eq_u64 fd1 fd0)
    (call pass_case "fd_leak")
    (call println_string "SIMD_SCAN_OK")
    (return (const u32 0))))
'''
    return source


def run_interpreter(src, env, stage):
    proc = subprocess.run(
        [str(ANLANG), "run", str(src)],
        cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean(stage, proc)
    return normalize_output(proc.stdout)


def check_markers(text, label, disabled):
    lines = text.splitlines()
    if "SIMD_SCAN_OK" not in lines:
        fail(f"{label}: missing SIMD_SCAN_OK", text)
    for case in CASES:
        if f"SIMD_SCAN_PASS case={case}" not in lines:
            fail(f"{label}: missing SIMD_SCAN_PASS case={case}", text)
    caps = [ln for ln in lines if ln.startswith("SIMD_SCAN_CAPS ")]
    if len(caps) != 1:
        fail(f"{label}: expected one SIMD_SCAN_CAPS line", text)
    if disabled:
        for token in ("features=1", "path=0", "width=0"):
            if token not in caps[0]:
                fail(f"{label}: {token} missing in {caps[0]}", text)
    else:
        for token in ("features=7", "path=1", "width=32"):
            if token not in caps[0]:
                fail(f"{label}: {token} missing in {caps[0]}", text)
    digests = [ln for ln in lines if ln.startswith("SIMD_SCAN_DIGEST ")]
    if len(digests) != 1:
        fail(f"{label}: expected one SIMD_SCAN_DIGEST line", text)
    return caps[0], digests[0]


def build_native(src, exe, env, stage, cpu=None):
    cmd = [str(ANLANG), "build", str(src), "-o", str(exe)]
    if cpu:
        cmd += ["--cpu", cpu]
    proc = subprocess.run(
        cmd, cwd=str(REPO), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean(stage, proc)
    if not exe.exists():
        fail(f"{stage}: did not produce executable")


def run_native(exe, env, stage, san_env=None):
    run_env = dict(env)
    if san_env:
        run_env.update(san_env)
    proc = subprocess.run(
        [str(exe)], cwd=str(REPO), env=run_env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    check_clean(stage, proc)
    check_no_sanitizer(stage, proc)
    return proc.stdout


def main():
    if not ANLANG.is_file():
        fail(f"anlangc not found at {ANLANG}; set ANLANG_ROOT")
    if not ANIO_SIMD.is_file():
        fail(f"anio.simd module missing at {ANIO_SIMD}")
    env = base_env()
    disabled_env = dict(env)
    disabled_env["ANIO_SIMD_DISABLE"] = "1"

    with tempfile.TemporaryDirectory(prefix="anio_simd_scan_") as td:
        tmp = Path(td)
        src = tmp / "anio_simd_scan_smoke.anl"
        src.write_text(make_source(), encoding="utf-8")

        iout = run_interpreter(src, env, "interpreter default")
        if b"SIMD_SCAN_OK" not in iout:
            fail("interpreter default missing SIMD_SCAN_OK", iout)
        exe = tmp / "anio_simd_scan_smoke"
        build_native(src, exe, env, "native baseline build")
        libasan = next(
            (p for p in ["/usr/lib/x86_64-linux-gnu/libasan.so.8",
                         "/usr/lib/x86_64-linux-gnu/libasan.so.6"]
             if Path(p).exists()), None)
        san_env = None
        if libasan:
            san_env = {
                "LD_PRELOAD": libasan,
                "ASAN_OPTIONS": "detect_leaks=1:halt_on_error=0",
            }
        nout = run_native(exe, env, "native baseline run")
        if nout != iout:
            fail("interpreter/native output mismatch",
                 f"interpreter:\n{iout.decode('utf-8', 'replace')}\n"
                 f"native:\n{nout.decode('utf-8', 'replace')}")
        default_text = iout.decode("utf-8", "replace")
        caps, digest = check_markers(default_text, "default", disabled=False)
        if libasan:
            san_out = run_native(exe, env, "native baseline asan run",
                                 san_env)
            if san_out != iout:
                fail("asan native output mismatch", san_out)

        # Native AVX2/native-target build (if the toolchain accepts it).
        exe_native = tmp / "anio_simd_scan_smoke_cpu_native"
        build_native(src, exe_native, env, "native --cpu native build",
                     cpu="native")
        nout_avx = run_native(exe_native, env, "native --cpu native run")
        if nout_avx != iout:
            fail("--cpu native output mismatch",
                 f"baseline:\n{iout.decode('utf-8', 'replace')}\n"
                 f"cpu native:\n{nout_avx.decode('utf-8', 'replace')}")

        # Forced scalar reference path (ANIO_SIMD_DISABLE=1).
        dout_i = run_interpreter(src, disabled_env, "interpreter disabled")
        dout_n = run_native(exe, disabled_env, "native disabled")
        if dout_n != dout_i:
            fail("disabled interpreter/native output mismatch",
                 f"interpreter:\n{dout_i.decode('utf-8', 'replace')}\n"
                 f"native:\n{dout_n.decode('utf-8', 'replace')}")
        disabled_text = dout_i.decode("utf-8", "replace")
        dcaps, ddigest = check_markers(disabled_text, "disabled",
                                       disabled=True)
        if ddigest != digest:
            fail("scalar-forced digest differs from SIMD digest",
                 f"default: {digest}\ndisabled: {ddigest}")
        if libasan:
            dsan = run_native(exe, disabled_env, "native disabled asan run",
                              san_env)
            if dsan != dout_i:
                fail("disabled asan native output mismatch", dsan)

        print("default output (interpreter == native):")
        sys.stdout.write(default_text)
        if not default_text.endswith("\n"):
            print()
        print("ANIO_SIMD_DISABLE=1 output (interpreter == native):")
        sys.stdout.write(disabled_text)
        if not disabled_text.endswith("\n"):
            print()
        print("default caps:", caps)
        print("disabled caps:", dcaps)
        print("sanitizer check:",
              "LSan/ASan preload" if libasan else "libasan not found (skipped)")
        print("native --cpu native output matched baseline")
        print("anio simd scan smoke ok (interpreter + native, "
              "default path=1 features=7, disabled path=0 features=1)")


if __name__ == "__main__":
    main()
