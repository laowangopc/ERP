"""Human-confirmed invoice correction relations.

This module records the relationship between an original invoice and a
red-letter/void invoice.  It intentionally does not decide tax validity,
accounting treatment, or whether an issuer accepted the correction.
"""

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
import json
import uuid

from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.domain.enums import ReceiptState
from finance_receipts.domain.schemas import ReceiptFields
from finance_receipts.persistence.models import (
    Receipt,
    ReceiptAdjustment,
    ReviewVersion,
)
from finance_receipts.persistence.uow import require_serialized


RELATION_TYPES = frozenset({"RED_LETTER", "VOID"})
RELATION_LABELS = {"RED_LETTER": "红字/红冲发票", "VOID": "作废发票"}
_INVOICE_KINDS = frozenset({"ordinary_invoice", "special_invoice_candidate"})


class AdjustmentNotFound(LookupError):
    pass


class AdjustmentRejected(ValueError):
    pass


class AdjustmentConflict(RuntimeError):
    pass


@dataclass(frozen=True)
class ReceiptAdjustmentRecord:
    id: str
    original_receipt_id: str
    adjustment_receipt_id: str
    relation_type: str
    relation_label: str
    reason: str
    effective_on: str
    original_revision: int
    adjustment_revision: int
    original_fields: dict[str, object]
    adjustment_fields: dict[str, object]
    created_at: datetime
    actor_id: str
    correlation_id: str
    stale: bool

    def manifest_dict(self) -> dict[str, object]:
        value = asdict(self)
        value["created_at"] = self.created_at.isoformat().replace("+00:00", "Z")
        return value


def add_receipt_adjustment(
    session: Session,
    *,
    original_receipt_id: str,
    adjustment_receipt_id: str,
    relation_type: str,
    reason: str,
    effective_on: str,
    actor_id: str,
    correlation_id: str,
) -> ReceiptAdjustmentRecord:
    """Create an immutable relation from two currently confirmed invoices."""

    require_serialized(session)
    original_id = _canonical_uuid(original_receipt_id, "original receipt id")
    adjustment_id = _canonical_uuid(adjustment_receipt_id, "adjustment receipt id")
    if original_id == adjustment_id:
        raise AdjustmentRejected("original and adjustment receipts must differ")
    if relation_type not in RELATION_TYPES:
        raise AdjustmentRejected("relation type is not approved")
    normalized_reason = _bounded_text(reason, "reason", 500)
    normalized_date = _date_text(effective_on)
    normalized_actor = _bounded_text(actor_id, "actor id", 64)
    normalized_correlation = _canonical_uuid(correlation_id, "correlation id")

    original = _confirmed_snapshot(session, original_id, "original")
    adjustment = _confirmed_snapshot(session, adjustment_id, "adjustment")
    if _identity(original[1]) != _identity(adjustment[1]):
        raise AdjustmentRejected(
            "original and adjustment invoices must have the same issuer"
        )
    existing = session.scalar(
        select(ReceiptAdjustment).where(
            ReceiptAdjustment.original_receipt_id == original_id,
            ReceiptAdjustment.adjustment_receipt_id == adjustment_id,
            ReceiptAdjustment.relation_type == relation_type,
        )
    )
    if existing is not None:
        raise AdjustmentConflict("this invoice relation already exists")
    if _would_cycle(session, original_id, adjustment_id):
        raise AdjustmentRejected("invoice correction relation would create a cycle")

    row = ReceiptAdjustment(
        id=str(uuid.uuid4()),
        original_receipt_id=original_id,
        adjustment_receipt_id=adjustment_id,
        relation_type=relation_type,
        reason=normalized_reason,
        effective_on=normalized_date,
        original_revision=original[0],
        adjustment_revision=adjustment[0],
        original_fields_json=original[1].model_dump(mode="json"),
        adjustment_fields_json=adjustment[1].model_dump(mode="json"),
        created_at=datetime.now(timezone.utc),
        actor_id=normalized_actor,
        correlation_id=normalized_correlation,
    )
    session.add(row)
    session.flush()
    AuditStore(session.get_bind()).append(
        action="receipt.adjustment.link",
        actor_type="human",
        actor_id=normalized_actor,
        object_type="receipt_adjustment",
        object_id=row.id,
        before_version=None,
        after_version=1,
        result="success",
        correlation_id=normalized_correlation,
        session=session,
    )
    return _record(row, stale=False)


def list_receipt_adjustments(
    session: Session, receipt_id: str
) -> tuple[ReceiptAdjustmentRecord, ...]:
    normalized = _canonical_uuid(receipt_id, "receipt id")
    rows = session.scalars(
        select(ReceiptAdjustment)
        .where(
            or_(
                ReceiptAdjustment.original_receipt_id == normalized,
                ReceiptAdjustment.adjustment_receipt_id == normalized,
            )
        )
        .order_by(ReceiptAdjustment.created_at, ReceiptAdjustment.id)
    ).all()
    return tuple(
        _record(row, stale=_relation_is_stale(session, row)) for row in rows
    )


def adjustment_manifest_for_receipts(
    session: Session, receipt_ids: set[str]
) -> tuple[dict[str, object], ...]:
    """Return canonical, auditable relation projections touching package items."""

    normalized = {_canonical_uuid(value, "receipt id") for value in receipt_ids}
    if not normalized:
        return ()
    rows = session.scalars(
        select(ReceiptAdjustment)
        .where(
            or_(
                ReceiptAdjustment.original_receipt_id.in_(normalized),
                ReceiptAdjustment.adjustment_receipt_id.in_(normalized),
            )
        )
        .order_by(ReceiptAdjustment.created_at, ReceiptAdjustment.id)
    ).all()
    return tuple(
        _record(row, stale=_relation_is_stale(session, row)).manifest_dict()
        for row in rows
    )


