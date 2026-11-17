"""Reimbursement journeys using fictional records and actual native receipt services."""
from copy import deepcopy
from urllib.parse import quote
import pytest
from tests.test_flows import key,cmd,post
from tests.test_cashbook import confirmed,action as cash_action,allocate,CASH
from tests.test_purchase_references import receipt_fixture,link,options
from tests.test_purchases import ordered
from tests.test_obligations import active as payable,settle as settle_payable
from tests.test_real_mode import real

BASE='/api/finance-operations/reimbursements'


def facts(**kw):
    value=dict(code='EXP-'+key(),title='测试出差费用报销',claimant_kind='self',claimant='测试本人',employee_id=None,
        submitted_on='2026-09-14',due='2026-09-20',purpose='虚构客户走访',currency='CNY',
        lines=[dict(key='travel',category='交通',expense_on='2026-09-14',merchant='测试交通公司',description='测试车程费用',
                    amount='100',receipt_id=None,exception_reason='虚构无发票费用，已附其他原始凭据')])
    value.update(kw);return value


def draft(c,**kw):return post(c,BASE,dict(key=key(),facts=facts(**kw),synthetic=True))


def proof(c,r):
    response=c.post(BASE+'/'+r['id']+'/originals',content=b'Fictional expense statement and supporting evidence',headers={
        'content-type':'application/octet-stream','x-command-key':key(),'x-record-version':str(r['version']),
        'x-file-name':quote('测试报销依据.txt'),'x-change-reason':quote('虚构费用及报销用途依据')})
    assert response.status_code==200,response.text;return response.json()


def detail(c,r):
    response=c.get(BASE+'/'+r['id']);assert response.status_code==200,response.text;return response.json()


def act(c,r,name,status=200,**kw):
    return post(c,BASE+'/'+r['id']+'/'+name,cmd(r,occurred_on='2026-09-14',note='虚构费用及办理依据已核对',
        evidence_ids=r['data']['originals'],confirmed=True,**kw),status)


def submitted(c,**kw):
    r=proof(c,draft(c,**kw));return act(c,r,'submit',check_fingerprint=detail(c,r)['fingerprint'])


def approve(c,r,amount='100',status=200):
    return act(c,r,'approve',status,check_fingerprint=detail(c,r)['fingerprint'],
        amounts=[dict(key=t['key'],amount=amount,reason='虚构逐项核准依据') for t in r['data']['facts']['lines']])


def paid(c,r,amount='100',cash=None,status=200):
    cash=cash or confirmed(c,amount=amount,party='测试本人')
    return act(c,r,'settle',status,entry_id=cash['id'],entry_version=cash['version'],amount=amount)


def close(c,r,status=200):return act(c,r,'close',status,check_fingerprint=detail(c,r)['fingerprint'])


def test_reimbursement_approval_partial_payment_refund_and_close(client):
    r=submitted(client);paid(client,r,status=409);r=approve(client,r)
    cash=confirmed(client,amount='60',party='测试本人');r=paid(client,r,'60',cash)
    assert detail(client,r)['remaining']=='40.00';close(client,r,409)
    refund=confirmed(client,direction='refund_in',parent_id=cash['id'],amount='10',party='测试本人')
    r=paid(client,r,'10',refund);assert detail(client,r)['remaining']=='50.00'
    r=paid(client,r,'50');r=close(client,r);assert detail(client,r)['closed_current']
    act(client,r,'return',409);r=act(client,r,'reopen');assert r['data']['status']=='approved'
    act(client,r,'cancel',409)


def test_reimbursement_return_edit_reapproval_keeps_history(client):
    r=approve(client,submitted(client),'80');r=act(client,r,'return')
    f=deepcopy(r['data']['facts']);f['lines'][0]['amount']='60'
    r=act(client,r,'edit',facts=f);assert r['data']['approval'] is None
    r=act(client,r,'submit',check_fingerprint=detail(client,r)['fingerprint']);r=approve(client,r,'60')
    assert detail(client,r)['approved']=='60.00' and len(r['data']['approval_history'])==1
    assert any(h.get('before_facts',{}).get('lines',[{}])[0].get('amount')=='100.00' for h in r['data']['history'])
    act(client,r,'edit',409,facts=f)


def test_reimbursement_reduction_after_payment_requires_refund(client):
    r=approve(client,submitted(client));cash=confirmed(client,amount='100',party='测试本人');r=paid(client,r,cash=cash)
    r=act(client,r,'return');f=deepcopy(r['data']['facts']);f['lines'][0]['amount']='80';r=act(client,r,'edit',facts=f)
    r=act(client,r,'submit',check_fingerprint=detail(client,r)['fingerprint']);r=approve(client,r,'80')
    assert detail(client,r)['remaining']=='-20.00';close(client,r,409)
    refund=confirmed(client,direction='refund_in',parent_id=cash['id'],amount='20',party='测试本人')
    r=paid(client,r,'20',refund);assert detail(client,close(client,r))['closed_current']


