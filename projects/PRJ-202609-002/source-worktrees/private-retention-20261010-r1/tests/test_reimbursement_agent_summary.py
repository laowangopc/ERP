"""Real native claim balances, bounded local reads and explicit query routing."""
from copy import deepcopy
from datetime import date
from pathlib import Path
import json
import sqlite3

import pytest

from agents.semantic_intent import route_deterministic
from tests.test_reimbursements import draft, submitted, approve, paid, close, act, facts, detail, proof
from tests.test_cashbook import confirmed


QUESTION = '本月还有哪些报销没有付款？'


def ask(client, question=QUESTION):
    response = client.post('/api/agents/finance/ask', json=dict(question=question, synthetic=True))
    assert response.status_code == 200, response.text
    return response.json()


def claim(client, tag, *, period='2026-09', approved=True):
    line = deepcopy(facts()['lines'][0])
    line.update(expense_on=period+'-14', merchant='合成商家-'+tag)
    values = dict(code='SUM-'+tag, submitted_on=period+'-14', due=period+'-25', lines=[line])
    return approve(client, submitted(client, **values)) if approved else draft(client, **values)


def test_original_browser_question_does_not_require_case(client):
    result = ask(client)
    assert result['tool_call']['name'] == 'finance.reimbursement_summary'
    assert result['reimbursement_summary']['summary']['registered_claims'] == 0
    assert '2026-09' in result['answer'] and '选择一条' not in result['answer']
    assert result['model_used'] is False and result['mutated'] is False


def test_monthly_summary_respects_native_payments_refunds_and_history(client, setup):
    unpaid = claim(client, 'UNPAID')
    partial = claim(client, 'PARTIAL')
    cash = confirmed(client, amount='60', party='测试本人')
    partial = paid(client, partial, '60', cash)
    refund = confirmed(client, direction='refund_in', parent_id=cash['id'], amount='10', party='测试本人')
    partial = paid(client, partial, '10', refund)
    settled = close(client, paid(client, claim(client, 'SETTLED')))
    not_approved = claim(client, 'DRAFT', approved=False)
    cancelled = act(client, proof(client, claim(client, 'CANCELLED', approved=False)), 'cancel')
    other = claim(client, 'AUGUST', period='2026-08')
    stale_cash = confirmed(client, amount='100', party='测试本人')
    stale = close(client, paid(client, claim(client, 'STALE'), cash=stale_cash))
    confirmed(client, direction='refund_in', parent_id=stale_cash['id'], amount='5', party='测试本人')
    assert detail(client, stale)['problems']
    before = {row['id']: detail(client, row) for row in (unpaid, partial, settled, not_approved, cancelled, other, stale)}
    result = ask(client)
    tool = result['reimbursement_summary']
    summary = tool['summary']
    assert tool['period'] == '2026-09' and summary['coverage_complete']
    assert summary['registered_claims'] == 7 and summary['outside_period_claims'] == 1
    assert summary['checked_claims'] == 6 and summary['pending_claims'] == 2
    assert summary['partially_paid_claims'] == 1 and summary['pending_amount'] == '150.00'
    assert summary['not_approved_claims'] == summary['cancelled_claims'] == summary['needs_review_claims'] == 1
    assert {row['id'] for row in tool['items'] if row['status'] == 'pending'} == {unpaid['id'], partial['id']}
    assert all(row['id'] != other['id'] for row in tool['items'])
    assert result['mutated'] is False and result['model_used'] is False
    assert '150.00' in result['answer'] and '待批准' in result['answer'] and '重新核对' in result['answer']
    assert '测试本人' not in json.dumps(tool, ensure_ascii=False)
    assert all('reimbursement' == row['kind'] for row in result['evidence'])
    for row in (unpaid, partial, settled, not_approved, cancelled, other, stale):
        assert detail(client, row) == before[row['id']]
    path = setup[1].state.cashbook.store.path
    with sqlite3.connect(path) as database:
        assert database.execute('pragma integrity_check').fetchall() == [('ok',)]


@pytest.mark.parametrize('question,expected', [
    ('本月报销进度', '2026-01'), ('上个月报销情况', '2025-12'),
    ('2025年12月报销汇总', '2025-12'), ('查询2026-01报销情况', '2026-01'),
    ('2026/1报销待付款', '2026-01'), ('1月报销汇总', '2026-01'),
    ('报销汇总', None), ('全部报销进度', None),
])
def test_period_resolution_from_owner_text(question, expected):
    from core.reimbursement_summary import reimbursement_period
    assert reimbursement_period(question, date(2026, 1, 5)) == expected


