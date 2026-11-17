"""Single explicit stdin request; Vault secrets cross an anonymous pipe only."""
import argparse
import ctypes
from ctypes import wintypes
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import unicodedata

from finance_receipts.backup.sqlite_snapshot import lock_path
from finance_receipts.runtime.roots import validate_root
from finance_receipts.security.credentials import WindowsCredentialManager


PROJECT = Path(__file__).resolve().parents[1]
CONTROLLER = PROJECT / "scripts/harness-finance-session.mjs"
CONTROLLER_TIMEOUT_SECONDS = 320
RUNTIME_PINS = {
    "package-lock.json": "0ba0017e354d015898a9025290c5c0bbbc04d672c1b0f85d0c5b7958f613cfa8",
    "node_modules/@deepseek-ai/dsh/lib/bin.js": "c0226687bb20f45c603ec6fe50f3de16d1c3510c3a803304ec575ef9bc366c62",
    "node_modules/@deepseek-ai/dsh-base/cordis.patch.yml": "9870a518274194c0e1ebd870cee2737fbc2ffc04ae36887871ffe6fcf74beac1",
    "node_modules/@deepseek-ai/dsh-headless/cordis.patch.yml": "534dc49c84b0fb9c2d3278dc8990f577d57b7a88442941444b58c96ac1a09ba0",
}
PROJECT_PINS = {
    "scripts/harness-finance-session.mjs": "dd40776ebcf695f511ef21d4304c115101e5c9a5ad67a84196f1494e664bfb40",
    "scripts/harness-finance-kernel-driver.mjs": "7a6e2a68ee9c319ab30d110d9392e45286e3f4c3fccfddcc120ea2231ffae24d",
    "harness-profile/agent-preset/finance/agent.cordis.yml": "c47f45585d17a3006be225f889d13560aff3bc37c23cb8bbf3a00270984a8431",
    "harness-profile/finance-tools/package.json": "df9c247bc0f4312b7759eb1768ea450efafc8040cb5cd26c1d2844cc71133328",
    "harness-profile/finance-tools/lib/index.js": "95c71d4318a8085b014ae1d6cf2f8edc95e30d92b4ebf139b4c1672c6e286089",
    "harness-profile/finance-tools/lib/index.d.ts": "eaf0dd8e7503a903fd4621abc807ab8978f622042ffe7fd4fc8fa525d574336b",
}


class Parser(argparse.ArgumentParser):
    def error(self, _message):
        raise ValueError("invalid options")


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            parser.error("duplicate option")
        setattr(namespace, self.dest, values)


def options(argv):
    parser = Parser(description="从标准输入读取一次财务请求；使用独立私有 Harness 会话，不支持续接。", allow_abbrev=False)
    parser.add_argument("--harness-root", action=Once, help="已安装 rc.7 的本地绝对路径；不更改其配置")
    parser.add_argument("--core-port", action=Once, help="127.0.0.1 上财务核心端口，默认 8765")
    value = parser.parse_args(argv)
    raw = value.core_port or "8765"
    if re.fullmatch(r"[1-9][0-9]{0,4}", raw) is None or int(raw) > 65535:
        raise ValueError("invalid port")
    value.core_port = int(raw)
    return value


@contextmanager
def preflight(value):
    if os.name != "nt":
        raise ValueError("Windows Vault and native locks are required")
    # A portable release can live directly below a drive root. An explicitly
    # selected runtime must not depend on the original worktree's depth.
    if value.harness_root:
        candidates = [validate_root(value.harness_root)]
    else:
        roots = [PROJECT.parents[index] for index in (1, 4) if index < len(PROJECT.parents)]
        candidates = [root / "技术资产/deepseek-harness" for root in roots]
    harness = next((root for root in candidates if (root / "node_modules/@deepseek-ai/dsh/lib/bin.js").is_file()), None)
    if harness is None:
        raise ValueError("installed runtime unavailable")
    harness = validate_root(str(harness))
    validate_root(PROJECT)
    with ExitStack() as stack:
        held = set()
        def file_guard(file):
            for parent in (*reversed(file.parent.parents), file.parent):
                if parent not in held:
                    stack.enter_context(lock_path(parent, label="session source directory", directory=True,
                        allow_write_share=True, read_content=True))
                    held.add(parent)
            return stack.enter_context(lock_path(file, label="session source", directory=False,
                allow_write_share=False, read_content=True))
        for root, pins in ((harness, RUNTIME_PINS), (PROJECT, PROJECT_PINS)):
            for relative, expected in pins.items():
                file = root / relative
                guard = file_guard(file)
                if sha256(file.read_bytes()).hexdigest() != expected:
                    raise ValueError("reviewed source hash mismatch")
                guard.recheck()
        manifest = harness / "node_modules/@deepseek-ai/dsh/package.json"
        file_guard(manifest)
        if json.loads(manifest.read_text(encoding="utf-8"))["version"] != "0.1.0-rc.7":
            raise ValueError("runtime version mismatch")
        yield harness


