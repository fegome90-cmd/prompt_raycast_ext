.PHONY: help setup env backend dev stop restart health logs status
.PHONY: dataset normalize merge regen-all
.PHONY: test test-fewshot test-backend eval eval-full eval-phase3-dry eval-phase3-live
.PHONY: ray-dev ray-status ray-check ray-logs
.PHONY: viewer history-api history-stats history-search
.PHONY: install-hooks security-check
.PHONY: clean

SHELL := /bin/bash

# Configuration
PYTHON := .venv/bin/python
PM2_NAME := raycast-ext-api
BACKEND_PID := .tmp/backend.pid
BACKEND_LOG := .logs/backend.log
BACKEND_PORT := 8001
RAYCAST_DIR := dashboard
RAYCAST_PID := .raycast-dev.pid

# Environment
export PYTHONPATH := $(PWD)

help: ## Show this help message
	@echo "DSPy Prompt Improver - Available Commands:"
	@echo ""
	@echo "Setup & Installation:"
	@echo "  make setup          - Install Python dependencies"
	@echo "  make env            - Create .env from .env.example"
	@echo ""
	@echo "Backend (DSPy + DeepSeek):"
	@echo "  make backend        - Start DSPy backend server (foreground)"
	@echo "  make dev            - Start backend in PM2 (background mode)"
	@echo "  make stop           - Stop backend in PM2"
	@echo "  make restart        - Restart backend in PM2"
	@echo "  make health         - Check backend health"
	@echo "  make logs           - Show backend logs from PM2"
	@echo "  make status         - Show backend status from PM2"
	@echo ""
	@echo "Raycast Frontend:"
	@echo "  make ray-check      - Check localhost permission in package.json"
	@echo "  make ray-dev        - Start Raycast dev server (with pre-check)"
	@echo "  make ray-status     - Show Raycast dev server status"
	@echo "  make ray-logs       - Show Raycast dev server logs"
	@echo ""
	@echo "Dataset Generation:"
	@echo "  make dataset        - Generate fewshot training dataset"
	@echo "  make normalize      - Normalize ComponentCatalog"
	@echo "  make merge          - Merge training datasets"
	@echo "  make regen-all      - Regenerate all datasets"
	@echo ""
	@echo "Testing & Evaluation:"
	@echo "  make test           - Run Python tests"
	@echo "  make test-fewshot   - Test few-shot compilation"
	@echo "  make test-backend   - Test backend integration"
	@echo "  make eval           - Run quality gates evaluation (5 cases)"
	@echo "  make eval-full      - Run full evaluation (30 cases)"
	@echo "  make eval-phase3-dry  - Run Phase 3 40-case offline dry-run eval gate"
	@echo "  make eval-phase3-live - Run Phase 3 40-case live eval (CONFIRM_LIVE_SPEND=1)"
	@echo ""
	@echo "Utils:"
	@echo "  make clean          - Clean generated files"
	@echo ""
	@echo "Prompt Viewer:"
	@echo "  make viewer         - Open prompt viewer in browser"
	@echo "  make history-api    - Test history API (list)"
	@echo "  make history-stats  - Get history statistics"
	@echo "  make history-search - Search prompts (usage: make history-search Q=query)"
	@echo ""
	@echo "Examples:"
	@echo "  make dev            # Start backend in PM2"
	@echo "  make ray-dev        # Start Raycast dev server"
	@echo "  make health         # Check if backend is running"
	@echo "  make stop           # Stop backend when done"

# =============================================================================
# Setup & Installation
# =============================================================================

setup: ## Install Python dependencies
	@printf "\033[34m→ Installing Python dependencies...\033[0m\n"
	@uv sync --all-extras

env: ## Create .env from .env.example (mode 600)
	@if [ ! -f .env ]; then \
		install -m 600 .env.example .env; \
		printf "\033[32m✓ .env file created (mode 600)\033[0m\n"; \
	else \
		chmod 600 .env; \
		printf "\033[33m⚠️  .env already exists (mode enforced to 600)\033[0m\n"; \
	fi

