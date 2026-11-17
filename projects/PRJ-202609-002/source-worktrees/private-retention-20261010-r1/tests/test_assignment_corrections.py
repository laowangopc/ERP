"""Approved corrections preserve original facts and do not rewind later assignments."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from fastapi.testclient import TestClient
from core.store import Store, encoded
from tests.test_employment import BASE, assignment_body, upload, native_scan
from tests.test_flows import active, cmd, key, post, completion


def applied(client):
    row = upload(client, active(client))
    return post(client, BASE + row['id'] + '/assignment', assignment_body(row))


def correction(row, target=None, **fields):
    root = target or row['data']['employment_history'][0]
    prior = next((e for e in reversed(row['data']['employment_history'])
                  if e.get('target_event_id') == root['id']), root)
    return {**assignment_body(row), 'effective_on': prior['effective_on'],
            'role': '测试更正后岗位', 'expected_event_id': prior['id'],
            'scope': 'current', **fields}


def correct(client, row, body=None, target=None, status=200):
    root = target or row['data']['employment_history'][0]
    return post(client, BASE + row['id'] + '/assignments/' + root['id'] + '/correct',
                body or correction(row, root), status)


def test_current_correction_append_only_replay_and_repeat(client, setup):
    row = applied(client)
    root = deepcopy(row['data']['employment_history'][0])
    body = correction(row)
    updated = correct(client, row, body)
    assert correct(client, row, body) == updated
    assert updated['data']['employment_history'][0] == root
    event = updated['data']['employment_history'][1]
    assert event['kind'] == 'assignment.correction' and event['actor'] == 'admin'
    assert event['target_event_id'] == root['id'] and event['scope'] == 'current'
    assert event['before'] == root['after'] and event['after']['role'] == '测试更正后岗位'
    assert updated['data']['role'] == '测试更正后岗位'
    assert updated['data']['assignment_revision'] == 2
    again = correct(client, updated, correction(updated, role='测试再次核准岗位'))
    assert again['data']['employment_history'][:2] == updated['data']['employment_history']
    assert again['data']['role'] == '测试再次核准岗位'
    info = client.get(BASE + row['id']).json()['assignment_corrections'][0]
    assert info['expected_event_id'] == again['data']['employment_history'][-1]['id']
    assert info['after']['role'] == '测试再次核准岗位'
    with setup[1].state.domains['people_admin'].people.connect() as db:
        assert db.execute("SELECT count(*) FROM events WHERE action='employment.correction'").fetchone()[0] == 2
    correct(client, again, correction(again, expected_event_id=root['id']), status=409)


def test_historical_correction_never_overwrites_later_current_facts(client):
    row = applied(client)
    root = deepcopy(row['data']['employment_history'][0])
    later = post(client, BASE + row['id'] + '/assignment', assignment_body(row, role='测试后续岗位'))
    correct(client, later, correction(later, root), target=root, status=409)
    updated = correct(client, later, correction(later, root, scope='historical'), target=root)
    assert updated['data']['role'] == '测试后续岗位'
    assert updated['data']['assignment_revision'] == later['data']['assignment_revision']
    assert updated['data']['employment_history'][:2] == later['data']['employment_history']
    contexts = client.get(BASE + row['id']).json()['assignment_corrections']
    assert contexts[0]['scope'] == 'historical' and contexts[1]['scope'] == 'current'
    assert contexts[0]['after']['role'] == '测试更正后岗位'


def test_current_correction_blocks_future_plan_and_reminder_cancel_replan(client, setup):
    row = applied(client)
    planned = post(client, BASE + row['id'] + '/assignment', assignment_body(row,
        role='测试计划岗位', effective_on='2026-10-01'))
    updated = correct(client, planned)
    plan = updated['data']['employment_history'][1]
    assert plan['status'] == 'blocked' and '更正' in plan['blocked_reason']
    notices = native_scan(client)
    assert any(n['data']['title'] == '核对任职变更' and n['data']['status'] == 'open' for n in notices)
    service = setup[1].state.domains['people_admin'].employment
    service.today = lambda: date(2026, 10, 1)
    service.advance()
    assert service.employee(row['id']) == updated
    cancelled = post(client, BASE + row['id'] + '/assignments/' + plan['id'] + '/cancel', completion(updated))
    renewed = post(client, BASE + row['id'] + '/assignment', assignment_body(cancelled,
        role='测试重新核准岗位', effective_on='2026-10-01'))
    assert renewed['data']['role'] == '测试重新核准岗位'
    assert renewed['data']['employment_history'][-1]['before']['role'] == '测试更正后岗位'


def test_date_correction_changes_effective_view_without_rewriting_original(client):
    row = applied(client)
    original = deepcopy(row['data']['employment_history'][0])
    updated = correct(client, row, correction(row, effective_on='2026-09-10'))
    assert updated['data']['employment_history'][0] == original
    info = client.get(BASE + row['id']).json()['assignment_corrections'][0]
    assert info['effective_on'] == '2026-09-10'
    # The original wrong date must not continue to block a later approved fact.
    next_row = post(client, BASE + row['id'] + '/assignment', assignment_body(updated,
        role='测试后续确认岗位', effective_on='2026-09-12'))
    correct(client, next_row, correction(next_row, original, effective_on='2026-09-13',
        scope='historical'), target=original, status=422)


@pytest.mark.parametrize('fields,status', [
    ({'evidence_ids': []}, 422), ({'confirmed': False}, 422), ({'actor': 'forged'}, 422),
    ({'approval_reference': ''}, 422), ({'effective_on': '2026-08-01'}, 422),
    ({'effective_on': '2026-09-15'}, 422), ({'scope': 'historical'}, 409),
    ({'expected_event_id': 'missing'}, 422),
])
def test_invalid_correction_is_atomic(client, setup, fields, status):
    row = applied(client)
    store = setup[1].state.domains['people_admin'].people
    before = store.export()
    correct(client, row, correction(row, **fields), status=status)
    assert store.export() == before


def test_correction_original_ownership_integrity_and_stale_version(client, setup):
    row = applied(client)
    other = upload(client, active(client))
    correct(client, row, correction(row, evidence_ids=other['data']['originals']), status=404)
    fresh = upload(client, row, raw=b'Correction approval')
    correct(client, row, correction(row), status=409)
    service = setup[1].state.domains['people_admin'].employment
    with service.store.connect() as db:
        original = service.store.get(fresh['data']['originals'][-1], db)
        original['data']['content_base64'] = '!broken!'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original['id']))
    correct(client, fresh, correction(fresh), status=409)
    assert service.employee(row['id']) == fresh


def test_departed_historical_correction_does_not_reactivate(client):
    row = applied(client)
    departed = post(client, '/api/people/records/' + row['id'] + '/depart',
        cmd(row, end='2026-09-14', confirmed=True))
    correct(client, departed, status=409)
    updated = correct(client, departed, correction(departed, scope='historical'))
    assert updated['data']['status'] == departed['data']['status']
    assert updated['data']['role'] == departed['data']['role']


def test_correction_export_restore_and_chain_integrity(client, setup, tmp_path):
    row = correct(client, applied(client))
    store = setup[1].state.domains['people_admin'].people
    bundle = store.export()
    restored = Store(tmp_path / 'correction-restored', 'people')
    restored.restore_empty(bundle)
    assert restored.export() == bundle and restored.get(row['id']) == row
    data = deepcopy(row['data'])
    data['employment_history'][0]['after']['role'] = '篡改原始岗位'
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    assert client.get(BASE + row['id']).status_code == 409
    correct(client, row, correction(row, role='测试下一更正岗位'), status=409)


def test_pending_event_and_other_employee_are_not_correction_targets(client):
    row = applied(client)
    other = applied(client)
    correct(client, row, correction(row), target=other['data']['employment_history'][0], status=409)
    planned = post(client, BASE + row['id'] + '/assignment', assignment_body(row,
        role='未来岗位', effective_on='2026-10-01'))
    correct(client, planned, correction(planned), target=planned['data']['employment_history'][1], status=409)


def test_correction_keeps_closed_sop_confirmation_and_current_guard(client, setup):
    from tests.test_employee_confirmed_history import activated, FLOW
    person, case = activated(client)
    store = setup[1].state.domains['people_admin'].people
    frozen = deepcopy(store.list('employee_workflow_snapshot'))
    current = store.get(person['id'])
    row = post(client, BASE + person['id'] + '/assignment', assignment_body(current))
    correct(client, row)
    assert store.list('employee_workflow_snapshot') == frozen
    assert client.get(FLOW + '/cases/' + case['id'] + '/archive').status_code == 409
    history = client.get(FLOW + '/cases/' + case['id'] + '/confirmed-history')
    assert history.status_code == 200 and history.json()['historical_only'] is True
    assert history.json()['current_employee_validated'] is False


def test_production_mode_fictional_correction_cold_backup_restore(tmp_path):
    from core.mode import data_root
    from deploy.recovery import backup, restore
    from tests.test_real_mode import connect
    from tests.test_flows import tasks, material_plan
    root = data_root(tmp_path / 'correction-production-fixture', 'production', initialize=True)
    client, app = connect(root)
    row = post(client, '/api/people/records', {'key': key(), 'code': 'CORRECTION-FICTIONAL-01',
        'name': '虚构任职更正同事', 'role': '虚构原岗位', 'start': '2026-09-01',
        'probation_end': '2026-09-30', 'synthetic': False})
    row = material_plan(client, row)
    row = tasks(client, row)
    row = post(client, '/api/people/records/' + row['id'] + '/activate', completion(row))
    row = upload(client, row)
    row = post(client, BASE + row['id'] + '/assignment', assignment_body(row))
    row = correct(client, row)
    before = app.state.domains['people_admin'].people.export()
    archive = tmp_path / 'correction-backup.zip'
    backup(root, archive)
    target = tmp_path / 'correction-recovered'
    restore(archive, target)
    recovered, restarted = connect(target)
    assert restarted.state.domains['people_admin'].people.export() == before
    detail = recovered.get(BASE + row['id'])
    assert detail.status_code == 200 and detail.json()['employee'] == row
    assert detail.json()['assignment_corrections'][0]['after']['role'] == '测试更正后岗位'
    assert recovered.get(BASE + row['id'] + '/originals/' + row['data']['originals'][0]).content == b'Fictional approved decision'
    again = correct(recovered, row, correction(row, role='恢复后再次核准岗位'))
    assert again['data']['employment_history'][:2] == row['data']['employment_history']


def test_concurrent_corrections_do_not_fork_same_prior_fact(client, setup):
    row = applied(client)
    target = row['data']['employment_history'][0]
    path = BASE + row['id'] + '/assignments/' + target['id'] + '/correct'
    bodies = [correction(row, role=name) for name in ('核准更正岗位甲', '核准更正岗位乙')]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda body: client.post(path, json=body), bodies))
    assert sorted(r.status_code for r in results) == [200, 409]
    current = setup[1].state.domains['people_admin'].people.get(row['id'])
    assert len(current['data']['employment_history']) == 2
    assert current['data']['employment_history'][0] == target


def test_correction_requires_login_csrf_and_rejects_changed_replay(client, setup):
    row = applied(client)
    path = BASE + row['id'] + '/assignments/' + row['data']['employment_history'][0]['id'] + '/correct'
    body = correction(row)
    outsider = TestClient(setup[1], base_url='http://127.0.0.1')
    post(outsider, path, body, 401)
    updated = post(client, path, body)
    post(client, path, {**body, 'role': '伪装成重放的不同岗位'}, 409)
    client.headers.pop('x-csrf-token')
    post(client, path, correction(updated, role='未获请求授权岗位'), 403)
    assert setup[1].state.domains['people_admin'].people.get(row['id']) == updated
