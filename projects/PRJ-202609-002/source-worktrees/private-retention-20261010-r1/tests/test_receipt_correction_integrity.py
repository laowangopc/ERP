"""Synthetic correction integrity, owner continuation, and existing SOP guards."""
from copy import deepcopy
from contextlib import contextmanager
from hashlib import sha256
from types import SimpleNamespace
import json

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.conftest import setup, client
from tests.test_flows import key
from tests.test_purchase_references import receipt_fixture
from tests.test_cashbook import check
from tests import test_reimbursements as exp
from tests import test_finance_workflows as workflow
from tests.test_receipt_adjustment_closure_gap import established
from core.store import Conflict, encoded
from core import purchase_sources as module
from finance_receipts.domain.schemas import ReceiptFields
from finance_receipts.persistence.models import ReceiptAdjustment, ReceiptAdjustmentReview, AuditEvent
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.review.adjustments import add_receipt_adjustment
from finance_receipts.review.service import append_review_edit, confirm_receipt
from finance_receipts.api.routes_review import router
from finance_receipts.security.session import SessionManager, SESSION_COOKIE_NAME
from finance_receipts.security.credentials import ADMIN_PASSWORD_HASH_ACCOUNT

PASSWORD = 'Synthetic-Adjustment-Only-2026!'


def relation_for(setup, engine, original_id, relation_type='RED_LETTER'):
    other_engine, other_id, _, original = receipt_fixture(setup[2], total=30000)
    with Session(engine) as session:
        begin_immediate(session)
        relation = add_receipt_adjustment(session, original_receipt_id=original_id,
            adjustment_receipt_id=other_id, relation_type=relation_type, reason='虚构原票与更正票已逐项核对',
            effective_on='2026-09-14', actor_id='testadmin', correlation_id=key())
        session.commit()
    return relation, other_engine, other_id, original


def native_client(engine, root):
    class SyntheticCredentials:
        def __init__(self):
            self.value = PasswordHasher(time_cost=1,memory_cost=8192,parallelism=1).hash(PASSWORD)
        def get_secret(self, account):
            assert account == ADMIN_PASSWORD_HASH_ACCOUNT
            return self.value
    app = FastAPI()
    app.include_router(router)
    app.state.engine = engine
    app.state.data_root = root/'finance'
    app.state.credentials = SyntheticCredentials()
    app.state.session_manager = SessionManager('fictional-adjustment-session-key-only-2026')
    session, token = app.state.session_manager.issue(authenticated=True)
    client = TestClient(app,base_url='http://127.0.0.1',follow_redirects=False)
    client.cookies.set(SESSION_COOKIE_NAME,token)
    return client, session.csrf_token


def reconfirm(client, csrf, identifier, relation, **changes):
    path = f'/receipts/{identifier}/adjustments/{relation.id}'
    preview = client.get(path+'/review')
    assert preview.status_code == 200, preview.text
    value = preview.json()
    body = dict(csrf_token=csrf,confirmed='true',confirm_password=PASSWORD,
        request_id=key(),expected_sequence=str(value['expected_sequence']),
        basis_fingerprint=value['basis_fingerprint'],note='测试本人对照当前两票、确认字段和原件逐项重核')
    body.update(changes)
    return path, body, client.post(path+'/reconfirm',data=body)


def revise(engine, identifier, fields):
    from finance_receipts.persistence.models import Receipt
    with Session(engine) as session:
        begin_immediate(session)
        version = session.get(Receipt,identifier).row_version
        append_review_edit(session,identifier,version,fields,'testadmin')
        confirm_receipt(session,identifier,version+1,fields,'testadmin')
        session.commit()


