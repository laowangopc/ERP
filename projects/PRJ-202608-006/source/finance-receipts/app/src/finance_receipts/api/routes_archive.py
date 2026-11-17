"""Authenticated archive preview and password-reconfirmed publication route."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from finance_receipts.api.routes_auth import (
    require_authenticated_session,
    require_csrf,
)
from finance_receipts.archive.package import PackageBlocked
from finance_receipts.security.credentials import (
    CredentialUnavailable,
    verify_admin_password,
)


router = APIRouter()


@router.get("/archive/{period}/preview")
def archive_preview(request: Request, period: str):
    require_authenticated_session(request)
    try:
        preview = request.app.state.package_service.preview(period)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="请检查归档月份。") from exc
    return {
        "period": preview.period,
        "is_valid": preview.is_valid,
        "items": [item.__dict__ for item in preview.items],
        "blockers": [blocker.__dict__ for blocker in preview.blockers],
    }


@router.post("/archive/{period}/build")
async def archive_build(request: Request, period: str):
    session = require_authenticated_session(request)
    form = await request.form()
    csrf = form.get("csrf_token")
    require_csrf(request, session, csrf if isinstance(csrf, str) else "")
    password = form.get("confirm_password")
    if not isinstance(password, str) or not password:
        raise HTTPException(status_code=422, detail="请输入密码后再导出。")
    try:
        accepted = await run_in_threadpool(
            verify_admin_password, request.app.state.credentials, password
        )
    except CredentialUnavailable as exc:
        raise HTTPException(status_code=503, detail="暂时无法导出，请稍后重试。") from exc
    if not accepted:
        raise HTTPException(status_code=403, detail="密码不正确，请重试。")
    try:
        preview=await run_in_threadpool(request.app.state.package_service.preview,period)
        if not preview.items and not preview.blockers:
            raise HTTPException(409,"本月暂无可交付票据，请先确认票据并选择月份。")
        capability = request.app.state.package_service._mint_after_web_reconfirmation(
            period=period,
            session_binding=session.csrf_token,
            actor=session.actor,
        )
        result = await run_in_threadpool(
            request.app.state.package_service.publish_with_capability,
            capability,
            period=period,
            session_binding=session.csrf_token,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="请检查归档月份。") from exc
    except PackageBlocked as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "归档包尚不能导出，请先处理阻断项。",
                "blockers": [blocker.__dict__ for blocker in exc.preview.blockers],
            },
        ) from exc
    if form.get("response_mode")=="html":
        return RedirectResponse(f"/monthly?period={result.period}",303)
    return JSONResponse(
        {
            "package_id": result.package_id,
            "period": result.period,
            "status": result.status,
            "path": result.path.as_posix(),
            "manifest_sha256": result.manifest_sha256,
        },
        status_code=201,
    )
