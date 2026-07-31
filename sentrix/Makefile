.DEFAULT_GOAL := help
SHELL := /bin/bash
API  := services/api
AI   := services/ai
EDGE := services/edge
WEB  := web

.PHONY: help
help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | \
	 awk 'BEGIN{FS=":.*?## "};{printf "  \033[36m%-22s\033[0m %s\n",$$1,$$2}'

# ------------------------------------------------------------------ setup
.PHONY: install
install: ## Install all dependencies
	cd $(API) && pip install -r requirements-dev.txt
	cd $(AI)  && pip install -r requirements.txt
	cd $(WEB) && npm install

.PHONY: env
env: ## Create .env from the example
	@test -f .env || cp $(API)/.env.example .env
	@echo ".env ready — set SECRET_KEY and CREDENTIAL_MASTER_KEY before production"

# -------------------------------------------------------------- database
.PHONY: migrate
migrate: ## Apply database migrations
	cd $(API) && python -m alembic upgrade head

.PHONY: migration
migration: ## Create a migration:  make migration m="add x"
	cd $(API) && python -m alembic revision --autogenerate -m "$(m)"

.PHONY: downgrade
downgrade: ## Roll back one migration
	cd $(API) && python -m alembic downgrade -1

.PHONY: timescale
timescale: ## Convert hot tables to TimescaleDB hypertables
	./scripts/init-timescale.sh

.PHONY: seed
seed: ## Seed plans, skills and the compatibility matrix
	cd $(API) && python -m app.seed

.PHONY: seed-demo
seed-demo: ## Seed reference data plus a full demo tenant
	cd $(API) && python -m app.seed --demo

# ------------------------------------------------------------------- run
.PHONY: dev
dev: ## Run the API with hot reload
	cd $(API) && uvicorn app.main:app --reload --port 8000

.PHONY: dev-ai
dev-ai: ## Run the AI inference service
	cd $(AI) && uvicorn app.main:app --reload --port 8100

.PHONY: dev-web
dev-web: ## Run the web dashboard
	cd $(WEB) && npm run dev

.PHONY: edge-enroll
edge-enroll: ## Enrol an edge node:  make edge-enroll qr="sentrix://enroll?..."
	cd $(EDGE) && python -m agent.agent --enroll "$(qr)" --api http://127.0.0.1:8000

.PHONY: edge-run
edge-run: ## Run the edge agent
	cd $(EDGE) && python -m agent.agent --run

.PHONY: edge-status
edge-status: ## Show local edge agent status
	cd $(EDGE) && python -m agent.agent --status

.PHONY: up
up: ## Start the full stack in Docker
	docker compose up -d --build
	@echo "API   http://localhost:8000/docs"
	@echo "Web   http://localhost:3000"
	@echo "AI    http://localhost:8100/health"
	@echo "Graf  http://localhost:3001"

.PHONY: down
down: ## Stop the stack
	docker compose down

.PHONY: logs
logs: ## Tail service logs
	docker compose logs -f api ai web

# ------------------------------------------------------------ quality
.PHONY: test
test: ## Run the test suite
	cd $(API) && pytest -q

.PHONY: test-cov
test-cov: ## Run tests with a coverage report
	cd $(API) && pytest --cov=app --cov-report=term-missing --cov-report=html

.PHONY: lint
lint: ## Lint every service
	cd $(API)  && ruff check app tests
	cd $(AI)   && ruff check app
	cd $(EDGE) && ruff check agent
	cd $(WEB)  && npx tsc --noEmit

.PHONY: format
format: ## Auto-format the codebase
	cd $(API)  && ruff format app tests && ruff check app tests --fix
	cd $(AI)   && ruff format app
	cd $(EDGE) && ruff format agent

.PHONY: check
check: lint test ## Lint and test — run this before pushing
	cd $(AI) && python scripts/check_cascade.py
	python scripts/check_manifests.py
	@echo "All checks passed"

.PHONY: openapi
openapi: ## Export the OpenAPI schema
	cd $(API) && python scripts/check_openapi.py && cp /tmp/openapi.json ../../docs/openapi.json

# ------------------------------------------------------------- workers
.PHONY: worker-metering worker-retention worker-predictions
worker-metering: ## Capture daily usage meters
	cd $(API) && python -m app.workers.metering
worker-retention: ## Enforce DPDP retention and write deletion proofs
	cd $(API) && python -m app.workers.retention
worker-predictions: ## Generate predictive-maintenance alerts and tickets
	cd $(API) && python -m app.workers.predictions

# --------------------------------------------------------------- deploy
.PHONY: k8s-validate
k8s-validate: ## Validate Kubernetes manifests
	python scripts/check_manifests.py

.PHONY: k8s-apply
k8s-apply: ## Apply manifests to the current cluster context
	kubectl apply -f infra/k8s/

.PHONY: clean
clean: ## Remove caches and build artefacts
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .pytest_cache -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .ruff_cache -exec rm -rf {} + 2>/dev/null || true
	rm -rf $(API)/htmlcov $(API)/.coverage $(WEB)/.next
