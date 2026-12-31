"""Static security & route-table invariants (ARCHITECTURE.md §1.3, §2.4, §4.3)."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from proofpath.adapters.memory_publisher import InMemoryPublisher
from proofpath.api.main import create_app
from proofpath.config import Settings


def test_every_protected_v1_route_declares_require_roles() -> None:
    app = create_app(
        Settings(environment="local", messaging_backend="memory"),
        publisher=InMemoryPublisher(),
        verify_db_role_on_startup=False,
    )
    exempt = {
        ("/v1/auth/token", "POST"),
        ("/v1/dev/blobs/{key:path}", "GET"),
        ("/v1/public/verify/{share_token}", "GET"),
    }
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/v1"):
            continue
        for method in route.methods:
            if (route.path, method) in exempt:
                continue
            has_rbac = any(
                hasattr(dep.call, "_proofpath_roles") for dep in route.dependant.dependencies
            )
            assert has_rbac, f"Route {method} {route.path} is missing require_roles(...)"


def test_internal_routes_never_mounted_on_api() -> None:
    app = create_app(
        Settings(environment="prod", messaging_backend="memory"),
        publisher=InMemoryPublisher(),
        verify_db_role_on_startup=False,
    )
    for route in app.routes:
        if isinstance(route, APIRoute):
            assert not route.path.startswith("/internal"), f"Unexpected internal route {route.path}"
            assert not route.path.startswith("/v1/dev"), f"Dev route mounted in prod: {route.path}"

    client = TestClient(app)
    resp = client.post("/internal/worker/consume", json={})
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"


def test_no_string_formatted_set_local_in_src() -> None:
    src_root = Path(__file__).resolve().parents[2] / "src" / "proofpath"
    pattern = re.compile(r"SET\s+LOCAL", re.IGNORECASE)
    for py_file in src_root.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        assert not pattern.search(content), f"Forbidden SET LOCAL found in {py_file}"
