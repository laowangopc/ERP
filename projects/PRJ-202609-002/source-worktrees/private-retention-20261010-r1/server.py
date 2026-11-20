"""Linux / container entrypoint for the workbench (single tenant).

Configuration comes from environment variables; secrets may be given as
``*_FILE`` paths (Docker secrets). The Windows supervisor ``run.py`` remains for
the existing LAN packages.

    ERP_DATA_ROOT          data directory (uploads, originals, receipts inbox)   [/data]
    ERP_MODE               synthetic-only | production                          [synthetic-only]
    ERP_DATABASE_URL       postgresql://... ; unset keeps the SQLite files
    ERP_DATABASE_PASSWORD  database password, kept out of the URL (or ..._FILE)
    ERP_PG_NAMESPACE       schema prefix inside the database                     [main]
    ERP_OWNER_PASSWORD     owner account password (or ERP_OWNER_PASSWORD_FILE)
    ERP_BIND / ERP_PORT    listen address                                        [127.0.0.1:8000]
    ERP_THREADS            request worker threads                                [64]
    ERP_LOG_FORMAT         json (one object per line) | text                     [json]
    ERP_LOG_LEVEL          debug | info | warning | error                        [info]
    ERP_SLOW_MS            requests slower than this are logged as warnings      [2000]
    Probes: GET /health (liveness), GET /health/ready (database reachable, else 503).
    Unified sign-in (OIDC, multi-user). Either a JSON file:
    ERP_IDENTITY_CONFIG    platform identity JSON (PlatformIdentityConfig fields)
    or the individual settings (used by the Docker stack with Keycloak):
    ERP_OIDC_ISSUER        issuer, e.g. https://erp.example.internal/auth/realms/erp
    ERP_OIDC_CLIENT_ID     public PKCE client                                     [erp-workbench]
    ERP_PUBLIC_ORIGIN      address users type (the workbench origin)
    ERP_IDENTITY_CORE      identity core serving /api/me                          [http://127.0.0.1:8081]
    ERP_TENANT_ID          tenant id shared with the identity core                [company]
    ERP_OIDC_CA_BUNDLE     CA file when the issuer uses a private CA (gateway's internal CA)
    ERP_SIGN_IN            unified (default when ERP_OIDC_ISSUER is set) | local (owner login only)

The process deliberately runs ONE worker: cross-domain consistency still uses
in-process locks in addition to database locks. With PostgreSQL, reads never
block writers, which is what lets one process serve ~100 concurrent users.
The backend only trusts loopback Host/Origin; put the Caddy gateway in front
(see deploy/docker).
"""
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))


def secret(name, default=None):
    path = os.environ.get(name + "_FILE")
    if path:
        return Path(path).read_text(encoding="utf-8").strip()
    return os.environ.get(name, default)


def build():
    from app import create_app
    mode = os.environ.get("ERP_MODE", "synthetic-only")
    if mode not in {"synthetic-only", "production"}:
        raise SystemExit("ERP_MODE must be synthetic-only or production")
    root = Path(os.environ.get("ERP_DATA_ROOT", "/data")).absolute()
    if os.environ.get("ERP_DATABASE_URL"):
        os.environ.setdefault("ERP_PG_NAMESPACE", "main")
        database_password = secret("ERP_DATABASE_PASSWORD")
        if database_password:
            os.environ["PGPASSWORD"] = database_password  # read by libpq, never logged
    password = secret("ERP_OWNER_PASSWORD")
    if not password or len(password) < 12:
        raise SystemExit("ERP_OWNER_PASSWORD (or ERP_OWNER_PASSWORD_FILE) must be at least 12 characters")
    marker = {"synthetic-only": ("SYNTHETIC_ONLY", "function-agents-integration/1\n"),
              "production": ("REAL_DATA", "function-agents-real-data/1\n")}[mode]
    root.mkdir(parents=True, exist_ok=True)
    if not (root / marker[0]).exists():
        if any(p.name != "lost+found" for p in root.iterdir()):
            raise SystemExit(f"{root} is not empty and has no {marker[0]} marker; refusing to adopt it")
        (root / marker[0]).write_text(marker[1], encoding="utf-8", newline="\n")
    identity = None
    if os.environ.get("ERP_IDENTITY_CONFIG"):
        from core.platform_identity import PlatformIdentityConfig
        identity = PlatformIdentityConfig.from_file(os.environ["ERP_IDENTITY_CONFIG"])
    elif os.environ.get("ERP_OIDC_ISSUER") and os.environ.get("ERP_SIGN_IN", "unified") != "local":
        from core.platform_identity import PlatformIdentityConfig
        origin = os.environ.get("ERP_PUBLIC_ORIGIN", "")
        if not origin:
            raise SystemExit("ERP_PUBLIC_ORIGIN is required with ERP_OIDC_ISSUER")
        identity = PlatformIdentityConfig(
            core_origin=os.environ.get("ERP_IDENTITY_CORE", "http://127.0.0.1:8081"),
            issuer=os.environ["ERP_OIDC_ISSUER"].rstrip("/"),
            client_id=os.environ.get("ERP_OIDC_CLIENT_ID", "erp-workbench"),
            tenant_id=os.environ.get("ERP_TENANT_ID", "company"),
            workbench_origin=origin.rstrip("/"))
    return create_app(root, password=password, mode=mode, identity_config=identity)


