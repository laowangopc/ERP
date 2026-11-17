"""Synthetic monthly plans and expense analysis: money is counted once."""
from datetime import date

from fastapi.testclient import TestClient

from app import create_app
from tests.test_flows import key, post
from tests.test_cashbook import CASH, action, confirmed, proof


BASE = '/api/finance-operations/analysis'


def overview(client, period='2026-09'):
    response = client.get(BASE+'/overview', params={'period': period})
    assert response.status_code == 200, response.text
    return response.json()


def metrics(client, start='2026-09', end='2026-09', status=200):
    response = client.get(BASE+'/metrics', params={'start_period': start,
                                                   'end_period': end})
    assert response.status_code == status, response.text
    return response.json() if status == 200 else response


def entry(client, row):
    response = client.get(BASE+'/entries/'+row['id'])
    assert response.status_code == 200, response.text
    return response.json()


def classify(client, row, lines, *, kind='operating', version=None, status=200, source=None, command_key=None):
    detail = entry(client, row)
    body = {'key': command_key or key(), 'version': version if version is not None else
            (detail['attribution']['version'] if detail['attribution'] else 0),
            'entry_version': detail['entry']['version'],
            'source_fingerprint': source or detail['fingerprint'],
            'kind': kind, 'lines': lines, 'note': '虚构费用归属由本人核对',
            'confirmed': True, 'synthetic': True}
    return post(client, BASE+'/entries/'+row['id']+'/classify', body, status)


def line(category, amount, center='测试项目甲'):
    return {'category': category, 'cost_center': center, 'amount': amount}


def plan(client, *, period='2026-09', inflow='0', outflow='0', lines=None, version=0,
         status=200, command_key=None):
    body = {'key': command_key or key(), 'version': version,
            'planned_inflow': inflow, 'planned_outflow': outflow, 'lines': lines or [],
            'note': '虚构月度资金计划已由本人核对', 'confirmed': True, 'synthetic': True}
    saved = post(client, BASE+'/plans/'+period, body, status)
    if status != 200:
        return saved
    approval = {'key': key(), 'version': saved['version'],
                'approval_reference': '虚构本人批准月度计划',
                'note': '虚构月度计划金额与归属已由本人再次核对并批准',
                'confirmed': True, 'synthetic': True}
    return post(client, BASE+'/plans/'+period+'/approve', approval)


def test_monthly_cash_plan_and_expense_breakdown_do_not_double_count_links(client):
    payment = confirmed(client, amount='250')
    receipt = confirmed(client, direction='receipt', amount='100', purpose='虚构客户收款')
    refund = confirmed(client, direction='refund_in', parent_id=payment['id'], amount='50')
    initial = overview(client)
    assert initial['actual']['net_inflow'] == '100.00'
    assert initial['actual']['net_outflow'] == '200.00'
    assert {issue['entry_id'] for issue in initial['issues']} == {payment['id'], refund['id']}
    classify(client, payment, [line('procurement', '200'), line('office', '50')])
    classify(client, refund, [line('office', '50')])
    plan(client, inflow='100', outflow='250', lines=[line('procurement', '200'), line('office', '50')])
    report = overview(client)
    assert report['actual']['net_cashflow'] == '-100.00'
    assert report['variance'] == {'inflow': '0.00', 'outflow': '50.00', 'net_cashflow': '50.00'}
    assert report['issues'] == []
    values = {(row['category'], row['cost_center']): row for row in report['breakdown']}
    assert values['procurement', '测试项目甲']['actual'] == '200.00'
    assert values['office', '测试项目甲']['actual'] == '0.00'
    assert values['office', '测试项目甲']['refund'] == '50.00'
    assert report['actual']['gross_outflow'] == '250.00'
    assert {row['id'] for row in report['entries']} == {payment['id'], receipt['id'], refund['id']}


