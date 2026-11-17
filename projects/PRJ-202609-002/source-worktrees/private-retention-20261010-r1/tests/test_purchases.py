"""Procurement facts and asset intake, using fictional evidence only."""
from copy import deepcopy
from datetime import date
import pytest
from urllib.parse import quote
from tests.test_flows import request,post,cmd,key,active,completion

BASE='/api/admin/purchases/'


def upload(c,row,raw=b'Fictional purchase evidence'):
    r=c.post(BASE+row['id']+'/originals',content=raw,headers={'content-type':'application/octet-stream',
        'x-command-key':key(),'x-record-version':str(row['version']),'x-file-name':quote('采购依据.txt'),'x-change-reason':quote('虚构人工办理依据')})
    assert r.status_code==200,r.text
    return r.json()


def operation(c,row,action,status=200,**values):
    return post(c,BASE+row['id']+'/'+action,{**cmd(row,occurred_on='2026-09-14',note='虚构线下办理已核对',
        evidence_ids=row['data'].get('originals',[])[-1:],confirmed=True),**values},status)


def plan(c,quantity='2',category='asset',price='100.00'):
    row=upload(c,request(c,'purchase'))
    return operation(c,row,'plan',purpose='虚构办公采购',budget='250.00',lines=[{
        'line_id':'computer','description':'测试电脑','specification':'测试配置','category':category,
        'quantity':quantity,'unit':'台','estimated_unit_price':price}])


def quoted(c,**values):
    row=plan(c,**values)
    return operation(c,row,'quotes',supplier='测试供应商甲',reference='TEST-Q01',valid_until='2026-09-30',
        prices=[{'line_id':'computer','unit_price':'100.00'}])


def approved(c,**values):
    row=quoted(c,**values)
    row=operation(c,row,'select',quote_id=row['data']['procurement']['quotes'][0]['id'],selection_reason='已比较交期和报价')
    return operation(c,row,'approve',approval_reference='TEST-APPROVED-01')


def ordered(c,**values):
    row=approved(c,**values)
    return operation(c,row,'order',reference='TEST-ORDER-'+key()[:8],due='2026-09-20')


def receive(c,row,quantity='1',status=200,assets=None,reference=None,**values):
    return operation(c,row,'receive',status,reference=reference or 'TEST-DELIVERY-'+key()[:8],lines=[{
        'line_id':'computer','accepted':quantity,'rejected':'0','assets':assets if assets is not None else [
            {'code':'TEST-PC-'+key()[:8],'location':'测试仓库','serial':'虚构序列号'} for _ in range(int(quantity))],**values}])


def test_purchase_quotes_approval_partial_receipts_and_asset_intake(client,setup):
    row=ordered(client);assert row['data']['amount']=='200.00'
    operation(client,row,'finish',409)
    row=receive(client,row)
    assert row['data']['status']=='receiving'
    receipt=row['data']['procurement']['receipts'][0]
    asset=setup[1].state.domains['people_admin'].admin.get(receipt['lines'][0]['asset_ids'][0])
    assert asset['data']['status']=='available' and asset['data']['purchase_source']['purchase_id']==row['id']
    assert asset['data']['purchase_source']['receipt_id']==receipt['id']
    operation(client,row,'finish',409)
    row=receive(client,row)
    row=operation(client,row,'finish')
    assert row['data']['status']=='received' and row['data']['procurement']['financial_status']=='pending'
    post(client,'/api/admin/records/'+row['id']+'/archive',completion(row),409)
    receive(client,row,status=409)


def test_plan_revision_invalidates_quotes_selection_and_approval(client):
    row=approved(client)
    row=operation(client,row,'plan',purpose='修改后虚构需求',budget='300',lines=[{'line_id':'computer','description':'测试电脑','specification':'新测试配置','category':'asset','quantity':'3','unit':'台','estimated_unit_price':'100'}])
    assert row['data']['status']=='requested' and row['data']['procurement']['revision']==2
    assert row['data']['procurement']['selection'] is None
    assert row['data']['procurement']['plans'][0]['lines'][0]['quantity']=='2'
    operation(client,row,'select',409,quote_id=row['data']['procurement']['quotes'][0]['id'],selection_reason='不能复用旧需求报价')
    operation(client,row,'order',409,reference='旧批准不能下单',due='2026-09-20')


