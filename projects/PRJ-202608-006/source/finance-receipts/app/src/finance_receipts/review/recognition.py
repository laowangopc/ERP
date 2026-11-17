"""A human may explicitly submit an unattempted receipt, never replay a paid call."""
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.domain.enums import ReceiptState
from finance_receipts.domain.state_machine import require_transition
from finance_receipts.persistence.models import (
    Receipt, Job, OcrAttempt, ProviderCheckpoint, FieldCandidate, ReviewVersion, LedgerEntry,
)
from finance_receipts.persistence.uow import require_serialized
from finance_receipts.review.service import ReviewNotFound, ReviewDataError, VersionConflict


def recognition_available(session: Session, receipt: Receipt) -> bool:
    if receipt.state != ReceiptState.MANUAL_ONLY.value:
        return False
    for model in (OcrAttempt, ProviderCheckpoint, FieldCandidate, ReviewVersion, LedgerEntry):
        if session.scalar(select(model).where(model.receipt_id == receipt.id).limit(1)) is not None:
            return False
    jobs = session.scalars(select(Job).where(Job.idempotency_key.startswith(receipt.id + ':'))).all()
    return len(jobs) == 1 and all((
        jobs[0].operation == 'OCR',
        jobs[0].idempotency_key == f'{receipt.id}:OCR:v1:default',
        jobs[0].status == 'MANUAL',
        jobs[0].lease_owner is None,
        jobs[0].lease_until is None,
    ))


def request_cloud_recognition(session: Session, receipt_id: str, row_version: int, actor: str) -> None:
    require_serialized(session)
    if str(UUID(receipt_id)) != receipt_id or type(row_version) is not int or row_version < 1:
        raise ValueError('invalid recognition request')
    receipt = session.get(Receipt, receipt_id)
    if receipt is None:
        raise ReviewNotFound(receipt_id)
    if receipt.row_version != row_version:
        raise VersionConflict(receipt_id)
    if not recognition_available(session, receipt):
        raise ReviewDataError('only an unattempted manual receipt may be submitted')
    job = session.scalar(select(Job).where(Job.idempotency_key == f'{receipt_id}:OCR:v1:default'))
    require_transition(ReceiptState(receipt.state), ReceiptState.OCR_PENDING)
    receipt.state = ReceiptState.OCR_PENDING.value
    receipt.row_version += 1
    job.status = 'PENDING'
    job.attempt = 0
    job.next_run_at = datetime.now(timezone.utc)
    job.lease_owner = job.lease_until = None
    job.lease_token = str(uuid4())
    AuditStore(session.get_bind()).append(
        action='OCR_REQUESTED', actor_type='human', actor_id=actor,
        object_type='receipt', object_id=receipt_id, before_version=row_version,
        after_version=receipt.row_version, result='success', correlation_id=str(uuid4()), session=session,
    )