def test_unadjusted_source_identity_is_byte_compatible_and_readonly(setup):
    engine, identifier, fields, _ = receipt_fixture(setup[2])
    adapter = setup[1].state.domains['people_admin'].purchases.sources
    try:
        with adapter.finance() as db:
            before = db.total_changes
            row = db.execute('SELECT * FROM receipts WHERE id=?',(identifier,)).fetchone()
            review = db.execute('SELECT * FROM review_versions WHERE receipt_id=? ORDER BY revision DESC LIMIT 1',(identifier,)).fetchone()
            f = json.loads(review['fields_json'])
            expected = adapter.seal('receipt',identifier,row['row_version'],f['invoice_number'],f['issuer_name'],'200.00',
                [row['sha256'],row['byte_size'],row['evidence_path'],review['id'],review['revision'],f])
            assert adapter.receipt(identifier,db=db) == expected
            assert adapter.receipt_corrections(identifier,db) is None
            assert db.total_changes == before and db.in_transaction and db.execute('PRAGMA query_only').fetchone()[0] == 1
    finally:
        engine.dispose()


@pytest.mark.parametrize('fault', ['type','uuid','reason','date','snapshot','revision','actor'])
def test_malformed_or_stale_relation_never_becomes_no_relationship(client,setup,monkeypatch,fault):
    engine,identifier,fields,_ = receipt_fixture(setup[2],total=30000)
    relation,other_engine,other_id,original = relation_for(setup,engine,identifier)
    adapter = setup[1].state.domains['people_admin'].purchases.sources
    finance = adapter.finance
    values = {'type':('relation_type','UNKNOWN'),'uuid':('correlation_id','not-a-uuid'),
        'reason':('reason',''),'date':('effective_on','2026-02-30'),
        'snapshot':('original_fields_json','[]'),'revision':('original_revision',999),
        'actor':('actor_id','')}
    class Cursor:
        def __init__(self,rows): self.rows=rows
        def fetchall(self): return self.rows
    class BrokenRead:
        def __init__(self,db): self.db=db
        def execute(self,sql,args=()):
            cursor=self.db.execute(sql,args)
            if 'FROM receipt_adjustments' not in sql: return cursor
            rows=[dict(row) for row in cursor.fetchall()]
            for row in rows:
                field,value=values[fault]; row[field]=value
            return Cursor(rows)
    @contextmanager
    def changed_read():
        with finance() as db: yield BrokenRead(db)
    try:
        assert adapter.receipt(identifier)
        monkeypatch.setattr(adapter,'finance',changed_read)
        with pytest.raises(Conflict): adapter.receipt(identifier)
    finally:
        engine.dispose(); other_engine.dispose()


def test_missing_relationship_table_is_unknown_not_empty(setup,monkeypatch):
    import sqlite3
    engine,identifier,_,_=receipt_fixture(setup[2])
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    finance=adapter.finance
    class BrokenRead:
        def __init__(self,db): self.db=db
        def execute(self,sql,args=()):
            if 'FROM receipt_adjustments' in sql:
                raise sqlite3.OperationalError('simulated unreadable relation table')
            return self.db.execute(sql,args)
    @contextmanager
    def changed_read():
        with finance() as db: yield BrokenRead(db)
    try:
        assert adapter.receipt(identifier)
        monkeypatch.setattr(adapter,'finance',changed_read)
        with pytest.raises(Conflict):
            adapter.receipt(identifier)
    finally: engine.dispose()


def test_related_original_corruption_blocks_even_search_preview(client,setup):
    engine,identifier,_,_=receipt_fixture(setup[2],total=30000)
    relation,other_engine,other_id,original=relation_for(setup,engine,identifier)
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    try:
        assert adapter.receipt(identifier,integrity=False)
        original.write_bytes(b'INTENTIONALLY INVALID SYNTHETIC CORRECTION ORIGINAL')
        with pytest.raises(Conflict): adapter.receipt(identifier,integrity=False)
    finally: engine.dispose();other_engine.dispose()


@pytest.mark.parametrize('kind',['relationships','originals'])
def test_complete_graph_budgets_are_enforced_before_acceptance(client,setup,monkeypatch,kind):
    engine,identifier,_,_=receipt_fixture(setup[2],total=30000)
    relation,other_engine,_,_=relation_for(setup,engine,identifier)
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    try:
        assert adapter.receipt(identifier)
        monkeypatch.setattr(module,'MAX_RECEIPT_CORRECTIONS' if kind=='relationships' else 'MAX_CORRECTION_ORIGINAL_BYTES',0 if kind=='relationships' else 1)
        with pytest.raises(Conflict): adapter.receipt(identifier)
    finally:engine.dispose();other_engine.dispose()


