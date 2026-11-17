"""Native procurement facts linked to SOP observations, fictional data only."""
from copy import deepcopy
from datetime import date

from fastapi.testclient import TestClient
import pytest

from core.store import encoded
from core.purchase_workflow_actions import ACTIONS
from core.workflow_models import Step
from tests.test_flows import cmd, post, key, request, active
from tests.test_purchases import plan, quoted, approved, ordered, receive, operation, upload, BASE as PURCHASE
from tests.test_cashbook import received, confirmed, allocate, settle, check
from tests.test_purchase_amendments import refresh, archived, reopen, reverse
from tests.test_meeting_evidence import mutate
from tests.test_stock import item, proof, get as stock_get, act as stock_act, lot

BASE = '/api/workflows/admin'
STEPS = list(ACTIONS)


def spec(c):
    values = [v['definition'] for v in c.get(BASE + '/linked-templates').json()
              if v['definition']['code'] == 'B-10-LINKED']
    assert len(values) == 1
    return values[0]


def template(c):
    row = post(c, BASE + '/templates', {'key': key(), 'definition': spec(c)})
    return post(c, BASE + '/templates/' + row['id'] + '/action',
        cmd(row, action='publish', confirmed=True, note='仅虚构测试，本人核对后启用'))


def case(c, native, tpl=None, expected=200):
    return post(c, BASE + '/cases', {'key': key(), 'template_id': (tpl or template(c))['id'],
        'title': '虚构采购全过程核对', 'subject_id': native['id'], 'materials': {}, 'synthetic': True}, expected)


def reload(c, row):
    result = c.get(BASE + '/cases/' + row['id'])
    assert result.status_code == 200, result.text
    return result.json()


def observe(c, row, step, expected=200, **values):
    return post(c, BASE + '/cases/' + row['id'] + '/action', cmd(row,
        action='complete_step', step=step, confirmed=True, note='本人核对原生采购事实，非自动业务办理',
        evidence=[{'description': '对照原台账与实际原件，仅虚构资料'}],
        source_fingerprint=row['business_check']['fingerprint'], **values), expected)


def case_action(c, row, action, expected=200, **values):
    return post(c, BASE + '/cases/' + row['id'] + '/action', cmd(row,
        action=action, confirmed=True, note='虚构事实已变化，保留历史后人工重新核对',
        source_fingerprint=row['business_check']['fingerprint'], **values), expected)


def completed(c, native=None):
    native = native or archived(c)[0]
    row = case(c, native)
    for step in STEPS:
        row = observe(c, row, step)
    row = case_action(c, row, 'close')
    assert row['business_check']['closed_current']
    return native, row


def business_exports(app):
    service = app.state.domains['people_admin']
    return encoded([service.admin.export(), service.people.export(),
                    app.state.domains['legal'].store.export(), app.state.cashbook.store.export()])


def test_fixed_eight_stages_no_text_substitutes_or_automatic_activation(client):
    value = spec(client)
    assert value['materials'] == []
    assert [v['key'] for v in value['steps']] == STEPS
    assert client.get(BASE + '/templates').json() == []
    for index, step in enumerate(value['steps']):
        assert step['action'] == ACTIONS[step['key']]
        assert step['optional'] is False and step['when'] is None
        assert step['depends_on'] == ([STEPS[index - 1]] if index else [])


@pytest.mark.parametrize('change', ['drop', 'skip', 'action', 'condition', 'dependency', 'material', 'code', 'input'])
def test_reference_cannot_weaken_native_controls(client, change):
    value = deepcopy(spec(client))
    step = value['steps'][-1]
    if change == 'drop':
        value['steps'].pop()
    elif change == 'skip':
        step['optional'] = True
    elif change == 'action':
        step['action'] = 'record'
    elif change == 'condition':
        value['materials'] = [{'key': 'choice', 'label': '核对情况', 'kind': 'choice', 'choices': ['需办理', '不办理']}]
        step['when'] = {'material': 'choice', 'equals': '不办理'}
    elif change == 'dependency':
        step['depends_on'] = []
    elif change == 'material':
        value['materials'] = [{'key': 'proof', 'label': '手写代替凭证', 'kind': 'text'}]
    elif change == 'input':
        step['action_input'] = 'proof'
    else:
        value['code'] = 'OTHER-PURCHASE'
    post(client, BASE + '/templates', {'key': key(), 'definition': value}, 422)


@pytest.mark.parametrize('category', ['asset', 'purchase', 'certificate', 'document'])
def test_binding_requires_native_procurement_details(client, category):
    case(client, request(client, category), expected=409)


