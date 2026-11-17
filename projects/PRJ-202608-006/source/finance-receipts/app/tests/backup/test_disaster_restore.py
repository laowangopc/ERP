"""TC-DR-001..013 + REAL-001: independent exact-snapshot recovery."""
from __future__ import annotations

import os
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest

from finance_receipts.backup.sqlite_snapshot import create_staging_snapshot
from finance_receipts.security.credentials import (
    RESTIC_REPO_A_PASSWORD_ACCOUNT,
    RESTIC_REPO_B_PASSWORD_ACCOUNT,
)


def _helpers() -> dict[str, object]:
    return runpy.run_path(str(Path(__file__).with_name("test_restore.py")))


def _fixture(tmp_path: Path):
    helpers = _helpers()
    live = helpers["_build_truth"](tmp_path)
    repository_a = (tmp_path / "repository-a").resolve()
    repository_b = (tmp_path / "repository-b").resolve()
    repository_a.mkdir()
    repository_b.mkdir()
    (repository_a / "config").write_bytes(b"synthetic restic config A")
    (repository_b / "config").write_bytes(b"synthetic restic config B")
    snapshot_id = "a" * 64
    with create_staging_snapshot(live, repository_a / snapshot_id):
        pass
    with create_staging_snapshot(live, repository_b / snapshot_id):
        pass
    credentials = helpers["FakeCredentials"]()
    runner = helpers["FakeResticRunner"](tmp_path)
    return repository_a, repository_b, snapshot_id, credentials, runner


