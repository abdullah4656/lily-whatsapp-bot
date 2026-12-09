.PHONY: install up down reset migrate seed aliases check-zones run chat test test-rules test-db test-llm lint fmt

install:      ## Install deps into .venv
	uv sync

up:           ## Start local Postgres + app (docker)
	docker compose up --build -d

down:
	docker compose down

reset:        ## Drop the local DB volume and rebuild it from docs/reference
	docker compose down -v && docker compose up --build -d

migrate:
	uv run alembic upgrade head

seed:
	uv run python -m app.seed

aliases:      ## Rebuild bot.area_aliases from public.delivery_zones
	uv run python -m app.pricing.sync_area_aliases

check-zones:  ## Compare delivery_zones (DB) with DELIVERY_DATA in cart-v.js
	uv run python -m app.pricing.check_zones

run:          ## Run the app locally (against the docker DB)
	uv run uvicorn app.main:app --reload

chat:         ## Chat with the bot locally: real model, fake data (needs ANTHROPIC_API_KEY)
	uv run python -m app.cli chat

test:         ## Unit tests (no database needed)
	uv run pytest -m "not db and not llm"

test-rules:   ## Business-rule tests (spec Phase 2 "done when")
	uv run pytest tests/rules

test-db:      ## DB tests against the local docker Postgres
	TEST_DATABASE_URL=postgresql+asyncpg://lily_bot:lily_bot_dev@localhost:5432/lily \
	TEST_ADMIN_DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/lily \
	uv run pytest tests/db tests/contract

test-llm:     ## Example scenarios against the REAL model (costs a little; needs ANTHROPIC_API_KEY)
	uv run pytest tests/llm -m llm -v

lint:
	uv run ruff check . && uv run ruff format --check .

fmt:
	uv run ruff check --fix . && uv run ruff format .
