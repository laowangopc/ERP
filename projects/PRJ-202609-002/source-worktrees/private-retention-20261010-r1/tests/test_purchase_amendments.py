"""Late delivery changes are evidence-backed, never silently rewriting settlement."""
from copy import deepcopy
from datetime import date
import pytest
from tests.test_flows import key,cmd,post,active,completion
from tests.test_purchases import ordered,receive,operation,BASE
from tests.test_cashbook import received,confirmed,allocate,settle,check,RECON
from tests.test_real_mode import real


def reopen(c,p,status=200,**values):
    return post(c,RECON+p['id']+'/reopen-delivery',{**cmd(p,occurred_on='2026-09-14',note='虚构结束后补办退货或更正',
        evidence_ids=p['data']['originals'],confirmed=True,approval_reference='TEST-AMENDMENT-APPROVAL'),**values},status)


def refresh(c,p):return c.get(BASE+p['id']).json()['purchase']
def asset(c,identifier):return c.get('/api/admin/assets/'+identifier).json()['asset']
def reverse(c,p,name='return',index=0,asset_index=0,quantity='1',status=200,**values):
    receipt=p['data']['procurement']['receipts'][index];line=receipt['lines'][0]
    assets=[asset(c,line['asset_ids'][asset_index])] if line['asset_ids'] else []
    extra={'approval_reference':'TEST-CORRECTION-APPROVED'} if name=='correct-receipt' else {}
    payload={'receipt_id':receipt['id'],'reference':'TEST-REV-'+key()[:8],
        'lines':[{'line_id':line['line_id'],'quantity':quantity,'assets':[{'id':a['id'],'version':a['version']} for a in assets]}],**extra,**values}
    return operation(c,p,name,status,**payload)


def archived(c):
    p=received(c);cash=allocate(c,confirmed(c),p)
    settle(c,p,invoice_exception='虚构无票核准',contract_exception='虚构小额无需合同')
    return operation(c,refresh(c,p),'archive'),cash


def test_archived_purchase_reopen_return_refund_reconcile(client):
    p,cash=archived(client);prior=deepcopy(p['data']['procurement'])
    reverse(client,p,status=409);reopen(client,p);p=refresh(client,p)
    assert p['data']['status']=='receiving' and p['data']['procurement']['financial_status']=='pending'
    assert p['data']['procurement']['delivery_history'][0]['result']==prior['delivery_result']
    assert p['data']['procurement']['delivery_history'][0]['archive']==prior['archive']
    assert p['data']['procurement']['reconciliation_history'][0]['status']=='reopened'
    p=reverse(client,p);p=operation(client,p,'waive',approval_reference='虚构退货后取消一件',lines=[{'line_id':'computer','quantity':'1'}])
    p=operation(client,p,'finish');assert check(client,p)['difference']=='-100.00'
    settle(client,p,409,invoice_exception='虚构无票核准',contract_exception='虚构无需合同')
    refund=confirmed(client,direction='refund_in',parent_id=cash['id'],amount='100');allocate(client,refund,p,'100')
    settle(client,p,invoice_exception='虚构无票核准',contract_exception='虚构无需合同')
    p=operation(client,refresh(client,p),'archive');assert check(client,p)['settled_current']
    assert check(client,p)['expected']=='100.00'


def test_reopen_unsettled_delivery_and_reject_duplicate_or_early_state(client):
    p=ordered(client);reopen(client,p,409)
    p=operation(client,receive(client,p,'2'),'finish');result=reopen(client,p)
    assert result['kind']=='purchase_amendment'
    reopen(client,refresh(client,p),409);operation(client,refresh(client,p),'archive',409)


def test_reopen_is_atomic_across_finance_and_procurement(client,setup,monkeypatch):
    from core.attached_store import AttachedStore
    p,cash=archived(client);store=setup[1].state.cashbook.store;before=store.export()
    def fail(*a,**kw):raise RuntimeError('injected reopen participant failure')
    with monkeypatch.context() as m:
        m.setattr(AttachedStore,'change',fail)
        with pytest.raises(RuntimeError,match='injected reopen'):reopen(client,p)
    assert refresh(client,p)==p and store.export()==before
    assert check(client,p)['settled_current']


