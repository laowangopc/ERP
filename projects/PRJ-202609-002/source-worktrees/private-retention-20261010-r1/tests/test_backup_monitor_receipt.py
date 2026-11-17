"""Backup health must consume a verified receipt, not an unproved 'created'.

All material is generated locally. Windows protocol fixtures replace only host
controls and the native CLI, never run a service, restore data or operate D2.
The unchanged recovery.backup engine is exercised separately on tiny synthetic
files. Neither a protocol fixture nor an archive hash proves cold recovery.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

import pytest

from deploy.recovery import backup as native_backup
from production.monitoring import RuntimeMonitoring
from production.monitoring_state import MonitoringAlertState


UTC = timezone.utc
NOW = datetime(2026, 10, 12, 3, 5, tzinfo=UTC)
INTEGRATION = Path(__file__).absolute().parents[1]
ARCHIVE = "lan-20261012-030000.zip"
CYCLE = "cycle-20261012-030000.json"


def _zip_bytes(tmp_path):
    payload = tmp_path / "payload.zip"
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("SYNTHETIC_ONLY", "function-agents-integration/1\n")
        archive.writestr("finance/originals/synthetic.txt", "SYNTHETIC_PRIVATE_BACKUP_BODY")
    return payload.read_bytes()


def _record(raw):
    return {"started_utc": "2026-10-12T03:00:00+00:00", "finished_utc": "2026-10-12T03:01:00+00:00",
        "backup": "created", "restart": "requested", "private_note": "SYNTHETIC_PRIVATE_CYCLE_BODY",
        "archive_receipt": {"schema": "function-agents-backup-receipt/1", "archive_name": ARCHIVE,
            "bytes": len(raw), "files": 2, "sha256": sha256(raw).hexdigest(),
            "verified_utc": "2026-10-12T03:00:30+00:00"}}


def _install(tmp_path, *, archive=True):
    install = tmp_path / "install"
    data = install / "data"
    backups = install / "backups"
    data.mkdir(parents=True)
    backups.mkdir()
    raw = _zip_bytes(tmp_path)
    record = _record(raw)
    if archive:
        (backups / ARCHIVE).write_bytes(raw)
    _write_record(backups, record)
    return data, backups, record, raw


def _write_record(backups, record, *, name=CYCLE):
    (backups / name).write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


def _check(data, now=NOW):
    result = RuntimeMonitoring(data, "production", now=now)._backup()
    assert "SYNTHETIC_PRIVATE" not in json.dumps(result, ensure_ascii=False)
    assert str(data.parent) not in json.dumps(result, ensure_ascii=False)
    assert "sha256" not in result and "archive_name" not in result
    return result


def _refused(data):
    result = _check(data)
    assert result["status"] in {"blocked", "critical"}
    assert result["next_step"]
    return result


def test_created_without_archive_is_not_success(tmp_path):
    data, _, _, _ = _install(tmp_path, archive=False)
    _refused(data)


def test_verified_archive_passes_without_exposing_source_data(tmp_path):
    data, backups, _, raw = _install(tmp_path)
    before = {p.name: p.read_bytes() for p in backups.iterdir()}
    result = _check(data)
    assert result["status"] == "pass" and result["archive_verified"] is True
    assert result["archive_count"] == 1
    assert before == {p.name: p.read_bytes() for p in backups.iterdir()}
    assert (backups / ARCHIVE).read_bytes() == raw


@pytest.mark.parametrize("key,value", [
    ("started_utc", None), ("started_utc", "invalid"), ("started_utc", "2026-10-12T03:00:00"),
    ("started_utc", 1), ("started_utc", "2026-10-13T03:00:00+00:00"),
    ("finished_utc", None), ("finished_utc", "invalid"), ("finished_utc", "2026-10-12T03:01:00"),
    ("finished_utc", "2026-10-12T02:59:59+00:00"),
    ("finished_utc", "2026-10-13T03:00:00+00:00"),
])
def test_missing_invalid_naive_future_or_reversed_cycle_time_cannot_pass(tmp_path, key, value):
    data, backups, record, _ = _install(tmp_path)
    record[key] = value
    _write_record(backups, record)
    _refused(data)


@pytest.mark.parametrize("record", [[], None, "created", 1, True])
def test_non_object_cycle_is_actionable_not_an_exception(tmp_path, record):
    data, backups, _, _ = _install(tmp_path)
    _write_record(backups, record)
    assert _refused(data)["status"] == "blocked"


def test_duplicate_cycle_fields_are_not_last_write_wins(tmp_path):
    data, backups, record, _ = _install(tmp_path)
    raw = json.dumps(record)
    (backups / CYCLE).write_text(raw[:-1] + ', "backup": "failed"}', encoding="utf-8")
    assert _refused(data)["status"] == "blocked"


@pytest.mark.parametrize("receipt", [None, {}, [], {"schema": "legacy"}])
def test_legacy_or_missing_receipt_never_invents_archive_association(tmp_path, receipt):
    data, backups, record, _ = _install(tmp_path)
    if receipt is None:
        record.pop("archive_receipt")
    else:
        record["archive_receipt"] = receipt
    _write_record(backups, record)
    _refused(data)


@pytest.mark.parametrize("key,value", [
    ("schema", "wrong"), ("archive_name", "../outside.zip"), ("archive_name", "D:/outside.zip"),
    ("archive_name", "lan-20261012-030000.zip:stream"), ("archive_name", "other.zip"),
    ("archive_name", "lan-20261012-030001.zip"), ("archive_name", None),
    ("bytes", 0), ("bytes", -1), ("bytes", True), ("bytes", "100"), ("bytes", 1.5),
    ("sha256", "0" * 64), ("sha256", "f" * 63), ("sha256", "F" * 64), ("sha256", None),
    ("files", 0), ("files", True), ("files", "2"),
    ("verified_utc", None), ("verified_utc", "2026-10-12T03:00:30"),
    ("verified_utc", "2026-10-12T02:50:00+00:00"),
    ("verified_utc", "2026-10-13T03:00:00+00:00"),
])
def test_invalid_receipt_or_wrong_archive_cannot_pass(tmp_path, key, value):
    data, backups, record, _ = _install(tmp_path)
    record["archive_receipt"][key] = value
    _write_record(backups, record)
    _refused(data)


def test_size_mismatch_is_refused(tmp_path):
    data, backups, record, _ = _install(tmp_path)
    record["archive_receipt"]["bytes"] += 1
    _write_record(backups, record)
    _refused(data)


def test_same_size_replacement_with_restored_mtime_is_rehashed(tmp_path):
    data, backups, _, raw = _install(tmp_path)
    archive = backups / ARCHIVE
    before = archive.stat()
    monitor = RuntimeMonitoring(data, "production", now=NOW)
    assert monitor._backup()["status"] == "pass"
    archive.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    os.utime(archive, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert monitor._backup()["status"] in {"blocked", "critical"}


@pytest.mark.parametrize("kind", ["archive", "latest-cycle"])
def test_hardlinks_are_refused_without_falling_back_to_an_older_success(tmp_path, kind):
    data, backups, record, _ = _install(tmp_path)
    if kind == "archive":
        os.link(backups / ARCHIVE, tmp_path / "archive-hardlink.zip")
    else:
        _write_record(backups, record, name="cycle-20261012-030100.json")
        os.link(backups / "cycle-20261012-030100.json", tmp_path / "cycle-hardlink.json")
    _refused(data)


def test_latest_invalid_record_does_not_use_an_older_valid_cycle(tmp_path):
    data, backups, _, _ = _install(tmp_path)
    (backups / "cycle-20261012-030100.json").write_text("broken", encoding="utf-8")
    _refused(data)


def test_file_changed_during_hashing_is_refused(tmp_path, monkeypatch):
    data, backups, _, _ = _install(tmp_path)
    archive = backups / ARCHIVE
    original = Path.open
    changed = [False]

    class MutatingReader:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

        def fileno(self):
            return self.handle.fileno()

        def read(self, size=-1):
            chunk = self.handle.read(size)
            if not changed[0]:
                changed[0] = True
                with original(archive, "ab") as writer:
                    writer.write(b"CHANGED_DURING_HASH")
            return chunk

    def opened(path, *args, **kwargs):
        handle = original(path, *args, **kwargs)
        return MutatingReader(handle) if path == archive and args and args[0] == "rb" else handle

    monkeypatch.setattr(Path, "open", opened)
    _refused(data)
    assert changed[0]


def test_stale_backup_warns_only_after_integrity_is_verified(tmp_path):
    data, backups, _, raw = _install(tmp_path)
    result = _check(data, NOW + timedelta(hours=27))
    assert result["status"] == "warning" and result["archive_verified"] is True
    (backups / ARCHIVE).write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    assert _check(data, NOW + timedelta(hours=27))["status"] in {"blocked", "critical"}


def test_ack_read_recovery_and_recurrence_use_actual_archive_integrity(tmp_path):
    data, backups, _, raw = _install(tmp_path)
    business = data / "unchanged-business.txt"
    business.write_bytes(b"SYNTHETIC_UNCHANGED_BUSINESS")
    current = [NOW]
    monitor = RuntimeMonitoring(data, "production", now=lambda: current[0])
    state = MonitoringAlertState(data.parent, now=lambda: current[0])

    def observe():
        check = monitor._backup()
        return state.observe({"checks": [check], "healthy": check["status"] == "pass"})

    assert observe()["alerts"] == []
    (backups / ARCHIVE).write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    current[0] += timedelta(seconds=1)
    failed = observe()
    assert len(failed["alerts"]) == 1 and failed["healthy"] is False
    alert = failed["alerts"][0]
    acknowledged = state.acknowledge(failed, "backups", alert["alert_key"], "synthetic-admin")
    assert acknowledged["healthy"] is False and acknowledged["alerts"][0]["alert_state"] == "acknowledged"
    notification = state.notifications()["notifications"][-1]
    state.read_notification(notification["id"], "synthetic-admin")
    assert observe()["healthy"] is False
    (backups / ARCHIVE).write_bytes(raw)
    current[0] += timedelta(seconds=1)
    assert observe()["alerts"] == []
    assert state.notifications()["notifications"][-1]["action"] == "resolved"
    (backups / ARCHIVE).write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    current[0] += timedelta(seconds=1)
    recurring = observe()
    assert recurring["alerts"][0]["alert_state"] == "reopened"
    assert state.notifications()["notifications"][-1]["action"] == "reopened"
    assert business.read_bytes() == b"SYNTHETIC_UNCHANGED_BUSINESS"
    assert "SYNTHETIC_PRIVATE" not in json.dumps(state.notifications(), ensure_ascii=False)


def test_receipt_matches_unchanged_native_backup_engine_without_restoration(tmp_path):
    install = tmp_path / "native-backup-only"
    data = install / "data"
    data.mkdir(parents=True)
    marker = data / "SYNTHETIC_ONLY"
    marker.write_bytes(b"function-agents-integration/1\n")
    original = data / "finance" / "originals" / "synthetic.txt"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"SYNTHETIC_PRIVATE_BACKUP_BODY")
    backups = install / "backups"
    backups.mkdir()
    started = datetime.now(UTC)
    result = native_backup(data, backups / ARCHIVE)
    verified = datetime.now(UTC)
    raw = (backups / ARCHIVE).read_bytes()
    record = _record(raw)
    record.update(started_utc=started.isoformat(), finished_utc=verified.isoformat())
    record["archive_receipt"].update(verified_utc=verified.isoformat(), files=result["files"],
                                      sha256=result["sha256"], bytes=len(raw))
    _write_record(backups, record)
    assert _check(data, verified)["status"] == "pass"
    assert result["sha256"] == sha256(raw).hexdigest() and result["files"] == 2
    assert marker.read_bytes() == b"function-agents-integration/1\n"
    assert original.read_bytes() == b"SYNTHETIC_PRIVATE_BACKUP_BODY"


_NATIVE_FIXTURE = r'''using System;
using System.IO;
class ProtocolOnly {
  static int Main(string[] args) {
    string here = AppDomain.CurrentDomain.BaseDirectory;
    string output = args[args.Length - 1];
    if (File.ReadAllText(Path.Combine(here, "create-output.txt")).Trim() == "true" && !File.Exists(output))
      File.Copy(Path.Combine(here, "synthetic-payload.zip"), output, false);
    File.AppendAllText(Path.Combine(here, "protocol-invocations.txt"), String.Join("|", args) + "\n");
    string result = File.ReadAllText(Path.Combine(here, "native-result.txt"));
    Console.OutputEncoding = new System.Text.UTF8Encoding(false);
    Console.WriteLine(result.Replace("__OUTPUT__", output.Replace("\\", "\\\\")));
    return Int32.Parse(File.ReadAllText(Path.Combine(here, "native-exit.txt")).Trim());
  }
}
'''


@pytest.fixture(scope="module")
def protocol_binary(tmp_path_factory):
    root = tmp_path_factory.mktemp("backup-protocol-compiler")
    compiler = Path("C:/Windows/Microsoft.NET/Framework64/v4.0.30319/csc.exe")
    assert compiler.is_file(), "Existing Windows compiler is required; do not install a toolchain or skip."
    source = root / "ProtocolOnly.cs"
    source.write_text(_NATIVE_FIXTURE, encoding="utf-8")
    output = root / "ProtocolOnly.exe"
    job = subprocess.run([str(compiler), "/nologo", "/target:exe", "/out:" + str(output), str(source)],
        capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    assert job.returncode == 0, job.stdout.decode("utf-8", errors="replace")
    (root / "compiler-protocol-evidence.json").write_text(json.dumps({"actual_exit": job.returncode,
        "compiler_sha256": sha256(compiler.read_bytes()).hexdigest(),
        "fixture_source_sha256": sha256(source.read_bytes()).hexdigest(),
        "fixture_binary_sha256": sha256(output.read_bytes()).hexdigest(),
        "scope": "test-only native CLI protocol; no service, data restoration, center or D2"}), encoding="utf-8")
    return output


_TEST_COMMON = r'''$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
function Assert-OrdinaryPath([string]$Path, [switch]$Local) {
    $full = [IO.Path]::GetFullPath($Path)
    $allowed = '__PROTOCOL_ALLOWED_ROOT__'
    if (-not $full.Equals($allowed, [StringComparison]::OrdinalIgnoreCase) -and -not $full.StartsWith($allowed + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { throw 'Outside protocol fixture refused.' }
    $cursor = $full
    while ($cursor) {
        if ((Test-Path -LiteralPath $cursor) -and ((Get-Item -LiteralPath $cursor -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Linked fixture path refused.' }
        $next = Split-Path $cursor -Parent
        if ($next -eq $cursor) { break }
        $cursor = $next
    }
    return $full
}
function Read-Install([string]$Root) {
    $script:fixtureRoot = Assert-OrdinaryPath $Root -Local
    if (-not (Test-Path -LiteralPath (Join-Path $Root 'PROTOCOL_TEST_ONLY'))) { throw 'Not a protocol fixture.' }
    return (Get-Content -LiteralPath (Join-Path $Root 'test-controls.json') -Raw -Encoding utf8 | ConvertFrom-Json)
}
function Assert-TaskBinding([string]$Root, $Config) { return [pscustomobject]@{ State=$Config.task_state } }
function Assert-Admin { }
function Get-Volume { param($DriveLetter, $ErrorAction); $cfg=Read-Install $script:fixtureRoot; return [pscustomobject]@{ SizeRemaining=$cfg.free_bytes } }
function Write-NewUtf8([string]$Path, [string]$Text) {
    $stream=[IO.File]::Open($Path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try { $bytes=[Text.UTF8Encoding]::new($false).GetBytes($Text); $stream.Write($bytes,0,$bytes.Length) } finally { $stream.Dispose() }
}
'''


def _protocol_install(tmp_path, binary, *, native=None, create=True, exit_code=0,
                      task_state="Running", paused=False, restart_fails=False, free_bytes=10 * 1024**3):
    root = tmp_path / "protocol-install"
    scripts = root / "protocol-scripts"
    executable = root / "release" / "finance" / "python" / "python.exe"
    executable.parent.mkdir(parents=True)
    (root / "data").mkdir()
    (root / "state").mkdir()
    (root / "backups").mkdir()
    scripts.mkdir()
    (root / "PROTOCOL_TEST_ONLY").write_text("synthetic protocol fixture\n", encoding="utf-8")
    controls = {"task_state": task_state, "free_bytes": free_bytes, "restart_fails": restart_fails}
    (root / "test-controls.json").write_text(json.dumps(controls), encoding="utf-8")
    if paused:
        (root / "state" / "PAUSED").write_text("true", encoding="utf-8")
    shutil.copyfile(binary, executable)
    raw = _zip_bytes(tmp_path)
    (executable.parent / "synthetic-payload.zip").write_bytes(raw)
    result = {"path": "__OUTPUT__", "files": 2, "sha256": sha256(raw).hexdigest()}
    if native is not None:
        result = native(result) if callable(native) else native
    text = json.dumps(result) if not isinstance(result, str) else result
    (executable.parent / "native-result.txt").write_text(text, encoding="utf-8")
    (executable.parent / "native-exit.txt").write_text(str(exit_code), encoding="utf-8")
    (executable.parent / "create-output.txt").write_text(str(create).lower(), encoding="utf-8")
    for name in ("Backup-Lan.ps1", "Backup-Cycle.ps1"):
        shutil.copyfile(INTEGRATION / "deploy" / name, scripts / name)
    fixture_root = str(root.resolve(strict=True)).replace("'", "''")
    # Windows PowerShell 5.1 otherwise decodes this Unicode root literal as ANSI.
    # The complete fixture boundary predicate remains unchanged.
    (scripts / "Common.ps1").write_text(_TEST_COMMON.replace('__PROTOCOL_ALLOWED_ROOT__', fixture_root), encoding="utf-8-sig")
    for kind in ("Stop", "Start"):
        (scripts / (kind + "-Lan.ps1")).write_text(
            "param([string]$Root)\n$ErrorActionPreference='Stop'\n"
            "if (-not (Test-Path -LiteralPath (Join-Path $Root 'PROTOCOL_TEST_ONLY'))) { throw 'Not a test fixture.' }\n"
            "[IO.File]::AppendAllText((Join-Path $Root 'state\\protocol-actions.txt'),'" + kind + "' + [Environment]::NewLine)\n"
            + ("$cfg=Get-Content -LiteralPath (Join-Path $Root 'test-controls.json') -Raw -Encoding utf8 | ConvertFrom-Json\n"
               "if ($cfg.restart_fails) { throw 'Synthetic restart control failed.' }\n" if kind == "Start" else ""), encoding="utf-8")
    (scripts / "Invoke-Protocol.ps1").write_text(
        "param([string]$Root,[string]$Kind,[switch]$Receipt)\n$ErrorActionPreference='Stop'\n"
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)\n"
        "if ($Kind -eq 'cycle') { & (Join-Path $PSScriptRoot 'Backup-Cycle.ps1') -Root $Root }\n"
        "elseif ($Receipt) { $value=& (Join-Path $PSScriptRoot 'Backup-Lan.ps1') -Root $Root -PassThru; $value | ConvertTo-Json -Compress -Depth 4 }\n"
        "else { & (Join-Path $PSScriptRoot 'Backup-Lan.ps1') -Root $Root }\n", encoding="utf-8")
    return root, raw, result


def _call_script(root, kind="direct", *, receipt=False):
    script = root / "protocol-scripts" / "Invoke-Protocol.ps1"
    command = ["C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe", "-NoProfile", "-NonInteractive",
        "-ExecutionPolicy", "Bypass", "-File", str(script), "-Root", str(root), "-Kind", kind]
    if receipt:
        command += ["-Receipt"]
    job = subprocess.run(command, capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    seq = len(list(root.glob("*-protocol-evidence.json"))) + 1
    name = f"call-{seq:02d}-protocol"
    (root / (name + "-stdout.log")).write_bytes(job.stdout)
    (root / (name + "-stderr.log")).write_bytes(job.stderr)
    (root / (name + "-evidence.json")).write_text(json.dumps({"actual_exit": job.returncode, "kind": kind,
        "receipt_requested": receipt, "stdout_sha256": sha256(job.stdout).hexdigest(),
        "stderr_sha256": sha256(job.stderr).hexdigest(), "center_operations": 0, "D2_retry": False,
        "scripts": {name: sha256((root / "protocol-scripts" / name).read_bytes()).hexdigest()
                    for name in ("Backup-Lan.ps1", "Backup-Cycle.ps1")}}), encoding="utf-8")
    return job


def test_windows_default_backup_output_contract_is_preserved(tmp_path, protocol_binary):
    root, raw, native = _protocol_install(tmp_path, protocol_binary)
    job = _call_script(root)
    assert job.returncode == 0, job.stderr.decode("utf-8", errors="replace")
    result = json.loads(job.stdout.decode("utf-8").strip())
    assert result["files"] == native["files"] and result["sha256"] == sha256(raw).hexdigest()
    assert set(result) == {"path", "files", "sha256"}
    assert Path(result["path"]).read_bytes() == raw


def test_windows_receipt_is_verified_and_bounded(tmp_path, protocol_binary):
    root, raw, _ = _protocol_install(tmp_path, protocol_binary)
    job = _call_script(root, receipt=True)
    assert job.returncode == 0, job.stderr.decode("utf-8", errors="replace")
    result = json.loads(job.stdout.decode("utf-8").strip())
    assert result["schema"] == "function-agents-backup-receipt/1"
    assert set(result) == {"schema", "archive_name", "bytes", "files", "sha256", "verified_utc"}
    assert result["bytes"] == len(raw) and result["sha256"] == sha256(raw).hexdigest()
    assert (root / "backups" / result["archive_name"]).read_bytes() == raw
    assert str(root) not in job.stdout.decode("utf-8")


@pytest.mark.parametrize("native,create,exit_code", [
    (lambda r: {**r, "sha256": "0" * 64}, True, 0),
    (lambda r: {**r, "path": "D:/outside.zip"}, True, 0),
    (lambda r: {**r, "files": 0}, True, 0),
    (lambda r: {**r, "files": True}, True, 0),
    (lambda r: {**r, "files": "2"}, True, 0),
    ([], True, 0), ("not-json", True, 0), ("{}\n{}", True, 0),
    (None, False, 0), (None, True, 7),
])
def test_windows_unproved_native_success_is_refused(tmp_path, protocol_binary, native, create, exit_code):
    root, _, _ = _protocol_install(tmp_path, protocol_binary, native=native, create=create, exit_code=exit_code)
    job = _call_script(root)
    assert job.returncode != 0
    assert not list((root / "backups").glob("cycle-*.json"))


def test_windows_cycle_produces_a_receipt_that_monitor_can_consume(tmp_path, protocol_binary):
    root, raw, _ = _protocol_install(tmp_path, protocol_binary)
    job = _call_script(root, "cycle")
    assert job.returncode == 0, job.stderr.decode("utf-8", errors="replace")
    records = list((root / "backups").glob("cycle-*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text(encoding="utf-8"))
    assert record["backup"] == "created" and record["restart"] == "requested"
    assert record["archive_receipt"]["sha256"] == sha256(raw).hexdigest()
    assert str(root) not in records[0].read_text(encoding="utf-8")
    assert RuntimeMonitoring(root / "data", "production")._backup()["status"] == "pass"
    assert (root / "state" / "protocol-actions.txt").read_text().splitlines() == ["Stop", "Start"]


@pytest.mark.parametrize("cause", ["native-failure", "wrong-hash", "missing-archive", "no-space", "restart-failure"])
def test_windows_failed_cycle_keeps_failure_and_restarts_only_after_stop(tmp_path, protocol_binary, cause):
    root, _, _ = _protocol_install(tmp_path, protocol_binary,
        native=(lambda r: {**r, "sha256": "0" * 64}) if cause == "wrong-hash" else None,
        create=cause != "missing-archive", exit_code=7 if cause == "native-failure" else 0,
        restart_fails=cause == "restart-failure", free_bytes=1 if cause == "no-space" else 10 * 1024**3)
    job = _call_script(root, "cycle")
    assert job.returncode != 0
    records = list((root / "backups").glob("cycle-*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text(encoding="utf-8"))
    if cause == "restart-failure":
        assert record["backup"] == "created" and record["restart"] == "not-started"
    else:
        assert record["backup"] == "failed" and record["restart"] == "requested"
        assert "archive_receipt" not in record
    assert record["finished_utc"]
    assert RuntimeMonitoring(root / "data", "production")._backup()["status"] in {"blocked", "critical"}
    assert (root / "state" / "protocol-actions.txt").read_text().splitlines() == ["Stop", "Start"]


@pytest.mark.parametrize("condition", ["paused", "stopped"])
def test_windows_cycle_respects_maintenance_stop_and_pause(tmp_path, protocol_binary, condition):
    root, _, _ = _protocol_install(tmp_path, protocol_binary, paused=condition == "paused",
                                 task_state="Ready" if condition == "stopped" else "Running")
    job = _call_script(root, "cycle")
    assert job.returncode == 0
    assert not list((root / "backups").glob("cycle-*.json"))
    assert not (root / "state" / "protocol-actions.txt").exists()
    assert not (root / "release" / "finance" / "python" / "protocol-invocations.txt").exists()


@pytest.mark.parametrize("outside_kind", ["sibling", "prefix-collision"])
def test_windows_protocol_fixture_refuses_other_install_roots(tmp_path, protocol_binary, outside_kind):
    root, _, _ = _protocol_install(tmp_path, protocol_binary)
    outside = root.parent / ("sibling-root" if outside_kind == "sibling" else root.name + "-collision")
    probe = root / "protocol-scripts" / "Check-Fixture-Boundary.ps1"
    probe.write_text("param([string]$Outside)\n$ErrorActionPreference='Stop'\n"
        ". (Join-Path $PSScriptRoot 'Common.ps1')\nAssert-OrdinaryPath $Outside -Local\n", encoding="utf-8")
    job = subprocess.run(["C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe", "-NoProfile",
        "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(probe), "-Outside", str(outside)],
        capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    assert job.returncode != 0
    assert b"Outside protocol fixture refused." in job.stderr
    assert not (root / "release" / "finance" / "python" / "protocol-invocations.txt").exists()
