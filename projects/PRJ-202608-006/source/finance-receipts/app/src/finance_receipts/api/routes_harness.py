"""Authenticated, loopback-only finance Harness whitelist routes."""

from collections import Counter
from decimal import Decimal
import hmac
import json
import re
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import case, func, literal_column, select
from sqlalchemy.orm import Session
from starlette.types import Message

from finance_receipts.audit.service import AuditStore
from finance_receipts.domain.schemas import ReceiptDraftFields
from finance_receipts.persistence.models import (
    FieldCandidate,
    OcrAttempt,
    ProviderUsage,
    Receipt,
    ReceiptAdjustment,
    ReviewVersion,
)
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.providers.budget import (
    HARD_LIMIT_FEN,
    WARNING_FEN,
)
from finance_receipts.policies.service import (
    PolicySourcesUnavailable, TOPIC_QUERIES, search_policies as query_policies,
)
from finance_receipts.workbench.evidence import saved_ocr_text
from finance_receipts.review.service import confirmation_errors
from finance_receipts.review.adjustments import adjustment_manifest_for_receipts
from finance_receipts.security.credentials import (
    HARNESS_API_TOKEN_ACCOUNT,
    CredentialUnavailable,
)


MAX_REQUEST_BYTES = 65_536
MAX_REQUEST_MESSAGES = 1_024
EXPECTED_HOST = "127.0.0.1:8765"
LOOPBACK_CLIENTS = frozenset({"127.0.0.1", "::1"})
MAX_ADJUSTMENT_ITEMS = 200

DocumentKind = Literal[
    "ordinary_invoice",
    "special_invoice_candidate",
    "transport",
    "hotel_dining",
    "retail_office_platform",
    "bank_payment",
    "other",
]
ExpenseCategory = Literal[
    "travel",
    "lodging",
    "meals",
    "office",
    "retail",
    "banking",
    "other",
]
PendingState = Literal["REVIEW_REQUIRED", "OCR_FAILED_REVIEW", "MANUAL_ONLY"]
PolicyTopic = Literal[
    "classification_boundary",
    "review_boundary",
    "archive_boundary",
    "budget_boundary",
]


class ClassificationProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    input_version: int = Field(ge=1)
    document_kind: DocumentKind
    expense_category_candidate: ExpenseCategory


_ERROR_MESSAGES = {
    "critical_field_missing:issue_date": "缺少日期候选，需要人工补充。",
    "applicable_field_missing:issuer_name": "缺少适用的开票方名称，需要人工复核。",
    "applicable_field_missing:invoice_number": "发票类型缺少号码，需要人工复核。",
    "applicable_field_missing:tax_fen": "发票类型缺少税额，需要人工复核。",
    "money_total_mismatch": "金额合计不一致，需要人工复核。",
    "document_kind_other": "票据类型仍为其他，需要人工确定。",
}


async def require_harness_request(request: Request) -> None:
    """Fail closed before a finance route can inspect or mutate application data."""

    core_url = getattr(request.app.state, "harness_core_base_url", "http://" + EXPECTED_HOST)
    port = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", core_url) if type(core_url) is str else None
    if port is None or int(port[1]) > 65535:
        raise HTTPException(status_code=503, detail="Harness core configuration is unavailable")
    if request.headers.get("host") != core_url.removeprefix("http://"):
        raise HTTPException(status_code=400, detail="invalid Harness host")
    if request.client is None or request.client.host not in LOOPBACK_CLIENTS:
        raise HTTPException(status_code=403, detail="Harness client must be loopback")

    authorization = request.headers.get("authorization", "")
    scheme, separator, supplied = authorization.partition(" ")
    if scheme != "Bearer" or separator != " " or not supplied or " " in supplied:
        raise HTTPException(status_code=401, detail="Harness authorization required")
    try:
        expected = request.app.state.credentials.get_secret(
            HARNESS_API_TOKEN_ACCOUNT
        )
    except CredentialUnavailable as exc:
        raise HTTPException(
            status_code=503, detail="Harness authorization is unavailable"
        ) from exc
    if not hmac.compare_digest(
        supplied.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="Harness authorization rejected")

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > MAX_REQUEST_BYTES:
                raise HTTPException(status_code=413, detail="request body too large")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid content length") from exc
    await _receive_replayable_body(request)


