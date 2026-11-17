from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import uuid

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from finance_receipts.archive.ledger import (
    LedgerConflict,
    LedgerRejected,
    LedgerService,
    association_snapshot,
)
from finance_receipts.domain.enums import ReceiptState
from finance_receipts.persistence.models import (
    AuditEvent,
    LedgerEntry,
    Receipt,
    ReviewVersion,
)

from conftest import SeededReceipt, seed_receipt


def test_wb07_caller_owned_reassociation_keeps_transaction_and_snapshot(engine, confirmed):
    from finance_receipts.persistence.uow import begin_immediate
    from hashlib import sha256
    import json
    service = LedgerService(engine)
    record = service.assign(confirmed.id, period="2026-08", document_kind="transport", actor="admin", correlation_id=str(uuid.uuid4()))
    expected = sha256(json.dumps([record.id, record.confirmed_revision, record.period, record.document_kind], separators=(",", ":")).encode()).hexdigest()
    with Session(engine) as session:
        begin_immediate(session)
        service.reclassify_in_session(session, confirmed.id, period="2026-09", document_kind="transport", expected_snapshot=expected, actor="admin", correlation_id=str(uuid.uuid4()))
        assert session.in_transaction()
        session.rollback()
    with Session(engine) as session:
        assert session.scalar(select(LedgerEntry)).period == "2026-08"
    service.reclassify(confirmed.id, period="2026-10", document_kind="transport", expected_snapshot=expected, actor="admin", correlation_id=str(uuid.uuid4()))
    with Session(engine) as session:
        begin_immediate(session)
        with pytest.raises(LedgerConflict):
            service.reclassify_in_session(session, confirmed.id, period="2026-09", document_kind="transport", expected_snapshot=expected, actor="admin", correlation_id=str(uuid.uuid4()))
    with Session(engine) as session:
        begin_immediate(session)
        entry=session.scalar(select(LedgerEntry))
        row=session.get(Receipt,confirmed.id)
        original_version=row.row_version
        row.row_version+=1
        session.flush()
        service.reclassify_in_session(session,confirmed.id,period=entry.period,document_kind=entry.document_kind,expected_snapshot=association_snapshot(entry),actor="admin",correlation_id=str(uuid.uuid4()))
        assert session.in_transaction() and session.get(Receipt,confirmed.id).row_version==original_version+1
        session.rollback()


def test_reclassify_full_snapshot_allows_only_one_distinct_change(
    engine: Engine, confirmed: SeededReceipt
) -> None:
    service = LedgerService(engine)
    service.assign(
        confirmed.id,
        period="2026-08",
        document_kind="transport",
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )
    with Session(engine) as session:
        original_snapshot = association_snapshot(session.scalar(select(LedgerEntry)))

    service.reclassify(
        confirmed.id,
        period="2026-09",
        document_kind="transport",
        expected_snapshot=original_snapshot,
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )
    with pytest.raises(LedgerConflict):
        service.reclassify(
            confirmed.id,
            period="2026-10",
            document_kind="other",
            expected_snapshot=original_snapshot,
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )

    with Session(engine) as session:
        entry = session.scalar(select(LedgerEntry))
        actions = session.scalars(select(AuditEvent.action)).all()
    assert entry is not None
    assert (entry.period, entry.document_kind) == ("2026-09", "transport")
    assert actions == ["ledger.assign", "ledger.reclassify"]


def test_reclassify_entrypoints_share_snapshot_and_transaction_contract(
    engine: Engine, confirmed: SeededReceipt
) -> None:
    service = LedgerService(engine)
    with pytest.raises(LedgerConflict):
        service.reclassify(
            confirmed.id,
            period="2026-09",
            document_kind="transport",
            expected_snapshot="0" * 64,
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )

    record = service.assign(
        confirmed.id,
        period="2026-08",
        document_kind="transport",
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )
    with Session(engine) as session:
        current_snapshot = association_snapshot(session.scalar(select(LedgerEntry)))

    same = service.reclassify(
        confirmed.id,
        period=record.period,
        document_kind=record.document_kind,
        expected_snapshot=current_snapshot,
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )
    assert same == record

    with Session(engine) as session:
        from finance_receipts.persistence.uow import begin_immediate

        begin_immediate(session)
        same_in_session = service.reclassify_in_session(
            session,
            confirmed.id,
            period=record.period,
            document_kind=record.document_kind,
            expected_snapshot=current_snapshot,
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )
        assert same_in_session == record
        assert session.in_transaction()
        with pytest.raises(LedgerConflict):
            service.reclassify_in_session(
                session,
                confirmed.id,
                period="2026-09",
                document_kind="other",
                expected_snapshot="f" * 64,
                actor="admin",
                correlation_id=str(uuid.uuid4()),
            )
        assert session.in_transaction()
        session.rollback()

    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 1


