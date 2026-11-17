from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import time
from uuid import uuid4
import pytest
from core.store import Store, encoded
from run import prepare_root, instance_lock, verify_finance
from .test_flows import intake


def test_expired_session_revokes_read_and_tool(client, setup):
    _, app, _ = setup
    token = client.post('/api/tools/token/legal').json()['token']
    for entry in app.state.auth.sessions.values():
        entry['at'] = time.time() - 28801
    assert client.post('/api/legal/tools/run', headers={'Authorization': 'Bearer ' + token},
                       json={'name': 'legal.review_checks'}).status_code == 403
    assert client.get('/api/legal/records').status_code == 401


def test_expired_tool_signature(client, monkeypatch):
    import itsdangerous.timed
    real = itsdangerous.timed.TimestampSigner.get_timestamp
    token = client.post('/api/tools/token/legal').json()['token']
    monkeypatch.setattr(itsdangerous.timed.TimestampSigner, 'get_timestamp', lambda self: real(self) + 301)
    assert client.post('/api/legal/tools/run', headers={'Authorization': 'Bearer ' + token},
                       json={'name': 'legal.review_checks'}).status_code == 403


@pytest.mark.parametrize('mutation', ['record-version', 'event-id', 'event-sequence', 'command-version'])
def test_rehashed_inconsistent_export_rejected(client, tmp_path, mutation):
    intake(client)
    bundle = deepcopy(client.get('/api/legal/export').json())
    payload = bundle['payload']
    if mutation == 'record-version':
        payload['records'][0]['version'] += 1
    elif mutation == 'event-id':
        payload['events'][0]['object_id'] = str(uuid4())
    elif mutation == 'event-sequence':
        payload['events'][0]['seq'] = 2
    else:
        import json
        result = json.loads(payload['commands'][0]['result'])
        result['version'] = 100
        payload['commands'][0]['result'] = encoded(result)
    bundle['sha256'] = sha256(encoded(payload).encode()).hexdigest()
    store = Store(tmp_path / 'restore', 'legal')
    with pytest.raises(ValueError):
        store.restore_empty(bundle)
    assert store.list() == []


def test_root_boundaries_and_single_instance(tmp_path):
    with pytest.raises(ValueError, match='child of'):
        prepare_root(Path('D:/CodexRuntime/function-agents-integration'))
    with pytest.raises(ValueError, match='child of'):
        prepare_root(Path('D:/outside-function-lab'))
    occupied = tmp_path / 'occupied'
    occupied.mkdir()
    (occupied / 'existing.txt').write_text('preserve', encoding='utf-8')
    with pytest.raises(ValueError, match='nonempty'):
        prepare_root(occupied)
    assert (occupied / 'existing.txt').read_text(encoding='utf-8') == 'preserve'
    root = prepare_root(tmp_path / 'valid')
    with instance_lock(root):
        with pytest.raises(ValueError, match='already in use'):
            with instance_lock(root):
                pass
    with instance_lock(root):
        pass


def test_finance_rejects_unpinned_manifest(tmp_path):
    package = tmp_path / 'finance'
    package.mkdir()
    (package / 'release-manifest.json').write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError, match='pinned'):
        verify_finance(package)


@pytest.mark.parametrize('bootstrap', ['original', 'rotated', 'unrelated'])
def test_foreground_restart_keeps_rotated_account(tmp_path, monkeypatch, bootstrap):
    """An install/bootstrap secret cannot reset or block a persisted account."""
    from argparse import Namespace
    from fastapi.testclient import TestClient
    from app import create_app
    import run as launcher

    initial = 'Fictional-Initial-2026!'
    changed = 'Fictional-Rotated-2026!'
    root = prepare_root(tmp_path / 'rotated-account')
    app = create_app(root, password=initial)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        login = client.post('/api/login', json={'username': 'admin', 'password': initial})
        assert login.status_code == 200
        client.headers['x-csrf-token'] = login.json()['csrf']
        old_cookie = client.cookies.get('function_lab')
        old_tool = client.post('/api/tools/token/legal').json()['token']
        changed_response = client.post('/api/account/password', json={
            'old_password': initial, 'new_password': changed})
        assert changed_response.status_code == 200
        assert client.get('/api/session').status_code == 401
    identity = root / 'identity/test-auth.json'
    frozen = identity.read_bytes()
    reached = []

    class NoListenerServer:
        def __init__(self, config):
            self.config = config
            self.should_exit = False

        def run(self):
            # Exercise the actual foreground startup path up to server.run,
            # without binding a real listener or starting a financial child.
            reached.append(True)
            with TestClient(self.config.app, base_url='http://127.0.0.1') as client:
                client.cookies.set('function_lab', old_cookie)
                assert client.get('/api/session').status_code == 401
                assert client.post('/api/legal/tools/run',
                    headers={'Authorization': 'Bearer ' + old_tool},
                    json={'name': 'legal.review_checks'}).status_code == 403
                assert client.post('/api/login', json={
                    'username': 'admin', 'password': initial}).status_code == 401
                assert client.post('/api/login', json={
                    'username': 'admin', 'password': 'Fictional-Unrelated-2026!'}).status_code == 401
                assert client.post('/api/login', json={
                    'username': 'admin', 'password': changed}).status_code == 200
            assert identity.read_bytes() == frozen

    monkeypatch.setenv('FUNCTION_LAB_PASSWORD', {
        'original': initial, 'rotated': changed,
        'unrelated': 'Fictional-Unrelated-2026!'}[bootstrap])
    monkeypatch.setattr(launcher.uvicorn, 'Server', NoListenerServer)
    args = Namespace(production=False, synthetic_only=True, data_root=root,
        port=26782, finance_port=26783, finance_package=None,
        knowledge_url=None, knowledge_root=None, local_model_origin=None,
        local_model_id=None, harness_config=None)
    launcher.run(args)
    assert reached == [True]
    assert identity.read_bytes() == frozen
    assert __import__('json').loads((root / 'run-status.json').read_text(encoding='utf-8'))['state'] == 'stopped'


def test_restore_script_rejects_snapshot_mismatch(client, tmp_path):
    import importlib.util
    import json
    from .test_flows import active, available, cmd, post
    path = Path(__file__).resolve().parents[1] / 'scripts/Restore-Test.py'
    spec = importlib.util.spec_from_file_location('restore_test_script', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    intake(client)
    person = active(client)
    exports = {}
    # Deliberately save an HR snapshot before a second employee is created.
    for domain in ('legal', 'people'):
        exports[domain] = tmp_path / (domain + '.json')
        exports[domain].write_text(json.dumps(client.get('/api/'+domain+'/export').json()), encoding='utf-8')
    person2 = active(client)
    item = available(client)
    post(client, f"/api/admin/records/{item['id']}/loan", cmd(item, employee_id=person2['id'], confirmed=True))
    exports['admin'] = tmp_path / 'admin.json'
    exports['admin'].write_text(json.dumps(client.get('/api/admin/export').json()), encoding='utf-8')
    target = tmp_path / 'inconsistent'
    with pytest.raises(ValueError, match='snapshots do not agree'):
        module.restore(target, exports)
    assert not (target / 'SYNTHETIC_ONLY').exists()
    exports['people'].write_text(json.dumps(client.get('/api/people/export').json()), encoding='utf-8')
    target = tmp_path / 'restored'
    assert module.restore(target, exports)['counts'] == {'legal':1, 'people':2, 'admin':1}
    assert (target / 'SYNTHETIC_ONLY').exists()
    with pytest.raises(ValueError, match='never overwritten'):
        module.restore(target, exports)
