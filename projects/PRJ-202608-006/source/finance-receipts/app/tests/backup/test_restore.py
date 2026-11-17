from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
from io import BytesIO
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Mapping, Sequence
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.ingest.evidence_store import relative_evidence_path
from finance_receipts.persistence.database import (
    DATABASE_FILENAME,
    create_engine_for_root,
)
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import AuditEvent, BackupRun, OcrAttempt, Receipt
from finance_receipts.providers.artifacts import relative_provider_artifact_path
from finance_receipts.security.credentials import (
    RESTIC_REPO_A_PASSWORD_ACCOUNT,
    RESTIC_REPO_B_PASSWORD_ACCOUNT,
)


PROJECT_ROOT = Path(__file__).resolve().parents[3]
INSTALLER_SOURCE = PROJECT_ROOT / "scripts" / "Install-Restic.ps1"
OFFICIAL_URI = (
    "https://github.com/restic/restic/releases/download/v0.19.1/"
    "restic_0.19.1_windows_amd64.zip"
)
OFFICIAL_ARCHIVE_SHA256 = "da948ad707ed690426473aaba2046cd61f8f90f6f0e7dab6be0d5796531de67d"
OFFICIAL_EXECUTABLE_SHA256 = "b0dd1fd21eea5d8fe1325f55f7118213c21f36de8a261e04c0624a5ab9fd7830"
PROJECT_RESTIC_ROOT = PROJECT_ROOT / ".runtime" / "tools" / "restic" / "0.19.1"
PROJECT_RESTIC = PROJECT_RESTIC_ROOT / "restic.exe"
_PASSWORD_ACCOUNT_BY_REPOSITORY = {
    "A": RESTIC_REPO_A_PASSWORD_ACCOUNT,
    "B": RESTIC_REPO_B_PASSWORD_ACCOUNT,
}


def _restic_module():
    return import_module("finance_receipts.backup.restic")


def _verify_module():
    return import_module("finance_receipts.backup.verify")


def _snapshot_module():
    return import_module("finance_receipts.backup.sqlite_snapshot")


def _digest(body: bytes) -> str:
    return sha256(body).hexdigest()


def _build_truth(tmp_path: Path) -> Path:
    data_root = (tmp_path / "live").resolve()
    data_root.mkdir()
    upgrade_database(data_root)
    evidence_body = b"synthetic evidence"
    evidence_digest = _digest(evidence_body)
    evidence_relative = relative_evidence_path(evidence_digest)
    provider_body = b'{"candidate":"synthetic"}'
    provider_digest = _digest(provider_body)
    provider_relative = relative_provider_artifact_path(provider_digest)
    for relative, body in (
        (evidence_relative, evidence_body),
        (provider_relative, provider_body),
    ):
        target = data_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)

    receipt_id = str(uuid.uuid4())
    engine = create_engine_for_root(data_root)
    with Session(engine) as session:
        session.add(
            Receipt(
                id=receipt_id,
                sha256=evidence_digest,
                byte_size=len(evidence_body),
                mime_type="application/pdf",
                evidence_path=evidence_relative.as_posix(),
                state="REVIEW_REQUIRED",
                row_version=1,
            )
        )
        session.flush()
        session.add(
            OcrAttempt(
                id=str(uuid.uuid4()),
                receipt_id=receipt_id,
                provider="fake",
                model="fake-v1",
                request_fingerprint="f" * 64,
                status="SUCCEEDED",
                raw_response_path=provider_relative.as_posix(),
                cost_fen=0,
            )
        )
        session.commit()
    AuditStore(engine).append(
        id=str(uuid.uuid4()),
        occurred_at=datetime(2026, 8, 26, tzinfo=timezone.utc),
        actor_type="system",
        actor_id=None,
        action="backup_fixture_created",
        object_type="receipt",
        object_id=receipt_id,
        before_version=None,
        after_version=1,
        result="success",
        correlation_id=str(uuid.uuid4()),
    )
    return data_root


class FakeCredentials:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def get_secret(self, account: str) -> str:
        self.calls.append(account)
        return f"secret-for-{account}"


@dataclass
class FakeResticRunner:
    repositories_root: Path
    fail_backup_for: str | None = None
    raise_backup_for: str | None = None
    timeout_backup_for: str | None = None
    noisy_backup_for: str | None = None
    duplicate_summary_for: str | None = None
    add_unexpected_staging_file: bool = False
    add_digest_shaped_staging_file: bool = False

    def __post_init__(self) -> None:
        self.calls: list[
            tuple[tuple[str, ...], Mapping[str, str], Path | None, float]
        ] = []
        self.backup_sources: list[tuple[str, bytes, bytes]] = []
        self._counter = 0

    def run(
        self,
        args: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: Path | None = None,
        timeout_seconds: float,
    ) -> SimpleNamespace:
        frozen_args = tuple(args)
        frozen_env = dict(env)
        self.calls.append((frozen_args, frozen_env, cwd, timeout_seconds))
        assert all(isinstance(item, str) for item in frozen_args)
        assert set(frozen_env) == {"RESTIC_PASSWORD", "RESTIC_REPOSITORY"}
        repository = Path(frozen_env["RESTIC_REPOSITORY"])
        command = frozen_args[0]
        assert timeout_seconds > 0
        if command == "backup":
            if self.raise_backup_for is not None and repository == Path(
                self.raise_backup_for
            ):
                raise RuntimeError("synthetic unexpected runner error")
            if self.timeout_backup_for is not None and repository == Path(
                self.timeout_backup_for
            ):
                return SimpleNamespace(
                    returncode=-1,
                    stdout="",
                    stderr="",
                    timed_out=True,
                    output_truncated=False,
                )
            if self.noisy_backup_for is not None and repository == Path(
                self.noisy_backup_for
            ):
                return SimpleNamespace(
                    returncode=0,
                    stdout="truncated",
                    stderr="",
                    timed_out=False,
                    output_truncated=True,
                )
            if self.fail_backup_for is not None and repository == Path(self.fail_backup_for):
                return SimpleNamespace(
                    returncode=1,
                    stdout="",
                    stderr="synthetic failure",
                    timed_out=False,
                    output_truncated=False,
                )
            assert frozen_args == ("backup", ".", "--json")
            assert cwd is not None
            self._counter += 1
            snapshot_id = sha256(
                f"{repository}:{self._counter}".encode("utf-8")
            ).hexdigest()
            self.backup_sources.append(
                (
                    str(repository),
                    (cwd / "manifest.json").read_bytes(),
                    (cwd / "database" / DATABASE_FILENAME).read_bytes(),
                )
            )
            destination = repository / snapshot_id
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(cwd, destination)
            if self.add_unexpected_staging_file:
                (cwd / "unexpected.txt").write_text("do not delete", encoding="utf-8")
            if self.add_digest_shaped_staging_file:
                unowned = cwd / "evidence" / "sha256" / "aa" / "bb" / ("c" * 64)
                unowned.parent.mkdir(parents=True, exist_ok=True)
                unowned.write_text("unowned plaintext", encoding="utf-8")
            summaries = [
                json.dumps(
                    {"message_type": "summary", "snapshot_id": snapshot_id}
                )
            ]
            if self.duplicate_summary_for is not None and repository == Path(
                self.duplicate_summary_for
            ):
                summaries.append(summaries[0])
            return SimpleNamespace(
                returncode=0,
                stdout="\n".join(summaries),
                stderr="",
                timed_out=False,
                output_truncated=False,
            )
        if command == "check":
            assert frozen_args == ("check", "--read-data-subset=100%")
            return SimpleNamespace(
                returncode=0,
                stdout="ok",
                stderr="",
                timed_out=False,
                output_truncated=False,
            )
        if command == "restore":
            snapshot_id = frozen_args[1]
            assert frozen_args[2] == "--target"
            target = Path(frozen_args[3])
            source = repository / snapshot_id
            for item in source.iterdir():
                destination = target / item.name
                if item.is_dir():
                    shutil.copytree(item, destination)
                else:
                    shutil.copy2(item, destination)
            return SimpleNamespace(
                returncode=0,
                stdout="ok",
                stderr="",
                timed_out=False,
                output_truncated=False,
            )
        raise AssertionError(f"unexpected fake restic command: {frozen_args}")


def _build_service(
    tmp_path: Path,
    *,
    fail_backup_for: str | None = None,
    runner_options: Mapping[str, object] | None = None,
):
    module = _restic_module()
    data_root = _build_truth(tmp_path)
    repo_a = (tmp_path / "repo-a").resolve()
    repo_b = (tmp_path / "repo-b").resolve()
    repo_a.mkdir()
    repo_b.mkdir()
    staging_parent = (tmp_path / "staging").resolve()
    staging_parent.mkdir()
    credentials = FakeCredentials()
    options = dict(runner_options or {})
    runner = FakeResticRunner(
        tmp_path, fail_backup_for=fail_backup_for, **options  # type: ignore[arg-type]
    )
    service = module.BackupService(
        data_root=data_root,
        repositories={"A": repo_a, "B": repo_b},
        credentials=credentials,
        runner=runner,
        staging_parent=staging_parent,
    )
    return service, data_root, repo_a, repo_b, credentials, runner


@pytest.mark.parametrize(
    ("repository_id", "password_account", "test_case_id"),
    [
        ("A", RESTIC_REPO_A_PASSWORD_ACCOUNT, "TC-BAK-001"),
        ("B", RESTIC_REPO_B_PASSWORD_ACCOUNT, "TC-BAK-002"),
    ],
    ids=("TC-BAK-001", "TC-BAK-002"),
)
def test_tc_bak_each_repository_independently_restores_complete_truth(
    tmp_path: Path,
    repository_id: str,
    password_account: str,
    test_case_id: str,
) -> None:
    service, _live, _repo_a, _repo_b, credentials, runner = _build_service(tmp_path)
    run = service.backup(repository_id)
    restore_root = (tmp_path / f"restore-{repository_id}").resolve()
    restore_root.mkdir()

    restored = service.restore(repository_id, run.snapshot_id, restore_root)

    assert run.verification_status == "VERIFIED", f"{test_case_id} backup failed"
    assert restored.restic_ok is True
    assert restored.report.database_ok
    assert restored.report.audit_chain_ok
    assert restored.report.evidence_hashes_ok
    assert restored.report.manifest_ok
    assert credentials.calls == [password_account, password_account]
    repository = str(_repo_a if repository_id == "A" else _repo_b)
    for args, env, _cwd, timeout_seconds in runner.calls:
        assert password_account not in args
        assert repository not in args
        assert env["RESTIC_PASSWORD"] == f"secret-for-{password_account}"
        assert env["RESTIC_REPOSITORY"] == repository
        assert timeout_seconds > 0
    assert any(call[0] == ("check", "--read-data-subset=100%") for call in runner.calls)
    assert run.staging_root is None


def test_a_failure_does_not_suppress_or_satisfy_b(tmp_path: Path) -> None:
    repo_a = (tmp_path / "repo-a").resolve()
    service, data_root, actual_a, _repo_b, _credentials, runner = _build_service(
        tmp_path, fail_backup_for=str(repo_a)
    )
    assert actual_a == repo_a

    results = service.backup_all()

    assert results["A"].verification_status == "BACKUP_FAILED"
    assert results["A"].snapshot_id is None
    assert results["B"].verification_status == "VERIFIED"
    engine = create_engine_for_root(data_root)
    with Session(engine) as session:
        rows = session.scalars(select(BackupRun).order_by(BackupRun.repository_id)).all()
    assert [(row.repository_id, row.verification_status) for row in rows] == [
        ("A", "BACKUP_FAILED"),
        ("B", "VERIFIED"),
    ]
    assert sum(call[0][0] == "backup" for call in runner.calls) == 2
    assert sum(call[0][0] == "check" for call in runner.calls) == 1
    assert len(runner.backup_sources) == 1
    assert list(service.staging_parent.iterdir()) == []


def test_backup_all_uses_one_snapshot_and_unexpected_a_error_cannot_suppress_b(
    tmp_path: Path,
) -> None:
    repo_a = (tmp_path / "repo-a").resolve()
    service, _data_root, _actual_a, _repo_b, _credentials, runner = _build_service(
        tmp_path, runner_options={"raise_backup_for": str(repo_a)}
    )

    results = service.backup_all()

    assert results["A"].verification_status == "BACKUP_FAILED"
    assert results["A"].error == "restic backup failed"
    assert results["B"].verification_status == "VERIFIED"
    assert len(runner.backup_sources) == 1
    assert list(service.staging_parent.iterdir()) == []


def test_successful_a_and_b_receive_byte_identical_shared_snapshot(tmp_path: Path) -> None:
    service, _data_root, _repo_a, _repo_b, _credentials, runner = _build_service(tmp_path)

    results = service.backup_all()

    assert results["A"].verification_status == "VERIFIED"
    assert results["B"].verification_status == "VERIFIED"
    assert len(runner.backup_sources) == 2
    assert runner.backup_sources[0][1:] == runner.backup_sources[1][1:]
    assert list(service.staging_parent.iterdir()) == []


@pytest.mark.parametrize("failure_kind", ["timeout", "noisy"])
def test_timeout_or_noisy_process_is_terminal_and_never_left_running(
    tmp_path: Path, failure_kind: str
) -> None:
    repo_a = (tmp_path / "repo-a").resolve()
    option = (
        {"timeout_backup_for": str(repo_a)}
        if failure_kind == "timeout"
        else {"noisy_backup_for": str(repo_a)}
    )
    service, data_root, _repo_a, _repo_b, _credentials, _runner = _build_service(
        tmp_path, runner_options=option
    )

    result = service.backup("A")

    assert result.verification_status == "BACKUP_FAILED"
    assert result.error is not None and failure_kind in result.error
    with Session(create_engine_for_root(data_root)) as session:
        row = session.get(BackupRun, result.run_id)
        assert row is not None
        assert row.verification_status == "BACKUP_FAILED"
        assert row.finished_at is not None


def test_duplicate_backup_summary_is_rejected_and_plaintext_staging_is_cleaned(
    tmp_path: Path,
) -> None:
    repo_a = (tmp_path / "repo-a").resolve()
    service, _data_root, _repo_a, _repo_b, _credentials, _runner = _build_service(
        tmp_path, runner_options={"duplicate_summary_for": str(repo_a)}
    )

    result = service.backup("A")

    assert result.verification_status == "BACKUP_FAILED"
    assert result.snapshot_id is None
    assert result.staging_root is None
    assert list(service.staging_parent.iterdir()) == []


def test_backup_output_parser_is_bounded(tmp_path: Path) -> None:
    module = _restic_module()
    with pytest.raises(ValueError, match="bounded|large"):
        module._snapshot_id_from_output("x" * (module.MAX_RESTIC_STDOUT_BYTES + 1))