def test_tc_arc_001_reclassification_never_moves_or_rewrites_evidence(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    service = LedgerService(engine)
    correlation = str(uuid.uuid4())
    before_path = data_root / confirmed.evidence_path
    before_bytes = before_path.read_bytes()
    before_stat = before_path.stat()

    first = service.assign(
        confirmed.id,
        period="2026-08",
        document_kind="transport",
        actor="admin",
        correlation_id=correlation,
    )
    with Session(engine) as session:
        expected_snapshot = association_snapshot(session.scalar(select(LedgerEntry)))
    second = service.reclassify(
        confirmed.id,
        period="2026-09",
        document_kind="other",
        expected_snapshot=expected_snapshot,
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )

    with Session(engine) as session:
        receipt = session.get(Receipt, confirmed.id)
        rows = session.scalars(
            select(LedgerEntry).where(LedgerEntry.receipt_id == confirmed.id)
        ).all()
        actions = session.scalars(
            select(AuditEvent.action).order_by(AuditEvent.occurred_at)
        ).all()
    assert receipt is not None
    assert receipt.evidence_path == confirmed.evidence_path
    assert receipt.sha256 == confirmed.sha256
    assert receipt.state == ReceiptState.CONFIRMED.value
    assert before_path.read_bytes() == before_bytes
    assert before_path.stat().st_ino == before_stat.st_ino
    assert len(rows) == 1
    assert first.id == second.id == rows[0].id
    assert rows[0].period == "2026-09"
    assert rows[0].document_kind == "other"
    assert actions == ["ledger.assign", "ledger.reclassify"]


def test_ledger_accepts_only_latest_current_confirmed_revision(
    engine: Engine, data_root: Path
) -> None:
    unconfirmed = seed_receipt(
        engine,
        data_root,
        state=ReceiptState.REVIEW_REQUIRED,
        decision=ReceiptState.REVIEW_REQUIRED,
    )
    service = LedgerService(engine)

    with pytest.raises(LedgerRejected, match="current confirmed"):
        service.assign(
            unconfirmed.id,
            period="2026-08",
            document_kind="transport",
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )

    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(LedgerEntry)) == 0
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0


def test_reclassification_rejects_stale_snapshot_without_business_or_audit_write(
    engine: Engine, confirmed: SeededReceipt
) -> None:
    service = LedgerService(engine)
    service.assign(
        confirmed.id,
        period="2026-08",
        document_kind="transport",
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )

    with pytest.raises(LedgerConflict, match="association"):
        service.reclassify(
            confirmed.id,
            period="2026-09",
            document_kind="other",
            expected_snapshot="0" * 64,
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )

    with Session(engine) as session:
        ledger = session.scalar(
            select(LedgerEntry).where(LedgerEntry.receipt_id == confirmed.id)
        )
        audit_count = session.scalar(select(func.count()).select_from(AuditEvent))
    assert ledger is not None
    assert (ledger.period, ledger.document_kind) == ("2026-08", "transport")
    assert audit_count == 1


def test_identical_assignment_is_idempotent_and_keeps_one_association_and_audit(
    engine: Engine, confirmed: SeededReceipt
) -> None:
    service = LedgerService(engine)
    kwargs = {
        "period": "2026-08",
        "document_kind": "transport",
        "actor": "admin",
        "correlation_id": str(uuid.uuid4()),
    }
    first = service.assign(confirmed.id, **kwargs)
    second = service.assign(confirmed.id, **kwargs)

    with Session(engine) as session:
        ledger_count = session.scalar(select(func.count()).select_from(LedgerEntry))
        audit_count = session.scalar(select(func.count()).select_from(AuditEvent))
    assert first == second
    assert ledger_count == 1
    assert audit_count == 1


def test_changed_same_revision_assignment_requires_explicit_reclassification(
    engine: Engine, confirmed: SeededReceipt
) -> None:
    service = LedgerService(engine)
    service.assign(
        confirmed.id,
        period="2026-08",
        document_kind="transport",
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )

    with pytest.raises(LedgerConflict, match="reclassify"):
        service.assign(
            confirmed.id,
            period="2026-09",
            document_kind="other",
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )

    with Session(engine) as session:
        ledger = session.scalar(
            select(LedgerEntry).where(LedgerEntry.receipt_id == confirmed.id)
        )
        actions = session.scalars(select(AuditEvent.action)).all()
    assert ledger is not None
    assert (ledger.period, ledger.document_kind) == ("2026-08", "transport")
    assert actions == ["ledger.assign"]


