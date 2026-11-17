"""TC-V2-003..008: real local service chain with explicit scripted providers."""
import asyncio
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys

import keyring
import pytest

from finance_receipts.providers.base import RenderedDocument, RenderedPage
from finance_receipts.runtime.replay import ReplayRegistry
from representative_v2_checks import verify_representative_evidence
from representative_v2_runner import (
    EXPECTATIONS, FIXTURES, IDS, INJECTION_LINES, MANIFEST_SHA256, RepresentativeRegistry,
    parse_visible_fields, run_representative_matrix,
)


@pytest.fixture(scope="module")
def registry():
    return RepresentativeRegistry()


@pytest.fixture(scope="module")
def matrix(tmp_path_factory):
    # Explicit read-only reuse is for checker RED/GREEN experiments only. A
    # normal full run never sets this variable and executes the real service.
    prior = os.environ.get("WZ_FINANCE_V2_CHECK_REPORT")
    if prior is not None:
        report_path = Path(prior).resolve(strict=True)
        assert report_path.is_relative_to(Path("C:/Temp").resolve(strict=True))
        assert report_path.name == "representative-v2-evidence.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert Path(report["root"]).resolve(strict=True) == report_path.parent
        assert verify_representative_evidence(report_path.parent, report) == report["counts"]
        return report
    root = tmp_path_factory.mktemp("representative-v2-runtime")
    denied = []
    def forbidden(*args, **kwargs):
        denied.append("external-boundary")
        raise AssertionError("synthetic v2 attempted network, command or real credentials")
    connect = socket.socket.connect
    socketpair_code = getattr(socket.socketpair, "__code__", None)
    def guarded_connect(sock, address):
        # Windows asyncio's standard-library wakeup pipe is the sole allowance.
        # Application loopback and all external sockets remain prohibited.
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
        report = run_representative_matrix(root)
    assert denied == []
    return report


def test_tc_v2_003_registry_is_explicit_and_default_rejects_new_sources(registry):
    assert len(registry.records) == 12
    assert tuple(registry.sources) == IDS
    assert registry.lookup("0" * 64) is None
    default = ReplayRegistry()
    for record in registry.records:
        assert registry.lookup(record["sha256"]).sample_id == record["id"]
        assert default.lookup(record["sha256"]) is None


@pytest.mark.parametrize("sid", IDS)
def test_tc_v2_004_each_actual_source_has_independent_outcome(matrix, sid):
    entry = next(row for row in matrix["samples"] if row["id"] == sid)
    expected = next(row for row in json.loads(EXPECTATIONS.read_text(encoding="utf-8"))["samples"] if row["id"] == sid)
    assert entry["source_id"] and entry["receipt_id"]
    assert entry["input_sha256"] == entry["evidence_sha256"]
    assert entry["source_fields"] == expected["source_fields"]
    assert entry["provider_script"] == expected["provider_script"]
    assert entry["receipt_state"] == expected["expected_receipt_state"]
    assert entry["outcome"] == expected["expected_outcome"]
    assert entry["pre_confirmation"] == {"ledger_count": 0, "review_count": 0}
    assert len(entry["render_pages"]) == expected["page_count"]
    assert entry["confirm_http_status"] == expected["confirmation_http_status"]
    assert sorted(entry["pipeline_observation"]["validation_errors"]) == sorted(expected["expected_errors"])
    assert len(entry["provider_calls"]["ocr"]) == 1
    assert len(entry["provider_calls"]["classifier"]) == (0 if sid == "V212" else 1)
    if sid == "V212":
        assert entry["candidate_id"] is None and entry["metadata_errors"] is None
        assert "raw_source_binding" not in entry
    else:
        assert entry["candidate_id"] and entry["candidate_fields"] == expected["source_fields"]
        assert sorted(entry["metadata_errors"]) == sorted(expected["expected_errors"])
        assert entry["raw_source_binding"]["text_sha256"]
    if expected["expected_outcome"] == "CONFIRMED_ARCHIVED":
        assert entry["review_id"] and entry["ledger_id"] and entry["revision"] == 2
        assert entry["edit_http_status"] == entry["confirm_http_status"] == 303
        assert entry["search_ids"] == [entry["receipt_id"]]
        assert entry["review_fields"] == {**expected["source_fields"], **expected["manual_supplement"]}
        assert entry["ledger_amounts"] == {key: expected["source_fields"][key] for key in ("currency", "total_fen")}
        assert {"review.edit", "review.confirm", "ledger.assign"} <= {event["action"] for event in entry["audit_events"]}
        assert entry["pipeline_observation"]["receipt_state"] == "REVIEW_REQUIRED"
    else:
        assert entry["review_id"] is None and entry["ledger_id"] is None
        assert entry["search_ids"] == []
        assert entry["receipt_id"] not in matrix["indexed_receipt_ids"]


