"""A meeting SOP package keeps the workflow and bounded native source history."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from core.archive_verify import verify
from core.meeting_archive_verify import verify as verify_meeting
from tests.test_flows import cmd, post
from tests.test_meeting_evidence import mutate
from tests.test_meeting_material_archive import closed, closed_revised
from tests.test_meeting_linked_workflow import BASE, STEPS, completed, observe, finish, reload


def download(client, row, expected=200):
    response = client.get(BASE + '/cases/' + row['id'] + '/archive')
    assert response.status_code == expected, response.text if response.status_code != 200 else ''
    return response


def test_material_package_contains_workflow_and_exact_current_native_meeting(setup, client, tmp_path):
    native, _ = closed_revised(client)
    native, row = completed(client, native)
    before = {name: engine.store.export() for name, engine in setup[1].state.workflows.items()}
    native_before = setup[1].state.domains['people_admin'].admin.export()
    response = download(client, row)
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-content-sha256'] == sha256(response.content).hexdigest()
    path = tmp_path / 'meeting-workflow.zip'; path.write_bytes(response.content)
    assert verify(path)['result'] == 'PASS'
    with ZipFile(BytesIO(response.content)) as bundle:
        manifest = json.loads(bundle.read('manifest.json'))
        assert manifest['scope'] == 'linked-meeting-and-previous-source-evidence'
        assert manifest['business']['id'] == native['id']
        assert manifest['professional_approval_verified'] is False
        assert manifest['source_authenticity_verified'] is False
        exported = json.loads(bundle.read('workflow/record.json'))
        assert exported['payload']['case']['business_check']['closed_current']
        nested = bundle.read('meeting/' + native['id'] + '/materials.zip')
        assert verify_meeting(BytesIO(nested))['result'] == 'PASS'
        with ZipFile(BytesIO(nested)) as meeting_zip:
            record = json.loads(meeting_zip.read('meeting/record.json'))
            assert record == native
            assert len(record['data']['minutes_history']) == 2
        assert 'Verify-Meeting.py' in bundle.namelist()
        assert not any(name.startswith(('people/', 'legal/', 'finance/')) for name in bundle.namelist())
    assert before == {name: engine.store.export() for name, engine in setup[1].state.workflows.items()}
    assert setup[1].state.domains['people_admin'].admin.export() == native_before


def test_rebound_package_retains_old_source_raw_and_old_observation_receipts(client, tmp_path):
    first, row = completed(client)
    second, _ = closed(client)
    row = post(client, BASE + '/cases/' + row['id'] + '/action', cmd(row,
        action='reopen', confirmed=True, note='改选另一次实际会议，保留旧记录'))
    row = post(client, BASE + '/cases/' + row['id'] + '/binding', cmd(row,
        subject_id=second['id'], reason='本人选择第二次会议核对', confirmed=True))
    for step in STEPS:
        row = observe(client, row, step)
    row = finish(client, row)
    response = download(client, row)
    path = tmp_path / 'rebound-meeting-workflow.zip'; path.write_bytes(response.content)
    assert verify(path)['result'] == 'PASS'
    with ZipFile(BytesIO(response.content)) as bundle:
        old = json.loads(bundle.read('previous-meeting/' + first['id'] + '/record.json'))
        assert old == first
        for ref in first['data']['originals']:
            assert any(ref in name and name.startswith('previous-meeting/') for name in bundle.namelist())
        workflow = json.loads(bundle.read('workflow/record.json'))['payload']['case']['data']
        assert workflow['steps']['minutes']['history'][0]['result']['business']['id'] == first['id']


def test_changed_or_unclosed_source_refuses_download_without_overwriting_receipts(setup, client):
    native, row = completed(client)
    identifier = native['data']['decisions'][0]['id']
    post(client, '/api/admin/meetings/' + native['id'] + '/decisions/' + identifier + '/reopen',
        cmd(native, reason='发现结果需重新核对', confirmed=True))
    store = setup[1].state.workflows['admin'].store
    before = store.export()
    download(client, row, 409)
    assert store.export() == before
    assert reload(client, row)['data'] == row['data']


@pytest.mark.parametrize('missing', ['current_original', 'previous_original', 'previous_record'])
def test_package_refuses_missing_current_or_previous_source(setup, client, missing):
    first, row = completed(client)
    second, _ = closed(client)
    row = post(client, BASE + '/cases/' + row['id'] + '/action', cmd(row,
        action='reopen', confirmed=True, note='保留第一会议并重新核对第二会议'))
    row = post(client, BASE + '/cases/' + row['id'] + '/binding', cmd(row,
        subject_id=second['id'], reason='本人改选另一会议', confirmed=True))
    for step in STEPS:
        row = observe(client, row, step)
    row = finish(client, row)
    identifier = (first['id'] if missing == 'previous_record' else
                  (first if missing == 'previous_original' else second)['data']['originals'][0])
    with setup[1].state.domains['people_admin'].admin.connect() as db:
        db.execute('DELETE FROM records WHERE id=?', (identifier,))
    download(client, row, 409)


def test_tampered_observation_snapshot_does_not_create_a_valid_closed_package(setup, client):
    native, row = completed(client)
    store = setup[1].state.workflows['admin'].store
    mutate(store, row['id'], lambda data: data['steps']['minutes']['result']['business']['snapshot']
           ['minutes'].update(text='与原纪要不同的伪造快照'))
    changed = reload(client, row)
    assert 'minutes' in changed['business_check']['stale_steps']
    assert not changed['business_check']['closed_current']
    download(client, row, 409)


@pytest.mark.parametrize('change', ['missing_nested', 'wrong_code', 'wrong_kind',
                                  'wrong_receipt', 'wrong_snapshot', 'missing_stage'])
def test_outer_verifier_refuses_rehashed_inconsistent_meeting_packages(client, tmp_path, change):
    _, row = completed(client)
    with ZipFile(BytesIO(download(client, row).content)) as package:
        files = {name: package.read(name) for name in package.namelist()}
    manifest = json.loads(files.pop('manifest.json'))
    envelope = json.loads(files['workflow/record.json'])
    case = envelope['payload']['case']
    if change == 'missing_nested':
        files.pop('meeting/' + case['data']['binding']['id'] + '/materials.zip')
    elif change == 'wrong_code':
        case['data']['definition']['code'] = 'B-14-LINKED'
    elif change == 'wrong_kind':
        case['data']['binding']['kind'] = 'document_archive'
        manifest['business']['workflow_binding'] = deepcopy(case['data']['binding'])
    elif change == 'wrong_receipt':
        case['data']['steps']['minutes']['result']['business']['observational'] = False
    elif change == 'wrong_snapshot':
        case['business_check']['stages']['minutes']['snapshot']['minutes']['text'] = '伪造纪要'
    else:
        case['data']['steps'].pop('acceptance')
    envelope['sha256'] = sha256(json.dumps(envelope['payload'], ensure_ascii=False, sort_keys=True,
                                        separators=(',', ':')).encode('utf-8')).hexdigest()
    files['workflow/record.json'] = json.dumps(envelope, ensure_ascii=False).encode('utf-8')
    manifest['files'] = {name: {**manifest['files'][name], 'size': len(raw),
                               'sha256': sha256(raw).hexdigest()} for name, raw in files.items()}
    path = tmp_path / (change + '.zip')
    with ZipFile(path, 'w') as package:
        for name, raw in files.items():
            package.writestr(name, raw)
        package.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False).encode('utf-8'))
    with pytest.raises(ValueError):
        verify(path)