def test_over_budget_needs_explicit_exception_and_originals(client):
    row=quoted(client,quantity='3')
    row=operation(client,row,'select',quote_id=row['data']['procurement']['quotes'][0]['id'],selection_reason='测试选用依据')
    operation(client,row,'approve',409,approval_reference='测试批准')
    row=operation(client,row,'approve',approval_reference='测试批准',budget_exception='本人核准追加五十元，依据已附')
    assert row['data']['procurement']['approval']['budget_exception']


def test_quote_expiry_and_generic_sop_cannot_bypass_purchase_approval(client,setup):
    row=quoted(client);quote_id=row['data']['procurement']['quotes'][0]['id']
    service=setup[1].state.domains['people_admin'];service.today=lambda:date(2026,10,1)
    operation(client,row,'select',409,quote_id=quote_id,selection_reason='过期不得选用',occurred_on='2026-10-01')
    service.today=lambda:date(2026,9,14)
    row=operation(client,row,'select',quote_id=quote_id,selection_reason='虚构选用理由')
    row=operation(client,row,'approve',approval_reference='虚构批准')
    service.today=lambda:date(2026,10,1)
    operation(client,row,'order',409,reference='TEST-EXPIRED',due='2026-10-10',occurred_on='2026-10-01')
    from tests.test_workflow_evidence import business_spec
    from tests.test_workflows import template,case,complete
    base='/api/workflows/admin';flow=case(client,template(client,base,business_spec('admin.fulfill')),base,subject_id=row['id'])
    complete(client,flow,'execute',base,status=409)


def test_receiving_over_delivery_duplicate_and_atomic_asset_conflict(client,setup):
    row=ordered(client);before=deepcopy(row)
    receive(client,row,quantity='3',status=409)
    assert client.get(BASE+row['id']).json()['purchase']==before
    duplicate=[{'code':'TEST-DUPLICATE','location':'测试仓库','serial':''}]*2
    receive(client,row,quantity='2',status=422,assets=duplicate)
    assert not setup[1].state.domains['people_admin'].admin.list('asset')
    row=receive(client,row,reference='TEST-DELIVERY-001')
    receive(client,row,status=409,reference='TEST-DELIVERY-001')


def test_supplier_return_blocks_loaned_asset_then_allows_replacement(client,setup):
    row=receive(client,ordered(client));p=row['data']['procurement'];receipt=p['receipts'][0]
    store=setup[1].state.domains['people_admin'].admin;asset=store.get(receipt['lines'][0]['asset_ids'][0])
    person=active(client)
    loaned=post(client,'/api/admin/records/'+asset['id']+'/loan',cmd(asset,employee_id=person['id'],confirmed=True))
    args={'receipt_id':receipt['id'],'reference':'TEST-RETURN','lines':[{'line_id':'computer','quantity':'1','assets':[{'id':asset['id'],'version':loaned['version']}]}]}
    operation(client,row,'return',409,**args)
    asset=post(client,'/api/admin/records/'+asset['id']+'/return',completion(loaned))
    args['lines'][0]['assets'][0]['version']=asset['version']
    row=operation(client,row,'return',**args)
    assert store.get(asset['id'])['data']['status']=='returned_to_supplier'
    row=receive(client,row,quantity='2')
    assert operation(client,row,'finish')['data']['status']=='received'


def test_partial_cancellation_keeps_original_order_and_delivered_quantity(client):
    row=receive(client,ordered(client))
    operation(client,row,'waive',409,lines=[{'line_id':'computer','quantity':'2'}],approval_reference='取消批准')
    row=operation(client,row,'waive',lines=[{'line_id':'computer','quantity':'1'}],approval_reference='虚构取消余量批准')
    row=operation(client,row,'finish')
    p=row['data']['procurement']
    assert p['order']['total']=='200.00'
    detail=client.get(BASE+row['id']).json()
    assert detail['totals']['accepted_value']=='100.00' and detail['totals']['lines']['computer']['waived']=='1'


