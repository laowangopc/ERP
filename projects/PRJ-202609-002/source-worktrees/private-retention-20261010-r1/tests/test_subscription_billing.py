"""Subscription billing observes native obligations; no new money execution."""
from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4
import pytest
from core.store import encoded
from tests.test_renewals import command,post,ready,original
from tests.test_subscription_accounts import subscription
from tests.test_obligations import active as obligation,settle,act,detail as bill_detail,close
from tests.test_cashbook import confirmed
from tests.test_subscription_changes import propose,approve,result

def base(row):return '/api/admin/renewals/'+row['id']+'/billing'
def bill(client,amount='1200',**override):
    return obligation(client,amount=amount,party='测试服务商',
        terms=[dict(key='current',title='本期订阅账单',due='2026-09-30',amount=amount)],**override)
def info(client,row):
    response=client.get(base(row));assert response.status_code==200,response.text
    return response.json()
def selection(row,bills,period_no=None):
    return dict(period_no=period_no or row['data']['period_no'],obligation_ids=[b['id'] for b in bills])
def preview(client,row,bills,period_no=None,status=200):
    return post(client,base(row)+'/preview',selection(row,bills,period_no),status)
def link(client,row,bills,period_no=None):
    values=selection(row,bills,period_no);check=preview(client,row,bills,period_no)
    assert not check['problems'],check
    return post(client,base(row)+'/link',command(row,**values,source_fingerprint=check['source_fingerprint'],
        note='已逐件对照账单原件，确认所选账单属于本订阅这一周期',confirmed=True))
def current(client,row):return next(p for p in info(client,row)['periods'] if p['number']==row['data']['period_no'])
def unlink(client,row,period_no=None):
    period_no=period_no or row['data']['period_no']
    item=next(p for p in info(client,row)['periods'] if p['number']==period_no)
    return post(client,base(row)+'/unlink',command(row,period_no=period_no,binding_id=item['binding']['id'],
        note='解除错误账单关联，保留财务原单及真实收付款',confirmed=True))
def pay(client,b,amount='1200',direction='payment',parent_id=None):
    values=dict(amount=amount,party='测试服务商',direction=direction)
    if parent_id:values['parent_id']=parent_id
    cash=confirmed(client,**values)
    return settle(client,b,cash,amount,term='current'),cash

def test_unlinked_fee_is_never_payment(client):
    row=subscription(client);value=current(client,row)
    assert value['fee']=='1200.00' and value['binding'] is None
    assert value['net_paid'] is None and value['unpaid'] is None
    assert not value['settled_current'] and value['state']=='unlinked'

def test_link_is_read_only_for_finance_and_unpaid_bill_is_not_settled(client,setup):
    row=subscription(client);b=bill(client);cashbook=setup[1].state.cashbook
    before=deepcopy(cashbook.store.export());row=link(client,row,[b])
    value=current(client,row)
    assert value['bill_total']=='1200.00' and value['net_paid']=='0.00' and value['unpaid']=='1200.00'
    assert not value['settled_current'] and value['state']=='unpaid'
    assert cashbook.store.export()==before

def test_live_partial_payment_and_native_close_are_reflected_without_relink(client):
    row=subscription(client);b=bill(client);row=link(client,row,[b])
    b,cash=pay(client,b,'400');value=current(client,row)
    assert (value['paid'],value['refunded'],value['net_paid'],value['unpaid'])==('400.00','0.00','400.00','800.00')
    assert value['state']=='partial' and not value['settled_current']
    b,_=pay(client,b,'800');value=current(client,row)
    assert value['net_paid']=='1200.00' and value['unpaid']=='0.00' and value['state']=='paid_pending_close'
    b=close(client,b);value=current(client,row)
    assert value['settled_current'] and value['state']=='settled'
    assert value['binding']['id']==info(client,row)['history'][0]['binding']['id']

