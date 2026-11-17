import json
from datetime import datetime, timezone
from math import isfinite
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator[datetime]):
    """Store UTC timestamps as canonical text and return aware datetimes."""

    impl = String(32)
    cache_ok = True

    def process_bind_param(
        self, value: datetime | None, dialect: Dialect
    ) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("system timestamps must be timezone-aware")
        normalized = value.astimezone(timezone.utc)
        return normalized.isoformat(timespec="microseconds").replace("+00:00", "Z")

    def process_result_value(
        self, value: str | None, dialect: Dialect
    ) -> datetime | None:
        if value is None:
            return None
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("stored system timestamp is not timezone-aware")
        return parsed.astimezone(timezone.utc)


class CanonicalJSONText(TypeDecorator[str]):
    """Persist JSON as deterministic Unicode text rather than a SQLite JSON blob."""

    impl = Text
    cache_ok = True

    def __init__(self, *, enforce_integer_fen: bool = False) -> None:
        super().__init__()
        self.enforce_integer_fen = enforce_integer_fen

    def process_bind_param(self, value: Any | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        parsed = json.loads(value) if isinstance(value, str) else value
        if not isinstance(parsed, dict):
            raise ValueError("JSON object column requires an object")
        _validate_json_value(parsed, enforce_integer_fen=self.enforce_integer_fen)
        return json.dumps(
            parsed,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )

    def process_result_value(self, value: str | None, dialect: Dialect) -> str | None:
        return value


def _validate_json_value(value: Any, *, enforce_integer_fen: bool) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON object keys must be strings")
            if enforce_integer_fen and key.endswith("_fen"):
                if type(child) is not int:
                    raise ValueError(f"{key} must be an integer number of fen")
            _validate_json_value(child, enforce_integer_fen=enforce_integer_fen)
        return
    if isinstance(value, list):
        for child in value:
            _validate_json_value(child, enforce_integer_fen=enforce_integer_fen)
        return
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("JSON numbers must be finite")


def validate_controlled_relative_path(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("controlled path must be text")
    if not value or value != value.strip():
        raise ValueError("controlled path must be a non-empty canonical path")
    if ":" in value or "\\" in value:
        raise ValueError("controlled path must use POSIX separators without a drive")
    if "\x00" in value:
        raise ValueError("controlled path must not contain NUL")
    segments = value.split("/")
    if any(segment in {"", ".", ".."} for segment in segments):
        raise ValueError("controlled path must be relative without dot segments")
    return value


class ControlledRelativePath(TypeDecorator[str]):
    """Reject paths that could escape or ambiguously address the data root."""

    impl = String
    cache_ok = True

    def __init__(self, length: int) -> None:
        super().__init__(length=length)
        self.length = length

    def process_bind_param(self, value: str | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return validate_controlled_relative_path(value)

    def process_result_value(self, value: str | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return validate_controlled_relative_path(value)


def controlled_relative_path_check(column: str, *, nullable: bool = False) -> str:
    whitespace = (
        "char(9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160, 5760, "
        "8192, 8193, 8194, 8195, 8196, 8197, 8198, 8199, 8200, 8201, "
        "8202, 8232, 8233, 8239, 8287, 12288)"
    )
    conditions = (
        f"length({column}) > 0",
        f"{column} = trim({column}, {whitespace})",
        f"instr({column}, char(0)) = 0",
        f"instr({column}, ':') = 0",
        f"instr({column}, '\\') = 0",
        f"substr({column}, 1, 1) <> '/'",
        f"substr({column}, -1, 1) <> '/'",
        f"instr({column}, '//') = 0",
        f"{column} <> '.'",
        f"{column} <> '..'",
        f"{column} NOT LIKE './%'",
        f"{column} NOT LIKE '../%'",
        f"{column} NOT LIKE '%/./%'",
        f"{column} NOT LIKE '%/../%'",
        f"{column} NOT LIKE '%/.'",
        f"{column} NOT LIKE '%/..'",
    )
    expression = " AND ".join(conditions)
    if nullable:
        return f"{column} IS NULL OR ({expression})"
    return expression


def json_object_check(column: str) -> str:
    return f"json_valid({column}) = 1 AND json_type({column}) = 'object'"


CHECKPOINT_PAUSED_CODES = (
    "legacy_result_unknown",
    "ocr_partial_result_invalid",
    "ocr_control_flow",
    "ocr_cost_unknown",
    "ocr_result_invalid",
    "ocr_result_uncertain",
    "ocr_partial_cost_reconcile_required",
    "classification_control_flow",
    "classification_cost_unknown",
    "classification_cost_invalid",
)
CHECKPOINT_TERMINAL_CODES = (
    "ocr_budget_rejected",
    "classification_budget_rejected",
    "ocr_partial_settled",
    "ocr_invalid_schema",
)


def canonical_uuid_check(column: str, *, nullable: bool = False) -> str:
    expression = (
        f"length({column})=36 AND {column}=lower({column}) AND "
        f"substr({column},9,1)='-' AND substr({column},14,1)='-' AND "
        f"substr({column},19,1)='-' AND substr({column},24,1)='-' AND "
        f"length(replace({column},'-',''))=32 AND "
        f"replace({column},'-','') NOT GLOB '*[^0-9a-f]*'"
    )
    return f"{column} IS NULL OR ({expression})" if nullable else expression


def canonical_sha256_check(column: str, *, nullable: bool = False) -> str:
    expression = (
        f"length({column})=64 AND {column}=lower({column}) AND "
        f"{column} NOT GLOB '*[^0-9a-f]*'"
    )
    return f"{column} IS NULL OR ({expression})" if nullable else expression


def _sql_values(values: tuple[str, ...]) -> str:
    return ",".join(f"'{value}'" for value in values)


def _sql_truth(expression: str) -> str:
    """Make SQLite CHECK reject false *and* SQL NULL."""

    return f"COALESCE(({expression}),0)=1"


def _json_key_order(expression: str, keys: tuple[str, ...]) -> str:
    checks=[]
    removed=[]
    for key in keys:
        current=expression if not removed else f"json_remove({expression},{','.join(repr(path) for path in removed)})"
        prefix='{"'+key+'":'
        checks.append(f"substr({current},1,{len(prefix)})={prefix!r}")
        removed.append(f'$.{key}')
    return "("+" AND ".join(checks)+")"


def canonical_utc_timestamp_check(column: str, *, nullable: bool = False) -> str:
    digits=(f"substr({column},1,4)||substr({column},6,2)||substr({column},9,2)||"
            f"substr({column},12,2)||substr({column},15,2)||substr({column},18,2)||substr({column},21,6)")
    value=(f"length({column})=27 AND substr({column},1,4)<>'0000' AND "
           f"substr({column},5,1)='-' AND substr({column},8,1)='-' AND "
           f"substr({column},11,1)='T' AND substr({column},14,1)=':' AND substr({column},17,1)=':' AND "
           f"substr({column},20,1)='.' AND substr({column},27,1)='Z' AND "
           f"length({digits})=20 AND {digits} NOT GLOB '*[^0-9]*' AND "
           f"date(substr({column},1,10),'+0 days')=substr({column},1,10) AND "
           f"CAST(substr({column},12,2) AS INTEGER) BETWEEN 0 AND 23 AND "
           f"CAST(substr({column},15,2) AS INTEGER) BETWEEN 0 AND 59 AND "
           f"CAST(substr({column},18,2) AS INTEGER) BETWEEN 0 AND 59")
    return f"({column} IS NULL OR ({value}))" if nullable else f"({column} IS NOT NULL AND {value})"


def _confidence_bits_check(expression: str) -> str:
    return (
        f"json_type(result_json,'{expression}')='text' AND "
        f"length(json_extract(result_json,'{expression}'))=16 AND "
        f"json_extract(result_json,'{expression}')=lower(json_extract(result_json,'{expression}')) AND "
        f"json_extract(result_json,'{expression}') NOT GLOB '*[^0-9a-f]*' AND "
        f"((json_extract(result_json,'{expression}') BETWEEN '0000000000000000' AND '3ff0000000000000') OR "
        f"json_extract(result_json,'{expression}')='8000000000000000')"
    )


def _ocr_canonical_json(page_count: str) -> str:
    pages=[]
    for index in range(20):
        number=index+1
        page=("'{\"confidence_bits\":' || json_quote(json_extract(result_json,'$.pages["+str(index)+"].confidence_bits')) || "
              "',\"page_number\":' || CAST(json_extract(result_json,'$.pages["+str(index)+"].page_number') AS TEXT) || "
              "',\"text\":' || json_quote(json_extract(result_json,'$.pages["+str(index)+"].text')) || '}'")
        if index:
            page="',' || "+page
        pages.append(f"CASE WHEN {page_count}>={number} THEN {page} ELSE '' END")
    rendered="CASE "+page_count+" "+" ".join(
        f"WHEN {number} THEN '{json.dumps(list(range(1,number+1)),separators=(',',':'))}'" for number in range(1,21)
    )+" END"
    page_array="'[' || "+" || ".join(pages)+" || ']'"
    return (
        "'{\"actual_cost_fen\":' || CAST(json_extract(result_json,'$.actual_cost_fen') AS TEXT) || "
        "',\"model\":' || json_quote(json_extract(result_json,'$.model')) || "
        "',\"normalized_sha256\":' || json_quote(json_extract(result_json,'$.normalized_sha256')) || "
        "',\"outcome\":' || json_quote(json_extract(result_json,'$.outcome')) || "
        f"',\"pages\":' || ({page_array}) || "
        "',\"provider\":' || json_quote(json_extract(result_json,'$.provider')) || "
        "',\"raw_sha256\":' || json_quote(json_extract(result_json,'$.raw_sha256')) || "
        f"',\"rendered_page_numbers\":' || ({rendered}) || "
        "',\"request_fingerprint\":' || json_quote(json_extract(result_json,'$.request_fingerprint')) || "
        "',\"schema_version\":' || json_quote(json_extract(result_json,'$.schema_version')) || '}'"
    )


def checkpoint_ocr_dto_check() -> str:
    raw_digest = "json_extract(result_json,'$.raw_sha256')"
    normalized_digest = "json_extract(result_json,'$.normalized_sha256')"
    allowed = (
        "$.schema_version","$.outcome","$.provider","$.model","$.actual_cost_fen",
        "$.request_fingerprint","$.rendered_page_numbers","$.raw_sha256",
        "$.normalized_sha256","$.pages",
    )
    removed = "json_remove(result_json," + ",".join(f"'{path}'" for path in allowed) + ")"
    raw_path = (
        "'provider-artifacts/sha256/' || substr(" + raw_digest + ",1,2) || '/' || "
        "substr(" + raw_digest + ",3,2) || '/' || " + raw_digest
    )
    normalized_path = (
        "'provider-artifacts/sha256/' || substr(" + normalized_digest + ",1,2) || '/' || "
        "substr(" + normalized_digest + ",3,2) || '/' || " + normalized_digest
    )
    page_count = "json_array_length(result_json,'$.pages')"
    rendered_count = "json_array_length(result_json,'$.rendered_page_numbers')"
    page_conditions=[]
    for index in range(20):
        page=f"$.pages[{index}]"
        rendered=f"$.rendered_page_numbers[{index}]"
        page_object=f"json_extract(result_json,'{page}')"
        removed_page=("json_remove("+page_object+",'$.page_number','$.text','$.confidence_bits')")
        number=f"json_extract(result_json,'{page}.page_number')"
        text=f"json_extract(result_json,'{page}.text')"
        item=(
            f"json_type(result_json,'{page}')='object' AND {removed_page}='{{}}' AND "
            f"{_json_key_order(page_object,('confidence_bits','page_number','text'))} AND "
            f"json_type(result_json,'{page}.page_number')='integer' AND {number}={index+1} AND "
            f"json_type(result_json,'{rendered}')='integer' AND json_extract(result_json,'{rendered}')={index+1} AND "
            f"json_type(result_json,'{page}.text')='text' AND length({text}) BETWEEN 1 AND 100000 AND "
            f"instr({text},char(0))=0 AND {_confidence_bits_check(page+'.confidence_bits')}"
        )
        page_conditions.append(f"({page_count}<={index} OR ({item}))")
    conditions=(
        "stage='OCR'", "json_valid(result_json)=1", "json_type(result_json)='object'", f"{removed}='{{}}'",
        _json_key_order("result_json",("actual_cost_fen","model","normalized_sha256","outcome","pages",
            "provider","raw_sha256","rendered_page_numbers","request_fingerprint","schema_version")),
        "json_type(result_json,'$.schema_version')='text'",
        "json_extract(result_json,'$.schema_version')='runtime-ocr-result/v3'",
        "json_type(result_json,'$.outcome')='text'", "json_extract(result_json,'$.outcome')='complete'",
        "json_type(result_json,'$.provider')='text'", "json_extract(result_json,'$.provider')=provider",
        "json_type(result_json,'$.model')='text'", "json_extract(result_json,'$.model')=model",
        "json_type(result_json,'$.actual_cost_fen')='integer'", "json_extract(result_json,'$.actual_cost_fen')>=0",
        "json_type(result_json,'$.request_fingerprint')='text'",
        "json_extract(result_json,'$.request_fingerprint')=request_fingerprint",
        "json_type(result_json,'$.rendered_page_numbers')='array'", f"{rendered_count} BETWEEN 1 AND 20",
        "json_type(result_json,'$.pages')='array'", f"{page_count} BETWEEN 1 AND 20", f"{page_count}={rendered_count}",
        "json_type(result_json,'$.raw_sha256')='text'", canonical_sha256_check(raw_digest),
        "json_type(result_json,'$.normalized_sha256')='text'", canonical_sha256_check(normalized_digest),
        f"raw_response_path={raw_path}", f"normalized_response_path={normalized_path}",
        *page_conditions,
        f"CAST(result_json AS BLOB)=CAST(({_ocr_canonical_json(page_count)}) AS BLOB)",
    )
    return " AND ".join(conditions)


def checkpoint_classification_dto_check() -> str:
    allowed = (
        "$.schema_version","$.outcome","$.provider","$.model","$.actual_cost_fen",
        "$.request_fingerprint","$.document_kind","$.confidence_bits",
    )
    removed = "json_remove(result_json," + ",".join(f"'{path}'" for path in allowed) + ")"
    implications=(
        "stage='CLASSIFY'", "json_valid(result_json)=1", "json_type(result_json)='object'", f"{removed}='{{}}'",
        _json_key_order("result_json",("actual_cost_fen","confidence_bits","document_kind","model","outcome",
            "provider","request_fingerprint","schema_version")),
        "json_type(result_json,'$.schema_version')='text'",
        "json_extract(result_json,'$.schema_version')='runtime-classification/v3'",
        "json_type(result_json,'$.outcome')='text'", "json_extract(result_json,'$.outcome')='complete'",
        "json_type(result_json,'$.provider')='text'", "json_extract(result_json,'$.provider')=provider",
        "json_type(result_json,'$.model')='text'", "json_extract(result_json,'$.model')=model",
        "json_type(result_json,'$.actual_cost_fen')='integer'", "json_extract(result_json,'$.actual_cost_fen')>=0",
        "json_type(result_json,'$.request_fingerprint')='text'",
        "json_extract(result_json,'$.request_fingerprint')=request_fingerprint",
        "json_type(result_json,'$.document_kind')='text'",
        "json_extract(result_json,'$.document_kind') IN ('ordinary_invoice','special_invoice_candidate','transport','hotel_dining','retail_office_platform','bank_payment','other')",
        _confidence_bits_check('$.confidence_bits'),
        "raw_response_path IS NULL", "normalized_response_path IS NULL",
        "CAST(result_json AS BLOB)=CAST(('{\"actual_cost_fen\":' || CAST(json_extract(result_json,'$.actual_cost_fen') AS TEXT) || "
        "',\"confidence_bits\":' || json_quote(json_extract(result_json,'$.confidence_bits')) || "
        "',\"document_kind\":' || json_quote(json_extract(result_json,'$.document_kind')) || "
        "',\"model\":' || json_quote(json_extract(result_json,'$.model')) || "
        "',\"outcome\":' || json_quote(json_extract(result_json,'$.outcome')) || "
        "',\"provider\":' || json_quote(json_extract(result_json,'$.provider')) || "
        "',\"request_fingerprint\":' || json_quote(json_extract(result_json,'$.request_fingerprint')) || "
        "',\"schema_version\":' || json_quote(json_extract(result_json,'$.schema_version')) || '}') AS BLOB)",
    )
    return " AND ".join(implications)


def checkpoint_closed_dto_check() -> str:
    return f"result_json IS NULL OR ({_sql_truth(f'({checkpoint_ocr_dto_check()}) OR ({checkpoint_classification_dto_check()})')})"


def checkpoint_phase_fields_check() -> str:
    attribution = "ocr_attempt_id IS NOT NULL AND usage_id IS NOT NULL AND request_fingerprint IS NOT NULL AND provider IS NOT NULL AND model IS NOT NULL"
    no_result = "result_at IS NULL AND result_json IS NULL AND raw_response_path IS NULL AND normalized_response_path IS NULL AND candidate_id IS NULL"
    known_ocr = f"dispatched_at IS NOT NULL AND result_at IS NOT NULL AND result_json IS NOT NULL AND ({checkpoint_ocr_dto_check()})"
    known_classify = f"dispatched_at IS NOT NULL AND result_at IS NOT NULL AND result_json IS NOT NULL AND ({checkpoint_classification_dto_check()})"
    known = f"(({known_ocr}) OR ({known_classify}))"
    paused_ocr = _sql_values(tuple(value for value in CHECKPOINT_PAUSED_CODES if value.startswith("ocr_")))
    paused_classify = _sql_values(tuple(value for value in CHECKPOINT_PAUSED_CODES if value.startswith("classification_")))
    implications=(
        f"phase<>'PREPARED' OR (execution_kind<>'LEGACY' AND {attribution} AND dispatched_at IS NULL AND {no_result} AND failure_code IS NULL)",
        f"phase<>'DISPATCHED' OR (execution_kind<>'LEGACY' AND {attribution} AND dispatched_at IS NOT NULL AND {no_result} AND failure_code IS NULL)",
        f"phase<>'RESULT_KNOWN' OR (execution_kind<>'LEGACY' AND {attribution} AND {known} AND candidate_id IS NULL AND failure_code IS NULL)",
        f"phase<>'APPLIED' OR (execution_kind<>'LEGACY' AND {attribution} AND {known} AND failure_code IS NULL AND ((stage='OCR' AND candidate_id IS NOT NULL) OR (stage='CLASSIFY' AND candidate_id IS NULL)))",
        "phase<>'PAUSED_RECONCILE' OR ((execution_kind='LEGACY' AND stage='OCR' AND ocr_attempt_id IS NULL AND usage_id IS NULL AND request_fingerprint IS NULL AND provider IS NULL AND model IS NULL AND dispatched_at IS NULL AND result_at IS NULL AND result_json IS NULL AND raw_response_path IS NULL AND normalized_response_path IS NULL AND candidate_id IS NULL AND failure_code='legacy_result_unknown') OR "
        f"(execution_kind<>'LEGACY' AND {attribution} AND dispatched_at IS NOT NULL AND {no_result} AND ((stage='OCR' AND failure_code IN ({paused_ocr})) OR (stage='CLASSIFY' AND failure_code IN ({paused_classify})))) )",
        "phase<>'TERMINAL_FAILURE' OR (execution_kind<>'LEGACY' AND " + attribution + " AND candidate_id IS NULL AND ("
        f"(stage='OCR' AND failure_code='ocr_budget_rejected' AND {no_result}) OR "
        f"(stage='CLASSIFY' AND failure_code='classification_budget_rejected' AND {no_result}) OR "
        f"(stage='OCR' AND failure_code='ocr_partial_settled' AND dispatched_at IS NOT NULL AND {no_result}) OR "
        f"(stage='OCR' AND failure_code='ocr_invalid_schema' AND ({known_ocr}))"
        "))",
        canonical_utc_timestamp_check("created_at"), canonical_utc_timestamp_check("updated_at"),
        canonical_utc_timestamp_check("dispatched_at",nullable=True), canonical_utc_timestamp_check("result_at",nullable=True),
        "created_at<=updated_at",
        "dispatched_at IS NULL OR (created_at<=dispatched_at AND dispatched_at<=updated_at)",
        "result_at IS NULL OR (dispatched_at IS NOT NULL AND dispatched_at<=result_at AND result_at<=updated_at)",
    )
    return " AND ".join(_sql_truth(expression) for expression in implications)


class Base(DeclarativeBase):
    pass


class Receipt(Base):
    __tablename__ = "receipts"
    __table_args__ = (
        UniqueConstraint("sha256", "byte_size", name="uq_receipt_content"),
        CheckConstraint("byte_size >= 0", name="ck_receipt_byte_size_nonnegative"),
        CheckConstraint("row_version >= 1", name="ck_receipt_row_version_positive"),
        CheckConstraint(
            controlled_relative_path_check("evidence_path"),
            name="ck_receipt_evidence_path_controlled",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(80), nullable=False)
    evidence_path: Mapped[str] = mapped_column(
        ControlledRelativePath(180), nullable=False
    )
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class ReceiptSource(Base):
    __tablename__ = "receipt_sources"
    __table_args__ = (
        UniqueConstraint("source_fingerprint", name="uq_receipt_source_fingerprint"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    source_name: Mapped[str] = mapped_column(String(260), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    discovered_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    duplicate_of_receipt_id: Mapped[str | None] = mapped_column(
        ForeignKey("receipts.id"), nullable=True
    )
    receipt_id: Mapped[str | None] = mapped_column(
        ForeignKey("receipts.id"), nullable=True
    )


class OcrAttempt(Base):
    __tablename__ = "ocr_attempts"
    __table_args__ = (
        CheckConstraint("cost_fen >= 0", name="ck_ocr_attempt_cost_nonnegative"),
        CheckConstraint(
            controlled_relative_path_check("raw_response_path", nullable=True),
            name="ck_ocr_raw_response_path_controlled",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(ForeignKey("receipts.id"), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    raw_response_path: Mapped[str | None] = mapped_column(
        ControlledRelativePath(180), nullable=True
    )
    cost_fen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class FieldCandidate(Base):
    __tablename__ = "field_candidates"
    __table_args__ = (
        CheckConstraint(
            json_object_check("fields_json"), name="ck_candidate_fields_json_object"
        ),
        CheckConstraint(
            json_object_check("confidence_json"),
            name="ck_candidate_confidence_json_object",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(ForeignKey("receipts.id"), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(64), nullable=False)
    fields_json: Mapped[str] = mapped_column(CanonicalJSONText(), nullable=False)
    confidence_json: Mapped[str] = mapped_column(CanonicalJSONText(), nullable=False)
    source_attempt_id: Mapped[str | None] = mapped_column(
        ForeignKey("ocr_attempts.id"), nullable=True
    )


class ReviewVersion(Base):
    __tablename__ = "review_versions"
    __table_args__ = (
        UniqueConstraint("receipt_id", "revision", name="uq_review_receipt_revision"),
        CheckConstraint("revision >= 1", name="ck_review_revision_positive"),
        CheckConstraint(
            json_object_check("fields_json"), name="ck_review_fields_json_object"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(ForeignKey("receipts.id"), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    fields_json: Mapped[str] = mapped_column(CanonicalJSONText(), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    reviewed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    reviewer_id: Mapped[str] = mapped_column(String(64), nullable=False)


class ReceiptAdjustment(Base):
    """Immutable human-recorded relation between an invoice and its correction.

    The relation stores the two confirmed field snapshots so later edits cannot
    silently change which invoice pair was reviewed.  A red-letter/void record
    is evidence of an internal workflow action, not a tax or legal conclusion.
    """

    __tablename__ = "receipt_adjustments"
    __table_args__ = (
        UniqueConstraint(
            "original_receipt_id",
            "adjustment_receipt_id",
            "relation_type",
            name="uq_receipt_adjustment_pair",
        ),
        CheckConstraint(
            "original_receipt_id <> adjustment_receipt_id",
            name="ck_receipt_adjustment_distinct_receipts",
        ),
        CheckConstraint(
            "relation_type IN ('RED_LETTER','VOID')",
            name="ck_receipt_adjustment_relation_type",
        ),
        CheckConstraint(
            "length(trim(reason)) > 0 AND length(reason) <= 500",
            name="ck_receipt_adjustment_reason",
        ),
        CheckConstraint(
            "effective_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'",
            name="ck_receipt_adjustment_effective_date",
        ),
        CheckConstraint(
            "original_revision >= 1 AND adjustment_revision >= 1",
            name="ck_receipt_adjustment_revisions_positive",
        ),
        CheckConstraint(
            json_object_check("original_fields_json"),
            name="ck_receipt_adjustment_original_fields_json",
        ),
        CheckConstraint(
            json_object_check("adjustment_fields_json"),
            name="ck_receipt_adjustment_adjustment_fields_json",
        ),
        CheckConstraint(
            canonical_uuid_check("id"), name="ck_receipt_adjustment_id_uuid"
        ),
        CheckConstraint(
            canonical_uuid_check("correlation_id"),
            name="ck_receipt_adjustment_correlation_uuid",
        ),
        CheckConstraint(
            canonical_utc_timestamp_check("created_at"),
            name="ck_receipt_adjustment_created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    original_receipt_id: Mapped[str] = mapped_column(
        ForeignKey("receipts.id"), nullable=False
    )
    adjustment_receipt_id: Mapped[str] = mapped_column(
        ForeignKey("receipts.id"), nullable=False
    )
    relation_type: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    effective_on: Mapped[str] = mapped_column(String(10), nullable=False)
    original_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    adjustment_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    original_fields_json: Mapped[str] = mapped_column(
        CanonicalJSONText(), nullable=False
    )
    adjustment_fields_json: Mapped[str] = mapped_column(
        CanonicalJSONText(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(36), nullable=False)


class ReceiptAdjustmentReview(Base):
    """Append-only owner re-review; original correction relations are retained."""
    __tablename__ = 'receipt_adjustment_reviews'
    __table_args__ = (
        UniqueConstraint('relation_id', 'sequence', name='uq_adjustment_review_sequence'),
        UniqueConstraint('request_id', name='uq_adjustment_review_request'),
        CheckConstraint('sequence >= 1', name='ck_adjustment_review_sequence'),
        CheckConstraint(canonical_uuid_check('id'), name='ck_adjustment_review_id'),
        CheckConstraint(canonical_uuid_check('request_id'), name='ck_adjustment_review_request'),
        CheckConstraint(canonical_uuid_check('relation_id'), name='ck_adjustment_review_relation'),
        CheckConstraint(canonical_uuid_check('previous_id', nullable=True), name='ck_adjustment_review_previous'),
        CheckConstraint(canonical_sha256_check('request_sha256'), name='ck_adjustment_review_request_hash'),
        CheckConstraint(canonical_sha256_check('basis_fingerprint'), name='ck_adjustment_review_basis_hash'),
        CheckConstraint(json_object_check('snapshot_json'), name='ck_adjustment_review_snapshot'),
        CheckConstraint('length(CAST(snapshot_json AS BLOB)) <= 500000', name='ck_adjustment_review_snapshot_limit'),
        CheckConstraint(canonical_utc_timestamp_check('created_at'), name='ck_adjustment_review_created'),
        CheckConstraint('length(trim(note)) >= 8 AND length(note) <= 1000', name='ck_adjustment_review_note'),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    relation_id: Mapped[str] = mapped_column(ForeignKey('receipt_adjustments.id'), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_id: Mapped[str | None] = mapped_column(ForeignKey('receipt_adjustment_reviews.id'), nullable=True)
    request_id: Mapped[str] = mapped_column(String(36), nullable=False)
    request_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    basis_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_json: Mapped[str] = mapped_column(CanonicalJSONText(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    note: Mapped[str] = mapped_column(String(1000), nullable=False)


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["receipt_id", "confirmed_revision"],
            ["review_versions.receipt_id", "review_versions.revision"],
            name="fk_ledger_confirmed_review",
        ),
        UniqueConstraint("receipt_id", name="uq_ledger_receipt"),
        CheckConstraint(
            "confirmed_revision >= 1", name="ck_ledger_revision_positive"
        ),
        CheckConstraint(
            json_object_check("amounts_json"), name="ck_ledger_amounts_json_object"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(String(36), nullable=False)
    confirmed_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    period: Mapped[str] = mapped_column(String(7), nullable=False)
    document_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    amounts_json: Mapped[str] = mapped_column(
        CanonicalJSONText(enforce_integer_fen=True), nullable=False
    )


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_job_idempotency_key"),
        CheckConstraint("attempt >= 0", name="ck_job_attempt_nonnegative"),
        CheckConstraint("lease_token IS NULL OR (length(lease_token)=36 AND length(replace(lease_token,'-',''))=32 AND replace(lease_token,'-','') NOT GLOB '*[^0-9a-f]*' AND substr(lease_token,9,1)='-' AND substr(lease_token,14,1)='-' AND substr(lease_token,19,1)='-' AND substr(lease_token,24,1)='-')", name="ck_job_lease_token"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(260), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)


class ProviderCheckpoint(Base):
    """Attributable provider result/uncertainty, never a replacement ledger."""

    __tablename__ = "provider_checkpoints"
    __table_args__ = (
        UniqueConstraint("job_id", "stage", "call_number", name="uq_checkpoint_call"),
        UniqueConstraint("usage_id", name="uq_checkpoint_usage"),
        CheckConstraint("call_number >= 1", name="ck_checkpoint_call_positive"),
        CheckConstraint("stage IN ('OCR','CLASSIFY')", name="ck_checkpoint_stage"),
        CheckConstraint("execution_kind IN ('PAID','SYNTHETIC','LEGACY')", name="ck_checkpoint_execution"),
        CheckConstraint("phase IN ('PREPARED','DISPATCHED','RESULT_KNOWN','APPLIED','PAUSED_RECONCILE','TERMINAL_FAILURE')", name="ck_checkpoint_phase"),
        CheckConstraint("execution_kind <> 'LEGACY' OR phase = 'PAUSED_RECONCILE'", name="ck_checkpoint_legacy_paused"),
        CheckConstraint("execution_kind = 'LEGACY' OR (ocr_attempt_id IS NOT NULL AND usage_id IS NOT NULL AND request_fingerprint IS NOT NULL AND provider IS NOT NULL AND model IS NOT NULL)", name="ck_checkpoint_attribution"),
        CheckConstraint(canonical_uuid_check("id"), name="ck_checkpoint_id_uuid"),
        CheckConstraint(canonical_uuid_check("job_id"), name="ck_checkpoint_job_uuid"),
        CheckConstraint(canonical_uuid_check("receipt_id"), name="ck_checkpoint_receipt_uuid"),
        CheckConstraint(canonical_uuid_check("ocr_attempt_id", nullable=True), name="ck_checkpoint_attempt_uuid"),
        CheckConstraint(canonical_uuid_check("usage_id", nullable=True), name="ck_checkpoint_usage_uuid"),
        CheckConstraint(canonical_uuid_check("candidate_id", nullable=True), name="ck_checkpoint_candidate_uuid"),
        CheckConstraint(canonical_uuid_check("correlation_id"), name="ck_checkpoint_correlation_uuid"),
        CheckConstraint(canonical_uuid_check("last_lease_token", nullable=True), name="ck_checkpoint_last_token_uuid"),
        CheckConstraint(canonical_sha256_check("request_fingerprint", nullable=True), name="ck_checkpoint_request_sha256"),
        CheckConstraint(controlled_relative_path_check("raw_response_path", nullable=True), name="ck_checkpoint_raw_path"),
        CheckConstraint(controlled_relative_path_check("normalized_response_path", nullable=True), name="ck_checkpoint_normalized_path"),
        CheckConstraint("result_json IS NULL OR (" + json_object_check("result_json") + " AND length(CAST(result_json AS BLOB)) <= 26214400)", name="ck_checkpoint_result_json"),
        CheckConstraint(checkpoint_closed_dto_check(), name="ck_checkpoint_closed_dto"),
        CheckConstraint(checkpoint_phase_fields_check(), name="ck_checkpoint_phase_fields"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), nullable=False)
    receipt_id: Mapped[str] = mapped_column(ForeignKey("receipts.id"), nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    call_number: Mapped[int] = mapped_column(Integer, nullable=False)
    ocr_attempt_id: Mapped[str | None] = mapped_column(ForeignKey("ocr_attempts.id"))
    usage_id: Mapped[str | None] = mapped_column(ForeignKey("provider_usage.id"))
    correlation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    request_fingerprint: Mapped[str | None] = mapped_column(String(64))
    provider: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    execution_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    phase: Mapped[str] = mapped_column(String(32), nullable=False)
    raw_response_path: Mapped[str | None] = mapped_column(ControlledRelativePath(180))
    normalized_response_path: Mapped[str | None] = mapped_column(ControlledRelativePath(180))
    result_json: Mapped[str | None] = mapped_column(CanonicalJSONText())
    candidate_id: Mapped[str | None] = mapped_column(ForeignKey("field_candidates.id"))
    failure_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    dispatched_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    result_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_lease_token: Mapped[str | None] = mapped_column(String(36))


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    object_type: Mapped[str] = mapped_column(String(64), nullable=False)
    object_id: Mapped[str] = mapped_column(String(64), nullable=False)
    before_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    after_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    prev_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class ProviderUsage(Base):
    __tablename__ = "provider_usage"
    __table_args__ = (
        CheckConstraint("reserved_fen >= 0", name="ck_usage_reserved_nonnegative"),
        CheckConstraint("actual_fen >= 0", name="ck_usage_actual_nonnegative"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    reserved_fen: Mapped[int] = mapped_column(Integer, nullable=False)
    actual_fen: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)


class ExportPackage(Base):
    __tablename__ = "export_packages"
    __table_args__ = (
        CheckConstraint(
            controlled_relative_path_check("path"),
            name="ck_export_package_path_controlled",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    period: Mapped[str] = mapped_column(String(7), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    path: Mapped[str] = mapped_column(ControlledRelativePath(180), nullable=False)


class ExportPackageItem(Base):
    __tablename__ = "export_package_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["receipt_id", "confirmed_revision"],
            ["review_versions.receipt_id", "review_versions.revision"],
            name="fk_export_item_confirmed_review",
        ),
        CheckConstraint(
            "confirmed_revision >= 1", name="ck_export_item_revision_positive"
        ),
    )

    package_id: Mapped[str] = mapped_column(
        ForeignKey("export_packages.id"), primary_key=True
    )
    receipt_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    confirmed_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    original_sha256: Mapped[str] = mapped_column(String(64), nullable=False)


class BackupRun(Base):
    __tablename__ = "backup_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    repository_id: Mapped[str] = mapped_column(String(32), nullable=False)
    snapshot_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False)
