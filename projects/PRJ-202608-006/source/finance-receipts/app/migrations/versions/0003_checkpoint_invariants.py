"""Close runtime checkpoint tuples and bind known results to immutable bytes."""
from hashlib import sha256
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import stat
from struct import pack
from uuid import UUID

from alembic import op
import sqlalchemy as sa

from finance_receipts.persistence.models import (
    canonical_sha256_check,
    canonical_uuid_check,
    checkpoint_closed_dto_check,
    checkpoint_phase_fields_check,
)
from finance_receipts.providers.artifacts import relative_provider_artifact_path
from finance_receipts.providers.base import ClassificationCandidate,DocumentKind,OcrPage,MAX_PROVIDER_ARTIFACT_BYTES
from finance_receipts.ingest.file_validation import MAX_PDF_PAGES

revision = "0003_checkpoint_invariants"
down_revision = "0002_runtime_checkpoints"
branch_labels = None
depends_on = None

_PAUSED={
    "legacy_result_unknown","ocr_partial_result_invalid","ocr_control_flow","ocr_cost_unknown",
    "ocr_result_invalid","ocr_result_uncertain","ocr_partial_cost_reconcile_required",
    "classification_control_flow","classification_cost_unknown","classification_cost_invalid",
}
_TERMINAL={"ocr_budget_rejected","classification_budget_rejected","ocr_partial_settled","ocr_invalid_schema"}


def _abort():
    raise RuntimeError("checkpoint migration requires manual reconciliation")


def _canonical(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":"))


def _uuid(value, *, nullable=False):
    if value is None and nullable:
        return
    try:
        if str(UUID(value))!=value:
            _abort()
    except (TypeError,ValueError,AttributeError):
        _abort()


def _digest(value, *, nullable=False):
    if value is None and nullable:
        return
    if type(value) is not str or len(value)!=64 or value!=value.lower() or any(c not in "0123456789abcdef" for c in value):
        _abort()


def _timestamp(value, *, nullable=False):
    if value is None and nullable:
        return None
    try:
        parsed=value if isinstance(value,datetime) else datetime.fromisoformat(value.replace("Z","+00:00"))
        if parsed.tzinfo is None:
            _abort()
        return parsed.astimezone(timezone.utc)
    except (TypeError,ValueError,AttributeError):
        _abort()


def _canonical_timestamp(value, *, nullable=False):
    parsed=_timestamp(value,nullable=nullable)
    return None if parsed is None else parsed.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _artifact(root, relative):
    if type(relative) is not str or not relative or "\\" in relative or ":" in relative:
        _abort()
    parts=relative.split("/")
    if any(part in {"",".",".."} for part in parts):
        _abort()
    digest=parts[-1]
    _digest(digest)
    if relative!=relative_provider_artifact_path(digest).as_posix():
        _abort()
    path=root.joinpath(*parts)
    try:
        resolved=path.resolve(strict=True)
        resolved.relative_to(root)
        info=path.stat()
        if path.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size>MAX_PROVIDER_ARTIFACT_BYTES:
            _abort()
        actual=sha256(path.read_bytes()).hexdigest()
        after=path.stat()
        identity=lambda value:(value.st_dev,value.st_ino,value.st_mode,value.st_nlink,value.st_size,
            value.st_mtime_ns,value.st_ctime_ns,getattr(value,"st_file_attributes",0))
        if actual!=digest or identity(after)!=identity(info):
            _abort()
    except (OSError,RuntimeError,ValueError):
        _abort()
    return digest