install-hooks: ## Install versioned git hooks (core.hooksPath=.githooks)
	@printf "\033[34m→ Installing git hooks...\033[0m\n"
	@chmod +x .githooks/pre-commit && git config --local core.hooksPath .githooks
	@printf "\033[32m✓ Git hooks installed (core.hooksPath=.githooks)\033[0m\n"

# =============================================================================
# Backend
# =============================================================================

backend: ## Start DSPy backend server (foreground)
	@printf "\033[34m→ Starting DSPy backend on port $(BACKEND_PORT)...\033[0m\n"
	@$(PYTHON) -m api.launcher

dev: ## Start backend in PM2 (background)
	@printf "\033[34m→ Starting DSPy backend in PM2...\033[0m\n"
	@pm2 start $(PYTHON) --name $(PM2_NAME) -- -m api.launcher
	@printf "\033[32m✓ Backend started in PM2\033[0m\n"
	@printf "\033[34m→ Logs: pm2 logs $(PM2_NAME)\033[0m\n"
	@sleep 2
	@$(MAKE) --silent health

stop: ## Stop background backend in PM2
	@printf "\033[34m→ Stopping backend in PM2...\033[0m\n"
	@pm2 stop $(PM2_NAME) || true
	@printf "\033[32m✓ Backend stopped\033[0m\n"

restart: ## Restart backend in PM2
	@pm2 restart $(PM2_NAME)

health: ## Check backend health
	@printf "\033[34m→ Checking backend health...\033[0m\n"
	@curl -s http://localhost:$(BACKEND_PORT)/health | python3 -m json.tool 2>/dev/null || printf "\033[33m⚠️  Backend not responding\033[0m\n"

logs: ## Show backend logs from PM2
	@pm2 logs $(PM2_NAME)

status: ## Show backend status from PM2
	@printf "\033[1mBackend Status (PM2):\033[0m\n"
	@pm2 show $(PM2_NAME) | grep -E "status|uptime|restarts|pid"
	@echo ""
	@$(MAKE) --silent health

# =============================================================================
# Dataset Generation
# =============================================================================

dataset: ## Generate fewshot training dataset from cases.jsonl
	@printf "\033[34m→ Generating fewshot dataset...\033[0m\n"
	@$(PYTHON) scripts/data/generate_fewshot_dataset.py

normalize: ## Normalize ComponentCatalog to DSPy format
	@printf "\033[34m→ Normalizing ComponentCatalog...\033[0m\n"
	@$(PYTHON) scripts/data/fewshot/component_normalizer.py

merge: ## Merge training datasets
	@printf "\033[34m→ Merging datasets...\033[0m\n"
	@$(PYTHON) scripts/data/fewshot/merge_datasets.py

regen-all: normalize dataset merge ## Regenerate all datasets

# =============================================================================
# Testing & Evaluation
# =============================================================================

test: ## Run Python tests
	@printf "\033[34m→ Running Python tests...\033[0m\n"
	@uv run pytest

test-fewshot: ## Test few-shot compilation
	@printf "\033[34m→ Testing few-shot compilation...\033[0m\n"
	@$(PYTHON) scripts/data/fewshot/test_fewshot_compilation.py

test-backend: ## Test backend integration
	@printf "\033[34m→ Testing backend integration...\033[0m\n"
	@$(PYTHON) scripts/tests/test_fewshot_backend.py

eval: ## Run quality gates comparison (5 cases)
	@printf "\033[34m→ Running quality gates evaluation (5 cases)...\033[0m\n"
	@$(PYTHON) scripts/eval/compare_quality_gates.py --subset 5

eval-full: ## Run full quality gates evaluation (30 cases)
	@printf "\033[34m→ Running full quality gates evaluation (30 cases)...\033[0m\n"
	@$(PYTHON) scripts/eval/compare_quality_gates.py --subset 30

