"""Expired-during-request sessions must not append native correction history."""
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest
from tests.conftest import setup,client
from tests.test_flows import key
from tests.test_purchase_references import receipt_fixture
from finance_receipts.security.session import SessionManager,SESSION_COOKIE_NAME
from finance_receipts.api import routes_review
from starlette.requests import Request
from tests.finance_correction_test_inputs import observation_root
from core.store import encoded
from tests.test_receipt_correction_integrity import relation_for,native_client,PASSWORD


def database_snapshot(adapter):
    with adapter.finance() as db:
        schema=[dict(r) for r in db.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name')]
        tables={}
        for item in schema:
            if item['type']=='table':
                name=item['name'];assert name.isidentifier()
                tables[name]=[dict(r) for r in db.execute('SELECT * FROM "'+name+'" ORDER BY rowid')]
        return {'schema':schema,'tables':tables}


@pytest.mark.parametrize('boundary',['form_received','transaction_acquired'])
def test_session_expired_during_request_refuses_whole_native_write(client,setup,monkeypatch,boundary):
    engine,identifier,_,_=receipt_fixture(setup[2],total=30000)
    relation,other_engine,_,_=relation_for(setup,engine,identifier)
    native,_=native_client(engine,setup[2])
    current=[100000]
    manager=SessionManager('synthetic-owner-session-expiry-key-2026',clock=lambda:current[0])
    principal,token=manager.issue(authenticated=True)
    native.app.state.session_manager=manager
    native.cookies.set(SESSION_COOKIE_NAME,token)
    path=f'/receipts/{identifier}/adjustments/{relation.id}'
    preview=native.get(path+'/review');assert preview.status_code==200,preview.text
    basis=preview.json()
    body=dict(csrf_token=principal.csrf_token,confirmed='true',confirm_password=PASSWORD,
        request_id=key(),expected_sequence=str(basis['expected_sequence']),
        basis_fingerprint=basis['basis_fingerprint'],note='虚构会话提交期间到期，必须拒绝且不写任何记录')
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    before=database_snapshot(adapter)
    old_form=Request.form
    old_begin=routes_review.begin_immediate
    async def expired_form(request,*args,**kwargs):
        value=await old_form(request,*args,**kwargs)
        current[0]=principal.expires_at
        return value
    def expired_transaction(session):
        old_begin(session)
        current[0]=principal.expires_at
    try:
        with monkeypatch.context() as patch:
            if boundary=='form_received':patch.setattr(Request,'form',expired_form)
            else:patch.setattr(routes_review,'begin_immediate',expired_transaction)
            response=native.post(path+'/reconfirm',data=body)
        after=database_snapshot(adapter)
        observation={'boundary':boundary,'actual_http':response.status_code,
            'current_clock':current[0],'session_expires_at':principal.expires_at,
            'session_now_rejected_by_real_manager':manager.load(token) is None,
            'whole_db_unchanged':before==after,
            'schema_unchanged':before['schema']==after['schema'],
            'review_table_created':'receipt_adjustment_reviews' in after['tables'],
            'before_sha256':sha256(encoded(before).encode('utf-8')).hexdigest(),
            'after_sha256':sha256(encoded(after).encode('utf-8')).hexdigest(),
            'response':response.json(),'clock_fixture':True,'production_security_helpers_not_stubbed':True}
        root=observation_root()
        with (root/('session_expiry_'+boundary+'.json')).open('x',encoding='utf-8') as output:
            json.dump(observation,output,ensure_ascii=False,indent=2)
        assert response.status_code==401,response.text
        assert before==after and 'receipt_adjustment_reviews' not in after['tables']
    finally:engine.dispose();other_engine.dispose()