def test_classification_guards_and_refund_cannot_exceed_parent_category(client):
    payment = confirmed(client, amount='100')
    refund = confirmed(client, direction='refund_in', parent_id=payment['id'], amount='30')
    classify(client, refund, [line('office', '30')], status=409)
    classify(client, payment, [line('office', '20'), line('technology', '80')])
    classify(client, refund, [line('office', '30')], status=409)
    row = classify(client, refund, [line('office', '20'), line('technology', '10')])
    assert row['version'] == 1
    classify(client, payment, [line('office', '20'), line('technology', '80')],
             version=0, status=409)
    classify(client, payment, [line('office', '20'), line('technology', '80')],
             source='0'*64, status=409)
    classify(client, payment, [line('office', '19'), line('technology', '80')], status=409)
    classify(client, payment, [line('office', '20'), line('office', '80')], status=409)
    receipt = confirmed(client, direction='receipt', amount='50')
    post(client, BASE+'/entries/'+receipt['id']+'/classify',
         {'key': key(), 'version': 0, 'entry_version': receipt['version'],
          'source_fingerprint': '0'*64, 'kind': 'operating', 'lines': [line('other', '50')],
          'note': '虚构错误方向', 'confirmed': True, 'synthetic': True}, 409)


def test_change_requires_recheck_and_original_money_remains_visible(client):
    payment = confirmed(client, amount='100')
    refund = confirmed(client, direction='refund_in', parent_id=payment['id'], amount='20')
    parent_tag = classify(client, payment, [line('office', '100')])
    classify(client, refund, [line('office', '20')])
    assert overview(client)['issues'] == []
    classify(client, payment, [line('technology', '100')], version=parent_tag['version'])
    report = overview(client)
    assert report['actual']['net_outflow'] == '80.00'
    assert {issue['entry_id'] for issue in report['issues']} == {refund['id']}
    classify(client, refund, [line('technology', '20')])
    assert overview(client)['issues'] == []
    # Uploading another valid original changes the confirmed source fingerprint.
    proof(client, payment)
    report = overview(client)
    assert report['actual']['net_outflow'] == '80.00'
    assert {issue['entry_id'] for issue in report['issues']} == {payment['id'], refund['id']}
    classify(client, payment, [line('technology', '100')])
    classify(client, refund, [line('technology', '20')])
    assert overview(client)['issues'] == []


def test_draft_void_and_tampered_evidence_never_become_verified_actual(client, setup):
    from tests.test_cashbook import draft
    draft(client, amount='40')
    payment = confirmed(client, amount='100')
    assert overview(client)['actual']['gross_outflow'] == '100.00'
    with setup[1].state.cashbook.store.connect() as db:
        original = payment['data']['originals'][0]
        db.execute("UPDATE records SET data=json_set(data,'$.sha256',?) WHERE id=?", ('0'*64, original))
    report = overview(client)
    assert report['actual']['gross_outflow'] == '0.00'
    assert report['issues'][0]['kind'] == 'source_changed'
    assert report['entries'][0]['classification'] == 'source_changed'
    assert client.get(BASE+'/entries/'+payment['id']).status_code == 409


def test_plan_validation_version_history_overrun_and_missing_plan(client):
    payment = confirmed(client, amount='120')
    classify(client, payment, [line('technology', '120')])
    assert overview(client)['issues'] == []
    plan(client, inflow='0', outflow='100', lines=[line('technology', '100')])
    report = overview(client)
    assert report['breakdown'][0]['difference'] == '-20.00'
    assert report['issues'][0]['kind'] == 'over_plan'
    plan(client, inflow='0', outflow='100', lines=[line('technology', '100')], status=409)
    plan(client, inflow='0', outflow='100', lines=[line('technology', '101')], status=422)
    plan(client, inflow='0', outflow='100', lines=[line('technology', '50'), line('technology', '50')], status=422)
    current = client.get(BASE+'/plans/2026-09').json()
    updated = plan(client, inflow='0', outflow='120', lines=[line('technology', '120')], version=current['version'])
    assert len(updated['data']['history']) == 1
    assert overview(client)['issues'] == []
    assert client.get(BASE+'/overview?period=2026-13').status_code == 422


