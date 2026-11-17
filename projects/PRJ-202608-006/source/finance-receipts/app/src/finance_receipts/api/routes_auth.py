"""Single-user authentication routes."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from finance_receipts.security.credentials import (
    CredentialUnavailable,
    verify_admin_password,
)
from finance_receipts.security.session import (
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    BrowserSession,
)


router = APIRouter()


def _set_session_cookie(response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="strict",
        path="/",
    )


def current_browser_session(request: Request) -> BrowserSession | None:
    return request.app.state.session_manager.load(
        request.cookies.get(SESSION_COOKIE_NAME)
    )


def require_authenticated_session(request: Request) -> BrowserSession:
    session = current_browser_session(request)
    if session is None or not session.authenticated or session.actor is None:
        raise HTTPException(
            status_code=401,
            detail="登录已失效，请重新登录。",
        )
    return session


def require_csrf(request: Request, session: BrowserSession, submitted: str) -> None:
    if not request.app.state.session_manager.csrf_matches(session, submitted):
        raise HTTPException(
            status_code=403,
            detail="页面已过期，请刷新后重试。",
        )


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    session = current_browser_session(request)
    token: str | None = None
    if session is None:
        session, token = request.app.state.session_manager.issue(
            authenticated=False
        )
    response = request.app.state.templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "csrf_token": session.csrf_token,
            "authenticated": session.authenticated,
        },
    )
    if token is not None:
        _set_session_cookie(response, token)
    return response


@router.post("/login")
async def login(request: Request):
    session = current_browser_session(request)
    if session is None:
        raise HTTPException(
            status_code=401,
            detail="登录页面已失效，请刷新后重试。",
        )
    form = await request.form()
    csrf_token = form.get("csrf_token")
    if not isinstance(csrf_token, str):
        csrf_token = ""
    require_csrf(request, session, csrf_token)
    username = form.get("username")
    password = form.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        raise HTTPException(status_code=422, detail="请填写用户名和密码。")
    try:
        accepted = username == "admin" and verify_admin_password(
            request.app.state.credentials, password
        )
    except CredentialUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail="暂时无法登录，请稍后重试。",
        ) from exc
    if not accepted:
        raise HTTPException(status_code=403, detail="用户名或密码不正确。")
    _, token = request.app.state.session_manager.issue(authenticated=True)
    response = RedirectResponse("/", status_code=303)
    _set_session_cookie(response, token)
    return response