class _ThreadTuned:
    """Size the request thread pool inside the server's event loop."""

    def __init__(self, app, tokens):
        self.app, self.tokens, self.tuned = app, tokens, False

    async def __call__(self, scope, receive, send):
        if not self.tuned:
            import anyio.to_thread
            anyio.to_thread.current_default_thread_limiter().total_tokens = self.tokens
            self.tuned = True
        await self.app(scope, receive, send)

    def __getattr__(self, name):
        return getattr(self.app, name)


class JsonFormatter:
    """One JSON object per line (docker logs / Loki / any log shipper)."""

    def __init__(self):
        import logging
        self._base = logging.Formatter()

    def format(self, record):
        import json
        from datetime import datetime, timezone
        entry = {"ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
                 "level": record.levelname.lower(), "logger": record.name, "msg": record.getMessage()}
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            entry["exc"] = self._base.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)


def setup_logging():
    import logging
    level = os.environ.get("ERP_LOG_LEVEL", "info").upper()
    handler = logging.StreamHandler(sys.stdout)
    if os.environ.get("ERP_LOG_FORMAT", "json") == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True


def database_ready():
    """Readiness: the database answers within the pool timeout."""
    from core.store import postgres_enabled
    if not postgres_enabled():
        return True, "sqlite"
    try:
        from core import pgstore
        with pgstore.pool().connection(timeout=3) as conn:
            conn.execute("SELECT 1")
        return True, "postgresql"
    except Exception as error:  # report, never raise from a probe
        return False, type(error).__name__


class Observed:
    """Access log (one JSON line per request, no query strings), request ids,
    slow-request warnings and a readiness probe at /health/ready."""

    def __init__(self, app, slow_ms=None):
        import logging
        self.app = app
        self.log = logging.getLogger("erp.access")
        self.slow_ms = float(slow_ms if slow_ms is not None else os.environ.get("ERP_SLOW_MS", "2000"))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        import json
        import logging
        import secrets
        import time
        from starlette.concurrency import run_in_threadpool
        if scope["path"] == "/health/ready":
            ok, detail = await run_in_threadpool(database_ready)
            body = json.dumps({"status": "ready" if ok else "unavailable", "database": detail}).encode()
            await send({"type": "http.response.start", "status": 200 if ok else 503,
                        "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store")]})
            await send({"type": "http.response.body", "body": body})
            return
        rid = secrets.token_hex(8)
        started = time.perf_counter()
        status = {"code": 500}

        async def tracked(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                message = dict(message, headers=list(message.get("headers", [])) + [(b"x-request-id", rid.encode())])
            await send(message)

        try:
            await self.app(scope, receive, tracked)
        finally:
            ms = round((time.perf_counter() - started) * 1000, 1)
            code = status["code"]
            level = logging.ERROR if code >= 500 else logging.WARNING if ms >= self.slow_ms else logging.INFO
            if scope["path"] in {"/health", "/health/ready"} and level == logging.INFO:
                return
            self.log.log(level, "%s %s %s %.0fms", scope["method"], scope["path"], code, ms,
                         extra={"fields": {"rid": rid, "method": scope["method"], "path": scope["path"][:300],
                                           "status": code, "ms": ms, "slow": ms >= self.slow_ms}})

    def __getattr__(self, name):
        return getattr(self.app, name)


def main():
    import uvicorn

    setup_logging()
    app = Observed(_ThreadTuned(build(), int(os.environ.get("ERP_THREADS", "64"))))
    uvicorn.run(app, host=os.environ.get("ERP_BIND", "127.0.0.1"), port=int(os.environ.get("ERP_PORT", "8000")),
                proxy_headers=False, server_header=False, log_level=os.environ.get("ERP_LOG_LEVEL", "info"),
                access_log=False, log_config=None, timeout_keep_alive=30)

if __name__ == "__main__":
    main()
