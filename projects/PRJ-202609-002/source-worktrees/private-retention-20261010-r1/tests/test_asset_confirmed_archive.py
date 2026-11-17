"""Asset historical download, trusted ZIP and rehashed semantic negatives."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import subprocess
import sys
from uuid import uuid4
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import pytest
from core.asset_confirmed_archive_verify import source, verify
from core.employee_confirmation import confirmation_digest
from core.store import encoded
from tests.test_asset_confirmation import BASE, history, loaned, original
from tests.test_flows import active, available
from tests.test_people_confirmed_archive import rewrite
from tests.test_workflows import action, command, complete, post


def package(client, flow):
    response = client.get(BASE + '/cases/' + flow['id'] + '/confirmed-asset-history/archive')
    assert response.status_code == 200, response.text
    assert response.headers['content-type'] == 'application/zip'
    assert response.headers['cache-control'] == 'no-store'
    assert sha256(response.content).hexdigest() == response.headers['x-content-sha256']
    return response.content


def test_original_sandbox_is_preserved_without_accepting_arbitrary_weaker_response_policy(client, setup):
    from fastapi import Response
    @setup[1].get('/test-only-weak-download-policy')
    def weak_policy():
        return Response(b'Fictional response only', headers={'Content-Disposition': 'attachment; filename="test.txt"',
            'Content-Security-Policy': "script-src * 'unsafe-inline'"})
    response = client.get('/test-only-weak-download-policy')
    assert response.headers['content-security-policy'].startswith("default-src 'self'")
    assert client.get('/').headers['content-security-policy'].startswith("default-src 'self'")


def test_then_asset_history_downloads_only_direct_originals_after_later_ledger_changes(client, setup, tmp_path):
    item, person, pending, flow = loaned(client, setup)
    flow = action(client, flow, 'close', BASE)
    saved = history(client, flow)
    admin = setup[1].state.domains['people_admin'].admin
    new_item = original(client, admin.get(item['id']), b'Later unrelated original, not old custody')
    post(client, '/api/admin/records/' + item['id'] + '/return',
         command(new_item, confirmed=True, note='已核对虚构物品实际归还'))
    assert client.get(BASE + '/cases/' + flow['id'] + '/archive').status_code == 409
    before = admin.export(), setup[1].state.workflows['admin'].store.export()
    raw = package(client, flow)
    assert before == (admin.export(), setup[1].state.workflows['admin'].store.export())
    result = verify(BytesIO(raw))
    assert result['result'] == 'PASS' and result['confirmations'] == 1 and result['originals'] == 2
    assert result['historical_only'] is True and result['current_asset_validated'] is False
    with ZipFile(BytesIO(raw)) as saved_zip:
        assert b'Later unrelated original' not in b''.join(saved_zip.read(name) for name in saved_zip.namelist())
        snapshots = [json.loads(saved_zip.read(name)) for name in saved_zip.namelist() if name.startswith('confirmations/')]
        assert snapshots == saved['asset_snapshots']
    for metadata in [*snapshots[0]['data']['asset_originals'], *snapshots[0]['data']['workflow_originals']]:
        response = client.get(BASE + '/cases/' + flow['id'] + '/confirmed-asset-history/originals/' + metadata['id'])
        assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
        assert response.headers['x-content-type-options'] == 'nosniff'
        assert response.headers['content-security-policy'].startswith('sandbox')
        assert sha256(response.content).hexdigest() == metadata['sha256'] == response.headers['x-content-sha256']
    later_id = new_item['data']['originals'][-1]
    assert client.get(BASE + '/cases/' + flow['id'] + '/confirmed-asset-history/originals/' + later_id).status_code == 404
    archive = tmp_path / 'fictional-asset-history.zip'; archive.write_bytes(raw)
    trusted = tmp_path / 'Trusted-Asset-Verify.py'; trusted.write_bytes(source())
    process = subprocess.run([sys.executable, '-B', '-I', str(trusted), str(archive)],
        capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert process.returncode == 0, process.stdout + process.stderr
    assert json.loads(process.stdout)['result'] == 'PASS'
    assert before == (admin.export(), setup[1].state.workflows['admin'].store.export())


def test_cancelled_asset_case_keeps_confirmation_and_refuses_undo_by_rebinding(client, setup):
    first, person, pending, flow = loaned(client, setup)
    second = original(client, available(client))
    before = setup[1].state.domains['people_admin'].admin.export()
    post(client, BASE + '/cases/' + flow['id'] + '/binding',
        command(flow, subject_id=second['id'], reason='不能用改选物品撤销既有领用', confirmed=True), 409)
    assert setup[1].state.domains['people_admin'].admin.export() == before
    flow = action(client, flow, 'cancel', BASE)
    answer = history(client, flow)
    assert len(answer['asset_snapshots']) == 1
    assert [context['location'] for context in answer['confirmations']] == ['current']
    assert {row['data']['asset_id'] for row in answer['asset_snapshots']} == {first['id']}
    proof = verify(BytesIO(package(client, flow)))
    assert proof['case_status'] == 'cancelled' and proof['case_completed'] is False


@pytest.mark.parametrize('change', ['scope', 'current-validity', 'professional-approval', 'extra-file',
    'missing-original', 'original-bytes', 'original-owner', 'after-custody', 'before-status',
    'receipt-actor', 'workflow-version', 'missing-event', 'event-digest', 'source-relationship',
    'confirmation-version', 'boolean-version', 'template-id', 'consumed-employee', 'qualification',
    'history-prefix', 'missing-case-history', 'case-binding', 'unmatched-time'])
def test_rehashed_asset_packages_reject_semantically_wrong_relations(client, setup, change):
    item, person, pending, flow = loaned(client, setup)
    raw = package(client, flow)
    def alter(files, manifest):
        path = next(name for name in files if name.startswith('confirmations/'))
        snapshot = json.loads(files[path]); data = snapshot['data']
        envelope = json.loads(files['workflow/record.json']); payload = envelope['payload']
        receipt = payload['case']['data']['steps']['loan']['result']['business']; ref = receipt['asset_snapshot']
        if change == 'scope': manifest['scope'] = 'complete-asset-history'
        elif change == 'current-validity': manifest['current_asset_validated'] = True
        elif change == 'professional-approval': manifest['professional_approval_verified'] = True
        elif change == 'extra-file':
            files['unrelated.txt'] = b'Unrelated history'
            manifest['files']['unrelated.txt'] = {'role': 'instructions'}
        elif change == 'missing-original':
            name = next(name for name in files if name.startswith('originals/'))
            files.pop(name); manifest['files'].pop(name)
        elif change == 'original-bytes':
            name = next(name for name in files if name.startswith('originals/'))
            files[name] = b'Different original bytes despite new outer hash'
        elif change == 'original-owner':
            name = next(name for name in files if name.startswith('originals/'))
            manifest['files'][name]['owner_id'] = flow['id']
        elif change == 'after-custody': data['after']['data']['employee_id'] = str(uuid4())
        elif change == 'before-status': data['before']['data']['status'] = 'disposed'
        elif change == 'receipt-actor': data['receipt']['actor'] = 'other-actor'
        elif change == 'workflow-version': data['workflow_version_before'] += 1
        elif change == 'missing-event': payload['events'].pop()
        elif change == 'event-digest': payload['events'][-1]['digest'] = 'a' * 64
        elif change == 'source-relationship': manifest['sources'][0]['relationship'] = 'invented-approval'
        elif change == 'confirmation-version': snapshot['version'] = 2
        elif change == 'boolean-version': snapshot['version'] = True
        elif change == 'template-id': data['template_id'] = str(uuid4())
        elif change == 'consumed-employee': data['workflow_materials']['employee'] = str(uuid4())
        elif change == 'qualification': data['eligible_employee']['status'] = 'departed'
        elif change == 'history-prefix': data['after']['data']['asset_history'].insert(0, {'action': 'invented'})
        elif change == 'missing-case-history': payload['case']['data']['history'] = []
        elif change == 'case-binding': payload['case']['data']['binding']['id'] = str(uuid4())
        elif change == 'unmatched-time': payload['case']['data']['history'][-1]['at'] = '2000-01-01T00:00:00+00:00'
        ref['sha256'] = confirmation_digest(data)
        for relationship in manifest['sources']:
            if relationship['id'] == snapshot['id']: relationship['sha256'] = ref['sha256']
        files[path] = encoded(snapshot).encode('utf-8')
        envelope['sha256'] = confirmation_digest(payload)
        files['workflow/record.json'] = encoded(envelope).encode('utf-8')
    with pytest.raises(ValueError): verify(BytesIO(rewrite(raw, alter)))


@pytest.mark.parametrize('kind', ['path-traversal', 'duplicate-entry', 'duplicate-json', 'symlink'])
def test_asset_archive_path_duplicate_and_symlink_guards(client, setup, kind):
    item, person, pending, flow = loaned(client, setup); raw = package(client, flow)
    if kind == 'duplicate-json':
        def alter(files, manifest): files['workflow/record.json'] = b'{"payload":{},"payload":{},"sha256":"none"}'
        changed = rewrite(raw, alter)
    else:
        with ZipFile(BytesIO(raw)) as original_zip:
            output = BytesIO()
            with ZipFile(output, 'w', compression=ZIP_DEFLATED) as result:
                for entry in original_zip.infolist(): result.writestr(entry, original_zip.read(entry))
                if kind == 'path-traversal': result.writestr('../outside.txt', b'Forbidden path')
                elif kind == 'duplicate-entry': result.writestr('README.md', b'Duplicate name')
                else:
                    entry = ZipInfo('link.txt'); entry.create_system = 3; entry.external_attr = 0o120777 << 16
                    result.writestr(entry, b'outside.txt')
        changed = output.getvalue()
    with pytest.raises(ValueError): verify(BytesIO(changed))


@pytest.mark.parametrize('target', ['archive', 'originals'])
def test_asset_historical_download_requires_login(client, setup, target):
    item, person, pending, flow = loaned(client, setup)
    path = BASE + '/cases/' + flow['id'] + '/confirmed-asset-history/' + target
    if target == 'originals': path += '/' + item['data']['originals'][0]
    before = setup[1].state.domains['people_admin'].admin.export()
    client.cookies.clear()
    assert client.get(path).status_code == 401
    assert setup[1].state.domains['people_admin'].admin.export() == before


@pytest.mark.parametrize('change', ['actor', 'evidence', 'commit-history', 'audit-digest', 'unbound-asset'])
def test_online_asset_history_rejects_missing_human_context_or_original_commit(client, setup, change):
    item, person, pending, flow = loaned(client, setup)
    store = setup[1].state.workflows['admin'].store
    with store.connect() as db:
        row = store.get(flow['id'], db)
        data = deepcopy(row['data'])
        if change == 'actor': data['steps']['loan']['result']['actor'] = 'other-actor'
        elif change == 'evidence': data['steps']['loan']['evidence'] = []
        elif change == 'commit-history': data['history'] = []
        elif change == 'unbound-asset': data['binding']['id'] = str(uuid4())
        if change == 'audit-digest': db.execute('UPDATE events SET digest=? WHERE object_id=? AND action=?',
            ('a' * 64, flow['id'], 'case.complete_step'))
        else: db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), flow['id']))
    before = store.export(), setup[1].state.domains['people_admin'].admin.export()
    history(client, flow, 409)
    response = client.get(BASE + '/cases/' + flow['id'] + '/confirmed-asset-history/archive')
    assert response.status_code == 409 and '当前资产台账' in response.json()['detail']
    assert before == (store.export(), setup[1].state.domains['people_admin'].admin.export())