def test_reopen_replay_version_auth_and_date(client,setup):
    from fastapi.testclient import TestClient
    p,cash=archived(client);command=key();first=reopen(client,p,key=command)
    assert reopen(client,p,key=command)==first
    reopen(client,p,409);reopen(client,refresh(client,p),422,occurred_on='2026-09-15')
    assert TestClient(setup[1],base_url='http://127.0.0.1').post(RECON+p['id']+'/reopen-delivery',json={}).status_code==401
    client.headers.pop('x-csrf-token');reopen(client,refresh(client,p),403)


def test_correction_reverses_erroneous_intake_not_supplier_return(client):
    p=received(client);reopen(client,p);p=refresh(client,p);original=deepcopy(p['data']['procurement']['receipts'][0])
    p=reverse(client,p,'correct-receipt')
    info=client.get(BASE+p['id']).json();line=info['totals']['lines']['computer']
    assert line['net']=='1' and line['corrected']=='1' and line['returned']=='0'
    assert p['data']['procurement']['receipts'][0]==original and p['data']['procurement']['returns']==[]
    a=asset(client,original['lines'][0]['asset_ids'][0]);assert a['data']['status']=='receipt_corrected'
    post(client,'/api/admin/records/'+a['id']+'/loan',cmd(a,employee_id=active(client)['id'],confirmed=True),409)
    reverse(client,p,'correct-receipt',status=409)
    # Explicitly reuse a corrected asset number; no duplicate physical asset is created.
    p=receive(client,p,'1',assets=[{'code':a['data']['code'],'location':'更正后位置','serial':'修正序列号','reuse_id':a['id'],'reuse_version':a['version']}])
    corrected=asset(client,a['id']);assert corrected['data']['status']=='available'
    assert corrected['data']['purchase_source']['receipt_id']!=original['id']
    assert corrected['data']['source_history'][0]['receipt_id']==original['id']
    assert len([r for r in client.get('/api/admin/records').json() if r['kind']=='asset'])==2
    reverse(client,p,status=409)  # Old receipt must not return the re-entered asset.
    p=operation(client,p,'finish');assert check(client,p)['expected']=='200.00'


def test_correction_does_not_over_reverse_or_steal_in_use_assets(client):
    p=received(client);reopen(client,p);p=refresh(client,p)
    a=asset(client,p['data']['procurement']['receipts'][0]['lines'][0]['asset_ids'][0]);employee=active(client)
    post(client,'/api/admin/records/'+a['id']+'/loan',cmd(a,employee_id=employee['id'],confirmed=True))
    reverse(client,p,'correct-receipt',status=409)
    p=reverse(client,p,'correct-receipt',asset_index=1)
    reverse(client,p,'correct-receipt',quantity='2',status=409)


@pytest.mark.parametrize('field,value',[('approval_reference',''),('confirmed',False),('evidence_ids',[])])
def test_reopen_requires_authority_and_evidence(client,field,value):
    p=received(client);reopen(client,p,422,**{field:value})


def test_correction_duplicate_reference_and_asset_version_rollback(client):
    p=receive(client,ordered(client),'2');p=reverse(client,p,'correct-receipt')
    a=asset(client,p['data']['procurement']['receipts'][0]['lines'][0]['asset_ids'][0])
    receive(client,p,'1',409,assets=[{'code':a['data']['code'],'location':'测试位置','reuse_id':a['id'],'reuse_version':a['version']-1}])
    receive(client,p,'1',409,assets=[{'code':a['data']['code'],'location':'测试位置'}])
    assert refresh(client,p)==p


def test_nonasset_receipt_correction_can_reenter_fractional_quantities(client):
    p=receive(client,ordered(client,category='service',quantity='1.5'),'1.5',assets=[])
    p=reverse(client,p,'correct-receipt',quantity='0.125')
    assert client.get(BASE+p['id']).json()['totals']['accepted_value']=='137.50'
    p=receive(client,p,'0.125',assets=[]);p=operation(client,p,'finish')
    assert check(client,p)['expected']=='150.00'


def test_reopening_date_must_follow_financial_only_reopening(client,setup):
    p,cash=archived(client)
    setup[1].state.cashbook.today=lambda:date(2026,9,15)
    post(client,RECON+p['id']+'/reopen',cmd(p,occurred_on='2026-09-15',note='虚构财务先重开',evidence_ids=p['data']['originals'],confirmed=True))
    p=refresh(client,p)
    reopen(client,p,422,occurred_on='2026-09-14')
    reopen(client,p,occurred_on='2026-09-15')


