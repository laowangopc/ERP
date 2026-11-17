"""Authenticated human-review routes."""

from datetime import date
from typing import Any
import re
import hmac
import uuid
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from finance_receipts.api.routes_auth import (
    require_authenticated_session,
    require_csrf,
)
from finance_receipts.domain.schemas import ReceiptDraftFields, ReceiptFields
from finance_receipts.archive.ledger import LedgerConflict, LedgerService, validate_period, association_snapshot
from finance_receipts.api.routes_workbench import render, review_context, current_amount_review
from finance_receipts.audit.service import AuditStore
from finance_receipts.persistence.models import LedgerEntry, Receipt
from sqlalchemy import select
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.review.service import (
    ConfirmationRejected,
    ReviewDataError,
    ReviewNotFound,
    VersionConflict,
    append_review_edit,
    confirm_receipt,
    load_review_document,
)
from finance_receipts.review.adjustments import (
    AdjustmentConflict,
    AdjustmentRejected,
    add_receipt_adjustment,
    list_receipt_adjustments,
    AdjustmentNotFound,
    preview_receipt_adjustment_review,
    reconfirm_receipt_adjustment,
)
from finance_receipts.security.credentials import (
    CredentialUnavailable,
    verify_admin_password,
)


router = APIRouter()


def _friendly_error(status_code: int, detail: str, exc: Exception | None = None):
    error = HTTPException(status_code=status_code, detail=detail)
    if exc is not None:
        raise error from exc
    raise error


@router.get("/receipts/{receipt_id}", response_class=HTMLResponse)
def review_page(request: Request, receipt_id: str):
    session = require_authenticated_session(request)
    try:
        with Session(request.app.state.engine) as database_session:
            document = load_review_document(database_session, receipt_id)
            association = database_session.scalar(select(LedgerEntry).where(LedgerEntry.receipt_id == receipt_id))
            archive_period = association.period if association is not None else None
            database_session.rollback()
    except ReviewNotFound as exc:
        _friendly_error(404, "没有找到这张票据。", exc)
    except ReviewDataError as exc:
        return render(request,"receipt_status.html",**review_context(request,receipt_id,None,session))
    context=review_context(request,receipt_id,document,session)
    revision=request.query_params.get("revision")
    if revision is not None:
        selected=next((item for item in context["history"] if str(item["revision"])==revision),None)
        if selected is None:
            _friendly_error(404,"没有找到这一份历史记录，请返回票据。")
        context.update(fields=selected["fields"],historical=selected)
    return render(request,"review.html",**context)


@router.get("/receipts/{receipt_id}/confirm", response_class=HTMLResponse)
def confirmation_page(request: Request, receipt_id: str):
    session = require_authenticated_session(request)
    try:
        with Session(request.app.state.engine) as database_session:
            document = load_review_document(database_session, receipt_id)
            database_session.rollback()
    except ReviewNotFound as exc:
        _friendly_error(404, "没有找到这张票据。", exc)
    except ReviewDataError as exc:
        _friendly_error(409, "这张票据目前不能确认，请返回后重试。", exc)
    return render(request,"confirm.html",**review_context(request,receipt_id,document,session))


