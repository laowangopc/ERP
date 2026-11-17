"""Serialized business association for the current confirmed revision."""

from dataclasses import dataclass
import json
import re
import uuid
from hashlib import sha256
import hmac

from pydantic import ValidationError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.domain.enums import ReceiptState
from finance_receipts.domain.schemas import ReceiptFields
from finance_receipts.persistence.models import LedgerEntry, Receipt, ReviewVersion
from finance_receipts.persistence.uow import begin_immediate, require_serialized


_PERIOD = re.compile(r"\A[0-9]{4}-(0[1-9]|1[0-2])\Z")
_DOCUMENT_KINDS = frozenset(ReceiptFields.model_fields["document_kind"].annotation.__args__)


class LedgerRejected(ValueError):
    pass


class LedgerConflict(RuntimeError):
    pass


@dataclass(frozen=True)
class LedgerRecord:
    id: str
    receipt_id: str
    confirmed_revision: int
    period: str
    document_kind: str
    total_fen: int
    currency: str


class LedgerService:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.audit = AuditStore(engine)

    def assign(
        self,
        receipt_id: str,
        *,
        period: str,
        document_kind: str,
        actor: str,
        correlation_id: str,
    ) -> LedgerRecord:
        normalized = _validated_request(
            receipt_id, period, document_kind, actor, correlation_id
        )
        with Session(self.engine, expire_on_commit=False) as session:
            begin_immediate(session)
            record, created = self._assign_current_confirmation(session, normalized)
            if created:
                session.commit()
            else:
                session.rollback()
            return record

    def reclassify(
        self,
        receipt_id: str,
        *,
        period: str,
        document_kind: str,
        expected_snapshot: str,
        actor: str,
        correlation_id: str,
    ) -> LedgerRecord:
        normalized = _validated_request(
            receipt_id, period, document_kind, actor, correlation_id
        )
        with Session(self.engine, expire_on_commit=False) as session:
            begin_immediate(session)
            record, changed = self._reclassify_current_confirmation(
                session, normalized, expected_snapshot
            )
            if changed:
                session.commit()
            else:
                session.rollback()
            return record

    def assign_in_session(
        self,
        session: Session,
        receipt_id: str,
        *,
        period: str,
        document_kind: str,
        actor: str,
        correlation_id: str,
    ) -> LedgerRecord:
        """Assign a confirmed receipt without owning the caller transaction."""
        require_serialized(session)
        normalized = _validated_request(
            receipt_id, period, document_kind, actor, correlation_id
        )
        record, _ = self._assign_current_confirmation(session, normalized)
        return record

    def reclassify_in_session(self, session: Session, receipt_id: str, *, period: str, document_kind: str, expected_snapshot: str, actor: str, correlation_id: str) -> LedgerRecord:
        """Explicit reassociation guarded by the complete prior association."""
        require_serialized(session)
        normalized = _validated_request(receipt_id, period, document_kind, actor, correlation_id)
        record, _ = self._reclassify_current_confirmation(
            session, normalized, expected_snapshot
        )
        return record

    def _assign_current_confirmation(
        self,
        session: Session,
        normalized: tuple[str, str, str, str, str],
    ) -> tuple[LedgerRecord, bool]:
        """Return the association and whether it was created; never end the transaction."""
        require_serialized(session)
        revision, fields = _current_confirmation(session, normalized[0])
        amounts = {"currency": fields.currency, "total_fen": fields.total_fen}
        entry = session.scalar(
            select(LedgerEntry).where(LedgerEntry.receipt_id == normalized[0])
        )
        if entry is not None and _entry_matches(
            entry, revision, normalized[1], normalized[2], amounts
        ):
            return _record(entry), False
        if entry is not None:
            raise LedgerConflict("existing association differs; use explicit reclassify")
        entry = LedgerEntry(
            id=str(uuid.uuid4()),
            receipt_id=normalized[0],
            confirmed_revision=revision,
            period=normalized[1],
            document_kind=normalized[2],
            amounts_json=amounts,
        )
        session.add(entry)
        session.flush()
        self.audit.append(
            action="ledger.assign",
            actor_type="human",
            actor_id=normalized[3],
            object_type="ledger_entry",
            object_id=entry.id,
            before_version=None,
            after_version=revision,
            result="success",
            correlation_id=normalized[4],
            session=session,
        )
        return _record(entry), True

    def _reclassify_current_confirmation(
        self,
        session: Session,
        normalized: tuple[str, str, str, str, str],
        expected_snapshot: str,
    ) -> tuple[LedgerRecord, bool]:
        """Reassociate without ending the caller's serialized transaction."""
        require_serialized(session)
        entry = session.scalar(
            select(LedgerEntry).where(LedgerEntry.receipt_id == normalized[0])
        )
        if (
            entry is None
            or not isinstance(expected_snapshot, str)
            or re.fullmatch(r"[a-f0-9]{64}", expected_snapshot) is None
            or not hmac.compare_digest(association_snapshot(entry), expected_snapshot)
        ):
            raise LedgerConflict("prior association is stale")
        revision, fields = _current_confirmation(session, normalized[0])
        if entry.confirmed_revision > revision:
            raise LedgerConflict("ledger revision is newer than confirmation")
        amounts = {"currency": fields.currency, "total_fen": fields.total_fen}
        if _entry_matches(entry, revision, normalized[1], normalized[2], amounts):
            return _record(entry), False
        before_revision = entry.confirmed_revision
        entry.confirmed_revision = revision
        entry.period = normalized[1]
        entry.document_kind = normalized[2]
        entry.amounts_json = amounts
        session.flush()
        self.audit.append(
            action="ledger.reclassify",
            actor_type="human",
            actor_id=normalized[3],
            object_type="ledger_entry",
            object_id=entry.id,
            before_version=before_revision,
            after_version=revision,
            result="success",
            correlation_id=normalized[4],
            session=session,
        )
        return _record(entry), True


