# anio Linux io_uring vs epoll benchmark — 2026-12-22 on zwy-unbuntu26

- Mode: `full` (5 repetition(s) per row); AnLang modes: native
- Kernel: `Linux 7.3.0-15-generic #15-Ubuntu SMP PREEMPT_DYNAMIC Mon Nov 30 18:49:54 UTC 2026`
- CPU: Intel(R) Core(TM) i7-14700K (28 logical CPUs)
- Pinned CPU: 0
- Compiler: anlangc 0.1.0
- Flags: `anlangc build -O2 (emits clang -O2)`
- anio commit: `61934d02b36a9ae2a97e4c7cde00bef5bfb6617d`
- Command: `bench/run_uring.sh --full --reps 5`
- io_uring probe: code=0 raw=0 available=True

## Timer storm (one-shot)

| Exec | Backend | Timers | Status | Throughput (timers/s) | p50 | p99 | Max | CPU% | Max RSS | Notes |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| native | epoll | 100000 | ok | 6,012,407.3 | 8.132 ms | 9.922 ms | 9.968 ms | 92.1% | 7.7 MiB | |
| native | io_uring | 100000 | ok | 6,139,246.1 | 8.002 ms | 9.640 ms | 9.687 ms | 90.8% | 7.8 MiB | |

## Loopback TCP echo

| Exec | Backend | Conns | Payload | Msgs/conn | Status | Throughput (msg/s) | p50 RTT | p99 RTT | CPU% | Max RSS | Notes |
| --- | --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- |
| native | epoll | 1 | 64 B | 200 | ok | 225,271.9 | 4.19 us | 11.84 us | 58.3% | 1.9 MiB | |
| native | io_uring | 1 | 64 B | 200 | ok | 164,925.2 | 5.62 us | 12.84 us | 61.6% | 1.9 MiB | |
| native | epoll | 1 | 4096 B | 200 | ok | 177,747.3 | 5.11 us | 12.69 us | 62.0% | 1.9 MiB | |
| native | io_uring | 1 | 4096 B | 200 | ok | 137,539.0 | 6.75 us | 13.47 us | 68.6% | 1.9 MiB | |
| native | epoll | 16 | 64 B | 200 | ok | 231,816.4 | 67.17 us | 92.21 us | 91.9% | 1.9 MiB | |
| native | io_uring | 16 | 64 B | 200 | ok | 180,074.8 | 84.10 us | 146.31 us | 94.3% | 1.9 MiB | |
| native | epoll | 16 | 4096 B | 200 | ok | 199,672.0 | 78.05 us | 111.77 us | 95.6% | 1.9 MiB | |
| native | io_uring | 16 | 4096 B | 200 | ok | 160,402.8 | 96.30 us | 133.88 us | 94.7% | 1.9 MiB | |

## Operation model lifecycle

| Exec | Backend | Ops | Status | Throughput (ops/s) | p50 | p99 | Max | CPU% | Max RSS | Notes |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| native | epoll | 100000 | ok | 7,069,376.5 | 46 ns | 55 ns | 22.95 us | 89.3% | 2.8 MiB | |
| native | io_uring | 100000 | ok | 7,262,188.4 | 45 ns | 49 ns | 25.88 us | 91.2% | 2.7 MiB | |

## Gate (io_uring vs epoll)

Overall: **FAIL** — per-cell io_uring/epoll throughput >= 0.97x, p50/p99 ratio <= 1.05x.

Geomean throughput ratio: 0.8476x; geomean p50 ratio: 1.1755x; geomean p99 ratio: 1.1123x; geomean RSS ratio: 1.0049x.

| Exec | Workload | Params | Status | Tput epoll | Tput io_uring | Tput ratio | p50 epoll | p50 io_uring | p50 ratio | p99 epoll | p99 io_uring | p99 ratio | RSS epoll | RSS io_uring | RSS ratio |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| native | op | `{'batch': 2048, 'ops': 100000}` | ok | 7,069,376.5 | 7,262,188.4 | 1.0273x | 46 ns | 45 ns | 0.9783x | 55 ns | 49 ns | 0.8909x | 2.8 MiB | 2.7 MiB | 0.9873x |
| native | tcp | `{'connections': 1, 'messages': 200, 'payload': 4096}` | fail | 177,747.3 | 137,539.0 | 0.7738x | 5.11 us | 6.75 us | 1.3220x | 12.69 us | 13.47 us | 1.0613x | 1.9 MiB | 1.9 MiB | 1.0103x |
| native | tcp | `{'connections': 1, 'messages': 200, 'payload': 64}` | fail | 225,271.9 | 164,925.2 | 0.7321x | 4.19 us | 5.62 us | 1.3418x | 11.84 us | 12.84 us | 1.0847x | 1.9 MiB | 1.9 MiB | 1.0165x |
| native | tcp | `{'connections': 16, 'messages': 200, 'payload': 4096}` | fail | 199,672.0 | 160,402.8 | 0.8033x | 78.05 us | 96.30 us | 1.2340x | 111.77 us | 133.88 us | 1.1979x | 1.9 MiB | 1.9 MiB | 0.9835x |
| native | tcp | `{'connections': 16, 'messages': 200, 'payload': 64}` | fail | 231,816.4 | 180,074.8 | 0.7768x | 67.17 us | 84.10 us | 1.2520x | 92.21 us | 146.31 us | 1.5867x | 1.9 MiB | 1.9 MiB | 1.0165x |
| native | timer | `{'delay_ms': 0, 'timers': 100000}` | ok | 6,012,407.3 | 6,139,246.1 | 1.0211x | 8.132 ms | 8.002 ms | 0.9841x | 9.922 ms | 9.640 ms | 0.9716x | 7.7 MiB | 7.8 MiB | 1.0158x |

## Phase 2 evaluation (+30–50%)

Status: **NOT_MET** — geomean throughput uplift -15.2% < +30% or best cell uplift 2.7% < +50%; geomean p99 reduction -11.2% < 30%

- Geomean throughput uplift: -15.24% (ratio 0.8476x)
- Best cell throughput uplift: +2.73% (ratio 1.0273x)
- Geomean p50 ratio: 1.1755x (-17.55% reduction)
- Geomean p99 ratio: 1.1123x (-11.23% reduction)
- Target met: False

