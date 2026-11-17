"""Human review operations with serialized optimistic concurrency."""

from dataclasses import dataclass
from datetime import datetime, timezone
import uuid

from pydantic import ValidationError
from sqlalchemy import func, literal_column, select, update
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.domain.enums import ReceiptState
from finance_receipts.domain.schemas import ReceiptDraftFields, ReceiptFields
from finance_receipts.persistence.models import FieldCandidate, Receipt, ReviewVersion, Job
from finance_receipts.domain.state_machine import require_transition
from finance_receipts.persistence.uow import require_serialized
from finance_receipts.review.validation import CRITICAL_FIELDS


_INVOICE_KINDS = frozenset({"ordinary_invoice", "special_invoice_candidate"})


class ReviewNotFound(LookupError):
    pass


class ReviewDataError(ValueError):
    pass


class ConfirmationRejected(ValueError):
    def __init__(self, reasons: tuple[str, ...]) -> None:
        super().__init__("receipt fields are not ready for confirmation")
        self.reasons = reasons


class VersionConflict(RuntimeError):
    def __init__(self, receipt_id: str) -> None:
        super().__init__("receipt version conflict")
        self.receipt_id = receipt_id


@dataclass(frozen=True)
class ReviewDocument:
    receipt_id: str
    row_version: int
    state: ReceiptState
    fields: ReceiptDraftFields


def load_review_document(session: Session, receipt_id: str) -> ReviewDocument:
    receipt = session.get(Receipt, receipt_id)
    if receipt is None:
        raise ReviewNotFound(receipt_id)
    try:
        state = ReceiptState(receipt.state)
    except ValueError as exc:
        raise ReviewDataError("receipt has an unknown state") from exc
    if state not in {ReceiptState.REVIEW_REQUIRED, ReceiptState.CONFIRMED}:
        raise ReviewDataError("receipt is not available for human review")

    latest_revision = session.scalar(
        select(ReviewVersion)
        .where(ReviewVersion.receipt_id == receipt_id)
        .order_by(ReviewVersion.revision.desc())
        .limit(1)
    )
    if state is ReceiptState.CONFIRMED:
        if latest_revision is None or latest_revision.decision != state.value:
            raise ReviewDataError("confirmed receipt has no confirmed revision")
        raw_fields = latest_revision.fields_json
    elif (
        latest_revision is not None
        and latest_revision.decision == ReceiptState.REVIEW_REQUIRED.value
    ):
        raw_fields = latest_revision.fields_json
    else:
        candidate = session.scalar(
            select(FieldCandidate)
            .where(FieldCandidate.receipt_id == receipt_id)
            .order_by(literal_column("field_candidates.rowid").desc())
            .limit(1)
        )
        if candidate is None:
            raise ReviewDataError("receipt has no review candidate")
        raw_fields = candidate.fields_json

    try:
        fields = (
            ReceiptDraftFields.model_validate_json(raw_fields, strict=True)
            if isinstance(raw_fields, str)
            else ReceiptDraftFields.model_validate(raw_fields, strict=True)
        )
    except (TypeError, ValueError, ValidationError) as exc:
        raise ReviewDataError("receipt fields are invalid") from exc
    return ReviewDocument(receipt.id, receipt.row_version, state, fields)


def confirmation_missing_fields(
    fields: ReceiptDraftFields | ReceiptFields,
) -> tuple[str, ...]:
    missing = [
        field for field in sorted(CRITICAL_FIELDS) if getattr(fields, field) is None
    ]
    if not fields.issuer_name or not fields.issuer_name.strip():
        missing.append("issuer_name")
    if fields.document_kind in _INVOICE_KINDS:
        if not fields.invoice_number or not fields.invoice_number.strip():
            missing.append("invoice_number")
        if fields.tax_fen is None:
            missing.append("tax_fen")
    return tuple(missing)


def confirmation_errors(fields: ReceiptFields) -> tuple[str, ...]:
    errors: list[str] = []
    for field in confirmation_missing_fields(fields):
        kind = "critical" if field in CRITICAL_FIELDS else "applicable"
        errors.append(f"{kind}_field_missing:{field}")
    if (
        fields.subtotal_fen is not None
        and fields.tax_fen is not None
        and fields.subtotal_fen + fields.tax_fen != fields.total_fen
    ):
        errors.append("money_total_mismatch")
    if fields.document_kind == "other":
        errors.append("document_kind_other")
    return tuple(errors)


