"""Restart only the exact existing synthetic QA fixture, preserving its identity."""
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import socket
import sqlite3
import sys
import threading
import time
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
import uvicorn


def main():
    if sys.argv[1:]:
        raise SystemExit('No alternate fixture or host allowed')
    root = Path('D:/CodexRuntime/function-agents-integration/recruitment-evidence-browser-20261007-r1')
    account = root / 'identity' / 'test-auth.json'
    database = root / 'people' / 'test.sqlite3'
    resume = root / 'resume-r2.json'
    for path in (account, database, root):
        for item in (path, *path.parents):
            if item.is_symlink() or item.is_junction():
                raise SystemExit('Linked fixture refused')
    fixture = json.loads((root / 'fixture.json').read_text(encoding='utf-8'))
    if (fixture['synthetic_only'] is not True or fixture['port'] != 18877
            or not (root / 'SYNTHETIC_ONLY').is_file() or not (root / 'STOP-BROWSER-FIXTURE').is_file()
            or resume.exists() or (root / 'STOP-BROWSER-FIXTURE-R2').exists()
            or account.stat().st_nlink != 1 or database.stat().st_nlink != 1
            or (root / 'people' / 'records.sqlite3').exists()):
        raise SystemExit('Not the stopped owned synthetic fixture')
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 18877))
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as db:
        identities = [row[0] for row in db.execute('SELECT domain FROM identity')]
        rows = [(row[0], json.loads(row[1])) for row in db.execute(
            "SELECT id,data FROM records WHERE kind='recruitment_candidate'")]
        if identities != ['people'] or {data['code'] for _, data in rows} != {
                'TEST-C-BROWSER-H11', 'TEST-C-RECHECK-H11'}:
            raise SystemExit('Unexpected synthetic source records')
        if not all(data['name'].startswith('测试') for _, data in rows):
            raise SystemExit('Non-synthetic candidate name refused')
    before = sha256(account.read_bytes()).hexdigest()
    app = create_app(root, password='not-used-existing-synthetic-account',
        today=lambda: date(2026, 10, 7), reminder_interval=3600)
    if sha256(account.read_bytes()).hexdigest() != before:
        raise SystemExit('Existing synthetic identity changed')
    record = {'synthetic_only': True, 'port': 18877, 'at':datetime.now(timezone.utc).isoformat(),
        'root':str(root),'identity_unchanged':True,'candidate_ids':[record_id for record_id, _ in rows],
        'model_requests':0,'stop_marker':'STOP-BROWSER-FIXTURE-R2'}
    with resume.open('x', encoding='utf-8') as stream:
        json.dump(record, stream, ensure_ascii=False, indent=2)
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=18877, log_level='warning'))
    def stop_owned_server():
        while not server.should_exit:
            if (root / 'STOP-BROWSER-FIXTURE-R2').exists():
                server.should_exit = True
                return
            time.sleep(0.25)
    threading.Thread(target=stop_owned_server, daemon=True).start()
    print('RESUMED_OWN_SYNTHETIC_RECRUITMENT_FIXTURE 18877; identity unchanged', flush=True)
    server.run()


if __name__ == '__main__':
    main()
