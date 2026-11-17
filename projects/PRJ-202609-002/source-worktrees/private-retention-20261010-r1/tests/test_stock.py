"""Fictional consumables: physical quantities, not accounting inventory valuation."""
from datetime import date
from copy import deepcopy
from urllib.parse import quote
import pytest
from tests.test_flows import key,cmd,post
from tests.test_purchases import ordered,receive,operation,BASE as PURCHASE
from tests.test_real_mode import real

BASE='/api/admin/stock'


def item(c,**values):
    return post(c,BASE,{'key':key(),'code':'TEST-STOCK-'+key()[:8],'title':'测试打印纸','specification':'A4测试规格',
        'unit':'台','location':'测试库房','minimum':'2','target':'10','synthetic':True,'confirmed':True,**values})


def proof(c,row):
    r=c.post(BASE+'/'+row['id']+'/originals',content=b'Fictional stock evidence',headers={'content-type':'application/octet-stream',
        'x-command-key':key(),'x-record-version':str(row['version']),'x-file-name':quote('耗材依据.txt'),'x-change-reason':quote('虚构库存核对依据')})
    assert r.status_code==200,r.text
    return r.json()


def act(c,row,name,status=200,**values):
    return post(c,BASE+'/'+row['id']+'/'+name,{**cmd(row,occurred_on='2026-09-14',note='虚构实物库存办理',
        evidence_ids=row['data'].get('originals',[]),confirmed=True),**values},status)


def get(c,row):return c.get(BASE+'/'+row['id']).json()['item']
def balance(c,row):return c.get(BASE+'/'+row['id']).json()['quantity']
def opening(c,quantity='10',**values):
    row=proof(c,item(c,**values));return act(c,row,'opening',quantity=quantity,reference='TEST-OPEN',approval_reference='虚构期初核准')
def lot(row):return row['data']['lots'][0]['id']


def test_stock_opening_issue_return_and_exact_balance(client):
    row=opening(client,'1.125',minimum='0',target='2')
    row=act(client,row,'issue',lot_id=lot(row),quantity='0.025',reference='TEST-ISSUE',recipient='虚构办公室')
    issue=row['data']['history'][-1]['id'];assert balance(client,row)=='1.1'
    row=act(client,row,'return',issue_id=issue,quantity='0.015',reference='TEST-RETURN')
    assert balance(client,row)=='1.115'
    act(client,row,'return',409,issue_id=issue,quantity='0.011',reference='TEST-TOO-MUCH')
    assert get(client,row)==row


def test_consumable_receipt_posts_stock_and_consumed_units_block_supplier_return(client):
    stock=proof(client,item(client));p=ordered(client,quantity='2',category='consumable')
    p=receive(client,p,'2',assets=[],stock_id=stock['id'],stock_version=stock['version']);stock=get(client,stock)
    assert balance(client,stock)=='2'
    stock=act(client,stock,'issue',lot_id=lot(stock),quantity='1.75',reference='TEST-USE',recipient='虚构办公室')
    receipt=p['data']['procurement']['receipts'][0]
    operation(client,p,'return',409,receipt_id=receipt['id'],reference='TEST-SUPPLIER-RETURN',lines=[{'line_id':'computer','quantity':'0.5'}])
    assert balance(client,stock)=='0.25' and client.get(PURCHASE+p['id']).json()['purchase']==p


@pytest.mark.parametrize('value',['0','-1','0.0001','10001'])
def test_invalid_stock_quantities_are_rejected(client,value):
    row=proof(client,item(client))
    act(client,row,'opening',422,quantity=value,reference='TEST-INVALID',approval_reference='虚构核准')
    assert get(client,row)==row


def test_purchase_requires_explicit_stock_current_version_and_matching_unit(client):
    p=ordered(client,category='consumable');row=item(client)
    receive(client,p,assets=[],status=422)
    receive(client,p,assets=[],status=422,stock_id=row['id'])
    receive(client,p,assets=[],status=409,stock_id=row['id'],stock_version=99)
    wrong=item(client,unit='箱')
    receive(client,p,assets=[],status=409,stock_id=wrong['id'],stock_version=wrong['version'])
    foreign=ordered(client)
    receive(client,p,assets=[],status=404,stock_id=foreign['id'],stock_version=foreign['version'])
    receive(client,foreign,status=422,stock_id=row['id'],stock_version=row['version'])
    assert balance(client,row)=='0' and client.get(PURCHASE+p['id']).json()['purchase']==p


