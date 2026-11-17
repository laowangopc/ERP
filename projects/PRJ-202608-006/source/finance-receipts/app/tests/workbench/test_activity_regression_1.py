from collections import defaultdict
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.persistence.models import AuditEvent
from finance_receipts.workbench.service import WorkbenchService
from support import pdf_bytes


def append_runtime_audit(engine, receipt_id):
    correlation_id = str(uuid4())
    store = AuditStore(engine)
    for action, result in (
        ("PROVIDER_PREPARED", "PREPARED"),
        ("PROVIDER_DISPATCHED", "OCR"),
        ("PROVIDER_RESULT", "OCR"),
        ("PROVIDER_PREPARED", "PREPARED"),
        ("PROVIDER_DISPATCHED", "CLASSIFY"),
        ("PROVIDER_RESULT", "CLASSIFY"),
        ("CANDIDATE_PERSISTED", "REVIEW_REQUIRED"),
        ("RUNTIME_JOB_FINISHED", "COMPLETED"),
    ):
        store.append(
            action=action,
            actor_type="system",
            actor_id=None,
            object_type="receipt",
            object_id=receipt_id,
            before_version=None,
            after_version=None,
            result=result,
            correlation_id=correlation_id,
        )
    return correlation_id


# Regression: ISSUE-001 — runtime checkpoints obscured user activity milestones.
# Found by /qa on 2026-08-30.
def test_activity_groups_runtime_checkpoints_without_deleting_audit(wb):
    receipt_id = wb.accept().receipt.id
    runtime_correlation = append_runtime_audit(wb.engine, receipt_id)

    with Session(wb.engine) as session:
        before = session.execute(
            select(AuditEvent.id, AuditEvent.action, AuditEvent.correlation_id)
            .order_by(AuditEvent.occurred_at, AuditEvent.id)
        ).all()

    raw_actions = {action for _, action, _ in before}
    assert {
        "PROVIDER_PREPARED",
        "PROVIDER_DISPATCHED",
        "PROVIDER_RESULT",
        "CANDIDATE_PERSISTED",
    } <= raw_actions
    by_correlation = defaultdict(list)
    for _, action, correlation_id in before:
        by_correlation[correlation_id].append(action)

    activity = WorkbenchService(wb.engine, wb.root).activity()
    items = [item for item in activity["items"] if item["receipt_id"] == receipt_id]
    assert [item["label"] for item in items] == [
        "自动识别已完成，等待核对",
        "已接收票据，正在识别",
    ]
    runtime = items[0]
    assert runtime["detail_count"] == len(by_correlation[runtime_correlation])
    assert runtime["detail_count"] == 8
    assert not runtime["details_truncated"]
    detail_labels = {detail["label"] for detail in runtime["details"]}
    assert "识别服务调用已准备" in detail_labels
    assert "自动识别已完成，等待核对" in detail_labels

    with Session(wb.engine) as session:
        after = session.execute(
            select(AuditEvent.id, AuditEvent.action, AuditEvent.correlation_id)
            .order_by(AuditEvent.occurred_at, AuditEvent.id)
        ).all()
    assert after == before
    assert AuditStore(wb.engine).verify().ok

    wb.login()
    page = wb.client.get("/activity")
    assert page.status_code == 200
    assert "自动识别已完成，等待核对" in page.text
    assert "已接收票据，正在识别" in page.text
    assert "8 条处理明细" in page.text
    assert "如需核查，可展开查看处理明细" in page.text
    for engineering_code in (
        "PROVIDER_PREPARED",
        "PROVIDER_DISPATCHED",
        "PROVIDER_RESULT",
        "CANDIDATE_PERSISTED",
        "REVIEW_REQUIRED",
    ):
        assert engineering_code not in page.text


def test_activity_paginates_business_operations_not_raw_checkpoints(wb):
    for number in range(13):
        accepted = wb.accept(
            body=pdf_bytes(f"activity-{number}"),
            name=f"activity-{number}.pdf",
        )
        append_runtime_audit(wb.engine, accepted.receipt.id)

    with Session(wb.engine) as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent)) > 25

    first_page = WorkbenchService(wb.engine, wb.root).activity(page=1)
    second_page = WorkbenchService(wb.engine, wb.root).activity(page=2)
    assert len(first_page["items"]) == 25
    assert first_page["has_next"]
    assert len(second_page["items"]) == 1
    assert not second_page["has_next"]
    labels = [item["label"] for item in first_page["items"] + second_page["items"]]
    assert labels.count("自动识别已完成，等待核对") == 13
    assert labels.count("已接收票据，正在识别") == 13


def test_activity_summary_and_receipt_link_use_complete_group_beyond_detail_limit(wb):
    receipt_id = wb.accept().receipt.id
    correlation_id = str(uuid4())
    store = AuditStore(wb.engine)
    store.append(
        action="RECEIPT_INGESTED",
        actor_type="system",
        actor_id=None,
        object_type="receipt",
        object_id=receipt_id,
        before_version=None,
        after_version=None,
        result="accepted",
        correlation_id=correlation_id,
    )
    for number in range(55):
        store.append(
            action=f"future.runtime.checkpoint.{number}",
            actor_type="system",
            actor_id=None,
            object_type="runtime_job",
            object_id=f"job-{number}",
            before_version=None,
            after_version=None,
            result=f"result-{number}",
            correlation_id=correlation_id,
        )

    activity = WorkbenchService(wb.engine, wb.root).activity()
    item = next(item for item in activity["items"] if item["detail_count"] == 56)
    assert item["label"] == "已接收票据"
    assert item["receipt_id"] == receipt_id
    assert item["details_truncated"]
    assert len(item["details"]) == 50
    assert all(detail["label"] == "其他处理记录" for detail in item["details"])


def test_activity_keeps_unknown_future_actions_visible(wb):
    receipt_id = wb.accept().receipt.id
    AuditStore(wb.engine).append(
        action="future.runtime.checkpoint",
        actor_type="system",
        actor_id=None,
        object_type="receipt",
        object_id=receipt_id,
        before_version=None,
        after_version=None,
        result="ok",
        correlation_id=str(uuid4()),
    )

    activity = WorkbenchService(wb.engine, wb.root).activity()
    assert activity["items"][0]["label"] == "其他处理记录"
    assert activity["items"][0]["details"] == [
        {"time": activity["items"][0]["time"], "label": "其他处理记录"}
    ]
    assert activity["items"][0]["receipt_id"] == receipt_id


def test_activity_does_not_claim_unknown_runtime_result_succeeded(wb):
    receipt_id = wb.accept().receipt.id
    AuditStore(wb.engine).append(
        action="RUNTIME_JOB_FINISHED",
        actor_type="system",
        actor_id=None,
        object_type="receipt",
        object_id=receipt_id,
        before_version=None,
        after_version=None,
        result="FAILED",
        correlation_id=str(uuid4()),
    )

    item = WorkbenchService(wb.engine, wb.root).activity()["items"][0]
    assert item["label"] == "其他处理记录"
    assert item["details"][0]["label"] == "自动处理状态已更新"
    assert item["receipt_id"] == receipt_id