def test_stale_relationship_owner_reconfirmation_restores_source_not_old_closure(client,setup):
    engine,identifier,fields,_,adapter,purchase,expense,before=established(client,setup)
    relation,other_engine,other_id,_=relation_for(setup,engine,identifier)
    native,csrf=native_client(engine,setup[2])
    try:
        original_relation=relation.manifest_dict()
        initial_source=adapter.receipt(identifier)
        revise(engine,other_id,fields.model_copy(update={'invoice_number':'TEST-REVISED-'+key()}))
        with pytest.raises(Conflict):adapter.receipt(identifier)
        path,body,response=reconfirm(native,csrf,identifier,relation)
        assert response.status_code==200,response.text
        first=response.json()
        refreshed=adapter.receipt(identifier)
        assert refreshed['fingerprint']!=initial_source['fingerprint']
        assert not check(client,purchase)['settled_current']
        assert not exp.detail(client,expense)['closed_current']
        with Session(engine) as session:
            from finance_receipts.review.adjustments import list_receipt_adjustments
            assert list_receipt_adjustments(session,identifier)[0].manifest_dict()=={**original_relation,'stale':True}
        assert native.post(path+'/reconfirm',data=body).json()==first
        changed={**body,'note':'测试改变同一请求内容，必须拒绝且保持历史'}
        assert native.post(path+'/reconfirm',data=changed).status_code==409
        preview=native.get(path+'/review').json()
        assert len(preview['review_history'])==1 and preview['requires_review'] is False
        again={**body,'request_id':key()}
        assert native.post(path+'/reconfirm',data=again).status_code==409
        with Session(engine) as session:
            assert len(session.scalars(select(ReceiptAdjustmentReview)).all())==1
            assert len(session.scalars(select(AuditEvent).where(AuditEvent.action=='receipt.adjustment.reconfirm')).all())==1
    finally:engine.dispose();other_engine.dispose()


@pytest.mark.parametrize('change,status',[({'csrf_token':'wrong'},403),({'confirm_password':'wrong'},403),
    ({'confirmed':'false'},422),({'expected_sequence':'2'},409),({'basis_fingerprint':'0'*64},409)])
def test_native_reconfirmation_refuses_unapproved_or_stale_input_without_writes(client,setup,change,status):
    engine,identifier,_,_=receipt_fixture(setup[2],total=30000)
    relation,other_engine,_,_=relation_for(setup,engine,identifier)
    native,csrf=native_client(engine,setup[2])
    try:
        _,_,response=reconfirm(native,csrf,identifier,relation,**change)
        assert response.status_code==status,response.text
        with Session(engine) as session:
            from sqlalchemy import inspect
            assert not inspect(session.connection()).has_table('receipt_adjustment_reviews')
        anonymous=TestClient(native.app,base_url='http://127.0.0.1')
        assert anonymous.get(f'/receipts/{identifier}/adjustments/{relation.id}/review').status_code==401
    finally:engine.dispose();other_engine.dispose()


def test_confirmed_sop_and_archives_require_recheck_after_new_relationship(client,setup):
    engine,identifier,fields,_,adapter,purchase,expense,before=established(client,setup)
    case=workflow.begin(client,expense)
    for step in ('review','approve','payment','archive'):case=workflow.complete(client,case,step)
    case=workflow.act(client,case,'close')
    assert case['business_check']['closed_current']
    relation,other_engine,other_id,_=relation_for(setup,engine,identifier)
    try:
        current=workflow.fresh(client,case)
        assert not current['business_check']['closed_current']
        assert set(current['business_check']['stale_steps'])=={'review','approve','payment','archive'}
        assert client.get('/api/finance-operations/reimbursements/'+expense['id']+'/archive').status_code==409
        assert client.get('/api/workflows/finance/cases/'+case['id']+'/archive').status_code==409
        assert exp.detail(client,expense)['net']=='100.00' and check(client,purchase)['net_paid']=='200.00'
    finally:engine.dispose();other_engine.dispose()


