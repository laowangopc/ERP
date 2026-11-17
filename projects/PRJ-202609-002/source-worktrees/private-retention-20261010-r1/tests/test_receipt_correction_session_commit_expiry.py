"""Expiry after real history/audit creation must roll the entire transaction back."""
from hashlib import sha256
import json
import os
from pathlib import Path

from sqlalchemy import inspect,select,func
from tests.conftest import setup,client
from tests.test_flows import key
from tests.test_purchase_references import receipt_fixture
from finance_receipts.security.session import SessionManager,SESSION_COOKIE_NAME
from finance_receipts.api import routes_review
from finance_receipts.persistence.models import ReceiptAdjustmentReview,AuditEvent
from core.store import encoded
from tests.finance_correction_test_inputs import observation_root
from tests.test_receipt_correction_integrity import relation_for,native_client,PASSWORD
from tests.test_receipt_correction_session_expiry import database_snapshot


def test_real_history_and_audit_append_then_session_expiry_rolls_back_before_commit(client,setup,monkeypatch):
    engine,identifier,_,_=receipt_fixture(setup[2],total=30000)
    relation,other_engine,_,_=relation_for(setup,engine,identifier)
    native,_=native_client(engine,setup[2])
    current=[100000]
    manager=SessionManager('synthetic-owner-commit-expiry-key-2026',clock=lambda:current[0])
    principal,token=manager.issue(authenticated=True)
    native.app.state.session_manager=manager;native.cookies.set(SESSION_COOKIE_NAME,token)
    path=f'/receipts/{identifier}/adjustments/{relation.id}'
    preview=native.get(path+'/review');assert preview.status_code==200,preview.text
    basis=preview.json()
    body=dict(csrf_token=principal.csrf_token,confirmed='true',confirm_password=PASSWORD,
        request_id=key(),expected_sequence=str(basis['expected_sequence']),
        basis_fingerprint=basis['basis_fingerprint'],note='虚构真实重核和审计已暂存后会话到期，必须整笔回滚')
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    before=database_snapshot(adapter)
    real_reconfirm=routes_review.reconfirm_receipt_adjustment
    staged={}
    def expire_after_actual_write(session,*args,**kwargs):
        result=real_reconfirm(session,*args,**kwargs)
        staged.update(review_table_created=inspect(session.connection()).has_table('receipt_adjustment_reviews'),
            history_count=session.scalar(select(func.count()).select_from(ReceiptAdjustmentReview)),
            audit_count=session.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action=='receipt.adjustment.reconfirm')),
            staged_review_id=result['id'],staged_actor=result['actor_id'])
        current[0]=principal.expires_at
        return result
    try:
        with monkeypatch.context() as patch:
            patch.setattr(routes_review,'reconfirm_receipt_adjustment',expire_after_actual_write)
            response=native.post(path+'/reconfirm',data=body)
        after=database_snapshot(adapter)
        observation={'boundary':'after_real_history_and_audit_before_commit','actual_http':response.status_code,
            'staged_real_native_write':staged,'session_now_rejected_by_real_manager':manager.load(token) is None,
            'whole_db_unchanged':before==after,'schema_unchanged':before['schema']==after['schema'],
            'review_table_present_after':'receipt_adjustment_reviews' in after['tables'],
            'before_sha256':sha256(encoded(before).encode('utf-8')).hexdigest(),
            'after_sha256':sha256(encoded(after).encode('utf-8')).hexdigest(),
            'response':response.json(),'password_csrf_basis_sequence_and_actual_service_not_stubbed':True}
        root=observation_root()
        with (root/'session_commit_expiry.json').open('x',encoding='utf-8') as output:
            json.dump(observation,output,ensure_ascii=False,indent=2)
        assert staged['review_table_created'] and staged['history_count']==staged['audit_count']==1
        assert response.status_code==401,response.text
        assert before==after and 'receipt_adjustment_reviews' not in after['tables']
    finally:engine.dispose();other_engine.dispose()