def test_classification_and_plan_idempotency_auth_and_restart(client, setup):
    payment = confirmed(client, amount='60')
    detail = entry(client, payment)
    payload = {'key': key(), 'version': 0, 'entry_version': detail['entry']['version'],
               'source_fingerprint': detail['fingerprint'], 'kind': 'operating',
               'lines': [line('office', '60')],
               'note': '虚构费用归类已核对', 'confirmed': True, 'synthetic': True}
    first = post(client, BASE+'/entries/'+payment['id']+'/classify', payload)
    assert post(client, BASE+'/entries/'+payment['id']+'/classify', payload) == first
    post(client, BASE+'/entries/'+payment['id']+'/classify', {**payload, 'note': '虚构修改'}, 409)
    plan_payload = {'key': key(), 'version': 0, 'planned_inflow': '0', 'planned_outflow': '60',
                    'lines': [line('office', '60')], 'note': '虚构资金计划已核对',
                    'confirmed': True, 'synthetic': True}
    planned = post(client, BASE+'/plans/2026-09', plan_payload)
    assert post(client, BASE+'/plans/2026-09', plan_payload) == planned
    anon = TestClient(setup[1], base_url='http://127.0.0.1')
    assert anon.get(BASE+'/overview?period=2026-09').status_code == 401
    client.headers.pop('x-csrf-token')
    assert client.post(BASE+'/plans/2026-09', json=plan_payload).status_code == 403
    other = create_app(setup[2], password='Synthetic-Test-2026!', today=lambda: date(2026, 9, 14))
    restarted = TestClient(other, base_url='http://127.0.0.1')
    login = restarted.post('/api/login', json={'username': 'admin', 'password': 'Synthetic-Test-2026!'})
    assert login.status_code == 200
    assert restarted.get(BASE+'/overview?period=2026-09').json()['breakdown'][0]['actual'] == '60.00'


def test_non_operating_transfer_is_in_cashflow_but_not_operating_expense(client):
    payment = confirmed(client, amount='100', purpose='虚构内部往来划转')
    refund = confirmed(client, direction='refund_in', parent_id=payment['id'],
                       amount='40', purpose='虚构退回内部划转')
    classify(client, refund, [], kind='non_operating', status=409)
    classify(client, payment, [], kind='non_operating')
    classify(client, refund, [line('office', '40')], kind='operating', status=409)
    classify(client, refund, [], kind='non_operating')
    report = overview(client)
    assert report['actual']['net_outflow'] == '60.00'
    assert report['breakdown'] == [] and report['issues'] == []
    assert {item['classification'] for item in report['entries']} == {'non_operating'}
    plan(client, outflow='100', lines=[line('office', '20')])
    assert overview(client)['planned_other_outflow'] == '80.00'


def test_cost_center_case_does_not_split_expense_and_budget(client):
    payment = confirmed(client, amount='75')
    classify(client, payment, [line('technology', '75', 'Client A')])
    plan(client, outflow='75', lines=[line('technology', '75', 'client a')])
    report = overview(client)
    assert report['issues'] == []
    assert len(report['breakdown']) == 1
    assert report['breakdown'][0]['cost_center'] == 'client a'
    assert report['breakdown'][0]['actual'] == '75.00'
    assert report['breakdown'][0]['planned'] == '75.00'


def test_management_metrics_separate_operating_non_operating_and_unclassified_cash(client):
    operating = confirmed(client, amount='120')
    classify(client, operating, [line('technology', '120')])
    non_operating = confirmed(client, amount='30')
    classify(client, non_operating, [], kind='non_operating')
    confirmed(client, amount='10')
    plan(client, outflow='100', lines=[line('technology', '100')])

    report = metrics(client, '2026-09', '2026-10')
    assert report['period_count'] == 2
    assert [row['period'] for row in report['rows']] == ['2026-09', '2026-10']
    row = report['rows'][0]
    assert row['actual']['net_outflow'] == '160.00'
    assert row['operating_net_outflow'] == '120.00'
    assert row['non_operating_net_outflow'] == '30.00'
    assert row['unclassified_net_outflow'] == '10.00'
    assert row['plan_approval_status'] == 'approved'
    assert row['issue_count'] >= 2
    assert report['totals']['net_outflow'] == '160.00'
    assert '不是权责发生制' in report['data_boundary']


def test_management_metrics_reject_reverse_or_overlong_ranges(client):
    metrics(client, '2026-10', '2026-09', status=422)
    metrics(client, '2024-01', '2026-01', status=422)


def test_mode_boundary_rejects_real_payload_in_synthetic_workspace(client):
    payment = confirmed(client, amount='20')
    detail = entry(client, payment)
    post(client, BASE+'/entries/'+payment['id']+'/classify',
         {'key': key(), 'version': 0, 'entry_version': payment['version'],
          'source_fingerprint': detail['fingerprint'], 'kind': 'operating',
          'lines': [line('office', '20')], 'note': '虚构资料', 'confirmed': True,
          'synthetic': False}, 422)
    post(client, BASE+'/plans/2026-09',
         {'key': key(), 'version': 0, 'planned_inflow': '0', 'planned_outflow': '0',
          'lines': [], 'note': '虚构资料', 'confirmed': True, 'synthetic': False}, 422)


