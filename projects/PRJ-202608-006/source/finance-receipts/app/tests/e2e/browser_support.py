from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx


@contextmanager
def server(root, mode="serve"):
    if mode not in {"serve", "serve-search"}:
        raise ValueError("unsupported browser fixture mode")
    root.mkdir(parents=True)
    log = (root / "server.log").open("w", encoding="utf-8")
    child = subprocess.Popen([sys.executable, str(Path(__file__).with_name("process_host.py")), mode, str(root)], stdout=log, stderr=subprocess.STDOUT, env={**os.environ, "WZ_FINANCE_LIVE_CLOUD": "0"}, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        deadline = time.monotonic() + (60 if mode == "serve-search" else 30)
        while time.monotonic() < deadline:
            if child.poll() is not None:
                raise RuntimeError((root / "server.log").read_text(encoding="utf-8"))
            ready = root / "ready.json"
            if ready.exists():
                info = json.loads(ready.read_text(encoding="utf-8"))
                url = f"http://127.0.0.1:{info['port']}"
                try:
                    if httpx.get(url + "/login", timeout=1).status_code == 200:
                        yield url, info
                        return
                except httpx.TransportError:
                    pass
            time.sleep(0.05)
        raise RuntimeError("test server did not become ready")
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=10)
        log.close()
