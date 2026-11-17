"""Four actual domain APIs: revoked queue work must not read or mutate originals."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
import sqlite3
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
import fastapi.routing as routing
import core.record_evidence as module
import core.store as store_module
from tests.conftest import PASSWORD
from tests.test_cashbook import draft
from tests.test_flows import active, available, confirm, intake, key
from tests.test_time_requests import request as time_request
from tests.test_original_upload_limits import record

RAW = b'Fictional shared original. No real personal or financial material.'
DOMAINS = ['finance', 'legal', 'people', 'admin']

def owner(client, app, domain):
    service = app.state.domains['people_admin']
    if domain == 'finance':
        row, base, files = draft(client), '/api/finance-operations/entries', app.state.cashbook.files
    elif domain == 'legal':
        row, base, files = confirm(client, intake(client)), '/api/legal/records', app.state.domains['legal'].milestones.evidence
    elif domain == 'people':
        row, base, files = time_request(client, active(client)), '/api/people/time-requests', service.time_requests.files
    else:
        row, base, files = record(client, 'renewals'), '/api/admin/renewals', service.renewals.files
    return row, base+'/'+row['id']+'/originals', files

def upload(client, row, path, command):
    return client.post(path, content=RAW, headers={'content-type':'application/octet-stream',
        'x-command-key':command, 'x-record-version':str(row['version']),
        'x-file-name':quote('虚构普通原件.txt'), 'x-change-reason':quote('仅合成授权边界验证')})

def snapshot(root):
    result = {}
    for path in sorted(root.rglob('*.sqlite3')):
        assert path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1
        with sqlite3.connect('file:'+quote(path.as_posix(), safe='/:')+'?mode=ro', uri=True) as db:
            names = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            result[path.relative_to(root).as_posix()] = {name:sorted(
                db.execute('SELECT * FROM "'+name.replace('"','""')+'"').fetchall(), key=repr) for name in names}
    assert len(result) >= 8, 'A denied request must be compared against nonempty actual business databases.'
    return result

def expire(auth):
    with auth.lock:
        for entry in auth.sessions.values():
            entry['at'] -= 28801

def revoke(client, auth, action):
    if action in {'logout','logout-relogin'}:
        response = client.post('/api/logout')
        assert response.status_code == 200, response.text
        if action == 'logout-relogin':
            response = client.post('/api/login', json={'username':'admin','password':PASSWORD})
            assert response.status_code == 200, response.text
            client.headers['x-csrf-token'] = response.json()['csrf']
    elif action == 'password':
        response = client.post('/api/account/password', json={'old_password':PASSWORD,'new_password':'Changed-Shared-Synthetic-2026!'})
        assert response.status_code == 200, response.text
    elif action == 'expiry':
        expire(auth)
    else:
        assert action == 'csrf'
        with auth.lock:
            for entry in auth.sessions.values():
                entry['csrf'] = key()

def queue_gate(monkeypatch):
    started, release = Event(), Event()
    def wrap(original):
        async def delayed(callback, *args, **kwargs):
            if getattr(callback, '__name__', '') not in {'upload','download','upload_authorized','download_authorized'}:
                return await original(callback, *args, **kwargs)
            def gated():
                started.set()
                assert release.wait(10), 'Test did not release its own queued endpoint.'
                return callback(*args, **kwargs)
            return await original(gated)
        return delayed
    monkeypatch.setattr(module, 'run_in_threadpool', wrap(module.run_in_threadpool))
    monkeypatch.setattr(routing, 'run_in_threadpool', wrap(routing.run_in_threadpool))
    return started, release

@pytest.mark.parametrize('domain', DOMAINS)
@pytest.mark.parametrize('cached', [False, True])
@pytest.mark.parametrize('action', ['logout','logout-relogin','password','expiry','csrf'])
def test_queued_upload_revalidates_its_original_session(client, setup, monkeypatch, domain, cached, action):
    app, root = setup[1:]
    row, path, _ = owner(client, app, domain)
    command = key()
    if cached:
        response = upload(client, row, path, command)
        assert response.status_code == 200, response.text
    started, release = queue_gate(monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(upload, client, row, path, command)
        try:
            assert started.wait(5), 'Actual upload did not reach its worker queue.'
            revoke(client, app.state.auth, action)
            before = snapshot(root)
        finally:
            release.set()
        response = future.result(timeout=10)
    assert response.status_code == (403 if action == 'csrf' else 401), response.text
    assert snapshot(root) == before, 'Denied work modified a business record, audit chain or command cache.'

@pytest.mark.parametrize('domain', DOMAINS)
@pytest.mark.parametrize('control', ['valid','other-session'])
def test_valid_queued_upload_preserves_originals_and_idempotency(client, setup, monkeypatch, domain, control):
    app, root = setup[1:]
    row, path, _ = owner(client, app, domain)
    command = key()
    started, release = queue_gate(monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(upload, client, row, path, command)
        try:
            assert started.wait(5)
            if control == 'other-session':
                with TestClient(app, base_url='http://127.0.0.1') as other:
                    response = other.post('/api/login', json={'username':'admin','password':PASSWORD})
                    assert response.status_code == 200
                    other.headers['x-csrf-token'] = response.json()['csrf']
                    assert other.post('/api/logout').status_code == 200
        finally:
            release.set()
        saved = future.result(timeout=10)
    assert saved.status_code == 200, saved.text
    assert saved.json()['version'] == row['version'] + 1
    before = snapshot(root)
    assert upload(client, row, path, command).json() == saved.json()
    assert snapshot(root) == before
    original = saved.json()['data']['originals'][-1]
    download = client.get(path+'/'+original)
    assert download.status_code == 200 and download.content == RAW
    assert download.headers['cache-control'] == 'no-store'

@pytest.mark.parametrize('domain', DOMAINS)
@pytest.mark.parametrize('boundary', ['begin','begin-cached','event','cached-result'])
def test_upload_expiry_at_transaction_cache_or_commit_boundary_rolls_back(client, setup, monkeypatch, domain, boundary):
    app, root = setup[1:]
    row, path, files = owner(client, app, domain)
    command = key(); cached = None
    if boundary in {'begin-cached','cached-result'}:
        response = upload(client, row, path, command)
        assert response.status_code == 200, response.text
        cached = response.json()
    before = snapshot(root); armed = [True]
    if boundary.startswith('begin'):
        connect = files.store.connect
        @contextmanager
        def after_begin():
            with connect() as db:
                if armed[0]:
                    armed[0] = False; expire(app.state.auth)
                yield db
        monkeypatch.setattr(files.store, 'connect', after_begin)
    elif boundary == 'event':
        event = files.store.event
        def after_event(*args):
            value = event(*args)
            if armed[0]:
                armed[0] = False; expire(app.state.auth)
            return value
        monkeypatch.setattr(files.store, 'event', after_event)
    else:
        loads = store_module.json.loads
        expected = store_module.encoded(cached)
        def after_cache(value, *args, **kwargs):
            result = loads(value, *args, **kwargs)
            if armed[0] and value == expected:
                armed[0] = False; expire(app.state.auth)
            return result
        monkeypatch.setattr(store_module.json, 'loads', after_cache)
    response = upload(client, row, path, command)
    assert not armed[0], 'Controlled expiry boundary was not exercised.'
    assert response.status_code == 401, response.text
    assert snapshot(root) == before

@pytest.mark.parametrize('domain', DOMAINS)
@pytest.mark.parametrize('action', ['logout','password','expiry'])
def test_queued_download_does_not_return_original_after_revocation(client, setup, monkeypatch, domain, action):
    app, root = setup[1:]
    row, path, _ = owner(client, app, domain)
    saved = upload(client, row, path, key())
    assert saved.status_code == 200, saved.text
    url = path+'/'+saved.json()['data']['originals'][-1]
    started, release = queue_gate(monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(client.get, url)
        try:
            assert started.wait(5), 'Actual download did not reach its worker queue.'
            revoke(client, app.state.auth, action)
            before = snapshot(root)
        finally:
            release.set()
        response = future.result(timeout=10)
    assert response.status_code == 401 and RAW not in response.content, response.text
    assert snapshot(root) == before

@pytest.mark.parametrize('domain', DOMAINS)
@pytest.mark.parametrize('boundary', ['begin','after-read'])
def test_download_expiry_after_begin_or_read_hides_original(client, setup, monkeypatch, domain, boundary):
    app, root = setup[1:]
    row, path, files = owner(client, app, domain)
    saved = upload(client, row, path, key())
    assert saved.status_code == 200, saved.text
    url = path+'/'+saved.json()['data']['originals'][-1]
    before = snapshot(root); armed = [True]
    if boundary == 'begin':
        connect = files.store.connect
        @contextmanager
        def after_begin():
            with connect() as db:
                if armed[0]:
                    armed[0] = False; expire(app.state.auth)
                yield db
        monkeypatch.setattr(files.store, 'connect', after_begin)
    else:
        read = files.read
        def after_read(*args):
            value = read(*args)
            if armed[0]:
                armed[0] = False; expire(app.state.auth)
            return value
        monkeypatch.setattr(files, 'read', after_read)
    response = client.get(url)
    assert not armed[0]
    assert response.status_code == 401 and RAW not in response.content, response.text
    assert snapshot(root) == before
