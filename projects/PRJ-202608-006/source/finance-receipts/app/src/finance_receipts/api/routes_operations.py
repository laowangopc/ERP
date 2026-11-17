"""Private operation status and password-reconfirmed runtime-owned backup."""
from datetime import timedelta, timezone
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from finance_receipts.api.routes_auth import require_authenticated_session, require_csrf
from finance_receipts.persistence.models import BackupRun
from finance_receipts.security.credentials import CredentialUnavailable, verify_admin_password


router = APIRouter()
PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
BEIJING = timezone(timedelta(hours=8))
MAX_FORM_BYTES = 8192
STATUS_LABELS = {
    "VERIFIED": "已完成并校验", "RUNNING": "进行中", "SNAPSHOT_FAILED": "资料准备未完成",
    "BACKUP_FAILED": "备份未完成", "CHECK_FAILED": "备份校验未完成",
    "CREDENTIAL_FAILED": "备份验证未通过", "CLEANUP_FAILED": "备份收尾未完成",
    "STATE_FAILED": "结果待核对", "STATE_UNKNOWN": "结果待核对",
}
MODE_LABELS = {
    "offline-registered-replay": "离线试用",
    "glm-flash-synthetic": "模型试用（合成票据）",
    "siliconflow-synthetic": "模型试用（合成票据）",
    "siliconflow-receipts": "云端识别",
}


def _error(request, status, message):
    return request.app.state.templates.TemplateResponse(request=request, name="error.html",
        context={"message": message, "login_required": status == 401},
        status_code=status, headers=PRIVATE_HEADERS)


def _availability(request):
    backup = getattr(request.app.state, "backup_service", None)
    runtime = getattr(request.app.state, "runtime_service", None)
    kinds = getattr(backup, "repository_kinds", {})
    configured = {name: name in kinds for name in ("A", "B")}
    available = all(configured.values()) and callable(getattr(runtime, "backup", None))
    if not all(configured.values()):
        reason = "尚未配置备份位置。请先在中心主机完成备份配置，再返回这里。"
    elif not available:
        reason = "当前页面暂时不能发起备份，请从中心主机正在运行的工作台重试。"
    else:
        reason = ""
    return backup, runtime, configured, available, reason


@router.get("/operations")
def operations(request: Request):
    try:
        user = require_authenticated_session(request)
        if request.query_params:
            raise HTTPException(422, "页面参数无效，请从导航重新打开运行与备份。")
        _, _, configured, available, reason = _availability(request)
        with Session(request.app.state.engine) as session:
            records = session.execute(select(BackupRun.repository_id, BackupRun.started_at,
                BackupRun.finished_at, BackupRun.verification_status)
                .order_by(BackupRun.started_at.desc(), BackupRun.id.desc()).limit(25)).all()
        history = [{"repository": row.repository_id if row.repository_id in {"A", "B"} else "待核对",
                    "started": row.started_at.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M"),
                    "finished": row.finished_at.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M") if row.finished_at else "尚未结束",
                    "status": STATUS_LABELS.get(row.verification_status, "结果待核对")} for row in records]
        profile = getattr(request.app.state, "processing_profile", "offline-registered-replay")
        mode = MODE_LABELS.get(profile, "当前模式待确认")
        return request.app.state.templates.TemplateResponse(request=request, name="operations.html",
            context={"nav": "operations", "csrf_token": user.csrf_token, "mode": mode,
                     "configured": configured, "backup_available": available,
                     "disabled_reason": reason, "history": history}, headers=PRIVATE_HEADERS)
    except HTTPException as exc:
        return _error(request, exc.status_code, exc.detail)
    except Exception:
        return _error(request, 503, "运行与备份状态暂时无法查看，请稍后重试。")


async def _form(request):
    if request.query_params:
        raise HTTPException(422, "备份参数无效，请返回页面重新确认。")
    if request.headers.get("content-type", "").split(";", 1)[0].strip() != "application/x-www-form-urlencoded":
        raise HTTPException(422, "请从运行与备份页面确认备份。")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_FORM_BYTES:
            raise HTTPException(413, "提交内容过长，请返回页面重新填写。")
        body.extend(chunk)
    try:
        pairs = parse_qsl(body.decode("utf-8"), keep_blank_values=True, strict_parsing=True,
                          encoding="utf-8", errors="strict", max_num_fields=2)
    except (UnicodeError, ValueError):
        raise HTTPException(422, "备份参数无效，请返回页面重新确认。") from None
    if len(pairs) != 2 or {key for key, _ in pairs} != {"csrf_token", "confirm_password"}:
        raise HTTPException(422, "备份参数无效，请返回页面重新确认。")
    return dict(pairs)


@router.post("/operations/backup")
async def backup_now(request: Request):
    try:
        user = require_authenticated_session(request)
        form = await _form(request)
        require_csrf(request, user, form["csrf_token"])
        password = form["confirm_password"]
        if not 1 <= len(password) <= 1024:
            raise HTTPException(422, "请输入管理员密码后再备份。")
        try:
            accepted = await run_in_threadpool(verify_admin_password, request.app.state.credentials, password)
        except CredentialUnavailable:
            raise HTTPException(503, "暂时无法验证密码，请稍后重试。") from None
        if not accepted:
            raise HTTPException(403, "密码不正确，请返回后重试。")
        service, runtime, _, available, reason = _availability(request)
        if not available:
            raise HTTPException(409, reason)
        outcomes = await run_in_threadpool(runtime.backup, service)
        if (not isinstance(outcomes, dict) or set(outcomes) != {"A", "B"}
                or any(getattr(outcome, "verification_status", None) != "VERIFIED"
                       for outcome in outcomes.values())):
            raise HTTPException(503, "本次备份尚未确认完成，请先核对备份状态，不要重复提交。")
        return RedirectResponse("/operations", status_code=303, headers=PRIVATE_HEADERS)
    except HTTPException as exc:
        return _error(request, exc.status_code, exc.detail)
    except Exception:
        return _error(request, 503, "备份暂时无法完成，请先查看备份记录，稍后再试。")
