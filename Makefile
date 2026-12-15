.PHONY: sync lint format typecheck imports test export-contracts up down migrate seed gcp-pause gcp-resume deploy-smoke

sync:
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

typecheck:
	uv run mypy src/proofpath

imports:
	uv run lint-imports

test:
	uv run pytest

export-contracts:
	uv run python -m proofpath.cli export-schemas

up:
	docker compose up --build

down:
	docker compose down -v

migrate:
	uv run python -m proofpath.cli db-bootstrap
	uv run alembic upgrade head

seed:
	uv run python -m proofpath.cli seed-demo

GCP_REGION ?= asia-south1
SQL_INSTANCE ?= proofpath-pg

gcp-pause:
	gcloud sql instances patch $(SQL_INSTANCE) --project=$(GCP_PROJECT) --activation-policy=NEVER --quiet
	@for j in proofpath-sweep proofpath-export-profiles proofpath-dbt-hourly proofpath-dbt-weekly-refresh; do \
		gcloud scheduler jobs pause $$j --project=$(GCP_PROJECT) --location=$(GCP_REGION) --quiet || true; \
	done

gcp-resume:
	gcloud sql instances patch $(SQL_INSTANCE) --project=$(GCP_PROJECT) --activation-policy=ALWAYS --quiet
	@for j in proofpath-sweep proofpath-export-profiles proofpath-dbt-hourly proofpath-dbt-weekly-refresh; do \
		gcloud scheduler jobs resume $$j --project=$(GCP_PROJECT) --location=$(GCP_REGION) --quiet || true; \
	done

deploy-smoke:
	uv run python scripts/smoke_test.py
