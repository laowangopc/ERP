"""Synthetic native order changes; no candidate installation or real business."""
from copy import deepcopy
from datetime import date
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from app import create_app
from tests.conftest import PASSWORD
from tests.test_flows import cmd, key, post
from tests.test_purchases import BASE, ordered, receive, operation, upload
from tests.test_purchase_amendments import archived, reopen, refresh, reverse, asset
from tests.test_cashbook import check
from core.purchase_order_terms import current_terms as terms


@pytest.fixture
def candidate(tmp_path):
    root = tmp_path / 'synthetic'
    root.mkdir()
    (root / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14))
    client = TestClient(app, base_url='http://127.0.0.1')
    login = client.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    assert login.status_code == 200
    client.headers['x-csrf-token'] = login.json()['csrf']
    return client, app, root


def propose(c, p, quantity='3', price='120', status=200, **values):
    payload = {'reference':'TEST-CHANGE-'+str(values.get('key') or key())[:8], 'due':'2026-09-25', 'lines':[
        {'line_id':'computer', 'ordered_quantity':quantity, 'future_unit_price':price}]}
    return operation(c, p, 'propose-order-change', status, **{**payload, **values})


def approve(c, p, status=200, **values):
    payload = {'change_id':p['data']['procurement']['order_changes'][-1]['id'],
               'approval_reference':'虚构本人变更核准', 'budget_exception':'虚构预算追加依据'}
    return operation(c, p, 'approve-order-change', status, **{**payload, **values})


def result(c, p, status=200, **values):
    payload = {'change_id':p['data']['procurement']['order_changes'][-1]['id'],
               'supplier_reference':'TEST-SUPPLIER-RESULT', 'supplier_confirmed':True}
    return operation(c, p, 'record-order-change', status, **{**payload, **values})


def record(c, p, **values):
    p = approve(c, propose(c, p, **values))
    p = upload(c, p, b'Independent fictional supplier change result ' + key().encode())
    return result(c, p)


def pending(c, p):
    return operation(c, p, 'withdraw-order-change',
                     change_id=p['data']['procurement']['order_changes'][-1]['id'])


def test_new_quantity_price_and_due_are_separately_recorded(candidate):
    c, app, _ = candidate
    p = ordered(c)
    original = deepcopy(p['data']['procurement'])
    p = propose(c, p)
    assert terms(p['data']['procurement'])['due'] == original['order']['due']
    assert p['data']['amount'] == '200.00'
    p = approve(c, p)
    assert p['data']['amount'] == '200.00' and p['data']['due'] == '2026-09-20'
    p = upload(c, p, b'Independent fictional supplier result')
    p = result(c, p)
    assert p['data']['amount'] == '360.00' and p['data']['due'] == '2026-09-25'
    now = p['data']['procurement']
    for name in ('order', 'plans', 'selection', 'approval', 'quotes'):
        assert now[name] == original[name]
    assert now['revision'] == original['revision']
    p = operation(c, receive(c, p, '3'), 'finish')
    assert check(c, p)['expected'] == '360.00'
    assert len(app.state.domains['people_admin'].admin.list('asset')) == 3


def test_mid_delivery_change_never_reprices_existing_receipt_or_asset(candidate):
    c, app, _ = candidate
    p = receive(c, ordered(c))
    old = deepcopy(p['data']['procurement']['receipts'][0])
    old_asset = asset(c, old['lines'][0]['asset_ids'][0])
    p = record(c, p)
    assert p['data']['amount'] == '340.00'
    p = operation(c, receive(c, p, '2'), 'finish')
    assert check(c, p)['expected'] == '340.00'
    assert p['data']['procurement']['receipts'][0] == old
    assert asset(c, old_asset['id']) == old_asset
    prices = sorted(row['data']['amount'] for row in app.state.domains['people_admin'].admin.list('asset'))
    assert prices == ['100.00', '120.00', '120.00']


def test_archived_change_requires_explicit_reopen_and_preserves_cash(candidate):
    c, app, _ = candidate
    p, cash = archived(c)
    reopen(c, p)
    p = refresh(c, p)
    before = app.state.cashbook.store.export()
    p = record(c, p)
    assert app.state.cashbook.store.export() == before
    p = operation(c, receive(c, p, '1'), 'finish')
    info = check(c, p)
    assert info['expected'] == '320.00' and info['net_paid'] == '200.00'
    assert info['difference'] == '120.00' and not info['settled_current']
    assert p['data']['procurement']['delivery_history'][0]['archive']


