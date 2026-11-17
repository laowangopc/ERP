from datetime import datetime, timezone
from hashlib import sha256
import html
import json
from pathlib import Path
import re
import uuid

from argon2 import PasswordHasher
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from finance_receipts.archive.ledger import LedgerService
from finance_receipts.archive.package import PackageService
from finance_receipts.domain.enums import ReceiptState
from finance_receipts.ingest.evidence_store import relative_evidence_path
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import (
    AuditEvent,
    Receipt,
    ReceiptAdjustment,
    ReviewVersion,
)
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.review.adjustments import (
    AdjustmentConflict,
    AdjustmentRejected,
    add_receipt_adjustment,
    list_receipt_adjustments,
)
from finance_receipts.review.service import append_review_edit
from finance_receipts.domain.schemas import ReceiptDraftFields

from starlette.testclient import TestClient


class FakeCredentials:
    def __init__(self) -> None:
        self.values = {
            "session-signing-key": "adjustment-test-signing-key-123456789",
            "admin-password-hash": PasswordHasher(
                time_cost=1, memory_cost=1024, parallelism=1
            ).hash("correct"),
        }

    def get_secret(self, account: str) -> str:
        return self.values[account]


@pytest.fixture
def engine_and_root(tmp_path: Path) -> tuple[Engine, Path]:
    root = tmp_path / "private-data"
    upgrade_database(root)
    return create_engine_for_root(root), root


def seed_invoice(
    engine: Engine,
    root: Path,
    *,
    issuer: str = "合成开票方",
    invoice_number: str | None = None,
    total_fen: int = 1_130,
    state: ReceiptState = ReceiptState.CONFIRMED,
) -> str:
    receipt_id = str(uuid.uuid4())
    invoice_number = invoice_number or f"INV-{receipt_id[:8]}"
    body = f"synthetic-invoice:{receipt_id}".encode()
    digest = sha256(body).hexdigest()
    evidence_path = relative_evidence_path(digest)
    fields = {
        "schema_version": "receipt-fields/v1",
        "document_kind": "ordinary_invoice",
        "expense_category_candidate": "office",
        "issuer_name": issuer,
        "invoice_number": invoice_number,
        "issue_date": "2026-09-01",
        "currency": "CNY",
        "subtotal_fen": total_fen - 130,
        "tax_fen": 130,
        "total_fen": total_fen,
    }
    with Session(engine) as session:
        session.add(
            Receipt(
                id=receipt_id,
                sha256=digest,
                byte_size=len(body),
                mime_type="application/pdf",
                evidence_path=evidence_path.as_posix(),
                state=state.value,
                row_version=2,
            )
        )
        session.add(
            ReviewVersion(
                id=str(uuid.uuid4()),
                receipt_id=receipt_id,
                revision=1,
                fields_json=fields,
                decision=state.value,
                reviewed_at=datetime.now(timezone.utc),
                reviewer_id="admin",
            )
        )
        session.commit()
    target = root / evidence_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    return receipt_id


def link(engine: Engine, original: str, adjustment: str, *, kind: str = "RED_LETTER"):
    with Session(engine) as session:
        begin_immediate(session)
        result = add_receipt_adjustment(
            session,
            original_receipt_id=original,
            adjustment_receipt_id=adjustment,
            relation_type=kind,
            reason="对照原票和开票方更正依据",
            effective_on="2026-09-15",
            actor_id="admin",
            correlation_id=str(uuid.uuid4()),
        )
        session.commit()
        return result


def test_adjustment_links_confirmed_pair_and_preserves_audit(engine_and_root):
    engine, root = engine_and_root
    original = seed_invoice(engine, root, invoice_number="INV-ORIGINAL")
    adjustment = seed_invoice(engine, root, invoice_number="INV-RED")

    record = link(engine, original, adjustment)

    assert record.relation_type == "RED_LETTER"
    assert record.original_receipt_id == original
    assert record.adjustment_receipt_id == adjustment
    assert record.stale is False
    with Session(engine) as session:
        rows = list_receipt_adjustments(session, original)
        actions = session.scalars(
            select(AuditEvent.action).where(
                AuditEvent.object_type == "receipt_adjustment",
                AuditEvent.object_id == record.id,
            )
        ).all()
    assert len(rows) == 1 and rows[0].reason.startswith("对照")
    assert actions == ["receipt.adjustment.link"]

    with Session(engine) as session:
        row = session.get(ReceiptAdjustment, record.id)
        assert row is not None
        row.reason = "不允许静默修改"
        with pytest.raises(IntegrityError):
            session.commit()


