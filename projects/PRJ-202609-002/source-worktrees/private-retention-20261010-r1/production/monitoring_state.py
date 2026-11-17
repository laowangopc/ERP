"""Durable, bounded acknowledgement state for runtime monitoring alerts.

The health snapshot remains a read-only view of the runtime.  This module
stores only operational alert fingerprints and the owner's acknowledgement
history; it never stores business records, paths, certificate contents or
secrets.  A disappeared alert is closed automatically, and a later identical
alert is reopened so an old acknowledgement cannot hide a new incident.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tempfile
from threading import RLock
from typing import Any


SCHEMA = "function-agents-monitoring-alerts/1"
_ACTIVE_STATUSES = frozenset({"warning", "blocked", "critical"})
_MAX_RECORDS = 500
_MAX_HISTORY = 40
_MAX_NOTIFICATIONS = 500
_NOTIFICATION_ACTIONS = frozenset({"opened", "reopened", "resolved"})


class MonitoringStateError(RuntimeError):
    """The operational acknowledgement store cannot be trusted."""


def _now(value=None) -> datetime:
    current = value() if callable(value) else value
    return current if isinstance(current, datetime) else datetime.now(timezone.utc)


def _timestamp(value=None) -> str:
    return _now(value).astimezone(timezone.utc).isoformat()


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _regular(path: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
        metadata = path.stat()
        return metadata.st_nlink == 1 and not (
            getattr(metadata, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        )
    except (OSError, ValueError, RuntimeError):
        return False


def _safe_directory(path: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_dir():
            return False
        for part in (path, *path.parents):
            metadata = part.stat()
            if part.is_symlink() or (
                getattr(metadata, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            ):
                return False
        return True
    except (OSError, ValueError, RuntimeError):
        return False


class MonitoringAlertState:
    """Observe and acknowledge bounded monitoring alerts on the local host."""

    def __init__(self, root: Path | str, *, now=None):
        self.root = Path(root).absolute()
        self.state_dir = self.root / "state"
        self.path = self.state_dir / "monitoring-alerts.json"
        self.now = now
        self._lock = RLock()

    @staticmethod
    def alert_key(alert: dict[str, Any]) -> str:
        """Create a stable key from public, non-secret alert facts only."""
        public = {
            key: deepcopy(value)
            for key, value in alert.items()
            if key not in {"alert_key", "alert_state", "acknowledged_at", "acknowledged_by"}
        }
        return sha256(_canonical(public).encode("utf-8")).hexdigest()

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"schema": SCHEMA, "version": 1, "records": {}, "notifications": []}

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return self._empty()
        if not _regular(self.path):
            raise MonitoringStateError("运行监控确认记录无法核对。")
        try:
            raw = self.path.read_bytes()
            if len(raw) > 512 * 1024:
                raise ValueError()
            data = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
            raise MonitoringStateError("运行监控确认记录无法核对。") from None
        if not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("version") != 1:
            raise MonitoringStateError("运行监控确认记录版本不受支持。")
        records = data.get("records")
        if not isinstance(records, dict) or len(records) > _MAX_RECORDS:
            raise MonitoringStateError("运行监控确认记录数量异常。")
        for key, record in records.items():
            if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
                raise MonitoringStateError("运行监控确认记录格式异常。")
            if not isinstance(record, dict) or type(record.get("active")) is not bool:
                raise MonitoringStateError("运行监控确认记录格式异常。")
            if not isinstance(record.get("check_id"), str) or not isinstance(record.get("first_seen"), str):
                raise MonitoringStateError("运行监控确认记录格式异常。")
            if not isinstance(record.get("last_seen"), str):
                raise MonitoringStateError("运行监控确认记录格式异常。")
            history = record.get("history")
            if not isinstance(history, list) or len(history) > _MAX_HISTORY:
                raise MonitoringStateError("运行监控确认记录格式异常。")
            for event in history:
                if not isinstance(event, dict) or event.get("action") not in {"opened", "acknowledged", "resolved", "reopened"}:
                    raise MonitoringStateError("运行监控确认记录格式异常。")
                if not isinstance(event.get("at"), str):
                    raise MonitoringStateError("运行监控确认记录格式异常。")
                if "by" in event and not isinstance(event["by"], str):
                    raise MonitoringStateError("运行监控确认记录格式异常。")
        notifications = data.get("notifications", [])
        if not isinstance(notifications, list) or len(notifications) > _MAX_NOTIFICATIONS:
            raise MonitoringStateError("运行监控通知记录数量异常。")
        for item in notifications:
            if not isinstance(item, dict):
                raise MonitoringStateError("运行监控通知记录格式异常。")
            if not isinstance(item.get("id"), str) or not item["id"] or len(item["id"]) > 64:
                raise MonitoringStateError("运行监控通知记录格式异常。")
            if not isinstance(item.get("alert_key"), str) or len(item["alert_key"]) != 64:
                raise MonitoringStateError("运行监控通知记录格式异常。")
            if item.get("action") not in _NOTIFICATION_ACTIONS:
                raise MonitoringStateError("运行监控通知记录格式异常。")
            for key in ("check_id", "title", "status", "created_at"):
                if not isinstance(item.get(key), str):
                    raise MonitoringStateError("运行监控通知记录格式异常。")
            if item.get("read_at") is not None and not isinstance(item["read_at"], str):
                raise MonitoringStateError("运行监控通知记录格式异常。")
        return data

    def _write(self, data: dict[str, Any]) -> None:
        temporary = None
        try:
            if self.root.exists() and not _safe_directory(self.root):
                raise OSError("unsafe monitoring root")
            self.root.mkdir(parents=True, exist_ok=True)
            if self.state_dir.exists() and not _safe_directory(self.state_dir):
                raise OSError("unsafe monitoring state directory")
            self.state_dir.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and not _regular(self.path):
                raise OSError("unsafe monitoring state file")
            payload = (_canonical(data) + "\n").encode("utf-8")
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=".monitoring-alerts-", suffix=".tmp", dir=self.state_dir,
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except (OSError, ValueError, RuntimeError):
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            raise MonitoringStateError("运行监控确认记录无法保存。") from None

    @staticmethod
    def _event(record: dict[str, Any], action: str, at: str, by: str | None = None) -> None:
        event = {"action": action, "at": at}
        if by is not None:
            event["by"] = by
        record.setdefault("history", []).append(event)
        record["history"] = record["history"][-_MAX_HISTORY:]

    @staticmethod
    def _last(record: dict[str, Any], action: str) -> dict[str, Any] | None:
        for event in reversed(record.get("history", [])):
            if event.get("action") == action:
                return event
        return None

    @staticmethod
    def _queue_notification(state: dict[str, Any], *, alert_key: str, check_id: str,
                             title: str, status: str, action: str, at: str) -> None:
        if action not in _NOTIFICATION_ACTIONS:
            raise ValueError("运行监控通知动作不受支持。")
        notifications = state.setdefault("notifications", [])
        identifier = sha256(_canonical([alert_key, action, at]).encode("utf-8")).hexdigest()
        messages = {
            "opened": "运行告警首次出现，请按页面下一步处理。",
            "reopened": "相同运行告警再次出现，旧的已读状态不再适用。",
            "resolved": "此前运行告警已从当前检查中消失，请保留处理记录。",
        }
        notifications.append({
            "id": identifier, "alert_key": alert_key, "check_id": check_id,
            "title": title[:120], "status": status[:32], "action": action,
            "message": messages[action], "created_at": at, "read_at": None,
        })
        state["notifications"] = notifications[-_MAX_NOTIFICATIONS:]

    def _decorate(self, snapshot: dict[str, Any], records: dict[str, Any],
                  notifications: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        result = deepcopy(snapshot)
        active_alerts = []
        acknowledged = 0
        for check in result.get("checks", []):
            if not isinstance(check, dict) or check.get("status") not in _ACTIVE_STATUSES:
                continue
            key = self.alert_key(check)
            record = records.get(key)
            state = "new"
            ack = None
            if record:
                last = record.get("history", [])[-1] if record.get("history") else {}
                if last.get("action") == "acknowledged" and record.get("active"):
                    state = "acknowledged"
                    ack = last.get("at")
                    acknowledged += 1
                elif last.get("action") == "reopened":
                    state = "reopened"
                elif last.get("action") == "opened":
                    state = "new"
            check["alert_key"] = key
            check["alert_state"] = state
            if ack:
                check["acknowledged_at"] = ack
            active_alerts.append(check)
        by_key = {item.get("alert_key"): item for item in active_alerts}
        result["checks"] = [
            {**check, **({} if check.get("status") not in _ACTIVE_STATUSES else {})}
            for check in result.get("checks", [])
        ]
        result["alerts"] = [by_key[key] for key in by_key]
        result["acknowledged_alert_count"] = acknowledged
        result["unacknowledged_alert_count"] = max(0, len(active_alerts) - acknowledged)
        result["notification"] = {
            "status": "acknowledged" if active_alerts and acknowledged == len(active_alerts) else "attention" if active_alerts else "clear",
            "message": ("当前告警已确认，仍需按下一步处理。" if active_alerts and acknowledged == len(active_alerts)
                        else "有新的运行问题需要处理。" if active_alerts else "目前没有需要处理的运行告警。"),
        }
        notes = list(notifications or [])
        result["notifications"] = deepcopy(notes[-50:])
        result["unread_notification_count"] = sum(item.get("read_at") is None for item in notes)
        return result

    def observe(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Record only alert lifecycle metadata and return the enriched view."""
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("checks"), list):
            raise MonitoringStateError("运行监控结果格式异常。")
        now = _timestamp(self.now)
        current: dict[str, dict[str, Any]] = {}
        for check in snapshot["checks"]:
            if not isinstance(check, dict) or check.get("status") not in _ACTIVE_STATUSES:
                continue
            key = self.alert_key(check)
            current[key] = check
        with self._lock:
            state = self._load()
            records = state["records"]
            changed = False
            for key, record in list(records.items()):
                if record.get("active") and key not in current:
                    record["active"] = False
                    record["last_seen"] = now
                    self._event(record, "resolved", now)
                    self._queue_notification(
                        state, alert_key=key, check_id=str(record.get("check_id", "")),
                        title=str(record.get("check_title", record.get("check_id", "运行告警"))),
                        status=str(record.get("last_status", "warning")), action="resolved", at=now)
                    changed = True
            for key, check in current.items():
                record = records.get(key)
                if record is None:
                    record = {"check_id": str(check.get("id", "")), "first_seen": now,
                              "last_seen": now, "active": True, "history": [],
                              "check_title": str(check.get("title", "运行告警")),
                              "last_status": str(check.get("status", "warning"))}
                    self._event(record, "opened", now)
                    records[key] = record
                    self._queue_notification(
                        state, alert_key=key, check_id=record["check_id"],
                        title=record["check_title"], status=record["last_status"],
                        action="opened", at=now)
                    changed = True
                else:
                    if not record.get("active"):
                        record["active"] = True
                        self._event(record, "reopened", now)
                        self._queue_notification(
                            state, alert_key=key, check_id=str(check.get("id", "")),
                            title=str(check.get("title", "运行告警")),
                            status=str(check.get("status", "warning")),
                            action="reopened", at=now)
                        changed = True
                    record["check_title"] = str(check.get("title", "运行告警"))
                    record["last_status"] = str(check.get("status", "warning"))
                    if record.get("last_seen") != now:
                        record["last_seen"] = now
                        changed = True
            if len(records) > _MAX_RECORDS:
                inactive = sorted((item for item in records.items() if not item[1].get("active")),
                                  key=lambda item: item[1].get("last_seen", ""))
                for key, _ in inactive[: max(0, len(records) - _MAX_RECORDS)]:
                    records.pop(key, None)
                    changed = True
            if changed:
                self._write(state)
            return self._decorate(snapshot, records, state.get("notifications", []))

    def acknowledge(self, snapshot: dict[str, Any], alert_id: str, alert_key: str, actor: str) -> dict[str, Any]:
        """Acknowledge one currently active alert after an exact refresh."""
        if not isinstance(actor, str) or not actor or not isinstance(alert_key, str) or len(alert_key) != 64:
            raise ValueError("告警已变化，请刷新运行监控后重试。")
        current = self.observe(snapshot)
        match = next((item for item in current.get("alerts", [])
                      if item.get("id") == alert_id and item.get("alert_key") == alert_key), None)
        if match is None:
            raise ValueError("告警已变化，请刷新运行监控后重试。")
        now = _timestamp(self.now)
        with self._lock:
            state = self._load()
            record = state["records"].get(alert_key)
            if not record or not record.get("active"):
                raise ValueError("告警已变化，请刷新运行监控后重试。")
            last = record.get("history", [])[-1] if record.get("history") else {}
            if last.get("action") != "acknowledged":
                self._event(record, "acknowledged", now, actor)
                self._write(state)
            return self._decorate(snapshot, state["records"], state.get("notifications", []))

    def notifications(self, *, unread_only: bool = False) -> dict[str, Any]:
        """Return the bounded local notification inbox without running checks."""
        with self._lock:
            state = self._load()
            all_items = list(state.get("notifications", []))
        items = [item for item in all_items if not unread_only or item.get("read_at") is None]
        return {"schema": SCHEMA, "notifications": deepcopy(items[-50:]),
                "unread_count": sum(item.get("read_at") is None for item in all_items)}

    def read_notification(self, notification_id: str, actor: str) -> dict[str, Any]:
        """Mark one local notification read; this never acknowledges an alert."""
        if not isinstance(notification_id, str) or not notification_id or len(notification_id) > 64:
            raise ValueError("通知已变化，请刷新后重试。")
        if not isinstance(actor, str) or not actor:
            raise ValueError("通知已变化，请刷新后重试。")
        now = _timestamp(self.now)
        with self._lock:
            state = self._load()
            item = next((entry for entry in state.get("notifications", [])
                         if entry.get("id") == notification_id), None)
            if item is None:
                raise ValueError("通知已变化，请刷新后重试。")
            if item.get("read_at") is None:
                item["read_at"] = now
                item["read_by"] = actor
                self._write(state)
            return self.notifications()


__all__ = ["MonitoringAlertState", "MonitoringStateError", "SCHEMA"]
