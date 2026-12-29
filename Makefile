VENV ?= .venv
PYTHON ?= $(VENV)/bin/python
PIP ?= $(PYTHON) -m pip

.PHONY: help setup test docs gateway-check check audit clean

help:
	@echo "setup          Create the virtual environment, install dependencies and the picture models"
	@echo "test           Run the Python test suite"
	@echo "docs           Check local Markdown links"
	@echo "gateway-check  Install, audit, and syntax-check the Node gateway"
	@echo "check          Run syntax, docs, tests, and gateway checks"
	@echo "audit          Audit Python and Node production dependencies"
	@echo "clean          Remove generated caches and test outputs"

setup:
	python3.12 -m venv $(VENV)
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements.txt -r requirements-dev.txt
	$(PYTHON) pii_model_files.py --pictures

test:
	$(PYTHON) -m pytest -q

docs:
	$(PYTHON) scripts/check_docs.py

gateway-check:
	cd mpp-gateway && npm ci && npm audit --omit=dev && node --check src/server.mjs && node --check scripts/session-smoke.mjs && node --test test/start.test.mjs ../storage/cloudflare/worker.test.mjs

check: docs
	$(PYTHON) -m compileall -q -x 'venv|\.venv|node_modules' .
	$(PYTHON) -m pytest -q
	$(MAKE) gateway-check

audit:
	$(PYTHON) -m pip_audit -r requirements.txt
	$(PYTHON) -m pip_audit --disable-pip --require-hashes -r requirements-enclave.lock
	$(PYTHON) -m pip_audit -r requirements-mcp.txt
	$(PYTHON) -m pip_audit -r requirements-dev.txt
	cd mpp-gateway && npm audit --omit=dev

clean:
	./scripts/dev/clean.sh --with-test-outputs
