.PHONY: bootstrap ci install dev test lint fmt migrate-local migrate-remote deploy logs smoke e2e webhook

VERSION := $(shell git rev-parse --short HEAD 2>/dev/null || echo dev)

bootstrap:          ## first-time setup on a Cloudflare account (D1, queues, secrets, deploy, webhook)
	bash scripts/bootstrap.sh

ci: lint test       ## what CI runs

install:            ## install Python tooling
	uv sync

dev:                ## run locally on http://localhost:8787 (user id 1 = bot admin, for scripts/e2e_job.sh)
	uv run pywrangler dev --port 8787 --var BOT_ADMIN_IDS:1 --var VERIFIER:$(or $(VERIFIER),fake)

test:               ## unit tests (pure Python, no Cloudflare needed)
	uv run pytest -q

lint:
	uv run ruff check src tests scripts && uv run ruff format --check src tests scripts

fmt:
	uv run ruff check --fix src tests scripts && uv run ruff format src tests scripts

migrate-local:
	npx --yes wrangler d1 migrations apply fieldproof --local

migrate-remote:
	npx --yes wrangler d1 migrations apply fieldproof --remote

deploy: test migrate-remote   ## test, migrate, deploy
	uv run pywrangler deploy --var VERSION:$(VERSION)

logs:               ## stream JSON logs from the deployed worker
	npx --yes wrangler tail fieldproof --format json

smoke:              ## end-to-end checks; URL=https://... for deployed
	bash scripts/smoke.sh $(URL)

e2e:                ## full job flow with the fake verifier (local: make dev first)
	bash scripts/e2e_job.sh $(URL)

webhook:            ## point Telegram at the deployed worker: make webhook URL=https://...
	uv run python scripts/set_webhook.py $(URL)
