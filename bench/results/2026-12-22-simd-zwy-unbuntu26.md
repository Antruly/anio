# anio.simd benchmark — 2026-12-22 — zwy-unbuntu26

- Mode: `full` (bytes=262144, iterations=128, reps=5)
- Host: `zwy-unbuntu26` / `x86_64` / kernel `7.3.0-15-generic`
- Compiler: `anlangc 0.1.0`; flags: `-O2 --cpu <profile>`; driver `bench/anl/anio_simd_bench.anl` (sha256 `85ab12ab3a31a336…`)
- Command: `python3 bench/simd_runner.py --mode full --reps 5 --cpus baseline,native`
- Parity: **pass** (digest `3480736796330590685`, rows `24`)
- Gate: **PASS** (min throughput ratio `0.0`)

## CPU profile `baseline`

| Workload | Bytes | Iters | Scalar MB/s | SIMD MB/s | SIMD/scalar | Parity |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `find_byte` | 262144 | 128 | 3155.10 | 41926.37 | 13.288x | ok |
| `find_any` | 262144 | 128 | 1418.49 | 31935.19 | 22.514x | ok |
| `count_byte` | 262144 | 128 | 2949.87 | 19042.86 | 6.455x | ok |
| `find_newline` | 262144 | 128 | 2684.71 | 39115.25 | 14.570x | ok |
| `find_header_end` | 262107 | 128 | 1911.95 | 733.57 | 0.384x | ok |
| `classify_mask` | 262144 | 128 | 194.79 | 250.01 | 1.284x | ok |
| `find_class` | 262144 | 128 | 3823.54 | 47033.80 | 12.301x | ok |
| `utf8_valid` | 262144 | 128 | 1009.36 | 46027.21 | 45.600x | ok |
| `copy_bytes` | 262144 | 128 | 2446.44 | 48316.26 | 19.750x | ok |
| `fill_bytes` | 262144 | 128 | 2407.63 | 41866.79 | 17.389x | ok |
| `fnv1a64` | 262144 | 128 | 1026.43 | 1033.73 | 1.007x | ok |
| `adler32` | 262144 | 128 | 1142.20 | 1128.94 | 0.988x | ok |

## CPU profile `native`

| Workload | Bytes | Iters | Scalar MB/s | SIMD MB/s | SIMD/scalar | Parity |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `find_byte` | 262144 | 128 | 3599.46 | 43287.05 | 12.026x | ok |
| `find_any` | 262144 | 128 | 1406.12 | 55045.44 | 39.147x | ok |
| `count_byte` | 262144 | 128 | 11482.90 | 58010.90 | 5.052x | ok |
| `find_newline` | 262144 | 128 | 2688.12 | 66549.98 | 24.757x | ok |
| `find_header_end` | 262107 | 128 | 1908.40 | 713.84 | 0.374x | ok |
| `classify_mask` | 262144 | 128 | 199.86 | 249.61 | 1.249x | ok |
| `find_class` | 262144 | 128 | 3888.15 | 71731.53 | 18.449x | ok |
| `utf8_valid` | 262144 | 128 | 986.52 | 74717.16 | 75.738x | ok |
| `copy_bytes` | 262144 | 128 | 2483.11 | 48068.88 | 19.358x | ok |
| `fill_bytes` | 262144 | 128 | 2408.49 | 40615.03 | 16.863x | ok |
| `fnv1a64` | 262144 | 128 | 1032.11 | 1063.71 | 1.031x | ok |
| `adler32` | 262144 | 128 | 1123.28 | 1132.39 | 1.008x | ok |

Raw per-repetition timings, canonical results/sinks, caps and gate cells are in the companion JSON file.
