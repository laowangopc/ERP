"""New boundary failures that justify the Task 13 integration repair."""
import json
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.archive.ledger import LedgerService
from finance_receipts.domain.schemas import ReceiptDraftFields
from finance_receipts.persistence.models import AuditEvent, LedgerEntry, Receipt, ReviewVersion
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.providers.base import OcrPage
from finance_receipts.providers.normalization import normalized_draft_body
from finance_receipts.review.service import ConfirmationRejected, confirm_receipt
from support import FIELDS, Workbench


def test_confirmation_and_archive_share_a_transaction_and_correlation(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    assert wb.confirm(rid).status_code == 303
    preview = wb.client.get("/archive/2026-08/preview").json()
    assert preview["is_valid"] and preview["items"][0]["receipt_id"] == rid
    with Session(wb.engine) as session:
        events = session.scalars(select(AuditEvent).where(AuditEvent.action.in_(["review.confirm", "ledger.assign"]))).all()
        assert len(events) == 2
        assert len({event.correlation_id for event in events}) == 1


@pytest.mark.parametrize("period", ["", "2026-13", "2026-08-extra"])
def test_archive_intent_requires_explicit_valid_month_without_partial_confirmation(tmp_path, period):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    response = wb.client.post(f"/receipts/{rid}/confirm", data=wb.form(rid, archive_intent="archive", archive_period=period))
    assert response.status_code == 422
    with Session(wb.engine) as session:
        assert session.get(Receipt, rid).state == "REVIEW_REQUIRED"
        assert session.scalar(select(ReviewVersion)) is None
        assert session.scalar(select(LedgerEntry)) is None


@pytest.mark.parametrize("action", ["review.edit", "review.confirm", "ledger.assign"])
def test_failed_audit_rolls_back_the_entire_human_action(tmp_path, monkeypatch, action):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    wb.login()
    before = wb.form(rid)
    original = AuditStore.append

    def fail(self, **kwargs):
        if kwargs.get("action") == action:
            raise RuntimeError("synthetic audit write failure")
        return original(self, **kwargs)

    monkeypatch.setattr(AuditStore, "append", fail)
    with pytest.raises(RuntimeError, match="synthetic audit"):
        if action == "review.edit":
            wb.client.post(f"/receipts/{rid}/edit", data=before)
        else:
            wb.confirm(rid)
    with Session(wb.engine) as session:
        row = session.get(Receipt, rid)
        assert row.state == "REVIEW_REQUIRED" and row.row_version == int(before["row_version"])
        assert session.scalar(select(ReviewVersion)) is None
        assert session.scalar(select(LedgerEntry)) is None
        assert not session.scalars(select(AuditEvent).where(AuditEvent.action.in_(["review.edit", "review.confirm", "ledger.assign"]))).all()


def test_strict_confirmation_is_enforced_inside_service_not_just_http(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    draft = ReceiptDraftFields.model_validate_json(json.dumps({**FIELDS, "total_fen": None, "currency": None, "document_kind": None}))
    # Missing schema validation must not be bypassable through an internal caller.
    forged = draft.model_copy(update={"total_fen": True, "subtotal_fen": None, "tax_fen": None, "currency": "ZZZ", "document_kind": "invented"})
    with Session(wb.engine) as session:
        begin_immediate(session)
        version = session.get(Receipt, rid).row_version
        with pytest.raises(ConfirmationRejected):
            confirm_receipt(session, rid, version, forged, "admin")


def test_dated_incomplete_draft_blocks_month_preview(tmp_path):
    from support import Ocr
    wb = Workbench(tmp_path)
    rid, _ = wb.review(ocr=Ocr(fields={**FIELDS, "total_fen": None}))
    wb.login()
    preview = wb.client.get("/archive/2026-08/preview").json()
    assert {item["code"] for item in preview["blockers"] if item["receipt_id"] == rid} >= {"UNCONFIRMED"}
    assert preview["items"] == [] and preview["is_valid"] is False


def test_owned_session_assign_and_idempotent_retry_never_commit_or_rollback_caller(tmp_path):
    wb = Workbench(tmp_path)
    rid, _ = wb.review()
    from finance_receipts.domain.schemas import ReceiptFields
    fields = ReceiptFields.model_validate_json(json.dumps(FIELDS))
    ledger = LedgerService(wb.engine)
    args = dict(period="2026-08", document_kind="ordinary_invoice", actor="admin", correlation_id=str(uuid.uuid4()))
    with Session(wb.engine) as session:
        with pytest.raises(RuntimeError):
            ledger.assign_in_session(session, rid, **args)
    with Session(wb.engine) as session:
        begin_immediate(session)
        version = session.get(Receipt, rid).row_version
        confirm_receipt(session, rid, version, fields, "admin")
        first = ledger.assign_in_session(session, rid, **args)
        second = ledger.assign_in_session(session, rid, **args)
        assert first == second
        session.rollback()
    with Session(wb.engine) as session:
        assert session.get(Receipt, rid).state == "REVIEW_REQUIRED"
        assert session.scalar(select(ReviewVersion)) is None
        assert session.scalar(select(LedgerEntry)) is None


def test_normalized_provider_body_is_defensively_copied_and_bounded():
    from finance_receipts.providers.base import MAX_PROVIDER_ARTIFACT_BYTES, ProviderResult
    body = bytearray(b"synthetic-normalized")
    args = dict(provider="synthetic", model="fixture", pages=(OcrPage(page_number=1, text="unknown", confidence=0.0),), raw_body=b"raw", actual_cost_fen=0)
    result = ProviderResult(**args, normalized_body=body)
    body[:] = b"changed"
    assert result.normalized_body == b"synthetic-normalized" and result.raw_body == b"raw"
    with pytest.raises(ValueError):
        ProviderResult(**args, normalized_body=b"x" * (MAX_PROVIDER_ARTIFACT_BYTES + 1))


def test_explicit_empty_normalized_body_must_not_fall_back_to_legacy_raw(tmp_path):
    from support import Ocr
    wb = Workbench(tmp_path)
    _, result = wb.review(ocr=Ocr(normalized=b""))
    assert result.receipt_state.value == "OCR_FAILED_REVIEW"


@pytest.mark.parametrize("text, expected", [
    ("开票日期: 2026-08-27junk", {"issue_date": None}),
    ("Issue Date: 2026-08-27\nIssue Date: 2026-08-28", {"issue_date": None}),
    ("Issue Date: 2026-08-27\nIssue Date: invalid", {"issue_date": None}),
    ("Currency: CNY\nDocument type: transport\nTotal (fen): 12345", {"currency": "CNY", "document_kind": "transport", "total_fen": 12345}),
    ("总金额（元）: 123.45\n税额（分）: 13\n未税金额（分）: 100", {"total_fen": 12345, "tax_fen": 13, "subtotal_fen": 100}),
    ("Total (yuan): 1.001\nCurrency: USD", {"total_fen": None, "currency": None}),
    ("Total (fen): 100\nTotal (yuan): 2.00", {"total_fen": None}),
])
def test_conservative_normalization_rejects_partial_matches_conflicts_and_guesses(text, expected):
    body = json.loads(normalized_draft_body((OcrPage(page_number=1, text=text, confidence=0.0),)))
    for key, value in expected.items():
        assert body["fields"][key] == value
    assert all(value == 0.0 for value in body["confidence"].values())
