"""Fictional receivables/payables backed by real local ledger APIs."""
from datetime import date
from urllib.parse import quote
import pytest
from tests.test_flows import key,cmd,post
from tests.test_cashbook import confirmed,action as cash_action,allocate,CASH
from tests.test_purchases import ordered
from tests.test_purchase_references import contract
from tests.test_real_mode import real

BASE='/api/finance-operations/obligations'

def facts(**kw):
    return dict(code='OB-'+key(),title='测试分期应付',direction='payable',party='测试供应商甲',amount='200.00',currency='CNY',
        booked_on='2026-09-14',basis_kind='manual',basis_id=None,basis_reference='测试纸质订单-'+key(),purpose='虚构办公采购往来',
        terms=[dict(key='first',title='第一期',due='2026-09-14',amount='120'),dict(key='last',title='第二期',due='2026-09-20',amount='80')],**kw)

def draft(c,**kw):
    f=facts();f.update(kw);return post(c,BASE,{'key':key(),'facts':f,'synthetic':True})

def proof(c,r):
    response=c.post(BASE+'/'+r['id']+'/originals',content=b'Fictional obligation contract and payment schedule',headers={
        'content-type':'application/octet-stream','x-command-key':key(),'x-record-version':str(r['version']),
        'x-file-name':quote('测试往来依据.txt'),'x-change-reason':quote('虚构合同及分期金额依据')})
    assert response.status_code==200,response.text;return response.json()

def detail(c,r):
    response=c.get(BASE+'/'+r['id']);assert response.status_code==200,response.text;return response.json()

def act(c,r,name,status=200,**kw):
    return post(c,BASE+'/'+r['id']+'/'+name,cmd(r,occurred_on='2026-09-14',note='虚构往来依据与办理结果已核对',
        evidence_ids=r['data']['originals'],confirmed=True,**kw),status)

def active(c,**kw):
    r=proof(c,draft(c,**kw));return act(c,r,'confirm',source_fingerprint=detail(c,r)['basis']['fingerprint'])

def settle(c,r,cash,amount,term='first',status=200,**kw):
    return act(c,r,'settle',status,entry_id=cash['id'],entry_version=cash['version'],amount=amount,term_key=term,**kw)

def close(c,r,status=200):return act(c,r,'close',status,check_fingerprint=detail(c,r)['fingerprint'])

def test_obligation_partial_refund_remaining_and_close(client):
    r=active(client);a=confirmed(client,amount='120');r=settle(client,r,a,'120');d=detail(client,r)
    assert d['net']=='120.00' and d['remaining']=='80.00' and d['terms'][0]['remaining']=='0.00'
    close(client,r,409)
    refund=confirmed(client,direction='refund_in',parent_id=a['id'],amount='20')
    r=settle(client,r,refund,'20');assert detail(client,r)['remaining']=='100.00'
    extra=confirmed(client,amount='100');r=settle(client,r,extra,'20');r=settle(client,r,extra,'80','last')
    r=close(client,r);assert detail(client,r)['closed_current']
    allocations=detail(client,r)['settlements'];act(client,r,'release',409,allocation_id=allocations[-1]['id'])
    r=act(client,r,'reopen');r=act(client,r,'release',allocation_id=allocations[-1]['id']);assert detail(client,r)['remaining']=='80.00'

def test_receivable_direction_and_foreign_party(client):
    r=active(client,direction='receivable',title='测试应收');wrong=confirmed(client,amount='120')
    settle(client,r,wrong,'120',status=409)
    cash=confirmed(client,direction='receipt',amount='200',party='测试关联客户')
    settle(client,r,cash,'120',status=409)
    r=settle(client,r,cash,'120',party_exception='虚构关联主体代付款依据');r=settle(client,r,cash,'80','last',party_exception='虚构关联主体代付款依据')
    assert detail(client,close(client,r))['closed_current']

def test_purchase_attribution_does_not_double_spend_cash(client):
    p=ordered(client);r=active(client,basis_kind='purchase',basis_id=p['id'],basis_reference='')
    cash=allocate(client,confirmed(client,amount='250'),p,'200');pa=client.get(CASH+'/'+cash['id']).json()['allocations'][0]
    settle(client,r,cash,'120',status=409)
    r=settle(client,r,cash,'120',purchase_allocation_id=pa['id'])
    r=settle(client,r,cash,'80','last',purchase_allocation_id=pa['id'])
    assert detail(client,close(client,r))['closed_current']
    cash_action(client,cash,'release',409,allocation_id=pa['id'])
    other=active(client);settle(client,other,cash,'51',status=409);settle(client,other,cash,'50')

