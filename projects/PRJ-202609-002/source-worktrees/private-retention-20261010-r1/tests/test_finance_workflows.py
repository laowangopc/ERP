"""Native financial facts must prove SOP results; notes cannot simulate money."""
from copy import deepcopy
from tests.test_workflows import template,case,command,post,key
from tests import test_reimbursements as exp
from tests import test_obligations as ob
from tests.test_cashbook import confirmed
from core.store import Missing

BASE='/api/workflows/finance'

def linked(c,code):
    response=c.get(BASE+'/linked-templates');assert response.status_code==200
    return next(x['definition'] for x in response.json() if x['definition']['code']==code)

def begin(c,subject,code='B-03-LINKED'):
    return case(c,template(c,BASE,linked(c,code)),BASE,subject_id=subject['id'])

def fresh(c,row):return c.get(BASE+'/cases/'+row['id']).json()

def act(c,row,name,step=None,status=200):
    body=command(row,action=name,confirmed=True,note='虚构实际台账核对',step=step,
        source_fingerprint=row['business_check']['fingerprint'],
        evidence=[{'description':'逐项核对真实保存的虚构财务事实'}] if name=='complete_step' else [])
    return post(c,BASE+'/cases/'+row['id']+'/action',body,status)

def complete(c,row,step,status=200):return act(c,row,'complete_step',step,status)

def test_finance_workflow_cannot_simulate_approval_or_payment(client):
    subject=exp.submitted(client);row=begin(client,subject)
    row=complete(client,row,'review');complete(client,row,'approve',409)
    subject=exp.approve(client,subject);row=complete(client,fresh(client,row),'approve')
    complete(client,row,'payment',409)
    subject=exp.paid(client,subject,'60');row=fresh(client,row);complete(client,row,'payment',409)
    subject=exp.paid(client,subject,'40');row=complete(client,fresh(client,row),'payment')
    complete(client,row,'archive',409)
    subject=exp.close(client,subject);row=complete(client,fresh(client,row),'archive');row=act(client,row,'close')
    assert row['business_check']['closed_current']
    assert exp.detail(client,subject)['net']=='100.00'
    assert all(v['result']['business']['observational'] for v in row['data']['steps'].values())

def test_finance_workflow_stale_source_and_reopen_without_erasing_money(client):
    subject=exp.approve(client,exp.submitted(client));subject=exp.paid(client,subject);subject=exp.close(client,subject)
    row=begin(client,subject)
    for step in ('review','approve','payment','archive'):row=complete(client,row,step)
    row=act(client,row,'close');subject=exp.act(client,subject,'reopen')
    current=fresh(client,row);assert not current['business_check']['closed_current']
    assert 'archive' in current['business_check']['stale_steps']
    row=act(client,current,'reopen');row=act(client,row,'reopen_step','archive')
    assert exp.detail(client,subject)['net']=='100.00'
    subject=exp.close(client,subject);row=complete(client,fresh(client,row),'archive');assert act(client,row,'close')['business_check']['closed_current']

def test_finance_workflow_changed_approval_invalidates_prior_confirmation(client):
    subject=exp.approve(client,exp.submitted(client));row=begin(client,subject)
    row=complete(client,row,'review');row=complete(client,row,'approve')
    subject=exp.act(client,subject,'return');subject=exp.act(client,subject,'submit',check_fingerprint=exp.detail(client,subject)['fingerprint']);subject=exp.approve(client,subject,'80')
    row=fresh(client,row);assert 'approve' in row['business_check']['stale_steps']
    complete(client,row,'payment',409);row=act(client,row,'reopen_step','approve');row=complete(client,row,'approve')
    assert row['data']['steps']['approve']['history']

def test_finance_workflow_wrong_kind_domain_skip_and_freshness(client):
    expense=exp.submitted(client);obligation=ob.active(client);spec=linked(client,'B-03-LINKED')
    t=template(client,BASE,spec)
    post(client,BASE+'/cases',dict(key=key(),template_id=t['id'],title='测试错绑',synthetic=True,subject_id=obligation['id']),409)
    spec=deepcopy(spec);spec['steps'][0]['optional']=True;post(client,BASE+'/templates',dict(key=key(),definition=spec),422)
    post(client,'/api/workflows/admin/templates',dict(key=key(),definition=linked(client,'B-04-LINKED')),422)
    row=case(client,t,BASE,subject_id=expense['id']);expense=exp.approve(client,expense)
    complete(client,row,'review',409)
    row=complete(client,fresh(client,row),'review');act(client,row,'skip_step','approve',409)

def test_obligation_sop_requires_followup_settlement_and_close(client):
    subject=ob.active(client);row=begin(client,subject,'B-04-LINKED');row=complete(client,row,'review')
    complete(client,row,'follow',409)
    subject=ob.act(client,subject,'followup',contact='测试财务联系人',outcome='实际沟通后的虚构结果')
    row=complete(client,fresh(client,row),'follow');complete(client,row,'settle',409)
    cash=confirmed(client,amount='200');subject=ob.settle(client,subject,cash,'120');subject=ob.settle(client,subject,cash,'80','last')
    row=complete(client,fresh(client,row),'settle');complete(client,row,'archive',409)
    subject=ob.close(client,subject);row=complete(client,fresh(client,row),'archive');assert act(client,row,'close')['business_check']['closed_current']

