"""H-09 manual allowance accounts backed by real native leave records, never payroll."""
from copy import deepcopy
from urllib.parse import quote

from fastapi.testclient import TestClient
import pytest

from app import create_app
from core.store import Store
from tests.test_flows import active, cmd, key, post
from tests.test_time_requests import BASE as TIME, request

BASE = '/api/people/leave-balances'


def account(client, person, status=200, **changes):
    body = {'key': key(), 'code': 'TEST-LB-' + key()[:8], 'employee_id': person['id'],
        'label': '测试人工假额甲', 'starts_on': '2026-09-01', 'ends_on': '2026-09-14',
        'opening_days': '5.00', 'reference': '测试额度提议 REF-01',
        'note': '仅按人工确认记录，不推算法定假额', 'synthetic': True}
    return post(client, BASE, {**body, **changes}, status)


def proof(client, row):
    reply = client.post(BASE + '/' + row['id'] + '/originals',
        content='【测试资料】\n人工批准额度和归属依据，不含健康资料。'.encode(),
        headers={'content-type': 'application/octet-stream', 'x-command-key': key(),
                 'x-record-version': str(row['version']), 'x-file-name': quote('测试额度依据.txt'),
                 'x-change-reason': quote('测试原件依据核对')})
    assert reply.status_code == 200, reply.text
    return reply.json()


def evidence(row, **changes):
    return cmd(row, evidence_ids=row['data']['originals'][-1:], reference='测试本人核对 REF-02',
        note='测试明确人工核对，不推导法定或工资结论', confirmed=True, **changes)


def approved(client, person, **changes):
    row = proof(client, account(client, person, **changes))
    return post(client, BASE + '/' + row['id'] + '/approve', evidence(row))


def leave(client, person, state='approved', quantity='1.00', **changes):
    row = request(client, person, quantity=quantity, **changes)
    if state != 'requested':
        row = post(client, TIME + '/' + row['id'] + '/decision',
            cmd(row, outcome='approved', reference='测试请假批准', note='测试人工批准', confirmed=True))
    if state == 'recorded':
        row = post(client, TIME + '/' + row['id'] + '/actual',
            cmd(row, occurred_on='2026-09-14', actual_quantity=quantity,
                reference='测试实际结果', note='测试人工核对', confirmed=True))
    return row


def bind(client, row, source, days=None, status=200, **changes):
    return post(client, BASE + '/' + row['id'] + '/allocations', evidence(row,
        request_id=source['id'], request_version=source['version'],
        days=days or source['data'].get('actual_quantity', source['data']['quantity']),
        starts_on=source['data']['starts_on'], ends_on=source['data']['ends_on'], **changes), status)


def inspect(client, row):
    response = client.get(BASE + '/' + row['id'] + '/inspection')
    assert response.status_code == 200, response.text
    return response.json()


def reconcile(client, row, status=200, **changes):
    return post(client, BASE + '/' + row['id'] + '/reconcile', evidence(row,
        fingerprint=inspect(client, row)['fingerprint'], **changes), status)


def snapshot(setup):
    return setup[1].state.domains['people_admin'].people.export()


def test_manual_grant_is_not_available_until_proof_and_human_approval(client, setup):
    person = active(client); row = account(client, person)
    assert row['data']['status'] == 'draft'
    assert inspect(client, row)['balance']['available_days'] is None
    before = snapshot(setup)
    post(client, BASE + '/' + row['id'] + '/approve', evidence(row), 422)
    assert snapshot(setup) == before
    row = proof(client, row); body = evidence(row)
    granted = post(client, BASE + '/' + row['id'] + '/approve', body)
    assert post(client, BASE + '/' + row['id'] + '/approve', body) == granted
    check = inspect(client, granted)
    assert check['balance'] == {'approved_days': '5.00', 'used_days': '0.00', 'reserved_days': '0.00',
        'ledger_remaining_days': '5.00', 'remaining_days': '5.00', 'available_days': '5.00', 'verified': True}
    assert granted['data']['credits'][0]['actor'] == 'admin'
    assert client.get(TIME + '/summary/' + person['id'] + '/2026').json()['balance']['manual_entitlement_required']


@pytest.mark.parametrize('days', ['NaN', 'Infinity', '-0.01', '0.001', '1000000.00'])
def test_entitlement_decimal_boundaries_fail_closed(client, days):
    account(client, active(client), 422, opening_days=days)