def test_newer_confirmed_revision_requires_expected_old_revision_reclassification(
    engine: Engine, confirmed: SeededReceipt
) -> None:
    service = LedgerService(engine)
    service.assign(
        confirmed.id,
        period="2026-08",
        document_kind="transport",
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )
    with Session(engine) as session:
        expected_snapshot = association_snapshot(session.scalar(select(LedgerEntry)))
    _add_confirmed_revision(engine, confirmed, revision=2)

    with pytest.raises(LedgerConflict, match="reclassify"):
        service.assign(
            confirmed.id,
            period="2026-08",
            document_kind="transport",
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )

    updated = service.reclassify(
        confirmed.id,
        period="2026-09",
        document_kind="other",
        expected_snapshot=expected_snapshot,
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )

    assert updated.confirmed_revision == 2
    assert (updated.period, updated.document_kind) == ("2026-09", "other")
    with Session(engine) as session:
        actions = session.scalars(select(AuditEvent.action)).all()
    assert actions == ["ledger.assign", "ledger.reclassify"]


def test_concurrent_conflicting_assignments_create_one_association_and_one_audit(
    engine: Engine, confirmed: SeededReceipt
) -> None:
    def assign(period: str, document_kind: str):
        return LedgerService(engine).assign(
            confirmed.id,
            period=period,
            document_kind=document_kind,
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(assign, "2026-08", "transport"),
            pool.submit(assign, "2026-09", "other"),
        ]
    outcomes = []
    for future in futures:
        try:
            outcomes.append(future.result())
        except LedgerConflict as exc:
            outcomes.append(exc)

    assert sum(isinstance(item, LedgerConflict) for item in outcomes) == 1
    with Session(engine) as session:
        ledgers = session.scalars(
            select(LedgerEntry).where(LedgerEntry.receipt_id == confirmed.id)
        ).all()
        actions = session.scalars(select(AuditEvent.action)).all()
    assert len(ledgers) == 1
    assert actions == ["ledger.assign"]


def test_concurrent_idempotent_assign_and_reclassify_preserve_explicit_change(
    engine: Engine, confirmed: SeededReceipt
) -> None:
    LedgerService(engine).assign(
        confirmed.id,
        period="2026-08",
        document_kind="transport",
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )
    with Session(engine) as session:
        expected_snapshot = association_snapshot(session.scalar(select(LedgerEntry)))

    def repeat_assign():
        return LedgerService(engine).assign(
            confirmed.id,
            period="2026-08",
            document_kind="transport",
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )

    def reclassify():
        return LedgerService(engine).reclassify(
            confirmed.id,
            period="2026-09",
            document_kind="other",
            expected_snapshot=expected_snapshot,
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(repeat_assign), pool.submit(reclassify)]
    outcomes = []
    for future in futures:
        try:
            outcomes.append(future.result())
        except LedgerConflict as exc:
            outcomes.append(exc)

    assert any(not isinstance(item, LedgerConflict) for item in outcomes)
    with Session(engine) as session:
        ledger = session.scalar(
            select(LedgerEntry).where(LedgerEntry.receipt_id == confirmed.id)
        )
        actions = session.scalars(select(AuditEvent.action)).all()
    assert ledger is not None
    assert (ledger.period, ledger.document_kind) == ("2026-09", "other")
    assert actions == ["ledger.assign", "ledger.reclassify"]


@pytest.mark.parametrize(
    ("period", "document_kind"),
    [("../2026-08", "transport"), ("2026-8", "transport"), ("2026-08", "tax")],
)
def test_invalid_association_is_rejected_before_database_write(
    engine: Engine,
    confirmed: SeededReceipt,
    period: str,
    document_kind: str,
) -> None:
    service = LedgerService(engine)
    with pytest.raises((TypeError, ValueError)):
        service.assign(
            confirmed.id,
            period=period,
            document_kind=document_kind,
            actor="admin",
            correlation_id=str(uuid.uuid4()),
        )
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(LedgerEntry)) == 0
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0


def _add_confirmed_revision(
    engine: Engine, receipt: SeededReceipt, *, revision: int
) -> None:
    with Session(engine) as session:
        session.add(
            ReviewVersion(
                id=str(uuid.uuid4()),
                receipt_id=receipt.id,
                revision=revision,
                fields_json=receipt.fields,
                decision=ReceiptState.CONFIRMED.value,
                reviewed_at=datetime.now(timezone.utc),
                reviewer_id="admin",
            )
        )
        stored = session.get(Receipt, receipt.id)
        assert stored is not None
        stored.row_version += 1
        session.commit()
