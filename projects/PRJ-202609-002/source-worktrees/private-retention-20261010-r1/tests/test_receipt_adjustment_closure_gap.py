"""External regression probes: synthetic native facts, no product edits or server."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest
from sqlalchemy.orm import Session
from tests.finance_correction_test_inputs import observation_root

from tests.conftest import setup, client
from tests.test_flows import key
from tests.test_purchase_references import receipt_fixture, options, link
from tests.test_purchases import BASE as PURCHASE_BASE
from tests.test_cashbook import received, confirmed, allocate, settle, check
from tests.test_reimbursements import (
    facts, submitted, approve, paid, close, detail as expense_detail,
)
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.persistence.models import Receipt, ReceiptAdjustment
from finance_receipts.review.adjustments import add_receipt_adjustment, list_receipt_adjustments


def observed(name, payload):
    root = observation_root()
    assert name and all(c.isalnum() or c in {'_', '-', '.'} for c in name) and name not in {'.', '..'}
    with (root / (name + '.json')).open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write('\n')


def established(client, setup):
    """One real confirmed invoice supports distinct 200 purchase and 100 expense."""
    engine, receipt_id, fields, original = receipt_fixture(setup[2], total=30000)
    adapter = setup[1].state.domains['people_admin'].purchases.sources
    source = adapter.receipt(receipt_id)
    purchase = received(client)
    selected = next(item for item in options(client, purchase, 'receipt')['items'] if item['id'] == receipt_id)
    purchase = link(client, purchase, selected, '200.00')
    allocate(client, confirmed(client), purchase)
    settle(client, purchase, contract_exception='测试小额采购合同例外依据已核对；不是法律结论')
    purchase = client.get(PURCHASE_BASE + purchase['id']).json()['purchase']
    line = facts()['lines'][0]
    line.update(receipt_id=receipt_id, merchant='测试供应商甲', exception_reason='')
    expense = approve(client, submitted(client, lines=[line]))
    expense = paid(client, expense)
    expense = close(client, expense)
    before = {'source': source, 'purchase': check(client, purchase), 'expense': expense_detail(client, expense)}
    assert before['purchase']['settled_current'] is True
    assert before['expense']['closed_current'] is True
    assert before['expense']['problems'] == []
    return engine, receipt_id, fields, original, adapter, purchase, expense, before


@pytest.mark.parametrize('relation_type', ['RED_LETTER', 'VOID'])
def test_receipt_adjustment_requires_existing_purchase_and_expense_recheck(client, setup, relation_type):
    engine, receipt_id, fields, original, adapter, purchase, expense, before = established(client, setup)
    adjustment_engine = None
    try:
        original_hash = sha256(original.read_bytes()).hexdigest()
        with Session(engine) as session:
            original_version = session.get(Receipt, receipt_id).row_version
        adjustment_engine, adjustment_id, _, _ = receipt_fixture(setup[2], total=30000)
        with Session(engine) as session:
            begin_immediate(session)
            relation = add_receipt_adjustment(
                session, original_receipt_id=receipt_id, adjustment_receipt_id=adjustment_id,
                relation_type=relation_type, reason='测试本人核对原票与更正票，财务业务需重新核对',
                effective_on='2026-09-14', actor_id='testadmin', correlation_id=key(),
            )
            session.commit()
        with Session(engine) as session:
            assert session.get(Receipt, receipt_id).row_version == original_version
            saved = session.get(ReceiptAdjustment, relation.id)
            assert saved is not None and saved.relation_type == relation_type
            relations = list_receipt_adjustments(session, receipt_id)
            assert len(relations) == 1 and relations[0].stale is False
        assert sha256(original.read_bytes()).hexdigest() == original_hash
        after = {'source': adapter.receipt(receipt_id), 'purchase': check(client, purchase),
                 'expense': expense_detail(client, expense)}
        actual = {
            'relation_type': relation_type, 'relation': relation.manifest_dict(),
            'original_hash_unchanged': True, 'original_receipt_version_unchanged': True,
            'source_snapshot_equal': before['source'] == after['source'],
            'source_fingerprint_equal': before['source']['fingerprint'] == after['source']['fingerprint'],
            'purchase_settled_current_after': after['purchase']['settled_current'],
            'expense_closed_current_after': after['expense']['closed_current'],
            'purchase_problems_after': after['purchase']['problems'],
            'expense_problems_after': after['expense']['problems'], 'before': before, 'after': after,
        }
        observed(relation_type.lower(), actual)
        requirements = {
            'source_basis_changed': not actual['source_fingerprint_equal'],
            'purchase_requires_recheck': not actual['purchase_settled_current_after'],
            'expense_requires_recheck': not actual['expense_closed_current_after'],
        }
        assert all(requirements.values()), ('PRODUCT_GAP_RECEIPT_ADJUSTMENT_NOT_PROPAGATED', requirements, {
            key: actual[key] for key in ('source_snapshot_equal', 'purchase_settled_current_after',
                                        'expense_closed_current_after', 'purchase_problems_after', 'expense_problems_after')
        })
    finally:
        if adjustment_engine is not None:
            adjustment_engine.dispose()
        engine.dispose()


def test_unrelated_confirmed_invoice_does_not_invalidate_existing_closure(client, setup):
    engine, receipt_id, fields, original, adapter, purchase, expense, before = established(client, setup)
    unrelated_engine = None
    try:
        original_hash = sha256(original.read_bytes()).hexdigest()
        unrelated_engine, other_id, _, _ = receipt_fixture(setup[2], party='测试无关供应商', total=9000)
        assert other_id != receipt_id
        after = {'source': adapter.receipt(receipt_id), 'purchase': check(client, purchase),
                 'expense': expense_detail(client, expense)}
        observed('unrelated_invoice_control', {
            'normal_unrelated_invoice_confirmed': True,
            'original_hash_unchanged': sha256(original.read_bytes()).hexdigest() == original_hash,
            'source_snapshot_equal': before['source'] == after['source'],
            'purchase_settled_current_after': after['purchase']['settled_current'],
            'expense_closed_current_after': after['expense']['closed_current'], 'before': before, 'after': after,
        })
        assert before['source'] == after['source']
        assert after['purchase']['settled_current'] is True
        assert after['expense']['closed_current'] is True
        assert after['purchase']['problems'] == after['expense']['problems'] == []
    finally:
        if unrelated_engine is not None:
            unrelated_engine.dispose()
        engine.dispose()