def test_direct_settlement_reserves_purchase_capacity_and_void_guard(client):
    r=active(client);cash=confirmed(client,amount='200');r=settle(client,r,cash,'120')
    p=ordered(client);allocate(client,cash,p,'81',409);allocate(client,cash,p,'80')
    cash=client.get(CASH+'/'+cash['id']).json()['entry'];cash_action(client,cash,'void',409)

def test_confirmation_needs_original_and_schedule_total(client):
    r=draft(client);act(client,r,'confirm',422,source_fingerprint=detail(client,r)['basis']['fingerprint'])
    f=facts();f['amount']='201';post(client,BASE,{'key':key(),'facts':f,'synthetic':True},422)
    f=facts();f['terms'][1]['key']='first';post(client,BASE,{'key':key(),'facts':f,'synthetic':True},422)

def test_duplicate_code_and_source_claim_limits(client):
    r=draft(client);f=r['data']['facts'];post(client,BASE,{'key':key(),'facts':f,'synthetic':True},409)
    source=contract(client);r=active(client,basis_kind='contract',basis_id=source['id'],basis_reference='')
    f=facts();f.update(basis_kind='contract',basis_id=source['id'],basis_reference='')
    post(client,BASE,{'key':key(),'facts':f,'synthetic':True},409)
    act(client,r,'cancel');post(client,BASE,{'key':key(),'facts':f,'synthetic':True})

def test_amend_paid_schedule_keeps_money_and_rejects_understatement(client):
    r=active(client);cash=confirmed(client,amount='100');r=settle(client,r,cash,'100')
    f=r['data']['facts'];f['terms'][0]['amount']='90';f['terms'][1]['amount']='110'
    act(client,r,'amend',409,facts=f,source_fingerprint=detail(client,r)['basis']['fingerprint'])
    f['terms'][0]['amount']='100';f['terms'][1]['amount']='100';f['terms'][1]['due']='2026-10-10'
    r=act(client,r,'amend',facts=f,source_fingerprint=detail(client,r)['basis']['fingerprint'])
    assert detail(client,r)['net']=='100.00' and detail(client,r)['terms'][1]['due']=='2026-10-10'
    assert r['data']['history'][-1]['before']['facts']['terms'][1]['amount']=='80.00'

def test_reminders_followup_and_closure(client):
    r=active(client);rows=post(client,'/api/reminders/finance/refresh',{});rem=next(v for v in rows if v['data'].get('source_type')=='obligation')
    assert rem['data']['status']=='open'
    r=act(client,r,'followup',next_followup='2026-09-18',contact='测试联系人',outcome='已沟通分期付款，待结果')
    assert r['data']['followups'][-1]['next_followup']=='2026-09-18'
    cash=confirmed(client);r=settle(client,r,cash,'120');r=settle(client,r,cash,'80','last');close(client,r)
    assert all(v['data']['status']=='closed' for v in post(client,'/api/reminders/finance/refresh',{}) if v['data'].get('source_type')=='obligation')

def test_new_unresolved_refund_invalidates_prior_close(client):
    r=active(client);cash=confirmed(client);r=settle(client,r,cash,'120');r=settle(client,r,cash,'80','last');r=close(client,r)
    confirmed(client,direction='refund_in',parent_id=cash['id'],amount='10')
    assert not detail(client,r)['closed_current'] and detail(client,r)['problems']

def test_refund_cannot_exceed_its_original_term_or_release_parent_first(client):
    r=active(client);cash=confirmed(client);r=settle(client,r,cash,'120')
    refund=confirmed(client,direction='refund_in',parent_id=cash['id'],amount='150')
    settle(client,r,refund,'121',status=409);settle(client,r,refund,'1','last',409)
    r=settle(client,r,refund,'20');original=detail(client,r)['settlements'][0]
    act(client,r,'release',409,allocation_id=original['id'])

