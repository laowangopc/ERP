"""Actual administrative subscription changes, not a provider/payments API."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from io import BytesIO
import json
from zipfile import ZipFile
from uuid import uuid4
import pytest
from core.store import Store
from tests.test_renewals import command,post,original,ready
from tests.test_subscription_accounts import subscription,access,access_action
from tests.test_flows import active

def path(row,change=None,action=None):
    value=f"/api/admin/renewals/{row['id']}/subscription-changes"
    if change:value+='/'+change
    if action:value+='/'+action
    return value

def propose(client,row,**override):
    values=dict(plan='测试升级套餐',seat_limit=4,fee='1600.00',effective_on='2026-09-14',
        note='按服务商报价提出当期调整',confirmed=True)
    values.update(override)
    return post(client,path(row),command(row,**values))

def approve(client,row):
    row,ref=original(client,row,'套餐变更报价-'+str(uuid4())+'.txt')
    change=row['data']['pending_subscription_change']['id']
    return post(client,path(row,change,'approve'),command(row,evidence_ids=[ref],
        approval_reference='TEST-OWNER-APPROVAL',note='本人已对照报价核准变更',confirmed=True)),ref

def result(client,row,**override):
    row,ref=original(client,row,'套餐实际结果-'+str(uuid4())+'.txt')
    change=row['data']['pending_subscription_change']['id']
    values=dict(evidence_ids=[ref],result_reference='TEST-PROVIDER-RESULT',
        effective_on='2026-09-14',note='已独立核对服务商实际生效结果',confirmed=True)
    values.update(override)
    return post(client,path(row,change,'result'),command(row,**values))

def test_plan_approval_does_not_change_terms_and_actual_result_does(client):
    row=subscription(client);before=deepcopy(row['data'])
    row=propose(client,row)
    change=row['data']['pending_subscription_change']
    assert change['status']=='proposed'
    assert all(row['data'][key]==before[key] for key in ('plan','seat_limit','fee','period_no','valid_from','valid_until','accounts','periods'))
    row,quote=approve(client,row)
    assert row['data']['pending_subscription_change']['status']=='approved'
    assert row['data']['fee']==before['fee']
    row=result(client,row)
    assert row['data']['pending_subscription_change'] is None
    assert (row['data']['plan'],row['data']['seat_limit'],row['data']['fee'])==('测试升级套餐',4,'1600.00')
    change=row['data']['subscription_changes'][0]
    assert change['status']=='applied' and change['before']['fee']=='1200.00'
    assert change['result']['evidence_ids']!=[quote]
    assert all(row['data'][key]==before[key] for key in ('period_no','valid_from','valid_until','accounts','periods','initial'))

def test_pending_proposal_survives_cancel_and_does_not_change_account_history(client):
    person=active(client);row=subscription(client)
    row=access(client,row,person);row=access_action(client,row,row['data']['accounts'][0]['id'],'activate')
    accounts=deepcopy(row['data']['accounts'])
    row=propose(client,row)
    identifier=row['data']['pending_subscription_change']['id']
    row=post(client,path(row,identifier,'withdraw'),command(row,note='撤回尚未实际生效变更',confirmed=True))
    assert row['data']['pending_subscription_change'] is None
    assert row['data']['subscription_changes'][0]['status']=='withdrawn'
    assert row['data']['accounts']==accounts and row['data']['seat_limit']==2
    row=propose(client,row,plan='另一个新套餐')
    assert row['data']['pending_subscription_change']['id']!=identifier

@pytest.mark.parametrize('phase',['proposed','approved'])
def test_withdraw_is_audited_before_result(client,phase):
    row=propose(client,subscription(client))
    if phase=='approved':row,_=approve(client,row)
    identifier=row['data']['pending_subscription_change']['id']
    row=post(client,path(row,identifier,'withdraw'),command(row,note='服务商未按约变更，保留原套餐',confirmed=True))
    assert row['data']['fee']=='1200.00'
    assert row['data']['subscription_changes'][-1]['withdrawal']['actor']=='admin'
    assert row['data']['pending_subscription_change'] is None

def test_applied_change_cannot_be_withdrawn_but_new_compensating_change_is_allowed(client):
    row=result(client,approve(client,propose(client,subscription(client)))[0])
    identifier=row['data']['subscription_changes'][-1]['id']
    post(client,path(row,identifier,'withdraw'),command(row,note='不能抹去已生效事实',confirmed=True),409)
    row=propose(client,row,plan='测试双人套餐',seat_limit=2,fee='1200.00')
    assert row['data']['pending_subscription_change']['before']['fee']=='1600.00'
    assert len(row['data']['subscription_changes'])==1

@pytest.mark.parametrize('field,value',[('seat_limit',0),('seat_limit',1001),('fee','-1.00'),
    ('fee','1.001'),('fee','NaN'),('plan',''),('confirmed',False),('unknown','bad')])
def test_invalid_proposal_payload_does_not_write(client,field,value):
    row=subscription(client)
    body=command(row,plan='新套餐',seat_limit=4,fee='1600.00',effective_on='2026-09-14',
                 note='核对后的变更提案',confirmed=True)
    body[field]=value
    post(client,path(row),body,422)
    assert client.get(f"/api/admin/renewals/{row['id']}").json()['record']==row

@pytest.mark.parametrize('variant',['non-subscription','future-term','expired-term','pending-renewal','duplicate','unchanged'])
def test_business_ineligible_change_is_rejected_without_write(client,variant):
    row=subscription(client,category='service' if variant=='non-subscription' else 'subscription',
        valid_from='2026-09-20' if variant=='future-term' else '2025-10-01',
        valid_until='2026-09-01' if variant=='expired-term' else '2026-09-30')
    if variant=='pending-renewal':row=post(client,f"/api/admin/renewals/{row['id']}/start",command(row,note='已开始续期核对',confirmed=True))
    if variant=='duplicate':row=propose(client,row)
    body=command(row,plan='测试双人套餐' if variant=='unchanged' else '新套餐',seat_limit=2 if variant=='unchanged' else 4,
        fee='1200.00' if variant=='unchanged' else '1600.00',effective_on='2026-09-14',note='核对变更',confirmed=True)
    post(client,path(row),body,409)
    assert client.get(f"/api/admin/renewals/{row['id']}").json()['record']==row

def test_pending_change_blocks_new_renewal_but_not_account_disable(client):
    person=active(client);row=subscription(client)
    row=access(client,row,person);identifier=row['data']['accounts'][0]['id']
    row=access_action(client,row,identifier,'activate')
    row=propose(client,row)
    post(client,f"/api/admin/renewals/{row['id']}/start",command(row,note='不能与套餐变更同时续期',confirmed=True),409)
    row=access_action(client,row,identifier,'disable')
    assert row['data']['accounts'][0]['status']=='disabled'
    assert row['data']['pending_subscription_change']['status']=='proposed'

def test_new_lower_seat_limit_rechecks_current_pending_and_active_accounts(client):
    row=subscription(client);person=active(client)
    row=propose(client,row,seat_limit=1)
    row,_=approve(client,row)
    row=access(client,row,person,label='测试账号一')
    row=access(client,row,person,label='测试账号二')
    row,ref=original(client,row,'套餐已变更但账号超限.txt')
    identifier=row['data']['pending_subscription_change']['id']
    body=command(row,evidence_ids=[ref],result_reference='TEST-RESULT',effective_on='2026-09-14',note='当前账号数量超过目标席位',confirmed=True)
    post(client,path(row,identifier,'result'),body,409)
    assert client.get(f"/api/admin/renewals/{row['id']}").json()['record']==row
    row=access_action(client,row,row['data']['accounts'][-1]['id'],'cancel')
    row=post(client,path(row,identifier,'result'),{**body,'key':str(uuid4()),'version':row['version']})
    assert row['data']['seat_limit']==1 and row['data']['accounts'][0]['status']=='requested'

def test_same_command_retry_is_idempotent_and_old_page_cannot_replace_pending(client):
    row=subscription(client)
    body=command(row,plan='新套餐',seat_limit=4,fee='1600.00',effective_on='2026-09-14',note='提出变更',confirmed=True)
    changed=post(client,path(row),body)
    assert post(client,path(row),body)==changed
    post(client,path(row),{**body,'key':str(uuid4()),'plan':'旧页面覆盖'},409)
    assert client.get(f"/api/admin/renewals/{row['id']}").json()['record']==changed

@pytest.mark.parametrize('kind',['preapproval','same-quote-content','foreign-original','stale-change'])
def test_result_requires_current_change_and_new_independent_evidence(client,kind):
    row=propose(client,subscription(client))
    row,early=original(client,row,'过早的服务商结果.txt')
    row,quote=approve(client,row)
    identifier=row['data']['pending_subscription_change']['id']
    if kind=='preapproval':ref=early
    elif kind=='same-quote-content':
        name=next(value['filename'] for value in client.get(f"/api/admin/renewals/{row['id']}").json()['originals'] if value['id']==quote)
        row,ref=original(client,row,name)
    elif kind=='foreign-original':
        other=propose(client,subscription(client))
        other,ref=original(client,other,'其他订阅的结果.txt')
    else:
        row,ref=original(client,row,'独立实际结果.txt')
        identifier=str(uuid4())
    post(client,path(row,identifier,'result'),command(row,evidence_ids=[ref],result_reference='TEST-RESULT',
        effective_on='2026-09-14',note='不得以旧资料代替当次结果',confirmed=True),404 if kind=='foreign-original' else 409)
    assert client.get(f"/api/admin/renewals/{row['id']}").json()['record']==row

def test_result_before_approval_is_rejected(client):
    row=propose(client,subscription(client));row,ref=original(client,row,'尚未批准的实际结果.txt')
    identifier=row['data']['pending_subscription_change']['id']
    post(client,path(row,identifier,'result'),command(row,evidence_ids=[ref],result_reference='TEST-RESULT',
        effective_on='2026-09-14',note='尚未核准不得登记生效',confirmed=True),409)

def test_changed_original_bytes_block_approval_and_result(client,setup):
    _,app,_=setup;service=app.state.domains['people_admin']
    row=propose(client,subscription(client));row,ref=original(client,row,'后续损坏的报价.txt')
    identifier=row['data']['pending_subscription_change']['id']
    with service.admin.connect() as db:
        raw=service.admin.get(ref,db);data=raw['data'];data['sha256']='0'*64
        from core.store import encoded
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),ref))
    post(client,path(row,identifier,'approve'),command(row,evidence_ids=[ref],
        approval_reference='TEST-APPROVAL',note='原件已坏不能核准',confirmed=True),409)

def test_read_only_export_preserves_original_before_after_evidence_and_rejected_other_domain(client,setup):
    _,_,root=setup
    row=result(client,approve(client,propose(client,subscription(client)))[0])
    before=client.get('/api/admin/export').json()
    exported=client.get(path(row)+'/export')
    assert exported.status_code==200,exported.text
    value=exported.json()
    assert value['record']==row and value['current_terms']['fee']=='1600.00'
    assert len(value['changes'])==1 and len(value['originals'])==2
    assert value['read_only'] is True and value['source_authenticity_verified'] is False
    assert client.get('/api/admin/export').json()==before
    restored=Store(root/'subscription-change-unit-restore','admin')
    restored.restore_empty(before)
    assert restored.get(row['id'])==row
    assert client.get('/api/people/renewals/'+row['id']+'/subscription-changes').status_code==404

def test_change_is_followed_up_until_actual_result_then_closes_attention(client):
    row=propose(client,subscription(client));identifier=row['id']
    checks=lambda:[value for value in client.get('/api/admin/checks').json() if value['id']==identifier]
    assert any('变更' in value['message'] for value in checks())
    row,_=approve(client,row)
    assert any('实际' in value['message'] and '变更' in value['message'] for value in checks())
    row=result(client,row)
    assert not any('变更' in value['message'] for value in checks())

def test_result_effective_date_is_bound_to_proposal_and_not_in_future(client):
    row=propose(client,subscription(client));row,_=approve(client,row)
    row,ref=original(client,row,'生效日期不符结果.txt');identifier=row['data']['pending_subscription_change']['id']
    for day in ('2026-09-13','2026-09-15'):
        post(client,path(row,identifier,'result'),command(row,evidence_ids=[ref],result_reference='TEST-RESULT',
            effective_on=day,note='不得偏离已核准日期',confirmed=True),409)
    assert client.get(f"/api/admin/renewals/{row['id']}").json()['record']==row

def test_result_command_retry_does_not_duplicate_terms_history(client):
    row=propose(client,subscription(client));row,_=approve(client,row)
    row,ref=original(client,row,'只登记一次的实际结果.txt')
    identifier=row['data']['pending_subscription_change']['id']
    body=command(row,evidence_ids=[ref],result_reference='TEST-ONE-RESULT',effective_on='2026-09-14',
        note='重复网络请求仍只保存一次',confirmed=True)
    saved=post(client,path(row,identifier,'result'),body)
    assert post(client,path(row,identifier,'result'),body)==saved
    assert len(saved['data']['subscription_changes'])==1
    assert saved['data']['subscription_changes'][0]['result']['payment_or_refund_executed'] is False

def test_same_recorded_timestamp_does_not_replace_committed_stage_order(client,monkeypatch):
    import people_domain.subscription_changes as module
    actual=module.stamp
    def fixed(*args,**kwargs):
        return {**actual(*args,**kwargs),'at':'2026-09-14T01:00:00+00:00'}
    monkeypatch.setattr(module,'stamp',fixed)
    row=result(client,approve(client,propose(client,subscription(client)))[0])
    assert row['data']['fee']=='1600.00'
    assert row['data']['subscription_changes'][0]['approval']['at']==row['data']['subscription_changes'][0]['result']['at']

@pytest.mark.parametrize('target',['pending','current'])
def test_tampered_pending_or_current_terms_do_not_gain_new_approval(client,setup,target):
    from core.store import encoded
    service=setup[1].state.domains['people_admin']
    row=propose(client,subscription(client))
    row,ref=original(client,row,'不可篡改核准报价.txt')
    identifier=row['data']['pending_subscription_change']['id']
    with service.admin.connect() as db:
        changed=deepcopy(row['data'])
        if target=='pending':changed['pending_subscription_change']['proposed']['fee']='0.00'
        else:changed['seat_limit']=99
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(changed),row['id']))
    post(client,path(row,identifier,'approve'),command(row,evidence_ids=[ref],approval_reference='TEST-APPROVAL',
        note='不能以篡改状态取得新核准',confirmed=True),409)

def test_removed_quote_bytes_after_approval_block_actual_result(client,setup):
    from core.store import encoded
    service=setup[1].state.domains['people_admin']
    row=propose(client,subscription(client));row,ref=approve(client,row)
    row,result_ref=original(client,row,'依赖已坏报价的实际结果.txt')
    identifier=row['data']['pending_subscription_change']['id']
    with service.admin.connect() as db:
        value=service.admin.get(ref,db)['data'];value['sha256']='f'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(value),ref))
    post(client,path(row,identifier,'result'),command(row,evidence_ids=[result_ref],result_reference='TEST-BAD-QUOTE',
        effective_on='2026-09-14',note='原核准依据不完整不得生效',confirmed=True),409)
    assert service.admin.get(row['id'])==row

def test_new_change_does_not_rewrite_prior_renewal_receipts_or_break_its_verified_archive(client,setup,tmp_path):
    from tests.test_renewal_linked_workflow import close_native,completed,reload,BASE
    from tests.test_renewal_workflow_archive import verify_bytes
    service=setup[1].state.domains['people_admin']
    native=close_native(client,subscription(client))
    native,flow=completed(client,native=native)
    receipts=deepcopy(flow['data']['steps'])
    service.today=service.renewals.today=lambda:date(2026,10,14)
    changed=propose(client,native,effective_on='2026-10-14')
    changed,_=approve(client,changed)
    changed=result(client,changed,effective_on='2026-10-14')
    current=reload(client,flow)
    assert current['business_check']['closed_current'] is True
    assert current['data']['steps']==receipts
    assert changed['data']['fee']=='1600.00' and native['data']['fee']=='1300.00'
    assert changed['data']['periods'][0]==native['data']['periods'][0]
    package=client.get(BASE+'/cases/'+flow['id']+'/archive')
    assert package.status_code==200,package.text
    assert verify_bytes(package.content,tmp_path)['result']=='PASS'
    native=close_native(client,changed,later=True)
    assert reload(client,flow)['business_check']['closed_current'] is True

def test_tampered_applied_period_does_not_keep_previous_renewal_closed(client,setup):
    from core.store import encoded
    from tests.test_renewal_linked_workflow import close_native,completed,reload,BASE
    service=setup[1].state.domains['people_admin']
    native,flow=completed(client,native=close_native(client,subscription(client)))
    service.today=service.renewals.today=lambda:date(2026,10,14)
    changed=propose(client,native,effective_on='2026-10-14')
    changed,_=approve(client,changed)
    changed=result(client,changed,effective_on='2026-10-14')
    with service.admin.connect() as db:
        data=deepcopy(changed['data']);data['fee']='9999.00'
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),changed['id']))
    assert reload(client,flow)['business_check']['closed_current'] is False
    assert client.get(BASE+'/cases/'+flow['id']+'/archive').status_code==409

def test_pending_change_has_persistent_reminder_and_actual_result_closes_only_that_change(client):
    from tests.test_renewals import reminders
    row=propose(client,subscription(client))
    step='subscription_change_'+row['data']['pending_subscription_change']['id']
    pending=next(item for item in reminders(client,row) if item['data']['step']==step)
    assert pending['data']['status']=='open'
    row,_=approve(client,row)
    assert next(item for item in reminders(client,row) if item['data']['step']==step)['data']['status']=='open'
    row=result(client,row)
    assert next(item for item in reminders(client,row) if item['data']['step']==step)['data']['status']=='closed'

def test_proposal_requires_current_login_and_csrf_without_data_mutation(client):
    row=subscription(client);csrf=client.headers.pop('x-csrf-token')
    body=command(row,plan='测试新套餐',seat_limit=4,fee='1600',effective_on='2026-09-14',note='缺少页面确认',confirmed=True)
    response=client.post(path(row),json=body)
    assert response.status_code==403
    client.headers['x-csrf-token']=csrf
    assert client.get(f"/api/admin/renewals/{row['id']}").json()['record']==row

def test_subscription_change_ui_has_current_proposed_actual_and_explicit_form_owner():
    from pathlib import Path
    text=(Path(__file__).parents[1]/'web/renewals.js').read_text(encoding='utf-8')
    assert 'subscriptionChangesSection' in text and '变更前约定' in text and '拟变更约定' in text
    assert '登记实际变更结果' in text and '不会修改套餐' in text
    assert '_subscriptionOwner' in text and 'owner.version' in text
    assert 'form._subscriptionOwner&&!form.isConnected' in text
    assert 'originals_before' in text and 'subscription-export' in text