def test_unallocated_refund_reopens_attention_and_assigned_refund_reduces_net(client):
    row=subscription(client);b=bill(client);b,cash=pay(client,b);b=close(client,b);row=link(client,row,[b])
    assert current(client,row)['settled_current']
    refund=confirmed(client,amount='100',party='测试服务商',direction='refund_in',parent_id=cash['id'])
    value=current(client,row);assert value['problems'] and not value['settled_current']
    b=act(client,b,'reopen');b=settle(client,b,refund,'100',term='current')
    value=current(client,row)
    assert (value['paid'],value['refunded'],value['net_paid'],value['unpaid'])==('1200.00','100.00','1100.00','100.00')
    assert not value['settled_current']

def test_two_bills_sum_current_period_but_never_duplicate_cash(client):
    row=subscription(client);a=bill(client,'500');b=bill(client,'700')
    row=link(client,row,[a,b]);a,cash=pay(client,a,'500');b,_=pay(client,b,'700')
    a=close(client,a);b=close(client,b);value=current(client,row)
    assert value['bill_total']=='1200.00' and value['net_paid']=='1200.00' and value['settled_current']

@pytest.mark.parametrize('variant',['wrong-party','receivable','draft','cancelled','wrong-total','employee'])
def test_ineligible_bill_has_problem_and_link_does_not_write(client,variant):
    row=subscription(client)
    if variant=='draft':
        from tests.test_obligations import draft,proof
        b=proof(client,draft(client,amount='1200',party='测试服务商',terms=[dict(key='current',title='本期',due='2026-09-30',amount='1200')]))
    elif variant=='employee':
        from tests.test_flows import active as employee
        person=employee(client)
        b=obligation(client,amount='1200',party=person['data']['name'],employee_id=person['id'],employee_category='salary',
            terms=[dict(key='current',title='本期',due='2026-09-30',amount='1200')])
    else:
        values={}
        if variant=='wrong-party':values['party']='测试错误服务商'
        if variant=='receivable':values['direction']='receivable'
        if variant=='wrong-total':values['amount']='1000'
        b=bill(client,**values) if variant!='wrong-party' else obligation(client,amount='1200',party=values['party'],
            terms=[dict(key='current',title='本期',due='2026-09-30',amount='1200')])
        if variant=='cancelled':b=act(client,b,'cancel')
    check=preview(client,row,[b]);assert check['problems'] and not check['settled_current']
    post(client,base(row)+'/link',command(row,**selection(row,[b]),source_fingerprint=check['source_fingerprint'],note='不能关联错误账单',confirmed=True),409)
    assert client.get('/api/admin/renewals/'+row['id']).json()['record']==row

def test_other_subscription_cannot_claim_same_bill_until_explicit_unlink(client):
    a=subscription(client);b=subscription(client);invoice=bill(client);a=link(client,a,[invoice])
    assert preview(client,b,[invoice])['problems']
    a=unlink(client,a);b=link(client,b,[invoice])
    assert current(client,a)['state']=='unlinked' and current(client,b)['binding']
    history=info(client,a)['history'];assert [v['action'] for v in history]==['linked','unlinked']

def test_changed_bill_facts_invalidate_preview_and_existing_binding(client):
    row=subscription(client);b=bill(client);check=preview(client,row,[b]);facts=deepcopy(b['data']['facts'])
    facts['purpose']='修正了本次账单的用途说明'
    b=act(client,b,'amend',facts=facts,source_fingerprint=bill_detail(client,b)['basis']['fingerprint'])
    post(client,base(row)+'/link',command(row,**selection(row,[b]),source_fingerprint=check['source_fingerprint'],note='过时预览不得保存',confirmed=True),409)
    row=link(client,row,[b]);facts=deepcopy(b['data']['facts']);facts['title']='修正后的账单标题'
    b=act(client,b,'amend',facts=facts,source_fingerprint=bill_detail(client,b)['basis']['fingerprint'])
    value=current(client,row);assert value['state']=='needs_review' and not value['settled_current']
    row=unlink(client,row);row=link(client,row,[b]);assert not current(client,row)['problems']

