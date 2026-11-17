"""Fictional money facts only: no bank integrations and no external payments."""
from datetime import date
from urllib.parse import quote
import pytest
from tests.test_flows import key,cmd,post
from tests.test_purchases import ordered,receive,operation,BASE
from tests.test_real_mode import real

CASH='/api/finance-operations/entries'
RECON='/api/finance-operations/purchases/'


def draft(c,**values):
    return post(c,CASH,{'key':key(),'direction':'payment','account':'测试经营账户','reference':'TEST-BANK-'+key(),
        'party':'测试供应商甲','occurred_on':'2026-09-14','amount':'200','purpose':'虚构采购付款','synthetic':True,**values})


def proof(c,row):
    r=c.post(CASH+'/'+row['id']+'/originals',content=b'Fictional bank voucher',headers={'content-type':'application/octet-stream',
        'x-command-key':key(),'x-record-version':str(row['version']),'x-file-name':quote('测试付款回单.txt'),'x-change-reason':quote('虚构银行回单')})
    assert r.status_code==200,r.text
    return r.json()


def action(c,row,name,status=200,**values):
    return post(c,CASH+'/'+row['id']+'/'+name,cmd(row,occurred_on='2026-09-14',note='虚构资金事实已人工核对',
        evidence_ids=row['data']['originals'],confirmed=True,**values),status)


def confirmed(c,**values):return action(c,proof(c,draft(c,**values)),'confirm')
def allocate(c,cash,purchase,amount='200',status=200,**values):return action(c,cash,'allocate',status,purchase_id=purchase['id'],purchase_version=purchase['version'],amount=amount,**values)
def received(c):return operation(c,receive(c,ordered(c),'2'),'finish')
def check(c,p):
    r=c.get(RECON+p['id']);assert r.status_code==200,r.text;return r.json()
def settle(c,p,status=200,**values):
    return post(c,RECON+p['id']+'/reconcile',cmd(p,occurred_on='2026-09-14',note='虚构采购财务核对',evidence_ids=p['data']['originals'],confirmed=True,
        check_fingerprint=check(c,p)['fingerprint'],**values),status)


def test_payment_partial_refund_and_purchase_reconciliation(client,setup):
    p=received(client);cash=confirmed(client,amount='250');cash=allocate(client,cash,p,'250')
    assert check(client,p)['difference']=='-50.00'
    refund=confirmed(client,direction='refund_in',parent_id=cash['id'],amount='50')
    assert '相关退款尚未分配完成' in ' '.join(check(client,p)['problems'])
    refund=allocate(client,refund,p,'50')
    result=check(client,p);assert result['net_paid']=='200.00' and not result['problems']
    settle(client,p,409)
    r=settle(client,p,invoice_exception='虚构无票例外已核准，非税务结论',contract_exception='虚构小额订单无需另签合同，依据已附')
    assert r['kind']=='purchase_reconciliation'
    p=client.get(BASE+p['id']).json()['purchase'];assert p['data']['procurement']['financial_status']=='settled'
    assert check(client,p)['settled_current'] is True
    allocation=client.get(CASH+'/'+cash['id']).json()['allocations'][0]
    action(client,cash,'release',409,allocation_id=allocation['id'])
    reopened=post(client,RECON+p['id']+'/reopen',cmd(p,occurred_on='2026-09-14',note='虚构补充财务核对依据',evidence_ids=p['data']['originals'],confirmed=True))
    assert reopened['data']['status']=='reopened'
    p=client.get(BASE+p['id']).json()['purchase'];assert p['data']['procurement']['financial_status']=='pending'
    assert not check(client,p)['settled_current']


def test_cash_native_invoice_and_contract_no_waivers(client,setup):
    from tests.test_purchase_references import receipt_fixture,contract,options,link
    engine,identifier,fields,path=receipt_fixture(setup[2]);p=received(client);contract(client)
    p=link(client,p,options(client,p,'contract')['items'][0]);p=link(client,p,options(client,p,'receipt')['items'][0]);cash=confirmed(client);allocate(client,cash,p)
    r=settle(client,p);assert r['data']['totals']['invoice_amount']=='200.00'
    p=client.get(BASE+p['id']).json()['purchase'];assert check(client,p)['settled_current']
    path.write_bytes(b'changed fictional original');assert not check(client,p)['settled_current']


