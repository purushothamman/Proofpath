.PHONY: sync lint format typecheck imports test export-contracts up down migrate seed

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