eval-phase3-dry: ## Run Phase 3 40-case offline dry-run eval gate
	@TMPDIR_EVAL="$$(mktemp -d)" && trap 'rm -rf "$$TMPDIR_EVAL"' EXIT && \
		HEMDOV_DISABLE_DOTENV=1 LITELLM_LOCAL_MODEL_COST_MAP=True LITELLM_MODE=PRODUCTION PYTHON_DOTENV_DISABLED=1 \
		$(PYTHON) -m eval.src.engine_comparison_eval \
		--mode dry-run \
		--bundle models/prompt_bundle_v1.json \
		--output "$$TMPDIR_EVAL/phase3-eval-dry-run.json"

eval-phase3-live: ## Run Phase 3 40-case live DeepSeek eval (requires CONFIRM_LIVE_SPEND=1)
	@if [ "$$CONFIRM_LIVE_SPEND" != "1" ]; then \
		echo "Refusing live paid eval: run with CONFIRM_LIVE_SPEND=1 make eval-phase3-live"; \
		exit 2; \
	fi
	@LITELLM_LOCAL_MODEL_COST_MAP=True LITELLM_MODE=PRODUCTION \
		$(PYTHON) -m eval.src.engine_comparison_eval \
		--mode live --confirm-live-spend \
		--repeats 1 \
		--max-budget-usd 0.30 \
		--bundle models/prompt_bundle_v1.json \
		--output eval/phase3-engine-comparison-40cases.json

# =============================================================================
# Raycast Frontend
# =============================================================================

ray-check: ## Check localhost permission in package.json
	@printf "\033[34m→ Checking localhost permission...\033[0m\n"
	@if grep -q '"localhost": true' $(RAYCAST_DIR)/package.json; then \
		printf "\033[32m✓ Localhost permission is present\033[0m\n"; \
		printf "   Extension can connect to http://localhost:$(BACKEND_PORT)\n"; \
	else \
		printf "\033[31m✗ CRITICAL: Localhost permission MISSING from package.json\033[0m\n"; \
		printf "\n"; \
		printf "   Without this permission, the extension CANNOT connect to the DSPy backend.\n"; \
		printf "   You will see: 'DSPy backend not available' errors.\n"; \
		printf "\n"; \
		printf "   \033[33m🔧 FIX: Add this line to $(RAYCAST_DIR)/package.json after 'license':\033[0m\n"; \
		printf "\n"; \
		printf "   {\n"; \
		printf "     \"name\": \"prompt-improver-local\",\n"; \
		printf "     \"license\": \"MIT\",\n"; \
		printf "     \"localhost\": true,  // ← ADD THIS LINE\n"; \
		printf "     \"commands\": [...]\n"; \
		printf "   }\n"; \
		printf "\n"; \
		printf "   Then restart Raycast dev server.\n"; \
		exit 1; \
	fi

ray-dev: ## Start Raycast dev server (with permission pre-check)
	@$(MAKE) --silent ray-check
	@printf "\033[34m→ Starting Raycast dev server...\033[0m\n"
	@cd $(RAYCAST_DIR) && npm run dev

ray-status: ## Show Raycast dev server status
	@printf "\033[1mRaycast Dev Server Status:\033[0m\n"
	@if pgrep -f "ray develop" > /dev/null 2>&1; then \
		pid=$$(pgrep -f "ray develop"); \
		printf "\033[32m● Running\033[0m (PID: $$pid)\n"; \
	else \
		printf "\033[33m○ Stopped\033[0m\n"; \
		printf "\n   Start with: make ray-dev\n"; \
	fi

ray-logs: ## Show Raycast dev server logs
	@printf "\033[34m→ Tailing Raycast dev server logs...\033[0m\n"
	@if [ -f "$(RAYCAST_DIR)/.raycast/dev-server.log" ]; then \
		tail -f $(RAYCAST_DIR)/.raycast/dev-server.log; \
	else \
		printf "\033[33m⚠️  No Raycast dev server log found\033[0m\n"; \
		printf "   Start the dev server first: make ray-dev\n"; \
	fi

# =============================================================================
# Security
# =============================================================================