def test_refund_requires_parent_and_limits(client):
    c=confirmed(client,amount='100')
    refund=confirmed(client,direction='refund_in',amount='60',parent_id=c['id'])
    post(client,CASH,{'key':key(),'direction':'refund_in','account':'测试账户','reference':key(),'party':'测试供应商甲','occurred_on':'2026-09-14','amount':'41','purpose':'虚构超额退款','synthetic':True,'parent_id':c['id']},409)
    action(client,c,'void',409)
    action(client,refund,'void');action(client,c,'void')


@pytest.mark.parametrize('bad',[{'amount':'0'},{'amount':'1.001'},{'currency':'USD'},{'direction':'refund_in'},
    {'direction':'payment','parent_id':'bad'},{'actor':'someone'},{'synthetic':False},{'occurred_on':'2026-09-15'}])
def test_cash_creation_rejects_invalid(client,bad):
    r=client.post(CASH,json={'key':key(),'direction':'payment','account':'测试账户','reference':key(),'party':'测试供应商甲',
        'occurred_on':'2026-09-14','amount':'10','purpose':'虚构校验','synthetic':True,**bad})
    assert r.status_code==422,r.text


def test_duplicate_bank_reference_replay_and_auth(client,setup):
    from fastapi.testclient import TestClient
    payload={'key':key(),'direction':'payment','account':'测试账户','reference':'TEST-UNIQUE','party':'测试供应商甲','occurred_on':'2026-09-14','amount':'10','purpose':'虚构重复检查','synthetic':True}
    a=post(client,CASH,payload);assert post(client,CASH,payload)==a
    payload['key']=key();post(client,CASH,payload,409)
    assert TestClient(setup[1],base_url='http://127.0.0.1').get(CASH).status_code==401
    client.headers.pop('x-csrf-token');assert client.post(CASH,json=payload).status_code==403


def test_unconfirmed_or_wrong_source_and_overallocation(client):
    p=ordered(client);q=ordered(client);cash=proof(client,draft(client))
    allocate(client,cash,p,status=409);cash=action(client,cash,'confirm');cash=allocate(client,cash,p,'150');allocate(client,cash,q,'51',409)
    cash=allocate(client,cash,q,'50');allocate(client,cash,p,'1',409)
    foreign=confirmed(client,party='测试其他公司');allocate(client,foreign,p,'1',409)
    allocate(client,foreign,p,'1',party_exception='虚构代付关系已核准')


def test_atomic_reconciliation_rolls_back_when_admin_write_fails(client,setup,monkeypatch):
    from core.attached_store import AttachedStore
    p=received(client);cash=confirmed(client);allocate(client,cash,p)
    def fail(*args,**kwargs):raise RuntimeError('injected participant failure')
    with monkeypatch.context() as context:
        context.setattr(AttachedStore,'change',fail)
        with pytest.raises(RuntimeError,match='injected participant failure'):
            settle(client,p,invoice_exception='虚构核准无票',contract_exception='虚构无需合同')
    assert setup[1].state.cashbook.store.list('purchase_reconciliation')==[]
    assert client.get(BASE+p['id']).json()['purchase']==p


def correction(c,row,status=200,**facts):
    return action(c,row,'correct',status,facts={**row['data']['facts'],**facts})


def test_correction_preserves_old_facts_and_bank_identity(client):
    row=confirmed(client,amount='250');original=row['data']['facts'].copy()
    correction(client,row,409,amount='200')
    row=action(client,row,'void');row=correction(client,row,amount='200')
    assert row['data']['status']=='draft' and row['data']['confirmation'] is None
    assert row['data']['corrections'][0]['facts']==original
    row=action(client,row,'confirm');assert row['data']['facts']['amount']=='200.00'
    post(client,CASH,{'key':key(),'synthetic':True,**original},409)
    row=action(client,row,'void');row=correction(client,row,reference='TEST-CORRECTED-REF')
    post(client,CASH,{'key':key(),'synthetic':True,**original},409)
    post(client,CASH,{'key':key(),'synthetic':True,**row['data']['facts']},409)
    assert len(row['data']['corrections'])==2


def test_correction_cannot_take_other_identity_or_create_refund_cycle(client):
    a=confirmed(client);b=confirmed(client);a=action(client,a,'void')
    correction(client,a,409,reference=b['data']['facts']['reference'])
    correction(client,a,409,direction='refund_in',parent_id=a['id'])
    correction(client,a,422,party='真实资料不应进入测试工作区')