@router.post("/receipts/{receipt_id}/confirm")
async def confirm(request: Request, receipt_id: str):
    browser_session = require_authenticated_session(request)
    form = await request.form()
    csrf_token = _form_text(form, "csrf_token", required=False)
    require_csrf(request, browser_session, csrf_token)
    row_version = _form_text(form, "row_version")
    confirm_password = _form_text(form, "confirm_password")
    archive_period = _form_text(form, "archive_period", required=False)
    archive_intent = _form_text(form, "archive_intent", required=False)
    if archive_intent not in {"", "archive"}:
        _friendly_error(422, "请选择有效归档月份后再确认归档。")
    if archive_intent == "archive" or archive_period:
        try:
            validate_period(archive_period)
        except ValueError as exc:
            _friendly_error(422, "请选择有效归档月份后再确认归档。", exc)
    correlation_id = str(uuid.uuid4())
    submitted_version = _parse_row_version(row_version)
    draft_fields = _receipt_fields_from_form(form)
    try:
        submitted_fields = ReceiptFields.model_validate(
            draft_fields.model_dump(mode="python"), strict=True
        )
    except ValidationError as exc:
        _friendly_error(422, "请补全或修正票据信息后再确认。", exc)
    try:
        password_matches = verify_admin_password(
            request.app.state.credentials, confirm_password
        )
    except CredentialUnavailable as exc:
        _friendly_error(503, "暂时无法确认，请稍后重试。", exc)
    if not password_matches:
        _friendly_error(403, "密码不正确，请重试。")
    try:
        with Session(request.app.state.engine) as database_session:
            begin_immediate(database_session)
            saved = load_review_document(database_session, receipt_id)
            amounts = current_amount_review(database_session, request.app.state.data_root,
                                            receipt_id, submitted_fields.model_dump(mode="json"))
            if amounts['conflict']:
                acknowledged = _form_text(form, 'amount_override', required=False) == 'on'
                reason = _form_text(form, 'amount_override_reason', required=False).strip()
                if (not acknowledged or reason not in {'ocr_amount_incorrect', 'ocr_amount_ambiguous'}
                        or submitted_fields.model_dump(mode='json') != saved.fields.model_dump(mode='json')):
                    _friendly_error(422, '金额与识别原文存在冲突。请返回编辑页核对并保存；若原文识别有误，请在确认页说明原件核对依据。')
            prior=database_session.scalar(select(LedgerEntry).where(LedgerEntry.receipt_id==receipt_id))
            prior_snapshot=_form_text(form,"association_snapshot",required=False)
            if prior is not None and (not archive_period or not prior_snapshot):
                _friendly_error(422,"请刷新确认页面，重新选择归档月份后再确认。")
            if prior is not None and (re.fullmatch(r"[a-f0-9]{64}",prior_snapshot) is None or not hmac.compare_digest(association_snapshot(prior),prior_snapshot)):
                raise VersionConflict(receipt_id)
            if prior is None and prior_snapshot:
                raise VersionConflict(receipt_id)
            confirm_receipt(
                database_session,
                receipt_id,
                submitted_version,
                submitted_fields,
                browser_session.actor,
                correlation_id=correlation_id,
            )
            if amounts['conflict']:
                AuditStore(database_session.get_bind()).append(
                    action='review.amount_override', actor_type='human', actor_id=browser_session.actor,
                    object_type='receipt', object_id=receipt_id,
                    before_version=submitted_version, after_version=submitted_version + 1,
                    result=reason, correlation_id=correlation_id, session=database_session,
                )
            if archive_period:
                ledger=LedgerService(request.app.state.engine)
                if prior is not None:
                    ledger.reclassify_in_session(database_session,receipt_id,period=archive_period,document_kind=submitted_fields.document_kind,expected_snapshot=prior_snapshot,actor=browser_session.actor,correlation_id=correlation_id)
                else:
                    ledger.assign_in_session(
                        database_session,
                        receipt_id,
                        period=archive_period,
                        document_kind=submitted_fields.document_kind,
                        actor=browser_session.actor,
                        correlation_id=correlation_id,
                    )
            database_session.commit()
    except ReviewNotFound as exc:
        _friendly_error(404, "没有找到这张票据。", exc)
    except VersionConflict as exc:
        _friendly_error(409, "这张票据已被更新，请刷新后再操作。", exc)
    except (ReviewDataError, ConfirmationRejected) as exc:
        _friendly_error(422, "请补全或修正票据信息后再确认。", exc)
    except (ValueError, LedgerConflict) as exc:
        _friendly_error(422, "请选择有效归档月份后再确认归档。", exc)
    return RedirectResponse(f"/receipts/{receipt_id}", status_code=303)


@router.post("/receipts/{receipt_id}/edit")
async def edit(request: Request, receipt_id: str):
    browser_session = require_authenticated_session(request)
    form = await request.form()
    csrf_token = _form_text(form, "csrf_token", required=False)
    require_csrf(request, browser_session, csrf_token)
    row_version = _form_text(form, "row_version")
    submitted_version = _parse_row_version(row_version)
    fields = _receipt_fields_from_form(form)
    try:
        with Session(request.app.state.engine) as database_session:
            begin_immediate(database_session)
            append_review_edit(
                database_session,
                receipt_id,
                submitted_version,
                fields,
                browser_session.actor,
            )
            database_session.commit()
    except VersionConflict as exc:
        _friendly_error(409, "这张票据已被更新，请刷新后再操作。", exc)
    return RedirectResponse(f"/receipts/{receipt_id}?saved=1", status_code=303)


@router.post('/receipts/{receipt_id}/amounts/from-evidence')
async def save_evidence_amounts(request: Request, receipt_id: str):
    browser_session = require_authenticated_session(request)
    form = await request.form()
    require_csrf(request, browser_session, _form_text(form, 'csrf_token', required=False))
    version = _parse_row_version(_form_text(form, 'row_version'))
    try:
        with Session(request.app.state.engine) as session:
            begin_immediate(session)
            saved = load_review_document(session, receipt_id)
            if saved.row_version != version or saved.state.value != 'REVIEW_REQUIRED':
                raise VersionConflict(receipt_id)
            fields = saved.fields.model_dump(mode='json')
            amounts = current_amount_review(session, request.app.state.data_root, receipt_id, fields)
            if not amounts['complete'] or amounts['ambiguous']:
                _friendly_error(422, '原文金额不完整或存在冲突，请对照原件手动填写。')
            updated = ReceiptDraftFields.model_validate_json(json.dumps({**fields, **amounts['values']}))
            append_review_edit(session, receipt_id, version, updated, browser_session.actor)
            session.commit()
    except ReviewNotFound as exc:
        _friendly_error(404, '没有找到这张票据。', exc)
    except VersionConflict as exc:
        _friendly_error(409, '这张票据已被更新，请刷新后再操作。', exc)
    except ReviewDataError as exc:
        _friendly_error(422, '请返回票据重新核对后操作。', exc)
    return RedirectResponse(f'/receipts/{receipt_id}?saved=1', status_code=303)


