"""Offline backup and restore for a LAN synthetic instance.

The backup contains the local test identity (including its password hash and
cookie signing secret), so the resulting archive is private operational data.
The installer must place the backup directory behind an administrator-only
ACL; this module deliberately does not print credentials or install secrets.
Only the instance data is handled here.  Caddy certificates, DPAPI material,
and other host secrets are never copied.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import zipfile


MARKER = "function-agents-integration/1\n"
REAL_MARKER = "function-agents-real-data/1\n"
RUNTIME_PARENT = Path("D:/CodexRuntime").absolute()
PAYLOAD_TOP = {"SYNTHETIC_ONLY", "REAL_DATA", "identity", "legal", "people", "admin", "finance", "agent", "erp"}
FORBIDDEN_SUFFIXES = {".pem", ".pfx", ".p12", ".key", ".der", ".crt", ".cer"}
FORBIDDEN_WORDS = {"dpapi", "private-key", "private_key"}


def _ordinary(path: Path) -> None:
    info = path.lstat()
    attrs = getattr(info, "st_file_attributes", 0)
    if path.is_symlink() or not path.is_file() or info.st_nlink != 1 or attrs & 0x400:
        raise ValueError("backup requires ordinary single-link files")


def _local(path: Path) -> Path:
    path = Path(path).absolute()
    if str(path).startswith("\\\\"):
        raise ValueError("backup requires a local disk")
    for parent in (path, *path.parents):
        if parent.is_symlink() or (hasattr(parent, "is_junction") and parent.is_junction()):
            raise ValueError("linked data directories are not supported")
    return path


def _restore_parent() -> Path:
    """Return the restore root, with a pytest-only local test override.

    Production and ordinary scripts remain pinned to ``D:/CodexRuntime``.
    The override exists only while pytest is executing a test and must be an
    explicit local path, so C: temporary directories can exercise the same
    archive validation without weakening the production restore boundary.
    """
    override = os.environ.get("PRJ002_TEST_RUNTIME_PARENT")
    if override and os.environ.get("PYTEST_CURRENT_TEST"):
        candidate = _local(Path(override))
        if candidate.parent == candidate:
            raise ValueError("test restore root must be a concrete local directory")
        return candidate
    return RUNTIME_PARENT


def _forbidden(path: Path) -> bool:
    lowered = path.name.lower()
    return lowered.endswith(tuple(FORBIDDEN_SUFFIXES)) or any(word in lowered for word in FORBIDDEN_WORDS)


@contextmanager
def _file_lock(path: Path):
    """Acquire a Windows byte lock without creating a lock around live data."""
    path = _local(path)
    if path.exists():
        _ordinary(path)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    if handle.tell() == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        raise ValueError("instance is running; stop it before backup") from None
    try:
        yield
    finally:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            handle.close()


@contextmanager
def _backup_locks(root: Path):
    # The application owns data/instance.lock; the LAN supervisor owns the
    # sibling installroot/state/instance.lock.  The nested fallback keeps the
    # helper usable with the standalone integration-test layout.
    state = root.parent / "state"
    if not state.is_dir():
        state = root / "state"
    with _file_lock(root / "instance.lock"):
        with _file_lock(state / "instance.lock"):
            yield


def _assert_stopped(root: Path) -> None:
    statuses = [root / "run-status.json"]
    sibling_host_status = root.parent / "state" / "host-status.json"
    nested_host_status = root / "state" / "host-status.json"
    if sibling_host_status.exists():
        statuses.append(sibling_host_status)
    elif nested_host_status.exists():
        statuses.append(nested_host_status)
    for status in statuses:
        if not status.exists():
            continue
        _ordinary(status)
        try:
            value = json.loads(status.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError("invalid run status; refusing backup") from exc
        if value.get("state") not in {None, "stopped"}:
            raise ValueError("instance status is not stopped")


def _files(root: Path):
    for top in sorted(PAYLOAD_TOP):
        item = root / top
        if not item.exists():
            continue
        if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
            raise ValueError("linked data directory")
        if item.is_file():
            if _forbidden(item):
                raise ValueError("host key material cannot be backed up")
            _ordinary(item)
            yield item, Path(top)
            continue
        for file in sorted(item.rglob("*")):
            if file.is_dir():
                if file.is_symlink() or (hasattr(file, "is_junction") and file.is_junction()):
                    raise ValueError("linked data directory")
                continue
            if _forbidden(file):
                raise ValueError("host key material cannot be backed up")
            _ordinary(file)
            yield file, file.relative_to(root)


def _validate_root(root) -> Path:
    root = _local(Path(root))
    real = (root / "REAL_DATA").exists()
    marker = root / ("REAL_DATA" if real else "SYNTHETIC_ONLY")
    if real and (root / "SYNTHETIC_ONLY").exists():
        raise ValueError("mixed data modes refused")
    if not root.is_dir() or not marker.exists():
        raise ValueError("synthetic instance marker is missing or invalid")
    _ordinary(marker)
    if marker.read_text(encoding="utf-8") != (REAL_MARKER if real else MARKER):
        raise ValueError("synthetic instance marker is missing or invalid")
    return root


def backup(data_root, output_zip) -> dict:
    """Create a consistent, hashed ZIP without touching the source instance."""
    root = _validate_root(data_root)
    output = _local(Path(output_zip))
    if output.exists():
        raise ValueError("refusing to overwrite an existing backup")
    if output.is_relative_to(root):
        raise ValueError("backup must be outside the instance directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with _backup_locks(root):
        _assert_stopped(root)
        entries = []
        with tempfile.NamedTemporaryFile(prefix="instance-backup-", suffix=".zip", dir=str(output.parent), delete=False) as temp:
            temp_path = Path(temp.name)
        try:
            with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for file, rel in _files(root):
                    data = file.read_bytes()
                    name = rel.as_posix()
                    archive.writestr(name, data)
                    entries.append({"path": name, "size": len(data), "sha256": sha256(data).hexdigest()})
                marker_value = REAL_MARKER if (root / "REAL_DATA").exists() else MARKER
                manifest = {"schema": 1, "marker": marker_value, "created_at": datetime.now(timezone.utc).isoformat(), "files": entries}
                archive.writestr("backup_manifest.json", json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
            if output.exists():
                raise ValueError("refusing to overwrite an existing backup")
            temp_path.replace(output)
        finally:
            if temp_path.exists():
                temp_path.unlink()
    return {"path": str(output), "files": len(entries), "sha256": sha256(output.read_bytes()).hexdigest()}


def _safe_member(name: str) -> Path:
    path = Path(name)
    if path.is_absolute() or ":" in name or ".." in path.parts or "\\" in name:
        raise ValueError("invalid archive path")
    if not name:
        raise ValueError("invalid archive path")
    return path


def _check_sqlite(path: Path) -> None:
    import sqlite3
    path = _local(path)
    _ordinary(path)
    # Opening a WAL snapshot directly can checkpoint it and delete its WAL/SHM
    # files on close. Validate a disposable ordinary copy, including sidecars,
    # so integrity checks see committed WAL transactions without changing the
    # exact payload whose hashes the restore manifest promises to preserve.
    with tempfile.TemporaryDirectory(prefix="sqlite-validation-", dir=str(path.parent)) as folder:
        probe = Path(folder) / path.name
        shutil.copyfile(path, probe)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = path.with_name(path.name + suffix)
            if sidecar.exists():
                _ordinary(sidecar)
                shutil.copyfile(sidecar, probe.with_name(probe.name + suffix))
        db = sqlite3.connect(probe)
        try:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("backup database integrity check failed")
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("backup database foreign-key check failed")
        finally:
            db.close()


def restore(zip_path, target_data) -> dict:
    """Validate an archive completely, then restore into a new local D: directory."""
    archive_path = _local(Path(zip_path))
    _ordinary(archive_path)
    target = _local(Path(target_data))
    if target.exists():
        raise ValueError("restore target must not already exist")
    runtime_parent = _restore_parent()
    if target == runtime_parent or not target.is_relative_to(runtime_parent):
        raise ValueError("restore target must be a new D: runtime directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    created_target = False
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or "backup_manifest.json" not in names:
            raise ValueError("archive entries are invalid")
        try:
            manifest = json.loads(archive.read("backup_manifest.json"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid backup manifest") from exc
        if manifest.get("schema") != 1 or manifest.get("marker") not in {MARKER, REAL_MARKER}:
            raise ValueError("unsupported backup manifest")
        entries = manifest.get("files")
        if not isinstance(entries, list) or any(not isinstance(item, dict) or not isinstance(item.get("path"), str)
                                                 or not isinstance(item.get("size"), int)
                                                 or not isinstance(item.get("sha256"), str) for item in entries):
            raise ValueError("invalid backup manifest entries")
        expected = {item["path"]: item for item in entries}
        if len(expected) != len(entries):
            raise ValueError("duplicate backup manifest entries")
        if set(expected) != set(names) - {"backup_manifest.json"}:
            raise ValueError("archive manifest does not match payload")
        for info in expected.values():
            path = _safe_member(info["path"])
            if path.parts[0] not in PAYLOAD_TOP or _forbidden(path) or info["size"] < 0:
                raise ValueError("archive contains host key material")
            member = archive.getinfo(path.as_posix())
            mode = (member.external_attr >> 16) & 0xF000
            if mode == stat.S_IFLNK:
                raise ValueError("archive links are not supported")
            data = archive.read(path.as_posix())
            if len(data) != info["size"] or sha256(data).hexdigest() != info["sha256"]:
                raise ValueError("archive hash verification failed")
    staging = Path(tempfile.mkdtemp(prefix="restore-", dir=str(target.parent)))
    try:
        with zipfile.ZipFile(archive_path) as archive:
            for info in expected.values():
                path = _safe_member(info["path"])
                destination = staging / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(path.as_posix()))
        marker = staging / ("REAL_DATA" if manifest["marker"] == REAL_MARKER else "SYNTHETIC_ONLY")
        _validate_root(staging)
        if marker.read_text(encoding="utf-8") != manifest["marker"]:
            raise ValueError("restored marker mismatch")
        for db in staging.rglob("*.sqlite3"):
            _check_sqlite(db)
        if target.exists():
            raise ValueError("restore target appeared during restore")
        # Some managed Windows volumes deny directory rename even when mkdir is
        # allowed.  Create the new target only after all validation, then copy
        # our private staging tree without ever touching an existing path.
        target.mkdir()
        created_target = True
        for source in staging.rglob("*"):
            destination = target / source.relative_to(staging)
            if source.is_dir():
                destination.mkdir()
            else:
                destination.write_bytes(source.read_bytes())
        for info in expected.values():
            destination = target / _safe_member(info["path"])
            _ordinary(destination)
            data = destination.read_bytes()
            if len(data) != info["size"] or sha256(data).hexdigest() != info["sha256"]:
                raise ValueError("restored payload hash verification failed")
        shutil.rmtree(staging)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        # target is ours and was created in this call; best effort cleanup only
        # on failure, never an existing user directory.
        if created_target and target.exists():
            shutil.rmtree(target, ignore_errors=True)
        raise
    return {"path": str(target), "files": len(expected)}


def main(argv=None):
    parser = argparse.ArgumentParser(description="offline synthetic instance recovery")
    sub = parser.add_subparsers(dest="command", required=True)
    p_backup = sub.add_parser("backup")
    p_backup.add_argument("data_root", type=Path)
    p_backup.add_argument("output_zip", type=Path)
    p_restore = sub.add_parser("restore")
    p_restore.add_argument("zip_path", type=Path)
    p_restore.add_argument("target_data", type=Path)
    args = parser.parse_args(argv)
    result = backup(args.data_root, args.output_zip) if args.command == "backup" else restore(args.zip_path, args.target_data)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