def test_archive_and_reopen_preserve_financial_history(client):
    p=received(client);operation(client,p,'archive',409)
    cash=allocate(client,confirmed(client),p)
    settle(client,p,invoice_exception='虚构无票已核准',contract_exception='虚构无需合同')
    p=client.get(BASE+p['id']).json()['purchase'];p=operation(client,p,'archive')
    assert p['data']['status']=='archived' and check(client,p)['settled_current']
    post(client,RECON+p['id']+'/reopen',cmd(p,occurred_on='2026-09-14',note='虚构重开更正',evidence_ids=p['data']['originals'],confirmed=True))
    p=client.get(BASE+p['id']).json()['purchase']
    assert p['data']['status']=='received' and p['data']['procurement']['archive']
    assert p['data']['procurement']['reconciliation_history'][0]['status']=='reopened'
    operation(client,p,'archive',409)
    alloc=client.get(CASH+'/'+cash['id']).json()['allocations'][0]
    cash=action(client,cash,'release',allocation_id=alloc['id']);cash=action(client,cash,'void')
    cash=correction(client,cash,purpose='虚构更正后采购用途');cash=action(client,cash,'confirm');allocate(client,cash,p)
    settle(client,p,invoice_exception='虚构无票已核准',contract_exception='虚构无需合同')
    p=client.get(BASE+p['id']).json()['purchase'];assert operation(client,p,'archive')['data']['status']=='archived'


def test_changed_cash_original_invalidates_settlement(client):
    p=received(client);cash=allocate(client,confirmed(client),p)
    settle(client,p,invoice_exception='虚构无票已核准',contract_exception='虚构无需合同')
    p=client.get(BASE+p['id']).json()['purchase'];proof(client,cash)
    assert not check(client,p)['settled_current'];operation(client,p,'archive',409)


def test_reconciliation_checks_allocation_and_own_evidence(client,setup):
    from core.store import encoded
    p=received(client);cash=confirmed(client);cash=proof(client,cash)
    # Confirmation uses first original; allocation uses a distinct second original.
    body=cmd(cash,occurred_on='2026-09-14',note='虚构分配独立依据',evidence_ids=[cash['data']['originals'][1]],confirmed=True,
        purchase_id=p['id'],purchase_version=p['version'],amount='200')
    post(client,CASH+'/'+cash['id']+'/allocate',body)
    settle(client,p,invoice_exception='虚构无票已核准',contract_exception='虚构无需合同')
    store=setup[1].state.cashbook.store
    with store.connect() as db:
        damaged=store.get(cash['data']['originals'][1],db);damaged['data']['content_base64']='bad!'
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(damaged['data']),damaged['id']))
    assert not check(client,p)['settled_current']
    assert any('原件' in msg for msg in check(client,p)['problems'])


def test_refund_drafts_recheck_limit_at_confirmation(client):
    parent=confirmed(client,amount='100')
    a=proof(client,draft(client,direction='refund_in',amount='60',parent_id=parent['id']))
    b=proof(client,draft(client,direction='refund_in',amount='60',parent_id=parent['id']))
    action(client,a,'confirm');action(client,b,'confirm',409)


def test_refund_allocation_and_release_require_parent_allocation(client):
    p=ordered(client);cash=confirmed(client);refund=confirmed(client,direction='refund_in',amount='20',parent_id=cash['id'])
    allocate(client,refund,p,'20',409);cash=allocate(client,cash,p);refund=allocate(client,refund,p,'20')
    payment_alloc=client.get(CASH+'/'+cash['id']).json()['allocations'][0]
    refund_alloc=client.get(CASH+'/'+refund['id']).json()['allocations'][0]
    action(client,cash,'release',409,allocation_id=payment_alloc['id'])
    action(client,refund,'release',allocation_id=refund_alloc['id']);action(client,cash,'release',allocation_id=payment_alloc['id'])


