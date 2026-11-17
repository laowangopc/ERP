"""Bounded verified bytes and raster views; never trust a client path."""
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import base64
import os
import stat
import uuid
import pymupdf
from PIL import Image
from sqlalchemy.orm import Session
from finance_receipts.ingest.evidence_store import EvidenceStore, EvidenceIntegrityError
from finance_receipts.ingest.file_validation import MAX_FILE_BYTES, MAX_PDF_PAGES, MAX_IMAGE_PIXELS
from finance_receipts.persistence.models import Receipt, validate_controlled_relative_path
from finance_receipts.providers.artifacts import ProviderArtifactStore


_MINIMAL_RAW_KEYS = frozenset({"schema_version", "responses"})
_MINIMAL_RESPONSE_KEYS = frozenset({"page_number", "body_base64"})
_SILICONFLOW_LEGACY_RAW_KEYS = frozenset({
    "schema_version", "provider", "model", "responses", "cost_estimate",
})
_SILICONFLOW_TRANSIENT_RAW_KEYS = frozenset({
    "schema_version", "provider", "model", "responses",
    "structuring_response", "cost_estimate",
})
_SILICONFLOW_FINAL_RAW_KEYS = frozenset({
    "schema_version", "provider", "model", "responses",
    "structuring_status", "structuring_response", "cost_estimate",
})
_SILICONFLOW_RESPONSE_KEYS = frozenset({
    "page_number", "body_base64", "usage", "estimated_usd", "budget_fen",
})
_SILICONFLOW_STRUCTURING_KEYS = frozenset({
    "body_base64", "usage", "estimated_usd", "budget_fen",
})
_SILICONFLOW_COST_KEYS = frozenset({
    "currency", "estimated_usd", "input_usd_per_million_tokens",
    "output_usd_per_million_tokens", "pricing_checked_on", "budget_fen",
    "budget_basis",
})
_SILICONFLOW_BUDGET_BASIS_KEYS = frozenset({
    "usd_to_budget_units", "minor_units_per_budget_unit",
    "max_billable_input_tokens", "response_input_acceptance_limit",
    "rounding", "description",
})
_SILICONFLOW_MODELS = frozenset({
    "Qwen/Qwen3.5-9B", "Qwen/Qwen3-VL-32B-Instruct",
})
_SILICONFLOW_STRUCTURING_STATUSES = frozenset({
    "applied", "invalid_schema", "not_dispatched_input_oversized",
})

class EvidenceUnavailable(ValueError):
    pass

def read_bounded(root, relative, limit, digest=None, size=None):
    validate_controlled_relative_path(relative)
    store = EvidenceStore(root)
    path = root / relative
    store._validate_chain(path)
    before = path.stat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
        raise EvidenceUnavailable("invalid file")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        body = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    store._validate_chain(path)
    current = path.stat()
    signatures = {(x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns) for x in (before, opened, after, current)}
    if len(signatures)!=1 or len(body)>limit or (size is not None and len(body)!=size) or (digest is not None and sha256(body).hexdigest()!=digest):
        raise EvidenceUnavailable("file changed")
    return body

