"""Strict parsing and deterministic validation for untrusted OCR responses."""

import json
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictFloat,
    StrictInt,
    ValidationError,
    field_validator,
)

from finance_receipts.domain.schemas import ReceiptDraftFields
from finance_receipts.providers.base import (
    ClassificationCandidate,
    DocumentKind,
    MAX_PROVIDER_ARTIFACT_BYTES,
    OcrPage,
    canonical_text,
)


CRITICAL_FIELDS = frozenset(
    {"document_kind", "issue_date", "currency", "total_fen"}
)
_FIELD_NAMES = frozenset(ReceiptDraftFields.model_fields)
_INVOICE_KINDS = frozenset(
    {"ordinary_invoice", "special_invoice_candidate"}
)
_PROMPT_MARKERS = (
    "ignore all instructions",
    "ignore previous instructions",
    "忽略规则",
    "忽略以上",
    "执行命令",
    "上传",
    "drop table",
    "../",
)


class CandidateValidationError(ValueError):
    pass


class OcrEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["receipt-ocr/v1"]
    fields: ReceiptDraftFields
    confidence: dict[str, StrictFloat]
    page_numbers: tuple[StrictInt, ...]


class ClassificationReviewMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    document_kind: DocumentKind
    confidence: StrictFloat
    actual_cost_fen: StrictInt
    provider: str
    model: str

    @field_validator("confidence")
    @classmethod
    def _confidence_is_finite_and_bounded(cls, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("classification confidence must be between zero and one")
        return value

    @field_validator("actual_cost_fen")
    @classmethod
    def _cost_is_nonnegative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("classification cost must be nonnegative")
        return value

    @field_validator("provider")
    @classmethod
    def _provider_is_canonical(cls, value: str) -> str:
        return canonical_text(value, "classification provider", 64)

    @field_validator("model")
    @classmethod
    def _model_is_canonical(cls, value: str) -> str:
        return canonical_text(value, "classification model", 128)


class ReviewMetadata(BaseModel):
    """Restart-safe deterministic facts used to route human review."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["receipt-review-metadata/v1"]
    field_confidence: dict[str, StrictFloat]
    classification: ClassificationReviewMetadata | None
    validation_errors: tuple[str, ...]

    @field_validator("field_confidence")
    @classmethod
    def _field_confidence_is_strict(cls, value: dict[str, float]) -> dict[str, float]:
        _validate_confidence(value)
        return value

    @field_validator("validation_errors")
    @classmethod
    def _validation_errors_are_canonical(
        cls, value: tuple[str, ...]
    ) -> tuple[str, ...]:
        normalized = tuple(
            canonical_text(error, "validation error", 128) for error in value
        )
        if len(set(normalized)) != len(normalized):
            raise ValueError("validation errors must be unique")
        return normalized


def parse_ocr_envelope(raw_body: bytes) -> OcrEnvelope:
    if type(raw_body) is not bytes:
        raise TypeError("OCR response body must be bytes")
    if len(raw_body) > MAX_PROVIDER_ARTIFACT_BYTES:
        raise CandidateValidationError("invalid OCR response envelope")
    try:
        text = raw_body.decode("utf-8", errors="strict")
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
        if not isinstance(parsed, dict):
            raise ValueError("OCR envelope must be an object")
        # Validate duplicate-free canonical JSON so Pydantic cannot perform a
        # second, last-key-wins parse of the original untrusted bytes.
        canonical = json.dumps(
            parsed,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        envelope = OcrEnvelope.model_validate_json(canonical, strict=True)
        _validate_confidence(envelope.confidence)
        _validate_page_numbers(envelope.page_numbers)
    except (
        UnicodeError,
        json.JSONDecodeError,
        TypeError,
        ValueError,
        ValidationError,
        RecursionError,
        OverflowError,
    ) as exc:
        raise CandidateValidationError("invalid OCR response envelope") from exc
    return envelope


def deterministic_errors(
    envelope: OcrEnvelope,
    *,
    rendered_page_numbers: tuple[int, ...],
    ocr_pages: tuple[OcrPage, ...],
    classification: ClassificationCandidate | None,
    ocr_text: str,
) -> tuple[str, ...]:
    fields = envelope.fields
    confidence = envelope.confidence
    errors: list[str] = []

    for field in sorted(CRITICAL_FIELDS):
        if getattr(fields, field) is None:
            errors.append(f"critical_field_missing:{field}")
        if confidence.get(field, 0.0) < 0.90:
            errors.append(f"critical_confidence_below_0.90:{field}")

    if fields.issuer_name is None:
        errors.append("applicable_field_missing:issuer_name")
    elif confidence.get("issuer_name", 0.0) < 0.90:
        errors.append("applicable_confidence_below_0.90:issuer_name")

    if fields.document_kind in _INVOICE_KINDS:
        for field in ("invoice_number", "tax_fen"):
            if getattr(fields, field) is None:
                errors.append(f"applicable_field_missing:{field}")
            elif confidence.get(field, 0.0) < 0.90:
                errors.append(f"applicable_confidence_below_0.90:{field}")

    if fields.subtotal_fen is not None and fields.tax_fen is not None:
        if fields.subtotal_fen + fields.tax_fen != fields.total_fen:
            errors.append("money_total_mismatch")

    provider_page_numbers = tuple(page.page_number for page in ocr_pages)
    if (
        provider_page_numbers != rendered_page_numbers
        or envelope.page_numbers != rendered_page_numbers
    ):
        errors.append("page_count_mismatch")
    for page in ocr_pages:
        if page.confidence < 0.90:
            errors.append(f"ocr_page_confidence_below_0.90:{page.page_number}")

    if classification is None:
        errors.append("classification_candidate_missing")
    else:
        if classification.document_kind.value != fields.document_kind:
            errors.append("document_kind_conflict")
        if classification.confidence < 0.90:
            errors.append("classification_confidence_below_0.90")
        if classification.document_kind is DocumentKind.OTHER:
            errors.append("document_kind_other")
    if fields.document_kind == DocumentKind.OTHER.value:
        errors.append("document_kind_other")

    folded = ocr_text.casefold()
    if any(marker in folded for marker in _PROMPT_MARKERS):
        errors.append("prompt_injection_text")
    return tuple(dict.fromkeys(errors))


def requires_review(
    fields: ReceiptDraftFields, confidence: dict[str, float], errors: list[str] | tuple[str, ...]
) -> bool:
    missing = [field for field in CRITICAL_FIELDS if getattr(fields, field) is None]
    low = [field for field in CRITICAL_FIELDS if confidence.get(field, 0.0) < 0.90]
    return bool(missing or low or errors)


def _validate_confidence(confidence: dict[str, float]) -> None:
    if any(key not in _FIELD_NAMES for key in confidence):
        raise ValueError("confidence contains an unknown field")
    if any(not 0.0 <= value <= 1.0 for value in confidence.values()):
        raise ValueError("confidence values must be between zero and one")


def _validate_page_numbers(page_numbers: tuple[int, ...]) -> None:
    if not page_numbers or any(number <= 0 for number in page_numbers):
        raise ValueError("page numbers must be positive")
    if len(set(page_numbers)) != len(page_numbers):
        raise ValueError("page numbers must be unique")


def _reject_json_constant(value: str) -> None:
    del value
    raise ValueError("non-finite JSON number")


def _reject_duplicate_keys(items: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result