def test_closed_purchase_does_not_implicitly_reopen(candidate):
    c, _, _ = candidate
    p, _ = archived(c)
    propose(c, p, status=409)
    assert refresh(c, p) == p


def test_record_before_approval_or_without_independent_result_is_rejected(candidate):
    c, _, _ = candidate
    p = propose(c, ordered(c))
    result(c, p, 409)
    p = approve(c, p)
    result(c, p, 409)
    assert refresh(c, p) == p


def test_renamed_preparation_bytes_cannot_be_result(candidate):
    c, _, _ = candidate
    p = approve(c, propose(c, ordered(c)))
    p = upload(c, p, b'Fictional purchase evidence')
    result(c, p, 409)
    assert refresh(c, p) == p


@pytest.mark.parametrize('point', ['proposed', 'approved'])
def test_intervening_actual_receipt_invalidates_unrecorded_change(candidate, point):
    c, _, _ = candidate
    p = propose(c, ordered(c))
    if point == 'approved':
        p = approve(c, p)
    p = receive(c, p)
    if point == 'proposed':
        approve(c, p, 409)
    else:
        p = upload(c, p, b'Independent supplier result after changed receipt')
        result(c, p, 409)
    p = pending(c, p)
    assert p['data']['procurement']['order_changes'][0]['status'] == 'withdrawn'
    p = propose(c, p)
    assert len(p['data']['procurement']['order_changes']) == 2


@pytest.mark.parametrize('qty,price,due,status', [
    ('0.5','100','2026-09-25',422), ('0','100','2026-09-25',409),
    ('1','100','2026-09-25',409), ('2','100','2026-09-13',422),
    ('10001','100','2026-09-25',422), ('2','-1','2026-09-25',422),
    ('2','NaN','2026-09-25',422), ('2','0.001','2026-09-25',422)])
def test_quantity_and_price_guards_rollback(candidate, qty, price, due, status):
    c, app, _ = candidate
    p = receive(c, ordered(c), '2')
    before = app.state.domains['people_admin'].admin.export()
    propose(c, p, qty, price, status=status, due=due)
    assert app.state.domains['people_admin'].admin.export() == before


def test_same_terms_and_missing_or_unknown_lines_are_rejected(candidate):
    c, _, _ = candidate
    p = ordered(c)
    propose(c, p, '2', '100', 409, due='2026-09-20')
    body = dict(reference='TEST-UNKNOWN', due='2026-09-25',
                lines=[{'line_id':'new-product','ordered_quantity':'3','future_unit_price':'100'}])
    operation(c, p, 'propose-order-change', 422, **body)
    operation(c, p, 'propose-order-change', 422, **{**body, 'lines':[]})
    assert refresh(c, p) == p


def test_overspending_requires_new_explicit_budget_exception(candidate):
    c, _, _ = candidate
    p = propose(c, ordered(c))
    approve(c, p, 409, budget_exception='')
    assert refresh(c, p) == p
    p = approve(c, p)
    assert p['data']['procurement']['order_changes'][0]['approval']['budget_exception']


@pytest.mark.parametrize('phase', ['propose', 'approve', 'record'])
def test_command_replay_and_changed_input_do_not_duplicate_facts(candidate, phase):
    c, app, _ = candidate
    p = ordered(c)
    action = propose
    if phase in {'approve', 'record'}:
        p = propose(c, p)
        action = approve
    if phase == 'record':
        p = upload(c, approve(c, p), b'Independent fictional replay result')
        action = result
    command = key()
    first = action(c, p, key=command)
    before = app.state.domains['people_admin'].admin.export()
    assert action(c, p, key=command) == first
    action(c, p, status=409, key=command, note='Changed request must not be replayed')
    assert app.state.domains['people_admin'].admin.export() == before
    action(c, p, status=409)


@pytest.mark.parametrize('phase', ['propose', 'approve', 'record', 'withdraw'])
def test_login_csrf_confirmation_and_dates_remain_guarded(candidate, phase):
    c, app, _ = candidate
    p = ordered(c)
    payload = {'reference':'TEST-GUARDS','due':'2026-09-25', 'lines':[
        {'line_id':'computer','ordered_quantity':'3','future_unit_price':'120'}]}
    if phase != 'propose':
        p = propose(c, p)
        payload = {'change_id':p['data']['procurement']['order_changes'][-1]['id']}
    if phase == 'approve':
        payload.update(approval_reference='TEST-APPROVAL', budget_exception='TEST-BUDGET')
    if phase == 'record':
        p = upload(c, approve(c, p), b'Independent fictional guarded supplier result')
        payload.update(supplier_reference='TEST-SUPPLIER', supplier_confirmed=True)
    path = BASE+p['id']+'/'+phase+'-order-change'
    assert TestClient(app, base_url='http://127.0.0.1').post(path, json={}).status_code == 401
    operation(c, p, phase+'-order-change', 422, confirmed=False, **payload)
    operation(c, p, phase+'-order-change', 422, occurred_on='2026-09-15', **payload)
    c.headers.pop('x-csrf-token')
    operation(c, p, phase+'-order-change', 403, **payload)
    assert refresh(c, p) == p


