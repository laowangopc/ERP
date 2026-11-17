"""Execute native PS launch forwarding; a tiny local EXE captures, never serves."""
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import subprocess
from uuid import uuid4

import pytest

ROOT = Path(os.environ.get('PRJ002_NATIVE_ENTRY_SOURCE', str(Path(__file__).resolve().parents[1])))
PWSH = Path('C:/Users/Xiaoniba/.cache/codex-runtimes/codex-primary-runtime/dependencies/native/powershell/pwsh.exe')
CSC = Path('C:/Windows/Microsoft.NET/Framework64/v4.0.30319/csc.exe')
OWN = 'projects/PRJ-202609-002/integration/'


def write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def repin(root):
    files = {path.relative_to(root).as_posix(): dict(size=path.stat().st_size,
        sha256=sha256(path.read_bytes()).hexdigest()) for path in root.rglob('*')
        if path.is_file() and path.name != 'integration-manifest.json'}
    raw = json.dumps(dict(schema='function-lab-package/1', files=files), indent=2).encode('utf-8')
    write(root / 'integration-manifest.json', raw)
    return sha256(raw).hexdigest()


@pytest.fixture
def release(tmp_path):
    assert PWSH.is_file() and CSC.is_file()
    root = tmp_path / 'release'
    write(root / 'Start-Test.ps1', (ROOT / 'scripts/Package-Start.ps1').read_bytes())
    write(root / 'Verify-Package.ps1', (ROOT / 'scripts/Verify-Package.ps1').read_bytes())
    write(root / OWN / 'Start-Test.ps1', (ROOT / 'Start-Test.ps1').read_bytes())
    # The PS script calls this path but it must never start a server, touch a
    # business DB, inspect credentials, or make any model/network request.
    compiler_source = tmp_path / 'Capture.cs'
    compiler_source.write_text('using System;using System.IO;class Capture{static int Main(string[] args){'
        'File.WriteAllLines(Environment.GetEnvironmentVariable("PRJ002_NATIVE_CAPTURE"),args);return 0;}}', encoding='utf-8')
    executable = root / 'finance/python/python.exe'
    executable.parent.mkdir(parents=True)
    compiled = subprocess.run([str(CSC), '/nologo', '/target:exe', '/out:' + str(executable), str(compiler_source)],
        capture_output=True, timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert compiled.returncode == 0, compiled.stdout.decode(errors='replace')
    assert executable.is_file()
    capture, prompts = tmp_path / 'captured-args.txt', tmp_path / 'prompts.txt'
    digest = repin(root)
    return root, digest, capture, prompts


def native(release, tmp_path, *, root_entry=False, pin=None, mutation=None):
    root, digest, capture, prompts = release
    if mutation == 'corrupt':
        (root / OWN / 'Start-Test.ps1').write_bytes(b'throw "changed entry"\n')
    elif mutation == 'manifest-changed-after-verify':
        verify = root / 'Verify-Package.ps1'
        verify.write_bytes(verify.read_bytes() + b'\n[IO.File]::AppendAllText((Join-Path $PSScriptRoot "integration-manifest.json")," ")\n')
        digest = repin(root)
    elif mutation == 'bare':
        (root / 'integration-manifest.json').unlink()
    entry = root / 'Start-Test.ps1' if root_entry else root / OWN / 'Start-Test.ps1'
    harness = tmp_path / ('invoke-' + str(uuid4()) + '.ps1')
    arguments = '-DataRoot $env:PRJ002_NATIVE_DATA -Port 59112 -FinancePort 59113'
    if not root_entry:
        arguments += ' -FinancePackage $env:PRJ002_NATIVE_FINANCE'
    if pin is not None:
        arguments += ' -ReleaseManifestSha256 $env:PRJ002_NATIVE_PIN'
    harness.write_text("$ErrorActionPreference='Stop'\n"
        "function global:Read-Host { param($Prompt,[switch]$AsSecureString); "
        "[IO.File]::AppendAllText($env:PRJ002_NATIVE_PROMPTS,'prompt'); "
        "ConvertTo-SecureString 'Synthetic-Native-2026!' -AsPlainText -Force }\n"
        "& $env:PRJ002_NATIVE_ENTRY " + arguments + "\n"
        "if(Test-Path Env:FUNCTION_LAB_PASSWORD){throw 'Temporary password retained'}\n", encoding='utf-8-sig')
    env = {key:value for key,value in os.environ.items() if key.upper() in
           {'SYSTEMROOT','WINDIR','COMSPEC','PATH','PATHEXT','TEMP','TMP'}}
    env.update(PRJ002_NATIVE_CAPTURE=str(capture), PRJ002_NATIVE_PROMPTS=str(prompts),
        PRJ002_NATIVE_ENTRY=str(entry), PRJ002_NATIVE_FINANCE=str(root / 'finance'),
        PRJ002_NATIVE_DATA=str(tmp_path / 'never create user data'), PRJ002_NATIVE_PIN=pin or '')
    child = subprocess.run([str(PWSH), '-NoLogo', '-NoProfile', '-NonInteractive', '-File', str(harness)],
        env=env, capture_output=True, timeout=40, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    args = capture.read_text(encoding='utf-8-sig').splitlines() if capture.exists() else []
    assert not (tmp_path / 'never create user data').exists()
    return child, args, digest


def test_package_root_start_forwards_verified_pin(release, tmp_path):
    child, args, digest = native(release, tmp_path, root_entry=True)
    assert child.returncode == 0, child.stderr.decode('utf-8', errors='replace')
    assert '--release-manifest-sha256' in args
    assert args[args.index('--release-manifest-sha256') + 1] == digest
    assert '--synthetic-only' in args
    assert args[args.index('--data-root') + 1] == str(tmp_path / 'never create user data')


@pytest.mark.parametrize('upper', [False, True])
def test_direct_start_forwards_explicit_matching_pin(release, tmp_path, upper):
    pin = release[1].upper() if upper else release[1]
    child, args, digest = native(release, tmp_path, pin=pin)
    assert child.returncode == 0, child.stderr.decode('utf-8', errors='replace')
    assert args[args.index('--release-manifest-sha256') + 1] == digest


@pytest.mark.parametrize('pin', [None, 'b' * 64, 'not-a-digest'])
def test_direct_packaged_start_refuses_untrusted_pin_before_prompt(release, tmp_path, pin):
    child, args, _ = native(release, tmp_path, pin=pin)
    assert child.returncode != 0 and args == []
    assert not release[3].exists()


@pytest.mark.parametrize('mutation', ['corrupt', 'manifest-changed-after-verify'])
def test_root_start_refuses_changed_package_before_prompt(release, tmp_path, mutation):
    child, args, _ = native(release, tmp_path, root_entry=True, mutation=mutation)
    assert child.returncode != 0 and args == []
    assert not release[3].exists()


def test_direct_bare_finance_preserves_legacy_no_outer_manifest(release, tmp_path):
    child, args, _ = native(release, tmp_path, mutation='bare')
    assert child.returncode == 0, child.stderr.decode('utf-8', errors='replace')
    assert '--release-manifest-sha256' not in args and '--synthetic-only' in args


def test_bare_finance_cannot_accept_an_unavailable_outer_pin(release, tmp_path):
    child, args, _ = native(release, tmp_path, pin='a' * 64, mutation='bare')
    assert child.returncode != 0 and args == [] and not release[3].exists()


class CapturedLaunch(Exception):
    pass


def test_native_smoke_forwards_fully_verified_outer_pin(release, tmp_path, monkeypatch):
    root, digest, _, _ = release
    scope = runpy.run_path(str(ROOT / 'scripts/Smoke-Integration.py'))
    captured = {}
    def capture(command, **kwargs):
        captured.update(command=command, environment=kwargs['env'])
        raise CapturedLaunch()
    monkeypatch.setattr(scope['subprocess'], 'Popen', capture)
    with pytest.raises(CapturedLaunch):
        scope['smoke'](root, tmp_path / 'smoke-evidence')
    command = captured['command']
    assert command[command.index('--release-manifest-sha256') + 1] == digest
    assert '--synthetic-only' in command
    assert 'FUNCTION_SILICONFLOW_API_KEY' not in captured['environment']


def test_native_smoke_refuses_tampered_package_before_evidence_or_process(release, tmp_path, monkeypatch):
    root, _, _, _ = release
    (root / OWN / 'Start-Test.ps1').write_bytes(b'tampered')
    scope = runpy.run_path(str(ROOT / 'scripts/Smoke-Integration.py'))
    def forbidden(*a, **k): raise AssertionError('No process on unverified package')
    monkeypatch.setattr(scope['subprocess'], 'Popen', forbidden)
    evidence = tmp_path / 'smoke-evidence'
    with pytest.raises(ValueError):
        scope['smoke'](root, evidence)
    assert not evidence.exists()
