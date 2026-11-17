"""FC-RESTORE-001..008, preregistered before implementation.

001 standalone help/import; 002 explicit canonical arguments; 003 empty,
independent physical paths; 004 real restore/business/monthly integration with
synthetic transport only; 005 stop each failed stage and retain partial files;
006 never echo exceptions/secrets; 007 original DB read-only and no WAL adoption;
008 no verified snapshot means no credential or restic call.
"""
from contextlib import closing
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "Restore-ReceiptBackup.py"


@pytest.fixture
def cli():
    assert SCRIPT.is_file(), "FC-RESTORE entry point has not been implemented"
    spec = importlib.util.spec_from_file_location("finance_restore_cli_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def inputs(tmp_path):
    paths = {name: tmp_path / name for name in ("data", "A", "B", "staging", "target", "monthly")}
    for path in paths.values():
        path.mkdir()
    database = paths["data"] / "finance_receipts.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE synthetic (value TEXT)")
        db.commit()
    config = tmp_path / "backup.json"
    config.write_text(json.dumps({"schema": "finance-backup-config/v1",
        "A": str(paths["A"]), "B": str(paths["B"]), "staging": str(paths["staging"])}), encoding="utf-8")
    args = ["--config", str(config), "--data-root", str(paths["data"]),
            "--repository", "A", "--snapshot", "a" * 64, "--target", str(paths["target"]),
            "--monthly-output", str(paths["monthly"]), "--period", "2026-08"]
    return paths, args


def replace(args, flag, value):
    result = list(args)
    result[result.index(flag) + 1] = value
    return result


def no_effects(cli, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("invalid preflight must not construct credentials or execute service")
    monkeypatch.setattr(cli, "WindowsCredentialManager", forbidden)
    monkeypatch.setattr(cli, "make_backup_service", forbidden)


def test_restore001_help_is_real_executable_entry_without_credentials(cli):
    process = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True,
                             encoding="utf-8", timeout=20, check=False)
    assert process.returncode == 0
    assert "--snapshot" in process.stdout and "--monthly-output" in process.stdout
    assert "--data-root" in process.stdout
    assert process.stderr == ""


@pytest.mark.parametrize("flag,value", [
    ("--repository", "C"), ("--snapshot", "latest"), ("--snapshot", "A" * 64),
    ("--snapshot", "a" * 63), ("--snapshot", "a" * 65),
    ("--period", "2026-13"), ("--period", "2026-8"), ("--period", "../SECRET"),
    ("--config", "relative.json"), ("--data-root", "relative"),
    ("--target", "relative"), ("--monthly-output", "relative"),
    ("--target", "E:/SECRET\npath"),
])
def test_restore002_bad_scalars_fail_before_effects(cli, inputs, monkeypatch, capsys, flag, value):
    no_effects(cli, monkeypatch)
    _, args = inputs
    assert cli.main(replace(args, flag, value)) == 2
    captured = capsys.readouterr()
    assert "SECRET" not in captured.err and "Traceback" not in captured.err


@pytest.mark.parametrize("extra", [["--period", "2026-08"], ["--repository", "B"],
                                   ["--config", "SECRET"], ["--unexpected", "SECRET"]])
def test_restore002_duplicate_and_unknown_arguments_rejected(cli, inputs, monkeypatch, capsys, extra):
    no_effects(cli, monkeypatch)
    assert cli.main(inputs[1] + extra) == 2
    assert "SECRET" not in capsys.readouterr().err


def test_restore002_month_limit_before_effects(cli, inputs, monkeypatch):
    no_effects(cli, monkeypatch)
    args = inputs[1][:-2]
    for count in range(121):
        args.extend(["--period", f"{2000 + count // 12:04}-{count % 12 + 1:02}"])
    assert cli.main(args) == 2


@pytest.mark.parametrize("flag,value", [
    ("--config", "\\\\secret-server\\share\\backup.json"),
    ("--data-root", "\\\\secret-server\\share\\data"),
    ("--target", "\\\\?\\C:\\SECRET"),
    ("--monthly-output", "C:/safe/../SECRET"),
])
def test_restore003_nonlocal_or_dot_path_rejected_before_filesystem(cli, inputs, monkeypatch, flag, value):
    no_effects(cli, monkeypatch)
    calls = []
    monkeypatch.setattr(cli, "validate_root", lambda path: calls.append(path))
    assert cli.main(replace(inputs[1], flag, value)) == 2
    assert calls == []


def test_restore003_mapped_remote_drive_rejected_before_filesystem(cli, inputs, monkeypatch):
    no_effects(cli, monkeypatch)
    calls = []
    monkeypatch.setattr(cli, "_drive_type", lambda _drive: 4, raising=False)
    monkeypatch.setattr(cli, "validate_root", lambda path: calls.append(path))
    assert cli.main(inputs[1]) == 2
    assert calls == []


@pytest.mark.parametrize("mapping", [r"\??\UNC\secret-server\share",
                                     r"\Device\LanmanRedirector\share",
                                     r"\??\Z:\mapped"])
