"""Owned, bounded private Node bridge; no shell, cloud route or profile reader."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
from queue import Queue, Empty
import re
import subprocess
from threading import Thread, Lock
import time
from uuid import uuid4

from agents.local_workflow_model import _origin
from core.store import safe_root

MAX_LINE = 1024 * 1024


class HarnessUnavailable(Exception):
    pass


@dataclass(frozen=True)
class HarnessRuntimeConfig:
    node: str
    sdk_root: str
    work_dir: str
    native_origin: str
    model_origin: str
    model_id: str
    local_only_confirmed: bool = False
    model_provider: str = 'local'

    def __post_init__(self):
        _origin(self.native_origin)
        if self.model_provider not in {'local','siliconflow'}:
            raise ValueError('请选择已支持的模型连接方式。')
        if self.model_provider=='siliconflow':
            if self.model_origin!=self.native_origin or self.local_only_confirmed is not False:
                raise ValueError('云端对话必须通过本机工作台连接，请检查配置。')
        else:
            _origin(self.model_origin)
        if self.model_provider=='local' and self.local_only_confirmed is not True:
            raise ValueError('本机模型不外传的边界尚未确认，请先核验部署。')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/:-]{0,127}', self.model_id):
            raise ValueError('本机模型编号无效，请检查配置。')
        node, sdk, work = Path(self.node), Path(self.sdk_root), Path(self.work_dir)
        for path in (node, sdk, work):
            if not path.is_absolute() or any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
                raise ValueError('助手运行路径需为明确的普通目录或文件。')
        if not node.is_file() or node.name.lower() not in {'node', 'node.exe'} or not sdk.is_dir():
            raise ValueError('助手运行组件尚未安装，请检查配置。')
        allowed = Path('D:/CodexRuntime/function-agents-integration').resolve()
        if work.resolve() == allowed or not work.resolve().is_relative_to(allowed):
            raise ValueError('助手临时目录必须在本任务运行目录内。')

    @classmethod
    def from_file(cls,path):
        path=Path(path).absolute()
        if any(p.is_symlink() or p.is_junction() for p in (path,*path.parents)):
            raise ValueError('助手配置不能使用链接文件或目录。')
        allowed=Path('D:/CodexRuntime/function-agents-integration').resolve()
        if not path.resolve().is_relative_to(allowed) or not path.is_file() or path.stat().st_nlink!=1 or path.stat().st_size>32768:
            raise ValueError('请使用本任务运行目录内的独立助手配置文件。')
        try:
            value=json.loads(path.read_text(encoding='utf-8'))
            fields=set(cls.__dataclass_fields__)
            if not isinstance(value,dict) or set(value) not in (fields,fields-{'model_provider'}):raise ValueError()
            return cls(**value)
        except (TypeError,ValueError):
            raise ValueError('助手配置未通过核对，请检查路径、模型地址和本机处理确认。') from None


class HarnessProcessFactory:
    def __init__(self, config):
        if not isinstance(config, HarnessRuntimeConfig):
            raise ValueError('explicit Harness runtime configuration required')
        self.config = config

    @property
    def model_provider(self):return self.config.model_provider

    def __call__(self, values):
        cfg = self.config
        if cfg.model_provider=='siliconflow' and values.get('model_provider')!='siliconflow':
            raise ValueError('Cloud Harness requires the explicitly consented session route')
        private_dir = safe_root(Path(cfg.work_dir) / values['domain'] / values['conversation_id'])
        return HarnessProcess({**values, 'sdk_root': cfg.sdk_root, 'work_dir': str(private_dir),
            'native_origin': cfg.native_origin, 'model_origin': cfg.model_origin, 'model_id': cfg.model_id}, cfg.node)


class HarnessProcess:
    def __init__(self, values, node):
        self.messages, self.write_lock = Queue(), Lock()
        self.token = values['token']
        self.closed = False
        worker = Path(__file__).parent / 'harness_runtime/worker.mjs'
        environment = {key: value for key, value in os.environ.items()
                       if key.upper() in {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATH'}}
        environment.update({'TEMP': values['work_dir'], 'TMP': values['work_dir']})
        self.child = subprocess.Popen([node, str(worker)], cwd=values['work_dir'], env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        self.out = Thread(target=self._read, daemon=True)
        self.err = Thread(target=self._drain_errors, daemon=True)
        self.out.start(); self.err.start()
        try:
            self._send({'op': 'init', 'config': values})
            value = self._wait('init', 20)
            if value != {'type': 'ready', 'id': 'init'}:
                raise HarnessUnavailable()
        except BaseException:
            self.close(); raise HarnessUnavailable() from None

    @property
    def alive(self):
        return not self.closed and self.child.poll() is None

    def _read(self):
        try:
            while True:
                line = self.child.stdout.readline(MAX_LINE + 1)
                if not line: break
                if len(line) > MAX_LINE or not line.endswith(b'\n') or self.token.encode() in line:
                    self.messages.put(None); return
                try: value = json.loads(line.decode('utf-8'))
                except (ValueError, UnicodeError): self.messages.put(None); return
                if not isinstance(value, dict): self.messages.put(None); return
                self.messages.put(value)
        finally:
            self.messages.put(None)

    def _drain_errors(self):
        # Never persist vendor errors, private stdin, SDK stack traces or secrets.
        while self.child.stderr.read(8192): pass

    def _send(self, value):
        raw = (json.dumps(value, ensure_ascii=False) + '\n').encode('utf-8')
        if len(raw) > MAX_LINE: raise HarnessUnavailable()
        with self.write_lock:
            if not self.alive: raise HarnessUnavailable()
            try: self.child.stdin.write(raw); self.child.stdin.flush()
            except (OSError, ValueError): raise HarnessUnavailable() from None

    def _wait(self, request_id, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try: value = self.messages.get(timeout=max(.01, deadline - time.monotonic()))
            except Empty: break
            if value is None: raise HarnessUnavailable()
            if value.get('id') == request_id: return value
            raise HarnessUnavailable()
        raise HarnessUnavailable()

    def ask(self, question):
        request_id = str(uuid4())
        self._send({'op': 'ask', 'id': request_id, 'question': question})
        value = self._wait(request_id, 55)
        if set(value) != {'type', 'id', 'result'} or value['type'] != 'turn':
            raise HarnessUnavailable()
        return value['result']

    def cancel(self):
        if self.alive:
            try: self._send({'op': 'cancel'})
            except HarnessUnavailable: pass

    def close(self):
        if self.closed: return
        if self.alive:
            try: self._send({'op': 'close'})
            except HarnessUnavailable: pass
        self.closed = True
        if self.child.poll() is None:
            try: self.child.wait(timeout=3)
            except subprocess.TimeoutExpired: self.child.terminate(); self.child.wait(timeout=5)
        for stream in (self.child.stdin, self.child.stdout, self.child.stderr):
            if not stream.closed: stream.close()
        self.out.join(timeout=2); self.err.join(timeout=2)