@router.post("/receipts/{receipt_id}/adjustments")
async def link_adjustment(request: Request, receipt_id: str):
    """Link a confirmed red-letter/void invoice to this confirmed invoice."""

    browser_session = require_authenticated_session(request)
    form = await request.form()
    require_csrf(request, browser_session, _form_text(form, "csrf_token", required=False))
    submitted_version = _parse_row_version(_form_text(form, "row_version"))
    adjustment_receipt_id = _form_text(form, "adjustment_receipt_id").strip()
    relation_type = _form_text(form, "relation_type")
    reason = _form_text(form, "reason").strip()
    effective_on = _form_text(form, "effective_on")
    confirm_password = _form_text(form, "confirm_password")
    try:
        password_matches = verify_admin_password(
            request.app.state.credentials, confirm_password
        )
    except CredentialUnavailable as exc:
        _friendly_error(503, "暂时无法保存关联，请稍后重试。", exc)
    if not password_matches:
        _friendly_error(403, "密码不正确，请重试。")
    try:
        with Session(request.app.state.engine) as database_session:
            begin_immediate(database_session)
            receipt = database_session.get(Receipt, receipt_id)
            if receipt is None:
                _friendly_error(404, "没有找到这张票据。")
            if receipt.row_version != submitted_version:
                raise VersionConflict(receipt_id)
            add_receipt_adjustment(
                database_session,
                original_receipt_id=receipt_id,
                adjustment_receipt_id=adjustment_receipt_id,
                relation_type=relation_type,
                reason=reason,
                effective_on=effective_on,
                actor_id=browser_session.actor,
                correlation_id=str(uuid.uuid4()),
            )
            database_session.commit()
    except VersionConflict as exc:
        _friendly_error(409, "这张票据已被更新，请刷新后再操作。", exc)
    except AdjustmentConflict as exc:
        _friendly_error(409, "这条红字/作废关联已经存在，请刷新票据后查看。", exc)
    except AdjustmentRejected as exc:
        _friendly_error(422, str(exc), exc)
    return RedirectResponse(f"/receipts/{receipt_id}?adjustment=added", status_code=303)


@router.get('/receipts/{receipt_id}/adjustments/{relation_id}/review')
def adjustment_review_preview(request: Request, receipt_id: str, relation_id: str):
    require_authenticated_session(request)
    try:
        with Session(request.app.state.engine) as session:
            begin_immediate(session)
            preview = preview_receipt_adjustment_review(session, relation_id, request.app.state.data_root)
            if receipt_id not in {preview['basis']['relation']['original_receipt_id'], preview['basis']['relation']['adjustment_receipt_id']}:
                _friendly_error(404, '此更正关系不属于当前票据，请返回原票核对。')
            return preview
    except AdjustmentNotFound as error:
        _friendly_error(404, '没有找到这条更正关系，请刷新后重试。', error)
    except (AdjustmentRejected, ValueError, OSError) as error:
        _friendly_error(422, '更正依据暂不可核对，请检查原票、更正票和原件后重试。', error)


