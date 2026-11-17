"""Actual HTTP procurement-to-ledger-to-SOP archive, only fictional material."""
from copy import deepcopy
from datetime import date,timedelta
from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4
from zipfile import ZipFile,ZIP_DEFLATED

PURCHASE='/api/admin/purchases/'
CASH='/api/finance-operations/entries'
RECON='/api/finance-operations/purchases/'
WF='/api/workflows/admin'
STEPS=('record','selection','approval','order','delivery','posting','financial','archive')

def key():return str(uuid4())

def procurement(c,out,today):
 def post(path,body,expected=200):
  response=c.post(path,json=body)
  assert response.status_code==expected,(path,response.status_code,response.text[:700])
  return response.json()
 def get(path):
  response=c.get(path);assert response.status_code==200,(path,response.status_code,response.text[:500])
  return response.json()
 def command(row,**values):return dict(key=key(),version=row['version'],**values)
 def upload(base,row,name):
  raw=('FICTIONAL SYNTHETIC BUSINESS EVIDENCE: '+name+'; no real signature, payment, document or approval').encode('utf-8')
  response=c.post(base+row['id']+'/originals',content=raw,headers={
   'content-type':'application/octet-stream','x-command-key':key(),'x-record-version':str(row['version']),
   'x-file-name':name+'.txt','x-change-reason':'fictional owner evidence only'})
  assert response.status_code==200,(base,response.status_code,response.text[:500])
  return response.json()
 def current(row):return get(PURCHASE+row['id'])['purchase']
 def operation(row,action,expected=200,**values):
  return post(PURCHASE+row['id']+'/'+action,command(row,occurred_on=today,note='合成本人对照原件登记，无外部下单或付款',
   evidence_ids=row['data']['originals'][-1:],confirmed=True,**values),expected)
 def options(row,kind):
  response=c.get(PURCHASE+row['id']+'/reference-options',params={'kind':kind})
  assert response.status_code==200;return response.json()['items']
 def link(row,source,expected=200,amount='123.45'):
  return operation(row,'link',expected,reference_kind=source['kind'],reference_id=source['id'],
   source_fingerprint=source['fingerprint'],allocated_amount=amount)
 def flow_action(row,action,expected=200,**values):
  return post(WF+'/cases/'+row['id']+'/action',command(row,action=action,confirmed=True,
   note='合成用户对照实际台账核对，不代为批准或再次办理',source_fingerprint=row['business_check']['fingerprint'],**values),expected)
 def flow_current(row):return get(WF+'/cases/'+row['id'])
 def observe(row,step,expected=200):
  return flow_action(flow_current(row),'complete_step',expected,step=step,evidence=[{'description':'合成人工对照本次原台账及直接原件'}])
 def cash_action(row,action,expected=200,**values):
  return post(CASH+'/'+row['id']+'/'+action,command(row,occurred_on=today,note='合成已发生资金事实的人工登记，不调用银行',
   evidence_ids=row['data']['originals'],confirmed=True,**values),expected)
 def financial(row):return get(RECON+row['id'])
 def reconcile(row,expected=200):
  return post(RECON+row['id']+'/reconcile',command(row,occurred_on=today,note='合成采购、合同、票据及付款逐项核对',
   evidence_ids=row['data']['originals'],confirmed=True,check_fingerprint=financial(row)['fingerprint']),expected)

 row=post('/api/admin/records',dict(key=key(),code='TEST-PROCURE-'+key()[:8],category='purchase',
  title='测试合同票据付款入库全链采购',due=(date.fromisoformat(today)+timedelta(days=10)).isoformat(),amount='123.45',note='合成联测采购，非真实业务',synthetic=True))
 row=upload(PURCHASE,row,'fictional-procurement-basis')
 line_values=[dict(line_id='asset',description='测试办公设备',specification='合成设备规格',category='asset',quantity='1',unit='台',estimated_unit_price='100.00'),
  dict(line_id='consumable',description='测试办公耗材',specification='合成耗材规格',category='consumable',quantity='1',unit='包',estimated_unit_price='3.45'),
  dict(line_id='service',description='测试安装服务',specification='合成服务内容',category='service',quantity='1',unit='次',estimated_unit_price='20.00')]
 row=operation(row,'plan',purpose='合成办公设备、耗材和安装服务',budget='130.00',lines=line_values)
 receipts=options(row,'receipt');assert len(receipts)==1 and receipts[0]['total']=='123.45'
 invoice=receipts[0];party=invoice['party']
 link(row,invoice,409)
 definition=next(r['definition'] for r in get(WF+'/linked-templates') if r['definition']['code']=='B-10-LINKED')
 assert tuple(step['key'] for step in definition['steps'])==STEPS
 template=post(WF+'/templates',dict(key=key(),definition=definition))
 template=post(WF+'/templates/'+template['id']+'/action',command(template,action='publish',confirmed=True,note='仅本次合成联测核准模板'))
 flow=post(WF+'/cases',dict(key=key(),template_id=template['id'],title='测试完整采购闭环',subject_id=row['id'],materials={},synthetic=True))
 flow=observe(flow,'record');observe(flow,'selection',409)
 row=operation(row,'quotes',supplier=party,reference='TEST-QUOTE-'+key()[:8],valid_until=(date.fromisoformat(today)+timedelta(days=30)).isoformat(),
  prices=[{'line_id':line['line_id'],'unit_price':line['estimated_unit_price']} for line in line_values])
 row=operation(row,'select',quote_id=row['data']['procurement']['quotes'][0]['id'],selection_reason='合成比较价格、服务和交期后选择')
 flow=observe(flow,'selection');observe(flow,'approval',409)
 row=operation(row,'approve',approval_reference='TEST-HUMAN-APPROVAL-'+key()[:8]);flow=observe(flow,'approval')
 row=operation(row,'order',reference='TEST-ORDER-'+key()[:8],due=(date.fromisoformat(today)+timedelta(days=5)).isoformat());flow=observe(flow,'order')
 text='【测试资料】\n合同名称：测试采购全链合同\n对方：'+party+'\n金额：123.45\n履约日期：'+today+'\n履约事项：交付测试设备耗材和服务'
 contract=post('/api/legal/intake',dict(key=key(),text=text,synthetic=True))
 contract=post('/api/legal/records/'+contract['id']+'/confirm',command(contract,title='测试采购全链合同',party=party,amount='123.45',due=today,obligation='交付测试设备耗材和服务',confirmed=True))
 source=next(s for s in options(row,'contract') if s['id']==contract['id'])
 row=link(row,source);link(row,invoice,409,amount='123.46');row=link(row,invoice);link(row,invoice,409,amount='0.01')
 assert len(row['data']['procurement']['references'])==2
 assert all(v['current'] for v in get(PURCHASE+row['id'])['reference_checks'])
 stock=post('/api/admin/stock',dict(key=key(),code='TEST-STOCK-'+key()[:8],title='测试采购耗材',specification='合成耗材规格',
  unit='包',location='测试库房',minimum='0',target='2',synthetic=True,confirmed=True))
 stock=upload('/api/admin/stock/',stock,'fictional-stock-basis')
 row=operation(row,'receive',reference='TEST-DELIVERY-1-'+key()[:8],lines=[
  dict(line_id='asset',accepted='1',rejected='0',assets=[dict(code='TEST-ASSET-'+key()[:8],location='测试库房',serial='TEST-SERIAL-'+key()[:8])]),
  dict(line_id='consumable',accepted='1',rejected='0',assets=[],stock_id=stock['id'],stock_version=stock['version'])])
 operation(row,'finish',409);observe(flow,'delivery',409)
 row=operation(row,'receive',reference='TEST-DELIVERY-2-'+key()[:8],lines=[dict(line_id='service',accepted='1',rejected='0',assets=[])])
 row=operation(row,'finish');assert row['data']['status']=='received'
 flow=observe(flow,'delivery');flow=observe(flow,'posting');observe(flow,'financial',409)
 stock_view=get('/api/admin/stock/'+stock['id']);assert stock_view['quantity']=='1'
 asset_id=next(line['asset_ids'][0] for r in row['data']['procurement']['receipts'] for line in r['lines'] if line['line_id']=='asset')
 asset=get('/api/admin/assets/'+asset_id)['asset']
 assert asset['data']['status']=='available' and asset['data']['purchase_source']['purchase_id']==row['id']
 operation(row,'archive',409)
 account=post('/api/finance-operations/accounts',dict(key=key(),code='TEST-ACCOUNT-'+key()[:8],name='测试采购付款账户',
  bank='测试银行',tail='1234',currency='CNY',note='合成账户资料，不证明银行账户归属或资金余额',confirmed=True,synthetic=True))
 def payment(amount,reference):
  cash=post(CASH,dict(key=key(),direction='payment',account=account['data']['match_key'],account_id=account['id'],account_version=account['version'],
   reference=reference,party=party,occurred_on=today,amount=amount,purpose='合成已发生采购付款，非自动银行转账',synthetic=True))
  cash=upload(CASH+'/',cash,'fictional-bank-'+reference)
  return cash_action(cash,'confirm')
 first_cash=payment('100.00','TEST-PAYMENT-1-'+key()[:8]);row=current(row)
 first_cash=cash_action(first_cash,'allocate',purchase_id=row['id'],purchase_version=row['version'],amount='100.00')
 assert financial(row)['difference']=='23.45';reconcile(current(row),409)
 second_cash=payment('23.45','TEST-PAYMENT-2-'+key()[:8]);row=current(row)
 second_cash=cash_action(second_cash,'allocate',purchase_id=row['id'],purchase_version=row['version'],amount='23.45')
 assert financial(row)['net_paid']=='123.45' and financial(row)['difference']=='0.00'
 reconciliation=reconcile(current(row));assert reconciliation['kind']=='purchase_reconciliation'
 row=current(row);assert financial(row)['settled_current']
 flow=observe(flow,'financial');observe(flow,'archive',409)
 row=operation(row,'archive');assert row['data']['status']=='archived'
 flow=observe(flow,'archive');flow=flow_action(flow,'close');assert flow['business_check']['closed_current']
 from core.purchase_archive_verify import verify
 def save_archive(flow,name):
  response=c.get(WF+'/cases/'+flow['id']+'/archive');assert response.status_code==200,(response.status_code,response.text[:500])
  assert response.headers['x-content-sha256']==sha256(response.content).hexdigest()
  path=out/name;path.write_bytes(response.content);proof=verify(path)
  assert proof['result']=='PASS' and proof['purchase_id']==row['id'] and proof['workflow_id']==flow['id']
  assert proof['professional_approval_verified'] is False
  return response.content,proof
 original_zip,original_proof=save_archive(flow,'procurement-first-closed.zip')
 before=deepcopy(flow['data'])
 contract=post('/api/legal/records/'+contract['id']+'/reschedule',command(contract,due=(date.fromisoformat(today)+timedelta(days=3)).isoformat(),reason='合成只调整提醒，不修改约定'))
 still=flow_current(flow);assert still['data']==before and still['business_check']['closed_current']
 assert financial(row)['settled_current']
 successor=post('/api/legal/intake',dict(key=key(),text=text+'\n修订：合成新版合同约定说明。',synthetic=True,previous_id=contract['id']))
 successor=post('/api/legal/records/'+successor['id']+'/confirm',command(successor,title='测试采购全链合同修订版',party=party,amount='123.45',due=today,obligation='交付测试设备耗材和服务',confirmed=True))
 changed=flow_current(flow);assert changed['data']==before and not changed['business_check']['closed_current'] and changed['business_check']['stale_steps']
 assert not financial(row)['settled_current']
 refused=c.get(WF+'/cases/'+flow['id']+'/archive');assert refused.status_code==409
 assert (out/'procurement-first-closed.zip').read_bytes()==original_zip
 row=current(row)
 post(RECON+row['id']+'/reopen',command(row,occurred_on=today,note='合成来源已变，明确重开财务核对',evidence_ids=row['data']['originals'],confirmed=True))
 row=current(row);old_link=next(r for r in row['data']['procurement']['references'] if r['source']['kind']=='contract' and r['status']=='active')
 row=operation(row,'unlink',link_id=old_link['id'])
 new_source=next(s for s in options(row,'contract') if s['id']==successor['id']);row=link(row,new_source)
 reconcile(current(row));row=operation(current(row),'archive')
 stale=flow_current(flow);stale_keys=stale['business_check']['stale_steps'];assert stale_keys
 first_stale=next(step for step in STEPS if step in stale_keys)
 flow=flow_action(stale,'reopen');flow=flow_action(flow,'reopen_step',step=first_stale)
 for step in STEPS[STEPS.index(first_stale):]:flow=observe(flow,step)
 flow=flow_action(flow,'close');assert flow['business_check']['closed_current']
 assert any(v['status']=='removed' and v['source']['id']==contract['id'] for v in row['data']['procurement']['references'])
 replacement_zip,replacement_proof=save_archive(flow,'procurement-rechecked-closed.zip')
 assert original_zip!=replacement_zip and (out/'procurement-first-closed.zip').read_bytes()==original_zip
 with ZipFile(BytesIO(replacement_zip)) as archive:
  files={name:archive.read(name) for name in archive.namelist()}
 manifest=json.loads(files.pop('manifest.json'))
 cash_path=next(name for name in files if name.startswith('finance/cash_entry/') and name.endswith('/record.json') and '/originals/' not in name)
 cash=json.loads(files[cash_path]);cash['data']['facts']['amount']='100.01'
 files[cash_path]=json.dumps(cash,ensure_ascii=False).encode('utf-8')
 manifest['files']={name:{**manifest['files'].get(name,{}),'size':len(raw),'sha256':sha256(raw).hexdigest()} for name,raw in files.items()}
 tampered=out/'procurement-rehashed-cash-tamper.zip'
 with ZipFile(tampered,'w',ZIP_DEFLATED) as archive:
  for name,raw in files.items():archive.writestr(name,raw)
  archive.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False).encode('utf-8'))
 try:verify(tampered)
 except ValueError:pass
 else:raise AssertionError('Rehashed changed cash facts must fail semantic verification')
 result=dict(status='PASS',native_receipt_uploaded_confirmed_archived=True,contract_and_invoice_linked_without_exceptions=True,
  asset_consumable_service_lines=3,partial_delivery_blocked=True,asset_intake_and_stock_posted=True,
  registered_account=True,payment_parts=['100.00','23.45'],underpayment_blocked=True,net_paid='123.45',
  all_eight_SOP_stages=True,first_closeout=True,reminder_only_change_preserves_closure=True,
  agreement_replacement_invalidates_old_closure=True,old_archive_download_blocked_when_stale=True,
  explicit_financial_and_SOP_recheck_restores_closure=True,old_snapshot_unchanged=True,
  rehashed_cash_semantic_tamper_blocked=True,archives=[original_proof,replacement_proof],
  purchase_id=row['id'],workflow_id=flow['id'],invoice_id=invoice['id'],account_id=account['id'],
  professional_approval_verified=False,actual_bank_transfer=False,external_order=False,real_model_calls=0)
 (out/'procurement-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
 return result