def test_progressive_native_facts_do_not_invalidate_prior_observations(client):
    native = plan(client)
    row = observe(client, case(client, native), 'record')
    observe(client, row, 'selection', 409)
    native = operation(client, native, 'quotes', supplier='测试供应商甲', reference='TEST-Q-PROGRESS',
        valid_until='2026-09-30', prices=[{'line_id': 'computer', 'unit_price': '100'}])
    native = operation(client, native, 'select', quote_id=native['data']['procurement']['quotes'][0]['id'],
        selection_reason='虚构本人比较后选用')
    row = reload(client, row)
    assert row['business_check']['stale_steps'] == []
    row = observe(client, row, 'selection')
    observe(client, row, 'approval', 409)
    native = operation(client, native, 'approve', approval_reference='TEST-PROGRESS-APPROVAL')
    row = reload(client, row)
    assert row['business_check']['stale_steps'] == []
    row = observe(client, row, 'approval')
    native = operation(client, native, 'order', reference='TEST-PROGRESS-ORDER', due='2026-09-20')
    row = observe(client, reload(client, row), 'order')
    native = receive(client, native, '1')
    observe(client, reload(client, row), 'delivery', 409)
    native = operation(client, receive(client, native, '1'), 'finish')
    row = reload(client, row)
    assert row['business_check']['stale_steps'] == []
    row = observe(client, observe(client, row, 'delivery'), 'posting')
    observe(client, row, 'financial', 409)
    allocate(client, confirmed(client), native)
    settle(client, native, invoice_exception='虚构无票例外，本人已留存依据', contract_exception='虚构无需合同例外，本人已核准')
    native = refresh(client, native)
    row = observe(client, reload(client, row), 'financial')
    observe(client, row, 'archive', 409)
    native = operation(client, native, 'archive')
    row = reload(client, row)
    assert row['business_check']['stale_steps'] == []
    row = observe(client, row, 'archive')
    assert case_action(client, row, 'close')['business_check']['closed_current']


def test_observations_and_close_do_not_repeat_native_business_writes(client, setup):
    native, _ = archived(client)
    before = business_exports(setup[1])
    _, row = completed(client, native)
    assert business_exports(setup[1]) == before
    assert row['data']['external_action_performed'] is False
    assert all(v['result']['business']['observational'] for v in row['data']['steps'].values())
    assert refresh(client, native) == native


def test_later_quote_expiry_does_not_destroy_valid_historical_order(client, setup):
    native, row = completed(client)
    data = deepcopy(row['data'])
    setup[1].state.domains['people_admin'].today = lambda: date(2026, 10, 4)
    checked = reload(client, row)
    assert checked['data'] == data
    assert checked['business_check']['closed_current']


def test_later_asset_loan_does_not_rewrite_purchase_intake_or_closure(client):
    native, row = completed(client)
    person = active(client)
    identifier = native['data']['procurement']['receipts'][0]['lines'][0]['asset_ids'][0]
    asset = client.get('/api/admin/assets/' + identifier).json()['asset']
    post(client, '/api/admin/records/' + identifier + '/loan', cmd(asset, employee_id=person['id'], confirmed=True))
    checked = reload(client, row)
    assert checked['data'] == row['data']
    assert checked['business_check']['closed_current']


def test_late_return_requires_refund_and_renewed_later_stage_observations(client):
    native, cash = archived(client)
    _, row = completed(client, native)
    before = deepcopy(row['data'])
    reopen(client, native)
    checked = reload(client, row)
    assert checked['data'] == before and not checked['business_check']['closed_current']
    assert set(checked['business_check']['stale_steps']) == set(STEPS[4:])
    native = reverse(client, refresh(client, native))
    native = operation(client, native, 'waive', approval_reference='TEST-RETURN-CANCEL',
        lines=[{'line_id': 'computer', 'quantity': '1'}])
    native = operation(client, native, 'finish')
    assert check(client, native)['difference'] == '-100.00'
    settle(client, native, 409, invoice_exception='虚构例外', contract_exception='虚构例外')
    refund = confirmed(client, direction='refund_in', parent_id=cash['id'], amount='100')
    allocate(client, refund, native, '100')
    settle(client, native, invoice_exception='虚构无票核准', contract_exception='虚构无需合同核准')
    native = operation(client, refresh(client, native), 'archive')
    row = case_action(client, reload(client, row), 'reopen')
    row = case_action(client, row, 'reopen_step', step='delivery')
    assert all(row['data']['steps'][s]['history'] for s in STEPS[4:])
    for step in STEPS[4:]:
        row = observe(client, row, step)
    assert case_action(client, row, 'close')['business_check']['closed_current']


def test_new_plan_invalidates_existing_observations_but_keeps_receipts(client):
    native = approved(client)
    row = case(client, native)
    for step in STEPS[:3]:
        row = observe(client, row, step)
    before = deepcopy(row['data'])
    operation(client, native, 'plan', purpose='虚构修改需求', budget='300', lines=[
        {'line_id': 'computer', 'description': '测试电脑', 'specification': '修改后测试配置',
         'category': 'asset', 'quantity': '3', 'unit': '台', 'estimated_unit_price': '100'}])
    changed = reload(client, row)
    assert changed['data'] == before
    assert set(changed['business_check']['stale_steps']) == set(STEPS)
    observe(client, changed, 'order', 409)


