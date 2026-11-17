"""Native order-change finance, SOP, follow-up and offline material integration."""
from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

import pytest
from core.purchase_archive_verify import verify
from tests.test_purchase_order_changes import candidate, propose, approve, result, record
from tests.test_purchases import ordered, receive, operation, upload
from tests.test_purchase_amendments import refresh
from tests.test_flows import post
from tests.test_obligations import BASE as OBLIGATIONS, facts, active, detail, settle as obligation_settle
from tests.test_cashbook import confirmed, allocate, settle
from tests.test_purchase_linked_workflow import case, observe, reload, STEPS, completed
from tests.test_purchase_workflow_archive import archive
from tests.test_purchase_followup import purchase_engine


def preview(c, p, amount='200.00'):
    data = facts()
    data.update(basis_kind='purchase', basis_id=p['id'], basis_reference='', amount=amount,
                terms=[{'key':'whole','title':'虚构本笔往来','due':'2026-09-25','amount':amount}])
    response = c.post(OBLIGATIONS + '/basis-preview', json=data)
    assert response.status_code == 200, response.text
    return response.json()


def test_current_payable_basis_changes_only_after_supplier_result(candidate):
    c, _, _ = candidate
    p = receive(c, ordered(c))
    before = preview(c, p)
    p = propose(c, p)
    assert preview(c, p) == before
    p = approve(c, p)
    assert preview(c, p) == before
    p = result(c, upload(c, p, b'Independent fictional payable result'))
    now = preview(c, p, '340.00')
    assert now['total'] == '340.00'
    assert now['fingerprint'] != before['fingerprint']
    assert p['data']['procurement']['order']['total'] == '200.00'


def test_prior_payable_needs_review_but_cash_and_allocations_are_unchanged(candidate):
    c, app, _ = candidate
    p = receive(c, ordered(c))
    obligation = active(c, basis_kind='purchase', basis_id=p['id'], basis_reference='')
    cash = allocate(c, confirmed(c), p)
    allocation = c.get('/api/finance-operations/entries/'+cash['id']).json()['allocations'][0]
    obligation = obligation_settle(c, obligation, cash, '120', purchase_allocation_id=allocation['id'])
    before = app.state.cashbook.store.export()
    record(c, p)
    assert app.state.cashbook.store.export() == before
    info = detail(c, obligation)
    assert info['net'] == '120.00' and info['remaining'] == '80.00'
    assert info['basis'].get('error') and info['problems']
    assert any('采购依据' in value or '采购' in value and '变化' in value for value in info['problems'])


def test_pending_change_requires_order_review_without_rewriting_sop_receipts(candidate):
    c, _, _ = candidate
    p = ordered(c)
    row = case(c, p)
    for step in STEPS[:4]:
        row = observe(c, row, step)
    before = deepcopy(row['data'])
    p = propose(c, p)
    checked = reload(c, row)
    assert checked['data'] == before
    assert set(checked['business_check']['stale_steps']) == set(STEPS[3:])
    assert checked['business_check']['stages']['order']['problems']


def test_followup_tracks_pending_change_then_actual_due(candidate):
    c, app, _ = candidate
    p = ordered(c)
    engine = purchase_engine(app)
    def current():
        with app.state.domains['people_admin'].admin.connect() as db:
            source = next(row for row in engine.workflow.reminder_sources(db) if row['id'] == p['id'])
        return source['data']['steps']
    p = propose(c, p)
    stages = current()
    assert stages['order']['status'] == 'pending'
    assert stages['order']['due'] == '2026-09-20'
    p = result(c, upload(c, approve(c, p), b'Independent fictional reminder result'))
    stages = current()
    assert stages['order']['status'] == 'done' and stages['delivery']['status'] == 'pending'
    assert stages['delivery']['due'] == '2026-09-25'


def test_mixed_batch_prices_reach_trusted_material_package(candidate, tmp_path):
    c, _, _ = candidate
    p = receive(c, ordered(c))
    p = operation(c, receive(c, record(c, p), '2'), 'finish')
    allocate(c, confirmed(c, amount='340'), p, '340')
    settle(c, p, invoice_exception='虚构无票核准依据', contract_exception='虚构无需合同核准依据')
    p = operation(c, refresh(c, p), 'archive')
    _, row = completed(c, p)
    response = archive(c, row)
    package = tmp_path / 'mixed-order-changes.zip'
    package.write_bytes(response.content)
    proof = verify(package)
    assert proof['result'] == 'PASS'
    with ZipFile(BytesIO(response.content)) as packed:
        assert packed.read('Verify-Purchase.py')
