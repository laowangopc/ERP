"""Original uploads preserve advertised size, auth, ownership and idempotency limits."""
import asyncio
from datetime import date
from urllib.parse import quote
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import BodyLimit, create_app
from tests.conftest import PASSWORD


def key():
    return str(uuid4())


@pytest.fixture(scope='module')
def environment(tmp_path_factory):
    root = tmp_path_factory.mktemp('upload-limit-contract')
    (root / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14))
    client = TestClient(app, base_url='http://127.0.0.1')
    response = client.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    assert response.status_code == 200
    client.headers['x-csrf-token'] = response.json()['csrf']
    yield client, app
    client.close()


def record(client, kind):
    identity = 'TEST-SIZE-' + uuid4().hex[:10]
    if kind == 'meetings':
        body = {'key': key(), 'code': identity, 'title': '虚构会议容量测试',
                'held_on': '2026-09-14', 'chair': '虚构负责人',
                'agenda': '只测试本地原件容量', 'synthetic': True}
    else:
        body = {'key': key(), 'code': identity, 'category': 'service',
            'title': '虚构续期容量测试', 'provider': '虚构服务方', 'owner': '虚构负责人',
            'valid_from': '2025-10-01', 'valid_until': '2026-09-30', 'lead_days': 30,
            'fee': '1.00', 'note': '只测试本地原件容量', 'synthetic': True}
    response = client.post('/api/admin/' + kind, json=body)
    assert response.status_code == 200
    row = response.json()
    if kind == 'renewals':
        response = client.post('/api/admin/renewals/' + row['id'] + '/start', json={
            'key': key(), 'version': row['version'], 'note': '开始虚构容量测试', 'confirmed': True})
        assert response.status_code == 200
        row = response.json()
    return row


@pytest.mark.parametrize('kind', ['meetings', 'renewals'])
@pytest.mark.parametrize('size', [512 * 1024, 512 * 1024 + 1, 2 * 1024 * 1024,
                                 8 * 1024 * 1024, 8 * 1024 * 1024 + 1])
def test_original_accepts_promised_limit_and_rejects_oversized_without_write(environment, kind, size):
    client, app = environment
    row = record(client, kind)
    store = app.state.domains['people_admin'].admin
    before = store.export()
    raw = b'A' * size
    headers = {'content-type': 'application/octet-stream', 'x-command-key': key(),
               'x-record-version': str(row['version']), 'x-file-name': quote('虚构容量原件.txt'),
               'x-change-reason': quote('仅虚构文件验证，不调用模型')}
    path = '/api/admin/' + kind + '/' + row['id'] + '/originals'
    response = client.post(path, content=raw, headers=headers)
    assert response.status_code == (200 if size <= 8 * 1024 * 1024 else 413), response.text
    if size > 8 * 1024 * 1024:
        assert store.export() == before
        assert client.post(path, content=raw, headers=headers).status_code == 413
        assert store.export() == before
        return
    saved = response.json()
    assert saved['version'] == row['version'] + 1
    assert client.post(path, content=raw, headers=headers).json() == saved
    after_retry = store.export()
    assert len(after_retry['payload']['commands']) == len(before['payload']['commands']) + 1
    original_id = saved['data']['originals'][-1]
    downloaded = client.get(path + '/' + original_id)
    assert downloaded.status_code == 200 and downloaded.content == raw


@pytest.mark.parametrize('path,method', [
    ('/api/admin/meetings/abc/originals', 'GET'),
    ('/api/admin/renewals/abc/originals', 'PUT'),
    ('/api/admin/meetings/abc/originals/extra', 'POST'),
    ('/api/admin/renewals/abc/originals/extra', 'POST'),
    ('/api/admin/unknown/abc/originals', 'POST'),
    ('/api/legal/intake', 'POST'),
])
def test_unrelated_requests_keep_default_cap(path, method):
    reached = False
    statuses = []

    async def inner(scope, receive, send):
        nonlocal reached
        reached = True

    async def receive():
        return {'type': 'http.request', 'body': b'A' * (512 * 1024 + 1), 'more_body': False}

    async def send(message):
        if message['type'] == 'http.response.start':
            statuses.append(message['status'])

    asyncio.run(BodyLimit(inner)({'type': 'http', 'path': path, 'method': method,
                                 'headers': [], 'http_version': '1.1'}, receive, send))
    assert not reached and statuses == [413]


@pytest.mark.parametrize('kind', ['meetings', 'renewals'])
@pytest.mark.parametrize('fault,expected', [('no_login', 401), ('csrf_missing', 403),
    ('csrf_wrong', 403), ('origin', 403), ('content_type', 415), ('bad_file', 422),
    ('wrong_kind', 404), ('stale_version', 409)])
def test_large_file_does_not_bypass_existing_guards(environment, kind, fault, expected):
    client, app = environment
    row = record(client, kind)
    store = app.state.domains['people_admin'].admin
    before = store.export()
    filename = '虚构容量原件.png' if fault == 'bad_file' else '虚构容量原件.txt'
    headers = {'content-type': 'application/octet-stream', 'x-command-key': key(),
        'x-record-version': str(row['version']), 'x-file-name': quote(filename),
        'x-change-reason': quote('仅虚构文件验证，不调用模型')}
    endpoint_kind = kind
    if fault == 'origin':
        headers['origin'] = 'https://invalid.example'
    elif fault == 'content_type':
        headers['content-type'] = 'text/plain'
    elif fault == 'wrong_kind':
        endpoint_kind = 'renewals' if kind == 'meetings' else 'meetings'
    elif fault == 'stale_version':
        headers['x-record-version'] = str(row['version'] + 1)
    token = client.headers.get('x-csrf-token')
    temporary = None
    selected = client
    if fault == 'no_login':
        temporary = TestClient(app, base_url='http://127.0.0.1')
        selected = temporary
    elif fault == 'csrf_missing':
        del client.headers['x-csrf-token']
    elif fault == 'csrf_wrong':
        client.headers['x-csrf-token'] = 'invalid-csrf'
    try:
        response = selected.post('/api/admin/' + endpoint_kind + '/' + row['id'] + '/originals',
                                 content=b'A' * (512 * 1024 + 1), headers=headers)
        assert response.status_code == expected, response.text
        assert store.export() == before
    finally:
        if temporary:
            temporary.close()
        client.headers['x-csrf-token'] = token


@pytest.mark.parametrize('kind', ['meetings', 'renewals'])
@pytest.mark.parametrize('extra,expected', [(0, 204), (1, 413)])
def test_chunked_request_counts_total_not_largest_chunk(kind, extra, expected):
    remaining = [b'A' * (4 * 1024 * 1024), b'B' * (4 * 1024 * 1024 + extra)]
    statuses = []
    entered = []

    async def receive():
        value = remaining.pop(0)
        return {'type': 'http.request', 'body': value, 'more_body': bool(remaining)}

    async def send(message):
        if message['type'] == 'http.response.start':
            statuses.append(message['status'])

    async def inner(scope, receive, send):
        count = 0
        while True:
            message = await receive()
            count += len(message['body'])
            if not message.get('more_body', False):
                break
        entered.append(count)
        await send({'type': 'http.response.start', 'status': 204, 'headers': []})
        await send({'type': 'http.response.body', 'body': b''})

    asyncio.run(BodyLimit(inner)({'type': 'http', 'method': 'POST',
        'path': '/api/admin/' + kind + '/owned-record/originals', 'headers': [],
        'http_version': '1.1'}, receive, send))
    assert statuses == [expected]
    assert entered == ([8 * 1024 * 1024] if not extra else [])