def test_original_intake_lot_cannot_borrow_from_other_lots(client):
    row=opening(client,'20');p=ordered(client,category='consumable')
    p=receive(client,p,'2',assets=[],stock_id=row['id'],stock_version=row['version']);row=get(client,row)
    purchased=row['data']['lots'][1]['id'];receipt=p['data']['procurement']['receipts'][0]
    row=act(client,row,'issue',lot_id=purchased,quantity='2',reference='TEST-ISSUE',recipient='虚构办公室')
    values={'receipt_id':receipt['id'],'reference':'TEST-RETURN','lines':[{'line_id':'computer','quantity':'1'}]}
    operation(client,p,'return',409,**values)
    operation(client,p,'correct-receipt',409,approval_reference='虚构验收更正批准',**values)
    assert balance(client,row)=='20'
    row=act(client,row,'return',issue_id=row['data']['history'][-1]['id'],quantity='1',reference='TEST-RETURN-ISSUE')
    p=operation(client,p,'correct-receipt',approval_reference='虚构验收更正批准',**values)
    assert balance(client,row)=='20' and len(p['data']['procurement']['receipt_corrections'])==1


def test_purchase_and_stock_replay_and_failure_are_atomic(client):
    row=item(client);p=ordered(client,category='consumable')
    body=cmd(p,occurred_on='2026-09-14',note='虚构验收入库',evidence_ids=p['data']['originals'],confirmed=True,
        reference='TEST-ATOMIC',lines=[{'line_id':'computer','accepted':'1','stock_id':row['id'],'stock_version':row['version']},
        {'line_id':'not-this-purchase','accepted':'1'}])
    post(client,PURCHASE+p['id']+'/receive',body,422)
    assert get(client,row)==row and client.get(PURCHASE+p['id']).json()['purchase']==p
    body['lines']=body['lines'][:1]
    done=post(client,PURCHASE+p['id']+'/receive',body)
    assert post(client,PURCHASE+p['id']+'/receive',body)==done
    assert balance(client,row)=='1' and len(get(client,row)['data']['lots'])==1
    body['key']=key();body['version']=done['version']
    post(client,PURCHASE+p['id']+'/receive',body,409)


def test_count_requires_separate_approval_and_blocks_movements(client):
    row=opening(client,'3');p=ordered(client,category='consumable')
    row=act(client,row,'count',reference='TEST-COUNT',lot_id=lot(row),counted='1')
    assert balance(client,row)=='3'
    act(client,row,'issue',409,reference='TEST-ISSUE',lot_id=lot(row),quantity='1',recipient='虚构办公室')
    receive(client,p,assets=[],stock_id=row['id'],stock_version=row['version'],status=409)
    row=act(client,row,'resolve-count',approval_reference='虚构盘亏核准')
    assert balance(client,row)=='1' and row['data']['count']['status']=='resolved'
    row=act(client,row,'count',reference='TEST-COUNT-2',lot_id=lot(row),counted='8')
    row=act(client,row,'cancel-count',approval_reference='虚构盘点撤销')
    assert balance(client,row)=='1' and row['data']['count_history'][0]['status']=='resolved'


def test_config_changes_are_audited_and_opening_is_not_repeatable(client):
    row=opening(client,'1')
    act(client,row,'opening',409,quantity='1',reference='TEST-AGAIN',approval_reference='不应重复期初')
    act(client,row,'configure',422,minimum='5',target='2',location='测试库房')
    row=act(client,row,'configure',minimum='0',target='5',location='测试新库房')
    change=row['data']['history'][-1]
    assert change['previous_settings']['minimum']=='2' and change['settings']['minimum']=='0'
    assert row['data']['replenishment']['status']=='closed'


def test_stock_is_not_generic_admin_record_and_needs_csrf(client):
    row=item(client)
    assert not any(r['id']==row['id'] for r in client.get('/api/admin/records').json())
    post(client,'/api/admin/records/'+row['id']+'/approve',cmd(row,note='不能绕过库存办理',confirmed=True),404)
    token=client.headers.pop('x-csrf-token')
    post(client,BASE,{'key':key(),'code':'TEST-FAIL'},403)
    client.headers['x-csrf-token']=token


