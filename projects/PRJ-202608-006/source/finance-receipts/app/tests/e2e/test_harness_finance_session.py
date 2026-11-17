"""FC-HFE-001,006..008: isolated real Harness kernel; synthetic transports only."""
from contextlib import contextmanager
from hashlib import sha256
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import ctypes

import pytest

PROJECT = Path(__file__).resolve().parents[3]
ENTRY = PROJECT / "scripts/Start-HarnessFinanceSession.py"
CONTROLLER = PROJECT / "scripts/harness-finance-session.mjs"
HARNESS = Path(os.environ.get("WZ_FINANCE_TEST_HARNESS_ROOT",
    str(PROJECT.parents[4] / "技术资产/deepseek-harness") if len(PROJECT.parents) > 4
    else str(PROJECT.parent / "harness")))


@pytest.fixture
def entry():
    assert ENTRY.is_file(), "independent session entry is not implemented"
    spec = importlib.util.spec_from_file_location("finance_session_entry", ENTRY)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_release_shallow_project_explicit_harness_does_not_walk_missing_parents(entry, monkeypatch):
    monkeypatch.setattr(entry, "PROJECT", Path("D:/finance"))
    selected = []
    def reject_selected_root(value):
        selected.append(value)
        raise ValueError("selected root validated")
    monkeypatch.setattr(entry, "validate_root", reject_selected_root)
    with pytest.raises(ValueError, match="selected root validated"):
        with entry.preflight(entry.options(["--harness-root", "D:/private-harness"])):
            pass
    assert selected == ["D:/private-harness"]


def test_release_shallow_project_missing_default_is_a_safe_error(entry, monkeypatch):
    monkeypatch.setattr(entry, "PROJECT", Path("D:/finance"))
    with pytest.raises(ValueError, match="installed runtime unavailable"):
        with entry.preflight(entry.options([])):
            pass


@pytest.mark.parametrize("body", [b"", b" \n", b"x" * 4097, b"\xff", b"bad\0value"],
                         ids=["empty", "blank", "oversize", "utf8", "nul"])
def test_hfe001_prompt_rejected_before_credentials(entry, monkeypatch, body):
    called = []
    monkeypatch.setattr(entry, "WindowsCredentialManager", lambda: called.append(True))
    assert entry.main([], input_stream=BytesIO(body)) == 2
    assert called == []


@pytest.mark.parametrize("args", [["--core-port", "0"], ["--core-port", "08765"],
    ["--core-port", "65536"], ["--core-port", "8765", "--core-port", "8766"],
    ["--resume", "SECRET"], ["--model", "paid-other"]])
def test_hfe001_invalid_arguments_safe(entry, monkeypatch, capsys, args):
    called = []
    monkeypatch.setattr(entry, "WindowsCredentialManager", lambda: called.append(True))
    assert entry.main(args, input_stream=BytesIO(b"synthetic")) == 2
    assert called == [] and "SECRET" not in capsys.readouterr().err


def test_hfe001_preflight_before_vault_and_secret_pipe_only(entry, monkeypatch):
    order = []
    @contextmanager
    def preflight(_options):
        order.append("preflight")
        yield HARNESS
    class Credentials:
        def get_secret(self, name):
            order.append(name)
            return "synthetic-only-" + name
    def run(payload):
        order.append("pipe")
        assert set(payload) == {"schema", "prompt", "harnessRoot", "corePort",
                                "harnessToken", "siliconflowKey"}
        assert payload["prompt"] == "synthetic"
        assert payload["harnessToken"].startswith("synthetic-only-")
        assert payload["siliconflowKey"].startswith("synthetic-only-")
        return 0
    monkeypatch.setattr(entry, "preflight", preflight)
    monkeypatch.setattr(entry, "WindowsCredentialManager", Credentials)
    monkeypatch.setattr(entry, "run_controller", run)
    assert entry.main([], input_stream=BytesIO(b"synthetic")) == 0
    assert order == ["preflight", "harness-api-token", "siliconflow-api-key", "pipe"]


def test_hfe001_no_secret_environment_or_argv(entry):
    env = entry.child_environment({"PATH": "synthetic-path", "SystemRoot": "C:/Windows",
        "OPENAI_API_KEY": "SECRET", "SILICONFLOW_API_KEY": "SECRET", "NODE_OPTIONS": "SECRET",
        "HTTP_PROXY": "SECRET", "DSH_HOME": "SECRET", "DSH_AGENTS_HOME": "SECRET"})
    assert "SECRET" not in json.dumps(env)
    assert env["PYTHONUTF8"] == "1"