def test_current_unpaid_exposure_counts_purchase_once_and_releases_on_payment(client):
    from tests.test_purchases import ordered
    from tests.test_cashbook import allocate
    from tests.test_obligations import active as payable, settle as settle_payable
    from tests.test_reimbursements import submitted, approve, paid

    purchase = ordered(client)
    linked = payable(client, basis_kind='purchase', basis_id=purchase['id'], basis_reference='')
    independent = payable(client, party='测试独立服务商', title='测试独立服务费')
    claim = approve(client, submitted(client))
    report = overview(client)['commitments']
    assert report['total'] == '500.00'
    assert report['undated_purchase'] == '200.00'
    assert report['due_in_month'] == '300.00'
    assert report['needs_review_count'] == 0
    assert report['linked_purchase_payables'][0]['id'] == linked['id']

    payment = confirmed(client, amount='80')
    allocate(client, payment, purchase, '80')
    refund = confirmed(client, direction='refund_in', parent_id=payment['id'], amount='20')
    allocate(client, refund, purchase, '20')
    report = overview(client)['commitments']
    assert report['total'] == '440.00' and report['undated_purchase'] == '140.00'

    debt_payment = confirmed(client, amount='120', party='测试独立服务商')
    settle_payable(client, independent, debt_payment, '120')
    claim = paid(client, claim, '40', confirmed(client, amount='40', party='测试本人'))
    report = overview(client)['commitments']
    assert report['total'] == '280.00'
    assert report['due_in_month'] == '140.00'
    assert report['undated_purchase'] == '140.00'
    assert overview(client)['actual']['net_outflow'] == '220.00'


def test_purchase_waiver_releases_exposure_without_treating_delivery_due_as_payment_due(client):
    from tests.test_purchases import ordered, receive, operation

    purchase = receive(client, ordered(client))
    purchase = operation(client, purchase, 'waive', lines=[{'line_id': 'computer', 'quantity': '1'}],
                         approval_reference='虚构取消剩余订单依据')
    purchase = operation(client, purchase, 'finish')
    report = overview(client)['commitments']
    assert report['total'] == '100.00'
    assert report['undated_purchase'] == '100.00'
    assert report['due_in_month'] == '0.00'
    assert report['items'][0]['delivery_due'] == '2026-09-20'
    assert report['items'][0]['schedule'] == []


def test_unapproved_claim_and_changed_purchase_evidence_do_not_enter_trusted_exposure(client, setup):
    from tests.test_purchases import ordered
    from tests.test_reimbursements import submitted, approve, act

    purchase = ordered(client)
    claim = submitted(client)
    assert overview(client)['commitments']['total'] == '200.00'
    claim = approve(client, claim)
    assert overview(client)['commitments']['total'] == '300.00'
    act(client, claim, 'return')
    assert overview(client)['commitments']['total'] == '200.00'
    original = purchase['data']['originals'][0]
    admin = setup[1].state.domains['people_admin'].admin
    with admin.connect() as db:
        db.execute("UPDATE records SET data=json_set(data,'$.sha256',?) WHERE id=?", ('0'*64, original))
    report = overview(client)['commitments']
    assert report['total'] == '0.00'
    assert report['needs_review_count'] == 1
    assert report['items'][0]['status'] == 'needs_review'


def test_contract_linked_to_purchase_requires_overlap_review(client):
    from tests.test_purchases import ordered
    from tests.test_purchase_references import contract, options, link
    from tests.test_obligations import active as payable

    purchase = ordered(client)
    source = contract(client)
    purchase = link(client, purchase, options(client, purchase, 'contract')['items'][0])
    obligation = payable(client, basis_kind='contract', basis_id=source['id'], basis_reference='')
    report = overview(client)['commitments']
    assert report['total'] == '200.00'
    assert report['needs_review_count'] == 1
    check = next(item for item in report['items'] if item['id'] == obligation['id'])
    assert check['status'] == 'needs_review' and '重复计算' in check['message']


def test_overdue_exposure_is_separate_from_selected_month_and_stale_cash_is_excluded(client):
    from tests.test_purchases import ordered
    from tests.test_cashbook import allocate
    from tests.test_obligations import active as payable

    debt = payable(client, party='测试独立服务商')
    purchase = ordered(client)
    payment = confirmed(client, amount='80')
    payment = allocate(client, payment, purchase, '80')
    report = overview(client, '2026-10')['commitments']
    assert report['due_in_month'] == '0.00'
    assert report['overdue'] == '200.00'
    assert report['due_by_end'] == '200.00'
    assert report['undated_purchase'] == '120.00'
    proof(client, payment)
    report = overview(client, '2026-10')['commitments']
    assert report['needs_review_count'] == 1
    assert report['total'] == '200.00'
    assert report['overdue'] == '200.00'