def test_financial_dates_cannot_precede_facts_or_archive(client,setup):
    setup[1].state.cashbook.today=lambda:date(2026,9,20)
    setup[1].state.cashbook.people.today=lambda:date(2026,9,20)
    p=received(client);cash=proof(client,draft(client,occurred_on='2026-09-16'))
    def dated(name,row,day,**extra):
        return post(client,CASH+'/'+row['id']+'/'+name,cmd(row,occurred_on=day,note='虚构日期检查',evidence_ids=row['data']['originals'],confirmed=True,**extra))
    cash=dated('confirm',cash,'2026-09-16');dated('allocate',cash,'2026-09-16',purchase_id=p['id'],purchase_version=p['version'],amount='200')
    settle(client,p,422,invoice_exception='虚构无票核准',contract_exception='虚构无需合同')
    result=post(client,RECON+p['id']+'/reconcile',cmd(p,occurred_on='2026-09-17',note='虚构财务核对',evidence_ids=p['data']['originals'],confirmed=True,
        check_fingerprint=check(client,p)['fingerprint'],invoice_exception='虚构无票核准',contract_exception='虚构无需合同'))
    p=client.get(BASE+p['id']).json()['purchase']
    operation(client,p,'archive',422)
    p=post(client,BASE+p['id']+'/archive',cmd(p,occurred_on='2026-09-18',note='虚构归档日期',evidence_ids=p['data']['originals'],confirmed=True))
    post(client,RECON+p['id']+'/reopen',cmd(p,occurred_on='2026-09-17',note='虚构倒填日期',evidence_ids=p['data']['originals'],confirmed=True),422)


def test_cold_restore_keeps_cashbook_procurement_and_originals(client,setup,tmp_path):
    from app import create_app
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD
    from deploy.recovery import backup,restore
    p=received(client);cash=allocate(client,confirmed(client),p)
    settle(client,p,invoice_exception='虚构无票核准',contract_exception='虚构无需合同')
    p=client.get(BASE+p['id']).json()['purchase'];p=operation(client,p,'archive')
    bundle=tmp_path/'cashbook.zip';backup(setup[2],bundle);target=tmp_path/'restored';restore(bundle,target)
    app=create_app(target,password=PASSWORD,today=lambda:date(2026,9,14));c=TestClient(app,base_url='http://127.0.0.1')
    c.headers['x-csrf-token']=c.post('/api/login',json={'username':'admin','password':PASSWORD}).json()['csrf']
    assert check(c,p)['settled_current'] and c.get(BASE+p['id']).json()['purchase']==p
    assert app.state.cashbook.store.export()==setup[1].state.cashbook.store.export()
    assert c.get(CASH+'/'+cash['id']+'/originals/'+cash['data']['originals'][0]).content==b'Fictional bank voucher'
    post(c,RECON+p['id']+'/reopen',cmd(p,occurred_on='2026-09-14',note='虚构恢复后继续办理',evidence_ids=p['data']['originals'],confirmed=True))
    assert not check(c,p)['settled_current']


def test_production_cashbook_export_and_mode_isolation(real,tmp_path):
    from core.store import Store
    c,app,root=real
    row=post(c,CASH,{'key':key(),'direction':'receipt','account':'示例账户','reference':'FICTIONAL-CASH-001','party':'虚构客户',
        'occurred_on':'2026-09-14','amount':'100','purpose':'虚构收款，仅测试使用','synthetic':False})
    row=proof(c,row);row=action(c,row,'confirm')
    refund=post(c,CASH,{'key':key(),'direction':'refund_out','account':'示例账户','reference':'FICTIONAL-CASH-002','party':'虚构客户',
        'occurred_on':'2026-09-14','amount':'10','purpose':'虚构退还收款，仅测试使用','synthetic':False,'parent_id':row['id']})
    action(c,proof(c,refund),'confirm');bundle=app.state.cashbook.store.export()
    restored=Store(tmp_path/'isolated-cashbook','finance',mode='production',namespace='cashbook');restored.restore_empty(bundle)
    assert restored.export()==bundle
    wrong=Store(tmp_path/'wrong-mode','finance',namespace='cashbook')
    with pytest.raises(ValueError):wrong.restore_empty(bundle)


def test_cash_request_limits_and_stale_confirmation(client):
    row=draft(client);headers={'content-type':'application/octet-stream','x-command-key':key(),'x-record-version':str(row['version']),
        'x-file-name':'large.txt','x-change-reason':'fictional evidence'}
    response=client.post(CASH+'/'+row['id']+'/originals',content=b'x'*(600*1024),headers=headers)
    assert response.status_code==200
    updated=response.json();action(client,{**updated,'version':row['version']},'confirm',409)
    headers.update({'x-command-key':key(),'x-record-version':str(updated['version'])})
    assert client.post(CASH+'/'+row['id']+'/originals',content=b'x'*(8*1024*1024+1),headers=headers).status_code==413