def test_rejected_delivery_is_not_accepted_or_asset_intake(client,setup):
    row=ordered(client)
    row=receive(client,row,quantity='0',assets=[],rejected='1',rejection_reason='测试设备破损拒收')
    assert not setup[1].state.domains['people_admin'].admin.list('asset')
    operation(client,row,'finish',409)
    row=receive(client,row,quantity='2')
    assert operation(client,row,'finish')['data']['status']=='received'


def test_purchase_generic_actions_wrong_evidence_and_typed_owner_rejected(client):
    row=plan(client);other=upload(client,request(client,'purchase'))
    operation(client,row,'quotes',404,evidence_ids=other['data']['originals'],supplier='测试公司',reference='TEST-QUOTE',valid_until='2026-09-30',prices=[{'line_id':'computer','unit_price':'1'}])
    post(client,'/api/admin/records/'+row['id']+'/approve',completion(row),409)
    original=row['data']['originals'][0]
    assert client.get(BASE+original).status_code==404
    assert len(client.get('/api/admin/records').json())==2


@pytest.mark.parametrize('fields',[
    {'confirmed':False},{'evidence_ids':[]},{'actor':'fake'},{'occurred_on':'2026-09-15'},
    {'occurred_on':'2026-09-13'},{'note':' '},{'prices':[]},{'valid_until':'2026-09-13'},
    {'prices':[{'line_id':'wrong','unit_price':'1'}]},
    {'prices':[{'line_id':'computer','unit_price':'1.001'}]},
])
def test_purchase_validation(client,fields):
    row=plan(client)
    operation(client,row,'quotes',422,**{'supplier':'测试公司','reference':'TEST-VALIDATE','valid_until':'2026-09-30','prices':[{'line_id':'computer','unit_price':'1'}],**fields})


def test_receipt_retry_changed_payload_and_stale_version(client,setup):
    row=ordered(client);body=cmd(row,occurred_on='2026-09-14',note='虚构验收',evidence_ids=row['data']['originals'],confirmed=True,
        reference='TEST-ONCE',lines=[{'line_id':'computer','accepted':'1','assets':[{'code':'TEST-ONCE-ASSET','location':'测试库'}]}])
    updated=post(client,BASE+row['id']+'/receive',body)
    assert post(client,BASE+row['id']+'/receive',body)==updated
    changed=deepcopy(body);changed['reference']='TEST-CHANGED'
    post(client,BASE+row['id']+'/receive',changed,409)
    changed['key']=key();post(client,BASE+row['id']+'/receive',changed,409)
    assert len(setup[1].state.domains['people_admin'].admin.list('asset'))==1


def test_receiving_second_asset_conflict_rolls_back_entire_batch(client,setup):
    from tests.test_flows import available
    existing=available(client);row=ordered(client)
    receive(client,row,'2',409,assets=[{'code':'TEST-NOT-CREATED','location':'测试库'}, {'code':existing['data']['code'],'location':'测试库'}])
    service=setup[1].state.domains['people_admin']
    assert len(service.admin.list('asset'))==1
    assert service.admin.get(row['id'])==row


