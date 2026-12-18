.DEFAULT_GOAL := help
.PHONY: help up down clean health seed test eval load logs ps reset-domain

COMPOSE ?= docker compose
CONFIG ?= baseline
CONCURRENCY ?= 4

help: ## Show targets
	@grep -E '^[a-zA-z_-]+:.*?##' $(MAKEFILE_LIST) | awk 'BEGIN {FS=":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

up: ## Build and start stack; keep volumes
	@test -f .env || cp .env.example .env
	mkdir -p work/app work/domain reports/artifacts
	$(COMPOSE) up -d --build
	@echo "waiting for health..."
	@set -a; [ -f .env ] && . ./.env; set +a; \
	for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do \
	  curl -sf http://127.0.0.1:$${APP_PORT:-18080}/health >/dev/null && break; \
	  sleep 2; \
	done
	@$(MAKE) --no-print-directory health

down: ## Stop services, keep data
	$(COMPOSE) down

clean: ## Remove project containers/volumes/work data
	$(COMPOSE) down -v --remove-orphans
	rm -rf work/app/* work/domain/* reports/artifacts/*
	@echo "Removed compose volumes and work/* for this homework project only."

health: ## Check app + deps; show LLM availability separately
	@set -a; [ -f .env ] && . ./.env; set +a; \
	curl -s http://127.0.0.1:$${APP_PORT:-18080}/health | python3 -m json.tool

seed: ## Load fixtures; safe to re-run
	$(COMPOSE) exec -T app python seed.py
	@set -a; [ -f .env ] && . ./.env; set +a; \
	curl -s -X POST http://127.0.0.1:$${DOMAIN_PORT:-8081}/admin/reset >/dev/null
	@echo "knowledge indexed; domain state reset to fixture"

reset-domain: ## Reset only domain HTTP state to fixture
	@set -a; [ -f .env ] && . ./.env; set +a; \
	curl -s -X POST http://127.0.0.1:$${DOMAIN_PORT:-8081}/admin/reset

test: ## Offline automatic checks (restart app in mock mode, then restore LLM)
	@echo ">> recreate app in mock mode for tests"
	@MOCK_LLM=1 $(COMPOSE) up -d --force-recreate --no-deps app
	@set -a; [ -f .env ] && . ./.env; set +a; \
	for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do \
	  curl -sf http://127.0.0.1:$${APP_PORT:-18080}/health >/dev/null && break; \
	  sleep 2; \
	done
	$(COMPOSE) exec -T -e APP_URL=http://127.0.0.1:8080 app pytest -q /tests
	@echo ">> restore app with configured LLM and re-seed embeddings"
	@MOCK_LLM=0 $(COMPOSE) up -d --force-recreate --no-deps app
	@set -a; [ -f .env ] && . ./.env; set +a; \
	for i in 1 2 3 4 5 6 7 8 9 10; do \
	  curl -sf http://127.0.0.1:$${APP_PORT:-18080}/health >/dev/null && break; \
	  sleep 2; \
	done
	@$(MAKE) --no-print-directory seed

eval: ## Run eval split; CONFIG=baseline|candidate
	$(COMPOSE) exec -T -e AGENT_CONFIG=$(CONFIG) app python /scripts/eval_runner.py --split eval --config $(CONFIG)

load: ## Load test; CONFIG=... CONCURRENCY=1|4|8
	$(COMPOSE) exec -T -e AGENT_CONFIG=$(CONFIG) app python /scripts/load_runner.py --config $(CONFIG) --concurrency $(CONCURRENCY)

logs: ## Follow logs
	$(COMPOSE) logs -f

ps: ## Service status
	$(COMPOSE) ps
