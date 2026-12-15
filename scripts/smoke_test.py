"""Post-deploy end-to-end smoke test for ProofPath API (ARCHITECTURE.md §6.7, §7.5)."""

from __future__ import annotations

import os
import sys
import time
import uuid

import httpx

_MINIMAL_PDF = (
    b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n"
    b"% ProofPath Smoke Test Certificate - Asha Nair\n%%EOF\n"
)


def build_url(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


def run_smoke_test(
    base_url: str,
    *,
    tenant_slug: str,
    email: str,
    password: str,
    timeout_seconds: float = 60.0,
) -> None:
    with httpx.Client(timeout=15.0) as client:
        # 1. Health & readiness
        for path in ("/healthz", "/readyz"):
            resp = client.get(build_url(base_url, path))
            assert resp.status_code == 200, f"{path} returned {resp.status_code}"

        # 2. Internal worker route must NOT be exposed on public API
        internal = client.post(build_url(base_url, "/internal/worker/consume"), json={})
        assert internal.status_code == 404, (
            f"Expected 404 on /internal/*, got {internal.status_code}"
        )

        # 3. Login
        tok_resp = client.post(
            build_url(base_url, "/v1/auth/token"),
            json={"tenant_slug": tenant_slug, "email": email, "password": password},
        )
        assert tok_resp.status_code == 200, f"Login failed: {tok_resp.status_code} {tok_resp.text}"
        token = tok_resp.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # 4. Upload unique PDF
        unique_pdf = _MINIMAL_PDF + f"\n% smoke={uuid.uuid4()}\n".encode()
        sub_resp = client.post(
            build_url(base_url, "/v1/submissions"),
            headers=headers,
            files={"file": ("smoke_cert.pdf", unique_pdf, "application/pdf")},
            data={"document_type_hint": "COURSE_CERTIFICATION"},
        )
        assert sub_resp.status_code == 202, f"Submission failed: {sub_resp.status_code}"
        job_id = sub_resp.json()["job_id"]

        # 5. Poll until terminal state
        deadline = time.monotonic() + timeout_seconds
        terminal = {"COMPLETED", "DEAD_LETTER"}
        while time.monotonic() < deadline:
            job_resp = client.get(build_url(base_url, f"/v1/jobs/{job_id}"), headers=headers)
            assert job_resp.status_code == 200, f"Job poll failed: {job_resp.status_code}"
            status = job_resp.json()["status"]
            if status in terminal:
                print(f"Smoke test passed: job_id={job_id} status={status}")
                return
            time.sleep(2.0)

        raise TimeoutError(f"Job {job_id} did not reach terminal status within {timeout_seconds}s")


def main() -> int:
    base_url = os.environ.get("SMOKE_API_URL", "http://localhost:8000")
    tenant_slug = os.environ.get("SMOKE_TENANT_SLUG", "demo-college-a")
    email = os.environ.get("SMOKE_EMAIL", "asha@demo-a.edu.in")
    password = os.environ.get("SMOKE_PASSWORD", "DemoPassw0rd!2026")
    run_smoke_test(base_url, tenant_slug=tenant_slug, email=email, password=password)
    return 0


if __name__ == "__main__":
    sys.exit(main())