def _result_plan(row, root):
    try:
        value=json.loads(row.result_json)
    except (TypeError,ValueError):
        _abort()
    if type(value) is not dict or row.result_json!=_canonical(value):
        _abort()
    if row.stage=="OCR":
        if set(value)!={"schema_version","provider","model","actual_cost_fen","pages"} or value.get("schema_version")!="runtime-ocr-result/v1":
            _abort()
        if (value.get("provider"),value.get("model"))!=(row.provider,row.model):
            _abort()
        try:
            pages=tuple(OcrPage(**page) for page in value["pages"])
        except (TypeError,ValueError):
            _abort()
        numbers=tuple(page.page_number for page in pages)
        if not 1<=len(pages)<=MAX_PDF_PAGES or numbers!=tuple(range(1,len(pages)+1)):
            _abort()
        raw=_artifact(root,row.raw_response_path)
        normalized=_artifact(root,row.normalized_response_path)
        upgraded={"schema_version":"runtime-ocr-result/v3","outcome":"complete","provider":row.provider,
            "model":row.model,"actual_cost_fen":value["actual_cost_fen"],"request_fingerprint":row.request_fingerprint,
            "rendered_page_numbers":list(numbers),"raw_sha256":raw,"normalized_sha256":normalized,
            "pages":[{"page_number":page.page_number,"text":page.text,
                      "confidence_bits":pack(">d",page.confidence).hex()} for page in pages]}
    else:
        if set(value)!={"schema_version","document_kind","confidence","actual_cost_fen"} or value.get("schema_version")!="runtime-classification/v1":
            _abort()
        try:
            ClassificationCandidate(document_kind=DocumentKind(value["document_kind"]),confidence=value["confidence"],
                actual_cost_fen=value["actual_cost_fen"])
        except (TypeError,ValueError):
            _abort()
        if row.raw_response_path is not None or row.normalized_response_path is not None:
            _abort()
        upgraded={"schema_version":"runtime-classification/v3","outcome":"complete","provider":row.provider,
            "model":row.model,"actual_cost_fen":value["actual_cost_fen"],"request_fingerprint":row.request_fingerprint,
            "document_kind":value["document_kind"],"confidence_bits":pack(">d",value["confidence"]).hex()}
    if type(value.get("actual_cost_fen")) is not int or value["actual_cost_fen"]!=row.usage_actual:
        _abort()
    return _canonical(upgraded)


def _failure_code(row):
    if row.phase=="PAUSED_RECONCILE":
        if row.failure_code not in _PAUSED:
            _abort()
        if row.execution_kind!="LEGACY" and not row.failure_code.startswith(
                "ocr_" if row.stage=="OCR" else "classification_"):
            _abort()
        return row.failure_code
    if row.phase!="TERMINAL_FAILURE":
        if row.failure_code is not None:
            _abort()
        return None
    if row.failure_code in _TERMINAL:
        if row.failure_code in {"ocr_budget_rejected","classification_budget_rejected"} and row.failure_code!=(
                "ocr_budget_rejected" if row.stage=="OCR" else "classification_budget_rejected"):
            _abort()
        return row.failure_code
    if row.failure_code is not None:
        _abort()
    if row.usage_status=="rejected" and row.usage_actual==0 and row.result_json is None:
        return "ocr_budget_rejected" if row.stage=="OCR" else "classification_budget_rejected"
    if row.stage=="OCR" and row.usage_status=="settled":
        if row.attempt_status=="partial" and row.result_json is None:
            return "ocr_partial_settled"
        if row.attempt_status=="invalid_schema" and row.result_json is not None:
            return "ocr_invalid_schema"
    _abort()