def test_native_new_payment_does_not_invalidate_bill_selection_preview(client):
    row=subscription(client);b=bill(client);check=preview(client,row,[b]);b,_=pay(client,b,'400')
    row=post(client,base(row)+'/link',command(row,**selection(row,[b]),source_fingerprint=check['source_fingerprint'],note='同一账单正常付款后仍可关联',confirmed=True))
    assert current(client,row)['net_paid']=='400.00'

def test_fee_change_keeps_old_billing_link_and_demands_recheck(client):
    row=subscription(client);b=bill(client);row=link(client,row,[b]);old=current(client,row)['binding']
    row=result(client,approve(client,propose(client,row))[0]);value=current(client,row)
    assert value['fee']=='1600.00' and value['binding']==old
    assert value['state']=='needs_review' and not value['settled_current']

@pytest.mark.parametrize('variant',['duplicate-id','empty','extra-field','bad-period','not-confirmed'])
def test_invalid_selection_and_command_never_write(client,variant):
    row=subscription(client);b=bill(client);values=selection(row,[b])
    if variant=='duplicate-id':values['obligation_ids']*=2
    if variant=='empty':values['obligation_ids']=[]
    if variant=='extra-field':values['path']='C:/private'
    if variant=='bad-period':values['period_no']=0
    if variant=='not-confirmed':
        check=preview(client,row,[b]);post(client,base(row)+'/link',command(row,**values,source_fingerprint=check['source_fingerprint'],note='必须明确核对',confirmed=False),422)
    else:post(client,base(row)+'/preview',values,422)
    assert client.get('/api/admin/renewals/'+row['id']).json()['record']==row

def test_idempotent_retry_and_stale_owner_cannot_replace_link(client):
    row=subscription(client);b=bill(client);check=preview(client,row,[b])
    body=command(row,**selection(row,[b]),source_fingerprint=check['source_fingerprint'],note='明确核对本周期原件',confirmed=True)
    saved=post(client,base(row)+'/link',body);assert post(client,base(row)+'/link',body)==saved
    post(client,base(row)+'/link',{**body,'key':str(uuid4())},409)
    post(client,base(saved)+'/unlink',command(saved,period_no=1,binding_id=str(uuid4()),note='错关联不能解除',confirmed=True),409)

def test_csrf_is_required_for_preview_and_link(client):
    row=subscription(client);b=bill(client);token=client.headers.pop('x-csrf-token')
    post(client,base(row)+'/preview',selection(row,[b]),403)
    client.headers['x-csrf-token']=token
    assert current(client,row)['state']=='unlinked'

def test_finance_identity_mismatch_never_looks_settled(client,setup):
    row=subscription(client);b=bill(client);row=link(client,row,[b]);finance=setup[1].state.cashbook
    with finance.store.connect() as db:db.execute("UPDATE identity SET domain='admin'")
    response=client.get(base(row));assert response.status_code==409,response.text
    assert client.get('/api/admin/renewals/'+row['id']).json()['record']==row

def test_tampered_billing_history_is_not_trusted(client,setup):
    row=link(client,subscription(client),[bill(client)]);store=setup[1].state.domains['people_admin'].admin
    data=deepcopy(row['data']);data['subscription_billing_history'][0]['binding']['obligation_ids']=[str(uuid4())]
    with store.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),row['id']))
    assert client.get(base(row)).status_code==409

