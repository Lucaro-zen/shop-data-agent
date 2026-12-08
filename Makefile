PYTHON ?= python3
VENV ?= .venv
PY = $(VENV)/bin/python
PIP = $(VENV)/bin/pip

.PHONY: setup db check test smoke evaluate traces langfuse ui docker-up docker-smoke

setup:
	$(PYTHON) -m venv $(VENV)
	$(PIP) install --no-deps -r requirements.lock
	$(PIP) install -e . --no-deps

db:
	$(PY) -m shop_agent.cli init-db --force

check:
	$(PY) -m shop_agent.cli check-db

test:
	$(PY) -m pytest

smoke:
	$(PY) -m shop_agent.cli evaluate --mode offline --runs 3 --output reports/smoke

evaluate:
	$(PY) -m shop_agent.cli evaluate --mode openai --runs 3 --output reports/openai

langfuse:
	$(PY) -m langfuse_lite serve

traces:
	LANGFUSE_ENABLED=true $(PY) -m shop_agent.cli trace-examples --mode offline --langfuse

ui:
	AGENT_MODE=$${AGENT_MODE:-openai} $(PY) -m shop_agent.ui

docker-up:
	cd docker && docker compose up -d

docker-smoke:
	bash scripts/docker_smoke.sh
