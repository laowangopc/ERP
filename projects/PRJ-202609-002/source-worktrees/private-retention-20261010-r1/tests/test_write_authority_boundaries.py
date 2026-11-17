"""Authority release and real SQLite queue; no auth-held queue or ghost writes."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
from threading import Event,Thread,get_ident
from uuid import uuid4

import pytest
from core.store import Conflict
from tests.conftest import setup,client,BUSINESS_DATABASE_PATHS
from tests.test_reimbursements import BASE,facts
from tests.test_bank_candidate_page_guards import prepared,endpoint as bank_endpoint
from tests.test_finance_account_agent import snapshot


def payload(c,domain):
    if domain=='reimbursement':return BASE,dict(key=str(uuid4()),facts=facts(),synthetic=True)
    _batch,current,_cash,_page,body=prepared(c)
    return bank_endpoint(current),body


def available(app):
    assert app.state.auth.lock.acquire(blocking=False),'auth mutex leaked across API completion'
    app.state.auth.lock.release()
    assert app.state.cashbook.lock.acquire(blocking=False),'domain mutex leaked across API completion'
    app.state.cashbook.lock.release()


def observed(case,value):
    target=os.environ.get('IDENTITY_OUTPUT')
    if target is None:return
    root=Path(target)/'observations';root.mkdir(exist_ok=True)
    with (root/(case+'.json')).open('x',encoding='utf-8') as stream:json.dump(value,stream,ensure_ascii=False,indent=2)


@pytest.mark.parametrize('domain',['reimbursement','bank-page'])
def test_logout_finishes_while_real_SQLite_BEGIN_waits_and_queued_write_is_rejected(client,setup,monkeypatch,domain):
    app=setup[1];store=app.state.cashbook.store
    endpoint,body=payload(client,domain);before=snapshot(app);assert len(before)==len(BUSINESS_DATABASE_PATHS)
    blocker=sqlite3.connect(store.path);blocker.execute('BEGIN IMMEDIATE');assert blocker.in_transaction
    native_connect=sqlite3.connect;begin=Event();responses=[];errors=[];armed=[True]
    class NativeObserved(sqlite3.Connection):
        def execute(self,sql,*args,**kwargs):
            if sql=='BEGIN IMMEDIATE' and armed[0]:
                armed[0]=False;begin.set()
            return super().execute(sql,*args,**kwargs)
    def connecting(database,*args,**kwargs):
        if Path(database)==store.path:kwargs['factory']=NativeObserved
        return native_connect(database,*args,**kwargs)
    monkeypatch.setattr(sqlite3,'connect',connecting)
    def money():
        try:responses.append(('money',client.post(endpoint,json=body)))
        except BaseException as error:errors.append(('money',type(error).__name__))
    def logout():
        try:responses.append(('logout',client.post('/api/logout')))
        except BaseException as error:errors.append(('logout',type(error).__name__))
    writer=Thread(target=money);leaver=Thread(target=logout);writer.start()
    queued=begin.wait(5);logout_started=False;logout_completed_before_release=False
    try:
        if queued:
            assert blocker.in_transaction and writer.is_alive() and not responses
            logout_started=True;leaver.start();leaver.join(3)
            logout_completed_before_release=not leaver.is_alive()
    finally:
        blocker.rollback();blocker.close()
    writer.join(10)
    if logout_started:leaver.join(10)
    monkeypatch.setattr(sqlite3,'connect',native_connect)
    ended=not writer.is_alive() and (not logout_started or not leaver.is_alive())
    after=snapshot(app);available(app)
    observed('sqlite_queue_'+domain,dict(actual_native_SQLite_writer_blocker=True,BEGIN_attempt_observed=queued,
        logout_finished_before_blocker_release=logout_completed_before_release,all_threads_ended=ended,
        responses={name:response.status_code for name,response in responses},errors=errors,
        database_count=len(before),all_business_exports_unchanged=before==after))
    assert queued and ended and not errors
    assert logout_completed_before_release,'no auth mutex may be held while waiting for native SQLite'
    assert {name:response.status_code for name,response in responses}=={'logout':200,'money':401}
    assert before==after


@pytest.mark.parametrize('domain',['reimbursement','bank-page'])
@pytest.mark.parametrize('path',['success','cache','rollback','retry'])
def test_auth_and_domain_mutexes_release_after_real_success_cache_exception_or_retry(client,setup,monkeypatch,domain,path):
    app=setup[1];auth=app.state.auth;finance=app.state.cashbook;store=finance.store
    endpoint,body=payload(client,domain);before=snapshot(app);assert len(before)==len(BUSINESS_DATABASE_PATHS)
    marker=[];first=None;retry_count=[];threads_ended=True
    if path=='rollback':
        event=store.event
        def failing(db,identifier,action,version):
            event(db,identifier,action,version)
            if action==('created' if domain=='reimbursement' else 'bank.match'):
                assert db.in_transaction;marker.append('actual row and audit written before synthetic exception')
                raise Conflict('虚构事务校验退回，请重新核对。')
        monkeypatch.setattr(store,'event',failing)
        result=client.post(endpoint,json=body)
        assert result.status_code==409 and marker
        assert snapshot(app)==before
        available(app)
        monkeypatch.setattr(store,'event',event)
        first=client.post(endpoint,json=body)
        assert first.status_code==200,first.text
    elif path=='retry':
        connect=store.connect;auth_taken=Event();release_auth=Event();rolled_back=Event();results=[];errors=[]
        def holder():
            with auth.lock:
                auth_taken.set();assert release_auth.wait(10)
        holding_thread=Thread(target=holder)
        @contextmanager
        def connected():
            with connect() as db:
                retry_count.append('real BEGIN')
                first_attempt=len(retry_count)==1
                if first_attempt:
                    holding_thread.start();assert auth_taken.wait(5)
                try:yield db
                finally:
                    if first_attempt:rolled_back.set()
        monkeypatch.setattr(store,'connect',connected)
        def money():
            try:results.append(client.post(endpoint,json=body))
            except BaseException as error:errors.append(type(error).__name__)
        writer=Thread(target=money);writer.start();rollback_seen=rolled_back.wait(5)
        domain_free=False
        try:
            if rollback_seen:
                domain_free=finance.lock.acquire(timeout=2)
                if domain_free:finance.lock.release()
        finally:release_auth.set()
        writer.join(10)
        if holding_thread.ident is not None:holding_thread.join(10)
        threads_ended=not writer.is_alive() and not holding_thread.is_alive()
        monkeypatch.setattr(store,'connect',connect)
        assert rollback_seen and domain_free,'release unmutated transaction/domain before waiting for busy auth'
        assert threads_ended and not errors and len(results)==1
        first=results[0];assert first.status_code==200,first.text
        assert len(retry_count)>=2
    else:
        first=client.post(endpoint,json=body);assert first.status_code==200,first.text
        if path=='cache':
            saved=snapshot(app);repeated=client.post(endpoint,json=body)
            assert repeated.status_code==200 and repeated.json()==first.json()
            assert snapshot(app)==saved
    available(app)
    observed('authority_release_'+domain+'_'+path,dict(actual_http=first.status_code,
        auth_and_domain_available_from_test_thread=True,real_mutation_rollback_marker=marker,
        actual_transaction_attempts=len(retry_count),threads_ended=threads_ended,no_external_service=True))
