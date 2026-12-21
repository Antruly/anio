ANLANG_ROOT ?= $(HOME)/AnLangCode

.PHONY: test tcp-test op-test op-tcp-test udp-test pipe-test bench-test
test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_timer_smoke.py

tcp-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_tcp_smoke.py

op-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_op_smoke.py

op-tcp-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_op_tcp_smoke.py

udp-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_udp_smoke.py

pipe-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_pipe_smoke.py

bench-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" ./bench/run.sh --quick --anl-mode both
