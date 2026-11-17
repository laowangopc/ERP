"""FC-HAR-003: installed Harness kernel, finance preset and synthetic real API."""

from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import socket
import threading
from hashlib import sha256

import pytest


PROJECT = Path(__file__).resolve().parents[3]
SCRIPT = PROJECT / "scripts" / "Test-HarnessFinanceSession.mjs"


def harness_options():
    root = os.environ.get("WZ_FINANCE_TEST_HARNESS_ROOT")
    return ["--harness-root", root] if root else []


def test_fc_har003_preset_compaction_scope_and_release_anchors():
    """F: actual preset composition must not export compaction process-wide."""
    preset = (PROJECT / "harness-profile/agent-preset/finance/agent.cordis.yml").read_bytes()
    text = preset.decode("utf-8")
    assert "name: cordis:group\n  group: true\n  isolate:\n    compaction: true" in text
    assert "    - id: compaction-basic\n      name: '@deepseek-ai/dsh-compaction-basic'" in text
    expected = "'preset/agent.cordis.yml' = '" + sha256(preset).hexdigest() + "'"
    for name in ("Install-HarnessFinanceProfile.ps1", "Start-HarnessFinance.ps1"):
        assert expected in (PROJECT / "scripts" / name).read_text(encoding="utf-8")


