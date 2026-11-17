"""Fail-closed restic orchestration for independent repositories A and B."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
from typing import Iterator, Protocol
from urllib.parse import urlsplit
import uuid

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.backup.sqlite_snapshot import (
    DATABASE_RELATIVE_PATH,
    PathIdentity,
    SnapshotEntryIdentity,
    SnapshotIntegrityError,
    SnapshotResult,
    _existing_absolute_directory,
    _is_same_or_within,
    _validate_regular_file,
    create_staging_snapshot,
    create_owned_child,
    delete_owned_child,
    lock_path,
)
from finance_receipts.backup.verify import (
    RestoreVerificationReport,
    verify_restored_truth,
)
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.models import AuditEvent, BackupRun
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.security.credentials import (
    CredentialReader,
    RESTIC_REPO_A_PASSWORD_ACCOUNT,
    RESTIC_REPO_B_PASSWORD_ACCOUNT,
)


RESTIC_VERSION = "0.19.1"
RESTIC_ARCHIVE_SHA256 = (
    "da948ad707ed690426473aaba2046cd61f8f90f6f0e7dab6be0d5796531de67d"
)
RESTIC_EXECUTABLE_SHA256 = (
    "b0dd1fd21eea5d8fe1325f55f7118213c21f36de8a261e04c0624a5ab9fd7830"
)
PROJECT_ROOT = Path(__file__).resolve().parents[4]
PROJECT_RESTIC_EXECUTABLE = (
    PROJECT_ROOT / ".runtime" / "tools" / "restic" / RESTIC_VERSION / "restic.exe"
)
MAX_RESTIC_STDOUT_BYTES = 1024 * 1024
MAX_RESTIC_STDERR_BYTES = 128 * 1024
MAX_RESTIC_JSON_LINES = 8192
BACKUP_TIMEOUT_SECONDS = 60 * 60
CHECK_TIMEOUT_SECONDS = 4 * 60 * 60
RESTORE_TIMEOUT_SECONDS = 4 * 60 * 60
_SNAPSHOT_ID = re.compile(r"[0-9a-f]{64}\Z")
_REMOTE_REPOSITORY = re.compile(
    r"rest:https://(?P<host>[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?)(?P<port>:[0-9]{1,5})?(?P<path>/[A-Za-z0-9._~/-]+)\Z"
)
_PASSWORD_ACCOUNTS = {
    "A": RESTIC_REPO_A_PASSWORD_ACCOUNT,
    "B": RESTIC_REPO_B_PASSWORD_ACCOUNT,
}
_STAGING_CREATE_HOOK = lambda _path, _lock: None


class Runner(Protocol):
    def run(
        self,
        args: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: Path | None = None,
        timeout_seconds: float,
    ) -> object: ...


@dataclass(frozen=True)
class BackupResult:
    run_id: str
    repository_id: str
    snapshot_id: str | None
    verification_status: str
    staging_root: Path | None
    error: str | None = None


@dataclass(frozen=True)
class RestoreResult:
    root: Path
    restic_ok: bool
    report: RestoreVerificationReport


@dataclass(frozen=True)
class ResticProcessResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    output_truncated: bool = False
    teardown_errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Repository:
    kind: str
    value: str
    normalized: str
    path: Path | None
    identity: PathIdentity | None
    native_final_path: str | None


@dataclass(frozen=True)
class _Outcome:
    status: str
    snapshot_id: str | None
    error: str | None


@dataclass(frozen=True)
class _ValidatedRestoreTarget:
    path: Path
    identity: PathIdentity
    native_final_path: str


class _BoundedPipe:
    def __init__(self, stream: object, limit: int) -> None:
        self.stream = stream
        self.limit = limit
        self.content = bytearray()
        self.truncated = False
        self.error: BaseException | None = None

    def read(self) -> None:
        try:
            while True:
                chunk = self.stream.read(65536)
                if not chunk:
                    break
                remaining = self.limit - len(self.content)
                if remaining > 0:
                    self.content.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    self.truncated = True
        except BaseException as exc:  # pragma: no cover - defensive pipe failure
            self.error = exc


class SubprocessResticRunner:
    """Run only the reviewed project-local binary with bounded pipe draining."""

    def __init__(self, executable: Path | None = None) -> None:
        candidate = PROJECT_RESTIC_EXECUTABLE if executable is None else Path(executable)
        expected = Path(os.path.abspath(PROJECT_RESTIC_EXECUTABLE))
        if not candidate.is_absolute() or Path(os.path.abspath(candidate)) != expected:
            raise ValueError("only the pinned project restic executable without links is allowed")
        self.executable = expected
        self._identity = self._validate_executable()

    def _validate_executable(self) -> PathIdentity:
        parent = _existing_absolute_directory(
            self.executable.parent, "restic executable parent"
        )
        expected_parent = Path(os.path.abspath(PROJECT_RESTIC_EXECUTABLE.parent))
        if parent != expected_parent:
            raise SnapshotIntegrityError("restic executable parent is not trusted")
        _validate_regular_file(parent, self.executable, label="restic executable")
        with lock_path(
            self.executable,
            label="restic executable",
            directory=False,
            allow_write_share=False,
            read_content=True,
        ) as executable_lock:
            digest = _hash_locked_file(executable_lock)
            executable_lock.recheck()
            if digest != RESTIC_EXECUTABLE_SHA256:
                raise SnapshotIntegrityError("restic executable hash is not trusted")
            assert executable_lock.identity is not None
            return executable_lock.identity

    @contextmanager
    def operation_lock(self) -> Iterator[object]:
        """Keep the reviewed runtime identity locked for a complete service operation."""

        with lock_path(
            self.executable,
            label="restic operation executable",
            directory=False,
            allow_write_share=False,
            read_content=True,
        ) as executable_lock:
            if not _same_native_identity(executable_lock.identity, self._identity):
                raise SnapshotIntegrityError("restic executable identity is not trusted")
            if _hash_locked_file(executable_lock) != RESTIC_EXECUTABLE_SHA256:
                raise SnapshotIntegrityError("restic executable hash is not trusted")
            executable_lock.recheck()
            yield executable_lock
            executable_lock.recheck()

    def run(
        self,
        args: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: Path | None = None,
        timeout_seconds: float,
    ) -> ResticProcessResult:
        frozen = tuple(args)
        if not frozen or any(type(item) is not str or not item for item in frozen):
            raise ValueError("restic arguments must be non-empty strings")
        if any(item == "--repo" or item.startswith("--repo=") for item in frozen):
            raise ValueError("restic repository must not be placed in argv")
        if type(timeout_seconds) not in {int, float} or not (0 < timeout_seconds <= 86400):
            raise ValueError("restic timeout is invalid")
        child_env = _minimal_child_environment(env)
        if not _same_native_identity(self._validate_executable(), self._identity):
            raise SnapshotIntegrityError("restic executable identity is not trusted")
        cwd_path = None
        cwd_lock = None
        if cwd is not None:
            cwd_path = _existing_absolute_directory(cwd, "restic working directory")
            cwd_lock = lock_path(
                cwd_path,
                label="restic working directory",
                directory=True,
                allow_write_share=True,
            )
            cwd_lock.__enter__()
        try:
            with lock_path(
                self.executable,
                label="restic executable",
                directory=False,
                allow_write_share=False,
                read_content=True,
            ) as executable_lock:
                if not _same_native_identity(executable_lock.identity, self._identity):
                    raise SnapshotIntegrityError("restic executable identity is not trusted")
                if _hash_locked_file(executable_lock) != RESTIC_EXECUTABLE_SHA256:
                    raise SnapshotIntegrityError("restic executable hash is not trusted")
                executable_lock.recheck()
                if cwd_lock is not None:
                    cwd_lock.recheck()
                process: object | None = None
                stdout_pipe: _BoundedPipe | None = None
                stderr_pipe: _BoundedPipe | None = None
                threads: list[threading.Thread] = []
                started_threads: list[threading.Thread] = []
                teardown_errors: list[str] = []
                returncode = -1
                timed_out = False
                process_failed = False
                try:
                    process = subprocess.Popen(
                        [str(self.executable), "--no-cache", *frozen],
                        shell=False,
                        cwd=str(cwd_path) if cwd_path is not None else None,
                        env=child_env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                    )
                    if process.stdout is None or process.stderr is None:
                        raise RuntimeError("restic pipes were not created")
                    stdout_pipe = _BoundedPipe(
                        process.stdout, MAX_RESTIC_STDOUT_BYTES
                    )
                    stderr_pipe = _BoundedPipe(
                        process.stderr, MAX_RESTIC_STDERR_BYTES
                    )
                    threads = [
                        threading.Thread(target=stdout_pipe.read, daemon=True),
                        threading.Thread(target=stderr_pipe.read, daemon=True),
                    ]
                    for thread in threads:
                        try:
                            thread.start()
                            started_threads.append(thread)
                        except BaseException:
                            process_failed = True
                            teardown_errors.append("output reader start failed")
                            break
                    if not process_failed:
                        try:
                            returncode = int(process.wait(timeout=float(timeout_seconds)))
                        except subprocess.TimeoutExpired:
                            timed_out = True
                            process_failed = True
                        except BaseException:
                            process_failed = True
                            teardown_errors.append("process wait failed")
                except BaseException:
                    process_failed = True
                    teardown_errors.append("process setup failed")
                finally:
                    if process is not None and process_failed:
                        terminated = False
                        try:
                            process.terminate()
                            terminated = True
                        except BaseException:
                            teardown_errors.append("process terminate failed")
                        if terminated:
                            try:
                                returncode = int(process.wait(timeout=5))
                            except BaseException:
                                teardown_errors.append("process terminate wait failed")
                                terminated = False
                        if not terminated:
                            try:
                                process.kill()
                            except BaseException:
                                teardown_errors.append("process kill failed")
                            try:
                                returncode = int(process.wait(timeout=5))
                            except BaseException:
                                teardown_errors.append("process reap failed")
                    for thread in started_threads:
                        try:
                            thread.join(timeout=10)
                            if thread.is_alive():
                                teardown_errors.append("output reader did not stop")
                                process_failed = True
                        except BaseException:
                            teardown_errors.append("output reader join failed")
                            process_failed = True
                    for stream in (
                        getattr(process, "stdout", None),
                        getattr(process, "stderr", None),
                    ):
                        if stream is not None:
                            try:
                                stream.close()
                            except BaseException:
                                teardown_errors.append("pipe close failed")
                                process_failed = True
                if stdout_pipe is not None and stdout_pipe.error is not None:
                    teardown_errors.append("stdout read failed")
                    process_failed = True
                if stderr_pipe is not None and stderr_pipe.error is not None:
                    teardown_errors.append("stderr read failed")
                    process_failed = True
                executable_lock.recheck()
                if not _same_native_identity(executable_lock.identity, self._identity):
                    raise SnapshotIntegrityError("restic executable identity changed during use")
                if _hash_locked_file(executable_lock) != RESTIC_EXECUTABLE_SHA256:
                    raise SnapshotIntegrityError("restic executable changed during use")
                if cwd_lock is not None:
                    cwd_lock.recheck()
                return ResticProcessResult(
                    returncode=-1 if process_failed and returncode == 0 else int(returncode),
                    stdout=(
                        bytes(stdout_pipe.content).decode("utf-8", errors="replace")
                        if stdout_pipe is not None
                        else ""
                    ),
                    stderr=(
                        bytes(stderr_pipe.content).decode("utf-8", errors="replace")
                        if stderr_pipe is not None
                        else ""
                    ),
                    timed_out=timed_out,
                    output_truncated=(
                        bool(stdout_pipe and stdout_pipe.truncated)
                        or bool(stderr_pipe and stderr_pipe.truncated)
                    ),
                    teardown_errors=tuple(teardown_errors),
                )
        finally:
            if cwd_lock is not None:
                cwd_lock.close()


class BackupService:
    def __init__(
        self,
        *,
        data_root: Path,
        repositories: Mapping[str, str | Path],
        credentials: CredentialReader,
        runner: Runner,
        staging_parent: Path,
    ) -> None:
        self.data_root = _existing_absolute_directory(data_root, "data root")
        self.staging_parent = _existing_absolute_directory(
            staging_parent, "staging parent"
        )
        if set(repositories) != {"A", "B"}:
            raise ValueError("repositories must contain exactly A and B")
        endpoints = {
            repository_id: _approved_repository_endpoint(repository)
            for repository_id, repository in repositories.items()
        }
        with ExitStack() as protected_locks:
            live_lock = protected_locks.enter_context(
                lock_path(
                    self.data_root,
                    label="data root",
                    directory=True,
                    allow_write_share=True,
                )
            )
            staging_lock = protected_locks.enter_context(
                lock_path(
                    self.staging_parent,
                    label="staging parent",
                    directory=True,
                    allow_write_share=True,
                )
            )
            for endpoint in endpoints.values():
                if endpoint.path is None:
                    continue
                endpoint_lock = protected_locks.enter_context(
                    lock_path(
                        endpoint.path,
                        label="local repository",
                        directory=True,
                        allow_write_share=True,
                    )
                )
                if (
                    not _same_native_identity(endpoint_lock.identity, endpoint.identity)
                    or endpoint_lock.native_final_path != endpoint.native_final_path
                ):
                    raise ValueError("local repository identity changed during validation")
            assert live_lock.identity is not None
            assert staging_lock.identity is not None
            assert live_lock.native_final_path is not None
            assert staging_lock.native_final_path is not None
            self._data_root_identity = live_lock.identity
            self._data_root_native = live_lock.native_final_path
            self._staging_parent_identity = staging_lock.identity
            self._staging_parent_native = staging_lock.native_final_path
            _validate_repository_set(
                endpoints,
                live_root=self.data_root,
                staging_parent=self.staging_parent,
                live_native=self._data_root_native,
                staging_native=self._staging_parent_native,
            )
        self._repositories = endpoints
        self.repository_kinds = {
            repository_id: endpoint.kind
            for repository_id, endpoint in endpoints.items()
        }
        self.credentials = credentials
        self.runner = runner
        self.engine: Engine = create_engine_for_root(self.data_root)
        self.audit = AuditStore(self.engine)
        self._owned_runs: dict[str, str] = {}

    def backup(self, repository_id: str) -> BackupResult:
        with self._protected_operation_locks() as staging_parent_lock:
            return self._backup_locked(repository_id, staging_parent_lock)

    def _backup_locked(self, repository_id: str, staging_parent_lock: object) -> BackupResult:
        endpoint = self._repository(repository_id)
        run_id = str(uuid.uuid4())
        if not self._start_owned_run(run_id, repository_id):
            return BackupResult(
                run_id,
                repository_id,
                None,
                "STATE_FAILED",
                None,
                "backup run was not durably started",
            )
        staging = self.staging_parent / f"snapshot-{run_id}"
        outcome = _Outcome("SNAPSHOT_FAILED", None, "snapshot creation failed")
        staging_identity: PathIdentity | None = None
        staging_native: str | None = None
        cleanup_entries: tuple[SnapshotEntryIdentity, ...] = ()
        snapshot: SnapshotResult | None = None
        staging_lock = None
        cleanup_ok = True
        try:
            staging_lock = create_owned_child(
                staging_parent_lock,
                staging,
                label="backup staging root",
                directory=True,
                delete_access=False,
            )
            staging_identity = staging_lock.identity
            staging_native = staging_lock.native_final_path
            _STAGING_CREATE_HOOK(staging, staging_lock)
            snapshot = create_staging_snapshot(
                self.data_root,
                staging,
                staging_ownership_lock=staging_lock,
            )
            self._validate_staging_operation(staging_lock)
            cleanup_entries = snapshot.cleanup_entries
            staging_lock.recheck()
            outcome = self._attempt(repository_id, endpoint, staging, staging_lock)
        except BaseException:
            outcome = _Outcome("SNAPSHOT_FAILED", None, "snapshot creation failed")
        finally:
            if staging_identity is not None or os.path.lexists(staging):
                cleanup_ok = _cleanup_owned_staging(
                    staging,
                    staging_identity,
                    staging_native,
                    cleanup_entries,
                    snapshot,
                    staging_parent_lock,
                    staging_lock,
                )
        if not cleanup_ok:
            outcome = _Outcome("CLEANUP_FAILED", outcome.snapshot_id, "staging cleanup failed")
        outcome = self._finalize_owned_run(run_id, outcome)
        return BackupResult(
            run_id,
            repository_id,
            outcome.snapshot_id,
            outcome.status,
            None if cleanup_ok else staging,
            outcome.error,
        )

    def backup_all(self) -> dict[str, BackupResult]:
        with self._protected_operation_locks() as staging_parent_lock:
            return self._backup_all_locked(staging_parent_lock)

    def _backup_all_locked(self, staging_parent_lock: object) -> dict[str, BackupResult]:
        repository_ids = ("A", "B")
        run_ids = {repository_id: str(uuid.uuid4()) for repository_id in repository_ids}
        active = {
            repository_id
            for repository_id in repository_ids
            if self._start_owned_run(run_ids[repository_id], repository_id)
        }
        operation_id = str(uuid.uuid4())
        staging = self.staging_parent / f"snapshot-{operation_id}"
        outcomes = {
            repository_id: (
                _Outcome("SNAPSHOT_FAILED", None, "snapshot creation failed")
                if repository_id in active
                else _Outcome(
                    "STATE_FAILED", None, "backup run was not durably started"
                )
            )
            for repository_id in repository_ids
        }
        staging_identity: PathIdentity | None = None
        staging_native: str | None = None
        cleanup_entries: tuple[SnapshotEntryIdentity, ...] = ()
        snapshot: SnapshotResult | None = None
        staging_lock = None
        cleanup_ok = True
        try:
            if not active:
                raise SnapshotIntegrityError("no durable backup run was started")
            staging_lock = create_owned_child(
                staging_parent_lock,
                staging,
                label="dual backup staging root",
                directory=True,
                delete_access=False,
            )
            staging_identity = staging_lock.identity
            staging_native = staging_lock.native_final_path
            _STAGING_CREATE_HOOK(staging, staging_lock)
            snapshot = create_staging_snapshot(
                self.data_root,
                staging,
                staging_ownership_lock=staging_lock,
            )
            self._validate_staging_operation(staging_lock)
            cleanup_entries = snapshot.cleanup_entries
            staging_lock.recheck()
            for repository_id in repository_ids:
                if repository_id not in active:
                    continue
                try:
                    outcomes[repository_id] = self._attempt(
                        repository_id,
                        self._repositories[repository_id],
                        staging,
                        staging_lock,
                    )
                except BaseException:
                    outcomes[repository_id] = _Outcome(
                        "BACKUP_FAILED", None, "restic backup failed"
                    )
        except BaseException:
            pass
        finally:
            if staging_identity is not None or os.path.lexists(staging):
                cleanup_ok = _cleanup_owned_staging(
                    staging,
                    staging_identity,
                    staging_native,
                    cleanup_entries,
                    snapshot,
                    staging_parent_lock,
                    staging_lock,
                )

        results: dict[str, BackupResult] = {}
        for repository_id in repository_ids:
            outcome = outcomes[repository_id]
            if not cleanup_ok and repository_id in active:
                outcome = _Outcome(
                    "CLEANUP_FAILED", outcome.snapshot_id, "staging cleanup failed"
                )
            if repository_id in active:
                outcome = self._finalize_owned_run(run_ids[repository_id], outcome)
            results[repository_id] = BackupResult(
                run_ids[repository_id],
                repository_id,
                outcome.snapshot_id,
                outcome.status,
                None if cleanup_ok else staging,
                outcome.error,
            )
        return results

    def restore(
        self, repository_id: str, snapshot_id: str | None, target: Path
    ) -> RestoreResult:
        with self._protected_operation_locks():
            return self._restore_locked(repository_id, snapshot_id, target)

    def _restore_locked(
        self, repository_id: str, snapshot_id: str | None, target: Path
    ) -> RestoreResult:
        endpoint = self._repository(repository_id)
        validated_target = _validated_restore_target(
            target,
            self.data_root,
            self.staging_parent,
            tuple(repository.path for repository in self._repositories.values() if repository.path),
            protected_native_paths=(
                self._data_root_native,
                self._staging_parent_native,
                *(
                    repository.native_final_path
                    for repository in self._repositories.values()
                    if repository.native_final_path is not None
                ),
            ),
        )
        restore_root = validated_target.path
        canonical_snapshot = _canonical_snapshot_id(snapshot_id)
        self._require_verified_snapshot(repository_id, canonical_snapshot)
        try:
            with lock_path(
                self.data_root,
                label="restore protected live root",
                directory=True,
                allow_write_share=True,
            ) as live_lock, lock_path(
                self.staging_parent,
                label="restore protected staging parent",
                directory=True,
                allow_write_share=True,
            ) as staging_parent_lock, self._repository_operation_lock(endpoint), lock_path(
                restore_root,
                label="restore target",
                directory=True,
                allow_write_share=True,
            ) as target_lock:
                if (
                    not _same_native_identity(live_lock.identity, self._data_root_identity)
                    or live_lock.native_final_path != self._data_root_native
                    or not _same_native_identity(
                        staging_parent_lock.identity, self._staging_parent_identity
                    )
                    or staging_parent_lock.native_final_path
                    != self._staging_parent_native
                ):
                    raise SnapshotIntegrityError("protected root identity changed")
                if (
                    not _same_native_identity(target_lock.identity, validated_target.identity)
                    or target_lock.native_final_path
                    != validated_target.native_final_path
                ):
                    raise SnapshotIntegrityError("restore target identity changed")
                live_lock.recheck()
                staging_parent_lock.recheck()
                target_lock.recheck()
                if any(restore_root.iterdir()):
                    raise SnapshotIntegrityError("restore target is no longer empty")
                sentinel = restore_root / f".finance-restore-lock-{uuid.uuid4()}"
                sentinel_lock = create_owned_child(
                    target_lock,
                    sentinel,
                    label="restore target anchor",
                    directory=False,
                    read_content=True,
                    delete_access=True,
                )
                try:
                    self._recheck_repository(endpoint)
                    password = self.credentials.get_secret(_PASSWORD_ACCOUNTS[repository_id])
                    target_lock.recheck()
                    live_lock.recheck()
                    staging_parent_lock.recheck()
                    if set(restore_root.iterdir()) != {sentinel}:
                        raise ValueError(
                            "restore target must remain an existing absolute new empty directory"
                        )
                    self._recheck_repository(endpoint)
                    completed = self.runner.run(
                        ("restore", canonical_snapshot, "--target", str(restore_root)),
                        env={
                            "RESTIC_PASSWORD": password,
                            "RESTIC_REPOSITORY": endpoint.value,
                        },
                        cwd=None,
                        timeout_seconds=RESTORE_TIMEOUT_SECONDS,
                    )
                    target_lock.recheck()
                    live_lock.recheck()
                    staging_parent_lock.recheck()
                    self._recheck_repository(endpoint)
                    if not _process_succeeded(completed):
                        raise RuntimeError("restic restore failed")
                except BaseException:
                    raise
                finally:
                    target_lock.recheck()
                    if os.path.lexists(sentinel) and not sentinel_lock.delete_owned():
                        raise SnapshotIntegrityError("restore target anchor cleanup failed")
                    sentinel_lock.close()
                report = verify_restored_truth(restore_root)
                target_lock.recheck()
                return RestoreResult(restore_root, True, report)
        except ValueError:
            raise
        except BaseException:
            return RestoreResult(
                restore_root,
                False,
                RestoreVerificationReport(
                    False, False, False, False, ("restic restore failed",)
                ),
            )

    @contextmanager
    def _protected_operation_locks(self) -> Iterator[object]:
        with ExitStack() as locks:
            repository_locks: list[object] = []
            live_lock = locks.enter_context(
                lock_path(
                    self.data_root,
                    label="operation protected live root",
                    directory=True,
                    allow_write_share=True,
                )
            )
            staging_lock = locks.enter_context(
                lock_path(
                    self.staging_parent,
                    label="operation protected staging parent",
                    directory=True,
                    allow_write_share=True,
                )
            )
            if (
                not _same_native_identity(live_lock.identity, self._data_root_identity)
                or live_lock.native_final_path != self._data_root_native
                or not _same_native_identity(
                    staging_lock.identity, self._staging_parent_identity
                )
                or staging_lock.native_final_path != self._staging_parent_native
            ):
                raise SnapshotIntegrityError("protected root identity changed")
            for endpoint in self._repositories.values():
                if endpoint.path is None:
                    continue
                repository_lock = locks.enter_context(
                    lock_path(
                        endpoint.path,
                        label="operation protected local repository",
                        directory=True,
                        allow_write_share=True,
                    )
                )
                if (
                    not _same_native_identity(repository_lock.identity, endpoint.identity)
                    or repository_lock.native_final_path != endpoint.native_final_path
                ):
                    raise SnapshotIntegrityError("local repository identity changed")
                repository_locks.append(repository_lock)
            runtime_lock = getattr(self.runner, "operation_lock", None)
            if callable(runtime_lock):
                locks.enter_context(runtime_lock())
            live_lock.recheck()
            staging_lock.recheck()
            for repository_lock in repository_locks:
                repository_lock.recheck()
            yield staging_lock
            live_lock.recheck()
            staging_lock.recheck()
            for repository_lock in repository_locks:
                repository_lock.recheck()

    def _attempt(
        self,
        repository_id: str,
        endpoint: _Repository,
        staging: Path,
        staging_lock: object,
    ) -> _Outcome:
        try:
            with self._repository_operation_lock(endpoint):
                return self._attempt_locked(
                    repository_id, endpoint, staging, staging_lock
                )
        except BaseException:
            return _Outcome("BACKUP_FAILED", None, "restic backup failed")

    def _attempt_locked(
        self,
        repository_id: str,
        endpoint: _Repository,
        staging: Path,
        staging_lock: object,
    ) -> _Outcome:
        try:
            staging_lock.recheck()
            self._recheck_repository(endpoint)
            password = self.credentials.get_secret(_PASSWORD_ACCOUNTS[repository_id])
            staging_lock.recheck()
            self._recheck_repository(endpoint)
        except BaseException:
            return _Outcome("CREDENTIAL_FAILED", None, "credential access failed")
        child_env = {
            "RESTIC_PASSWORD": password,
            "RESTIC_REPOSITORY": endpoint.value,
        }
        try:
            backup = self.runner.run(
                ("backup", ".", "--json"),
                env=child_env,
                cwd=staging,
                timeout_seconds=BACKUP_TIMEOUT_SECONDS,
            )
            staging_lock.recheck()
            self._recheck_repository(endpoint)
        except BaseException:
            return _Outcome("BACKUP_FAILED", None, "restic backup failed")
        process_error = _process_error(backup)
        if process_error is not None:
            return _Outcome("BACKUP_FAILED", None, process_error)
        try:
            snapshot_id = _snapshot_id_from_output(getattr(backup, "stdout", ""))
        except ValueError:
            return _Outcome("BACKUP_FAILED", None, "backup output is invalid")
        try:
            check = self.runner.run(
                ("check", "--read-data-subset=100%"),
                env=child_env,
                cwd=None,
                timeout_seconds=CHECK_TIMEOUT_SECONDS,
            )
            staging_lock.recheck()
            self._recheck_repository(endpoint)
        except BaseException:
            return _Outcome("CHECK_FAILED", snapshot_id, "repository check failed")
        process_error = _process_error(check)
        if process_error is not None:
            return _Outcome("CHECK_FAILED", snapshot_id, process_error)
        return _Outcome("VERIFIED", snapshot_id, None)

    def _repository(self, repository_id: str) -> _Repository:
        if repository_id not in {"A", "B"} or type(repository_id) is not str:
            raise ValueError("repository id must be A or B")
        return self._repositories[repository_id]

    def _validate_staging_operation(self, staging_lock: object) -> None:
        native_path = staging_lock.native_final_path
        if native_path is None or not _native_paths_overlap(
            native_path, self._staging_parent_native
        ):
            raise SnapshotIntegrityError("staging operation escaped its parent")
        if _native_paths_overlap(native_path, self._data_root_native):
            raise SnapshotIntegrityError("staging operation overlaps live data")
        for repository in self._repositories.values():
            if repository.native_final_path is not None and _native_paths_overlap(
                native_path, repository.native_final_path
            ):
                raise SnapshotIntegrityError("staging operation overlaps a repository")
        staging_lock.recheck()

    def _recheck_repository(self, repository: _Repository) -> None:
        if repository.path is None:
            return
        with lock_path(
            repository.path,
            label="local repository",
            directory=True,
            allow_write_share=True,
        ) as repository_lock:
            if (
                not _same_native_identity(repository_lock.identity, repository.identity)
                or repository_lock.native_final_path != repository.native_final_path
            ):
                raise SnapshotIntegrityError("local repository identity changed")
            repository_lock.recheck()

    @contextmanager
    def _repository_operation_lock(
        self, repository: _Repository
    ) -> Iterator[None]:
        if repository.path is None:
            yield
            return
        with lock_path(
            repository.path,
            label="local repository operation root",
            directory=True,
            allow_write_share=True,
        ) as repository_lock:
            self._recheck_repository(repository)
            configured_anchor = repository.path / "config"
            owned_anchor = not os.path.lexists(configured_anchor)
            anchor = (
                repository.path / f".finance-repository-lock-{uuid.uuid4()}"
                if owned_anchor
                else configured_anchor
            )
            if owned_anchor:
                anchor_lock = create_owned_child(
                    repository_lock,
                    anchor,
                    label="local repository anchor",
                    directory=False,
                    read_content=True,
                    delete_access=True,
                )
            else:
                anchor_lock = lock_path(
                    anchor,
                    label="local repository anchor",
                    directory=False,
                    allow_write_share=False,
                    read_content=True,
                )
                anchor_lock.__enter__()
            try:
                self._recheck_repository(repository)
                anchor_lock.recheck()
                yield
                anchor_lock.recheck()
                self._recheck_repository(repository)
            finally:
                if owned_anchor:
                    self._recheck_repository(repository)
                    if os.path.lexists(anchor) and not anchor_lock.delete_owned():
                        raise SnapshotIntegrityError("repository anchor cleanup failed")
                anchor_lock.close()

    def _insert_run(self, run_id: str, repository_id: str) -> None:
        with Session(self.engine, expire_on_commit=False) as session:
            begin_immediate(session)
            session.add(
                BackupRun(
                    id=run_id,
                    repository_id=repository_id,
                    snapshot_id=None,
                    started_at=datetime.now(timezone.utc),
                    finished_at=None,
                    verification_status="RUNNING",
                )
            )
            self._append_audit(
                session,
                run_id,
                action="backup_attempt",
                result="started",
                repository_id=repository_id,
            )
            session.commit()

    def _start_owned_run(self, run_id: str, repository_id: str) -> bool:
        try:
            self._insert_run(run_id, repository_id)
        except BaseException:
            if not self._run_truth_matches(
                run_id,
                repository_id,
                status="RUNNING",
                snapshot_id=None,
                required_audit=("backup_attempt", "started"),
            ):
                return False
        self._owned_runs[run_id] = repository_id
        return True

    def _finish_run(self, run_id: str, outcome: _Outcome) -> None:
        expected_repository = self._owned_runs.get(run_id)
        if expected_repository is None:
            raise RuntimeError("backup run is not owned by this service instance")
        with Session(self.engine, expire_on_commit=False) as session:
            begin_immediate(session)
            row = session.get(BackupRun, run_id)
            if (
                row is None
                or row.repository_id != expected_repository
                or row.verification_status != "RUNNING"
            ):
                raise RuntimeError("backup run is not an active attempt")
            row.snapshot_id = outcome.snapshot_id
            row.finished_at = datetime.now(timezone.utc)
            row.verification_status = outcome.status
            self._append_audit(
                session,
                run_id,
                action="backup_outcome",
                result=outcome.status.lower(),
                repository_id=row.repository_id,
            )
            session.commit()

    def _finalize_owned_run(self, run_id: str, outcome: _Outcome) -> _Outcome:
        repository_id = self._owned_runs.get(run_id)
        if repository_id is None:
            return _Outcome("STATE_UNKNOWN", outcome.snapshot_id, "backup state is unknown")
        try:
            self._finish_run(run_id, outcome)
            return outcome
        except BaseException:
            if self._run_truth_matches(
                run_id,
                repository_id,
                status=outcome.status,
                snapshot_id=outcome.snapshot_id,
                required_audit=("backup_outcome", outcome.status.lower()),
            ):
                return outcome
            return _Outcome("STATE_UNKNOWN", outcome.snapshot_id, "backup state is unknown")
        finally:
            self._owned_runs.pop(run_id, None)

    def _run_truth_matches(
        self,
        run_id: str,
        repository_id: str,
        *,
        status: str,
        snapshot_id: str | None,
        required_audit: tuple[str, str],
    ) -> bool:
        try:
            if not self.audit.verify().ok:
                return False
            with Session(self.engine) as session:
                row = session.get(BackupRun, run_id)
                if (
                    row is None
                    or row.repository_id != repository_id
                    or row.verification_status != status
                    or row.snapshot_id != snapshot_id
                ):
                    return False
                event = session.scalar(
                    select(AuditEvent.id).where(
                        AuditEvent.object_type == "backup_run",
                        AuditEvent.object_id == run_id,
                        AuditEvent.action == required_audit[0],
                        AuditEvent.result == required_audit[1],
                        AuditEvent.correlation_id == run_id,
                    )
                )
                return event is not None
        except BaseException:
            return False

    def recovery_required_runs(self, repository_id: str | None = None) -> tuple[str, ...]:
        if repository_id is not None and repository_id not in {"A", "B"}:
            raise ValueError("repository id must be A or B")
        with Session(self.engine) as session:
            statement = select(BackupRun.id).where(
                BackupRun.verification_status == "RUNNING"
            )
            if repository_id is not None:
                statement = statement.where(BackupRun.repository_id == repository_id)
            rows = session.scalars(statement.order_by(BackupRun.started_at, BackupRun.id)).all()
        owned = set(self._owned_runs)
        return tuple(run_id for run_id in rows if run_id not in owned)

    def _append_audit(
        self,
        session: Session,
        run_id: str,
        *,
        action: str,
        result: str,
        repository_id: str,
    ) -> None:
        self.audit.append(
            actor_type="system",
            actor_id="backup-service",
            action=action,
            object_type="backup_run",
            object_id=run_id,
            before_version=None,
            after_version=None,
            result=result,
            correlation_id=run_id,
            session=session,
        )

    def _require_verified_snapshot(self, repository_id: str, snapshot_id: str) -> None:
        with Session(self.engine) as session:
            row = session.scalar(
                select(BackupRun.id).where(
                    BackupRun.repository_id == repository_id,
                    BackupRun.snapshot_id == snapshot_id,
                    BackupRun.verification_status == "VERIFIED",
                )
            )
        if row is None:
            raise ValueError("snapshot is not a verified backup for this repository")


def _hash_locked_file(file_lock: object) -> str:
    hasher = sha256()
    with Path(file_lock.path).open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    file_lock.recheck()
    return hasher.hexdigest()


def _approved_repository_endpoint(value: str | Path) -> _Repository:
    if isinstance(value, Path) or (type(value) is str and Path(value).is_absolute()):
        path = Path(value)
        try:
            absolute = _existing_absolute_directory(path, "local repository")
            with lock_path(
                absolute,
                label="local repository",
                directory=True,
                allow_write_share=True,
            ) as repository_lock:
                identity = repository_lock.identity
                native_final_path = repository_lock.native_final_path
                repository_lock.recheck()
        except (ValueError, SnapshotIntegrityError, OSError) as exc:
            raise ValueError(
                "local repository must be an existing trusted non-link directory"
            ) from exc
        assert identity is not None
        assert native_final_path is not None
        normalized = os.path.normcase(str(absolute))
        return _Repository(
            "local",
            str(absolute),
            normalized,
            absolute,
            identity,
            native_final_path,
        )
    if (
        type(value) is not str
        or not value
        or value != value.strip()
        or len(value) > 2048
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise ValueError("restic repository endpoint is invalid")
    match = _REMOTE_REPOSITORY.fullmatch(value)
    if match is None:
        raise ValueError("remote repository must use the approved rest:https form")
    parsed = urlsplit(value.removeprefix("rest:"))
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or "@" in parsed.netloc
        or "\\" in parsed.path
        or any(part in {"", ".", ".."} for part in parsed.path.split("/")[1:])
    ):
        raise ValueError("remote repository contains forbidden endpoint material")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("remote repository port is invalid") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("remote repository port is invalid")
    host = parsed.hostname
    if host is None or host != host.lower():
        raise ValueError("remote repository must be canonical")
    normalized_port = "" if port in {None, 443} else f":{port}"
    normalized = f"rest:https://{host}{normalized_port}{parsed.path}"
    if value != normalized:
        raise ValueError("remote repository must be canonical")
    return _Repository("remote", value, normalized, None, None, None)


def _validate_repository_set(
    repositories: Mapping[str, _Repository],
    *,
    live_root: Path,
    staging_parent: Path,
    live_native: str,
    staging_native: str,
) -> None:
    first, second = repositories["A"], repositories["B"]
    if first.normalized == second.normalized:
        raise ValueError("repositories A and B must be distinct")
    if first.identity is not None and first.identity == second.identity:
        raise ValueError("repositories A and B have the same native identity")
    local_paths = [endpoint.path for endpoint in repositories.values() if endpoint.path]
    local_endpoints = [
        endpoint for endpoint in repositories.values() if endpoint.path is not None
    ]
    if _native_paths_overlap(live_native, staging_native):
        raise ValueError("staging parent must be separate from live data")
    for endpoint in local_endpoints:
        path = endpoint.path
        assert path is not None
        if _overlaps(path, live_root) or _overlaps(path, staging_parent):
            raise ValueError("local repository overlaps protected operation data")
        assert endpoint.native_final_path is not None
        if _native_paths_overlap(endpoint.native_final_path, live_native) or _native_paths_overlap(
            endpoint.native_final_path, staging_native
        ):
            raise ValueError("local repository overlaps protected operation data")
    if len(local_paths) == 2 and _overlaps(local_paths[0], local_paths[1]):
        raise ValueError("local repositories must not overlap")
    if len(local_endpoints) == 2:
        first_native = local_endpoints[0].native_final_path
        second_native = local_endpoints[1].native_final_path
        assert first_native is not None and second_native is not None
        if _native_paths_overlap(first_native, second_native):
            raise ValueError("local repositories must not overlap")


def _validated_restore_target(
    target: Path,
    live_root: Path,
    staging_parent: Path,
    repository_paths: Sequence[Path],
    *,
    protected_native_paths: Sequence[str],
) -> _ValidatedRestoreTarget:
    try:
        candidate = _existing_absolute_directory(target, "restore target")
        with lock_path(
            candidate,
            label="restore target",
            directory=True,
            allow_write_share=True,
        ) as target_lock:
            target_lock.recheck()
            if any(candidate.iterdir()):
                raise ValueError("restore target is not empty")
            target_native = target_lock.native_final_path
            target_identity = target_lock.identity
    except (ValueError, SnapshotIntegrityError, OSError) as exc:
        raise ValueError(
            "restore target must be an existing absolute new empty directory"
        ) from exc
    protected = (live_root, staging_parent, *repository_paths)
    if any(_overlaps(candidate, root) for root in protected):
        raise ValueError(
            "restore target must be an existing absolute new empty directory "
            "outside protected operation data"
        )
    if target_native is None or any(
        _native_paths_overlap(target_native, protected_native)
        for protected_native in protected_native_paths
    ):
        raise ValueError(
            "restore target must be an existing absolute new empty directory "
            "outside protected operation data"
        )
    if target_identity is None or target_native is None:
        raise ValueError("restore target native identity is unavailable")
    return _ValidatedRestoreTarget(candidate, target_identity, target_native)


def _canonical_snapshot_id(value: str | None) -> str:
    if type(value) is not str or _SNAPSHOT_ID.fullmatch(value) is None:
        raise ValueError("restic snapshot id must be exactly 64 lowercase hex characters")
    return value


def _snapshot_id_from_output(stdout: object) -> str:
    if type(stdout) is not str or len(stdout.encode("utf-8")) > MAX_RESTIC_STDOUT_BYTES:
        raise ValueError("restic backup output exceeds its bounded size")
    lines = stdout.splitlines()
    if len(lines) > MAX_RESTIC_JSON_LINES:
        raise ValueError("restic backup output has too many records")
    snapshots: list[str] = []
    for line in lines:
        if not line or len(line.encode("utf-8")) > MAX_RESTIC_STDOUT_BYTES:
            raise ValueError("restic backup output is invalid")
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError("restic backup output is not JSON lines") from exc
        if type(value) is dict and value.get("message_type") == "summary":
            snapshots.append(_canonical_snapshot_id(value.get("snapshot_id")))
    if len(snapshots) != 1:
        raise ValueError("restic backup output must contain exactly one summary snapshot")
    return snapshots[0]


def _minimal_child_environment(extra: Mapping[str, str]) -> dict[str, str]:
    if (
        set(extra) != {"RESTIC_PASSWORD", "RESTIC_REPOSITORY"}
        or type(extra["RESTIC_PASSWORD"]) is not str
        or not extra["RESTIC_PASSWORD"]
        or type(extra["RESTIC_REPOSITORY"]) is not str
        or not extra["RESTIC_REPOSITORY"]
    ):
        raise ValueError("restic child environment is invalid")
    child: dict[str, str] = {}
    for name in ("SystemRoot", "WINDIR", "TEMP", "TMP"):
        value = os.environ.get(name)
        if value:
            child[name] = value
    child["RESTIC_PASSWORD"] = extra["RESTIC_PASSWORD"]
    child["RESTIC_REPOSITORY"] = extra["RESTIC_REPOSITORY"]
    return child


def _process_succeeded(process: object) -> bool:
    return _process_error(process) is None


def _process_error(process: object) -> str | None:
    if bool(getattr(process, "timed_out", False)):
        return "restic process timeout"
    if bool(getattr(process, "output_truncated", False)):
        return "restic process output was noisy and exceeded its bound"
    if bool(getattr(process, "teardown_errors", ())):
        return "restic process teardown failed"
    if getattr(process, "returncode", 1) != 0:
        return "restic process failed"
    return None


def _overlaps(first: Path, second: Path) -> bool:
    return _is_same_or_within(first, second) or _is_same_or_within(second, first)


def _native_paths_overlap(first: str, second: str) -> bool:
    if type(first) is not str or type(second) is not str or not first or not second:
        raise ValueError("native final path is unavailable")
    left = first.replace("/", "\\").rstrip("\\").casefold()
    right = second.replace("/", "\\").rstrip("\\").casefold()
    return (
        left == right
        or left.startswith(right + "\\")
        or right.startswith(left + "\\")
    )


def _cleanup_owned_staging(
    path: Path,
    expected_identity: PathIdentity | None,
    expected_native_final_path: str | None,
    expected_entries: Sequence[SnapshotEntryIdentity],
    snapshot: SnapshotResult | None = None,
    staging_parent_lock: object | None = None,
    staging_root_lock: object | None = None,
) -> bool:
    """Delete only the exact operation-owned objects captured at snapshot completion."""

    if snapshot is not None:
        try:
            return _cleanup_locked_snapshot(
                path,
                expected_identity,
                expected_native_final_path,
                expected_entries,
                snapshot,
                staging_parent_lock or snapshot._staging_parent_lock,
            )
        finally:
            snapshot.close()
    root_lock = staging_root_lock
    try:
        if (
            root_lock is None
            or staging_parent_lock is None
            or expected_identity is None
            or expected_native_final_path is None
            or expected_entries
        ):
            return False
        if (
            not _same_native_identity(root_lock.identity, expected_identity)
            or root_lock.native_final_path != expected_native_final_path
        ):
            return False
        staging_parent_lock.recheck()
        root_lock.recheck()
        with os.scandir(path) as entries:
            if next(entries, None) is not None:
                return False
        root_lock.recheck()
        staging_parent_lock.recheck()
        return bool(delete_owned_child(staging_parent_lock, root_lock)) and not os.path.lexists(
            path
        )
    except (OSError, SnapshotIntegrityError, ValueError):
        return False
    finally:
        if root_lock is not None:
            root_lock.close()


def _cleanup_locked_snapshot(
    path: Path,
    expected_identity: PathIdentity | None,
    expected_native_final_path: str | None,
    expected_entries: Sequence[SnapshotEntryIdentity],
    snapshot: SnapshotResult,
    staging_parent_lock: object | None,
) -> bool:
    if expected_identity is None or expected_native_final_path is None:
        return False
    root_lock = snapshot._ownership_locks.get("")
    if root_lock is None:
        return False
    try:
        if (
            not _same_native_identity(root_lock.identity, expected_identity)
            or root_lock.native_final_path != expected_native_final_path
        ):
            return False
        root_lock.recheck()
        expected = {entry.relative_path: entry for entry in expected_entries}
        if len(expected) != len(expected_entries):
            return False
        actual: dict[str, bool] = {}
        stack = [path]
        casefolded: set[str] = set()
        while stack:
            current = stack.pop()
            for item in os.scandir(current):
                child = Path(item.path)
                relative = child.relative_to(path).as_posix()
                folded = relative.casefold()
                if folded in casefolded:
                    return False
                casefolded.add(folded)
                metadata = os.lstat(child)
                if stat.S_ISLNK(metadata.st_mode):
                    return False
                if item.is_dir(follow_symlinks=False):
                    actual[relative] = True
                    stack.append(child)
                elif item.is_file(follow_symlinks=False) and metadata.st_nlink == 1:
                    actual[relative] = False
                else:
                    return False
        if set(actual) != set(expected):
            return False
        for relative, captured in expected.items():
            owned_lock = snapshot._ownership_locks.get(relative)
            if owned_lock is None or owned_lock.directory != actual[relative]:
                return False
            owned_lock.recheck()
            if (
                not _same_native_identity(owned_lock.identity, captured.identity)
                or owned_lock.native_final_path != captured.native_final_path
            ):
                return False
        files = [entry for entry in expected_entries if not entry.identity.is_directory]
        directories = [entry for entry in expected_entries if entry.identity.is_directory]
        for entry in sorted(
            files, key=lambda item: len(Path(item.relative_path).parts), reverse=True
        ):
            owned_lock = snapshot._ownership_locks[entry.relative_path]
            parent_relative = Path(entry.relative_path).parent.as_posix()
            if parent_relative == ".":
                parent_relative = ""
            parent_lock = snapshot._ownership_locks.get(parent_relative)
            if parent_lock is None or not delete_owned_child(parent_lock, owned_lock):
                return False
        for entry in sorted(
            directories,
            key=lambda item: len(Path(item.relative_path).parts),
            reverse=True,
        ):
            owned_lock = snapshot._ownership_locks[entry.relative_path]
            parent_relative = Path(entry.relative_path).parent.as_posix()
            if parent_relative == ".":
                parent_relative = ""
            parent_lock = snapshot._ownership_locks.get(parent_relative)
            if parent_lock is None or not delete_owned_child(parent_lock, owned_lock):
                return False
        root_deleted = (
            root_lock.delete_owned()
            if root_lock.delete_access
            else (
                staging_parent_lock is not None
                and delete_owned_child(staging_parent_lock, root_lock)
            )
        )
        if not root_deleted:
            return False
        return not os.path.lexists(path)
    except (OSError, SnapshotIntegrityError, ValueError):
        return False


def _same_native_identity(
    first: PathIdentity | None, second: PathIdentity | None
) -> bool:
    if first is None or second is None:
        return False
    return (
        first.volume,
        first.file_index,
        first.link_count,
        first.attributes,
        first.is_directory,
    ) == (
        second.volume,
        second.file_index,
        second.link_count,
        second.attributes,
        second.is_directory,
    )