def test_old_and_new_receipt_returns_use_their_own_prices(candidate):
    c, _, _ = candidate
    p = receive(c, ordered(c))
    p = receive(c, record(c, p), '2')
    p = reverse(c, p, index=0)
    detail = c.get(BASE+p['id']).json()['totals']
    assert detail['accepted_value'] == '240.00'
    p = reverse(c, p, index=1, asset_index=0)
    assert c.get(BASE+p['id']).json()['totals']['accepted_value'] == '120.00'
    assert p['data']['procurement']['order']['total'] == '200.00'


def test_decreasing_undelivered_quantity_preserves_previous_waiver(candidate):
    c, _, _ = candidate
    p = record(c, ordered(c), quantity='3', price='100')
    p = operation(c, p, 'waive', approval_reference='虚构取消一件核准',
                  lines=[{'line_id':'computer','quantity':'1'}])
    p = receive(c, p)
    original = deepcopy(p['data']['procurement']['waivers'])
    propose(c, p, '1', status=409)
    p = record(c, p, quantity='2', price='100')
    assert p['data']['procurement']['waivers'] == original
    p = operation(c, p, 'finish')
    assert check(c, p)['expected'] == '100.00'


def test_multiple_changes_fold_without_repricing_prior_deliveries(candidate):
    c, _, _ = candidate
    p = receive(c, record(c, ordered(c)), '1')
    first = deepcopy(p['data']['procurement']['receipts'][0])
    p = record(c, p, quantity='4', price='80')
    p = operation(c, receive(c, p, '3'), 'finish')
    assert check(c, p)['expected'] == '360.00'
    assert p['data']['procurement']['receipts'][0] == first
    assert len(p['data']['procurement']['order_changes']) == 2


def test_recorded_change_cannot_be_withdrawn_or_overlap_pending(candidate):
    c, _, _ = candidate
    p = propose(c, ordered(c))
    propose(c, p, status=409)
    p = approve(c, p)
    p = result(c, upload(c, p, b'Independent final supplier result'))
    operation(c, p, 'withdraw-order-change', 409,
              change_id=p['data']['procurement']['order_changes'][0]['id'])
    assert refresh(c, p) == p


def test_missing_change_or_cross_purchase_change_cannot_apply(candidate):
    c, _, _ = candidate
    p = propose(c, ordered(c))
    other = ordered(c)
    operation(c, other, 'approve-order-change', 409,
              change_id=p['data']['procurement']['order_changes'][0]['id'],
              approval_reference='TEST-APPROVAL', budget_exception='TEST-BUDGET')
    assert refresh(c, other) == other


def test_duplicate_asset_intake_rolls_back_changed_order_receipt(candidate):
    c, app, _ = candidate
    p = record(c, ordered(c))
    before = app.state.domains['people_admin'].admin.export()
    receive(c, p, '2', status=422, assets=[{'code':'TEST-DUPLICATE','location':'虚构仓库'}]*2)
    assert app.state.domains['people_admin'].admin.export() == before


def test_damaged_preparation_result_or_old_receipt_cannot_be_hidden_by_new_price(candidate):
    c, app, _ = candidate
    p = receive(c, ordered(c))
    p = record(c, p)
    store = app.state.domains['people_admin'].admin
    before = deepcopy(p)
    data = deepcopy(p['data'])
    data['procurement']['receipts'][0]['lines'][0]['accepted_value'] = '999.00'
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded_for_test(data), p['id']))
    with pytest.raises(Conflict_for_test(), match='验收.*历史|原验收金额'):
        terms_total_for_test(app, data['procurement'])
    assert before['data']['procurement']['receipts'][0]['lines'][0]['accepted_value'] == '100.00'


def encoded_for_test(value):
    from core.store import encoded
    return encoded(value)


def Conflict_for_test():
    from core.store import Conflict
    return Conflict


def terms_total_for_test(app, p):
    return app.state.domains['people_admin'].purchases.totals(p)


