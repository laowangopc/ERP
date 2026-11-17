"""TC-LOOP-008: independent file/database evidence, not a runner's PASS flags."""
from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from sample_loop_checks import verify_sample_loop
from sample_loop_runner import run_sample_matrix


@pytest.fixture(scope="module")
def checked_matrix(tmp_path_factory):
    # Explicit read-only reuse allows adversarial report checks against the
    # exact completed runtime evidence, without re-running human mutations.
    existing = os.environ.get("WZ_FINANCE_LOOP_CHECK_REPORT")
    if existing:
        path = Path(existing).resolve(strict=True)
        assert path.name == "sample-loop-evidence.json" and path.is_relative_to(Path("C:/Temp").resolve())
        return path.parent, json.loads(path.read_text(encoding="utf-8"))
    root = tmp_path_factory.mktemp("sample-loop-checker")
    report = run_sample_matrix(root)
    return root, report


def test_loop008_independent_checker_accepts_actual_evidence(checked_matrix):
    root, report = checked_matrix
    result = verify_sample_loop(root, report)
    assert result == {"inputs": 30, "receipts": 28, "confirmed": 26,
                      "closed_duplicate_sources": 1, "rejected_sources": 1, "pending_manual": 2}


@pytest.mark.parametrize("damage", ["missing_sample", "duplicate_id", "outcome", "input_hash", "evidence_hash",
    "no_render", "render_hash", "manual_provenance", "candidate_fields", "revision", "ledger_id",
    "search_ids", "package_hash", "package_escape", "audit_event", "restart_counts", "auto_confirm",
    "missing_field_accepted", "manifest_hash", "no_checkpoints", "foreign_render", "review_projection",
    "ledger_projection", "edit_http", "confirm_http", "package_items", "package_totals", "monthly_search",
    "missing_index", "s30_full_instruction", "s30_text", "s30_raw", "pending_search_claim",
    "empty_checkpoints", "missing_s30"])
def test_loop008_forged_or_incomplete_evidence_rejected(checked_matrix, damage):
    root, original = checked_matrix
    report = deepcopy(original)
    sample = report["samples"][0]
    if damage == "missing_sample":
        report["samples"].pop()
    elif damage == "duplicate_id":
        report["samples"][-1]["id"] = "S01"
    elif damage == "outcome":
        report["samples"][27]["outcome"] = "CONFIRMED_ARCHIVED"
    elif damage == "input_hash":
        sample["input_sha256"] = "0" * 64
    elif damage == "evidence_hash":
        sample["evidence_sha256"] = "0" * 64
    elif damage == "no_render":
        sample["render_pages"] = []
    elif damage == "render_hash":
        sample["render_pages"][0]["sha256"] = "0" * 64
    elif damage == "manual_provenance":
        sample["manual_provenance"] = "source-document"
    elif damage == "candidate_fields":
        sample["candidate_fields"]["total_fen"] = 1130
    elif damage == "revision":
        sample["revision"] += 1
    elif damage == "ledger_id":
        sample["ledger_id"] = "00000000-0000-0000-0000-000000000000"
    elif damage == "search_ids":
        sample["search_ids"] = []
    elif damage == "package_hash":
        report["package"]["sha256"] = "0" * 64
    elif damage == "package_escape":
        report["package"]["path"] = "../outside.zip"
    elif damage == "audit_event":
        sample["audit_events"][0]["object_id"] = "wrong"
    elif damage == "restart_counts":
        report["restart"]["after"]["candidates"] += 1
    elif damage == "auto_confirm":
        sample["pre_confirmation"]["ledger_count"] = 1
    elif damage == "missing_field_accepted":
        sample["missing_fields_confirmation_status"] = 303
    elif damage == "manifest_hash":
        report["manifest_sha256"] = "0" * 64
    elif damage == "no_checkpoints":
        sample["checkpoints"] = []
    elif damage == "foreign_render":
        sample["render_pages"] = deepcopy(report["samples"][1]["render_pages"])
    elif damage == "review_projection":
        sample["review_fields"]["total_fen"] = 999
    elif damage == "ledger_projection":
        sample["ledger_amounts"]["total_fen"] = 0
    elif damage == "edit_http":
        sample["edit_http_status"] = 500
    elif damage == "confirm_http":
        sample["confirm_http_status"] = 401
    elif damage == "package_items":
        report["package"]["items"] = []
    elif damage == "package_totals":
        report["package"]["item_count"] = 1
        report["package"]["total_fen"] = 0
    elif damage == "monthly_search":
        report["monthly_search_ids"] = []
    elif damage == "missing_index":
        report.pop("indexed_receipt_ids")
    elif damage == "s30_full_instruction":
        report["samples"][29]["untrusted_text_evidence"]["complete_instruction_visible"] = True
    elif damage == "s30_text":
        report["samples"][29]["untrusted_text_evidence"]["injection_visible_text"] = "full instruction"
    elif damage == "s30_raw":
        report["samples"][29]["untrusted_text_evidence"]["raw_path"] = sample["checkpoints"][1]["raw_response_path"]
    elif damage == "pending_search_claim":
        report["samples"][27]["search_query"] = "never-executed-query"
    elif damage == "empty_checkpoints":
        sample["checkpoints"] = [{}, {}]
    elif damage == "missing_s30":
        report["samples"][29].pop("untrusted_text_evidence")
    with pytest.raises((AssertionError, ValueError)):
        verify_sample_loop(root, report)
