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
    ERP_IDENTITY_CONFIG    platform OIDC identity JSON (multi-user sign-in); the app
                           enforces its own gates (synthetic-only, loopback origin)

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


def main():
    import uvicorn

    app = _ThreadTuned(build(), int(os.environ.get("ERP_THREADS", "64")))
    uvicorn.run(app, host=os.environ.get("ERP_BIND", "127.0.0.1"), port=int(os.environ.get("ERP_PORT", "8000")),
                proxy_headers=False, server_header=False, log_level=os.environ.get("ERP_LOG_LEVEL", "info"),
                timeout_keep_alive=30)

if __name__ == "__main__":
    main()