@pytest.mark.parametrize('damage', ['plan', 'approval', 'order', 'delivery', 'original', 'asset_intake', 'asset_source', 'reconciliation'])
def test_changed_native_facts_make_closure_noncurrent_without_rewriting_receipts(client, setup, damage):
    native, row = completed(client)
    store = setup[1].state.domains['people_admin'].admin
    if damage == 'plan':
        mutate(store, native['id'], lambda d: d['procurement']['plans'][-1].update(budget='1.00'))
    elif damage == 'approval':
        mutate(store, native['id'], lambda d: d['procurement']['approval'].update(reference=''))
    elif damage == 'order':
        mutate(store, native['id'], lambda d: d['procurement']['order'].update(total='1.00'))
    elif damage == 'delivery':
        mutate(store, native['id'], lambda d: d['procurement']['delivery_result']['totals'].update(accepted_value='1.00'))
    elif damage == 'original':
        mutate(store, native['data']['originals'][0], lambda d: d.update(sha256='0' * 64))
    elif damage == 'reconciliation':
        mutate(store, native['id'], lambda d: d['procurement']['reconciliation'].update(fingerprint='0' * 64))
    else:
        identifier = native['data']['procurement']['receipts'][0]['lines'][0]['asset_ids'][0]
        if damage == 'asset_intake':
            mutate(store, identifier, lambda d: d.update(asset_history=[]))
        else:
            mutate(store, identifier, lambda d: d['purchase_source'].update(purchase_id=key()))
    changed = reload(client, row)
    assert changed['data'] == row['data']
    assert not changed['business_check']['closed_current']
    assert changed['business_check']['stale_steps']


def consumable(c):
    stock = proof(c, item(c))
    native = ordered(c, category='consumable')
    native = receive(c, native, '2', assets=[], stock_id=stock['id'], stock_version=stock['version'])
    native = operation(c, native, 'finish')
    allocate(c, confirmed(c), native)
    settle(c, native, invoice_exception='虚构无票核准', contract_exception='虚构无需合同核准')
    return operation(c, refresh(c, native), 'archive'), stock_get(c, stock)


def test_consumable_issue_after_intake_does_not_invalidate_purchase_closure(client):
    native, stock = consumable(client)
    _, row = completed(client, native)
    stock_act(client, stock, 'issue', lot_id=lot(stock), quantity='1', reference='TEST-POST-CLOSE-ISSUE', recipient='虚构办公室')
    checked = reload(client, row)
    assert checked['data'] == row['data'] and checked['business_check']['closed_current']


def test_consumable_missing_intake_movement_blocks_closure(client, setup):
    native, stock = consumable(client)
    _, row = completed(client, native)
    mutate(setup[1].state.domains['people_admin'].admin, stock['id'], lambda d: d.update(history=[]))
    assert not reload(client, row)['business_check']['closed_current']


def test_old_source_fingerprint_cannot_record_new_result(client):
    native = plan(client)
    row = case(client, native)
    upload(client, native, b'Fictional new native reference, no business action')
    observe(client, row, 'record', 409)
    assert observe(client, reload(client, row), 'record')['data']['steps']['record']['status'] == 'done'


def test_auth_csrf_and_replay_do_not_change_native_business(client, setup):
    native = plan(client)
    row = case(client, native)
    before = business_exports(setup[1])
    stranger = TestClient(setup[1], base_url='http://127.0.0.1')
    assert stranger.get(BASE + '/cases/' + row['id']).status_code == 401
    body = cmd(row, action='complete_step', step='record', confirmed=True, note='虚构本人对照原件',
        evidence=[{'description': '虚构实际核对'}], source_fingerprint=row['business_check']['fingerprint'])
    token = client.headers.pop('x-csrf-token')
    assert client.post(BASE + '/cases/' + row['id'] + '/action', json=body).status_code == 403
    client.headers['x-csrf-token'] = token
    first = post(client, BASE + '/cases/' + row['id'] + '/action', body)
    assert post(client, BASE + '/cases/' + row['id'] + '/action', body) == first
    assert business_exports(setup[1]) == before

def test_native_purchase_reference_is_available(client):
    result = client.get('/api/workflows/admin/linked-templates')
    assert result.status_code == 200
    entries = [row for row in result.json() if row['definition']['code'] == 'B-10-LINKED']
    assert len(entries) == 1, 'Native procurement facts are not yet linked to B-10.'


def test_native_purchase_record_observation_is_supported():
    step = Step.model_validate({'key': 'record', 'title': '核对真实采购需求',
        'instructions': '对照原生需求与原件，不以文字清单代替采购事实。',
        'action': 'admin.purchase_record'})
    assert step.action == 'admin.purchase_record'
