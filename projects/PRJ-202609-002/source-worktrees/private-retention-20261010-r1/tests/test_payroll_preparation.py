"""Fictional H-10 input preparation; never an actual salary/payment assertion."""
from copy import deepcopy
from hashlib import sha256
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from app import create_app
from core.store import Store, encoded
from tests.test_flows import active, cmd, completion, employee, key, post, tasks, material_plan
from tests.test_time_requests import request as time_request

BASE = '/api/people/payroll'


def batch(client, status=200, **values):
    return post(client, BASE, {'key': key(), 'code': 'TEST-PAY-' + key()[:8],
        'period': '2026-09', 'cutoff_on': '2026-09-14', 'due': '2026-09-14',
        'note': '测试工资输入，不作真实结算', 'synthetic': True, **values}, status)


def context(client, row):
    response = client.get(BASE + '/' + row['id'] + '/review')
    assert response.status_code == 200, response.text
    return response.json()


def source_cmd(client, row, **values):
    return completion(row, source_fingerprint=context(client, row)['current_sources']['fingerprint'], **values)


def upload(client, row, name='测试薪酬依据.txt', raw=b'Fictional payroll source, no real people'):
    response = client.post(BASE + '/' + row['id'] + '/originals', content=raw, headers={
        'Content-Type': 'application/octet-stream', 'X-Command-Key': key(), 'X-Record-Version': str(row['version']),
        'X-File-Name': quote(name), 'X-Change-Reason': quote('测试工资资料上传')})
    assert response.status_code == 200, response.text
    row = response.json()
    return row, row['data']['originals'][-1]


def line(original, amount='100.00', category='earning', label='测试固定输入'):
    return {'label': label, 'category': category, 'amount': amount,
            'original_id': original, 'reference': '测试已有规则或明细 PAY-01'}


def inputs(client, row, person, lines, included=True, status=200):
    return post(client, BASE + '/' + row['id'] + '/employees/' + person['id'],
                source_cmd(client, row, lines=lines, included=included), status)


def prepared(client, person=None):
    person = person or active(client)
    row, ref = upload(client, batch(client))
    row = inputs(client, row, person, [line(ref), line(ref, '10.10', 'deduction', '测试扣款输入')])
    row = post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row))
    return row, person, ref


def statement(client, row, person, ref, status=200, **values):
    return post(client, BASE + '/' + row['id'] + '/statements/' + person['id'], source_cmd(client, row,
        **{'gross': '100', 'deductions': '10.10', 'net': '89.90', 'original_id': ref,
           'reference': '测试独立结算表 STMT-01', **values}), status)


def test_monthly_input_statement_difference_archive_reminder_and_export(client, setup):
    row, person, input_ref = prepared(client)
    assert row['data']['status'] == 'prepared'
    check = context(client, row)
    assert check['totals'] == {'gross': '100.00', 'deductions': '10.10', 'net': '89.90'}
    assert not check['can_reconcile'] and check['differences']
    post(client, BASE + '/' + row['id'] + '/reconcile', source_cmd(client, row), 409)
    notices = post(client, '/api/reminders/people/refresh?source=payroll', {})
    reminder = next(r for r in notices if r['data']['step'] == 'reconcile')
    read = post(client, '/api/reminders/people/' + reminder['id'] + '/action?source=payroll', cmd(reminder, action='read'))
    assert read['data']['status'] == 'open' and not read['data']['unread']
    row, statement_ref = upload(client, row, '测试独立结算表.txt', b'Fictional independently produced statement')
    row = statement(client, row, person, statement_ref, net='88.00')
    assert context(client, row)['differences']
    before = setup[1].state.domains['people_admin'].people.export()
    post(client, BASE + '/' + row['id'] + '/reconcile', source_cmd(client, row), 409)
    assert setup[1].state.domains['people_admin'].people.export() == before
    row = statement(client, row, person, statement_ref)
    row = post(client, BASE + '/' + row['id'] + '/reconcile', source_cmd(client, row))
    row = post(client, BASE + '/' + row['id'] + '/archive', source_cmd(client, row))
    assert row['data']['status'] == 'archived'
    assert row['data']['cycles'][0]['employees'][person['id']]['lines'][0]['original_id'] == input_ref
    assert row['data']['cycles'][0]['reconciled'] and row['data']['cycles'][0]['archived']
    check = context(client, row)
    assert not check['payment_verified'] and not check['professional_approval_verified']
    notices = post(client, '/api/reminders/people/refresh?source=payroll', {})
    assert all(n['data']['status'] == 'closed' for n in notices if n['data']['case_id'] == row['id'])
    envelope = client.get(BASE + '/' + row['id'] + '/export').json()
    assert sha256(encoded(envelope['payload']).encode()).hexdigest() == envelope['sha256']
    assert len(envelope['payload']['originals']) == 2
    assert not envelope['payload']['payment_verified']
    raw = client.get(BASE + '/' + row['id'] + '/originals/' + statement_ref)
    assert raw.content == b'Fictional independently produced statement' and raw.headers['cache-control'] == 'no-store'
    csv_data = client.get(BASE + '/' + row['id'] + '/inputs.csv')
    assert csv_data.status_code == 200 and csv_data.content.startswith(b'\xef\xbb\xbf')
    assert '89.90' not in csv_data.text and '100.00' in csv_data.text