def test_stock_evidence_tampering_and_foreign_originals_rejected(client,setup):
    row=opening(client,'2');other=proof(client,item(client));service=setup[1].state.domains['people_admin']
    act(client,row,'issue',404,lot_id=lot(row),quantity='1',reference='TEST-ISSUE',recipient='虚构办公室',evidence_ids=other['data']['originals'])
    from core.store import encoded
    with service.admin.connect() as db:
        original=service.admin.get(row['data']['originals'][0],db);value=deepcopy(original['data']);value['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(value),original['id']))
    act(client,row,'issue',409,lot_id=lot(row),quantity='1',reference='TEST-ISSUE',recipient='虚构办公室')
    assert balance(client,row)=='2'


def test_low_stock_replenishment_creates_real_draft_and_receipt_closes_task(client):
    row=opening(client,'1',minimum='2',target='3');task=row['data']['replenishment']['id']
    row=act(client,row,'replenish',reference='TEST-REPLENISH',quantity='2',code='TEST-REPLENISH-ORDER',
        due='2026-09-20',estimated_unit_price='10',approval_reference='虚构补货建单确认')
    assert row['data']['replenishment']['status']=='open'
    pid=row['data']['replenishment']['purchase_ids'][0];p=client.get(PURCHASE+pid).json()['purchase']
    assert p['data']['status']=='requested' and p['data']['procurement']['stock_bindings']=={'stock':row['id']}
    originals=client.get(PURCHASE+pid).json()['originals'];assert len(originals)==1
    act(client,row,'replenish',409,reference='TEST-REPEAT',quantity='2',code='TEST-REPEAT-ORDER',
        due='2026-09-20',estimated_unit_price='10',approval_reference='重复不能建单')
    p=operation(client,p,'quotes',supplier='测试供应商',reference='TEST-Q',valid_until='2026-09-30',prices=[{'line_id':'stock','unit_price':'10'}])
    p=operation(client,p,'select',quote_id=p['data']['procurement']['quotes'][0]['id'],selection_reason='虚构选用依据')
    p=operation(client,p,'approve',approval_reference='虚构采购批准')
    p=operation(client,p,'order',reference='TEST-O',due='2026-09-20')
    p=operation(client,p,'receive',reference='TEST-R',lines=[{'line_id':'stock','accepted':'2','stock_id':row['id'],'stock_version':row['version']}])
    row=get(client,row)
    assert balance(client,row)=='3' and row['data']['replenishment']['status']=='closed'
    row=act(client,row,'issue',lot_id=row['data']['lots'][1]['id'],quantity='2',reference='TEST-USE-AGAIN',recipient='虚构办公室')
    assert row['data']['replenishment']['id']!=task and row['data']['replenishment_history'][0]['id']==task


def test_low_stock_reminders_read_does_not_close_and_new_episode_reopens(client,setup):
    row=opening(client,'1');reminders=post(client,'/api/reminders/admin/refresh',{})
    reminder=next(r for r in reminders if r['data']['source_type']=='stock' and r['data']['case_id']==row['id'])
    post(client,'/api/reminders/admin/'+reminder['id']+'/action',cmd(reminder,action='read'),404)
    read=post(client,'/api/reminders/admin/'+reminder['id']+'/action?source=stock',cmd(reminder,action='read'))
    assert read['data']['status']=='open' and not read['data']['unread']
    row=act(client,row,'count',reference='TEST-COUNT',lot_id=lot(row),counted='3')
    row=act(client,row,'resolve-count',approval_reference='虚构盘盈确认')
    closed=post(client,'/api/reminders/admin/refresh',{})
    assert next(r for r in closed if r['id']==reminder['id'])['data']['status']=='closed'
    row=act(client,row,'issue',reference='TEST-ISSUE',lot_id=lot(row),quantity='2',recipient='虚构办公室')
    reopened=next(r for r in post(client,'/api/reminders/admin/refresh',{}) if r['id']==reminder['id'])
    assert reopened['data']['status']=='open' and reopened['data']['generation']==2
    setup[1].state.reminders.tick()
    assert not setup[1].state.reminders.failures


def test_legacy_receipts_require_explicit_net_stock_posting(client,setup):
    row=item(client);p=ordered(client,category='consumable');service=setup[1].state.domains['people_admin']
    # Simulate old persisted receipts, not a bypass offered by the live API.
    from core.store import encoded
    receipt_id=key();data=deepcopy(p['data']);data['status']='receiving'
    data['procurement']['receipts']=[{'id':receipt_id,'reference':'TEST-LEGACY','occurred_on':'2026-09-14',
        'evidence_ids':data['originals'],'actor':'admin','note':'虚构升级前验收',
        'lines':[{'line_id':'computer','accepted':'2','rejected':'0','asset_ids':[],'accepted_value':'200.00'}]}]
    with service.admin.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),p['id']))
    p=client.get(PURCHASE+p['id']).json()['purchase']
    assert balance(client,row)=='0'
    operation(client,p,'finish',409)
    operation(client,p,'return',409,receipt_id=receipt_id,reference='TEST-RETURN',lines=[{'line_id':'computer','quantity':'1'}])
    p=operation(client,p,'post-stock',receipt_id=receipt_id,line_id='computer',stock_id=row['id'],stock_version=row['version'])
    assert balance(client,row)=='2' and p['data']['procurement']['receipts'][0]==data['procurement']['receipts'][0]
    operation(client,p,'post-stock',409,receipt_id=receipt_id,line_id='computer',stock_id=row['id'],stock_version=get(client,row)['version'])
    assert operation(client,p,'finish')['data']['status']=='received'


