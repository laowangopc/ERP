"""Native retained employee facts; stale current checks must never be weakened."""
from copy import deepcopy
import base64
from datetime import date
import json

import pytest
from fastapi.testclient import TestClient
from app import create_app
from core.store import encoded
from deploy.recovery import backup, restore

from tests.test_flows import employee, tasks
from tests.test_workflows import template, case, complete, action, command, post, PASSWORD
from tests.test_workflow_evidence import business_spec
from tests.test_workflow_evidence import put_file
from tests.test_employment import upload, assignment_body

FLOW = '/api/workflows/people'


def activation_template(client):
    spec = business_spec('people.activate')
    available = client.get(FLOW + '/templates')
    assert available.status_code == 200, available.text
    existing = next((t for t in available.json() if t['data']['definition']['code'] == spec['code']), None)
    return existing or template(client, FLOW, spec)


def activated(client):
    person = upload(client, tasks(client, employee(client)))
    row = case(client, activation_template(client), FLOW, subject_id=person['id'])
    result = complete(client, row, 'execute', FLOW)
    result = action(client, result, 'close', FLOW)
    return person, result


def receipt(row):
    return row['data']['steps']['execute']['result']['business']


def test_business_confirmation_pins_exact_employee_version(client, setup):
    before, row = activated(client)
    ref = receipt(row)['employee_snapshot']
    store = setup[1].state.domains['people_admin'].people
    saved = store.get(ref['id'])
    assert saved['kind'] == 'employee_workflow_snapshot'
    assert saved['data']['before'] == before
    assert saved['data']['after'] == store.get(before['id'])
    assert ref['employee_id'] == before['id'] and ref['case_id'] == row['id']
    assert ref['action'] == 'people.activate' and ref['step'] == 'execute'


def test_later_assignment_never_reconstructs_old_confirmation_from_current_employee(client, setup):
    before, row = activated(client)
    store = setup[1].state.domains['people_admin'].people
    snapshots = store.list('employee_workflow_snapshot')
    assert len(snapshots) == 1
    frozen = deepcopy(snapshots[0])
    current = store.get(before['id'])
    updated = client.post('/api/people/employment/' + before['id'] + '/assignment', json=assignment_body(current))
    assert updated.status_code == 200, updated.text
    assert store.get(frozen['id']) == frozen
    assert store.get(before['id'])['data']['role'] != frozen['data']['after']['data']['role']
    # Keep the existing current-version guard; historical facts are a separate read.
    assert client.get(FLOW + '/cases/' + row['id'] + '/archive').status_code == 409


def test_closed_case_has_explicit_readonly_confirmation_history(client, setup):
    before, row = activated(client)
    people = setup[1].state.domains['people_admin'].people
    workflow = setup[1].state.workflows['people'].store
    current = people.get(before['id'])
    response = client.post('/api/people/employment/' + before['id'] + '/assignment', json=assignment_body(current))
    assert response.status_code == 200, response.text
    native_before, flow_before = people.export(), workflow.export()
    history = client.get(FLOW + '/cases/' + row['id'] + '/confirmed-history')
    assert history.status_code == 200, history.text
    result = history.json()
    assert result['historical_only'] is True and result['current_employee_validated'] is False
    assert result['employee_snapshots'][0]['data']['after']['data']['role'] == before['data']['role']
    assert result['case_id'] == row['id']
    assert result['professional_approval_verified'] is False
    assert people.export() == native_before and workflow.export() == flow_before


def waiting(client):
    person = upload(client, tasks(client, employee(client)))
    row = case(client, activation_template(client), FLOW, subject_id=person['id'])
    return person, row


def test_exact_replay_retains_one_confirmation_snapshot(client, setup):
    before, row = waiting(client)
    body = command(row, action='complete_step', step='execute', confirmed=True, note='虚构确认入职',
                   evidence=[{'description': '已对照虚构当时材料'}])
    path = FLOW + '/cases/' + row['id'] + '/action'
    result = post(client, path, body)
    store = setup[1].state.domains['people_admin'].people
    frozen = store.export()
    assert post(client, path, body) == result
    assert store.export() == frozen and len(store.list('employee_workflow_snapshot')) == 1