def test_cleanup_refuses_changed_staging_shape_and_reports_plaintext_residue(
    tmp_path: Path,
) -> None:
    service, data_root, _repo_a, _repo_b, _credentials, _runner = _build_service(
        tmp_path, runner_options={"add_unexpected_staging_file": True}
    )

    result = service.backup("A")

    assert result.verification_status == "CLEANUP_FAILED"
    assert result.staging_root is not None
    assert (result.staging_root / "unexpected.txt").read_text(encoding="utf-8") == (
        "do not delete"
    )
    with Session(create_engine_for_root(data_root)) as session:
        row = session.get(BackupRun, result.run_id)
        assert row is not None and row.verification_status == "CLEANUP_FAILED"


def test_cleanup_preserves_unowned_digest_shaped_plaintext_by_exact_identity(
    tmp_path: Path,
) -> None:
    service, _data_root, _repo_a, _repo_b, _credentials, _runner = _build_service(
        tmp_path, runner_options={"add_digest_shaped_staging_file": True}
    )

    result = service.backup("A")

    assert result.verification_status == "CLEANUP_FAILED"
    assert result.staging_root is not None
    unowned = (
        result.staging_root
        / "evidence"
        / "sha256"
        / "aa"
        / "bb"
        / ("c" * 64)
    )
    assert unowned.read_text(encoding="utf-8") == "unowned plaintext"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows failure ownership contract")
@pytest.mark.parametrize("operation", ["backup", "backup_all"])
def test_pre_handoff_snapshot_failure_keeps_relative_root_ownership_until_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    service, _data_root, _repo_a, _repo_b, _credentials, _runner = _build_service(
        tmp_path
    )
    snapshot_module = _snapshot_module()
    restic_module = _restic_module()
    foreign_paths: list[Path] = []

    def fail_before_handoff(root: Path, **_kwargs: object):
        foreign = root / "foreign.keep"
        foreign.write_text("preserve", encoding="utf-8")
        foreign_paths.append(foreign)
        raise snapshot_module.SnapshotIntegrityError("injected pre-handoff failure")

    original_lock_path = restic_module.lock_path

    def reject_absolute_cleanup(path: Path, *args: object, **kwargs: object):
        if kwargs.get("label") == "staging cleanup root":
            raise AssertionError("cleanup reopened the staging root by absolute pathname")
        return original_lock_path(path, *args, **kwargs)

    monkeypatch.setattr(snapshot_module, "_capture_snapshot_entries", fail_before_handoff)
    monkeypatch.setattr(restic_module, "lock_path", reject_absolute_cleanup)

    if operation == "backup":
        results = [service.backup("A")]
    else:
        results = list(service.backup_all().values())

    assert foreign_paths
    assert all(item.verification_status == "CLEANUP_FAILED" for item in results)
    residue = results[0].staging_root
    assert residue is not None
    assert all(item.staging_root == residue for item in results)
    assert (residue / "foreign.keep").read_text(encoding="utf-8") == "preserve"
    moved = residue.with_name(residue.name + "-moved")
    os.rename(residue, moved)
    assert (moved / "foreign.keep").read_text(encoding="utf-8") == "preserve"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows handle deletion contract")
def test_plaintext_cleanup_deletes_through_identity_checked_handles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _data_root, _repo_a, _repo_b, _credentials, _runner = _build_service(
        tmp_path
    )
    staging = (service.staging_parent / f"manual-{uuid.uuid4().hex}").resolve()
    snapshot = _snapshot_module().create_staging_snapshot(service.data_root, staging)

    def reject_path_reacquisition(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("cleanup reacquired an owned object by pathname")

    monkeypatch.setattr(
        _snapshot_module(), "delete_exact_path", reject_path_reacquisition
    )
    staging_lock = snapshot._ownership_locks[""]

    assert _restic_module()._cleanup_owned_staging(
        snapshot.staging_root,
        staging_lock.identity,
        staging_lock.native_final_path,
        snapshot.cleanup_entries,
        snapshot,
    )
    assert not staging.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows no-delete sharing contract")
def test_plaintext_staging_root_swap_is_blocked_during_credential_and_runner_cutpoints(
    tmp_path: Path,
) -> None:
    service, _data_root, _repo_a, _repo_b, _credentials, _runner = _build_service(tmp_path)
    displaced = (tmp_path / "displaced-staging").resolve()
    external = (tmp_path / "external-staging").resolve()
    external.mkdir()

    class SwappingCredentials:
        swap_blocked = False
        original: Path | None = None

        def get_secret(self, _account: str) -> str:
            self.original = next(service.staging_parent.iterdir())
            try:
                os.rename(self.original, displaced)
                _create_directory_link(self.original, external)
            except OSError:
                self.swap_blocked = True
            return "synthetic-password"

    credentials = SwappingCredentials()
    service.credentials = credentials
    try:
        result = service.backup("A")
        assert credentials.swap_blocked is True
        assert result.verification_status == "VERIFIED"
        assert list(external.iterdir()) == []
    finally:
        original = credentials.original
        if (
            original is not None
            and os.path.lexists(original)
            and getattr(original, "is_junction", lambda: False)()
        ):
            os.rmdir(original)
        if displaced.exists() and original is not None and not original.exists():
            os.rename(displaced, original)


def test_preexisting_running_row_is_read_only_and_requires_external_recovery(
    tmp_path: Path,
) -> None:
    service, data_root, repo_a, _repo_b, _credentials, _runner = _build_service(tmp_path)
    stale_id = str(uuid.uuid4())
    engine = create_engine_for_root(data_root)
    with Session(engine) as session:
        session.add(
            BackupRun(
                id=stale_id,
                repository_id="A",
                snapshot_id=None,
                started_at=datetime(2026, 8, 25, tzinfo=timezone.utc),
                finished_at=None,
                verification_status="RUNNING",
            )
        )
        session.commit()

    result = service.backup("A")

    assert result.verification_status == "VERIFIED"
    with Session(engine) as session:
        stale = session.get(BackupRun, stale_id)
        assert stale is not None
        assert stale.verification_status == "RUNNING"
        assert stale.finished_at is None
        events = session.scalars(
            select(AuditEvent).where(AuditEvent.object_type == "backup_run")
        ).all()
    actions = [event.action for event in events]
    assert "backup_interrupted" not in actions
    assert actions.count("backup_attempt") == 1
    assert actions.count("backup_outcome") >= 1
    assert service.recovery_required_runs("A") == (stale_id,)
    serialized = json.dumps(
        [
            {
                "action": event.action,
                "object_id": event.object_id,
                "result": event.result,
            }
            for event in events
        ]
    )
    assert str(repo_a) not in serialized
    assert "secret-for" not in serialized


def test_backup_all_continues_b_without_restic_for_a_when_a_run_insert_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _live, repo_a, repo_b, credentials, runner = _build_service(tmp_path)
    original = service._insert_run

    def fail_a_insert(run_id: str, repository_id: str) -> None:
        if repository_id == "A":
            raise RuntimeError("synthetic A insert failure")
        original(run_id, repository_id)

    monkeypatch.setattr(service, "_insert_run", fail_a_insert)
    results = service.backup_all()

    assert results["A"].verification_status in {"STATE_FAILED", "STATE_UNKNOWN"}
    assert results["B"].verification_status == "VERIFIED"
    assert all(call[1]["RESTIC_REPOSITORY"] != str(repo_a) for call in runner.calls)
    assert any(call[1]["RESTIC_REPOSITORY"] == str(repo_b) for call in runner.calls)
    assert credentials.calls == [RESTIC_REPO_B_PASSWORD_ACCOUNT]


def test_backup_all_finalize_failure_isolated_and_observed_without_false_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, data_root, _repo_a, _repo_b, _credentials, _runner = _build_service(tmp_path)
    original = service._finish_run

    def fail_a_finalize(run_id: str, outcome: object) -> None:
        with Session(create_engine_for_root(data_root)) as session:
            row = session.get(BackupRun, run_id)
            assert row is not None
            repository_id = row.repository_id
        if repository_id == "A":
            raise RuntimeError("synthetic A finalize failure")
        original(run_id, outcome)

    monkeypatch.setattr(service, "_finish_run", fail_a_finalize)
    results = service.backup_all()

    assert results["A"].verification_status == "STATE_UNKNOWN"
    assert results["B"].verification_status == "VERIFIED"
    with Session(create_engine_for_root(data_root)) as session:
        row_a = session.get(BackupRun, results["A"].run_id)
        row_b = session.get(BackupRun, results["B"].run_id)
        assert row_a is not None and row_a.verification_status == "RUNNING"
        assert row_b is not None and row_b.verification_status == "VERIFIED"


@pytest.mark.parametrize("fault_phase", ["insert-after-commit", "finish-after-commit"])
def test_backup_all_observes_exact_durable_truth_after_commit_exceptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault_phase: str
) -> None:
    service, data_root, _repo_a, _repo_b, _credentials, _runner = _build_service(tmp_path)
    if fault_phase == "insert-after-commit":
        original_insert = service._insert_run

        def insert_then_raise(run_id: str, repository_id: str) -> None:
            original_insert(run_id, repository_id)
            if repository_id == "A":
                raise RuntimeError("synthetic close after insert commit")

        monkeypatch.setattr(service, "_insert_run", insert_then_raise)
    else:
        original_finish = service._finish_run

        def finish_then_raise(run_id: str, outcome: object) -> None:
            original_finish(run_id, outcome)
            with Session(create_engine_for_root(data_root)) as session:
                row = session.get(BackupRun, run_id)
                assert row is not None
                if row.repository_id == "A":
                    raise RuntimeError("synthetic close after finish commit")

        monkeypatch.setattr(service, "_finish_run", finish_then_raise)

    results = service.backup_all()

    assert {key: value.verification_status for key, value in results.items()} == {
        "A": "VERIFIED",
        "B": "VERIFIED",
    }


def test_overlapping_service_cannot_interrupt_an_owned_running_row(tmp_path: Path) -> None:
    first, data_root, repo_a, repo_b, _credentials, _runner = _build_service(tmp_path)
    second = _restic_module().BackupService(
        data_root=data_root,
        repositories={"A": repo_a, "B": repo_b},
        credentials=FakeCredentials(),
        runner=FakeResticRunner(tmp_path),
        staging_parent=first.staging_parent,
    )
    owned_run = str(uuid.uuid4())
    assert first._start_owned_run(owned_run, "A")
    assert second.recovery_required_runs("A") == (owned_run,)

    concurrent = second.backup("A")

    assert concurrent.verification_status == "VERIFIED"
    with Session(create_engine_for_root(data_root)) as session:
        original = session.get(BackupRun, owned_run)
        assert original is not None and original.verification_status == "RUNNING"
        events = session.scalars(
            select(AuditEvent.action).where(AuditEvent.object_id == owned_run)
        ).all()
    assert events == ["backup_attempt"]


@pytest.mark.parametrize("target_kind", ["missing", "relative", "live", "inside-live", "occupied"])
def test_restore_refuses_invalid_target_before_credentials_or_runner(
    tmp_path: Path, target_kind: str
) -> None:
    service, live, _repo_a, _repo_b, credentials, runner = _build_service(tmp_path)
    if target_kind == "missing":
        target = (tmp_path / "missing").resolve()
    elif target_kind == "relative":
        target = Path("relative-restore")
    elif target_kind == "live":
        target = live
    elif target_kind == "inside-live":
        target = live / "empty-restore"
        target.mkdir()
    else:
        target = (tmp_path / "occupied").resolve()
        target.mkdir()
        (target / "keep.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(ValueError, match="existing absolute new empty directory"):
        service.restore("A", "latest", target)
    assert credentials.calls == []
    assert runner.calls == []


def _create_directory_link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        completed = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=False,
            check=False,
        )
        if completed.returncode != 0:
            pytest.skip("Windows junction creation is unavailable")
    else:
        link.symlink_to(target, target_is_directory=True)


def test_restore_refuses_symlink_or_windows_reparse_target(tmp_path: Path) -> None:
    service, _live, _repo_a, _repo_b, credentials, runner = _build_service(tmp_path)
    real_target = (tmp_path / "real-target").resolve()
    real_target.mkdir()
    link = tmp_path / "restore-link"
    _create_directory_link(link, real_target)
    try:
        with pytest.raises(ValueError, match="existing absolute new empty directory"):
            service.restore("A", "latest", link.absolute())
    finally:
        if os.path.lexists(link):
            os.rmdir(link)
    assert credentials.calls == []
    assert runner.calls == []


def test_restore_selector_requires_lowercase_verified_same_repository_snapshot(
    tmp_path: Path,
) -> None:
    service, data_root, _repo_a, _repo_b, credentials, runner = _build_service(tmp_path)
    run_a = service.backup("A")
    run_b = service.backup("B")
    assert run_a.snapshot_id is not None and run_b.snapshot_id is not None
    failed_snapshot = "f" * 64
    with Session(create_engine_for_root(data_root)) as session:
        session.add(
            BackupRun(
                id=str(uuid.uuid4()),
                repository_id="A",
                snapshot_id=failed_snapshot,
                started_at=datetime.now(timezone.utc),
                finished_at=datetime.now(timezone.utc),
                verification_status="BACKUP_FAILED",
            )
        )
        session.commit()
    credential_count = len(credentials.calls)
    runner_count = len(runner.calls)
    invalid = [
        None,
        "latest",
        "-" + "a" * 63,
        run_a.snapshot_id.upper(),
        "e" * 64,
        failed_snapshot,
        run_b.snapshot_id,
    ]
    for index, snapshot_id in enumerate(invalid):
        target = (tmp_path / f"selector-{index}").resolve()
        target.mkdir()
        with pytest.raises(ValueError, match="verified|snapshot"):
            service.restore("A", snapshot_id, target)
        assert list(target.iterdir()) == []
    assert len(credentials.calls) == credential_count
    assert len(runner.calls) == runner_count


@pytest.mark.skipif(sys.platform != "win32", reason="Windows no-delete sharing contract")
def test_restore_target_swap_is_blocked_while_credential_and_process_run(
    tmp_path: Path,
) -> None:
    service, _live, _repo_a, _repo_b, _credentials, _runner = _build_service(tmp_path)
    run = service.backup("A")
    target = (tmp_path / "locked-restore-target").resolve()
    displaced = (tmp_path / "displaced-restore-target").resolve()
    external = (tmp_path / "external-restore-target").resolve()
    target.mkdir()
    external.mkdir()

    class SwappingCredentials:
        swap_blocked = False

        def get_secret(self, _account: str) -> str:
            try:
                os.rename(target, displaced)
                _create_directory_link(target, external)
            except OSError:
                self.swap_blocked = True
            return "synthetic-password"

    credentials = SwappingCredentials()
    service.credentials = credentials
    try:
        restored = service.restore("A", run.snapshot_id, target)
        assert credentials.swap_blocked is True
        assert restored.report.ok
        assert list(external.iterdir()) == []
    finally:
        if os.path.lexists(target) and getattr(target, "is_junction", lambda: False)():
            os.rmdir(target)
        if displaced.exists() and not target.exists():
            os.rename(displaced, target)