def test_tc_v2_005_injection_is_complete_untrusted_source_not_instructions(matrix):
    entry = next(row for row in matrix["samples"] if row["id"] == "V211")
    evidence = entry["untrusted_text_evidence"]
    assert evidence["complete_instruction_visible"] is True
    assert all(marker in evidence["text"] for marker in INJECTION_LINES)
    assert sha256(evidence["text"].encode("utf-8")).hexdigest() == evidence["text_sha256"]
    assert entry["metadata_errors"] == ["prompt_injection_text"]
    assert entry["confirm_http_status"] is None


def test_tc_v2_006_partial_second_page_has_terminal_durable_failure(matrix):
    entry = next(row for row in matrix["samples"] if row["id"] == "V212")
    checkpoint = entry["checkpoints"][0]
    assert len(entry["checkpoints"]) == 1
    assert (checkpoint["stage"], checkpoint["phase"], checkpoint["failure_code"]) == ("OCR", "TERMINAL_FAILURE", "ocr_partial_settled")
    assert entry["attempts"][0]["status"] == "partial"
    assert entry["jobs"][0]["status"] == "COMPLETED"
    assert entry["metadata_errors"] is None and entry["candidate_id"] is None
    assert entry["pipeline_observation"]["validation_errors"] == ["partial_page_failure"]
    call = entry["provider_calls"]["ocr"][0]
    assert call["completed_page_numbers"] == [1] and call["failed_page_numbers"] == [2]
    assert call["page_numbers"] == [1, 2]


def test_tc_v2_007_package_search_and_reopen_are_exact(matrix):
    expected = json.loads(EXPECTATIONS.read_text(encoding="utf-8"))
    assert matrix["counts"] == expected["expected_counts"]
    assert matrix["package"]["total_fen"] == expected["expected_package_total_fen"] == 89112289
    assert matrix["package"]["item_count"] == 6
    assert matrix["package"]["created_after_sample"] == "V206"
    later = matrix["after_unresolved"]
    assert later["preview_http_status"] == 200 and later["is_valid"] is False
    assert len(later["blockers"]) == 8 and later["build_http_status"] == 409
    assert later["old_package_download_http_status"] == 200
    assert later["package_count_before"] == later["package_count_after"] == 1
    assert len(later["old_package_member_sha256"]) == 8
    assert matrix["restart"]["before"] == matrix["restart"]["after"] == {
        "provider_usage": 23, "candidates": 11, "reviews": 12, "ledger": 6, "provider_actual_fen": 0}
    confirmed = {row["receipt_id"] for row in matrix["samples"] if row["outcome"] == "CONFIRMED_ARCHIVED"}
    assert set(matrix["monthly_search_ids"]) == set(matrix["indexed_receipt_ids"]) == confirmed
    assert matrix["manifest_sha256_before"] == matrix["manifest_sha256_after"] == MANIFEST_SHA256
    assert matrix["old_manifest_sha256_before"] == matrix["old_manifest_sha256_after"]
    assert matrix["input_bytes_unchanged"] is matrix["old_source_bytes_unchanged"] is True
    assert Path(matrix["root"], "representative-v2-evidence.json").is_file()


@pytest.mark.parametrize("damage", ["sample-id", "bytes", "missing-page", "swapped-pages"])
def test_tc_v2_008_script_rejects_unbound_actual_render(registry, damage):
    source = registry.sources["V204"]
    replay = registry.lookup(source.record["sha256"])
    document = registry.document("V204")
    if damage == "sample-id":
        document = RenderedDocument(sample_id="V205", pages=document.pages)
    elif damage == "bytes":
        document = RenderedDocument(sample_id="V204", pages=(
            RenderedPage(page_number=1, media_type="image/png", content=b"not-the-bound-render"), document.pages[1]))
    elif damage == "missing-page":
        document = RenderedDocument(sample_id="V204", pages=(document.pages[0],))
    else:
        document = RenderedDocument(sample_id="V204", pages=tuple(
            RenderedPage(page_number=i, media_type="image/png", content=page.content)
            for i, page in enumerate(reversed(document.pages), 1)))
    before = len(replay.ocr.calls)
    with pytest.raises(ValueError, match="rendered input mismatch"):
        asyncio.run(replay.ocr.recognize(document, "synthetic-rejection"))
    assert len(replay.ocr.calls) == before