def test_receipt_shared_limit_between_claims_and_purchases_both_directions(client,setup):
    _,identifier,_,_=receipt_fixture(setup[2]);line=facts()['lines'][0];line.update(receipt_id=identifier,exception_reason='',amount='150',merchant='测试供应商甲')
    r=draft(client,lines=[line]);p=ordered(client);source=options(client,p,'receipt')['items'][0]
    link(client,p,source,'51',409);p=link(client,p,source,'50')
    assert options(client,p,'receipt')['items'][0]['unallocated']=='0.00'
    line['amount']='1';post(client,BASE,dict(key=key(),facts=facts(lines=[line]),synthetic=True),409)
    r=proof(client,r);act(client,r,'cancel');other=draft(client,lines=[{**line,'amount':'150'}])
    assert detail(client,other)['requested']=='150.00'


def test_reimbursement_native_receipt_reedit_invalidates_approval(client,setup):
    engine,identifier,fields,path=receipt_fixture(setup[2]);line=facts()['lines'][0];line.update(receipt_id=identifier,exception_reason='',merchant='测试供应商甲')
    r=approve(client,submitted(client,lines=[line]));cash=confirmed(client,party='测试本人',amount='100')
    from sqlalchemy.orm import Session
    from finance_receipts.persistence.uow import begin_immediate
    from finance_receipts.review.service import append_review_edit
    with Session(engine) as session:
        begin_immediate(session);append_review_edit(session,identifier,2,fields,'testadmin');session.commit()
    assert detail(client,r)['problems'];paid(client,r,cash=cash,status=409)
    assert client.get(BASE+'/receipt-options').json()['items']==[]


def test_reimbursement_money_shared_with_purchase_and_obligation(client):
    r=approve(client,submitted(client));cash=confirmed(client,party='测试本人',amount='150');r=paid(client,r,cash=cash)
    other=payable(client,party='测试本人');settle_payable(client,other,cash,'51',status=409)
    p=ordered(client);allocate(client,cash,p,'51',409,party_exception='虚构代付关系')
    allocate(client,cash,p,'50',party_exception='虚构代付关系')
    cash=client.get(CASH+'/'+cash['id']).json()['entry'];cash_action(client,cash,'void',409)
    r2=approve(client,submitted(client));paid(client,r2,'1',cash,status=409)


def test_reimbursement_closed_refund_requires_reopen(client):
    r=approve(client,submitted(client));cash=confirmed(client,amount='100',party='测试本人');r=close(client,paid(client,r,cash=cash))
    refund=confirmed(client,direction='refund_in',parent_id=cash['id'],amount='10',party='测试本人')
    assert not detail(client,r)['closed_current'];paid(client,r,'10',refund,status=409)
    r=act(client,r,'reopen');r=paid(client,r,'10',refund);r=paid(client,r,'10');assert detail(client,close(client,r))['closed_current']


def test_reimbursement_original_ownership_invalid_dates_and_cents(client):
    r=draft(client);act(client,r,'submit',422,check_fingerprint=detail(client,r)['fingerprint'])
    r=proof(client,r);other=proof(client,draft(client));payload=cmd(r,occurred_on='2026-09-14',note='虚构核对',evidence_ids=other['data']['originals'],confirmed=True,check_fingerprint=detail(client,r)['fingerprint'])
    post(client,BASE+'/'+r['id']+'/submit',payload,404)
    f=facts();f['lines'][0]['amount']='0.001';post(client,BASE,dict(key=key(),facts=f,synthetic=True),422)
    f=facts();f['lines'][0]['expense_on']='2026-09-15';post(client,BASE,dict(key=key(),facts=f,synthetic=True),422)


def test_reimbursement_idempotency_stale_version_and_approval_limits(client):
    r=submitted(client);body=cmd(r,occurred_on='2026-09-14',note='虚构核准依据',evidence_ids=r['data']['originals'],confirmed=True,
        check_fingerprint=detail(client,r)['fingerprint'],amounts=[dict(key='travel',amount='101',reason='虚构核准')])
    post(client,BASE+'/'+r['id']+'/approve',body,409);body['amounts'][0]['amount']='100'
    first=post(client,BASE+'/'+r['id']+'/approve',body);assert post(client,BASE+'/'+r['id']+'/approve',body)==first
    body['key']=key();post(client,BASE+'/'+r['id']+'/approve',body,409)