def test_correction_replay_and_duplicate_reference_have_no_extra_effect(client):
    p=receive(client,ordered(client),'2');command=key()
    updated=reverse(client,p,'correct-receipt',key=command,reference='TEST-CORRECT-ONCE')
    receipt=p['data']['procurement']['receipts'][0]
    before_asset_version=asset(client,receipt['lines'][0]['asset_ids'][0])['version']-1
    payload=cmd(p,key=command,occurred_on='2026-09-14',note='虚构线下办理已核对',evidence_ids=p['data']['originals'][-1:],confirmed=True,
        approval_reference='TEST-CORRECTION-APPROVED',receipt_id=receipt['id'],reference='TEST-CORRECT-ONCE',
        lines=[{'line_id':'computer','quantity':'1','assets':[{'id':receipt['lines'][0]['asset_ids'][0],'version':before_asset_version}]}])
    assert post(client,BASE+p['id']+'/correct-receipt',payload)==updated
    reverse(client,updated,'return',asset_index=1,reference='TEST-CORRECT-ONCE',status=409)
    assert refresh(client,p)==updated


def test_partial_asset_reentry_failure_rolls_back_first_asset(client):
    p=receive(client,ordered(client),'2');p=reverse(client,p,'correct-receipt')
    p=reverse(client,p,'correct-receipt',asset_index=1)
    ids=p['data']['procurement']['receipts'][0]['lines'][0]['asset_ids'];assets=[asset(client,i) for i in ids]
    intake=[{'code':a['data']['code'],'location':'虚构新位置','reuse_id':a['id'],'reuse_version':a['version']} for a in assets]
    intake[1]['reuse_version']-=1
    receive(client,p,'2',409,assets=intake)
    assert refresh(client,p)==p and [asset(client,i) for i in ids]==assets


def test_corrected_asset_cannot_be_reused_by_other_purchase(client):
    p=receive(client,ordered(client));p=reverse(client,p,'correct-receipt')
    a=asset(client,p['data']['procurement']['receipts'][0]['lines'][0]['asset_ids'][0]);other=ordered(client)
    receive(client,other,'1',409,assets=[{'code':a['data']['code'],'location':'虚构跨单位置','reuse_id':a['id'],'reuse_version':a['version']}])
    assert asset(client,a['id'])==a and refresh(client,other)==other


def test_reopen_does_not_accept_foreign_original(client):
    p,cash=archived(client);other=ordered(client)
    reopen(client,p,404,evidence_ids=other['data']['originals'])
    assert refresh(client,p)==p and check(client,p)['settled_current']


def test_cold_restore_preserves_corrections_and_can_complete_reentry(client,setup,tmp_path):
    from app import create_app
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD
    from deploy.recovery import backup,restore
    p,cash=archived(client);reopen(client,p);p=reverse(client,refresh(client,p),'correct-receipt')
    a=asset(client,p['data']['procurement']['receipts'][0]['lines'][0]['asset_ids'][0])
    bundle=tmp_path/'amended.zip';backup(setup[2],bundle);target=tmp_path/'restored';restore(bundle,target)
    with TestClient(create_app(target,password=PASSWORD,today=lambda:date(2026,9,14)),base_url='http://127.0.0.1') as c:
        c.headers['x-csrf-token']=c.post('/api/login',json={'username':'admin','password':PASSWORD}).json()['csrf']
        assert refresh(c,p)==p and asset(c,a['id'])==a
        assert c.get(BASE+p['id']+'/originals/'+p['data']['originals'][0]).content==b'Fictional purchase evidence'
        p=receive(c,p,'1',assets=[{'code':a['data']['code'],'location':'虚构恢复后重登','reuse_id':a['id'],'reuse_version':a['version']}])
        p=operation(c,p,'finish');settle(c,p,invoice_exception='虚构无票核准',contract_exception='虚构无需合同')
        p=operation(c,refresh(c,p),'archive');assert check(c,p)['settled_current']
        assert len(p['data']['procurement']['delivery_history'])==1
        assert len(asset(c,a['id'])['data']['source_history'])==1


