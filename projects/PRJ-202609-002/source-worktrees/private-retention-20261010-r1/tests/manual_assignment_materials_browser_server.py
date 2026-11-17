"""Dedicated new target-job browser fixture. Only fictional local HR data."""
from datetime import date
from pathlib import Path
import json
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from core.mode import data_root
from fastapi.testclient import TestClient
from tests.conftest import PASSWORD
from tests.test_flows import active
from tests.test_employment import upload
import uvicorn


def main():
    if sys.argv[1:]:
        raise SystemExit('No automatic resume/restart or alternate root')
    root = Path('D:/CodexRuntime/function-agents-integration/assignment-materials-browser-20261007')
    for part in (root, *root.parents):
        if part.is_symlink() or part.is_junction():
            raise SystemExit('Linked fixture refused')
    if root.exists():
        raise SystemExit('Prior fixture preserved')
    data_root(root, 'synthetic-only', initialize=True)
    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14), reminder_interval=3600)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        login = client.post('/api/login', json={'username':'admin','password':PASSWORD})
        login.raise_for_status()
        client.headers['x-csrf-token'] = login.json()['csrf']
        employee = upload(client, active(client), name='测试目标批准依据.txt')
    with (root/'fixture.json').open('x', encoding='utf-8') as stream:
        json.dump({'employee_id':employee['id'],'synthetic_only':True,'port':18876,
                   'date':'2026-09-14','initial_version':employee['version']},stream)
    print(json.dumps({'fixture_ready':True,'port':18876,'employee_id':employee['id']}),flush=True)
    uvicorn.run(app, host='127.0.0.1', port=18876, log_level='warning')


if __name__ == '__main__':
    main()
