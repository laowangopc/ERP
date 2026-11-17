"""Windows LAN staging supervisor. Private-IP TLS, synthetic data, owned children only."""
import argparse
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from uuid import uuid4

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "deploy"))
from run import instance_lock, regular_file
from harness_bundle import validate_harness_settings, prepare_harness_arguments
from deploy import model_settings
from deploy import knowledge_settings

ALLOWED = Path("D:/CodexRuntime/function-agents-integration")
SCHEMA = "function-agents-lan-staging/1"


def local_path(path):
    path = Path(os.path.abspath(path))
    if path == ALLOWED or not path.is_relative_to(ALLOWED):
        raise ValueError("local task subdirectory required")
    for part in (path, *path.parents):
        if part.exists() and (part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction())):
            raise ValueError("linked path refused")
    return path


def config(root):
    root = local_path(root)
    regular_file(root / "install.json")
    from harness_bundle import unique_object
    value = json.loads((root / "install.json").read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
    if (value.get("schema"), value.get("mode")) not in {(SCHEMA, "synthetic-only"), ("function-agents-lan-real/1", "production")}:
        raise ValueError("not a recognized staging installation")
    address = ipaddress.IPv4Address(value["address"])
    if not any(address in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("RFC1918 IPv4 address required")
    ports = [value[key] for key in ("portal_port", "finance_port", "portal_backend", "finance_backend")]
    if len(set(ports)) != 4 or any(type(p) is not int or not 1024 <= p <= 65535 for p in ports):
        raise ValueError("four distinct unprivileged ports required")
    if not isinstance(value.get("manifest_sha256"), str) or len(value["manifest_sha256"]) != 64:
        raise ValueError("missing package integrity pin")
    if value.get("local_model_origin") or value.get("local_model_id"):
        from agents.local_workflow_model import LocalWorkflowModel
        LocalWorkflowModel(value.get("local_model_origin"), value.get("local_model_id"))
    for name in ("release", "state", "data", "secrets"):
        local_path(root / name)
    validate_harness_settings(root, value)
    model_settings.validate_model_settings(value)
    knowledge_settings.validate(root, value)
    return root, value


def verify_package(package, expected):
    manifest_path = package / "integration-manifest.json"
    regular_file(manifest_path)
    raw = manifest_path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("installed package manifest changed")
    manifest = json.loads(raw)
    if manifest.get("schema") != "function-lab-package/1":
        raise ValueError("unknown package schema")
    seen = set()
    for parent, dirs, files in os.walk(package, followlinks=False):
        for name in dirs:
            path = Path(parent) / name
            if path.is_symlink() or path.is_junction():
                raise ValueError("linked package directory")
        for name in files:
            path = Path(parent) / name
            regular_file(path)
            relative = path.relative_to(package).as_posix()
            if relative == "integration-manifest.json":
                continue
            entry = manifest["files"].get(relative)
            if not entry or path.stat().st_size != entry["size"] or sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                raise ValueError("installed package payload changed")
            seen.add(relative)
    if seen != set(manifest["files"]):
        raise ValueError("incomplete installed package")


def unprotect(path):
    """LocalMachine DPAPI is only a second layer: installer must restrict file ACLs."""
    regular_file(path)
    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]
    raw = path.read_bytes()
    buffer = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    source, target = Blob(len(raw), buffer), Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    crypt.CryptUnprotectData.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    crypt.CryptUnprotectData.restype = wintypes.BOOL
    if not crypt.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ValueError("cannot decrypt this machine's staging password")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    try:
        return ctypes.string_at(target.data, target.size).decode("utf-8")
    finally:
        ctypes.memset(target.data, 0, target.size)
        kernel.LocalFree(target.data)


class OwnedJob:
    """Kernel kills only children assigned here if the supervisor terminates unexpectedly."""
    def __init__(self):
        class Basic(ctypes.Structure):
            _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                        ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t), ("process_limit", wintypes.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]
        class IO(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in ("read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")]
        class Limits(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", IO), ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                        ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.kernel.CreateJobObjectW(None, None)
        limits = Limits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.handle or not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            self.close()
            raise OSError("cannot create owned child job")

    def add(self, process):
        if not self.kernel.AssignProcessToJobObject(self.handle, wintypes.HANDLE(int(process._handle))):
            process.terminate()
            process.wait(timeout=10)
            raise OSError("cannot contain owned child process")

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def write_status(state, value):
    target = state / "host-status.json"
    if target.exists():
        regular_file(target)
    temporary = state / ("status-" + str(uuid4()) + ".tmp")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
    os.replace(temporary, target)


def serve(root):
    root, cfg = config(root)
    package, state, data = root / "release", root / "state", root / "data"
    if (state / "PAUSED").exists() and (state / "PAUSED").read_text(encoding="utf-8-sig").strip() != "false":
        raise ValueError("installation paused; use Start-Lan.ps1 after maintenance")
    verify_package(package, cfg["manifest_sha256"])
    from gateway import render
    with instance_lock(state):
        # Configuration maintenance uses this same lock. A crash must not start
        # children with a half-updated pair of install/Harness configurations.
        if os.path.lexists(state / "model-settings-pending.json"):
            raise ValueError("unfinished model settings operation; preserve evidence and recover before starting")
        if config(root)[1] != cfg:
            raise ValueError("installation configuration changed before startup lock; retry only after inspection")
        if (state / "PAUSED").exists() and (state / "PAUSED").read_text(encoding="utf-8-sig").strip() != "false":
            raise ValueError("installation paused during startup; no children created")
        # Reject wrong machine and existing listeners before creating children.
        for address, port in ((cfg["address"], cfg["portal_port"]), (cfg["address"], cfg["finance_port"]),
                              ("127.0.0.1", cfg["portal_backend"]), ("127.0.0.1", cfg["finance_backend"])):
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind((address, port))
        harness_arguments = prepare_harness_arguments(root, cfg)
        model_environment = model_settings.environment(root, cfg)
        knowledge_arguments = knowledge_settings.arguments(root, cfg)
        password = unprotect(root / "secrets/password.dpapi")
        if len(password) < 12:
            raise ValueError("invalid staging password")
        config_path = state / "Caddyfile"
        if config_path.exists():
            regular_file(config_path)
        config_path.write_text(render(cfg["address"], cfg["portal_port"], cfg["finance_port"],
                                      cfg["portal_backend"], cfg["finance_backend"], state / "tls"), encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if key.upper() in {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT"}}
        env.update(TEMP=str(state / "temp"), TMP=str(state / "temp"), FUNCTION_LAB_PASSWORD=password)
        env.update(model_environment)
        app_source = package / "projects/PRJ-202609-002/integration/run.py"
        production = cfg["mode"] == "production"
        if production:
            env["FUNCTION_SILICONFLOW_API_KEY"] = unprotect(root / "secrets/siliconflow.dpapi")
        command = [str(package / "finance/python/python.exe"), "-I", "-B", str(app_source), "--data-root", str(data),
                   "--port", str(cfg["portal_backend"]), "--finance-port", str(cfg["finance_backend"]),
                   "--finance-package", str(package / "finance"), "--finance-public-url",
                   f'https://{cfg["address"]}:{cfg["finance_port"]}',
                   "--release-manifest-sha256", cfg["manifest_sha256"],
                   "--production" if production else "--synthetic-only"]
        if cfg.get("local_model_origin") or cfg.get("local_model_id"):
            command.extend(["--local-model-origin", cfg.get("local_model_origin", ""),
                            "--local-model-id", cfg.get("local_model_id", "")])
        command.extend(harness_arguments)
        command.extend(knowledge_arguments)
        instance = str(uuid4())
        status = {"schema": cfg["schema"], "instance": instance, "pid": os.getpid(), "state": "starting", "mode": cfg["mode"],
                  "portal": f'https://{cfg["address"]}:{cfg["portal_port"]}', "finance": f'https://{cfg["address"]}:{cfg["finance_port"]}'}
        job, processes, logs = OwnedJob(), [], []
        write_status(state, status)
        failed = False
        try:
            def spawn(arguments, name):
                log = (state / (name + "-" + instance + ".log")).open("x", encoding="utf-8")
                logs.append(log)
                child = subprocess.Popen(arguments, cwd=state, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                         creationflags=subprocess.CREATE_NO_WINDOW)
                processes.append(child)
                job.add(child)
                return child
            app_process = spawn(command, "application")
            env.pop("FUNCTION_LAB_PASSWORD", None)
            env.pop("FUNCTION_SILICONFLOW_API_KEY", None)
            password = None
            import httpx
            deadline = time.monotonic() + 90
            with httpx.Client(trust_env=False, timeout=2) as client:
                while True:
                    if app_process.poll() is not None:
                        raise RuntimeError("application startup failed; see instance log")
                    try:
                        response = client.get(f'http://127.0.0.1:{cfg["portal_backend"]}/health')
                        if response.status_code == 200 and response.json().get("application") == "function-agents-integration" and response.json().get("mode") == cfg["mode"]:
                            break
                    except (httpx.HTTPError, ValueError):
                        pass
                    if time.monotonic() >= deadline:
                        raise TimeoutError("application readiness timeout")
                    time.sleep(.3)
            gateway = spawn([str(package / "gateway/caddy.exe"), "run", "--config", str(config_path), "--adapter", "caddyfile"], "gateway")
            status.update(state="running", application_pid=app_process.pid, gateway_pid=gateway.pid)
            write_status(state, status)
            while True:
                stop = state / "STOP.request"
                if stop.exists():
                    regular_file(stop)
                    if stop.read_text(encoding="utf-8-sig").strip() == instance:
                        break
                if any(child.poll() is not None for child in processes):
                    raise RuntimeError("owned application or HTTPS gateway exited")
                time.sleep(.5)
        except BaseException:
            failed = True
            raise
        finally:
            # Close LAN ingress first; gracefully ask the known app instance to stop.
            if len(processes) > 1 and processes[1].poll() is None:
                processes[1].terminate()
                processes[1].wait(timeout=10)
            app_status = data / "run-status.json"
            if processes and processes[0].poll() is None and app_status.exists():
                regular_file(app_status)
                current = json.loads(app_status.read_text(encoding="utf-8"))
                if current.get("pid") == processes[0].pid:
                    stop = data / "STOP.request"
                    if stop.exists():
                        regular_file(stop)
                    stop.write_text(current["instance"], encoding="utf-8")
                    try:
                        processes[0].wait(timeout=25)
                    except subprocess.TimeoutExpired:
                        pass
            job.close()
            for child in processes:
                child.wait(timeout=15)
            for log in logs:
                log.close()
            status["state"] = "failed" if failed else "stopped"
            write_status(state, status)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    try:
        serve(args.root)
    except Exception as error:
        # No password, input body or environment is ever printed.
        print("LAN staging stopped: " + type(error).__name__ + ": " + str(error), file=sys.stderr)
        raise SystemExit(1)