@pytest.mark.parametrize('question', [
    '本月和上月报销汇总', '2026年13月报销情况', '2026年0月报销情况',
    '2025年12月和2026年1月报销汇总', '去年报销汇总', '近三个月报销情况',
    '全部和本月报销汇总', '今年报销汇总',
])
def test_ambiguous_or_unsupported_period_never_silently_uses_default(question):
    from core.reimbursement_summary import reimbursement_period
    with pytest.raises(ValueError):
        reimbursement_period(question, date(2026, 1, 5))


@pytest.mark.parametrize('question', [QUESTION, '查询未付款报销', '看看报销进度', '报销汇总', '上月报销情况'])
def test_reimbursement_queries_are_bounded_read_intents(question):
    result = route_deterministic('finance', question)
    assert result['intent'] == 'finance.reimbursement_summary'
    assert result['confidence'] == 'high' and result['mutated'] is False


@pytest.mark.parametrize('question', ['我要申请费用报销', '帮我新建报销申请', '请办理报销'])
def test_explicit_new_claim_request_remains_a_confirmed_workflow(question):
    result = route_deterministic('finance', question)
    assert result['intent'] == 'finance.workflow.start' and result['request_kind'] == 'workflow'


def test_case_scope_and_other_domain_never_gain_finance_summary():
    for domain in ('legal', 'people', 'admin'):
        assert route_deterministic(domain, QUESTION)['intent'] != 'finance.reimbursement_summary'
    assert 'finance.reimbursement_summary' not in route_deterministic('finance', QUESTION, has_case=True)['allowed_intents']


def test_multiple_query_topics_require_owner_selection():
    result = route_deterministic('finance', '查询报销进度和银行账户汇总')
    assert set(result['candidate_intents']) == {'finance.reimbursement_summary', 'finance.account_summary'}
    assert result['needs_clarification'] and result['intent'] is None


def test_missing_finance_database_is_not_created(client, setup, monkeypatch, tmp_path):
    from core.reimbursement_summary import reimbursement_summary
    cashbook = setup[1].state.cashbook
    missing = tmp_path/'missing'/'test.sqlite3'
    monkeypatch.setattr(cashbook.store, 'path', missing)
    result = reimbursement_summary(cashbook)
    assert result['available'] is False and result['summary'] is None
    assert not missing.exists() and not missing.parent.exists()


def test_unknown_identity_is_unavailable_not_zero(client, setup):
    from core.reimbursement_summary import reimbursement_summary
    cashbook = setup[1].state.cashbook
    with cashbook.store.connect() as database:
        database.execute("UPDATE identity SET domain='legal'")
    result = reimbursement_summary(cashbook)
    assert result['available'] is False and result['summary'] is None


def test_corrupted_claim_is_not_interpreted_as_paid_or_empty(client, setup):
    from core.reimbursement_summary import reimbursement_summary
    row = claim(client, 'INVALID', approved=False)
    cashbook = setup[1].state.cashbook
    with cashbook.store.connect() as database:
        database.execute('UPDATE records SET data=? WHERE id=?', ('{}', row['id']))
    result = reimbursement_summary(cashbook)
    assert result['available'] and not result['summary']['coverage_complete']
    assert result['summary']['unreadable_claims'] == 1 and result['summary']['pending_amount'] == '0.00'


def test_source_scan_bound_reports_omission_not_complete(client, setup, monkeypatch):
    import core.reimbursement_summary as module
    claim(client, 'BOUNDED', approved=False)
    monkeypatch.setattr(module, 'MAX_SOURCE_ROWS', 0)
    result = module.reimbursement_summary(setup[1].state.cashbook)
    assert result['summary']['registered_claims'] == result['summary']['omitted_claims'] == 1
    assert not result['summary']['coverage_complete'] and not result['items']


@pytest.mark.parametrize('dependency', ['admin', 'people'])
def test_missing_dependency_is_never_recreated(client, setup, monkeypatch, dependency):
    from core.reimbursement_summary import reimbursement_summary
    claim(client, 'DEPENDENCY')
    cashbook = setup[1].state.cashbook
    store = getattr(cashbook.people, dependency)
    missing = store.root/'missing-summary.sqlite3'
    assert not missing.exists()
    monkeypatch.setattr(store, 'path', missing)
    result = reimbursement_summary(cashbook)
    assert result['available'] is False and result['summary'] is None
    assert not missing.exists()


