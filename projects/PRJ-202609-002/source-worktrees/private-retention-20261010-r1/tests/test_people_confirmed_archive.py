"""Retained HR packages are separate from current employee/material validity."""
from tests.test_employee_confirmed_history import activated, FLOW
from tests.test_employment import assignment_body
from tests.test_employee_confirmed_history import full_onboarding, history, review_case
from tests.test_employment import upload
from tests.test_flows import employee
from tests.test_workflows import action, complete, command, post
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED
import pytest
from core.employee_confirmation import confirmation_digest
from core.people_confirmed_archive_verify import verify, source
from core.store import encoded


def test_historical_package_remains_available_after_employee_changes(client, setup):
    person, flow = activated(client)
    people = setup[1].state.domains['people_admin'].people
    response = client.post('/api/people/employment/' + person['id'] + '/assignment',
                           json=assignment_body(people.get(person['id'])))
    assert response.status_code == 200, response.text
    assert client.get(FLOW + '/cases/' + flow['id'] + '/archive').status_code == 409
    before = people.export(), setup[1].state.workflows['people'].store.export()
    result = client.get(FLOW + '/cases/' + flow['id'] + '/confirmed-history/archive')
    assert result.status_code == 200, result.text
    assert result.headers['content-type'] == 'application/zip'
    assert before == (people.export(), setup[1].state.workflows['people'].store.export())
    assert verify(BytesIO(result.content))['result'] == 'PASS'


def package(client, flow):
    response = client.get(FLOW + '/cases/' + flow['id'] + '/confirmed-history/archive')
    assert response.status_code == 200, response.text
    assert sha256(response.content).hexdigest() == response.headers['x-content-sha256']
    assert response.headers['cache-control'] == 'no-store'
    return response.content


def rewrite(raw, change):
    with ZipFile(BytesIO(raw)) as original:
        files = {name: original.read(name) for name in original.namelist() if name != 'manifest.json'}
        manifest = json.loads(original.read('manifest.json'))
    change(files, manifest)
    for name, content in files.items():
        if name in manifest['files']:
            manifest['files'][name].update(size=len(content), sha256=sha256(content).hexdigest())
    output = BytesIO()
    with ZipFile(output, 'w', compression=ZIP_DEFLATED) as result:
        for name, content in files.items(): result.writestr(name, content)
        result.writestr('manifest.json', encoded(manifest))
    return output.getvalue()