def test_adjustment_rejects_unconfirmed_mismatch_duplicate_and_cycle(engine_and_root):
    engine, root = engine_and_root
    original = seed_invoice(engine, root, invoice_number="INV-ORIGINAL")
    adjustment = seed_invoice(engine, root, invoice_number="INV-RED")
    different_issuer = seed_invoice(engine, root, issuer="另一开票方")
    pending = seed_invoice(
        engine, root, invoice_number="INV-PENDING", state=ReceiptState.REVIEW_REQUIRED
    )

    with pytest.raises(AdjustmentRejected, match="issuer"):
        link(engine, original, different_issuer)
    with pytest.raises(AdjustmentRejected, match="confirmed"):
        link(engine, original, pending)
    link(engine, original, adjustment)
    with pytest.raises(AdjustmentConflict):
        link(engine, original, adjustment)
    with pytest.raises(AdjustmentRejected, match="cycle"):
        link(engine, adjustment, original)


def test_changed_confirmed_revision_is_visible_as_stale(engine_and_root):
    engine, root = engine_and_root
    original = seed_invoice(engine, root, invoice_number="INV-ORIGINAL")
    adjustment = seed_invoice(engine, root, invoice_number="INV-RED")
    link(engine, original, adjustment)
    with Session(engine) as session:
        begin_immediate(session)
        row = session.get(Receipt, original)
        assert row is not None
        latest = session.scalar(
            select(ReviewVersion)
            .where(ReviewVersion.receipt_id == original)
            .order_by(ReviewVersion.revision.desc())
            .limit(1)
        )
        assert latest is not None
        fields = ReceiptDraftFields.model_validate_json(latest.fields_json)
        fields.issuer_name = "合成开票方（已更正）"
        append_review_edit(session, original, row.row_version, fields, "admin")
        session.commit()
        rows = list_receipt_adjustments(session, original)
    assert rows[0].stale is True


def test_monthly_package_contains_adjustment_evidence(engine_and_root):
    engine, root = engine_and_root
    original = seed_invoice(engine, root, invoice_number="INV-ORIGINAL")
    adjustment = seed_invoice(engine, root, invoice_number="INV-RED")
    for receipt_id in (original, adjustment):
        LedgerService(engine).assign(
            receipt_id,
            period="2026-09",
            document_kind="ordinary_invoice",
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )
    link(engine, original, adjustment)

    service = PackageService(engine, root, id_factory=lambda: str(uuid.uuid4()))
    preview = service.preview("2026-09")
    assert preview.is_valid
    token = service._mint_after_web_reconfirmation(
        period="2026-09", session_binding="test-session-binding", actor="admin"
    )
    result = service.publish_with_capability(
        token, period="2026-09", session_binding="test-session-binding"
    )
    manifest = json.loads((root / result.path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["adjustments_file"] == "adjustments.json"
    adjustments = json.loads((root / result.path / "adjustments.json").read_text(encoding="utf-8"))
    assert len(adjustments) == 1
    assert adjustments[0]["original_receipt_id"] == original
    assert adjustments[0]["adjustment_receipt_id"] == adjustment


def test_review_page_can_record_adjustment_with_csrf_and_password(engine_and_root):
    engine, root = engine_and_root
    original = seed_invoice(engine, root, invoice_number="INV-ORIGINAL")
    adjustment = seed_invoice(engine, root, invoice_number="INV-RED")
    from finance_receipts.api.app import create_app

    client = TestClient(
        create_app(engine=engine, credentials=FakeCredentials()),
        base_url="http://127.0.0.1",
        follow_redirects=False,
    )
    login_page = client.get("/login")
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text)
    assert csrf is not None
    logged_in = client.post(
        "/login",
        data={"username": "admin", "password": "correct", "csrf_token": csrf.group(1)},
    )
    assert logged_in.status_code == 303
    review = client.get(f"/receipts/{original}")
    page_csrf = re.search(r'name="csrf_token" value="([^"]+)"', review.text)
    assert page_csrf is not None
    assert "红字 / 作废关联" in html.unescape(review.text)
    response = client.post(
        f"/receipts/{original}/adjustments",
        data={
            "csrf_token": page_csrf.group(1),
            "row_version": "2",
            "adjustment_receipt_id": adjustment,
            "relation_type": "VOID",
            "effective_on": "2026-09-20",
            "reason": "对照作废通知和原票",
            "confirm_password": "correct",
        },
    )
    assert response.status_code == 303
    with Session(engine) as session:
        rows = list_receipt_adjustments(session, original)
    assert rows[0].relation_type == "VOID"
