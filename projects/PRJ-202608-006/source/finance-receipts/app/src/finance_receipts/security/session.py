"""Short signed browser sessions and per-session CSRF tokens."""

from collections.abc import Callable
from dataclasses import dataclass
import hmac
import secrets
import time
from typing import Any

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer


SESSION_COOKIE_NAME = "wz_finance_session"
SESSION_MAX_AGE_SECONDS = 30 * 60
_SESSION_SALT = "finance-receipts-session/v1"


@dataclass(frozen=True)
class BrowserSession:
    actor: str | None
    authenticated: bool
    csrf_token: str
    expires_at: int


class SessionManager:
    def __init__(
        self,
        signing_key: str,
        *,
        clock: Callable[[], int] | None = None,
    ) -> None:
        if not isinstance(signing_key, str) or len(signing_key) < 32:
            raise ValueError("session signing key must contain at least 32 characters")
        self._serializer = URLSafeTimedSerializer(signing_key, salt=_SESSION_SALT)
        self._clock = clock or (lambda: int(time.time()))

    def issue(self, *, authenticated: bool) -> tuple[BrowserSession, str]:
        now = int(self._clock())
        session = BrowserSession(
            actor="admin" if authenticated else None,
            authenticated=authenticated,
            csrf_token=secrets.token_urlsafe(32),
            expires_at=now + SESSION_MAX_AGE_SECONDS,
        )
        token = self._serializer.dumps(
            {
                "actor": session.actor,
                "authenticated": session.authenticated,
                "csrf_token": session.csrf_token,
                "expires_at": session.expires_at,
            }
        )
        return session, token

    def load(self, token: str | None) -> BrowserSession | None:
        if not token:
            return None
        try:
            payload = self._serializer.loads(
                token, max_age=SESSION_MAX_AGE_SECONDS
            )
            session = self._validate_payload(payload)
        except (BadSignature, SignatureExpired, TypeError, ValueError):
            return None
        if session.expires_at <= int(self._clock()):
            return None
        return session

    @staticmethod
    def csrf_matches(session: BrowserSession, submitted: str) -> bool:
        return isinstance(submitted, str) and hmac.compare_digest(
            session.csrf_token, submitted
        )

    @staticmethod
    def _validate_payload(payload: Any) -> BrowserSession:
        if not isinstance(payload, dict) or set(payload) != {
            "actor",
            "authenticated",
            "csrf_token",
            "expires_at",
        }:
            raise ValueError("invalid session payload")
        authenticated = payload["authenticated"]
        actor = payload["actor"]
        csrf_token = payload["csrf_token"]
        expires_at = payload["expires_at"]
        if type(authenticated) is not bool:
            raise ValueError("invalid session payload")
        if actor != ("admin" if authenticated else None):
            raise ValueError("invalid session payload")
        if not isinstance(csrf_token, str) or len(csrf_token) < 32:
            raise ValueError("invalid session payload")
        if type(expires_at) is not int:
            raise ValueError("invalid session payload")
        return BrowserSession(actor, authenticated, csrf_token, expires_at)