def test_obligation_production_cold_restore_preserves_evidence(real,tmp_path):
    from deploy.recovery import backup,restore
    from tests.test_real_mode import connect
    c,app,root=real;f=facts();f['party']='虚构客户甲';f['direction']='receivable'
    r=post(c,BASE,{'key':key(),'facts':f,'synthetic':False});r=proof(c,r);r=act(c,r,'confirm',source_fingerprint=detail(c,r)['basis']['fingerprint'])
    cash=confirmed(c,amount='120',direction='receipt',party='虚构客户甲',synthetic=False);r=settle(c,r,cash,'120')
    archive=tmp_path/'obligation.zip';backup(root,archive);target=tmp_path/'restored';restore(archive,target);again,_=connect(target)
    assert detail(again,r)['remaining']=='80.00'
    assert again.get(BASE+'/'+r['id']+'/originals/'+r['data']['originals'][0]).content==b'Fictional obligation contract and payment schedule'
    last=confirmed(again,amount='80',direction='receipt',party='虚构客户甲',synthetic=False);r=settle(again,r,last,'80','last');assert detail(again,close(again,r))['closed_current']


def test_basis_options_and_preview_are_typed_and_read_only(client):
    p=ordered(client);source=contract(client)
    result=client.get(BASE+'/basis-options',params={'kind':'purchase','query':p['data']['code']})
    assert result.status_code==200,result.text
    assert [v['id'] for v in result.json()['items']]==[p['id']]
    assert client.get(BASE+'/basis-options',params={'kind':'purchase','query':'不存在的采购'}).json()['items']==[]
    assert client.get(BASE+'/basis-options',params={'kind':'contract'}).json()['items'][0]['id']==source['id']
    for kind,identifier in [('manual',None),('contract',source['id']),('purchase',p['id'])]:
        f=facts();f.update(basis_kind=kind,basis_id=identifier)
        response=client.post(BASE+'/basis-preview',json=f);assert response.status_code==200,response.text
        assert response.json()['kind']==kind and len(response.json()['fingerprint'])==64
    assert client.get(BASE).json()==[]


def test_term_key_cannot_shadow_followup_reminder(client):
    f=facts();f['terms'][0]['key']='next_contact'
    r=active(client,terms=f['terms'])
    r=act(client,r,'followup',next_followup='2026-09-15',contact='测试联系人',outcome='已约定明日确认付款')
    reminders=post(client,'/api/reminders/finance/refresh',{})
    mine=[x for x in reminders if x['data'].get('source_type')=='obligation' and x['data']['case_id']==r['id']]
    assert len(mine)==3
    assert len({x['data']['step'] for x in mine})==3


def test_settlement_command_replay_stale_and_capacity_race(client):
    from concurrent.futures import ThreadPoolExecutor
    a,b=active(client),active(client);cash=confirmed(client,amount='120')
    def payload(r):return cmd(r,occurred_on='2026-09-14',note='测试并发结算',evidence_ids=r['data']['originals'],confirmed=True,
        entry_id=cash['id'],entry_version=cash['version'],amount='120',term_key='first')
    requests=[(a,payload(a)),(b,payload(b))]
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses=list(executor.map(lambda item:client.post(BASE+'/'+item[0]['id']+'/settle',json=item[1]),requests))
    assert sorted(x.status_code for x in responses)==[200,409]
    index=next(i for i,x in enumerate(responses) if x.status_code==200);row,body=requests[index]
    replay=client.post(BASE+'/'+row['id']+'/settle',json=body)
    assert replay.status_code==200 and replay.json()==responses[index].json()
    body['key']=key();assert client.post(BASE+'/'+row['id']+'/settle',json=body).status_code==409
    assert sum(len(detail(client,r)['settlements']) for r in [a,b])==1


def test_contract_change_blocks_settlement_until_reviewed_amendment(client):
    from tests.test_legal_milestones import item
    source=contract(client);r=active(client,basis_kind='contract',basis_id=source['id'],basis_reference='')
    old=detail(client,r)['basis']['fingerprint']
    post(client,'/api/legal/records/'+source['id']+'/plan',cmd(source,confirmed=True,
        reason='补齐需重新核对的分期合同约定',items=[item('分期付款约定',kind='payable',amount='200.00')]))
    assert detail(client,r)['problems']
    cash=confirmed(client,amount='120');settle(client,r,cash,'120',status=409)
    act(client,r,'amend',409,facts=r['data']['facts'],source_fingerprint=old)
    fresh=client.post(BASE+'/basis-preview',json=r['data']['facts']);assert fresh.status_code==200,fresh.text
    r=act(client,r,'amend',facts=r['data']['facts'],source_fingerprint=fresh.json()['fingerprint'])
    r=settle(client,r,cash,'120');assert detail(client,r)['remaining']=='80.00'