def test_expense_and_completed_sop_refund_reminders_reopen(client):
    subject=exp.approve(client,exp.submitted(client));cash=confirmed(client,party='测试本人',amount='100');subject=exp.paid(client,subject,cash=cash);subject=exp.close(client,subject)
    row=begin(client,subject)
    for step in ('review','approve','payment','archive'):row=complete(client,row,step)
    row=act(client,row,'close');post(client,'/api/reminders/finance/refresh',{})
    confirmed(client,direction='refund_in',parent_id=cash['id'],party='测试本人',amount='20')
    reminders=post(client,'/api/reminders/finance/refresh',{})
    native=[r for r in reminders if r['data']['source_type']=='reimbursement' and r['data']['case_id']==subject['id']]
    workflow=[r for r in reminders if r['data']['source_type']=='workflow' and r['data']['case_id']==row['id']]
    assert any(r['data']['status']=='open' for r in native)
    assert any(r['data']['status']=='open' for r in workflow)
    assert not fresh(client,row)['business_check']['closed_current']
    tasks=client.get(BASE+'/tasks').json()
    assert any(t['case_id']==row['id'] and t['needs_review'] for t in tasks)


def test_missing_finance_source_keeps_cases_and_reminders_available(client,setup,monkeypatch):
    subject=exp.approve(client,exp.submitted(client));row=begin(client,subject)
    row=complete(client,row,'review')
    engine=setup[1].state.workflows['finance']
    original=engine.business.source
    def missing(binding):
        if binding['id']==subject['id']:raise Missing('source not available')
        return original(binding)
    monkeypatch.setattr(engine.business,'source',missing)
    response=client.get(BASE+'/cases');assert response.status_code==200,response.text
    current=next(r for r in response.json() if r['id']==row['id'])
    assert current['business_check']['problems']
    assert 'review' in current['business_check']['stale_steps']
    assert current['ready_steps']==[]
    post(client,'/api/reminders/finance/refresh',{})
    complete(client,current,'approve',409)
    assert client.get(BASE+'/cases/'+row['id']+'/export').status_code==404


def test_manual_finance_template_cannot_claim_a_linked_business(client):
    subject=exp.submitted(client);spec=linked(client,'B-03-LINKED')
    for step in spec['steps']:step['action']='record'
    t=template(client,BASE,spec)
    post(client,BASE+'/cases',dict(key=key(),template_id=t['id'],title='无真实核对动作',synthetic=True,subject_id=subject['id']),422)


def test_finance_rebind_preserves_observations_and_never_moves_payments(client):
    subject=exp.paid(client,exp.approve(client,exp.submitted(client)))
    other=exp.submitted(client);row=begin(client,subject)
    for step in ('review','approve','payment'):row=complete(client,row,step)
    wrong=ob.active(client)
    body=command(row,subject_id=wrong['id'],reason='测试错类型关联',confirmed=True)
    post(client,BASE+'/cases/'+row['id']+'/binding',body,409)
    assert fresh(client,row)['data']['steps']['payment']['status']=='done'
    body=command(row,subject_id=other['id'],reason='显式更换测试办理对象',confirmed=True)
    row=post(client,BASE+'/cases/'+row['id']+'/binding',body)
    assert row['data']['steps']['payment']['status']=='pending'
    assert row['data']['steps']['payment']['history'][0]['result']['business']['id']==subject['id']
    assert exp.detail(client,subject)['net']=='100.00' and exp.detail(client,other)['net']=='0.00'


def test_finance_completed_export_and_replay_preserve_source_evidence(client):
    subject=exp.close(client,exp.paid(client,exp.approve(client,exp.submitted(client))))
    row=begin(client,subject)
    for step in ('review','approve','payment','archive'):row=complete(client,row,step)
    row=act(client,row,'close');response=client.get(BASE+'/cases/'+row['id']+'/export')
    assert response.status_code==200
    snapshot=response.json()['payload']['business_snapshot']['snapshot']
    assert snapshot['closed_current'] and snapshot['net']=='100.00'
    assert snapshot['originals']
    subject=exp.act(client,subject,'reopen');row=act(client,fresh(client,row),'reopen')
    row=act(client,row,'reopen_step','archive');subject=exp.close(client,subject);row=fresh(client,row)
    body=command(row,action='complete_step',step='archive',confirmed=True,note='虚构核对结果',
        evidence=[{'description':'虚构办结凭据'}],source_fingerprint=row['business_check']['fingerprint'])
    first=post(client,BASE+'/cases/'+row['id']+'/action',body)
    again=post(client,BASE+'/cases/'+row['id']+'/action',body)
    assert first['version']==again['version'] and first['data']==again['data']


