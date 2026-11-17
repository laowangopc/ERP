"""Read-only operational monitoring for the LAN workbench.

The monitor reports actionable health facts without exposing installation paths,
credentials, source data, or certificate material.  It deliberately does not
restart services, create backups, or alter business records; the user chooses
the next maintenance action after seeing the result.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import ssl
from typing import Any


_CYCLE = re.compile(r"^cycle-[0-9]{8}-[0-9]{6}\.json$")
_BACKUP = re.compile(r"^lan-[0-9]{8}-[0-9]{6}\.zip$")
_UTC = timezone.utc


def _safe_file(path: Path, *, max_bytes: int = 64 * 1024) -> bytes | None:
    """Read a regular, non-linked file without following reparse points."""

    try:
        if not path.is_absolute() or not path.is_file():
            return None
        for part in (path, *path.parents):
            if part.is_symlink() or (
                getattr(part.stat(), "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            ):
                return None
        metadata = path.stat()
        if metadata.st_nlink != 1 or metadata.st_size > max_bytes:
            return None
        return path.read_bytes()
    except (OSError, ValueError, RuntimeError):
        return None


def _safe_dir(path: Path) -> Path | None:
    try:
        if not path.is_absolute() or not path.is_dir():
            return None
        for part in (path, *path.parents):
            if part.is_symlink() or (
                getattr(part.stat(), "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            ):
                return None
        return path
    except (OSError, ValueError, RuntimeError):
        return None


def _now(value=None) -> datetime:
    current = value() if callable(value) else value
    return current if isinstance(current, datetime) else datetime.now(_UTC)


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result if result.tzinfo else result.replace(tzinfo=_UTC)
    except ValueError:
        return None


def _backup_time(value: Any) -> datetime | None:
    """A backup receipt must carry an explicit timezone, not a guessed one."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset() is None:
            return None
        return result.astimezone(_UTC)
    except (ValueError, OverflowError):
        return None


def _unique_backup_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate backup field")
        result[key] = value
    return result


def _invalid_backup_number(value):
    raise ValueError("non-finite backup field")