def _plan_rows(connection, root):
    if connection.execute(sa.text("PRAGMA foreign_key_check")).fetchone() is not None:
        _abort()
    checkpoint_count=connection.scalar(sa.text("SELECT count(*) FROM provider_checkpoints"))
    rows=connection.execute(sa.text("""SELECT c.*, j.idempotency_key,j.status AS job_status,
        j.lease_owner AS job_lease_owner,j.lease_until AS job_lease_until,
        a.receipt_id AS attempt_receipt,a.provider AS attempt_provider,a.model AS attempt_model,
        a.request_fingerprint AS attempt_fingerprint,a.status AS attempt_status,a.raw_response_path AS attempt_raw,
        a.cost_fen AS attempt_cost,u.provider AS usage_provider,u.model AS usage_model,
        u.correlation_id AS usage_correlation,u.status AS usage_status,u.actual_fen AS usage_actual,
        f.receipt_id AS candidate_receipt,f.source_attempt_id AS candidate_attempt
        FROM provider_checkpoints c LEFT JOIN jobs j ON j.id=c.job_id
        LEFT JOIN ocr_attempts a ON a.id=c.ocr_attempt_id
        LEFT JOIN provider_usage u ON u.id=c.usage_id
        LEFT JOIN field_candidates f ON f.id=c.candidate_id ORDER BY c.id""")).mappings().all()
    if len(rows)!=checkpoint_count:
        _abort()
    plan=[]
    for row in rows:
        row=type("Row",(),dict(row))()
        _uuid(row.id);_uuid(row.job_id);_uuid(row.receipt_id);_uuid(row.ocr_attempt_id,nullable=True)
        _uuid(row.usage_id,nullable=True);_uuid(row.candidate_id,nullable=True)
        _uuid(row.correlation_id);_uuid(row.last_lease_token,nullable=True)
        _digest(row.request_fingerprint,nullable=True)
        if row.stage not in {"OCR","CLASSIFY"} or row.execution_kind not in {"PAID","SYNTHETIC","LEGACY"} or row.phase not in {
                "PREPARED","DISPATCHED","RESULT_KNOWN","APPLIED","PAUSED_RECONCILE","TERMINAL_FAILURE"} or row.call_number<1:
            _abort()
        created=_timestamp(row.created_at);updated=_timestamp(row.updated_at)
        dispatched=_timestamp(row.dispatched_at,nullable=True);result_at=_timestamp(row.result_at,nullable=True)
        normalized_times=tuple(_canonical_timestamp(value,nullable=nullable) for value,nullable in (
            (row.created_at,False),(row.updated_at,False),(row.dispatched_at,True),(row.result_at,True)))
        if created>updated or (dispatched is not None and not created<=dispatched<=updated) or (
                result_at is not None and (dispatched is None or not dispatched<=result_at<=updated)):
            _abort()
        if row.idempotency_key!=f"{row.receipt_id}:OCR:v1:default":
            _abort()
        if row.execution_kind=="LEGACY":
            if not (row.stage=="OCR" and row.phase=="PAUSED_RECONCILE" and row.ocr_attempt_id is None and
                    row.usage_id is None and row.request_fingerprint is None and row.provider is None and row.model is None and
                    row.dispatched_at is None and row.result_at is None and row.result_json is None and
                    row.raw_response_path is None and row.normalized_response_path is None and row.candidate_id is None and
                    row.failure_code=="legacy_result_unknown"):
                _abort()
            plan.append((row.id,None,row.failure_code,*normalized_times));continue
        if (row.attempt_receipt!=row.receipt_id or
                (row.usage_provider,row.usage_model,row.usage_correlation)!=(row.provider,row.model,row.correlation_id)):
            _abort()
        if row.stage=="OCR" and (row.attempt_provider,row.attempt_model,row.attempt_fingerprint)!=(row.provider,row.model,row.request_fingerprint):
            _abort()
        if row.candidate_id is not None and (row.candidate_receipt,row.candidate_attempt)!=(row.receipt_id,row.ocr_attempt_id):
            _abort()
        no_result=(row.result_at is None and row.result_json is None and row.raw_response_path is None and
                   row.normalized_response_path is None and row.candidate_id is None)
        if row.phase=="PREPARED" and not (row.usage_status=="active" and row.usage_actual==0 and row.dispatched_at is None and no_result):
            _abort()
        if row.phase=="DISPATCHED" and not (row.usage_status=="active" and row.usage_actual==0 and row.dispatched_at is not None and no_result):
            _abort()
        upgraded=None
        if row.phase in {"RESULT_KNOWN","APPLIED"} or (row.phase=="TERMINAL_FAILURE" and row.result_json is not None):
            if row.usage_status!="settled" or row.dispatched_at is None or row.result_at is None:
                _abort()
            upgraded=_result_plan(row,root)
            if row.stage=="OCR" and (row.attempt_raw!=row.raw_response_path or row.attempt_cost!=row.usage_actual):
                _abort()
            if row.phase=="RESULT_KNOWN" and row.candidate_id is not None:
                _abort()
            if row.phase=="APPLIED" and ((row.stage=="OCR")!=(row.candidate_id is not None)):
                _abort()
        failure=_failure_code(row)
        if row.phase=="PAUSED_RECONCILE":
            if not (row.usage_status=="active" and row.usage_actual==0 and row.dispatched_at is not None and no_result):
                _abort()
            if failure=="ocr_partial_cost_reconcile_required" and not (
                    row.job_status=="PAUSED_RECONCILE" and row.job_lease_owner is None and row.job_lease_until is None):
                _abort()
        if row.phase=="TERMINAL_FAILURE":
            if failure in {"ocr_budget_rejected","classification_budget_rejected"}:
                if row.usage_status!="rejected" or row.usage_actual!=0 or not no_result:
                    _abort()
            elif failure in {"ocr_partial_settled","ocr_invalid_schema"}:
                expected_attempt="partial" if failure=="ocr_partial_settled" else "invalid_schema"
                partial_ok=(failure=="ocr_partial_settled" and upgraded is None and no_result and
                            row.dispatched_at is not None and row.attempt_raw is None and row.result_at is None)
                invalid_ok=(failure=="ocr_invalid_schema" and upgraded is not None and not no_result and
                            row.attempt_raw==row.raw_response_path and row.result_at is not None)
                if (row.stage!="OCR" or not (partial_ok or invalid_ok) or row.usage_status!="settled" or
                        row.attempt_status!=expected_attempt or row.candidate_id is not None or
                        row.attempt_cost!=row.usage_actual):
                    _abort()
            else:
                _abort()
        plan.append((row.id,upgraded,failure,*normalized_times))
    return plan


