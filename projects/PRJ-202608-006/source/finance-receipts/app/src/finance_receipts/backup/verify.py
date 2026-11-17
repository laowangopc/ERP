"""Verify restored backup truth without promoting or replacing live data."""

from __future__ import annotations

from contextlib import ExitStack, closing
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from typing import Any

from finance_receipts.backup.sqlite_snapshot import (
    DATABASE_RELATIVE_PATH,
    MANIFEST_FILENAME,
    MANIFEST_HASH_FILENAME,
    MANIFEST_SCHEMA,
    LEGACY_MANIFEST_SCHEMA,
    MAX_MANIFEST_BYTES,
    MAX_MANIFEST_ENTRIES,
    ManifestArtifact,
    SnapshotIntegrityError,
    _canonical_manifest_bytes,
    _canonical_digest,
    _controlled_path,
    _deduplicate_artifacts,
    _existing_absolute_directory,
    audit_head_from_connection,
    enumerate_physical_artifacts,
    hash_stable_file,
    lock_path,
    read_bounded_stable_file,
    referenced_artifacts_from_connection,
)


_MANIFEST_HASH = re.compile(r"[0-9a-f]{64}\n\Z")


@dataclass
class RestoreVerificationReport:
    database_ok: bool
    audit_chain_ok: bool
    evidence_hashes_ok: bool
    manifest_ok: bool
    errors: tuple[str, ...]
    _guard_stack: ExitStack | None = field(default=None, repr=False, compare=False)

    @property
    def ok(self) -> bool:
        return (
            self.database_ok
            and self.audit_chain_ok
            and self.evidence_hashes_ok
            and self.manifest_ok
        )

    def close(self) -> None:
        guards = self._guard_stack
        self._guard_stack = None
        if guards is not None:
            guards.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def __del__(self) -> None:  # pragma: no cover - defensive ownership release
        try:
            self.close()
        except BaseException:
            pass


@dataclass(frozen=True)
class _TreeEntry:
    relative_path: str
    is_directory: bool
    identity: object
    native_final_path: str
    byte_size: int
    sha256: str | None


_RESTORE_FINAL_HOOK = lambda _root: None


class _LockedTreeSession:
    """Retain every restored entry until the verification report is returned."""

    def __init__(self, root: Path, manifest: dict[str, Any]) -> None:
        self.root = root
        self.manifest = manifest
        self.stack = ExitStack()
        self.entries: tuple[_TreeEntry, ...] = ()
        self.locks: dict[str, object] = {}
        self.root_lock = None
        self.root_identity = None

    def __enter__(self):
        self.stack.__enter__()
        try:
            self.root_lock = self.stack.enter_context(
                lock_path(
                    self.root,
                    label="restored verification root",
                    directory=True,
                    allow_write_share=False,
                )
            )
            self.root_identity = self.root_lock.current_identity()
            expected_files, expected_directories = _expected_tree(self.manifest)
            self._recheck_root_metadata()
            actual_files, actual_directories, paths = _enumerate_tree(self.root)
            self._recheck_root_metadata()
            if actual_files != expected_files or actual_directories != expected_directories:
                raise SnapshotIntegrityError(
                    "restored tree does not match the exact manifest schema"
                )
            captured: list[_TreeEntry] = []
            for relative in sorted(paths):
                path, is_directory = paths[relative]
                entry_lock = self.stack.enter_context(
                    lock_path(
                        path,
                        label="restored locked tree entry",
                        directory=is_directory,
                        allow_write_share=False,
                        read_content=not is_directory,
                    )
                )
                entry_lock.recheck()
                identity = entry_lock.current_identity()
                digest = None
                byte_size = 0
                if not is_directory:
                    digest, byte_size = hash_stable_file(
                        self.root, path, label="restored locked tree file"
                    )
                self.locks[relative] = entry_lock
                captured.append(
                    _TreeEntry(
                        relative,
                        is_directory,
                        identity,
                        entry_lock.native_final_path or "",
                        byte_size,
                        digest,
                    )
                )
            self.entries = tuple(captured)
            return self
        except BaseException:
            self.stack.close()
            raise

    def lock_for(self, relative: str):
        return self.locks[relative]

    def recheck(self) -> None:
        expected_files, expected_directories = _expected_tree(self.manifest)
        self._recheck_root_metadata()
        actual_files, actual_directories, paths = _enumerate_tree(self.root)
        self._recheck_root_metadata()
        if actual_files != expected_files or actual_directories != expected_directories:
            raise SnapshotIntegrityError("restored tree changed during final verification")
        if set(paths) != set(self.locks):
            raise SnapshotIntegrityError("restored tree changed during final verification")
        prior = {entry.relative_path: entry for entry in self.entries}
        for relative, entry_lock in self.locks.items():
            entry_lock.recheck()
            captured = prior[relative]
            if entry_lock.current_identity() != captured.identity:
                raise SnapshotIntegrityError(
                    "restored tree metadata changed during final verification"
                )
            if not captured.is_directory:
                digest, byte_size = hash_stable_file(
                    self.root,
                    self.root / Path(relative),
                    label="restored final locked tree file",
                )
                if digest != captured.sha256 or byte_size != captured.byte_size:
                    raise SnapshotIntegrityError(
                        "restored tree content changed during final verification"
                    )
        self._recheck_root_metadata()

    def _recheck_root_metadata(self) -> None:
        if self.root_lock is None or self.root_identity is None:
            raise SnapshotIntegrityError("restored verification root is not locked")
        self.root_lock.recheck()
        if self.root_lock.current_identity() != self.root_identity:
            raise SnapshotIntegrityError(
                "restored root directory metadata changed during final verification"
            )

    def detach(self) -> ExitStack:
        owned = self.stack.pop_all()
        self.locks = {}
        return owned

    def close(self) -> None:
        self.stack.close()

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()


