"""Foreground Windows test supervisor. No service install, firewall or LAN binding."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
from core.store import safe_root
from core.mode import data_root
from core.platform_identity import PlatformIdentityConfig
from deploy.finance_source import select_finance_source, verify_offline_replay
from agents.harness_process import HarnessRuntimeConfig
import httpx
import uvicorn

FINANCE_MANIFEST = "ea0b5b8dac9aad194a1a5675b2e09a6c91dc342373076dae5921601298e80cef"


def create_app(*args, **kwargs):
    """Keep the injectable factory without loading finance before source checks."""
    from app import create_app as factory
    return factory(*args, **kwargs)


def regular_file(path):
    info = path.lstat()
    if not path.is_file() or path.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400 or info.st_nlink != 1:
        raise ValueError("ordinary single-link file required")


def verify_finance(root):
    root = Path(root).absolute()
    for part in (root, *root.parents):
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise ValueError("linked finance package")
    manifest_path = root / "release-manifest.json"
    regular_file(manifest_path)
    raw = manifest_path.read_bytes()
    if sha256(raw).hexdigest() != FINANCE_MANIFEST:
        raise ValueError("finance manifest differs from pinned rc.2")
    manifest = json.loads(raw)
    for name, expected in manifest["files"].items():
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or ":" in name:
            raise ValueError("invalid manifest path")
        file = root / relative
        for parent in file.parents:
            if parent == root:
                break
            if parent.is_symlink() or (hasattr(parent, "is_junction") and parent.is_junction()):
                raise ValueError("linked package directory")
        regular_file(file)
        if file.stat().st_size != expected["size"] or sha256(file.read_bytes()).hexdigest() != expected["sha256"]:
            raise ValueError("finance payload verification failed")
    return root


def prepare_root(root):
    root = Path(root).absolute()
    # Test roots are disposable siblings under the local runtime parent.  The
    # managed LAN instance is one such sibling, but pytest's basetemp is
    # intentionally kept outside that live instance so a test cannot adopt or
    # mutate its data.  Keep the parent boundary local to D: and reject the
    # parent itself as well as the managed instance directory itself.
    runtime_parent = Path("D:/CodexRuntime").absolute()
    managed_instance = runtime_parent / "function-agents-integration"
    if root in {runtime_parent, managed_instance} or not root.is_relative_to(runtime_parent):
        raise ValueError("test root must be a child of D:/CodexRuntime")
    if root.exists() and not (root / "SYNTHETIC_ONLY").exists() and any(root.iterdir()):
        raise ValueError("refusing to adopt a nonempty unmarked directory")
    root = safe_root(root)
    marker = root / "SYNTHETIC_ONLY"
    if not marker.exists():
        with marker.open("x", encoding="utf-8", newline="\n") as file:
            file.write("function-agents-integration/1\n")
    regular_file(marker)
    if marker.read_text(encoding="utf-8") != "function-agents-integration/1\n":
        raise ValueError("test marker mismatch")
    return root


@contextmanager
def instance_lock(root):
    lock = root / "instance.lock"
    if os.path.lexists(lock):
        regular_file(lock)
    file = lock.open("a+b")
    if file.tell() == 0:
        file.write(b"0")
        file.flush()
    file.seek(0)
    import msvcrt
    try:
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        file.close()
        raise ValueError("this test data directory is already in use") from None
    try:
        yield
    finally:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
        file.close()


def free_port(port):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))


def run(args):
    production = getattr(args, "production", False)
    if bool(args.synthetic_only) == bool(production):
        raise ValueError("choose exactly one data mode")
    mode = "production" if production else "synthetic-only"
    password = os.environ.get("FUNCTION_LAB_PASSWORD", "")
    if len(password) < 12:
        raise ValueError("test password must have at least 12 characters")
    # Verify source binding before creating data, identity, locks or DBs.
    finance = verify_finance(args.finance_package) if args.finance_package else None
    manifest_pin = getattr(args, "release_manifest_sha256", None)
    finance_source = select_finance_source(finance, manifest_pin) if finance else None
    if finance_source is not None and not production:
        verify_offline_replay(finance, manifest_pin)
    if production:
        candidate = Path(args.data_root).absolute()
        allowed = Path("D:/CodexRuntime/function-agents-integration")
        if candidate == allowed or not candidate.is_relative_to(allowed):
            raise ValueError("dedicated local runtime subdirectory required")
        root = data_root(candidate, mode, initialize=True)
    else:
        root = prepare_root(args.data_root)
    with instance_lock(root):
        if args.port == args.finance_port or not 1024 <= args.port <= 65535 or not 1024 <= args.finance_port <= 65535:
            raise ValueError("two distinct unprivileged ports required")
        free_port(args.port)
        if finance:
            free_port(args.finance_port)
        instance = str(uuid4())
        finance_instance = str(uuid4())
        finance_url = f"http://127.0.0.1:{args.finance_port}" if finance else None
        app = create_app(root, password=password, finance_url=finance_url,
                         finance_instance=finance_instance if finance else None,
                         finance_public_url=getattr(args, "finance_public_url", None), mode=mode,
                         knowledge_url=args.knowledge_url, knowledge_root=args.knowledge_root,
                         local_model_origin=args.local_model_origin, local_model_id=args.local_model_id,
                         harness_config=HarnessRuntimeConfig.from_file(args.harness_config) if getattr(args,'harness_config',None) else None,
                         identity_config=PlatformIdentityConfig.from_file(args.identity_config) if getattr(args,'identity_config',None) else None)
        # The environment password bootstraps a new account only.  Auth loads
        # the persisted identity on restart, including a web-rotated password;
        # a stale install secret must neither reset it nor prevent startup.
        child = None
        log = None
        stopped = threading.Event()
        config = uvicorn.Config(app, host="127.0.0.1", port=args.port, access_log=False, log_level="warning")
        server = uvicorn.Server(config)
        status_path = root / "run-status.json"
        stop_path = root / "STOP.request"
        for file in (status_path, stop_path):
            if file.exists():
                regular_file(file)
        status = {"mode": mode, "instance": instance, "pid": os.getpid(), "state": "starting",
                  "url": f"http://127.0.0.1:{args.port}", "finance_url": finance_url, "finance_pid": None}

        def save_status():
            status_path.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")

        def stop_monitor():
            while not stopped.wait(.3):
                if stop_path.exists():
                    try:
                        regular_file(stop_path)
                        if stop_path.read_text(encoding="utf-8").strip() == instance:
                            server.should_exit = True
                            return
                    except (ValueError, OSError):
                        server.should_exit = True
                        return
                if child is not None and child.poll() is not None:
                    status["state"] = "finance-exited"
                    save_status()
                    server.should_exit = True
                    return
        try:
            if finance:
                finance_data = root / "finance"
                safe_root(finance_data)
                env = {key: value for key, value in os.environ.items()
                       if key.upper() in {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP"}}
                env.update(WZ_FINANCE_OFFLINE_PREVIEW_PASSWORD=password, WZ_FINANCE_LIVE_CLOUD="0")
                command = [str(finance / "python/python.exe"), "-I", "-B", str(finance / "release/launch.py"),
                           "serve", "--data-root", str(finance_data), "--port", str(args.finance_port),
                           "--instance-id", finance_instance, "--offline-preview"]
                if production or finance_source is not None:
                    command = [str(finance / "python/python.exe"), "-I", "-B", str(BASE / "deploy/finance_live.py"),
                               "--package", str(finance), "--data-root", str(finance_data),
                               "--identity-root", str(root / "identity"), "--port", str(args.finance_port),
                               "--instance-id", finance_instance]
                    if manifest_pin is not None:
                        command.extend(["--release-manifest-sha256", manifest_pin])
                    if not production:
                        command.append("--offline-preview")
                if production:
                    api_key = os.environ.pop("FUNCTION_SILICONFLOW_API_KEY", "")
                    if not api_key:
                        raise ValueError("finance cloud credential is missing")
                    env.pop("WZ_FINANCE_OFFLINE_PREVIEW_PASSWORD", None)
                    env.update(FUNCTION_LAB_PASSWORD=password, FUNCTION_SILICONFLOW_API_KEY=api_key)
                log_path = root / ("finance-" + instance + ".log")
                log = log_path.open("x", encoding="utf-8")
                child = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                status["finance_pid"] = child.pid
                save_status()
                deadline = time.monotonic() + 50
                with httpx.Client(timeout=2, trust_env=False) as client:
                    while True:
                        if child.poll() is not None:
                            raise RuntimeError("finance test process stopped; inspect this run's log")
                        try:
                            health = client.get(finance_url + "/runtime/health")
                            if health.status_code == 200 and health.json().get("instance_id") == finance_instance:
                                break
                        except (httpx.HTTPError, ValueError):
                            pass
                        if time.monotonic() > deadline:
                            raise TimeoutError("finance test startup timed out")
                        time.sleep(.2)
            status["state"] = "running"
            save_status()
            threading.Thread(target=stop_monitor, daemon=True).start()
            print("工作台：" + status["url"], flush=True)
            print("账户：admin；使用已设置的密码。按 Ctrl+C 停止。", flush=True)
            server.run()
        finally:
            stopped.set()
            if child is not None and child.poll() is None:
                child.terminate()  # Only the explicitly owned synthetic child.
                child.wait(timeout=15)
            if log:
                log.close()
            status["state"] = "stopped"
            save_status()


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8872)
    parser.add_argument("--finance-port", type=int, default=8873)
    parser.add_argument("--finance-package", type=Path)
    parser.add_argument("--release-manifest-sha256", help="outer release manifest pin supplied by the installation supervisor")
    parser.add_argument("--finance-public-url")
    parser.add_argument("--knowledge-url", help="explicit loopback origin for the separately governed knowledge retriever")
    parser.add_argument("--local-model-origin", help="explicit same-host loopback origin for optional workflow matching")
    parser.add_argument("--local-model-id", help="model name served by the optional same-host endpoint")
    parser.add_argument("--harness-config",type=Path,help="explicit private runtime JSON for the optional local-only Harness sessions")
    parser.add_argument("--identity-config",type=Path,help="explicit platform OIDC/Core identity binding JSON")
    parser.add_argument("--knowledge-root", type=Path, help="current company source root for per-result hash verification")
    parser.add_argument("--synthetic-only", action="store_true")
    parser.add_argument("--production", action="store_true")
    try:
        run(parser.parse_args())
    except (ValueError, OSError, RuntimeError) as error:
        print("测试启动未完成：" + str(error), file=sys.stderr)
        raise SystemExit(1)
