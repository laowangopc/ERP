"""Authenticated owner-only monthly handover pages and commands."""
from datetime import date
from hashlib import sha256
from urllib.parse import quote
from uuid import uuid4
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from finance_receipts.api.routes_auth import require_authenticated_session, require_csrf
from finance_receipts.security.credentials import CredentialUnavailable, verify_admin_password
from finance_receipts.archive.handover import HandoverService, HandoverConflict, MAX_FILE, ACTIONS
from finance_receipts.archive.ledger import validate_period
from finance_receipts.persistence.models import ExportPackage

router = APIRouter()


def service(request):
    return HandoverService(request.app.state.package_service)


def call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except LookupError as exc:
        raise HTTPException(404, "没有找到交接资料，请返回月度交付。") from exc
    except HandoverConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, "填写内容无效，请核对月份、日期和操作后重试。") from exc
    except OperationalError as exc:
        raise HTTPException(503, "暂时无法完成，请刷新查看是否已保存；若仍失败，请联系维护人员检查存储空间和数据库。") from exc


def page(request, identity, **context):
    return request.app.state.templates.TemplateResponse(request=request, name="handover.html",
        context=dict(csrf_token=identity.csrf_token, nav="monthly", key=lambda:str(uuid4()),
            today=date.today().isoformat(), actions=ACTIONS, **context), headers={"Cache-Control":"no-store"})


@router.get("/handovers")
def listing(request: Request):
    identity = require_authenticated_session(request)
    return request.app.state.templates.TemplateResponse(request=request, name="handovers.html",
        context=dict(nav="monthly", records=call(service(request).listing)), headers={"Cache-Control":"no-store"})


@router.get("/handover")
def entry(request: Request, period: str):
    identity = require_authenticated_session(request)
    existing = call(service(request).for_period, period)
    if existing:
        return RedirectResponse("/handovers/" + existing["id"], 303)
    return page(request, identity, period=period, record=None, packages=[])


def available_packages(request, period):
    with Session(request.app.state.engine) as session:
        return [dict(id=p.id, manifest_sha256=p.manifest_sha256, created_at=p.created_at.isoformat())
                    for p in session.scalars(select(ExportPackage).where(
                        ExportPackage.period == period, ExportPackage.status == "COMPLETED")
                        .order_by(ExportPackage.created_at.desc()))]


@router.get("/handovers/{handover_id}")
def detail(request: Request, handover_id: str):
    identity = require_authenticated_session(request)
    record = call(service(request).detail, handover_id)
    packages = call(available_packages, request, record["period"])
    return page(request, identity, period=record["period"], record=record, packages=packages)


@router.get("/handovers/{handover_id}/record")
def record(request: Request, handover_id: str):
    require_authenticated_session(request)
    from fastapi.responses import JSONResponse
    return JSONResponse(call(service(request).detail, handover_id), headers={"Cache-Control":"no-store"})


async def form_body(request):
    limit = MAX_FILE + 65536
    body = bytearray()
    count = 0
    async for chunk in request.stream():
        count += 1
        if count > 4096 or len(chunk) > limit - len(body):
            raise HTTPException(413, "交接材料过大，请选择 8 MB 内的附件。")
        body.extend(chunk)
    request._body = bytes(body)
    return await request.form(max_files=1, max_fields=150, max_part_size=limit)


