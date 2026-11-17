"""A duplicate source can close without altering the original business truth."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import runpy
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.ingest import service as service_module
from finance_receipts.persistence.models import (
    AuditEvent, FieldCandidate, Job, LedgerEntry, OcrAttempt, ProviderUsage,
    Receipt, ReceiptSource, ReviewVersion,
)


@pytest.fixture
def duplicate_case(tmp_path):
    helpers = runpy.run_path(str(Path(__file__).parents[1] / "e2e/support.py"))
    wb = helpers["Workbench"](tmp_path)
    receipt_id, _ = wb.review()
    wb.login()
    assert wb.confirm(receipt_id).status_code == 303
    with Session(wb.engine) as session:
        original = wb.root / session.get(Receipt, receipt_id).evidence_path
    duplicate_path = wb.inbox / "duplicate.pdf"
    duplicate_path.write_bytes(original.read_bytes())
    duplicate = wb.ingest.accept(duplicate_path)
    yield wb, duplicate, duplicate_path
    wb.client.close()
    wb.engine.dispose()


def _truth(wb):
    with Session(wb.engine) as session:
        return {
            model.__tablename__: [dict(row) for row in session.execute(
                select(model.__table__).order_by(model.id)
            ).mappings()]
            for model in (Receipt, ReviewVersion, LedgerEntry, Job,
                          FieldCandidate, OcrAttempt, ProviderUsage)
        }


def _events(wb):
    with Session(wb.engine) as session:
        return session.scalars(select(AuditEvent).where(
            AuditEvent.action == "source.close_duplicate"
        )).all()


def test_close_duplicate_changes_only_source_state_and_audits_human(duplicate_case):
    wb, duplicate, source_path = duplicate_case
    before = _truth(wb)
    source_bytes = source_path.read_bytes()
    original_bytes = duplicate.evidence_path.read_bytes()
    with Session(wb.engine) as session:
        sources_before = [dict(row) for row in session.execute(
            select(ReceiptSource.__table__).order_by(ReceiptSource.id)
        ).mappings()]

    result = wb.ingest.close_duplicate(duplicate.source.id, actor="admin")

    assert result.source.state == "CLOSED_DUPLICATE"
    assert result.source.receipt_id == duplicate.receipt.id
    assert result.source.duplicate_of_receipt_id == duplicate.receipt.id
    assert result.receipt == duplicate.receipt
    assert _truth(wb) == before
    assert source_path.read_bytes() == source_bytes
    assert duplicate.evidence_path.read_bytes() == original_bytes
    assert wb.ingest.count_evidence_objects() == 1
    with Session(wb.engine) as session:
        sources_after = [dict(row) for row in session.execute(
            select(ReceiptSource.__table__).order_by(ReceiptSource.id)
        ).mappings()]
    expected = [dict(row, state="CLOSED_DUPLICATE") if row["id"] == duplicate.source.id else row
                for row in sources_before]
    assert sources_after == expected
    events = _events(wb)
    assert len(events) == 1
    assert (events[0].actor_type, events[0].actor_id) == ("human", "admin")
    assert (events[0].object_type, events[0].object_id) == ("receipt_source", duplicate.source.id)
    assert events[0].result == "CLOSED_DUPLICATE"
    assert wb.ingest.audit_store.verify().ok


def test_close_duplicate_repeated_or_concurrent_requests_audit_once(duplicate_case):
    wb, duplicate, _ = duplicate_case
    before = _truth(wb)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda _: wb.ingest.close_duplicate(duplicate.source.id, actor="admin"), range(2)
        ))
    repeated = wb.ingest.close_duplicate(duplicate.source.id, actor="admin")
    assert all(result == repeated for result in results)
    assert repeated.source.state == "CLOSED_DUPLICATE"
    assert len(_events(wb)) == 1
    assert _truth(wb) == before


def test_closed_duplicate_stays_closed_when_same_source_is_scanned(duplicate_case):
    wb, duplicate, source_path = duplicate_case
    wb.ingest.close_duplicate(duplicate.source.id, actor="admin")
    scanned = wb.ingest.accept(source_path)
    assert scanned.source.id == duplicate.source.id
    assert scanned.source.state == "CLOSED_DUPLICATE"
    assert len(_events(wb)) == 1


@pytest.mark.parametrize("source_id", [None, 1, "", "not-a-uuid", "../source", "A" * 32])
def test_close_duplicate_rejects_noncanonical_id(duplicate_case, source_id):
    wb, _, _ = duplicate_case
    with pytest.raises(ValueError):
        wb.ingest.close_duplicate(source_id, actor="admin")
    assert not _events(wb)


@pytest.mark.parametrize("actor", [None, "", " admin ", "admin\n", "x" * 65])
def test_close_duplicate_requires_canonical_human_actor(duplicate_case, actor):
    wb, duplicate, _ = duplicate_case
    with pytest.raises(ValueError):
        wb.ingest.close_duplicate(duplicate.source.id, actor=actor)
    with Session(wb.engine) as session:
        assert session.get(ReceiptSource, duplicate.source.id).state == "DUPLICATE_HELD"
    assert not _events(wb)


def test_close_duplicate_rejects_unknown_source(duplicate_case):
    wb, _, _ = duplicate_case
    with pytest.raises(service_module.DuplicateSourceNotFound):
        wb.ingest.close_duplicate(str(uuid.uuid4()), actor="admin")
    assert not _events(wb)


@pytest.mark.parametrize("state", ["HASHED", "REJECTED_INPUT", "REVIEW_REQUIRED"])
def test_close_duplicate_rejects_other_source_states(duplicate_case, state):
    wb, duplicate, _ = duplicate_case
    with Session(wb.engine) as session:
        session.get(ReceiptSource, duplicate.source.id).state = state
        session.commit()
    with pytest.raises(service_module.DuplicateSourceConflict):
        wb.ingest.close_duplicate(duplicate.source.id, actor="admin")
    with Session(wb.engine) as session:
        assert session.get(ReceiptSource, duplicate.source.id).state == state
    assert not _events(wb)


@pytest.mark.parametrize("damage", ["no-receipt", "no-duplicate-link", "different-receipt"])
def test_close_duplicate_refuses_inconsistent_original_link(duplicate_case, damage):
    wb, duplicate, _ = duplicate_case
    helpers = runpy.run_path(str(Path(__file__).parents[1] / "e2e/support.py"))
    other = wb.accept(helpers["pdf_bytes"]("different"), "different.pdf")
    with Session(wb.engine) as session:
        source = session.get(ReceiptSource, duplicate.source.id)
        if damage == "no-receipt":
            source.receipt_id = None
        elif damage == "no-duplicate-link":
            source.duplicate_of_receipt_id = None
        else:
            source.duplicate_of_receipt_id = other.receipt.id
        session.commit()
    with pytest.raises(service_module.DuplicateSourceConflict):
        wb.ingest.close_duplicate(duplicate.source.id, actor="admin")
    assert not _events(wb)


def test_close_duplicate_audit_failure_rolls_back_source(duplicate_case, monkeypatch):
    wb, duplicate, _ = duplicate_case
    def fail_audit(**kwargs):
        raise RuntimeError("synthetic audit unavailable")
    monkeypatch.setattr(wb.ingest.audit_store, "append", fail_audit)
    with pytest.raises(RuntimeError, match="synthetic audit unavailable"):
        wb.ingest.close_duplicate(duplicate.source.id, actor="admin")
    with Session(wb.engine) as session:
        assert session.get(ReceiptSource, duplicate.source.id).state == "DUPLICATE_HELD"
    assert not _events(wb)


def test_close_duplicate_refuses_corrupted_original_without_state_change(duplicate_case):
    from finance_receipts.ingest.evidence_store import EvidenceIntegrityError
    wb, duplicate, source_path = duplicate_case
    before = _truth(wb)
    source_bytes = source_path.read_bytes()
    duplicate.evidence_path.write_bytes(b"synthetic corrupted evidence")
    with pytest.raises(EvidenceIntegrityError):
        wb.ingest.close_duplicate(duplicate.source.id, actor="admin")
    with Session(wb.engine) as session:
        assert session.get(ReceiptSource, duplicate.source.id).state == "DUPLICATE_HELD"
    assert _truth(wb) == before
    assert source_path.read_bytes() == source_bytes
    assert not _events(wb)