async def _receive_replayable_body(request: Request) -> None:
    """Bound the ASGI stream before Starlette joins it, then replay one body."""

    body_buffer = bytearray()
    message_count = 0
    while True:
        message = await request.receive()
        message_count += 1
        if message_count > MAX_REQUEST_MESSAGES:
            raise HTTPException(
                status_code=413,
                detail="request stream has too many messages",
            )
        if message.get("type") == "http.disconnect":
            raise HTTPException(status_code=400, detail="request disconnected")
        if message.get("type") != "http.request":
            raise HTTPException(status_code=400, detail="invalid request stream")
        body = message.get("body", b"")
        if not isinstance(body, bytes):
            raise HTTPException(status_code=400, detail="invalid request stream")
        if len(body) > MAX_REQUEST_BYTES - len(body_buffer):
            raise HTTPException(status_code=413, detail="request body too large")
        body_buffer.extend(body)
        if not message.get("more_body", False):
            break

    replay_body = bytes(body_buffer)
    replayed = False

    async def replay() -> Message:
        nonlocal replayed
        if not replayed:
            replayed = True
            return {
                "type": "http.request",
                "body": replay_body,
                "more_body": False,
            }
        return {"type": "http.request", "body": b"", "more_body": False}

    request._receive = replay


router = APIRouter(
    prefix="/api/v1/harness",
    dependencies=[Depends(require_harness_request)],
)


def _candidate_for(session: Session, receipt_id: str) -> FieldCandidate | None:
    return session.scalar(
        select(FieldCandidate)
        .where(FieldCandidate.receipt_id == receipt_id)
        .order_by(literal_column("field_candidates.rowid").desc())
        .limit(1)
    )


def _review_for(session: Session, receipt_id: str) -> ReviewVersion | None:
    return session.scalar(
        select(ReviewVersion)
        .where(ReviewVersion.receipt_id == receipt_id)
        .order_by(ReviewVersion.revision.desc())
        .limit(1)
    )


def _fields_for(session: Session, receipt: Receipt, *, allow_missing: bool = False) -> ReceiptDraftFields:
    review = _review_for(session, receipt.id)
    candidate = _candidate_for(session, receipt.id)
    raw = review.fields_json if review is not None else (
        candidate.fields_json if candidate is not None else None
    )
    if raw is None:
        if allow_missing:
            return ReceiptDraftFields()
        raise HTTPException(status_code=409, detail="receipt has no field candidate")
    try:
        return (
            ReceiptDraftFields.model_validate_json(raw, strict=True)
            if isinstance(raw, str)
            else ReceiptDraftFields.model_validate(raw, strict=True)
        )
    except (TypeError, ValueError, ValidationError) as exc:
        raise HTTPException(status_code=409, detail="receipt candidate is invalid") from exc


def _receipt_or_404(session: Session, receipt_id: UUID) -> Receipt:
    receipt = session.get(Receipt, str(receipt_id))
    if receipt is None:
        raise HTTPException(status_code=404, detail="receipt not found")
    return receipt


def _public_candidate(fields: ReceiptDraftFields) -> dict[str, object]:
    return {
        "document_kind": fields.document_kind,
        "expense_category_candidate": fields.expense_category_candidate,
        "issue_date": fields.issue_date.isoformat() if fields.issue_date else None,
        "currency": fields.currency,
        "total_fen": fields.total_fen,
    }