def verify_restored_truth(restored_root: Path) -> RestoreVerificationReport:
    try:
        root = _existing_absolute_directory(restored_root, "restored root")
        with lock_path(
            root,
            label="restored root",
            directory=True,
            allow_write_share=True,
        ) as root_lock:
            root_lock.recheck()
            report = _verify_restored_truth_locked(root)
            root_lock.recheck()
            return report
    except (ValueError, SnapshotIntegrityError, OSError) as exc:
        return RestoreVerificationReport(False, False, False, False, (str(exc),))


def _verify_restored_truth_locked(restored_root: Path) -> RestoreVerificationReport:
    errors: list[str] = []
    try:
        root = _existing_absolute_directory(restored_root, "restored root")
    except (ValueError, SnapshotIntegrityError) as exc:
        return RestoreVerificationReport(False, False, False, False, (str(exc),))

    manifest: dict[str, Any] | None = None
    original_manifest_bytes: bytes | None = None
    original_hash_bytes: bytes | None = None
    try:
        manifest_bytes = _read_bounded_file(
            root, root / MANIFEST_FILENAME, MAX_MANIFEST_BYTES, "manifest"
        )
        hash_bytes = _read_bounded_file(
            root, root / MANIFEST_HASH_FILENAME, 65, "manifest hash"
        )
        hash_text = hash_bytes.decode("ascii")
        if not _MANIFEST_HASH.fullmatch(hash_text):
            raise SnapshotIntegrityError("manifest hash file is malformed")
        if sha256(manifest_bytes).hexdigest() != hash_text.rstrip("\n"):
            raise SnapshotIntegrityError("manifest hash mismatch")
        parsed = json.loads(
            manifest_bytes.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys
        )
        manifest = _validate_manifest(parsed)
        if manifest_bytes != _canonical_manifest_bytes(manifest):
            raise SnapshotIntegrityError("manifest is not canonical JSON")
        _verify_exact_tree(root, manifest)
        original_manifest_bytes = manifest_bytes
        original_hash_bytes = hash_bytes
    except (UnicodeError, json.JSONDecodeError, SnapshotIntegrityError, ValueError) as exc:
        errors.append(f"manifest verification failed: {exc}")

    if manifest is None or original_manifest_bytes is None or original_hash_bytes is None:
        return RestoreVerificationReport(False, False, False, False, tuple(errors))

    session: _LockedTreeSession | None = None
    try:
        session = _LockedTreeSession(root, manifest).__enter__()
        locked_manifest = _read_bounded_file(
            root, root / MANIFEST_FILENAME, MAX_MANIFEST_BYTES, "locked manifest"
        )
        locked_hash = _read_bounded_file(
            root, root / MANIFEST_HASH_FILENAME, 65, "locked manifest hash"
        )
        if locked_manifest != original_manifest_bytes or locked_hash != original_hash_bytes:
            raise SnapshotIntegrityError("manifest changed before locked verification")
        provisional_database = False
        provisional_audit = False
        provisional_evidence = False
        database_path = root / DATABASE_RELATIVE_PATH
        database_lock = session.lock_for(DATABASE_RELATIVE_PATH.as_posix())
        database_entry = manifest["database"]
        digest, byte_size = hash_stable_file(
            root, database_path, label="restored database"
        )
        database_lock.recheck()
        if digest != database_entry["sha256"] or byte_size != database_entry["byte_size"]:
            raise SnapshotIntegrityError("restored database hash or size mismatch")
        with closing(
            sqlite3.connect(database_path.as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as connection:
            database_lock.recheck()
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
            if integrity != ("ok",):
                raise SnapshotIntegrityError("restored database integrity check failed")
            if manifest["schema_version"] == MANIFEST_SCHEMA:
                from finance_receipts.backup.versions import database_migrations
                if database_migrations(connection) != manifest["database_migrations"]:
                    raise SnapshotIntegrityError("restored database migration versions disagree with manifest")
            provisional_database = True
            try:
                actual_head = audit_head_from_connection(connection)
                if actual_head != manifest["audit_head"]:
                    raise SnapshotIntegrityError(
                        "restored audit head disagrees with manifest"
                    )
                provisional_audit = True
            except (SnapshotIntegrityError, sqlite3.Error) as exc:
                errors.append(f"audit chain verification failed: {exc}")
            try:
                physical = enumerate_physical_artifacts(root)
                declared = tuple(
                    ManifestArtifact(
                        kind=item["kind"],
                        path=item["path"],
                        byte_size=item["byte_size"],
                        sha256=item["sha256"],
                    )
                    for item in manifest["artifacts"]
                )
                if physical != declared:
                    raise SnapshotIntegrityError(
                        "restored artifact set disagrees with manifest"
                    )
                referenced = referenced_artifacts_from_connection(connection)
                physical_by_path = {item.path: item for item in physical}
                for item in referenced:
                    actual = physical_by_path.get(item.path)
                    if (
                        actual is None
                        or actual.kind != item.kind
                        or actual.sha256 != item.sha256
                    ):
                        raise SnapshotIntegrityError(
                            f"database artifact is absent from manifest: {item.path}"
                        )
                    if item.byte_size >= 0 and actual.byte_size != item.byte_size:
                        raise SnapshotIntegrityError(
                            f"database artifact size disagrees with manifest: {item.path}"
                        )
                provisional_evidence = True
            except (SnapshotIntegrityError, OSError, sqlite3.Error) as exc:
                errors.append(f"artifact verification failed: {exc}")
        database_lock.recheck()
        try:
            _RESTORE_FINAL_HOOK(root)
        except BaseException as exc:
            raise SnapshotIntegrityError(
                "restored tree mutation was attempted at final verification"
            ) from exc
        session.recheck()
        report = RestoreVerificationReport(
            provisional_database,
            provisional_audit,
            provisional_evidence,
            True,
            tuple(errors),
        )
        # This metadata recheck is the verification linearization point: the exact
        # entry locks remain held and any root child mutation before it invalidates
        # every success boolean.
        session._recheck_root_metadata()
        report._guard_stack = session.detach()
        session = None
        return report
    except (sqlite3.Error, SnapshotIntegrityError, OSError) as exc:
        errors.append(f"final restore verification failed: {exc}")
        return RestoreVerificationReport(False, False, False, False, tuple(errors))
    finally:
        if session is not None:
            session.close()


def _read_bounded_file(root: Path, path: Path, limit: int, label: str) -> bytes:
    return read_bounded_stable_file(
        root,
        path,
        label=label,
        max_bytes=limit,
    )


def _expected_tree(manifest: dict[str, Any]) -> tuple[set[str], set[str]]:
    expected_files = {
        MANIFEST_FILENAME,
        MANIFEST_HASH_FILENAME,
        DATABASE_RELATIVE_PATH.as_posix(),
    }
    expected_files.update(item["path"] for item in manifest["artifacts"])
    expected_directories: set[str] = set()
    for relative in expected_files:
        parts = Path(relative).parts[:-1]
        for length in range(1, len(parts) + 1):
            expected_directories.add(Path(*parts[:length]).as_posix())
    return expected_files, expected_directories


def _enumerate_tree(
    root: Path,
) -> tuple[set[str], set[str], dict[str, tuple[Path, bool]]]:
    actual_files: set[str] = set()
    actual_directories: set[str] = set()
    paths: dict[str, tuple[Path, bool]] = {}
    casefolded: set[str] = set()
    stack = [root]
    entry_count = 0
    while stack:
        current = stack.pop()
        for entry in os.scandir(current):
            entry_count += 1
            if entry_count > (MAX_MANIFEST_ENTRIES * 6 + 32):
                raise SnapshotIntegrityError("restored tree entry limit exceeded")
            path = Path(entry.path)
            relative = path.relative_to(root).as_posix()
            folded = relative.casefold()
            if folded in casefolded:
                raise SnapshotIntegrityError("restored tree has a case alias")
            casefolded.add(folded)
            metadata = os.lstat(path)
            file_attributes = getattr(metadata, "st_file_attributes", 0)
            if stat.S_ISLNK(metadata.st_mode) or file_attributes & 0x400:
                raise SnapshotIntegrityError(
                    "restored tree contains a link or reparse point"
                )
            if entry.is_dir(follow_symlinks=False):
                actual_directories.add(relative)
                paths[relative] = (path, True)
                stack.append(path)
            elif entry.is_file(follow_symlinks=False):
                if metadata.st_nlink != 1:
                    raise SnapshotIntegrityError(
                        "restored tree contains a hard-linked file"
                    )
                actual_files.add(relative)
                paths[relative] = (path, False)
            else:
                raise SnapshotIntegrityError("restored tree contains an unexpected type")
    return actual_files, actual_directories, paths


def _verify_exact_tree(root: Path, manifest: dict[str, Any]) -> tuple[_TreeEntry, ...]:
    expected_files, expected_directories = _expected_tree(manifest)
    actual_files, actual_directories, paths = _enumerate_tree(root)
    identities: list[_TreeEntry] = []
    for relative in sorted(paths):
        path, is_directory = paths[relative]
        digest = None
        byte_size = 0
        if not is_directory:
            digest, byte_size = hash_stable_file(root, path, label="restored tree file")
        with lock_path(
            path,
            label="restored tree entry",
            directory=is_directory,
            allow_write_share=True,
            read_content=not is_directory,
        ) as entry_lock:
            entry_lock.recheck()
            identities.append(
                _TreeEntry(
                    relative,
                    is_directory,
                    entry_lock.current_identity(),
                    entry_lock.native_final_path or "",
                    byte_size,
                    digest,
                )
            )
    if actual_files != expected_files or actual_directories != expected_directories:
        raise SnapshotIntegrityError("restored tree does not match the exact manifest schema")
    return tuple(sorted(identities, key=lambda item: item.relative_path))


def _validate_manifest(value: Any) -> dict[str, Any]:
    if type(value) is not dict:
        raise SnapshotIntegrityError("manifest must be an object")
    expected_fields = {
        "schema_version",
        "database",
        "audit_head",
        "artifacts",
    }
    if value.get("schema_version") == MANIFEST_SCHEMA:
        expected_fields.update({"application_version", "database_migrations"})
    elif value.get("schema_version") != LEGACY_MANIFEST_SCHEMA:
        raise SnapshotIntegrityError("manifest schema is unsupported")
    if set(value) != expected_fields:
        raise SnapshotIntegrityError("manifest has unexpected top-level fields")
    if value["schema_version"] == MANIFEST_SCHEMA:
        from finance_receipts.backup.versions import validate_application_version, validate_database_migrations
        validate_application_version(value["application_version"])
        validate_database_migrations(value["database_migrations"])
    database = value["database"]
    if type(database) is not dict or set(database) != {"path", "byte_size", "sha256"}:
        raise SnapshotIntegrityError("manifest database entry is malformed")
    if database["path"] != DATABASE_RELATIVE_PATH.as_posix():
        raise SnapshotIntegrityError("manifest database path is not canonical")
    if type(database["byte_size"]) is not int or database["byte_size"] < 0:
        raise SnapshotIntegrityError("manifest database size is invalid")
    database["sha256"] = _canonical_digest(database["sha256"])
    audit_head = value["audit_head"]
    if audit_head is not None:
        value["audit_head"] = _canonical_digest(audit_head)
    artifacts_value = value["artifacts"]
    if type(artifacts_value) is not list or len(artifacts_value) > MAX_MANIFEST_ENTRIES:
        raise SnapshotIntegrityError("manifest artifact list is invalid")
    artifacts: list[ManifestArtifact] = []
    for raw in artifacts_value:
        if type(raw) is not dict or set(raw) != {"kind", "path", "byte_size", "sha256"}:
            raise SnapshotIntegrityError("manifest artifact entry is malformed")
        if raw["kind"] not in {"evidence", "provider-artifact"}:
            raise SnapshotIntegrityError("manifest artifact kind is invalid")
        path = _controlled_path(raw["path"])
        if type(raw["byte_size"]) is not int or raw["byte_size"] < 0:
            raise SnapshotIntegrityError("manifest artifact size is invalid")
        digest = _canonical_digest(raw["sha256"])
        artifacts.append(
            ManifestArtifact(raw["kind"], path, raw["byte_size"], digest)
        )
    canonical = _deduplicate_artifacts(artifacts, allow_unknown_size=False)
    if tuple(artifacts) != canonical:
        raise SnapshotIntegrityError("manifest artifacts are not uniquely sorted")
    value["artifacts"] = [item.as_dict() for item in canonical]
    return value


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key: {key}")
        value[key] = item
    return value
