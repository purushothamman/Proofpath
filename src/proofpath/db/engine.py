"""SQLAlchemy 2.0 engine factory and startup role safety check (ARCHITECTURE.md §2.2, §2.9)."""

from __future__ import annotations

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

_ROLE_SAFETY_SQL = text(
    """
    SELECT r.rolsuper,
           r.rolbypassrls,
           (
               (EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'proofpath_owner')
                AND pg_has_role(current_user, 'proofpath_owner', 'MEMBER'))
               OR (EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'neondb_owner')
                AND pg_has_role(current_user, 'neondb_owner', 'MEMBER'))
               OR (EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'neon_superuser')
                AND pg_has_role(current_user, 'neon_superuser', 'MEMBER'))
           ) AS is_owner_member
    FROM pg_roles r
    WHERE r.rolname = current_user
    """
)


def build_engine(
    database_url: str,
    *,
    service: str = "api",
    pool_size: int = 3,
) -> Engine:
    """Create a pooled SQLAlchemy 2.0 engine adhering to §2.9 connection budgets."""
    return create_engine(
        database_url,
        pool_size=pool_size,
        max_overflow=0,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_timeout=10,
        connect_args={"application_name": f"proofpath-{service}"},
    )


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def verify_runtime_db_role(engine: Engine) -> None:
    """Refuse to boot if runtime DB role is superuser, BYPASSRLS, or owner member (§2.2)."""
    with engine.connect() as conn:
        row = conn.execute(_ROLE_SAFETY_SQL).mappings().one_or_none()
        if row is None:
            raise RuntimeError("Could not resolve current PostgreSQL role in pg_roles")
        if row["rolsuper"] or row["rolbypassrls"] or row["is_owner_member"]:
            raise RuntimeError(
                "Unsafe runtime DB role: must be NOSUPERUSER, NOBYPASSRLS, "
                "and not a member of proofpath_owner"
            )