def confirm_receipt(
    session: Session,
    receipt_id: str,
    submitted_row_version: int,
    fields: ReceiptDraftFields | ReceiptFields,
    actor: str,
    correlation_id: str | None = None,
) -> int:
    require_serialized(session)
    try:
        fields = ReceiptFields.model_validate(fields.model_dump(mode="python"), strict=True)
    except ValidationError as exc:
        raise ConfirmationRejected(("invalid_confirmed_fields",)) from exc
    reasons = confirmation_errors(fields)
    if reasons:
        raise ConfirmationRejected(reasons)
    updated = session.execute(
        update(Receipt)
        .where(
            Receipt.id == receipt_id,
            Receipt.row_version == submitted_row_version,
            Receipt.state == ReceiptState.REVIEW_REQUIRED.value,
        )
        .values(
            row_version=Receipt.row_version + 1,
            state=ReceiptState.CONFIRMED.value,
        )
    )
    if updated.rowcount != 1:
        raise VersionConflict(receipt_id)
    revision = _next_revision(session, receipt_id)
    session.add(
        ReviewVersion(
            id=str(uuid.uuid4()),
            receipt_id=receipt_id,
            revision=revision,
            fields_json=fields.model_dump(mode="json"),
            decision=ReceiptState.CONFIRMED.value,
            reviewed_at=datetime.now(timezone.utc),
            reviewer_id=actor,
        )
    )
    session.flush()
    AuditStore(session.get_bind()).append(
        action="review.confirm",
        actor_type="human",
        actor_id=actor,
        object_type="receipt",
        object_id=receipt_id,
        before_version=submitted_row_version,
        after_version=submitted_row_version + 1,
        result="success",
        correlation_id=correlation_id or str(uuid.uuid4()),
        session=session,
    )
    return revision


def append_review_edit(
    session: Session,
    receipt_id: str,
    submitted_row_version: int,
    fields: ReceiptDraftFields | ReceiptFields,
    actor: str,
    correlation_id: str | None = None,
) -> int:
    require_serialized(session)
    updated = session.execute(
        update(Receipt)
        .where(
            Receipt.id == receipt_id,
            Receipt.row_version == submitted_row_version,
            Receipt.state.in_(
                {
                    ReceiptState.CONFIRMED.value,
                    ReceiptState.REVIEW_REQUIRED.value,
                }
            ),
        )
        .values(
            row_version=Receipt.row_version + 1,
            state=ReceiptState.REVIEW_REQUIRED.value,
        )
    )
    if updated.rowcount != 1:
        raise VersionConflict(receipt_id)
    revision = _next_revision(session, receipt_id)
    session.add(
        ReviewVersion(
            id=str(uuid.uuid4()),
            receipt_id=receipt_id,
            revision=revision,
            fields_json=fields.model_dump(mode="json"),
            decision=ReceiptState.REVIEW_REQUIRED.value,
            reviewed_at=datetime.now(timezone.utc),
            reviewer_id=actor,
        )
    )
    session.flush()
    AuditStore(session.get_bind()).append(
        action="review.edit",
        actor_type="human",
        actor_id=actor,
        object_type="receipt",
        object_id=receipt_id,
        before_version=submitted_row_version,
        after_version=submitted_row_version + 1,
        result="success",
        correlation_id=correlation_id or str(uuid.uuid4()),
        session=session,
    )
    return revision


def _next_revision(session: Session, receipt_id: str) -> int:
    latest = session.scalar(
        select(func.coalesce(func.max(ReviewVersion.revision), 0)).where(
            ReviewVersion.receipt_id == receipt_id
        )
    )
    return int(latest or 0) + 1


def start_manual_review(session: Session, receipt_id: str, row_version: int, actor: str) -> None:
    """Create only a nullable draft and supersede unclaimed work atomically."""
    require_serialized(session)
    receipt = session.get(Receipt, receipt_id)
    if receipt is None:
        raise ReviewNotFound(receipt_id)
    if receipt.row_version != row_version:
        raise VersionConflict(receipt_id)
    state = ReceiptState(receipt.state)
    if state not in {ReceiptState.EVIDENCE_STORED, ReceiptState.OCR_PENDING, ReceiptState.OCR_FAILED_REVIEW, ReceiptState.MANUAL_ONLY}:
        raise ReviewDataError("manual transition unavailable")
    jobs = session.scalars(select(Job).where(Job.idempotency_key.startswith(receipt_id + ":"))).all()
    # Even an expired RUNNING lease may represent an unknown paid operation.
    if any(job.status == "RUNNING" or job.lease_owner is not None for job in jobs):
        raise VersionConflict(receipt_id)
    correlation = str(uuid.uuid4())
    audit = AuditStore(session.get_bind())
    for job in jobs:
        if job.status in {"PENDING", "RETRY"}:
            job.status = "SUPERSEDED_MANUAL"
            job.next_run_at = None
            job.lease_until = None
            audit.append(action="job.superseded_manual", actor_type="human", actor_id=actor, object_type="job", object_id=job.id, before_version=None, after_version=None, result="success", correlation_id=correlation, session=session)
    targets = []
    if state == ReceiptState.EVIDENCE_STORED:
        targets.append(ReceiptState.OCR_PENDING)
    if state != ReceiptState.MANUAL_ONLY:
        targets.append(ReceiptState.MANUAL_ONLY)
    targets.append(ReceiptState.REVIEW_REQUIRED)
    for target in targets:
        require_transition(state,target)
        state = target
    receipt.state = state.value
    receipt.row_version += 1
    session.add(FieldCandidate(id=str(uuid.uuid4()),receipt_id=receipt_id,schema_version="receipt-fields/v1",fields_json=ReceiptDraftFields().model_dump(mode="json"),confidence_json={"schema_version":"receipt-review-metadata/v1","field_confidence":{},"classification":None,"validation_errors":[]},source_attempt_id=None))
    session.flush()
    audit.append(action="review.manual",actor_type="human",actor_id=actor,object_type="receipt",object_id=receipt_id,before_version=row_version,after_version=receipt.row_version,result="success",correlation_id=correlation,session=session)
