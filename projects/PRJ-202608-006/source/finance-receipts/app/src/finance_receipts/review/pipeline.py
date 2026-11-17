"""OCR-to-review orchestration with no automatic confirmation path."""

import asyncio
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import uuid

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from finance_receipts.domain.enums import ReceiptState
from finance_receipts.domain.state_machine import require_transition
from finance_receipts.persistence.models import (
    FieldCandidate,
    OcrAttempt,
    ProviderUsage,
    Receipt,
    Job,
)
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.jobs.fencing import LeaseFenceError
from finance_receipts.review.checkpoints import CheckpointStore, ReconciliationRequired
from finance_receipts.providers.artifacts import (
    ArtifactIntegrityError,
    ProviderArtifactStore,
)
from finance_receipts.providers.base import (
    ClassificationCandidate,
    ClassificationProvider,
    DocumentKind,
    MAX_PROVIDER_ARTIFACT_BYTES,
    OcrPage,
    OcrProvider,
    ProviderRateLimitError,
    ProviderResult,
    RenderedDocument,
    RenderedPage,
    canonical_text,
    canonical_uuid,
)
from finance_receipts.providers.budget import (
    BudgetReservation,
    BudgetService,
    ReservationCommitUncertainError,
)
from finance_receipts.providers.fake import ProviderPartialFailure
from finance_receipts.providers.glm_flash import (
    GLM_CLASSIFIER_MODEL, GLM_FALLBACK_CLASSIFIER_MODEL, GlmHttpDiagnostic,
)
from finance_receipts.providers.siliconflow_ocr import structuring_validation_error
from finance_receipts.review.validation import (
    CandidateValidationError,
    ClassificationReviewMetadata,
    OcrEnvelope,
    ReviewMetadata,
    deterministic_errors,
    parse_ocr_envelope,
)


class PipelineStateError(RuntimeError):
    pass


@dataclass(frozen=True, init=False)
class PipelineInput:
    receipt_id: str
    document: RenderedDocument
    correlation_id: str

    def __init__(
        self,
        *,
        receipt_id: str,
        document: RenderedDocument,
        correlation_id: str,
    ) -> None:
        if type(document) is not RenderedDocument:
            raise TypeError("pipeline document must be a RenderedDocument")
        object.__setattr__(self, "receipt_id", canonical_uuid(receipt_id, "receipt_id"))
        object.__setattr__(self, "document", document)
        object.__setattr__(
            self,
            "correlation_id",
            canonical_uuid(correlation_id, "correlation_id"),
        )


@dataclass(frozen=True)
class PipelineResult:
    receipt_state: ReceiptState
    ocr_text: str
    validation_errors: tuple[str, ...]
    confirmed_revision: None = None
    raw_response_path: str | None = None


@dataclass(frozen=True)
class _ClassificationOutcome:
    candidate: ClassificationCandidate
    provider: str
    model: str


@dataclass(frozen=True)
class _UsageExpectation:
    reservation_id: str
    provider: str
    model: str
    status: str
    actual_fen: int


@dataclass(frozen=True)
class _PartialSnapshot:
    completed_pages: tuple[OcrPage, ...]
    failed_page_numbers: tuple[int, ...]
    actual_cost_fen: int


