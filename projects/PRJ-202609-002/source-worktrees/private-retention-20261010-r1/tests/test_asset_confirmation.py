"""A later asset return/loan must not manufacture the facts of an earlier SOP confirmation."""
from copy import deepcopy
from uuid import uuid4
from urllib.parse import quote
import base64

import pytest
from core.store import encoded
from tests.test_flows import available, active, request
from tests.test_workflows import template, case, complete, action, command, post
from tests.test_workflow_evidence import business_spec, put_file

BASE = '/api/workflows/admin'


def original(client, row, raw=b'Fictional initial asset original only'):
    result = client.post('/api/admin/assets/' + row['id'] + '/originals', content=raw,
        headers={'content-type': 'application/octet-stream', 'x-command-key': str(uuid4()),
            'x-record-version': str(row['version']), 'x-file-name': quote('测试物品依据.txt'),
            'x-change-reason': quote('仅隔离虚构物品凭据')})
    assert result.status_code == 200, result.text
    return result.json()


def loaned(client, setup, workflow_original=True):
    person = active(client)
    asset = original(client, available(client))
    spec = {'code': 'TEST-ASSET-CONFIRMATION', 'name': '虚构资产领用确认', 'purpose': '验证当时事实留存',
        'materials': [{'key': 'employee', 'label': '领用同事'}, {'key': 'original', 'label': '交接原件', 'kind': 'file'}],
        'steps': [{'key': 'loan', 'title': '核对并登记领用', 'instructions': '对照虚构原件人工确认',
            'action': 'admin.loan', 'materials': ['employee', 'original'], 'action_input': 'employee'}]}
    row = case(client, template(client, BASE, spec), BASE, subject_id=asset['id'],
        materials={'employee': person['id']})
    if workflow_original:
        row = put_file(client, row, 'original', BASE)
    before = deepcopy(asset)
    completed = complete(client, row, 'loan', BASE)
    return before, person, row, completed


def history(client, row, status=200):
    response = client.get(BASE + '/cases/' + row['id'] + '/confirmed-asset-history')
    assert response.status_code == status, response.text
    return response.json()


def test_asset_sop_pins_exact_before_after_and_direct_originals(client, setup):
    before, person, pending, row = loaned(client, setup)
    receipt = row['data']['steps']['loan']['result']['business']
    ref = receipt['asset_snapshot']
    store = setup[1].state.domains['people_admin'].admin
    snapshot = store.get(ref['id'])
    assert snapshot['data']['before'] == before
    assert snapshot['data']['after'] == store.get(before['id'])
    assert snapshot['data']['workflow_materials']['employee'] == person['id']
    assert snapshot['data']['workflow_originals'][0]['id'] == pending['data']['materials']['original']
    assert snapshot['data']['asset_originals'][0]['id'] == before['data']['originals'][0]
    assert snapshot['data']['eligible_employee'] == {key: person[key] for key in ('id', 'version')} | {
        key: person['data'][key] for key in ('code', 'name', 'status')}
    assert 'tasks' not in snapshot['data']['eligible_employee'] and 'employee_original' not in str(snapshot)


def test_later_asset_return_keeps_old_history_without_weakening_current_guard(client, setup):
    before, person, _, row = loaned(client, setup)
    row = action(client, row, 'close', BASE)
    store = setup[1].state.domains['people_admin'].admin
    retained = deepcopy(store.list('asset_workflow_snapshot'))
    item = store.get(before['id'])
    returned = post(client, '/api/admin/records/' + item['id'] + '/return',
        command(item, confirmed=True, note='已核对虚构物品实际归还'))
    assert returned['data']['employee_id'] is None and returned['data']['status'] == 'available'
    people_before, admin_before = setup[1].state.domains['people_admin'].people.export(), store.export()
    workflow_before = setup[1].state.workflows['admin'].store.export()
    answer = history(client, row)
    assert answer['historical_only'] and not answer['current_asset_validated']
    assert answer['case_status'] == 'completed'
    assert answer['asset_snapshots'] == retained and retained
    assert answer['asset_snapshots'][0]['data']['after']['data']['employee_id'] == person['id']
    assert store.export() == admin_before and setup[1].state.workflows['admin'].store.export() == workflow_before
    assert setup[1].state.domains['people_admin'].people.export() == people_before
    assert client.get(BASE + '/cases/' + row['id'] + '/archive').status_code == 409


def test_asset_history_has_no_missing_legacy_backfill(client, setup):
    before, _, _, row = loaned(client, setup)
    store = setup[1].state.workflows['admin'].store
    record = store.get(row['id'])
    record['data']['steps']['loan']['result']['business'].pop('asset_snapshot', None)
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(record['data']), row['id']))
    before_export = setup[1].state.domains['people_admin'].admin.export()
    history(client, row, 409)
    assert setup[1].state.domains['people_admin'].admin.export() == before_export


