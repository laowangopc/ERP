"""Missing original evidence must not be mistaken for a complete meeting SOP."""
from uuid import uuid4
from copy import deepcopy
from datetime import date
from urllib.parse import quote
import pytest
from fastapi.testclient import TestClient
from app import create_app
from core.mode import data_root
from core.store import encoded
from tests.conftest import PASSWORD
from tests.test_meetings import meeting, command


def post(client, path, body, expected=200):
    response = client.post(path, json=body)
    assert response.status_code == expected, (response.status_code, response.text)
    return response.json()


def put_file(client, row, raw=b'fictional meeting minutes', *, expected=200):
    response = client.post('/api/admin/meetings/' + row['id'] + '/originals', content=raw,
        headers={'Content-Type': 'application/octet-stream', 'X-Command-Key': str(uuid4()),
                 'X-Record-Version': str(row['version']), 'X-File-Name': quote('测试会议原件.txt'),
                 'X-Change-Reason': quote('仅虚构测试，实际文件人工核对')})
    assert response.status_code == expected, (response.status_code, response.text)
    return response.json()


def confirmed(client, row=None):
    row = row or meeting(client, code='TEST-M-' + uuid4().hex[:8])
    row = put_file(client, row)
    ref = row['data']['originals'][-1]
    return post(client, '/api/admin/meetings/' + row['id'] + '/minutes', command(
        row, minutes='测试纪要：逐项跟进', note='逐项对照实际文件', originals=[ref], confirmed=True))


def progressed(client, row):
    base = '/api/admin/meetings/' + row['id']
    row = post(client, base + '/decisions', command(row, title='测试决议跟进', owner='测试负责人',
        due='2026-09-14', acceptance_criteria='逐项核对实际结果', note='本人确认拆分', confirmed=True))
    decision_id = row['data']['decisions'][-1]['id']
    row = post(client, base + '/decisions/' + decision_id + '/progress', command(
        row, update='已取得实际结果材料，等待核对', confirmed=True))
    return row, decision_id


def accepted(client, row=None):
    row, decision_id = progressed(client, row or confirmed(client))
    row = put_file(client, row, b'fictional result evidence ' + uuid4().hex.encode())
    ref = row['data']['originals'][-1]
    path = '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id + '/accept'
    return post(client, path, command(row, result='本人对照结果符合测试标准',
        evidence_reference='实际原件中第一项结果', originals=[ref], confirmed=True)), decision_id


def mutate(store, object_id, change):
    with store.connect() as db:
        row = store.get(object_id, db)
        data = deepcopy(row['data'])
        change(data)
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), object_id))


def test_new_meeting_minutes_require_actual_original_and_do_not_write_on_refusal(setup, client):
    client, app, _ = setup
    row = meeting(client)
    base = "/api/admin/meetings/" + row["id"]
    before = app.state.domains["people_admin"].admin.export()
    response = client.post(base + "/minutes", json=command(
        row, minutes="测试纪要：逐项跟进", note="仅文本不能替代纪要原件", confirmed=True))
    assert response.status_code == 409, response.text
    assert app.state.domains["people_admin"].admin.export() == before
    assert client.get(base).json() == row


def test_actual_minutes_original_and_acceptance_survive_restart(setup, client):
    client, app, root = setup
    row, decision_id = accepted(client)
    minutes = row['data']['minutes']['evidence']
    receipt = row['data']['decisions'][0]['accepted']['evidence']
    assert minutes['professional_approval_verified'] is False
    assert receipt['source_authenticity_verified'] is False
    assert receipt['originals'][0]['id'] != minutes['originals'][0]['id']
    base = '/api/admin/meetings/' + row['id']
    originals = client.get(base + '/originals').json()
    assert len(originals) == 2
    for original in originals:
        downloaded = client.get(base + '/originals/' + original['id'])
        assert downloaded.status_code == 200
        assert downloaded.headers['cache-control'] == 'no-store'
    row = post(client, base + '/archive', command(row, note='逐项文件和结果核对后归档', confirmed=True))
    assert row['data']['status'] == 'archived'
    before = app.state.domains['people_admin'].admin.export()
    put_file(client, row, b'cannot add after archive', expected=409)
    assert app.state.domains['people_admin'].admin.export() == before
    again = TestClient(create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14)),
                       base_url='http://127.0.0.1')
    response = again.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    again.headers['x-csrf-token'] = response.json()['csrf']
    assert again.get(base).json() == row
    assert again.get(base + '/originals').json() == originals
    assert not [item for item in again.get('/api/admin/checks').json() if item['id'] == row['id']]