class ReviewPipeline:
    def __init__(
        self,
        *,
        engine: Engine,
        data_root: Path,
        ocr_provider: OcrProvider,
        classification_provider: ClassificationProvider,
        classification_fallback_provider: ClassificationProvider | None = None,
    ) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("review pipeline requires a SQLAlchemy Engine")
        root = Path(data_root)
        if not root.is_absolute():
            raise ValueError("data root must be absolute")
        if not isinstance(ocr_provider, OcrProvider):
            raise TypeError("ocr_provider must satisfy OcrProvider")
        if not isinstance(classification_provider, ClassificationProvider):
            raise TypeError(
                "classification_provider must satisfy ClassificationProvider"
            )
        self.engine = engine
        self.data_root = root
        self.ocr_provider = ocr_provider
        self.classification_provider = classification_provider
        if classification_fallback_provider is not None:
            if not isinstance(classification_fallback_provider, ClassificationProvider):
                raise TypeError("fallback must satisfy ClassificationProvider")
            if (_provider_identity(classification_provider) != ("zhipu",GLM_CLASSIFIER_MODEL)
                    or _provider_identity(classification_fallback_provider) != ("zhipu",GLM_FALLBACK_CLASSIFIER_MODEL)):
                raise ValueError("classification fallback identity is not allowlisted")
        self.classification_fallback_provider = classification_fallback_provider
        self.budget = BudgetService(engine)
        self.artifacts = ProviderArtifactStore(root)
        self.checkpoints = None

    def run(self, request: PipelineInput, *, fence=None, execution_kind="PAID") -> PipelineResult:
        request = _snapshot_pipeline_input(request)
        if self.classification_fallback_provider is not None and (fence is None or execution_kind != "PAID"):
            raise ValueError("classification fallback requires durable PAID checkpoints")
        self.checkpoints = CheckpointStore(self.engine,self.data_root,fence,execution_kind) if fence is not None else None
        if self.checkpoints is None:
            self._ensure_pending(request.receipt_id)
        ocr_provider_name, ocr_model = _provider_identity(self.ocr_provider)
        ocr_fingerprint = _request_fingerprint(
            request.document,
            provider=ocr_provider_name,
            model=ocr_model,
            request_contract=_provider_request_contract(self.ocr_provider),
        )
        estimated = self.ocr_provider.estimate_max_cost_fen(
            _snapshot_rendered_document(request.document)
        )
        if self.checkpoints:
            checkpoint,reservation=self.checkpoints.prepare(request,stage="OCR",
                estimated=estimated, fingerprint=ocr_fingerprint,
                provider=ocr_provider_name,
                model=ocr_model)
            attempt_id=checkpoint.ocr_attempt_id
        else:
            reservation = self.budget.reserve(max_estimated_fen=estimated,provider=ocr_provider_name,
                model=ocr_model,correlation_id=request.correlation_id)
            attempt_id = str(uuid.uuid4())
            try:
                self._start_attempt(
                    request,
                    attempt_id=attempt_id,
                    provider=ocr_provider_name,
                    model=ocr_model,
                    request_fingerprint=ocr_fingerprint,
                )
            except Exception:
                if reservation.accepted:
                    self.budget.release(reservation.reservation_id,reason="receipt_not_pending")
                raise

        if not reservation.accepted:
            return self._finish_failure(
                request,
                attempt_id=attempt_id,
                status="budget_rejected",
                validation_errors=("budget_reservation_rejected",),
            )

        try:
            provider_result=self.checkpoints.load_ocr() if self.checkpoints else None
            if provider_result is None:
                if self.checkpoints:
                    self.checkpoints.dispatched("OCR",request)
                provider_result = asyncio.run(
                    self.ocr_provider.recognize(
                        _snapshot_rendered_document(request.document),
                        request.correlation_id,
                    )
                )
        except LeaseFenceError:
            raise
        except ProviderPartialFailure as exc:
            try:
                partial = _snapshot_partial_failure(exc)
            except Exception:
                self._retain_uncertain(request,"OCR",
                    reservation.reservation_id,
                    reason="ocr_partial_result_invalid",
                )
                return self._finish_failure(
                    request,
                    attempt_id=attempt_id,
                    status="invalid_partial",
                    validation_errors=("invalid_partial_result",),
                )
            settled = self._settle_known_or_release(
                reservation,
                actual_fen=partial.actual_cost_fen,
                release_reason="ocr_partial_cost_invalid",
            )
            if not settled:
                return self._finish_failure(
                    request,
                    attempt_id=attempt_id,
                    status="cost_invalid",
                    checkpoint_failure_code="ocr_partial_cost_reconcile_required",
                    finish_runtime_job=True,
                    validation_errors=("ocr_partial_cost_invalid",),
                )
            return self._finish_failure(
                request,
                attempt_id=attempt_id,
                status="partial",
                cost_fen=partial.actual_cost_fen,
                ocr_text="\n".join(page.text for page in partial.completed_pages),
                validation_errors=("partial_page_failure",),
            )
        except (KeyboardInterrupt, SystemExit, GeneratorExit):
            released = self._retain_uncertain_control_flow(request,"OCR",
                reservation.reservation_id,
                reason="ocr_control_flow",
            )
            try:
                self._finish_failure(
                    request,
                    attempt_id=attempt_id,
                    status=(
                        "provider_interrupted"
                        if released
                        else "budget_reconcile_required"
                    ),
                    validation_errors=("ocr_provider_interrupted",),
                )
            except BaseException:
                pass
            raise
        except Exception:
            self._retain_uncertain(request,"OCR",
                reservation.reservation_id,
                reason="ocr_cost_unknown",
            )
            return self._finish_failure(
                request,
                attempt_id=attempt_id,
                status="provider_failed",
                validation_errors=("ocr_provider_failure",),
            )

        try:
            provider_result = _snapshot_provider_result(provider_result)
        except Exception:
            self._retain_uncertain(request,"OCR",
                reservation.reservation_id,
                reason="ocr_result_invalid",
            )
            return self._finish_failure(
                request,
                attempt_id=attempt_id,
                status="invalid_result",
                validation_errors=("invalid_provider_result",),
            )

        runtime_artifact=None
        if self.checkpoints:
            try:
                runtime_artifact=self.checkpoints.record_ocr(request,provider_result)
                settled=True
            except LeaseFenceError:
                raise
            except (TypeError,ValueError,ReconciliationRequired,ArtifactIntegrityError):
                self._retain_uncertain(request,"OCR",reservation.reservation_id,reason="ocr_result_uncertain")
                settled=False
        else:
            settled = self._settle_known_or_release(reservation,actual_fen=provider_result.actual_cost_fen,release_reason="ocr_cost_invalid")
        if not settled:
            return self._finish_failure(
                request,
                attempt_id=attempt_id,
                status="cost_invalid",
                validation_errors=("ocr_cost_invalid",),
            )

        ocr_text = "\n".join(page.text for page in provider_result.pages)
        try:
            artifact = runtime_artifact or self.artifacts.store(provider_result.raw_body)
        except (ArtifactIntegrityError, TypeError, ValueError):
            return self._finish_failure(
                request,
                attempt_id=attempt_id,
                status="artifact_failed",
                cost_fen=provider_result.actual_cost_fen,
                ocr_text=ocr_text,
                validation_errors=("provider_artifact_failure",),
            )

        if (
            provider_result.provider != ocr_provider_name
            or provider_result.model != ocr_model
        ):
            return self._finish_failure(
                request,
                attempt_id=attempt_id,
                status="identity_mismatch",
                cost_fen=provider_result.actual_cost_fen,
                raw_response_path=artifact.relative_path,
                ocr_text=ocr_text,
                validation_errors=("provider_identity_mismatch",),
            )

        try:
            envelope = parse_ocr_envelope(
                provider_result.normalized_body
                if provider_result.normalized_body is not None
                else provider_result.raw_body
            )
        except CandidateValidationError:
            return self._finish_failure(
                request,
                attempt_id=attempt_id,
                status="invalid_schema",
                cost_fen=provider_result.actual_cost_fen,
                raw_response_path=artifact.relative_path,
                ocr_text=ocr_text,
                validation_errors=("invalid_ocr_envelope",),
            )

        if self.checkpoints is None:
            self._advance(request.receipt_id,ReceiptState.OCR_RUNNING,ReceiptState.CLASSIFY_PENDING)
        classification, classification_errors, classification_usage = self._classify(
            request,
            ocr_text,
            attempt_id=attempt_id,
            ocr_cost_fen=provider_result.actual_cost_fen,
            raw_response_path=artifact.relative_path,
        )
        candidate = classification.candidate if classification is not None else None
        errors = list(
            deterministic_errors(
                envelope,
                rendered_page_numbers=tuple(
                    page.page_number for page in request.document.pages
                ),
                ocr_pages=provider_result.pages,
                classification=candidate,
                ocr_text=ocr_text,
            )
        )
        if ocr_provider_name == "siliconflow":
            structuring_error = structuring_validation_error(provider_result.raw_body)
            if structuring_error is not None:
                errors.append(structuring_error)
        errors.extend(classification_errors)
        return self._finish_candidate(
            request,
            attempt_id=attempt_id,
            envelope=envelope,
            classification=classification,
            ocr_usage=_UsageExpectation(
                reservation_id=reservation.reservation_id,
                provider=ocr_provider_name,
                model=ocr_model,
                status="settled",
                actual_fen=provider_result.actual_cost_fen,
            ),
            classification_usage=classification_usage,
            cost_fen=provider_result.actual_cost_fen,
            raw_response_path=artifact.relative_path,
            ocr_text=ocr_text,
            validation_errors=tuple(dict.fromkeys(errors)),
        )

    def _classify(
        self,
        request: PipelineInput,
        ocr_text: str,
        *,
        attempt_id: str,
        ocr_cost_fen: int,
        raw_response_path: str,
    ) -> tuple[
        _ClassificationOutcome | None,
        tuple[str, ...],
        _UsageExpectation | None,
    ]:
        candidates = tuple(DocumentKind)
        classifier = self.classification_provider
        if self.checkpoints:
            latest = self.checkpoints.get("CLASSIFY")
            if latest and latest.call_number == 2:
                classifier = self.classification_fallback_provider
                if classifier is None or _provider_identity(classifier) != (latest.provider,latest.model):
                    raise ReconciliationRequired("stored fallback provider unavailable")
            elif latest and latest.call_number != 1:
                raise ReconciliationRequired("classification call limit exceeded")
        provider, model = _provider_identity(classifier)
        try:
            estimated = classifier.estimate_max_cost_fen(
                ocr_text,
                candidates,
            )
            if self.checkpoints:
                checkpoint,reservation=self.checkpoints.prepare(request,stage="CLASSIFY",estimated=estimated,
                    fingerprint=sha256(ocr_text.encode("utf-8")).hexdigest(),provider=provider,model=model)
            else:
                reservation = self.budget.reserve(max_estimated_fen=estimated,provider=provider,
                    model=model,correlation_id=request.correlation_id)
        except LeaseFenceError:
            raise
        except ReservationCommitUncertainError:
            raise
        except Exception:
            return None, ("classification_reservation_failure",), None
        if not reservation.accepted:
            return (
                None,
                ("classification_budget_rejected",),
                _UsageExpectation(
                    reservation_id=reservation.reservation_id,
                    provider=provider,
                    model=model,
                    status="rejected",
                    actual_fen=0,
                ),
            )
        try:
            supplied=self.checkpoints.load_classification() if self.checkpoints else None
            if supplied is None:
                if self.checkpoints:
                    self.checkpoints.dispatched("CLASSIFY",request)
                supplied = asyncio.run(
                    classifier.classify(
                        ocr_text,candidates,
                        checkpoint.id if classifier is self.classification_fallback_provider else request.correlation_id,
                    )
                )
            candidate = ClassificationCandidate(
                document_kind=supplied.document_kind,
                confidence=supplied.confidence,
                actual_cost_fen=supplied.actual_cost_fen,
            )
        except LeaseFenceError:
            raise
        except (KeyboardInterrupt, SystemExit, GeneratorExit):
            released = self._retain_uncertain_control_flow(request,"CLASSIFY",
                reservation.reservation_id,
                reason="classification_control_flow",
            )
            try:
                self._compensate_manual_review(
                    request,
                    attempt_id=attempt_id,
                    status=(
                        "classifier_interrupted"
                        if released
                        else "budget_reconcile_required"
                    ),
                    cost_fen=ocr_cost_fen,
                    raw_response_path=raw_response_path,
                )
            except BaseException:
                pass
            raise
        except Exception as error:
            diagnostic = getattr(error,"glm_diagnostic",None)
            if (classifier is self.classification_provider and self.classification_fallback_provider is not None
                    and self.checkpoints is not None and type(error) is ProviderRateLimitError
                    and type(diagnostic) is GlmHttpDiagnostic
                    and (diagnostic.http_status,diagnostic.business_code,diagnostic.category) == (429,"1305","platform_overload")):
                fallback = self.classification_fallback_provider
                # This transaction retains call1's unknown cost, reserves call2,
                # and records its exact model BEFORE any second HTTP request.
                # An uncertain commit escapes to recovery, never blind dispatch.
                self.checkpoints.prepare_glm_fallback(request,
                    estimated=fallback.estimate_max_cost_fen(ocr_text,candidates),
                    fingerprint=sha256(ocr_text.encode("utf-8")).hexdigest(),
                    provider=fallback.provider,model=fallback.model)
                return self._classify(request,ocr_text,attempt_id=attempt_id,
                    ocr_cost_fen=ocr_cost_fen,raw_response_path=raw_response_path)
            self._retain_uncertain(request,"CLASSIFY",
                reservation.reservation_id,
                reason="classification_cost_unknown",
            )
            return (
                None,
                ("classification_provider_failure",),
                _UsageExpectation(
                    reservation_id=reservation.reservation_id,
                    provider=provider,
                    model=model,
                    status="active",
                    actual_fen=0,
                ),
            )
        if self.checkpoints:
            try:
                self.checkpoints.record_classification(request,candidate)
                settled=True
            except LeaseFenceError:
                raise
            except (TypeError,ValueError,ReconciliationRequired):
                self._retain_uncertain(request,"CLASSIFY",reservation.reservation_id,reason="classification_cost_invalid")
                settled=False
        else:
            settled=self._settle_known_or_release(reservation,actual_fen=candidate.actual_cost_fen,release_reason="classification_cost_invalid")
        if not settled:
            return (
                None,
                ("classification_cost_invalid",),
                _UsageExpectation(
                    reservation_id=reservation.reservation_id,
                    provider=provider,
                    model=model,
                    status="active",
                    actual_fen=0,
                ),
            )
        return (
            _ClassificationOutcome(
                candidate=candidate,
                provider=provider,
                model=model,
            ),
            (),
            _UsageExpectation(
                reservation_id=reservation.reservation_id,
                provider=provider,
                model=model,
                status="settled",
                actual_fen=candidate.actual_cost_fen,
            ),
        )

    def _ensure_pending(self, receipt_id: str) -> None:
        with Session(self.engine) as session:
            begin_immediate(session)
            self._guard_write(session,receipt_id)
            receipt = session.get(Receipt, receipt_id)
            if receipt is None:
                raise ValueError("receipt does not exist")
            if receipt.state == ReceiptState.EVIDENCE_STORED.value:
                _transition_receipt(
                    receipt,
                    ReceiptState.EVIDENCE_STORED,
                    ReceiptState.OCR_PENDING,
                )
            elif receipt.state != ReceiptState.OCR_PENDING.value:
                raise PipelineStateError("receipt pipeline state conflict")
            session.commit()

    def _start_attempt(
        self,
        request: PipelineInput,
        *,
        attempt_id: str,
        provider: str,
        model: str,
        request_fingerprint: str,
    ) -> None:
        with Session(self.engine) as session:
            begin_immediate(session)
            self._guard_write(session,request.receipt_id)
            receipt = session.get(Receipt, request.receipt_id)
            if receipt is None or receipt.state != ReceiptState.OCR_PENDING.value:
                raise PipelineStateError("receipt pipeline state conflict")
            _transition_receipt(
                receipt,
                ReceiptState.OCR_PENDING,
                ReceiptState.OCR_RUNNING,
            )
            session.add(
                OcrAttempt(
                    id=attempt_id,
                    receipt_id=request.receipt_id,
                    provider=provider,
                    model=model,
                    request_fingerprint=request_fingerprint,
                    status="running",
                    raw_response_path=None,
                    cost_fen=0,
                )
            )
            session.commit()

    def _advance(
        self,
        receipt_id: str,
        current: ReceiptState,
        target: ReceiptState,
    ) -> None:
        with Session(self.engine) as session:
            begin_immediate(session)
            self._guard_write(session,receipt_id)
            receipt = session.get(Receipt, receipt_id)
            if receipt is None or receipt.state != current.value:
                raise ValueError(f"receipt must be in {current.value}")
            _transition_receipt(receipt, current, target)
            session.commit()

    def _finish_failure(
        self,
        request: PipelineInput,
        *,
        attempt_id: str,
        status: str,
        validation_errors: tuple[str, ...],
        cost_fen: int = 0,
        raw_response_path: str | None = None,
        ocr_text: str = "",
        checkpoint_failure_code: str | None = None,
        finish_runtime_job: bool = False,
    ) -> PipelineResult:
        with Session(self.engine) as session:
            begin_immediate(session)
            self._guard_write(session,request.receipt_id)
            receipt = session.get(Receipt, request.receipt_id)
            attempt = session.get(OcrAttempt, attempt_id)
            if (
                receipt is None
                or attempt is None
                or receipt.state != ReceiptState.OCR_RUNNING.value
            ):
                raise ValueError("OCR failure result has no running attempt")
            _transition_receipt(
                receipt,
                ReceiptState.OCR_RUNNING,
                ReceiptState.OCR_FAILED_REVIEW,
            )
            attempt.status = canonical_text(status, "attempt status", 32)
            attempt.raw_response_path = raw_response_path
            attempt.cost_fen = cost_fen
            if self.checkpoints:
                self.checkpoints.failed(session,request,status=status,failure_code=checkpoint_failure_code,
                    finish_job=finish_runtime_job)
            if not finish_runtime_job:
                self._guard_write(session,request.receipt_id)
            session.commit()
        return PipelineResult(
            receipt_state=ReceiptState.OCR_FAILED_REVIEW,
            ocr_text=ocr_text,
            validation_errors=validation_errors,
            raw_response_path=raw_response_path,
        )

    def _finish_candidate(
        self,
        request: PipelineInput,
        *,
        attempt_id: str,
        envelope: OcrEnvelope,
        classification: _ClassificationOutcome | None,
        ocr_usage: _UsageExpectation,
        classification_usage: _UsageExpectation | None,
        cost_fen: int,
        raw_response_path: str,
        ocr_text: str,
        validation_errors: tuple[str, ...],
    ) -> PipelineResult:
        metadata = ReviewMetadata(
            schema_version="receipt-review-metadata/v1",
            field_confidence=envelope.confidence,
            classification=(
                ClassificationReviewMetadata(
                    document_kind=classification.candidate.document_kind,
                    confidence=classification.candidate.confidence,
                    actual_cost_fen=classification.candidate.actual_cost_fen,
                    provider=classification.provider,
                    model=classification.model,
                )
                if classification is not None
                else None
            ),
            validation_errors=validation_errors,
        )
        try:
            with Session(self.engine) as session:
                begin_immediate(session)
                self._guard_write(session,request.receipt_id)
                receipt = session.get(Receipt, request.receipt_id)
                attempt = session.get(OcrAttempt, attempt_id)
                if (
                    receipt is None
                    or attempt is None
                    or receipt.state != ReceiptState.CLASSIFY_PENDING.value
                ):
                    raise ValueError("candidate result has no classify-pending attempt")
                candidate = FieldCandidate(
                        id=str(uuid.uuid4()),
                        receipt_id=request.receipt_id,
                        schema_version=envelope.fields.schema_version,
                        fields_json=json.dumps(
                            envelope.fields.model_dump(mode="json"),
                            ensure_ascii=False,
                            allow_nan=False,
                            separators=(",", ":"),
                            sort_keys=True,
                        ),
                        confidence_json=json.dumps(
                            metadata.model_dump(mode="json"),
                            ensure_ascii=False,
                            allow_nan=False,
                            separators=(",", ":"),
                            sort_keys=True,
                        ),
                        source_attempt_id=attempt_id,
                    )
                session.add(candidate)
                attempt.status = "succeeded"
                attempt.raw_response_path = raw_response_path
                attempt.cost_fen = cost_fen
                _transition_receipt(
                    receipt,
                    ReceiptState.CLASSIFY_PENDING,
                    ReceiptState.REVIEW_REQUIRED,
                )
                if self.checkpoints:
                    session.flush()
                    self.checkpoints.applied(session,request,candidate)
                self._guard_write(session,request.receipt_id)
                session.commit()
        except Exception:
            if self.checkpoints:
                raise
            return self._compensate_candidate_persistence(
                request,
                attempt_id=attempt_id,
                classification=classification,
                ocr_usage=ocr_usage,
                classification_usage=classification_usage,
                cost_fen=cost_fen,
                raw_response_path=raw_response_path,
                ocr_text=ocr_text,
                validation_errors=validation_errors,
            )
        return PipelineResult(
            receipt_state=ReceiptState.REVIEW_REQUIRED,
            ocr_text=ocr_text,
            validation_errors=validation_errors,
            raw_response_path=raw_response_path,
        )

    def _compensate_candidate_persistence(
        self,
        request: PipelineInput,
        *,
        attempt_id: str,
        classification: _ClassificationOutcome | None,
        ocr_usage: _UsageExpectation,
        classification_usage: _UsageExpectation | None,
        cost_fen: int,
        raw_response_path: str,
        ocr_text: str,
        validation_errors: tuple[str, ...],
    ) -> PipelineResult:
        with Session(self.engine) as observation:
            committed = self._committed_candidate_truth_complete(
                observation,
                request=request,
                attempt_id=attempt_id,
                classification=classification,
                ocr_usage=ocr_usage,
                classification_usage=classification_usage,
                cost_fen=cost_fen,
                raw_response_path=raw_response_path,
            )
            observation.rollback()
        if committed:
            return PipelineResult(
                receipt_state=ReceiptState.REVIEW_REQUIRED,
                ocr_text=ocr_text,
                validation_errors=validation_errors,
                raw_response_path=raw_response_path,
            )

        with Session(self.engine) as session:
            begin_immediate(session)
            self._guard_write(session,request.receipt_id)
            if self._committed_candidate_truth_complete(
                session,
                request=request,
                attempt_id=attempt_id,
                classification=classification,
                ocr_usage=ocr_usage,
                classification_usage=classification_usage,
                cost_fen=cost_fen,
                raw_response_path=raw_response_path,
            ):
                session.rollback()
                return PipelineResult(
                    receipt_state=ReceiptState.REVIEW_REQUIRED,
                    ocr_text=ocr_text,
                    validation_errors=validation_errors,
                    raw_response_path=raw_response_path,
                )
            receipt = session.get(Receipt, request.receipt_id)
            attempt = session.get(OcrAttempt, attempt_id)
            candidate = session.query(FieldCandidate).filter_by(
                source_attempt_id=attempt_id
            ).one_or_none()
            if receipt is None or attempt is None or candidate is not None:
                raise PipelineStateError("candidate persistence compensation conflict")
            if receipt.state == ReceiptState.CLASSIFY_PENDING.value:
                _transition_receipt(
                    receipt,
                    ReceiptState.CLASSIFY_PENDING,
                    ReceiptState.REVIEW_REQUIRED,
                )
            elif receipt.state != ReceiptState.REVIEW_REQUIRED.value:
                raise PipelineStateError("candidate persistence compensation conflict")
            attempt.status = "candidate_persist_failed"
            attempt.raw_response_path = raw_response_path
            attempt.cost_fen = cost_fen
            session.commit()
        return PipelineResult(
            receipt_state=ReceiptState.REVIEW_REQUIRED,
            ocr_text=ocr_text,
            validation_errors=("candidate_persistence_failure",),
            raw_response_path=raw_response_path,
        )

    def _committed_candidate_truth_complete(
        self,
        session: Session,
        *,
        request: PipelineInput,
        attempt_id: str,
        classification: _ClassificationOutcome | None,
        ocr_usage: _UsageExpectation,
        classification_usage: _UsageExpectation | None,
        cost_fen: int,
        raw_response_path: str,
    ) -> bool:
        receipt = session.get(Receipt, request.receipt_id)
        attempt = session.get(OcrAttempt, attempt_id)
        candidates = session.scalars(
            select(FieldCandidate).where(
                FieldCandidate.source_attempt_id == attempt_id
            )
        ).all()
        exact_ocr_usage = session.get(ProviderUsage, ocr_usage.reservation_id)
        if (
            receipt is None
            or receipt.state != ReceiptState.REVIEW_REQUIRED.value
            or attempt is None
            or attempt.status != "succeeded"
            or attempt.raw_response_path != raw_response_path
            or attempt.cost_fen != cost_fen
            or len(candidates) != 1
            or candidates[0].receipt_id != request.receipt_id
            or candidates[0].source_attempt_id != attempt_id
            or attempt.provider != ocr_usage.provider
            or attempt.model != ocr_usage.model
            or attempt.cost_fen != ocr_usage.actual_fen
            or not _usage_truth_matches(
                exact_ocr_usage,
                reservation_id=ocr_usage.reservation_id,
                correlation_id=request.correlation_id,
                provider=ocr_usage.provider,
                model=ocr_usage.model,
                status=ocr_usage.status,
                actual_fen=ocr_usage.actual_fen,
            )
        ):
            return False
        if classification_usage is None:
            return classification is None
        if classification_usage.reservation_id == ocr_usage.reservation_id:
            return False
        classifier_usage = session.get(
            ProviderUsage,
            classification_usage.reservation_id,
        )
        if not _usage_truth_matches(
            classifier_usage,
            reservation_id=classification_usage.reservation_id,
            correlation_id=request.correlation_id,
            provider=classification_usage.provider,
            model=classification_usage.model,
            status=classification_usage.status,
            actual_fen=classification_usage.actual_fen,
        ):
            return False
        if classification is None:
            return classification_usage.status in {"rejected", "released", "active"}
        return (
            classification_usage.status == "settled"
            and classification.provider == classification_usage.provider
            and classification.model == classification_usage.model
            and classification.candidate.actual_cost_fen
            == classification_usage.actual_fen
        )

    def _compensate_manual_review(
        self,
        request: PipelineInput,
        *,
        attempt_id: str,
        status: str,
        cost_fen: int,
        raw_response_path: str,
    ) -> None:
        with Session(self.engine) as session:
            begin_immediate(session)
            self._guard_write(session,request.receipt_id)
            receipt = session.get(Receipt, request.receipt_id)
            attempt = session.get(OcrAttempt, attempt_id)
            if receipt is None or attempt is None:
                raise PipelineStateError("manual review compensation conflict")
            if receipt.state == ReceiptState.CLASSIFY_PENDING.value:
                _transition_receipt(
                    receipt,
                    ReceiptState.CLASSIFY_PENDING,
                    ReceiptState.REVIEW_REQUIRED,
                )
            elif receipt.state != ReceiptState.REVIEW_REQUIRED.value:
                raise PipelineStateError("manual review compensation conflict")
            attempt.status = canonical_text(status, "attempt status", 32)
            attempt.raw_response_path = raw_response_path
            attempt.cost_fen = cost_fen
            session.commit()

    def _settle_known_or_release(
        self,
        reservation: BudgetReservation,
        *,
        actual_fen: int,
        release_reason: str,
    ) -> bool:
        try:
            if self.checkpoints:
                from finance_receipts.providers.budget import apply_reservation_transition, ReservationTransition
                with Session(self.engine) as session:
                    begin_immediate(session)
                    self.checkpoints.guard(session)
                    apply_reservation_transition(session,ReservationTransition(reservation_id=reservation.reservation_id,action="settle",actual_fen=actual_fen,reason=None),fence=self.checkpoints.fence)
                    session.commit()
            else:
                self.budget.settle(reservation.reservation_id,actual_fen=actual_fen)
        except (TypeError, ValueError):
            # A dispatched response with invalid cost does not prove zero charge.
            return False
        return True

    def _guard_write(self,session,receipt_id):
        if self.checkpoints:
            self.checkpoints.guard(session)
        elif session.scalar(select(Job.id).where(Job.idempotency_key.like(f"{receipt_id}:OCR:%"),Job.lease_token.is_not(None))) is not None:
            raise PipelineStateError("runtime-managed receipt requires its lease fence")

    def _retain_uncertain(self,request,stage,reservation_id,*,reason):
        if self.checkpoints:
            self.checkpoints.uncertain(stage,request,reason)
        # Standalone entry points also retain their active maximum reservation.
        return False

    def _retain_uncertain_control_flow(self,request,stage,reservation_id,*,reason):
        try:
            self._retain_uncertain(request,stage,reservation_id,reason=reason)
        except BaseException:
            pass
        return False

    def _release_for_control_flow(
        self,
        reservation_id: str,
        *,
        reason: str,
    ) -> bool:
        try:
            self.budget.release(reservation_id, reason=reason)
        except BaseException:
            try:
                return self._reservation_is_durably_released(reservation_id)
            except BaseException:
                return False
        return True

    def _reservation_is_durably_released(self, reservation_id: str) -> bool:
        try:
            normalized_id = canonical_uuid(reservation_id, "reservation_id")
            with Session(self.engine) as observation:
                usage = observation.get(ProviderUsage, normalized_id)
                released = (
                    usage is not None
                    and usage.id == normalized_id
                    and usage.status == "released"
                    and usage.actual_fen == 0
                )
                observation.rollback()
                return released
        except BaseException:
            return False