def test_return_preserves_approved_reservation_until_explicit_edit(client,setup):
    _,identifier,_,_=receipt_fixture(setup[2],total=10000)
    line=facts()['lines'][0];line.update(receipt_id=identifier,exception_reason='',merchant='测试供应商甲')
    r=approve(client,submitted(client,lines=[line]),'80')
    other=draft(client,lines=[{**line,'amount':'20'}])
    r=act(client,r,'return')
    assert detail(client,other)['problems']==[]
    act(client,r,'submit',409,check_fingerprint=detail(client,r)['fingerprint'])
    f=deepcopy(r['data']['facts']);f['lines'][0]['amount']='60';r=act(client,r,'edit',facts=f)
    r=act(client,r,'submit',check_fingerprint=detail(client,r)['fingerprint']);r=approve(client,r,'60')
    assert detail(client,r)['approved']=='60.00'


def test_reimbursement_archive_contains_checked_originals(client):
    import io,json,zipfile,hashlib
    r=approve(client,submitted(client));assert client.get(BASE+'/'+r['id']+'/archive').status_code==409
    r=close(client,paid(client,r));response=client.get(BASE+'/'+r['id']+'/archive');assert response.status_code==200,response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as package:
        manifest=json.loads(package.read('manifest.json'))
        assert json.loads(package.read('claim.json'))['reimbursement']['id']==r['id']
        for name,item in manifest['files'].items():
            raw=package.read(name);assert hashlib.sha256(raw).hexdigest()==item['sha256'] and len(raw)==item['size']
        assert len([n for n in package.namelist() if n.startswith('originals/')])==2


def test_reimbursement_employee_and_wrong_kind(client):
    from tests.test_flows import employee
    person=employee(client)
    r=draft(client,claimant_kind='employee',claimant=person['data']['name'],employee_id=person['id'])
    assert detail(client,r)['problems']==[]
    f=facts(claimant_kind='employee',claimant='测试不同姓名',employee_id=person['id']);post(client,BASE,dict(key=key(),facts=f,synthetic=True),409)
    assert client.get(BASE+'/'+r['id']+'/employee-options').status_code==404


def test_reimbursement_refund_parent_release_ownership_and_search(client):
    r=approve(client,submitted(client));cash=confirmed(client,party='测试本人',amount='100');r=paid(client,r,cash=cash)
    unrelated=confirmed(client,party='测试本人',amount='100');refund_wrong=confirmed(client,direction='refund_in',parent_id=unrelated['id'],party='测试本人',amount='20')
    paid(client,r,'20',refund_wrong,status=409)
    refund=confirmed(client,direction='refund_in',parent_id=cash['id'],party='测试本人',amount='20');r=paid(client,r,'20',refund)
    allocations=detail(client,r)['settlements'];original=next(a for a in allocations if a['data']['direction']=='payment')
    act(client,r,'release',409,allocation_id=original['id'])
    other=approve(client,submitted(client));act(client,other,'release',409,allocation_id=original['id'])
    returned=next(a for a in allocations if a['data']['direction']=='refund_in');r=act(client,r,'release',allocation_id=returned['id']);r=act(client,r,'release',allocation_id=original['id'])
    assert detail(client,r)['net']=='0.00'
    assert client.get(BASE+'/'+r['id']+'/candidates',params={'query':'不存在流水'}).json()==[]
    assert client.get(BASE+'/'+r['id']+'/candidates',params={'query':'x'*161}).status_code==422


def test_reimbursement_simultaneous_claims_cannot_double_spend_cash(client):
    from concurrent.futures import ThreadPoolExecutor
    a,b=approve(client,submitted(client)),approve(client,submitted(client));cash=confirmed(client,party='测试本人',amount='100')
    def payload(r):return cmd(r,occurred_on='2026-09-14',note='测试同时核对付款',evidence_ids=r['data']['originals'],confirmed=True,entry_id=cash['id'],entry_version=cash['version'],amount='100')
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses=list(pool.map(lambda r:client.post(BASE+'/'+r['id']+'/settle',json=payload(r)),[a,b]))
    assert sorted(r.status_code for r in responses)==[200,409]
    assert sorted(detail(client,r)['net'] for r in [a,b])==['0.00','100.00']


def test_reimbursement_login_csrf_and_explicit_confirmation(setup,client):
    r=proof(client,draft(client));token=client.headers.pop('x-csrf-token')
    body=cmd(r,occurred_on='2026-09-14',note='测试权限',evidence_ids=r['data']['originals'],confirmed=True,check_fingerprint=detail(client,r)['fingerprint'])
    assert client.post(BASE+'/'+r['id']+'/submit',json=body).status_code==403
    client.headers['x-csrf-token']=token;body['confirmed']=False;post(client,BASE+'/'+r['id']+'/submit',body,422)
    client.cookies.clear();assert client.get(BASE).status_code==401;assert client.get(BASE+'/'+r['id']+'/archive').status_code==401