def test_fc_har003_real_preset_session_roundtrips():
    """A-F: one actual Agent/Session loop, not direct ToolRuntime registration."""
    assert SCRIPT.is_file(), "FC-HAR-003 real session runner is not implemented"
    node = shutil.which("node")
    assert node, "Node >=22.19 is required for installed rc.7 verification"
    completed = subprocess.run(
        [node, str(SCRIPT), "--python", sys.executable, *harness_options()],
        cwd=PROJECT,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=150,
        env={**os.environ, "WZ_FINANCE_LIVE_CLOUD": "0"},
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["status"] == "passed"
    assert result["preset"] == "finance"
    assert result["kernel_session"] is True
    assert result["durable_verified"] is True
    assert result["tool_roundtrips"] == 2
    assert result["model_requests"] == 3
    assert result["tools_count"] == 7
    assert result["core_auth_rejections"] == 2
    assert result["business_rows_after"] == result["business_rows_before"]
    assert all(value == 0 for value in result["business_rows_after"].values())
    assert result["owned_processes_stopped"] is True
    assert result["runtime_unchanged"] is True
    evidence = Path(result["evidence_root"])
    assert evidence.is_relative_to(PROJECT / ".runtime")
    assert (evidence / "result.json").is_file()
    assert (evidence / "session-evidence.json").is_file()
    assert result["real_cloud_verified"] is False


def test_fc_har003_model_failure_stops_owned_processes_without_retry():
    """F: fail after a real tool roundtrip, preserve evidence and close owners."""
    completed = subprocess.run(
        [shutil.which("node"), str(SCRIPT), "--python", sys.executable,
         "--inject-failure", "after-first-tool-result", *harness_options()],
        cwd=PROJECT, text=True, encoding="utf-8", capture_output=True, timeout=120,
        env={**os.environ, "WZ_FINANCE_LIVE_CLOUD": "0"},
    )
    assert completed.returncode == 1
    assert completed.stdout.strip(), completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["status"] == "failed"
    assert result["model_requests"] == 2
    assert result["owned_processes_stopped"] is True
    evidence = Path(result["evidence_root"])
    session = json.loads((evidence / "session-evidence.json").read_text(encoding="utf-8"))
    assert session["preset"] == "finance"
    assert len(session["calls"]) == len(session["results"]) == 1
    assert session["ending"]["reason"]["kind"] == "error"
    core = json.loads((evidence / "core-evidence.json").read_text(encoding="utf-8"))
    assert core["before"] == core["after"]
    cleanup = json.loads((evidence / "cleanup.json").read_text(encoding="utf-8"))
    assert cleanup["core_stopped"] and cleanup["kernel_stopped"] and cleanup["model_closed"]


def _serve_synthetic_core(root: Path, *, use_vault_harness_token: bool = False) -> None:
    """Private test child: no Vault, providers, ingestion, workers or real data."""
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session
    import uvicorn
    import asyncio

    from finance_receipts.api.app import create_app
    from finance_receipts.persistence.database import create_engine_for_root
    from finance_receipts.persistence.migrations import upgrade_database
    from finance_receipts.persistence.models import (
        Receipt, FieldCandidate, ReviewVersion, LedgerEntry, ProviderUsage, AuditEvent,
    )
    from finance_receipts.security.credentials import WindowsCredentialManager

    root = root.resolve(strict=True)
    if not root.is_relative_to(PROJECT / ".runtime") or root.name != "core":
        raise ValueError("synthetic core root must belong to this project's smoke run")
    data = root / "data"
    if data.exists():
        raise ValueError("synthetic data root must be fresh")

    def deny_outbound(event, _args):
        if event in {"socket.connect", "socket.getaddrinfo"}:
            raise RuntimeError("synthetic core forbids outbound network")

    # Windows' event-loop self-pipe uses a private loopback socketpair. Create
    # that owned control channel before denying all subsequent outbound calls.
    loop = asyncio.new_event_loop()
    live_harness_token = None
    if use_vault_harness_token:
        if os.name != "nt":
            raise ValueError("live harness token verification requires Windows Vault")
        live_harness_token = WindowsCredentialManager().get_secret("harness-api-token")
        if not isinstance(live_harness_token, str) or not live_harness_token:
            raise ValueError("live harness token unavailable")
    sys.addaudithook(deny_outbound)
    accounts = []

    class SyntheticCredentials:
        def get_secret(self, account):
            accounts.append(account)
            if account == "session-signing-key":
                return "synthetic-session-signing-key-not-a-real-secret"
            if account == "harness-api-token":
                if live_harness_token is not None:
                    return live_harness_token
                return "synthetic-harness-session-token-not-a-real-secret"
            raise AssertionError("unexpected synthetic credential account")

    upgrade_database(data)
    engine = create_engine_for_root(data)
    app = create_app(engine=engine, credentials=SyntheticCredentials())
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    app.state.harness_core_base_url = f"http://127.0.0.1:{port}"
    requests = []

    def rows():
        with Session(engine) as session:
            return {model.__name__: session.scalar(select(func.count()).select_from(model))
                    for model in (Receipt, FieldCandidate, ReviewVersion, LedgerEntry,
                                  ProviderUsage, AuditEvent)}

    before = rows()

    async def observed(scope, receive, send):
        async def observed_send(message):
            if message["type"] == "lifespan.startup.complete":
                print(json.dumps({"ready": True, "port": port}), flush=True)
            if scope["type"] == "http" and message["type"] == "http.response.start":
                requests.append({"path": scope["path"], "method": scope["method"],
                                 "status": message["status"]})
            await send(message)
        await app(scope, receive, observed_send)

    server = uvicorn.Server(uvicorn.Config(observed, log_level="error", access_log=False))

    def controls():
        for line in sys.stdin:
            if line.strip() == "shutdown":
                server.should_exit = True
                return
        server.should_exit = True

    threading.Thread(target=controls, daemon=True).start()

    try:
        loop.run_until_complete(server.serve(sockets=[sock]))
    finally:
        result = {"before": before, "after": rows(), "requests": requests,
                  "credential_mode": "vault-harness-token" if use_vault_harness_token else "synthetic",
                  "credential_accounts": sorted(set(accounts))}
        (root.parent / "core-evidence.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        engine.dispose()
        sock.close()
        loop.close()


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in {"serve", "serve-live"}:
        raise SystemExit("usage: test_harness_session_smoke.py serve[-live] <owned-core-root>")
    _serve_synthetic_core(Path(sys.argv[2]), use_vault_harness_token=sys.argv[1] == "serve-live")
