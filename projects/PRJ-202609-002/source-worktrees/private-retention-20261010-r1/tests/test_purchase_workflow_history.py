"""Procurement reversal histories and directly referenced financial sources."""
from copy import deepcopy

import pytest

from tests.test_flows import cmd, post, completion
from tests.test_purchases import ordered, receive, operation, BASE
from tests.test_cashbook import received, confirmed, allocate, settle
from tests.test_purchase_amendments import archived, reopen, reverse, refresh, asset
from tests.test_purchase_references import receipt_fixture, contract, options, link
from tests.test_meeting_evidence import mutate
from tests.test_purchase_linked_workflow import completed, reload


def returned(c):
    native, cash = archived(c)
    reopen(c, native)
    native = reverse(c, refresh(c, native))
    native = operation(c, native, 'waive', approval_reference='TEST-FINAL-RETURN-CANCEL',
        lines=[{'line_id': 'computer', 'quantity': '1'}])
    native = operation(c, native, 'finish')
    refund = confirmed(c, direction='refund_in', parent_id=cash['id'], amount='100')
    allocate(c, refund, native, '100')
    settle(c, native, invoice_exception='虚构无票核准', contract_exception='虚构无需合同核准')
    return operation(c, refresh(c, native), 'archive')


def test_missing_asset_supplier_return_history_cannot_be_current(client, setup):
    native = returned(client)
    _, row = completed(client, native)
    reversed_asset = native['data']['procurement']['returns'][0]['lines'][0]['asset_ids'][0]
    store = setup[1].state.domains['people_admin'].admin
    prior = store.get(reversed_asset)
    assert len(native['data']['procurement']['returns']) == 1
    assert len([v for v in prior['data']['asset_history'] if v['action'] == 'supplier_return']) == 1
    mutate(store, reversed_asset, lambda d: d.update(asset_history=[v for v in d['asset_history']
        if v['action'] != 'supplier_return']))
    assert not any(v['action'] == 'supplier_return' for v in store.get(reversed_asset)['data']['asset_history'])
    assert refresh(client, native) == native
    changed = reload(client, row)
    assert changed['data'] == row['data']
    assert not changed['business_check']['closed_current'], 'Missing real supplier-return event must block procurement closure.'


def referenced(c, root):
    engine, identifier, fields, path = receipt_fixture(root)
    native = received(c)
    agreement = contract(c)
    native = link(c, native, options(c, native, 'contract')['items'][0])
    native = link(c, native, options(c, native, 'receipt')['items'][0])
    cash = allocate(c, confirmed(c), native)
    settle(c, native)
    return operation(c, refresh(c, native), 'archive'), agreement, identifier, path, cash


def test_native_invoice_and_contract_proofs_are_used_without_exceptions(client, setup):
    native, agreement, identifier, path, cash = referenced(client, setup[2])
    _, row = completed(client, native)
    summary = row['business_check']['stages']['financial']['snapshot']['financial']['summary']
    assert summary['invoice_amount'] == summary['contract_amount'] == summary['net_paid'] == '200.00'
    assert not summary['needs_invoice_exception'] and not summary['needs_contract_exception']


def test_later_contract_archive_does_not_destroy_current_purchase_source(client, setup):
    native, agreement, identifier, path, cash = referenced(client, setup[2])
    _, row = completed(client, native)
    agreement = post(client, '/api/legal/records/' + agreement['id'] + '/complete', completion(agreement))
    post(client, '/api/legal/records/' + agreement['id'] + '/archive', completion(agreement))
    checked = reload(client, row)
    assert checked['data'] == row['data'] and checked['business_check']['closed_current']


def test_damaged_cash_original_makes_previous_closure_noncurrent(client, setup):
    native, agreement, identifier, path, cash = referenced(client, setup[2])
    _, row = completed(client, native)
    mutate(setup[1].state.cashbook.store, cash['data']['originals'][0], lambda d: d.update(sha256='0' * 64))
    checked = reload(client, row)
    assert checked['data'] == row['data'] and not checked['business_check']['closed_current']


def reentered(c):
    native, cash = archived(c)
    reopen(c, native)
    native = reverse(c, refresh(c, native), 'correct-receipt')
    identifier = native['data']['procurement']['receipt_corrections'][0]['lines'][0]['asset_ids'][0]
    original_asset = asset(c, identifier)
    native = receive(c, native, '1', assets=[{'code': original_asset['data']['code'], 'location': '虚构重新入库位置',
        'serial': '虚构更正后序列号', 'reuse_id': identifier, 'reuse_version': original_asset['version']}])
    native = operation(c, native, 'finish')
    settle(c, native, invoice_exception='虚构无票核准', contract_exception='虚构无需合同核准')
    return operation(c, refresh(c, native), 'archive'), identifier


def test_asset_correction_and_reentry_preserve_both_receipt_histories(client):
    native, identifier = reentered(client)
    _, row = completed(client, native)
    snapshot = row['business_check']['stages']['posting']['snapshot']['posting']
    assert len(snapshot['entries']) == 2 and len(snapshot['reversals']) == 1
    assert snapshot['reversals'][0]['assets'][0]['id'] == identifier
    assert snapshot['reversals'][0]['action'] == 'receipt_corrected'


def test_missing_asset_correction_event_blocks_reentered_procurement_closure(client, setup):
    native, identifier = reentered(client)
    _, row = completed(client, native)
    mutate(setup[1].state.domains['people_admin'].admin, identifier, lambda d: d.update(
        asset_history=[v for v in d['asset_history'] if v['action'] != 'receipt_corrected']))
    changed = reload(client, row)
    assert changed['data'] == row['data'] and not changed['business_check']['closed_current']


@pytest.mark.parametrize('action,native_event', [('return', 'supplier_return'), ('correct-receipt', 'receipt_correction')])
def test_missing_consumable_reverse_event_blocks_closure(client, setup, action, native_event):
    from tests.test_stock import item, proof, get as get_stock
    stock = proof(client, item(client))
    native = ordered(client, category='consumable')
    native = receive(client, native, '2', assets=[], stock_id=stock['id'], stock_version=stock['version'])
    native = reverse(client, native, action)
    native = operation(client, native, 'waive', approval_reference='TEST-STOCK-REVERSE-CANCEL',
        lines=[{'line_id': 'computer', 'quantity': '1'}])
    native = operation(client, native, 'finish')
    allocate(client, confirmed(client, amount='100'), native, '100')
    settle(client, native, invoice_exception='虚构无票核准', contract_exception='虚构无需合同核准')
    native = operation(client, refresh(client, native), 'archive')
    _, row = completed(client, native)
    mutate(setup[1].state.domains['people_admin'].admin, stock['id'], lambda d: d.update(
        history=[v for v in d['history'] if v['action'] != native_event]))
    changed = reload(client, row)
    assert changed['data'] == row['data'] and not changed['business_check']['closed_current']


def test_service_acceptance_does_not_fabricate_asset_or_stock_intakes(client):
    native = ordered(client, category='service', quantity='2')
    native = operation(client, receive(client, native, '2', assets=[]), 'finish')
    allocate(client, confirmed(client), native)
    settle(client, native, invoice_exception='虚构无票核准', contract_exception='虚构无需合同核准')
    native = operation(client, refresh(client, native), 'archive')
    _, row = completed(client, native)
    snapshot = row['business_check']['stages']['posting']['snapshot']['posting']
    assert len(snapshot['entries']) == 1
    assert snapshot['entries'][0]['category'] == 'service'
    assert 'assets' not in snapshot['entries'][0] and 'posting' not in snapshot['entries'][0]
