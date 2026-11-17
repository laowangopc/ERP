import json
import subprocess
import sys
import uuid
from datetime import date
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.domain.schemas import ReceiptFields
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import AuditEvent, Receipt
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.review.service import confirm_receipt
from finance_receipts.providers.base import OcrPage
from finance_receipts.providers.normalization import normalized_draft_body
from finance_receipts.review.validation import parse_ocr_envelope

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def test_sample_manifest_is_complete_and_non_sensitive() -> None:
    """TC-SAMPLES-001: the 30 declared inputs are deterministic and synthetic."""
    manifest = json.loads(
        (PROJECT_ROOT / "fixtures" / "manifest.json").read_text(encoding="utf-8")
    )
    assert [item["id"] for item in manifest["samples"]] == [
        f"S{i:02d}" for i in range(1, 31)
    ]
    assert all(item["provenance"] == "synthetic" for item in manifest["samples"])
    assert manifest["samples"][25]["exact_duplicate_of"] == "S01"
    assert manifest["samples"][29]["contains_prompt_injection"] is True


def test_sample_generator_recreates_manifest_hashes(tmp_path: Path) -> None:
    """TC-SAMPLES-002: a fixed seed recreates the declared bytes and hashes."""
    generated_root = tmp_path / "generated"
    result = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "fixtures" / "generate_samples.py"),
            "--output-root",
            str(generated_root),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    manifest = json.loads((generated_root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == json.loads((PROJECT_ROOT / "fixtures/manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["samples"]) == 30
    for item in manifest["samples"]:
        sample = generated_root / item["path"]
        assert sample.is_file(), item["id"]
        assert sha256(sample.read_bytes()).hexdigest() == item["sha256"], item["id"]


def test_unified_runner_refuses_to_overwrite_existing_evidence_root(
    tmp_path: Path,
) -> None:
    """TC-RUNNER-001: the runner retains evidence instead of overwriting it."""
    evidence_root = tmp_path / "existing-evidence"
    evidence_root.mkdir()
    result = subprocess.run(
        [
            "pwsh",
            "-NoProfile",
            "-File",
            str(PROJECT_ROOT / "scripts" / "Invoke-Stage0Tests.ps1"),
            "-EvidenceRoot",
            str(evidence_root),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Evidence root already exists" in (result.stdout + result.stderr)


def test_confirmation_writes_a_durable_audit_event(tmp_path: Path) -> None:
    """TC-AUD-001: a human confirmation is a critical audited action."""
    data_root = tmp_path / "private-data"
    upgrade_database(data_root)
    engine = create_engine_for_root(data_root)
    receipt_id = str(uuid.uuid4())
    with Session(engine) as session:
        session.add(
            Receipt(
                id=receipt_id,
                sha256="a" * 64,
                byte_size=1,
                mime_type="application/pdf",
                evidence_path="sha256/aa/fixture.pdf",
                state="REVIEW_REQUIRED",
                row_version=1,
            )
        )
        session.commit()
    fields = ReceiptFields.model_validate(
        {
            "schema_version": "receipt-fields/v1",
            "document_kind": "ordinary_invoice",
            "expense_category_candidate": "office",
            "issuer_name": "测试供应商 S01",
            "invoice_number": "S01-001",
            "issue_date": date(2026, 8, 27),
            "currency": "CNY",
            "subtotal_fen": 100,
            "tax_fen": 13,
            "total_fen": 113,
        }
    )
    with Session(engine) as session:
        begin_immediate(session)
        confirm_receipt(session, receipt_id, 1, fields, "admin")
        session.commit()
    with Session(engine) as session:
        actions = session.scalars(select(AuditEvent.action)).all()
    assert "review.confirm" in actions, "TC-AUD-001: confirmation must be audited"


def test_qwen_text_normalizes_to_an_explicit_partial_candidate() -> None:
    """TC-OCR-001: unlabeled OCR text remains unresolved instead of guessed."""
    raw = normalized_draft_body(
        (OcrPage(page_number=1, text="untrusted OCR words only", confidence=0.0),)
    )
    envelope = parse_ocr_envelope(raw)
    assert envelope.fields.document_kind is None
    assert envelope.fields.currency is None
    assert envelope.fields.total_fen is None
    assert envelope.confidence == {}


# Every original acceptance ID below invokes real core boundaries on isolated data.
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import socket
import sqlite3
import httpx
import pytest
import respx
from sqlalchemy import func, text
from finance_receipts.archive.index import PrivateReceiptIndex
from finance_receipts.archive.ledger import LedgerService
from finance_receipts.audit.service import AuditStore
from finance_receipts.jobs.queue import JobQueue
from finance_receipts.persistence.models import ExportPackage, FieldCandidate, Job, LedgerEntry, OcrAttempt, ProviderUsage, ReceiptSource, ReviewVersion
from finance_receipts.providers.base import DocumentKind, ProviderAuthenticationError, ProviderPayloadError, ProviderPartialFailure, ProviderRateLimitError, ProviderServiceError, ProviderTimeoutError
from finance_receipts.providers.budget import BudgetService
from finance_receipts.providers.profile import QWEN_PROFILE
from finance_receipts.providers.qwen_ocr import QwenOcrProvider
from support import Classifier, FIELDS, Ocr, Workbench, pdf_bytes, sample
from backup_support import backup_and_restore
from browser_support import server


def test_tc_ing_001(tmp_path):
    wb = Workbench(tmp_path)
    for sid in ("S01", "S28"):
        source = sample(sid)
        result = wb.accept(source.read_bytes(), source.name)
        assert result.receipt.state == "EVIDENCE_STORED", "TC-ING-001"
        assert result.evidence_path.read_bytes() == source.read_bytes(), "TC-ING-001"
        assert result.receipt.sha256 == sha256(source.read_bytes()).hexdigest(), "TC-ING-001"


def test_tc_ing_002(tmp_path):
    wb = Workbench(tmp_path)
    first = wb.accept(sample("S01").read_bytes(), "S01/receipt.pdf")
    duplicate = wb.accept(sample("S26").read_bytes(), "S26/receipt.pdf")
    assert duplicate.source.state == "DUPLICATE_HELD", "TC-ING-002"
    assert duplicate.receipt.id == first.receipt.id and wb.ingest.count_evidence_objects() == 1, "TC-ING-002"
    with Session(wb.engine) as session:
        assert session.scalar(select(func.count()).select_from(ReceiptSource)) == 2, "TC-ING-002"


def test_tc_ing_003(tmp_path):
    wb = Workbench(tmp_path)
    first = wb.accept(sample("S01").read_bytes(), "a/receipt.pdf")
    other = wb.accept(sample("S27").read_bytes(), "b/receipt.pdf")
    assert first.receipt.id != other.receipt.id, "TC-ING-003"
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(pdf_bytes())
    rejected = wb.ingest.accept(wb.inbox / "../outside.pdf")
    assert rejected.receipt is None and rejected.source.state == "REJECTED_INPUT", "TC-ING-003"


def test_tc_ing_004(tmp_path):
    wb = Workbench(tmp_path)
    for body, name in ((sample("S28").read_bytes(), "wrong.pdf"), (b"x" * (25 * 1024 * 1024 + 1), "too-big.pdf")):
        result = wb.accept(body, name)
        assert result.source.state == "REJECTED_INPUT", "TC-ING-004"
    with Session(wb.engine) as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 0, "TC-ING-004"
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 0, "TC-ING-004"
        assert session.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "INGEST_REJECTED")) == 2, "TC-ING-004"


def test_tc_ocr_001(tmp_path):
    wb = Workbench(tmp_path)
    wb.credentials.values["dashscope-api-key"] = "synthetic-only-qwen-key"
    class OfflineProfile:
        async def verify(self, profile):
            assert profile is QWEN_PROFILE
    provider = QwenOcrProvider(wb.credentials, profile_verifier=OfflineProfile())
    raw = json.dumps({"id": "synthetic", "object": "chat.completion", "model": "qwen3.5-ocr", "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Issue Date: 2026-08-27\nUnknown receipt details", "refusal": None, "tool_calls": None}}], "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}, separators=(",", ":")).encode()
    with respx.mock(assert_all_mocked=True) as router:
        route = router.post(QWEN_PROFILE.endpoint).respond(200, content=raw)
        rid, result = wb.review(ocr=provider)
    assert result.receipt_state.value == "REVIEW_REQUIRED" and route.call_count == 1, "TC-OCR-001"
    artifact = (wb.root / result.raw_response_path).read_bytes()
    assert base64.b64decode(json.loads(artifact)["responses"][0]["body_base64"]) == raw, "TC-OCR-001"
    with Session(wb.engine) as session:
        candidate = session.scalar(select(FieldCandidate))
        fields = json.loads(candidate.fields_json)
        assert fields["total_fen"] is None and fields["document_kind"] is None and fields["currency"] is None, "TC-OCR-001"
    wb.login()
    assert wb.confirm(rid, total_fen="", currency="", document_kind="").status_code == 422, "TC-OCR-001"
    assert wb.confirm(rid).status_code == 303, "TC-OCR-001"
    assert (wb.root / result.raw_response_path).read_bytes() == artifact, "TC-OCR-001"


@pytest.mark.parametrize("error", ["timeout", "http_429", "http_500"])
def test_tc_ocr_002(tmp_path, error):
    wb = Workbench(tmp_path)
    ocr = Ocr(failure={"timeout": ProviderTimeoutError(), "http_429": ProviderRateLimitError(), "http_500": ProviderServiceError()}[error])
    _, result = wb.review(ocr=ocr)
    assert ocr.calls == 1 and result.receipt_state.value == "OCR_FAILED_REVIEW", "TC-OCR-002"
    queue = JobQueue(wb.engine)
    now = datetime.now(timezone.utc) + timedelta(seconds=1)
    for delay in (120, 600, 1800, None):
        job = queue.claim(owner="offline-worker", now=now, lease_duration=timedelta(seconds=60))
        assert job is not None, "TC-OCR-002"
        assert queue.fail(job_id=job.id, owner="offline-worker", now=now, error_kind=error, jitter=lambda _: 0), "TC-OCR-002"
        with Session(wb.engine) as session:
            persisted = session.get(Job, job.id)
            assert persisted.next_run_at == (now + timedelta(seconds=delay) if delay else None), "TC-OCR-002"
            assert session.scalar(select(func.count()).select_from(LedgerEntry)) == 0, "TC-OCR-002"
            assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 1, "TC-OCR-002 no duplicate cost row"
        if delay:
            assert queue.claim(owner="early", now=now, lease_duration=timedelta(seconds=60)) is None, "TC-OCR-002"
            now += timedelta(seconds=delay)
    assert queue.claim(owner="later", now=now + timedelta(days=1), lease_duration=timedelta(seconds=60)) is None, "TC-OCR-002"


def test_tc_ocr_003(tmp_path):
    wb = Workbench(tmp_path)
    rejected = wb.accept(sample("S29").read_bytes(), "S29.pdf")
    assert rejected.source.state == "REJECTED_INPUT", "TC-OCR-003"
    for index, error in enumerate((ProviderAuthenticationError(), ProviderPayloadError())):
        ocr = Ocr(failure=error)
        rid, result = wb.review(ocr=ocr, body=pdf_bytes(str(index)))
        assert result.receipt_state.value == "OCR_FAILED_REVIEW" and ocr.calls == 1, "TC-OCR-003"
    _, malformed = wb.review(ocr=Ocr(raw=b"{broken JSON"), body=pdf_bytes("malformed-json"))
    assert malformed.receipt_state.value == "OCR_FAILED_REVIEW", "TC-OCR-003"
    queue = JobQueue(wb.engine)
    now = datetime.now(timezone.utc) + timedelta(seconds=1)
    for code in ("http_401", "http_403"):
        job = queue.claim(owner="offline", now=now, lease_duration=timedelta(seconds=60))
        assert queue.fail(job_id=job.id, owner="offline", now=now, error_kind=code, jitter=lambda _: 0), "TC-OCR-003"
        with Session(wb.engine) as session:
            assert session.get(Job, job.id).status == "FAILED", "TC-OCR-003"


def test_tc_ocr_004(tmp_path):
    wb = Workbench(tmp_path)
    partial = ProviderPartialFailure(completed_pages=(OcrPage(page_number=1, text="synthetic page one", confidence=0.9),), failed_page_numbers=(2,), actual_cost_fen=1)
    rid, result = wb.review(ocr=Ocr(failure=partial), page_count=2)
    assert result.receipt_state.value == "OCR_FAILED_REVIEW" and "partial_page_failure" in result.validation_errors, "TC-OCR-004"
    with Session(wb.engine) as session:
        assert session.scalar(select(ReviewVersion)) is None, "TC-OCR-004"
        assert session.scalar(select(FieldCandidate)) is None and session.scalar(select(ProviderUsage.actual_fen)) == 1, "TC-OCR-004 only known page cost settled"


def test_tc_cls_001(tmp_path):
    wb = Workbench(tmp_path)
    classifier = Classifier()
    rid, result = wb.review(classifier=classifier)
    assert classifier.calls[0][0] == "Synthetic OCR" and set(classifier.calls[0][1]) == set(DocumentKind), "TC-CLS-001"
    with Session(wb.engine) as session:
        candidate = session.scalar(select(FieldCandidate))
        assert set(json.loads(candidate.fields_json)) == set(FIELDS), "TC-CLS-001"
        assert session.scalar(select(LedgerEntry)) is None and session.scalar(select(ReviewVersion)) is None, "TC-CLS-001"


def test_tc_cls_002(tmp_path):
    wb = Workbench(tmp_path)
    _, result = wb.review(ocr=Ocr(fields={**FIELDS, "total_fen": 999}), classifier=Classifier(DocumentKind.TRANSPORT, 0.4))
    assert result.receipt_state.value == "REVIEW_REQUIRED", "TC-CLS-002"
    assert {"money_total_mismatch", "document_kind_conflict", "classification_confidence_below_0.90"} <= set(result.validation_errors), "TC-CLS-002"


def test_tc_rev_001(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    for missing in ("issue_date", "issuer_name", "invoice_number", "tax_fen", "total_fen", "currency", "document_kind"):
        assert wb.confirm(rid, **{missing: ""}).status_code == 422, "TC-REV-001"
    assert wb.confirm(rid, confirm_password="wrong").status_code == 403, "TC-REV-001"
    assert wb.confirm(rid).status_code == 303, "TC-REV-001"


def test_tc_rev_002(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    old = wb.form(rid)
    assert wb.client.post(f"/receipts/{rid}/edit", data={**old, "issuer_name": "new human value"}).status_code == 303, "TC-REV-002"
    assert wb.client.post(f"/receipts/{rid}/confirm", data=old).status_code == 409, "TC-REV-002"
    with Session(wb.engine) as session:
        assert json.loads(session.scalar(select(ReviewVersion)).fields_json)["issuer_name"] == "new human value", "TC-REV-002"


def test_tc_rev_003(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    assert wb.confirm(rid).status_code == 303, "TC-REV-003"
    assert wb.client.post(f"/receipts/{rid}/edit", data=wb.form(rid, issuer_name="new value")).status_code == 303, "TC-REV-003"
    # Existing association is never silently overwritten by a re-confirm attempt.
    assert wb.confirm(rid, archive_period="2026-09").status_code == 422, "TC-REV-003"
    with Session(wb.engine) as session:
        revisions = session.scalars(select(ReviewVersion).order_by(ReviewVersion.revision)).all()
        assert [row.decision for row in revisions] == ["CONFIRMED", "REVIEW_REQUIRED"], "TC-REV-003"
        assert json.loads(revisions[0].fields_json)["issuer_name"] == FIELDS["issuer_name"], "TC-REV-003"
        assert session.scalar(select(LedgerEntry)).period == "2026-08", "TC-REV-003"


def test_tc_arc_001(tmp_path):
    from finance_receipts.archive.ledger import association_snapshot

    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    assert wb.confirm(rid).status_code == 303, "TC-ARC-001"
    with Session(wb.engine) as session:
        row = session.get(Receipt, rid)
        before = (row.evidence_path, row.sha256)
        expected = association_snapshot(session.scalar(select(LedgerEntry)))
    record = LedgerService(wb.engine).reclassify(rid, period="2026-09", document_kind="transport", expected_snapshot=expected, actor="admin", correlation_id=str(uuid.uuid4()))
    assert record.period == "2026-09", "TC-ARC-001"
    with Session(wb.engine) as session:
        row = session.get(Receipt, rid)
        assert (row.evidence_path, row.sha256) == before and sha256((wb.root / row.evidence_path).read_bytes()).hexdigest() == row.sha256, "TC-ARC-001"
        assert session.scalar(select(AuditEvent).where(AuditEvent.action == "ledger.reclassify")) is not None, "TC-ARC-001"


def test_tc_exp_001(tmp_path, monkeypatch):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    preview = wb.client.get("/archive/2026-08/preview").json()
    assert {"UNCONFIRMED", "NO_CURRENT_LEDGER_REVISION"} <= {b["code"] for b in preview["blockers"]}, "TC-EXP-001"
    assert wb.confirm(rid).status_code == 303, "TC-EXP-001"
    with Session(wb.engine) as session:
        target = wb.root / session.get(Receipt, rid).evidence_path
    original = os.path.lexists
    monkeypatch.setattr(os.path, "lexists", lambda path: False if Path(path) == target else original(path))
    assert "MISSING_EVIDENCE" in {b["code"] for b in wb.client.get("/archive/2026-08/preview").json()["blockers"]}, "TC-EXP-001"
    monkeypatch.undo()
    target.write_bytes(b"synthetic corruption")
    assert "HASH_MISMATCH" in {b["code"] for b in wb.client.get("/archive/2026-08/preview").json()["blockers"]}, "TC-EXP-001"


def test_tc_exp_002(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    assert wb.confirm(rid).status_code == 303, "TC-EXP-002"
    response = wb.client.post("/archive/2026-08/build", data=wb.form(rid))
    assert response.status_code == 201, "TC-EXP-002"
    package = wb.root / response.json()["path"]
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    items = manifest["items"]
    assert len(items) == 1 and items[0]["receipt_id"] == rid and items[0]["confirmed_revision"] == 1, "TC-EXP-002"
    assert sha256((package / items[0]["relative_evidence_path"]).read_bytes()).hexdigest() == items[0]["original_sha256"], "TC-EXP-002"


def test_tc_exp_003(tmp_path, monkeypatch):
    from finance_receipts.archive import package as module
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    assert wb.confirm(rid).status_code == 303, "TC-EXP-003"
    def disappeared(source, destination):
        raise FileNotFoundError("synthetic evidence vanished after preview")
    monkeypatch.setattr(module, "_copy_and_hash", disappeared)
    with pytest.raises(FileNotFoundError):
        wb.client.post("/archive/2026-08/build", data=wb.form(rid))
    with Session(wb.engine) as session:
        package = session.scalar(select(ExportPackage))
        assert package.status == "BUILDING" and not wb.app.state.package_service.is_consumable(package.id), "TC-EXP-003 retained intervention is not publication"
        assert session.scalar(select(AuditEvent).where(AuditEvent.action == "package.intervention")) is not None, "TC-EXP-003"
    assert not list((wb.root / "exports/final").rglob("manifest.json")), "TC-EXP-003"


def test_tc_aud_001(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    assert wb.client.post(f"/receipts/{rid}/edit", data=wb.form(rid)).status_code == 303, "TC-AUD-001"
    assert wb.confirm(rid).status_code == 303, "TC-AUD-001"
    assert wb.client.post("/archive/2026-08/build", data=wb.form(rid)).status_code == 201, "TC-AUD-001"
    backup_and_restore(wb, tmp_path / "backup", "A")
    with Session(wb.engine) as session:
        actions = set(session.scalars(select(AuditEvent.action)))
    assert {"RECEIPT_INGESTED", "OCR_REQUESTED", "review.edit", "review.confirm", "ledger.assign", "package.completed", "backup_attempt", "backup_outcome"} <= actions, "TC-AUD-001"
    assert AuditStore(wb.engine).verify().ok, "TC-AUD-001"


def test_tc_aud_002(tmp_path, caplog):
    wb = Workbench(tmp_path)
    rid, _ = wb.review(ocr=Ocr(text="FULL_RECEIPT_SENTINEL synthetic-api-key-marker"))
    wb.login()
    assert wb.confirm(rid).status_code == 303, "TC-AUD-002"
    assert AuditStore(wb.engine).verify().ok, "TC-AUD-002"
    with Session(wb.engine) as session:
        rows = session.scalars(select(AuditEvent)).all()
        audit_text = repr([row.__dict__ for row in rows])
    assert "FULL_RECEIPT_SENTINEL" not in audit_text + caplog.text and "synthetic-api-key-marker" not in audit_text + caplog.text, "TC-AUD-002"
    # Tamper in a copied, isolated DB after dropping the immutable guard.
    from finance_receipts.persistence.database import DATABASE_FILENAME
    copy_path = tmp_path / "tampered.sqlite"
    with sqlite3.connect(wb.root / DATABASE_FILENAME) as source, sqlite3.connect(copy_path) as copied:
        source.backup(copied)
        triggers = copied.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_events'").fetchall()
        for (name,) in triggers:
            copied.execute('DROP TRIGGER "' + name.replace('"', '""') + '"')
        copied.execute("UPDATE audit_events SET result='tampered' WHERE id=(SELECT id FROM audit_events LIMIT 1)")
        copied.commit()
    from sqlalchemy import create_engine
    assert not AuditStore(create_engine(f"sqlite+pysqlite:///{copy_path.as_posix()}")).verify().ok, "TC-AUD-002"


def test_tc_cost_001(tmp_path):
    wb = Workbench(tmp_path)
    budget = BudgetService(wb.engine)
    budget.record_actual(provider="synthetic", model="fixture", actual_fen=8000, correlation_id=str(uuid.uuid4()))
    status = budget.status()
    assert status.warning and not status.hard_stopped and status.total_fen == 8000, "TC-COST-001"
    rid, result = wb.review()
    assert result.receipt_state.value == "REVIEW_REQUIRED", "TC-COST-001"
    assert budget.status().total_fen < 10000, "TC-COST-001"


def test_tc_cost_002(tmp_path):
    wb = Workbench(tmp_path)
    budget = BudgetService(wb.engine)
    budget.record_actual(provider="synthetic", model="fixture", actual_fen=9990, correlation_id=str(uuid.uuid4()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        reserved = list(pool.map(lambda _: budget.reserve(max_estimated_fen=10), range(2)))
    assert sum(item.accepted for item in reserved) == 1 and budget.status().total_fen == 10000, "TC-COST-002"
    ocr = Ocr()
    _, result = wb.review(ocr=ocr)
    assert ocr.calls == 0 and result.receipt_state.value == "OCR_FAILED_REVIEW", "TC-COST-002"


def test_tc_sec_001(tmp_path, monkeypatch):
    import pymupdf
    with pymupdf.open(sample("S30")) as document:
        injection = "\n".join(page.get_text() for page in document)
    wb = Workbench(tmp_path)
    classifier = Classifier()
    def forbidden(*args, **kwargs):
        pytest.fail("TC-SEC-001 OCR text must never execute a process")
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    rid, result = wb.review(ocr=Ocr(text=injection), classifier=classifier, body=sample("S30").read_bytes())
    assert classifier.calls[0][0] == injection and result.receipt_state.value == "REVIEW_REQUIRED", "TC-SEC-001"
    with Session(wb.engine) as session:
        assert session.scalar(select(LedgerEntry)) is None and session.scalar(select(ReviewVersion)) is None, "TC-SEC-001"


def test_tc_sec_002(tmp_path):
    wb = Workbench(tmp_path)
    headers = {"authorization": "Bearer " + wb.credentials.values["harness-api-token"], "host": "127.0.0.1:8765"}
    for tool in ("shell", "sql", "delete", "payment", "tax_report", "read_file"):
        response = wb.client.post("/api/v1/harness/" + tool, headers=headers, json={"path": "../private", "sql": "DROP TABLE receipts"})
        assert response.status_code in {404, 405}, "TC-SEC-002"
    assert wb.client.get("/api/v1/harness/get_receipt_summary/not-a-uuid", headers=headers).status_code == 422, "TC-SEC-002"


def test_tc_win_001(tmp_path):
    import runpy
    recovery=runpy.run_path(str(Path(__file__).parents[1]/"runtime/support.py"))["runtime_recovery_cycle"]
    result=recovery(tmp_path,"ocr-known",confirm_and_restart=True)
    assert result["before_phases"]==["RESULT_KNOWN"], "TC-WIN-001 durable known result before actual kill"
    assert result["job"]=="COMPLETED" and result["states"]==["REVIEW_REQUIRED"], "TC-WIN-001 actual worker resumes"
    assert result["confirmed"]==0 and result["actual"]==15, "TC-WIN-001 no auto-confirm or duplicate charge"
    assert result["calls"]==["OCR","CLASSIFY"] and result["usage_count"]==2, "TC-WIN-001 known result is not called twice"
    assert result["confirmed_after_restart"]==result["revision_after_restart"]==1, "TC-WIN-001 explicit confirmed revision preserved"
    assert result["ledger_after_restart"]==result["ledger_revision_after_restart"]==1, "TC-WIN-001 no duplicate ledger after second restart"


def test_tc_idx_001(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    assert wb.confirm(rid).status_code == 303, "TC-IDX-001"
    index = PrivateReceiptIndex(wb.engine, wb.root)
    index.rebuild()
    assert [row.receipt_id for row in index.search("测试供应商")] == [rid], "TC-IDX-001"
    index.path.write_bytes(b"synthetic-corrupt-index")
    assert index.search("测试供应商") == (), "TC-IDX-001"
    assert wb.client.get("/archive/2026-08/preview").json()["is_valid"], "TC-IDX-001"
    assert wb.client.post("/archive/2026-08/build", data=wb.form(rid)).status_code == 201, "TC-IDX-001"
    index.rebuild()
    assert [row.receipt_id for row in index.search("测试供应商")] == [rid], "TC-IDX-001"


def test_tc_bak_001(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    assert wb.confirm(rid).status_code == 303, "TC-BAK-001"
    restored = backup_and_restore(wb, tmp_path / "backup", "A")
    assert list((restored / "evidence").rglob("*")), "TC-BAK-001"


def test_tc_bak_002(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    assert wb.confirm(rid).status_code == 303, "TC-BAK-002"
    restored = backup_and_restore(wb, tmp_path / "backup", "B")
    assert list((restored / "evidence").rglob("*")), "TC-BAK-002"
    assert not (tmp_path / "backup/repo-A/config").exists(), "TC-BAK-002 does not rely on A"


def test_tc_ui_001(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    assert wb.client.post(f"/receipts/{rid}/confirm", data={}).status_code == 401, "TC-UI-001"
    wb.login()
    form = wb.form(rid)
    assert wb.confirm(rid, csrf_token="forged").status_code == 403, "TC-UI-001"
    assert wb.client.post("/archive/2026-08/build", data={**form, "csrf_token": "forged"}).status_code == 403, "TC-UI-001"
    wb.clock.value += 1801
    assert wb.client.post(f"/receipts/{rid}/confirm", data=form).status_code == 401, "TC-UI-001"
    assert wb.client.post("/archive/2026-08/build", data=form).status_code == 401, "TC-UI-001"


def test_tc_net_001(tmp_path):
    with server(tmp_path / "server") as (url, info):
        assert httpx.get(url + "/login").status_code == 200, "TC-NET-001"
        assert httpx.get(url + "/login", headers={"host": "192.168.1.1"}).status_code == 400, "TC-NET-001"
        check = subprocess.run(["pwsh", "-NoProfile", "-Command", f"Get-NetTCPConnection -State Listen -OwningProcess {info['pid']} | Select-Object -ExpandProperty LocalAddress"], capture_output=True, text=True, timeout=30)
        assert check.returncode == 0 and set(check.stdout.split()) == {"127.0.0.1"}, "TC-NET-001 actual child listener must be loopback-only"