def child_environment(source):
    allowed = {name: source[name] for name in ("SystemRoot", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP") if name in source}
    return {**allowed, "PYTHONUTF8": "1", "WZ_FINANCE_LIVE_CLOUD": "0"}


class OwnedProcessJob:
    """Contain the controller and its descendants before any bootstrap is sent."""
    def __init__(self, child):
        class BasicLimits(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]
        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in ("ReadOperationCount", "WriteOperationCount",
                "OtherOperationCount", "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]
        class ExtendedLimits(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.kernel.SetInformationJobObject.restype = wintypes.BOOL
        self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError("owned process job unavailable")
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        try:
            if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise OSError("owned process job limits unavailable")
            if not self.kernel.AssignProcessToJobObject(self.handle, wintypes.HANDLE(int(child._handle))):
                raise OSError("owned process job binding unavailable")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.handle:
            handle, self.handle = self.handle, None
            if not self.kernel.CloseHandle(handle):
                raise OSError("owned process job close failed")


def run_controller(payload):
    node = shutil.which("node.exe") or shutil.which("node")
    if not node:
        raise ValueError("Node is unavailable")
    child = subprocess.Popen([node, str(CONTROLLER)], cwd=PROJECT,
        env=child_environment(os.environ), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
    # The pinned controller blocks on stdin EOF before it can spawn a kernel.
    # Binding failure kills only this still-unbootstrapped child; no secret is sent.
    try:
        job = OwnedProcessJob(child)
    except BaseException:
        child.kill()
        child.wait(timeout=10)
        for stream in (child.stdin, child.stdout, child.stderr):
            stream.close()
        raise
    captures = [bytearray(), bytearray()]
    overflow = []
    def read(stream, destination, maximum):
        while block := stream.read(8192):
            if len(destination) + len(block) > maximum:
                overflow.append(True)
                child.kill()
                break
            destination.extend(block)
    threads = [threading.Thread(target=read, args=(stream, output, cap), daemon=True)
               for stream, output, cap in ((child.stdout, captures[0], 131072), (child.stderr, captures[1], 16384))]
    for thread in threads:
        thread.start()
    try:
        child.stdin.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        child.stdin.close()
        code = child.wait(timeout=CONTROLLER_TIMEOUT_SECONDS)
    except BaseException:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)
        raise
    finally:
        job.close()
        for thread in threads:
            thread.join(timeout=5)
        for stream in (child.stdin, child.stdout, child.stderr):
            stream.close()
    if overflow:
        raise ValueError("bounded child output exceeded")
    if code == 0:
        sys.stdout.write(captures[0].decode("utf-8"))
    # Controller emits only fixed Chinese status and the project-owned audit path.
    sys.stderr.write(captures[1].decode("utf-8"))
    return 0 if code == 0 else 1


def main(argv=None, *, input_stream=None):
    started = False
    try:
        try:
            value = options(argv)
        except SystemExit as exc:
            return int(exc.code)
        raw = (input_stream or sys.stdin.buffer).read(16385)
        if len(raw) > 16384:
            raise ValueError("prompt too long")
        prompt = raw.decode("utf-8")
        if (not prompt.strip() or len(prompt) > 4096
                or any(unicodedata.category(char).startswith("C") and char not in "\n\r\t" for char in prompt)):
            raise ValueError("invalid prompt")
        with preflight(value) as harness:
            credentials = WindowsCredentialManager()
            token = credentials.get_secret("harness-api-token")
            key = credentials.get_secret("siliconflow-api-key")
            for secret in (token, key):
                if not isinstance(secret, str) or not secret or len(secret) > 8192 or re.search(r"[\x00-\x20\x7f]", secret):
                    raise ValueError("invalid credential")
            started = True
            return run_controller({"schema": "finance-harness-session/v1", "prompt": prompt,
                "harnessRoot": str(harness), "corePort": value.core_port,
                "harnessToken": token, "siliconflowKey": key})
    except Exception:
        print("会话未完成，请检查私有审计记录；未知用量不能视为零。" if started
              else "启动条件不满足，请核对输入、安装版本及凭据配置。", file=sys.stderr)
        return 1 if started else 2


if __name__ == "__main__":
    raise SystemExit(main())