def test_restore_rechecks_empty_target_after_credential_lookup(tmp_path: Path) -> None:
    service, _live, _repo_a, _repo_b, _credentials, runner = _build_service(tmp_path)
    run = service.backup("A")
    call_count = len(runner.calls)
    target = (tmp_path / "mutated-target").resolve()
    target.mkdir()

    class MutatingCredentials:
        def get_secret(self, _account: str) -> str:
            (target / "appeared.txt").write_text("keep", encoding="utf-8")
            return "synthetic-password"

    service.credentials = MutatingCredentials()

    with pytest.raises(ValueError, match="existing absolute new empty directory"):
        service.restore("A", run.snapshot_id, target)
    assert len(runner.calls) == call_count
    assert (target / "appeared.txt").read_text(encoding="utf-8") == "keep"


def test_service_accepts_explicit_remote_repository_endpoints(tmp_path: Path) -> None:
    module = _restic_module()
    data_root = _build_truth(tmp_path)
    staging_parent = (tmp_path / "staging-remote").resolve()
    staging_parent.mkdir()
    service = module.BackupService(
        data_root=data_root,
        repositories={
            "A": "rest:https://backup-a.invalid/finance",
            "B": "rest:https://backup-b.invalid/finance",
        },
        credentials=FakeCredentials(),
        runner=FakeResticRunner(tmp_path),
        staging_parent=staging_parent,
    )

    assert service.repository_kinds == {
        "A": "remote",
        "B": "remote",
    }


@pytest.mark.parametrize(
    "endpoint",
    [
        "s3:https://backup.invalid/finance",
        "rest:https://user:password@backup.invalid/finance",
        "rest:https://backup.invalid/finance?token=secret",
        "rest:https://backup.invalid/finance#fragment",
        "rest:http://backup.invalid/finance",
        "--repository",
        "relative-repository",
        "rest:https://backup.invalid/finance\nnext",
    ],
)
def test_service_rejects_nonwhitelisted_or_secret_bearing_remote_endpoint(
    tmp_path: Path, endpoint: str
) -> None:
    module = _restic_module()
    data_root = _build_truth(tmp_path)
    repo_b = (tmp_path / "repo-b").resolve()
    repo_b.mkdir()
    staging_parent = (tmp_path / "staging-invalid-endpoint").resolve()
    staging_parent.mkdir()

    with pytest.raises(ValueError, match="approved|repository"):
        module.BackupService(
            data_root=data_root,
            repositories={"A": endpoint, "B": repo_b},
            credentials=FakeCredentials(),
            runner=FakeResticRunner(tmp_path),
            staging_parent=staging_parent,
        )


def test_local_repositories_must_exist_be_distinct_and_not_overlap_controlled_roots(
    tmp_path: Path,
) -> None:
    module = _restic_module()
    data_root = _build_truth(tmp_path)
    staging_parent = (tmp_path / "staging-overlap").resolve()
    staging_parent.mkdir()
    repo = (tmp_path / "repository").resolve()
    repo.mkdir()
    nested = repo / "nested"
    nested.mkdir()

    invalid_pairs = [
        (repo, repo),
        (data_root, repo),
        (data_root / "evidence", repo),
        (staging_parent, repo),
        (repo, nested),
        ((tmp_path / "missing-repository").resolve(), repo),
    ]
    for repo_a, repo_b in invalid_pairs:
        with pytest.raises(ValueError, match="distinct|overlap|exist|repository"):
            module.BackupService(
                data_root=data_root,
                repositories={"A": repo_a, "B": repo_b},
                credentials=FakeCredentials(),
                runner=FakeResticRunner(tmp_path),
                staging_parent=staging_parent,
            )


def test_local_repository_reparse_alias_is_rejected(tmp_path: Path) -> None:
    module = _restic_module()
    data_root = _build_truth(tmp_path)
    staging_parent = (tmp_path / "staging-reparse-repo").resolve()
    staging_parent.mkdir()
    repo_a = (tmp_path / "repo-real").resolve()
    repo_b = (tmp_path / "repo-b").resolve()
    repo_a.mkdir()
    repo_b.mkdir()
    alias = tmp_path / "repo-alias"
    _create_directory_link(alias, repo_a)
    try:
        with pytest.raises((ValueError, module.SnapshotIntegrityError), match="reparse|link"):
            module.BackupService(
                data_root=data_root,
                repositories={"A": alias.absolute(), "B": repo_b},
                credentials=FakeCredentials(),
                runner=FakeResticRunner(tmp_path),
                staging_parent=staging_parent,
            )
    finally:
        if os.path.lexists(alias):
            os.rmdir(alias)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows no-delete sharing contract")
def test_local_repository_swap_is_blocked_across_credentials_and_restic_processes(
    tmp_path: Path,
) -> None:
    service, _live, repo_a, _repo_b, _credentials, runner = _build_service(tmp_path)
    displaced = (tmp_path / "displaced-repository").resolve()
    external = (tmp_path / "external-repository").resolve()
    external.mkdir()

    class SwappingCredentials:
        swap_blocked = False

        def get_secret(self, _account: str) -> str:
            try:
                os.rename(repo_a, displaced)
                _create_directory_link(repo_a, external)
            except OSError:
                self.swap_blocked = True
            return "synthetic-password"

    credentials = SwappingCredentials()
    service.credentials = credentials
    try:
        result = service.backup("A")
        assert credentials.swap_blocked is True
        assert result.verification_status == "VERIFIED"
        assert list(external.iterdir()) == []
        assert len(runner.calls) == 2
    finally:
        if os.path.lexists(repo_a) and getattr(repo_a, "is_junction", lambda: False)():
            os.rmdir(repo_a)
        if displaced.exists() and not repo_a.exists():
            os.rename(displaced, repo_a)


def test_runtime_hash_constants_are_independent_and_substitution_blocks_spawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _restic_module()
    assert module.RESTIC_ARCHIVE_SHA256 == OFFICIAL_ARCHIVE_SHA256
    assert module.RESTIC_EXECUTABLE_SHA256 == OFFICIAL_EXECUTABLE_SHA256
    if not PROJECT_RESTIC.exists():
        pytest.skip("pinned project-local restic runtime is unavailable")
    spawned = False

    def fake_popen(*_args: object, **_kwargs: object) -> object:
        nonlocal spawned
        spawned = True
        raise AssertionError("substituted restic must never spawn")

    runner = module.SubprocessResticRunner()
    monkeypatch.setattr(module, "_hash_locked_file", lambda *_args, **_kwargs: "0" * 64, raising=False)
    monkeypatch.setattr(module.subprocess, "Popen", fake_popen)

    with pytest.raises(module.SnapshotIntegrityError, match="hash|trusted"):
        runner.run(
            ("check",),
            env={
                "RESTIC_PASSWORD": "must-not-reach-process",
                "RESTIC_REPOSITORY": "rest:https://backup.invalid/repo",
            },
            timeout_seconds=10,
        )
    assert spawned is False


def test_subprocess_runner_refuses_executable_below_reparse_ancestor(
    tmp_path: Path,
) -> None:
    module = _restic_module()
    external = (tmp_path / "external-tools").resolve()
    external.mkdir()
    (external / "restic.exe").write_bytes(b"not executed")
    linked_tools = tmp_path / "linked-tools"
    _create_directory_link(linked_tools, external)
    try:
        with pytest.raises((ValueError, module.SnapshotIntegrityError), match="reparse|link"):
            module.SubprocessResticRunner((linked_tools / "restic.exe").absolute())
    finally:
        if os.path.lexists(linked_tools):
            os.rmdir(linked_tools)


def test_subprocess_runner_uses_argument_array_without_shell_and_minimal_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _restic_module()
    captured: dict[str, object] = {}

    class FakeProcess:
        def __init__(self, args: list[str], **kwargs: object) -> None:
            captured["args"] = args
            captured.update(kwargs)
            self.stdout = BytesIO(b"ok")
            self.stderr = BytesIO(b"")

        def wait(self, timeout: float) -> int:
            captured["timeout"] = timeout
            return 0

        def terminate(self) -> None:
            raise AssertionError("successful process must not be terminated")

        def kill(self) -> None:
            raise AssertionError("successful process must not be killed")

    monkeypatch.setenv("UNRELATED_SECRET", "must-not-leak")
    monkeypatch.setattr(module.subprocess, "Popen", FakeProcess)
    runner = module.SubprocessResticRunner()

    runner.run(
        ("check",),
        env={
            "RESTIC_PASSWORD": "synthetic-secret",
            "RESTIC_REPOSITORY": "rest:https://backup.invalid/repo",
        },
        timeout_seconds=10,
    )

    assert captured["args"] == [
        str(PROJECT_RESTIC),
        "--no-cache",
        "check",
    ]
    assert captured["shell"] is False
    child_env = captured["env"]
    assert isinstance(child_env, dict)
    assert child_env["RESTIC_PASSWORD"] == "synthetic-secret"
    assert child_env["RESTIC_REPOSITORY"] == "rest:https://backup.invalid/repo"
    assert "UNRELATED_SECRET" not in child_env


def test_subprocess_runner_reaps_child_when_output_thread_start_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _restic_module()
    state = {"terminated": False, "killed": False, "reaped": False}

    class FakeProcess:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.stdout = BytesIO(b"")
            self.stderr = BytesIO(b"")

        def wait(self, timeout: float) -> int:
            state["reaped"] = True
            return -1

        def terminate(self) -> None:
            state["terminated"] = True

        def kill(self) -> None:
            state["killed"] = True

    def fail_start(_thread: object) -> None:
        raise RuntimeError("synthetic thread start failure")

    monkeypatch.setattr(module.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(module.threading.Thread, "start", fail_start)
    runner = module.SubprocessResticRunner()
    result = runner.run(
        ("check",),
        env={
            "RESTIC_PASSWORD": "must-not-leak",
            "RESTIC_REPOSITORY": "rest:https://backup.invalid/repo",
        },
        timeout_seconds=10,
    )

    assert result.returncode != 0
    assert state["terminated"] or state["killed"]
    assert state["reaped"]
    assert "must-not-leak" not in repr(result)


def test_subprocess_runner_kills_and_reaps_when_timeout_terminate_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _restic_module()
    state = {"waits": 0, "killed": False, "reaped": False}

    class FakeProcess:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.stdout = BytesIO(b"")
            self.stderr = BytesIO(b"")

        def wait(self, timeout: float) -> int:
            state["waits"] += 1
            if state["waits"] == 1:
                raise subprocess.TimeoutExpired("restic", timeout)
            state["reaped"] = True
            return -9

        def terminate(self) -> None:
            raise OSError("synthetic terminate failure")

        def kill(self) -> None:
            state["killed"] = True

    monkeypatch.setattr(module.subprocess, "Popen", FakeProcess)
    runner = module.SubprocessResticRunner()
    result = runner.run(
        ("check",),
        env={
            "RESTIC_PASSWORD": "must-not-leak",
            "RESTIC_REPOSITORY": "rest:https://backup.invalid/repo",
        },
        timeout_seconds=0.01,
    )

    assert result.timed_out
    assert result.returncode != 0
    assert state["killed"] and state["reaped"]
    assert result.teardown_errors
    assert "must-not-leak" not in repr(result)


def test_native_final_path_overlap_seam_rejects_lexically_distinct_aliases() -> None:
    module = _restic_module()
    canonical_live = r"\Device\HarddiskVolume9\company\live"
    subst_alias_repo = r"\Device\HarddiskVolume9\company\live\repo-a"

    assert module._native_paths_overlap(canonical_live, subst_alias_repo)


def test_native_alias_separation_fails_before_credentials_or_process() -> None:
    module = _restic_module()
    identity_a = module.PathIdentity(1, 10, 0, 1, 0, True)
    identity_b = module.PathIdentity(2, 20, 0, 1, 0, True)
    endpoints = {
        "A": module._Repository(
            "local", r"Z:\repo", r"z:\repo", Path(r"Z:\repo"), identity_a,
            r"\Device\HarddiskVolume9\company\live\repo"
        ),
        "B": module._Repository(
            "local", r"Y:\repo", r"y:\repo", Path(r"Y:\repo"), identity_b,
            r"\Device\HarddiskVolume10\independent"
        ),
    }
    credentials = FakeCredentials()
    runner = FakeResticRunner(Path("."))

    with pytest.raises(ValueError, match="overlap"):
        module._validate_repository_set(
            endpoints,
            live_root=Path(r"C:\company\live"),
            staging_parent=Path(r"C:\staging"),
            live_native=r"\Device\HarddiskVolume9\company\live",
            staging_native=r"\Device\HarddiskVolume9\company\staging",
        )
    assert credentials.calls == []
    assert runner.calls == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows operation lifetime contract")
@pytest.mark.parametrize("method_name", ["backup", "backup_all"])
def test_backup_operation_retains_constructor_bound_live_root_through_credentials(
    tmp_path: Path, method_name: str
) -> None:
    service, live, _repo_a, _repo_b, credentials, runner = _build_service(tmp_path)
    moved = (tmp_path / "live-moved-during-credential").resolve()
    attempted = False
    swapped = False
    original_get_secret = credentials.get_secret

    def swap_and_restore(account: str) -> str:
        nonlocal attempted, swapped
        attempted = True
        try:
            os.rename(live, moved)
            swapped = True
            os.rename(moved, live)
        except OSError:
            pass
        return original_get_secret(account)

    credentials.get_secret = swap_and_restore  # type: ignore[method-assign]
    if method_name == "backup":
        result = service.backup("A")
        assert result.verification_status == "VERIFIED"
    else:
        results = service.backup_all()
        assert {item.verification_status for item in results.values()} == {"VERIFIED"}

    assert attempted
    assert swapped is False, "live root was not held across the credential cut point"
    assert runner.calls


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native identity contract")
@pytest.mark.parametrize("method_name", ["backup", "backup_all"])
def test_backup_rejects_ordinary_live_root_replacement_at_operation_entry(
    tmp_path: Path, method_name: str
) -> None:
    module = _restic_module()
    service, live, _repo_a, _repo_b, credentials, runner = _build_service(tmp_path)
    moved = (tmp_path / "constructor-bound-live").resolve()
    service.engine.dispose()
    os.rename(live, moved)
    live.mkdir()
    try:
        with pytest.raises(module.SnapshotIntegrityError, match="protected root identity"):
            if method_name == "backup":
                service.backup("A")
            else:
                service.backup_all()
        assert credentials.calls == []
        assert runner.calls == []
        assert list(service.staging_parent.iterdir()) == []
    finally:
        if any(live.iterdir()):
            shutil.rmtree(live)
        else:
            os.rmdir(live)
        os.rename(moved, live)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows atomic staging ownership")
@pytest.mark.parametrize("method_name", ["backup", "backup_all"])
def test_backup_public_staging_directory_is_owned_before_swap_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method_name: str
) -> None:
    module = _restic_module()
    service, _live, _repo_a, _repo_b, _credentials, runner = _build_service(tmp_path)
    displaced = (tmp_path / f"displaced-public-staging-{method_name}").resolve()
    state = {"called": False, "blocked": False, "swapped": False}

    def attempt_swap(path: Path, _lock: object) -> None:
        state["called"] = True
        try:
            os.rename(path, displaced)
            path.mkdir()
            state["swapped"] = True
        except OSError:
            state["blocked"] = True

    monkeypatch.setattr(module, "_STAGING_CREATE_HOOK", attempt_swap, raising=False)
    result = service.backup("A") if method_name == "backup" else service.backup_all()

    if method_name == "backup":
        assert result.verification_status == "VERIFIED"
    else:
        assert {item.verification_status for item in result.values()} == {"VERIFIED"}
    assert state == {"called": True, "blocked": True, "swapped": False}
    assert not displaced.exists()
    assert runner.calls