def _confirmed_snapshot(
    session: Session, receipt_id: str, label: str
) -> tuple[int, ReceiptFields]:
    receipt = session.get(Receipt, receipt_id)
    latest = session.scalar(
        select(ReviewVersion)
        .where(ReviewVersion.receipt_id == receipt_id)
        .order_by(ReviewVersion.revision.desc())
        .limit(1)
    )
    if (
        receipt is None
        or receipt.state != ReceiptState.CONFIRMED.value
        or latest is None
        or latest.decision != ReceiptState.CONFIRMED.value
    ):
        raise AdjustmentRejected(f"{label} receipt must be confirmed first")
    try:
        fields = ReceiptFields.model_validate_json(latest.fields_json, strict=True)
    except (TypeError, ValueError, ValidationError) as exc:
        raise AdjustmentRejected(f"{label} receipt fields are invalid") from exc
    if fields.document_kind not in _INVOICE_KINDS:
        raise AdjustmentRejected(f"{label} receipt is not an invoice")
    if not fields.issuer_name or not fields.issuer_name.strip():
        raise AdjustmentRejected(f"{label} invoice issuer is missing")
    if not fields.invoice_number or not fields.invoice_number.strip():
        raise AdjustmentRejected(f"{label} invoice number is missing")
    return latest.revision, fields


def _relation_is_stale(session: Session, row: ReceiptAdjustment) -> bool:
    try:
        original = _confirmed_snapshot(session, row.original_receipt_id, "original")
        adjustment = _confirmed_snapshot(
            session, row.adjustment_receipt_id, "adjustment"
        )
    except AdjustmentRejected:
        return True
    return (
        original[0] != row.original_revision
        or adjustment[0] != row.adjustment_revision
        or _canonical_fields(original[1].model_dump(mode="json"))
        != _canonical_json(row.original_fields_json)
        or _canonical_fields(adjustment[1].model_dump(mode="json"))
        != _canonical_json(row.adjustment_fields_json)
    )


def _record(row: ReceiptAdjustment, *, stale: bool) -> ReceiptAdjustmentRecord:
    try:
        original_fields = (
            json.loads(row.original_fields_json)
            if isinstance(row.original_fields_json, str)
            else row.original_fields_json
        )
        adjustment_fields = (
            json.loads(row.adjustment_fields_json)
            if isinstance(row.adjustment_fields_json, str)
            else row.adjustment_fields_json
        )
    except (TypeError, ValueError) as exc:
        raise AdjustmentRejected("stored adjustment evidence is invalid") from exc
    return ReceiptAdjustmentRecord(
        id=row.id,
        original_receipt_id=row.original_receipt_id,
        adjustment_receipt_id=row.adjustment_receipt_id,
        relation_type=row.relation_type,
        relation_label=RELATION_LABELS[row.relation_type],
        reason=row.reason,
        effective_on=row.effective_on,
        original_revision=row.original_revision,
        adjustment_revision=row.adjustment_revision,
        original_fields=original_fields,
        adjustment_fields=adjustment_fields,
        created_at=row.created_at,
        actor_id=row.actor_id,
        correlation_id=row.correlation_id,
        stale=stale,
    )


def _would_cycle(session: Session, original_id: str, adjustment_id: str) -> bool:
    rows = session.execute(
        select(
            ReceiptAdjustment.original_receipt_id,
            ReceiptAdjustment.adjustment_receipt_id,
        )
    ).all()
    edges: dict[str, set[str]] = {}
    for source, target in rows:
        edges.setdefault(source, set()).add(target)
    pending = [adjustment_id]
    visited: set[str] = set()
    while pending:
        current = pending.pop()
        if current == original_id:
            return True
        if current in visited:
            continue
        visited.add(current)
        pending.extend(edges.get(current, ()))
    return False


def _identity(fields: ReceiptFields) -> str:
    return (fields.issuer_name or "").strip().casefold()


def _canonical_fields(fields: dict[str, object]) -> str:
    return json.dumps(fields, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _canonical_json(value: str | dict[str, object]) -> str:
    parsed = json.loads(value) if isinstance(value, str) else value
    if not isinstance(parsed, dict):
        raise AdjustmentRejected("stored adjustment evidence is not an object")
    return _canonical_fields(parsed)


def _canonical_uuid(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise AdjustmentRejected(f"{label} must be a UUID")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise AdjustmentRejected(f"{label} must be a UUID") from exc
    if str(parsed) != value:
        raise AdjustmentRejected(f"{label} must be a canonical UUID")
    return value


def _bounded_text(value: str, label: str, limit: int) -> str:
    if (
        not isinstance(value, str)
        or value != value.strip()
        or not value
        or len(value) > limit
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise AdjustmentRejected(f"{label} is invalid")
    return value


def _date_text(value: str) -> str:
    if not isinstance(value, str):
        raise AdjustmentRejected("effective date is invalid")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise AdjustmentRejected("effective date is invalid") from exc
    normalized = parsed.isoformat()
    if normalized != value:
        raise AdjustmentRejected("effective date is not canonical")
    return normalized
