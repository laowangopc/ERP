"""Page proof security and owner-only matching; all records are genuine synthetic fixtures."""
import base64
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
import time
from uuid import uuid4
import pytest
from itsdangerous.timed import TimestampSigner
from fastapi.testclient import TestClient
from tests.conftest import setup,client,PASSWORD,BUSINESS_DATABASE_PATHS
from tests.test_flows import cmd,post
from tests.test_cashbook import confirmed,action
from tests.test_bank_import import BANK,CSV,imported,row,change,detail,close
from tests.test_finance_account_agent import snapshot
from tests.test_bank_candidate_pagination import observed

def prepared(c,count=2):
    cash=[confirmed(c,reference=f'TEST-SECURITY-{number:02}') for number in range(count)]
    batch=imported(c);current=row(c,batch)
    result=c.get(BANK+'/rows/'+current['id']+'/candidate-page',params={'limit':1})
    assert result.status_code==200,result.text
    page=result.json()
    assert page['total']==count and len(page['items'])==1
    chosen=page['items'][0]['entry']
    return batch,current,cash,page,cmd(current,note='虚构本人核对候选和凭据',confirmed=True,
      entry_id=chosen['id'],entry_version=chosen['version'],amount='200',
      difference_reason='虚构已核对不同编号的对应关系',selection_token=page['selection_token'])

def endpoint(current):return BANK+'/rows/'+current['id']+'/match-page'

def no_write(app):
    exports=snapshot(app)
    assert len(exports)==len(BUSINESS_DATABASE_PATHS)
    return exports

def unsigned_change(token,claim,name,value):
    altered={**claim,name:value}
    payload=base64.urlsafe_b64encode(json.dumps(altered,separators=(',',':')).encode()).decode().rstrip('=')
    _old,timestamp,signature=token.rsplit('.',2)
    return '.'.join((payload,timestamp,signature))

def test_undisplayed_candidate_cannot_bypass_page_and_new_page_can_match(client,setup):
    batch,current,cash,page,body=prepared(client)
    other=next(entry for entry in cash if entry['id']!=body['entry_id'])
    before=no_write(setup[1])
    response=client.post(endpoint(current),json={**body,'entry_id':other['id'],'entry_version':other['version']})
    assert response.status_code==409,response.text
    assert before==no_write(setup[1])
    new=client.get(BANK+'/rows/'+current['id']+'/candidate-page',params={'offset':1,'limit':1})
    assert new.status_code==200 and new.json()['items'][0]['entry']['id']==other['id']
    assert new.json()['has_previous'] and not new.json()['has_next']
    changed={**body,'key':str(uuid4()),'entry_id':other['id'],'entry_version':other['version'],
      'selection_token':new.json()['selection_token']}
    matched=post(client,endpoint(current),changed)
    assert matched['data']['match']['entry_id']==other['id']
    assert detail(client,close(client,batch))['closed_current']

@pytest.mark.parametrize('name,value',[('query','changed'),('offset',1),('limit',50)])
def test_unsigned_query_offset_or_limit_changes_rejected_zero_write(client,setup,name,value):
    _,current,_,page,body=prepared(client)
    auth=setup[1].state.auth
    claim=auth.signer.loads(page['selection_token'],salt='bank-candidate-page')
    body['selection_token']=unsigned_change(body['selection_token'],claim,name,value)
    before=no_write(setup[1])
    response=client.post(endpoint(current),json=body)
    assert response.status_code==409,response.text
    assert before==no_write(setup[1])

@pytest.mark.parametrize('field,value,status',[('amount','200.01',409),('amount','0',422),
    ('amount','1.001',422),('confirmed',False,422),('entry_version',999,409),
    ('version',999,409),('difference_reason','',409),('selection_token','missing-proof',409)])
def test_new_path_keeps_owner_amount_version_and_difference_guards(client,setup,field,value,status):
    _,current,_,_,body=prepared(client)
    body[field]=value;before=no_write(setup[1])
    response=client.post(endpoint(current),json=body)
    assert response.status_code==status,response.text
    assert before==no_write(setup[1])

