"""Single-owner, employee-scoped private material lifecycle; all contents fictional."""
from copy import deepcopy
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from app import create_app
from core.store import encoded
from tests.conftest import PASSWORD
from tests.test_flows import employee, key

BASE = '/api/people/private-materials/'
RAW = b'Fictional private HR original - PRIVATE-SENTINEL-ONLY'


def route(row, suffix=''):
    return BASE + row['id'] + suffix


def unlock(client, row, password=PASSWORD, expected=200):
    result = client.post(route(row, '/unlock'), json={'password': password,
        'purpose': 'review', 'confirmed': True})
    assert result.status_code == expected, result.text
    return result


def upload(client, row, *, raw=RAW, command=None, name='虚构私密资料.txt', category='identity',
           replace=None, replace_version=None, expected=200):
    headers = {'content-type': 'application/octet-stream', 'x-command-key': command or key(),
        'x-record-version': str(row['version']), 'x-file-name': quote(name),
        'x-change-reason': quote('仅为虚构资料的本地保管测试'), 'x-private-category': category,
        'x-private-confirmed': 'true', 'x-private-purpose':quote('测试核对员工材料'),
        'x-private-basis':'verified_other','x-private-basis-reference':quote('测试已核对的合成保管依据'),
        'x-private-retain-until':'2029-09-14','x-private-consent-confirmed':'false'}
    if replace:
        headers['x-replace-original'] = replace
        headers['x-replace-version'] = str(replace_version)
    result = client.post(route(row, '/originals'), content=raw, headers=headers)
    assert result.status_code == expected, result.text
    return result


def download(client, row, original, expected=200):
    result = client.post(route(row, '/originals/' + original['id'] + '/download'), json={'key': key()})
    assert result.status_code == expected, result.text
    return result


def test_default_locked_and_no_private_metadata(client):
    row = employee(client)
    result = client.get(route(row, '/status'))
    assert result.status_code == 200, result.text
    assert result.json() == {'unlocked': False, 'count': 0, 'expires_in': 0}
    assert client.get(route(row)).status_code == 403
    upload(client, row, expected=403)


def test_upload_view_download_and_audit_never_return_base64(client, setup):
    row = employee(client)
    unlock(client, row)
    original = upload(client, row).json()
    assert original['filename'] == '虚构私密资料.txt' and original['category'] == 'identity'
    assert original['employee_id'] == row['id'] and original['status'] == 'retained'
    assert 'content_base64' not in original
    result = client.get(route(row))
    assert result.status_code == 200 and result.json()['originals'] == [original]
    response = download(client, row, original)
    assert response.content == RAW and response.headers['cache-control'] == 'no-store'
    assert response.headers['content-disposition'].startswith('attachment;')
    assert response.headers['content-security-policy'] == "sandbox; default-src 'none'"
    audit = client.get(route(row, '/audit'))
    assert audit.status_code == 200
    assert {entry['action'] for entry in audit.json()} >= {'unlock', 'upload', 'download'}
    for entry in audit.json():
        assert entry['actor'] == 'admin' and entry['employee_id'] == row['id']
    assert PASSWORD not in audit.text and 'PRIVATE-SENTINEL-ONLY' not in audit.text
    assert 'filename' not in audit.text and 'session' not in audit.text
    stored = setup[1].state.domains['people_admin'].people.get(row['id'])
    assert 'originals' not in stored['data']


def test_incorrect_password_throttled_without_creating_login_sessions(client, setup):
    row = employee(client)
    auth = setup[1].state.auth
    count = len(auth.sessions)
    for _ in range(5): unlock(client, row, password='wrong-password', expected=403)
    unlock(client, row, expected=429)
    assert len(auth.sessions) == count
    assert client.get('/api/people/records').status_code == 200
    assert client.get(route(row, '/status')).json()['unlocked'] is False


@pytest.mark.parametrize('body', [
    {'password': PASSWORD, 'purpose': 'review'},
    {'password': PASSWORD, 'purpose': 'review', 'confirmed': False},
    {'password': PASSWORD, 'purpose': 'anything', 'confirmed': True},
    {'password': PASSWORD, 'purpose': 'review', 'confirmed': True, 'scope': 'all'},
])
def test_explicit_bounded_unlock_body(client, body):
    row = employee(client)
    response = client.post(route(row, '/unlock'), json=body)
    assert response.status_code == 422, response.text
    assert PASSWORD not in response.text


def test_grants_are_bound_to_employee_and_exact_session(client, setup):
    one, two = employee(client), employee(client)
    unlock(client, one)
    upload(client, two, expected=403)
    other = TestClient(setup[1], base_url='http://127.0.0.1')
    response = other.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    other.headers['x-csrf-token'] = response.json()['csrf']
    assert other.get(route(one)).status_code == 403
    unlock(other, two)
    assert other.get(route(two)).status_code == 200
    assert client.get(route(two)).status_code == 403