def test_malformed_purchase_shows_recoverable_message_not_internal_key(client, setup):
    from tests.test_purchases import ordered

    purchase = ordered(client)
    admin = setup[1].state.domains['people_admin'].admin
    with admin.connect() as db:
        db.execute("UPDATE records SET data=json_remove(data,'$.procurement.order.prices') WHERE id=?",
                   (purchase['id'],))
    report = overview(client)['commitments']
    assert report['total'] == '0.00'
    assert report['needs_review_count'] == 1
    assert report['items'][0]['message'] == '单据内容或金额需要重新核对，请打开原单检查。'


def test_incomplete_purchase_reference_is_reviewed_without_double_counting(client, setup):
    from tests.test_purchases import ordered
    from tests.test_purchase_references import contract, options, link

    purchase = ordered(client)
    contract(client)
    purchase = link(client, purchase, options(client, purchase, 'contract')['items'][0])
    admin = setup[1].state.domains['people_admin'].admin
    with admin.connect() as db:
        db.execute("UPDATE records SET data=json_remove(data,'$.procurement.references[0].source.id') WHERE id=?",
                   (purchase['id'],))
    report = overview(client)['commitments']
    assert report['total'] == '0.00'
    assert report['needs_review_count'] == 1
    assert '关联的合同或发票资料不完整' in report['items'][0]['message']


def tag_commitment(client, kind, identifier, lines, *, period='2026-09', version=None,
                   source=None, status=200, command_key=None):
    item = next(row for row in overview(client, period)['commitments']['items']
                if row['kind'] == kind and row['id'] == identifier)
    body = {'key': command_key or key(),
            'version': version if version is not None else
            (item['budget_assignment']['version'] if item['budget_assignment'] else 0),
            'source_fingerprint': source or item['fingerprint'], 'lines': lines,
            'note': '虚构待付款预算归属已由本人核对', 'confirmed': True, 'synthetic': True}
    return post(client, f'{BASE}/commitments/{kind}/{identifier}/budget/{period}', body, status)


def test_purchase_budget_occupancy_rechecks_payment_and_never_counts_linked_payable_twice(client):
    from tests.test_purchases import ordered
    from tests.test_cashbook import allocate
    from tests.test_obligations import active as payable

    purchase = ordered(client)
    payable(client, basis_kind='purchase', basis_id=purchase['id'], basis_reference='')
    plan(client, outflow='200', lines=[line('office', '120'), line('procurement', '80')])
    saved = tag_commitment(client, 'purchase', purchase['id'],
                           [line('office', '120'), line('procurement', '80')])
    assert saved['version'] == 1
    report = overview(client)
    assert report['commitments']['budget_unassigned_count'] == 0
    values = {row['category']: row for row in report['breakdown']}
    assert values['office']['committed'] == '120.00'
    assert values['procurement']['committed'] == '80.00'
    assert report['budget_warnings'] == []

    payment = confirmed(client, amount='80')
    allocate(client, payment, purchase, '80')
    report = overview(client)
    item = next(row for row in report['commitments']['items'] if row['id'] == purchase['id'])
    assert item['budget_status'] == 'stale'
    assert report['commitments']['budget_stale_count'] == 1
    assert all(row['committed'] == '0.00' for row in report['breakdown'])
    tag_commitment(client, 'purchase', purchase['id'],
                   [line('office', '40'), line('procurement', '80')],
                   version=saved['version'], source=saved['data']['source_fingerprint'], status=409)
    classify(client, payment, [line('office', '80')])
    changed = tag_commitment(client, 'purchase', purchase['id'],
                             [line('office', '40'), line('procurement', '80')])
    assert len(changed['data']['history']) == 1
    report = overview(client)
    values = {row['category']: row for row in report['breakdown']}
    assert values['office']['actual'] == '80.00'
    assert values['office']['committed'] == '40.00'
    assert values['office']['projected_use'] == '120.00'
    assert values['procurement']['projected_use'] == '80.00'
    assert report['commitments']['total'] == '120.00'
    assert report['budget_warnings'] == []


