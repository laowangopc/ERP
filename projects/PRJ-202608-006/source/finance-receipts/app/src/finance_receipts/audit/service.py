from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from typing import Any
import uuid

from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from finance_receipts.persistence.models import AuditEvent
from finance_receipts.persistence.uow import begin_immediate, require_serialized


_SENSITIVE_KEY = re.compile(
    r"key|secret|token|password|raw_text|full_body", re.IGNORECASE
)
_BODY_FIELD_ORDER = (
    "id",
    "occurred_at",
    "actor_type",
    "actor_id",
    "action",
    "object_type",
    "object_id",
    "before_version",
    "after_version",
    "result",
    "correlation_id",
)
_BODY_FIELDS = frozenset(_BODY_FIELD_ORDER)
_STRING_LIMITS = {
    "actor_type": 32,
    "actor_id": 64,
    "action": 64,
    "object_type": 64,
    "object_id": 64,
    "result": 32,
}


class AuditChainError(RuntimeError):
    pass


@dataclass(frozen=True)
class VerificationResult:
    ok: bool
    errors: tuple[str, ...]


@dataclass(frozen=True)
class _ChainAnalysis:
    ok: bool
    errors: tuple[str, ...]
    head: str | None


def event_hash(prev_hash: str, body: Mapping[str, object]) -> str:
    if not isinstance(prev_hash, str):
        raise TypeError("previous hash must be text")
    canonical = json.dumps(
        body,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256(f"{prev_hash}\n{canonical}".encode("utf-8")).hexdigest()


class AuditStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def append(
        self,
        *,
        action: str | None = None,
        actor_type: str | None = None,
        actor_id: str | None = None,
        object_type: str | None = None,
        object_id: str | None = None,
        before_version: int | None = None,
        after_version: int | None = None,
        result: str | None = None,
        correlation_id: str | None = None,
        occurred_at: datetime | None = None,
        id: str | None = None,
        payload: Mapping[str, object] | None = None,
        session: Session | None = None,
    ) -> AuditEvent:
        supplied: dict[str, object | None] = {
            "id": id,
            "occurred_at": occurred_at,
            "actor_type": actor_type,
            "actor_id": actor_id,
            "action": action,
            "object_type": object_type,
            "object_id": object_id,
            "before_version": before_version,
            "after_version": after_version,
            "result": result,
            "correlation_id": correlation_id,
        }
        if payload is not None:
            if not isinstance(payload, Mapping):
                raise TypeError("audit payload must be a mapping")
            for key, value in payload.items():
                if not isinstance(key, str):
                    raise TypeError("audit payload keys must be text")
                if _SENSITIVE_KEY.search(key):
                    raise ValueError("sensitive audit payload key is forbidden")
                if key not in _BODY_FIELDS:
                    raise ValueError("unknown audit payload key")
                if supplied[key] is not None:
                    raise ValueError("audit field supplied more than once")
                supplied[key] = value

        supplied["id"] = supplied["id"] or str(uuid.uuid4())
        supplied["occurred_at"] = supplied["occurred_at"] or datetime.now(timezone.utc)
        normalized = _validate_body(supplied)
        if session is not None:
            require_serialized(session)
            return self._append_in_session(session, normalized)

        with Session(self.engine, expire_on_commit=False) as own_session:
            begin_immediate(own_session)
            event = self._append_in_session(own_session, normalized)
            own_session.commit()
            return event

    def _append_in_session(
        self, session: Session, body: dict[str, object]
    ) -> AuditEvent:
        analysis = _analyze_chain(_load_rows(session))
        if not analysis.ok:
            raise AuditChainError(
                "invalid existing audit chain: " + "; ".join(analysis.errors)
            )
        previous = analysis.head

        digest = event_hash(previous or "", _hash_body(body))
        audit_event = AuditEvent(
            **body,
            prev_hash=previous,
            event_hash=digest,
        )
        session.add(audit_event)
        session.flush()
        return audit_event

    def verify(self) -> VerificationResult:
        with self.engine.connect() as connection:
            analysis = _analyze_chain(_load_rows(connection))
        return VerificationResult(ok=analysis.ok, errors=analysis.errors)


def _load_rows(executor: Any) -> list[dict[str, Any]]:
    columns = ", ".join((*_BODY_FIELD_ORDER, "prev_hash", "event_hash"))
    return [
        dict(row)
        for row in executor.execute(
            text(f"SELECT {columns} FROM audit_events")
        ).mappings()
    ]


def _analyze_chain(rows: list[dict[str, Any]]) -> _ChainAnalysis:
    if not rows:
        return _ChainAnalysis(ok=True, errors=(), head=None)

    errors: list[str] = []
    by_hash: dict[str, dict[str, Any]] = {}
    for row in rows:
        stored_hash = row["event_hash"]
        if not isinstance(stored_hash, str) or len(stored_hash) != 64:
            errors.append(f"invalid event_hash for {row.get('id')}")
            continue
        if stored_hash in by_hash:
            errors.append(f"duplicate event hash {stored_hash}")
        by_hash[stored_hash] = row
        try:
            raw_time = row["occurred_at"]
            normalized_time = _normalize_stored_datetime(raw_time)
            if raw_time != normalized_time:
                errors.append(f"non-canonical occurred_at for {row.get('id')}")
            body = {key: row[key] for key in _BODY_FIELD_ORDER}
            body["occurred_at"] = datetime.fromisoformat(
                normalized_time.replace("Z", "+00:00")
            )
            body = _validate_body(body)
            expected = event_hash(row["prev_hash"] or "", _hash_body(body))
            if expected != stored_hash:
                errors.append(f"hash mismatch for {row.get('id')}")
        except (TypeError, ValueError, KeyError) as exc:
            errors.append(f"invalid persisted event {row.get('id')}: {exc}")

    genesis = [row for row in rows if row["prev_hash"] is None]
    if len(genesis) != 1:
        errors.append(f"expected exactly one genesis, found {len(genesis)}")

    children: dict[str, list[str]] = {}
    for row in rows:
        parent = row["prev_hash"]
        if parent is None:
            continue
        if parent not in by_hash:
            errors.append(f"orphan event {row.get('id')}")
        children.setdefault(parent, []).append(row["event_hash"])
    for parent, child_hashes in children.items():
        if len(child_hashes) > 1:
            errors.append(f"branch after {parent}")

    if _has_cycle(rows):
        errors.append("cycle in audit chain")

    covered: set[str] = set()
    head: str | None = None
    if len(genesis) == 1:
        current = genesis[0]["event_hash"]
        while current not in covered and current in by_hash:
            covered.add(current)
            next_items = children.get(current, [])
            if not next_items:
                head = current
                break
            if len(next_items) != 1:
                break
            current = next_items[0]
    if len(covered) != len(rows):
        errors.append(
            f"chain does not cover every event ({len(covered)}/{len(rows)})"
        )
    return _ChainAnalysis(ok=not errors, errors=tuple(errors), head=head)


def _validate_body(values: Mapping[str, object | None]) -> dict[str, object]:
    if set(values) != _BODY_FIELDS:
        raise ValueError("audit body must contain exactly the persisted whitelist")
    normalized: dict[str, object] = dict(values)
    event_id = normalized["id"]
    normalized["id"] = _canonical_uuid(event_id, "id")
    occurred_at = normalized["occurred_at"]
    if not isinstance(occurred_at, datetime):
        raise TypeError("occurred_at must be a datetime")
    normalized_time = _normalize_datetime(occurred_at)
    normalized["occurred_at"] = normalized_time
    for field, limit in _STRING_LIMITS.items():
        value = normalized[field]
        if field == "actor_id" and value is None:
            continue
        if not isinstance(value, str):
            raise TypeError(f"{field} must be text")
        if not value or value != value.strip() or len(value) > limit:
            raise ValueError(f"{field} must be canonical non-empty text <= {limit}")
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError(f"{field} must not contain control characters")
    for field in ("before_version", "after_version"):
        value = normalized[field]
        if value is not None and (type(value) is not int or value < 0):
            raise TypeError(f"{field} must be a non-negative integer or null")
    normalized["correlation_id"] = _canonical_uuid(
        normalized["correlation_id"], "correlation_id"
    )
    return normalized


def _hash_body(values: Mapping[str, object]) -> dict[str, object]:
    body = dict(values)
    occurred_at = body["occurred_at"]
    if not isinstance(occurred_at, datetime):
        raise TypeError("occurred_at must be a datetime")
    body["occurred_at"] = _format_datetime(occurred_at)
    return body


def _canonical_uuid(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field} must be a UUID string")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"{field} must be a canonical UUID") from exc
    if str(parsed) != value:
        raise ValueError(f"{field} must be a canonical UUID")
    return value


def _normalize_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("audit timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


def _format_datetime(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


def _normalize_stored_datetime(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("stored occurred_at must be text")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return _format_datetime(_normalize_datetime(parsed))


def _has_cycle(rows: list[dict[str, Any]]) -> bool:
    parents = {
        row["event_hash"]: row["prev_hash"]
        for row in rows
        if isinstance(row.get("event_hash"), str)
    }
    done: set[str] = set()
    for start in parents:
        path: set[str] = set()
        current: str | None = start
        while current is not None and current in parents and current not in done:
            if current in path:
                return True
            path.add(current)
            parent = parents[current]
            current = parent if isinstance(parent, str) else None
        done.update(path)
    return False