def test_hfe001_entry_helpers_pinned_and_real_preflight_needs_no_vault(entry, monkeypatch):
    called = []
    monkeypatch.setattr(entry, "WindowsCredentialManager", lambda: called.append(True))
    for relative in ("scripts/harness-finance-session.mjs", "scripts/harness-finance-kernel-driver.mjs"):
        assert entry.PROJECT_PINS[relative] == sha256((PROJECT / relative).read_bytes()).hexdigest()
    selected = ["--harness-root", str(HARNESS)] if os.environ.get("WZ_FINANCE_TEST_HARNESS_ROOT") else []
    with entry.preflight(entry.options(selected)) as root:
        assert root == HARNESS
    assert not called


def test_hfe001_unc_rejected_before_filesystem_probe(entry, monkeypatch):
    probes = []
    def probe(_path):
        probes.append(True)
        raise AssertionError("UNC must not be probed")
    monkeypatch.setattr(Path, "is_file", probe)
    with pytest.raises(ValueError):
        with entry.preflight(entry.options(["--harness-root", "\\\\synthetic-server\\share"])):
            pass
    assert not probes


def test_hfe008_job_binding_failure_does_not_send_bootstrap(entry, tmp_path, monkeypatch):
    controller = tmp_path / "unbootstrapped-controller.mjs"
    marker = tmp_path / "received-bytes.txt"
    controller.write_text("import fs from 'node:fs';for await(const block of process.stdin){fs.writeFileSync("
        + json.dumps(str(marker)) + ",block);}", encoding="utf-8")
    children = []
    original = subprocess.Popen
    def launch(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        return child
    def refuse(child):
        assert child.stdin and not child.stdin.closed
        raise OSError("synthetic job binding failure")
    monkeypatch.setattr(entry, "CONTROLLER", controller)
    monkeypatch.setattr(entry.subprocess, "Popen", launch)
    monkeypatch.setattr(entry, "OwnedProcessJob", refuse)
    with pytest.raises(OSError):
        entry.run_controller({"syntheticCredential": "NEVER-SEND"})
    assert len(children) == 1 and children[0].poll() is not None
    assert not marker.exists()


@pytest.mark.parametrize("mode", ["timeout", "overflow"])
def test_hfe008_wrapper_job_stops_owned_grandchild_on_forced_exit(entry, tmp_path, monkeypatch, mode):
    controller = tmp_path / "owned-controller.mjs"
    pid_file = tmp_path / "owned-grandchild.pid"
    controller.write_text("import {spawn} from 'node:child_process';import fs from 'node:fs';\n"
        "for await(const chunk of process.stdin){};\n"
        "const child=spawn(process.execPath,['-e','setInterval(()=>{},1000)'],{stdio:'ignore',windowsHide:true});\n"
        "fs.writeFileSync(" + json.dumps(str(pid_file)) + ",String(child.pid));\n"
        + ("setTimeout(()=>process.stdout.write('x'.repeat(200000)),800);\n" if mode == "overflow" else "")
        + "setInterval(()=>{},1000);\n", encoding="utf-8")
    monkeypatch.setattr(entry, "CONTROLLER", controller)
    monkeypatch.setattr(entry, "CONTROLLER_TIMEOUT_SECONDS", 2, raising=False)
    outcome = []
    def execute():
        try:
            entry.run_controller({"synthetic": True})
        except Exception as error:
            outcome.append(type(error).__name__)
    thread = threading.Thread(target=execute)
    thread.start()
    deadline = time.monotonic() + 4
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert pid_file.exists()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, int(pid_file.read_text()))
    assert handle, "owned grandchild must exist before timeout/overflow cleanup"
    try:
        thread.join(timeout=8)
        assert not thread.is_alive()
        assert outcome
        assert kernel.WaitForSingleObject(handle, 3000) == 0
    finally:
        kernel.CloseHandle(handle)