@pytest.mark.parametrize('fault',['request_hash','actor','snapshot_original','native_confirmation','previous','sequence'])
def test_corrupt_reconfirmation_read_is_unknown_not_current(client,setup,monkeypatch,fault):
    engine,identifier,_,_=receipt_fixture(setup[2],total=30000)
    relation,other_engine,_,_=relation_for(setup,engine,identifier)
    native,csrf=native_client(engine,setup[2])
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    _,_,response=reconfirm(native,csrf,identifier,relation)
    assert response.status_code==200,response.text
    finance=adapter.finance
    class Cursor:
        def __init__(self,rows):self.rows=rows
        def fetchall(self):return self.rows
    class BrokenRead:
        def __init__(self,db):self.db=db
        def execute(self,sql,args=()):
            cursor=self.db.execute(sql,args)
            if 'FROM receipt_adjustment_reviews WHERE' not in sql or 'ORDER BY sequence' not in sql:return cursor
            rows=[dict(row) for row in cursor.fetchall()]
            for row in rows:
                if fault=='request_hash':row['request_sha256']='0'*64
                elif fault=='actor':row['actor_id']='changed-actor'
                elif fault=='previous':row['previous_id']=key()
                elif fault=='sequence':row['sequence']=9
                else:
                    value=json.loads(row['snapshot_json'])
                    if fault=='snapshot_original':value['receipts'][0]['sha256']='0'*64
                    else:value['receipts'][0]['review_id']=key()
                    row['snapshot_json']=encoded(value)
                    row['basis_fingerprint']=sha256(encoded(value).encode('utf-8')).hexdigest()
                    request={'relation_id':relation.id,'request_id':row['request_id'],'expected_sequence':0,
                        'basis_fingerprint':row['basis_fingerprint'],'actor_id':row['actor_id'],'note':row['note']}
                    row['request_sha256']=sha256(encoded(request).encode('utf-8')).hexdigest()
            return Cursor(rows)
    @contextmanager
    def changed_read():
        with finance() as db:yield BrokenRead(db)
    try:
        assert adapter.receipt(identifier)
        with monkeypatch.context() as patch:
            patch.setattr(adapter,'finance',changed_read)
            with pytest.raises(Conflict):adapter.receipt(identifier)
        assert adapter.receipt(identifier)
    finally:engine.dispose();other_engine.dispose()


def test_native_reconfirmation_history_is_immutable_and_audit_failure_rolls_back(client,setup,monkeypatch):
    from sqlalchemy import text,inspect
    from sqlalchemy.exc import IntegrityError
    from finance_receipts.audit.service import AuditStore
    engine,identifier,_,_=receipt_fixture(setup[2],total=30000)
    relation,other_engine,_,_=relation_for(setup,engine,identifier)
    native,csrf=native_client(engine,setup[2])
    original_append=AuditStore.append
    def fail(self,*args,**kwargs):
        if kwargs.get('action')=='receipt.adjustment.reconfirm':raise RuntimeError('synthetic audit failure')
        return original_append(self,*args,**kwargs)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(AuditStore,'append',fail)
            with pytest.raises(RuntimeError,match='synthetic audit failure'):reconfirm(native,csrf,identifier,relation)
        with Session(engine) as session:
            assert not inspect(session.connection()).has_table('receipt_adjustment_reviews')
            assert not session.scalars(select(AuditEvent).where(AuditEvent.action=='receipt.adjustment.reconfirm')).all()
        _,_,response=reconfirm(native,csrf,identifier,relation)
        assert response.status_code==200,response.text
        with Session(engine) as session:
            with pytest.raises(IntegrityError,match='immutable'):
                session.execute(text('UPDATE receipt_adjustment_reviews SET note=:note WHERE id=:id'),
                    {'id':response.json()['id'],'note':'虚构测试历史改写应被拒绝'})
            session.rollback()
            row=session.get(ReceiptAdjustmentReview,response.json()['id'])
            assert row.note==response.json()['note'] and row.actor_id==response.json()['actor_id']
    finally:engine.dispose();other_engine.dispose()
