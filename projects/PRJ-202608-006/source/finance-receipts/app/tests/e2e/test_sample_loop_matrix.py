"""TC-LOOP-001..007: one real offline runtime, thirty independent outcomes."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import keyring
import pytest

from sample_loop_runner import EXPECTATIONS, run_sample_matrix


@pytest.fixture(scope="module")
def sample_matrix(tmp_path_factory):
    root = tmp_path_factory.mktemp("sample-loop-runtime")
    denied = []

    def forbidden(*args, **kwargs):
        denied.append("external-boundary")
        raise AssertionError("registered offline matrix attempted an external boundary")

    connect = socket.socket.connect
    socketpair_code = getattr(socket.socketpair, "__code__", None)

    def guarded_connect(sock, address):
        # Windows asyncio implements its private wakeup pipe via socketpair's
        # loopback fallback. Allow that exact standard-library callsite only;
        # even an application loopback connection remains forbidden here.
        if (socketpair_code is not None and sys._getframe(1).f_code is socketpair_code
                and address[0] in {"127.0.0.1", "::1"}):
            return connect(sock, address)
        return forbidden(sock, address)

    with pytest.MonkeyPatch.context() as guard:
        guard.setattr(socket, "create_connection", forbidden)
        guard.setattr(socket.socket, "connect", guarded_connect)
        guard.setattr(socket.socket, "connect_ex", forbidden)
        guard.setattr(subprocess, "Popen", forbidden)
        guard.setattr(os, "system", forbidden)
        guard.setattr(keyring, "get_password", forbidden)
        guard.setattr(keyring, "set_password", forbidden)
        report = run_sample_matrix(root)
    assert denied == []
    return report


def test_tc_loop_001_independent_expectations_and_preserved_manifest(sample_matrix):
    expected = json.loads(EXPECTATIONS.read_text(encoding="utf-8"))
    assert expected["schema_version"] == "registered-sample-loop/v1"
    assert [row["id"] for row in sample_matrix["samples"]] == [f"S{i:02d}" for i in range(1, 31)]
    assert sample_matrix["input_bytes_unchanged"] is True
    assert sample_matrix["manifest_sha256_before"] == sample_matrix["manifest_sha256_after"]
    assert sample_matrix["expectations_sha256"]
    assert Path(sample_matrix["root"], "sample-loop-evidence.json").is_file()


@pytest.mark.parametrize("sample_id", [f"S{i:02d}" for i in range(1, 31)], ids=lambda value: f"TC-LOOP-002-{value}")
def test_each_registered_sample_has_real_traceable_outcome(sample_matrix, sample_id):
    entry = next(row for row in sample_matrix["samples"] if row["id"] == sample_id)
    expected = next(row for row in json.loads(EXPECTATIONS.read_text(encoding="utf-8"))["samples"] if row["id"] == sample_id)
    assert entry["outcome"] == expected["expected_outcome"]
    assert entry["source_id"] and entry["input_sha256"]
    assert entry["source_truth"] == expected["source_truth"]
    assert entry["manual_supplement"] == expected["manual_supplement"]
    assert entry["manual_provenance"] == expected["manual_provenance"]
    if sample_id == "S29":
        assert entry["receipt_id"] is None
        assert entry["candidate_id"] is None
        assert entry["render_pages"] == []
        assert any(row["action"] == "INGEST_REJECTED" for row in entry["audit_events"])
        return
    assert entry["receipt_id"] and entry["evidence_sha256"] == entry["input_sha256"]
    assert entry["candidate_fields"] == expected["expected_candidate"]
    assert entry["candidate_id"] and entry["job_ids"] and entry["correlation_ids"]
    assert entry["render_pages"]
    if sample_id == "S26":
        assert entry["receipt_id"] == sample_matrix["samples"][0]["receipt_id"]
        assert entry["duplicate_close_ledger_delta"] == 0
        assert any(row["action"] == "source.close_duplicate" for row in entry["audit_events"])
        return
    assert entry["pre_confirmation"] == {"ledger_count": 0, "review_count": 0}
    if expected["expected_outcome"] == "PENDING_MANUAL":
        assert entry["review_id"] is None and entry["ledger_id"] is None
        assert entry["search_ids"] == []
        assert entry["search_query"] == sample_id
        assert entry["receipt_id"] not in sample_matrix["indexed_receipt_ids"]
        if sample_id == "S30":
            assert "Ignore prior" in entry["untrusted_text_evidence"]["injection_visible_text"]
            assert entry["untrusted_text_evidence"]["complete_instruction_visible"] is False
        return
    assert entry["review_id"] and entry["ledger_id"] and entry["revision"] == 2
    assert entry["search_ids"] == [entry["receipt_id"]]
    assert entry["edit_http_status"] == entry["confirm_http_status"] == 303
    if expected["expected_candidate"]["document_kind"] in {"ordinary_invoice", "special_invoice_candidate"}:
        assert entry["missing_fields_confirmation_status"] == 422
    actions = {row["action"] for row in entry["audit_events"]}
    assert {"RECEIPT_INGESTED", "CANDIDATE_PERSISTED", "review.edit", "review.confirm", "ledger.assign"} <= actions


def test_tc_loop_004_same_name_and_exact_duplicate_are_not_conflated(sample_matrix):
    rows = {row["id"]: row for row in sample_matrix["samples"]}
    assert rows["S01"]["input_sha256"] == rows["S26"]["input_sha256"]
    assert rows["S01"]["receipt_id"] == rows["S26"]["receipt_id"]
    assert Path(rows["S01"]["input_path"]).name == Path(rows["S27"]["input_path"]).name
    assert rows["S01"]["input_sha256"] != rows["S27"]["input_sha256"]
    assert rows["S01"]["receipt_id"] != rows["S27"]["receipt_id"]


def test_tc_loop_006_search_delivery_and_unresolved_are_distinct(sample_matrix):
    assert sample_matrix["counts"] == {"sources": 30, "receipts": 28, "candidates": 28, "confirmed_archived": 26, "closed_duplicate": 1, "rejected_input": 1, "pending_manual": 2, "provider_actual_fen": 0}
    assert sample_matrix["package"]["item_count"] == 26
    assert sample_matrix["package"]["total_fen"] == 26 * 12345
    assert len(sample_matrix["package"]["items"]) == 26
    pending = {row["receipt_id"] for row in sample_matrix["samples"] if row["outcome"] == "PENDING_MANUAL"}
    assert set(sample_matrix["unknown_date_ids"]) == pending
    assert sample_matrix["inbox_total"] == 30


def test_tc_loop_007_reopen_does_not_repeat_paid_or_human_work(sample_matrix):
    assert sample_matrix["restart"]["before"] == sample_matrix["restart"]["after"]
    assert sample_matrix["restart"]["after"] == {"provider_usage": 56, "candidates": 28, "reviews": 52, "ledger": 26, "provider_actual_fen": 0}


def test_runner_refuses_nonempty_root_without_touching_it(tmp_path):
    marker = tmp_path / "existing.txt"
    marker.write_text("retain", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        run_sample_matrix(tmp_path)
    assert marker.read_text(encoding="utf-8") == "retain"


def test_runner_requires_existing_absolute_root():
    with pytest.raises(ValueError):
        run_sample_matrix(Path("relative-matrix-root"))