def upgrade():
    connection=op.get_bind()
    configured=(op.get_context().config.attributes.get("data_root")
                or os.environ.get("WZ_FINANCE_DATA_ROOT"))
    if configured is None:
        _abort()
    root=Path(os.path.abspath(Path(configured)))
    try:
        if root.resolve(strict=True)!=root:
            _abort()
    except (OSError,RuntimeError):
        _abort()
    plan=_plan_rows(connection,root)
    for checkpoint_id,result_json,failure_code,created,updated,dispatched,result_at in plan:
        connection.execute(sa.text("""UPDATE provider_checkpoints SET result_json=:result,failure_code=:failure,
            created_at=:created,updated_at=:updated,dispatched_at=:dispatched,result_at=:result_at WHERE id=:id"""),
            {"id":checkpoint_id,"result":result_json,"failure":failure_code,"created":created,"updated":updated,
             "dispatched":dispatched,"result_at":result_at})
    with op.batch_alter_table("provider_checkpoints",recreate="always") as batch:
        batch.create_check_constraint("ck_checkpoint_id_uuid",canonical_uuid_check("id"))
        batch.create_check_constraint("ck_checkpoint_job_uuid",canonical_uuid_check("job_id"))
        batch.create_check_constraint("ck_checkpoint_receipt_uuid",canonical_uuid_check("receipt_id"))
        batch.create_check_constraint("ck_checkpoint_attempt_uuid",canonical_uuid_check("ocr_attempt_id",nullable=True))
        batch.create_check_constraint("ck_checkpoint_usage_uuid",canonical_uuid_check("usage_id",nullable=True))
        batch.create_check_constraint("ck_checkpoint_candidate_uuid",canonical_uuid_check("candidate_id",nullable=True))
        batch.create_check_constraint("ck_checkpoint_correlation_uuid",canonical_uuid_check("correlation_id"))
        batch.create_check_constraint("ck_checkpoint_last_token_uuid",canonical_uuid_check("last_lease_token",nullable=True))
        batch.create_check_constraint("ck_checkpoint_request_sha256",canonical_sha256_check("request_fingerprint",nullable=True))
        batch.create_check_constraint("ck_checkpoint_closed_dto",checkpoint_closed_dto_check())
        batch.create_check_constraint("ck_checkpoint_phase_fields",checkpoint_phase_fields_check())


def downgrade():
    raise RuntimeError("Runtime checkpoint evidence cannot be destructively downgraded")
