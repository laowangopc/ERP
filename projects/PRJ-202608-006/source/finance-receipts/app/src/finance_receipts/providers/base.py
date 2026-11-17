"""Narrow, immutable contracts for Stage 0 OCR and classification providers."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from math import isfinite
from typing import Protocol, runtime_checkable
import uuid


_MEDIA_TYPES = frozenset({"image/png", "image/jpeg"})
MAX_PROVIDER_ARTIFACT_BYTES = 25 * 1024 * 1024


class DocumentKind(Enum):
    ORDINARY_INVOICE = "ordinary_invoice"
    SPECIAL_INVOICE_CANDIDATE = "special_invoice_candidate"
    TRANSPORT = "transport"
    HOTEL_DINING = "hotel_dining"
    RETAIL_OFFICE_PLATFORM = "retail_office_platform"
    BANK_PAYMENT = "bank_payment"
    OTHER = "other"


@dataclass(frozen=True, init=False)
class RenderedPage:
    """One in-memory rendered page; paths and URLs are intentionally absent."""

    page_number: int
    media_type: str
    content: bytes

    def __init__(
        self,
        *,
        page_number: int,
        media_type: str,
        content: bytes | bytearray | memoryview,
    ) -> None:
        number = _positive_integer(page_number, "page_number")
        if type(media_type) is not str:
            raise TypeError("media_type must be text")
        if media_type not in _MEDIA_TYPES:
            raise ValueError("media_type is not allowlisted")
        if not isinstance(content, (bytes, bytearray, memoryview)):
            raise TypeError("rendered page content must be bytes")
        copied = bytes(content)
        if not copied:
            raise ValueError("rendered page content must not be empty")
        object.__setattr__(self, "page_number", number)
        object.__setattr__(self, "media_type", media_type)
        object.__setattr__(self, "content", copied)


@dataclass(frozen=True, init=False)
class RenderedDocument:
    """A bounded input identifier and a defensive in-memory page tuple."""

    sample_id: str
    pages: tuple[RenderedPage, ...]

    def __init__(
        self, *, sample_id: str, pages: Iterable[RenderedPage]
    ) -> None:
        normalized_id = canonical_text(sample_id, "sample_id", 64)
        copied = _typed_tuple(pages, RenderedPage, "rendered pages")
        if not copied:
            raise ValueError("rendered document must contain at least one page")
        page_numbers = tuple(page.page_number for page in copied)
        if page_numbers != tuple(range(1, len(copied) + 1)):
            raise ValueError("rendered pages must be consecutively numbered from one")
        object.__setattr__(self, "sample_id", normalized_id)
        object.__setattr__(self, "pages", copied)


@dataclass(frozen=True, init=False)
class OcrPage:
    page_number: int
    text: str
    confidence: float

    def __init__(self, *, page_number: int, text: str, confidence: float) -> None:
        number = _positive_integer(page_number, "page_number")
        normalized_text = _ocr_text(text)
        normalized_confidence = _confidence(confidence)
        object.__setattr__(self, "page_number", number)
        object.__setattr__(self, "text", normalized_text)
        object.__setattr__(self, "confidence", normalized_confidence)


class ProviderError(RuntimeError):
    """Sanitized provider failure with a stable recovery classification."""

    recoverable = False
    code = "provider_error"
    safe_message = "provider request failed"

    def __init__(self, _untrusted_message: object | None = None) -> None:
        super().__init__(self.safe_message)


class ProviderTimeoutError(ProviderError):
    recoverable = True
    code = "provider_timeout"
    safe_message = "provider timeout"


class ProviderRateLimitError(ProviderError):
    recoverable = True
    code = "provider_rate_limited"
    safe_message = "provider rate limited"


class ProviderServiceError(ProviderError):
    recoverable = True
    code = "provider_service_unavailable"
    safe_message = "provider service unavailable"


class ProviderAuthenticationError(ProviderError):
    code = "provider_authentication_failed"
    safe_message = "provider authentication failed"


class ProviderPayloadError(ProviderError):
    code = "provider_payload_invalid"
    safe_message = "provider returned an invalid payload"


class ProviderOversizeError(ProviderPayloadError):
    code = "provider_payload_oversized"
    safe_message = "provider payload exceeds the local limit"


class ProviderPartialFailure(ProviderPayloadError):
    code = "provider_partial_failure"
    safe_message = "provider failed to process all pages"

    def __init__(
        self,
        *,
        completed_pages: tuple[OcrPage, ...],
        failed_page_numbers: tuple[int, ...],
        actual_cost_fen: int,
    ) -> None:
        super().__init__()
        self.completed_pages = tuple(completed_pages)
        self.failed_page_numbers = tuple(failed_page_numbers)
        self.actual_cost_fen = actual_cost_fen


MAX_PROVIDER_API_KEY_CHARACTERS = 512


def validate_provider_api_key(value: object) -> str:
    """Accept only bounded visible ASCII without any whitespace."""

    if (
        type(value) is not str
        or not value
        or len(value) > MAX_PROVIDER_API_KEY_CHARACTERS
        or any(not 0x21 <= ord(character) <= 0x7E for character in value)
    ):
        raise ProviderAuthenticationError()
    return value


@dataclass(frozen=True, init=False)
class ProviderResult:
    provider: str
    model: str
    pages: tuple[OcrPage, ...]
    raw_body: bytes
    normalized_body: bytes | None
    actual_cost_fen: int

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        pages: Iterable[OcrPage],
        raw_body: bytes | bytearray | memoryview,
        normalized_body: bytes | bytearray | memoryview | None = None,
        actual_cost_fen: int,
    ) -> None:
        normalized_provider = canonical_text(provider, "provider", 64)
        normalized_model = canonical_text(model, "model", 128)
        if not isinstance(raw_body, (bytes, bytearray, memoryview)):
            raise TypeError("raw_body must be bytes")
        copied_raw_body = _provider_body_bytes(raw_body)
        copied_normalized_body = (
            _provider_body_bytes(normalized_body)
            if normalized_body is not None
            else None
        )
        normalized_cost = _nonnegative_integer(actual_cost_fen, "actual_cost_fen")
        copied_pages = _typed_tuple(pages, OcrPage, "OCR pages")
        if not copied_pages:
            raise ValueError("provider result must contain at least one OCR page")
        object.__setattr__(self, "provider", normalized_provider)
        object.__setattr__(self, "model", normalized_model)
        object.__setattr__(self, "pages", copied_pages)
        object.__setattr__(self, "raw_body", copied_raw_body)
        object.__setattr__(self, "normalized_body", copied_normalized_body)
        object.__setattr__(self, "actual_cost_fen", normalized_cost)


@dataclass(frozen=True, init=False)
class ClassificationCandidate:
    document_kind: DocumentKind
    confidence: float
    actual_cost_fen: int

    def __init__(
        self,
        *,
        document_kind: DocumentKind,
        confidence: float,
        actual_cost_fen: int,
    ) -> None:
        if type(document_kind) is not DocumentKind:
            raise TypeError("document_kind must be a fixed DocumentKind candidate")
        object.__setattr__(self, "document_kind", document_kind)
        object.__setattr__(self, "confidence", _confidence(confidence))
        object.__setattr__(
            self,
            "actual_cost_fen",
            _nonnegative_integer(actual_cost_fen, "actual_cost_fen"),
        )


@runtime_checkable
class OcrProvider(Protocol):
    def estimate_max_cost_fen(self, document: RenderedDocument) -> int: ...

    async def recognize(
        self, document: RenderedDocument, correlation_id: str
    ) -> ProviderResult: ...


@runtime_checkable
class ClassificationProvider(Protocol):
    """Classify only OCR text against a caller-supplied closed candidate set."""

    def estimate_max_cost_fen(
        self, ocr_text: str, candidates: tuple[DocumentKind, ...]
    ) -> int: ...

    async def classify(
        self,
        ocr_text: str,
        candidates: tuple[DocumentKind, ...],
        correlation_id: str,
    ) -> ClassificationCandidate: ...


def validate_classification_request(
    ocr_text: str,
    candidates: tuple[DocumentKind, ...],
    correlation_id: str,
) -> tuple[str, tuple[DocumentKind, ...], str]:
    text = _ocr_text(ocr_text)
    if type(candidates) is not tuple or not candidates:
        raise TypeError("classification candidates must be a non-empty tuple")
    if any(type(candidate) is not DocumentKind for candidate in candidates):
        raise TypeError("classification candidates must be fixed DocumentKind values")
    if len(set(candidates)) != len(candidates):
        raise ValueError("classification candidates must be unique")
    return text, tuple(candidates), canonical_uuid(correlation_id, "correlation_id")


def canonical_text(value: object, field: str, limit: int) -> str:
    if type(value) is not str:
        raise TypeError(f"{field} must be text")
    if not value or value != value.strip() or len(value) > limit:
        raise ValueError(f"{field} must be canonical non-empty text <= {limit}")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError(f"{field} must not contain control characters")
    return value


def canonical_uuid(value: object, field: str) -> str:
    text = canonical_text(value, field, 36)
    try:
        parsed = uuid.UUID(text)
    except ValueError as exc:
        raise ValueError(f"{field} must be a canonical UUID") from exc
    if str(parsed) != text:
        raise ValueError(f"{field} must be a canonical UUID")
    return text


def _ocr_text(value: object) -> str:
    if type(value) is not str:
        raise TypeError("OCR text must be text")
    if not value or len(value) > 100_000:
        raise ValueError("OCR text must be non-empty and at most 100000 characters")
    if "\x00" in value:
        raise ValueError("OCR text must not contain NUL")
    return value


def _typed_tuple(values: object, expected: type, field: str) -> tuple:
    if isinstance(values, (str, bytes, bytearray, memoryview, Mapping)):
        raise TypeError(f"{field} must be an iterable of {expected.__name__} values")
    try:
        copied = tuple(values)  # type: ignore[arg-type]
    except TypeError as exc:
        raise TypeError(f"{field} must be iterable") from exc
    if any(type(value) is not expected for value in copied):
        raise TypeError(f"{field} must contain only {expected.__name__} values")
    return copied


def _positive_integer(value: object, field: str) -> int:
    normalized = _nonnegative_integer(value, field)
    if normalized == 0:
        raise ValueError(f"{field} must be positive")
    return normalized


def _nonnegative_integer(value: object, field: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{field} must be an integer")
    if value < 0:
        raise ValueError(f"{field} must be nonnegative")
    return value


def _confidence(value: object) -> float:
    if type(value) not in {int, float}:
        raise TypeError("confidence must be a real number")
    normalized = float(value)
    if not isfinite(normalized) or not 0.0 <= normalized <= 1.0:
        raise ValueError("confidence must be finite and between zero and one")
    return normalized


def _provider_body_bytes(value: bytes | bytearray | memoryview) -> bytes:
    view = memoryview(value)
    try:
        byte_count = view.nbytes
        if byte_count > MAX_PROVIDER_ARTIFACT_BYTES:
            raise ValueError("provider artifact exceeds 25 MiB")
        copied = bytes(view)
    finally:
        view.release()
    if type(copied) is not bytes or len(copied) != byte_count:
        raise ValueError("provider artifact byte count changed during copy")
    if len(copied) > MAX_PROVIDER_ARTIFACT_BYTES:
        raise ValueError("provider artifact exceeds 25 MiB")
    return copied