def test_contract_progress_does_not_revoke_confirmed_financial_basis(client):
    """Following up and closing a contract cannot undo already verified money."""
    from tests.test_flows import completion
    source=contract(client)
    r=active(client,basis_kind='contract',basis_id=source['id'],basis_reference='')
    cash=confirmed(client);r=settle(client,r,cash,'120');r=settle(client,r,cash,'80','last')
    r=close(client,r);before=detail(client,r)
    source=post(client,'/api/legal/records/'+source['id']+'/reschedule',
        cmd(source,due='2026-09-25',reason='只调整跟进提醒，不变更合同约定'))
    for action in (None,'complete','archive'):
        if action:source=post(client,'/api/legal/records/'+source['id']+'/'+action,completion(source))
        current=detail(client,r)
        assert not current['problems'],current['problems']
        assert current['closed_current']
        assert current['basis']['fingerprint']==before['basis']['fingerprint']
        assert current['basis']['version']==source['version']
        assert current['obligation']==before['obligation']
        assert current['settlements']==before['settlements']


def test_detailed_contract_progress_keeps_settlement_current(client):
    from tests.test_flows import completion
    from tests.test_legal_milestones import item,upload,act as legal_action
    source=contract(client)
    source=post(client,'/api/legal/records/'+source['id']+'/plan',cmd(source,confirmed=True,
        reason='核对完整交付与尾款安排',items=[item(),item('尾款',kind='payable',amount='200',due='2026-09-20')]))
    r=active(client,basis_kind='contract',basis_id=source['id'],basis_reference='')
    cash=confirmed(client);r=settle(client,r,cash,'120');r=settle(client,r,cash,'80','last');r=close(client,r)
    before=detail(client,r)
    source,ref=upload(client,source)
    money_item=source['data']['obligations'][1]
    # Reuse this test's already-settled ledger, never create duplicate money.
    terms=[{'obligation_id':r['id'],'term_key':t['key']} for t in r['data']['facts']['terms']]
    # This fixture's final finance term is due 09-20, so use the agreed date
    # in both plans before confirmation rather than concealing a mismatch.
    link_path='/api/legal/records/'+source['id']+'/obligations/'+money_item['id']
    check=post(client,link_path+'/financial-preview',{'terms':terms})
    source=post(client,link_path+'/financial-link',cmd(source,confirmed=True,note='核对已有真实虚构结算',
        terms=terms,evidence=[ref],source_fingerprint=check['fingerprint']))
    source=legal_action(client,source,action='reschedule',occurred_on=None,reminder_due='2026-09-28')
    source=legal_action(client,source,evidence=[ref]);source=legal_action(client,source,index=1,evidence=[ref])
    source=post(client,'/api/legal/records/'+source['id']+'/complete',completion(source))
    source=post(client,'/api/legal/records/'+source['id']+'/archive',completion(source))
    source=post(client,'/api/legal/records/'+source['id']+'/reopen',completion(source))
    source=legal_action(client,source,action='reopen',occurred_on=None)
    after=detail(client,r)
    assert after['closed_current'] and after['basis']['fingerprint']==before['basis']['fingerprint']
    assert after['obligation']==before['obligation'] and after['settlements']==before['settlements']


def test_agreement_amendment_waiver_and_undo_need_finance_review(client):
    from tests.test_legal_milestones import item,upload,act as legal_action
    source=contract(client);path='/api/legal/records/'+source['id']
    source=post(client,path+'/plan',cmd(source,confirmed=True,reason='核对交付计划',items=[item()]))
    source,ref=upload(client,source)
    r=active(client,basis_kind='contract',basis_id=source['id'],basis_reference='')
    seen={detail(client,r)['basis']['fingerprint']}
    for change in ('amend','restore_terms','waive','undo_waiver','add'):
        if change in ('amend','restore_terms'):
            source=post(client,path+'/obligations/'+source['data']['obligations'][0]['id']+'/amend',cmd(source,
                item=item(due='2026-10-01') if change=='amend' else item(),reason='有依据的合同变更',confirmed=True,evidence=[ref]))
        elif change=='add':
            source=post(client,path+'/obligations',cmd(source,item=item('第二批交付'),
                reason='有依据的新增约定',confirmed=True,evidence=[ref]))
        elif change=='waive':source=legal_action(client,source,action='waive',evidence=[ref])
        else:source=legal_action(client,source,action='reopen',occurred_on=None)
        current=detail(client,r)
        assert current['problems'],change
        new=client.post(BASE+'/basis-preview',json=r['data']['facts']).json()['fingerprint']
        assert new not in seen,change
        # Returning to the old terms does not silently re-authorize old review.
        seen.add(new)
        r=act(client,r,'amend',facts=r['data']['facts'],source_fingerprint=new)
        assert not detail(client,r)['problems']