def test_reimbursement_reminder_read_snooze_and_cancel_follow_actual_business(client):
    subject=exp.submitted(client,due='2026-09-14')
    def scan():return next(r for r in post(client,'/api/reminders/finance/refresh',{}) if r['data']['source_type']=='reimbursement' and r['data']['case_id']==subject['id'])
    row=scan();assert row['data']['status']=='open'
    endpoint='/api/reminders/finance/'+row['id']+'/action?source=reimbursement'
    row=post(client,endpoint,command(row,action='read'));assert not row['data']['unread']
    row=post(client,endpoint,command(row,action='snooze',until='2026-09-16',note='虚构等待补件'))
    assert row['data']['status']=='snoozed' and exp.detail(client,subject)['reimbursement']['data']['status']=='submitted'
    subject=exp.act(client,subject,'cancel');assert scan()['data']['status']=='closed'


def test_financial_source_original_corruption_rejects_old_checkpoint(client,setup):
    from core.store import encoded
    subject=exp.approve(client,exp.submitted(client));row=begin(client,subject);row=complete(client,row,'review')
    store=setup[1].state.cashbook.store;original=subject['data']['originals'][0]
    with store.connect() as db:
        item=store.get(original,db);item['data']['size']+=1
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(item['data']),original))
    row=fresh(client,row);assert 'review' in row['business_check']['stale_steps']
    complete(client,row,'approve',409)
    assert client.get(BASE+'/cases/'+row['id']+'/export').status_code==200
    assert client.get(BASE+'/cases/'+row['id']+'/export').json()['payload']['business_snapshot']['snapshot']['originals'][0]['error']


def test_finance_checkpoint_failure_rolls_back_and_same_command_retries(client,setup,monkeypatch):
    import pytest
    subject=exp.approve(client,exp.submitted(client));row=begin(client,subject)
    body=command(row,action='complete_step',step='review',note='虚构事务失败验证',confirmed=True,
        source_fingerprint=row['business_check']['fingerprint'],evidence=[{'description':'虚构原件核对'}])
    store=setup[1].state.workflows['finance'].store;original=store.event
    def fail(db,identifier,name,version):
        original(db,identifier,name,version)
        if name=='case.complete_step':raise RuntimeError('fictional finance SOP interruption')
    with monkeypatch.context() as patch:
        patch.setattr(store,'event',fail)
        with pytest.raises(RuntimeError,match='fictional finance SOP'):client.post(BASE+'/cases/'+row['id']+'/action',json=body)
    assert fresh(client,row)['version']==row['version']
    result=post(client,BASE+'/cases/'+row['id']+'/action',body)
    assert result['data']['steps']['review']['status']=='done'
    assert exp.detail(client,subject)['reimbursement']['version']==subject['version']


def test_finance_parallel_scanner_checkpoint_and_native_payment(client,setup):
    from concurrent.futures import ThreadPoolExecutor
    from core.reminders import Reminders
    subject=exp.approve(client,exp.submitted(client));row=begin(client,subject)
    row=complete(client,row,'review');row=complete(client,row,'approve')
    cash=confirmed(client,amount='100',party='测试本人')
    def scan(_):
        for i in range(5):
            Reminders(setup[1].state.workflows['finance']).scan()
            Reminders(setup[1].state.cashbook.reimbursements).scan()
    def pay(_):return exp.paid(client,subject,cash=cash)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures=[pool.submit(scan,0),pool.submit(pay,0),pool.submit(lambda:client.get(BASE+'/cases').status_code)]
        results=[f.result(timeout=30) for f in futures]
    assert results[-1]==200
    assert exp.detail(client,subject)['net']=='100.00'
    assert complete(client,fresh(client,row),'payment')['data']['steps']['payment']['status']=='done'


def test_finance_sop_production_cold_restore(tmp_path):
    from core.mode import data_root
    from tests.test_real_mode import connect
    from deploy.recovery import backup,restore
    root=data_root(tmp_path/'source','production',initialize=True);c,app=connect(root)
    subject=post(c,exp.BASE,dict(key=key(),facts=exp.facts(),synthetic=False));subject=exp.proof(c,subject)
    subject=exp.act(c,subject,'submit',check_fingerprint=exp.detail(c,subject)['fingerprint']);subject=exp.approve(c,subject)
    row=case(c,template(c,BASE,linked(c,'B-03-LINKED')),BASE,subject_id=subject['id'],synthetic=False)
    row=complete(c,row,'review');row=complete(c,row,'approve')
    post(c,'/api/reminders/finance/refresh',{})
    archive=tmp_path/'finance-sop.zip';backup(root,archive);target=tmp_path/'restored';restore(archive,target)
    again,restored=connect(target);assert fresh(again,row)==row
    assert again.get(exp.BASE+'/'+subject['id']+'/originals/'+subject['data']['originals'][0]).content==b'Fictional expense statement and supporting evidence'
    cash=confirmed(again,amount='100',party='测试本人',synthetic=False);subject=exp.paid(again,subject,cash=cash)
    row=complete(again,fresh(again,row),'payment');subject=exp.close(again,subject)
    row=complete(again,fresh(again,row),'archive');assert act(again,row,'close')['business_check']['closed_current']
