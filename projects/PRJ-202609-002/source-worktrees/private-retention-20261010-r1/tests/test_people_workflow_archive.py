"""HR material archive routes, immutable evidence and offline verifier guards."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from core.store import Conflict, Missing, encoded
from core.people_workflow_archive import archive_people_case
from core.people_workflow_archive_verify import verify
from tests.test_flows import cmd, employee, tasks
from tests.test_employment import upload as employee_upload
from tests.test_people_policies import draft, enable
from tests.test_policy_sources_workflow import FLOW, action, bind, fill, link, run, specification
from tests.test_workflows import case, template, post, complete
from tests.test_workflow_evidence import business_spec

import core.people_workflow_archive_verify as archive_verifier


def closed(client, person=None, with_policy=True):
    row = run(client) if person is None else case(client, template(client, FLOW, specification()), FLOW, subject_id=person['id'])
    if with_policy:
        row = bind(client, row, [link(enable(client, draft(client)))])
    row = fill(client, row)
    row = action(client, row)
    row = action(client, row, step='finish')
    return action(client, row, name='close')


def download(setup, row):
    return archive_people_case(setup[1].state.workflows['people'], row['id'])


def rewrite(raw, change):
    with ZipFile(BytesIO(raw)) as old:
        files = {name: old.read(name) for name in old.namelist() if name != 'manifest.json'}
        manifest = json.loads(old.read('manifest.json'))
    change(files, manifest)
    for name, content in files.items():
        if name in manifest['files']:
            manifest['files'][name].update(size=len(content), sha256=sha256(content).hexdigest())
    output = BytesIO()
    with ZipFile(output, 'w', compression=ZIP_DEFLATED) as new:
        for name, content in files.items():
            new.writestr(name, content)
        new.writestr('manifest.json', encoded(manifest))
    return output.getvalue()


def mutate_workflow(files, operation):
    envelope = json.loads(files['workflow/record.json'])
    operation(envelope['payload'])
    envelope['sha256'] = sha256(encoded(envelope['payload']).encode()).hexdigest()
    files['workflow/record.json'] = encoded(envelope).encode()


def test_closed_case_materials_policy_and_readonly_export(client, setup, tmp_path):
    row = closed(client)
    engine = setup[1].state.workflows['people']
    workflow_before = engine.store.export()
    people_before = setup[1].state.domains['people_admin'].people.export()
    raw = download(setup, row)
    result = verify(BytesIO(raw))
    assert result['workflow_id'] == row['id'] and result['result'] == 'PASS'
    assert not result['professional_approval_verified']
    assert engine.store.export() == workflow_before
    assert setup[1].state.domains['people_admin'].people.export() == people_before
    path = tmp_path / 'fictional-hr-materials.zip'
    path.write_bytes(raw)
    digest = sha256(raw).hexdigest()
    process = subprocess.run([sys.executable, '-I', str(Path(archive_verifier.__file__)), str(path)],
                             capture_output=True, text=True, encoding='utf-8', timeout=10)
    assert process.returncode == 0, process.stdout + process.stderr
    assert json.loads(process.stdout)['result'] == 'PASS'
    assert sha256(path.read_bytes()).hexdigest() == digest


def test_employee_binding_and_actual_employee_originals(client, setup):
    person = employee_upload(client, tasks(client, employee(client)))
    row = closed(client, person, with_policy=False)
    result = verify(BytesIO(download(setup, row)))
    assert result['result'] == 'PASS'
    with ZipFile(BytesIO(download(setup, row))) as package:
        saved = json.loads(package.read('people/' + person['id'] + '/record.json'))
        assert saved == person
        manifest = json.loads(package.read('manifest.json'))
        assert len([meta for meta in manifest['files'].values() if meta.get('kind') == 'employee_original']) == len(person['data']['originals'])


def test_changed_employee_binding_refuses_without_writes(client, setup):
    person = employee(client)
    row = closed(client, person, with_policy=False)
    tasks(client, person)
    engine = setup[1].state.workflows['people']
    before = engine.store.export()
    with pytest.raises(Conflict):
        download(setup, row)
    assert engine.store.export() == before


@pytest.mark.parametrize('status', ['active', 'paused', 'cancelled'])
def test_nonclosed_material_package_is_refused(client, setup, status):
    row = run(client)
    if status != 'active':
        row = action(client, row, name='pause' if status == 'paused' else 'cancel')
    before = setup[1].state.workflows['people'].store.export()
    with pytest.raises(Conflict):
        download(setup, row)
    assert setup[1].state.workflows['people'].store.export() == before


def test_retired_current_policy_blocks_closed_download(client, setup):
    row = closed(client)
    policy = setup[1].state.domains['people_admin'].people.list('hr_policy')[0]
    post(client, '/api/people/policies/' + policy['id'] + '/retire', cmd(policy, reason='测试制度停止适用', confirmed=True))
    before = setup[1].state.workflows['people'].store.export()
    with pytest.raises(Conflict):
        download(setup, row)
    assert setup[1].state.workflows['people'].store.export() == before


def test_reopened_case_keeps_old_material_and_policy_sources(client, setup):
    row = closed(client)
    old_ref = row['data']['materials']['approval']
    old_policy = row['data']['policy_links'][0]['policy_id']
    row = action(client, row, name='reopen')
    row = bind(client, row, [link(enable(client, draft(client, revision=2)))])
    row = fill(client, row)
    row = action(client, row)
    row = action(client, row, step='finish')
    row = action(client, row, name='close')
    raw = download(setup, row)
    assert verify(BytesIO(raw))['result'] == 'PASS'
    with ZipFile(BytesIO(raw)) as package:
        envelope = json.loads(package.read('workflow/record.json'))
        assert old_ref in {item['id'] for item in envelope['payload']['attachments']}
        assert old_policy in {item['id'] for item in envelope['payload']['policy_snapshot']['policies']}
        assert len(envelope['payload']['attachments']) == 2


@pytest.mark.parametrize('handling', ['办理', '不用办理'])
def test_conditional_branch_and_policy_requirements_remain_consistent(client, setup, handling):
    spec = specification()
    spec['materials'].append({'key': 'handling', 'label': '办理情况', 'kind': 'choice', 'choices': ['办理', '不用办理']})
    spec['steps'][0]['when'] = {'material': 'handling', 'equals': '办理'}
    row = case(client, template(client, FLOW, spec), FLOW, materials={'handling': handling})
    row = bind(client, row, [link(enable(client, draft(client)))])
    if handling == '办理':
        row = action(client, fill(client, row))
    row = action(client, row, step='finish')
    row = action(client, row, name='close')
    assert verify(BytesIO(download(setup, row)))['result'] == 'PASS'


@pytest.mark.parametrize('damage', ['bytes', 'owner'])
def test_employee_original_corruption_is_refused_without_workflow_writes(client, setup, damage):
    person = employee_upload(client, employee(client))
    row = closed(client, person, with_policy=False)
    store = setup[1].state.domains['people_admin'].people
    ref = person['data']['originals'][0]
    original = store.get(ref)
    if damage == 'bytes': original['data']['content_base64'] = 'YnJva2Vu'
    else: original['data']['employee_id'] = '00000000-0000-0000-0000-000000000000'
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), ref))
    before = setup[1].state.workflows['people'].store.export()
    with pytest.raises((Conflict, Missing)):
        download(setup, row)
    assert setup[1].state.workflows['people'].store.export() == before


def business_closed(client):
    person = employee_upload(client, tasks(client, employee(client)))
    row = case(client, template(client, FLOW, business_spec('people.activate')), FLOW, subject_id=person['id'])
    row = action(client, row, step='execute')
    return action(client, row, name='close')


def test_native_employee_action_receipt_and_originals_are_preserved(client, setup):
    row = business_closed(client)
    raw = download(setup, row)
    assert verify(BytesIO(raw))['result'] == 'PASS'
    with ZipFile(BytesIO(raw)) as package:
        person_id = row['data']['binding']['id']
        person = json.loads(package.read('people/' + person_id + '/record.json'))
        receipt = row['data']['steps']['execute']['result']['business']
        assert person['data']['status'] == receipt['status'] == 'active'
        assert person['version'] == receipt['version'] == row['data']['binding']['version']


@pytest.mark.parametrize('change', ['domain', 'id', 'action', 'version', 'bool-version', 'actor', 'at', 'status', 'observational'])
def test_rewritten_native_receipt_cannot_claim_another_object_or_action(client, setup, change):
    raw = download(setup, business_closed(client))
    def alter(files, manifest):
        def mutate(payload):
            receipt = payload['case']['data']['steps']['execute']['result']['business']
            receipt['version' if change == 'bool-version' else change] = {
                'domain': 'admin', 'id': '00000000-0000-0000-0000-000000000000',
                'action': 'people.finish', 'version': 999999, 'bool-version': True,
                'actor': 'not-the-confirming-actor', 'at': '2000-01-01T00:00:00+00:00',
                'status': 'departed', 'observational': True}[change]
        mutate_workflow(files, mutate)
    with pytest.raises(ValueError): verify(BytesIO(rewrite(raw, alter)))


@pytest.mark.parametrize('change', ['absent', 'different-note'])
def test_native_employee_history_must_correspond_to_current_step(client, setup, change):
    row = business_closed(client)
    raw = download(setup, row)
    def alter(files, manifest):
        path = 'people/' + row['data']['binding']['id'] + '/record.json'
        person = json.loads(files[path])
        if change == 'absent': person['data']['workflow_history'] = []
        else: person['data']['workflow_history'][0]['note'] = 'A different native confirmation'
        files[path] = encoded(person).encode('utf-8')
    with pytest.raises(ValueError): verify(BytesIO(rewrite(raw, alter)))


def test_record_only_step_cannot_claim_native_side_effect(client, setup):
    raw = download(setup, closed(client))
    def alter(files, manifest):
        def mutate(payload):
            payload['case']['data']['steps']['review']['result']['business'] = {'action': 'people.activate'}
        mutate_workflow(files, mutate)
    with pytest.raises(ValueError): verify(BytesIO(rewrite(raw, alter)))


@pytest.mark.parametrize('change', ['unrelated-file', 'casefold-duplicate'])
def test_extra_evidence_or_windows_filename_collision_is_refused(client, setup, change):
    raw = download(setup, closed(client))
    def alter(files, manifest):
        name = 'readme.md' if change == 'casefold-duplicate' else 'unrelated/source.txt'
        files[name] = b'Unrelated source'
        manifest['files'][name] = {'role': 'instructions', 'size': 0, 'sha256': ''}
    with pytest.raises(ValueError): verify(BytesIO(rewrite(raw, alter)))


@pytest.mark.parametrize('unsafe', ['../outside.txt', 'C:/outside.txt', '/outside.txt', 'unsafe\\outside.txt'])
def test_unsafe_path_is_refused_even_with_updated_manifest(client, setup, unsafe):
    raw = download(setup, closed(client))
    def alter(files, manifest):
        files[unsafe] = b'Not part of this workflow'
        manifest['files'][unsafe] = {'role': 'instructions', 'size': 0, 'sha256': ''}
    with pytest.raises(ValueError): verify(BytesIO(rewrite(raw, alter)))


@pytest.mark.parametrize('change', ['pending-step', 'required-skip', 'missing-current-file', 'missing-history-file',
    'missing-policy', 'fake-domain', 'fake-scope', 'fake-approval', 'fake-mode', 'wrong-original-owner',
    'wrong-original-kind', 'pinned-original-hash', 'policy-snapshot-refs', 'payload-hash',
    'cached-required-materials', 'cached-policy-sources', 'cached-policy-fingerprint', 'old-step-policy',
    'empty-material-mapping', 'false-policy-text', 'false-policy-version'])
def test_rewritten_manifest_does_not_hide_internal_conflicts(client, setup, change):
    raw = download(setup, closed(client))
    def alter(files, manifest):
        if change == 'fake-domain': manifest['domain'] = 'legal'
        elif change == 'fake-scope': manifest['scope'] = 'complete-company-archive'
        elif change == 'fake-approval': manifest['professional_approval_verified'] = True
        elif change == 'fake-mode': manifest['mode'] = 'unknown'
        elif change in {'wrong-original-owner', 'wrong-original-kind'}:
            meta = next(meta for meta in manifest['files'].values() if meta['role'] == 'source-original')
            meta['owner_id' if change == 'wrong-original-owner' else 'kind'] = ('00000000-0000-0000-0000-000000000000' if change == 'wrong-original-owner' else 'employee_original')
        elif change == 'payload-hash':
            envelope = json.loads(files['workflow/record.json']); envelope['sha256'] = '0' * 64
            files['workflow/record.json'] = encoded(envelope).encode()
        else:
            def mutate(payload):
                data = payload['case']['data']
                if change == 'pending-step': data['steps']['review']['status'] = 'pending'
                elif change == 'required-skip': data['steps']['review']['status'] = 'skipped'
                elif change == 'missing-current-file': data['materials']['approval'] = '00000000-0000-0000-0000-000000000000'
                elif change == 'missing-history-file': payload['attachments'] = []
                elif change == 'missing-policy': payload.pop('policy_snapshot')
                elif change == 'pinned-original-hash': data['policy_links'][0]['citation']['source']['original']['sha256'] = '0' * 64
                elif change == 'cached-required-materials': payload['case']['policy_check']['requirements'] = []
                elif change == 'cached-policy-sources': payload['case']['policy_check']['sources'] = []
                elif change == 'cached-policy-fingerprint': payload['case']['policy_check']['fingerprint'] = '0' * 64
                elif change == 'old-step-policy': data['steps']['review']['result']['policy_fingerprint'] = '0' * 64
                elif change == 'empty-material-mapping': data['policy_links'][0]['material_map'] = {}
                elif change == 'false-policy-text': data['policy_links'][0]['citation']['text'] = '无原件支持的制度内容'
                elif change == 'false-policy-version': payload['policy_snapshot']['policies'][0]['version'] += 1
                else: payload['policy_snapshot']['references'] = []
            mutate_workflow(files, mutate)
    with pytest.raises(ValueError):
        verify(BytesIO(rewrite(raw, alter)))


def test_closed_people_workflow_archive_route_is_readonly(client, setup):
    row = bind(client, run(client), [link(enable(client, draft(client)))])
    row = action(client, fill(client, row))
    row = action(client, row, step='finish')
    row = action(client, row, name='close')
    engine = setup[1].state.workflows['people']
    before = engine.store.export()
    people_before = setup[1].state.domains['people_admin'].people.export()
    response = client.get(FLOW + '/cases/' + row['id'] + '/archive')
    assert response.status_code == 200, response.text
    assert response.headers['content-type'] == 'application/zip'
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert response.headers['x-content-sha256'] == sha256(response.content).hexdigest()
    with ZipFile(BytesIO(response.content)) as package:
        manifest = json.loads(package.read('manifest.json'))
        assert manifest['format'] == 'function-people-workflow-archive/1'
        assert manifest['professional_approval_verified'] is False
    assert engine.store.export() == before
    assert setup[1].state.domains['people_admin'].people.export() == people_before


def test_people_archive_route_requires_login(client):
    row = closed(client)
    client.cookies.clear()
    assert client.get(FLOW + '/cases/' + row['id'] + '/archive').status_code == 401


@pytest.mark.parametrize('domain', ['finance', 'legal', 'admin'])
def test_people_case_cannot_be_archived_through_another_domain(client, domain):
    row = closed(client)
    response = client.get('/api/workflows/' + domain + '/cases/' + row['id'] + '/archive')
    assert response.status_code == 404
    assert 'content_base64' not in response.text and row['id'] not in response.text


def test_unfinished_people_archive_route_refuses_without_writes(client, setup):
    row = run(client)
    engine = setup[1].state.workflows['people']
    before = engine.store.export()
    assert client.get(FLOW + '/cases/' + row['id'] + '/archive').status_code == 409
    assert engine.store.export() == before


def test_stale_employee_archive_route_refuses_without_writes(client, setup):
    person = employee(client)
    row = closed(client, person, with_policy=False)
    tasks(client, person)
    engine = setup[1].state.workflows['people']
    before = engine.store.export()
    response = client.get(FLOW + '/cases/' + row['id'] + '/archive')
    assert response.status_code == 409 and 'content_base64' not in response.text
    assert engine.store.export() == before


def test_corrupt_original_route_fails_closed_without_leaking_bytes(client, setup):
    row = closed(client)
    engine = setup[1].state.workflows['people']
    ref = row['data']['materials']['approval']
    original = engine.store.get(ref)
    original['data']['content_base64'] = 'YnJva2Vu'
    with engine.store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), ref))
    before = engine.store.export()
    response = client.get(FLOW + '/cases/' + row['id'] + '/archive')
    assert response.status_code == 409 and 'YnJva2Vu' not in response.text
    assert engine.store.export() == before


@pytest.mark.parametrize('code', ['B-07-LINKED', 'B-09-LINKED'])
def test_native_onboarding_departure_and_observational_review_package(client, setup, code):
    from tests.test_flows import active
    from tests.test_workflow_evidence import put_file
    from tests.test_workflows import action as flow_action, complete as flow_complete

    person = employee(client) if code == 'B-07-LINKED' else active(client)
    person = employee_upload(client, person)
    spec = next(item['definition'] for item in client.get(FLOW + '/linked-templates').json()
                if item['definition']['code'] == code)
    row = case(client, template(client, FLOW, spec), FLOW, subject_id=person['id'],
               materials={} if code == 'B-07-LINKED' else {'end': '2026-09-20'})
    for field in spec['materials']:
        if field['kind'] == 'file': row = put_file(client, row, field['key'], FLOW)
    for step in spec['steps']:
        if code == 'B-09-LINKED' and step['key'] == 'finish':
            from tests.test_offboarding_settlement import reviewed, check
            current = setup[1].state.domains['people_admin'].people.get(person['id'])
            reviewed(client, current)
            assert check(client, current)['ready']
        row = flow_complete(client, row, step['key'], FLOW)
    row = flow_action(client, row, 'close', FLOW)
    raw = download(setup, row)
    assert verify(BytesIO(raw))['result'] == 'PASS'
    assert row['data']['steps']['labor_review']['result']['business']['observational'] is True
    with ZipFile(BytesIO(raw)) as package:
        person_snapshot = json.loads(package.read('people/' + person['id'] + '/record.json'))
        assert person_snapshot['data']['status'] == ('active' if code == 'B-07-LINKED' else 'departed')
        assert not any(name.startswith('legal/') or name.startswith('admin/') for name in package.namelist())


def test_production_fictional_cold_restore_keeps_hr_materials_and_policy_history(tmp_path):
    from core.mode import data_root
    from deploy.recovery import backup, restore
    from tests.test_real_mode import connect

    root = data_root(tmp_path / 'fictional-hr-production', 'production', initialize=True)
    client, app = connect(root)
    try:
        row = case(client, template(client, FLOW, specification()), FLOW, synthetic=False)
        row = bind(client, row, [link(enable(client, draft(client, code='HR-ARCHIVE-COLD', synthetic=False)))])
        row = action(client, fill(client, row))
        row = action(client, row, step='finish')
        row = action(client, row, name='close')
        row = action(client, row, name='reopen')
        row = bind(client, row, [link(enable(client, draft(client, code='HR-ARCHIVE-COLD', revision=2, synthetic=False)))])
        row = action(client, fill(client, row))
        row = action(client, row, step='finish')
        row = action(client, row, name='close')
        workflow_before = app.state.workflows['people'].store.export()
        people_before = app.state.domains['people_admin'].people.export()
        original = client.get(FLOW + '/cases/' + row['id'] + '/archive')
        assert original.status_code == 200, original.text
        assert verify(BytesIO(original.content))['result'] == 'PASS'
    finally:
        client.close()
    # This private full backup includes a synthetic test identity and stays in tmp_path.
    private_backup = tmp_path / 'private-fictional-hr-backup.zip'
    backup(root, private_backup)
    restored_root = tmp_path / 'fictional-hr-restored'
    restore(private_backup, restored_root)
    recovered, rebuilt = connect(restored_root)
    try:
        assert rebuilt.state.workflows['people'].store.export() == workflow_before
        assert rebuilt.state.domains['people_admin'].people.export() == people_before
        response = recovered.get(FLOW + '/cases/' + row['id'] + '/archive')
        assert response.status_code == 200 and response.headers['x-content-sha256'] == sha256(response.content).hexdigest()
        assert verify(BytesIO(response.content))['result'] == 'PASS'
        with ZipFile(BytesIO(original.content)) as old, ZipFile(BytesIO(response.content)) as new:
            old_manifest = json.loads(old.read('manifest.json'))
            new_manifest = json.loads(new.read('manifest.json'))
            assert old_manifest['mode'] == new_manifest['mode'] == 'production'
            assert old_manifest['files'] == new_manifest['files']
            assert len([item for item in old_manifest['files'].values() if item['role'] == 'workflow-original']) == 2
            for name in old_manifest['files']: assert old.read(name) == new.read(name)
        assert rebuilt.state.workflows['people'].store.export() == workflow_before
        assert rebuilt.state.domains['people_admin'].people.export() == people_before
    finally:
        recovered.close()