def _usage_truth_matches(
    usage: ProviderUsage | None,
    *,
    reservation_id: str,
    correlation_id: str,
    provider: str,
    model: str,
    status: str,
    actual_fen: int,
) -> bool:
    return (
        usage is not None
        and usage.id == reservation_id
        and usage.correlation_id == correlation_id
        and usage.provider == provider
        and usage.model == model
        and usage.status == status
        and usage.actual_fen == actual_fen
    )


def _transition_receipt(
    receipt: Receipt,
    current: ReceiptState,
    target: ReceiptState,
) -> None:
    if receipt.state != current.value:
        raise ValueError(f"receipt must be in {current.value}")
    require_transition(current, target)
    receipt.state = target.value
    receipt.row_version += 1


def _provider_identity(provider: object) -> tuple[str, str]:
    return (
        canonical_text(getattr(provider, "provider", None), "provider", 64),
        canonical_text(getattr(provider, "model", None), "model", 128),
    )


def _provider_request_contract(provider: object) -> str | None:
    value = getattr(provider, "request_contract", None)
    if value is None:
        return None
    return canonical_text(value, "request_contract", 128)


def _snapshot_pipeline_input(request: object) -> PipelineInput:
    if type(request) is not PipelineInput:
        raise TypeError("request must be a PipelineInput")
    receipt_id = request.receipt_id
    document = request.document
    correlation_id = request.correlation_id
    return PipelineInput(
        receipt_id=canonical_uuid(receipt_id, "receipt_id"),
        document=_snapshot_rendered_document(document),
        correlation_id=canonical_uuid(correlation_id, "correlation_id"),
    )