def test_interrupted_workflow_commit_rolls_back_employee_and_snapshot(client, setup, monkeypatch):
    before, row = waiting(client)
    store = setup[1].state.domains['people_admin'].people
    workflow = setup[1].state.workflows['people'].store
    native_before, flow_before = store.export(), workflow.export()
    original = workflow.event
    def interrupt(db, identifier, event, version):
        if event == 'case.complete_step':
            raise ValueError('隔离模拟流程提交中断')
        return original(db, identifier, event, version)
    monkeypatch.setattr(workflow, 'event', interrupt)
    complete(client, row, 'execute', FLOW, status=422)
    assert store.export() == native_before and workflow.export() == flow_before
    assert store.get(before['id']) == before and not store.list('employee_workflow_snapshot')


def test_stale_binding_still_cannot_execute_or_create_snapshot(client, setup):
    before, row = waiting(client)
    upload(client, before, raw=b'Additional fictional original after binding')
    native_before = setup[1].state.domains['people_admin'].people.export()
    complete(client, row, 'execute', FLOW, status=409)
    store = setup[1].state.domains['people_admin'].people
    assert store.export() == native_before and not store.list('employee_workflow_snapshot')


@pytest.mark.parametrize('change', ['before-name', 'after-role', 'receipt-actor', 'action', 'original-hash'])
def test_changed_stored_snapshot_cannot_silently_become_history(client, setup, change):
    before, row = activated(client)
    store = setup[1].state.domains['people_admin'].people
    saved = store.get(receipt(row)['employee_snapshot']['id'])
    altered = deepcopy(saved['data'])
    if change == 'before-name': altered['before']['data']['name'] = '另一位虚构员工'
    elif change == 'after-role': altered['after']['data']['role'] = '伪造的旧岗位'
    elif change == 'receipt-actor': altered['receipt']['actor'] = 'another-test-actor'
    elif change == 'action': altered['action'] = 'people.finish'
    else: altered['originals'][0]['sha256'] = '0' * 64
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(altered), saved['id']))
    native_before = store.export()
    assert client.get(FLOW + '/cases/' + row['id'] + '/confirmed-history').status_code == 409
    assert store.export() == native_before


def test_original_bytes_corrupted_after_confirmation_refuse_history(client, setup):
    before, row = activated(client)
    store = setup[1].state.domains['people_admin'].people
    original = store.get(before['data']['originals'][0])
    original['data']['content_base64'] = base64.b64encode(b'Different original bytes').decode('ascii')
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original['id']))
    native_before = store.export()
    assert client.get(FLOW + '/cases/' + row['id'] + '/confirmed-history').status_code == 409
    assert store.export() == native_before


def test_snapshot_from_another_case_cannot_be_borrowed(client, setup):
    first_person, first = activated(client)
    second_person, second = activated(client)
    workflow = setup[1].state.workflows['people'].store
    second['data']['steps']['execute']['result']['business']['employee_snapshot'] = deepcopy(receipt(first)['employee_snapshot'])
    with workflow.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(second['data']), second['id']))
    before = workflow.export()
    assert client.get(FLOW + '/cases/' + second['id'] + '/confirmed-history').status_code == 409
    assert workflow.export() == before


def test_legacy_missing_snapshot_is_not_backfilled_from_current_record(client, setup):
    person, row = activated(client)
    workflow = setup[1].state.workflows['people'].store
    del row['data']['steps']['execute']['result']['business']['employee_snapshot']
    with workflow.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(row['data']), row['id']))
    before = workflow.export()
    assert client.get(FLOW + '/cases/' + row['id'] + '/confirmed-history').status_code == 409
    assert workflow.export() == before


def test_unclosed_case_can_read_confirmations_but_never_claims_closure(client, setup):
    person, row = waiting(client)
    row = complete(client, row, 'execute', FLOW)
    before = setup[1].state.workflows['people'].store.export()
    response = client.get(FLOW + '/cases/' + row['id'] + '/confirmed-history')
    assert response.status_code == 200, response.text
    assert response.json()['historical_only'] is True
    assert response.json()['case_completed'] is False and response.json()['case_status'] == 'active'
    assert setup[1].state.workflows['people'].store.export() == before