def test_budget_assignment_requires_plan_matching_lines_exact_amount_and_fresh_source(client):
    from tests.test_purchases import ordered

    purchase = ordered(client)
    tag_commitment(client, 'purchase', purchase['id'], [line('office', '200')], status=409)
    plan(client, outflow='100', lines=[line('office', '100')])
    tag_commitment(client, 'purchase', purchase['id'], [line('office', '190')], status=409)
    tag_commitment(client, 'purchase', purchase['id'], [line('technology', '200')], status=409)
    tag_commitment(client, 'purchase', purchase['id'], [line('office', '100'), line('office', '100')], status=409)
    tag_commitment(client, 'purchase', purchase['id'], [line('office', '200')], source='0'*64, status=409)
    saved = tag_commitment(client, 'purchase', purchase['id'], [line('office', '200')])
    assert saved['data']['period'] == '2026-09'
    report = overview(client)
    assert report['breakdown'][0]['available_after_commitment'] == '-100.00'
    assert report['budget_warnings'][0]['amount'] == '100.00'
    tag_commitment(client, 'purchase', purchase['id'], [line('office', '200')], version=0, status=409)
    assert client.get(BASE+'/overview?period=2026-09').status_code == 200


def test_budget_plan_change_and_source_issue_release_old_occupancy(client, setup):
    from tests.test_purchases import ordered

    purchase = ordered(client)
    current = plan(client, outflow='200', lines=[line('office', '200')])
    tag_commitment(client, 'purchase', purchase['id'], [line('office', '200')])
    updated = plan(client, outflow='200', lines=[line('technology', '200')], version=current['version'])
    assert updated['version'] == 4  # 计划更新与重新批准各留一条版本事件
    report = overview(client)
    assert report['commitments']['budget_stale_count'] == 1
    assert report['breakdown'][0]['committed'] == '0.00'
    tag_commitment(client, 'purchase', purchase['id'], [line('technology', '200')])
    assert overview(client)['breakdown'][0]['committed'] == '200.00'
    original = purchase['data']['originals'][0]
    admin = setup[1].state.domains['people_admin'].admin
    with admin.connect() as db:
        db.execute("UPDATE records SET data=json_set(data,'$.sha256',?) WHERE id=?", ('0'*64, original))
    report = overview(client)
    assert report['commitments']['needs_review_count'] == 1
    assert report['breakdown'][0]['committed'] == '0.00'


def test_budget_assignment_can_move_month_with_history_and_idempotency(client):
    from tests.test_reimbursements import submitted, approve

    claim = approve(client, submitted(client))
    plan(client, outflow='100', lines=[line('office', '100')])
    plan(client, period='2026-10', outflow='100', lines=[line('office', '100')])
    item = next(row for row in overview(client)['commitments']['items'] if row['id'] == claim['id'])
    body = {'key': key(), 'version': 0, 'source_fingerprint': item['fingerprint'],
            'lines': [line('office', '100')], 'note': '虚构十月待付款由本人核对',
            'confirmed': True, 'synthetic': True}
    url = f'{BASE}/commitments/reimbursement/{claim["id"]}/budget/2026-10'
    first = post(client, url, body)
    assert post(client, url, body) == first
    assert overview(client)['breakdown'][0]['committed'] == '0.00'
    assert overview(client, '2026-10')['breakdown'][0]['committed'] == '100.00'
    moved = tag_commitment(client, 'reimbursement', claim['id'], [line('office', '100')])
    assert moved['data']['period'] == '2026-09'
    assert moved['data']['history'][0]['period'] == '2026-10'
    assert overview(client)['breakdown'][0]['committed'] == '100.00'
    assert overview(client, '2026-10')['breakdown'][0]['committed'] == '0.00'


def test_linked_payable_cannot_be_tagged_as_second_budget_commitment(client):
    from tests.test_purchases import ordered
    from tests.test_obligations import active as payable

    purchase = ordered(client)
    linked = payable(client, basis_kind='purchase', basis_id=purchase['id'], basis_reference='')
    plan(client, outflow='200', lines=[line('office', '200')])
    tag_commitment(client, 'purchase', purchase['id'], [line('office', '200')])
    body = {'key': key(), 'version': 0, 'source_fingerprint': '0'*64,
            'lines': [line('office', '200')], 'note': '虚构重复占用测试',
            'confirmed': True, 'synthetic': True}
    post(client, f'{BASE}/commitments/payable/{linked["id"]}/budget/2026-09', body, 409)
    assert overview(client)['breakdown'][0]['committed'] == '200.00'


