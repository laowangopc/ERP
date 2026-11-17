"""B-04 genuine local ledger, payable, paged bank matching and forensic export."""
from copy import deepcopy
from datetime import date,timedelta
from hashlib import sha256
from io import BytesIO
import base64
import json
from uuid import uuid4
from zipfile import ZipFile,ZIP_DEFLATED

def key():return str(uuid4())

def bank_journey(c,out,today):
 CASH='/api/finance-operations/entries';BANK='/api/finance-operations/bank';ACCOUNTS='/api/finance-operations/accounts';OB='/api/finance-operations/obligations'
 def post(path,body,expected=200):
  response=c.post(path,json=body);assert response.status_code==expected,(path,response.status_code,response.text[:600]);return response.json()
 def get(path):
  response=c.get(path);assert response.status_code==200,(path,response.status_code,response.text[:500]);return response.json()
 def command(row,**values):return dict(key=key(),version=row['version'],**values)
 def upload(base,row,name):
  raw=('FICTIONAL ONLY: '+name+'; not a real banking or professional record').encode('utf-8')
  response=c.post(base+'/'+row['id']+'/originals',content=raw,headers={'content-type':'application/octet-stream',
   'x-command-key':key(),'x-record-version':str(row['version']),'x-file-name':name+'.txt','x-change-reason':'fictional direct evidence'})
  assert response.status_code==200,(response.status_code,response.text[:500]);return response.json()
 def act(base,row,action,expected=200,**values):
  return post(base+'/'+row['id']+'/'+action,command(row,note='合成本人逐项核对原件，不调用银行或自动确认事实',confirmed=True,**values),expected)
 def register(tail):return post(ACCOUNTS,dict(key=key(),code='TEST-ACCOUNT-'+key()[:8],name='测试同名经营账户',bank='测试银行',tail=tail,
  currency='CNY',note='合成账户登记，不证明开户、余额或银行所有权',confirmed=True,synthetic=True))
 first_account=register('1234');other_account=register('5678')
 assert first_account['data']['name']==other_account['data']['name'] and first_account['id']!=other_account['id']
 def selection(account):return dict(account=account['data']['match_key'],account_id=account['id'],account_version=account['version'])
 party='测试应付供应商'
 def cash(account,reference):
  row=post(CASH,dict(key=key(),direction='payment',reference=reference,party=party,occurred_on=today,amount='100.00',
   purpose='合成已发生应付付款事实，非银行转账',synthetic=True,**selection(account)))
  row=upload(CASH,row,'fictional-cash-'+reference)
  return act(CASH,row,'confirm',occurred_on=today,evidence_ids=row['data']['originals'])
 first=cash(first_account,'TEST-CASH-A-'+key()[:8]);second=cash(first_account,'TEST-CASH-B-'+key()[:8])
 chosen=max((first,second),key=lambda r:r['id']);unused=second if chosen['id']==first['id'] else first
 foreign=cash(other_account,'TEST-FOREIGN-'+key()[:8])
 contract=post('/api/legal/intake',dict(key=key(),synthetic=True,text='【测试资料】\n合同名称：测试分期应付合同\n对方：'+party+'\n金额：123.45\n履约日期：'+today+'\n履约事项：测试分期付款'))
 contract=post('/api/legal/records/'+contract['id']+'/confirm',command(contract,title='测试分期应付合同',party=party,amount='123.45',due=today,obligation='测试分期付款',confirmed=True))
 payable=post(OB,dict(key=key(),synthetic=True,facts=dict(code='TEST-OB-'+key()[:8],title='测试合同分期应付',direction='payable',party=party,amount='123.45',currency='CNY',
  booked_on=today,basis_kind='contract',basis_id=contract['id'],basis_reference='',purpose='合成已核准分期往来',
  terms=[dict(key='first',title='测试第一期',due=today,amount='100.00'),dict(key='last',title='测试第二期',due=(date.fromisoformat(today)+timedelta(days=3)).isoformat(),amount='23.45')])) )
 payable=upload(OB,payable,'fictional-payable-contract-and-terms')
 def obligation(row):return get(OB+'/'+row['id'])
 def obligation_action(row,name,expected=200,**values):return act(OB,row,name,expected,occurred_on=today,evidence_ids=row['data']['originals'],**values)
 payable=obligation_action(payable,'confirm',source_fingerprint=obligation(payable)['basis']['fingerprint'])
 payable=obligation_action(payable,'followup',next_followup=(date.fromisoformat(today)+timedelta(days=1)).isoformat(),contact='测试联系人',outcome='合成已沟通分期安排，待核对结果')
 reminders=post('/api/reminders/finance/refresh',{})
 assert any(r['data'].get('source_type')=='obligation' and r['data'].get('case_id')==payable['id'] and r['data']['status']=='open' for r in reminders)
 payable=obligation_action(payable,'settle',entry_id=chosen['id'],entry_version=chosen['version'],amount='100.00',term_key='first')
 assert obligation(payable)['remaining']=='23.45'
 obligation_action(payable,'close',409,check_fingerprint=obligation(payable)['fingerprint'])
 reference_a='TEST-STATEMENT-1-'+key()[:8];reference_b='TEST-STATEMENT-2-'+key()[:8]
 csv='日期,流水号,对方,方向,金额,用途\n'+today+','+reference_a+','+party+',支出,100.00,测试分期付款一\n'+today+','+reference_b+','+party+',支出,23.45,测试分期付款二\n'
 raw=csv.encode('utf-8-sig')
 request=dict(key=key(),filename='fictional-statement.csv',encoding='utf-8-sig',content_base64=base64.b64encode(raw).decode('ascii'),
  mapping={'occurred_on':'日期','reference':'流水号','party':'对方','direction':'方向','amount':'金额','purpose':'用途'},synthetic=True,confirmed=True,**selection(first_account))
 before_entries=deepcopy(get(CASH));preview=post(BANK+'/preview',request)
 assert len(preview['rows'])==2 and not preview['errors'] and get(BANK+'/imports')==[] and get(CASH)==before_entries
 batch=post(BANK+'/imports',request);assert post(BANK+'/imports',request)==batch
 post(BANK+'/imports',{**request,'key':key()},409)
 assert get(CASH)==before_entries
 def detail():return get(BANK+'/imports/'+batch['id'])
 def bankrow(identifier):return next(r for r in detail()['rows'] if r['id']==identifier)
 def rowact(row,name,expected=200,**values):return act(BANK+'/rows',row,name,expected,**values)
 def close(expected=200):
  d=detail();return act(BANK+'/imports',d['batch'],'close',expected,check_fingerprint=d['fingerprint'])
 downloaded=c.get(BANK+'/imports/'+batch['id']+'/original');assert downloaded.status_code==200 and downloaded.content==raw
 close(409);r1,r2=detail()['rows'];assert r1['data']['facts']['reference']==reference_a and r2['data']['facts']['reference']==reference_b
 rowact(r1,'match',409,entry_id=foreign['id'],entry_version=foreign['version'],difference_reason='同名不能代替同一账户')
 endpoint=BANK+'/rows/'+r1['id']+'/candidate-page'
 first_page=c.get(endpoint,params={'offset':0,'limit':1,'query':''});second_page=c.get(endpoint,params={'offset':1,'limit':1,'query':''})
 assert first_page.status_code==second_page.status_code==200
 first_page,second_page=first_page.json(),second_page.json()
 assert first_page['total']==second_page['total']==2 and first_page['has_next'] and second_page['has_previous'] and not second_page['has_next']
 assert second_page['items'][0]['entry']['id']==chosen['id']
 search=c.get(endpoint,params={'offset':0,'limit':1,'query':chosen['data']['facts']['reference']});assert search.status_code==200
 assert search.json()['total']==1 and search.json()['items'][0]['entry']['id']==chosen['id']
 invalid=command(r1,note='合成不得用未展示候选代替本人选择',confirmed=True,entry_id=chosen['id'],entry_version=chosen['version'],amount='100.00',
  difference_reason='合成已核对银行与内部编号对应',selection_token=first_page['selection_token'])
 post(BANK+'/rows/'+r1['id']+'/match-page',invalid,409)
 selected={**invalid,'key':key(),'selection_token':second_page['selection_token']}
 r1=post(BANK+'/rows/'+r1['id']+'/match-page',selected);assert post(BANK+'/rows/'+r1['id']+'/match-page',selected)==r1
 close(409)
 r2=rowact(r2,'create-entry',direction='payment',purpose='合成本人依据原CSV建立第二笔付款草稿')
 created=get(CASH+'/'+r2['data']['draft_entry_id'])['entry'];assert created['data']['status']=='draft'
 assert created['data']['bank_origin']['row_id']==r2['id'] and created['data']['facts']['account_id']==first_account['id']
 rowact(r2,'match',409,entry_id=created['id'],entry_version=created['version'])
 created=act(CASH,created,'confirm',occurred_on=today,evidence_ids=created['data']['originals'])
 r2=rowact(r2,'match',entry_id=created['id'],entry_version=created['version'])
 payable=obligation_action(payable,'settle',entry_id=created['id'],entry_version=created['version'],amount='23.45',term_key='last')
 payable=obligation_action(payable,'close',check_fingerprint=obligation(payable)['fingerprint']);assert obligation(payable)['closed_current'] and obligation(payable)['remaining']=='0.00'
 batch=close();assert detail()['closed_current'] and detail()['totals']['matched']=='123.45' and detail()['totals']['pending']=='0.00'
 reminders=post('/api/reminders/finance/refresh',{})
 assert all(r['data']['status']=='closed' for r in reminders if r['data'].get('source_type')=='obligation' and r['data'].get('case_id')==payable['id'])
 rowact(r1,'unmatch',409)
 from core.archive_verify import verify
 def archive(name):
  response=c.get(BANK+'/imports/'+batch['id']+'/archive');assert response.status_code==200,(response.status_code,response.text[:500])
  assert response.headers['x-content-sha256']==sha256(response.content).hexdigest()
  path=out/name;path.write_bytes(response.content);proof=verify(path)
  assert proof['result']=='PASS' and proof['bank_import_id']==batch['id'] and proof['rows']==2 and proof['totals']['matched']=='123.45'
  with ZipFile(BytesIO(response.content)) as z:
   files={n:z.read(n) for n in z.namelist()};assert z.testzip() is None
  assert raw in files.values()
  assert not any(n.startswith('finance/cash_entry/'+unused['id']+'/') or n.startswith('finance/cash_entry/'+foreign['id']+'/') for n in files)
  return response.content,proof
 old_zip,old_proof=archive('bank-first-closed.zip')
 original_snapshot=deepcopy(created['data']['account_snapshot'])
 first_account=act(ACCOUNTS,first_account,'rename',name='测试改名后经营账户')
 first_account=act(ACCOUNTS,first_account,'pause')
 assert detail()['closed_current'] and obligation(payable)['closed_current']
 assert get(CASH+'/'+created['id'])['entry']['data']['account_snapshot']==original_snapshot
 post(CASH,dict(key=key(),direction='payment',reference='TEST-PAUSED-'+key()[:8],party=party,occurred_on=today,amount='1',purpose='合成停用账户不得新增',synthetic=True,**selection(first_account)),409)
 first_account=act(ACCOUNTS,first_account,'resume')
 batch=act(BANK+'/imports',detail()['batch'],'reopen')
 assert not detail()['closed_current'] and c.get(BANK+'/imports/'+batch['id']+'/archive').status_code==409
 before_row=deepcopy(bankrow(r1['id']));r1=rowact(before_row,'unmatch')
 rowact(before_row,'match',409,entry_id=chosen['id'],entry_version=chosen['version'],difference_reason='旧页面不能重放新确认')
 fresh_page=c.get(endpoint,params={'offset':0,'limit':1,'query':chosen['data']['facts']['reference']});assert fresh_page.status_code==200
 fresh_page=fresh_page.json();assert fresh_page['total']==1
 r1=post(BANK+'/rows/'+r1['id']+'/match-page',command(r1,note='合成重开后重新核对候选及原CSV',confirmed=True,
  entry_id=chosen['id'],entry_version=chosen['version'],amount='100.00',difference_reason='合成银行与内部编号对应已核对',selection_token=fresh_page['selection_token']))
 batch=close();assert detail()['closed_current'] and obligation(payable)['closed_current']
 new_zip,new_proof=archive('bank-rechecked-closed.zip')
 assert (out/'bank-first-closed.zip').read_bytes()==old_zip and old_zip!=new_zip
 with ZipFile(BytesIO(new_zip)) as z:files={n:z.read(n) for n in z.namelist()}
 manifest=json.loads(files.pop('manifest.json'))
 original_path=next(n for n,v in files.items() if n.startswith('finance/bank_import/'+batch['id']+'/') and v==raw)
 files[original_path]=raw.replace(b'100.00',b'100.01')
 assert files[original_path]!=raw
 manifest['files']={n:{**manifest['files'].get(n,{}),'size':len(v),'sha256':sha256(v).hexdigest()} for n,v in files.items()}
 changed=out/'bank-rehashed-CSV-tamper.zip'
 with ZipFile(changed,'w',ZIP_DEFLATED) as z:
  for n,v in files.items():z.writestr(n,v)
  z.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False).encode('utf-8'))
 try:verify(changed)
 except ValueError:pass
 else:raise AssertionError('Rehashed CSV changes must fail business verification')
 result=dict(status='PASS',same_display_name_different_account_guard=True,contract_backed_two_term_payable=True,
  payable_partial_and_followup=True,payable_remaining='0.00',payable_closed=True,preview_and_import_do_not_create_money=True,
  duplicate_import_blocked=True,original_CSV_unchanged=True,explicit_candidate_pagination=True,search_and_scoped_selection=True,
  not_displayed_candidate_blocked=True,identical_selection_replay=True,unconfirmed_generated_draft_blocked=True,
  statement_draft_confirmed_by_owner=True,matched_amount='123.45',batch_closed=True,account_rename_pause_preserve_history=True,
  paused_account_new_entry_blocked=True,explicit_reopen_rematch_reclose=True,old_archive_unchanged=True,
  bounded_export_excludes_unrelated_cash=True,rehashed_CSV_tamper_blocked=True,archives=[old_proof,new_proof],
  bank_import_id=batch['id'],obligation_id=payable['id'],account_id=first_account['id'],real_bank_connection=False,actual_transfer=False,
  real_model_calls=0,professional_approval_verified=False)
 (out/'bank-payable-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
 return result