@pytest.mark.parametrize('refs', ['missing', 'duplicate', 'foreign'])
def test_minutes_refuses_missing_duplicate_or_foreign_originals_without_changes(setup, client, refs):
    client, app, _ = setup
    row = put_file(client, meeting(client))
    own = row['data']['originals'][0]
    selected = [] if refs == 'missing' else [own, own]
    if refs == 'foreign':
        other = put_file(client, meeting(client, code='TEST-OTHER'), b'other meeting original')
        selected = [other['data']['originals'][0]]
    before = app.state.domains['people_admin'].admin.export()
    response = client.post('/api/admin/meetings/' + row['id'] + '/minutes', json=command(
        row, minutes='逐项核对测试纪要', note='不同原件不能冒用', originals=selected, confirmed=True))
    assert response.status_code == 409
    assert app.state.domains['people_admin'].admin.export() == before


@pytest.mark.parametrize('reuse', ['missing', 'same-id', 'same-bytes'])
def test_result_requires_separate_actual_evidence_not_minutes_or_reference_only(setup, client, reuse):
    client, app, _ = setup
    row, decision_id = progressed(client, confirmed(client))
    refs = [] if reuse == 'missing' else [row['data']['originals'][0]]
    if reuse == 'same-bytes':
        row = put_file(client, row)
        refs = [row['data']['originals'][-1]]
    before = app.state.domains['people_admin'].admin.export()
    response = client.post('/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id + '/accept',
        json=command(row, result='仅填编号不能证明结果', evidence_reference='某个文件编号',
                     originals=refs, confirmed=True))
    assert response.status_code == 409
    assert app.state.domains['people_admin'].admin.export() == before


@pytest.mark.parametrize('field', ['content_base64', 'sha256', 'owner_id', 'filename', 'reason'])
def test_changed_confirmed_minutes_original_blocks_acceptance_readonly(setup, client, field):
    client, app, _ = setup
    row, decision_id = progressed(client, confirmed(client))
    row = put_file(client, row, b'fictional actual result')
    store = app.state.domains['people_admin'].admin
    values = {'content_base64': 'eA==', 'sha256': '0' * 64, 'owner_id': str(uuid4()),
              'filename': '另一文件.txt', 'reason': '与当时核对说明不同'}
    mutate(store, row['data']['originals'][0], lambda data: data.update({field: values[field]}))
    before = store.export()
    response = client.post('/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id + '/accept',
        json=command(row, result='结果实际已取得', evidence_reference='结果原件第一项',
                     originals=[row['data']['originals'][-1]], confirmed=True))
    assert response.status_code in (404, 409)
    assert store.export() == before


@pytest.mark.parametrize('target', ['minutes', 'result', 'history', 'unselected'])
def test_archive_checks_current_and_historical_receipts_and_all_originals(setup, client, target):
    client, app, _ = setup
    row, decision_id = accepted(client)
    store = app.state.domains['people_admin'].admin
    if target == 'history':
        def change(data):
            data['decisions'][0]['history'][-1]['result'] = '与当前验收不同的伪造历史'
        mutate(store, row['id'], change)
    else:
        if target == 'unselected':
            row = put_file(client, row, b'fictional supplemental material')
        ref = row['data']['originals'][0 if target == 'minutes' else -1]
        mutate(store, ref, lambda data: data.update(sha256='f' * 64))
    before = store.export()
    response = client.post('/api/admin/meetings/' + row['id'] + '/archive',
        json=command(row, note='任何坏原件都不能被静默忽略', confirmed=True))
    assert response.status_code == 409
    assert store.export() == before


def test_reopen_retains_first_acceptance_original_and_requires_new_result(setup, client):
    client, app, _ = setup
    row, decision_id = accepted(client)
    base = '/api/admin/meetings/' + row['id']
    decision_path = base + '/decisions/' + decision_id
    old_receipt = deepcopy(row['data']['decisions'][0]['accepted'])
    row = post(client, base + '/archive', command(row, note='首轮核对归档', confirmed=True))
    row = post(client, decision_path + '/reopen', command(row, reason='实际结果补充核对', confirmed=True))
    assert row['data']['decisions'][0]['accepted'] is None
    assert old_receipt in row['data']['decisions'][0]['history']
    row = post(client, decision_path + '/progress', command(row, update='已取得第二轮材料', confirmed=True))
    row = put_file(client, row, b'fictional second-round result evidence')
    row = post(client, decision_path + '/accept', command(row, result='第二轮逐项核对',
        evidence_reference='第二轮文件结果', originals=[row['data']['originals'][-1]], confirmed=True))
    assert old_receipt in row['data']['decisions'][0]['history']
    current = row['data']['decisions'][0]['accepted']
    assert current['evidence']['originals'][0]['id'] != old_receipt['evidence']['originals'][0]['id']
    row = post(client, base + '/archive', command(row, note='保留两轮实际依据', confirmed=True))
    assert len(row['data']['originals']) == 3