def test_budget_assignment_requires_login_csrf_and_matching_data_mode(client, setup):
    from tests.test_purchases import ordered

    purchase = ordered(client)
    plan(client, outflow='200', lines=[line('office', '200')])
    item = next(row for row in overview(client)['commitments']['items'] if row['id'] == purchase['id'])
    body = {'key': key(), 'version': 0, 'source_fingerprint': item['fingerprint'],
            'lines': [line('office', '200')], 'note': '虚构预算归属权限测试',
            'confirmed': True, 'synthetic': True}
    url = f'{BASE}/commitments/purchase/{purchase["id"]}/budget/2026-09'
    anon = TestClient(setup[1], base_url='http://127.0.0.1')
    assert anon.post(url, json=body).status_code == 401
    post(client, url, {**body, 'key': key(), 'synthetic': False}, 422)
    client.headers.pop('x-csrf-token')
    assert client.post(url, json=body).status_code == 403
    assert client.get(BASE+'/overview?period=2026-09').json()['commitments']['budget_unassigned_count'] == 1


def test_budget_assignment_requires_explicit_plan_approval_and_reopen_rechecks(client):
    from tests.test_purchases import ordered

    purchase = ordered(client)
    draft = post(client, BASE+'/plans/2026-09', {
        'key': key(), 'version': 0, 'planned_inflow': '0', 'planned_outflow': '200',
        'lines': [line('office', '200')], 'note': '虚构计划先保存为待批准草案',
        'confirmed': True, 'synthetic': True})
    assert draft['data']['approval']['status'] == 'draft'
    tag_commitment(client, 'purchase', purchase['id'], [line('office', '200')], status=409)
    approved = post(client, BASE+'/plans/2026-09/approve', {
        'key': key(), 'version': draft['version'], 'approval_reference': '虚构批准编号 F12-001',
        'note': '虚构本月现金计划已逐项核对并批准', 'confirmed': True, 'synthetic': True})
    assert approved['data']['approval']['status'] == 'approved'
    saved = tag_commitment(client, 'purchase', purchase['id'], [line('office', '200')])
    assert saved['data']['status'] == 'current'
    reopened = post(client, BASE+'/plans/2026-09/reopen', {
        'key': key(), 'version': approved['version'],
        'note': '虚构需要重新核对本月计划后再继续预算归属',
        'confirmed': True, 'synthetic': True})
    assert reopened['data']['approval']['status'] == 'reopened'
    report = overview(client)
    item = next(row for row in report['commitments']['items'] if row['id'] == purchase['id'])
    assert item['budget_status'] == 'stale'
    tag_commitment(client, 'purchase', purchase['id'], [line('office', '200')], status=409)


def test_budget_assignment_release_is_audited_and_reversible(client):
    from tests.test_purchases import ordered

    purchase = ordered(client)
    plan(client, outflow='200', lines=[line('office', '200')])
    saved = tag_commitment(client, 'purchase', purchase['id'], [line('office', '200')])
    item = next(row for row in overview(client)['commitments']['items'] if row['id'] == purchase['id'])
    body = {'key': key(), 'version': saved['version'], 'source_fingerprint': item['fingerprint'],
            'reason': '虚构采购计划变更，先释放原预算归属并保留依据',
            'confirmed': True, 'synthetic': True}
    released = post(client, f'{BASE}/commitments/purchase/{purchase["id"]}/budget/2026-09/release', body)
    assert released['data']['status'] == 'released'
    assert released['data']['release']['reason'].startswith('虚构采购计划变更')
    report = overview(client)
    item = next(row for row in report['commitments']['items'] if row['id'] == purchase['id'])
    assert item['budget_status'] == 'released'
    assert report['commitments']['budget_released_count'] == 1
    assert report['breakdown'][0]['committed'] == '0.00'
    assert post(client, f'{BASE}/commitments/purchase/{purchase["id"]}/budget/2026-09/release', body) == released
    post(client, f'{BASE}/commitments/purchase/{purchase["id"]}/budget/2026-09/release',
         {**body, 'key': key()}, 409)
    restored = tag_commitment(client, 'purchase', purchase['id'], [line('office', '200')])
    assert restored['data']['status'] == 'current'
    assert restored['data']['history'][-1]['status'] == 'released'
