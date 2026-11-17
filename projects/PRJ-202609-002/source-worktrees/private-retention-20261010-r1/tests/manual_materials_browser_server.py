"""Loopback-only synthetic employee catalog browser fixture. No center or cloud calls."""
from datetime import date
from pathlib import Path
import json
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from core.mode import data_root
from fastapi.testclient import TestClient
from tests.conftest import PASSWORD
from tests.test_employee_materials import raw_employee
import uvicorn


def main():
    resume = sys.argv[1:] == ['--resume-existing-synthetic']
    if sys.argv[1:] and not resume:
        raise SystemExit('Explicit synthetic resume flag required')
    root = Path('D:/CodexRuntime/function-agents-integration/employee-materials-browser-20261007')
    for part in (root, *root.parents):
        if part.is_symlink() or part.is_junction():
            raise SystemExit('Linked browser fixture refused')
    if root.exists() and not resume:
        raise SystemExit('Existing fixture preserved; no overwrite or automatic restart')
    if resume:
        data_root(root, 'synthetic-only')
        fixture = json.loads((root/'fixture.json').read_text(encoding='utf-8'))
        if fixture.get('synthetic_only') is not True or fixture.get('port') != 18875:
            raise SystemExit('Unrecognized fixture preserved')
    else:
        data_root(root, 'synthetic-only', initialize=True)
    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 10, 7), reminder_interval=3600)
    if resume:
        employee = app.state.domains['people_admin'].employment.employee(fixture['employee_id'])
        if not employee['data']['code'].startswith('TEST-'):
            raise SystemExit('Non-test employee refused')
    else:
        client = TestClient(app, base_url='http://127.0.0.1')
        client.headers['x-csrf-token'] = client.post('/api/login', json={'username':'admin','password':PASSWORD}).json()['csrf']
        employee = raw_employee(client)
        client.close()
        (root/'fixture.json').write_text(json.dumps({'employee_id':employee['id'],'synthetic_only':True,'port':18875}),encoding='utf-8')
    print(json.dumps({'fixture_ready':True,'port':18875,'resumed':resume,'employee_version':employee['version']}),flush=True)
    uvicorn.run(app, host='127.0.0.1', port=18875, log_level='warning')


if __name__ == '__main__':
    main()
