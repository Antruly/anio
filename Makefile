ANLANG_ROOT ?= $(HOME)/AnLangCode

.PHONY: test
test:
	ANLANG_ROOT="$(ANLANG_ROOT)" python3 tests/anio_timer_smoke.py