@pytest.mark.parametrize('offset', [300, 301, -1])
def test_monotonic_expiry_or_backward_value_fails_closed(client, setup, offset):
    row = employee(client)
    private = setup[1].state.domains['people_admin'].private_materials
    private.clock = lambda: 1000.0
    unlock(client, row)
    original = upload(client, row).json()
    private.clock = lambda: 1000.0 + offset
    assert client.get(route(row, '/status')).json()['unlocked'] is False
    download(client, row, original, expected=403)


def test_explicit_lock_revokes_and_hides_filename(client):
    row = employee(client); unlock(client, row)
    original = upload(client, row).json()
    response = client.post(route(row, '/lock'), json={})
    assert response.status_code == 200 and response.json()['unlocked'] is False
    status = client.get(route(row, '/status'))
    assert status.json() == {'unlocked': False, 'count': 1, 'expires_in': 0}
    assert original['filename'] not in status.text
    assert client.get(route(row, '/audit')).status_code == 403
    download(client, row, original, expected=403)


def test_csrf_origin_and_bearer_cannot_unlock_or_download(client):
    row = employee(client); unlock(client, row)
    original = upload(client, row).json()
    result = client.post(route(row, '/unlock'), json={'password': PASSWORD, 'purpose':'review', 'confirmed':True},
        headers={'origin':'http://untrusted.invalid'})
    assert result.status_code == 403
    token = client.headers.pop('x-csrf-token')
    download(client, row, original, expected=403)
    assert client.get(route(row)).status_code == 403
    client.headers['x-csrf-token'] = token


def test_restart_preserves_bytes_and_owner_but_not_access(client, setup):
    row = employee(client); unlock(client, row)
    original = upload(client, row).json()
    app = create_app(setup[2], password='Not-Reset-On-Restart!')
    restarted = TestClient(app, base_url='http://127.0.0.1')
    login = restarted.post('/api/login', json={'username':'admin', 'password':PASSWORD})
    assert login.status_code == 200
    restarted.headers['x-csrf-token'] = login.json()['csrf']
    assert restarted.get(route(row, '/status')).json()['unlocked'] is False
    download(restarted, row, original, expected=403)
    unlock(restarted, row)
    assert download(restarted, row, original).content == RAW


def test_replacement_retains_prior_original_and_checks_version(client):
    row = employee(client); unlock(client, row)
    old = upload(client, row).json()
    new = upload(client, row, raw=b'Fictional revised private material', replace=old['id'],
        replace_version=old['version']).json()
    assert new['previous_id'] == old['id']
    listed = client.get(route(row)).json()['originals']
    assert len(listed) == 2 and next(r for r in listed if r['id'] == old['id'])['status'] == 'superseded'
    assert download(client, row, old).content == RAW
    assert download(client, row, new).content == b'Fictional revised private material'
    upload(client, row, replace=old['id'], replace_version=old['version'], expected=409)


def test_duplicate_command_is_exact_and_different_payload_refused_atomically(client, setup):
    row = employee(client); unlock(client, row)
    command = key()
    first = upload(client, row, command=command).json()
    before = deepcopy(setup[1].state.domains['people_admin'].people.export())
    assert upload(client, row, command=command).json() == first
    assert setup[1].state.domains['people_admin'].people.export() == before
    upload(client, row, command=command, raw=b'Different fictional contents', expected=409)
    assert setup[1].state.domains['people_admin'].people.export() == before


def test_foreign_owner_or_ordinary_download_cannot_bypass(client):
    one, two = employee(client), employee(client)
    unlock(client, one); unlock(client, two)
    original = upload(client, one).json()
    download(client, two, original, expected=404)
    result = client.get('/api/people/employment/' + one['id'] + '/originals/' + original['id'])
    assert result.status_code == 404
    upload(client, two, replace=original['id'], replace_version=original['version'], expected=404)


@pytest.mark.parametrize('damage', ['bytes', 'size', 'owner', 'kind'])
def test_corrupt_or_rebound_original_refused(client, setup, damage):
    row = employee(client); unlock(client, row)
    original = upload(client, row).json()
    store = setup[1].state.domains['people_admin'].people
    record = store.get(original['id']); data = record['data']
    if damage == 'bytes': data['content_base64'] = 'AAAA'
    if damage == 'size': data['size'] += 1
    if damage == 'owner': data['employee_id'] = key()
    kind = 'employee_original' if damage == 'kind' else record['kind']
    with store.connect() as db:
        db.execute('UPDATE records SET kind=?,data=? WHERE id=?', (kind, encoded(data), record['id']))
    download(client, row, original, expected=404 if damage in {'owner','kind'} else 409)


