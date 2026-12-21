ANLANG_ROOT ?= $(HOME)/AnLangCode

.PHONY: test tcp-test mem-test op-test op-tcp-test udp-test pipe-test dns-test bench-test iocp-test iocp-vm-test
test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_timer_smoke.py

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

pipe-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_pipe_smoke.py

dns-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_dns_smoke.py

bench-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" ./bench/run.sh --quick --anl-mode both

iocp-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_iocp_smoke.py

iocp-vm-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_iocp_smoke.py --vm --evidence docs/evidence/iocp_win10.txt
