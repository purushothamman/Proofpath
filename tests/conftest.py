"""Shared pytest fixtures for PostgreSQL 16 RLS and API integration tests."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from proofpath.cli import cmd_db_bootstrap
from proofpath.db.engine import build_engine, build_session_factory
from proofpath.services.auth import hash_password

DEFAULT_OWNER_URL = (
    "postgresql+psycopg://proofpath_owner:dev_owner_password_change_me@localhost:5432/proofpath"
)
DEFAULT_APP_URL = (
    "postgresql+psycopg://proofpath_app:dev_app_password_change_me@localhost:5432/proofpath"
)
DEFAULT_WORKER_URL = (
    "postgresql+psycopg://proofpath_worker:dev_worker_password_change_me@localhost:5432/proofpath"
)


def _postgres_reachable(url: str) -> bool:
    engine = create_engine(url, connect_args={"connect_timeout": 2})
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def pg_urls() -> dict[str, str]:
    owner_url = os.environ.get("TEST_OWNER_DATABASE_URL", DEFAULT_OWNER_URL)
    app_url = os.environ.get("TEST_APP_DATABASE_URL", DEFAULT_APP_URL)
    worker_url = os.environ.get("TEST_WORKER_DATABASE_URL", DEFAULT_WORKER_URL)
    if not _postgres_reachable(owner_url):
        pytest.skip(
            "PostgreSQL 16 not reachable at TEST_OWNER_DATABASE_URL / localhost:5432; "
            "run `docker compose up -d postgres` to execute RLS and DB integration tests."
        )
    return {"owner": owner_url, "app": app_url, "worker": worker_url}


@pytest.fixture(scope="session")
def migrated_db(pg_urls: dict[str, str]) -> dict[str, str]:
    os.environ["OWNER_DATABASE_URL"] = pg_urls["owner"]
    os.environ["DB_APP_PASSWORD"] = os.environ.get("DB_APP_PASSWORD", "dev_app_password_change_me")
    os.environ["DB_WORKER_PASSWORD"] = os.environ.get(
        "DB_WORKER_PASSWORD", "dev_worker_password_change_me"
    )
    cmd_db_bootstrap(None)  # type: ignore[arg-type]

    repo_root = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(repo_root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(repo_root / "migrations"))
    command.upgrade(alembic_cfg, "head")
    return pg_urls


@pytest.fixture(scope="session")
def owner_engine(migrated_db: dict[str, str]) -> Iterator[Engine]:
    eng = create_engine(migrated_db["owner"])
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture(scope="session")
def app_engine(migrated_db: dict[str, str]) -> Iterator[Engine]:
    eng = build_engine(migrated_db["app"], service="test-api", pool_size=3)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture(scope="session")
def worker_engine(migrated_db: dict[str, str]) -> Iterator[Engine]:
    eng = build_engine(migrated_db["worker"], service="test-worker", pool_size=2)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture(scope="session")
def app_session_factory(app_engine: Engine) -> sessionmaker[Session]:
    return build_session_factory(app_engine)


@pytest.fixture(scope="session")
def worker_session_factory(worker_engine: Engine) -> sessionmaker[Session]:
    return build_session_factory(worker_engine)


def create_test_tenant_fixture(owner_engine: Engine, prefix: str) -> dict[str, object]:
    """Create an isolated tenant with admin, officer, and 2 students."""
    suffix = uuid4().hex[:8]
    slug = f"{prefix}-{suffix}"
    pw_plain = "TestPassw0rd!2026"
    pw_hash = hash_password(pw_plain)

    with owner_engine.begin() as conn:
        tenant_id: UUID = conn.execute(
            text("INSERT INTO app.tenants (slug, name) VALUES (:slug, :name) RETURNING tenant_id"),
            {"slug": slug, "name": f"College {slug}"},
        ).scalar_one()

        admin_id: UUID = conn.execute(
            text(
                "INSERT INTO app.users (tenant_id, email, password_hash, role, full_name) "
                "VALUES (:t, :e, :p, 'admin', 'Admin User') RETURNING user_id"
            ),
            {"t": tenant_id, "e": f"admin@{slug}.edu.in", "p": pw_hash},
        ).scalar_one()

        officer_id: UUID = conn.execute(
            text(
                "INSERT INTO app.users (tenant_id, email, password_hash, role, full_name) "
                "VALUES (:t, :e, :p, 'placement_officer', 'Officer User') RETURNING user_id"
            ),
            {"t": tenant_id, "e": f"officer@{slug}.edu.in", "p": pw_hash},
        ).scalar_one()

        student1_id: UUID = conn.execute(
            text(
                "INSERT INTO app.users (tenant_id, email, password_hash, role, full_name, "
                "roll_number, department, program, admission_year, graduation_year, "
                "gender, social_category) "
                "VALUES (:t, :e, :p, 'student', 'Asha Rao', :r, 'CSE', 'BTECH', "
                "2023, 2027, 'FEMALE', 'GEN') "
                "RETURNING user_id"
            ),
            {"t": tenant_id, "e": f"student1@{slug}.edu.in", "p": pw_hash, "r": f"R1-{suffix}"},
        ).scalar_one()

        student2_id: UUID = conn.execute(
            text(
                "INSERT INTO app.users (tenant_id, email, password_hash, role, full_name, "
                "roll_number, department, program, admission_year, graduation_year) "
                "VALUES (:t, :e, :p, 'student', 'Vikram Iyer', :r, 'ECE', 'BTECH', 2023, 2027) "
                "RETURNING user_id"
            ),
            {"t": tenant_id, "e": f"student2@{slug}.edu.in", "p": pw_hash, "r": f"R2-{suffix}"},
        ).scalar_one()

    return {
        "tenant_id": tenant_id,
        "slug": slug,
        "password": pw_plain,
        "admin_id": admin_id,
        "admin_email": f"admin@{slug}.edu.in",
        "officer_id": officer_id,
        "officer_email": f"officer@{slug}.edu.in",
        "student1_id": student1_id,
        "student1_email": f"student1@{slug}.edu.in",
        "student2_id": student2_id,
        "student2_email": f"student2@{slug}.edu.in",
    }