def test_multi_line_same_sku_uses_one_current_snapshot_and_rolls_back_all(client):
    from tests.test_purchases import plan
    stock=item(client);p=plan(client,category='consumable')
    lines=[{**p['data']['procurement']['lines'][0],'line_id':code,'quantity':'1'} for code in ['a','b']]
    p=operation(client,p,'plan',purpose='虚构两个明细同一品目',budget='200',lines=lines)
    p=operation(client,p,'quotes',supplier='测试供应商',reference='TEST-QUOTES',valid_until='2026-09-30',prices=[{'line_id':v,'unit_price':'100'} for v in ['a','b']])
    p=operation(client,p,'select',quote_id=p['data']['procurement']['quotes'][-1]['id'],selection_reason='虚构选用')
    p=operation(client,p,'approve',approval_reference='虚构批准');p=operation(client,p,'order',reference='TEST-ORDER',due='2026-09-20')
    intake=[{'line_id':v,'accepted':'1','stock_id':stock['id'],'stock_version':stock['version']} for v in ['a','b']]
    bad=deepcopy(intake);bad[1]['accepted']='2'
    operation(client,p,'receive',409,reference='TEST-FAIL',lines=bad)
    assert get(client,stock)==stock
    p=operation(client,p,'receive',reference='TEST-OK',lines=intake)
    assert balance(client,stock)=='2' and len(get(client,stock)['data']['lots'])==2
    assert len(p['data']['procurement']['stock_postings'])==2


def test_old_stock_version_future_date_and_duplicate_reference_cannot_change_balance(client):
    row=opening(client,'3');before=row
    row=act(client,row,'issue',quantity='1',lot_id=lot(row),reference='TEST-ISSUE',recipient='虚构办公室')
    act(client,before,'issue',409,quantity='1',lot_id=lot(row),reference='TEST-STALE',recipient='虚构办公室')
    act(client,row,'issue',409,quantity='1',lot_id=lot(row),reference='TEST-ISSUE',recipient='虚构办公室')
    for day in ['2026-09-13','2026-09-15']:
        act(client,row,'issue',422,quantity='1',lot_id=lot(row),reference='TEST-DATE',recipient='虚构办公室',occurred_on=day)
    assert get(client,row)==row


def test_cancelled_replenishment_allows_replacement_without_closing_stock_task(client):
    row=opening(client,'1');values=dict(quantity='2',due='2026-09-20',estimated_unit_price='10',approval_reference='虚构补货核准')
    row=act(client,row,'replenish',reference='TEST-R1',code='TEST-P1',**values)
    pid=row['data']['replenishment']['purchase_ids'][0];p=client.get(PURCHASE+pid).json()['purchase']
    operation(client,p,'cancel')
    row=act(client,row,'replenish',reference='TEST-R2',code='TEST-P2',**values)
    assert row['data']['replenishment']['status']=='open' and len(row['data']['replenishment']['purchase_ids'])==2
    assert balance(client,row)=='1'