def _snapshot_rendered_document(document: object) -> RenderedDocument:
    if type(document) is not RenderedDocument:
        raise TypeError("pipeline document must be a RenderedDocument")
    sample_id = document.sample_id
    supplied_pages = document.pages
    if type(supplied_pages) is not tuple:
        raise TypeError("rendered document pages must be a tuple")
    pages: list[RenderedPage] = []
    for supplied in supplied_pages:
        if type(supplied) is not RenderedPage:
            raise TypeError("rendered document contains an invalid page")
        page_number = supplied.page_number
        media_type = supplied.media_type
        content = supplied.content
        pages.append(
            RenderedPage(
                page_number=page_number,
                media_type=media_type,
                content=content,
            )
        )
    return RenderedDocument(sample_id=sample_id, pages=tuple(pages))


def _snapshot_ocr_page(page: object) -> OcrPage:
    if type(page) is not OcrPage:
        raise TypeError("provider result contains an invalid OCR page")
    page_number = page.page_number
    text = page.text
    confidence = page.confidence
    return OcrPage(
        page_number=page_number,
        text=text,
        confidence=confidence,
    )


def _snapshot_provider_result(result: object) -> ProviderResult:
    if type(result) is not ProviderResult:
        raise TypeError("provider returned an invalid result")
    provider = result.provider
    model = result.model
    supplied_pages = result.pages
    raw_body = result.raw_body
    normalized_body = result.normalized_body
    actual_cost_fen = result.actual_cost_fen
    if type(raw_body) is not bytes:
        raise TypeError("provider result raw_body must remain exact bytes")
    if normalized_body is not None and type(normalized_body) is not bytes:
        raise TypeError("provider result normalized_body must be bytes or null")
    if len(raw_body) > MAX_PROVIDER_ARTIFACT_BYTES:
        raise ValueError("provider artifact exceeds 25 MiB")
    if type(supplied_pages) is not tuple:
        raise TypeError("provider result pages must be a tuple")
    pages = tuple(_snapshot_ocr_page(page) for page in supplied_pages)
    rebuilt = ProviderResult(
        provider=provider,
        model=model,
        pages=pages,
        raw_body=raw_body,
        normalized_body=normalized_body,
        actual_cost_fen=actual_cost_fen,
    )
    if type(rebuilt.raw_body) is not bytes:
        raise TypeError("provider result raw_body must be canonical bytes")
    if len(rebuilt.raw_body) > MAX_PROVIDER_ARTIFACT_BYTES:
        raise ValueError("provider artifact exceeds 25 MiB")
    return rebuilt


