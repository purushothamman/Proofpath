"""Transaction-scoped PostgreSQL RLS session context managers (ARCHITECTURE.md §2.4)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from proofpath.contracts.common import Role

_SET_CONTEXT_SQL = text(
    """
    SELECT set_config('app.current_tenant_id', :tenant_id, true),
           set_config('app.current_user_id',   :user_id,   true),
           set_config('app.actor_role',        :actor_role, true)
    """
)


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: UUID
    tenant_id: UUID
    role: Role
    token_version: int


@contextmanager
def tenant_session(
    session_factory: sessionmaker[Session],
    principal: Principal,
) -> Iterator[Session]:
    """Open a single transaction with parameterized transaction-local RLS context."""
    with session_factory() as session:
        with session.begin():
            session.execute(
                _SET_CONTEXT_SQL,
                {
                    "tenant_id": str(principal.tenant_id),
                    "user_id": str(principal.user_id),
                    "actor_role": principal.role.value,
                },
            )
            yield session


@contextmanager
def system_session(
    session_factory: sessionmaker[Session],
    tenant_id: UUID,
) -> Iterator[Session]:
    """Open a single transaction in system context scoped strictly to one tenant."""
    with session_factory() as session:
        with session.begin():
            session.execute(
                _SET_CONTEXT_SQL,
                {
                    "tenant_id": str(tenant_id),
                    "user_id": "",
                    "actor_role": "system",
                },
            )
            yield session


@contextmanager
def auth_session(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    """Open a fail-closed transaction without tenant context (for SECURITY DEFINER auth calls)."""
    with session_factory() as session:
        with session.begin():
            yield session
