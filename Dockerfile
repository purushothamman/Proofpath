# syntax=docker/dockerfile:1.7
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

RUN pip install --no-cache-dir uv>=0.5.0

COPY pyproject.toml uv.lock* ARCHITECTURE.md ./
COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini

RUN uv sync --no-dev

RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000 8001

CMD ["sh", "-c", "if [ \"$PROOFPATH_SERVICE\" = \"api\" ]; then exec uvicorn proofpath.api.main:app --host 0.0.0.0 --port ${PORT:-8000}; elif [ \"$PROOFPATH_SERVICE\" = \"worker\" ]; then exec uvicorn proofpath.worker.main:app --host 0.0.0.0 --port ${PORT:-8001}; else echo \"Unsupported PROOFPATH_SERVICE=$PROOFPATH_SERVICE in Phase 2\" >&2; exit 1; fi"]
