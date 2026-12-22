# anio.simd benchmark — 2026-12-22 — zwy-unbuntu26

- Mode: `full` (bytes=262144, iterations=128, reps=5)
- Host: `zwy-unbuntu26` / `x86_64` / kernel `7.3.0-15-generic`
- Compiler: `anlangc 0.1.0`; flags: `-O2 --cpu <profile>`; driver `bench/anl/anio_simd_bench.anl` (sha256 `85ab12ab3a31a336…`)
- Command: `python3 bench/simd_runner.py --mode full --reps 5 --cpus baseline,native --results-dir bench/results --tag zwy-unbuntu26`
- Parity: **pass** (digest `3480736796330590685`, rows `24`)
- Gate: **PASS** (min throughput ratio `0.97`; cell passes when SIMD/scalar throughput ratio >= `0.97`; failed cells: none)

## CPU profile `baseline`

| Workload | Bytes | Iters | Scalar MB/s | SIMD MB/s | SIMD/scalar | Gate | Parity |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| `find_byte` | 262144 | 128 | 3944.60 | 47448.62 | 12.029x | pass | ok |
| `find_any` | 262144 | 128 | 1483.18 | 35510.79 | 23.942x | pass | ok |
| `count_byte` | 262144 | 128 | 3121.72 | 21780.02 | 6.977x | pass | ok |
| `find_newline` | 262144 | 128 | 2678.24 | 39224.90 | 14.646x | pass | ok |
| `find_header_end` | 262107 | 128 | 1929.65 | 7033.70 | 3.645x | pass | ok |
| `classify_mask` | 262144 | 128 | 202.87 | 262.18 | 1.292x | pass | ok |
| `find_class` | 262144 | 128 | 4078.74 | 49233.69 | 12.071x | pass | ok |
| `utf8_valid` | 262144 | 128 | 995.40 | 48252.47 | 48.475x | pass | ok |
| `copy_bytes` | 262144 | 128 | 2574.69 | 52312.49 | 20.318x | pass | ok |
| `fill_bytes` | 262144 | 128 | 2524.18 | 44833.99 | 17.762x | pass | ok |
| `fnv1a64` | 262144 | 128 | 1073.83 | 1097.21 | 1.022x | pass | ok |
| `adler32` | 262144 | 128 | 1145.44 | 1177.61 | 1.028x | pass | ok |

## CPU profile `native`

| Workload | Bytes | Iters | Scalar MB/s | SIMD MB/s | SIMD/scalar | Gate | Parity |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| `find_byte` | 262144 | 128 | 3985.46 | 77160.04 | 19.360x | pass | ok |
| `find_any` | 262144 | 128 | 1492.49 | 56314.78 | 37.732x | pass | ok |
| `count_byte` | 262144 | 128 | 12054.86 | 60582.44 | 5.026x | pass | ok |
| `find_newline` | 262144 | 128 | 2719.52 | 69398.03 | 25.518x | pass | ok |
| `find_header_end` | 262107 | 128 | 1981.13 | 6900.53 | 3.483x | pass | ok |
| `classify_mask` | 262144 | 128 | 216.04 | 262.26 | 1.214x | pass | ok |
| `find_class` | 262144 | 128 | 4111.57 | 78431.19 | 19.076x | pass | ok |
| `utf8_valid` | 262144 | 128 | 1101.47 | 77838.97 | 70.668x | pass | ok |
| `copy_bytes` | 262144 | 128 | 2489.91 | 49881.94 | 20.034x | pass | ok |
| `fill_bytes` | 262144 | 128 | 2500.82 | 45995.09 | 18.392x | pass | ok |
| `fnv1a64` | 262144 | 128 | 1113.28 | 1115.23 | 1.002x | pass | ok |
| `adler32` | 262144 | 128 | 1128.94 | 1182.06 | 1.047x | pass | ok |

Raw per-repetition timings, canonical results/sinks, caps and gate cells are in the companion JSON file.
