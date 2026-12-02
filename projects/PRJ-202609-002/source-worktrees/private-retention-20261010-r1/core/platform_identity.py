"""Business-side OIDC session + live Core directory lookup; never a user directory."""
from dataclasses import dataclass, asdict
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from .auth import Auth
from .store import safe_root

ROLES = frozenset({"ADMIN", "BUILDER", "OPERATOR", "REVIEWER", "BUSINESS_USER", "READER"})
PIN = "platform-provider-v1.json"
# The only writes a read-only account may make: marking its own in-app reminder as
# read, and generating a document from a template (recorded; values follow its grants).
OWN_NOTICE_READ = re.compile(r"/api/erp/office/hr/(notices/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/read"
                             r"|templates/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/render)")


def checked_url(value, *, origin=False, loopback=False):
    if not isinstance(value, str) or not 1 <= len(value) <= 1024 or any(c.isspace() for c in value):
        raise ValueError("invalid identity URL")
    p = urlsplit(value)
    local = p.hostname in {"127.0.0.1", "localhost"}
    if (p.username or p.password or p.query or p.fragment or not p.hostname or
        p.scheme not in {"http", "https"} or (p.scheme == "http" and not local) or
        (origin and p.path) or (loopback and not local) or value.endswith("/")):
        raise ValueError("identity URLs require HTTPS or explicit loopback HTTP")
    if p.port is not None and not 1 <= p.port <= 65535:
        raise ValueError("invalid identity port")
    return value


@dataclass(frozen=True)
class PlatformIdentityConfig:
    core_origin: str
    issuer: str
    client_id: str
    tenant_id: str
    workbench_origin: str
    version: str = "platform-identity/1"

    def __post_init__(self):
        if self.version != "platform-identity/1":
            raise ValueError("unsupported identity configuration")
        checked_url(self.core_origin, origin=True)
        checked_url(self.issuer)
        # The address users type: an HTTPS origin (LAN/company domain) or loopback HTTP for local tests.
        checked_url(self.workbench_origin, origin=True)
        if any(not isinstance(x, str) or not re.fullmatch(r"[A-Za-z0-9_.:@-]{1,160}", x)
               for x in (self.client_id, self.tenant_id)):
            raise ValueError("invalid identity client/tenant")

    @classmethod
    def from_file(cls, path):
        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > 8192:
            raise ValueError("identity configuration must be a small regular file")
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or set(value) != set(cls.__dataclass_fields__):
            raise ValueError("identity configuration fields do not match")
        return cls(**value)

    @property
    def callback(self):
        return self.workbench_origin + "/api/identity/callback"


def provider_pin(root, config):
    root = safe_root(root)
    path = root / PIN
    if path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
        raise ValueError("linked identity provider pin")
    if config is None:
        if path.exists():
            raise ValueError("platform identity is pinned; supply its configuration, never fall back to owner login")
        return
    expected = asdict(config)
    if path.exists():
        if path.stat().st_size > 8192 or json.loads(path.read_text(encoding="utf-8")) != expected:
            raise ValueError("identity provider binding changed; use an explicit migration")
    else:
        with path.open("x", encoding="utf-8") as stream:
            json.dump(expected, stream, sort_keys=True)


