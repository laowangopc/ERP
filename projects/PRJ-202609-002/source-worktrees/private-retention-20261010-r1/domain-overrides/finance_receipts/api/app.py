"""Loopback-only Stage 0 review application factory."""

from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import Engine
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import Receive, Scope, Send

from finance_receipts.api.routes_auth import router as auth_router
from finance_receipts.api.routes_archive import router as archive_router
from finance_receipts.api.routes_handover import router as handover_router
from finance_receipts.api.routes_harness import router as harness_router
from finance_receipts.api.routes_operations import router as operations_router
from finance_receipts.api.routes_review import router as review_router
from finance_receipts.api.routes_adjustment_review import router as adjustment_review_router
from finance_receipts.api.routes_workbench import router as workbench_router
from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from finance_receipts.archive.package import PackageService
from finance_receipts.security.credentials import (
    SESSION_SIGNING_KEY_ACCOUNT,
    CredentialReader,
    WindowsCredentialManager,
)
from finance_receipts.security.session import SessionManager


PACKAGE_ROOT = Path(__file__).resolve().parents[1]


class _SearchOnlyMiddleware(BaseHTTPMiddleware):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Bypass before BaseHTTPMiddleware wraps receive: Harness must inspect
        # every raw ASGI message, including empty chunks and invalid messages.
        if scope["type"] != "http" or scope["path"].rstrip("/") != "/search":
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


def create_app(
    *,
    engine: Engine,
    credentials: CredentialReader | None = None,
    clock: Callable[[], int] | None = None,
) -> FastAPI:
    credential_reader = credentials or WindowsCredentialManager()
    signing_key = credential_reader.get_secret(SESSION_SIGNING_KEY_ACCOUNT)

    app = FastAPI(title="票据人工复核", docs_url=None, redoc_url=None)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost"],
    )
    app.state.engine = engine
    app.state.credentials = credential_reader
    database_path = engine.url.database
    if not database_path:
        raise ValueError("archive application requires a file-backed database")
    app.state.package_service = PackageService(
        engine, Path(database_path).parent, clock=clock
    )
    app.state.data_root = Path(database_path).parent
    app.state.session_manager = SessionManager(signing_key, clock=clock)
    app.state.templates = Jinja2Templates(directory=PACKAGE_ROOT / "templates")
    app.mount(
        "/static",
        StaticFiles(directory=PACKAGE_ROOT / "static"),
        name="static",
    )
    app.include_router(auth_router)
    app.include_router(operations_router)
    app.include_router(workbench_router)
    app.include_router(review_router)
    app.include_router(adjustment_review_router)
    app.include_router(archive_router)
    app.include_router(handover_router)
    app.router.routes.extend(harness_router.routes)
    async def private_search_responses(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception:
            # Search is optional and read-only; do not echo queries or internal
            # failures into an exception page or access log.
            response = app.state.templates.TemplateResponse(
                request=request, name="error.html",
                context={"message":"搜索暂时不可用，请稍后重试。你仍可查看收件箱和月度交付。","login_required":False},
                status_code=503,
            )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    app.add_middleware(_SearchOnlyMiddleware, dispatch=private_search_responses)

    @app.exception_handler(HTTPException)
    async def friendly_http_error(request: Request, exc: HTTPException):
        if "text/html" in request.headers.get("accept", "") or request.url.path in {"/", "/monthly", "/activity", "/search"}:
            message = exc.detail if isinstance(exc.detail, str) and any("\u4e00" <= c <= "\u9fff" for c in exc.detail) else "操作未完成，请返回后重新尝试。"
            return app.state.templates.TemplateResponse(request=request, name="error.html", context={"message":message,"login_required":exc.status_code==401}, status_code=exc.status_code)
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers=exc.headers)
    @app.exception_handler(RequestValidationError)
    async def friendly_validation_error(request: Request, exc: RequestValidationError):
        if "text/html" in request.headers.get("accept", "") or request.url.path in {"/","/monthly","/activity","/search"}:
            return app.state.templates.TemplateResponse(request=request,name="error.html",context={"message":"页面参数无效，请返回后重新选择。"},status_code=422)
        return JSONResponse({"detail":"请求参数无效。"},status_code=422)
    return app