def test_full_onboarding_package_pins_only_actual_originals_and_trusted_standalone_checker(client, setup, tmp_path):
    person, flow = full_onboarding(client)
    result = history(client, flow)
    current = setup[1].state.domains['people_admin'].people.get(person['id'])
    upload(client, current, raw=b'Later original must not enter historical package')
    raw = package(client, flow)
    proof = verify(BytesIO(raw))
    assert proof['confirmations'] == 5 and proof['originals'] == 4
    assert proof['historical_only'] is True and proof['current_employee_validated'] is False
    with ZipFile(BytesIO(raw)) as saved:
        snapshots = [json.loads(saved.read(name)) for name in saved.namelist() if name.startswith('confirmations/')]
        assert sorted(snapshots, key=lambda row: row['id']) == sorted(result['employee_snapshots'], key=lambda row: row['id'])
        assert b'Later original must not enter historical package' not in b''.join(saved.read(name) for name in saved.namelist())
    archive = tmp_path / 'fictional-confirmations.zip'; archive.write_bytes(raw)
    trusted = tmp_path / 'Trusted-Confirmation-Verify.py'; trusted.write_bytes(source())
    process = subprocess.run([sys.executable, '-B', '-I', str(trusted), str(archive)],
                             capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert process.returncode == 0, process.stdout + process.stderr
    assert json.loads(process.stdout)['result'] == 'PASS'


def test_cancelled_and_rebound_case_package_keeps_old_and_new_people_without_claiming_completion(client):
    first = upload(client, employee(client)); second = upload(client, employee(client))
    flow = complete(client, review_case(client, first), 'review', FLOW)
    flow = post(client, FLOW + '/cases/' + flow['id'] + '/binding', command(flow,
        subject_id=second['id'], reason='本人明确重新关联并保留旧核对', confirmed=True))
    flow = complete(client, flow, 'review', FLOW)
    flow = action(client, flow, 'cancel', FLOW)
    result = verify(BytesIO(package(client, flow)))
    assert result['confirmations'] == 2 and result['case_status'] == 'cancelled' and result['case_completed'] is False


@pytest.mark.parametrize('change', ['scope', 'current-validity', 'professional-approval', 'extra-file', 'missing-original',
    'original-bytes', 'original-owner', 'after-role', 'before-tasks', 'version-gap', 'history-prefix',
    'receipt-actor', 'workflow-version', 'missing-event', 'source-relationship', 'confirmation-version'])
def test_rehashed_packages_still_reject_semantically_wrong_relationships(client, change):
    person, flow = activated(client)
    raw = package(client, flow)
    def alter(files, manifest):
        path = next(name for name in files if name.startswith('confirmations/'))
        snapshot = json.loads(files[path]); data = snapshot['data']
        envelope = json.loads(files['workflow/record.json']); payload = envelope['payload']
        receipt = payload['case']['data']['steps']['execute']['result']['business']
        ref = receipt['employee_snapshot']
        if change == 'scope': manifest['scope'] = 'complete-employee-history'
        elif change == 'current-validity': manifest['current_employee_validated'] = True
        elif change == 'professional-approval': manifest['professional_approval_verified'] = True
        elif change == 'extra-file':
            files['unrelated.txt'] = b'Unrelated history'
            manifest['files']['unrelated.txt'] = {'role': 'instructions'}
        elif change == 'missing-original':
            original = next(name for name in files if name.startswith('originals/'))
            files.pop(original); manifest['files'].pop(original)
        elif change == 'original-bytes':
            original = next(name for name in files if name.startswith('originals/'))
            files[original] = b'Different original bytes with rehashed outer manifest'
        elif change == 'original-owner':
            original = next(name for name in files if name.startswith('originals/'))
            manifest['files'][original]['owner_id'] = flow['id']
        elif change == 'after-role': data['after']['data']['role'] = '伪造的旧岗位'
        elif change == 'before-tasks': data['before']['data']['tasks']['核对入职资料'] = False
        elif change == 'version-gap':
            data['after']['version'] += 1; data['receipt']['version'] += 1
            receipt['version'] += 1; ref['version'] += 1
        elif change == 'history-prefix': data['after']['data']['workflow_history'].insert(0, {'action': 'invented'})
        elif change == 'receipt-actor': data['receipt']['actor'] = 'another-actor'
        elif change == 'workflow-version': data['workflow_version_before'] += 1
        elif change == 'missing-event': payload['events'].pop()
        elif change == 'source-relationship': manifest['sources'][0]['relationship'] = 'invented-approval'
        elif change == 'confirmation-version': snapshot['version'] = 2
        ref['sha256'] = confirmation_digest(data)
        for relationship in manifest['sources']:
            if relationship['id'] == snapshot['id']:
                relationship['sha256'] = ref['sha256']
        files[path] = encoded(snapshot).encode('utf-8')
        envelope['sha256'] = confirmation_digest(payload)
        files['workflow/record.json'] = encoded(envelope).encode('utf-8')
    with pytest.raises(ValueError): verify(BytesIO(rewrite(raw, alter)))


@pytest.mark.parametrize('kind', ['path-traversal', 'duplicate-entry', 'duplicate-json', 'symlink'])
def test_archive_path_and_duplicate_guards_are_readonly(client, kind):
    person, flow = activated(client); raw = package(client, flow)
    if kind == 'duplicate-json':
        def alter(files, manifest):
            files['workflow/record.json'] = b'{"payload":{},"payload":{},"sha256":"none"}'
        changed = rewrite(raw, alter)
    else:
        from zipfile import ZipInfo
        with ZipFile(BytesIO(raw)) as original:
            output = BytesIO()
            with ZipFile(output, 'w', compression=ZIP_DEFLATED) as result:
                for entry in original.infolist(): result.writestr(entry, original.read(entry))
                if kind == 'path-traversal': result.writestr('../outside.txt', b'Forbidden path')
                elif kind == 'duplicate-entry': result.writestr('README.md', b'Duplicate name')
                else:
                    entry = ZipInfo('link.txt'); entry.create_system = 3; entry.external_attr = 0o120777 << 16
                    result.writestr(entry, b'outside.txt')
        changed = output.getvalue()
    with pytest.raises(ValueError): verify(BytesIO(changed))