def test_dr_001_exact_snapshot_restores_without_live_root_or_backup_run(tmp_path: Path) -> None:
    from finance_receipts.backup.disaster import DisasterRestoreService

    repository_a, repository_b, snapshot_id, credentials, runner = _fixture(tmp_path)
    target = (tmp_path / "disaster-target").resolve()
    target.mkdir()
    service = DisasterRestoreService(
        repositories={"A": repository_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )
    assert not hasattr(service, "data_root")
    assert not hasattr(service, "engine")

    result = service.restore("A", snapshot_id, target)
    try:
        assert result.ok
        assert result.repository_check_ok
        assert result.restic_ok
        assert result.report.ok
    finally:
        result.report.close()
    assert credentials.calls == [RESTIC_REPO_A_PASSWORD_ACCOUNT]
    assert [call[0][0] for call in runner.calls] == ["check", "restore"]
    assert runner.calls[0][0] == ("check", "--read-data-subset=100%")
    assert runner.calls[1][0] == (
        "restore",
        snapshot_id,
        "--target",
        str(target),
    )
    assert not any("latest" in argument or argument in {"init", "snapshots"}
                   for call in runner.calls for argument in call[0])


def test_dr_002_repository_b_restores_without_touching_unavailable_a(tmp_path: Path) -> None:
    from finance_receipts.backup.disaster import DisasterRestoreService

    _repository_a, repository_b, snapshot_id, credentials, runner = _fixture(tmp_path)
    unavailable_a = (tmp_path / "unavailable-repository-a").resolve()
    target = (tmp_path / "disaster-target-b").resolve()
    target.mkdir()
    service = DisasterRestoreService(
        repositories={"A": unavailable_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )

    result = service.restore("B", snapshot_id, target)
    try:
        assert result.ok and result.report.ok
    finally:
        result.report.close()
    assert not unavailable_a.exists()
    assert credentials.calls == [RESTIC_REPO_B_PASSWORD_ACCOUNT]
    assert [call[0][0] for call in runner.calls] == ["check", "restore"]
    assert all(call[1]["RESTIC_REPOSITORY"] == str(repository_b)
               for call in runner.calls)


def test_dr_003_repository_check_failure_stops_before_restore_and_keeps_target_empty(
    tmp_path: Path,
) -> None:
    from finance_receipts.backup.disaster import DisasterRestoreService

    repository_a, repository_b, snapshot_id, credentials, base_runner = _fixture(tmp_path)

    class CheckFailureRunner:
        def __init__(self) -> None:
            self.calls = []

        def run(self, args, *, env, cwd=None, timeout_seconds):
            self.calls.append((tuple(args), dict(env), cwd, timeout_seconds))
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr="synthetic check failure",
                timed_out=False,
                output_truncated=False,
            )

    runner = CheckFailureRunner()
    target = (tmp_path / "disaster-target").resolve()
    target.mkdir()
    service = DisasterRestoreService(
        repositories={"A": repository_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )

    result = service.restore("A", snapshot_id, target)
    try:
        assert not result.ok
        assert not result.repository_check_ok
        assert not result.restic_ok
        assert not result.report.ok
    finally:
        result.report.close()
    assert [call[0][0] for call in runner.calls] == ["check"]
    assert list(target.iterdir()) == []
    assert base_runner.calls == []


@pytest.mark.parametrize(
    ("repository_id", "snapshot_id"),
    [
        ("C", "a" * 64),
        ("A", "latest"),
        ("A", "A" * 64),
        ("A", "a" * 63),
        ("A", "a" * 65),
    ],
    ids=("TC-DR-004-repository", "TC-DR-004-latest", "TC-DR-004-case",
         "TC-DR-004-short", "TC-DR-004-long"),
)
def test_dr_004_invalid_selector_fails_before_credentials_or_process(
    tmp_path: Path, repository_id: str, snapshot_id: str
) -> None:
    from finance_receipts.backup.disaster import DisasterRestoreService

    repository_a, repository_b, _valid, credentials, runner = _fixture(tmp_path)
    target = (tmp_path / "disaster-target").resolve()
    target.mkdir()
    service = DisasterRestoreService(
        repositories={"A": repository_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )
    with pytest.raises(ValueError):
        service.restore(repository_id, snapshot_id, target)
    assert credentials.calls == []
    assert runner.calls == []
    assert list(target.iterdir()) == []


@pytest.mark.parametrize(
    "kind", ["relative", "nonempty", "repository", "unselected-child"]
)
def test_dr_005_target_must_be_existing_absolute_new_empty_and_outside_repositories(
    tmp_path: Path, kind: str
) -> None:
    from finance_receipts.backup.disaster import DisasterRestoreService

    repository_a, repository_b, snapshot_id, credentials, runner = _fixture(tmp_path)
    if kind == "relative":
        target = Path("relative-disaster-target")
    elif kind == "repository":
        target = repository_b
    elif kind == "unselected-child":
        target = repository_b / "empty-restore-child"
        target.mkdir()
    else:
        target = (tmp_path / "disaster-target").resolve()
        target.mkdir()
        (target / "keep.txt").write_bytes(b"synthetic keep")
    service = DisasterRestoreService(
        repositories={"A": repository_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )
    with pytest.raises(ValueError):
        service.restore("A", snapshot_id, target)
    assert credentials.calls == []
    assert runner.calls == []
    if kind == "nonempty":
        assert (target / "keep.txt").read_bytes() == b"synthetic keep"


def test_dr_006_selected_repository_config_is_write_locked_across_credentials_and_process(
    tmp_path: Path,
) -> None:
    from finance_receipts.backup.disaster import DisasterRestoreService

    repository_a, repository_b, snapshot_id, _credentials, runner = _fixture(tmp_path)
    config = repository_a / "config"
    original = config.read_bytes()

    class MutatingCredentials:
        def __init__(self) -> None:
            self.write_blocked = False

        def get_secret(self, _account: str) -> str:
            with pytest.raises(PermissionError):
                config.write_bytes(b"tampered selected repository config")
            self.write_blocked = True
            return "synthetic-secret"

    credentials = MutatingCredentials()
    target = (tmp_path / "config-lock-target").resolve()
    target.mkdir()
    service = DisasterRestoreService(
        repositories={"A": repository_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )

    result = service.restore("A", snapshot_id, target)
    try:
        assert result.ok
    finally:
        result.report.close()
    assert credentials.write_blocked
    assert config.read_bytes() == original


def test_dr_007_failed_restore_retains_partial_and_never_reports_verified(
    tmp_path: Path,
) -> None:
    from finance_receipts.backup.disaster import DisasterRestoreService

    repository_a, repository_b, snapshot_id, credentials, base_runner = _fixture(tmp_path)

    class PartialFailureRunner:
        def __init__(self) -> None:
            self.calls = []

        def run(self, args, *, env, cwd=None, timeout_seconds):
            frozen = tuple(args)
            self.calls.append((frozen, dict(env), cwd, timeout_seconds))
            if frozen[0] == "check":
                return SimpleNamespace(returncode=0, stdout="ok", stderr="",
                                       timed_out=False, output_truncated=False)
            Path(frozen[3], "partial.txt").write_bytes(b"retain synthetic partial")
            return SimpleNamespace(returncode=1, stdout="", stderr="secret path",
                                   timed_out=False, output_truncated=False)

    runner = PartialFailureRunner()
    target = (tmp_path / "disaster-target").resolve()
    target.mkdir()
    service = DisasterRestoreService(
        repositories={"A": repository_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )

    result = service.restore("A", snapshot_id, target)
    try:
        assert not result.ok
        assert result.repository_check_ok
        assert not result.restic_ok
        assert not result.report.ok
        assert all("secret" not in error and str(target) not in error
                   for error in result.report.errors)
    finally:
        result.report.close()
    assert (target / "partial.txt").read_bytes() == b"retain synthetic partial"
    assert base_runner.calls == []


def test_dr_008_post_restore_evidence_tamper_is_not_verified(tmp_path: Path) -> None:
    from finance_receipts.backup.disaster import DisasterRestoreService

    repository_a, repository_b, snapshot_id, credentials, base_runner = _fixture(tmp_path)

    class TamperingRunner:
        def __init__(self) -> None:
            self.calls = []

        def run(self, args, *, env, cwd=None, timeout_seconds):
            completed = base_runner.run(
                args, env=env, cwd=cwd, timeout_seconds=timeout_seconds
            )
            self.calls.append(base_runner.calls[-1])
            if tuple(args)[0] == "restore":
                target = Path(tuple(args)[3])
                evidence = next(path for path in (target / "evidence").rglob("*")
                                if path.is_file())
                evidence.write_bytes(b"synthetic tamper")
            return completed

    runner = TamperingRunner()
    target = (tmp_path / "tampered-target").resolve()
    target.mkdir()
    service = DisasterRestoreService(
        repositories={"A": repository_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )

    result = service.restore("A", snapshot_id, target)
    try:
        assert result.repository_check_ok and result.restic_ok
        assert not result.ok and not result.report.ok
    finally:
        result.report.close()


def test_dr_009_empty_business_truth_restores_without_monthly_canary(tmp_path: Path) -> None:
    from finance_receipts.backup.disaster import DisasterRestoreService
    from finance_receipts.backup.rehearsal import verify_restored_business
    from finance_receipts.persistence.migrations import upgrade_database

    helpers = _helpers()
    source = (tmp_path / "empty-source").resolve()
    source.mkdir()
    upgrade_database(source)
    repository_a = (tmp_path / "repository-a").resolve()
    repository_b = (tmp_path / "repository-b").resolve()
    repository_a.mkdir()
    repository_b.mkdir()
    (repository_a / "config").write_bytes(b"synthetic restic config A")
    (repository_b / "config").write_bytes(b"synthetic restic config B")
    snapshot_id = "b" * 64
    with create_staging_snapshot(source, repository_a / snapshot_id):
        pass
    credentials = helpers["FakeCredentials"]()
    runner = helpers["FakeResticRunner"](tmp_path)
    target = (tmp_path / "empty-target").resolve()
    target.mkdir()
    service = DisasterRestoreService(
        repositories={"A": repository_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )

    result = service.restore("A", snapshot_id, target)
    try:
        assert result.ok
    finally:
        result.report.close()
    assert verify_restored_business(target).ok


@pytest.mark.parametrize(
    "invalid_repository",
    [
        r"C:\safe\..\real-B",
        r"\\server\share\repository",
        r"C:\safe:alias",
        r"C:\safe\repository.\store",
        r"C:\safe\repository \store",
    ],
    ids=("dot-segment", "unc", "extra-colon", "trailing-dot", "trailing-space"),
)
def test_dr_010_loader_and_public_service_reject_noncanonical_local_repository_syntax(
    tmp_path: Path, invalid_repository: str
) -> None:
    import json

    from finance_receipts.backup.config import load_disaster_config
    from finance_receipts.backup.disaster import DisasterRestoreService

    helpers = _helpers()
    repository_a = (tmp_path / "repository-a").resolve()
    repository_a.mkdir()
    staging = (tmp_path / "staging").resolve()
    staging.mkdir()
    config = (tmp_path / "backup.json").resolve()
    config.write_text(json.dumps({
        "schema": "finance-backup-config/v1",
        "A": str(repository_a),
        "B": invalid_repository,
        "staging": str(staging),
    }), encoding="utf-8")
    credentials = helpers["FakeCredentials"]()
    runner = helpers["FakeResticRunner"](tmp_path)

    with pytest.raises(ValueError):
        load_disaster_config(config)
    with pytest.raises(ValueError):
        DisasterRestoreService(
            repositories={"A": repository_a, "B": invalid_repository},
            credentials=credentials,
            runner=runner,
        )
    assert credentials.calls == []
    assert runner.calls == []


def test_dr_011a_public_service_rejects_non_direct_target_before_credentials(
    tmp_path: Path, monkeypatch
) -> None:
    import finance_receipts.backup.disaster as module

    repository_a, repository_b, snapshot_id, credentials, runner = _fixture(tmp_path)
    target = (tmp_path / "mapped-target").resolve()
    target.mkdir()
    service = module.DisasterRestoreService(
        repositories={"A": repository_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )
    drive_types = iter((3, 4))
    monkeypatch.setattr(
        module, "_drive_type", lambda _drive: next(drive_types), raising=False
    )
    monkeypatch.setattr(
        module,
        "_drive_target",
        lambda _drive: r"\Device\HarddiskVolume99",
        raising=False,
    )

    with pytest.raises(ValueError):
        service.restore("A", snapshot_id, target)
    assert credentials.calls == []
    assert runner.calls == []


def test_dr_011b_public_service_rejects_non_direct_selected_repository_before_credentials(
    tmp_path: Path, monkeypatch
) -> None:
    import finance_receipts.backup.disaster as module

    repository_a, repository_b, snapshot_id, credentials, runner = _fixture(tmp_path)
    target = (tmp_path / "direct-target").resolve()
    target.mkdir()
    service = module.DisasterRestoreService(
        repositories={"A": repository_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )
    monkeypatch.setattr(module, "_drive_type", lambda _drive: 4)
    monkeypatch.setattr(
        module, "_drive_target", lambda _drive: r"\Device\Mup\server\share"
    )

    with pytest.raises(ValueError):
        service.restore("A", snapshot_id, target)
    assert credentials.calls == []
    assert runner.calls == []


def test_dr_012_normal_restore_gate_still_requires_live_verified_backup_run(
    tmp_path: Path,
) -> None:
    helpers = _helpers()
    service, _live, _repository_a, _repository_b, credentials, runner = helpers[
        "_build_service"
    ](tmp_path)
    target = (tmp_path / "normal-target").resolve()
    target.mkdir()

    with pytest.raises(ValueError, match="verified backup"):
        service.restore("A", "a" * 64, target)
    assert credentials.calls == []
    assert runner.calls == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows target identity contract")
def test_dr_013_target_identity_swap_after_preflight_fails_before_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import finance_receipts.backup.disaster as module

    repository_a, repository_b, snapshot_id, credentials, runner = _fixture(tmp_path)
    target = (tmp_path / "identity-target").resolve()
    displaced = (tmp_path / "identity-target-original").resolve()
    target.mkdir()
    service = module.DisasterRestoreService(
        repositories={"A": repository_a, "B": repository_b},
        credentials=credentials,
        runner=runner,
    )
    original_validate = module.validate_disaster_restore_target
    swapped = []

    def validate_then_swap(*args, **kwargs):
        validated = original_validate(*args, **kwargs)
        os.rename(target, displaced)
        target.mkdir()
        swapped.append(True)
        return validated

    monkeypatch.setattr(module, "validate_disaster_restore_target", validate_then_swap)
    result = service.restore("A", snapshot_id, target)
    try:
        assert not result.ok
        assert not result.repository_check_ok
        assert not result.restic_ok
        assert not result.report.ok
    finally:
        result.report.close()
    assert swapped == [True]
    assert displaced.is_dir() and list(displaced.iterdir()) == []
    assert target.is_dir() and list(target.iterdir()) == []
    assert credentials.calls == []
    assert runner.calls == []


def test_dr_real_001_pinned_local_restic_restores_exact_a_and_b_snapshots(
    tmp_path: Path,
) -> None:
    from finance_receipts.backup.disaster import DisasterRestoreService
    from finance_receipts.backup.rehearsal import verify_restored_business

    helpers = _helpers()
    helpers["_official_runtime_artifacts"]()
    if sys.platform == "win32" and not str(tmp_path).casefold().startswith("c:\\temp\\"):
        pytest.skip("real CLI integration requires an isolated C:\\Temp root")

    restic = helpers["_restic_module"]()
    delegate = restic.SubprocessResticRunner()
    calls: list[tuple[tuple[str, ...], str]] = []

    class RecordingRunner:
        def run(self, args, *, env, cwd=None, timeout_seconds):
            calls.append((tuple(args), env["RESTIC_REPOSITORY"]))
            return delegate.run(
                args,
                env=env,
                cwd=cwd,
                timeout_seconds=timeout_seconds,
            )

    runner = RecordingRunner()
    repositories = {
        "A": (tmp_path / "disaster-real-repo-a").resolve(),
        "B": (tmp_path / "disaster-real-repo-b").resolve(),
    }
    accounts = {
        "A": RESTIC_REPO_A_PASSWORD_ACCOUNT,
        "B": RESTIC_REPO_B_PASSWORD_ACCOUNT,
    }
    for repository_id, repository in repositories.items():
        repository.mkdir()
        initialized = runner.run(
            ("init",),
            env={
                "RESTIC_REPOSITORY": str(repository),
                "RESTIC_PASSWORD": f"secret-for-{accounts[repository_id]}",
            },
            timeout_seconds=30,
        )
        assert initialized.returncode == 0
        assert initialized.timed_out is False
        assert initialized.output_truncated is False

    data_root = helpers["_build_truth"](tmp_path)
    staging_parent = (tmp_path / "disaster-real-staging").resolve()
    staging_parent.mkdir()
    credentials = helpers["FakeCredentials"]()
    backup = restic.BackupService(
        data_root=data_root,
        repositories=repositories,
        credentials=credentials,
        runner=runner,
        staging_parent=staging_parent,
    )
    backups = backup.backup_all()
    assert {key: value.verification_status for key, value in backups.items()} == {
        "A": "VERIFIED",
        "B": "VERIFIED",
    }
    assert all(
        isinstance(backups[repository_id].snapshot_id, str)
        and len(backups[repository_id].snapshot_id) == 64
        for repository_id in ("A", "B")
    )

    disaster = DisasterRestoreService(
        repositories=repositories,
        credentials=credentials,
        runner=runner,
    )
    before_disaster = len(calls)
    restored_databases: dict[str, bytes] = {}
    targets: dict[str, Path] = {}
    for repository_id in ("A", "B"):
        target = (tmp_path / f"disaster-real-restore-{repository_id}").resolve()
        target.mkdir()
        targets[repository_id] = target
        restored = disaster.restore(
            repository_id,
            backups[repository_id].snapshot_id,
            target,
        )
        try:
            assert restored.ok
            assert restored.repository_check_ok
            assert restored.restic_ok
            assert restored.report.ok
        finally:
            restored.report.close()
        assert verify_restored_business(target).ok
        restored_databases[repository_id] = (
            target / "database" / helpers["DATABASE_FILENAME"]
        ).read_bytes()

    assert calls[before_disaster:] == [
        (("check", "--read-data-subset=100%"), str(repositories["A"])),
        (
            (
                "restore",
                backups["A"].snapshot_id,
                "--target",
                str(targets["A"]),
            ),
            str(repositories["A"]),
        ),
        (("check", "--read-data-subset=100%"), str(repositories["B"])),
        (
            (
                "restore",
                backups["B"].snapshot_id,
                "--target",
                str(targets["B"]),
            ),
            str(repositories["B"]),
        ),
    ]
    assert restored_databases["A"] == restored_databases["B"]
    assert credentials.calls == [
        RESTIC_REPO_A_PASSWORD_ACCOUNT,
        RESTIC_REPO_B_PASSWORD_ACCOUNT,
        RESTIC_REPO_A_PASSWORD_ACCOUNT,
        RESTIC_REPO_B_PASSWORD_ACCOUNT,
    ]
    assert list(staging_parent.iterdir()) == []