security-check: ## Verify hooks, .env permissions, ignore hygiene, and staged secrets
	@printf "\033[34m→ Running security checks...\033[0m\n"
	@hooks_path="$$(git config --local --get core.hooksPath || true)"; \
	if [ "$$hooks_path" != ".githooks" ]; then \
		printf "\033[31m✗ core.hooksPath is '%s', expected '.githooks' (run: make install-hooks)\033[0m\n" "$$hooks_path"; \
		exit 1; \
	fi; \
	printf "\033[32m✓ core.hooksPath is .githooks\033[0m\n"
	@if [ -f .env ]; then \
		$(PYTHON) -c 'import os, stat, sys; m = stat.S_IMODE(os.stat(".env").st_mode); sys.exit(0) if m == 0o600 else sys.exit(f".env mode is {oct(m)}, expected 0o600")'; \
		printf "\033[32m✓ .env mode is 600\033[0m\n"; \
	else \
		printf "\033[33m⚠️  .env not present; skipping mode check\033[0m\n"; \
	fi
	@ignored="$$(git ls-files -i -c --exclude-standard)"; \
	unexpected="$$(printf '%s\n' "$$ignored" | grep -vx 'coverage.json' | grep -v '^$$' || true)"; \
	if [ -n "$$unexpected" ]; then \
		printf "\033[31m✗ Unexpected tracked files matching .gitignore:\033[0m\n%s\n" "$$unexpected"; \
		exit 1; \
	fi; \
	printf "\033[32m✓ No unexpected tracked ignored files\033[0m\n"
	@if ! command -v gitleaks >/dev/null 2>&1; then \
		printf "\033[31m✗ gitleaks is required (brew install gitleaks)\033[0m\n"; \
		exit 1; \
	fi
	@rc=0; \
	gitleaks git --pre-commit --staged --config .gitleaks.toml --redact --no-banner --exit-code 42 || rc=$$?; \
	if [ "$$rc" -eq 0 ]; then \
		printf "\033[32m✓ No secrets detected in staged changes\033[0m\n"; \
	elif [ "$$rc" -eq 42 ]; then \
		printf "\033[31m✗ Secret detected in staged changes\033[0m\n"; \
		exit 1; \
	else \
		printf "\033[31m✗ Gitleaks configuration or execution error (exit %s)\033[0m\n" "$$rc"; \
		exit 1; \
	fi

# =============================================================================
# Utils
# =============================================================================

clean: ## Clean generated files
	@printf "\033[34m→ Cleaning generated files...\033[0m\n"
	@rm -f $(BACKEND_PID) $(BACKEND_LOG)
	@rm -rf models/*.json
	@rm -f eval/quality-gates-comparison*.json
	@printf "\033[32m✓ Cleaned\033[0m\n"

# =============================================================================
# Prompt Viewer
# =============================================================================

viewer: ## Open prompt viewer in browser
	@printf "\033[34m→ Opening prompt viewer...\033[0m\n"
	@open http://localhost:$(BACKEND_PORT)/static/viewer.html

history-api: ## Test history API endpoint (list)
	@printf "\033[34m→ Testing history API...\033[0m\n"
	@curl -s http://localhost:$(BACKEND_PORT)/api/v1/history/ | python3 -m json.tool 2>/dev/null || printf "\033[33m⚠️  API not responding\033[0m\n"

history-stats: ## Get history statistics
	@printf "\033[34m→ Getting history stats...\033[0m\n"
	@curl -s http://localhost:$(BACKEND_PORT)/api/v1/history/stats | python3 -m json.tool 2>/dev/null || printf "\033[33m⚠️  API not responding\033[0m\n"

history-search: ## Search prompts (usage: make history-search Q=query)
	@printf "\033[34m→ Searching prompts for '$(Q)'...\033[0m\n"
	@curl -s "http://localhost:$(BACKEND_PORT)/api/v1/history/search?q=$(Q)" | python3 -m json.tool 2>/dev/null || printf "\033[33m⚠️  API not responding\033[0m\n"

# Default target
.DEFAULT_GOAL := help
