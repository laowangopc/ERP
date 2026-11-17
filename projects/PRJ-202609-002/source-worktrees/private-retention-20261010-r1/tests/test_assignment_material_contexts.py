"""Target-job materials must be explicitly reviewed before a change can take effect."""
from copy import deepcopy
from datetime import date
import pytest
from core.store import encoded
from tests.test_flows import active, material_plan, cmd, post, key
from tests.test_employment import upload, assignment_body
from tests.test_employee_materials import requirement

BASE = '/api/people/employment/'


def target_employee(client):
    row = upload(client, active(client))
    return material_plan(client, row, [requirement(key='target', label='新岗位核准安排',
        stages=['assignment', 'record'], when={'role': '测试新岗位'})])


def prepare(client, row, **fields):
    return post(client, BASE+row['id']+'/materials/assignment-contexts',
                assignment_body(row, **{'effective_on': '2026-10-01', **fields}))


def context(row):
    return max(row['data']['assignment_material_contexts'].values(), key=lambda c: c['at'])


def target_decide(client, row, action='accept', **fields):
    return post(client, BASE+row['id']+'/materials/target', cmd(row, action=action,
        context_id=context(row)['id'], note='核对新岗位普通材料', confirmed=True, **fields))


def commit(client, row, **fields):
    ctx = context(row)
    values = {**ctx['after'], 'effective_on': ctx['effective_on'],
        'approval_reference': ctx['approval_reference'], 'evidence_ids': ctx['evidence_ids'],
        'material_context_id': ctx['id'], **fields}
    return post(client, BASE+row['id']+'/assignment', assignment_body(row, **values))


def test_current_not_applicable_cannot_bypass_target_job_missing_material(client):
    row = target_employee(client)
    detail = client.get(BASE+row['id']+'/materials?stage=assignment').json()
    assert detail['assessment']['ready'] and detail['assessment']['items'][0]['status'] == 'not_applicable'
    before = deepcopy(row)
    post(client, BASE+row['id']+'/assignment', assignment_body(row, effective_on='2026-10-01'), 409)
    assert client.get(BASE+row['id']).json()['employee'] == before


def test_target_context_is_owned_read_only_view_and_does_not_change_current_facts(client, setup):
    row = target_employee(client)
    old_role = row['data']['role']
    original_entry = deepcopy(row['data']['material_catalog']['entries']['target'])
    row = prepare(client, row)
    assert row['data']['role'] == old_role
    assert row['data']['material_catalog']['entries']['target'] == original_entry
    ctx = context(row)
    assert ctx['actor'] == 'admin' and ctx['status'] == 'prepared'
    before = setup[1].state.domains['people_admin'].people.export()
    view = client.get(BASE+row['id']+'/materials?context_id='+ctx['id'])
    assert view.status_code == 200, view.text
    assert view.json()['context']['after']['role'] == '测试新岗位'
    assert not view.json()['assessment']['ready']
    assert setup[1].state.domains['people_admin'].people.export() == before


def test_target_upload_accept_schedule_and_effective_adoption_preserve_old_receipt(client, setup):
    row = prepare(client, target_employee(client))
    current_before = deepcopy(row['data']['material_catalog']['entries']['target'])
    row = target_decide(client, row, original_id=row['data']['originals'][-1])
    assert row['data']['material_catalog']['entries']['target'] == current_before
    row = commit(client, row)
    assert row['data']['role'] == '测试运营'
    event = row['data']['employment_history'][-1]
    assert event['status'] == 'scheduled' and event['material_context_id'] == context(row)['id']
    service = setup[1].state.domains['people_admin']
    service.employment.today = lambda: date(2026, 10, 1)
    service.employment.advance()
    latest = service.people.get(row['id'])
    assert latest['data']['role'] == '测试新岗位'
    assert latest['data']['employment_history'][-1]['status'] == 'applied'
    assert context(latest)['status'] == 'applied'
    entry = latest['data']['material_catalog']['entries']['target']
    assert entry['decision'] == 'accepted' and entry['history'][-1]['action'] == 'assignment_adopt'
    assert entry['history'][-1]['previous']['decision'] == current_before['decision']
    with service.people.connect() as db:
        assert service.materials.assessment(latest, 'record', db)['ready']


def test_target_followup_is_visible_to_native_reminder_and_agent(client):
    row = prepare(client, target_employee(client))
    row = target_decide(client, row, 'followup', responsible='测试新岗位经办人', due='2026-09-14')
    notices = post(client, '/api/reminders/people/refresh', {})
    matching = [n for n in notices if n['data'].get('step') == 'material_context_'+context(row)['id']+'_target']
    assert len(matching) == 1 and matching[0]['data']['status'] == 'open'
    answer = post(client, '/api/agents/people/ask', {'question': '员工材料有哪些缺件', 'synthetic': True})
    assert '新岗位核准安排' in answer['answer'] and '测试新岗位经办人' in answer['answer']


