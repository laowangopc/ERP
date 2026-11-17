"""D-only ZIP checks cannot be bypassed by recalculating file hashes."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo

import pytest
from fastapi.testclient import TestClient

from core.store import encoded
from tests.test_meetings import command, meeting
from tests.test_meeting_evidence import post, put_file, confirmed, progressed, accepted, mutate
from tests.test_meeting_minutes_revision import revise
from core.meeting_archive import archive_meeting
from core import meeting_archive_verify as checker


def closed(client):
    row, decision_id = accepted(client)
    row = post(client, '/api/admin/meetings/' + row['id'] + '/archive',
               command(row, note='仅虚构测试，逐项原件与结果归档', confirmed=True))
    return row, decision_id


def closed_revised(client):
    row, decision_id = accepted(client)
    post(client, '/api/reminders/admin/refresh', {})
    old_receipt = deepcopy(row['data']['decisions'][0]['accepted'])
    path = '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id
    row = post(client, path + '/reopen', command(row, reason='纪要更正需本人明确重新打开', confirmed=True))
    row = put_file(client, row, b'fictional actual revised minutes')
    row = revise(client, row)
    row = post(client, path + '/progress', command(row, update='本轮按第二版纪要重新核对', confirmed=True))
    row = put_file(client, row, b'fictional actual revised outcome')
    row = post(client, path + '/accept', command(row, result='本轮结果与第二版纪要一致',
        evidence_reference='本轮实际原件', originals=[row['data']['originals'][-1]], confirmed=True))
    row = post(client, '/api/admin/meetings/' + row['id'] + '/archive',
        command(row, note='两版纪要和各轮结果均归档', confirmed=True))
    assert old_receipt in row['data']['decisions'][0]['history']
    return row, decision_id


def download(client, row, expected=200):
    response = client.get('/api/admin/meetings/' + row['id'] + '/archive.zip')
    assert response.status_code == expected, (response.status_code, response.text if response.status_code != 200 else '')
    return response


def rewrite(raw, operation):
    with ZipFile(BytesIO(raw)) as package:
        files = {name: package.read(name) for name in package.namelist() if name != 'manifest.json'}
        manifest = json.loads(package.read('manifest.json'))
    operation(files, manifest)
    for path, content in files.items():
        if path in manifest['files']:
            manifest['files'][path].update(size=len(content), sha256=sha256(content).hexdigest())
    target = BytesIO()
    with ZipFile(target, 'w', compression=ZIP_DEFLATED) as package:
        for path, content in files.items():
            package.writestr(path, content)
        package.writestr('manifest.json', encoded(manifest))
    return target.getvalue()


def change_json(files, path, operation):
    value = json.loads(files[path]); operation(value)
    files[path] = encoded(value).encode('utf-8')


def test_closed_meeting_material_zip_readonly_and_trusted_standalone_check(setup, client, tmp_path):
    client, app, _ = setup
    row, _ = closed(client)
    store = app.state.domains['people_admin'].admin
    before = store.export()
    response = download(client, row)
    assert response.headers['content-type'] == 'application/zip'
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-content-type-options'] == 'nosniff'
    result = checker.verify(BytesIO(response.content))
    assert result['result'] == 'PASS' and result['meeting_id'] == row['id']
    assert result['minutes_revisions'] == 1 and result['originals'] == 2
    assert result['professional_approval_verified'] is False and result['source_authenticity_verified'] is False
    assert store.export() == before
    path = tmp_path / 'fictional-meeting-materials.zip'
    path.write_bytes(response.content)
    digest = sha256(response.content).hexdigest()
    process = subprocess.run([sys.executable, '-I', str(Path(checker.__file__)), str(path)],
        capture_output=True, text=True, encoding='utf-8', timeout=10)
    assert process.returncode == 0, process.stdout + process.stderr
    assert json.loads(process.stdout)['result'] == 'PASS'
    assert sha256(path.read_bytes()).hexdigest() == digest


def test_revised_minutes_all_previous_outcomes_and_cached_reminders_retained(setup, client):
    client, app, _ = setup
    first = confirmed(client)
    other = confirmed(client, meeting(client, code='TEST-OTHER-ARCHIVE'))
    post(client, '/api/reminders/admin/refresh', {})
    row, _ = closed_revised(client)
    post(client, '/api/reminders/admin/refresh', {})
    before = app.state.domains['people_admin'].admin.export()
    response = download(client, row)
    result = checker.verify(BytesIO(response.content))
    assert result['minutes_revisions'] == 2 and result['originals'] == 4
    with ZipFile(BytesIO(response.content)) as package:
        assert json.loads(package.read('meeting/record.json')) == row
        reminders = json.loads(package.read('meeting/reminders.json'))
        assert reminders['may_need_refresh'] is True
        assert reminders['records'] and all(item['data']['case_id'] == row['id'] for item in reminders['records'])
        audit = json.loads(package.read('meeting/audit.json'))
        assert first['id'] not in audit['objects'] and other['id'] not in audit['objects']
        assert audit['scope'] == 'selected-object-events-not-complete-global-chain'
    assert app.state.domains['people_admin'].admin.export() == before


@pytest.mark.parametrize('state', ['draft', 'confirmed', 'accepted', 'reopened'])
def test_nonarchived_or_reopened_cannot_download_material_zip_readonly(setup, client, state):
    client, app, _ = setup
    row = meeting(client) if state == 'draft' else confirmed(client)
    if state in {'accepted', 'reopened'}:
        row, decision_id = accepted(client, row)
        if state == 'reopened':
            row = post(client, '/api/admin/meetings/' + row['id'] + '/archive',
                       command(row, note='首轮实际归档', confirmed=True))
            row = post(client, '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id + '/reopen',
                       command(row, reason='需补充实际结果重新核对', confirmed=True))
    before = app.state.domains['people_admin'].admin.export()
    download(client, row, expected=409)
    assert app.state.domains['people_admin'].admin.export() == before


@pytest.mark.parametrize('target', ['minute-raw', 'old-outcome', 'unused', 'history', 'context'])
def test_source_damage_after_archive_cannot_be_ignored_by_download(setup, client, target):
    client, app, _ = setup
    row, _ = closed_revised(client)
    store = app.state.domains['people_admin'].admin
    if target in {'minute-raw', 'old-outcome'}:
        ref = row['data']['originals'][0 if target == 'minute-raw' else 1]
        mutate(store, ref, lambda data: data.update(content_base64='eA=='))
    elif target == 'unused':
        # A separately retained attachment is not allowed to disappear from the check.
        ref = row['data']['originals'][-1]
        mutate(store, ref, lambda data: data.update(reason='静默替换了上传说明'))
    elif target == 'history':
        mutate(store, row['id'], lambda data: data['minutes_history'][0].update(text='静默覆盖旧纪要'))
    else:
        def change(data):
            data['decisions'][0]['accepted']['minutes_revision'] = 1
            data['decisions'][0]['history'][-1]['minutes_revision'] = 1
        mutate(store, row['id'], change)
    before = store.export()
    download(client, row, expected=409)
    assert store.export() == before


@pytest.mark.parametrize('target', ['owner', 'metadata', 'original-coverage', 'old-text', 'current-minutes',
    'old-receipt', 'current-context', 'old-progress', 'round', 'archive-stamp', 'reminder-owner',
    'audit-digest', 'audit-coverage', 'source-version', 'false-approval', 'extra-file'])
def test_recomputed_file_digests_do_not_bypass_relationship_verifier(setup, client, target):
    client, _, _ = setup
    row, _ = closed_revised(client)
    post(client, '/api/reminders/admin/refresh', {})
    raw = download(client, row).content
    def operation(files, manifest):
        def meeting_change(saved):
            data = saved['data']; decision = data['decisions'][0]
            if target == 'old-text':
                data['minutes_history'][0]['text'] = '静默覆盖过去内容'
            elif target == 'current-minutes':
                data['minutes']['text'] = '当前版与最后历史版不同'
            elif target == 'old-receipt':
                next(item for item in decision['history'] if item['action'] == 'decision-accepted')['evidence']['fingerprint'] = '0' * 64
            elif target == 'current-context':
                decision['accepted']['minutes_revision'] = 1
                decision['history'][-1]['minutes_revision'] = 1
            elif target == 'old-progress':
                decision['progress'][-1]['minutes_revision'] = 1
            elif target == 'round':
                decision['evidence_round'] += 1
            elif target == 'archive-stamp':
                data['archive']['note'] = '不同于最后历史'
        if target == 'owner':
            change_json(files, 'meeting/originals.json', lambda value: value.update(owner_id=str(uuid4())))
        elif target == 'metadata':
            change_json(files, 'meeting/originals.json', lambda value: value['originals'][0]['metadata'].update(reason='不同上传依据'))
        elif target == 'original-coverage':
            change_json(files, 'meeting/originals.json', lambda value: value['originals'].pop())
        elif target == 'reminder-owner':
            change_json(files, 'meeting/reminders.json', lambda value: value['records'][0]['data'].update(case_id=str(uuid4())))
        elif target in {'audit-digest', 'audit-coverage'}:
            def audit_change(value):
                if target == 'audit-digest':
                    value['events'][0]['digest'] = '0' * 64
                else:
                    value['events'].pop()
            change_json(files, 'meeting/audit.json', audit_change)
        elif target == 'source-version':
            manifest['sources'][0]['version'] += 1
        elif target == 'false-approval':
            manifest['professional_approval_verified'] = True
        elif target == 'extra-file':
            files['unrelated.txt'] = b'not meeting evidence'
            manifest['files']['unrelated.txt'] = {'role': 'instructions'}
        else:
            change_json(files, 'meeting/record.json', meeting_change)
    changed = rewrite(raw, operation)
    with pytest.raises(ValueError):
        checker.verify(BytesIO(changed))


@pytest.mark.parametrize('name', ['../escape.txt', '/absolute.txt', 'C:/drive.txt', 'a\\b.txt', 'a//b.txt'])
def test_checker_rejects_unsafe_archive_paths_without_extracting(setup, client, name):
    row, _ = closed(setup[0]); raw = download(setup[0], row).content
    def change(files, manifest):
        files[name] = b'unsafe file'; manifest['files'][name] = {'role': 'instructions'}
    with pytest.raises(ValueError):
        checker.verify(BytesIO(rewrite(raw, change)))


def test_checker_rejects_duplicate_casefold_paths_and_symlinks(setup, client):
    row, _ = closed(setup[0]); raw = download(setup[0], row).content
    duplicate = BytesIO(raw)
    with ZipFile(duplicate, 'a', compression=ZIP_DEFLATED) as package:
        package.writestr('README.MD', b'case collision')
    with pytest.raises(ValueError):
        checker.verify(BytesIO(duplicate.getvalue()))
    linked = BytesIO(raw)
    with ZipFile(linked, 'a', compression=ZIP_DEFLATED) as package:
        info = ZipInfo('linked.txt'); info.create_system = 3; info.external_attr = 0o120777 << 16
        package.writestr(info, b'outside target')
    with pytest.raises(ValueError):
        checker.verify(BytesIO(linked.getvalue()))


def test_archive_authentication_and_legacy_text_scope(setup, client):
    client, app, _ = setup
    row, _ = closed(client)
    anonymous = TestClient(app, base_url='http://127.0.0.1')
    assert anonymous.get('/api/admin/meetings/' + row['id'] + '/archive.zip').status_code == 401
    store = app.state.domains['people_admin'].admin
    legacy = deepcopy(row['data']); legacy.pop('meeting_evidence_schema'); legacy['code'] = 'TEST-OLD-ZIP'
    old = store.create('meeting', legacy, str(uuid4()))
    before = store.export()
    download(client, old, expected=409)
    assert store.export() == before


def test_original_old_minutes_cannot_be_substituted_as_new_decision_result(setup, client):
    client, app, _ = setup
    row = confirmed(client)
    old_ref = row['data']['originals'][0]
    row = put_file(client, row, b'fictional second minutes before new decision')
    row = revise(client, row)
    row, decision_id = progressed(client, row)
    before = app.state.domains['people_admin'].admin.export()
    post(client, '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id + '/accept',
        command(row, result='旧纪要不能当作新任务结果', evidence_reference='旧纪要编号',
                originals=[old_ref], confirmed=True), expected=409)
    assert app.state.domains['people_admin'].admin.export() == before


@pytest.mark.parametrize('target', ['progress-copy', 'progress-history', 'old-round', 'missing-reopen'])
def test_live_archive_rejects_inconsistent_round_history_before_state_change(setup, client, target):
    client, app, _ = setup
    row, decision_id = accepted(client)
    path = '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id
    row = post(client, path + '/reopen', command(row, reason='逐轮记录重新核对', confirmed=True))
    row = post(client, path + '/progress', command(row, update='本轮真实测试进展', confirmed=True))
    row = put_file(client, row, b'fictional actual second round for audit')
    row = post(client, path + '/accept', command(row, result='第二轮结果逐项核对',
        evidence_reference='第二轮实际文件', originals=[row['data']['originals'][-1]], confirmed=True))
    def change(data):
        decision = data['decisions'][0]
        if target == 'progress-copy':
            decision['progress'][-1]['text'] = '与留痕不同'
        elif target == 'progress-history':
            decision['history'] = [event for event in decision['history'] if event['action'] != 'progress-recorded']
        elif target == 'old-round':
            decision['evidence_round'] = 1
        else:
            decision['history'] = [event for event in decision['history'] if event['action'] != 'decision-reopened']
    store = app.state.domains['people_admin'].admin
    mutate(store, row['id'], change)
    before = store.export()
    post(client, '/api/admin/meetings/' + row['id'] + '/archive',
        command(row, note='归档前同样拒绝跨轮错用', confirmed=True), expected=409)
    assert store.export() == before

