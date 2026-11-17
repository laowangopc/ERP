"""Fail-closed disaster restore without any live database dependency."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import Iterator
import unicodedata
import uuid

from finance_receipts.backup.restic import (
    CHECK_TIMEOUT_SECONDS,
    RESTORE_TIMEOUT_SECONDS,
    Runner,
    SubprocessResticRunner,
    _Repository,
    _approved_repository_endpoint,
    _canonical_snapshot_id,
    _native_paths_overlap,
    _overlaps,
    _process_succeeded,
    _same_native_identity,
)
from finance_receipts.backup.sqlite_snapshot import (
    PathIdentity,
    SnapshotIntegrityError,
    create_owned_child,
    lock_path,
)
from finance_receipts.backup.verify import (
    RestoreVerificationReport,
    verify_restored_truth,
)
from finance_receipts.security.credentials import (
    CredentialReader,
    RESTIC_REPO_A_PASSWORD_ACCOUNT,
    RESTIC_REPO_B_PASSWORD_ACCOUNT,
)
from finance_receipts.runtime.roots import validate_root


_PASSWORD_ACCOUNTS = {
    "A": RESTIC_REPO_A_PASSWORD_ACCOUNT,
    "B": RESTIC_REPO_B_PASSWORD_ACCOUNT,
}


@dataclass(frozen=True)
class DisasterRestoreResult:
    root: Path
    repository_check_ok: bool
    restic_ok: bool
    report: RestoreVerificationReport

    @property
    def ok(self) -> bool:
        return self.repository_check_ok and self.restic_ok and self.report.ok


@dataclass(frozen=True)
class _DisasterTarget:
    path: Path
    identity: PathIdentity
    native_final_path: str


class DisasterRestoreService:
    """Restore an exact snapshot while never opening the former live root.

    Repository values are copied but not resolved in the constructor.  Only the
    explicitly selected repository is touched by ``restore_disaster_copy``.
    """

    def __init__(
        self,
        *,
        repositories: Mapping[str, str | Path],
        credentials: CredentialReader,
        runner: Runner | None = None,
    ) -> None:
        if set(repositories) != {"A", "B"}:
            raise ValueError("repositories must contain exactly A and B")
        self._repository_values = {
            repository_id: repositories[repository_id]
            for repository_id in ("A", "B")
        }
        # Validate both endpoints lexically without touching either configured
        # volume.  Physical validation remains selected-only at restore time.
        for value in self._repository_values.values():
            _lexical_local_repository_path(value)
        self.credentials = credentials
        self.runner = runner if runner is not None else SubprocessResticRunner()

    def restore(
        self, repository_id: str, snapshot_id: str | None, target: Path
    ) -> DisasterRestoreResult:
        return self.restore_disaster_copy(repository_id, snapshot_id, target)

    def restore_disaster_copy(
        self, repository_id: str, snapshot_id: str | None, target: Path
    ) -> DisasterRestoreResult:
        if type(repository_id) is not str or repository_id not in {"A", "B"}:
            raise ValueError("repository id must be A or B")
        canonical_snapshot = _canonical_snapshot_id(snapshot_id)
        selected_value = self._repository_values[repository_id]
        selected_path = _lexical_local_repository_path(selected_value)
        if selected_path is not None:
            selected_value = validate_direct_mounted_local_directory(selected_path)
        endpoint = _approved_repository_endpoint(selected_value)
        unselected_id = "B" if repository_id == "A" else "A"
        unselected_path = _lexical_local_repository_path(
            self._repository_values[unselected_id]
        )
        validated_target = validate_disaster_restore_target(
            target,
            endpoint,
            extra_protected_paths=(unselected_path,) if unselected_path else (),
        )
        restore_root = validated_target.path
        check_ok = False
        restic_ok = False
        report: RestoreVerificationReport | None = None
        try:
            with _readonly_repository_guard(endpoint), lock_path(
                restore_root,
                label="disaster restore target",
                directory=True,
                allow_write_share=True,
            ) as target_lock:
                _require_same_target(target_lock, validated_target)
                target_lock.recheck()
                if any(restore_root.iterdir()):
                    raise SnapshotIntegrityError(
                        "disaster restore target is no longer empty"
                    )
                sentinel = restore_root / f".finance-disaster-restore-lock-{uuid.uuid4()}"
                sentinel_lock = create_owned_child(
                    target_lock,
                    sentinel,
                    label="disaster restore target anchor",
                    directory=False,
                    read_content=True,
                    delete_access=True,
                )
                try:
                    password = self.credentials.get_secret(
                        _PASSWORD_ACCOUNTS[repository_id]
                    )
                    _require_same_target(target_lock, validated_target)
                    _recheck_repository(endpoint)
                    if set(restore_root.iterdir()) != {sentinel}:
                        raise SnapshotIntegrityError(
                            "disaster restore target changed before repository check"
                        )
                    environment = {
                        "RESTIC_PASSWORD": password,
                        "RESTIC_REPOSITORY": endpoint.value,
                    }
                    checked = self.runner.run(
                        ("check", "--read-data-subset=100%"),
                        env=environment,
                        cwd=None,
                        timeout_seconds=CHECK_TIMEOUT_SECONDS,
                    )
                    _require_same_target(target_lock, validated_target)
                    _recheck_repository(endpoint)
                    if not _process_succeeded(checked):
                        return _failed_result(restore_root, False, False)
                    check_ok = True
                    if set(restore_root.iterdir()) != {sentinel}:
                        raise SnapshotIntegrityError(
                            "disaster restore target changed before restore"
                        )
                    restored = self.runner.run(
                        (
                            "restore",
                            canonical_snapshot,
                            "--target",
                            str(restore_root),
                        ),
                        env=environment,
                        cwd=None,
                        timeout_seconds=RESTORE_TIMEOUT_SECONDS,
                    )
                    _require_same_target(target_lock, validated_target)
                    _recheck_repository(endpoint)
                    if not _process_succeeded(restored):
                        return _failed_result(restore_root, True, False)
                    restic_ok = True
                finally:
                    target_lock.recheck()
                    if os.path.lexists(sentinel) and not sentinel_lock.delete_owned():
                        raise SnapshotIntegrityError(
                            "disaster restore target anchor cleanup failed"
                        )
                    sentinel_lock.close()
                report = verify_restored_truth(restore_root)
                try:
                    _require_same_target(target_lock, validated_target)
                except BaseException:
                    report.close()
                    report = None
                    raise
                return DisasterRestoreResult(
                    restore_root, check_ok, restic_ok, report
                )
        except BaseException:
            if report is not None:
                report.close()
            return _failed_result(restore_root, check_ok, restic_ok)


def validate_disaster_restore_target(
    target: Path,
    repository: _Repository,
    *,
    extra_protected_paths: Sequence[Path] = (),
    extra_protected_native_paths: Sequence[str] = (),
) -> _DisasterTarget:
    try:
        candidate = validate_direct_mounted_local_directory(target)
        with lock_path(
            candidate,
            label="disaster restore target",
            directory=True,
            allow_write_share=True,
        ) as target_lock:
            target_lock.recheck()
            if any(candidate.iterdir()):
                raise ValueError("disaster restore target is not empty")
            target_identity = target_lock.identity
            target_native = target_lock.native_final_path
    except (ValueError, SnapshotIntegrityError, OSError) as exc:
        raise ValueError(
            "disaster restore target must be an existing absolute new empty directory"
        ) from exc
    protected_paths = tuple(extra_protected_paths)
    if repository.path is not None:
        protected_paths = (repository.path, *protected_paths)
    if any(_overlaps(candidate, protected) for protected in protected_paths):
        raise ValueError("disaster restore target overlaps protected data")
    protected_native = tuple(extra_protected_native_paths)
    if repository.native_final_path is not None:
        protected_native = (repository.native_final_path, *protected_native)
    if target_native is None or any(
        _native_paths_overlap(target_native, protected)
        for protected in protected_native
    ):
        raise ValueError("disaster restore target overlaps protected data")
    if target_identity is None:
        raise ValueError("disaster restore target native identity is unavailable")
    return _DisasterTarget(candidate, target_identity, target_native)


def _require_same_target(target_lock: object, expected: _DisasterTarget) -> None:
    if (
        not _same_native_identity(target_lock.identity, expected.identity)
        or target_lock.native_final_path != expected.native_final_path
    ):
        raise SnapshotIntegrityError("disaster restore target identity changed")
    target_lock.recheck()


def _recheck_repository(repository: _Repository) -> None:
    if repository.path is None:
        return
    with lock_path(
        repository.path,
        label="disaster restore repository",
        directory=True,
        allow_write_share=True,
    ) as repository_lock:
        if (
            not _same_native_identity(repository_lock.identity, repository.identity)
            or repository_lock.native_final_path != repository.native_final_path
        ):
            raise SnapshotIntegrityError("disaster restore repository identity changed")
        repository_lock.recheck()


@contextmanager
def _readonly_repository_guard(repository: _Repository) -> Iterator[None]:
    if repository.path is None:
        yield
        return
    with lock_path(
        repository.path,
        label="disaster restore repository root",
        directory=True,
        allow_write_share=True,
    ) as repository_lock, lock_path(
        repository.path / "config",
        label="disaster restore repository configuration",
        directory=False,
        allow_write_share=False,
        read_content=True,
    ) as config_lock:
        _recheck_repository(repository)
        repository_lock.recheck()
        config_lock.recheck()
        yield
        config_lock.recheck()
        repository_lock.recheck()
        _recheck_repository(repository)


def _lexical_local_repository_path(value: str | Path) -> Path | None:
    """Return a local absolute path without touching an unselected endpoint."""
    if type(value) is str and value.startswith("rest:https://"):
        # Remote validation is purely lexical and performs no network I/O.
        _approved_repository_endpoint(value)
        return None
    return strict_local_absolute_path(value)


def strict_local_absolute_path(value: str | Path) -> Path:
    """Validate a canonical Windows drive-rooted path without filesystem I/O."""
    if isinstance(value, Path):
        raw = str(value)
    elif type(value) is str:
        raw = value
    else:
        raise ValueError("a canonical local absolute path is required")
    components = re.split(r"[\\/]", raw)
    if (
        not 1 <= len(raw) <= 2048
        or raw != raw.strip()
        or any(unicodedata.category(character).startswith("C") for character in raw)
        or re.match(r"^[A-Za-z]:[\\/]", raw) is None
        or ":" in raw[2:]
        or any(part in {".", ".."} for part in components)
        or any(
            part.endswith((".", " "))
            for part in components[1:]
            if part
        )
    ):
        raise ValueError("a canonical local absolute path is required")
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise ValueError("a canonical local absolute path is required")
    return candidate


def _drive_type(drive: str) -> int:
    function = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
    function.argtypes = [ctypes.c_wchar_p]
    function.restype = ctypes.c_uint
    return int(function(drive + "\\"))


def _drive_target(drive: str) -> str:
    function = ctypes.WinDLL("kernel32", use_last_error=True).QueryDosDeviceW
    function.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
    function.restype = ctypes.c_uint
    buffer = ctypes.create_unicode_buffer(32768)
    if not function(drive, buffer, len(buffer)):
        raise ValueError("drive mapping is unavailable")
    return buffer.value


def validate_direct_mounted_local_directory(value: str | Path) -> Path:
    """Require an existing ordinary directory on a direct local volume."""
    if os.name != "nt":
        raise ValueError("native Windows path validation is required")
    lexical = strict_local_absolute_path(value)
    drive = str(lexical)[:2].upper()
    if (
        _drive_type(drive) not in {2, 3}
        or re.fullmatch(
            r"\\Device\\HarddiskVolume[0-9]+",
            _drive_target(drive),
            re.IGNORECASE,
        )
        is None
    ):
        raise ValueError(
            "a directly mounted local fixed or removable volume is required"
        )
    return validate_root(lexical)


def _failed_result(
    root: Path, repository_check_ok: bool, restic_ok: bool
) -> DisasterRestoreResult:
    return DisasterRestoreResult(
        root,
        repository_check_ok,
        restic_ok,
        RestoreVerificationReport(
            False,
            False,
            False,
            False,
            ("disaster restore did not pass verification",),
        ),
    )