async def execute(request, handover_id):
    identity = require_authenticated_session(request)
    form = await form_body(request)
    try:
        # Body parsing/upload may await. Reload the signed owner identity instead
        # of treating the pre-await BrowserSession as continuing authority.
        current = require_authenticated_session(request)
        if current.actor != identity.actor:
            raise HTTPException(401, "登录已变化，请重新登录后办理交接。")
        for name in ("csrf_token", "confirmed", "confirm_password"):
            if len(form.getlist(name)) != 1 or not isinstance(form.get(name), str):
                raise HTTPException(422, "请重新打开交接页面，明确确认并填写登录密码。")
        submitted_csrf = form["csrf_token"]
        require_csrf(request, current, submitted_csrf)
        if form["confirmed"] != "true":
            raise HTTPException(422, "请先核对实际沟通及材料，明确确认本次登记。")
        try:
            accepted = verify_admin_password(request.app.state.credentials, form["confirm_password"])
        except CredentialUnavailable:
            raise HTTPException(503, "暂时不能确认本次登记，请稍后重新办理。") from None
        if not accepted:
            raise HTTPException(403, "登录密码不正确，请重新打开页面后办理。")

        def authorize():
            # Request-only capability: neither password nor CSRF enters the
            # native command fingerprint, event, history, file or audit.
            fresh = require_authenticated_session(request)
            if fresh.actor != identity.actor:
                raise HTTPException(401, "登录已变化，请重新登录后办理交接。")
            require_csrf(request, fresh, submitted_csrf)
        allowed = {"key", "action", "version", "round", "period", "recipient", "note", "person", "channel",
                   "occurred_on", "package_id", "manifest_sha256", "issue_id", "no_file_reason"}
        body = {k:form[k] for k in allowed if k in form}
        if any(not isinstance(v, str) for v in body.values()):
            raise HTTPException(422, "表单内容无效，请刷新后重新填写。")
        for name in ("version", "round"):
            if name in body:
                try:
                    body[name] = int(body[name])
                except ValueError:
                    raise HTTPException(422, "页面已过期，请刷新后重试。") from None
        body["file_ids"] = form.getlist("file_ids")
        # A single native select binds both id and manifest hash without Javascript.
        if "package" in form:
            try:
                body["package_id"], body["manifest_sha256"] = form["package"].split(":")
            except (ValueError, AttributeError):
                raise HTTPException(422, "请选择交付包。") from None
        uploaded = form.get("file")
        raw, filename = None, None
        if body.get("action") == "upload":
            if not isinstance(uploaded, UploadFile):
                raise HTTPException(422, "请选择要保存的交接材料。")
            raw, filename = await uploaded.read(MAX_FILE+1), uploaded.filename
        elif uploaded is not None:
            raise HTTPException(422, "请先通过交接材料入口上传附件。")
        authorize()
        result = await run_in_threadpool(call, service(request).command, handover_id, body,
                                        identity.actor, raw=raw, filename=filename, authorize=authorize)
    finally:
        await form.close()
    if form.get("response_mode") == "json":
        from fastapi.responses import JSONResponse
        return JSONResponse(result, headers={"Cache-Control":"no-store"})
    return RedirectResponse("/handovers/" + result["id"] + "?saved=1", 303)


@router.post("/handovers")
async def create(request: Request):
    return await execute(request, None)


@router.post("/handovers/{handover_id}/action")
async def action(request: Request, handover_id: str):
    return await execute(request, handover_id)


@router.get("/handovers/{handover_id}/files/{file_id}")
def download(request: Request, handover_id: str, file_id: str):
    require_authenticated_session(request)
    raw, name, digest = call(service(request).file, handover_id, file_id)
    return Response(raw, media_type="application/octet-stream", headers={
        "Content-Disposition":"attachment; filename*=UTF-8''" + quote(name, safe=""),
        "Cache-Control":"no-store", "X-Content-Type-Options":"nosniff", "X-Content-SHA256":digest,
        "Content-Security-Policy":"sandbox; default-src 'none'"})


@router.get("/handovers/{handover_id}/archive")
def archive(request: Request, handover_id: str):
    require_authenticated_session(request)
    raw = call(service(request).archive, handover_id)
    return Response(raw, media_type="application/zip", headers={
        "Content-Disposition":f'attachment; filename="monthly-handover-{handover_id}.zip"',
        "Cache-Control":"no-store", "X-Content-Type-Options":"nosniff", "X-Content-SHA256":sha256(raw).hexdigest()})
