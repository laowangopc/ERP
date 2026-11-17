"""Employment facts require human approval and original evidence, including future changes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from core.store import Store, encoded
from people_domain.employment import AssignmentDecision, Employment
from tests.test_flows import active, employee, post, cmd, completion, key, tasks, material_plan
from app import create_app


BASE = '/api/people/employment/'


def upload(client, row, raw=b'Fictional approved decision', name='测试核准依据.txt', status=200, command_key=None):
    response = client.post(BASE + row['id'] + '/originals', content=raw, headers={
        'content-type': 'application/octet-stream', 'x-command-key': command_key or key(),
        'x-record-version': str(row['version']), 'x-file-name': quote(name), 'x-change-reason': quote('上传已核对的虚构依据')})
    assert response.status_code == status, response.text
    return response.json()


def decision(row, **fields):
    return cmd(row, effective_on='2026-09-14', note='已人工核对并批准此决定',
               approval_reference='测试批准记录 APPROVAL-01', evidence_ids=row['data']['originals'][-1:], confirmed=True, **fields)


def probation(client, row, name='confirm', **fields):
    return post(client, BASE + row['id'] + '/probation', decision(row, decision=name, evaluation='已按岗位要求完成评价', **fields))


def assignment_body(row, **fields):
    return {**decision(row, role='测试新岗位', department='测试研发部', location='测试办公室'), **fields}


def native_scan(client):
    return post(client, '/api/reminders/people/refresh', {})


def test_probation_original_confirm_closes_native_due_and_checks(client, setup):
    row = upload(client, active(client))
    notices = native_scan(client)
    native = next(n for n in notices if n['data']['source_type'] == 'employee')
    assert native['data']['due'] == '2026-09-30'
    assert native['data']['level'] == 'upcoming' and native['data']['status'] == 'open'
    post(client, '/api/reminders/people/' + native['id'] + '/action?source=employee', cmd(native, action='read'))
    assert client.get('/api/people/checks').json()
    row = probation(client, row)
    assert row['data']['probation_status'] == 'confirmed'
    assert row['data']['employment_history'][0]['actor'] == 'admin'
    checks = client.get('/api/people/checks').json()
    assert len(checks) == 1 and '劳动合同' in checks[0]['message']
    assert native_scan(client)[0]['data']['status'] == 'closed'
    post(client, BASE + row['id'] + '/probation', decision(row, decision='confirm', evaluation='不能重复转正'), 409)
    assert len(client.get('/api/people/records').json()) == 1
    assert len(client.get('/api/workflows/people/subjects').json()) == 1
    assert len(setup[1].state.domains['people_admin'].people.list('employee_original')) == 1


def test_extension_requires_review_and_reschedules_native_reminder(client):
    row = upload(client, active(client))
    old_notice = native_scan(client)[0]
    post(client, BASE + row['id'] + '/probation', decision(row, decision='extend', evaluation='记录已核准日期', new_end='2026-11-30'), 422)
    row = probation(client, row, 'extend', new_end='2026-11-30', compliance_reference='测试专业复核记录 LAW-01')
    notice = native_scan(client)[0]
    assert notice['id'] == old_notice['id'] and notice['data']['status'] == 'scheduled'
    assert notice['data']['due'] == '2026-11-30'
    history = row['data']['employment_history'][0]
    assert history['before']['probation_end'] == '2026-09-30'
    assert history['after']['probation_end'] == '2026-11-30'
    assert history['compliance_reference'] == '测试专业复核记录 LAW-01'


def test_immediate_assignment_keeps_prior_facts_and_evidence(client):
    row = upload(client, active(client))
    previous = row['data']['role']
    body = assignment_body(row)
    updated = post(client, BASE + row['id'] + '/assignment', body)
    assert post(client, BASE + row['id'] + '/assignment', body) == updated
    assert updated['data']['role'] == '测试新岗位'
    event = updated['data']['employment_history'][0]
    assert event['before']['role'] == previous and event['status'] == 'applied'
    assert event['evidence_ids'] == row['data']['originals']
    post(client, BASE + row['id'] + '/assignments/' + event['id'] + '/cancel', completion(updated), 409)


def test_future_assignment_applies_only_on_date_once_and_restores(client, setup):
    row = upload(client, active(client))
    planned = post(client, BASE + row['id'] + '/assignment', assignment_body(row, effective_on='2026-10-01'))
    assert planned['data']['role'] == row['data']['role']
    service = setup[1].state.domains['people_admin'].employment
    service.advance()
    assert service.employee(row['id']) == planned
    service.today = lambda: date(2026, 10, 1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: service.advance(), range(2)))
    updated = service.employee(row['id'])
    assert updated['data']['role'] == '测试新岗位'
    assert updated['version'] == planned['version'] + 1
    assert updated['data']['assignment_revision'] == 1
    again = create_app(setup[2], password='unused-existing-identity', today=lambda: date(2026, 10, 1))
    again.state.reminders.tick()
    assert again.state.domains['people_admin'].employment.employee(row['id']) == updated


def test_cancel_future_change_preserves_history(client, setup):
    row = upload(client, active(client))
    row = post(client, BASE + row['id'] + '/assignment', assignment_body(row, effective_on='2026-10-01'))
    event = row['data']['employment_history'][0]
    cancelled = post(client, BASE + row['id'] + '/assignments/' + event['id'] + '/cancel', completion(row))
    service = setup[1].state.domains['people_admin'].employment
    service.today = lambda: date(2026, 10, 1)
    service.advance()
    assert service.employee(row['id']) == cancelled
    assert cancelled['data']['employment_history'][0]['status'] == 'cancelled'
    assert cancelled['data']['role'] == '测试运营'


def test_departure_blocks_pending_assignment_and_retains_attention(client, setup):
    row = upload(client, active(client))
    row = post(client, BASE + row['id'] + '/assignment', assignment_body(row, effective_on='2026-10-01'))
    row = post(client, '/api/people/records/' + row['id'] + '/depart', cmd(row, end='2026-09-30', confirmed=True))
    service = setup[1].state.domains['people_admin'].employment
    service.today = lambda: date(2026, 10, 1)
    setup[1].state.reminders.native['people'].today = service.today
    setup[1].state.reminders.tick()
    updated = service.employee(row['id'])
    assert updated['data']['role'] == '测试运营'
    assert updated['data']['employment_history'][0]['status'] == 'blocked'
    notices = native_scan(client)
    assert any(n['data']['title'] == '核对任职变更' and n['data']['status'] == 'open' for n in notices)


def test_original_owner_integrity_download_and_export_restore(client, setup, tmp_path):
    row = upload(client, active(client))
    other = upload(client, active(client))
    original_id = row['data']['originals'][0]
    response = client.get(BASE + row['id'] + '/originals/' + original_id)
    assert response.content == b'Fictional approved decision'
    assert response.headers['content-disposition'].startswith('attachment;')
    assert client.get(BASE + other['id'] + '/originals/' + original_id).status_code == 404
    bad = assignment_body(other, evidence_ids=[original_id])
    post(client, BASE + other['id'] + '/assignment', bad, 404)
    row = probation(client, row)
    native_scan(client)
    store = setup[1].state.domains['people_admin'].people
    exported = store.export()
    restored = Store(tmp_path / 'restored', 'people')
    restored.restore_empty(exported)
    assert restored.get(row['id']) == row
    assert restored.export() == exported
    assert len(client.get('/api/people/records').json()) == 2
    with store.connect() as db:
        original = store.get(original_id, db)
        original['data']['sha256'] = '0' * 64
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original_id))
    assert client.get(BASE + row['id'] + '/originals/' + original_id).status_code == 409
    assert client.get(BASE + row['id']).json()['originals'][0]['error']
    post(client, BASE + row['id'] + '/assignment', assignment_body(row), 409)


@pytest.mark.parametrize('fields', [
    {'evidence_ids': []}, {'confirmed': False}, {'approval_reference': ''},
    {'effective_on': '2026-08-01'}, {'effective_on': '2030-01-01'},
    {'role': ''}, {'actor': 'untrusted'},
])
def test_assignment_validation(client, fields):
    row = upload(client, active(client))
    post(client, BASE + row['id'] + '/assignment', assignment_body(row, **fields), 422)


def test_onboarding_rejected_stale_conflicts_and_one_pending_plan(client):
    row = upload(client, employee(client))
    post(client, BASE + row['id'] + '/assignment', assignment_body(row), 409)
    row = upload(client, active(client))
    plan = post(client, BASE + row['id'] + '/assignment', assignment_body(row, effective_on='2026-10-01'))
    post(client, BASE + row['id'] + '/assignment', assignment_body(row), 409)
    post(client, BASE + row['id'] + '/assignment', assignment_body(plan), 409)


def test_original_request_replay_limits_auth_and_csrf(client, setup):
    row = active(client)
    token = key()
    updated = upload(client, row, command_key=token)
    assert upload(client, row, command_key=token) == updated
    upload(client, row, raw=b'different evidence', command_key=token, status=409)
    upload(client, updated, name='../wrong.txt', status=422)
    upload(client, updated, raw=b'x' * (8 * 1024 * 1024 + 1), status=413)
    outsider = TestClient(setup[1], base_url='http://127.0.0.1')
    assert outsider.get(BASE + row['id']).status_code == 401
    post(outsider, BASE + row['id'] + '/assignment', assignment_body(updated), 401)
    client.headers.pop('x-csrf-token')
    upload(client, updated, status=403)


def test_background_rechecks_corrupted_evidence(client, setup):
    row = upload(client, active(client))
    row = post(client, BASE + row['id'] + '/assignment', assignment_body(row, effective_on='2026-10-01'))
    service = setup[1].state.domains['people_admin'].employment
    with service.store.connect() as db:
        original = service.store.get(row['data']['originals'][0], db)
        original['data']['content_base64'] = '!broken!'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original['id']))
    service.today = lambda: date(2026, 10, 1)
    service.advance()
    updated = service.employee(row['id'])
    assert updated['data']['role'] == '测试运营'
    assert updated['data']['employment_history'][0]['status'] == 'blocked'


def test_native_source_is_separate_from_workflow_and_no_originals_in_hub(client):
    row = upload(client, active(client))
    native = native_scan(client)[0]
    post(client, '/api/reminders/people/' + native['id'] + '/action', cmd(native, action='read'), 404)
    post(client, '/api/reminders/admin/' + native['id'] + '/action?source=employee', cmd(native, action='read'), 404)
    result = post(client, '/api/agents/people/ask', {'question': '查看当前试用期办理', 'synthetic': True})
    assert 'content_base64' not in str(result) and 'Fictional approved' not in str(result)
    assert result['model'] is None and not result['mutated']


def test_employee_original_cannot_be_used_as_staff_record(client, setup):
    row = upload(client, active(client))
    service = setup[1].state.domains['people_admin']
    original = service.people.get(row['data']['originals'][0])
    assert not service.employee_eligible(original['id'])
    for action in ('activate', 'finish'):
        post(client, '/api/people/records/' + original['id'] + '/' + action, completion(original), 404)
    post(client, '/api/people/records/' + original['id'] + '/task', cmd(original, task='材料核对', done=True), 404)
    post(client, '/api/people/records/' + original['id'] + '/depart', cmd(original, end='2026-09-14', confirmed=True), 404)
    assert service.people.get(original['id']) == original


@pytest.mark.parametrize('fields', [
    {'effective_on': '2026-09-15'}, {'evidence_ids': 'duplicate'},
    {'decision': 'extend', 'new_end': '2026-09-30', 'compliance_reference': '专业复核依据'},
    {'decision': 'confirm', 'new_end': '2026-10-01'},
])
def test_probation_invalid_dates_or_evidence_preserve_record(client, setup, fields):
    row = upload(client, active(client))
    if fields.get('evidence_ids') == 'duplicate':
        fields = {**fields, 'evidence_ids': row['data']['originals'] * 2}
    body = {**decision(row, decision='confirm', evaluation='虚构评价结果'), **fields}
    post(client, BASE + row['id'] + '/probation', body, 422)
    assert setup[1].state.domains['people_admin'].people.get(row['id']) == row


@pytest.mark.parametrize('change', ['revision', 'role', 'later_fact'])
def test_future_assignment_rechecks_prior_facts(client, setup, change):
    row = upload(client, active(client))
    planned = post(client, BASE + row['id'] + '/assignment', assignment_body(row, effective_on='2026-10-01'))
    service = setup[1].state.domains['people_admin'].employment
    data = planned['data']
    if change == 'revision':
        data['assignment_revision'] = 2  # Same text after an intervening change is not the same approval.
    elif change == 'role':
        data['role'] = '测试外部更正岗位'
    else:
        data['employment_history'].append({'id': key(), 'kind': 'probation.confirm', 'status': 'applied', 'effective_on': '2026-10-02'})
    with service.store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    service.today = lambda: date(2026, 10, 3)
    service.advance()
    after = service.employee(row['id'])['data']
    assert after['role'] == data['role']
    assert after['employment_history'][0]['status'] == 'blocked'


def test_native_refresh_advances_before_scanning_once(client, setup, monkeypatch):
    row = upload(client, active(client))
    planned = post(client, BASE + row['id'] + '/assignment', assignment_body(row, effective_on='2026-10-01'))
    runner = setup[1].state.reminders
    native = runner.native['people']
    native.workflow.today = native.today = lambda: date(2026, 10, 1)
    scan = native.scan
    scans = []
    def counted():
        scans.append(native.workflow.employee(row['id'])['data']['employment_history'][0]['status'])
        return scan()
    monkeypatch.setattr(native, 'scan', counted)
    post(client, '/api/reminders/people/refresh?source=employee', {})
    assert scans == ['applied']
    assert native.workflow.employee(row['id'])['version'] == planned['version'] + 1
    assert not any(r['data']['step'].startswith('assignment_') for r in native.list())


def test_production_mode_fictional_employment_cold_backup_restore(tmp_path):
    from core.mode import data_root
    from deploy.recovery import backup, restore
    from tests.test_real_mode import connect
    root = data_root(tmp_path / 'employment-real-fixture', 'production', initialize=True)
    client, app = connect(root)
    row = post(client, '/api/people/records', {'key': key(), 'code': 'EMPLOYMENT-001',
        'name': '虚构验收同事', 'role': '虚构原岗位', 'start': '2026-09-01',
        'probation_end': '2026-09-30', 'synthetic': False})
    row = material_plan(client, row)
    row = tasks(client, row)
    row = post(client, '/api/people/records/' + row['id'] + '/activate', completion(row))
    row = upload(client, row)
    notice = native_scan(client)[0]
    post(client, '/api/reminders/people/' + notice['id'] + '/action?source=employee',
         cmd(notice, action='followup', note='虚构人员已完成材料核对'))
    row = probation(client, row)
    row = post(client, BASE + row['id'] + '/assignment', assignment_body(row))
    row = post(client, BASE + row['id'] + '/assignment', assignment_body(row,
        role='虚构未来岗位', effective_on='2026-10-01'))
    native_scan(client)
    before = app.state.domains['people_admin'].people.export()
    archive = tmp_path / 'employment-backup.zip'
    backup(root, archive)
    target = tmp_path / 'employment-restored'
    restore(archive, target)
    recovered, restarted = connect(target)
    service = restarted.state.domains['people_admin'].employment
    assert service.store.export() == before
    assert recovered.get(BASE + row['id']).json()['employee'] == row
    assert recovered.get(BASE + row['id'] + '/originals/' + row['data']['originals'][0]).content == b'Fictional approved decision'
    assert any(h.get('note') == '虚构人员已完成材料核对' for r in native_scan(recovered) for h in r['data']['history'])
    service.today = restarted.state.reminders.native['people'].today = lambda: date(2026, 10, 1)
    restarted.state.reminders.tick()
    after = service.employee(row['id'])
    assert after['data']['role'] == '虚构未来岗位'
    assert after['data']['assignment_revision'] == 2
    restarted.state.reminders.tick()
    assert service.employee(row['id']) == after
