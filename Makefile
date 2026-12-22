ANLANG_ROOT ?= $(HOME)/AnLangCode
.PHONY: test cancel-semantics-test simd-scan-test uring-eval-abort-test negative-matrix-test tcp-test mem-test op-test op-tcp-test udp-test udp-unconnected-test pipe-test dns-test dns-tcp-test bench-workloads-test dns-cache-test net-advanced-test tls-transport-test signal-wakeup-test uring-test uring-bench-test uring-opt-test uring-multishot-test uring-sqpoll-test uring-busypoll-test uring-batch-test uring-link-test uring-file-test uring-file-fixed-test uring-stress-test parity-fuzz-test loop-state-spec-test udp-multicast-test uring-bench file-test timer-test net-test loop-hooks-test bench-test perf-test perf-timer-test bench-matrix-test iocp-test iocp-vm-test evidence-test evidence-linux evidence-vm-test evidence-bench uring-cqe-skip-test simd-bench-test simd-bench
test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_timer_smoke.py

cancel-semantics-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_cancel_semantics_smoke.py

timer-test: test

simd-scan-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_simd_scan_smoke.py

simd-bench-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_simd_bench_smoke.py

simd-bench:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 bench/simd_runner.py --mode full --reps 5 --cpus baseline,native

loop-state-spec-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_loop_state_spec_smoke.py

loop-hooks-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_loop_hooks_smoke.py

net-test: tcp-test net-advanced-test

negative-matrix-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_negative_matrix_smoke.py

mem-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_mem_smoke.py

tcp-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_tcp_smoke.py

op-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_op_smoke.py

op-tcp-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_op_tcp_smoke.py

udp-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_udp_smoke.py

udp-unconnected-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_udp_unconnected_smoke.py

udp-multicast-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_udp_multicast_smoke.py

pipe-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_pipe_smoke.py

dns-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_dns_smoke.py

dns-tcp-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_dns_tcp_smoke.py

uring-eval-abort-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_eval_abort_smoke.py

dns-cache-test: uring-eval-abort-test
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_dns_cache_smoke.py

net-advanced-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_net_advanced_smoke.py
signal-wakeup-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_signal_wakeup_smoke.py
tls-transport-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_tls_transport_smoke.py
uring-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_smoke.py

uring-bench-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_bench_smoke.py

uring-opt-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_opt_smoke.py

uring-multishot-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_multishot_smoke.py
uring-link-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_link_smoke.py

uring-cqe-skip-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_cqe_skip_smoke.py

uring-sqpoll-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_sqpoll_smoke.py
uring-busypoll-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_busypoll_smoke.py

uring-batch-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_batch_smoke.py

uring-file-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_file_smoke.py

uring-file-fixed-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_file_fixed_smoke.py

uring-bench:
	ANLANG_ROOT="$(ANLANG_ROOT)" ./bench/run_uring.sh --full --reps 5

uring-stress-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_uring_stress_smoke.py

parity-fuzz-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_parity_fuzz_smoke.py

file-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_file_smoke.py

bench-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" ./bench/run.sh --quick --anl-mode both

perf-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_perf_smoke.py

perf-timer-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_perf_timer_smoke.py

bench-matrix-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_bench_matrix_smoke.py

bench-workloads-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_bench_workloads_smoke.py

iocp-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_iocp_smoke.py

iocp-vm-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_iocp_smoke.py --vm --evidence docs/evidence/iocp_win10.txt

evidence-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_evidence_smoke.py
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_evidence_refresh_smoke.py

evidence-linux:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_evidence_smoke.py --collect-linux

evidence-vm-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_evidence_smoke.py --vm

evidence-bench:
	ANLANG_ROOT="$(ANLANG_ROOT)" ./bench/run.sh --full --reps 5