@pytest.mark.parametrize('fields', [
    {'role': '测试另一岗位'}, {'department': '测试另一个部门'},
    {'location': '测试另一地点'}, {'effective_on': '2026-10-02'},
    {'approval_reference': '不同批准依据'},
])
def test_target_decision_binding_mismatch_is_atomic(client, setup, fields):
    row = prepare(client, target_employee(client))
    row = target_decide(client, row, original_id=row['data']['originals'][-1])
    ctx = context(row)
    store = setup[1].state.domains['people_admin'].people
    before = store.export()
    body = assignment_body(row, **{**ctx['after'], 'effective_on': ctx['effective_on'],
        'approval_reference': ctx['approval_reference'], 'evidence_ids': ctx['evidence_ids'],
        'material_context_id': ctx['id'], **fields})
    post(client, BASE+row['id']+'/assignment', body, 409)
    assert store.export() == before


def test_target_ownership_original_ownership_and_proof_binding(client, setup):
    row = prepare(client, target_employee(client))
    other = prepare(client, target_employee(client))
    ctx = context(row)
    store = setup[1].state.domains['people_admin'].people
    before = store.export()
    post(client, BASE+row['id']+'/materials/target', cmd(row, action='accept',
        context_id=ctx['id'], original_id=other['data']['originals'][-1],
        note='不能借用其他员工原件', confirmed=True), 404)
    assert client.get(BASE+row['id']+'/materials?context_id='+context(other)['id']).status_code == 404
    assert store.export() == before
    row = target_decide(client, row, original_id=row['data']['originals'][-1])
    row = upload(client, row, raw=b'Fictional second job approval')
    before = store.export()
    post(client, BASE+row['id']+'/assignment', assignment_body(row,
        effective_on=ctx['effective_on'], material_context_id=ctx['id']), 409)
    assert store.export() == before
    planned = commit(client, row)
    assert planned['data']['employment_history'][-1]['evidence_ids'] == ctx['evidence_ids']


def test_target_cancel_preserves_receipts_and_closes_followup(client):
    row = prepare(client, target_employee(client))
    row = target_decide(client, row, 'followup', responsible='测试经办人', due='2026-09-14')
    notices = post(client, '/api/reminders/people/refresh', {})
    target = next(n for n in notices if n['data'].get('step') == 'material_context_'+context(row)['id']+'_target')
    prior = deepcopy(context(row))
    row = post(client, BASE+row['id']+'/materials/assignment-contexts/'+prior['id']+'/cancel',
        cmd(row, note='取消尚未登记的虚构调岗', confirmed=True))
    assert context(row)['status'] == 'cancelled'
    assert context(row)['entries'] == prior['entries']
    assert not row['data'].get('employment_history')
    view = client.get(BASE+row['id']+'/materials?context_id='+prior['id']).json()
    assert not view['assessment']['ready'] and view['context']['entries'] == prior['entries']
    notices = post(client, '/api/reminders/people/refresh', {})
    assert next(n for n in notices if n['id'] == target['id'])['data']['status'] == 'closed'
    post(client, BASE+row['id']+'/materials/target', cmd(row, action='reopen', context_id=prior['id'],
        note='不能修改已经撤销的核对', confirmed=True), 409)


def test_used_context_cancel_must_go_through_assignment_plan(client):
    row = prepare(client, target_employee(client))
    row = target_decide(client, row, original_id=row['data']['originals'][-1])
    row = commit(client, row)
    ctx = deepcopy(context(row)); event = deepcopy(row['data']['employment_history'][-1])
    post(client, BASE+row['id']+'/materials/assignment-contexts/'+ctx['id']+'/cancel',
        cmd(row, note='不能单独撤销已使用核对', confirmed=True), 409)
    row = post(client, BASE+row['id']+'/assignments/'+event['id']+'/cancel',
        cmd(row, note='已核准撤销待生效计划', confirmed=True))
    assert context(row)['status'] == 'cancelled'
    assert context(row)['entries'] == ctx['entries']
    assert row['data']['role'] == '测试运营'
    assert row['data']['employment_history'][-1]['status'] == 'cancelled'


