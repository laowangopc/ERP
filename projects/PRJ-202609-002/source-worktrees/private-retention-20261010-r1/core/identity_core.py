"""Identity core adapter: serves the workbench's ``GET /api/me`` from an OIDC provider.

The workbench never trusts roles stored in its own session: on every request it
asks the identity core who the bearer of the (server-side) access token is and
which roles they currently hold. This adapter answers that question from the
identity provider's UserInfo endpoint (Keycloak by default), so disabling a user,
ending their session or changing their roles in the provider takes effect within
``IDC_CACHE_SECONDS``.

Run (normally as the ``identity`` compose service, on the app's loopback):

    IDC_ISSUER=https://erp.example.internal/auth/realms/erp \
    IDC_TENANT_ID=company \
    IDC_USERINFO_URL=http://keycloak:8080/auth/realms/erp/protocol/openid-connect/userinfo \
    python -m core.identity_core

Environment:
    IDC_ISSUER         issuer the workbench is configured with (required)
    IDC_TENANT_ID      tenant id the workbench is configured with (required)
    IDC_USERINFO_URL   UserInfo endpoint (default: issuer + Keycloak path)
    IDC_ROLE_CLAIM     claim holding the ERP role names (default: erp_roles)
    IDC_CACHE_SECONDS  positive-answer cache per token (default: 15, 0 disables)
    IDC_CA_BUNDLE      CA file for an HTTPS UserInfo endpoint with a private CA
    IDC_BIND/IDC_PORT  listen address (default: 127.0.0.1:8081)
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import time
import contextlib
from dataclasses import dataclass

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from core.platform_identity import ROLES

MAX_CACHE = 5000


@dataclass
class IdentityCoreConfig:
    issuer: str
    tenant_id: str
    userinfo_url: str = ""
    role_claim: str = "erp_roles"
    cache_seconds: float = 15.0
    ca_bundle: str = ""

    def __post_init__(self):
        if not self.issuer or not self.tenant_id:
            raise ValueError("IDC_ISSUER and IDC_TENANT_ID are required")
        self.issuer = self.issuer.rstrip("/")
        if not self.userinfo_url:
            self.userinfo_url = self.issuer + "/protocol/openid-connect/userinfo"
        if self.cache_seconds < 0:
            raise ValueError("IDC_CACHE_SECONDS must not be negative")

    @classmethod
    def from_env(cls, env=os.environ):
        return cls(issuer=env.get("IDC_ISSUER", ""), tenant_id=env.get("IDC_TENANT_ID", ""),
                   userinfo_url=env.get("IDC_USERINFO_URL", ""), role_claim=env.get("IDC_ROLE_CLAIM", "erp_roles"),
                   cache_seconds=float(env.get("IDC_CACHE_SECONDS", "15")), ca_bundle=env.get("IDC_CA_BUNDLE", ""))


def to_profile(cfg: IdentityCoreConfig, info: dict) -> dict | None:
    """Map UserInfo claims to the workbench profile; ``None`` if unusable."""
    sub = info.get("sub")
    if not isinstance(sub, str) or not 1 <= len(sub) <= 256:
        return None
    claimed = info.get(cfg.role_claim) or []
    if isinstance(claimed, str):
        claimed = [claimed]
    roles = sorted({r for r in claimed if isinstance(r, str) and r in ROLES}) if isinstance(claimed, list) else []
    name = info.get("name") or info.get("preferred_username") or sub
    return {"enabled": True, "tenantId": cfg.tenant_id, "issuer": cfg.issuer, "subject": sub,
            "externalSubject": sub, "roles": roles, "displayName": str(name)[:160],
            "username": str(info.get("preferred_username") or "")[:160]}


def create_identity_core(cfg: IdentityCoreConfig, *, transport=None):
    cache: dict[str, tuple[float, dict]] = {}
    lock = asyncio.Lock()
    verify = cfg.ca_bundle or True
    client = httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False, verify=verify,
                               transport=transport, limits=httpx.Limits(max_connections=50))

    def denied():
        return JSONResponse({"error": "invalid_token"}, status_code=401)

    async def me(request: Request):
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not 16 <= len(token) <= 16384 or any(c.isspace() for c in token):
            return denied()
        key = hashlib.sha256(token.encode()).hexdigest()
        now = time.monotonic()
        hit = cache.get(key)
        if hit and hit[0] > now:
            return JSONResponse(hit[1])
        try:
            response = await client.get(cfg.userinfo_url, headers={"Authorization": "Bearer " + token,
                                                                   "Accept": "application/json"})
        except httpx.HTTPError:
            return JSONResponse({"error": "provider_unavailable"}, status_code=503)
        if response.status_code in {401, 403}:
            cache.pop(key, None)
            return denied()
        if response.status_code != 200 or len(response.content) > 32768:
            return JSONResponse({"error": "provider_unavailable"}, status_code=503)
        try:
            info = response.json()
        except ValueError:
            return JSONResponse({"error": "provider_unavailable"}, status_code=503)
        profile = to_profile(cfg, info) if isinstance(info, dict) else None
        if profile is None:
            return denied()
        if cfg.cache_seconds:
            async with lock:
                if len(cache) >= MAX_CACHE:
                    for stale in [k for k, (deadline, _) in cache.items() if deadline <= now]:
                        cache.pop(stale, None)
                    while len(cache) >= MAX_CACHE:
                        cache.pop(next(iter(cache)))
                cache[key] = (now + cfg.cache_seconds, profile)
        return JSONResponse(profile)

    async def health(_request):
        return JSONResponse({"status": "ok"})

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        yield
        await client.aclose()

    app = Starlette(routes=[Route("/api/me", me), Route("/health", health)], lifespan=lifespan)
    app.state.cache = cache
    return app


def main():
    import uvicorn
    cfg = IdentityCoreConfig.from_env()
    uvicorn.run(create_identity_core(cfg), host=os.environ.get("IDC_BIND", "127.0.0.1"),
                port=int(os.environ.get("IDC_PORT", "8081")), access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
