"""Task-owned, loopback-only synthetic HR correction fixture, never a center service."""
from datetime import date
import argparse
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from core.mode import data_root
from tests.conftest import PASSWORD
from tests.test_flows import active, post
from tests.test_employment import upload, assignment_body, BASE
from fastapi.testclient import TestClient
import uvicorn


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    root = Path('D:/CodexRuntime/function-agents-integration/assignment-browser-20261007')
    for part in (root, *root.parents):
        if part.is_symlink() or part.is_junction():
            raise SystemExit('Linked fixture refused')
    if root.exists() and not args.resume:
        raise SystemExit('Existing fixture preserved; no automatic reset or overwrite')
    if args.resume and not (root / 'fixture.json').is_file():
        raise SystemExit('A complete owned fixture is required for resume')
    data_root(root, 'synthetic-only', initialize=not args.resume)
    application = create_app(root, password=PASSWORD, today=lambda: date(2026, 10, 7), reminder_interval=3600)
    if args.resume:
        print(json.dumps({'fixture_resumed': True, 'port': 18874}), flush=True)
        uvicorn.run(application, host='127.0.0.1', port=18874, log_level='warning')
        return
    client = TestClient(application, base_url='http://127.0.0.1')
    client.headers['x-csrf-token'] = client.post('/api/login', json={
        'username': 'admin', 'password': PASSWORD}).json()['csrf']
    row = upload(client, active(client), name='合成任职批准依据.txt')
    row = post(client, BASE + row['id'] + '/assignment', assignment_body(row, role='虚构早期岗位'))
    row = post(client, BASE + row['id'] + '/assignment', assignment_body(row,
        role='虚构当前岗位', effective_on='2026-09-20'))
    row = post(client, BASE + row['id'] + '/assignment', assignment_body(row,
        role='虚构未来岗位', effective_on='2026-11-01'))
    fixture = {'mode': 'synthetic-only', 'employee_id': row['id'], 'port': 18874,
               'original': row['data']['employment_history'][0]}
    (root / 'fixture.json').write_text(json.dumps(fixture, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'fixture_ready': True, 'employee_id': row['id'], 'port': 18874}), flush=True)
    uvicorn.run(application, host='127.0.0.1', port=18874, log_level='warning')


if __name__ == '__main__':
    main()