def test_page_proof_is_session_and_row_bound_csrf_remains_required(client,setup):
    _,current,_,_,body=prepared(client)
    before=no_write(setup[1]);old=client.headers.pop('x-csrf-token')
    denied=client.post(endpoint(current),json=body)
    assert denied.status_code==403 and before==no_write(setup[1])
    client.headers['x-csrf-token']=old
    another=TestClient(setup[1],base_url='http://127.0.0.1')
    login=another.post('/api/login',json={'username':'admin','password':PASSWORD})
    assert login.status_code==200
    another.headers['x-csrf-token']=login.json()['csrf']
    denied=another.post(endpoint(current),json=body)
    assert denied.status_code==409 and before==no_write(setup[1])
    other_batch=imported(client,CSV.replace('BANK-001','BANK-SECOND'))
    other_row=row(client,other_batch);before=no_write(setup[1])
    denied=client.post(endpoint(other_row),json={**body,'version':other_row['version']})
    assert denied.status_code==409 and before==no_write(setup[1])

def test_owner_voided_source_changes_page_basis_and_old_proof_refused(client,setup):
    _,current,_,page,body=prepared(client)
    chosen=page['items'][0]['entry']
    action(client,chosen,'void')
    before=no_write(setup[1])
    denied=client.post(endpoint(current),json=body)
    assert denied.status_code==409 and before==no_write(setup[1])
    updated=client.get(BANK+'/rows/'+current['id']+'/candidate-page')
    assert updated.status_code==200 and updated.json()['total']==1
    assert chosen['id'] not in {item['entry']['id'] for item in updated.json()['items']}

def test_other_bank_allocation_changes_current_available_basis(client,setup):
    _,current,_,page,body=prepared(client)
    chosen=page['items'][0]['entry']
    other_batch=imported(client,CSV.replace('BANK-001','BANK-ALLOCATED').replace('200.00','100.00'))
    change(client,row(client,other_batch),'match',entry_id=chosen['id'],entry_version=chosen['version'],
      amount='100',difference_reason='虚构另一笔银行流水先匹配100元')
    before=no_write(setup[1])
    denied=client.post(endpoint(current),json={**body,'amount':'100'})
    assert denied.status_code==409 and before==no_write(setup[1])
    updated=client.get(BANK+'/rows/'+current['id']+'/candidate-page')
    selected=next(item for item in updated.json()['items'] if item['entry']['id']==chosen['id'])
    assert selected['available_amount']=='100.00' and selected['suggested_amount']=='100.00'

def test_identical_replay_returns_original_but_changed_same_key_does_not(client,setup):
    _,current,_,_,body=prepared(client)
    first=post(client,endpoint(current),body);before=no_write(setup[1])
    assert post(client,endpoint(current),body)==first and before==no_write(setup[1])
    denied=client.post(endpoint(current),json={**body,'note':'改变同一个请求的本人意见'})
    assert denied.status_code==409 and before==no_write(setup[1])

@pytest.mark.parametrize('where,seconds,status',[('before-request',301,409),('transaction-acquired',301,409),
    ('commit-before',301,409),('transaction-acquired',28801,401),('commit-before',28801,401)])
