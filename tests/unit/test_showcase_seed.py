"""Unit tests for showcase_seed pure helpers and strict contract validation."""

from __future__ import annotations

import io
import json
from pathlib import Path

from pypdf import PdfReader

from proofpath.contracts.common import JobStatus
from proofpath.showcase_seed import (
    _ASSESSMENT_SPECS,
    _JOB_SPECS,
    append_jsonl_events_idempotent,
    build_extracted_credential_payload,
    deterministic_uuid,
    ensure_local_blob,
    make_showcase_pdf,
)


def test_deterministic_uuid_and_pdf_and_blob_idempotency(tmp_path: Path) -> None:
    assert deterministic_uuid("job:asha_aws") == deterministic_uuid("job:asha_aws")
    assert deterministic_uuid("job:asha_aws") != deterministic_uuid("job:asha_sih")

    pdf = make_showcase_pdf(["ProofPath Showcase", "AWS Certified Cloud Practitioner"])
    assert pdf.startswith(b"%PDF-") and len(pdf) > 100
    reader = PdfReader(io.BytesIO(pdf))
    assert "AWS Certified Cloud Practitioner" in (reader.pages[0].extract_text() or "")

    uri1 = ensure_local_blob(tmp_path / "blobs", "t/showcase/cert.pdf", pdf)
    uri2 = ensure_local_blob(tmp_path / "blobs", "t/showcase/cert.pdf", b"should-not-overwrite")
    assert uri1 == uri2
    assert Path(uri1[len("file://") :]).read_bytes() == pdf


def test_jsonl_append_idempotent_deduplicates_event_ids(tmp_path: Path) -> None:
    ev1 = {"event_id": "e1", "terminal_status": "COMPLETED"}
    ev2 = {"event_id": "e2", "terminal_status": "REJECTED"}
    assert append_jsonl_events_idempotent(tmp_path, [ev1, ev2]) == 2
    assert append_jsonl_events_idempotent(tmp_path, [ev1, ev2]) == 0
    lines = (tmp_path / "verification_events.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(ln)["event_id"] for ln in lines] == ["e1", "e2"]


def test_all_completed_showcase_specs_pass_strict_contract_and_leave_demo_hook() -> None:
    for spec in _JOB_SPECS:
        if spec.status == JobStatus.COMPLETED:
            payload = build_extracted_credential_payload(spec)
            assert payload["extraction_schema_version"] == "1.0"
            assert payload["title"] == spec.title

    # Live demo hook: Asha's PostgreSQL & Backend cert must stay unassessed
    assessed_job_keys = {a.job_key for a in _ASSESSMENT_SPECS}
    assert "asha_postgres" not in assessed_job_keys
    assert any(a.tab_switches > 0 for a in _ASSESSMENT_SPECS)