@pytest.mark.parametrize('change', ['reopen', 'catalog', 'original'])
def test_scheduled_target_change_blocks_effective_action_without_auto_resume(client, setup, change):
    row = prepare(client, target_employee(client))
    row = target_decide(client, row, original_id=row['data']['originals'][-1])
    row = commit(client, row)
    service = setup[1].state.domains['people_admin']
    if change == 'reopen':
        row = target_decide(client, row, 'reopen')
    elif change == 'catalog':
        row = material_plan(client, row, [requirement(key='target', label='变更后的新岗位材料',
            stages=['assignment', 'record'], when={'role': '测试新岗位'})])
    else:
        with service.people.connect() as db:
            original = service.people.get(row['data']['originals'][-1], db)
            original['data']['content_base64'] = '!changed!'
            db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original['id']))
    role = row['data']['role']; current = deepcopy(row['data']['material_catalog'])
    service.employment.today = lambda: date(2026, 10, 1)
    service.employment.advance()
    blocked = service.people.get(row['id'])
    assert blocked['data']['role'] == role and blocked['data']['material_catalog'] == current
    assert blocked['data']['employment_history'][-1]['status'] == 'blocked'
    assert context(blocked)['status'] == 'used'
    if change == 'reopen':
        fixed = target_decide(client, blocked, original_id=blocked['data']['originals'][-1])
        service.employment.advance()
        assert service.people.get(row['id']) == fixed


def test_applied_context_history_remains_read_only_after_catalog_change(client):
    row = prepare(client, target_employee(client), effective_on='2026-09-14')
    row = target_decide(client, row, original_id=row['data']['originals'][-1])
    row = commit(client, row)
    ctx = deepcopy(context(row))
    row = material_plan(client, row, [requirement(key='different', label='新版本材料清单')])
    view = client.get(BASE+row['id']+'/materials?context_id='+ctx['id'])
    assert view.status_code == 200 and view.json()['context'] == ctx
    assert view.json()['assessment']['status'] == 'context_stale'
    post(client, BASE+row['id']+'/materials/target', cmd(row, action='reopen', context_id=ctx['id'],
        note='不能改写已生效历史', confirmed=True), 404)
    assert client.get(BASE+row['id']).json()['employee'] == row


def test_target_agent_is_read_only_and_does_not_call_configured_model(tmp_path):
    from tests.test_local_workflow_model import workbench
    calls = []
    def forbidden(request):
        calls.append(request)
        raise AssertionError('Target HR materials cannot be sent to the model')
    client, app = workbench(tmp_path, forbidden)
    row = prepare(client, target_employee(client))
    row = target_decide(client, row, 'followup', responsible='测试目标负责人', due='2026-09-14')
    store = app.state.domains['people_admin'].people
    before = store.export()
    response = post(client, '/api/agents/people/ask', {'question': '员工材料还缺什么？',
        'record_id': row['id'], 'synthetic': True})
    assert response['mode'] == 'deterministic-local' and response['model'] is None
    assert response['mutated'] is False and response['model_summary'] is None
    assert any(item.get('context_id') == context(row)['id'] for item in response['evidence'])
    assert '测试目标负责人' in response['answer'] and not calls
    assert store.export() == before


def test_target_preparation_replay_stale_version_and_required_confirmation(client, setup):
    row = target_employee(client)
    body = assignment_body(row, effective_on='2026-10-01')
    path = BASE+row['id']+'/materials/assignment-contexts'
    updated = post(client, path, body)
    assert post(client, path, body) == updated
    before = setup[1].state.domains['people_admin'].people.export()
    post(client, path, {**body, 'note': '改写相同命令的内容'}, 409)
    post(client, path, {**body, 'key': key()}, 409)
    post(client, path, {**body, 'key': key(), 'version': updated['version'], 'confirmed': False}, 422)
    assert setup[1].state.domains['people_admin'].people.export() == before


@pytest.mark.parametrize('scope', ['current', 'historical'])
def test_correction_context_adopts_current_only_and_keeps_prior_decision(client, scope):
    from tests.test_assignment_corrections import applied, correction, correct
    row = applied(client)
    root = deepcopy(row['data']['employment_history'][0])
    if scope == 'historical':
        row = post(client, BASE+row['id']+'/assignment', assignment_body(row, role='测试后续岗位'))
    row = material_plan(client, row, [requirement(key='target', label='更正后的岗位安排',
        stages=['assignment', 'record'], when={'role':'测试更正后岗位'})])
    original_role = row['data']['role']; current = deepcopy(row['data']['material_catalog'])
    body = correction(row, root, scope=scope)
    row = post(client, BASE+row['id']+'/materials/assignment-contexts',
        {**body, 'correction_event_id': root['id']})
    row = target_decide(client, row, original_id=row['data']['originals'][-1])
    updated = correct(client, row, {**correction(row, root, scope=scope),
        'material_context_id':context(row)['id']}, target=root)
    assert updated['data']['employment_history'][0] == root
    assert context(updated)['status'] == 'applied'
    assert context(updated)['historical'] is (scope == 'historical')
    if scope == 'historical':
        assert updated['data']['role'] == original_role
        assert updated['data']['material_catalog'] == current
    else:
        assert updated['data']['role'] == '测试更正后岗位'
        assert updated['data']['material_catalog']['entries']['target']['decision'] == 'accepted'