def test_private_files_excluded_from_ordinary_views_tools_and_exports(client):
    row = employee(client); unlock(client, row)
    upload(client, row)
    for path in ['/api/people/records', '/api/people/employment/' + row['id'],
                 '/api/workflows/people/subjects', '/api/people/checks']:
        response = client.get(path)
        assert response.status_code == 200, response.text
        assert 'PRIVATE-SENTINEL-ONLY' not in response.text and '虚构私密资料.txt' not in response.text
    assert client.get('/api/people/export').status_code == 409
    assert client.get('/api/people/export?include_private=true').status_code == 409


def test_single_employee_private_package_and_manifest(client):
    import hashlib, io, json, zipfile
    row = employee(client); unlock(client, row)
    original = upload(client, row).json()
    response = client.post(route(row, '/package'), json={'key':key()})
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['employee_id'] == row['id'] and len(manifest['originals']) == 1
        item = manifest['originals'][0]
        assert item['id'] == original['id'] and archive.read(item['path']) == RAW
        assert hashlib.sha256(archive.read(item['path'])).hexdigest() == item['sha256']
        assert set(archive.namelist()) == {'manifest.json', item['path']}
    client.post(route(row, '/lock'), json={})
    assert client.post(route(row, '/package'), json={'key':key()}).status_code == 403


@pytest.mark.parametrize('name,category', [('bad.exe','identity'), ('../escape.txt','identity'),
    ('valid.txt','unsupported')])
def test_invalid_upload_no_private_write(client, setup, name, category):
    row = employee(client); unlock(client, row)
    store = setup[1].state.domains['people_admin'].people
    before = deepcopy(store.export())
    upload(client, row, name=name, category=category, expected=422)
    assert store.export() == before


def test_password_change_revokes_old_grant_without_losing_original(client, setup):
    row = employee(client); unlock(client, row)
    original = upload(client, row).json()
    changed = 'Changed-Synthetic-2026!'
    setup[1].state.auth.change_password(PASSWORD, changed, 'testclient')
    assert client.get(route(row)).status_code == 401
    response = client.post('/api/login', json={'username':'admin','password':changed})
    assert response.status_code == 200
    client.headers['x-csrf-token'] = response.json()['csrf']
    assert client.get(route(row, '/status')).json()['unlocked'] is False
    unlock(client, row, password=changed)
    assert download(client, row, original).content == RAW


def test_complete_product_cold_backup_restores_private_files_but_not_grant(client, setup):
    from deploy.recovery import backup, restore
    row = employee(client); unlock(client, row)
    original = upload(client, row).json()
    root = setup[2]
    output, target = root.parent / 'private-cold.zip', root.parent / 'private-restored'
    identity = (root / 'identity' / 'test-auth.json').read_bytes()
    before = setup[1].state.domains['people_admin'].people.export()
    backup(root, output)
    restore(output, target)
    assert (target / 'identity' / 'test-auth.json').read_bytes() == identity
    restored = create_app(target, password='Never-Reset-Restored!')
    assert restored.state.domains['people_admin'].people.export() == before
    fresh = TestClient(restored, base_url='http://127.0.0.1')
    login = fresh.post('/api/login', json={'username':'admin','password':PASSWORD})
    assert login.status_code == 200
    fresh.headers['x-csrf-token'] = login.json()['csrf']
    download(fresh, row, original, expected=403)
    unlock(fresh, row)
    assert download(fresh, row, original).content == RAW


def test_package_is_reproducible_and_duplicate_key_does_not_duplicate_access(client, setup):
    row = employee(client); unlock(client, row); upload(client, row)
    command = key()
    first = client.post(route(row, '/package'), json={'key':command})
    assert first.status_code == 200
    before = setup[1].state.domains['people_admin'].people.export()
    second = client.post(route(row, '/package'), json={'key':command})
    assert second.status_code == 200 and second.content == first.content
    assert setup[1].state.domains['people_admin'].people.export() == before


def test_logout_invalidates_grant_and_does_not_restore_on_relogin(client):
    row = employee(client); unlock(client, row); original = upload(client, row).json()
    response = client.post('/api/logout', json={})
    assert response.status_code == 200
    download(client, row, original, expected=401)
    response = client.post('/api/login', json={'username':'admin','password':PASSWORD})
    client.headers['x-csrf-token'] = response.json()['csrf']
    assert client.get(route(row, '/status')).json()['unlocked'] is False
    download(client, row, original, expected=403)
