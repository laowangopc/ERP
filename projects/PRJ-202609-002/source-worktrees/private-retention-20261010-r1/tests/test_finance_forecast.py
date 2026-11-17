"""F12 synthetic business chain, trust boundaries and recoverable cashbook records."""
from copy import deepcopy
from datetime import date
import base64
from hashlib import sha256
from urllib.parse import quote
from uuid import uuid4
import pytest
from core.store import Store, encoded
from tests.test_cashbook import confirmed as cash_confirmed, draft as cash_draft
from tests.test_finance_planning import plan

BASE = '/api/finance-operations/forecast'


def opening(client, period='2026-09', balance='1000.00', version=0, **extra):
    body = {'key': str(uuid4()), 'version': version, 'balance': balance, 'currency': 'CNY',
            'coverage': 'all_recorded_cash_accounts', 'basis_reference': 'SYN month-start balance',
            'note': '合成测试：已核对全部已登记人民币资金账户的月初资金。',
            'confirmed': True, 'synthetic': True, **extra}
    response = client.post(BASE + '/opening/' + period, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def evidence(client, row, *, content=b'SYNTHETIC opening-funds basis, not a real bank record'):
    response = client.post(f'{BASE}/openings/{row["id"]}/originals', content=content,
        headers={'content-type': 'application/octet-stream', 'x-command-key': str(uuid4()),
                 'x-record-version': str(row['version']), 'x-file-name': quote('SYN月初资金依据.txt'),
                 'x-change-reason': quote('合成测试资料，不含真实银行或公司信息')})
    assert response.status_code == 200, response.text
    return response.json()


def confirm_body(row, **extra):
    return {'key': str(uuid4()), 'version': row['version'],
            'evidence_ids': row['data']['originals'], 'note': '合成测试：已逐件核对月初资金和账户范围。',
            'confirmed': True, 'synthetic': True, **extra}


def confirm(client, row):
    response = client.post(f'{BASE}/openings/{row["id"]}/confirm', json=confirm_body(row))
    assert response.status_code == 200, response.text
    return response.json()


def ready(client, period='2026-09', balance='1000.00'):
    return confirm(client, evidence(client, opening(client, period, balance)))


def projection(client, period='2026-09', months=3):
    response = client.get(BASE + '/projection', params={'start_period': period, 'months': months})
    assert response.status_code == 200, response.text
    return response.json()


def reopen(client, row):
    response = client.post(f'{BASE}/openings/{row["id"]}/reopen', json={
        'key': str(uuid4()), 'version': row['version'], 'note': '合成测试：重新核对资金范围和原件。',
        'confirmed': True, 'synthetic': True})
    assert response.status_code == 200, response.text
    return response.json()


def test_missing_opening_is_unknown_not_zero(client):
    plan(client, inflow='300.00', outflow='200.00')
    report = projection(client, months=1)
    assert not report['complete'] and report['initial_balance'] is None
    assert report['rows'][0]['ending_balance'] is None
    assert report['rows'][0]['funding_gap'] is None
    assert '不会用零' in report['opening']['problem']


def test_opening_draft_proof_confirm_projection_chain(client, setup):
    row = opening(client)
    assert not client.get(BASE + '/opening/2026-09').json()['current']
    row = evidence(client, row)
    raw = client.get(f'{BASE}/openings/{row["id"]}/originals/{row["data"]["originals"][0]}')
    assert raw.status_code == 200 and b'SYNTHETIC opening' in raw.content
    assert raw.headers['cache-control'] == 'no-store'
    row = confirm(client, row)
    detail = client.get(BASE + '/opening/2026-09').json()
    assert detail['current'] and detail['opening']['version'] == row['version']
    assert len(detail['opening']['data']['history']) == 1
    plan(client, inflow='300.00', outflow='200.00')
    cash_confirmed(client, direction='receipt', reference='SYN-inflow', amount='400.00')
    cash_confirmed(client, reference='SYN-outflow', amount='50.00')
    book = setup[1].state.cashbook.store
    before = book.export()
    report = projection(client, months=1)
    first = report['rows'][0]
    assert report['complete'] and report['initial_balance'] == '1000.00'
    assert first['actual'] == {'net_inflow': '400.00', 'net_outflow': '50.00', 'net_cashflow': '350.00'}
    assert first['remaining'] == {'net_inflow': '0.00', 'net_outflow': '150.00'}
    assert first['projected'] == {'net_inflow': '400.00', 'net_outflow': '200.00'}
    assert first['ending_balance'] == '1200.00' and first['funding_gap'] == '0.00'
    assert len(first['entries']) == 2 and book.export() == before
    assert '不是实时银行余额' in report['data_boundary']


def test_explicit_zero_is_known_and_gap_remains_negative(client):
    ready(client, balance='0.00')
    plan(client, inflow='0.00', outflow='0.10')
    first = projection(client, months=1)['rows'][0]
    assert first['opening_balance'] == '0.00'
    assert first['ending_balance'] == '-0.10' and first['funding_gap'] == '0.10'


def test_month_roll_forward_exact_decimals(client):
    ready(client, balance='0.10')
    plan(client, inflow='0.20', outflow='0.00')
    plan(client, period='2026-10', inflow='0.00', outflow='0.40')
    report = projection(client, months=2)
    assert report['complete']
    assert [row['ending_balance'] for row in report['rows']] == ['0.30', '-0.10']
    assert report['rows'][1]['opening_balance'] == '0.30'


def test_missing_month_interrupts_later_balance_not_cash_estimate(client):
    ready(client)
    plan(client, inflow='0.00', outflow='100.00')
    plan(client, period='2026-11', inflow='50.00', outflow='20.00')
    report = projection(client)
    assert not report['complete']
    assert report['rows'][0]['ending_balance'] == '900.00'
    assert report['rows'][1]['projected']['net_inflow'] is None
    assert report['rows'][1]['ending_balance'] is None
    assert report['rows'][2]['projected']['net_inflow'] == '50.00'
    assert report['rows'][2]['ending_balance'] is None
    assert report['rows'][1]['issues'][0]['kind'] == 'approved_plan_missing'


def test_draft_or_reopened_plan_never_used_as_approved(client):
    ready(client)
    body = {'key': str(uuid4()), 'version': 0, 'planned_inflow': '0', 'planned_outflow': '500',
            'lines': [], 'note': '合成待批准计划', 'confirmed': True, 'synthetic': True}
    result = client.post('/api/finance-operations/analysis/plans/2026-09', json=body)
    assert result.status_code == 200
    first = projection(client, months=1)['rows'][0]
    assert first['plan']['status'] == 'draft' and first['ending_balance'] is None
    approved = plan(client, version=result.json()['version'], outflow='500')
    assert projection(client, months=1)['complete']
    response = client.post('/api/finance-operations/analysis/plans/2026-09/reopen', json={
        'key': str(uuid4()), 'version': approved['version'], 'note': '合成测试：原计划需要重新核对。',
        'confirmed': True, 'synthetic': True})
    assert response.status_code == 200
    first = projection(client, months=1)['rows'][0]
    assert first['plan']['status'] == 'reopened' and first['ending_balance'] is None


def test_plan_revision_changes_projection_and_requires_reapproval(client):
    ready(client)
    old = plan(client, outflow='500')
    before = projection(client, months=1)
    changed = plan(client, version=old['version'], outflow='600')
    after = projection(client, months=1)
    assert changed['version'] > old['version']
    assert before['fingerprint'] != after['fingerprint']
    assert after['rows'][0]['ending_balance'] == '400.00'


def test_reopen_revision_preserves_prior_confirmation_and_invalidates(client):
    row = ready(client)
    plan(client, outflow='100')
    assert projection(client, months=1)['complete']
    row = reopen(client, row)
    assert not projection(client, months=1)['complete']
    row = opening(client, balance='2000', version=row['version'])
    assert row['data']['status'] == 'draft' and row['data']['confirmation'] is None
    assert len(row['data']['history']) == 3
    prior = row['data']['history'][1]
    assert prior['confirmation']['evidence_ids'] and prior['facts']['balance'] == '1000.00'
    row = confirm(client, row)
    assert projection(client, months=1)['rows'][0]['ending_balance'] == '1900.00'


def test_confirmed_opening_upload_requires_reopen(client, setup):
    row = ready(client)
    before = setup[1].state.cashbook.store.export()
    response = client.post(f'{BASE}/openings/{row["id"]}/originals', content=b'SYN extra basis', headers={
        'content-type': 'application/octet-stream', 'x-command-key': str(uuid4()),
        'x-record-version': str(row['version']), 'x-file-name': quote('SYN补充.txt'),
        'x-change-reason': quote('合成补充依据')})
    assert response.status_code == 409 and setup[1].state.cashbook.store.export() == before
    assert evidence(client, reopen(client, row))['data']['status'] == 'draft'


def test_missing_corrupt_or_replaced_opening_original_blocks(client, setup):
    row = ready(client)
    plan(client)
    store = setup[1].state.cashbook.store
    reference = row['data']['originals'][0]
    with store.connect() as db:
        original = store.get(reference, db)
        data = deepcopy(original['data'])
        raw = b'SYN replaced file; own internally-consistent bytes but not confirmed basis'
        data.update(content_base64=base64.b64encode(raw).decode(), size=len(raw), sha256=sha256(raw).hexdigest())
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), reference))
    report = projection(client, months=1)
    assert not report['complete'] and '依据已变化' in report['opening']['problem']