def test_overlapping_same_category_is_not_a_second_quota(client):
    person = active(client); account(client, person)
    account(client, person, 409, starts_on='2026-09-10', ends_on='2026-09-30')
    account(client, person, starts_on='2026-09-15', ends_on='2026-09-30')
    account(client, person, label='测试人工假额乙')
    account(client, active(client))  # same display name, distinct employee id


def test_code_deduplication_compares_meaningful_request(client):
    person = active(client); code = 'TEST-LB-FIXED'
    row = account(client, person, code=code)
    assert account(client, person, code=code) == row
    account(client, person, 409, code=code, opening_days='6.00')


def test_approved_and_actual_source_need_explicit_allocation_recheck(client, setup):
    person = active(client); row = approved(client, person); source = leave(client, person)
    assert inspect(client, row)['balance']['available_days'] is None  # unclassified source
    row = bind(client, row, source)
    assert inspect(client, row)['balance']['reserved_days'] == '1.00'
    assert inspect(client, row)['balance']['available_days'] == '4.00'
    row = reconcile(client, row)
    assert inspect(client, row)['reconciliation_current']
    source = post(client, TIME + '/' + source['id'] + '/actual',
        cmd(source, occurred_on='2026-09-14', actual_quantity='0.75',
            reference='测试实际不同数量', note='实际发生与批准不同', confirmed=True))
    before = snapshot(setup); check = inspect(client, row)
    assert snapshot(setup) == before  # read does not auto-consume or refund
    assert not check['reconciliation_current'] and check['balance']['available_days'] is None
    assert check['balance']['reserved_days'] == '1.00' and check['balance']['used_days'] == '0.00'
    row = bind(client, row, source)
    check = inspect(client, row)
    assert check['balance']['reserved_days'] == '0.00' and check['balance']['used_days'] == '0.75'
    assert check['balance']['available_days'] == '4.25'
    history = row['data']['history'][-1]
    assert history['previous']['days'] == '1.00' and history['previous']['stage'] == 'reserved'


def test_adjustments_preserve_credits_and_cannot_overdraw_occupied_days(client, setup):
    person = active(client); row = approved(client, person); row = bind(client, row, leave(client, person, quantity='3.00'))
    row = post(client, BASE + '/' + row['id'] + '/adjust', evidence(row, days='-2.00'))
    assert inspect(client, row)['balance']['approved_days'] == '3.00'
    assert len(row['data']['credits']) == 2 and row['data']['credits'][0]['days'] == '5.00'
    before = snapshot(setup)
    post(client, BASE + '/' + row['id'] + '/adjust', evidence(row, days='-0.01'), 409)
    assert snapshot(setup) == before
    post(client, BASE + '/' + row['id'] + '/adjust', evidence(row, days='0.00'), 422)


def test_global_allocation_ceiling_is_atomic_across_different_accounts(client, setup):
    person = active(client); a = approved(client, person); b = approved(client, person, label='测试人工假额乙')
    source = leave(client, person, 'recorded', quantity='2.00')
    a = bind(client, a, source, '0.75'); b = bind(client, b, source, '1.25')
    assert inspect(client, a)['balance']['used_days'] == '0.75'
    assert inspect(client, b)['balance']['used_days'] == '1.25'
    before = snapshot(setup); bind(client, a, source, '0.76', 409)
    assert snapshot(setup) == before


def test_same_employee_different_names_and_wrong_units_are_not_interchangeable(client, setup):
    person = active(client); other = active(client); row = approved(client, person)
    foreign = leave(client, other)
    before = snapshot(setup); bind(client, row, foreign, status=409); assert snapshot(setup) == before
    overtime = leave(client, person, category='overtime', unit='hours')
    before = snapshot(setup); bind(client, row, overtime, status=409); assert snapshot(setup) == before
    pending = leave(client, person, 'requested')
    bind(client, row, pending, status=409)


def test_source_version_and_account_version_are_both_checked(client, setup):
    person = active(client); row = approved(client, person); source = leave(client, person)
    before = snapshot(setup)
    bad = evidence(row, request_id=source['id'], request_version=source['version']-1, days='1.00',
        starts_on=source['data']['starts_on'], ends_on=source['data']['ends_on'])
    post(client, BASE + '/' + row['id'] + '/allocations', bad, 409)
    assert snapshot(setup) == before
    bound = bind(client, row, source)
    before = snapshot(setup); bind(client, row, source, status=409); assert snapshot(setup) == before
    assert bound['version'] == row['version'] + 1


