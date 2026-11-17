from hashlib import scrypt
import json
from pathlib import Path
import secrets
import os
from threading import RLock
import time
from itsdangerous import BadSignature
from fastapi import HTTPException, Request
from .store import safe_root
from .signature_clock import SignatureClock, serializer


class Auth:
    """Local test account. Shared identity; no business data or business credentials."""
    cookie_name = "function_lab"
    identity_mode = "owner"
    def __init__(self, root, initial_password, *, mode="synthetic-only"):
        root = safe_root(root)
        config = root / ("account.json" if mode == "production" else "test-auth.json")
        created = root / "ACCOUNT_CREATED"
        if mode == "production" and created.exists() and not config.exists():
            raise ValueError("existing account is missing; restore backup, never reset implicitly")
        if (root / ("test-auth.json" if mode == "production" else "account.json")).exists():
            raise ValueError("mixed account modes refused")
        if config.is_symlink() or (config.exists() and config.stat().st_nlink != 1):
            raise ValueError("linked auth file")
        if not config.exists():
            if len(initial_password) < 12:
                raise ValueError("initial test password must have at least 12 characters")
            salt = secrets.token_hex(16)
            value = {"salt": salt, "password_hash": self.hash(initial_password, salt),
                     "secret": secrets.token_urlsafe(48)}
            with config.open("x", encoding="utf-8") as stream:
                json.dump(value, stream)
        self.config = json.loads(config.read_text(encoding="utf-8"))
        if mode == "production" and not created.exists():
            with created.open("x", encoding="utf-8") as stream:
                stream.write("function-agents-owner/1\n")
        self.path = config
        self.lock = RLock()
        self._signature_clock = SignatureClock()
        self.signer = serializer(self.config["secret"], self._signature_clock)
        self.sessions = {}
        self.failures = {}

    def change_password(self, old_password, new_password, address):
        with self.lock:
            # Reuse login throttling; do not reset the account on restart.
            _, _ = self.login("admin", old_password, address)
            if not 12 <= len(new_password) <= 256 or new_password == old_password:
                raise HTTPException(422, "新密码需至少 12 位，且不能与原密码相同。")
            salt = secrets.token_hex(16)
            value = {"salt": salt, "password_hash": self.hash(new_password, salt),
                     "secret": secrets.token_urlsafe(48)}
            if self.path.is_symlink() or self.path.stat().st_nlink != 1:
                raise ValueError("linked auth file")
            temporary = self.path.with_name("account-" + secrets.token_hex(12) + ".tmp")
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(value, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            self.config = value
            self.signer = serializer(value["secret"], self._signature_clock)
            self.sessions.clear()

    @staticmethod
    def hash(password, salt):
        return scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()

    def login(self, user, password, address):
        with self.lock:
            return self._login(user, password, address)

    def _login(self, user, password, address):
        now = time.time()
        attempts = [stamp for stamp in self.failures.get(address, []) if now - stamp < 60]
        if len(attempts) >= 5:
            raise HTTPException(429, "尝试次数较多，请一分钟后重试。")
        if user != "admin" or not secrets.compare_digest(self.hash(password, self.config["salt"]), self.config["password_hash"]):
            self.failures[address] = [*attempts, now]
            raise HTTPException(401, "账户或密码不正确，请核对后重试。")
        self.failures.pop(address, None)
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.sessions[sid] = {"csrf": csrf, "at": now, "username": user,
                              "at_monotonic": self._signature_clock.monotonic_time()}
        return self.signer.dumps({"sid": sid}, salt="session"), csrf

    def _expired(self, entry):
        age = time.time() - entry["at"]
        if "at_monotonic" in entry:
            age = max(age, self._signature_clock.monotonic_time() - entry["at_monotonic"])
        return age > 28800

    def local_session(self, request):
        with self.lock:
            try:
                sid = self.signer.loads(request.cookies.get(self.cookie_name, ""), salt="session", max_age=28800)["sid"]
                entry = self.sessions[sid]
            except (BadSignature, KeyError):
                raise HTTPException(401, "请先登录工作台。") from None
            if self._expired(entry):
                self.sessions.pop(sid, None)
                raise HTTPException(401, "登录已过期，请重新登录。")
            request.state.sid = sid
            return entry

    def refresh_identity(self, entry):
        """Provider hook; owner mode retains its existing account semantics."""

    def check_access(self, entry, request, *, write=False):
        """Provider hook; business routes still enforce their own rules."""

    def check_tool_access(self, entry, domain):
        """Provider hook for signed capabilities without a browser request."""

    def session(self, request):
        with self.lock:
            entry = self.local_session(request)
            self.refresh_identity(entry)
            return entry

    def read(self, request: Request):
        entry = self.session(request)
        self.check_access(entry, request)
        return entry

    def write(self, request: Request):
        entry = self.session(request)
        if not secrets.compare_digest(request.headers.get("x-csrf-token", ""), entry["csrf"]):
            raise HTTPException(403, "页面已过期，请刷新后重新操作。")
        self.origin(request)
        self.check_access(entry, request, write=True)
        return entry

    def logout_identity(self, request):
        # Logout remains possible when an external identity service is offline.
        entry = self.local_session(request)
        if not secrets.compare_digest(request.headers.get("x-csrf-token", ""), entry["csrf"]):
            raise HTTPException(403, "页面已过期，请刷新后重新操作。")
        self.origin(request)
        return entry

    @staticmethod
    def origin(request):
        origin = request.headers.get("origin")
        if origin is not None and origin != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "请在本工作台页面中操作。")

    def issue_tool(self, request, domain):
        self.write(request)
        if domain not in {"finance", "legal", "people", "admin"}:
            raise HTTPException(403, "不支持此助手。")
        return self.signer.dumps({"domain": domain, "sid": request.state.sid, "scope": "read-only"}, salt="tool")

    def tool(self, request, domain):
        with self.lock:
            self._tool(request, domain)

    def _tool(self, request, domain):
        header = request.headers.get("authorization", "")
        try:
            if not header.startswith("Bearer "):
                raise ValueError()
            claim = self.signer.loads(header[7:], salt="tool", max_age=300)
            if claim["domain"] != domain or claim["scope"] != "read-only" or claim["sid"] not in self.sessions:
                raise ValueError()
            if self._expired(self.sessions[claim["sid"]]):
                raise ValueError()
        except (ValueError, BadSignature, KeyError):
            raise HTTPException(403, "助手访问已失效，请重新打开。") from None
        entry = self.sessions[claim["sid"]]
        self.refresh_identity(entry)
        self.check_tool_access(entry, domain)