def test_unverifiable_cash_is_not_silently_zero(client, setup):
    ready(client)
    plan(client, outflow='200')
    cash = cash_confirmed(client, reference='SYN tamper', amount='100')
    store = setup[1].state.cashbook.store
    with store.connect() as db:
        original = store.get(cash['data']['originals'][0], db)
        data = deepcopy(original['data']); data['sha256'] = '0' * 64
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(data), original['id']))
    report = projection(client, months=1)
    first = report['rows'][0]
    assert not report['complete'] and first['ending_balance'] is None
    assert first['projected']['net_outflow'] is None
    assert first['issues'][0]['entry_id'] == cash['id']
    assert first['entries'][0]['current'] is False


def test_refunds_are_net_actuals_no_double_count(client):
    ready(client)
    plan(client, inflow='500', outflow='200')
    paid = cash_confirmed(client, reference='SYN paid', amount='250')
    cash_confirmed(client, direction='refund_in', parent_id=paid['id'], reference='SYN returned', amount='50')
    received = cash_confirmed(client, direction='receipt', reference='SYN received', amount='600')
    cash_confirmed(client, direction='refund_out', parent_id=received['id'], reference='SYN repaid', amount='100')
    row = projection(client, months=1)['rows'][0]
    assert row['actual']['net_inflow'] == '500.00' and row['actual']['net_outflow'] == '200.00'
    assert row['remaining'] == {'net_inflow': '0.00', 'net_outflow': '0.00'}
    assert row['ending_balance'] == '1300.00'