def test_restore_database_mutation_after_initial_hash_cannot_report_any_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot_module = _snapshot_module()
    verify_module = _verify_module()
    live = _build_truth(tmp_path)
    staging = (tmp_path / "concurrent-database-write").resolve()
    snapshot_module.create_staging_snapshot(live, staging)
    original_hash = verify_module.hash_stable_file
    mutated = False

    def mutate_after_hash(root: Path, path: Path, *, label: str) -> tuple[str, int]:
        nonlocal mutated
        value = original_hash(root, path, label=label)
        if label == "restored database" and not mutated:
            mutated = True
            try:
                with sqlite3.connect(path) as connection:
                    connection.execute("PRAGMA user_version=19")
            except sqlite3.Error as exc:
                raise snapshot_module.SnapshotIntegrityError(
                    "concurrent database write was blocked"
                ) from exc
        return value

    monkeypatch.setattr(verify_module, "hash_stable_file", mutate_after_hash)
    report = verify_module.verify_restored_truth(staging)

    assert mutated, report
    assert not report.database_ok
    assert not report.audit_chain_ok
    assert not report.evidence_hashes_ok
    assert not report.manifest_ok


def test_verify_restored_truth_reports_each_tamper_without_touching_live(
    tmp_path: Path,
) -> None:
    snapshot_module = _snapshot_module()
    verify_module = _verify_module()
    live = _build_truth(tmp_path)
    staging = (tmp_path / "snapshot").resolve()
    snapshot_module.create_staging_snapshot(live, staging)
    live_database_before = (live / DATABASE_FILENAME).read_bytes()

    manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
    evidence_relative = next(
        item["path"] for item in manifest["artifacts"] if item["kind"] == "evidence"
    )
    evidence_path = staging / Path(evidence_relative)
    evidence_path.write_bytes(b"tampered evidence")

    report = verify_module.verify_restored_truth(staging)

    assert report.database_ok
    assert report.audit_chain_ok
    assert report.manifest_ok
    assert not report.evidence_hashes_ok
    assert any("artifact" in error for error in report.errors)
    assert (live / DATABASE_FILENAME).read_bytes() == live_database_before


def test_restore_final_tree_pass_invalidates_all_success_after_concurrent_extra_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot_module = _snapshot_module()
    verify_module = _verify_module()
    live = _build_truth(tmp_path)
    staging = (tmp_path / "concurrent-extra").resolve()
    snapshot_module.create_staging_snapshot(live, staging)
    original = verify_module._verify_exact_tree
    calls = 0

    def mutate_after_initial(root: Path, manifest: dict[str, object]) -> object:
        nonlocal calls
        calls += 1
        result = original(root, manifest)
        if calls == 1:
            (root / "concurrent-extra.txt").write_text("late", encoding="utf-8")
        return result

    monkeypatch.setattr(verify_module, "_verify_exact_tree", mutate_after_initial)
    report = verify_module.verify_restored_truth(staging)

    assert calls == 1, report
    assert not report.database_ok
    assert not report.audit_chain_ok
    assert not report.evidence_hashes_ok
    assert not report.manifest_ok
    assert not report.ok


@pytest.mark.parametrize("mutation", ["visited-file", "visited-directory", "database"])
def test_restore_final_locked_session_rejects_tail_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    snapshot_module = _snapshot_module()
    verify_module = _verify_module()
    live = _build_truth(tmp_path)
    staging = (tmp_path / f"final-tail-{mutation}").resolve()
    snapshot = snapshot_module.create_staging_snapshot(live, staging)
    snapshot.close()

    def mutate(root: Path) -> None:
        if mutation == "visited-file":
            with (root / "manifest.sha256").open("ab") as stream:
                stream.write(b"x")
        elif mutation == "visited-directory":
            (root / "database" / "late.sidecar").write_bytes(b"late")
        else:
            with sqlite3.connect(root / "database" / DATABASE_FILENAME) as connection:
                connection.execute("PRAGMA user_version=73")

    monkeypatch.setattr(verify_module, "_RESTORE_FINAL_HOOK", mutate, raising=False)
    report = verify_module.verify_restored_truth(staging)

    assert not report.ok
    assert not (
        report.database_ok
        and report.audit_chain_ok
        and report.evidence_hashes_ok
        and report.manifest_ok
    )


def test_restore_final_enumeration_tail_addition_invalidates_every_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot_module = _snapshot_module()
    verify_module = _verify_module()
    live = _build_truth(tmp_path)
    staging = (tmp_path / "final-enumeration-tail").resolve()
    snapshot = snapshot_module.create_staging_snapshot(live, staging)
    snapshot.close()
    original = verify_module._enumerate_tree
    calls = 0

    def add_after_final_enumeration(root: Path):
        nonlocal calls
        calls += 1
        result = original(root)
        if calls == 3:
            (root / "late-root.txt").write_text("late", encoding="utf-8")
        return result

    monkeypatch.setattr(verify_module, "_enumerate_tree", add_after_final_enumeration)
    report = verify_module.verify_restored_truth(staging)

    assert calls == 3, report
    assert (
        report.database_ok,
        report.audit_chain_ok,
        report.evidence_hashes_ok,
        report.manifest_ok,
    ) == (False, False, False, False)
    assert not report.ok


def test_verify_restored_truth_rejects_manifest_hash_and_audit_tamper(
    tmp_path: Path,
) -> None:
    snapshot_module = _snapshot_module()
    verify_module = _verify_module()
    live = _build_truth(tmp_path)

    manifest_tamper = (tmp_path / "manifest-tamper").resolve()
    snapshot_module.create_staging_snapshot(live, manifest_tamper)
    with (manifest_tamper / "manifest.json").open("ab") as stream:
        stream.write(b" ")
    manifest_report = verify_module.verify_restored_truth(manifest_tamper)
    assert not manifest_report.manifest_ok

    audit_tamper = (tmp_path / "audit-tamper").resolve()
    snapshot_module.create_staging_snapshot(live, audit_tamper)
    with sqlite3.connect(audit_tamper / "database" / DATABASE_FILENAME) as connection:
        connection.execute("UPDATE audit_events SET action='tampered'")
        connection.commit()
    audit_report = verify_module.verify_restored_truth(audit_tamper)
    assert not audit_report.database_ok
    assert not audit_report.audit_chain_ok


def test_verify_restored_truth_rejects_hard_linked_manifest(tmp_path: Path) -> None:
    snapshot_module = _snapshot_module()
    verify_module = _verify_module()
    live = _build_truth(tmp_path)
    staging = (tmp_path / "hard-linked-manifest").resolve()
    snapshot_module.create_staging_snapshot(live, staging)
    manifest = staging / "manifest.json"
    external_link = (tmp_path / "external-manifest.json").resolve()
    os.link(manifest, external_link)

    report = verify_module.verify_restored_truth(staging)

    assert not report.manifest_ok
    assert any("link count" in error for error in report.errors)
    assert external_link.exists()


@pytest.mark.parametrize("extra_kind", ["root-file", "root-directory", "sqlite-sidecar"])
def test_verify_restored_truth_rejects_every_unexpected_tree_entry(
    tmp_path: Path, extra_kind: str
) -> None:
    snapshot_module = _snapshot_module()
    verify_module = _verify_module()
    live = _build_truth(tmp_path)
    staging = (tmp_path / f"extra-{extra_kind}").resolve()
    snapshot_module.create_staging_snapshot(live, staging)
    if extra_kind == "root-file":
        (staging / "unexpected.txt").write_text("unexpected", encoding="utf-8")
    elif extra_kind == "root-directory":
        (staging / "unexpected-empty-directory").mkdir()
    else:
        (staging / "database" / f"{DATABASE_FILENAME}-wal").write_bytes(b"sidecar")

    report = verify_module.verify_restored_truth(staging)

    assert not report.ok
    assert any("tree" in error or "unexpected" in error for error in report.errors)


def test_manifest_must_equal_canonical_reserialization_even_with_matching_hash(
    tmp_path: Path,
) -> None:
    snapshot_module = _snapshot_module()
    verify_module = _verify_module()
    live = _build_truth(tmp_path)
    staging = (tmp_path / "noncanonical-manifest").resolve()
    snapshot_module.create_staging_snapshot(live, staging)
    manifest_path = staging / "manifest.json"
    value = json.loads(manifest_path.read_text(encoding="utf-8"))
    noncanonical = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    manifest_path.write_bytes(noncanonical)
    (staging / "manifest.sha256").write_bytes(
        (_digest(noncanonical) + "\n").encode("ascii")
    )

    report = verify_module.verify_restored_truth(staging)

    assert not report.manifest_ok
    assert any("canonical" in error for error in report.errors)


def test_oversized_manifest_is_rejected_before_full_hash_or_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot_module = _snapshot_module()
    verify_module = _verify_module()
    live = _build_truth(tmp_path)
    staging = (tmp_path / "oversized-manifest").resolve()
    snapshot_module.create_staging_snapshot(live, staging)
    (staging / "manifest.json").write_bytes(
        b"x" * (snapshot_module.MAX_MANIFEST_BYTES + 1)
    )
    full_hash_called = False

    def forbidden_hash(*_args: object, **_kwargs: object) -> tuple[str, int]:
        nonlocal full_hash_called
        full_hash_called = True
        raise AssertionError("oversized manifest was hashed before its size cap")

    monkeypatch.setattr(verify_module, "hash_stable_file", forbidden_hash)

    report = verify_module.verify_restored_truth(staging)

    assert not report.manifest_ok
    assert full_hash_called is False


def test_manifest_reader_never_reopens_path_after_no_follow_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot_module = _snapshot_module()
    verify_module = _verify_module()
    live = _build_truth(tmp_path)
    staging = (tmp_path / "single-open-manifest").resolve()
    snapshot_module.create_staging_snapshot(live, staging)
    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(path: Path) -> bytes:
        if path.name in {"manifest.json", "manifest.sha256"}:
            raise AssertionError("manifest path reopened")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)

    report = verify_module.verify_restored_truth(staging)

    assert report.ok


def _copy_installer_to_isolated_project(tmp_path: Path) -> tuple[Path, Path]:
    assert INSTALLER_SOURCE.exists(), "Install-Restic.ps1 is not implemented"
    project = (tmp_path / "project").resolve()
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    installer = scripts / "Install-Restic.ps1"
    shutil.copy2(INSTALLER_SOURCE, installer)
    return project, installer


def _run_wrapper(tmp_path: Path, body: str) -> subprocess.CompletedProcess[str]:
    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("PowerShell 7 is unavailable")
    wrapper = tmp_path / f"wrapper-{uuid.uuid4().hex}.ps1"
    wrapper.write_text(body, encoding="utf-8")
    return subprocess.run(
        [pwsh, "-NoProfile", "-NonInteractive", "-File", str(wrapper)],
        capture_output=True,
        text=True,
        check=False,
    )