def test_replenishment_respects_purchase_limits_and_preserves_complete_reason(client):
    row=opening(client,'1',title='测'*120);note='虚构'*500
    row=act(client,row,'replenish',reference='TEST-LONG',code='TEST-LONG-PURCHASE',quantity='2',due='2026-09-20',
        estimated_unit_price='10',approval_reference='虚构补货核准',note=note)
    pid=row['data']['replenishment']['purchase_ids'][0];p=client.get(PURCHASE+pid).json()['purchase']['data']
    assert len(p['title'])==120 and len(p['note'])==500 and len(p['procurement']['purpose'])==500
    assert row['data']['history'][-1]['note']==note and p['procurement']['history'][-1]['note']==note


def test_stock_purchase_payment_archive_reopen_return_and_refund_are_connected(client):
    from tests.test_cashbook import confirmed,allocate,settle,check
    from tests.test_purchase_amendments import reopen,refresh
    row=proof(client,item(client));p=ordered(client,category='consumable')
    p=receive(client,p,'2',assets=[],stock_id=row['id'],stock_version=row['version']);p=operation(client,p,'finish')
    cash=allocate(client,confirmed(client),p)
    exceptions={'invoice_exception':'虚构无票核准','contract_exception':'虚构无需合同核准'}
    settle(client,p,**exceptions);p=operation(client,refresh(client,p),'archive')
    assert check(client,p)['settled_current'] and balance(client,row)=='2'
    row=get(client,row);row=act(client,row,'issue',reference='TEST-ISSUE',quantity='1',lot_id=lot(row),recipient='虚构办公室')
    reopen(client,p);p=refresh(client,p)
    receipt=p['data']['procurement']['receipts'][0]
    operation(client,p,'return',409,receipt_id=receipt['id'],reference='TEST-BLOCKED',lines=[{'line_id':'computer','quantity':'2'}])
    p=operation(client,p,'return',receipt_id=receipt['id'],reference='TEST-RETURN',lines=[{'line_id':'computer','quantity':'1'}])
    assert balance(client,row)=='0' and not check(client,p)['settled_current']
    p=operation(client,p,'waive',approval_reference='虚构退货后取消补送',lines=[{'line_id':'computer','quantity':'1'}]);p=operation(client,p,'finish')
    settle(client,p,409,**exceptions)
    refund=confirmed(client,direction='refund_in',parent_id=cash['id'],amount='100');allocate(client,refund,p,'100')
    settle(client,p,**exceptions);p=operation(client,refresh(client,p),'archive')
    assert check(client,p)['settled_current'] and check(client,p)['expected']=='100.00'
    assert get(client,row)['data']['replenishment']['status']=='open'


def test_production_mode_stock_cold_restore_continues_pending_count_and_replenishment(real,tmp_path):
    from deploy.recovery import backup,restore
    from tests.test_real_mode import connect
    c,app,root=real
    row=opening(c,'3',synthetic=False,code='STOCK001')
    row=act(c,row,'count',reference='COUNT001',lot_id=lot(row),counted='1')
    post(c,'/api/reminders/admin/refresh',{})
    archive=tmp_path/'stock.zip';backup(root,archive);target=tmp_path/'recovered';restore(archive,target)
    restored,newapp=connect(target)
    assert get(restored,row)==row and balance(restored,row)=='3'
    assert restored.get(BASE+'/'+row['id']+'/originals/'+row['data']['originals'][0]).content==b'Fictional stock evidence'
    act(restored,row,'issue',409,reference='ISSUE001',lot_id=lot(row),quantity='1',recipient='虚构办公室')
    row=act(restored,row,'resolve-count',approval_reference='虚构恢复后盘点核准')
    row=act(restored,row,'replenish',reference='REPL001',quantity='2',code='PURCHASE001',due='2026-09-20',estimated_unit_price='10',approval_reference='虚构补货批准')
    p=restored.get(PURCHASE+row['data']['replenishment']['purchase_ids'][0]).json()['purchase']
    assert p['data']['code']=='PURCHASE001' and balance(restored,row)=='1'
    reminders=post(restored,'/api/reminders/admin/refresh',{})
    assert next(v for v in reminders if v['data']['source_type']=='stock' and v['data']['step']=='low_stock')['data']['status']=='open'
    assert next(v for v in reminders if v['data']['source_type']=='stock' and v['data']['step']=='count')['data']['status']=='closed'
    assert (target/'admin/records.sqlite3').is_file() and not (target/'admin/test.sqlite3').exists()