class PlatformAuth(Auth):
    identity_mode = "platform"

    def __init__(self, root, initial_password, *, config, mode, transport=None):
        if not isinstance(config, PlatformIdentityConfig):
            raise ValueError("verified platform identity configuration required")
        super().__init__(root, initial_password, mode=mode)
        self.provider = config
        self.transport = transport
        self.cookie_name = "function_sso_" + sha256(json.dumps(asdict(config), sort_keys=True).encode()).hexdigest()[:16]

    def login(self, user, password, address):
        raise HTTPException(403, "请使用统一账号登录。")

    def change_password(self, old_password, new_password, address):
        raise HTTPException(403, "请到统一账号页面修改密码。")

    def profile(self, token):
        if (not isinstance(token, str) or not 16 <= len(token) <= 16384 or
                any(c.isspace() or ord(c) < 32 for c in token)):
            raise HTTPException(401, "登录已过期，请重新登录。")
        try:
            with httpx.Client(timeout=5, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                with client.stream("GET", self.provider.core_origin + "/api/me",
                                   headers={"Authorization": "Bearer " + token, "Accept": "application/json"}) as response:
                    if response.status_code in {401, 403}:
                        raise HTTPException(401, "账号已失效或无权使用，请联系管理员。")
                    if response.status_code != 200:
                        raise HTTPException(503, "暂时无法核对账号，请稍后重试。")
                    raw = bytearray()
                    for chunk in response.iter_bytes(chunk_size=8192):
                        raw.extend(chunk)
                        if len(raw) > 32768:
                            raise ValueError("oversize profile")
                    value = json.loads(raw)
        except (httpx.HTTPError, ValueError, TypeError):
            raise HTTPException(503, "暂时无法核对账号，请稍后重试。") from None
        if (not isinstance(value, dict) or value.get("enabled") is not True or
            value.get("tenantId") != self.provider.tenant_id or value.get("issuer") != self.provider.issuer or
            not isinstance(value.get("subject"), str) or not 1 <= len(value["subject"]) <= 256 or
            not isinstance(value.get("externalSubject"), str) or not 1 <= len(value["externalSubject"]) <= 256 or
            not isinstance(value.get("roles"), list) or not value["roles"] or
            any(not isinstance(role, str) or role not in ROLES for role in value["roles"])):
            raise HTTPException(403, "账号尚未获准使用此工作台，请联系管理员。")
        return value

    def establish(self, token, old_cookie=""):
        info = token.get("userinfo")
        expires = token.get("expires_at")
        if (not token.get("id_token") or not isinstance(info, dict) or info.get("iss") != self.provider.issuer or
            not isinstance(info.get("sub"), str) or type(expires) not in {int, float} or
            not math.isfinite(expires) or expires <= time.time()):
            raise HTTPException(401, "登录未完成，请重新登录。")
        profile = self.profile(token.get("access_token"))
        if profile["externalSubject"] != info["sub"]:
            raise HTTPException(403, "账号信息不一致，请重新登录。")
        actor = "platform:" + sha256(json.dumps([self.provider.core_origin, self.provider.issuer,
                    self.provider.tenant_id, profile["subject"]], ensure_ascii=True).encode()).hexdigest()
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.lock:
            # Rotate our application session; keep tokens server-side only.
            try:
                previous = self.signer.loads(old_cookie, salt="session", max_age=28800)["sid"]
                self.sessions.pop(previous, None)
            except Exception:
                pass
            self.sessions[sid] = {"csrf": csrf, "at": time.time(), "username": actor,
                "at_monotonic": self._signature_clock.monotonic_time(), "_sid": sid,
                "_access_token": token["access_token"], "_token_expires": expires,
                "_id_token": str(token["id_token"]),
                "_subject": profile["subject"], "_external_subject": info["sub"],
                "display_name": str(profile.get("displayName") or profile["subject"])[:160],
                "roles": sorted(set(profile["roles"])), "tenant_id": self.provider.tenant_id}
            return self.signer.dumps({"sid": sid}, salt="session")

    def refresh_identity(self, entry):
        with self.lock:
            if time.time() >= entry["_token_expires"]:
                self.sessions.pop(entry["_sid"], None)
                raise HTTPException(401, "登录已过期，请重新登录。")
            try:
                profile = self.profile(entry["_access_token"])
                if profile["subject"] != entry["_subject"] or profile["externalSubject"] != entry["_external_subject"]:
                    raise HTTPException(401, "账号信息已有变化，请重新登录。")
            except HTTPException as error:
                if error.status_code in {401, 403}:
                    self.sessions.pop(entry["_sid"], None)
                raise
            entry["roles"] = sorted(set(profile["roles"]))
            entry["display_name"] = str(profile.get("displayName") or profile["subject"])[:160]

    def check_access(self, entry, request, *, write=False):
        path = request.url.path
        write = write or request.method not in {"GET", "HEAD", "OPTIONS"}
        roles = set(entry["roles"])
        if path in {"/api/session", "/api/logout"}:
            return
        if path.startswith("/api/erp/office/") and roles & {"ADMIN", "OPERATOR", "REVIEWER", "BUSINESS_USER"}:
            # The office BFF additionally checks each object owner, action and source version.
            return
        if path.startswith("/api/erp/development/") and not write and roles & {"ADMIN", "BUILDER"}:
            return
        if not write and "READER" in roles and (path.startswith("/api/erp/office/hr/") or path == "/api/erp/office/access/me"):
            # Read-only accounts see HR data only through their configured grants.
            return
        if "READER" in roles and request.method == "POST" and OWN_NOTICE_READ.fullmatch(path):
            return
        if "ADMIN" not in roles:
            raise HTTPException(403, "当前账号无权办理此事项，请联系管理员。")
        # Existing owner-only native commands cannot bypass the new approval BFF.
        if write and not path.startswith("/api/erp/"):
            raise HTTPException(403, "请从报销与采购办理页面提交或审批。")

    def check_tool_access(self, entry, domain):
        if "ADMIN" not in entry["roles"]:
            raise HTTPException(403, "当前账号无权读取这些资料，请重新选择本人可办理的事项。")