@router.post('/receipts/{receipt_id}/adjustments/{relation_id}/reconfirm')
async def adjustment_review_reconfirm(request: Request, receipt_id: str, relation_id: str):
    identity = require_authenticated_session(request)
    form = await request.form()
    identity = require_authenticated_session(request)
    require_csrf(request, identity, _form_text(form, 'csrf_token', required=False))
    if _form_text(form, 'confirmed', required=False) != 'true':
        _friendly_error(422, '请先对照原票和更正票，明确确认本次重核。')
    try:
        if not verify_admin_password(request.app.state.credentials, _form_text(form, 'confirm_password')):
            _friendly_error(403, '密码不正确，请重试。')
    except CredentialUnavailable as error:
        _friendly_error(503, '暂时无法保存重核，请稍后重试。', error)
    try:
        sequence = int(_form_text(form, 'expected_sequence'))
        if sequence < 0 or str(sequence) != _form_text(form, 'expected_sequence'):
            raise ValueError()
        with Session(request.app.state.engine) as session:
            begin_immediate(session)
            identity = require_authenticated_session(request)
            require_csrf(request, identity, _form_text(form, 'csrf_token', required=False))
            from finance_receipts.persistence.models import ReceiptAdjustment
            relation = session.get(ReceiptAdjustment, relation_id)
            if relation is None or receipt_id not in {relation.original_receipt_id, relation.adjustment_receipt_id}:
                _friendly_error(404, '此更正关系不属于当前票据，请返回原票核对。')
            result = reconfirm_receipt_adjustment(session, relation_id=relation_id,
                data_root=request.app.state.data_root, request_id=_form_text(form, 'request_id'),
                expected_sequence=sequence, basis_fingerprint=_form_text(form, 'basis_fingerprint'),
                actor_id=identity.actor, note=_form_text(form, 'note'))
            current_identity = require_authenticated_session(request)
            require_csrf(request, current_identity, _form_text(form, 'csrf_token', required=False))
            session.commit()
            return result
    except AdjustmentConflict as error:
        _friendly_error(409, '原票、更正票或重核意见已变化，请刷新后重新核对。', error)
    except AdjustmentNotFound as error:
        _friendly_error(404, '没有找到这条更正关系，请刷新后重试。', error)
    except (AdjustmentRejected, ValueError, OSError) as error:
        _friendly_error(422, '重核未保存，请检查确认版本、原件及说明后重试。', error)


def _parse_row_version(value: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        _friendly_error(422, "页面信息无效，请刷新后重试。", exc)
    if parsed < 1 or str(parsed) != value.strip():
        _friendly_error(422, "页面信息无效，请刷新后重试。")
    return parsed


def _form_text(form, key: str, *, required: bool = True) -> str:
    value = form.get(key)
    if not isinstance(value, str):
        if required:
            _friendly_error(422, "请填写完整后再提交。")
        return ""
    return value


def _receipt_fields_from_form(form) -> ReceiptDraftFields:
    amounts={}
    for key in ("subtotal","tax","total"):
        if key+"_yuan" in form:
            value=_form_text(form,key+"_yuan",required=False).strip()
            if len(value)>128 or (value and re.fullmatch(r"(0|[1-9][0-9]*)(\.[0-9]{1,2})?",value) is None):
                _friendly_error(422,"金额最多填写两位小数，请检查后重新保存。")
            whole,_,fraction=value.partition(".")
            amounts[key+"_fen"]=str(int(whole)*100+int(fraction.ljust(2,"0"))) if value else ""
            if key+"_fen" in form and _form_text(form,key+"_fen",required=False)!=amounts[key+"_fen"]:
                _friendly_error(422,"金额信息不一致，请刷新后重新填写。")
        else:
            amounts[key+"_fen"]=_form_text(form,key+"_fen",required=key=="total")
    return _parse_receipt_fields(
        {
            "schema_version": _form_text(form, "schema_version"),
            "document_kind": _form_text(form, "document_kind"),
            "expense_category_candidate": _form_text(
                form, "expense_category_candidate", required=False
            ),
            "issuer_name": _form_text(form, "issuer_name", required=False),
            "invoice_number": _form_text(
                form, "invoice_number", required=False
            ),
            "issue_date": _form_text(form, "issue_date", required=False),
            "currency": _form_text(form, "currency"),
            **amounts,
        }
    )


def _parse_receipt_fields(form: dict[str, str]) -> ReceiptDraftFields:
    try:
        payload: dict[str, Any] = {
            "schema_version": form["schema_version"].strip(),
            "document_kind": _optional_text(form["document_kind"]),
            "expense_category_candidate": _optional_text(
                form["expense_category_candidate"]
            ),
            "issuer_name": _optional_text(form["issuer_name"]),
            "invoice_number": _optional_text(form["invoice_number"]),
            "issue_date": (
                date.fromisoformat(form["issue_date"].strip())
                if form["issue_date"].strip()
                else None
            ),
            "currency": _optional_text(form["currency"]),
            "subtotal_fen": _optional_integer(form["subtotal_fen"]),
            "tax_fen": _optional_integer(form["tax_fen"]),
            "total_fen": _optional_integer(form["total_fen"]),
        }
        return ReceiptDraftFields.model_validate(payload, strict=True)
    except (KeyError, TypeError, ValueError, ValidationError) as exc:
        _friendly_error(422, "请检查票据信息后再提交。", exc)


def _optional_text(value: str) -> str | None:
    normalized = value.strip()
    return normalized or None


def _optional_integer(value: str) -> int | None:
    normalized = value.strip()
    return _required_integer(normalized) if normalized else None


def _required_integer(value: str) -> int:
    normalized = value.strip()
    parsed = int(normalized)
    if str(parsed) != normalized:
        raise ValueError("amount must be a canonical integer")
    return parsed