def test_explicit_period_portions_do_not_guess_calendar_or_leave_type(client, setup):
    person = active(client)
    a = approved(client, person, ends_on='2026-09-12')
    b = approved(client, person, starts_on='2026-09-13', ends_on='2026-09-14')
    source = leave(client, person, 'recorded', quantity='1.00')
    before = snapshot(setup); bind(client, a, source, status=409); assert snapshot(setup) == before
    body = evidence(a, request_id=source['id'], request_version=source['version'], days='0.50',
        starts_on='2026-09-12', ends_on='2026-09-12')
    a = post(client, BASE + '/' + a['id'] + '/allocations', body)
    b = post(client, BASE + '/' + b['id'] + '/allocations', evidence(b,
        request_id=source['id'], request_version=source['version'], days='0.50',
        starts_on='2026-09-13', ends_on='2026-09-13'))
    assert inspect(client, a)['balance']['used_days'] == inspect(client, b)['balance']['used_days'] == '0.50'


def test_cancel_does_not_automatically_release_a_human_allocation(client, setup):
    person = active(client); row = approved(client, person); source = leave(client, person); row = bind(client, row, source)
    source = post(client, TIME + '/' + source['id'] + '/cancel', cmd(source, reason='测试申请撤销', confirmed=True))
    before = snapshot(setup); check = inspect(client, row)
    assert snapshot(setup) == before and check['balance']['reserved_days'] == '1.00'
    assert check['balance']['available_days'] is None
    row = post(client, BASE + '/' + row['id'] + '/allocations/' + source['id'] + '/release', evidence(row))
    assert inspect(client, row)['balance']['available_days'] == '5.00'
    assert row['data']['allocations'][source['id']]['state'] == 'released'
    assert row['data']['history'][-1]['previous']['days'] == '1.00'


def test_new_source_and_exclusion_are_explicit_and_stale_when_source_changes(client, setup):
    person = active(client); row = approved(client, person); row = reconcile(client, row)
    source = leave(client, person)
    assert not inspect(client, row)['reconciliation_current']
    before = snapshot(setup); reconcile(client, row, 409); assert snapshot(setup) == before
    row = post(client, BASE + '/' + row['id'] + '/exclude', evidence(row,
        request_id=source['id'], request_version=source['version']))
    row = reconcile(client, row); assert inspect(client, row)['reconciliation_current']
    source = post(client, TIME + '/' + source['id'] + '/actual', cmd(source, occurred_on='2026-09-14',
        reference='测试实际结果', note='测试实际重新核对', confirmed=True))
    assert not inspect(client, row)['reconciliation_current']
    assert inspect(client, row)['balance']['available_days'] is None


def test_cannot_exclude_an_active_allocation_or_use_foreign_proof(client, setup):
    person = active(client); row = approved(client, person); other = approved(client, person, label='测试额度乙')
    source = leave(client, person); row = bind(client, row, source)
    before = snapshot(setup)
    post(client, BASE + '/' + row['id'] + '/exclude', evidence(row,
        request_id=source['id'], request_version=source['version']), 409)
    assert snapshot(setup) == before
    bad = evidence(row, days='1.00'); bad['evidence_ids'] = other['data']['originals']
    post(client, BASE + '/' + row['id'] + '/adjust', bad, 404)
    assert snapshot(setup) == before


def test_exact_decimal_math_not_binary_float(client):
    person = active(client); row = approved(client, person, opening_days='0.30')
    row = bind(client, row, leave(client, person, 'recorded', quantity='0.10'))
    row = bind(client, row, leave(client, person, 'recorded', quantity='0.20'))
    assert inspect(client, row)['balance']['used_days'] == '0.30'
    assert inspect(client, row)['balance']['available_days'] == '0.00'


def test_close_requires_current_reconciliation_and_no_reserved_days(client, setup):
    person = active(client); row = approved(client, person); before = snapshot(setup)
    post(client, BASE + '/' + row['id'] + '/close', evidence(row,
        fingerprint=inspect(client, row)['fingerprint']), 409)
    assert snapshot(setup) == before
    source = leave(client, person); row = bind(client, row, source); row = reconcile(client, row)
    before = snapshot(setup)
    post(client, BASE + '/' + row['id'] + '/close', evidence(row,
        fingerprint=inspect(client, row)['fingerprint']), 409)
    assert snapshot(setup) == before