def test_manual_roster_disposition_includes_onboarding_and_departure_not_guessed(client):
    person, pending = active(client), employee(client)
    row, ref = upload(client, batch(client))
    assert {r['id'] for r in context(client, row)['current_sources']['employees']} == {person['id'], pending['id']}
    row = inputs(client, row, person, [line(ref)])
    post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row), 409)
    row = inputs(client, row, pending, [line(ref)])
    assert not context(client, row)['can_prepare']
    row = inputs(client, row, pending, [], included=False)
    assert context(client, row)['can_prepare']
    row = post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row))
    person = post(client, '/api/people/records/' + person['id'] + '/depart', cmd(person, end='2026-09-10', confirmed=True))
    check = context(client, row)
    assert check['source_stale'] and check['needs_recheck']
    assert person['id'] in {r['id'] for r in check['current_sources']['employees']}


def test_time_source_requires_actual_result_explicit_reference_and_no_auto_proration(client):
    person = active(client)
    time = time_request(client, person)
    row, ref = upload(client, batch(client))
    row = inputs(client, row, person, [line(ref, '0.10'), line(ref, '0.20', label='测试另一输入')])
    assert context(client, row)['totals']['gross'] == '0.30'
    post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row), 409)
    post(client, BASE + '/' + row['id'] + '/time-items/' + time['id'], source_cmd(client, row, included=True), 409)
    row = post(client, BASE + '/' + row['id'] + '/time-items/' + time['id'], source_cmd(client, row, included=False))
    assert context(client, row)['can_prepare']
    time = post(client, '/api/people/time-requests/' + time['id'] + '/decision',
                cmd(time, outcome='approved', reference='测试已有审批', note='测试已核对', confirmed=True))
    time = post(client, '/api/people/time-requests/' + time['id'] + '/actual',
                cmd(time, occurred_on='2026-09-14', reference='测试实际结果', note='测试真实发生登记', confirmed=True))
    assert context(client, row)['source_stale']
    row = post(client, BASE + '/' + row['id'] + '/refresh-sources', source_cmd(client, row))
    assert not context(client, row)['can_prepare']  # Reconfirm, not just refresh.
    row = inputs(client, row, person, [line(ref, '0.10'), line(ref, '0.20', label='测试另一输入')])
    row = post(client, BASE + '/' + row['id'] + '/time-items/' + time['id'], source_cmd(client, row, included=True))
    assert context(client, row)['can_prepare'] and context(client, row)['totals']['gross'] == '0.30'


def test_source_change_requires_reopen_and_preserves_original_prepared_cycle(client):
    row, person, ref = prepared(client)
    original_cycle = deepcopy(row['data']['cycles'][0])
    another = active(client)
    check = context(client, row)
    assert check['source_stale'] and check['needs_recheck']
    post(client, BASE + '/' + row['id'] + '/refresh-sources', source_cmd(client, row), 409)
    row = post(client, BASE + '/' + row['id'] + '/reopen', completion(row))
    row = post(client, BASE + '/' + row['id'] + '/refresh-sources', source_cmd(client, row))
    row = inputs(client, row, person, [line(ref)])
    row = inputs(client, row, another, [], included=False)
    row = post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row))
    assert len(row['data']['cycles']) == 2
    assert {k: v for k, v in row['data']['cycles'][0].items() if k != 'reopened'} == {
        k: v for k, v in original_cycle.items() if k != 'reopened'}
    assert row['data']['cycles'][0]['reopened']