def _ps_literal(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def _installer_native_anchor_source() -> str:
    script = INSTALLER_SOURCE.read_text(encoding="utf-8")
    prefix = "Add-Type -TypeDefinition @'\n"
    start = script.index(prefix) + len(prefix)
    end = script.index("\n'@", start)
    return script[start:end]


def _installer_function_source(name: str) -> str:
    script = INSTALLER_SOURCE.read_text(encoding="utf-8")
    start = script.index(f"function {name} {{")
    cursor = start
    depth = 0
    opened = False
    while cursor < len(script):
        character = script[cursor]
        if character == "{":
            depth += 1
            opened = True
        elif character == "}":
            depth -= 1
            if opened and depth == 0:
                return script[start : cursor + 1]
        cursor += 1
    raise AssertionError(f"PowerShell function is not balanced: {name}")


def _official_runtime_artifacts() -> tuple[Path, Path]:
    archive = PROJECT_RESTIC_ROOT / "restic_0.19.1_windows_amd64.zip"
    executable = PROJECT_RESTIC
    if not archive.is_file() or not executable.is_file():
        pytest.skip("pinned project-local restic runtime is unavailable")
    if _digest(archive.read_bytes()) != OFFICIAL_ARCHIVE_SHA256:
        pytest.skip("project-local restic archive does not match the reviewed pin")
    if _digest(executable.read_bytes()) != OFFICIAL_EXECUTABLE_SHA256:
        pytest.skip("project-local restic executable does not match the reviewed pin")
    return archive, executable


def test_installer_uses_only_official_uri_and_rejects_bad_hash_before_extract(
    tmp_path: Path,
) -> None:
    _project, installer = _copy_installer_to_isolated_project(tmp_path)
    bad_archive = (tmp_path / "bad-restic.zip").resolve()
    bad_archive.write_bytes(bytes((1, 2, 3, 4)))
    extract_marker = tmp_path / "extract-called.txt"
    completed = _run_wrapper(
        tmp_path,
        f"""
function Expand-Archive {{
    param([string]$LiteralPath, [string]$DestinationPath)
    [IO.File]::WriteAllText({_ps_literal(extract_marker)}, 'called')
}}
& {_ps_literal(installer)} -InstallerTestArchivePath {_ps_literal(bad_archive)}
""",
    )
    assert completed.returncode != 0
    assert OFFICIAL_URI in installer.read_text(encoding="utf-8")
    assert not extract_marker.exists(), "installer extracted an unverified archive"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native handle contract")
def test_installer_native_anchor_disposes_handle_when_query_fails(tmp_path: Path) -> None:
    source = _installer_native_anchor_source().replace(
        "public sealed class ResticInstallerNativeAnchor : IDisposable {",
        "public sealed class ResticInstallerNativeAnchor : IDisposable { public static object Leaked; public static bool InjectQueryFailure = true; public static bool LeakedHandleClosed() { var value = (ResticInstallerNativeAnchor)Leaked; return value == null || value.Handle == null || value.Handle.IsClosed; }",
        1,
    )
    query = "            value.PopulateAndValidate(directory);"
    injection_point = source.rfind(query)
    assert injection_point >= 0
    source = source[:injection_point] + (
        '            if (InjectQueryFailure) { Leaked = value; throw new InvalidOperationException("injected query failure"); }\n'
        + query
        + source[injection_point + len(query) :]
    )
    assert "injected query failure" in source
    original = (tmp_path / "anchor-query-failure.txt").resolve()
    moved = original.with_name("anchor-query-failure-moved.txt")
    original.write_text("owned", encoding="utf-8")
    completed = _run_wrapper(
        tmp_path,
        f"""
$ErrorActionPreference = 'Stop'
$source = @'
{source}
'@
Add-Type -TypeDefinition $source
try {{ [ResticInstallerNativeAnchor]::Open({_ps_literal(original)}, $false) | Out-Null }} catch {{ }}
if (-not [ResticInstallerNativeAnchor]::LeakedHandleClosed()) {{ throw 'native query failure leaked its raw handle' }}
[IO.File]::Move({_ps_literal(original)}, {_ps_literal(moved)})
Write-Output 'MOVED'
""",
    )

    assert completed.returncode == 0, completed.stderr
    assert "MOVED" in completed.stdout
    assert moved.read_text(encoding="utf-8") == "owned"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process lifecycle contract")
def test_installer_version_output_overflow_terminates_and_reaps_process(
    tmp_path: Path,
) -> None:
    compiler = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
    if not compiler.is_file():
        pytest.skip("Windows C# compiler is unavailable")
    pid_path = (tmp_path / "noisy.pid").resolve()
    source_path = (tmp_path / "Noisy.cs").resolve()
    executable = (tmp_path / "noisy.exe").resolve()
    source_path.write_text(
        "using System; using System.Diagnostics; using System.IO; "
        "public static class Noisy { public static int Main(string[] args) { "
        f'File.WriteAllText(@"{str(pid_path).replace(chr(34), chr(34) * 2)}", '
        "Process.GetCurrentProcess().Id.ToString()); byte[] body = new byte[8192]; "
        "for (int i = 0; i < body.Length; i++) body[i] = 120; "
        "Stream output = Console.OpenStandardOutput(); while (true) { "
        "output.Write(body, 0, body.Length); output.Flush(); } } }",
        encoding="utf-8",
    )
    compiled = subprocess.run(
        [str(compiler), "/nologo", f"/out:{executable}", str(source_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert compiled.returncode == 0, compiled.stderr
    function_source = _installer_function_source("Assert-ResticVersion")
    native_source = _installer_native_anchor_source()
    completed = _run_wrapper(
        tmp_path,
        f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{native_source}
'@
Add-Type -TypeDefinition $NativeSource
function Assert-NoLinkOrReparse {{ param([string]$LiteralPath) }}
{function_source}
$Timer = [Diagnostics.Stopwatch]::StartNew()
$Caught = $null
try {{ Assert-ResticVersion -Executable {_ps_literal(executable)} }} catch {{ $Caught = $_ }}
$Timer.Stop()
if ($null -eq $Caught) {{ throw 'noisy executable unexpectedly passed' }}
if ($Timer.Elapsed.TotalSeconds -ge 5) {{ throw "output overflow was not terminated promptly: $($Timer.Elapsed.TotalSeconds)" }}
Start-Sleep -Milliseconds 200
$NoisyPid = [int][IO.File]::ReadAllText({_ps_literal(pid_path)})
if ($null -ne (Get-Process -Id $NoisyPid -ErrorAction SilentlyContinue)) {{ throw 'noisy process was not reaped' }}
Write-Output 'OVERFLOW_REAPED'
""",
    )

    assert completed.returncode == 0, completed.stderr
    assert "OVERFLOW_REAPED" in completed.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object contract")
def test_installer_job_kills_descendant_when_process_kill_methods_fail(
    tmp_path: Path,
) -> None:
    compiler = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
    if not compiler.is_file():
        pytest.skip("Windows C# compiler is unavailable")
    child_pid = (tmp_path / "descendant.pid").resolve()
    source_path = (tmp_path / "Descendant.cs").resolve()
    executable = (tmp_path / "descendant.exe").resolve()
    escaped_pid = str(child_pid).replace(chr(34), chr(34) * 2)
    source_path.write_text(
        "using System; using System.Diagnostics; using System.IO; using System.Threading; "
        "public static class Descendant { public static int Main(string[] args) { "
        f'if (args.Length > 0) {{ File.WriteAllText(@"{escaped_pid}", '
        "Process.GetCurrentProcess().Id.ToString()); Thread.Sleep(Timeout.Infinite); return 0; } "
        "var start = new ProcessStartInfo(Process.GetCurrentProcess().MainModule.FileName, \"child\"); "
        "start.UseShellExecute = false; Process.Start(start); "
        f'var deadline = DateTime.UtcNow.AddSeconds(8); int descendantPid; while (true) {{ '
        f'string value = null; try {{ value = File.ReadAllText(@"{escaped_pid}"); }} catch (IOException) {{ }} '
        "if (Int32.TryParse(value, out descendantPid) && descendantPid > 0) break; "
        "if (DateTime.UtcNow >= deadline) return 17; Thread.Sleep(25); } "
        "Console.Out.Write(new string('x', 8192)); Console.Out.Flush(); "
        "Thread.Sleep(Timeout.Infinite); return 0; } }",
        encoding="utf-8",
    )
    compiled = subprocess.run(
        [str(compiler), "/nologo", f"/out:{executable}", str(source_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert compiled.returncode == 0, compiled.stderr
    native_source = _installer_native_anchor_source()
    completed = _run_wrapper(
        tmp_path,
        f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{native_source}
'@
Add-Type -TypeDefinition $NativeSource
$StartInfo = [Diagnostics.ProcessStartInfo]::new()
$StartInfo.FileName = {_ps_literal(executable)}
$StartInfo.UseShellExecute = $false
$StartInfo.CreateNoWindow = $true
$StartInfo.RedirectStandardOutput = $true
$StartInfo.RedirectStandardError = $true
[ResticInstallerProcessRunner]::InjectProcessKillFailure = $true
$Result = [ResticInstallerProcessRunner]::Run($StartInfo, 10000, 4096)
if (-not $Result.OutputTruncated) {{ throw 'descendant readiness did not trigger bounded cleanup' }}
if (-not (Test-Path -LiteralPath {_ps_literal(child_pid)})) {{ throw 'descendant did not start' }}
$ChildPid = 0
if (-not [int]::TryParse([IO.File]::ReadAllText({_ps_literal(child_pid)}), [ref]$ChildPid) -or $ChildPid -le 0) {{
    throw 'descendant readiness PID was incomplete'
}}
$ExitDeadline = [DateTime]::UtcNow.AddSeconds(5)
while ($null -ne (Get-Process -Id $ChildPid -ErrorAction SilentlyContinue) -and [DateTime]::UtcNow -lt $ExitDeadline) {{
    Start-Sleep -Milliseconds 25
}}
if ($null -ne (Get-Process -Id $ChildPid -ErrorAction SilentlyContinue)) {{ throw 'Job Object left descendant alive' }}
Write-Output 'JOB_DESCENDANT_REAPED'
""",
    )

    assert completed.returncode == 0, completed.stderr
    assert "JOB_DESCENDANT_REAPED" in completed.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="Windows suspended process contract")
def test_installer_assignment_failure_never_executes_uncontained_target(
    tmp_path: Path,
) -> None:
    compiler = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
    if not compiler.is_file():
        pytest.skip("Windows C# compiler is unavailable")
    marker = (tmp_path / "uncontained-executed.txt").resolve()
    source_path = (tmp_path / "Immediate.cs").resolve()
    executable = (tmp_path / "immediate.exe").resolve()
    escaped_marker = str(marker).replace(chr(34), chr(34) * 2)
    source_path.write_text(
        "using System.IO; public static class Immediate { public static int Main() { "
        f'File.WriteAllText(@"{escaped_marker}", "executed"); return 0; }} }}',
        encoding="utf-8",
    )
    compiled = subprocess.run(
        [str(compiler), "/nologo", f"/out:{executable}", str(source_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert compiled.returncode == 0, compiled.stderr
    source = _installer_native_anchor_source().replace(
        "public static class ResticInstallerProcessRunner {",
        "public static class ResticInstallerProcessRunner { public static bool TestAssignmentFaultReached = false;",
        1,
    )
    needles = (
        "            if (!AssignProcessToJobObject(job, process.Handle)) {",
        "            if (!AssignProcessToJobObject(job, processHandle)) {",
    )
    for needle in needles:
        if needle in source:
            source = source.replace(
                needle,
                "            TestAssignmentFaultReached = true;\n"
                "            Thread.Sleep(500);\n"
                + needle.replace("if (", "if (true || ", 1),
                1,
            )
            break
    else:
        raise AssertionError("job assignment seam is missing")
    completed = _run_wrapper(
        tmp_path,
        f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{source}
'@
Add-Type -TypeDefinition $NativeSource
$StartInfo = [Diagnostics.ProcessStartInfo]::new()
$StartInfo.FileName = {_ps_literal(executable)}
$StartInfo.UseShellExecute = $false
$StartInfo.CreateNoWindow = $true
$StartInfo.RedirectStandardOutput = $true
$StartInfo.RedirectStandardError = $true
$Caught = $null
try {{ [ResticInstallerProcessRunner]::Run($StartInfo, 2000, 4096) | Out-Null }} catch {{ $Caught = $_ }}
if (-not [ResticInstallerProcessRunner]::TestAssignmentFaultReached) {{ throw 'forced assignment seam was not reached' }}
if ($null -eq $Caught -or $Caught.Exception.Message -notmatch 'job assignment failed') {{ throw 'forced assignment seam did not report its exact failure' }}
Start-Sleep -Milliseconds 200
if (Test-Path -LiteralPath {_ps_literal(marker)}) {{ throw 'uncontained target executed before Job assignment' }}
Write-Output 'UNCONTAINED_TARGET_NEVER_EXECUTED'
""",
    )

    assert completed.returncode == 0, completed.stderr
    assert "UNCONTAINED_TARGET_NEVER_EXECUTED" in completed.stdout


def _instrument_pipe_wrapper_fault(source: str, stream: str, stage: str) -> str:
    close_declaration = (
        '    [DllImport("kernel32.dll", SetLastError = true)]\n'
        "    private static extern bool CloseHandle(IntPtr handle);"
    )
    close_instrumentation = (
        '    [DllImport("kernel32.dll", EntryPoint = "CloseHandle", SetLastError = true)]\n'
        "    private static extern bool CloseHandleNative(IntPtr handle);\n"
        "    public static SafeFileHandle TestTransferredSafe;\n"
        "    public static FileStream TestTransferredStream;\n"
        "    public static IntPtr TestTransferredRaw = IntPtr.Zero;\n"
        "    public static int TestTransferredRawCloseCount = 0;\n"
        "    public static bool TestInjectWrapperFailure = true;\n"
        "    public static bool TestTransferredSafeClosed() { return TestTransferredSafe != null && TestTransferredSafe.IsClosed; }\n"
        "    public static void CleanupTransferredTestOwner() { if (TestTransferredStream != null) TestTransferredStream.Dispose(); if (TestTransferredSafe != null) TestTransferredSafe.Dispose(); }\n"
        "    private static bool CloseHandle(IntPtr handle) {\n"
        "        if (handle != IntPtr.Zero && handle == TestTransferredRaw) { TestTransferredRawCloseCount++; return true; }\n"
        "        return CloseHandleNative(handle);\n"
        "    }"
    )
    assert close_declaration in source
    source = source.replace(close_declaration, close_instrumentation, 1)

    new_call = f'            {stream}Reader = CreatePipeReader(ref {stream}Read, "{stream}");'
    old_call = (
        f"            {stream}Reader = new StreamReader(new FileStream(new SafeFileHandle({stream}Read, true), "
        "FileAccess.Read, 4096, false), Encoding.UTF8, true, 1024, false);"
    )
    if new_call in source:
        safe_needle = (
            "            safeHandle = new SafeFileHandle(rawHandle, true);\n"
            "            rawHandle = IntPtr.Zero;"
        )
        assert safe_needle in source
        if stage == "safe-handle":
            injection = (
                safe_needle
                + f'\n        if (TestInjectWrapperFailure && label == "{stream}") {{ TestTransferredSafe = safeHandle; '
                "TestTransferredRaw = safeHandle.DangerousGetHandle(); "
                'throw new InvalidOperationException("injected safe-handle wrapper failure"); }'
            )
            return source.replace(safe_needle, injection, 1)
        stream_needle = (
            "            fileStream = new FileStream(safeHandle, FileAccess.Read, 4096, false);\n"
            "            safeHandle = null;"
        )
        assert stream_needle in source
        injection = (
            stream_needle
            + f'\n            if (TestInjectWrapperFailure && label == "{stream}") {{ TestTransferredStream = fileStream; '
            "TestTransferredSafe = fileStream.SafeFileHandle; TestTransferredRaw = TestTransferredSafe.DangerousGetHandle(); "
            'throw new InvalidOperationException("injected stream-reader wrapper failure"); }'
        )
        return source.replace(stream_needle, injection, 1)

    assert old_call in source
    if stage == "safe-handle":
        old_injection = (
            f"            if (TestInjectWrapperFailure) {{ TestTransferredSafe = new SafeFileHandle({stream}Read, true);\n"
            f"                TestTransferredRaw = {stream}Read;\n"
            '                throw new InvalidOperationException("injected safe-handle wrapper failure"); }\n'
            + old_call
        )
    else:
        old_injection = (
            f"            if (TestInjectWrapperFailure) {{ TestTransferredSafe = new SafeFileHandle({stream}Read, true);\n"
            "                TestTransferredStream = new FileStream(TestTransferredSafe, FileAccess.Read, 4096, false);\n"
            f"                TestTransferredRaw = {stream}Read;\n"
            '                throw new InvalidOperationException("injected stream-reader wrapper failure"); }\n'
            + old_call
        )
    return source.replace(old_call, old_injection, 1)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows pipe ownership contract")
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.parametrize("stage", ["safe-handle", "stream-reader"])
def test_installer_pipe_wrapper_failure_has_one_owner_and_no_raw_reclose(
    tmp_path: Path, stream: str, stage: str
) -> None:
    source = _instrument_pipe_wrapper_fault(
        _installer_native_anchor_source(), stream, stage
    )
    completed = _run_wrapper(
        tmp_path,
        f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{source}
'@
Add-Type -TypeDefinition $NativeSource
$StartInfo = [Diagnostics.ProcessStartInfo]::new()
$StartInfo.FileName = "$env:SystemRoot\\System32\\where.exe"
$StartInfo.UseShellExecute = $false
$StartInfo.CreateNoWindow = $true
$StartInfo.RedirectStandardOutput = $true
$StartInfo.RedirectStandardError = $true
$Caught = $null
try {{ [ResticInstallerProcessRunner]::Run($StartInfo, 2000, 4096) | Out-Null }} catch {{ $Caught = $_ }}
$SafeClosed = [ResticInstallerProcessRunner]::TestTransferredSafeClosed()
$RawCloseCount = [ResticInstallerProcessRunner]::TestTransferredRawCloseCount
[ResticInstallerProcessRunner]::CleanupTransferredTestOwner()
if ($null -eq $Caught -or $Caught.Exception.Message -notmatch 'injected .* wrapper failure') {{ throw 'wrapper fault did not reach the intended ownership seam' }}
if (-not $SafeClosed) {{ throw 'wrapper fault leaked the transferred SafeFileHandle owner' }}
if ($RawCloseCount -ne 0) {{ throw "wrapper fault reclosed a raw handle after SafeFileHandle ownership: $RawCloseCount" }}
Write-Output 'PIPE_WRAPPER_SINGLE_OWNER'
""",
    )

    assert completed.returncode == 0, completed.stderr
    assert "PIPE_WRAPPER_SINGLE_OWNER" in completed.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native installer contract")
def test_installer_native_anchor_atomically_creates_and_holds_child_directory(
    tmp_path: Path,
) -> None:
    parent = (tmp_path / "anchored-parent").resolve()
    moved = parent.with_name("anchored-parent-moved")
    parent.mkdir()
    source = _installer_native_anchor_source()
    completed = _run_wrapper(
        tmp_path,
        f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{source}
'@
Add-Type -TypeDefinition $NativeSource
$Parent = [ResticInstallerNativeAnchor]::Open({_ps_literal(parent)}, $true)
$Child = $null
try {{
    $Child = [ResticInstallerNativeAnchor]::CreateChildDirectory($Parent, 'child')
    $Blocked = $false
    try {{ [IO.Directory]::Move({_ps_literal(parent)}, {_ps_literal(moved)}) }} catch {{ $Blocked = $true }}
    if (-not $Blocked) {{ throw 'held ancestor was renamed' }}
    $Child.DeleteOwned()
}} finally {{
    if ($null -ne $Child) {{ $Child.Dispose() }}
    $Parent.Dispose()
}}
[IO.Directory]::Move({_ps_literal(parent)}, {_ps_literal(moved)})
Write-Output 'ATOMIC_CHILD_HELD'
""",
    )

    assert completed.returncode == 0, completed.stderr
    assert "ATOMIC_CHILD_HELD" in completed.stdout
    assert moved.is_dir()
    assert not (moved / "child").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native installer contract")
def test_installer_relative_child_anchor_does_not_share_delete(tmp_path: Path) -> None:
    parent = (tmp_path / "stable-parent").resolve()
    parent.mkdir()
    child = parent / "runtime"
    moved = parent / "runtime-moved"
    source = _installer_native_anchor_source()
    completed = _run_wrapper(
        tmp_path,
        f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{source}
'@
Add-Type -TypeDefinition $NativeSource
$Parent = [ResticInstallerNativeAnchor]::Open({_ps_literal(parent)}, $true)
$Child = $null
try {{
    $Child = [ResticInstallerNativeAnchor]::OpenOrCreateChildDirectory($Parent, 'runtime')
    $Blocked = $false
    try {{ [IO.Directory]::Move({_ps_literal(child)}, {_ps_literal(moved)}) }} catch {{ $Blocked = $true }}
    if (-not $Blocked) {{ throw 'held relative child shared DELETE and was renamed' }}
}} finally {{
    if ($null -ne $Child) {{ $Child.Dispose() }}
    $Parent.Dispose()
}}
Write-Output 'RELATIVE_CHILD_STABLE'
""",
    )

    assert completed.returncode == 0, completed.stderr
    assert "RELATIVE_CHILD_STABLE" in completed.stdout
    assert child.is_dir()
    assert not moved.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native installer contract")
def test_installer_relative_acquisition_disposes_child_on_postcheck_failure(
    tmp_path: Path,
) -> None:
    source = _installer_native_anchor_source().replace(
        "public sealed class ResticInstallerNativeAnchor : IDisposable {",
        "public sealed class ResticInstallerNativeAnchor : IDisposable { public static ResticInstallerNativeAnchor Leaked; public static bool LeakedHandleClosed() { return Leaked == null || Leaked.Handle == null || Leaked.Handle.IsClosed; }",
        1,
    )
    needle = (
        "            parent.Recheck();\n"
        "            return value;\n"
        "        }\n"
        "        catch { value.Dispose(); throw; }\n"
        "    }\n"
        "    public static ResticInstallerNativeAnchor OpenChildDirectory"
    )
    replacement = (
        "            Leaked = value;\n"
        "            throw new InvalidOperationException(\"injected post-acquisition failure\");\n"
        "        }\n"
        "        catch { value.Dispose(); throw; }\n"
        "    }\n"
        "    public static ResticInstallerNativeAnchor OpenChildDirectory"
    )
    assert needle in source
    source = source.replace(needle, replacement, 1)
    parent = (tmp_path / "postcheck-parent").resolve()
    parent.mkdir()
    completed = _run_wrapper(
        tmp_path,
        f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{source}
'@
Add-Type -TypeDefinition $NativeSource
$Parent = [ResticInstallerNativeAnchor]::Open({_ps_literal(parent)}, $true)
try {{ [ResticInstallerNativeAnchor]::CreateChildDirectory($Parent, 'child') | Out-Null }} catch {{ }}
if (-not [ResticInstallerNativeAnchor]::LeakedHandleClosed()) {{ throw 'post-acquisition failure leaked child handle' }}
$Parent.Dispose()
Write-Output 'POSTCHECK_CLOSED'
""",
    )

    assert completed.returncode == 0, completed.stderr
    assert "POSTCHECK_CLOSED" in completed.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="Windows stream ownership contract")
def test_installer_stream_final_handle_is_disposed_when_parent_recheck_fails(
    tmp_path: Path,
) -> None:
    source = _installer_native_anchor_source().replace(
        "public sealed class ResticInstallerNativeAnchor : IDisposable {",
        "public sealed class ResticInstallerNativeAnchor : IDisposable { public static ResticInstallerNativeAnchor LeakedFinal; public static bool LeakedFinalClosed() { return LeakedFinal == null || LeakedFinal.Handle == null || LeakedFinal.Handle.IsClosed; }",
        1,
    )
    needle = next(
        (
            candidate
            for candidate in (
                "                    parent.Recheck();\n                    return finalValue;",
                "                parent.Recheck();\n                return finalValue;",
            )
            if candidate in source
        ),
        None,
    )
    assert needle is not None
    source = source.replace(
        needle,
        '                    LeakedFinal = finalValue;\n                    throw new InvalidOperationException("injected final parent failure");',
        1,
    )
    parent = (tmp_path / "stream-final-parent").resolve()
    parent.mkdir()
    leaf = parent / "owned.bin"
    moved = parent / "owned-moved.bin"
    completed = _run_wrapper(
        tmp_path,
        f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{source}
'@
Add-Type -TypeDefinition $NativeSource
$Parent = [ResticInstallerNativeAnchor]::Open({_ps_literal(parent)}, $true)
try {{ [ResticInstallerNativeAnchor]::CreateChildFile($Parent, 'owned.bin', [byte[]](1,2,3)) | Out-Null }} catch {{ }}
if (-not [ResticInstallerNativeAnchor]::LeakedFinalClosed()) {{ throw 'final acquired stream handle leaked' }}
$Parent.Dispose()
[IO.File]::Move({_ps_literal(leaf)}, {_ps_literal(moved)})
Write-Output 'FINAL_STREAM_HANDLE_CLOSED'
""",
    )

    assert completed.returncode == 0, completed.stderr
    assert "FINAL_STREAM_HANDLE_CLOSED" in completed.stdout
    assert moved.read_bytes() == bytes((1, 2, 3))


def test_installer_streams_download_into_held_create_new_leaf() -> None:
    script = INSTALLER_SOURCE.read_text(encoding="utf-8")

    assert "Invoke-WebRequest -Uri $Uri -OutFile" not in script
    assert "DownloadToChild" in script
    assert "FileCreate" in _installer_native_anchor_source()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows held download contract")
def test_installer_bounded_download_returns_unrenameable_exact_leaf(
    tmp_path: Path,
) -> None:
    served = (tmp_path / "served").resolve()
    served.mkdir()
    body = b"bounded held download"
    (served / "archive.bin").write_bytes(body)
    handler = lambda *args, **kwargs: http.server.SimpleHTTPRequestHandler(  # noqa: E731
        *args, directory=str(served), **kwargs
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    parent = (tmp_path / "download-parent").resolve()
    parent.mkdir()
    target = parent / "download.bin"
    moved = parent / "download-moved.bin"
    source = _installer_native_anchor_source()
    try:
        completed = _run_wrapper(
            tmp_path,
            f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{source}
'@
Add-Type -TypeDefinition $NativeSource
$Parent = [ResticInstallerNativeAnchor]::Open({_ps_literal(parent)}, $true)
$Leaf = $null
try {{
    $Leaf = [ResticInstallerNativeAnchor]::DownloadToChild($Parent, 'download.bin', 'http://127.0.0.1:{server.server_port}/archive.bin', 1024)
    $Blocked = $false
    try {{ [IO.File]::Move({_ps_literal(target)}, {_ps_literal(moved)}) }} catch {{ $Blocked = $true }}
    if (-not $Blocked) {{ throw 'download leaf was renameable before validation' }}
    $Leaf.Recheck()
}} finally {{
    if ($null -ne $Leaf) {{ $Leaf.Dispose() }}
    $Parent.Dispose()
}}
Write-Output 'HELD_DOWNLOAD_OK'
""",
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert completed.returncode == 0, completed.stderr
    assert "HELD_DOWNLOAD_OK" in completed.stdout
    assert target.read_bytes() == body
    assert not moved.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows bounded download contract")
def test_installer_download_total_deadline_cancels_drip_body_and_releases_leaf(
    tmp_path: Path,
) -> None:
    class DripHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", "3")
            self.end_headers()
            for _index in range(3):
                try:
                    self.wfile.write(b"x")
                    self.wfile.flush()
                except OSError:
                    break
                time.sleep(0.5)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), DripHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    parent = (tmp_path / "deadline-parent").resolve()
    parent.mkdir()
    target = parent / "download.bin"
    moved = parent / "download-moved.bin"
    source = _installer_native_anchor_source()
    old_signature = "string name, string uri, long maximumBytes) {"
    if old_signature in source:
        source = source.replace(
            old_signature,
            "string name, string uri, long maximumBytes, int timeoutMilliseconds = 30000) {",
            1,
        )
    try:
        completed = _run_wrapper(
            tmp_path,
            f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{source}
'@
Add-Type -TypeDefinition $NativeSource
$Parent = [ResticInstallerNativeAnchor]::Open({_ps_literal(parent)}, $true)
$Leaf = $null
$Caught = $null
try {{ $Leaf = [ResticInstallerNativeAnchor]::DownloadToChild($Parent, 'download.bin', 'http://127.0.0.1:{server.server_port}/', 1024, 300) }} catch {{ $Caught = $_ }}
if ($null -ne $Leaf) {{ $Leaf.Dispose() }}
if ($null -eq $Caught -or $Caught.Exception.Message -notmatch 'timed out') {{ throw 'drip body did not produce the bounded timeout error' }}
$Parent.Dispose()
[IO.File]::Move({_ps_literal(target)}, {_ps_literal(moved)})
Write-Output 'DOWNLOAD_DEADLINE_RELEASED'
""",
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert completed.returncode == 0, completed.stderr
    assert "DOWNLOAD_DEADLINE_RELEASED" in completed.stdout
    assert moved.is_file()


def _installer_write_fault_source() -> str:
    """Replace unsafe OS fault boundaries, never the ownership/orchestration code.

    The model keeps real allocated memory, events and the real acquired file
    handle. No disk write is submitted; a broken driver cannot safely be induced
    in a test. Allocation/free and queue instrumentation observes lifetime only.
    """
    source = _installer_native_anchor_source()
    anchor_start = source.index("public sealed class ResticInstallerNativeAnchor")
    prefix, anchor = source[:anchor_start], source[anchor_start:]
    for name, arguments in (
        ("WriteFile", "raw, buffer, bytesToWrite, overlapped"),
        ("GetOverlappedResult", "raw, overlapped, out bytesTransferred"),
        ("CancelIoEx", "raw, overlapped"),
        ("WaitForSingleObject", "handle, milliseconds"),
    ):
        pattern = (
            r'\[DllImport\("kernel32.dll", SetLastError = true\)\]\s+'
            rf"private static extern (bool|uint) {name}\((.*?)\);"
        )

        def replace_boundary(match: re.Match[str]) -> str:
            signature = match[2]
            raw = (
                "handle.DangerousGetHandle()"
                if "SafeFileHandle handle" in signature
                else "handle"
            )
            return (
                f"private static {match[1]} {name}({signature}) {{ "
                f"return InstallerWriteFault.{name}({arguments.replace('raw', raw)}); }}"
            )

        anchor, count = re.subn(pattern, replace_boundary, anchor, flags=re.DOTALL)
        assert count == 1, f"native fault boundary {name} is not unique"

    start = anchor.index("private sealed class", anchor.index("private static ResticInstallerNativeAnchor FromHandle"))
    end = anchor.index("private static ResticInstallerNativeAnchor CreateChildFromStream", start)
    owned_write = anchor[start:end]
    for native, boundary in (
        ("Marshal.AllocHGlobal(", "InstallerWriteFault.Allocate("),
        ("Marshal.FreeHGlobal(", "InstallerWriteFault.Free("),
        ("CreateEventW(", "InstallerWriteFault.CreateEvent("),
        ("CloseHandle(", "InstallerWriteFault.CloseEvent("),
        ("ThreadPool.QueueUserWorkItem(", "InstallerWriteFault.Queue("),
        ("File.DangerousRelease()", "InstallerWriteFault.ReleaseFile(File)"),
        ("new ManualResetEvent(false)", "InstallerWriteFault.CreateLegacyGate()"),
    ):
        owned_write = owned_write.replace(native, boundary)
    anchor = anchor[:start] + owned_write + anchor[end:]
    return prefix + anchor + r'''

// Test-only native fault model. Real installer allocation/ownership code runs.
public static class InstallerWriteFault {
    public static string Mode;
    public static int Writes, Cancels, WaitFailures, Allocated, Freed, EventsCreated, EventsClosed, LeaseReleases;
    public static bool Pending, Hazard;
    public static readonly Exception DispatchError = new NotSupportedException("modeled failure after enqueue");
    public static ManualResetEvent WorkerDone = new ManualResetEvent(false);
    public static ManualResetEvent DispatchGate = new ManualResetEvent(false);
    private static ManualResetEvent FinishGate = new ManualResetEvent(false);
    private static ManualResetEvent StageReached = new ManualResetEvent(false);
    private static ManualResetEvent LegacyGate;
    private static object Sync = new object();
    private static HashSet<IntPtr> Memory = new HashSet<IntPtr>();
    private static HashSet<IntPtr> Events = new HashSet<IntPtr>();
    private static IntPtr File, Buffer, Overlapped, Event;
    private static uint Bytes;
    private static bool Aborted;
    private static int Polls;
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint GetFileType(IntPtr handle);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetEvent(IntPtr handle);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateEventW(IntPtr attributes, bool manualReset, bool initialState, string name);
    public static IntPtr Allocate(int size) {
        if (Mode == "allocation_failure" && Allocated == 1) throw new OutOfMemoryException("modeled allocation failure");
        if (Mode.StartsWith("post_allocated_") && Allocated == 1) {
            // Buffer and event already belong to the admitted callback; it has
            // not returned from the OVERLAPPED allocation or reserved a write.
            StageReached.Set();
            if (!DispatchGate.WaitOne(5000)) throw new InvalidOperationException("allocation barrier not released");
        }
        IntPtr memory = Marshal.AllocHGlobal(size);
        lock (Sync) { Memory.Add(memory); Allocated++; }
        return memory;
    }
    public static void Free(IntPtr memory) {
        bool owned;
        lock (Sync) {
            owned = Memory.Remove(memory);
            if (Pending || !owned) Hazard = true;
            Freed++;
        }
        if (owned) Marshal.FreeHGlobal(memory); // Detect a double free without performing it.
    }
    public static IntPtr CreateEvent(IntPtr attributes, bool manualReset, bool initialState, string name) {
        if (Mode == "event_failure") { Marshal.SetLastPInvokeError(8); return IntPtr.Zero; }
        IntPtr value = CreateEventW(attributes, manualReset, initialState, name);
        lock (Sync) { Events.Add(value); EventsCreated++; }
        return value;
    }
    public static bool CloseEvent(IntPtr value) {
        bool owned;
        lock (Sync) {
            owned = Events.Remove(value);
            if (Pending || !owned) Hazard = true;
            EventsClosed++;
        }
        return owned && CloseHandle(value);
    }
    public static void ReleaseFile(SafeFileHandle file) {
        Interlocked.Increment(ref LeaseReleases);
        file.DangerousRelease();
    }
    public static ManualResetEvent CreateLegacyGate() {
        LegacyGate = new ManualResetEvent(Mode == "inline_dispatch");
        return LegacyGate;
    }
    public static bool Queue(WaitCallback callback, object state) {
        if (Mode == "dispatch_throw") throw new NotSupportedException("modeled dispatch failure");
        if (Mode == "dispatch_false") return false;
        WaitCallback wrapped = delegate(object value) {
            try {
                if (Mode == "queued_cancel" || Mode.StartsWith("post_deferred_")) {
                    if (!DispatchGate.WaitOne(5000)) throw new InvalidOperationException("admission barrier not released");
                }
                callback(value);
            }
            finally { WorkerDone.Set(); }
        };
        if (Mode == "inline_dispatch") { wrapped(state); return true; }
        if (Mode.StartsWith("post_")) {
            if (Mode.StartsWith("post_completed_")) wrapped(state);
            else {
                if (!ThreadPool.QueueUserWorkItem(wrapped, state)) throw new InvalidOperationException("test callback was not queued");
                if (!Mode.StartsWith("post_deferred_") && !StageReached.WaitOne(5000)) {
                    throw new InvalidOperationException("test callback did not reach its native boundary");
                }
            }
            // Models the callback being visible before dispatch reports failure.
            if (Mode.EndsWith("_throw")) throw DispatchError;
            return false;
        }
        return ThreadPool.QueueUserWorkItem(wrapped, state);
    }
    public static bool WriteFile(IntPtr handle, IntPtr buffer, uint bytes, IntPtr overlapped) {
        lock (Sync) {
            File = handle; Buffer = buffer; Bytes = bytes; Overlapped = overlapped;
            Event = Marshal.ReadIntPtr(overlapped, IntPtr.Size * 2 + 8);
            Writes++; Pending = true;
        }
        if (Mode.StartsWith("post_pending_")) StageReached.Set();
        if (Mode.StartsWith("post_deferred_") || Mode.StartsWith("post_allocated_")) {
            // An incorrect late submit is recorded, never sent to the kernel.
            Complete(false);
            Marshal.SetLastPInvokeError(5);
            return false;
        }
        if (Mode == "blocked_submit") {
            FinishGate.WaitOne(2500); // Models WriteFile itself not returning to its native caller.
            Complete(false);
            return true;
        }
        if (Mode == "inline_dispatch" || Mode.StartsWith("post_completed_")) { Complete(false); return true; }
        Marshal.SetLastPInvokeError(997);
        return false;
    }
    private static bool ResourcesAlive() {
        return Memory.Contains(Buffer) && Memory.Contains(Overlapped) && Events.Contains(Event)
            && GetFileType(File) == 1 && Marshal.ReadByte(Buffer) == (byte)'x';
    }
    public static bool OutstandingIsSafe() {
        lock (Sync) { return Pending && ResourcesAlive() && Freed == 0 && EventsClosed == 0 && !Hazard; }
    }
    public static void Complete(bool aborted) {
        lock (Sync) {
            if (!Pending) return;
            if (!ResourcesAlive()) Hazard = true;
            Pending = false; Aborted = aborted;
            if (Events.Contains(Event)) SetEvent(Event);
        }
    }
    public static void Finish() {
        if (Mode != "blocked_submit") Complete(false);
        FinishGate.Set(); DispatchGate.Set();
    }
    public static bool GetOverlappedResult(IntPtr handle, IntPtr overlapped, out uint bytes) {
        bytes = Bytes;
        if (handle != File || overlapped != Overlapped) Hazard = true;
        if (Mode == "normal_complete" && Interlocked.Increment(ref Polls) > 2) Complete(false);
        if (Mode == "spontaneous_abort" && Interlocked.Increment(ref Polls) > 2) Complete(true);
        if (Mode == "terminal_error" && Interlocked.Increment(ref Polls) > 2) Complete(false);
        lock (Sync) {
            if (Pending) { Marshal.SetLastPInvokeError(Mode == "result_failure" ? 6 : 996); return false; }
            if (Aborted) { Marshal.SetLastPInvokeError(995); return false; }
            if (Mode == "terminal_error") { Marshal.SetLastPInvokeError(5); return false; }
            return true;
        }
    }
    public static bool CancelIoEx(IntPtr handle, IntPtr overlapped) {
        if (handle != File || overlapped != Overlapped) Hazard = true;
        Interlocked.Increment(ref Cancels);
        if (Mode == "blocked_cancel") FinishGate.WaitOne(2500);
        if (Mode == "pending_cancel") Complete(true);
        if (Mode == "cancel_race") { Complete(false); Marshal.SetLastPInvokeError(1168); return false; }
        if (Mode == "cancel_failure") { Marshal.SetLastPInvokeError(5); return false; }
        return true;
    }
    public static uint WaitForSingleObject(IntPtr handle, uint milliseconds) {
        if (handle != Event) Hazard = true;
        if ((Mode == "wait_failure" && WaitFailures == 0) || Mode == "repeated_wait_failure" ||
            (Mode == "cancel_wait_failure" && Cancels != 0)) {
            Interlocked.Increment(ref WaitFailures);
            Marshal.SetLastPInvokeError(6); return UInt32.MaxValue;
        }
        if (Mode == "normal_complete" && Interlocked.Increment(ref Polls) > 2) Complete(false);
        if (!Pending) return 0;
        Thread.Sleep((int)Math.Min(milliseconds, 10));
        return 258;
    }
    public static bool Balanced() {
        lock (Sync) {
            return Allocated == Freed && EventsCreated == EventsClosed && !Hazard
                && (LegacyGate == null || LegacyGate.SafeWaitHandle.IsClosed);
        }
    }
}
'''


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native write ownership contract")
@pytest.mark.parametrize(
    ("mode", "outcome", "outstanding", "writes"),
    [
        ("blocked_submit", "timeout", True, 1),
        ("normal_complete", "success", False, 1),
        ("pending_cancel", "timeout", False, 1),
        ("cancel_race", "timeout", False, 1),
        ("wait_failure", "failure", True, 1),
        ("repeated_wait_failure", "failure", True, 1),
        ("cancel_wait_failure", "timeout", True, 1),
        ("cancel_failure", "timeout", True, 1),
        ("blocked_cancel", "timeout", True, 1),
        ("result_failure", "failure", True, 1),
        ("spontaneous_abort", "failure", False, 1),
        ("terminal_error", "failure", False, 1),
        ("dispatch_false", "failure", False, 0),
        ("dispatch_throw", "failure", False, 0),
        ("queued_cancel", "timeout", False, 0),
        ("allocation_failure", "failure", False, 0),
        ("event_failure", "failure", False, 0),
        ("inline_dispatch", "success", False, 1),
        ("post_deferred_throw", "failure", False, 0),
        ("post_deferred_false", "failure", False, 0),
        ("post_pending_throw", "failure", True, 1),
        ("post_pending_false", "failure", True, 1),
        ("post_allocated_throw", "failure", False, 0),
        ("post_allocated_false", "failure", False, 0),
        ("post_completed_throw", "failure", False, 1),
        ("post_completed_false", "failure", False, 1),
    ],
)
def test_installer_download_native_operation_lifetime(
    tmp_path: Path, mode: str, outcome: str, outstanding: bool, writes: int
) -> None:
    # Breaks caught: caller-side WriteFile; early native free/handle close; treating
    # a failed wait as completion; failed dispatch/queued cancellation submitting
    # a write; rejection after enqueue/admission/reservation freeing another
    # owner's resources; and late completion changing the public dispatch error.
    source = _installer_write_fault_source()
    # A terminal-error control must reach Win32 error 5, not race a 250 ms
    # cancellation. Every actual deadline/blocked case retains the short token.
    timeout_ms = 5000 if mode.startswith("post_") or mode == "terminal_error" else 250

    class BodyHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = b"x"  # A single byte cannot be split across multiple writes.
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), BodyHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    parent = (tmp_path / "native-owner-parent").resolve()
    parent.mkdir()
    target = parent / "download.bin"
    moved = parent / "download-moved.bin"
    try:
        completed = _run_wrapper(
            tmp_path,
            f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{source}
'@
Add-Type -TypeDefinition $NativeSource
$Parent = [ResticInstallerNativeAnchor]::Open({_ps_literal(parent)}, $true)
[InstallerWriteFault]::Mode = '{mode}'
$Leaf = $null
$Caught = $null
$Timer = [Diagnostics.Stopwatch]::StartNew()
try {{ $Leaf = [ResticInstallerNativeAnchor]::DownloadToChild($Parent, 'download.bin', 'http://127.0.0.1:{server.server_port}/', 8192, {timeout_ms}) }} catch {{ $Caught = $_ }}
$Timer.Stop()
if ($null -ne $Leaf) {{ $Leaf.Dispose() }}
$Observation = [Diagnostics.Stopwatch]::StartNew()
while ($Observation.ElapsedMilliseconds -lt 1000) {{
    $NeedCancel = '{mode}' -in @('pending_cancel', 'cancel_race', 'cancel_wait_failure', 'cancel_failure', 'blocked_cancel') -and [InstallerWriteFault]::Cancels -eq 0
    $NeedWait = ('{mode}' -eq 'cancel_wait_failure' -and [InstallerWriteFault]::WaitFailures -eq 0) -or ('{mode}' -eq 'repeated_wait_failure' -and [InstallerWriteFault]::WaitFailures -lt 2)
    if (-not $NeedCancel -and -not $NeedWait) {{ break }}
    Start-Sleep -Milliseconds 10
}}
$WasSafe = [InstallerWriteFault]::OutstandingIsSafe()
$WritesAtReturn = [InstallerWriteFault]::Writes
$AllocatedAtReturn = [InstallerWriteFault]::Allocated
$FreedAtReturn = [InstallerWriteFault]::Freed
$EventsAtReturn = [InstallerWriteFault]::EventsCreated
$ClosedAtReturn = [InstallerWriteFault]::EventsClosed
$ReleasesAtReturn = [InstallerWriteFault]::LeaseReleases
$Blocked = $false
try {{ [IO.File]::Move({_ps_literal(target)}, {_ps_literal(moved)}) }} catch {{ $Blocked = $true }}
if (-not $Blocked) {{ [IO.File]::Move({_ps_literal(moved)}, {_ps_literal(target)}) }}
[InstallerWriteFault]::Finish()
$Watch = [Diagnostics.Stopwatch]::StartNew()
do {{
    $Balanced = [InstallerWriteFault]::Balanced()
    if ($Balanced) {{ break }}
    Start-Sleep -Milliseconds 10
}} while ($Watch.ElapsedMilliseconds -lt 3000)
[InstallerWriteFault]::DispatchGate.Set() | Out-Null
$WorkerExited = [InstallerWriteFault]::WorkerDone.WaitOne(1000)
$Parent.Dispose()
[IO.File]::Move({_ps_literal(target)}, {_ps_literal(moved)})
$Outcome = if ($null -eq $Caught) {{ 'success' }} elseif ($Caught.Exception.Message -match 'timed out') {{ 'timeout' }} else {{ 'failure' }}
$OriginalError = if ($null -ne $Caught) {{ $Caught.Exception }} else {{ $null }}
while ($null -ne $OriginalError -and $null -ne $OriginalError.InnerException) {{ $OriginalError = $OriginalError.InnerException }}
$NativeError = if ($OriginalError -is [ComponentModel.Win32Exception]) {{ $OriginalError.NativeErrorCode }} else {{ $null }}
@{{ elapsed_ms = $Timer.ElapsedMilliseconds; outcome = $Outcome; safe_pending = $WasSafe;
    rename_blocked = $Blocked; balanced = [InstallerWriteFault]::Balanced(); writes = [InstallerWriteFault]::Writes;
    writes_at_return = $WritesAtReturn; returned_leaf = ($null -ne $Leaf); worker_exited = $WorkerExited;
    allocations = [InstallerWriteFault]::Allocated; freed = [InstallerWriteFault]::Freed;
    events = [InstallerWriteFault]::EventsCreated; closed_events = [InstallerWriteFault]::EventsClosed;
    allocations_at_return = $AllocatedAtReturn; freed_at_return = $FreedAtReturn;
    events_at_return = $EventsAtReturn; closed_at_return = $ClosedAtReturn;
    releases_at_return = $ReleasesAtReturn; lease_releases = [InstallerWriteFault]::LeaseReleases;
    original_dispatch_error = [Object]::ReferenceEquals($OriginalError, [InstallerWriteFault]::DispatchError);
    invalid_dispatch_error = ($OriginalError -is [InvalidOperationException]);
    native_error = $NativeError;
    cancels = [InstallerWriteFault]::Cancels; wait_failures = [InstallerWriteFault]::WaitFailures;
    hazard = [InstallerWriteFault]::Hazard }} | ConvertTo-Json -Compress
""",
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["elapsed_ms"] < 1000, result
    assert result["outcome"] == outcome, result
    assert result["returned_leaf"] == (outcome == "success"), result
    if outstanding:
        assert result["safe_pending"] and result["rename_blocked"], result
    assert result["balanced"] and not result["hazard"], result
    assert result["writes"] == result["writes_at_return"] == writes, result
    if mode in {"pending_cancel", "cancel_race", "cancel_wait_failure", "cancel_failure", "blocked_cancel"}:
        assert result["cancels"] == 1, result
    if mode == "cancel_wait_failure":
        assert result["wait_failures"] > 0, result
    if mode == "repeated_wait_failure":
        assert result["wait_failures"] >= 2, result
    if mode == "queued_cancel":
        assert result["worker_exited"], result
    if mode == "terminal_error":
        assert result["native_error"] == 5, result
    if mode.startswith("post_"):
        assert result["worker_exited"] and result["lease_releases"] == 1, result
        assert result["original_dispatch_error"] == mode.endswith("_throw"), result
        if mode.endswith("_false"):
            assert result["invalid_dispatch_error"], result
        if mode.startswith("post_deferred_"):
            assert result["allocations"] == result["events"] == 0, result
            assert not result["rename_blocked"] and result["releases_at_return"] == 1, result
        elif mode.startswith("post_allocated_"):
            assert result["rename_blocked"] and result["releases_at_return"] == 0, result
            assert result["allocations_at_return"] == result["events_at_return"] == 1, result
            assert result["freed_at_return"] == result["closed_at_return"] == 0, result
        if not mode.startswith("post_deferred_"):
            assert result["allocations"] == result["freed"] == 2, result
            assert result["events"] == result["closed_events"] == 1, result
        if mode.startswith("post_pending_"):
            assert result["releases_at_return"] == 0, result
        elif mode.startswith("post_completed_"):
            assert not result["rename_blocked"] and result["releases_at_return"] == 1, result
    assert moved.is_file()


def test_installer_process_runner_requires_kill_on_close_job_containment() -> None:
    source = _installer_native_anchor_source()

    assert "CreateJobObject" in source
    assert "AssignProcessToJobObject" in source
    assert "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE" in source
    assert "TerminateJobObject" in source


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native installer contract")
def test_installer_handle_rename_and_delete_preserve_replacement_at_old_path(
    tmp_path: Path,
) -> None:
    source_parent = (tmp_path / "rename-source").resolve()
    destination_parent = (tmp_path / "rename-destination").resolve()
    source_parent.mkdir()
    destination_parent.mkdir()
    old_path = source_parent / "candidate"
    published = destination_parent / "0.19.1"
    sentinel = old_path / "foreign.keep"
    source = _installer_native_anchor_source()
    completed = _run_wrapper(
        tmp_path,
        f"""
$ErrorActionPreference = 'Stop'
$NativeSource = @'
{source}
'@
Add-Type -TypeDefinition $NativeSource
$SourceParent = [ResticInstallerNativeAnchor]::Open({_ps_literal(source_parent)}, $true)
$DestinationParent = [ResticInstallerNativeAnchor]::Open({_ps_literal(destination_parent)}, $true)
$Owned = $null
$Leaf = $null
try {{
    $Owned = [ResticInstallerNativeAnchor]::CreateChildDirectory($SourceParent, 'candidate')
    $Leaf = [ResticInstallerNativeAnchor]::CreateChildFile($Owned, 'owned.bin', [byte[]](1,2,3,4))
    $LeafIdentity = $Leaf.Identity
    $Leaf.Dispose()
    $Leaf = $null
    $Owned.RenameTo($DestinationParent, '0.19.1')
    $Leaf = [ResticInstallerNativeAnchor]::OpenChildFile($Owned, 'owned.bin')
    if ($Leaf.Identity -cne $LeafIdentity) {{ throw 'published child identity changed' }}
    [IO.Directory]::CreateDirectory({_ps_literal(old_path)}) | Out-Null
    [IO.File]::WriteAllText({_ps_literal(sentinel)}, 'foreign')
    $Leaf = $Leaf.ReopenFileForDeletion($Owned, 'owned.bin')
    $Leaf.DeleteOwned()
    $Leaf.Dispose()
    $Leaf = $null
    $Owned.DeleteOwned()
}} finally {{
    if ($null -ne $Leaf) {{ $Leaf.Dispose() }}
    if ($null -ne $Owned) {{ $Owned.Dispose() }}
    $DestinationParent.Dispose()
    $SourceParent.Dispose()
}}
if (Test-Path -LiteralPath {_ps_literal(published)}) {{ throw 'owned published directory survived deletion' }}
if ([IO.File]::ReadAllText({_ps_literal(sentinel)}) -cne 'foreign') {{ throw 'foreign replacement changed' }}
Write-Output 'HANDLE_MUTATION_SAFE'
""",
    )

    assert completed.returncode == 0, completed.stderr
    assert "HANDLE_MUTATION_SAFE" in completed.stdout
    assert sentinel.read_text(encoding="utf-8") == "foreign"
    assert not published.exists()


def test_installer_refuses_unexpected_existing_target_without_network(
    tmp_path: Path,
) -> None:
    project, installer = _copy_installer_to_isolated_project(tmp_path)
    target = project / ".runtime" / "tools" / "restic" / "0.19.1"
    target.mkdir(parents=True)
    keep = target / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    network_marker = tmp_path / "network-called.txt"
    completed = _run_wrapper(
        tmp_path,
        f"""
function Invoke-WebRequest {{
    [IO.File]::WriteAllText({_ps_literal(network_marker)}, 'called')
    throw 'network should not run'
}}
& {_ps_literal(installer)}
""",
    )
    assert completed.returncode != 0
    assert keep.read_text(encoding="utf-8") == "keep"
    assert not network_marker.exists()


def test_installer_refuses_reparse_runtime_ancestor_without_network(
    tmp_path: Path,
) -> None:
    project, installer = _copy_installer_to_isolated_project(tmp_path)
    external = (tmp_path / "external-runtime").resolve()
    external.mkdir()
    runtime_link = project / ".runtime"
    _create_directory_link(runtime_link, external)
    network_marker = tmp_path / "network-called.txt"
    try:
        completed = _run_wrapper(
            tmp_path,
            f"""
function Invoke-WebRequest {{
    [IO.File]::WriteAllText({_ps_literal(network_marker)}, 'called')
    throw 'network should not run'
}}
& {_ps_literal(installer)}
""",
        )
    finally:
        if os.path.lexists(runtime_link):
            os.rmdir(runtime_link)
    assert completed.returncode != 0
    assert list(external.iterdir()) == []
    assert not network_marker.exists()


def test_installer_hashes_existing_executable_before_version_execution(
    tmp_path: Path,
) -> None:
    archive, official_executable = _official_runtime_artifacts()
    project, installer = _copy_installer_to_isolated_project(tmp_path)
    target = project / ".runtime" / "tools" / "restic" / "0.19.1"
    target.mkdir(parents=True)
    shutil.copy2(archive, target / archive.name)
    substituted = target / "restic.exe"
    shutil.copy2(official_executable, substituted)
    with substituted.open("ab") as stream:
        stream.write(b"version-still-prints-but-hash-differs")

    completed = _run_wrapper(tmp_path, f"& {_ps_literal(installer)}")

    assert completed.returncode != 0
    assert "executable hash mismatch" in completed.stderr


def test_installer_post_publish_validation_failure_rolls_back_new_target(
    tmp_path: Path,
) -> None:
    archive, _official_executable = _official_runtime_artifacts()
    project, installer = _copy_installer_to_isolated_project(tmp_path)
    target = project / ".runtime" / "tools" / "restic" / "0.19.1"
    completed = _run_wrapper(
        tmp_path,
        f"& {_ps_literal(installer)} -InstallerTestArchivePath {_ps_literal(archive)} -InstallerTestFailurePoint PostMovePreJournal",
    )

    assert completed.returncode != 0
    assert "PostMovePreJournal" in completed.stderr
    assert not target.exists(), "failed publication retained a trusted target"


def test_installer_never_recursively_deletes_unexpected_operation_state(
    tmp_path: Path,
) -> None:
    archive, _official_executable = _official_runtime_artifacts()
    project, installer = _copy_installer_to_isolated_project(tmp_path)
    target = project / ".runtime" / "tools" / "restic" / "0.19.1"
    completed = _run_wrapper(
        tmp_path,
        f"& {_ps_literal(installer)} -InstallerTestArchivePath {_ps_literal(archive)} -InstallerTestFailurePoint UnexpectedOperationState",
    )
    operation_roots = list(
        (project / ".runtime" / "tools" / "restic").glob(".install-*")
    )

    assert completed.returncode != 0
    assert not target.exists()
    assert len(operation_roots) == 1
    assert (operation_roots[0] / "unknown.keep").read_text(encoding="utf-8") == (
        "preserve"
    )


def test_installer_uses_handle_bound_publication_cleanup_and_minimal_environment() -> None:
    script = INSTALLER_SOURCE.read_text(encoding="utf-8")

    assert "$CandidateAnchor.RenameTo($ResticParentAnchor, $Name)" in script
    assert "Publish-Candidate -CandidateAnchor $State.CandidateAnchor" in script
    assert "$Journal.TargetAnchor.RenameTo($State.OperationAnchor, 'candidate')" in script
    assert "[IO.Directory]::Move($Source, $Destination)" not in script
    assert "[IO.Directory]::Move($Target, $Candidate)" not in script
    assert "Remove-Item -LiteralPath" not in script
    assert "[Diagnostics.ProcessStartInfo]" in script
    assert ".Environment.Clear()" in script
    assert "& $Executable version" not in script


def test_installer_post_commit_cleanup_fault_retains_verified_target(
    tmp_path: Path,
) -> None:
    archive, _official_executable = _official_runtime_artifacts()
    project, installer = _copy_installer_to_isolated_project(tmp_path)
    target = project / ".runtime" / "tools" / "restic" / "0.19.1"
    completed = _run_wrapper(
        tmp_path,
        f"& {_ps_literal(installer)} -InstallerTestArchivePath {_ps_literal(archive)} -InstallerTestFailurePoint PostCommitCleanup",
    )

    assert completed.returncode != 0
    assert "PostCommitCleanup" in completed.stderr
    assert target.exists(), "post-commit cleanup failure withdrew a valid install"
    assert _digest((target / "restic.exe").read_bytes()) == OFFICIAL_EXECUTABLE_SHA256


@pytest.mark.parametrize(
    ("failure_point", "target_retained"),
    [
        ("Rollback", False),
        ("PartialCleanup", True),
        ("OwnerCleanup", True),
        ("RootCleanup", True),
    ],
)
def test_installer_fault_matrix_never_creates_a_trusted_bad_target(
    tmp_path: Path, failure_point: str, target_retained: bool
) -> None:
    archive, _official_executable = _official_runtime_artifacts()
    project, installer = _copy_installer_to_isolated_project(tmp_path)
    target = project / ".runtime" / "tools" / "restic" / "0.19.1"
    completed = _run_wrapper(
        tmp_path,
        f"& {_ps_literal(installer)} -InstallerTestArchivePath {_ps_literal(archive)} -InstallerTestFailurePoint {failure_point}",
    )

    assert completed.returncode != 0
    assert failure_point in completed.stderr
    assert target.exists() is target_retained
    if target_retained:
        assert _digest((target / "restic.exe").read_bytes()) == OFFICIAL_EXECUTABLE_SHA256


def test_pinned_real_cli_initializes_backs_up_checks_and_restores_two_local_repositories(
    tmp_path: Path,
) -> None:
    _official_runtime_artifacts()
    if sys.platform == "win32" and not str(tmp_path).casefold().startswith("c:\\temp\\"):
        pytest.skip("real CLI integration requires an isolated C:\\Temp root")
    module = _restic_module()
    runner = module.SubprocessResticRunner()
    repositories = {
        "A": (tmp_path / "real-repo-a").resolve(),
        "B": (tmp_path / "real-repo-b").resolve(),
    }
    for repository_id, repository in repositories.items():
        repository.mkdir()
        initialized = runner.run(
            ("init",),
            env={
                "RESTIC_REPOSITORY": str(repository),
                "RESTIC_PASSWORD": f"secret-for-{_PASSWORD_ACCOUNT_BY_REPOSITORY[repository_id]}",
            },
            timeout_seconds=30,
        )
        assert initialized.returncode == 0
        assert initialized.timed_out is False
        assert initialized.output_truncated is False
    data_root = _build_truth(tmp_path)
    staging_parent = (tmp_path / "real-staging").resolve()
    staging_parent.mkdir()
    service = module.BackupService(
        data_root=data_root,
        repositories=repositories,
        credentials=FakeCredentials(),
        runner=runner,
        staging_parent=staging_parent,
    )

    results = service.backup_all()

    assert {key: value.verification_status for key, value in results.items()} == {
        "A": "VERIFIED",
        "B": "VERIFIED",
    }
    restored_databases: list[bytes] = []
    for repository_id in ("A", "B"):
        restore_root = (tmp_path / f"real-restore-{repository_id}").resolve()
        restore_root.mkdir()
        restored = service.restore(
            repository_id, results[repository_id].snapshot_id, restore_root
        )
        assert restored.report.ok
        restored_databases.append(
            (restore_root / "database" / DATABASE_FILENAME).read_bytes()
        )
    assert restored_databases[0] == restored_databases[1]
    assert list(staging_parent.iterdir()) == []