def test_download_contains_current_result_and_financial_originals_but_no_auth(client,setup):
    row=subscription(client);b=bill(client);b,_=pay(client,b);b=close(client,b);row=link(client,row,[b])
    before=setup[1].state.cashbook.store.export();response=client.get(base(row)+'/export')
    assert response.status_code==200,response.text
    value=response.json();assert value['schema']=='subscription-billing-export/1'
    assert value['periods'][0]['settled_current'] and value['history']
    assert value['finance']['obligations'][0]['record']['id']==b['id']
    assert value['finance']['cash_entries'][0]['record']['data']['facts']['direction']=='payment'
    assert value['finance']['originals'] and all(v['content_base64'] for v in value['finance']['originals'])
    assert 'Synthetic-Test-2026!' not in response.text and 'csrf' not in response.text.lower()
    assert setup[1].state.cashbook.store.export()==before

def test_only_subscription_has_billing(client):
    row=subscription(client,category='service')
    assert client.get(base(row)).status_code==409

def test_options_only_offer_confirmed_matching_payables(client):
    row=subscription(client);good=bill(client);bill(client,direction='receivable')
    response=client.get(base(row)+'/options');assert response.status_code==200,response.text
    assert [item['id'] for item in response.json()['items']]==[good['id']]

def test_interface_has_owner_bound_preview_and_separate_fee_payment_labels():
    web=Path(__file__).parents[1]/'web'
    source=(web/'subscription_billing.js').read_text(encoding='utf-8')
    page=(web.parent/'frontend/src/pages/SubscriptionBilling.tsx').read_text(encoding='utf-8')
    assert '账单与付款' in page and '本期约定费用' in source and '实际净付款' in source
    assert 'source_fingerprint' in source and 'isConnected' in source
    assert '_billingOwner' in source and 'billing-preview' in source
    assert 'subscription_billing.js' in (web/'index.html').read_text(encoding='utf-8')

def end_period(client,row,stop=False):
    root='/api/admin/renewals/'+row['id'];row,_=ready(client,row)
    row=post(client,root+'/decision',command(row,decision='stop' if stop else 'renew',reason='本人已核对服务商实际安排',confirmed=True))
    row,ref=original(client,row,'独立实际停用结果.txt' if stop else '独立新期限结果.txt')
    values=(dict(stopped_on='2026-09-14') if stop else dict(new_from='2026-10-01',new_until='2027-09-30',fee='1500.00'))
    return post(client,root+('/stopped' if stop else '/renewed'),command(row,**values,evidence_ids=[ref],
        result_reference='TEST-INDEPENDENT-TERM-RESULT',note='服务商实际结果与本期结算分别核对',confirmed=True))

def test_renewal_preserves_old_period_bills_and_new_period_is_not_paid(client):
    row=subscription(client);b=bill(client);b,_=pay(client,b);b=close(client,b);row=link(client,row,[b])
    binding=current(client,row)['binding'];row=end_period(client,row)
    periods=info(client,row)['periods']
    assert len(periods)==2 and periods[0]['binding']==binding and periods[0]['settled_current']
    assert periods[1]['fee']=='1500.00' and periods[1]['state']=='unlinked' and periods[1]['net_paid'] is None
    assert preview(client,row,[b])['problems']

def test_historical_period_can_link_later_without_rewriting_new_period(client):
    row=end_period(client,subscription(client));b=bill(client);row=link(client,row,[b],period_no=1)
    values=info(client,row)['periods'];assert values[0]['state']=='unpaid' and values[1]['state']=='unlinked'
    assert row['data']['fee']=='1500.00' and row['data']['period_no']==2

def test_stopped_subscription_keeps_unpaid_billing_reminder(client):
    row=link(client,subscription(client),[bill(client)]);row=end_period(client,row,stop=True)
    assert current(client,row)['unpaid']=='1200.00'
    from tests.test_renewals import reminders
    values=reminders(client,row)
    assert any(v['data']['status']=='open' and v['data'].get('step')=='subscription_billing_1' for v in values),values

def test_bill_reminder_closes_with_native_settlement_and_reopens_for_refund(client):
    row=subscription(client);b=bill(client);row=link(client,row,[b])
    from tests.test_renewals import reminders
    def item():return next(v for v in reminders(client,row) if v['data'].get('step')=='subscription_billing_1')
    assert item()['data']['status']=='open'
    b,cash=pay(client,b);b=close(client,b);assert item()['data']['status']=='closed'
    confirmed(client,amount='50',party='测试服务商',direction='refund_in',parent_id=cash['id'])
    assert item()['data']['status']=='open'

