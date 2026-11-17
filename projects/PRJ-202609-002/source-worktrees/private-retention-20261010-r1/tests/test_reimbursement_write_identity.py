"""Actual native transactions and cache returns; fictional owner/nine stores."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
from threading import Event,Thread
from uuid import uuid4

import pytest
from itsdangerous.timed import TimestampSigner
from tests.conftest import setup,client,PASSWORD,BUSINESS_DATABASE_PATHS
from tests.test_reimbursements import BASE,facts,draft,proof
from tests.test_flows import cmd
from tests.test_finance_account_agent import snapshot


def observe(case,data):
    target=os.environ.get('IDENTITY_OUTPUT')
    if target is None:return
    directory=Path(target)/'observations';directory.mkdir(exist_ok=True)
    with (directory/(case+'.json')).open('x',encoding='utf-8') as stream:json.dump(data,stream,ensure_ascii=False,indent=2)


def request(c,kind):
    if kind=='create':return BASE,dict(key=str(uuid4()),facts=facts(),synthetic=True)
    row=proof(c,draft(c))
    return BASE+'/'+row['id']+'/cancel',cmd(row,occurred_on='2026-09-14',note='虚构本人核对错误报销并取消',
        evidence_ids=row['data']['originals'],confirmed=True)


def before8(app):
    values=snapshot(app);assert len(values)==len(BUSINESS_DATABASE_PATHS)
    return values


def revoke(auth,kind,advance):
    with auth.lock:
        if kind=='cancel':auth.sessions.clear()
        elif kind=='csrf':
            for entry in auth.sessions.values():entry['csrf']='fictional rotated page token'
        elif kind=='timeout':advance[0]=28801
        elif kind=='epoch':auth.change_password(PASSWORD,'Synthetic-Rotated-2026!', 'virtual-only')
        else:raise AssertionError('unsupported virtual invalidation')


@pytest.mark.parametrize('kind',['create','change'])
@pytest.mark.parametrize('point,invalidation,status',[
    ('transaction-acquired','cancel',401),('cache-before-return','cancel',401),('commit-before','cancel',401),
    ('transaction-acquired','timeout',401),('commit-before','timeout',401),
    ('transaction-acquired','csrf',403),('commit-before','csrf',403),
    ('transaction-acquired','epoch',401),('commit-before','epoch',401)])
def test_withdrawn_identity_or_csrf_never_writes_or_returns_cached_result(client,setup,monkeypatch,kind,point,invalidation,status):
    app=setup[1];auth=app.state.auth;store=app.state.cashbook.store
    endpoint,body=request(client,kind);cached=None
    if point=='cache-before-return':
        committed=client.post(endpoint,json=body);assert committed.status_code==200,committed.text
        from core.store import encoded
        cached=encoded(committed.json())
    before=before8(app);advance=[0];touched=[]
    timestamp=TimestampSigner.get_timestamp
    monkeypatch.setattr(TimestampSigner,'get_timestamp',lambda self:timestamp(self)+advance[0])
    def invalidated(message):
        if not touched:
            touched.append(message);revoke(auth,invalidation,advance)
    if point=='transaction-acquired':
        connect=store.connect
        @contextmanager
        def acquired():
            with connect() as db:
                assert db.in_transaction
                invalidated('real BEGIN IMMEDIATE acquired after initial HTTP identity/CSRF accepted')
                yield db
        monkeypatch.setattr(store,'connect',acquired)
    elif point=='cache-before-return':
        import core.store as module
        loads=module.json.loads
        def decoded(value,*args,**kwargs):
            result=loads(value,*args,**kwargs)
            if value==cached:invalidated('real saved command receipt decoded before cached result returns')
            return result
        monkeypatch.setattr(module.json,'loads',decoded)
    else:
        event=store.event
        def written(db,identifier,action,version):
            event(db,identifier,action,version)
            expected='created' if kind=='create' else 'reimbursement.cancel'
            if action==expected:
                actual=store.get(identifier,db)
                assert actual['kind']=='reimbursement'
                assert db.execute('SELECT 1 FROM events WHERE object_id=?',(identifier,)).fetchone()
                if kind=='change':assert actual['data']['status']=='cancelled'
                invalidated('real reimbursement row + audit written inside transaction before commit')
        monkeypatch.setattr(store,'event',written)
    response=client.post(endpoint,json=body)
    after=before8(app)
    observe(kind+'_'+point+'_'+invalidation,dict(actual_http=response.status_code,expected=status,
        observed=touched,database_count=len(before),all_business_exports_unchanged=before==after,cache_replay=point=='cache-before-return',
        no_real_credentials_or_materials=True))
    assert touched,'must reach actual transaction/cache/written boundary, not fail input preparation'
    assert response.status_code==status,response.text
    assert before==after,'all eight schemas/records/history/audit/commands must remain unchanged'


@pytest.mark.parametrize('kind',['create','change'])
def test_actual_domain_lock_queue_rechecks_identity_before_transaction(client,setup,monkeypatch,kind):
    app=setup[1];auth=app.state.auth;finance=app.state.cashbook
    endpoint,body=request(client,kind);before=before8(app);accepted=Event();result=[];errors=[]
    origin=auth.origin
    def signalled(request):
        origin(request)
        if request.method=='POST' and request.url.path==endpoint:accepted.set()
    monkeypatch.setattr(auth,'origin',signalled)
    def posted():
        try:result.append(client.post(endpoint,json=body))
        except BaseException as error:errors.append(error)
    finance.lock.acquire()
    worker=Thread(target=posted)
    try:
        worker.start();assert accepted.wait(5),'real HTTP write dependency must accept before queue release'
        with auth.lock:auth.sessions.clear()
    finally:finance.lock.release()
    worker.join(5);assert not worker.is_alive() and not errors and len(result)==1
    after=before8(app)
    observe(kind+'_actual_lock_queue',dict(actual_http=result[0].status_code,expected=401,
        initial_identity_csrf_passed=True,actual_domain_lock_held_until_revocation=True,
        worker_joined=True,database_count=len(before),all_business_exports_unchanged=before==after))
    assert result[0].status_code==401,result[0].text
    assert before==after


@pytest.mark.parametrize('kind',['create','change'])
def test_valid_identity_identical_replay_and_changed_key_payload_preserved(client,setup,kind):
    endpoint,body=request(client,kind)
    first=client.post(endpoint,json=body);assert first.status_code==200,first.text
    before=before8(setup[1]);same=client.post(endpoint,json=body)
    assert same.status_code==200 and same.json()==first.json()
    assert before==before8(setup[1])
    changed=deepcopy(body)
    if kind=='create':changed['facts']['purpose']='虚构改变本次费用申请内容'
    else:changed['note']='虚构改变同一个请求的本人意见'
    conflict=client.post(endpoint,json=changed)
    assert conflict.status_code==409 and before==before8(setup[1])


@pytest.mark.parametrize('kind',['create','change'])
@pytest.mark.parametrize('invalidation,status',[('cancel',401),('csrf',403),('epoch',401)])
def test_initial_identity_and_csrf_rejections_preserved(client,setup,kind,invalidation,status):
    endpoint,body=request(client,kind);before=before8(setup[1]);revoke(setup[1].state.auth,invalidation,[0])
    denied=client.post(endpoint,json=body)
    assert denied.status_code==status,denied.text
    assert before==before8(setup[1])