def test_real_signature_expiry_rechecked_after_transaction_and_before_commit(client,setup,monkeypatch,where,seconds,status):
    _batch,current,_,_,body=prepared(client)
    finance=setup[1].state.cashbook;before=no_write(setup[1])
    native_timestamp=TimestampSigner.get_timestamp;advance=[0];touched=[]
    monkeypatch.setattr(TimestampSigner,'get_timestamp',lambda self:native_timestamp(self)+advance[0])
    if where=='before-request':advance[0]=seconds
    elif where=='transaction-acquired':
        connect=finance.store.connect
        @contextmanager
        def waited():
            with connect() as db:
                advance[0]=seconds;touched.append('real BEGIN IMMEDIATE acquired')
                yield db
        monkeypatch.setattr(finance.store,'connect',waited)
    else:
        event=finance.store.event
        def event_then_expire(db,object_id,action_name,version):
            event(db,object_id,action_name,version)
            if action_name=='bank.match':
                actual=finance.store.get(object_id,db)
                assert actual['data']['status']=='matched' and actual['data']['history'][-1]['action']=='match'
                assert db.execute('SELECT COUNT(*) FROM events WHERE object_id=?',(object_id,)).fetchone()[0]>=2
                touched.append('real native match history + UPDATE + audit inside transaction')
                advance[0]=seconds
        monkeypatch.setattr(finance.store,'event',event_then_expire)
    denied=client.post(endpoint(current),json=body)
    assert denied.status_code==status,denied.text
    assert before==no_write(setup[1]),'all eight domain exports including commands/history/audit must roll back'
    if where!='before-request':assert touched
    observed(f"expiry_{where.replace('-','_')}_{seconds}",{'actual_http':denied.status_code,
      'seconds':seconds,'expired_via_native_timestamp_signer':True,'inside_transaction_observations':touched,
      'database_count':len(before),'all_business_domain_exports_unchanged':True,'real_bank_connection':False})

@pytest.mark.parametrize('params',[{'offset':-1},{'limit':0},{'limit':51},{'query':'x'*201},{'query':'a\x00b'}])
def test_invalid_page_queries_do_not_mutate(client,setup,params):
    _,current,_,_,_=prepared(client)
    before=no_write(setup[1])
    denied=client.get(BANK+'/rows/'+current['id']+'/candidate-page',params=params)
    assert denied.status_code in (400,422),denied.text
    assert before==no_write(setup[1])

def test_unreadable_confirmed_source_is_unknown_not_silently_complete(client,setup):
    _,current,_,page,_=prepared(client)
    finance=setup[1].state.cashbook;chosen=page['items'][0]['entry']
    proof_id=chosen['data']['originals'][0]
    with finance.store.connect() as db:
        original=finance.store.get(proof_id,db);data=deepcopy(original['data'])
        data['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(json.dumps(data),proof_id))
    before=no_write(setup[1])
    result=client.get(BANK+'/rows/'+current['id']+'/candidate-page')
    assert result.status_code==200,result.text
    actual=result.json()
    assert actual['total']==1 and actual['unavailable_count']==1 and not actual['coverage_complete']
    assert chosen['id'] not in {item['entry']['id'] for item in actual['items']}
    assert before==no_write(setup[1])

@pytest.mark.parametrize('budget',['MAX_CANDIDATE_RECORDS','MAX_CANDIDATE_BYTES','MAX_CANDIDATE_RECORD_BYTES'])
def test_preflight_limits_fail_unknown_before_materializing_sources(client,setup,monkeypatch,budget):
    import finance_operations.bank as module
    _,current,_,_,_=prepared(client)
    finance=setup[1].state.cashbook;before=no_write(setup[1]);native=finance.source;reads=[]
    def tracked(entry,db):
        reads.append(entry['id']);return native(entry,db)
    monkeypatch.setattr(finance,'source',tracked)
    monkeypatch.setattr(module,budget,1)
    denied=client.get(BANK+'/rows/'+current['id']+'/candidate-page')
    assert denied.status_code==409 and '未知' in denied.text
    assert not reads and before==no_write(setup[1])

def test_query_normalization_no_results_and_rounding_preserve_readonly_semantics(client,setup):
    _,current,_,_,_=prepared(client)
    before=no_write(setup[1])
    path=BANK+'/rows/'+current['id']+'/candidate-page'
    search=client.get(path,params={'query':'  test-security-01  '})
    assert search.status_code==200 and search.json()['total']==1 and search.json()['query']=='test-security-01'
    assert search.json()['items'][0]['entry']['data']['facts']['reference']=='TEST-SECURITY-01'
    empty=client.get(path,params={'query':'NO-SUCH-SYNTHETIC-REFERENCE'})
    assert empty.status_code==200 and empty.json()['total']==0 and empty.json()['items']==[]
    assert empty.json()['coverage_complete'] and not empty.json()['has_next']
    assert before==no_write(setup[1])