def test_wrong_admin_identity_is_not_accepted_as_valid_claims(client, setup):
    from core.reimbursement_summary import reimbursement_summary
    claim(client, 'ADMINIDENTITY')
    cashbook = setup[1].state.cashbook
    with cashbook.people.admin.connect() as database:
        database.execute("UPDATE identity SET domain='legal'")
    assert reimbursement_summary(cashbook)['available'] is False


def test_native_verification_never_uses_writing_store_connectors(client, setup, monkeypatch):
    from core.reimbursement_summary import reimbursement_summary
    claim(client, 'READONLY')
    cashbook = setup[1].state.cashbook
    def forbidden():
        raise AssertionError('A read-only summary must not use BEGIN IMMEDIATE connectors')
    monkeypatch.setattr(cashbook.people.admin, 'connect', forbidden)
    monkeypatch.setattr(cashbook.people.people, 'connect', forbidden)
    result = reimbursement_summary(cashbook)
    assert result['available'] and result['summary']['pending_claims'] == 1


def test_bad_month_api_copy_is_actionable_chinese(client):
    result = ask(client, '查询2026年13月报销情况')
    assert result['needs_clarification'] and result['tool_call'] is None
    assert '月份' in result['answer'] and 'month' not in result['answer']


def test_missing_native_clock_is_unavailable_not_a_guessed_period(client, setup, monkeypatch):
    from core.reimbursement_summary import reimbursement_summary
    cashbook = setup[1].state.cashbook
    monkeypatch.setattr(cashbook, 'today', lambda: None)
    assert reimbursement_summary(cashbook)['available'] is False


def test_scoped_tool_summary_keeps_token_and_argument_guards(client):
    token = client.post('/api/tools/token/finance').json()['token']
    headers = {'Authorization': 'Bearer '+token}
    body = {'name': 'finance.reimbursement_summary'}
    result = client.post('/api/finance/tools/run', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert result.json()['available'] and result.json()['mutated'] is False
    assert result.json()['period'] is None
    assert client.post('/api/finance/tools/run', json=body).status_code == 403
    assert client.post('/api/legal/tools/run', headers=headers, json=body).status_code == 403
    assert client.post('/api/finance/tools/run', headers=headers,
        json={**body, 'arguments': {'period': '2026-09'}}).status_code == 403
    assert client.post('/api/finance/tools/run?period=2026-09', headers=headers, json=body).status_code == 403
    client.post('/api/logout')
    assert client.post('/api/finance/tools/run', headers=headers, json=body).status_code == 403


def test_overpaid_claim_is_not_reported_as_payable(client):
    row = paid(client, claim(client, 'OVERPAID'))
    row = act(client, row, 'return')
    revised = deepcopy(row['data']['facts'])
    revised['lines'][0]['amount'] = '80'
    row = act(client, row, 'edit', facts=revised)
    row = act(client, row, 'submit', check_fingerprint=detail(client, row)['fingerprint'])
    row = approve(client, row, '80')
    assert detail(client, row)['remaining'] == '-20.00'
    result = ask(client)
    summary = result['reimbursement_summary']['summary']
    assert summary['overpaid_claims'] == 1 and summary['pending_claims'] == 0
    assert summary['pending_amount'] == '0.00' and '超过批准金额' in result['answer']


def test_item_limit_does_not_hide_total_or_claim_complete_listing(client, setup, monkeypatch):
    import core.reimbursement_summary as module
    claim(client, 'DISPLAYBOUND')
    monkeypatch.setattr(module, 'MAX_ITEMS', 0)
    result = ask(client)
    assert result['reimbursement_summary']['summary']['pending_amount'] == '100.00'
    assert result['reimbursement_summary']['summary']['omitted_items'] == 1
    assert not result['evidence'] and '未逐项展示' in result['answer']


def test_employee_claim_uses_supplied_read_snapshot_without_exposing_name(client, setup, monkeypatch):
    from tests.test_flows import employee
    from core.reimbursement_summary import reimbursement_summary
    person = employee(client)
    line = deepcopy(facts()['lines'][0])
    line['merchant'] = '合成员工费用商家'
    approve(client, submitted(client, code='SUM-EMPLOYEE', claimant_kind='employee',
        claimant=person['data']['name'], employee_id=person['id'], lines=[line]))
    cashbook = setup[1].state.cashbook
    def forbidden():
        raise AssertionError('Employee summary attempted a writing store connector')
    monkeypatch.setattr(cashbook.people.people, 'connect', forbidden)
    monkeypatch.setattr(cashbook.people.admin, 'connect', forbidden)
    result = reimbursement_summary(cashbook)
    assert result['available'] and result['summary']['pending_amount'] == '100.00'
    assert person['data']['name'] not in json.dumps(result, ensure_ascii=False)