def test_history_requires_existing_login_and_is_not_cross_domain(client, setup):
    person, row = activated(client)
    assert client.get('/api/workflows/admin/cases/' + row['id'] + '/confirmed-history').status_code == 404
    before = setup[1].state.domains['people_admin'].people.export()
    client.cookies.clear()
    assert client.get(FLOW + '/cases/' + row['id'] + '/confirmed-history').status_code == 401
    assert setup[1].state.domains['people_admin'].people.export() == before


def test_additional_later_original_does_not_rewrite_historical_original_set(client, setup):
    person, row = activated(client)
    store = setup[1].state.domains['people_admin'].people
    frozen = store.get(receipt(row)['employee_snapshot']['id'])
    upload(client, store.get(person['id']), raw=b'Later unrelated employee original')
    history = client.get(FLOW + '/cases/' + row['id'] + '/confirmed-history')
    assert history.status_code == 200, history.text
    assert history.json()['employee_snapshots'][0] == frozen
    assert len(frozen['data']['originals']) == 1
    assert len(client.get('/api/people/records').json()) == 1


def test_snapshot_capacity_error_rolls_back_native_action(client, setup, monkeypatch):
    from people_domain import employee_confirmations
    person, row = waiting(client)
    store = setup[1].state.domains['people_admin'].people
    workflow = setup[1].state.workflows['people'].store
    native_before, flow_before = store.export(), workflow.export()
    monkeypatch.setattr(employee_confirmations, 'MAX_CONFIRMATION_BYTES', 50)
    complete(client, row, 'execute', FLOW, status=409)
    assert store.export() == native_before and workflow.export() == flow_before


def test_snapshot_limit_error_refuses_without_executing_action(client, setup, monkeypatch):
    from people_domain import employee_confirmations
    person, row = waiting(client)
    store = setup[1].state.domains['people_admin'].people
    monkeypatch.setattr(employee_confirmations, 'MAX_CASE_CONFIRMATIONS', 0)
    before = store.export()
    complete(client, row, 'execute', FLOW, status=409)
    assert store.export() == before


def test_whole_fictional_backup_to_new_empty_root_keeps_exact_snapshots(client, setup, tmp_path):
    person, row = activated(client)
    history = client.get(FLOW + '/cases/' + row['id'] + '/confirmed-history').json()
    package, target = tmp_path / 'private-test-backup.zip', tmp_path / 'restored'
    backup(setup[2], package)
    assert not target.exists()
    restore(package, target)
    restored_app = create_app(target, password=PASSWORD, today=lambda: date(2026, 9, 14))
    restored = TestClient(restored_app, base_url='http://127.0.0.1')
    assert restored.post('/api/login', json={'username': 'admin', 'password': PASSWORD}).status_code == 200
    response = restored.get(FLOW + '/cases/' + row['id'] + '/confirmed-history')
    assert response.status_code == 200, response.text
    assert response.json() == history
    restored.close()


def linked_case(client, code, person, title, materials=None):
    definition = next(item['definition'] for item in client.get(FLOW + '/linked-templates').json()
                      if item['definition']['code'] == code)
    templates = client.get(FLOW + '/templates').json()
    existing = next((item for item in templates if item['data']['definition']['code'] == code), None)
    return case(client, existing or template(client, FLOW, definition), FLOW,
                subject_id=person['id'], title=title, materials=materials or {})


def full_onboarding(client):
    person = upload(client, employee(client))
    flow = linked_case(client, 'B-07-LINKED', person, '虚构逐步入职')
    for field in ('original', 'contract', 'accounts'):
        flow = put_file(client, flow, field, FLOW)
    for step in ('documents', 'arrangements', 'accounts', 'labor_review', 'activate'):
        flow = complete(client, flow, step, FLOW)
    return person, action(client, flow, 'close', FLOW)


def history(client, flow):
    response = client.get(FLOW + '/cases/' + flow['id'] + '/confirmed-history')
    assert response.status_code == 200, response.text
    return response.json()


