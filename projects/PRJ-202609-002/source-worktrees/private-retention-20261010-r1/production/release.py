"""Read-only release identity, manifest status and operation history.

The LAN installer verifies every package member before starting the host.  The
workbench still needs a small, authenticated way to tell the owner which build
is running; this module exposes only that identity, a bounded manifest summary,
and redacted upgrade/rollback records written by the deployment scripts.  It
never performs an upgrade, rollback, or file mutation.
"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import stat
from typing import Any


SCHEMA = "function-agents-release/1"
PACKAGE_SCHEMA = "function-lab-package/1"
OPERATION_SCHEMA = "function-agents-release-operation/1"
DEFAULT_VERSION = "0.1.0-rc.1-lan"
_HASH = re.compile(r"^[0-9a-f]{64}$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_OPERATION = re.compile(r"^(upgrade|rollback)$")
_STATUS = re.compile(r"^(planned|started|success|failed|rollback_failed)$")
_ACTOR = re.compile(r"^[A-Za-z0-9_.@ -]{1,80}$")


def _safe_file(path: Path, *, max_bytes: int = 4 * 1024 * 1024) -> bytes | None:
    """Read one ordinary file without following links or reparse points."""

    try:
        if not path.is_absolute() or not path.is_file():
            return None
        for part in (path, *path.parents):
            metadata = part.stat()
            if part.is_symlink() or (
                getattr(metadata, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            ):
                return None
        metadata = path.stat()
        if metadata.st_nlink != 1 or metadata.st_size > max_bytes:
            return None
        return path.read_bytes()
    except (OSError, ValueError, RuntimeError):
        return None


def _safe_manifest_path(value: Any) -> bool:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        return False
    relative = PurePosixPath(value)
    return not relative.is_absolute() and not any(part in {".", ".."} for part in relative.parts)


class ReleaseInfo:
    """Return a stable, non-secret identity for the running release."""

    def __init__(self, code_root: Path | str, *, manifest_path: Path | str | None = None,
                 operations_path: Path | str | None = None):
        self.code_root = Path(code_root).absolute()
        self.manifest_path = Path(manifest_path).absolute() if manifest_path else self._discover()
        self.operations_path = (Path(operations_path).absolute() if operations_path
                                else self._discover_operations())

    def _discover(self) -> Path:
        # A LAN package places the manifest beside ``projects/``.  Source-tree
        # runs have no manifest and are reported as such instead of guessing
        # that a development checkout is a verified package.
        candidates = []
        try:
            candidates.append(self.code_root.parents[2] / "integration-manifest.json")
        except IndexError:
            pass
        candidates.append(self.code_root / "integration-manifest.json")
        return next((candidate for candidate in candidates if candidate.is_file()), candidates[0])

    def _discover_operations(self) -> Path:
        # A LAN package is rooted at ``.../<instance>/release/projects/...``.
        # Source-tree runs deliberately point at a non-existent state file.
        try:
            return self.code_root.parents[2] / "state" / "release-operations.jsonl"
        except IndexError:
            return self.code_root / "release-operations.jsonl"

    @staticmethod
    def _invalid(message: str, *, digest: str | None = None) -> dict[str, object]:
        result: dict[str, object] = {
            "schema": SCHEMA,
            "status": "warning",
            "version": DEFAULT_VERSION,
            "build_revision": None,
            "package_mode": None,
            "manifest_present": digest is not None,
            "manifest_sha256": digest,
            "file_count": 0,
            "message": message,
            "next_step": "请重新安装已核对的发布包，再在运行监控中刷新版本信息。",
            "source": "local-release-metadata",
        }
        return result

    def snapshot(self) -> dict[str, object]:
        raw = _safe_file(self.manifest_path)
        if raw is None:
            return {
                "schema": SCHEMA,
                "status": "warning",
                "version": DEFAULT_VERSION,
                "build_revision": None,
                "package_mode": "source-tree",
                "manifest_present": False,
                "manifest_sha256": None,
                "file_count": 0,
                "message": "当前使用源码或未带版本清单的运行目录，发布包完整性暂无法核对。",
                "next_step": "要进行生产验收，请使用带版本清单的发布包重新安装。",
                "source": "local-release-metadata",
                "history": self.history()["items"],
            }
        digest = sha256(raw).hexdigest()
        try:
            manifest = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeError, json.JSONDecodeError):
            return self._invalid("版本清单无法读取，当前版本不能视为已核对。", digest=digest)
        if not isinstance(manifest, dict) or manifest.get("schema") != PACKAGE_SCHEMA:
            return self._invalid("版本清单格式不受支持，当前版本不能视为已核对。", digest=digest)
        version = manifest.get("version")
        mode = manifest.get("mode")
        revision = manifest.get("build_revision")
        files = manifest.get("files")
        if (
            not isinstance(version, str)
            or not _VERSION.fullmatch(version)
            or not isinstance(mode, str)
            or not _VERSION.fullmatch(mode)
            or (revision is not None and (not isinstance(revision, str) or not _VERSION.fullmatch(revision)))
            or not isinstance(files, dict)
            or not files
            or len(files) > 20_000
        ):
            return self._invalid("版本清单内容不完整，当前版本不能视为已核对。", digest=digest)
        for name, entry in files.items():
            if (
                not _safe_manifest_path(name)
                or not isinstance(entry, dict)
                or set(entry) != {"sha256", "size"}
                or not isinstance(entry["sha256"], str)
                or not _HASH.fullmatch(entry["sha256"])
                or type(entry["size"]) is not int
                or entry["size"] < 0
            ):
                return self._invalid("版本清单中的文件信息不完整，当前版本不能视为已核对。", digest=digest)
        result = {
            "schema": SCHEMA,
            "status": "pass",
            "version": version,
            "build_revision": revision,
            "package_mode": mode,
            "manifest_present": True,
            "manifest_sha256": digest,
            "file_count": len(files),
            "message": "当前发布版本和版本清单已读取。启动前的整包哈希核对由安装检查完成。",
            "next_step": "若要升级或回退，请先停止服务、保留现有备份，并按发布包说明执行。",
            "source": "local-release-metadata",
        }
        result["history"] = self.history()["items"]
        return result

    @staticmethod
    def _operation_item(item: object) -> dict[str, object] | None:
        """Keep deployment history useful without exposing paths or payloads."""

        if not isinstance(item, dict):
            return None
        allowed = {
            "schema", "operation", "from_version", "to_version", "from_manifest_sha256",
            "to_manifest_sha256", "started_utc", "finished_utc", "status", "reason",
            "actor", "backup_id", "operation_id",
        }
        if set(item) - allowed or item.get("schema") != OPERATION_SCHEMA:
            return None
        operation = item.get("operation")
        status = item.get("status")
        if not isinstance(operation, str) or not _OPERATION.fullmatch(operation):
            return None
        if not isinstance(status, str) or not _STATUS.fullmatch(status):
            return None
        for key in ("from_version", "to_version"):
            if not isinstance(item.get(key), str) or not _VERSION.fullmatch(item[key]):
                return None
        for key in ("from_manifest_sha256", "to_manifest_sha256"):
            if not isinstance(item.get(key), str) or not _HASH.fullmatch(item[key].lower()):
                return None
        for key in ("started_utc", "finished_utc"):
            value = item.get(key)
            if value is not None and (not isinstance(value, str) or len(value) > 64
                                      or "\n" in value or "\r" in value):
                return None
        reason = item.get("reason", "")
        if not isinstance(reason, str) or len(reason) > 240 or "\n" in reason or "\r" in reason:
            return None
        actor = item.get("actor", "")
        if not isinstance(actor, str) or not _ACTOR.fullmatch(actor):
            return None
        backup_id = item.get("backup_id", "")
        if not isinstance(backup_id, str) or not re.fullmatch(r"release-[0-9]{8}-[0-9]{6}-[0-9a-f]{12}", backup_id):
            return None
        operation_id = item.get("operation_id", "")
        if not isinstance(operation_id, str) or not re.fullmatch(r"[0-9a-f]{16,64}", operation_id):
            return None
        return {
            "schema": OPERATION_SCHEMA,
            "operation": operation,
            "from_version": item["from_version"],
            "to_version": item["to_version"],
            "from_manifest_sha256": item["from_manifest_sha256"].lower(),
            "to_manifest_sha256": item["to_manifest_sha256"].lower(),
            "started_utc": item.get("started_utc"),
            "finished_utc": item.get("finished_utc"),
            "status": status,
            "reason": reason,
            "actor": actor,
            "backup_id": backup_id,
            "operation_id": operation_id,
        }

    def history(self) -> dict[str, object]:
        """Return at most 20 validated operation records, newest first."""

        result: dict[str, object] = {"schema": OPERATION_SCHEMA, "items": [],
                                     "source": "local-release-metadata"}
        raw = _safe_file(self.operations_path, max_bytes=1 * 1024 * 1024)
        if raw is None:
            return result
        try:
            lines = raw.decode("utf-8-sig").splitlines()
        except UnicodeDecodeError:
            return result
        items: list[dict[str, object]] = []
        # Read newest records first but cap work even if a damaged file has many lines.
        for line in reversed(lines[-200:]):
            if not line.strip():
                continue
            try:
                item = self._operation_item(json.loads(line))
            except (TypeError, ValueError, json.JSONDecodeError):
                item = None
            if item is not None:
                items.append(item)
            if len(items) >= 20:
                break
        result["items"] = items
        return result


__all__ = ["ReleaseInfo"]