def test_legacy_contract_basis_requires_explicit_review_not_silent_migration(client,setup):
    """Already deployed v1 hashes remain readable but cannot imply approval."""
    from copy import deepcopy
    source=contract(client);r=active(client,basis_kind='contract',basis_id=source['id'],basis_reference='')
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    f=source['data']['fields']
    legacy=adapter.seal('contract',source['id'],source['version'],f['title'],f['party'],f['amount'],
        [source['data']['status'],source['data']['source_sha256'],f])
    store=setup[1].state.cashbook.store
    def old_basis(row,db):
        data=deepcopy(row['data']);data['basis']=legacy;return data
    r=store.change(r['id'],r['version'],'test.fixture.legacy_basis',key(),[],old_basis)
    current=detail(client,r);assert current['problems']
    cash=confirmed(client,amount='120');settle(client,r,cash,'120',status=409)
    assert detail(client,r)['obligation']==r
    act(client,r,'amend',409,facts=r['data']['facts'],source_fingerprint=legacy['fingerprint'])
    fresh=client.post(BASE+'/basis-preview',json=r['data']['facts']).json()['fingerprint']
    r=act(client,r,'amend',facts=r['data']['facts'],source_fingerprint=fresh)
    r=settle(client,r,cash,'120')
    assert detail(client,r)['remaining']=='80.00'
    assert r['data']['history'][-2]['before']['basis']==legacy


def test_contract_financial_basis_survives_cold_restore_and_reopen(client,setup,tmp_path):
    from app import create_app
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD
    from tests.test_flows import completion
    from deploy.recovery import backup,restore
    source=contract(client);r=active(client,basis_kind='contract',basis_id=source['id'],basis_reference='')
    cash=confirmed(client);r=settle(client,r,cash,'120');r=settle(client,r,cash,'80','last');r=close(client,r)
    source=post(client,'/api/legal/records/'+source['id']+'/complete',completion(source))
    source=post(client,'/api/legal/records/'+source['id']+'/archive',completion(source))
    before=detail(client,r)
    package=tmp_path/'contract-finance.zip';backup(setup[2],package);target=tmp_path/'restored';restore(package,target)
    again=TestClient(create_app(target,password=PASSWORD,today=lambda:date(2026,9,14)),base_url='http://127.0.0.1')
    again.headers['x-csrf-token']=again.post('/api/login',json={'username':'admin','password':PASSWORD}).json()['csrf']
    assert detail(again,r)==before and before['closed_current']
    r=act(again,r,'reopen')
    refund=confirmed(again,direction='refund_in',parent_id=cash['id'],amount='20')
    assert detail(again,r)['problems']  # Contract progress does not mask refunds.
    r=settle(again,r,refund,'20')
    assert detail(again,r)['remaining']=='20.00' and not detail(again,r)['closed_current']


def test_contract_progress_keeps_financial_sop_and_archive_current(client):
    from tests import test_finance_workflows as wf
    from tests.test_finance_archive import closed_workflow,archive,unpack
    from tests.test_flows import completion
    from tests.test_legal_milestones import item
    source=contract(client);path='/api/legal/records/'+source['id']
    r=active(client,basis_kind='contract',basis_id=source['id'],basis_reference='')
    r=act(client,r,'followup',contact='测试经办人',outcome='双方分期金额已核对')
    cash=confirmed(client);r=settle(client,r,cash,'120');r=settle(client,r,cash,'80','last');r=close(client,r)
    flow=closed_workflow(client,r,'obligation');before=wf.fresh(client,flow)
    source=post(client,path+'/reschedule',cmd(source,due='2026-09-28',reason='仅调整合同跟进日期'))
    current=wf.fresh(client,flow)
    assert current['business_check']['closed_current']
    assert current['business_check']['stale_steps']==[]
    assert current['data']==before['data']
    # Actual new terms must invalidate all dependent observations, not merely
    # preserve a superficially green closed workflow after removing versions.
    source=post(client,path+'/plan',cmd(source,confirmed=True,reason='新增交付约定',items=[item()]))
    assert not wf.fresh(client,flow)['business_check']['closed_current']
    archive(client,flow,409)