def _safe_ocr_excerpt(text: str | None, fields: ReceiptDraftFields) -> str | None:
    """Repeat only complete OCR lines containing already-public, matching values.

    No free-text names/identifiers/instructions or arbitrary OCR prefix is exposed.
    Exact full-line matching intentionally omits unfamiliar formats rather than
    guessing their meaning or disguising generated fields as original text.
    """
    if not text:
        return None
    selected: list[str] = []
    kinds: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or len(line) > 80:
            continue
        kind = None
        match = re.fullmatch(r"(?:开票日期|日期|Date)\s*[:：]\s*(\d{4}-\d{2}-\d{2})", line)
        if match and fields.issue_date is not None and match[1] == fields.issue_date.isoformat():
            kind = "date"
        match = re.fullmatch(r"(?:总金额(?:（元）|\(元\))?|支付金额|价税合计|Total)\s*[:：]\s*(?:CNY\s*|[¥￥]\s*)?([0-9]{1,12}(?:\.[0-9]{1,2})?)\s*(?:元)?", line)
        if match and fields.currency == "CNY" and fields.total_fen is not None:
            if Decimal(match[1]) * 100 == fields.total_fen:
                kind = "total"
        if re.fullmatch(r"(?:币种|Currency)\s*[:：]\s*CNY", line) and fields.currency == "CNY":
            kind = "currency"
        if kind is not None and kind not in kinds:
            kinds.add(kind)
            selected.append(line)
    return "\n".join(selected)[:256] or None


