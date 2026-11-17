"""Non-admin package smoke: real mode, fictional records, no cloud requests.

Runs the actual Windows supervisor/job and TLS gateway on this machine only.
Does not install tasks, change firewall/certificate trust, or import user data.
"""
import argparse
import ctypes
from ctypes import wintypes
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import time
from uuid import uuid4
from zipfile import ZipFile

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from deploy.host import config, local_path, verify_package
from deploy.check_lan import check
from deploy.recovery import backup, restore
import httpx

PASSWORD = "Package-Fixture-2026!"
NEW_PASSWORD = "Package-Changed-2026!"


def protect(text):
    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]
    raw = text.encode("utf-8")
    buffer = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    source, target = Blob(len(raw), buffer), Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    crypt.CryptProtectData.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    crypt.CryptProtectData.restype = wintypes.BOOL
    if not crypt.CryptProtectData(ctypes.byref(source), None, None, None, None, 4, ctypes.byref(target)):
        raise OSError("fixture DPAPI setup failed")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(target.data)


def main(args):
    root = local_path(args.root)
    if root.exists():
        raise ValueError("new smoke directory required")
    root.mkdir()
    for name in ("release", "data", "state/temp", "secrets", "backups"):
        (root / name).mkdir(parents=True)
    with ZipFile(args.package) as archive:
        for info in archive.infolist():
            relative = Path(info.filename)
            if relative.is_absolute() or ".." in relative.parts or ":" in info.filename or "\\" in info.filename:
                raise ValueError("unsafe package path")
        archive.extractall(root / "release")
    manifest_hash = sha256((root / "release/integration-manifest.json").read_bytes()).hexdigest()
    verify_package(root / "release", manifest_hash)
    cfg = {"schema": "function-agents-lan-real/1", "mode": "production", "address": args.address,
           "portal_port": 19443, "finance_port": 19444, "portal_backend": 19872, "finance_backend": 19873,
           "manifest_sha256": manifest_hash, "task_name": "Mingshu-FunctionAgents-LAN-smoke"}
    (root / "install.json").write_text(json.dumps(cfg), encoding="utf-8")
    (root / "secrets/password.dpapi").write_bytes(protect(PASSWORD))
    (root / "secrets/siliconflow.dpapi").write_bytes(protect("sk-fictional-smoke-key-no-network-requests"))
    config(root)
    python = root / "release/finance/python/python.exe"
    host = root / "release/projects/PRJ-202609-002/integration/deploy/host.py"
    results = {"scope": "local-windows-package-fictional-only", "cloud_request_tested": False,
               "scheduled_task_installed": False, "checks": []}

    def start(label):
        log = (root / (label + ".log")).open("x", encoding="utf-8")
        process = subprocess.Popen([str(python), "-I", "-B", str(host), "--root", str(root)],
                                   cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError("smoke supervisor failed; inspect " + label + ".log")
                try:
                    checked = check(root)
                    results["checks"].append({label: checked})
                    return process, log
                except (OSError, ValueError):
                    time.sleep(.5)
            raise TimeoutError("smoke startup timed out")
        except BaseException:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=20)
            log.close()
            raise

    def stop(process, log):
        if process.poll() is None:
            status = json.loads((root / "state/host-status.json").read_text(encoding="utf-8"))
            (root / "state/STOP.request").write_text(status["instance"], encoding="utf-8")
            try:
                process.wait(timeout=50)
            except subprocess.TimeoutExpired:
                process.terminate()  # Owned supervisor closes its kill-on-close job.
                process.wait(timeout=20)
                raise
        log.close()
        if process.returncode != 0:
            raise RuntimeError("smoke supervisor did not exit cleanly")

    process, log = start("first-start")
    origin = f"https://{args.address}:19443"
    context = ssl.create_default_context(cafile=str(root / "state/tls/pki/authorities/local/root.crt"))
    def client(password):
        c = httpx.Client(base_url=origin, verify=context, trust_env=False, timeout=10, headers={"Origin": origin})
        response = c.post("/api/login", json={"username": "admin", "password": password})
        assert response.status_code == 200, response.text
        assert "secure" in response.headers.get("set-cookie", "").lower()
        c.headers["x-csrf-token"] = response.json()["csrf"]
        return c
    try:
        c = client(PASSWORD)
        try:
            assert c.get("/api/runtime").json()["real_data"] is True
            record = c.post("/api/legal/intake", json={"key": str(uuid4()), "synthetic": False,
                "text": "合同名称：集成演练资料\n对方：虚构公司\n金额：100.00\n履约日期：2026-10-01\n履约事项：仅用于软件验证"})
            assert record.status_code == 200, record.text
            row = record.json()
            assert c.post("/api/agents/legal/ask", json={"question": "待办有哪些", "synthetic": False}).status_code == 200
            denied = c.post("/api/legal/intake", headers={"Origin": "https://foreign.example"}, json={})
            assert denied.status_code == 403
            changed = c.post("/api/account/password", json={"old_password": PASSWORD, "new_password": NEW_PASSWORD})
            assert changed.status_code == 200
            assert c.get("/api/session").status_code == 401
            results["checks"].extend(["https-login-secure-cookie", "real-contract-persisted", "foreign-origin-refused", "password-changed"])
        finally:
            c.close()
    finally:
        stop(process, log)
    backup_result = backup(root / "data", root / "backups/first.zip")
    restored = restore(root / "backups/first.zip", root / "restored-data")
    results["checks"].append({"cold_backup": backup_result["files"], "restored": restored["files"]})
    process, log = start("second-start")
    try:
        c = client(NEW_PASSWORD)
        try:
            assert c.get("/api/legal/records/" + row["id"]).json() == row
        finally:
            c.close()
        results["checks"].append("restart-preserves-password-and-record")
        print(json.dumps({"state": "ready-for-browser", "url": origin, "root": str(root)}, ensure_ascii=False), flush=True)
        deadline = time.monotonic() + args.hold_seconds
        while time.monotonic() < deadline and not (root / "BROWSER.done").exists():
            if process.poll() is not None:
                raise RuntimeError("smoke process exited during browser hold")
            time.sleep(.5)
    finally:
        stop(process, log)
    results["checks"].append("owned-processes-stopped")
    results["status"] = "passed"
    (root / "smoke-result.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--hold-seconds", type=int, default=0)
    main(parser.parse_args())
