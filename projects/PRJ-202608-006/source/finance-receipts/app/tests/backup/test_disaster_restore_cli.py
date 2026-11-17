"""TC-DR-CLI-001..009: strict Windows disaster recovery entry point."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "Disaster-Restore-ReceiptBackup.py"


@pytest.fixture
def cli():
    assert SCRIPT.is_file(), "TC-DR-CLI entry point has not been implemented"
    spec = importlib.util.spec_from_file_location("finance_disaster_restore_cli_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def inputs(tmp_path: Path):
    paths = {name: (tmp_path / name).resolve()
             for name in ("A", "B", "staging", "target", "monthly")}
    for path in paths.values():
        path.mkdir()
    (paths["A"] / "config").write_bytes(b"synthetic restic config A")
    (paths["B"] / "config").write_bytes(b"synthetic restic config B")
    config = (tmp_path / "backup.json").resolve()
    config.write_text(json.dumps({
        "schema": "finance-backup-config/v1",
        "A": str(paths["A"]),
        "B": str(paths["B"]),
        "staging": str(paths["staging"]),
    }), encoding="utf-8")
    args = ["--config", str(config), "--repository", "A",
            "--snapshot", "a" * 64, "--target", str(paths["target"])]
    return paths, args


def _replace(args: list[str], flag: str, value: str) -> list[str]:
    changed = list(args)
    changed[changed.index(flag) + 1] = value
    return changed


def _no_effects(cli, monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("invalid preflight must not read credentials or create service")
    monkeypatch.setattr(cli, "WindowsCredentialManager", forbidden)
    monkeypatch.setattr(cli, "make_disaster_restore_service", forbidden)


def _single_json_line(output: str) -> dict:
    lines = output.splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    expected_keys = {
        "repository_check",
        "core_restore",
        "truth_verification",
        "business_verification",
        "monthly_canary",
        "overall",
        "cutover",
        "message",
    }
    assert set(payload) == expected_keys
    assert payload["cutover"] is False
    assert type(payload["message"]) is str and payload["message"]
    assert {
        payload[key]
        for key in expected_keys - {"cutover", "message"}
    } <= {"PASS", "FAIL", "NOT_RUN", "NOT_REQUESTED"}
    return payload


def test_dr_cli_001_help_has_no_live_root_or_monthly_requirement(cli) -> None:
    process = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], capture_output=True,
        encoding="utf-8", timeout=20, check=False,
    )
    assert process.returncode == 0
    assert "--config" in process.stdout
    assert "--repository" in process.stdout
    assert "--snapshot" in process.stdout
    assert "--target" in process.stdout
    assert "--data-root" not in process.stdout
    assert "--monthly-output" in process.stdout
    assert "--period" in process.stdout
    assert process.stderr == ""


@pytest.mark.parametrize("flag,value", [
    ("--repository", "C"),
    ("--snapshot", "latest"),
    ("--snapshot", "A" * 64),
    ("--snapshot", "a" * 63),
    ("--config", "relative.json"),
    ("--target", "relative"),
    ("--target", "C:/safe/../SECRET"),
])
def test_dr_cli_002_invalid_arguments_fail_before_credentials(
    cli, inputs, monkeypatch, capsys, flag: str, value: str
) -> None:
    _no_effects(cli, monkeypatch)
    assert cli.main(_replace(inputs[1], flag, value)) == 2
    captured = capsys.readouterr()
    assert "SECRET" not in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.parametrize("extra", [
    ["--repository", "B"],
    ["--snapshot", "b" * 64],
    ["--data-root", "SECRET"],
    ["--period", "2026-08"],
    ["--monthly-output", "SECRET"],
])
def test_dr_cli_003_duplicate_or_unsupported_arguments_are_rejected(
    cli, inputs, monkeypatch, capsys, extra: list[str]
) -> None:
    _no_effects(cli, monkeypatch)
    assert cli.main(inputs[1] + extra) == 2
    assert "SECRET" not in capsys.readouterr().err


@pytest.mark.parametrize("with_monthly", [False, True], ids=("core-only", "optional-canary"))
def test_dr_cli_004_selected_service_runs_without_original_data_root(
    cli, inputs, monkeypatch, capsys, with_monthly: bool
) -> None:
    paths, args = inputs
    calls = []
    closed = []
    report = SimpleNamespace(ok=True, close=lambda: closed.append(True))
    rebuilt = []

    def factory(config, *, credentials):
        calls.append((config, credentials))
        return SimpleNamespace(restore=lambda repository, snapshot, target:
            SimpleNamespace(ok=True, repository_check_ok=True, restic_ok=True,
                            report=report, root=target))

    credential_reader = object()
    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: credential_reader)
    monkeypatch.setattr(cli, "make_disaster_restore_service", factory)
    monkeypatch.setattr(cli, "verify_restored_business", lambda _target: SimpleNamespace(ok=True))
    monkeypatch.setattr(cli, "rebuild_restored_months", lambda target, output, periods:
                        rebuilt.append((target, output, periods)) or SimpleNamespace(ok=True))
    if with_monthly:
        args = args + ["--monthly-output", str(paths["monthly"]), "--period", "2026-08"]
    assert cli.main(args) == 0
    assert len(calls) == 1 and calls[0][1] is credential_reader
    assert closed == [True]
    captured = capsys.readouterr()
    evidence = _single_json_line(captured.out)
    assert captured.err == ""
    assert evidence == {
        "repository_check": "PASS",
        "core_restore": "PASS",
        "truth_verification": "PASS",
        "business_verification": "PASS",
        "monthly_canary": "PASS" if with_monthly else "NOT_REQUESTED",
        "overall": "PASS",
        "cutover": False,
        "message": evidence["message"],
    }
    assert "未替换" in evidence["message"]
    assert list(paths["target"].iterdir()) == []
    assert rebuilt == ([(paths["target"], paths["monthly"], ("2026-08",))]
                       if with_monthly else [])


def test_dr_cli_005_failure_retains_partial_and_hides_exception_details(
    cli, inputs, monkeypatch, capsys
) -> None:
    paths, args = inputs

    def restore(*_args):
        (paths["target"] / "partial.txt").write_bytes(b"retain synthetic partial")
        raise RuntimeError("SECRET rest:https://sensitive.example/private")

    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: object())
    monkeypatch.setattr(cli, "make_disaster_restore_service", lambda *_args, **_kwargs:
                        SimpleNamespace(restore=restore))
    assert cli.main(args) == 1
    assert (paths["target"] / "partial.txt").read_bytes() == b"retain synthetic partial"
    captured = capsys.readouterr()
    assert "SECRET" not in captured.err
    assert "sensitive.example" not in captured.err
    assert str(paths["target"]) not in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""
    evidence = _single_json_line(captured.err)
    assert evidence["repository_check"] == "FAIL"
    assert evidence["core_restore"] == "NOT_RUN"
    assert evidence["truth_verification"] == "NOT_RUN"
    assert evidence["business_verification"] == "NOT_RUN"
    assert evidence["monthly_canary"] == "NOT_REQUESTED"
    assert evidence["overall"] == "FAIL"


def test_dr_cli_005b_canary_failure_preserves_core_pass_and_closes_report_once(
    cli, inputs, monkeypatch, capsys
) -> None:
    paths, args = inputs
    args = args + [
        "--monthly-output", str(paths["monthly"]),
        "--period", "2026-08",
    ]
    closed = []
    report = SimpleNamespace(ok=True, close=lambda: closed.append("close"))

    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: object())
    monkeypatch.setattr(
        cli,
        "make_disaster_restore_service",
        lambda *_args, **_kwargs: SimpleNamespace(
            restore=lambda repository, snapshot, target: SimpleNamespace(
                ok=True,
                repository_check_ok=True,
                restic_ok=True,
                report=report,
                root=target,
            )
        ),
    )
    monkeypatch.setattr(
        cli, "verify_restored_business", lambda _target: SimpleNamespace(ok=True)
    )

    def fail_canary(_target, output, _periods):
        (output / "partial.txt").write_bytes(b"retain canary partial")
        return SimpleNamespace(ok=False)

    monkeypatch.setattr(cli, "rebuild_restored_months", fail_canary)

    assert cli.main(args) == 1
    assert closed == ["close"]
    assert (paths["monthly"] / "partial.txt").read_bytes() == b"retain canary partial"
    captured = capsys.readouterr()
    assert captured.out == ""
    evidence = _single_json_line(captured.err)
    assert evidence["repository_check"] == "PASS"
    assert evidence["core_restore"] == "PASS"
    assert evidence["truth_verification"] == "PASS"
    assert evidence["business_verification"] == "PASS"
    assert evidence["monthly_canary"] == "FAIL"
    assert evidence["overall"] == "FAIL"
    assert "partial" not in captured.err


def test_dr_cli_005c_report_close_failure_is_not_retried_and_fails_overall(
    cli, inputs, monkeypatch, capsys
) -> None:
    _paths, args = inputs
    closed = []

    def close_once():
        closed.append("close")
        raise RuntimeError("SECRET close path C:\\sensitive")

    report = SimpleNamespace(ok=True, close=close_once)
    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: object())
    monkeypatch.setattr(
        cli,
        "make_disaster_restore_service",
        lambda *_args, **_kwargs: SimpleNamespace(
            restore=lambda repository, snapshot, target: SimpleNamespace(
                ok=True,
                repository_check_ok=True,
                restic_ok=True,
                report=report,
                root=target,
            )
        ),
    )
    monkeypatch.setattr(
        cli, "verify_restored_business", lambda _target: SimpleNamespace(ok=True)
    )

    assert cli.main(args) == 1
    assert closed == ["close"]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "SECRET" not in captured.err and "sensitive" not in captured.err
    evidence = _single_json_line(captured.err)
    assert evidence["repository_check"] == "PASS"
    assert evidence["core_restore"] == "PASS"
    assert evidence["truth_verification"] == "PASS"
    assert evidence["business_verification"] == "PASS"
    assert evidence["monthly_canary"] == "NOT_REQUESTED"
    assert evidence["overall"] == "FAIL"


@pytest.mark.parametrize(
    ("repository_ok", "restore_ok", "truth_ok", "business_ok", "expected"),
    [
        (False, False, False, True, ("FAIL", "NOT_RUN", "NOT_RUN", "NOT_RUN")),
        (True, False, False, True, ("PASS", "FAIL", "NOT_RUN", "NOT_RUN")),
        (True, True, False, True, ("PASS", "PASS", "FAIL", "NOT_RUN")),
        (True, True, True, False, ("PASS", "PASS", "PASS", "FAIL")),
    ],
    ids=("check", "restore", "truth", "business"),
)
def test_dr_cli_005d_started_failure_reports_exact_safe_phase_boundary(
    cli,
    inputs,
    monkeypatch,
    capsys,
    repository_ok: bool,
    restore_ok: bool,
    truth_ok: bool,
    business_ok: bool,
    expected: tuple[str, str, str, str],
) -> None:
    _paths, args = inputs
    closed = []
    report = SimpleNamespace(ok=truth_ok, close=lambda: closed.append("close"))
    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: object())
    monkeypatch.setattr(
        cli,
        "make_disaster_restore_service",
        lambda *_args, **_kwargs: SimpleNamespace(
            restore=lambda repository, snapshot, target: SimpleNamespace(
                ok=repository_ok and restore_ok and truth_ok,
                repository_check_ok=repository_ok,
                restic_ok=restore_ok,
                report=report,
                root=target,
            )
        ),
    )
    monkeypatch.setattr(
        cli,
        "verify_restored_business",
        lambda _target: SimpleNamespace(ok=business_ok),
    )

    assert cli.main(args) == 1
    assert closed == ["close"]
    captured = capsys.readouterr()
    assert captured.out == ""
    evidence = _single_json_line(captured.err)
    assert (
        evidence["repository_check"],
        evidence["core_restore"],
        evidence["truth_verification"],
        evidence["business_verification"],
    ) == expected
    assert evidence["monthly_canary"] == "NOT_REQUESTED"
    assert evidence["overall"] == "FAIL"


def test_dr_cli_005e_stage_evidence_flushes_the_selected_stream(cli) -> None:
    class Stream:
        def __init__(self) -> None:
            self.body = ""
            self.flushes = 0

        def write(self, value: str) -> int:
            self.body += value
            return len(value)

        def flush(self) -> None:
            self.flushes += 1

    stream = Stream()
    evidence = cli._stage_evidence(monthly_requested=False)
    cli._print_stage_evidence(evidence, "safe", stream=stream)
    assert stream.flushes == 1
    payload = _single_json_line(stream.body)
    assert payload["overall"] == "FAIL"


def test_dr_cli_005f_stdout_failure_forces_fallback_overall_fail(
    cli, inputs, monkeypatch, capsys
) -> None:
    _paths, args = inputs
    closed = []
    report = SimpleNamespace(ok=True, close=lambda: closed.append("close"))
    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: object())
    monkeypatch.setattr(
        cli,
        "make_disaster_restore_service",
        lambda *_args, **_kwargs: SimpleNamespace(
            restore=lambda repository, snapshot, target: SimpleNamespace(
                ok=True,
                repository_check_ok=True,
                restic_ok=True,
                report=report,
                root=target,
            )
        ),
    )
    monkeypatch.setattr(
        cli, "verify_restored_business", lambda _target: SimpleNamespace(ok=True)
    )
    original_print = cli._print_stage_evidence
    attempts = []

    def fail_stdout(evidence, message, *, stream):
        attempts.append((dict(evidence), stream))
        if stream is cli.sys.stdout:
            raise OSError("SECRET stdout failure C:\\sensitive")
        return original_print(evidence, message, stream=stream)

    monkeypatch.setattr(cli, "_print_stage_evidence", fail_stdout)
    assert cli.main(args) == 1
    assert closed == ["close"]
    assert attempts[0][0]["overall"] == "PASS"
    assert attempts[1][0]["overall"] == "FAIL"
    captured = capsys.readouterr()
    assert captured.out == ""
    evidence = _single_json_line(captured.err)
    assert evidence["overall"] == "FAIL"
    assert "SECRET" not in captured.err and "sensitive" not in captured.err


def test_dr_cli_005g_secondary_evidence_failure_still_returns_one(
    cli, inputs, monkeypatch, capsys
) -> None:
    _paths, args = inputs
    report = SimpleNamespace(ok=True, close=lambda: None)
    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: object())
    monkeypatch.setattr(
        cli,
        "make_disaster_restore_service",
        lambda *_args, **_kwargs: SimpleNamespace(
            restore=lambda repository, snapshot, target: SimpleNamespace(
                ok=True,
                repository_check_ok=True,
                restic_ok=True,
                report=report,
                root=target,
            )
        ),
    )
    monkeypatch.setattr(
        cli, "verify_restored_business", lambda _target: SimpleNamespace(ok=True)
    )
    monkeypatch.setattr(
        cli,
        "_print_stage_evidence",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("SECRET output")),
    )

    assert cli.main(args) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_dr_cli_006_repository_b_preflight_does_not_touch_unavailable_a(
    cli, inputs, monkeypatch, capsys
) -> None:
    paths, args = inputs
    detached_a = paths["A"].with_name("detached-A")
    paths["A"].rename(detached_a)
    args = _replace(args, "--repository", "B")
    args = _replace(args, "--snapshot", "b" * 64)
    observed = []
    restore_calls = []
    report = SimpleNamespace(ok=True, close=lambda: None)

    def factory(config, *, credentials):
        observed.append((config, credentials))
        def restore(repository, snapshot, target):
            restore_calls.append((repository, snapshot, target))
            return SimpleNamespace(
                ok=True,
                repository_check_ok=True,
                restic_ok=True,
                report=report,
                root=target,
            )
        return SimpleNamespace(restore=restore)

    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: object())
    monkeypatch.setattr(cli, "make_disaster_restore_service", factory)
    monkeypatch.setattr(cli, "verify_restored_business", lambda _target: SimpleNamespace(ok=True))
    assert cli.main(args) == 0
    assert len(observed) == 1
    assert restore_calls == [("B", "b" * 64, paths["target"])]
    assert not paths["A"].exists() and detached_a.is_dir()
    captured = capsys.readouterr()
    evidence = _single_json_line(captured.out)
    assert captured.err == ""
    assert evidence["overall"] == "PASS"
    assert "未替换" in evidence["message"]


def test_dr_cli_007_repository_b_does_not_query_missing_a_drive(
    cli, inputs, monkeypatch, capsys
) -> None:
    paths, args = inputs
    config = Path(args[args.index("--config") + 1])
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["A"] = "Z:\\removed-repository-a"
    config.write_text(json.dumps(payload), encoding="utf-8")
    args = _replace(args, "--repository", "B")
    original_drive_type = cli._drive_type
    original_drive_target = cli._drive_target

    def drive_type(drive):
        if drive == "Z:":
            raise AssertionError("unselected repository drive was queried")
        return original_drive_type(drive)

    def drive_target(drive):
        if drive == "Z:":
            raise AssertionError("unselected repository drive was queried")
        return original_drive_target(drive)

    report = SimpleNamespace(ok=True, close=lambda: None)
    monkeypatch.setattr(cli, "_drive_type", drive_type)
    monkeypatch.setattr(cli, "_drive_target", drive_target)
    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: object())
    monkeypatch.setattr(cli, "make_disaster_restore_service", lambda *_args, **_kwargs:
                        SimpleNamespace(restore=lambda repository, snapshot, target:
                            SimpleNamespace(ok=True, repository_check_ok=True, restic_ok=True,
                                            report=report, root=target)))
    monkeypatch.setattr(cli, "verify_restored_business", lambda _target: SimpleNamespace(ok=True))
    assert cli.main(args) == 0
    assert "未替换" in capsys.readouterr().out


@pytest.mark.parametrize("monthly", [False, True], ids=("target", "monthly"))
def test_dr_cli_008_outputs_must_not_overlap_configured_staging(
    cli, inputs, monkeypatch, capsys, monthly: bool
) -> None:
    paths, args = inputs
    config = Path(args[args.index("--config") + 1])
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["staging"] = str(paths["target"] if not monthly else paths["monthly"])
    config.write_text(json.dumps(payload), encoding="utf-8")
    if monthly:
        args = args + ["--monthly-output", str(paths["monthly"]), "--period", "2026-08"]
    _no_effects(cli, monkeypatch)
    assert cli.main(args) == 2
    captured = capsys.readouterr()
    assert str(paths["staging"]) not in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.parametrize("alias_suffix", [".", " "], ids=("trailing-dot", "trailing-space"))
def test_dr_cli_008b_staging_win32_alias_is_rejected_before_service(
    cli, inputs, monkeypatch, capsys, alias_suffix: str
) -> None:
    paths, args = inputs
    config = Path(args[args.index("--config") + 1])
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["staging"] = str(paths["target"]) + alias_suffix + "\\child"
    config.write_text(json.dumps(payload), encoding="utf-8")
    _no_effects(cli, monkeypatch)

    assert cli.main(args) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert str(paths["target"]) not in captured.err
    assert "Traceback" not in captured.err


def test_dr_cli_009_selected_repository_config_is_write_locked_during_service(
    cli, inputs, monkeypatch
) -> None:
    paths, args = inputs
    repository_config = paths["A"] / "config"
    original = repository_config.read_bytes()
    report = SimpleNamespace(ok=True, close=lambda: None)

    def factory(config, *, credentials):
        with pytest.raises(PermissionError):
            repository_config.write_bytes(b"tampered selected repository config")
        return SimpleNamespace(restore=lambda repository, snapshot, target:
            SimpleNamespace(ok=True, repository_check_ok=True, restic_ok=True,
                            report=report, root=target))

    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: object())
    monkeypatch.setattr(cli, "make_disaster_restore_service", factory)
    monkeypatch.setattr(cli, "verify_restored_business", lambda _target: SimpleNamespace(ok=True))
    assert cli.main(args) == 0
    assert repository_config.read_bytes() == original