def test_exact_replay_leaves_one_asset_snapshot(client, setup):
    person, asset = active(client), original(client, available(client))
    spec = business_spec('admin.loan')
    spec['materials'] = [{'key': 'employee', 'label': '领用员工'}]
    spec['steps'][0].update(action_input='employee', materials=['employee'])
    row = case(client, template(client, BASE, spec), BASE, subject_id=asset['id'], materials={'employee': person['id']})
    body = command(row, action='complete_step', step='execute', note='已核对虚构交接', confirmed=True,
        evidence=[{'description': '仅隔离核对依据'}])
    first = post(client, BASE + '/cases/' + row['id'] + '/action', body)
    assert post(client, BASE + '/cases/' + row['id'] + '/action', body) == first
    assert len(setup[1].state.domains['people_admin'].admin.list('asset_workflow_snapshot')) == 1


def test_failed_workflow_commit_rolls_back_asset_and_snapshot(client, setup, monkeypatch):
    person, asset = active(client), original(client, available(client))
    spec = business_spec('admin.loan')
    spec['materials'] = [{'key': 'employee', 'label': '领用员工'}]
    spec['steps'][0].update(action_input='employee', materials=['employee'])
    row = case(client, template(client, BASE, spec), BASE, subject_id=asset['id'], materials={'employee': person['id']})
    engine = setup[1].state.workflows['admin']
    event = engine.store.event
    def fail(db, identifier, event_name, version):
        if event_name == 'case.complete_step':
            raise ValueError('隔离测试模拟协调提交失败')
        return event(db, identifier, event_name, version)
    monkeypatch.setattr(engine.store, 'event', fail)
    before = setup[1].state.domains['people_admin'].admin.export()
    complete(client, row, 'execute', BASE, status=422)
    assert setup[1].state.domains['people_admin'].admin.export() == before
    assert engine.store.get(row['id'])['version'] == row['version']


@pytest.mark.parametrize('field', ['after-status', 'after-person', 'old-source', 'receipt-note', 'step-input', 'workflow-original'])
def test_rehashed_asset_snapshot_semantic_changes_are_rejected(client, setup, field):
    before, person, pending, row = loaned(client, setup)
    from core.employee_confirmation import confirmation_digest
    store = setup[1].state.domains['people_admin'].admin
    workflow = setup[1].state.workflows['admin'].store
    receipt = row['data']['steps']['loan']['result']['business']
    saved = store.get(receipt['asset_snapshot']['id'])
    data = saved['data']
    if field == 'after-status': data['after']['data']['status'] = 'available'
    if field == 'after-person': data['after']['data']['employee_id'] = str(uuid4())
    if field == 'old-source': data['after']['data']['title'] = '偷偷改写原资产名称'
    if field == 'receipt-note': data['note'] = '另一个说明'
    if field == 'step-input': data['workflow_materials']['employee'] = str(uuid4())
    if field == 'workflow-original': data['workflow_originals'][0]['material_key'] = 'employee'
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), saved['id']))
    record = workflow.get(row['id'])
    record['data']['steps']['loan']['result']['business']['asset_snapshot']['sha256'] = confirmation_digest(data)
    with workflow.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(record['data']), row['id']))
    history(client, row, 409)


def test_asset_history_rejects_corrupt_direct_original(client, setup):
    before, _, _, row = loaned(client, setup)
    store = setup[1].state.domains['people_admin'].admin
    original_record = store.get(before['data']['originals'][0])
    original_record['data']['content_base64'] = base64.b64encode(b'different').decode('ascii')
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original_record['data']), original_record['id']))
    history(client, row, 409)


def test_current_loan_rejects_ineligible_employee_without_retention(client, setup):
    from tests.test_flows import employee
    person, asset = employee(client), original(client, available(client))
    spec = business_spec('admin.loan')
    spec['materials'] = [{'key': 'employee', 'label': '领用员工'}]
    spec['steps'][0].update(action_input='employee', materials=['employee'])
    row = case(client, template(client, BASE, spec), BASE, subject_id=asset['id'], materials={'employee': person['id']})
    before = setup[1].state.domains['people_admin'].admin.export()
    complete(client, row, 'execute', BASE, status=409)
    assert setup[1].state.domains['people_admin'].admin.export() == before


def existing_template(client, specification):
    available_rows = client.get(BASE + '/templates')
    assert available_rows.status_code == 200
    old = next((item for item in available_rows.json() if item['data']['definition']['code'] == specification['code']), None)
    return old or template(client, BASE, specification)