def _backup_archive_matches(path: Path, size: int, digest: str) -> bool:
    """Stream the named archive without unpacking its private business payload.

    Single-link/reparse checks and pre/open/post identity checks reject ordinary
    file replacement or modification during verification. This is a local
    integrity comparison with the producer receipt, not a digital signature or
    a restore-success claim. Do not cache a result by filename or mtime alone.
    """
    def regular(info):
        return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                not getattr(info, "st_file_attributes", 0) & 0x400)

    def identity(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_nlink,
                info.st_mtime_ns)

    try:
        if _safe_dir(path.parent) is None or path.is_symlink():
            return False
        before = path.lstat()
        if not regular(before) or before.st_size != size:
            return False
        total = 0
        hasher = sha256()
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if not regular(opened) or identity(opened) != identity(before):
                return False
            while True:
                chunk = stream.read(min(1024 * 1024, size - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > size:
                    return False
                hasher.update(chunk)
            after_read = os.fstat(stream.fileno())
        after = path.lstat()
        return (regular(after) and _safe_dir(path.parent) is not None and
                identity(before) == identity(after_read) == identity(after) and
                # This Windows runtime exposes different ctime semantics for
                # lstat and fstat. Compare each API with itself, not each other;
                # keep both ctime stability checks as well as identity/SHA.
                before.st_ctime_ns == after.st_ctime_ns and
                opened.st_ctime_ns == after_read.st_ctime_ns and
                total == size and hasher.hexdigest() == digest)
    except (OSError, ValueError, RuntimeError):
        return False


def _severity(status: str) -> int:
    return {"pass": 0, "not_applicable": 0, "warning": 1, "blocked": 2, "critical": 3}.get(status, 2)


class RuntimeMonitoring:
    """Collect a bounded, non-mutating snapshot of runtime health."""

    def __init__(self, root, mode, *, reminders=None, readiness=None, model_gateway=None,
                 model_gateway_error=False, now=None):
        self.root = Path(root).absolute()
        self.mode = mode
        self.reminders = reminders
        self.readiness = readiness
        self.model_gateway = model_gateway
        self.model_gateway_error = model_gateway_error
        self.now = now

    @staticmethod
    def _check(identifier, title, status, detail, next_step=None, **extra):
        result = {"id": identifier, "title": title, "status": status, "detail": detail}
        if next_step:
            result["next_step"] = next_step
        result.update(extra)
        return result

    def _disk(self):
        if self.mode != "production":
            return self._check("disk", "可用空间", "not_applicable", "测试模式不检查中心数据盘空间。")
        try:
            usage = shutil.disk_usage(self.root)
            free_gib = round(usage.free / (1024 ** 3), 2)
            free_percent = round((usage.free / usage.total) * 100, 1) if usage.total else 0
        except OSError:
            return self._check("disk", "可用空间", "blocked", "暂时无法检查存储空间。",
                               "请在中心主机查看数据盘空间。")
        if usage.free < 2 * 1024 ** 3:
            status, detail, step = "critical", "可用空间不足，备份或保存新资料可能失败。", "请先停止新增资料并清理或扩充数据盘。"
        elif usage.free < 10 * 1024 ** 3 or free_percent < 10:
            status, detail, step = "warning", "可用空间偏低，后续备份可能受影响。", "请在中心主机安排空间检查。"
        else:
            status, detail, step = "pass", "可用空间充足。", None
        return self._check("disk", "可用空间", status, detail, step,
                           free_gib=free_gib, free_percent=free_percent)

    def _backup(self):
        if self.mode != "production":
            return self._check("backups", "备份任务", "not_applicable", "测试模式不检查中心备份。")
        candidate = self.root.parent / "backups"
        if not candidate.exists():
            return self._check("backups", "备份任务", "warning", "尚未发现备份目录。",
                               "请在中心主机运行一次备份检查并确认结果。", archive_count=0)
        directory = _safe_dir(candidate)
        if directory is None:
            return self._check("backups", "备份任务", "blocked", "尚未找到可核对的备份目录。",
                               "请在中心主机确认安装目录和备份任务。")
        try:
            # Keep the latest cycle even when it is unsafe. Ignoring it and
            # falling back to an older success would hide a new failed run.
            entries = list(directory.iterdir())
        except OSError:
            return self._check("backups", "备份任务", "blocked", "暂时无法读取备份状态。",
                               "请在中心主机检查备份目录权限。")
        cycles = sorted((item for item in entries if _CYCLE.fullmatch(item.name)),
                        key=lambda item: item.name)
        archives = set()
        for item in entries:
            if not _BACKUP.fullmatch(item.name):
                continue
            try:
                info = item.lstat()
                if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                        not getattr(info, "st_file_attributes", 0) & 0x400):
                    archives.add(item.name)
            except OSError:
                continue
        if not cycles:
            return self._check("backups", "备份任务", "warning", "尚未发现备份任务记录。",
                               "请在中心主机运行一次备份检查并确认结果。", archive_count=len(archives))
        latest = cycles[-1]
        raw = _safe_file(latest, max_bytes=16 * 1024)
        if raw is None:
            return self._check("backups", "备份任务", "blocked", "最近一次备份记录无法读取。",
                               "请保留现有备份并在中心主机检查权限。", archive_count=len(archives))
        try:
            record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_backup_fields,
                                parse_constant=_invalid_backup_number)
            if not isinstance(record, dict):
                raise ValueError("backup record must be an object")
        except (UnicodeError, ValueError):
            return self._check("backups", "备份任务", "blocked", "最近一次备份记录格式异常。",
                               "请不要覆盖现有备份，先保留记录并检查备份任务。", archive_count=len(archives))
        backup_state = record.get("backup")
        restart_state = record.get("restart")
        if backup_state != "created" or restart_state != "requested":
            return self._check("backups", "备份任务", "critical", "最近一次备份没有成功完成。",
                               "请暂停新增资料，保留现有备份并在中心主机人工复核。", archive_count=len(archives))
        started = _backup_time(record.get("started_utc"))
        finished = _backup_time(record.get("finished_utc"))
        current = _now(self.now)
        if current.tzinfo is None:
            current = current.replace(tzinfo=_UTC)
        if (started is None or finished is None or finished < started or
                finished > current + timedelta(minutes=5)):
            return self._check("backups", "备份任务", "blocked", "最近一次备份的时间记录无法核对。",
                               "请保留记录，并在中心主机核对系统时间和备份任务。", archive_count=len(archives))
        receipt = record.get("archive_receipt")
        if not isinstance(receipt, dict) or receipt.get("schema") != "function-agents-backup-receipt/1":
            return self._check("backups", "备份任务", "blocked", "最近一次备份缺少文件校验回执，尚不能确认成功。",
                               "请保留旧备份，并用新版备份脚本生成带校验回执的新备份。", archive_count=len(archives))
        name = receipt.get("archive_name")
        size = receipt.get("bytes")
        files = receipt.get("files")
        digest = receipt.get("sha256")
        verified = _backup_time(receipt.get("verified_utc"))
        if (not isinstance(name, str) or not _BACKUP.fullmatch(name) or
                type(size) is not int or not 0 < size < 2**63 or
                type(files) is not int or not 0 < files < 2**63 or
                not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or
                verified is None or not started <= verified <= finished):
            return self._check("backups", "备份任务", "blocked", "最近一次备份的文件校验回执无法核对。",
                               "请保留现有备份和任务记录，在中心主机检查备份生成结果。", archive_count=len(archives))
        if not _backup_archive_matches(directory / name, size, digest):
            return self._check("backups", "备份任务", "critical", "最近一次备份包缺失、已变化或校验失败。",
                               "请保留现有备份，暂停新增资料并在中心主机人工复核。", archive_count=len(archives))
        age_hours = (current - started).total_seconds() / 3600
        if age_hours > 26:
            return self._check("backups", "备份任务", "warning", "最近一次备份超过一个工作日。",
                                "请在中心主机检查定时任务是否仍在运行。", archive_count=len(archives), archive_verified=True)
        return self._check("backups", "备份任务", "pass", "最近一次备份包存在，文件大小和摘要核验通过。",
                           archive_count=len(archives), archive_verified=True)

    def _certificate(self):
        if self.mode != "production":
            return self._check("certificate", "HTTPS 证书", "not_applicable", "测试模式不检查中心 HTTPS 证书。")
        path = self.root.parent / "state" / "tls" / "pki" / "authorities" / "local" / "root.crt"
        raw = _safe_file(path)
        if raw is None or b"BEGIN CERTIFICATE" not in raw:
            return self._check("certificate", "HTTPS 证书", "blocked", "中心 HTTPS 证书不可核对。",
                               "请在中心主机确认 HTTPS 证书文件和服务状态。")
        try:
            details = ssl._ssl._test_decode_cert(str(path))
            not_after = details.get("notAfter")
            expiry = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=_UTC)
        except (AttributeError, OSError, TypeError, ValueError):
            return self._check("certificate", "HTTPS 证书", "warning", "证书文件已存在，但有效期暂时无法核对。",
                               "请在中心主机打开 HTTPS 地址确认浏览器证书状态。")
        days = (expiry - _now(self.now)).total_seconds() / 86400
        if days <= 0:
            return self._check("certificate", "HTTPS 证书", "critical", "HTTPS 证书已过期。",
                               "请先更换证书，再继续使用内网工作台。", days_remaining=round(days, 1))
        if days < 30:
            return self._check("certificate", "HTTPS 证书", "warning", "HTTPS 证书将在 30 天内到期。",
                               "请安排证书续期。", days_remaining=round(days, 1))
        return self._check("certificate", "HTTPS 证书", "pass", "HTTPS 证书仍在有效期内。",
                           days_remaining=round(days, 1))

    def _reminder_status(self):
        if self.reminders is None:
            return self._check("reminders", "自动提醒", "blocked", "自动提醒状态尚未接入。",
                               "请重新启动工作台后再检查。")
        status = self.reminders.status()
        last_scan = _parse_time(status.get("last_scan"))
        interval = float(status.get("interval_seconds") or 30)
        age = ((_now(self.now) - last_scan).total_seconds() if last_scan else None)
        counts = {}
        for domain, service in self.reminders.domains.items():
            try:
                rows = service.list()
                counts[domain] = sum(row.get("data", {}).get("status") == "open" for row in rows)
            except Exception:
                counts[domain] = None
        if status.get("failed_domains"):
            return self._check("reminders", "自动提醒", "warning", "部分职能的提醒检查失败。",
                               "请打开提醒页面并点击“检查更新”，再处理失败职能。", counts=counts,
                               failed_domains=list(status["failed_domains"]))
        if not status.get("running") or not last_scan:
            return self._check("reminders", "自动提醒", "warning", "自动提醒尚未完成首次检查。",
                               "请保持工作台运行，并在提醒页面点击“检查更新”。", counts=counts)
        if age is not None and age > max(120, interval * 3):
            return self._check("reminders", "自动提醒", "warning", "自动提醒检查已落后。",
                               "请在提醒页面点击“检查更新”，并检查中心主机运行状态。", counts=counts,
                               age_seconds=round(age, 1))
        return self._check("reminders", "自动提醒", "pass", "自动提醒正在检查。", counts=counts)

    def _business_stagnation(self):
        """Report overdue business follow-up without exposing source records.

        The reminder scanner owns trigger semantics.  Monitoring only consumes
        its bounded attention projection, so this check cannot read case titles,
        source identifiers, original materials, or write/close a reminder.  A
        missing source is a blocked operational condition rather than a
        completed business item.
        """
        if self.reminders is None:
            return self._check("business_stagnation", "业务待办停滞", "blocked",
                               "业务待办状态尚未接入。",
                               "请重新启动工作台后再检查。")
        rows = []
        try:
            domains = list(getattr(self.reminders, "domains", {}) or {})
            if hasattr(self.reminders, "attention"):
                for domain in domains:
                    rows.extend(self.reminders.attention(domain, limit=200))
            else:
                # Small test doubles and older runners have no attention
                # method.  Keep this fallback count-only and bounded.
                for service in (getattr(self.reminders, "domains", {}) or {}).values():
                    rows.extend(service.list()[:200])
        except Exception:
            return self._check("business_stagnation", "业务待办停滞", "blocked",
                               "暂时无法核对业务待办是否停滞。",
                               "请在中心主机刷新提醒，并保留现有业务记录。")

        # A runner may expose the same reminder through more than one native
        # adapter.  Deduplicate by the bounded public identifier when present;
        # older fallback rows have no identifier and are counted once each.
        unique = {}
        anonymous = []
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            item = raw.get("data") if isinstance(raw.get("data"), dict) else raw
            if item is raw and isinstance(raw.get("id"), str):
                item = {**raw, "reminder_id": raw["id"]}
            identifier = item.get("reminder_id") or item.get("id")
            if isinstance(identifier, str) and identifier:
                unique[identifier] = item
            else:
                anonymous.append(item)
        items = [*unique.values(), *anonymous]
        active = [item for item in items if item.get("status") in {"open", "source_missing"}]
        missing = sum(item.get("status") == "source_missing" for item in active)
        escalated = sum(item.get("level") == "escalated" for item in active)
        overdue = sum(item.get("level") == "overdue" for item in active)
        due = sum(item.get("level") == "due" for item in active)
        oldest = sorted(item.get("due") for item in active
                        if isinstance(item.get("due"), str) and item.get("due"))
        facts = {"open_count": len(active), "source_missing_count": missing,
                 "escalated_count": escalated, "overdue_count": overdue,
                 "due_count": due}
        if oldest:
            facts["oldest_due"] = oldest[0]
        if missing:
            return self._check("business_stagnation", "业务待办停滞", "blocked",
                               "有待办找不到原办理记录，当前不能把它当作已完成。",
                               "先核对数据恢复和原办理记录，再继续处理待办。", **facts)
        if escalated:
            return self._check("business_stagnation", "业务待办停滞", "warning",
                               "有事项已逾期一周以上，仍未完成业务核对。",
                               "打开提醒与跟进，优先处理逾期一周以上的事项。", **facts)
        if overdue or due:
            return self._check("business_stagnation", "业务待办停滞", "warning",
                               "有到期或逾期事项仍待人工处理。",
                               "打开提醒与跟进，核对实际办理结果并记录下一步。", **facts)
        return self._check("business_stagnation", "业务待办停滞", "pass",
                           "没有发现逾期或来源缺失的开放待办。", **facts)

    def _readiness(self):
        if self.readiness is None:
            return None
        snapshot = self.readiness.snapshot()
        if self.mode != "production":
            return self._check("readiness", "上线条件", "not_applicable", "测试模式不判定真实上线条件。")
        if snapshot.get("configuration_ready"):
            return self._check("readiness", "上线条件", "warning", "配置检查通过，但真实上线仍需中心验收。",
                               "完成中心主机、真实资料和专业流程验收后再发布。")
        return self._check("readiness", "上线条件", "warning", "仍有上线条件未满足。",
                           "打开上线检查，逐项完成缺失条件。")

    def _model_usage(self):
        """Expose only bounded model counters and actionable quota state."""
        if self.model_gateway_error:
            return self._check("model_usage", "模型额度", "blocked", "模型额度配置不可用。",
                               "请先修复模型额度台账和预算配置，再发送新的助手请求。")
        if self.model_gateway is None:
            return self._check("model_usage", "模型额度", "not_applicable", "模型服务未接入工作台。")
        try:
            state = self.model_gateway.usage_status()
        except Exception:
            return self._check("model_usage", "模型额度", "blocked", "暂时无法核对模型额度。",
                               "请保留现有台账并联系维护者。")
        if not state.get("enabled"):
            return self._check("model_usage", "模型额度", "not_applicable", "模型服务当前未启用。")
        if not state.get("controls_ready"):
            return self._check("model_usage", "模型额度", "blocked", "模型额度台账或预算控制不可用。",
                               "请先恢复额度台账和预算配置，再发送新的助手请求。")
        status = state.get("status", "blocked")
        if status == "critical":
            detail = "模型额度已用尽，新的请求会被阻止。"
            next_step = "请先核对额度并按授权流程调整预算，再继续请求。"
        elif status == "warning":
            detail = "模型额度已接近上限。"
            next_step = "请提前核对剩余额度，避免请求在处理中断。"
        else:
            detail = "模型额度在预算范围内。"
            next_step = None
        return self._check("model_usage", "模型额度", status, detail, next_step,
                           entries=state.get("entries", 0),
                           total_tokens=state.get("total_tokens", 0),
                           max_calls=state.get("max_calls"),
                           max_total_tokens=state.get("max_total_tokens"),
                           remaining_calls=state.get("remaining_calls"),
                           remaining_tokens=state.get("remaining_tokens"),
                           usage_percent=state.get("usage_percent"),
                           reserve_tokens=state.get("reserve_tokens"))

    def snapshot(self):
        checks = [self._disk(), self._backup(), self._certificate(),
                  self._reminder_status(), self._business_stagnation(), self._model_usage()]
        readiness = self._readiness()
        if readiness:
            checks.append(readiness)
        alerts = [check for check in checks if check["status"] in {"warning", "blocked", "critical"}]
        level = max((_severity(check["status"]) for check in checks), default=0)
        status = next((name for name, value in (("critical", 3), ("blocked", 2), ("warning", 1), ("pass", 0))
                       if value == level), "pass")
        return {
            "schema": "function-agents-monitoring/1",
            "mode": self.mode,
            "status": status,
            "healthy": not any(check["status"] in {"blocked", "critical"} for check in checks),
            "generated_at": _now(self.now).isoformat(),
            "checks": checks,
            "alerts": alerts,
            "alert_count": len(alerts),
            "data_boundary": "只核对运行状态及备份包文件校验，不展开票据、合同、员工原件，也不修改业务记录。",
        }


__all__ = ["RuntimeMonitoring"]
