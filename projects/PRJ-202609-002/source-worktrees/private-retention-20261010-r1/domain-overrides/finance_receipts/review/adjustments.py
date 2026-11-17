"""Human-confirmed invoice correction relations.

This module records the relationship between an original invoice and a
red-letter/void invoice.  It intentionally does not decide tax validity,
accounting treatment, or whether an issuer accepted the correction.
"""

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
import json
import uuid
from hashlib import sha256
from pathlib import Path, PurePosixPath

from pydantic import ValidationError
from sqlalchemy import or_, select, inspect, text
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.domain.enums import ReceiptState
from finance_receipts.domain.schemas import ReceiptFields
from finance_receipts.persistence.models import (
    Receipt,
    ReceiptAdjustment,
    ReviewVersion,
    ReceiptAdjustmentReview,
    validate_controlled_relative_path,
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


def _review_record(row):
    snapshot = json.loads(row.snapshot_json) if isinstance(row.snapshot_json, str) else row.snapshot_json
    return {'id': row.id, 'sequence': row.sequence, 'previous_id': row.previous_id,
        'request_id': row.request_id, 'request_sha256': row.request_sha256,
        'basis_fingerprint': row.basis_fingerprint, 'snapshot': snapshot,
        'created_at': row.created_at.isoformat(timespec='microseconds').replace('+00:00', 'Z'),
        'actor_id': row.actor_id, 'note': row.note}


def _review_rows(session, relation_id, basis):
    # A legacy database has no re-review table until the first authorized write.
    # An absent optional history is distinct from an unreadable relation table.
    if not inspect(session.connection()).has_table(ReceiptAdjustmentReview.__tablename__):
        return []
    bounds = session.execute(text('SELECT count(*) AS count, '
        'COALESCE(sum(length(CAST(snapshot_json AS BLOB))),0) AS bytes, '
        'COALESCE(max(length(CAST(snapshot_json AS BLOB))),0) AS largest '
        'FROM receipt_adjustment_reviews WHERE relation_id=:relation'), {'relation': relation_id}).mappings().one()
    if bounds['count'] > 100 or bounds['bytes'] > 8*1024*1024 or bounds['largest'] > 500000:
        raise AdjustmentRejected('更正重核历史超过核对范围，请保留资料并联系维护人员。')
    rows = session.scalars(select(ReceiptAdjustmentReview)
        .where(ReceiptAdjustmentReview.relation_id == relation_id)
        .order_by(ReceiptAdjustmentReview.sequence).limit(101)).all()
    if len(rows) > 100:
        raise AdjustmentRejected('更正重核历史过多，请保留资料并联系维护人员分包核对。')
    previous, requests, total = None, set(), 0
    for sequence, row in enumerate(rows, 1):
        _canonical_uuid(row.id, 'review id')
        _canonical_uuid(row.request_id, 'request id')
        if row.sequence != sequence or row.previous_id != previous:
            raise AdjustmentRejected('更正重核历史不完整，请先检查记录。')
        _bounded_text(row.actor_id, 'review actor', 64)
        _bounded_text(row.note, 'review note', 1000)
        record = _review_record(row)
        snapshot = record['snapshot']
        total += len(_canonical_fields(record).encode('utf-8'))
        if (len(row.note) < 8 or row.request_id in requests or total > 8*1024*1024
                or not isinstance(snapshot, dict) or set(snapshot) != {'schema','relation','receipts'}
                or snapshot['schema'] != 'receipt-correction-review-basis/1'
                or snapshot['relation'] != basis['relation']
                or not isinstance(snapshot['receipts'], list) or len(snapshot['receipts']) != 2
                or [node['id'] for node in snapshot['receipts']] != [node['id'] for node in basis['receipts']]
                or len(_canonical_fields(snapshot)) > 500000
                or sha256(_canonical_fields(snapshot).encode('utf-8')).hexdigest() != row.basis_fingerprint):
            raise AdjustmentRejected('更正重核依据无法核对，请保留记录并检查。')
        for node in snapshot['receipts']:
            current = next(item for item in basis['receipts'] if item['id'] == node['id'])
            if (set(node) != set(current) or type(node['row_version']) is not int
                    or not 0 < node['row_version'] <= current['row_version']
                    or type(node['review_revision']) is not int or node['review_revision'] < 1
                    or any(node[k] != current[k] for k in ('sha256','byte_size','evidence_path'))):
                raise AdjustmentRejected('历史重核原件依据不完整，请检查记录。')
            native = session.get(ReviewVersion, _canonical_uuid(node['review_id'], 'native review id'))
            if (native is None or native.receipt_id != node['id'] or native.revision != node['review_revision']
                    or native.decision != 'CONFIRMED'
                    or native.reviewed_at.isoformat(timespec='microseconds').replace('+00:00','Z') != node['reviewed_at']
                    or native.reviewer_id != node['reviewer_id']
                    or json.loads(_canonical_json(native.fields_json)) != node['fields']):
                raise AdjustmentRejected('历史重核缺少票据确认依据，请检查记录。')
        request = {'relation_id': relation_id, 'request_id': row.request_id, 'expected_sequence': sequence-1,
            'basis_fingerprint': row.basis_fingerprint, 'actor_id': row.actor_id, 'note': row.note}
        if sha256(_canonical_fields(request).encode('utf-8')).hexdigest() != row.request_sha256:
            raise AdjustmentRejected('历史重核请求依据无法核对，请检查记录。')
        requests.add(row.request_id)
        previous = row.id
    return rows


def _review_original(data_root, receipt):
    relative = validate_controlled_relative_path(receipt.evidence_path)
    root = Path(data_root).absolute()
    path = root.joinpath(*PurePosixPath(relative).parts)
    for parent in (path, *path.parents):
        info = parent.lstat()
        if parent.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise AdjustmentRejected('原件位置已变化，请停止重核并检查原件。')
    if (type(receipt.byte_size) is not int or not 0 < receipt.byte_size <= 32*1024*1024
            or not isinstance(receipt.sha256, str) or len(receipt.sha256) != 64
            or any(value not in '0123456789abcdef' for value in receipt.sha256)):
        raise AdjustmentRejected('原件信息无法核对，请检查原票及更正票。')
    initial = path.stat()
    if not path.is_file() or initial.st_nlink != 1 or initial.st_size != receipt.byte_size:
        raise AdjustmentRejected('原件大小或文件类型已变化，请检查原票及更正票。')
    digest = sha256()
    size = 0
    with path.open('rb') as stream:
        while chunk := stream.read(1024*1024):
            size += len(chunk)
            if size > receipt.byte_size:
                raise AdjustmentRejected('原件读取时发生变化，请重新检查。')
            digest.update(chunk)
    final = path.stat()
    if (size != receipt.byte_size or digest.hexdigest() != receipt.sha256
            or (initial.st_dev, initial.st_ino, initial.st_size, initial.st_mtime_ns) !=
               (final.st_dev, final.st_ino, final.st_size, final.st_mtime_ns)):
        raise AdjustmentRejected('原件内容已变化，请检查原票及更正票。')


def _current_review_basis(session, relation, data_root):
    from finance_receipts.review.service import confirmation_errors
    original = _record(relation, stale=False).manifest_dict()
    original.pop('stale')
    original.pop('relation_label')
    original['created_at'] = relation.created_at.isoformat(timespec='microseconds').replace('+00:00', 'Z')
    for field in ('id', 'original_receipt_id', 'adjustment_receipt_id', 'correlation_id'):
        _canonical_uuid(original[field], field)
    _bounded_text(original['reason'], 'reason', 500)
    _bounded_text(original['actor_id'], 'actor', 64)
    _date_text(original['effective_on'])
    if original['relation_type'] not in RELATION_TYPES or original['original_receipt_id'] == original['adjustment_receipt_id']:
        raise AdjustmentRejected('更正关系无法核对，请先检查原记录。')
    for label in ('original', 'adjustment'):
        if type(original[label+'_revision']) is not int or original[label+'_revision'] < 1:
            raise AdjustmentRejected('更正关系确认版本无法核对。')
        fields = ReceiptFields.model_validate_json(_canonical_fields(original[label+'_fields']), strict=True)
        if confirmation_errors(fields) or fields.document_kind not in _INVOICE_KINDS:
            raise AdjustmentRejected('原更正关系保存的确认字段无法核对。')
        original[label+'_fields'] = fields.model_dump(mode='json')
        identifier = getattr(relation, label+'_receipt_id')
        initial = session.scalar(select(ReviewVersion).where(ReviewVersion.receipt_id == identifier,
            ReviewVersion.revision == original[label+'_revision']))
        if (initial is None or initial.decision != 'CONFIRMED'
                or json.loads(_canonical_json(initial.fields_json)) != original[label+'_fields']):
            raise AdjustmentRejected('原更正关系缺少对应票据确认依据，请检查原记录。')
    nodes, total = [], 0
    for identifier in sorted((relation.original_receipt_id, relation.adjustment_receipt_id)):
        receipt = session.get(Receipt, identifier)
        revision, fields = _confirmed_snapshot(session, identifier, 'current')
        if confirmation_errors(fields):
            raise AdjustmentRejected('当前票据确认字段不完整，请先逐张核对。')
        review = session.scalar(select(ReviewVersion).where(ReviewVersion.receipt_id == identifier)
            .order_by(ReviewVersion.revision.desc()).limit(1))
        if len(_canonical_fields(fields.model_dump(mode='json'))) > 100000:
            raise AdjustmentRejected('更正字段超过核对范围，请联系维护人员。')
        total += receipt.byte_size
        if total > 64*1024*1024:
            raise AdjustmentRejected('更正原件超过核对范围，请保留原件并联系维护人员。')
        _review_original(data_root, receipt)
        _bounded_text(review.reviewer_id, 'reviewer', 64)
        _canonical_uuid(review.id, 'native review id')
        nodes.append({'id': receipt.id, 'row_version': receipt.row_version, 'sha256': receipt.sha256,
            'byte_size': receipt.byte_size, 'evidence_path': receipt.evidence_path,
            'review_id': review.id, 'review_revision': revision,
            'reviewed_at': review.reviewed_at.isoformat(timespec='microseconds').replace('+00:00', 'Z'),
            'reviewer_id': review.reviewer_id, 'fields': fields.model_dump(mode='json')})
    if _identity(fields) != _identity(_confirmed_snapshot(session, nodes[0]['id'], 'current')[1]):
        raise AdjustmentRejected('原票与更正票开票方不一致，请先核对。')
    basis = {'schema': 'receipt-correction-review-basis/1', 'relation': original, 'receipts': nodes}
    if len(_canonical_fields(basis).encode('utf-8')) > 500000:
        raise AdjustmentRejected('本次更正重核依据超过核对范围，请保留原件并联系维护人员。')
    return basis


def preview_receipt_adjustment_review(session, relation_id, data_root):
    relation_id = _canonical_uuid(relation_id, 'relation id')
    relation = session.get(ReceiptAdjustment, relation_id)
    if relation is None:
        raise AdjustmentNotFound(relation_id)
    basis = _current_review_basis(session, relation, data_root)
    fingerprint = sha256(_canonical_fields(basis).encode('utf-8')).hexdigest()
    rows = _review_rows(session, relation_id, basis)
    initial_current = all(node['review_revision'] == getattr(relation, label+'_revision')
        and node['fields'] == (json.loads(getattr(relation, label+'_fields_json'))
            if isinstance(getattr(relation, label+'_fields_json'), str) else getattr(relation, label+'_fields_json'))
        for label, identifier in (('original', relation.original_receipt_id), ('adjustment', relation.adjustment_receipt_id))
        for node in basis['receipts'] if node['id'] == identifier)
    return {'relation_id': relation_id, 'basis': basis, 'basis_fingerprint': fingerprint,
        'expected_sequence': rows[-1].sequence if rows else 0,
        'review_history': [_review_record(row) for row in rows],
        'requires_review': (rows[-1].basis_fingerprint != fingerprint) if rows else not initial_current}


def reconfirm_receipt_adjustment(session, *, relation_id, data_root, request_id,
        expected_sequence, basis_fingerprint, actor_id, note):
    """Owner-confirmed append with optimistic basis binding and exact replay."""
    require_serialized(session)
    relation_id = _canonical_uuid(relation_id, 'relation id')
    request_id = _canonical_uuid(request_id, 'request id')
    actor_id = _bounded_text(actor_id, 'review actor', 64)
    note = _bounded_text(note, 'review note', 1000)
    if len(note) < 8 or type(expected_sequence) is not int or expected_sequence < 0:
        raise AdjustmentRejected('请填写完整重核说明并刷新当前关系。')
    if not isinstance(basis_fingerprint, str) or len(basis_fingerprint) != 64 or any(value not in '0123456789abcdef' for value in basis_fingerprint):
        raise AdjustmentRejected('请刷新当前原票及更正票后重核。')
    request = {'relation_id': relation_id, 'request_id': request_id, 'expected_sequence': expected_sequence,
        'basis_fingerprint': basis_fingerprint, 'actor_id': actor_id, 'note': note}
    request_hash = sha256(_canonical_fields(request).encode('utf-8')).hexdigest()
    table = ReceiptAdjustmentReview.__table__
    exists = inspect(session.connection()).has_table(table.name)
    if exists:
        previous_request = session.scalar(select(ReceiptAdjustmentReview).where(ReceiptAdjustmentReview.request_id == request_id))
        if previous_request is not None:
            if previous_request.request_sha256 != request_hash:
                raise AdjustmentConflict('本次重核请求已使用，请刷新后重新填写。')
            relation = session.get(ReceiptAdjustment, relation_id)
            if relation is None:
                raise AdjustmentNotFound(relation_id)
            _review_rows(session, relation_id, _current_review_basis(session, relation, data_root))
            return _review_record(previous_request)
    preview = preview_receipt_adjustment_review(session, relation_id, data_root)
    if preview['expected_sequence'] != expected_sequence or preview['basis_fingerprint'] != basis_fingerprint:
        raise AdjustmentConflict('原票、更正票或重核意见已变化，请刷新后逐项核对。')
    if len(preview['review_history']) >= 100:
        raise AdjustmentRejected('本关系重核历史已达上限，请联系维护人员分包核对。')
    if not exists:
        # Same serialized native transaction; no table is created by a read.
        table.create(session.connection(), checkfirst=True)
    for operation in ('update', 'delete'):
        session.execute(text('CREATE TRIGGER IF NOT EXISTS trg_adjustment_reviews_no_'+operation+
            ' BEFORE '+operation.upper()+" ON receipt_adjustment_reviews BEGIN SELECT RAISE(ABORT, 'adjustment review history is immutable'); END"))
    row = ReceiptAdjustmentReview(id=str(uuid.uuid4()), relation_id=relation_id,
        sequence=expected_sequence+1, previous_id=preview['review_history'][-1]['id'] if preview['review_history'] else None,
        request_id=request_id, request_sha256=request_hash, basis_fingerprint=basis_fingerprint,
        snapshot_json=preview['basis'], created_at=datetime.now(timezone.utc), actor_id=actor_id, note=note)
    session.add(row)
    session.flush()
    AuditStore(session.get_bind()).append(action='receipt.adjustment.reconfirm', actor_type='human',
        actor_id=actor_id, object_type='receipt_adjustment', object_id=relation_id,
        before_version=expected_sequence, after_version=expected_sequence+1,
        result='success', correlation_id=request_id, session=session)
    return _review_record(row)