def test_builtin_loan_return_and_new_loan_keep_three_independent_confirmations(client, setup):
    starters = client.get(BASE + '/linked-templates')
    assert starters.status_code == 200
    templates = {item['definition']['code']: existing_template(client, item['definition'])
        for item in starters.json() if item['definition']['code'] in {'B-11-LOAN', 'B-11-RETURN'}}
    first_person, second_person = active(client), active(client)
    asset = original(client, available(client))
    store = setup[1].state.domains['people_admin'].admin
    cases, retained = [], []
    for code, person, action_key in [('B-11-LOAN', first_person, 'loan'),
        ('B-11-RETURN', None, 'return'), ('B-11-LOAN', second_person, 'loan')]:
        current = store.get(asset['id'])
        row = case(client, templates[code], BASE, subject_id=current['id'],
            materials={'employee': person['id']} if person else {})
        row = put_file(client, row, 'original', BASE)
        row = complete(client, row, 'check', BASE)
        row = complete(client, row, action_key, BASE)
        row = action(client, row, 'close', BASE)
        saved = history(client, row)['asset_snapshots']
        assert len(saved) == 1 and saved[0]['data']['before'] == current
        retained.append(deepcopy(saved))
        cases.append(row)
    assert store.get(asset['id'])['data']['employee_id'] == second_person['id']
    for row, saved in zip(cases, retained, strict=True):
        assert history(client, row)['asset_snapshots'] == saved
    assert retained[0][0]['data']['after']['data']['employee_id'] == first_person['id']
    assert retained[1][0]['data']['after']['data']['employee_id'] is None
    assert retained[2][0]['data']['after']['data']['employee_id'] == second_person['id']
    assert client.get(BASE + '/cases/' + cases[0]['id'] + '/archive').status_code == 409
    assert client.get(BASE + '/cases/' + cases[1]['id'] + '/archive').status_code == 409
    assert len(store.list('asset_workflow_snapshot')) == 3


@pytest.mark.parametrize('actions', [('admin.approve', 'admin.fulfill'), ('admin.reject', 'admin.archive')])
def test_request_receive_and_rejected_archive_have_exact_retained_transitions(client, setup, actions):
    item = original(client, request(client))
    store = setup[1].state.domains['people_admin'].admin
    for action_name in actions:
        before = store.get(item['id'])
        row = case(client, existing_template(client, business_spec(action_name)), BASE, subject_id=item['id'])
        row = complete(client, row, 'execute', BASE)
        row = action(client, row, 'close', BASE)
        saved = history(client, row)['asset_snapshots']
        assert len(saved) == 1 and saved[0]['data']['before'] == before
        assert saved[0]['data']['after'] == store.get(item['id'])
        assert saved[0]['data']['eligible_employee'] is None
    assert len(store.list('asset_workflow_snapshot')) == 2


def test_new_unrelated_asset_original_is_excluded_from_previous_confirmation(client, setup):
    before, _, _, row = loaned(client, setup)
    frozen = history(client, row)
    store = setup[1].state.domains['people_admin'].admin
    updated = original(client, store.get(before['id']), raw=b'Fictional later asset original, not old handover')
    assert len(updated['data']['originals']) == 2
    assert history(client, row) == frozen
    assert frozen['asset_snapshots'][0]['data']['asset_originals'][0]['id'] == before['data']['originals'][0]
    assert updated['data']['originals'][-1] not in str(frozen)


def test_asset_confirmation_keeps_only_minimal_then_employee_not_current_HR(client, setup):
    before, person, _, row = loaned(client, setup)
    frozen = history(client, row)
    from tests.test_employment import assignment_body, upload as employee_original
    with_basis = employee_original(client, person)
    updated = post(client, '/api/people/employment/' + person['id'] + '/assignment', assignment_body(with_basis))
    assert updated['data']['role'] != person['data']['role']
    assert history(client, row) == frozen
    minimal = frozen['asset_snapshots'][0]['data']['eligible_employee']
    assert set(minimal) == {'id', 'version', 'code', 'name', 'status'} and minimal['version'] == person['version']
    assert updated['data']['role'] not in str(frozen)


def test_asset_confirmation_history_requires_login_without_record_mutation(client, setup):
    _, _, _, row = loaned(client, setup)
    before = setup[1].state.domains['people_admin'].admin.export()
    client.cookies.clear()
    assert client.get(BASE + '/cases/' + row['id'] + '/confirmed-asset-history').status_code == 401
    assert setup[1].state.domains['people_admin'].admin.export() == before


def test_asset_confirmation_has_no_other_case_or_people_domain_entry(client, setup):
    _, _, _, row = loaned(client, setup)
    assert client.get('/api/workflows/people/cases/' + row['id'] + '/confirmed-asset-history').status_code == 404
    assert client.get(BASE + '/cases/' + str(uuid4()) + '/confirmed-asset-history').status_code == 404


def test_confirmation_capacity_refuses_entire_loan_without_cleanup(client, setup):
    person, item = active(client), original(client, available(client))
    spec = business_spec('admin.loan')
    spec['materials'] = [{'key': 'employee', 'label': '领用员工'}]
    spec['steps'][0].update(action_input='employee', materials=['employee'])
    row = case(client, template(client, BASE, spec), BASE, subject_id=item['id'], materials={'employee': person['id']})
    store = setup[1].state.domains['people_admin'].admin
    with store.connect() as db:
        for index in range(200):
            db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',
                (str(uuid4()), 'asset_workflow_snapshot', 1, encoded({'case_id': row['id'], 'synthetic_capacity_fixture': index})))
    before = store.export()
    workflow = setup[1].state.workflows['admin'].store.export()
    complete(client, row, 'execute', BASE, status=409)
    assert store.export() == before and setup[1].state.workflows['admin'].store.export() == workflow
    assert len(store.list('asset_workflow_snapshot')) == 200