def test_restore003_remote_or_indirect_device_mapping_is_rejected(cli, monkeypatch, mapping):
    monkeypatch.setattr(cli, "_drive_type", lambda _drive: 3, raising=False)
    monkeypatch.setattr(cli, "_drive_target", lambda _drive: mapping, raising=False)
    with pytest.raises(ValueError):
        cli._path_text("C:/synthetic")


def test_restore003_json_unc_repository_never_reaches_endpoint_loader(cli, inputs, monkeypatch):
    no_effects(cli, monkeypatch)
    config = Path(inputs[1][inputs[1].index("--config") + 1])
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["A"] = "\\\\secret-server\\share\\repository"
    config.write_text(json.dumps(payload), encoding="utf-8")
    calls = []
    monkeypatch.setattr(cli, "load_config", lambda path: calls.append(path))
    assert cli.main(inputs[1]) == 2
    assert calls == []


@pytest.mark.parametrize("target_key,protected_key", [
    ("--target", "data"), ("--target", "A"), ("--target", "B"), ("--target", "staging"),
    ("--monthly-output", "data"), ("--monthly-output", "A"), ("--monthly-output", "B"),
    ("--monthly-output", "staging"), ("--monthly-output", "target"),
])
def test_restore003_protected_or_overlapping_paths_preflight(cli, inputs, monkeypatch, target_key, protected_key):
    no_effects(cli, monkeypatch)
    paths, args = inputs
    assert cli.main(replace(args, target_key, str(paths[protected_key]))) == 2
    assert not list(paths["target"].iterdir()) and not list(paths["monthly"].iterdir())


@pytest.mark.parametrize("name", ["target", "monthly"])
def test_restore003_nonempty_output_is_retained(cli, inputs, monkeypatch, name):
    no_effects(cli, monkeypatch)
    paths, args = inputs
    marker = paths[name] / "keep.txt"
    marker.write_bytes(b"synthetic keep")
    assert cli.main(args) == 2
    assert marker.read_bytes() == b"synthetic keep"


@pytest.mark.parametrize("flag", ["--target", "--monthly-output"])
def test_restore003_junction_output_rejected(cli, inputs, monkeypatch, tmp_path, flag):
    no_effects(cli, monkeypatch)
    external = tmp_path / "junction-target"
    external.mkdir()
    link = tmp_path / "linked-directory"
    process = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(external)],
                             capture_output=True, timeout=5, check=False)
    assert process.returncode == 0
    assert cli.main(replace(inputs[1], flag, str(link))) == 2
    assert list(external.iterdir()) == []


@pytest.mark.parametrize("sidecar", ["-wal", "-shm", "-journal"])
def test_restore007_sidecars_fail_closed_without_cleanup(cli, inputs, monkeypatch, sidecar):
    no_effects(cli, monkeypatch)
    paths, args = inputs
    marker = paths["data"] / ("finance_receipts.sqlite3" + sidecar)
    marker.write_bytes(b"uncheckpointed synthetic marker")
    assert cli.main(args) == 2
    assert marker.read_bytes() == b"uncheckpointed synthetic marker"


def test_restore007_active_database_write_handle_rejected_before_effects(cli, inputs, monkeypatch):
    no_effects(cli, monkeypatch)
    paths, args = inputs
    database = paths["data"] / "finance_receipts.sqlite3"
    before = database.read_bytes()
    with database.open("r+b"):
        assert cli.main(args) == 2
    assert database.read_bytes() == before


@pytest.mark.parametrize("name", ["target", "monthly"])
def test_restore003_directory_identity_remains_locked_during_service_construction(cli, inputs, monkeypatch, tmp_path, name):
    paths, args = inputs
    denied = []
    def factory(*_args, **_kwargs):
        with pytest.raises(PermissionError):
            paths[name].rename(tmp_path / "displaced")
        denied.append(True)
        raise RuntimeError("synthetic stop before restore")
    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: object())
    monkeypatch.setattr(cli, "make_backup_service", factory)
    assert cli.main(args) == 1
    assert denied == [True]
    assert paths[name].is_dir() and not (tmp_path / "displaced").exists()


def test_restore007_original_engine_cannot_write_or_create_sidecars(cli, inputs):
    paths, _ = inputs
    database = paths["data"] / "finance_receipts.sqlite3"
    before = database.read_bytes()
    with cli.readonly_engine(database) as engine:
        with engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA query_only").scalar() == 1
            with pytest.raises(Exception, match="readonly"):
                connection.exec_driver_sql("INSERT INTO synthetic VALUES ('forbidden')")
    assert database.read_bytes() == before
    assert sorted(item.name for item in paths["data"].iterdir()) == [database.name]


