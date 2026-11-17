"""Redacted, append-only model usage ledger.

The ledger is intentionally small and boring: it stores only model routing
metadata, integer usage counters and a request hash.  Prompt text, source
content and credentials never enter the record shape.  A single gateway
process is the expected writer; every append verifies the existing chain so a
tampered or truncated file fails closed instead of silently continuing.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence


class UsageLedgerError(RuntimeError):
    """Raised when the ledger cannot be safely read or extended."""


class UsageBudgetExceeded(UsageLedgerError):
    """Raised before a model call would exceed an explicit usage budget."""


_USAGE_KEYS = frozenset({
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cached_tokens",
    "reasoning_tokens",
})
_DOMAINS = frozenset({"finance", "legal", "people", "admin"})
_KINDS = frozenset({"vision", "text"})
_MAX_STRING = 200


def _is_reparse(path: Path) -> bool:
    """Return true for symlinks and Windows reparse-point entries."""

    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    # FILE_ATTRIBUTE_REPARSE_POINT is 0x400.  Python exposes file
    # attributes on Windows; getattr keeps this portable for unit tests.
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _assert_plain_path(path: Path) -> None:
    if not path.is_absolute() or path.suffix.lower() != ".jsonl":
        raise UsageLedgerError("模型调用台账路径必须是绝对 .jsonl 文件。")
    # Check all existing ancestors without resolving through a junction.
    current = path
    while True:
        if current.exists() and _is_reparse(current):
            raise UsageLedgerError("模型调用台账路径不能经过符号链接或 reparse point。")
        if current == current.parent:
            break
        current = current.parent
    parent = path.parent
    if not parent.exists() or not parent.is_dir():
        raise UsageLedgerError("模型调用台账父目录不存在。")
    if _is_reparse(parent):
        raise UsageLedgerError("模型调用台账父目录不能是 reparse point。")
    if path.exists() and (not path.is_file() or _is_reparse(path)):
        raise UsageLedgerError("模型调用台账必须是普通文件。")


def _canonical(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _event_hash(entry_without_hash: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical(entry_without_hash)).hexdigest()


def _safe_text(value: Any, label: str, *, max_length: int = _MAX_STRING) -> str:
    if not isinstance(value, str) or not value or len(value) > max_length or any(ord(char) < 32 for char in value):
        raise UsageLedgerError(f"模型调用台账字段 {label} 无效。")
    return value


def _safe_hash(value: Any) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise UsageLedgerError("模型调用台账请求哈希无效。")
    try:
        int(value, 16)
    except ValueError:
        raise UsageLedgerError("模型调用台账请求哈希无效。") from None
    return value.lower()


def _safe_usage(usage: Mapping[str, Any] | None) -> dict[str, int]:
    if usage is None:
        return {}
    if not isinstance(usage, Mapping):
        raise UsageLedgerError("模型调用台账 usage 无效。")
    clean: dict[str, int] = {}
    for name, count in usage.items():
        if name not in _USAGE_KEYS:
            continue
        if type(count) is not int or not 0 <= count <= 100_000_000:
            raise UsageLedgerError("模型调用台账 usage 无效。")
        clean[name] = count
    return dict(sorted(clean.items()))


class UsageLedger:
    """A bounded, redacted JSONL ledger with a SHA-256 hash chain."""

    _writers: dict[str, threading.RLock] = {}
    _writers_lock = threading.Lock()

    def __init__(self, path: str | os.PathLike[str], *, max_bytes: int = 16 * 1024 * 1024, max_entries: int = 100_000):
        self.path = Path(path)
        if type(max_bytes) is not int or not 1024 <= max_bytes <= 512 * 1024 * 1024:
            raise UsageLedgerError("模型调用台账大小上限无效。")
        if type(max_entries) is not int or not 1 <= max_entries <= 1_000_000:
            raise UsageLedgerError("模型调用台账条目上限无效。")
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        _assert_plain_path(self.path)
        with self._writers_lock:
            self._lock = self._writers.setdefault(os.path.normcase(str(self.path)), threading.RLock())
        self.verify()

    @contextmanager
    def call_guard(self):
        """Serialize budget admission through accounting, including other processes.

        A busy external writer is refused, not retried. The lock contains no
        request, credentials or business data and is never a usage record.
        """
        lock_path = self.path.with_name(self.path.name + '.call-lock.jsonl')
        _assert_plain_path(lock_path)
        with self._lock:
            with lock_path.open('a+b') as handle:
                if handle.seek(0, os.SEEK_END) == 0:
                    handle.write(b'0'); handle.flush()
                handle.seek(0)
                locked = False
                try:
                    if os.name == 'nt':
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                except OSError:
                    raise UsageLedgerError('模型调用台账正在由另一进程使用。') from None
                try:
                    yield
                finally:
                    if locked:
                        handle.seek(0)
                        if os.name == 'nt':
                            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _read_verified(self) -> tuple[list[dict[str, Any]], int, str]:
        if not self.path.exists():
            return [], 0, ""
        raw = self.path.read_bytes()
        if len(raw) > self.max_bytes:
            raise UsageLedgerError("模型调用台账超过大小上限。")
        if not raw:
            return [], 0, ""
        if not raw.endswith(b"\n"):
            raise UsageLedgerError("模型调用台账末行不完整。")
        entries: list[dict[str, Any]] = []
        previous = ""
        for line_number, line in enumerate(raw.splitlines(), start=1):
            try:
                item = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise UsageLedgerError(f"模型调用台账第 {line_number} 行损坏。") from None
            if not isinstance(item, dict) or item.get("schema") != "model-usage-ledger/1":
                raise UsageLedgerError(f"模型调用台账第 {line_number} 行结构无效。")
            event_hash = item.pop("event_hash", None)
            if not isinstance(event_hash, str) or event_hash != _event_hash(item):
                raise UsageLedgerError(f"模型调用台账第 {line_number} 行校验失败。")
            if item.get("prev_hash") != previous:
                raise UsageLedgerError(f"模型调用台账第 {line_number} 行链断裂。")
            item["event_hash"] = event_hash
            entries.append(item)
            previous = event_hash
            if len(entries) > self.max_entries:
                raise UsageLedgerError("模型调用台账超过条目上限。")
        return entries, len(raw), previous

    def verify(self) -> dict[str, Any]:
        with self._lock:
            entries, size, last_hash = self._read_verified()
            return {"valid": True, "entries": len(entries), "bytes": size, "last_hash": last_hash}

    def usage_summary(self) -> dict[str, int | str | bool]:
        """Return bounded aggregate counters without exposing ledger payloads."""
        with self._lock:
            entries, size, last_hash = self._read_verified()
            total_tokens = 0
            calls = 0
            pending: dict[str, int] = {}
            for entry in entries:
                event_type = entry.get('event_type')
                if event_type == 'attempt-reserved':
                    reserve = entry.get('reserved_tokens')
                    if type(reserve) is not int or not 1 <= reserve <= 1_000_000:
                        raise UsageLedgerError('模型调用预留记录无效。')
                    pending[entry['event_hash']] = reserve
                    calls += 1
                    continue
                if event_type == 'attempt-settled':
                    attempt = entry.get('attempt_hash')
                    if not isinstance(attempt, str) or attempt not in pending:
                        raise UsageLedgerError('模型调用结算记录无效。')
                    self._settlement_usage(entry.get('usage'))
                    del pending[attempt]
                elif event_type is not None:
                    raise UsageLedgerError('模型调用记录类型无效。')
                else:
                    calls += 1
                usage = entry.get("usage")
                if not isinstance(usage, dict):
                    raise UsageLedgerError("模型调用台账 usage 结构无效。")
                total = usage.get("total_tokens")
                if type(total) is int:
                    total_tokens += total
                else:
                    prompt = usage.get("prompt_tokens", 0)
                    completion = usage.get("completion_tokens", 0)
                    if type(prompt) is not int or type(completion) is not int:
                        raise UsageLedgerError("模型调用台账 usage 结构无效。")
                    total_tokens += prompt + completion
            return {"valid": True, "entries": calls, "total_tokens": total_tokens,
                    "budget_tokens": total_tokens + sum(pending.values()),
                    "unsettled_calls": len(pending), "events": len(entries),
                    "bytes": size, "last_hash": last_hash}

    @staticmethod
    def _settlement_usage(usage):
        required = {'prompt_tokens', 'completion_tokens', 'total_tokens'}
        if not isinstance(usage, Mapping) or not required.issubset(usage):
            raise UsageLedgerError('模型实际用量缺失。')
        clean = _safe_usage(usage)
        if clean['total_tokens'] != clean['prompt_tokens'] + clean['completion_tokens']:
            raise UsageLedgerError('模型实际用量不一致。')
        return clean

    def _append_control(self, fields):
        entries, size, previous = self._read_verified()
        if len(entries) >= self.max_entries:
            raise UsageLedgerError('模型调用台账超过条目上限。')
        item = {'schema': 'model-usage-ledger/1',
                'timestamp': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
                **fields, 'prev_hash': previous}
        item['event_hash'] = _event_hash(item)
        raw = _canonical(item)
        if size + len(raw) > self.max_bytes:
            raise UsageLedgerError('模型调用台账超过大小上限。')
        _assert_plain_path(self.path)
        try:
            with self.path.open('ab') as stream:
                stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        except OSError:
            raise UsageLedgerError('模型调用台账写入失败。') from None
        return item

    def reserve_attempt(self, *, request_hash, domain, provider, model, reserved_tokens, kind='text'):
        """Durably count an attempt before sending, without inventing usage."""
        with self._lock:
            self.usage_summary()
            if domain not in _DOMAINS or kind not in _KINDS or type(reserved_tokens) is not int or not 1 <= reserved_tokens <= 1_000_000:
                raise UsageLedgerError('模型调用预留参数无效。')
            return self._append_control(dict(event_type='attempt-reserved',
                request_hash=_safe_hash(request_hash), domain=domain, kind=kind,
                provider=_safe_text(provider, 'provider', max_length=64), model=_safe_text(model, 'model'),
                reserved_tokens=reserved_tokens, usage={}))['event_hash']

    def settle_attempt(self, attempt_hash, usage):
        with self._lock:
            attempt_hash = _safe_hash(attempt_hash)
            clean = self._settlement_usage(usage)
            entries, _, _ = self._read_verified()
            if (not any(row.get('event_type') == 'attempt-reserved' and row['event_hash'] == attempt_hash for row in entries)
                    or any(row.get('event_type') == 'attempt-settled' and row.get('attempt_hash') == attempt_hash for row in entries)):
                raise UsageLedgerError('模型调用预留不存在或已结算。')
            return self._append_control(dict(event_type='attempt-settled', attempt_hash=attempt_hash, usage=clean))

    def record(
        self,
        *,
        request_hash: str,
        domain: str,
        kind: str,
        provider: str,
        model: str,
        attempted_models: Sequence[str],
        fallback_used: bool,
        usage: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        with self._lock:
            entries, size, previous = self._read_verified()
            if len(entries) >= self.max_entries:
                raise UsageLedgerError("模型调用台账超过条目上限。")
            if not isinstance(attempted_models, Sequence) or isinstance(attempted_models, (str, bytes)):
                raise UsageLedgerError("模型调用台账尝试模型列表无效。")
            attempted = [_safe_text(value, "attempted_models") for value in attempted_models]
            if not 1 <= len(attempted) <= 4:
                raise UsageLedgerError("模型调用台账尝试模型列表无效。")
            if domain not in _DOMAINS or kind not in _KINDS:
                raise UsageLedgerError("模型调用台账职能或请求类型无效。")
            if type(fallback_used) is not bool:
                raise UsageLedgerError("模型调用台账 fallback 标记无效。")
            item: dict[str, Any] = {
                "schema": "model-usage-ledger/1",
                "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "request_hash": _safe_hash(request_hash),
                "domain": domain,
                "kind": kind,
                "provider": _safe_text(provider, "provider", max_length=64),
                "model": _safe_text(model, "model"),
                "attempted_models": attempted,
                "fallback_used": fallback_used,
                "usage": _safe_usage(usage),
                "prev_hash": previous,
            }
            item["event_hash"] = _event_hash({key: value for key, value in item.items() if key != "event_hash"})
            line = _canonical(item)
            if size + len(line) > self.max_bytes:
                raise UsageLedgerError("模型调用台账超过大小上限。")
            try:
                with self.path.open("ab") as handle:
                    handle.write(line)
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError:
                raise UsageLedgerError("模型调用台账写入失败。") from None
            return item.copy()


class UsageBudget:
    """Explicit all-time budget guard backed by a :class:`UsageLedger`.

    ``reserve_tokens`` is a conservative per-attempt reservation.  It keeps a
    request from starting when the worst-case configured response would cross
    the limit; actual provider usage is what the ledger aggregates afterwards.
    The gateway is expected to be single-writer, matching ``UsageLedger``.
    """

    def __init__(
        self,
        ledger: UsageLedger,
        *,
        max_total_tokens: int | None = None,
        max_calls: int | None = None,
        reserve_tokens: int = 4096,
    ):
        if not isinstance(ledger, UsageLedger):
            raise UsageLedgerError("模型调用预算必须绑定 UsageLedger。")
        if max_total_tokens is None and max_calls is None:
            raise UsageLedgerError("模型调用预算至少需要一个上限。")
        if max_total_tokens is not None and (type(max_total_tokens) is not int or not 1 <= max_total_tokens <= 1_000_000_000):
            raise UsageLedgerError("模型调用总 token 上限无效。")
        if max_calls is not None and (type(max_calls) is not int or not 1 <= max_calls <= 1_000_000):
            raise UsageLedgerError("模型调用次数上限无效。")
        if type(reserve_tokens) is not int or not 1 <= reserve_tokens <= 1_000_000:
            raise UsageLedgerError("模型调用预留 token 上限无效。")
        self.ledger = ledger
        self.max_total_tokens = max_total_tokens
        self.max_calls = max_calls
        self.reserve_tokens = reserve_tokens

    @classmethod
    def from_env(
        cls,
        ledger: UsageLedger,
        environ: Mapping[str, str] | None = None,
    ) -> "UsageBudget":
        env = os.environ if environ is None else environ

        def optional_int(name: str) -> int | None:
            raw = env.get(name)
            if raw is None or not raw.strip():
                return None
            try:
                return int(raw.strip())
            except ValueError:
                raise UsageLedgerError(f"{name} 配置无效。") from None

        total = optional_int("FUNCTION_MODEL_BUDGET_TOTAL_TOKENS")
        calls = optional_int("FUNCTION_MODEL_BUDGET_MAX_CALLS")
        reserve = optional_int("FUNCTION_MODEL_BUDGET_RESERVE_TOKENS")
        return cls(ledger, max_total_tokens=total, max_calls=calls, reserve_tokens=4096 if reserve is None else reserve)

    def check(self, *, attempts: int = 1, reserve_tokens: int | None = None) -> dict[str, int | str | bool]:
        if type(attempts) is not int or not 1 <= attempts <= 4:
            raise UsageBudgetExceeded("模型调用预算尝试次数无效。")
        summary = self.ledger.usage_summary()
        calls = int(summary["entries"])
        used_tokens = int(summary.get('budget_tokens', summary["total_tokens"]))
        if self.max_calls is not None and calls + attempts > self.max_calls:
            raise UsageBudgetExceeded("模型调用次数预算已用尽。")
        if reserve_tokens is not None and (type(reserve_tokens) is not int or not 1 <= reserve_tokens <= 1_000_000):
            raise UsageBudgetExceeded('模型调用预留 token 无效。')
        reserved = (self.reserve_tokens if reserve_tokens is None else max(self.reserve_tokens, reserve_tokens)) * attempts
        if self.max_total_tokens is not None and used_tokens + reserved > self.max_total_tokens:
            raise UsageBudgetExceeded("模型调用 token 预算已用尽。")
        return {"allowed": True, "entries": calls, "total_tokens": used_tokens, "reserved_tokens": reserved}


__all__ = ["UsageBudget", "UsageBudgetExceeded", "UsageLedger", "UsageLedgerError"]