def test_draft_cash_not_counted_and_actual_source_change_refreshes(client):
    ready(client)
    plan(client, inflow='0', outflow='50')
    cash_draft(client, reference='SYN draft', amount='500')
    before = projection(client, months=1)
    assert not before['rows'][0]['entries']
    cash_confirmed(client, reference='SYN actual', amount='70')
    after = projection(client, months=1)
    assert before['fingerprint'] != after['fingerprint']
    assert after['rows'][0]['ending_balance'] == '930.00'


def test_past_months_never_forecast_expired_plan_remainders(client):
    ready(client, period='2026-08')
    plan(client, period='2026-08', inflow='5000', outflow='2000')
    cash_confirmed(client, reference='SYN August', occurred_on='2026-08-31', amount='200')
    report = projection(client, period='2026-08', months=1)
    first = report['rows'][0]
    assert report['complete'] and first['status'] == 'actual_only'
    assert first['remaining'] == {'net_inflow': '0.00', 'net_outflow': '0.00'}
    assert first['ending_balance'] == '800.00'


def test_past_actual_only_month_needs_no_historical_plan(client):
    ready(client, period='2026-08')
    report = projection(client, period='2026-08', months=1)
    assert report['complete'] and report['rows'][0]['plan'] is None
    assert report['rows'][0]['status'] == 'actual_only'


def test_future_opening_cannot_be_confirmed_as_actual(client, setup):
    row = evidence(client, opening(client, period='2026-10'))
    before = setup[1].state.cashbook.store.export()
    response = client.post(f'{BASE}/openings/{row["id"]}/confirm', json=confirm_body(row))
    assert response.status_code == 422 and setup[1].state.cashbook.store.export() == before


@pytest.mark.parametrize('extra', [{'balance': '-0.01'}, {'balance': '0.001'}, {'balance': 'NaN'},
    {'balance': 'Infinity'}, {'balance': '1000000000000.00'}, {'currency': 'USD'},
    {'coverage': 'one_account_only'}, {'confirmed': False}, {'actor': 'forged-owner'}, {'synthetic': False}])
def test_invalid_opening_input_rejected_without_write(client, setup, extra):
    before = setup[1].state.cashbook.store.export()
    response = client.post(BASE + '/opening/2026-09', json={'key': str(uuid4()), 'version': 0,
        'balance': '100', 'currency': 'CNY', 'coverage': 'all_recorded_cash_accounts',
        'basis_reference': 'SYN balance', 'note': '合成月初资金核对依据说明。', 'confirmed': True,
        'synthetic': True, **extra})
    assert response.status_code == 422, response.text
    assert setup[1].state.cashbook.store.export() == before