def test_former_employee_historical_context_never_reactivates(client):
    from tests.test_assignment_corrections import applied, correction, correct
    row = applied(client); root = row['data']['employment_history'][0]
    row = post(client, '/api/people/records/'+row['id']+'/depart',
        cmd(row, end='2026-09-14', confirmed=True))
    row = material_plan(client, row, [requirement(key='target', label='历史更正材料',
        stages=['assignment'], when={'role':'测试更正后岗位'})])
    row = post(client, BASE+row['id']+'/materials/assignment-contexts',
        {**correction(row, root, scope='historical'), 'correction_event_id':root['id']})
    row = target_decide(client, row, original_id=row['data']['originals'][-1])
    prior = deepcopy(row['data']['material_catalog'])
    updated = correct(client, row, {**correction(row, root, scope='historical'),
        'material_context_id':context(row)['id']})
    assert updated['data']['status'] == row['data']['status']
    assert updated['data']['role'] == row['data']['role']
    assert updated['data']['material_catalog'] == prior


def test_target_capacity_conflict_blocks_plan_without_partial_adoption(client, setup):
    from people_domain.employee_materials import seal_entry
    row = prepare(client, target_employee(client))
    row = target_decide(client, row, original_id=row['data']['originals'][-1])
    row = commit(client, row)
    service = setup[1].state.domains['people_admin']
    data = deepcopy(row['data'])
    entry = data['material_catalog']['entries']['target']
    entry['history'] = [{'action':'reopen','note':'虚构已归档核对记录'} for _ in range(100)]
    seal_entry(entry)
    with service.people.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    service.employment.today = lambda: date(2026, 10, 1)
    service.employment.advance()
    latest = service.people.get(row['id'])
    assert latest['data']['employment_history'][-1]['status'] == 'blocked'
    assert latest['data']['material_catalog'] == data['material_catalog']
    assert latest['data']['role'] == data['role'] and context(latest)['status'] == 'used'


def test_target_context_tamper_is_rejected_even_if_requirement_seal_is_recomputed(client, setup):
    from people_domain.employee_materials import seal_entry
    row = prepare(client, target_employee(client))
    service = setup[1].state.domains['people_admin']
    data = deepcopy(row['data']); ctx = context(row)
    altered = data['assignment_material_contexts'][ctx['id']]
    altered['requirements'][0]['required'] = False
    seal_entry(altered)
    with service.people.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    detail = client.get(BASE+row['id']+'/materials?context_id='+ctx['id'])
    assert detail.status_code == 200 and not detail.json()['assessment']['ready']
    current = service.people.get(row['id']); before = service.people.export()
    post(client, BASE+row['id']+'/assignment', assignment_body(current,
        effective_on=ctx['effective_on'], material_context_id=ctx['id']), 409)
    assert service.people.export() == before


def test_target_preparation_concurrency_auth_and_csrf(client, setup):
    from concurrent.futures import ThreadPoolExecutor
    from fastapi.testclient import TestClient
    row = target_employee(client); path = BASE+row['id']+'/materials/assignment-contexts'
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(path, json=assignment_body(row,
            effective_on='2026-10-01')), range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    current = setup[1].state.domains['people_admin'].people.get(row['id'])
    assert len(current['data']['assignment_material_contexts']) == 1
    before = setup[1].state.domains['people_admin'].people.export()
    body = assignment_body(current, effective_on='2026-10-01')
    client.headers.pop('x-csrf-token')
    assert client.post(path, json=body).status_code == 403
    anonymous = TestClient(setup[1], base_url='http://127.0.0.1')
    assert anonymous.post(path, json=body).status_code == 401
    assert setup[1].state.domains['people_admin'].people.export() == before


def test_target_cold_backup_restore_retains_context_and_effective_adoption(client, setup, tmp_path):
    from deploy.recovery import backup, restore
    from app import create_app
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD
    row = prepare(client, target_employee(client))
    row = target_decide(client, row, original_id=row['data']['originals'][-1])
    row = commit(client, row)
    before = setup[1].state.domains['people_admin'].people.export()
    archive = tmp_path/'target-cold.zip'; backup(setup[2], archive)
    root = tmp_path/'target-restored'; restore(archive, root)
    app = create_app(root, password=PASSWORD, today=lambda:date(2026, 9, 14))
    service = app.state.domains['people_admin']
    assert service.people.export() == before
    service.employment.today = lambda:date(2026, 10, 1)
    service.employment.advance()
    result = service.people.get(row['id'])
    assert result['data']['role'] == '测试新岗位' and context(result)['status'] == 'applied'
    assert result['data']['material_catalog']['entries']['target']['decision'] == 'accepted'