def test_old_receipt_corruption_cannot_hide_behind_new_acceptance(setup, client):
    client, app, _ = setup
    row, decision_id = accepted(client)
    base = '/api/admin/meetings/' + row['id']
    path = base + '/decisions/' + decision_id
    old_ref = row['data']['originals'][-1]
    row = post(client, path + '/reopen', command(row, reason='测试第二轮核对', confirmed=True))
    row = post(client, path + '/progress', command(row, update='本轮实际材料重新核对', confirmed=True))
    row = put_file(client, row, b'fictional newer result')
    row = post(client, path + '/accept', command(row, result='第二轮结果确认',
        evidence_reference='第二轮原件', originals=[row['data']['originals'][-1]], confirmed=True))
    store = app.state.domains['people_admin'].admin
    mutate(store, old_ref, lambda data: data.update(content_base64='eA=='))
    before = store.export()
    post(client, base + '/archive', command(row, note='旧历史仍需核对', confirmed=True), expected=409)
    assert store.export() == before


def test_legacy_meeting_is_not_silently_upgraded_or_given_evidence_claim(setup, client):
    client, app, _ = setup
    store = app.state.domains['people_admin'].admin
    row = store.create('meeting', {'meeting_schema': 1, 'code': 'TEST-LEGACY-M',
        'title': '测试旧版会议', 'held_on': '2026-09-14', 'chair': '测试负责人',
        'agenda': '保留旧业务口径', 'status': 'draft', 'minutes': None, 'decisions': [],
        'history': [{'action': 'created', 'actor': 'admin', 'at': '2026-09-14T00:00:00+00:00'}]}, str(uuid4()))
    base = '/api/admin/meetings/' + row['id']
    before = store.export()
    put_file(client, row, expected=409)
    assert store.export() == before
    row = post(client, base + '/minutes', command(row, minutes='旧版仍只登记文本',
        note='不是新版原件核对', confirmed=True))
    assert 'meeting_evidence_schema' not in row['data']
    assert 'evidence' not in row['data']['minutes']
    assert client.get(base + '/originals').status_code == 409


def test_authenticated_original_read_and_stale_version_guards(setup, client):
    client, app, _ = setup
    stale = meeting(client)
    row = put_file(client, stale)
    base = '/api/admin/meetings/' + row['id']
    store = app.state.domains['people_admin'].admin
    before = store.export()
    post(client, base + '/minutes', command(stale, minutes='不能从旧页面确认', note='版本守卫保留',
        originals=row['data']['originals'], confirmed=True), expected=409)
    assert store.export() == before
    anonymous = TestClient(app, base_url='http://127.0.0.1')
    assert anonymous.get(base + '/originals').status_code == 401
    assert anonymous.get(base + '/originals/' + row['data']['originals'][0]).status_code == 401
    assert store.export() == before


def test_new_record_cannot_turn_off_evidence_requirement_via_input(client):
    response = client.post('/api/admin/meetings', json={'key': str(uuid4()), 'code': 'TEST-NO-EVIDENCE',
        'title': '测试不能跳过文件核对', 'held_on': '2026-09-14', 'chair': '测试负责人',
        'agenda': '新实例不能客户端取消守卫', 'synthetic': True, 'meeting_evidence_schema': 0})
    assert response.status_code == 422


def test_fictional_production_evidence_uses_only_production_store(tmp_path):
    root = data_root(tmp_path / 'real', 'production', initialize=True)
    client = TestClient(create_app(root, password=PASSWORD, mode='production',
                                   today=lambda: date(2026, 9, 14)), base_url='http://127.0.0.1')
    response = client.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    client.headers['x-csrf-token'] = response.json()['csrf']
    row = confirmed(client, meeting(client, code='M-EVIDENCE-01', synthetic=False))
    assert row['data']['meeting_evidence_schema'] == 1
    assert (root / 'admin' / 'records.sqlite3').is_file()
    assert not (root / 'admin' / 'test.sqlite3').exists()


def test_reopened_decision_requires_current_round_progress_not_previous_progress(setup, client):
    client, app, _ = setup
    row, decision_id = accepted(client)
    path = '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id
    row = post(client, path + '/reopen', command(row, reason='本轮结果待重新核对', confirmed=True))
    row = put_file(client, row, b'fictional second-round result')
    before = app.state.domains['people_admin'].admin.export()
    post(client, path + '/accept', command(row, result='不能借旧进度完成新一轮',
        evidence_reference='第二轮结果凭据', originals=[row['data']['originals'][-1]], confirmed=True), expected=409)
    assert app.state.domains['people_admin'].admin.export() == before


def test_reopened_decision_requires_new_actual_result_not_previous_result(setup, client):
    client, app, _ = setup
    row, decision_id = accepted(client)
    old_ref = row['data']['originals'][-1]
    path = '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id
    row = post(client, path + '/reopen', command(row, reason='本轮结果待重新核对', confirmed=True))
    row = post(client, path + '/progress', command(row, update='本轮重新核对中', confirmed=True))
    before = app.state.domains['people_admin'].admin.export()
    post(client, path + '/accept', command(row, result='不能只借上轮文件完成新一轮',
        evidence_reference='上轮结果原件', originals=[old_ref], confirmed=True), expected=409)
    assert app.state.domains['people_admin'].admin.export() == before

