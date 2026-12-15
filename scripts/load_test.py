"""100-concurrent POST /v1/submissions burst load-test harness (ARCHITECTURE.md §7.5)."""

from __future__ import annotations

import asyncio
import math
import os
import sys
import time
import uuid
from dataclasses import dataclass

import httpx

_VALID_PDF_TEMPLATE = (
    b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n% ProofPath Burst Certificate {tag}\n%%EOF\n"
)
_POISON_PDF = b"%PDF-1.4\n%__corrupt__ poison payload without valid xref\n"


@dataclass(frozen=True)
class BurstItem:
    filename: str
    content: bytes
    kind: str  # "unique" | "duplicate" | "poison"


def build_burst_corpus(
    total: int = 100,
    *,
    poison_count: int = 5,
    duplicate_count: int = 15,
) -> list[BurstItem]:
    """Build a mixed burst corpus: unique valid PDFs, deliberate duplicates, and poison PDFs."""
    if poison_count + duplicate_count > total:
        raise ValueError("poison_count + duplicate_count must not exceed total")
    items: list[BurstItem] = []
    dup_bytes = _VALID_PDF_TEMPLATE.replace(b"{tag}", f"dup-{uuid.uuid4()}".encode())
    for i in range(poison_count):
        items.append(
            BurstItem(filename=f"poison_{i}__corrupt.pdf", content=_POISON_PDF, kind="poison")
        )
    for i in range(duplicate_count):
        items.append(BurstItem(filename=f"dup_{i}.pdf", content=dup_bytes, kind="duplicate"))
    unique_count = total - poison_count - duplicate_count
    for i in range(unique_count):
        payload = _VALID_PDF_TEMPLATE.replace(b"{tag}", f"uniq-{i}-{uuid.uuid4()}".encode())
        items.append(BurstItem(filename=f"cert_{i}.pdf", content=payload, kind="unique"))
    return items


def compute_percentile(latencies_ms: list[float], pct: float) -> float:
    """Compute nearest-rank percentile in milliseconds."""
    if not latencies_ms:
        return 0.0
    ordered = sorted(latencies_ms)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return ordered[idx]


async def _submit_one(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    item: BurstItem,
) -> tuple[int, float]:
    t0 = time.perf_counter()
    resp = await client.post(
        url,
        headers=headers,
        files={"file": (item.filename, item.content, "application/pdf")},
        data={"document_type_hint": "COURSE_CERTIFICATION"},
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return resp.status_code, elapsed_ms


async def run_burst_load_test(
    base_url: str,
    *,
    tenant_slug: str,
    email: str,
    password: str,
    total: int = 100,
) -> dict[str, float | int]:
    async with httpx.AsyncClient(timeout=30.0) as client:
        tok = await client.post(
            f"{base_url.rstrip('/')}/v1/auth/token",
            json={"tenant_slug": tenant_slug, "email": email, "password": password},
        )
        tok.raise_for_status()
        headers = {"Authorization": f"Bearer {tok.json()['access_token']}"}

        corpus = build_burst_corpus(total=total)
        submit_url = f"{base_url.rstrip('/')}/v1/submissions"
        results = await asyncio.gather(
            *[_submit_one(client, submit_url, headers, it) for it in corpus]
        )

    statuses = [status for status, _ in results]
    latencies = [lat for _, lat in results]
    server_errors = sum(1 for s in statuses if s >= 500)
    p50 = compute_percentile(latencies, 50)
    p95 = compute_percentile(latencies, 95)
    p99 = compute_percentile(latencies, 99)

    summary = {
        "total": len(results),
        "accepted_202": sum(1 for s in statuses if s == 202),
        "server_errors_5xx": server_errors,
        "p50_ms": round(p50, 2),
        "p95_ms": round(p95, 2),
        "p99_ms": round(p99, 2),
    }
    print(f"Burst load test summary: {summary}")
    assert server_errors == 0, f"Encountered {server_errors} 5xx responses"
    assert p95 < 800.0, f"p95 latency {p95:.2f}ms exceeded 800ms budget"
    return summary


def main() -> int:
    base_url = os.environ.get("LOAD_API_URL", "http://localhost:8000")
    tenant_slug = os.environ.get("LOAD_TENANT_SLUG", "demo-college-a")
    email = os.environ.get("LOAD_EMAIL", "asha@demo-a.edu.in")
    password = os.environ.get("LOAD_PASSWORD", "DemoPassw0rd!2026")
    asyncio.run(
        run_burst_load_test(
            base_url,
            tenant_slug=tenant_slug,
            email=email,
            password=password,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