def test_pending_change_blocks_finish_without_implicitly_applying(candidate):
    c, _, _ = candidate
    p = propose(c, ordered(c))
    p = receive(c, p, '2')
    operation(c, p, 'finish', 409)
    assert p['data']['procurement']['order']['total'] == '200.00'
    p = operation(c, pending(c, p), 'finish')
    assert check(c, p)['expected'] == '200.00'


@pytest.mark.parametrize('damage', ['delete_result', 'delete_approval', 'change_price', 'duplicate', 'delete_ledger'])
def test_missing_or_mutated_applied_chain_cannot_reprice_existing_receipts(candidate, damage):
    c, app, _ = candidate
    p = receive(c, record(c, ordered(c)), '1')
    broken = deepcopy(p['data']['procurement'])
    value = broken['order_changes'][0]
    if damage == 'delete_result':
        value['result'] = None
    elif damage == 'delete_approval':
        value['approval'] = None
    elif damage == 'change_price':
        value['proposed_terms']['lines']['computer']['future_unit_price'] = '0.01'
    elif damage == 'duplicate':
        broken['order_changes'].append(deepcopy(value))
    else:
        broken['order_changes'] = []
    with pytest.raises(Conflict_for_test()):
        terms_total_for_test(app, broken)


def test_second_round_cannot_reuse_first_result_bytes(candidate):
    c, _, _ = candidate
    p = approve(c, propose(c, ordered(c)))
    p = result(c, upload(c, p, b'Independent fictional first-round result'))
    p = approve(c, propose(c, p, quantity='4', price='80'))
    p = upload(c, p, b'Independent fictional first-round result')
    result(c, p, 409)
    assert refresh(c, p) == p


def test_new_receipt_cannot_reuse_superseded_change_price(candidate):
    c, app, _ = candidate
    p = record(c, ordered(c))
    first_id = p['data']['procurement']['order_changes'][0]['id']
    p = receive(c, record(c, p, quantity='4', price='80'), '1')
    broken = deepcopy(p['data']['procurement'])
    line = broken['receipts'][0]['lines'][0]
    line.update(order_change_id=first_id, unit_price='120.00', accepted_value='120.00')
    with pytest.raises(Conflict_for_test(), match='过时'):
        terms_total_for_test(app, broken)


def test_fractional_service_amount_rounds_per_line_not_double_rounding(candidate):
    from tests.test_flows import request
    c, _, _ = candidate
    p = upload(c, request(c, 'purchase'))
    lines = [{'line_id':ref, 'description':'虚构小额服务'+ref, 'specification':'虚构验收要求',
              'category':'service', 'quantity':'0.1', 'unit':'项', 'estimated_unit_price':'0.05'}
             for ref in ('serviceA', 'serviceB')]
    p = operation(c, p, 'plan', purpose='虚构逐行金额舍入测试', budget='1.00', lines=lines)
    p = operation(c, p, 'quotes', supplier='虚构小额服务供应商', reference='TEST-ROUND-QUOTE',
                  valid_until='2026-09-30', prices=[{'line_id':v['line_id'],'unit_price':'0.05'} for v in lines])
    p = operation(c, p, 'select', quote_id=p['data']['procurement']['quotes'][0]['id'], selection_reason='虚构选用')
    p = operation(c, p, 'approve', approval_reference='虚构原采购核准')
    p = operation(c, p, 'order', reference='TEST-ROUND-ORDER', due='2026-09-20')
    received_lines = [{'line_id':v['line_id'], 'accepted':'0.1','rejected':'0','assets':[]} for v in lines]
    p = operation(c, p, 'receive', reference='TEST-ROUND-RECEIPT-1', lines=received_lines)
    changed = [{'line_id':v['line_id'], 'ordered_quantity':'0.2', 'future_unit_price':'0.05'} for v in lines]
    p = propose(c, p, lines=changed)
    assert p['data']['procurement']['order_changes'][0]['anticipated_net_value'] == '0.02'
    p = result(c, upload(c, approve(c, p), b'Independent fictional fractional result'))
    p = operation(c, p, 'receive', reference='TEST-ROUND-RECEIPT-2', lines=received_lines)
    p = operation(c, p, 'finish')
    assert check(c, p)['expected'] == '0.02'


def test_damaged_actual_change_original_blocks_later_intake(candidate):
    c, app, _ = candidate
    p = record(c, ordered(c))
    store = app.state.domains['people_admin'].admin
    ref = p['data']['procurement']['order_changes'][0]['result']['evidence_ids'][0]
    with store.connect() as db:
        original = store.get(ref, db)
        data = deepcopy(original['data'])
        data['sha256'] = '0'*64
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded_for_test(data), ref))
    before = store.export()
    receive(c, p, status=409)
    assert store.export() == before
