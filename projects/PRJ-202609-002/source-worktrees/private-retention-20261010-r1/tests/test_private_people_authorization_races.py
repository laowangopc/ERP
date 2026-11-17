"""Deterministic HTTP queue revocation; synthetic data only, no timing sleeps."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event, get_ident
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from fastapi import HTTPException, Request
import core.store as store_module
import people_domain.private_materials as module
from tests.conftest import PASSWORD
from tests.test_flows import employee, key
from tests.test_private_people_materials import RAW, route, unlock, upload


def pending_upload(client, row, command):
    return client.post(route(row, '/originals'), content=RAW, headers={
        'content-type':'application/octet-stream', 'x-command-key':command,
        'x-record-version':str(row['version']), 'x-file-name':quote('虚构私密资料.txt'),
        'x-change-reason':quote('仅为虚构资料的本地保管测试'),
        'x-private-category':'identity', 'x-private-confirmed':'true',
        'x-private-purpose':quote('测试核对员工材料'),'x-private-basis':'verified_other',
        'x-private-basis-reference':quote('测试已核对的合成保管依据'),
        'x-private-retain-until':'2029-09-14','x-private-consent-confirmed':'false'})


def queue_gate(monkeypatch):
    started, release = Event(), Event()
    original = module.run_in_threadpool
    async def delayed(callback, *args, **kwargs):
        def gated():
            started.set()
            assert release.wait(10), 'Synthetic test did not release its own queued worker.'
            return callback(*args, **kwargs)
        return await original(gated)
    monkeypatch.setattr(module, 'run_in_threadpool', delayed)
    return started, release


@pytest.mark.parametrize('cached', [False, True])
@pytest.mark.parametrize('revocation', ['lock','logout','password','expiry','lock-reunlock','unlock-replaced','wrong-password'])
def test_queued_upload_does_not_borrow_revoked_or_new_grant(client, setup, monkeypatch, cached, revocation):
    app = setup[1]
    service = app.state.domains['people_admin']
    private = service.private_materials
    monkeypatch.setattr(private, 'clock', lambda:1000)
    row = employee(client)
    unlock(client, row)
    command = key()
    if cached:
        upload(client, row, command=command)
    started, release = queue_gate(monkeypatch)
    expected = 401 if revocation in {'logout','password'} else 403
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(pending_upload, client, row, command)
        try:
            assert started.wait(5), 'Request never reached the private upload queue.'
            if revocation in {'lock','lock-reunlock'}:
                response = client.post(route(row, '/lock'), json={})
                assert response.status_code == 200, response.text
                if revocation == 'lock-reunlock':
                    unlock(client, row)
            elif revocation == 'logout':
                response = client.post('/api/logout')
                assert response.status_code == 200, response.text
            elif revocation == 'password':
                response = client.post('/api/account/password', json={
                    'old_password':PASSWORD, 'new_password':'Changed-Synthetic-2026!'})
                assert response.status_code == 200, response.text
            elif revocation == 'expiry':
                monkeypatch.setattr(private, 'clock', lambda:1300)
            elif revocation == 'unlock-replaced':
                unlock(client, row)
            else:
                unlock(client, row, password='wrong-password', expected=403)
            before = service.people.export()
        finally:
            release.set()
        response = future.result(timeout=10)
    after = service.people.export()
    assert response.status_code == expected, response.text
    assert after == before, 'Denied queue work changed records, audit events or idempotency commands.'


@pytest.mark.parametrize('control', ['valid','other-employee','other-session'])
def test_queued_upload_with_its_original_valid_grant_still_commits(client, setup, monkeypatch, control):
    app = setup[1]
    private = app.state.domains['people_admin'].private_materials
    monkeypatch.setattr(private, 'clock', lambda:1000)
    row = employee(client)
    other = employee(client) if control == 'other-employee' else None
    unlock(client, row)
    second = None
    if control == 'other-session':
        second = TestClient(app, base_url='http://127.0.0.1')
        response = second.post('/api/login', json={'username':'admin','password':PASSWORD})
        assert response.status_code == 200, response.text
        second.headers['x-csrf-token'] = response.json()['csrf']
        unlock(second, row)
    started, release = queue_gate(monkeypatch)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(pending_upload, client, row, key())
            try:
                assert started.wait(5)
                if other:
                    response = client.post(route(other, '/lock'), json={})
                    assert response.status_code == 200, response.text
                if second:
                    response = second.post(route(row, '/lock'), json={})
                    assert response.status_code == 200, response.text
            finally:
                release.set()
            response = future.result(timeout=10)
        assert response.status_code == 200, response.text
        assert response.json()['employee_id'] == row['id']
        assert client.get(route(row, '/status')).json()['count'] == 1
    finally:
        if second:
            second.close()


@pytest.mark.parametrize('cached', [False, True])
def test_expiry_while_database_transaction_is_acquired_is_atomic(client, setup, monkeypatch, cached):
    service = setup[1].state.domains['people_admin']
    private = service.private_materials
    monkeypatch.setattr(private, 'clock', lambda:1000)
    row = employee(client)
    unlock(client, row)
    command = key()
    if cached:
        upload(client, row, command=command)
    before = service.people.export()
    original = service.people.connect
    armed = [True]
    @contextmanager
    def expire_after_begin():
        with original() as db:
            if armed[0]:
                armed[0] = False
                monkeypatch.setattr(private, 'clock', lambda:1300)
            yield db
    monkeypatch.setattr(service.people, 'connect', expire_after_begin)
    response = pending_upload(client, row, command)
    assert not armed[0], 'Request did not reach the controlled database boundary.'
    assert response.status_code == 403, response.text
    assert service.people.export() == before


@pytest.mark.parametrize('action', ['detail','audit','download','package'])
def test_expiry_after_database_begin_hides_private_reads_without_access_write(client, setup, monkeypatch, action):
    service = setup[1].state.domains['people_admin']
    private = service.private_materials
    monkeypatch.setattr(private, 'clock', lambda:1000)
    row = employee(client)
    unlock(client, row)
    original_row = upload(client, row).json()
    before = service.people.export()
    connect = service.people.connect
    armed = [True]
    @contextmanager
    def expire_after_begin():
        with connect() as db:
            if armed[0]:
                armed[0] = False
                monkeypatch.setattr(private, 'clock', lambda:1300)
            yield db
    monkeypatch.setattr(service.people, 'connect', expire_after_begin)
    if action in {'detail','audit'}:
        response = client.get(route(row, '' if action == 'detail' else '/audit'))
    elif action == 'download':
        response = client.post(route(row, '/originals/'+original_row['id']+'/download'), json={'key':key()})
    else:
        response = client.post(route(row, '/package'), json={'key':key()})
    assert not armed[0]
    assert response.status_code == 403, response.text
    assert RAW not in response.content and original_row['filename'] not in response.text
    assert service.people.export() == before


def test_expiry_during_upload_operation_rolls_back_original_audit_and_command(client, setup, monkeypatch):
    service = setup[1].state.domains['people_admin']
    private = service.private_materials
    monkeypatch.setattr(private, 'clock', lambda:1000)
    row = employee(client)
    unlock(client, row)
    before = service.people.export()
    original = private.original
    visited = []
    def expire_before_return(*args, **kwargs):
        result = original(*args, **kwargs)
        visited.append(result[0]['id'])
        monkeypatch.setattr(private, 'clock', lambda:1300)
        return result
    monkeypatch.setattr(private, 'original', expire_before_return)
    response = pending_upload(client, row, key())
    assert visited, 'The controlled original-read boundary was not reached.'
    assert response.status_code == 403, response.text
    assert service.people.export() == before


def test_cached_result_is_rechecked_after_deserialization(client, setup, monkeypatch):
    service = setup[1].state.domains['people_admin']
    private = service.private_materials
    monkeypatch.setattr(private, 'clock', lambda:1000)
    row = employee(client)
    unlock(client, row)
    command = key()
    upload(client, row, command=command)
    before = service.people.export()
    with service.people.connect() as db:
        cached = db.execute('SELECT result FROM commands WHERE key=?', (command,)).fetchone()[0]
    loads = store_module.json.loads
    visited = []
    def expire_after_decode(value, *args, **kwargs):
        result = loads(value, *args, **kwargs)
        if value == cached:
            visited.append(True)
            monkeypatch.setattr(private, 'clock', lambda:1300)
        return result
    monkeypatch.setattr(store_module.json, 'loads', expire_after_decode)
    response = pending_upload(client, row, command)
    assert visited, 'The exact cached result was not decoded.'
    assert response.status_code == 403, response.text
    assert service.people.export() == before


@pytest.mark.parametrize('expired', [False, True])
def test_session_read_or_expiry_respects_the_authority_lock(client, setup, monkeypatch, expired):
    auth = setup[1].state.auth
    sid = next(iter(auth.sessions))
    if expired:
        auth.sessions[sid]['at'] -= 28801
    request = Request({'type':'http','scheme':'http','server':('127.0.0.1',80),
        'client':('127.0.0.1',1),'path':'/api/session','query_string':b'',
        'headers':[(b'cookie', ('function_lab='+client.cookies.get('function_lab')).encode('ascii'))]})
    underlying, owner = auth.lock, get_ident()
    attempted, progress = Event(), Event()
    class ObservedLock:
        def __enter__(self):
            if get_ident() != owner:
                attempted.set()
                progress.set()
            return underlying.__enter__()
        def __exit__(self, *args):
            return underlying.__exit__(*args)
    monkeypatch.setattr(auth, 'lock', ObservedLock())
    def read_session():
        try:
            return ('valid', auth.session(request)['username'])
        except HTTPException as error:
            return ('denied', error.status_code)
        finally:
            progress.set()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with auth.lock:
            future = pool.submit(read_session)
            assert progress.wait(5), 'Session reader neither reached the lock nor completed.'
            assert attempted.is_set(), 'Session read or expiry bypassed an in-progress authority transaction.'
            assert sid in auth.sessions, 'Session was revoked inside another authority critical section.'
        assert future.result(timeout=5) == (('denied',401) if expired else ('valid','admin'))
    assert (sid in auth.sessions) is not expired