def review_case(client, person, *, code='TEST-RETAINED-REVIEW', memo='第一轮核对说明'):
    spec = {'code': code, 'name': '虚构当时资料核对', 'purpose': '验证旧确认不是当前办理',
        'materials': [{'key': 'memo', 'label': '核对说明'}],
        'steps': [{'key': 'review', 'title': '核对当时合同依据', 'instructions': '人工对照已保存材料',
                   'materials': ['memo'], 'action': 'people.labor_review'}]}
    return case(client, template(client, FLOW, spec), FLOW, subject_id=person['id'], materials={'memo': memo})


def test_all_native_onboarding_and_departure_actions_keep_exact_transitions_and_step_inputs(client, setup):
    person, onboard = full_onboarding(client)
    original = history(client, onboard)
    assert len(original['employee_snapshots']) == 5
    assert {row['data']['action'] for row in original['employee_snapshots']} == {
        'people.documents', 'people.arrangements', 'people.accounts', 'people.labor_review', 'people.activate'}
    assert {row['data']['workflow_originals'][0]['material_key'] for row in original['employee_snapshots']
            if row['data']['workflow_originals']} == {'original', 'contract', 'accounts'}
    people = setup[1].state.domains['people_admin'].people
    flow = linked_case(client, 'B-09-LINKED', people.get(person['id']), '虚构逐步离职', {'end': '2026-09-14'})
    for field in ('handover', 'accounts', 'archive'):
        flow = put_file(client, flow, field, FLOW)
    for step in ('depart', 'handover', 'accounts', 'archive', 'labor_review', 'finish'):
        if step == 'finish':
            from tests.test_offboarding_settlement import reviewed, check
            current = people.get(person['id'])
            reviewed(client, current)
            assert check(client, current)['ready']
        flow = complete(client, flow, step, FLOW)
    flow = action(client, flow, 'close', FLOW)
    assert len(history(client, flow)['employee_snapshots']) == 6
    assert history(client, onboard) == original
    assert client.get(FLOW + '/cases/' + onboard['id'] + '/archive').status_code == 409
    assert people.get(person['id'])['data']['status'] == 'departed'


def test_invalidated_observation_preserves_old_input_and_original_binding_after_rebind(client, setup):
    first = upload(client, employee(client)); second = upload(client, employee(client))
    flow = complete(client, review_case(client, first), 'review', FLOW)
    old = history(client, flow)['employee_snapshots'][0]
    flow = post(client, FLOW + '/cases/' + flow['id'] + '/binding', command(flow,
        subject_id=second['id'], reason='明确变更本次办理对象，保留此前核对', confirmed=True))
    flow = post(client, FLOW + '/cases/' + flow['id'] + '/materials', command(flow,
        materials={'memo': '第二位员工当时的说明'}, reason='为新对象登记本次核对说明', confirmed=True))
    flow = complete(client, flow, 'review', FLOW)
    flow = action(client, flow, 'cancel', FLOW)
    result = history(client, flow)
    assert result['case_status'] == 'cancelled' and result['case_completed'] is False
    assert len(result['employee_snapshots']) == 2
    assert old in result['employee_snapshots'] and old['data']['workflow_materials'] == {'memo': '第一轮核对说明'}
    assert {row['data']['employee_id'] for row in result['employee_snapshots']} == {first['id'], second['id']}
    assert {item['location'] for item in result['confirmations']} == {'previous', 'current'}
    assert setup[1].state.domains['people_admin'].people.get(first['id'])['data']['status'] == 'onboarding'


def test_reopening_observation_keeps_both_actual_confirmations_without_repeating_employee_changes(client, setup):
    person = upload(client, employee(client))
    flow = complete(client, review_case(client, person), 'review', FLOW)
    old = history(client, flow)['employee_snapshots'][0]
    flow = action(client, flow, 'reopen_step', FLOW, step='review')
    flow = complete(client, flow, 'review', FLOW)
    flow = action(client, flow, 'close', FLOW)
    result = history(client, flow)
    assert old in result['employee_snapshots'] and len(result['employee_snapshots']) == 2
    assert setup[1].state.domains['people_admin'].people.get(person['id']) == person