@pytest.mark.parametrize("failed_stage", ["restore", "truth", "business", "rebuild", "exception"])
def test_restore005_006_failed_stage_stops_retains_partial_and_hides_details(cli, inputs, monkeypatch, capsys, failed_stage):
    paths, args = inputs
    calls = []
    closed = []
    report = SimpleNamespace(ok=failed_stage != "truth", close=lambda: closed.append(True))
    def restore(*_args):
        calls.append("restore")
        (paths["target"] / "partial.txt").write_bytes(b"retain synthetic partial")
        if failed_stage == "exception":
            raise RuntimeError("SECRET rest:https://sensitive.example/private")
        return SimpleNamespace(restic_ok=failed_stage != "restore", report=report, root=paths["target"])
    def business(_root):
        calls.append("business")
        return SimpleNamespace(ok=failed_stage != "business")
    def rebuild(*_args):
        calls.append("rebuild")
        (paths["monthly"] / "partial.txt").write_bytes(b"retain synthetic monthly partial")
        return SimpleNamespace(ok=False, packages=())
    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: object())
    monkeypatch.setattr(cli, "make_backup_service", lambda *_args, **_kwargs: SimpleNamespace(restore=restore))
    monkeypatch.setattr(cli, "verify_restored_business", business)
    monkeypatch.setattr(cli, "rebuild_restored_months", rebuild)
    assert cli.main(args) == 1
    assert calls == {"restore": ["restore"], "truth": ["restore"], "exception": ["restore"],
        "business": ["restore", "business"], "rebuild": ["restore", "business", "rebuild"]}[failed_stage]
    assert (paths["target"] / "partial.txt").read_bytes() == b"retain synthetic partial"
    if failed_stage == "rebuild":
        assert (paths["monthly"] / "partial.txt").is_file()
    if failed_stage != "exception":
        assert closed == [True]
    captured = capsys.readouterr()
    assert "SECRET" not in captured.err and "sensitive.example" not in captured.err
    assert "Traceback" not in captured.err and "保留" in captured.err


@pytest.fixture
def recorded_backup(tmp_path):
    helpers = runpy.run_path(str(Path(__file__).parents[1] / "e2e" / "support.py"))
    restic_helpers = runpy.run_path(str(Path(__file__).with_name("test_restore.py")))
    wb = helpers["Workbench"](tmp_path / "fixture")
    rid, _ = wb.review()
    wb.login()
    assert wb.confirm(rid).status_code == 303
    roots = {name: tmp_path / name for name in ("A", "B", "staging", "target", "monthly")}
    for root in roots.values():
        root.mkdir()
    config_path = tmp_path / "backup.json"
    config_path.write_text(json.dumps({"schema": "finance-backup-config/v1",
        "A": str(roots["A"]), "B": str(roots["B"]), "staging": str(roots["staging"])}), encoding="utf-8")
    from finance_receipts.backup.config import load_config, make_backup_service
    credentials = restic_helpers["FakeCredentials"]()
    runner = restic_helpers["FakeResticRunner"](tmp_path)
    config = load_config(config_path)
    service = make_backup_service(config, data_root=wb.root, credentials=credentials, runner=runner)
    result = service.backup("A")
    assert result.verification_status == "VERIFIED"
    wb.client.close()
    service.engine.dispose()
    runner.calls.clear()
    credentials.calls.clear()
    args = ["--config", str(config_path), "--data-root", str(wb.root), "--repository", "A",
            "--snapshot", result.snapshot_id, "--target", str(roots["target"]),
            "--monthly-output", str(roots["monthly"]), "--period", "2026-08"]
    return wb.root, roots, args, runner, credentials


@pytest.mark.parametrize("recorded", [True, False])
def test_restore004_008_real_service_business_and_monthly_roundtrip(cli, recorded_backup, monkeypatch, capsys, recorded):
    live, roots, args, runner, credentials = recorded_backup
    original_factory = cli.make_backup_service
    monkeypatch.setattr(cli, "WindowsCredentialManager", lambda: credentials)
    monkeypatch.setattr(cli, "make_backup_service", lambda config, **kwargs:
        original_factory(config, **kwargs, runner=runner))
    before = {path.relative_to(live).as_posix(): sha256(path.read_bytes()).hexdigest()
              for path in live.rglob("*") if path.is_file()}
    if not recorded:
        args = replace(args, "--snapshot", "f" * 64)
    assert cli.main(args) == (0 if recorded else 1)
    after = {path.relative_to(live).as_posix(): sha256(path.read_bytes()).hexdigest()
             for path in live.rglob("*") if path.is_file()}
    assert after == before
    if recorded:
        assert len(runner.calls) == len(credentials.calls) == 1
        assert runner.calls[0][0][0] == "restore"
        receipt = json.loads((roots["monthly"] / "rehearsal.json").read_text(encoding="utf-8"))
        assert receipt["published"] is False and receipt["packages"][0]["item_count"] == 1
        assert "未替换" in capsys.readouterr().out
    else:
        assert runner.calls == credentials.calls == []
        assert not list(roots["target"].iterdir()) and not list(roots["monthly"].iterdir())