@pytest.mark.parametrize('kind',['return','correct-receipt'])
def test_production_mode_fictional_amendment_and_cold_restore(real,tmp_path,kind):
    from tests.test_purchases import upload
    from tests.test_real_mode import connect
    from deploy.recovery import backup,restore
    c,app,root=real
    p=upload(c,post(c,'/api/admin/records',{'key':key(),'code':'AMEND001','title':'虚构归档后更正采购','category':'purchase','due':'2026-09-20','synthetic':False}))
    p=operation(c,p,'plan',purpose='虚构生产模式采购测试',budget='200',lines=[{'line_id':'computer','description':'示例电脑','specification':'虚构配置','category':'asset','quantity':'2','unit':'台','estimated_unit_price':'100'}])
    p=operation(c,p,'quotes',supplier='虚构供应商',reference='QUOTE001',valid_until='2026-09-30',prices=[{'line_id':'computer','unit_price':'100'}])
    p=operation(c,p,'select',quote_id=p['data']['procurement']['quotes'][0]['id'],selection_reason='虚构选用依据')
    p=operation(c,p,'approve',approval_reference='虚构本人批准');p=operation(c,p,'order',reference='ORDER001',due='2026-09-20')
    p=receive(c,p,'2',assets=[{'code':'ASSET001','location':'示例仓库'},{'code':'ASSET002','location':'示例仓库'}]);p=operation(c,p,'finish')
    cash=allocate(c,confirmed(c,synthetic=False,party='虚构供应商',reference='BANK001'),p)
    exceptions={'invoice_exception':'虚构无票核准','contract_exception':'虚构无需合同核准'}
    settle(c,p,**exceptions);p=operation(c,refresh(c,p),'archive');reopen(c,p);p=reverse(c,refresh(c,p),kind)
    if kind=='return':
        p=operation(c,p,'waive',approval_reference='虚构不再换货核准',lines=[{'line_id':'computer','quantity':'1'}])
        refund=confirmed(c,direction='refund_in',parent_id=cash['id'],amount='100',party='虚构供应商',synthetic=False,reference='REFUND001')
        allocate(c,refund,p,'100')
    else:
        a=asset(c,p['data']['procurement']['receipts'][0]['lines'][0]['asset_ids'][0])
        p=receive(c,p,'1',assets=[{'code':a['data']['code'],'location':'示例更正位置','reuse_id':a['id'],'reuse_version':a['version']}])
    p=operation(c,p,'finish');settle(c,p,**exceptions);p=operation(c,refresh(c,p),'archive')
    bundle=tmp_path/'production-amendment.zip';backup(root,bundle);target=tmp_path/'recovered-amendment';restore(bundle,target)
    recovered,newapp=connect(target)
    assert refresh(recovered,p)==p and check(recovered,p)['settled_current']
    assert check(recovered,p)['expected']==('100.00' if kind=='return' else '200.00')
    assert newapp.state.cashbook.store.export()==app.state.cashbook.store.export()
    assert len(recovered.get('/api/admin/records').json())==3
    assert (target/'finance/operations/records.sqlite3').is_file()
    assert not (target/'finance/operations/test.sqlite3').exists()
    reopen(recovered,p);assert refresh(recovered,p)['data']['status']=='receiving'


def test_damaged_correction_evidence_prevents_finishing(client,setup):
    from core.store import encoded
    from tests.test_purchases import upload
    p=receive(client,ordered(client),'2');p=upload(client,p,b'Fictional correction approval')
    p=reverse(client,p,'correct-receipt');a=asset(client,p['data']['procurement']['receipts'][0]['lines'][0]['asset_ids'][0])
    p=receive(client,p,'1',assets=[{'code':a['data']['code'],'location':'示例重登','reuse_id':a['id'],'reuse_version':a['version']}])
    store=setup[1].state.domains['people_admin'].admin;original_id=p['data']['procurement']['receipt_corrections'][0]['evidence_ids'][0]
    with store.connect() as db:
        original=store.get(original_id,db);data=deepcopy(original['data']);data['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),original_id));db.commit()
    operation(client,p,'finish',409,evidence_ids=[p['data']['originals'][0]])
    assert refresh(client,p)==p
