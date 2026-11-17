"""Actual native APIs against synthetic records, not a mock settlement predicate."""
from copy import deepcopy
from urllib.parse import quote
import pytest
from tests.conftest import setup, client
from tests.test_flows import key, cmd, post, completion, active
from tests.test_offboarding_expenses import departure, unchanged
from tests.test_offboarding_expense_sop import offboard_flow
from tests.test_workflows import complete
from tests import test_obligations as ob
from tests import test_payroll_preparation as pay
from tests.test_cashbook import confirmed
from core.store import encoded
from core.employee_confirmation import validate_employee_confirmation

BASE='/api/people/settlements'


def check(c,p):
    r=c.get('/api/people/employment/'+p['id']+'/settlement-check')
    assert r.status_code==200,r.text
    return r.json()


def reviewed(c,p,amounts=None,expected=200):
    r=post(c,BASE,{'key':key(),'employee_id':p['id']})
    items=[]
    for category in ('salary','compensation','loan'):
        result=c.post(BASE+'/'+r['id']+'/originals',content=('Synthetic explicit '+category+' review').encode(),headers={
            'content-type':'application/octet-stream','x-command-key':key(),'x-record-version':str(r['version']),
            'x-file-name':quote('测试结算依据-'+category+'.txt'),'x-change-reason':quote('测试逐项结算依据')})
        assert result.status_code==200,result.text
        r=result.json()
        items.append({'category':category,'amount':(amounts or {}).get(category,'0.00'),
                      'original_id':r['data']['originals'][-1],'reference':'测试专项人工确认-'+category,
                      'explanation':'测试明确核对本人应结金额；零金额有独立书面依据，不是没有登记即没有欠款'})
    before=unchanged(c.app)
    result=post(c,BASE+'/'+r['id']+'/review',completion(r,items=items,
                source_fingerprint=check(c,p)['source_fingerprint']),expected)
    if expected != 200:
        assert unchanged(c.app)==before
    return result


def wages(c,p):
    r,ref=pay.upload(c,pay.batch(c))
    r=pay.inputs(c,r,p,[pay.line(ref,'200')])
    r=post(c,pay.BASE+'/'+r['id']+'/prepare',pay.source_cmd(c,r))
    r,ref=pay.upload(c,r,'测试独立结算表.txt',b'Synthetic independent settlement statement')
    r=pay.statement(c,r,p,ref,gross='200',deductions='0',net='200')
    r=post(c,pay.BASE+'/'+r['id']+'/reconcile',pay.source_cmd(c,r))
    return post(c,pay.BASE+'/'+r['id']+'/archive',pay.source_cmd(c,r))


def paid_obligation(c,p,category='compensation',closed=True):
    r=ob.active(c,employee_id=p['id'],employee_category=category,
                party=p['data']['name'],direction='receivable' if category=='loan' else 'payable')
    cash=confirmed(c,party=p['data']['name'],direction='receipt' if category=='loan' else 'payment')
    r=ob.settle(c,r,cash,'120')
    r=ob.settle(c,r,cash,'80','last')
    return (ob.close(c,r) if closed else r),cash


def finish(c,p,status=200):
    return post(c,'/api/people/records/'+p['id']+'/finish',completion(p),status)


def test_missing_ledger_blocks_direct_finish_atomically(client,setup):
    p=departure(client); before=unchanged(setup[1])
    assert not check(client,p)['ready']
    finish(client,p,409)
    assert unchanged(setup[1])==before


def test_explicit_zero_scope_with_three_owned_originals_finishes_and_is_idempotent(client):
    p=departure(client); reviewed(client,p)
    assertion=check(client,p)
    assert assertion['ready'] and assertion['review_current']
    assert len(assertion['items'])==3 and assertion['professional_approval_verified'] is False
    body=completion(p)
    r=post(client,'/api/people/records/'+p['id']+'/finish',body)
    assert r['data']['offboarding_settlement_review']['assessment']==assertion
    assert post(client,'/api/people/records/'+p['id']+'/finish',body)==r


@pytest.mark.parametrize('category',['salary','compensation','loan'])
def test_three_money_categories_require_actual_closed_financial_facts(client,setup,category):
    p=departure(client)
    if category=='salary': wages(client,p)
    obligation,cash=paid_obligation(client,p,category,closed=False)
    reviewed(client,p,{category:'200'},409)
    assert not check(client,p)['ready']; before=unchanged(setup[1]); finish(client,p,409)
    assert unchanged(setup[1])==before
    ob.close(client,obligation)
    reviewed(client,p,{category:'200'})
    r=finish(client,p)
    frozen=r['data']['offboarding_settlement_review']['assessment']
    assert frozen['totals'][category]=='200.00' and frozen['financial'][0]['remaining']=='0.00'


def test_same_name_isolated_by_employee_id(client):
    first=departure(client); second=active(client)
    paid_obligation(client,second)
    reviewed(client,first)
    assert check(client,first)['financial']==[]
    finish(client,first)


def test_new_employee_obligation_invalidates_old_zero_review(client,setup):
    p=departure(client); reviewed(client,p); old=check(client,p)
    ob.active(client,employee_id=p['id'],employee_category='compensation',party=p['data']['name'])
    current=check(client,p)
    assert not current['ready'] and current['source_fingerprint']!=old['source_fingerprint']
    before=unchanged(setup[1]); finish(client,p,409); assert unchanged(setup[1])==before