def test_stale_sources_keep_entered_and_prepared_amounts_visible_but_block_confirmation(client, setup):
    row, person, ref = prepared(client)
    row, statement_ref = upload(client, row, '测试独立结算表.txt')
    row = statement(client, row, person, statement_ref)
    row = post(client, BASE + '/' + row['id'] + '/reconcile', source_cmd(client, row))
    row = post(client, BASE + '/' + row['id'] + '/archive', source_cmd(client, row))
    original = deepcopy(row)
    time_request(client, person)
    store = setup[1].state.domains['people_admin'].people
    before = store.export()
    check = context(client, row)
    expected = {'gross': '100.00', 'deductions': '10.10', 'net': '89.90'}
    assert check['totals'] == expected  # Invalid sources do not erase already entered amounts.
    assert check['prepared_totals'] == expected  # Separately identify the retained prepared cycle.
    assert check['amounts'][0]['employee_id'] == person['id']
    assert check['source_stale'] and check['needs_recheck']
    assert not check['can_prepare'] and not check['can_reconcile'] and not check['can_archive']
    assert not any('尚无纳入准备的员工' in issue for issue in check['problems'])
    assert not any('未纳入本轮的员工' in issue['message'] for issue in check['differences'])
    assert check['record'] == original and store.export() == before
    notices = post(client, '/api/reminders/people/refresh?source=payroll', {})
    assert any(n['data']['case_id'] == row['id'] and n['data']['step'] == 'recheck'
               and n['data']['status'] == 'open' for n in notices)


def test_employee_removed_from_current_scope_does_not_replace_prepared_totals_with_zero(client, setup):
    row, person, ref = prepared(client)
    original_cycle = deepcopy(row['data']['cycles'][0])
    store = setup[1].state.domains['people_admin'].people
    data = deepcopy(person['data'])
    data['start'] = '2026-10-01'  # Simulate a later source correction, not automatic payroll eligibility.
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), person['id']))
    before = store.export()
    check = context(client, row)
    assert check['current_sources']['employees'] == [] and check['amounts'] == []
    assert check['prepared_totals'] == original_cycle['totals'] == {
        'gross': '100.00', 'deductions': '10.10', 'net': '89.90'}
    assert check['source_stale'] and check['needs_recheck'] and not check['can_reconcile']
    assert check['record']['data']['cycles'][0] == original_cycle and store.export() == before


def test_wrong_original_and_reused_input_evidence_refused(client):
    row, person, ref = prepared(client)
    statement(client, row, person, ref, status=409)
    another, foreign = upload(client, batch(client))
    statement(client, row, person, foreign, status=404)
    wrong = post(client, BASE + '/' + another['id'] + '/employees/' + person['id'],
        source_cmd(client, another, included=True, lines=[line(ref)]), 404)
    assert wrong.get('message') or wrong.get('detail')


@pytest.mark.parametrize('damage', ['bytes', 'owner', 'pinned'])
def test_evidence_corruption_blocks_preparation_without_erasing_history(client, setup, damage):
    person = active(client)
    row, ref = upload(client, batch(client))
    row = inputs(client, row, person, [line(ref)])
    store = setup[1].state.domains['people_admin'].people
    target = store.get(ref if damage != 'pinned' else row['id'])
    data = deepcopy(target['data'])
    if damage == 'bytes':
        data['content_base64'] = '!!!!'
    elif damage == 'owner':
        data['owner_id'] = person['id']
    else:
        data['employees'][person['id']]['lines'][0]['original']['sha256'] = '0' * 64
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), target['id']))
    before = store.export()
    assert not context(client, row)['can_prepare']
    post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row), 409)
    assert store.export() == before


@pytest.mark.parametrize('amount', ['-0.01', '0.001', 'NaN', 'Infinity', '1000000000000'])
def test_salary_amounts_are_bounded_exact_decimal(client, amount):
    person = active(client)
    row, ref = upload(client, batch(client))
    inputs(client, row, person, [line(ref, amount)], status=422)


def test_net_negative_and_empty_batch_cannot_be_prepared(client):
    person = active(client)
    row, ref = upload(client, batch(client))
    row = inputs(client, row, person, [], included=False)
    assert not context(client, row)['can_prepare']
    row = inputs(client, row, person, [line(ref, '1'), line(ref, '2', 'deduction', '测试高额扣款')])
    assert context(client, row)['totals']['net'] == '-1.00'
    post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row), 409)


def test_wrong_kind_csrf_auth_version_command_replay_and_cutoff(client, setup):
    person = active(client)
    row = batch(client, code='TEST-PAY-REPLAY')
    assert batch(client, code='TEST-PAY-REPLAY') == row
    batch(client, code='TEST-PAY-REPLAY', note='测试不同内容', status=409)
    batch(client, cutoff_on='2026-09-15', status=409)
    batch(client, cutoff_on='2026-08-31', status=422)
    assert client.get(BASE + '/' + person['id']).status_code == 404
    body = completion(row)
    row = post(client, BASE + '/' + row['id'] + '/cancel', body)
    assert post(client, BASE + '/' + row['id'] + '/cancel', body) == row
    post(client, BASE + '/' + row['id'] + '/cancel', {**body, 'note': '测试不同原因'}, 409)
    outsider = TestClient(setup[1], base_url='http://127.0.0.1')
    assert outsider.get(BASE).status_code == 401
    client.headers.pop('x-csrf-token')
    batch(client, status=403)