def test_contract_archived_financial_sop_download_stays_verifiable(client,tmp_path):
    import json
    from tests import test_finance_workflows as wf
    from tests.test_finance_archive import closed_workflow,archive,unpack
    from tests.test_flows import completion
    from core.archive_verify import verify
    source=contract(client);r=active(client,basis_kind='contract',basis_id=source['id'],basis_reference='')
    r=act(client,r,'followup',contact='测试经办人',outcome='已核对合同及收付款')
    cash=confirmed(client);r=settle(client,r,cash,'120');r=settle(client,r,cash,'80','last');r=close(client,r)
    flow=closed_workflow(client,r,'obligation')
    source=post(client,'/api/legal/records/'+source['id']+'/complete',completion(source))
    source=post(client,'/api/legal/records/'+source['id']+'/archive',completion(source))
    assert wf.fresh(client,flow)['business_check']['closed_current']
    response=archive(client,flow);manifest,files=unpack(response)
    assert json.loads(files['legal/contract/'+source['id']+'/record.json'])['data']['status']=='archived'
    package=tmp_path/'verified-contract-finance.zip';package.write_bytes(response.content)
    assert verify(package)['result']=='PASS'


def test_wrong_owner_evidence_and_settlement_cannot_be_used(client):
    a,b=active(client),active(client);cash=confirmed(client,amount='120');a=settle(client,a,cash,'120')
    foreign=detail(client,a)['settlements'][0]
    act(client,b,'release',409,allocation_id=foreign['id'])
    body=cmd(b,occurred_on='2026-09-14',note='测试错误附件归属',confirmed=True,
        evidence_ids=a['data']['originals'],contact='测试联系人',outcome='测试跟进')
    response=client.post(BASE+'/'+b['id']+'/followup',json=body)
    assert response.status_code in (404,409),response.text
    assert detail(client,b)['obligation']['version']==b['version']


def test_native_reminder_action_and_due_balance_have_distinct_states(client):
    r=active(client);rows=post(client,'/api/reminders/finance/refresh',{})
    rem=next(x for x in rows if x['data'].get('source_type')=='obligation' and x['data']['status']=='open')
    response=post(client,'/api/reminders/finance/'+rem['id']+'/action?source=obligation',cmd(rem,action='read',note='',until=None))
    assert not response['data']['unread'] and response['data']['status']=='open'
    assert detail(client,r)['remaining']=='200.00'


def test_candidates_search_available_money_and_input_limit(client):
    r=active(client);a=confirmed(client,amount='200',reference='TEST-SEARCH-ALPHA');confirmed(client,reference='TEST-SEARCH-BETA')
    r=settle(client,r,a,'100')
    response=client.get(BASE+'/'+r['id']+'/candidates',params={'query':'search-alpha'})
    assert response.status_code==200,response.text
    assert [v['entry']['id'] for v in response.json()]==[a['id']] and response.json()[0]['available']=='100.00'
    assert client.get(BASE+'/'+r['id']+'/candidates',params={'query':'未登记编号'}).json()==[]
    assert client.get(BASE+'/'+r['id']+'/candidates',params={'query':'x'*161}).status_code==422


def test_obligation_login_csrf_and_unapproved_command_guards(client,setup):
    from fastapi.testclient import TestClient
    anon=TestClient(setup[1],base_url='http://127.0.0.1')
    assert anon.get(BASE).status_code==401
    assert anon.get(BASE+'/basis-options',params={'kind':'purchase'}).status_code==401
    r=active(client);body=cmd(r,occurred_on='2026-09-14',note='测试必须由本人确认',evidence_ids=r['data']['originals'],confirmed=False)
    assert client.post(BASE+'/'+r['id']+'/cancel',json=body).status_code==422
    assert client.post(BASE+'/basis-preview',json=facts(),headers={'x-csrf-token':'invalid'}).status_code==403
    assert detail(client,r)['obligation']['version']==r['version']


def test_obligation_dates_and_precise_cents(client):
    f=facts();f.update(amount='0.03',terms=[dict(key='one',title='第一期',due='2026-09-14',amount='0.01'),dict(key='two',title='第二期',due='2026-09-14',amount='0.02')])
    r=active(client,**f);cash=confirmed(client,amount='0.03')
    r=settle(client,r,cash,'0.01','one');r=settle(client,r,cash,'0.02','two');assert detail(client,close(client,r))['net']=='0.03'
    f=facts();f['terms'][0]['due']='2026-09-13';post(client,BASE,dict(key=key(),facts=f,synthetic=True),422)