def test_closed_period_reopen_preserves_old_receipt_and_requires_new_reconciliation(client, setup):
    person = active(client); row = approved(client, person); row = bind(client, row, leave(client, person, 'recorded'))
    row = reconcile(client, row); closed = post(client, BASE + '/' + row['id'] + '/close',
        evidence(row, fingerprint=inspect(client, row)['fingerprint']))
    assert closed['data']['status'] == 'closed' and inspect(client, closed)['reconciliation_current']
    receipt = deepcopy(closed['data']['close_review']); before = snapshot(setup)
    post(client, BASE + '/' + closed['id'] + '/adjust', evidence(closed, days='1.00'), 409)
    proof_reply = client.post(BASE + '/' + closed['id'] + '/originals', content=b'new proof',
        headers={'content-type':'application/octet-stream','x-command-key':key(),
            'x-record-version':str(closed['version']),'x-file-name':'new.txt','x-change-reason':'new-proof'})
    assert proof_reply.status_code == 409 and snapshot(setup) == before
    row = post(client, BASE + '/' + closed['id'] + '/reopen', evidence(closed))
    assert row['data']['close_review'] == receipt and not inspect(client, row)['reconciliation_current']
    row = post(client, BASE + '/' + row['id'] + '/adjust', evidence(row, days='1.00'))
    assert inspect(client, row)['balance']['available_days'] == '5.00'


def test_future_period_cannot_close_even_if_its_sources_are_reconciled(client, setup):
    person = active(client); row = approved(client, person, ends_on='2026-09-30'); row = reconcile(client, row)
    before = snapshot(setup)
    post(client, BASE + '/' + row['id'] + '/close', evidence(row,
        fingerprint=inspect(client, row)['fingerprint']), 409)
    assert snapshot(setup) == before


def test_current_proof_corruption_is_not_an_available_balance_and_can_be_reviewed(client, setup):
    person = active(client); row = approved(client, person); store = setup[1].state.domains['people_admin'].people
    original = store.get(row['data']['originals'][0])
    with store.connect() as db:
        import json
        value = deepcopy(original['data']); value['content_base64'] = 'broken'
        db.execute('UPDATE records SET data=? WHERE id=?', (json.dumps(value), original['id']))
    assert inspect(client, row)['balance']['available_days'] is None
    row = proof(client, row)
    row = post(client, BASE + '/' + row['id'] + '/credits/' + row['data']['credits'][0]['id'] + '/evidence-review', evidence(row))
    assert inspect(client, row)['balance']['available_days'] == '5.00'
    assert row['data']['credits'][0]['days'] == '5.00' and len(row['data']['credits']) == 1


def test_source_actual_correction_keeps_old_usage_until_explicit_recheck(client, setup):
    person = active(client); row = approved(client, person); source = leave(client, person, 'recorded'); row = bind(client, row, source)
    source = post(client, TIME + '/' + source['id'] + '/actual-correction', cmd(source,
        occurred_on='2026-09-14', previous_actual_quantity='1.00', actual_quantity='0.50',
        reference='测试人工更正', note='实际天数核对更正', confirmed=True))
    before = snapshot(setup); check = inspect(client, row)
    assert check['balance']['used_days'] == '1.00' and check['balance']['available_days'] is None
    assert snapshot(setup) == before
    row = bind(client, row, source)
    assert inspect(client, row)['balance']['used_days'] == '0.50'


def test_reconciliation_fingerprint_excludes_its_own_receipt_but_includes_global_allocation(client):
    person = active(client); a = approved(client, person); b = approved(client, person, label='测试额度乙')
    source = leave(client, person, 'recorded', quantity='2.00'); a = bind(client, a, source, '1.00')
    a = reconcile(client, a); old = inspect(client, a)['fingerprint']
    assert inspect(client, a)['reconciliation_current']
    b = bind(client, b, source, '1.00')
    assert inspect(client, a)['fingerprint'] != old and not inspect(client, a)['reconciliation_current']


def test_restart_and_empty_store_restore_keep_exact_account_history_and_command_cache(client, setup, tmp_path):
    person = active(client); row = approved(client, person); row = bind(client, row, leave(client, person, 'recorded'))
    row = reconcile(client, row); before = snapshot(setup)
    restored = Store(tmp_path / 'restored-people', 'people'); restored.restore_empty(before)
    assert restored.export() == before
    restarted = TestClient(create_app(setup[2], password='unused-existing-identity', today=lambda: __import__('datetime').date(2026,9,14)), base_url='http://127.0.0.1')
    login = restarted.post('/api/login', json={'username':'admin','password':'Synthetic-Test-2026!'})
    assert login.status_code == 200
    assert restarted.get(BASE + '/' + row['id']).json() == row
    assert inspect(restarted, row)['reconciliation_current']