def test_old_source_fingerprint_refused_even_when_batch_version_unchanged(client, setup, monkeypatch):
    person = active(client)
    row, ref = upload(client, batch(client))
    prior = source_cmd(client, row, included=True, lines=[line(ref)])
    active(client)
    post(client, BASE + '/' + row['id'] + '/employees/' + person['id'], prior, 409)
    row = post(client, BASE + '/' + row['id'] + '/refresh-sources', source_cmd(client, row))
    engine = setup[1].state.domains['people_admin'].payroll
    original, calls = engine.sources, []
    def changed(*args):
        value = original(*args)
        calls.append(1)
        if len(calls) > 1:
            value['fingerprint'] = '0' * 64
        return value
    body = source_cmd(client, row, included=True, lines=[line(ref)])
    before = engine.store.export()
    monkeypatch.setattr(engine, 'sources', changed)
    post(client, BASE + '/' + row['id'] + '/employees/' + person['id'], body, 409)
    assert engine.store.export() == before


@pytest.mark.parametrize('field', ['employees', 'time_items', 'statements', 'cycles'])
def test_bad_persisted_containers_refuse_without_500_or_history_mutation(client, setup, field):
    row, person, ref = prepared(client)
    store = setup[1].state.domains['people_admin'].people
    data = deepcopy(row['data'])
    data[field] = 'malformed'
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    before = store.export()
    assert client.get(BASE + '/' + row['id'] + '/review').status_code == 409
    post(client, BASE + '/' + row['id'] + '/reopen', completion(row), 409)
    assert store.export() == before


def test_csv_defends_spreadsheet_formula_and_gets_are_read_only(client, setup):
    person = active(client)
    row, ref = upload(client, batch(client))
    row = inputs(client, row, person, [line(ref, label='=SUM(A1:A2)')])
    store = setup[1].state.domains['people_admin'].people
    before = store.export()
    assert "'=SUM(A1:A2)" in client.get(BASE + '/' + row['id'] + '/inputs.csv').text
    context(client, row)
    client.get(BASE + '/' + row['id'] + '/export')
    assert store.export() == before


def test_store_restore_and_application_rebuild_preserve_cycles_and_originals(client, setup, tmp_path):
    row, person, ref = prepared(client)
    store = setup[1].state.domains['people_admin'].people
    source = store.export()
    recovered = Store(tmp_path / 'payroll-restored', 'people')
    recovered.restore_empty(source)
    assert recovered.export() == source
    again = create_app(setup[2], password='unused-existing-identity')
    assert again.state.domains['people_admin'].payroll.get(row['id']) == row
    assert recovered.get(ref) == store.get(ref)


def test_current_amount_cannot_replace_prepared_input_without_explicit_reopen(client, setup):
    row, person, ref = prepared(client)
    store = setup[1].state.domains['people_admin'].people
    data = deepcopy(row['data'])
    data['employees'][person['id']]['lines'][0]['amount'] = '120.00'
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    check = context(client, row)
    assert check['needs_recheck'] and not check['can_reconcile']
    row, independent = upload(client, store.get(row['id']), '测试独立金额表.txt')
    row = post(client, BASE + '/' + row['id'] + '/statements/' + person['id'],
        source_cmd(client, row, gross='120', deductions='10.10', net='109.90', original_id=independent,
                   reference='测试不应跳过重新准备'))
    post(client, BASE + '/' + row['id'] + '/reconcile', source_cmd(client, row), 409)
    assert row['data']['cycles'][0]['employees'][person['id']]['lines'][0]['amount'] == '100.00'


@pytest.mark.parametrize('damage', ['inconsistent', 'missing', 'nonmoney'])
def test_saved_cycle_totals_are_checked_before_display_or_confirmation(client, setup, damage):
    row, person, ref = prepared(client)
    row, external = upload(client, row, '测试独立结算资料.txt')
    row = statement(client, row, person, external)
    store = setup[1].state.domains['people_admin'].people
    data = deepcopy(row['data'])
    totals = data['cycles'][0]['totals']
    if damage == 'inconsistent':
        totals.update(gross='130.00', net='119.90')
    elif damage == 'missing':
        del totals['gross']
    else:
        totals['net'] = 'NaN'
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), row['id']))
    before = store.export()
    assert client.get(BASE + '/' + row['id'] + '/review').status_code == 409
    assert client.get(BASE + '/' + row['id'] + '/export').status_code == 409
    post(client, BASE + '/' + row['id'] + '/reconcile',
         completion(row, source_fingerprint=data['sources']['fingerprint']), 409)
    assert store.export() == before


