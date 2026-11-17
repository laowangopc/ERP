from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import uuid

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from finance_receipts.domain.enums import ReceiptState
from finance_receipts.ingest.evidence_store import relative_evidence_path
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import Receipt, ReviewVersion


@dataclass(frozen=True)
class SeededReceipt:
    id: str
    revision: int
    row_version: int
    evidence_path: str
    sha256: str
    evidence: bytes
    fields: dict[str, object]


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    root = tmp_path / "private-data"
    upgrade_database(root)
    return root


@pytest.fixture
def engine(data_root: Path) -> Engine:
    return create_engine_for_root(data_root)


def seed_receipt(
    engine: Engine,
    data_root: Path,
    *,
    state: ReceiptState = ReceiptState.CONFIRMED,
    decision: ReceiptState | None = None,
    issue_date: str = "2026-08-25",
    document_kind: str = "transport",
    issuer_name: str = "测试供应商",
    expense_category_candidate: str = "travel",
    total_fen: int = 12_345,
    currency: str = "CNY",
    create_evidence: bool = True,
    evidence: bytes | None = None,
    revision: int = 1,
) -> SeededReceipt:
    receipt_id = str(uuid.uuid4())
    body = evidence if evidence is not None else f"synthetic:{receipt_id}".encode()
    digest = sha256(body).hexdigest()
    relative = relative_evidence_path(digest).as_posix()
    fields: dict[str, object] = {
        "schema_version": "receipt-fields/v1",
        "document_kind": document_kind,
        "expense_category_candidate": expense_category_candidate,
        "issuer_name": issuer_name,
        "invoice_number": None,
        "issue_date": issue_date,
        "currency": currency,
        "subtotal_fen": None,
        "tax_fen": None,
        "total_fen": total_fen,
    }
    review_decision = decision or state
    with Session(engine) as session:
        session.add(
            Receipt(
                id=receipt_id,
                sha256=digest,
                byte_size=len(body),
                mime_type="application/pdf",
                evidence_path=relative,
                state=state.value,
                row_version=revision + 1,
            )
        )
        session.add(
            ReviewVersion(
                id=str(uuid.uuid4()),
                receipt_id=receipt_id,
                revision=revision,
                fields_json=fields,
                decision=review_decision.value,
                reviewed_at=datetime.now(timezone.utc),
                reviewer_id="admin",
            )
        )
        session.commit()
    if create_evidence:
        target = data_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    return SeededReceipt(
        id=receipt_id,
        revision=revision,
        row_version=revision + 1,
        evidence_path=relative,
        sha256=digest,
        evidence=body,
        fields=fields,
    )


@pytest.fixture
def confirmed(engine: Engine, data_root: Path) -> SeededReceipt:
    return seed_receipt(engine, data_root)
