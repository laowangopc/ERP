"""Cycle packages keep pinned facts and direct evidence without unrelated cycles."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from core.store import encoded
from tests.test_flows import cmd, post
from tests.test_renewal_linked_workflow import BASE, STEPS, case, close_native, completed, observe, finish, cycle, selection, reload


def download(client, row, expected=200):
    response = client.get(BASE + '/cases/' + row['id'] + '/archive')
    assert response.status_code == expected, response.text if response.status_code != 200 else ''
    return response


def verify_bytes(raw, tmp_path, name='cycle-workflow.zip'):
    from core.renewal_archive_verify import verify
    path = tmp_path / name
    path.write_bytes(raw)
    return verify(path)


@pytest.mark.parametrize('branch', ['renew', 'stop'])
def test_cycle_package_matches_pinned_workflow_and_does_not_mutate_business(setup, client, tmp_path, branch):
    native, row = completed(client, branch=branch)
    before = setup[1].state.domains['people_admin'].admin.export()
    workflow_before = setup[1].state.workflows['admin'].store.export()
    response = download(client, row)
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-content-sha256'] == sha256(response.content).hexdigest()
    assert verify_bytes(response.content, tmp_path)['result'] == 'PASS'
    with ZipFile(BytesIO(response.content)) as package:
        manifest = json.loads(package.read('manifest.json'))
        assert manifest['format'] == 'function-admin-renewal-workflow-archive/1'
        assert manifest['business']['cycle_id'] == cycle(native)
        assert manifest['professional_approval_verified'] is False
        prefix = 'renewal-cycles/' + native['id'] + '/' + cycle(native) + '/'
        source = json.loads(package.read(prefix + 'record.json'))
        assert source['period']['renewal'] == native['data']['periods'][0]['renewal']
        assert source['record']['owner'] == native['data']['owner']
        assert 'accounts' not in source['record']
        assert 'periods' not in source
        assert 'Verify-Renewal.py' in package.namelist()
        assert not any(name.startswith(('people/', 'finance/', 'legal/')) for name in package.namelist())
    assert setup[1].state.domains['people_admin'].admin.export() == before
    assert setup[1].state.workflows['admin'].store.export() == workflow_before


def test_next_native_cycle_is_not_exported_as_the_old_case_current_cycle(client, tmp_path):
    native, row = completed(client)
    old_cycle = cycle(native)
    native = close_native(client, native, later=True)
    assert reload(client, row)['business_check']['closed_current']
    raw = download(client, row).content
    assert verify_bytes(raw, tmp_path)['result'] == 'PASS'
    with ZipFile(BytesIO(raw)) as package:
        names = package.namelist()
        assert any(name.startswith('renewal-cycles/' + native['id'] + '/' + old_cycle + '/') for name in names)
        assert not any(cycle(native) in name for name in names)
        exported = json.loads(package.read('workflow/record.json'))['payload']['business_snapshot']
        assert exported['snapshot']['cycle']['cycle_id'] == old_cycle
        assert 'renewal' not in exported['snapshot']


def rebound(client):
    native, row = completed(client)
    first_cycle = cycle(native)
    native = close_native(client, native, later=True)
    row = post(client, BASE + '/cases/' + row['id'] + '/action', cmd(row,
        action='reopen', confirmed=True, note='改选新周期，保留旧核对回执'))
    row = post(client, BASE + '/cases/' + row['id'] + '/binding', cmd(row,
        subject_id=selection(native), reason='本人明确选同台账下一周期', confirmed=True))
    for step in STEPS:
        row = observe(client, row, step)
    return native, finish(client, row), first_cycle


def test_rebound_same_owner_retains_both_cycles_and_old_observation_history(client, tmp_path):
    native, row, first_cycle = rebound(client)
    raw = download(client, row).content
    assert verify_bytes(raw, tmp_path)['result'] == 'PASS'
    with ZipFile(BytesIO(raw)) as package:
        for identifier in (first_cycle, cycle(native)):
            assert 'renewal-cycles/' + native['id'] + '/' + identifier + '/record.json' in package.namelist()
        old = row['data']['steps']['result']['history'][0]['result']['business']
        assert old['cycle_id'] == first_cycle
        exported = json.loads(package.read('workflow/record.json'))['payload']['case']
        assert exported['data'] == row['data']


@pytest.mark.parametrize('missing', ['current_result', 'previous_preparation'])
def test_missing_current_or_previous_direct_original_refuses_download(setup, client, missing):
    native, row, _ = rebound(client)
    period = native['data']['periods'][-1] if missing == 'current_result' else native['data']['periods'][0]
    identifier = period['renewal']['result']['evidence_ids'][0] if missing == 'current_result' else period['renewal']['materials'][0]
    with setup[1].state.domains['people_admin'].admin.connect() as db:
        db.execute('DELETE FROM records WHERE id=?', (identifier,))
    before = setup[1].state.workflows['admin'].store.export()
    download(client, row, 409)
    assert setup[1].state.workflows['admin'].store.export() == before


def test_active_workflow_cannot_download_a_closed_native_cycle_package(client):
    native = close_native(client)
    row = case(client, native)
    download(client, row, 409)


@pytest.mark.parametrize('change', ['missing_original', 'wrong_cycle', 'preparation_as_result',
                                  'wrong_next_term', 'result_before_decision', 'forged_stage', 'missing_stage',
                                  'preparation_bytes_as_result', 'missing_timezone', 'professional_claim',
                                  'extra_accounts', 'extra_periods', 'unrelated_file', 'unsafe_file'])
def test_verifier_refuses_rehashed_inconsistent_cycle_packages(client, tmp_path, change):
    native, row = completed(client)
    with ZipFile(BytesIO(download(client, row).content)) as package:
        files = {name: package.read(name) for name in package.namelist()}
    manifest = json.loads(files.pop('manifest.json'))
    envelope = json.loads(files['workflow/record.json'])
    record_path = 'renewal-cycles/' + native['id'] + '/' + cycle(native) + '/record.json'
    source = json.loads(files[record_path])
    metadata_path = record_path.replace('record.json', 'originals.json')
    metadata = json.loads(files[metadata_path])
    if change == 'missing_original':
        identifier = source['period']['renewal']['result']['evidence_ids'][0]
        target = next(name for name in files if '/originals/' + identifier + '.' in name)
        files.pop(target)
    elif change == 'wrong_cycle':
        source['cycle_id'] = '00000000-0000-0000-0000-000000000099'
    elif change == 'preparation_as_result':
        source['period']['renewal']['result']['evidence_ids'] = list(source['period']['renewal']['materials'])
    elif change == 'wrong_next_term':
        source['closure_source']['next_period']['fee'] = '9999.00'
    elif change == 'result_before_decision':
        source['period']['renewal']['result']['at'] = source['period']['renewal']['started_at']
    elif change == 'forged_stage':
        stage = envelope['payload']['case']['business_check']['stages']['decision']
        stage['snapshot']['decision']['reason'] = '伪造的本人理由'
        stage['fingerprint'] = sha256(encoded(stage['snapshot']).encode('utf-8')).hexdigest()
        receipt = envelope['payload']['case']['data']['steps']['decision']['result']['business']
        receipt['snapshot'] = deepcopy(stage['snapshot'])
        receipt['fingerprint'] = stage['fingerprint']
    elif change == 'missing_stage':
        envelope['payload']['case']['data']['steps'].pop('closure')
    elif change == 'preparation_bytes_as_result':
        result_id = source['period']['renewal']['result']['evidence_ids'][0]
        preparation_id = source['period']['renewal']['materials'][0]
        target = next(name for name in files if '/originals/' + result_id + '.' in name)
        preparation = next(name for name in files if '/originals/' + preparation_id + '.' in name)
        files[target] = files[preparation]
        result_meta = next(item['metadata'] for item in metadata['originals'] if item['id'] == result_id)
        result_meta.update(size=len(files[target]), sha256=sha256(files[target]).hexdigest())
    elif change == 'missing_timezone':
        metadata['originals'][0]['metadata']['at'] = '2026-09-14T10:00:00'
    elif change == 'professional_claim':
        manifest['professional_approval_verified'] = True
    elif change == 'extra_accounts':
        source['record']['accounts'] = [{'account_label': '不应夹带的其他账号'}]
    elif change == 'extra_periods':
        source['periods'] = [{'number': 99, 'note': '不应混入的未来周期'}]
    elif change == 'unrelated_file':
        files[record_path.replace('record.json', 'future-private.txt')] = b'unrelated future cycle'
    else:
        files['../outside.txt'] = b'unsafe path'
    files[record_path] = encoded(source).encode('utf-8')
    files[metadata_path] = encoded(metadata).encode('utf-8')
    # Rehash even the embedded business projection: independent semantics must still reject it.
    envelope['payload']['business_snapshot']['snapshot']['cycle'] = deepcopy(source)
    envelope['payload']['business_snapshot']['snapshot']['originals'] = [
        deepcopy(item['metadata']) for item in metadata['originals']]
    envelope['sha256'] = sha256(encoded(envelope['payload']).encode('utf-8')).hexdigest()
    files['workflow/record.json'] = encoded(envelope).encode('utf-8')
    manifest['files'] = {name: {**manifest['files'].get(name, {}), 'size': len(raw), 'sha256': sha256(raw).hexdigest()}
                         for name, raw in files.items()}
    output = BytesIO()
    with ZipFile(output, 'w', compression=ZIP_DEFLATED) as package:
        for name, raw in files.items():
            package.writestr(name, raw)
        package.writestr('manifest.json', encoded(manifest).encode('utf-8'))
    with pytest.raises(ValueError):
        verify_bytes(output.getvalue(), tmp_path, 'forged-cycle.zip')