class EvidenceReader:
    def __init__(self, engine, data_root):
        self.engine, self.data_root = engine, data_root

    def original(self, receipt_id):
        if str(uuid.UUID(receipt_id)) != receipt_id:
            raise LookupError("receipt missing")
        with Session(self.engine) as session:
            row = session.get(Receipt, receipt_id)
            if row is None:
                raise LookupError("receipt missing")
            if not 0 < row.byte_size <= MAX_FILE_BYTES:
                raise EvidenceUnavailable("invalid size")
            EvidenceStore(self.data_root).verify(row.evidence_path,row.sha256,row.byte_size)
            return read_bounded(self.data_root,row.evidence_path,MAX_FILE_BYTES,row.sha256,row.byte_size), row.mime_type

    def page(self, receipt_id, page_number):
        if type(page_number) is not int or page_number < 1:
            raise ValueError("invalid page")
        body, mime = self.original(receipt_id)
        if mime == "application/pdf":
            with pymupdf.open(stream=body, filetype="pdf") as document:
                if document.needs_pass or not 1 <= len(document) <= MAX_PDF_PAGES:
                    raise EvidenceUnavailable("invalid PDF")
                if page_number > len(document):
                    raise LookupError("page missing")
                page = document[page_number-1]
                if page.rect.width <= 0 or page.rect.height <= 0 or page.rect.width * page.rect.height * 4 > MAX_IMAGE_PIXELS:
                    raise EvidenceUnavailable("page too large")
                png = page.get_pixmap(matrix=pymupdf.Matrix(1.5,1.5), alpha=False).tobytes("png")
                count = len(document)
        elif mime in {"image/png","image/jpeg"}:
            if page_number != 1:
                raise LookupError("page missing")
            with Image.open(BytesIO(body)) as original:
                if original.width*original.height > MAX_IMAGE_PIXELS:
                    raise EvidenceUnavailable("image too large")
                original.load()
                output = BytesIO()
                original.convert("RGB").save(output,format="PNG")
                png, count = output.getvalue(), 1
        else:
            raise EvidenceUnavailable("invalid media")
        if len(png)>MAX_FILE_BYTES:
            raise EvidenceUnavailable("preview too large")
        return png,count