@router.get("/list_pending_reviews")
def list_pending_reviews(
    request: Request,
    state: PendingState = "REVIEW_REQUIRED",
    period: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    items: list[dict[str, object]] = []
    with Session(request.app.state.engine) as session:
        receipts = session.scalars(
            select(Receipt).where(Receipt.state == state).order_by(Receipt.id)
        ).all()
        for receipt in receipts:
            try:
                fields = _fields_for(session, receipt, allow_missing=True)
            except HTTPException:
                continue
            candidate_period = (
                fields.issue_date.strftime("%Y-%m") if fields.issue_date else None
            )
            if period is not None and candidate_period != period:
                continue
            items.append(
                {
                    "receipt_id": receipt.id,
                    "state": receipt.state,
                    "row_version": receipt.row_version,
                    "document_kind": fields.document_kind,
                    "expense_category_candidate": fields.expense_category_candidate,
                    "period": candidate_period,
                    "currency": fields.currency,
                    "total_fen": fields.total_fen,
                }
            )
    start = (page - 1) * page_size
    return {
        "items": items[start : start + page_size],
        "page": page,
        "page_size": page_size,
        "total": len(items),
    }


def _safe_fen(value: object) -> int | None:
    """Keep a receipt amount bounded before it crosses the Harness boundary."""

    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= 10**12:
        return None
    return value


@router.get("/list_adjustment_summary")
def list_adjustment_summary(request: Request):
    """Return a redacted, read-only view of invoice correction relations.

    The finance workbench remains the source of truth.  This route deliberately
    omits receipt IDs, issuer/invoice numbers, reasons, actor IDs, snapshots,
    paths and OCR.  It is an owner-facing signal for the function agent, not a
    replacement for opening the two invoices and checking tax evidence.
    """

    with Session(request.app.state.engine) as session:
        rows = session.scalars(
            select(ReceiptAdjustment)
            .order_by(ReceiptAdjustment.created_at, ReceiptAdjustment.id)
            .limit(MAX_ADJUSTMENT_ITEMS + 1)
        ).all()
        truncated = len(rows) > MAX_ADJUSTMENT_ITEMS
        rows = rows[:MAX_ADJUSTMENT_ITEMS]
        manifests = adjustment_manifest_for_receipts(
            session,
            {
                item_id
                for row in rows
                for item_id in (row.original_receipt_id, row.adjustment_receipt_id)
            },
        )

    by_id = {item["id"]: item for item in manifests}
    items: list[dict[str, object]] = []
    for row in rows:
        item = by_id.get(row.id)
        if not isinstance(item, dict):
            continue
        original_fields = item.get("original_fields")
        adjustment_fields = item.get("adjustment_fields")
        original_total = _safe_fen(
            original_fields.get("total_fen")
            if isinstance(original_fields, dict)
            else None
        )
        adjustment_total = _safe_fen(
            adjustment_fields.get("total_fen")
            if isinstance(adjustment_fields, dict)
            else None
        )
        items.append(
            {
                "relation_type": item.get("relation_type"),
                "relation_label": item.get("relation_label"),
                "effective_on": item.get("effective_on"),
                "stale": item.get("stale") is True,
                "original_total_fen": original_total,
                "adjustment_total_fen": adjustment_total,
            }
        )

    type_counts = Counter(item["relation_type"] for item in items)
    original_total = sum(
        item["original_total_fen"]
        for item in items
        if type(item["original_total_fen"]) is int
    )
    adjustment_total = sum(
        item["adjustment_total_fen"]
        for item in items
        if type(item["adjustment_total_fen"]) is int
    )
    return {
        "tool": "finance.receipt.adjustments",
        "domain": "finance",
        "mode": "deterministic-read-only",
        "mutated": False,
        "items": items,
        "summary": {
            "total_count": len(items),
            "returned_count": len(items),
            "stale_count": sum(1 for item in items if item["stale"]),
            "by_relation_type": dict(type_counts),
            "original_total_fen": original_total,
            "adjustment_total_fen": adjustment_total,
        },
        "truncated": truncated,
        "requires_human_confirmation": True,
        "coverage": "只读取红字/作废发票关系的脱敏摘要；不返回票据内部 ID、原件、理由、OCR 或写入能力。",
        "data_boundary": "这是内部核对关系摘要，不判断税务效力、会计处理或发票真伪；请在独立票据工作台逐张对照原票和调整票。",
    }


@router.get("/get_receipt_summary/{receipt_id}")
def get_receipt_summary(receipt_id: UUID, request: Request):
    with Session(request.app.state.engine) as session:
        receipt = _receipt_or_404(session, receipt_id)
        candidate = _candidate_for(session, receipt.id)
        fields = _fields_for(session, receipt, allow_missing=True)
        references = [{"kind": "receipt", "receipt_id": receipt.id}]
        attempt = session.get(OcrAttempt, candidate.source_attempt_id) if candidate and candidate.source_attempt_id else None
        if attempt is not None and attempt.receipt_id != receipt.id:
            attempt = None
        text = saved_ocr_text(request.app.state.data_root, attempt)
        excerpt = _safe_ocr_excerpt(text, fields)
        if text and attempt is not None:
            references.append({"kind": "ocr_attempt", "receipt_id": receipt.id, "attempt_id": attempt.id})
        return {
            "receipt_id": receipt.id,
            "state": receipt.state,
            "row_version": receipt.row_version,
            "candidate": _public_candidate(fields),
            "validation_error_codes": list(confirmation_errors(fields)),
            "has_candidate": candidate is not None,
            "ocr_excerpt": excerpt,
            "ocr_excerpt_status": "redacted" if excerpt else ("no_safe_excerpt" if text else "unavailable"),
            "evidence_references": references,
        }


@router.post(
    "/propose_classification/{receipt_id}",
    status_code=status.HTTP_201_CREATED,
)
async def propose_classification(receipt_id: UUID, request: Request):
    try:
        proposal = ClassificationProposal.model_validate(
            await request.json(), strict=True
        )
    except (ValueError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail="invalid classification proposal") from exc
    engine = request.app.state.engine
    with Session(engine, expire_on_commit=False) as session:
        begin_immediate(session)
        receipt = _receipt_or_404(session, receipt_id)
        if receipt.row_version != proposal.input_version:
            raise HTTPException(status_code=409, detail="receipt version is stale")
        if receipt.state != "REVIEW_REQUIRED":
            raise HTTPException(status_code=409, detail="receipt is not review pending")
        source = _candidate_for(session, receipt.id)
        if source is None:
            raise HTTPException(status_code=409, detail="receipt has no field candidate")
        fields = _fields_for(session, receipt).model_copy(
            update={
                "document_kind": proposal.document_kind,
                "expense_category_candidate": proposal.expense_category_candidate,
            }
        )
        candidate_id = str(uuid4())
        session.add(
            FieldCandidate(
                id=candidate_id,
                receipt_id=receipt.id,
                schema_version="receipt-fields/v1",
                fields_json=fields.model_dump(mode="json"),
                confidence_json=json.loads(source.confidence_json),
                source_attempt_id=source.source_attempt_id,
            )
        )
        session.flush()
        AuditStore(engine).append(
            action="harness_classification_candidate_created",
            actor_type="harness",
            actor_id="finance-profile",
            object_type="receipt",
            object_id=receipt.id,
            before_version=receipt.row_version,
            after_version=receipt.row_version,
            result="candidate_created",
            correlation_id=str(uuid4()),
            session=session,
        )
        session.commit()
        return {
            "receipt_id": receipt.id,
            "input_version": proposal.input_version,
            "candidate_id": candidate_id,
            "status": "candidate_created",
        }


@router.get("/explain_validation_errors/{receipt_id}")
def explain_validation_errors(
    receipt_id: UUID,
    request: Request,
    input_version: int = Query(ge=1),
):
    with Session(request.app.state.engine) as session:
        receipt = _receipt_or_404(session, receipt_id)
        if receipt.row_version != input_version:
            raise HTTPException(status_code=409, detail="receipt version is stale")
        fields = _fields_for(session, receipt, allow_missing=True)
        return {
            "receipt_id": receipt.id,
            "input_version": input_version,
            "errors": [
                {
                    "code": code,
                    "message": _ERROR_MESSAGES.get(code, "票据字段需要人工复核。"),
                }
                for code in confirmation_errors(fields)
            ],
        }


@router.get("/preview_monthly_package")
def preview_monthly_package(
    request: Request,
    period: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
):
    preview = request.app.state.package_service.preview(period)
    counts = Counter(blocker.code for blocker in preview.blockers)
    blocked_receipts = {blocker.receipt_id for blocker in preview.blockers}
    blocker_order = (
        "UNCONFIRMED",
        "MISSING_EVIDENCE",
        "HASH_MISMATCH",
        "NO_CURRENT_LEDGER_REVISION",
    )
    return {
        "period": preview.period,
        "eligible_count": len(preview.items),
        "blocked_receipt_count": len(blocked_receipts),
        "blockers": [
            {"code": code, "count": counts[code]}
            for code in blocker_order
            if counts[code]
        ],
    }


@router.get("/search_policies")
def search_policies(request: Request, topic: str | None = None,
                    query: str | None = None,
                    domain: str = "technical_guidance"):
    entries = list(request.query_params.multi_items())
    if (any(key not in {"topic", "query", "domain"} for key, _ in entries)
            or len(entries) != len({key for key, _ in entries})
            or (topic is not None and topic not in TOPIC_QUERIES)
            or (topic is None) == (query is None)):
        raise HTTPException(422, detail="invalid policy search")
    try:
        return query_policies(query=TOPIC_QUERIES[topic] if topic else query, domain=domain, topic=topic)
    except PolicySourcesUnavailable as exc:
        raise HTTPException(503, detail="registered policy sources are unavailable") from exc
    except ValueError as exc:
        raise HTTPException(422, detail="invalid policy search") from exc


@router.get("/get_budget_status")
def get_budget_status(request: Request):
    # Both components and thresholds come from one SELECT/snapshot; no reservation
    # mutations and no separate reads which could disagree during settlement.
    with Session(request.app.state.engine) as session:
        used, reserved = session.execute(select(
            func.coalesce(func.sum(ProviderUsage.actual_fen), 0),
            func.coalesce(func.sum(case((ProviderUsage.status == "active", ProviderUsage.reserved_fen), else_=0)), 0),
        )).one()
    total = used + reserved
    return {
        "total_fen": total,
        "used_fen": used,
        "reserved_fen": reserved,
        "warning": total >= WARNING_FEN,
        "hard_stopped": total >= HARD_LIMIT_FEN,
        "warning_threshold_fen": WARNING_FEN,
        "hard_limit_fen": HARD_LIMIT_FEN,
    }
