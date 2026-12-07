"""Verify committed JSON Schema and OpenAPI snapshots stay in sync (§3.8, §4.1)."""

from __future__ import annotations

import argparse
from pathlib import Path

from proofpath.cli import cmd_export_schemas


def test_contract_and_openapi_snapshots_are_up_to_date() -> None:
    contracts_dir = Path(__file__).resolve().parents[2] / "contracts"
    args = argparse.Namespace(output_dir=str(contracts_dir), check=True)
    assert cmd_export_schemas(args) == 0