def _strict_json(raw):
    if type(raw) is not bytes:
        raise TypeError("JSON source must be bytes")

    def unique_object(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError("duplicate JSON key")
            value[key] = item
        return value

    def reject_constant(_value):
        raise ValueError("non-finite JSON value")

    return json.loads(
        raw.decode("utf-8", errors="strict"),
        object_pairs_hook=unique_object,
        parse_constant=reject_constant,
        parse_float=Decimal,
    )


def _nonnegative_integer(value):
    return type(value) is int and value >= 0


def _canonical_nonnegative_decimal(value):
    if type(value) is not str or not 1 <= len(value) <= 64:
        return False
    try:
        number = Decimal(value)
    except (ValueError, ArithmeticError):
        return False
    return number.is_finite() and number >= 0 and format(number, "f") == value


def _valid_usage(value):
    expected = {"prompt_tokens", "completion_tokens", "total_tokens"}
    if type(value) is not dict or set(value) != expected:
        return False
    prompt = value["prompt_tokens"]
    completion = value["completion_tokens"]
    total = value["total_tokens"]
    return (
        _nonnegative_integer(prompt)
        and _nonnegative_integer(completion)
        and _nonnegative_integer(total)
        and total == prompt + completion
    )


def _valid_siliconflow_dispatch(value, *, page_number=None):
    expected = (
        _SILICONFLOW_STRUCTURING_KEYS
        if page_number is None
        else _SILICONFLOW_RESPONSE_KEYS
    )
    if type(value) is not dict or set(value) != expected:
        return False
    if page_number is not None and (
        type(value["page_number"]) is not int
        or value["page_number"] != page_number
    ):
        return False
    return (
        type(value["body_base64"]) is str
        and _valid_usage(value["usage"])
        and _canonical_nonnegative_decimal(value["estimated_usd"])
        and _nonnegative_integer(value["budget_fen"])
    )


def _valid_siliconflow_cost(value):
    if type(value) is not dict or set(value) != _SILICONFLOW_COST_KEYS:
        return False
    basis = value["budget_basis"]
    if type(basis) is not dict or set(basis) != _SILICONFLOW_BUDGET_BASIS_KEYS:
        return False
    return (
        value["currency"] == "USD"
        and _canonical_nonnegative_decimal(value["estimated_usd"])
        and _canonical_nonnegative_decimal(value["input_usd_per_million_tokens"])
        and _canonical_nonnegative_decimal(value["output_usd_per_million_tokens"])
        and type(value["pricing_checked_on"]) is str
        and len(value["pricing_checked_on"]) == 10
        and _nonnegative_integer(value["budget_fen"])
        and _canonical_nonnegative_decimal(basis["usd_to_budget_units"])
        and type(basis["minor_units_per_budget_unit"]) is int
        and basis["minor_units_per_budget_unit"] > 0
        and type(basis["max_billable_input_tokens"]) is int
        and basis["max_billable_input_tokens"] > 0
        and type(basis["response_input_acceptance_limit"]) is int
        and basis["response_input_acceptance_limit"] > 0
        and basis["rounding"] in {"ceil_per_page", "ceil_per_dispatch"}
        and type(basis["description"]) is str
        and 1 <= len(basis["description"]) <= 512
        and "\x00" not in basis["description"]
    )


def _visual_entries(envelope):
    keys = frozenset(envelope)
    if keys == _MINIMAL_RAW_KEYS:
        return envelope["responses"], _MINIMAL_RESPONSE_KEYS
    if keys not in {
        _SILICONFLOW_LEGACY_RAW_KEYS,
        _SILICONFLOW_TRANSIENT_RAW_KEYS,
        _SILICONFLOW_FINAL_RAW_KEYS,
    }:
        return None
    if (
        envelope["provider"] != "siliconflow"
        or envelope["model"] not in _SILICONFLOW_MODELS
        or not _valid_siliconflow_cost(envelope["cost_estimate"])
    ):
        return None
    if keys == _SILICONFLOW_TRANSIENT_RAW_KEYS and not _valid_siliconflow_dispatch(
        envelope["structuring_response"]
    ):
        return None
    if keys == _SILICONFLOW_FINAL_RAW_KEYS:
        status = envelope["structuring_status"]
        structuring = envelope["structuring_response"]
        if status not in _SILICONFLOW_STRUCTURING_STATUSES:
            return None
        if status == "not_dispatched_input_oversized":
            if structuring is not None:
                return None
        elif not _valid_siliconflow_dispatch(structuring):
            return None
    return envelope["responses"], _SILICONFLOW_RESPONSE_KEYS


def _visual_response_text(encoded):
    if type(encoded) is not str:
        return None
    response = _strict_json(base64.b64decode(encoded, validate=True))
    if type(response) is not dict:
        return None
    choices = response.get("choices")
    if type(choices) is not list or len(choices) != 1 or type(choices[0]) is not dict:
        return None
    message = choices[0].get("message")
    if type(message) is not dict:
        return None
    content = message.get("content")
    if type(content) is str:
        return content if "\x00" not in content else None
    if type(content) is not list or not content:
        return None
    if any(
        type(item) is not dict
        or set(item) != {"type", "text"}
        or item["type"] != "text"
        or type(item["text"]) is not str
        or "\x00" in item["text"]
        for item in content
    ):
        return None
    return "\n".join(item["text"] for item in content)


def saved_ocr_text(root, attempt):
    if attempt is None or not attempt.raw_response_path:
        return None
    try:
        relative=attempt.raw_response_path
        digest=relative.rsplit("/",1)[-1]
        ProviderArtifactStore(root).verify(relative,digest)
        envelope=_strict_json(read_bounded(root,relative,MAX_FILE_BYTES,digest))
        if type(envelope) is not dict or envelope.get("schema_version") != "provider-raw/v1":
            return None
        # Known raw envelopes only, never normalized fields invented as original text.
        selected = _visual_entries(envelope)
        if selected is None:
            return None
        entries, entry_keys = selected
        if type(entries) is not list or not 1 <= len(entries) <= MAX_PDF_PAGES:
            return None
        texts=[]
        for number, entry in enumerate(entries,1):
            if type(entry) is not dict or frozenset(entry) != entry_keys:
                return None
            if entry_keys == _MINIMAL_RESPONSE_KEYS:
                if type(entry["page_number"]) is not int or entry["page_number"] != number:
                    return None
            elif not _valid_siliconflow_dispatch(entry, page_number=number):
                return None
            text = _visual_response_text(entry["body_base64"])
            if text is None:
                return None
            texts.append(text)
        return "\n".join(texts)[:200000] or None
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
        return None