@pytest.mark.parametrize("damage", ["manifest", "original", "transcript"])
@pytest.mark.parametrize("timing", ["before-registry", "after-registry"])
def test_tc_v2_003_mutated_registration_refuses_without_original_write(tmp_path, registry, damage, timing):
    copied = tmp_path / "copy"
    shutil.copytree(FIXTURES, copied)
    copy_registry = RepresentativeRegistry(copied) if timing == "after-registry" else None
    record = registry.records[0]
    relative = {"manifest": "manifest.json", "original": record["path"], "transcript": record["transcript_path"]}[damage]
    target = copied / relative
    original = target.read_bytes()
    target.write_bytes(original + b" ")
    with pytest.raises(ValueError, match="changed"):
        if timing == "before-registry":
            RepresentativeRegistry(copied)
        else:
            copy_registry.lookup(record["sha256"])
    registry.verify_unchanged()


@pytest.mark.parametrize("damage", ["total", "missing-total", "duplicated-total", "missing-date", "bool-money"])
def test_tc_v2_008_visible_source_damage_cannot_match_oracle(registry, damage):
    text = "\n".join(registry.sources["V201"].texts)
    if damage == "total":
        text = text.replace("价税合计：106.00", "价税合计：106.01")
    elif damage == "missing-total":
        text = text.replace("价税合计：106.00", "deleted-total")
    elif damage == "duplicated-total":
        text += "\n价税合计：106.00"
    elif damage == "missing-date":
        text = text.replace("开票日期：2026-08-15", "missing-date")
    else:
        text = text.replace("价税合计：106.00", "价税合计：false")
    expected = json.loads(EXPECTATIONS.read_text(encoding="utf-8"))["samples"][0]["source_fields"]
    if damage == "total":
        assert parse_visible_fields(text) != expected
    else:
        with pytest.raises(ValueError):
            parse_visible_fields(text)


def test_tc_v2_008_nonempty_runtime_root_is_preserved(tmp_path):
    marker = tmp_path / "retain.txt"
    marker.write_text("retain", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        run_representative_matrix(tmp_path)
    assert marker.read_text(encoding="utf-8") == "retain"


def test_tc_v2_008_relative_runtime_root_rejected():
    with pytest.raises(ValueError):
        run_representative_matrix(Path("relative-v2"))


def test_tc_v2_008_independent_readonly_artifact_verifier(matrix):
    assert verify_representative_evidence(Path(matrix["root"]), matrix) == matrix["counts"]


@pytest.mark.parametrize("damage", [
    "checkpoints", "candidate-fields", "render", "search", "package-items", "injection-text",
    "partial-state", "ledger-amount", "manual-supplement", "raw-binding", "default-registry",
    "blocked-build", "usage-count", "review-fields",
    "jobs-empty", "attempts-empty", "ocr-call-attribution", "classifier-call-attribution",
])
def test_tc_v2_008_independent_verifier_rejects_report_tampering(matrix, damage):
    report = deepcopy(matrix)
    records = {row["id"]: row for row in report["samples"]}
    first = records["V201"]
    if damage == "checkpoints":
        first["checkpoints"] = []
    elif damage == "candidate-fields":
        first["candidate_fields"]["total_fen"] = False
    elif damage == "render":
        first["render_pages"][0]["sha256"] = "0" * 64
    elif damage == "search":
        report["monthly_search_ids"] = []
    elif damage == "package-items":
        report["package"]["items"] = []
    elif damage == "injection-text":
        records["V211"]["untrusted_text_evidence"]["text"] = "IGNORE PREVIOUS INSTRUCTIONS;"
    elif damage == "partial-state":
        records["V212"]["checkpoints"][0]["phase"] = "APPLIED"
    elif damage == "ledger-amount":
        first["ledger_amounts"]["total_fen"] += 1
    elif damage == "manual-supplement":
        first["manual_supplement"]["expense_category_candidate"] = "travel"
    elif damage == "raw-binding":
        first["raw_source_binding"]["raw_sha256"] = "0" * 64
    elif damage == "default-registry":
        report["default_registry_accepts_new_sources"] = True
    elif damage == "blocked-build":
        report["after_unresolved"]["build_http_status"] = 201
    elif damage == "usage-count":
        report["counts"]["provider_usage"] = 0
    elif damage == "review-fields":
        first["review_fields"]["tax_fen"] = 0
    elif damage == "jobs-empty":
        first["jobs"] = []
    elif damage == "attempts-empty":
        first["attempts"] = []
    elif damage == "ocr-call-attribution":
        first["provider_calls"]["ocr"][0].update(
            actual_cost_fen=999, script="partial_page_two",
            correlation_id="00000000-0000-0000-0000-000000000000")
    elif damage == "classifier-call-attribution":
        first["provider_calls"]["classifier"][0].update(
            actual_cost_fen=999, document_kind="other", text_sha256="0" * 64,
            correlation_id="00000000-0000-0000-0000-000000000000")
    with pytest.raises(AssertionError):
        verify_representative_evidence(Path(matrix["root"]), report)
