"""Duplicate-close activity links resolve only through verified source relations."""

import re
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.persistence.models import AuditEvent, ReceiptSource
from finance_receipts.workbench.service import WorkbenchService
from support import pdf_bytes


@pytest.fixture
def closed_duplicate(wb):
    body = pdf_bytes("Synthetic duplicate activity")
    original = wb.accept(body=body, name="original.pdf")
    duplicate = wb.accept(body=body, name="duplicate.pdf")
    wb.ingest.close_duplicate(duplicate.source.id, actor="admin")
    return original.receipt.id, duplicate.source.id


def append_event(wb, source_id, *, correlation=None, action="source.close_duplicate", object_type="receipt_source", result="CLOSED_DUPLICATE"):
    return AuditStore(wb.engine).append(
        action=action,
        actor_type="human",
        actor_id="admin",
        object_type=object_type,
        object_id=source_id,
        before_version=None,
        after_version=None,
        result=result,
        correlation_id=correlation or str(uuid4()),
    )


def test_closed_duplicate_activity_links_to_real_original_without_changing_audit(wb, closed_duplicate):
    receipt_id, source_id = closed_duplicate
    with Session(wb.engine) as session:
        before = session.execute(select(AuditEvent.__table__).order_by(AuditEvent.id)).all()
    activity = WorkbenchService(wb.engine, wb.root).activity()
    item = next(item for item in activity["items"] if item["label"] == "已关闭重复文件")
    assert item["receipt_id"] == receipt_id
    wb.login()
    page = wb.client.get("/activity")
    article = next(article for article in re.findall(r'<article class="activity-item">(.*?)</article>', page.text, re.S) if "已关闭重复文件" in article)
    assert f'href="/receipts/{receipt_id}"' in article
    assert source_id not in article
    with Session(wb.engine) as session:
        after = session.execute(select(AuditEvent.__table__).order_by(AuditEvent.id)).all()
    assert after == before
    assert AuditStore(wb.engine).verify().ok


@pytest.mark.parametrize("damage", ["missing_source", "no_receipt", "no_duplicate", "mismatch", "orphaned_receipt", "not_closed", "wrong_action", "wrong_object_type", "wrong_result"])
def test_duplicate_activity_does_not_link_untrusted_or_inconsistent_source(wb, closed_duplicate, damage):
    receipt_id, source_id = closed_duplicate
    event_args = {}
    if damage == "missing_source":
        source_id = str(uuid4())
    elif damage in {"wrong_action", "wrong_object_type", "wrong_result"}:
        event_args = {
            "wrong_action": {"action": "future.source.action"},
            "wrong_object_type": {"object_type": "runtime_job"},
            "wrong_result": {"result": "FAILED"},
        }[damage]
    elif damage == "orphaned_receipt":
        # Model a legacy/corrupt synthetic database. Restore FK enforcement on
        # the same connection before returning it to the pool.
        with wb.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
            try:
                unknown = str(uuid4())
                connection.exec_driver_sql(
                    "UPDATE receipt_sources SET receipt_id=?, duplicate_of_receipt_id=? WHERE id=?",
                    (unknown, unknown, source_id),
                )
                connection.commit()
            finally:
                connection.rollback()
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                connection.commit()
    else:
        other = wb.accept(body=pdf_bytes("Synthetic other receipt"), name="other.pdf") if damage == "mismatch" else None
        with Session(wb.engine) as session:
            source = session.get(ReceiptSource, source_id)
            if damage == "no_receipt":
                source.receipt_id = None
            elif damage == "no_duplicate":
                source.duplicate_of_receipt_id = None
            elif damage == "mismatch":
                source.duplicate_of_receipt_id = other.receipt.id
            elif damage == "not_closed":
                source.state = "DUPLICATE_HELD"
            session.commit()
    append_event(wb, source_id, **event_args)
    item = WorkbenchService(wb.engine, wb.root).activity()["items"][0]
    assert item["receipt_id"] is None


def test_direct_receipt_in_same_correlation_takes_priority_over_newer_source(wb, closed_duplicate):
    source_receipt_id, source_id = closed_duplicate
    direct = wb.accept(body=pdf_bytes("Synthetic direct event"), name="direct.pdf")
    correlation = str(uuid4())
    append_event(wb, direct.receipt.id, correlation=correlation, action="review.edit", object_type="receipt", result="saved")
    append_event(wb, source_id, correlation=correlation)
    item = WorkbenchService(wb.engine, wb.root).activity()["items"][0]
    assert item["detail_count"] == 2
    assert item["receipt_id"] == direct.receipt.id
    assert item["receipt_id"] != source_receipt_id


def test_duplicate_activity_link_survives_bounded_detail_projection(wb, closed_duplicate):
    receipt_id, source_id = closed_duplicate
    correlation = str(uuid4())
    append_event(wb, source_id, correlation=correlation)
    for number in range(51):
        append_event(wb, f"job-{number}", correlation=correlation, action="future.runtime.checkpoint", object_type="runtime_job", result="done")
    item = WorkbenchService(wb.engine, wb.root).activity()["items"][0]
    assert item["receipt_id"] == receipt_id
    assert item["details_truncated"]
    assert item["detail_count"] == 52 and len(item["details"]) == 50
