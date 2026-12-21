ANLANG_ROOT ?= $(HOME)/AnLangCode

.PHONY: test tcp-test op-test
test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_timer_smoke.py

tcp-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_tcp_smoke.py

op-test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_op_smoke.py