def test_reimbursement_production_cold_restore(real,tmp_path):
    from deploy.recovery import backup,restore
    from tests.test_real_mode import connect
    c,app,root=real;r=post(c,BASE,dict(key=key(),facts=facts(claimant='虚构报销人'),synthetic=False));r=proof(c,r)
    r=act(c,r,'submit',check_fingerprint=detail(c,r)['fingerprint']);r=approve(c,r)
    cash=confirmed(c,party='虚构报销人',amount='60',synthetic=False);r=paid(c,r,'60',cash)
    archive=tmp_path/'claim.zip';backup(root,archive);target=tmp_path/'restored';restore(archive,target);again,_=connect(target)
    assert detail(again,r)['remaining']=='40.00'
    assert again.get(BASE+'/'+r['id']+'/originals/'+r['data']['originals'][0]).content==b'Fictional expense statement and supporting evidence'
    cash=confirmed(again,party='虚构报销人',amount='40',synthetic=False);r=paid(again,r,'40',cash);assert detail(again,close(again,r))['closed_current']


def test_reimbursement_native_invoice_alias_cannot_duplicate(client,setup):
    engine,identifier,fields,_=receipt_fixture(setup[2],total=10000);other_engine,alias,other_fields,_=receipt_fixture(setup[2],total=10000)
    from sqlalchemy.orm import Session
    from finance_receipts.persistence.uow import begin_immediate
    from finance_receipts.review.service import append_review_edit,confirm_receipt
    other_fields=other_fields.model_copy(update={'invoice_number':fields.invoice_number})
    with Session(other_engine) as session:
        begin_immediate(session);append_review_edit(session,alias,2,other_fields,'testadmin');session.commit()
    with Session(other_engine) as session:
        begin_immediate(session);confirm_receipt(session,alias,3,other_fields,'testadmin');session.commit()
    line=facts()['lines'][0];line.update(receipt_id=identifier,exception_reason='',merchant='测试供应商甲')
    draft(client,lines=[line]);line['receipt_id']=alias
    post(client,BASE,dict(key=key(),facts=facts(lines=[line]),synthetic=True),409)


def test_reimbursement_settlement_failure_rolls_back_money_and_command(client,setup,monkeypatch):
    r=approve(client,submitted(client));cash=confirmed(client,party='测试本人',amount='100');store=setup[1].state.cashbook.store
    event=store.event
    def fail(db,identifier,action,version):
        event(db,identifier,action,version)
        if action=='created':raise RuntimeError('synthetic failure after settlement insert')
    body=cmd(r,occurred_on='2026-09-14',note='虚构中断恢复验证',evidence_ids=r['data']['originals'],confirmed=True,entry_id=cash['id'],entry_version=cash['version'],amount='100')
    with monkeypatch.context() as patch:
        patch.setattr(store,'event',fail)
        with pytest.raises(RuntimeError,match='synthetic failure'):client.post(BASE+'/'+r['id']+'/settle',json=body)
    assert detail(client,r)['settlements']==[] and detail(client,r)['net']=='0.00'
    r=post(client,BASE+'/'+r['id']+'/settle',body);assert detail(client,r)['net']=='100.00'


def test_reimbursement_native_archive_integrity_and_capacity(client,setup,monkeypatch):
    import io,zipfile
    _,identifier,_,path=receipt_fixture(setup[2]);line=facts()['lines'][0];line.update(receipt_id=identifier,exception_reason='',merchant='测试供应商甲')
    r=close(client,paid(client,approve(client,submitted(client,lines=[line]))))
    response=client.get(BASE+'/'+r['id']+'/archive');assert response.status_code==200,response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as package:
        assert package.read('receipts/'+identifier+'.pdf')==path.read_bytes()
    import finance_operations.reimbursements as module
    with monkeypatch.context() as patch:
        patch.setattr(module,'MAX_ARCHIVE_BYTES',10)
        assert client.get(BASE+'/'+r['id']+'/archive').status_code==409
    path.write_bytes(b'FICTIONAL corrupt receipt')
    assert not detail(client,r)['closed_current']
    assert client.get(BASE+'/'+r['id']+'/archive').status_code==409


def test_reimbursement_code_is_stable_and_keeps_duplicate_identity(client):
    r=proof(client,draft(client));f=deepcopy(r['data']['facts']);f['code']='EXP-'+key()
    act(client,r,'edit',409,facts=f)
    post(client,BASE,dict(key=key(),facts=r['data']['facts'],synthetic=True),409)
