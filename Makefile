# ERP Incident Copilot. Run `make help` for the targets.

-include .env
export

PY      := backend/.venv/bin/python
PYTHON  ?= python3.11
RUNS    ?= 1
PROVIDER ?= $(or $(LLM_PROVIDER),mock)

.PHONY: help setup dev backend frontend test lint typecheck check eval reset build clean data data-check threshold qwen-eval cassette demo-seed audit audit-eval

help:
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-10s %s\n", $$1, $$2}'

setup: ## Create the Python venv and install backend + frontend dependencies
	$(PYTHON) -m venv backend/.venv
	$(PY) -m pip install -q --upgrade pip
	$(PY) -m pip install -q -e "backend[dev]"
	cd frontend && npm ci

dev: ## Run the API (port 8000) and the console (port 3000) together
	@trap 'kill 0' INT TERM EXIT; \
	$(MAKE) --no-print-directory backend & \
	$(MAKE) --no-print-directory frontend & \
	wait

backend: ## Run only the API, with reload
	cd backend && .venv/bin/uvicorn app.main:create_app --factory --reload --port 8000

frontend: ## Run only the console
	cd frontend && npm run dev

test: ## Run the backend tests
	cd backend && .venv/bin/pytest -q tests ../eval

lint: ## Ruff (backend) and ESLint (frontend)
	cd backend && .venv/bin/ruff check app tests ../eval ../data && .venv/bin/ruff format --check app tests ../eval ../data
	cd frontend && npm run lint

typecheck: ## mypy (backend) and tsc (frontend)
	cd backend && .venv/bin/mypy
	cd frontend && npm run typecheck

check: lint typecheck test ## Everything CI runs except the build

SPLIT ?= dev

eval: ## Replay a split, new report in eval/reports/ (SPLIT=dev|test|legacy PROVIDER=mock|router|direct RUNS=N)
	$(PY) eval/replay.py --split $(SPLIT) --provider $(PROVIDER) --runs $(RUNS)

threshold: ## Sweep the escalation threshold over saved dev-split reports (report only)
	$(PY) eval/threshold.py

reset: ## Throw away runtime state (applied fixes, proposals, audit log)
	rm -rf runtime

audit: ## Run the config auditor on the runtime landscape and print its findings
	cd backend && .venv/bin/python -m app.auditor

audit-eval: ## Auditor precision/recall on the seeded dev variant (new report in eval/reports/)
	$(PY) eval/auditor_eval.py --split dev

demo-seed: ## Add 14 days of SIMULATED history to the audit log for /dashboard (make reset removes it)
	cd backend && .venv/bin/python -m app.demo_seed

build: ## Production build of the console
	cd frontend && npm run build

clean: reset ## Remove runtime state, caches and build output
	rm -rf frontend/.next backend/.pytest_cache backend/.mypy_cache backend/.ruff_cache

data: ## Regenerate the dev/test tickets and landscape in data/gen (deterministic)
	$(PY) data/generate.py

data-check: ## Fail if data/gen differs from what data/generate.py produces
	$(PY) data/generate.py && git diff --exit-code --stat -- data/gen data/splits.json

CASSETTE := backend/tests/cassettes/legacy-direct-qwen2.5-7b.json.gz

cassette: ## Re-record the legacy qwen2.5:7b cassette CI replays (needs Ollama); then update eval/baseline.json
	rm -f $(CASSETTE)
	DIRECT_API=ollama DIRECT_MODEL=qwen2.5:7b OLLAMA_NUM_CTX=8192 PYTHONUNBUFFERED=1 \
		$(PY) eval/replay.py --split legacy --provider direct --record $(CASSETTE) \
		--note "re-recorded CI cassette"

qwen-eval: ## Replay a split with qwen2.5:7b via direct Ollama (schema-constrained, 8k context)
	DIRECT_API=ollama DIRECT_MODEL=qwen2.5:7b OLLAMA_NUM_CTX=8192 PYTHONUNBUFFERED=1 \
		$(PY) eval/replay.py --split $(SPLIT) --provider direct --runs $(RUNS)
