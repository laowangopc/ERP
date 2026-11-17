"""Own fresh loopback recruitment fixture, no production data or model calls."""
from datetime import date
from pathlib import Path
import json
import socket
import sys
import threading
import time
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from core.mode import data_root
from tests.conftest import PASSWORD
import uvicorn


def main():
    if sys.argv[1:]:
        raise SystemExit('Fresh fixture only; no alternate root or resume')
    root = Path('D:/CodexRuntime/function-agents-integration/recruitment-evidence-browser-20261007-r1')
    for part in (root, *root.parents):
        if part.is_symlink() or part.is_junction():
            raise SystemExit('Linked fixture refused')
    if root.exists():
        raise SystemExit('Prior fixture preserved')
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 18877))
    data_root(root, 'synthetic-only', initialize=True)
    (root / 'output' / 'playwright').mkdir(parents=True)
    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 10, 7), reminder_interval=3600)
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=18877, log_level='warning'))
    def stop_owned_server():
        while not server.should_exit:
            if (root / 'STOP-BROWSER-FIXTURE').exists():
                server.should_exit = True
                return
            time.sleep(0.25)
    threading.Thread(target=stop_owned_server, daemon=True).start()
    with (root / 'fixture.json').open('x', encoding='utf-8') as stream:
        json.dump({'synthetic_only': True, 'port': 18877, 'date': '2026-10-07',
            'source': str(Path(__file__).resolve()), 'model_requests_authorized': False}, stream)
    print('FRESH_SYNTHETIC_RECRUITMENT_FIXTURE_READY 18877', flush=True)
    server.run()


if __name__ == '__main__':
    main()
