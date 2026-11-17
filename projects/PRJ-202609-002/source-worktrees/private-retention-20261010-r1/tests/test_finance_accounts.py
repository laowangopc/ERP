"""Synthetic account identities, not bank ownership, balances or transfers."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi.testclient import TestClient
from tests.test_flows import key, cmd, post
from tests.test_cashbook import draft, proof, action, correction, CASH
from tests.test_bank_import import BANK, body, detail, row, change, close
from tests.test_real_mode import real

BASE = '/api/finance-operations/accounts'

def request(**changes):
    return {'key':key(), 'code':'TEST-'+key()[:8], 'name':'测试经营账户',
            'bank':'测试银行', 'tail':'1234', 'currency':'CNY',
            'note':'虚构账户资料已经本人核对', 'confirmed':True, 'synthetic':True, **changes}

def account(c, **changes):
    return post(c, BASE, request(**changes))

def selection(a):
    return {'account':a['data']['match_key'], 'account_id':a['id'], 'account_version':a['version']}

def alter(c, a, action, status=200, **changes):
    return post(c, BASE+'/'+a['id']+'/'+action, cmd(a, note='虚构账户资料重新核对', confirmed=True, **changes), status)

def selected_draft(c, a, **changes):
    return draft(c, **{**selection(a), **changes})

def test_register_replay_unique_code_actor_and_no_money(client, setup):
    payload=request(code='operating-01')
    a=post(client,BASE,payload)
    assert post(client,BASE,payload)==a
    assert a['data']['code']=='OPERATING-01' and a['data']['status']=='active'
    assert a['data']['match_key']=='acct:'+a['id']
    assert a['data']['history'][0]['actor']=='admin'
    post(client,BASE,{**payload,'key':key(),'name':'测试另一账户'},409)
    assert len(client.get(BASE).json())==1 and client.get(CASH).json()==[]
    assert setup[1].state.cashbook.store.list('bank_import')==[]

def test_rename_pause_resume_keeps_identity_and_full_history(client):
    a=account(client)
    renamed=alter(client,a,'rename',name='测试日常经营账户')
    assert renamed['data']['match_key']==a['data']['match_key']
    assert renamed['data']['history'][-1]['before']['name']=='测试经营账户'
    alter(client,a,'pause',409)
    paused=alter(client,renamed,'pause')
    assert paused['data']['status']=='paused'
    alter(client,paused,'pause',409)
    resumed=alter(client,paused,'resume')
    assert resumed['data']['status']=='active' and len(resumed['data']['history'])==4
    assert client.get(BASE+'/'+a['id']).json()==resumed

def test_same_display_name_is_not_same_account(client):
    a,b=account(client),account(client,tail='9876')
    assert a['data']['name']==b['data']['name'] and a['data']['match_key']!=b['data']['match_key']
    cash=action(client,proof(client,selected_draft(client,a,reference='BANK-001')),'confirm')
    imported=post(client,BANK+'/imports',body(**selection(b)))
    change(client,row(client,imported),'match',409,entry_id=cash['id'],entry_version=cash['version'],
           difference_reason='同名也不能豁免不同账户')

def test_registered_cash_statement_match_survives_rename_pause(client):
    a=account(client)
    cash=action(client,proof(client,selected_draft(client,a,reference='BANK-001')),'confirm')
    statement=body(**selection(a))
    assert post(client,BANK+'/preview',statement)['rows'][0]['facts']['account_id']==a['id']
    b=post(client,BANK+'/imports',statement)
    assert b['data']['account_snapshot']['name']=='测试经营账户'
    r=change(client,row(client,b),'match',entry_id=cash['id'],entry_version=cash['version'])
    b=close(client,b)
    assert detail(client,b)['closed_current']
    a=alter(client,a,'rename',name='测试改名后经营账户')
    a=alter(client,a,'pause')
    assert detail(client,b)['closed_current'] and detail(client,b)['rows'][0]['id']==r['id']
    stored=client.get(CASH+'/'+cash['id']).json()['entry']
    assert stored['data']['account_snapshot']['name']=='测试经营账户'
    assert stored['data']['facts']==cash['data']['facts']
    assert post(client,BANK+'/imports',statement)['id']==b['id']

def test_repeated_reference_and_file_remain_duplicate_after_display_rename(client):
    a=account(client)
    selected_draft(client,a,reference='SAME-REF')
    first=post(client,BANK+'/imports',body(**selection(a)))
    a=alter(client,a,'rename',name='测试改名后的账户')
    post(client,CASH,{'key':key(),'direction':'payment','reference':'SAME-REF','party':'测试供应商甲',
         'occurred_on':'2026-09-14','amount':'200','purpose':'虚构重复事实','synthetic':True,**selection(a)},409)
    post(client,BANK+'/imports',body(**selection(a)),409)
    assert client.get(BANK+'/imports').json()[0]['id']==first['id']

def test_generated_cash_keeps_selected_account_snapshot_and_matches(client):
    a=account(client)
    b=post(client,BANK+'/imports',body(**selection(a)))
    a=alter(client,a,'rename',name='测试后来改名账户')
    a=alter(client,a,'pause')
    r=change(client,row(client,b),'create-entry',direction='payment',purpose='虚构已发生资金事实')
    cash=client.get(CASH+'/'+r['data']['draft_entry_id']).json()['entry']
    assert cash['data']['facts']['account_id']==a['id']
    assert cash['data']['account_snapshot']['name']=='测试经营账户'
    cash=action(client,cash,'confirm')
    change(client,r,'match',entry_id=cash['id'],entry_version=cash['version'])
    close(client,b)
    assert detail(client,b)['closed_current']

def test_old_aliases_and_records_are_not_auto_merged_or_mutated(client, setup):
    old=draft(client,account='测试经营账户')
    old_export=setup[1].state.cashbook.store.get(old['id'])
    a=account(client)
    new=selected_draft(client,a)
    assert setup[1].state.cashbook.store.get(old['id'])==old_export
    assert 'account_id' not in old['data']['facts'] and 'account_snapshot' not in old['data']
    assert new['data']['facts']['account']!=old['data']['facts']['account']

@pytest.mark.parametrize('kind',['cash','preview','import'])
@pytest.mark.parametrize('fault',['stale','paused','missing','mismatch','missing-version','reserved-alias'])
def test_invalid_selections_create_no_funds_or_statements(client, kind, fault):
    a=account(client)
    values=selection(a)
    if fault=='stale':alter(client,a,'rename',name='测试新账户名称')
    elif fault=='paused':
        a=alter(client,a,'pause');values=selection(a)
    elif fault=='missing':
        values={'account':'acct:00000000-0000-4000-8000-000000000001',
                'account_id':'00000000-0000-4000-8000-000000000001','account_version':1}
    elif fault=='mismatch':values['account']='测试另一个账户别名'
    elif fault=='missing-version':values.pop('account_version')
    else:values={'account':a['data']['match_key']}
    if kind=='cash':
        r=client.post(CASH,json={'key':key(),'direction':'payment','reference':key(),'party':'测试供应商甲',
                     'occurred_on':'2026-09-14','amount':'200','purpose':'虚构选择检查','synthetic':True,**values})
    else:r=client.post(BANK+('/preview' if kind=='preview' else '/imports'),json=body(**values))
    assert r.status_code in {404,409,422}, r.text
    assert client.get(CASH).json()==[] and client.get(BANK+'/imports').json()==[]

def test_cash_correction_preserves_old_account_and_requires_current_selection(client):
    a,b=account(client),account(client,name='测试备用账户')
    cash=action(client,proof(client,selected_draft(client,a)),'confirm')
    cash=action(client,cash,'void')
    changed=correction(client,cash,**selection(b))
    assert changed['data']['facts']['account_id']==b['id']
    assert changed['data']['corrections'][0]['account_snapshot']['id']==a['id']
    assert changed['data']['account_snapshot']['id']==b['id']
    action(client,changed,'confirm')

def test_export_and_empty_restore_preserve_account_history_and_current_selection(client, setup, tmp_path):
    from core.store import Store
    a=account(client)
    a=alter(client,a,'rename',name='测试恢复用账户')
    cash=selected_draft(client,a)
    exported=setup[1].state.cashbook.store.export()
    restored=Store(tmp_path/'empty','finance',mode='synthetic-only',namespace='cashbook')
    restored.restore_empty(exported)
    assert restored.export()==exported
    assert restored.get(a['id'])==a and restored.get(cash['id'])==cash

def test_registered_selection_survives_actual_app_recreation(client, setup):
    from app import create_app
    from tests.conftest import PASSWORD
    from datetime import date
    a=account(client);cash=selected_draft(client,a)
    rebuilt=create_app(setup[2],password=PASSWORD,today=lambda:date(2026,9,14))
    again=TestClient(rebuilt,base_url='http://127.0.0.1')
    login=again.post('/api/login',json={'username':'admin','password':PASSWORD})
    assert login.status_code==200
    again.headers['x-csrf-token']=login.json()['csrf']
    assert again.get(BASE+'/'+a['id']).json()==a
    assert again.get(CASH+'/'+cash['id']).json()['entry']==cash
    assert selected_draft(again,a)['data']['account_snapshot']['id']==a['id']

def test_account_writes_are_one_transaction_on_audit_failure(client, setup, monkeypatch):
    store=setup[1].state.cashbook.store
    def fail(*args,**kwargs):raise RuntimeError('synthetic audit fault')
    with monkeypatch.context() as context:
        context.setattr(store,'event',fail)
        with pytest.raises(RuntimeError,match='synthetic audit fault'):post(client,BASE,request())
    assert store.list('finance_account')==[] and client.get(CASH).json()==[]

def test_unique_account_code_is_atomic_under_concurrent_commands(client, setup):
    registry=setup[1].state.cashbook.accounts
    from core.finance_accounts import AccountCreate
    from core.store import Conflict
    payload=request(code='CONCURRENT')
    def create_one(_):
        try:return registry.create(AccountCreate(**{**payload,'key':key()}),'admin')['id']
        except Conflict:return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as executor:
        results=list(executor.map(create_one,range(2)))
    assert results.count('conflict')==1 and len(client.get(BASE).json())==1

@pytest.mark.parametrize('bad',[{'code':'../BAD'},{'tail':'6222000012345678'}, {'currency':'USD'},
                              {'confirmed':False},{'synthetic':False},{'actor':'someone'}])
def test_bad_registration_not_silently_accepted(client,bad):
    response=client.post(BASE,json=request(**bad))
    assert response.status_code==422,response.text
    assert client.get(BASE).json()==[]

def test_auth_csrf_and_foreign_kind_refused(client,setup):
    assert TestClient(setup[1],base_url='http://127.0.0.1').get(BASE).status_code==401
    token=client.headers.pop('x-csrf-token')
    assert client.post(BASE,json=request()).status_code==403
    client.headers['x-csrf-token']=token
    cash=draft(client)
    assert client.get(BASE+'/'+cash['id']).status_code==404

def test_real_mode_boundary_isolated_fictional_only(real):
    c,app,root=real
    a=post(c,BASE,request(name='示例经营账户',bank='示例银行',synthetic=False))
    assert a['data']['name']=='示例经营账户'
    post(c,BASE,request(),422)
    assert len(c.get(BASE).json())==1