@pytest.mark.parametrize('period,months', [('2026-00', 1), ('2026-13', 1), ('1999-12', 1),
    ('2100-01', 1), ('2026-9', 1), ('2026-09', 0), ('2026-09', 13), ('2099-12', 2)])
def test_bad_horizon_rejected(client, period, months):
    response = client.get(BASE + '/projection', params={'start_period': period, 'months': months})
    assert response.status_code == 422, response.text


def test_horizon_year_boundary_and_max_12(client, setup):
    ready(client)
    report = projection(client, months=12)
    assert len(report['rows']) == 12 and report['rows'][-1]['period'] == '2027-08'
    report = projection(client, period='2099-12', months=1)
    assert report['rows'][0]['period'] == '2099-12'


def test_confirmation_duplicate_or_foreign_proof_refused(client, setup):
    own = evidence(client, opening(client))
    other = evidence(client, opening(client, period='2026-08'))
    before = setup[1].state.cashbook.store.export()
    for references in ([], [own['data']['originals'][0]] * 2, other['data']['originals']):
        response = client.post(f'{BASE}/openings/{own["id"]}/confirm',
                               json=confirm_body(own, evidence_ids=references))
        assert response.status_code in {404, 422}
    assert setup[1].state.cashbook.store.export() == before


def test_stale_revision_and_confirmation_refused(client, setup):
    row = opening(client)
    with_proof = evidence(client, row)
    before = setup[1].state.cashbook.store.export()
    response = client.post(f'{BASE}/openings/{row["id"]}/confirm', json=confirm_body(with_proof, version=row['version']))
    assert response.status_code == 409
    response = client.post(BASE + '/opening/2026-09', json={
        'key': str(uuid4()), 'version': row['version'], 'balance': '1000', 'currency': 'CNY',
        'coverage': 'all_recorded_cash_accounts', 'basis_reference': 'SYN stale',
        'note': '合成测试：旧版本不能覆盖新版本。', 'confirmed': True, 'synthetic': True})
    assert response.status_code == 409 and setup[1].state.cashbook.store.export() == before


def test_save_and_confirm_retry_are_idempotent(client, setup):
    row = evidence(client, opening(client))
    body = confirm_body(row)
    a = client.post(f'{BASE}/openings/{row["id"]}/confirm', json=body)
    before = setup[1].state.cashbook.store.export()
    b = client.post(f'{BASE}/openings/{row["id"]}/confirm', json=body)
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert setup[1].state.cashbook.store.export() == before
    body['note'] = '合成测试：同一操作标识修改内容。'
    assert client.post(f'{BASE}/openings/{row["id"]}/confirm', json=body).status_code == 409


def test_forecast_is_browser_owner_only_no_csrf_no_read_tool_write(client, setup):
    row = evidence(client, opening(client))
    before = setup[1].state.cashbook.store.export()
    token = client.headers.pop('x-csrf-token')
    assert client.post(f'{BASE}/openings/{row["id"]}/confirm', json=confirm_body(row)).status_code == 403
    assert client.get(BASE + '/projection?start_period=2026-09&months=1').status_code == 200
    assert setup[1].state.cashbook.store.export() == before
    client.headers['x-csrf-token'] = token
    assert client.post('/api/logout').status_code == 200
    assert client.get(BASE + '/projection?start_period=2026-09&months=1').status_code == 401


def test_export_restore_keeps_opening_original_and_audit_chain(client, setup, tmp_path):
    row = ready(client)
    plan(client, outflow='25')
    cash_confirmed(client, reference='SYN snapshot', amount='20')
    report = projection(client, months=1)
    snapshot = setup[1].state.cashbook.store.export()
    restored = Store(tmp_path / 'cold-cashbook', 'finance', namespace='cashbook')
    restored.restore_empty(snapshot)
    assert restored.export() == snapshot
    restored_row = restored.get(row['id'])
    assert restored_row == row
    service = setup[1].state.finance_forecast
    original_store = service.store
    original_files = service.files.store
    try:
        service.store = restored; service.files.store = restored
        with restored.connect() as db:
            detail = service.opening_detail('2026-09', db)
        assert detail['current'] and detail['originals'][0]['sha256']
    finally:
        service.store = original_store; service.files.store = original_files
    assert report['rows'][0]['ending_balance'] == '975.00'