def test_clearing_history_cannot_hide_committed_billing_link(client,setup):
    row=link(client,subscription(client),[bill(client)]);store=setup[1].state.domains['people_admin'].admin
    data=deepcopy(row['data']);data.pop('subscription_billing_history')
    with store.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),row['id']))
    assert client.get(base(row)).status_code==409

def test_admin_identity_mismatch_is_rejected_before_calculation(client,setup):
    row=subscription(client);store=setup[1].state.domains['people_admin'].admin
    with store.connect() as db:db.execute("UPDATE identity SET domain='legal'")
    assert client.get(base(row)).status_code==409

def test_corrupt_financial_original_never_remains_settled(client,setup):
    row=subscription(client);b=bill(client);b,_=pay(client,b);b=close(client,b);row=link(client,row,[b])
    store=setup[1].state.cashbook.store;ref=b['data']['originals'][0]
    with store.connect() as db:
        original=store.get(ref,db);data=original['data'];data['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),ref))
    value=current(client,row);assert value['problems'] and not value['settled_current']
    assert client.get(base(row)+'/export').status_code==409

def test_initial_zero_fee_is_not_a_payment_completion(client):
    original=subscription(client);values=deepcopy(original['data']['initial'])
    values.update(code='TEST-ZERO-'+str(uuid4())[:8],fee='0.00',key=str(uuid4()),synthetic=True)
    row=post(client,'/api/admin/renewals',values);value=current(client,row)
    assert value['state']=='no_fee_recorded' and value['net_paid'] is None and not value['settled_current']
    assert preview(client,row,[bill(client)])['problems']

def test_changed_initial_fee_without_result_is_not_trusted(client,setup):
    row=subscription(client);store=setup[1].state.domains['people_admin'].admin;data=deepcopy(row['data']);data['fee']='1.00'
    with store.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),row['id']))
    assert client.get(base(row)).status_code==409

def test_fee_reduction_displays_overpayment_without_automatic_refund(client):
    row=subscription(client);b=bill(client);b,_=pay(client,b);b=close(client,b);row=link(client,row,[b])
    row=result(client,approve(client,propose(client,row,fee='1000.00'))[0]);value=current(client,row)
    assert value['overpaid']=='200.00' and value['net_paid']=='1200.00' and value['refunded']=='0.00'
    assert not value['settled_current'] and value['state']=='needs_review'

@pytest.mark.parametrize('limit',[0,4])
def test_export_refuses_too_many_or_too_large_originals_without_omission(client,monkeypatch,limit):
    import core.subscription_billing as module
    row=link(client,subscription(client),[bill(client)])
    monkeypatch.setattr(module,'MAX_EXPORT_ORIGINALS' if limit==0 else 'MAX_EXPORT_BYTES',limit)
    assert client.get(base(row)+'/export').status_code==409

def test_nonexistent_period_is_not_an_empty_success(client):
    row=subscription(client);post(client,base(row)+'/preview',selection(row,[bill(client)],period_no=2),409)

def test_more_originals_do_not_pretend_more_payments(client):
    from tests.test_obligations import proof
    row=subscription(client);b=bill(client);row=link(client,row,[b]);b=proof(client,b)
    value=current(client,row);assert value['net_paid']=='0.00' and value['state']=='unpaid'

def test_finance_snapshot_is_enforced_read_only(client,setup):
    row=subscription(client);service=setup[1].state.domains['people_admin'].renewals.billing
    import sqlite3
    with service.finance_read() as db:
        with pytest.raises(sqlite3.OperationalError):db.execute("UPDATE identity SET domain='admin'")
    assert current(client,row)['state']=='unlinked'
