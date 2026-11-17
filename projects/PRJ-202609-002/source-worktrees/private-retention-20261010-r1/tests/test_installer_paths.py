"""Execute the installer's directory preflight in Windows PowerShell 5.1.

No credentials, instance directory, task or firewall rule are created.
The shared runtime parent already exists on the test machine.
"""
import os
from pathlib import Path
import subprocess

import pytest


BASE = Path(__file__).resolve().parents[1]
POWERSHELL = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
# Keep the child in a local Windows directory; the source workspace is UNC.
POWERSHELL_CWD = Path(os.environ.get("SystemRoot", "C:/Windows"))
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows installer")


def run_ps(body):
    common = str(BASE / "deploy/Common.ps1").replace("'", "''")
    script = "$ErrorActionPreference = 'Stop'\n. '" + common + "'\n" + body
    # Windows PowerShell 5.1 hangs on -EncodedCommand for scripts containing
    # grouping expressions or blocks on this host; pass one command argument.
    return subprocess.run([str(POWERSHELL), "-NoProfile", "-ExecutionPolicy", "Bypass",
                           "-Command", script], capture_output=True, timeout=30,
                          cwd=str(POWERSHELL_CWD))


@pytest.mark.parametrize("instance", ["production-01", "staging-01"])
def test_installer_accepts_existing_runtime_parent(instance):
    source = (BASE / "deploy/Install-Lan.ps1").read_text(encoding="utf-8-sig")
    # Run the real ACL + parent-preparation block, stopping before instance creation.
    block = source.split("# New root is created with protected ACL", 1)[1]
    block = block[block.index("$acl ="):].split("$directory =", 1)[0]
    result = run_ps(
        "if (-not (Test-Path -LiteralPath 'D:\\CodexRuntime\\function-agents-integration' -PathType Container)) { throw 'Test prerequisite absent' }\n"
        "$root = Assert-OrdinaryPath 'D:\\CodexRuntime\\function-agents-integration\\lan-" + instance + "' -Local\n"
        + block + "\nWrite-Output 'PARENT_OK'\n"
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert b"PARENT_OK" in result.stdout


@pytest.mark.parametrize("path", [
    "D:\\", "D:\\CodexRuntime", "D:\\CodexRuntime\\function-agents-integration",
    "D:\\CodexRuntime\\function-agents-integration-other\\lan-production-01",
    "D:\\CodexRuntime\\function-agents-integration\\..\\outside",
    "C:\\CodexRuntime\\function-agents-integration\\lan-production-01",
    "\\\\192.168.1.10\\g\\deploy",
])
def test_local_instance_guard_still_rejects_outside_paths(path):
    result = run_ps("try { Assert-OrdinaryPath '" + path + "' -Local | Out-Null }\n"
                    "catch { if ($_.Exception.Message -eq 'Local path outside the dedicated runtime refused.') { exit 0 }; throw }\nexit 1")
    assert result.returncode == 0, result.stderr.decode(errors="replace")