@contextmanager
def synthetic_core():
    (PROJECT / ".runtime").mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="finance-entry-test-", dir=PROJECT / ".runtime"))
    core = root / "core"
    core.mkdir()
    script = PROJECT / "app/tests/e2e/test_harness_session_smoke.py"
    child = subprocess.Popen([sys.executable, str(script), "serve", str(core)], cwd=PROJECT / "app",
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", env={**os.environ, "WZ_FINANCE_LIVE_CLOUD": "0"})
    ready = queue.Queue()
    threading.Thread(target=lambda: ready.put(child.stdout.readline()), daemon=True).start()
    try:
        port = json.loads(ready.get(timeout=20))["port"]
        yield port, root
    finally:
        if child.poll() is None:
            child.stdin.write("shutdown\n")
            child.stdin.flush()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


@pytest.mark.parametrize("failure", [False, True])
def test_hfe006_008_real_kernel_synthetic_two_roundtrips_and_unknown_stop(tmp_path, failure):
    assert CONTROLLER.is_file(), "independent real-kernel controller is not implemented"
    assert HARNESS.is_dir()
    with synthetic_core() as (port, core_root):
        bootstrap = {"prompt": "核对合成预算，再查询已批准制度；不创建候选。",
            "harnessRoot": str(HARNESS), "corePort": port,
            "harnessToken": "synthetic-harness-session-token-not-a-real-secret",
            "siliconflowKey": "synthetic-siliconflow-key-never-send", "schema": "finance-harness-session/v1"}
        runner = tmp_path / "synthetic-controller.mjs"
        runner.write_text("import {runSession} from " + json.dumps(CONTROLLER.as_uri()) + ";\n"
            + "let calls=0;const send=async(payload)=>{calls++;\n"
            + "if(payload.model!=='Qwen/Qwen3.5-9B'||payload.enable_thinking!==false||payload.thinking!==undefined||payload.request_id!==undefined)throw Error('shape');\n"
            + "if(payload.tools.some(x=>!/^finance_/.test(x.function.name)))throw Error('wire alias');\n"
            + ("if(calls===2)throw Error('synthetic-SECRET-timeout');\n" if failure else "")
            + "const message=calls===1?{role:'assistant',content:null,tool_calls:[{id:'call_1',type:'function',function:{name:'finance_get_budget_status',arguments:'{}'}}]}:calls===2?{role:'assistant',content:null,tool_calls:[{id:'call_2',type:'function',function:{name:'finance_search_policies',arguments:JSON.stringify({query:'合成预算',domain:'approved_policy'})}}]}:{role:'assistant',content:'SYNTHETIC FINANCE SESSION COMPLETE'};\n"
            + "if(calls>1&&!payload.messages.some(x=>x.role==='tool'&&x.tool_call_id==='call_1'))throw Error('tool result absent');\n"
            + "return {status:200,body:Buffer.from(JSON.stringify({model:'Qwen/Qwen3.5-9B',object:'chat.completion',usage:{prompt_tokens:100,completion_tokens:20,total_tokens:120},choices:[{index:0,finish_reason:message.tool_calls?'tool_calls':'stop',message}]}))};};\n"
            + "const result=await runSession(" + json.dumps(bootstrap, ensure_ascii=False) + ",{send});\n"
            + "process.stdout.write(JSON.stringify({...result,calls}));\n", encoding="utf-8")
        process = subprocess.run([shutil.which("node"), str(runner)], cwd=tmp_path,
            capture_output=True, text=True, encoding="utf-8", timeout=100,
            env={key: value for key, value in os.environ.items() if key.upper() not in {
                "NODE_OPTIONS", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "DSH_HOME", "DSH_AGENTS_HOME"}})
        assert process.returncode == 0, process.stderr
        result = json.loads(process.stdout)
        assert result["code"] == (1 if failure else 0), result
        assert result["calls"] == (2 if failure else 3)
        assert result["owned_process_stopped"] is True
        evidence = Path(result["runRoot"])
        assert evidence.is_relative_to(PROJECT / ".runtime")
        audit_text = (evidence / "usage-audit.jsonl").read_text(encoding="utf-8")
        audit = [json.loads(line) for line in audit_text.splitlines()]
        assert "synthetic-SECRET" not in audit_text
        assert bootstrap["prompt"] not in audit_text and bootstrap["siliconflowKey"] not in audit_text
        assert bootstrap["harnessToken"] not in audit_text
        assert len([event for event in audit if event.get("type") == "request_pending"]) == result["calls"]
        assert audit[-1]["type"] == "session_end"
        assert audit[-1]["usage_status"] == ("unknown" if failure else "known")
        if not failure:
            assert result["answer"] == "SYNTHETIC FINANCE SESSION COMPLETE"
            assert result["tool_calls"] == 2 and result["durable_verified"] is True
        for filename in ("diagnostic.json", "provenance.json"):
            if (evidence / filename).exists():
                body = (evidence / filename).read_text(encoding="utf-8")
                assert bootstrap["siliconflowKey"] not in body and bootstrap["prompt"] not in body
