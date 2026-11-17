"""Recovery, production-store and retry checks remain wholly synthetic."""
from datetime import date
from hashlib import sha256
from io import BytesIO
from urllib.parse import quote
from uuid import uuid4
from zipfile import ZipFile
import json

import pytest
from fastapi.testclient import TestClient

from app import create_app
from core.mode import data_root
from core.store import Store
from tests.conftest import PASSWORD
from tests.test_meetings import command, meeting
from tests.test_meeting_evidence import post, accepted, confirmed
from tests.test_meeting_material_archive import closed_revised, download
from core.meeting_archive_verify import verify


def login(app):
    client = TestClient(app, base_url='http://127.0.0.1')
    response = client.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    assert response.status_code == 200
    client.headers['x-csrf-token'] = response.json()['csrf']
    return client


def original_bytes(raw):
    with ZipFile(BytesIO(raw)) as package:
        manifest = json.loads(package.read('manifest.json'))
        return {name: package.read(name) for name, meta in manifest['files'].items()
                if meta['role'] == 'meeting-original'}


def test_whole_admin_export_empty_store_restore_preserves_meeting_versions_and_raw_materials(setup, client, tmp_path):
    client, app, _ = setup
    row, _ = closed_revised(client)
    post(client, '/api/reminders/admin/refresh', {})
    raw = download(client, row).content
    envelope = app.state.domains['people_admin'].admin.export()
    target = data_root(tmp_path / 'restored', 'synthetic-only', initialize=True)
    restored = Store(target / 'admin', 'admin')
    restored.restore_empty(envelope)
    assert restored.export() == envelope
    with pytest.raises(ValueError, match='empty'):
        restored.restore_empty(envelope)
    again = login(create_app(target, password=PASSWORD, today=lambda: date(2026, 9, 14)))
    assert again.get('/api/admin/meetings/' + row['id']).json() == row
    reread = download(again, row).content
    assert verify(BytesIO(reread))['minutes_revisions'] == 2
    assert original_bytes(reread) == original_bytes(raw)
    assert restored.export() == envelope


def test_fictional_production_material_archive_never_uses_synthetic_database(tmp_path):
    target = data_root(tmp_path / 'production', 'production', initialize=True)
    client = login(create_app(target, password=PASSWORD, mode='production', today=lambda: date(2026, 9, 14)))
    row, _ = accepted(client, confirmed(client, meeting(client, code='MATERIAL-PRODUCTION-01', synthetic=False)))
    row = post(client, '/api/admin/meetings/' + row['id'] + '/archive',
               command(row, note='仅虚构生产模式资料，非真实会议', confirmed=True))
    raw = download(client, row).content
    assert verify(BytesIO(raw))['result'] == 'PASS'
    with ZipFile(BytesIO(raw)) as package:
        assert json.loads(package.read('manifest.json'))['mode'] == 'production'
    assert (target / 'admin' / 'records.sqlite3').is_file()
    assert not (target / 'admin' / 'test.sqlite3').exists()


def test_original_upload_retry_is_idempotent_and_same_key_cannot_swap_bytes(setup, client):
    client, app, _ = setup
    row = meeting(client)
    path = '/api/admin/meetings/' + row['id'] + '/originals'
    headers = {'Content-Type': 'application/octet-stream', 'X-Command-Key': str(uuid4()),
        'X-Record-Version': str(row['version']), 'X-File-Name': quote('虚构纪要原件.txt'),
        'X-Change-Reason': quote('仅虚构测试原件重试')}
    raw = b'fictional actual minutes idempotency'
    first = client.post(path, content=raw, headers=headers)
    assert first.status_code == 200
    before = app.state.domains['people_admin'].admin.export()
    again = client.post(path, content=raw, headers=headers)
    assert again.status_code == 200 and again.json() == first.json()
    changed = client.post(path, content=b'different actual material', headers=headers)
    assert changed.status_code == 409
    assert app.state.domains['people_admin'].admin.export() == before
    ref = first.json()['data']['originals'][0]
    assert sha256(client.get(path + '/' + ref).content).hexdigest() == sha256(raw).hexdigest()


def test_archive_capacity_refusal_does_not_change_record_or_event_state(setup, client, monkeypatch):
    import core.archive_bundle as bounded
    client, app, _ = setup
    row, _ = closed_revised(client)
    before = app.state.domains['people_admin'].admin.export()
    monkeypatch.setattr(bounded, 'MAX_ARCHIVE_BYTES', 1)
    download(client, row, expected=409)
    assert app.state.domains['people_admin'].admin.export() == before