def test_irreversible_employee_action_still_cannot_be_rebound_or_reexecuted(client, setup):
    person, flow = activated(client)
    result = history(client, flow)
    flow = action(client, flow, 'reopen', FLOW)
    action(client, flow, 'reopen_step', FLOW, step='execute', status=409)
    second = upload(client, employee(client))
    post(client, FLOW + '/cases/' + flow['id'] + '/binding', command(flow,
        subject_id=second['id'], reason='禁止搬移已执行的人事结果', confirmed=True), 409)
    assert history(client, flow)['employee_snapshots'] == result['employee_snapshots']


def test_historical_direct_original_download_is_readonly_and_excludes_later_and_other_employee_files(client, setup):
    person, flow = full_onboarding(client)
    result = history(client, flow)
    store = setup[1].state.domains['people_admin'].people
    later = upload(client, store.get(person['id']), raw=b'Later unrelated employee original')
    other = upload(client, employee(client), raw=b'Another employee unrelated original')
    before = store.export(), setup[1].state.workflows['people'].store.export()
    originals = {item['id']: item for row in result['employee_snapshots']
                 for item in [*row['data']['originals'], *row['data']['workflow_originals']]}
    assert len(originals) == 4
    for ref, metadata in originals.items():
        response = client.get(FLOW + '/cases/' + flow['id'] + '/confirmed-history/originals/' + ref)
        assert response.status_code == 200, response.text
        from hashlib import sha256
        assert sha256(response.content).hexdigest() == metadata['sha256'] == response.headers['x-content-sha256']
    for ref in (later['data']['originals'][-1], other['data']['originals'][0]):
        assert client.get(FLOW + '/cases/' + flow['id'] + '/confirmed-history/originals/' + ref).status_code == 404
    assert before == (store.export(), setup[1].state.workflows['people'].store.export())


def test_corrupted_workflow_original_is_not_substituted_from_newer_employee_materials(client, setup):
    person, flow = full_onboarding(client)
    result = history(client, flow)
    original = next(row['data']['workflow_originals'][0] for row in result['employee_snapshots']
                    if row['data']['workflow_originals'])
    store = setup[1].state.workflows['people'].store
    with store.connect() as db:
        row = store.get(original['id'], db)
        row['data']['content_base64'] = base64.b64encode(b'Changed retained workflow original').decode('ascii')
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(row['data']), row['id']))
    before = store.export()
    assert client.get(FLOW + '/cases/' + flow['id'] + '/confirmed-history').status_code == 409
    assert client.get(FLOW + '/cases/' + flow['id'] + '/confirmed-history/archive').status_code == 409
    assert store.export() == before


@pytest.mark.parametrize('change', ['after-role', 'before-tasks', 'version-gap', 'history-prefix',
    'receipt-actor', 'wrong-action', 'workflow-version', 'observation', 'template', 'material-definition'])
def test_rehashed_snapshot_still_requires_actual_native_semantics(client, setup, change):
    from core.employee_confirmation import confirmation_digest
    person, flow = activated(client)
    people = setup[1].state.domains['people_admin'].people
    workflow = setup[1].state.workflows['people'].store
    ref = receipt(flow)['employee_snapshot']
    snapshot = people.get(ref['id']); data = snapshot['data']
    if change == 'after-role': data['after']['data']['role'] = '被篡改的旧岗位'
    elif change == 'before-tasks': data['before']['data']['tasks']['核对入职资料'] = False
    elif change == 'version-gap':
        data['after']['version'] += 1; data['receipt']['version'] += 1
        receipt(flow)['version'] += 1; ref['version'] += 1
    elif change == 'history-prefix': data['after']['data']['workflow_history'].insert(0, {'action': 'invented'})
    elif change == 'receipt-actor': data['receipt']['actor'] = 'different-actor'
    elif change == 'wrong-action': data['action'] = 'people.finish'
    elif change == 'workflow-version': data['workflow_version_before'] += 1
    elif change == 'observation': data['receipt']['observational'] = True
    elif change == 'template': data['template_revision'] += 1
    else: data['material_definitions'] = [{'key': 'invented', 'kind': 'text', 'label': '不存在的材料'}]
    ref['sha256'] = confirmation_digest(data)
    with people.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), snapshot['id']))
    with workflow.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(flow['data']), flow['id']))
    before = people.export(), workflow.export()
    assert client.get(FLOW + '/cases/' + flow['id'] + '/confirmed-history').status_code == 409
    assert before == (people.export(), workflow.export())