def test_current_policy_change_invalidates_payroll_reference_even_if_time_record_unchanged(client):
    from tests.test_people_policies import draft, enable
    from tests.test_native_time_policy import link, bind, fill, decide, actual
    person = active(client)
    policy = enable(client, draft(client))
    time = time_request(client, person)
    time = bind(client, time, [link(policy), link(policy, 'actual')])
    time = actual(client, fill(client, decide(client, fill(client, time, policy)), policy, 'actual'))
    row, ref = upload(client, batch(client))
    row = inputs(client, row, person, [line(ref)])
    row = post(client, BASE + '/' + row['id'] + '/time-items/' + time['id'], source_cmd(client, row, included=True))
    row = post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row))
    old_time = client.get('/api/people/time-requests/' + time['id']).json()
    enable(client, draft(client, revision=2))
    assert client.get('/api/people/time-requests/' + time['id']).json() == old_time
    check = context(client, row)
    assert check['source_stale'] and check['needs_recheck']
    assert not check['current_sources']['time_items'][0]['usable']


def test_production_fictional_cold_restore_preserves_recheck_and_can_continue(tmp_path):
    from core.mode import data_root
    from deploy.recovery import backup, restore
    from tests.test_real_mode import connect
    root = data_root(tmp_path / 'payroll-real', 'production', initialize=True)
    client, app = connect(root)
    person = post(client, '/api/people/records', {'key': key(), 'code': 'PAY-EMP-01', 'name': '虚构工资资料员工',
        'role': '虚构岗位', 'start': '2026-09-01', 'probation_end': '2026-10-01', 'synthetic': False})
    person = material_plan(client, person)
    person = tasks(client, person)
    person = post(client, '/api/people/records/' + person['id'] + '/activate', completion(person))
    row, ref = upload(client, batch(client, code='PAY-COLD-01', synthetic=False))
    row = inputs(client, row, person, [line(ref), line(ref, '10.10', 'deduction', '虚构扣款输入')])
    row = post(client, BASE + '/' + row['id'] + '/prepare', source_cmd(client, row))
    person = post(client, '/api/people/records/' + person['id'] + '/depart', cmd(person, end='2026-09-15', confirmed=True))
    before = context(client, row)
    assert before['needs_recheck']
    notices = post(client, '/api/reminders/people/refresh?source=payroll', {})
    reminder = next(n for n in notices if n['data']['step'] == 'recheck')
    people_before = app.state.domains['people_admin'].people.export()
    client.close()
    saved = tmp_path / 'payroll-private-backup.zip'
    backup(root, saved)
    restored_root = tmp_path / 'payroll-cold-restored'
    restore(saved, restored_root)
    recovered, rebuilt = connect(restored_root)
    assert rebuilt.state.domains['people_admin'].people.export() == people_before
    assert context(recovered, row) == before
    raw = recovered.get(BASE + '/' + row['id'] + '/originals/' + ref)
    assert sha256(raw.content).hexdigest() == before['originals'][0]['sha256']
    row = post(recovered, BASE + '/' + row['id'] + '/reopen', completion(row))
    row = post(recovered, BASE + '/' + row['id'] + '/refresh-sources', source_cmd(recovered, row))
    row = inputs(recovered, row, person, [line(ref), line(ref, '10.10', 'deduction', '虚构扣款输入')])
    row = post(recovered, BASE + '/' + row['id'] + '/prepare', source_cmd(recovered, row))
    row, statement_ref = upload(recovered, row, '虚构独立结算依据.txt', b'Fictional restored settlement')
    row = statement(recovered, row, person, statement_ref)
    row = post(recovered, BASE + '/' + row['id'] + '/reconcile', source_cmd(recovered, row))
    row = post(recovered, BASE + '/' + row['id'] + '/archive', source_cmd(recovered, row))
    assert len(row['data']['cycles']) == 2 and row['data']['status'] == 'archived'
    notices = post(recovered, '/api/reminders/people/refresh?source=payroll', {})
    assert next(n for n in notices if n['id'] == reminder['id'])['data']['status'] == 'closed'
    recovered.close()