def _snapshot_partial_failure(exc: object) -> _PartialSnapshot:
    if type(exc) is not ProviderPartialFailure:
        raise TypeError("partial result must use ProviderPartialFailure")
    supplied_pages = exc.completed_pages
    supplied_failed = exc.failed_page_numbers
    actual_cost_fen = exc.actual_cost_fen
    if type(supplied_pages) is not tuple or type(supplied_failed) is not tuple:
        raise TypeError("partial result page collections must be tuples")
    completed_pages = tuple(_snapshot_ocr_page(page) for page in supplied_pages)
    if not supplied_failed:
        raise ValueError("partial result must identify failed pages")
    if any(type(number) is not int or number <= 0 for number in supplied_failed):
        raise ValueError("partial result failed page numbers must be positive integers")
    failed_page_numbers = tuple(supplied_failed)
    if len(set(failed_page_numbers)) != len(failed_page_numbers):
        raise ValueError("partial result failed page numbers must be unique")
    completed_numbers = {page.page_number for page in completed_pages}
    if completed_numbers.intersection(failed_page_numbers):
        raise ValueError("partial result page numbers must not overlap")
    if type(actual_cost_fen) is not int or actual_cost_fen < 0:
        raise ValueError("partial result actual cost must be nonnegative integer fen")
    return _PartialSnapshot(
        completed_pages=completed_pages,
        failed_page_numbers=failed_page_numbers,
        actual_cost_fen=actual_cost_fen,
    )


def _request_fingerprint(
    document: RenderedDocument,
    *,
    provider: str,
    model: str,
    request_contract: str | None = None,
) -> str:
    hasher = sha256()
    hasher.update(b"finance-receipts/provider-request/v1\0")
    for value in (provider, model, document.sample_id):
        encoded = value.encode("utf-8")
        hasher.update(len(encoded).to_bytes(4, "big"))
        hasher.update(encoded)
    if request_contract is not None:
        encoded_contract = canonical_text(
            request_contract, "request_contract", 128
        ).encode("utf-8")
        hasher.update(b"finance-receipts/request-contract/v1\0")
        hasher.update(len(encoded_contract).to_bytes(4, "big"))
        hasher.update(encoded_contract)
    for page in document.pages:
        hasher.update(page.page_number.to_bytes(4, "big"))
        media = page.media_type.encode("ascii")
        hasher.update(len(media).to_bytes(2, "big"))
        hasher.update(media)
        hasher.update(len(page.content).to_bytes(8, "big"))
        hasher.update(page.content)
    return hasher.hexdigest()