def test_evidence_corruption_blocks_delivery_completion(client,setup):
    from core.store import encoded
    row=ordered(client);source=row['data']['originals'][0]
    row=upload(client,row,b'Fictional receiving evidence');row=receive(client,row,'2')
    store=setup[1].state.domains['people_admin'].admin
    with store.connect() as db:
        original=store.get(source,db);original['data']['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(original['data']),source))
    operation(client,row,'finish',409)
    assert store.get(row['id'])==row


def test_quote_rounding_consumable_receipt_return_and_cancel_remainder(client):
    from tests.test_stock import item
    stock=item(client)
    row=ordered(client,quantity='1.125',category='consumable')
    row=receive(client,row,quantity='0.125',assets=[],stock_id=stock['id'],stock_version=stock['version'])
    receipt=row['data']['procurement']['receipts'][0]
    row=operation(client,row,'return',receipt_id=receipt['id'],reference='TEST-DECIMAL-RETURN',lines=[{'line_id':'computer','quantity':'0.025'}])
    row=operation(client,row,'waive',approval_reference='未交数量取消依据',lines=[{'line_id':'computer','quantity':'1.025'}])
    row=operation(client,row,'finish')
    assert client.get(BASE+row['id']).json()['totals']['accepted_value']=='10.00'


def test_purchase_reopen_and_cancel_before_order_preserve_approval(client):
    row=approved(client);row=operation(client,row,'reopen')
    assert row['data']['status']=='requested'
    assert row['data']['procurement']['approval_history'][0]['reference']=='TEST-APPROVED-01'
    row=operation(client,row,'cancel');assert row['data']['status']=='cancelled'
    operation(client,row,'plan',409,purpose='不得更改取消事项',budget='1',lines=[{'line_id':'computer','description':'测试电脑','specification':'测试配置','category':'asset','quantity':'1','unit':'台','estimated_unit_price':'1'}])


def test_purchase_assets_in_active_inventory_cannot_be_returned_to_supplier(client):
    row=receive(client,ordered(client));receipt=row['data']['procurement']['receipts'][0];ref=receipt['lines'][0]['asset_ids'][0]
    post(client,'/api/admin/assets/inventories',{'key':key(),'title':'测试盘点冻结','asset_ids':[ref],'due':'2026-09-14','confirmed':True})
    asset=client.get('/api/admin/assets/'+ref).json()['asset']
    operation(client,row,'return',409,receipt_id=receipt['id'],reference='TEST-FROZEN-RETURN',lines=[{'line_id':'computer','quantity':'1','assets':[{'id':ref,'version':asset['version']}]}])


def test_purchase_original_auth_csrf_and_request_limits(client,setup):
    from fastapi.testclient import TestClient
    row=plan(client);outsider=TestClient(setup[1],base_url='http://127.0.0.1')
    assert outsider.get(BASE+row['id']).status_code==401
    response=client.post(BASE+row['id']+'/originals',content=b'x'*(8*1024*1024+1),headers={'content-type':'application/octet-stream',
        'x-command-key':key(),'x-record-version':str(row['version']),'x-file-name':'large.txt','x-change-reason':'test'})
    assert response.status_code==413
    client.headers.pop('x-csrf-token')
    operation(client,row,'cancel',403)


def test_purchase_real_mode_cold_backup_restore_and_continue(tmp_path):
    from core.mode import data_root
    from tests.test_real_mode import connect
    from deploy.recovery import backup,restore
    root=data_root(tmp_path/'procurement-real','production',initialize=True);client,app=connect(root)
    row=post(client,'/api/admin/records',{'key':key(),'code':'PROC001','title':'虚构办公采购','category':'purchase','due':'2026-09-20','synthetic':False})
    row=upload(client,row)
    row=operation(client,row,'plan',purpose='虚构办公资料',budget='300',lines=[{'line_id':'computer','description':'示例电脑','specification':'虚构配置','category':'asset','quantity':'2','unit':'台','estimated_unit_price':'100'}])
    row=operation(client,row,'quotes',supplier='虚构供应商',reference='Q001',valid_until='2026-09-30',prices=[{'line_id':'computer','unit_price':'100'}])
    row=operation(client,row,'select',quote_id=row['data']['procurement']['quotes'][0]['id'],selection_reason='虚构选用依据')
    row=operation(client,row,'approve',approval_reference='虚构批准')
    row=operation(client,row,'order',reference='O001',due='2026-09-20');row=receive(client,row)
    archive=tmp_path/'purchase-cold.zip';backup(root,archive);target=tmp_path/'restored';restore(archive,target)
    recovered,restarted=connect(target)
    assert restarted.state.domains['people_admin'].admin.export()==app.state.domains['people_admin'].admin.export()
    row=receive(recovered,row)
    assert operation(recovered,row,'finish')['data']['status']=='received'
    assert recovered.get(BASE+row['id']+'/originals/'+row['data']['originals'][0]).content==b'Fictional purchase evidence'