def validate_period(value: str) -> str:
    if not isinstance(value, str) or _PERIOD.fullmatch(value) is None:
        raise ValueError("period must use canonical YYYY-MM form")
    return value


def association_snapshot(entry: LedgerEntry | None) -> str:
    if entry is None:
        return ""
    return sha256(json.dumps([entry.id, entry.confirmed_revision, entry.period, entry.document_kind], separators=(",", ":")).encode()).hexdigest()


def _validated_request(
    receipt_id: str,
    period: str,
    document_kind: str,
    actor: str,
    correlation_id: str,
) -> tuple[str, str, str, str, str]:
    return (
        _canonical_uuid(receipt_id, "receipt id"),
        validate_period(period),
        validate_document_kind(document_kind),
        validate_actor(actor),
        _canonical_uuid(correlation_id, "correlation id"),
    )


def _current_confirmation(
    session: Session, receipt_id: str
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
        raise LedgerRejected("receipt has no current confirmed revision")
    try:
        fields = (
            ReceiptFields.model_validate_json(latest.fields_json, strict=True)
            if isinstance(latest.fields_json, str)
            else ReceiptFields.model_validate(latest.fields_json, strict=True)
        )
    except (TypeError, ValueError, ValidationError) as exc:
        raise LedgerRejected("current confirmed fields are invalid") from exc
    return latest.revision, fields


def _entry_matches(
    entry: LedgerEntry,
    revision: int,
    period: str,
    document_kind: str,
    amounts: dict[str, object],
) -> bool:
    stored = json.loads(entry.amounts_json) if isinstance(entry.amounts_json, str) else entry.amounts_json
    return (
        entry.confirmed_revision == revision
        and entry.period == period
        and entry.document_kind == document_kind
        and stored == amounts
    )


def _record(entry: LedgerEntry) -> LedgerRecord:
    amounts = json.loads(entry.amounts_json) if isinstance(entry.amounts_json, str) else entry.amounts_json
    return LedgerRecord(
        id=entry.id,
        receipt_id=entry.receipt_id,
        confirmed_revision=entry.confirmed_revision,
        period=entry.period,
        document_kind=entry.document_kind,
        total_fen=int(amounts["total_fen"]),
        currency=str(amounts["currency"]),
    )


def _canonical_uuid(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be text")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"{label} must be a canonical UUID") from exc
    if str(parsed) != value:
        raise ValueError(f"{label} must be a canonical UUID")
    return value


def validate_actor(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 64
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise ValueError("actor must be canonical non-empty text")
    return value


def validate_document_kind(value: str) -> str:
    if not isinstance(value, str) or value not in _DOCUMENT_KINDS:
        raise ValueError("document kind is not approved")
    return value
