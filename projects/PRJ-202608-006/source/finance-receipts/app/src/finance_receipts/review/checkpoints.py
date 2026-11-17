"""Durable provider cut points, separate from the shared candidate algorithm."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from struct import pack,unpack
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session
from finance_receipts.audit.service import AuditStore
from finance_receipts.domain.enums import ReceiptState
from finance_receipts.domain.state_machine import require_transition
from finance_receipts.jobs.fencing import require_job_fence, utcnow, LeaseFenceError
from finance_receipts.jobs.queue import JobQueue
from finance_receipts.persistence.models import ProviderCheckpoint, Receipt, OcrAttempt, ProviderUsage, FieldCandidate
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.providers.artifacts import ProviderArtifactStore, ProviderArtifact, relative_provider_artifact_path
from finance_receipts.providers.base import ProviderResult, OcrPage, ClassificationCandidate, DocumentKind, MAX_PROVIDER_ARTIFACT_BYTES
from finance_receipts.providers.budget import BudgetService, BudgetReservation, ReservationTransition, apply_reservation_transition
from finance_receipts.workbench.evidence import read_bounded


class ReconciliationRequired(RuntimeError):
    pass


@dataclass(frozen=True)
class CheckpointView:
    id: str
    ocr_attempt_id: str | None
    usage_id: str | None
    correlation_id: str
    phase: str
    execution_kind: str
    raw_response_path: str | None
    normalized_response_path: str | None
    result_json: str | None
    request_fingerprint: str | None
    provider: str | None
    model: str | None
    call_number: int = 1


def _view(row):
    return CheckpointView(*(getattr(row,name) for name in CheckpointView.__dataclass_fields__))


def _encode(value):
    encoded=json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":"))
    if len(encoded.encode("utf-8")) > MAX_PROVIDER_ARTIFACT_BYTES:
        raise ValueError("checkpoint metadata exceeds provider bound")
    return encoded


def _confidence_bits(value):
    return pack(">d",value).hex()


def _confidence_from_bits(value):
    if (type(value) is not str or len(value)!=16 or value!=value.lower()
            or any(character not in "0123456789abcdef" for character in value)):
        raise ReconciliationRequired("stored confidence bits are invalid")
    return unpack(">d",bytes.fromhex(value))[0]


def _transition(receipt, target):
    require_transition(ReceiptState(receipt.state),target)
    receipt.state=target.value
    receipt.row_version+=1


def _value(row, name):
    try:
        return row[name]
    except (KeyError, TypeError):
        return getattr(row, name)


def _decode_object(row):
    payload=_value(row,"result_json")
    try:
        value=json.loads(payload)
    except (TypeError,ValueError) as exc:
        raise ReconciliationRequired("checkpoint DTO is invalid") from exc
    if not isinstance(value,dict) or payload!=_encode(value):
        raise ReconciliationRequired("checkpoint DTO is not canonical")
    return value


def _read_artifact(root, relative, digest):
    expected=relative_provider_artifact_path(digest).as_posix()
    if relative!=expected:
        raise ReconciliationRequired("checkpoint artifact link disagrees with digest")
    try:
        ProviderArtifactStore(root).verify(relative,digest)
        return read_bounded(Path(root),relative,MAX_PROVIDER_ARTIFACT_BYTES,digest)
    except Exception as exc:
        raise ReconciliationRequired("checkpoint artifact integrity failed") from exc


def decode_ocr_checkpoint(row, root):
    data=_decode_object(row)
    expected={"schema_version","outcome","provider","model","actual_cost_fen","request_fingerprint",
              "rendered_page_numbers","raw_sha256","normalized_sha256","pages"}
    if set(data)!=expected or data.get("schema_version")!="runtime-ocr-result/v3" or data.get("outcome")!="complete":
        raise ReconciliationRequired("invalid stored OCR DTO")
    if (data.get("provider"),data.get("model"),data.get("request_fingerprint")) != (
            _value(row,"provider"),_value(row,"model"),_value(row,"request_fingerprint")):
        raise ReconciliationRequired("stored OCR DTO attribution mismatch")
    try:
        if type(data["pages"]) is not list or any(type(page) is not dict or
                set(page)!={"page_number","text","confidence_bits"} for page in data["pages"]):
            raise ValueError("invalid page object")
        pages=tuple(OcrPage(page_number=page["page_number"],text=page["text"],
            confidence=_confidence_from_bits(page["confidence_bits"])) for page in data["pages"])
    except (TypeError,ValueError,KeyError) as exc:
        raise ReconciliationRequired("stored OCR page schema mismatch") from exc
    page_numbers=tuple(page.page_number for page in pages)
    rendered=data.get("rendered_page_numbers")
    if (type(rendered) is not list or any(type(number) is not int for number in rendered)
            or tuple(rendered)!=page_numbers or page_numbers!=tuple(range(1,len(pages)+1))):
        raise ReconciliationRequired("stored OCR page sequence mismatch")
    raw=_read_artifact(root,_value(row,"raw_response_path"),data.get("raw_sha256"))
    normalized=_read_artifact(root,_value(row,"normalized_response_path"),data.get("normalized_sha256"))
    try:
        return ProviderResult(provider=data["provider"],model=data["model"],pages=pages,raw_body=raw,
            normalized_body=normalized,actual_cost_fen=data["actual_cost_fen"])
    except (TypeError,ValueError) as exc:
        raise ReconciliationRequired("stored OCR DTO values are invalid") from exc


def decode_classification_checkpoint(row):
    data=_decode_object(row)
    expected={"schema_version","outcome","provider","model","actual_cost_fen","request_fingerprint",
              "document_kind","confidence_bits"}
    if set(data)!=expected or data.get("schema_version")!="runtime-classification/v3" or data.get("outcome")!="complete":
        raise ReconciliationRequired("invalid stored classifier DTO")
    if (data.get("provider"),data.get("model"),data.get("request_fingerprint")) != (
            _value(row,"provider"),_value(row,"model"),_value(row,"request_fingerprint")):
        raise ReconciliationRequired("stored classifier DTO attribution mismatch")
    if _value(row,"raw_response_path") is not None or _value(row,"normalized_response_path") is not None:
        raise ReconciliationRequired("classifier DTO must not reference OCR artifacts")
    try:
        return ClassificationCandidate(document_kind=DocumentKind(data["document_kind"]),
            confidence=_confidence_from_bits(data["confidence_bits"]),
            actual_cost_fen=data["actual_cost_fen"])
    except (TypeError,ValueError) as exc:
        raise ReconciliationRequired("stored classifier DTO values are invalid") from exc


class CheckpointStore:
    def __init__(self, engine, data_root, fence, execution_kind):
        if execution_kind not in {"PAID","SYNTHETIC"}:
            raise ValueError("invalid checkpoint execution kind")
        self.engine,self.root,self.fence,self.kind=engine,Path(data_root),fence,execution_kind
        self.budget=BudgetService(engine)
        self.artifacts=ProviderArtifactStore(self.root)

    def guard(self, session):
        return require_job_fence(session,self.fence)

    def audit(self, session, action, receipt_id, correlation, result):
        AuditStore(self.engine).append(session=session,occurred_at=utcnow(),actor_type="system",actor_id=None,
            action=action,object_type="receipt",object_id=receipt_id,before_version=None,after_version=None,
            result=result,correlation_id=correlation)

    def _row(self, session, stage):
        return session.scalar(select(ProviderCheckpoint).where(ProviderCheckpoint.job_id==self.fence.job_id,
            ProviderCheckpoint.stage==stage).order_by(ProviderCheckpoint.call_number.desc()).limit(1))

    def get(self, stage):
        with Session(self.engine) as session:
            row=self._row(session,stage)
            return _view(row) if row else None

    def _validate(self, session, row, request):
        job=self.guard(session)
        if job.idempotency_key != f"{request.receipt_id}:OCR:v1:default" or row.receipt_id!=request.receipt_id or row.correlation_id!=request.correlation_id:
            raise ReconciliationRequired("checkpoint request identity mismatch")
        attempt=session.get(OcrAttempt,row.ocr_attempt_id)
        usage=session.get(ProviderUsage,row.usage_id)
        if (attempt is None or attempt.receipt_id!=row.receipt_id or usage is None or
            (usage.provider,usage.model,usage.correlation_id)!=(row.provider,row.model,row.correlation_id)):
            raise ReconciliationRequired("checkpoint durable attribution mismatch")
        return usage

    def prepare(self, request, *, stage, provider, model, estimated, fingerprint):
        with Session(self.engine,expire_on_commit=False) as session:
            begin_immediate(session)
            job=self.guard(session)
            if job.idempotency_key!=f"{request.receipt_id}:OCR:v1:default":
                raise ReconciliationRequired("job receipt identity mismatch")
            row=self._row(session,stage)
            if row:
                usage=self._validate(session,row,request)
                if (row.provider,row.model,row.request_fingerprint,row.execution_kind)!=(provider,model,fingerprint,self.kind):
                    raise ReconciliationRequired("checkpoint input changed")
                session.rollback()
                return _view(row), BudgetReservation(usage.id,usage.status!="rejected",usage.status,usage.reserved_fen,usage.actual_fen,False,False)
            receipt=session.get(Receipt,request.receipt_id)
            if stage=="OCR":
                if receipt.state=="EVIDENCE_STORED":
                    _transition(receipt,ReceiptState.OCR_PENDING)
                if receipt.state!="OCR_PENDING":
                    raise ReconciliationRequired("old running receipt requires intervention")
                _transition(receipt,ReceiptState.OCR_RUNNING)
                attempt_id=str(uuid4())
                session.add(OcrAttempt(id=attempt_id,receipt_id=receipt.id,provider=provider,model=model,
                    request_fingerprint=fingerprint,status="running",cost_fen=0))
                session.flush()
            else:
                ocr=self._row(session,"OCR")
                if ocr is None or ocr.phase!="RESULT_KNOWN":
                    raise ReconciliationRequired("classification has no durable OCR result")
                self._validate(session,ocr,request)
                attempt_id=ocr.ocr_attempt_id
                if receipt.state=="OCR_RUNNING":
                    _transition(receipt,ReceiptState.CLASSIFY_PENDING)
                if receipt.state!="CLASSIFY_PENDING":
                    raise ReconciliationRequired("classification state changed")
            reservation=self.budget.reserve_in_session(session,max_estimated_fen=estimated,reservation_id=str(uuid4()),
                provider=provider,model=model,correlation_id=request.correlation_id)
            now=utcnow()
            row=ProviderCheckpoint(id=str(uuid4()),job_id=job.id,receipt_id=receipt.id,stage=stage,call_number=1,
                ocr_attempt_id=attempt_id,usage_id=reservation.reservation_id,correlation_id=request.correlation_id,
                request_fingerprint=fingerprint,provider=provider,model=model,execution_kind=self.kind,
                phase="PREPARED" if reservation.accepted else "TERMINAL_FAILURE",
                failure_code=None if reservation.accepted else ("ocr_budget_rejected" if stage=="OCR" else "classification_budget_rejected"),
                created_at=now,updated_at=now,last_lease_token=self.fence.lease_token)
            session.add(row)
            self.audit(session,"PROVIDER_PREPARED",receipt.id,request.correlation_id,row.phase)
            self.guard(session)
            session.commit()
            return _view(row),reservation

    def prepare_glm_fallback(self, request, *, estimated, fingerprint, provider, model):
        """Consume a live primary overload once, retaining its unknown-cost reserve.

        The pipeline alone admits a freshly observed exact HTTP 429/business
        1305 response. A paused historical row never authorizes this transition.
        Both the uncertainty and the separate fallback reservation commit before
        any fallback dispatch; repeated preparation is deliberately refused.
        """
        with Session(self.engine,expire_on_commit=False) as session:
            begin_immediate(session)
            job=self.guard(session)
            if (self.kind!="PAID" or type(provider) is not str or type(model) is not str or
                    (provider,model)!=("zhipu","glm-4.1v-thinking-flash")):
                raise ReconciliationRequired("GLM fallback identity is not authorized")
            rows=session.scalars(select(ProviderCheckpoint).where(
                ProviderCheckpoint.job_id==job.id,ProviderCheckpoint.stage=="CLASSIFY")).all()
            if len(rows)!=1 or rows[0].call_number!=1:
                raise ReconciliationRequired("GLM fallback requires exactly one primary call")
            primary=rows[0]
            usage=self._validate(session,primary,request)
            receipt=session.get(Receipt,request.receipt_id)
            if ((primary.provider,primary.model,primary.execution_kind,primary.phase)!=
                    ("zhipu","glm-4.7-flash","PAID","DISPATCHED") or
                    type(fingerprint) is not str or primary.request_fingerprint!=fingerprint or
                    usage.status!="active" or usage.actual_fen!=0 or usage.reserved_fen<=0 or
                    receipt is None or receipt.state!="CLASSIFY_PENDING"):
                raise ReconciliationRequired("GLM primary call is not eligible for fallback")
            now=utcnow()
            primary.phase="PAUSED_RECONCILE"
            primary.failure_code="classification_cost_unknown"
            primary.updated_at=now
            primary.last_lease_token=self.fence.lease_token
            # Never settle or release the primary: its HTTP failure does not
            # establish the actual charge. The hard cap includes its reserve.
            reservation=self.budget.reserve_in_session(session,max_estimated_fen=estimated,
                reservation_id=str(uuid4()),provider=provider,model=model,
                correlation_id=request.correlation_id)
            fallback=ProviderCheckpoint(id=str(uuid4()),job_id=job.id,receipt_id=receipt.id,
                stage="CLASSIFY",call_number=2,ocr_attempt_id=primary.ocr_attempt_id,
                usage_id=reservation.reservation_id,correlation_id=request.correlation_id,
                request_fingerprint=fingerprint,provider=provider,model=model,execution_kind="PAID",
                phase="PREPARED" if reservation.accepted else "TERMINAL_FAILURE",
                failure_code=None if reservation.accepted else "classification_budget_rejected",
                created_at=now,updated_at=now,last_lease_token=self.fence.lease_token)
            session.add(fallback)
            self.audit(session,"GLM_FALLBACK_PREPARED",receipt.id,request.correlation_id,
                "http429_business1305")
            self.guard(session)
            session.commit()
            return _view(fallback),reservation

    def dispatched(self, stage, request):
        with Session(self.engine) as session:
            begin_immediate(session)
            row=self._row(session,stage)
            self._validate(session,row,request)
            if row.phase=="DISPATCHED" and row.execution_kind=="PAID":
                raise ReconciliationRequired("dispatched paid result is unknown")
            if row.phase not in {"PREPARED","DISPATCHED"}:
                raise ReconciliationRequired("provider cannot dispatch from this checkpoint")
            row.phase="DISPATCHED";row.dispatched_at=utcnow();row.updated_at=utcnow();row.last_lease_token=self.fence.lease_token
            self.audit(session,"PROVIDER_DISPATCHED",request.receipt_id,request.correlation_id,stage)
            self.guard(session);session.commit()

    def record_ocr(self, request, result):
        with Session(self.engine) as session:
            begin_immediate(session)
            row=self._row(session,"OCR")
            usage=self._validate(session,row,request)
            if (result.provider,result.model)!=(row.provider,row.model):
                raise ReconciliationRequired("provider response identity mismatch")
            rendered=tuple(page.page_number for page in request.document.pages)
            if tuple(page.page_number for page in result.pages)!=rendered:
                raise ReconciliationRequired("OCR result pages disagree with rendered input")
            raw=self.artifacts.store(result.raw_body)
            normalized=self.artifacts.store(result.normalized_body if result.normalized_body is not None else result.raw_body)
            metadata=_encode({"schema_version":"runtime-ocr-result/v3","outcome":"complete","provider":result.provider,
                "model":result.model,"actual_cost_fen":result.actual_cost_fen,"request_fingerprint":row.request_fingerprint,
                "rendered_page_numbers":list(rendered),"raw_sha256":raw.digest,"normalized_sha256":normalized.digest,
                "pages":[{"page_number":p.page_number,"text":p.text,"confidence_bits":_confidence_bits(p.confidence)} for p in result.pages]})
            if row.phase=="RESULT_KNOWN":
                if row.result_json!=metadata or usage.status!="settled" or usage.actual_fen!=result.actual_cost_fen:
                    raise ReconciliationRequired("durable OCR result mismatch")
                decode_ocr_checkpoint(row,self.root)
                return ProviderArtifact(row.raw_response_path,raw.digest,len(result.raw_body))
            if row.phase!="DISPATCHED":
                raise ReconciliationRequired("OCR result has no dispatched checkpoint")
            self.guard(session)
            apply_reservation_transition(session,ReservationTransition(reservation_id=usage.id,action="settle",actual_fen=result.actual_cost_fen,reason=None),fence=self.fence)
            row.raw_response_path=raw.relative_path;row.normalized_response_path=normalized.relative_path;row.result_json=metadata
            row.phase="RESULT_KNOWN";row.result_at=utcnow();row.updated_at=utcnow();row.last_lease_token=self.fence.lease_token
            attempt=session.get(OcrAttempt,row.ocr_attempt_id)
            attempt.raw_response_path=raw.relative_path;attempt.cost_fen=result.actual_cost_fen
            self.audit(session,"PROVIDER_RESULT",request.receipt_id,request.correlation_id,"OCR")
            self.guard(session);session.commit()
            return raw

    def load_ocr(self):
        row=self.get("OCR")
        if row is None or row.phase not in {"RESULT_KNOWN","APPLIED"}:
            return None
        return decode_ocr_checkpoint(row,self.root)

    def _artifact(self, relative):
        if not relative:
            raise ReconciliationRequired("missing checkpoint artifact")
        digest=Path(relative).name
        self.artifacts.verify(relative,digest)
        return read_bounded(self.root,relative,MAX_PROVIDER_ARTIFACT_BYTES,digest)

    def record_classification(self, request, candidate):
        with Session(self.engine) as session:
            begin_immediate(session)
            row=self._row(session,"CLASSIFY");usage=self._validate(session,row,request)
            metadata=_encode({"schema_version":"runtime-classification/v3","outcome":"complete","provider":row.provider,
                "model":row.model,"actual_cost_fen":candidate.actual_cost_fen,"request_fingerprint":row.request_fingerprint,
                "document_kind":candidate.document_kind.value,"confidence_bits":_confidence_bits(candidate.confidence)})
            if row.phase=="RESULT_KNOWN":
                if row.result_json!=metadata or usage.status!="settled" or usage.actual_fen!=candidate.actual_cost_fen:
                    raise ReconciliationRequired("durable classifier result mismatch")
                return
            if row.phase!="DISPATCHED":
                raise ReconciliationRequired("classification result has no dispatched checkpoint")
            apply_reservation_transition(session,ReservationTransition(reservation_id=usage.id,action="settle",actual_fen=candidate.actual_cost_fen,reason=None),fence=self.fence)
            row.result_json=metadata;row.phase="RESULT_KNOWN";row.result_at=utcnow();row.updated_at=utcnow();row.last_lease_token=self.fence.lease_token
            self.audit(session,"PROVIDER_RESULT",request.receipt_id,request.correlation_id,"CLASSIFY")
            self.guard(session);session.commit()

    def load_classification(self):
        row=self.get("CLASSIFY")
        if row is None or row.phase not in {"RESULT_KNOWN","APPLIED"}:
            return None
        return decode_classification_checkpoint(row)

    def uncertain(self, stage, request, failure_code):
        with Session(self.engine) as session:
            begin_immediate(session)
            row=self._row(session,stage)
            self._validate(session,row,request)
            row.phase="PAUSED_RECONCILE";row.failure_code=failure_code;row.updated_at=utcnow();row.last_lease_token=self.fence.lease_token
            self.audit(session,"PROVIDER_UNCERTAIN",request.receipt_id,request.correlation_id,stage)
            self.guard(session);session.commit()

    def applied(self, session, request, candidate):
        self.guard(session)
        for stage in ("OCR","CLASSIFY"):
            row=self._row(session,stage)
            if row is None:
                continue
            self._validate(session,row,request)
            if row.phase=="RESULT_KNOWN":
                row.phase="APPLIED"
            if stage=="OCR":
                row.candidate_id=candidate.id
            row.updated_at=utcnow();row.last_lease_token=self.fence.lease_token
        self.audit(session,"CANDIDATE_PERSISTED",request.receipt_id,request.correlation_id,"REVIEW_REQUIRED")

    def failed(self, session, request, *, status, failure_code=None, finish_job=False):
        self.guard(session)
        row=self._row(session,"OCR")
        if row and row.phase not in {"PAUSED_RECONCILE","TERMINAL_FAILURE"}:
            if failure_code=="ocr_partial_cost_reconcile_required":
                if row.phase!="DISPATCHED":
                    raise ReconciliationRequired("partial cost checkpoint is no longer dispatched")
                row.phase="PAUSED_RECONCILE"
            else:
                codes={"partial":"ocr_partial_settled","invalid_schema":"ocr_invalid_schema","budget_rejected":"ocr_budget_rejected"}
                code=failure_code or codes.get(status)
                if code is None:
                    raise ReconciliationRequired("terminal checkpoint failure is not classified")
                row.phase="TERMINAL_FAILURE"
                failure_code=code
            row.failure_code=failure_code;row.updated_at=utcnow();row.last_lease_token=self.fence.lease_token
        if finish_job:
            if row is None or row.phase!="PAUSED_RECONCILE":
                raise ReconciliationRequired("paused job has no paused checkpoint truth")
            JobQueue(self.engine).finish_fenced(self.fence,status="PAUSED_RECONCILE",session=session)
        self.audit(session,"OCR_MANUAL_REQUIRED",request.receipt_id,request.correlation_id,"OCR_FAILED_REVIEW")

    def acknowledge(self, receipt_id):
        with Session(self.engine) as session:
            begin_immediate(session)
            job=self.guard(session)
            if job.idempotency_key!=f"{receipt_id}:OCR:v1:default":
                raise ReconciliationRequired("ack receipt mismatch")
            receipt=session.get(Receipt,receipt_id)
            rows=session.scalars(select(ProviderCheckpoint).where(ProviderCheckpoint.job_id==job.id)).all()
            if receipt is None or receipt.state not in {"REVIEW_REQUIRED","OCR_FAILED_REVIEW","MANUAL_ONLY","CONFIRMED"}:
                raise ReconciliationRequired("job has no terminal receipt truth")
            for row in rows:
                if row.phase in {"PREPARED","DISPATCHED","RESULT_KNOWN"}:
                    raise ReconciliationRequired("job still has unapplied provider work")
                if row.candidate_id:
                    candidate=session.get(FieldCandidate,row.candidate_id)
                    if candidate is None or (candidate.receipt_id,candidate.source_attempt_id)!=(receipt_id,row.ocr_attempt_id):
                        raise ReconciliationRequired("ack candidate mismatch")
            paused=any(row.phase=="PAUSED_RECONCILE" for row in rows)
            self.audit(session,"RUNTIME_JOB_FINISHED",receipt_id,rows[0].correlation_id if rows else str(uuid4()),"PAUSED" if paused else "COMPLETED")
            JobQueue(self.engine).finish_fenced(self.fence,status="PAUSED_RECONCILE" if paused else "COMPLETED",session=session)
            session.commit()

    def manual(self, receipt_id, *, legacy=False, reason="unregistered_offline_input"):
        """No provider attempt or fake zero-charge reservation is created here."""
        from finance_receipts.domain.schemas import ReceiptDraftFields
        from finance_receipts.review.validation import ReviewMetadata
        with Session(self.engine) as session:
            begin_immediate(session)
            job=self.guard(session)
            if job.idempotency_key!=f"{receipt_id}:OCR:v1:default":
                raise ReconciliationRequired("manual receipt mismatch")
            receipt=session.get(Receipt,receipt_id)
            if receipt is None:
                raise ReconciliationRequired("manual receipt missing")
            correlation=str(uuid4())
            if legacy:
                if self._row(session,"OCR") is not None:
                    raise ReconciliationRequired("legacy marker cannot replace checkpoint truth")
                now=utcnow()
                session.add(ProviderCheckpoint(id=str(uuid4()),job_id=job.id,receipt_id=receipt_id,
                    stage="OCR",call_number=1,correlation_id=correlation,execution_kind="LEGACY",
                    phase="PAUSED_RECONCILE",failure_code="legacy_result_unknown",created_at=now,updated_at=now,last_lease_token=self.fence.lease_token))
            if receipt.state=="EVIDENCE_STORED":
                _transition(receipt,ReceiptState.OCR_PENDING)
            if receipt.state=="OCR_PENDING":
                _transition(receipt,ReceiptState.MANUAL_ONLY)
            elif receipt.state in {"OCR_RUNNING","OCR_RETRY_WAIT"}:
                _transition(receipt,ReceiptState.OCR_FAILED_REVIEW)
            elif receipt.state=="CLASSIFY_PENDING":
                # There is no authenticated normalized result to reconstruct.
                fields=ReceiptDraftFields()
                metadata=ReviewMetadata(schema_version="receipt-review-metadata/v1",field_confidence={},classification=None,
                    validation_errors=("legacy_result_unknown" if legacy else reason,))
                session.add(FieldCandidate(id=str(uuid4()),receipt_id=receipt_id,schema_version=fields.schema_version,
                    fields_json=_encode(fields.model_dump(mode="json")),confidence_json=_encode(metadata.model_dump(mode="json")),source_attempt_id=None))
                _transition(receipt,ReceiptState.REVIEW_REQUIRED)
            elif receipt.state not in {"OCR_FAILED_REVIEW","MANUAL_ONLY","REVIEW_REQUIRED","CONFIRMED"}:
                raise ReconciliationRequired("manual transition unavailable")
            self.audit(session,"RUNTIME_MANUAL_REQUIRED",receipt_id,correlation,reason)
            self.guard(session)
            JobQueue(self.engine).finish_fenced(self.fence,status="PAUSED_RECONCILE" if legacy else "MANUAL",session=session)
            session.commit()