def test_source_fingerprint_and_owned_evidence_are_mandatory(client):
    p=departure(client); r=reviewed(client,p)
    values=deepcopy(r['data']['items'])
    for item in values: item.pop('original')
    post(client,BASE+'/'+r['id']+'/review',completion(r,items=values,source_fingerprint='0'*64),409)
    duplicate=[values[0],values[0],values[2]]
    post(client,BASE+'/'+r['id']+'/review',completion(r,items=duplicate,
         source_fingerprint=check(client,p)['source_fingerprint']),422)


def test_refund_and_corrupt_money_originals_cannot_keep_old_close_ready(client,setup):
    p=departure(client); r,cash=paid_obligation(client,p)
    reviewed(client,p,{'compensation':'200'})
    confirmed(client,party=p['data']['name'],direction='refund_in',parent_id=cash['id'],amount='10')
    assert not check(client,p)['ready']
    before=unchanged(setup[1]); finish(client,p,409); assert unchanged(setup[1])==before


def test_plan_original_corruption_blocks_without_writes(client,setup):
    p=departure(client); r=reviewed(client,p)
    store=setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        original=store.get(r['data']['originals'][0],db)
        original['data']['content_base64']='YnJva2Vu'
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(original['data']),original['id']))
    before=unchanged(setup[1]); finish(client,p,409); assert unchanged(setup[1])==before


def test_positive_salary_cannot_use_manual_money_without_payroll_sources(client):
    p=departure(client); paid_obligation(client,p,'salary')
    reviewed(client,p,{'salary':'200'},409)
    assert any('工资批次' in issue for issue in check(client,p)['problems'])


def test_linked_sop_same_guard_and_retained_employee_confirmation(client,setup):
    p,flow,base=offboard_flow(client)
    before=unchanged(setup[1]); complete(client,flow,'finish',base,status=409)
    assert unchanged(setup[1])==before
    person=setup[1].state.domains['people_admin'].people.get(p['id'])
    reviewed(client,person)
    flow=complete(client,flow,'finish',base)
    receipt=flow['data']['steps']['finish']['result']['business']
    store=setup[1].state.domains['people_admin'].people
    snapshot=store.get(receipt['employee_snapshot']['id'])
    validate_employee_confirmation(snapshot,receipt['employee_snapshot'],receipt,flow['id'],'finish',
                                   flow['data']['steps']['finish']['result']['note'])
    assert snapshot['data']['after']['data']['offboarding_settlement_review']['assessment']['ready']


def test_new_settlement_endpoints_require_authenticated_owner(client,setup):
    p=departure(client); client.post('/api/logout',json={})
    assert client.get('/api/people/employment/'+p['id']+'/settlement-check').status_code==401
    assert client.post(BASE,json={'key':key(),'employee_id':p['id']}).status_code==401


@pytest.mark.parametrize('change',[
    {'employee_category':'loan','direction':'payable'},
    {'employee_category':'salary','employee_id':None},
    {'employee_category':None},
])
def test_employee_obligation_rejects_incomplete_or_wrong_direction(client,change):
    p=departure(client); facts=ob.facts(); facts.update(employee_id=p['id'],employee_category='salary',party=p['data']['name']); facts.update(change)
    post(client,ob.BASE,{'key':key(),'facts':facts,'synthetic':True},422)


def test_employee_obligation_identity_cannot_be_amended_to_another_same_name(client):
    first=departure(client); second=active(client)
    row=ob.active(client,employee_id=first['id'],employee_category='compensation',party=first['data']['name'])
    facts=deepcopy(row['data']['facts']); facts['employee_id']=second['id']
    ob.act(client,row,'amend',409,facts=facts,source_fingerprint=ob.detail(client,row)['basis']['fingerprint'])


def test_payment_original_corruption_invalidates_settlement_without_writes(client,setup):
    p=departure(client); _,cash=paid_obligation(client,p)
    reviewed(client,p,{'compensation':'200'})
    finance=setup[1].state.domains['people_admin'].purchases.finance
    with finance.store.connect() as db:
        original=finance.store.get(cash['data']['originals'][0],db)
        original['data']['content_base64']='YnJva2Vu'
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(original['data']),original['id']))
    assert not check(client,p)['ready']
    before=unchanged(setup[1]); finish(client,p,409); assert unchanged(setup[1])==before


def test_payroll_reopen_invalidates_review_and_refuses_finish(client,setup):
    p=departure(client); batch=wages(client,p); paid_obligation(client,p,'salary')
    reviewed(client,p,{'salary':'200'})
    post(client,pay.BASE+'/'+batch['id']+'/reopen',completion(batch))
    assert not check(client,p)['ready']
    before=unchanged(setup[1]); finish(client,p,409); assert unchanged(setup[1])==before


def test_settlement_checks_are_read_only_across_people_finance_and_workflow(client,setup):
    p=departure(client); reviewed(client,p)
    before=unchanged(setup[1]); assert check(client,p)['ready']; assert unchanged(setup[1])==before
