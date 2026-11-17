"""Fictional statement import, deliberate matching, no bank access or transfers."""
import base64
from copy import deepcopy
import pytest
from tests.test_flows import key, cmd, post
from tests.test_cashbook import confirmed, action, CASH
from tests.test_real_mode import real

BANK='/api/finance-operations/bank'
CSV='日期,流水号,对方,方向,金额,用途\n2026-09-14,BANK-001,测试供应商甲,支出,200.00,采购办公用品\n'
MAPPING={'occurred_on':'日期','reference':'流水号','party':'对方','direction':'方向','amount':'金额','purpose':'用途'}


def body(content=CSV, **changes):
    return {'key':key(),'account':'测试经营账户','filename':'测试银行流水.csv','encoding':'utf-8-sig',
        'content_base64':base64.b64encode(content.encode('utf-8')).decode(), 'mapping':MAPPING,
        'synthetic':True,'confirmed':True,**changes}


def imported(c, content=CSV, **changes):return post(c,BANK+'/imports',body(content,**changes))
def detail(c,b):
    r=c.get(BANK+'/imports/'+b['id']);assert r.status_code==200,r.text;return r.json()
def row(c,b):return detail(c,b)['rows'][0]
def change(c,r,name,status=200,**kw):return post(c,BANK+'/rows/'+r['id']+'/'+name,cmd(r,note='虚构流水已逐项核对',confirmed=True,**kw),status)
def close(c,b,status=200,**kw):
    d=detail(c,b)
    return post(c,BANK+'/imports/'+b['id']+'/close',cmd(d['batch'],note='虚构整批流水核对完成',confirmed=True,check_fingerprint=d['fingerprint'],**kw),status)


def test_import_preview_retains_original_and_does_not_create_money(client,setup):
    request=body();preview=post(client,BANK+'/preview',request)
    assert preview['rows'][0]['facts']['amount']=='200.00' and not preview['errors']
    assert client.get(BANK+'/imports').json()==[]
    b=post(client,BANK+'/imports',request);d=detail(client,b)
    assert d['rows'][0]['data']['status']=='pending'
    assert client.get(CASH).json()==[]
    original=d['original'];r=client.get(BANK+'/imports/'+b['id']+'/original')
    assert r.content==CSV.encode('utf-8') and original['size']==len(r.content)
    assert post(client,BANK+'/imports',request)['id']==b['id']
    imported_body=body();post(client,BANK+'/imports',imported_body,409)


def test_match_confirm_close_reopen_and_void_guard(client):
    cash=confirmed(client,reference='BANK-001');b=imported(client);r=row(client,b)
    candidates=client.get(BANK+'/rows/'+r['id']+'/candidates').json()
    assert candidates[0]['entry']['id']==cash['id'] and candidates[0]['differences']==[]
    r=change(client,r,'match',entry_id=cash['id'],entry_version=cash['version'])
    b=close(client,b);assert detail(client,b)['closed_current']
    action(client,cash,'void',409)
    change(client,r,'unmatch',409)
    b=post(client,BANK+'/imports/'+b['id']+'/reopen',cmd(b,note='虚构重新核对',confirmed=True))
    r=change(client,r,'unmatch');action(client,cash,'void')
    assert r['data']['history'][-1]['before']['match']['entry_id']==cash['id']
    assert not detail(client,b)['closed_current']


def test_from_statement_create_draft_then_confirm_and_match(client):
    b=imported(client);r=row(client,b)
    r=change(client,r,'create-entry',direction='payment',purpose='虚构办公采购')
    cash=client.get(CASH+'/'+r['data']['draft_entry_id']).json()['entry']
    assert cash['data']['status']=='draft' and cash['data']['bank_origin']['row_id']==r['id']
    ref=cash['data']['originals'][0]
    assert client.get(CASH+'/'+cash['id']+'/originals/'+ref).content==CSV.encode('utf-8')
    change(client,r,'match',409,entry_id=cash['id'],entry_version=cash['version'])
    cash=action(client,cash,'confirm');r=change(client,r,'match',entry_id=cash['id'],entry_version=cash['version'])
    close(client,b);change(client,r,'create-entry',409,direction='payment',purpose='重复登记')


@pytest.mark.parametrize('alter',[{'amount':'199'},{'account':'另一个账户'},{'direction':'receipt'}])
def test_amount_account_direction_mismatch_cannot_be_waived(client,alter):
    cash=confirmed(client,reference='BANK-001',**alter);b=imported(client)
    change(client,row(client,b),'match',409,entry_id=cash['id'],entry_version=cash['version'],difference_reason='不能豁免金额方向和账户')


def test_difference_explanation_versions_exclusion_and_restore(client):
    cash=confirmed(client,reference='OTHER-001',party='测试供应商别名');b=imported(client);r=row(client,b)
    change(client,r,'match',409,entry_id=cash['id'],entry_version=cash['version'])
    r=change(client,r,'match',entry_id=cash['id'],entry_version=cash['version'],difference_reason='凭据使用供应商别名及内部编号，已核对')
    r=change(client,r,'unmatch');r=change(client,r,'exclude',reason='虚构非本次业务范围，保留原始流水')
    b=close(client,b);assert detail(client,b)['totals']['excluded']=='200.00'
    b=post(client,BANK+'/imports/'+b['id']+'/reopen',cmd(b,note='虚构恢复核对',confirmed=True))
    old=deepcopy(r);r=change(client,r,'restore');change(client,old,'exclude',409,reason='旧版本不能办理')
    close(client,b,409)


def test_overlapping_statements_reuse_rows_and_reject_changed_transaction(client):
    b=imported(client);r=row(client,b)
    other=imported(client,CSV+'2026-09-14,BANK-002,测试供应商乙,收入,12.34,虚构退款\n')
    d=detail(client,other);assert d['batch']['data']['duplicate_ids']==[r['id']]
    assert len(d['rows'])==2 and d['rows'][0]['id']==r['id']
    imported_request=body(CSV.replace('200.00','199.00'));post(client,BANK+'/imports',imported_request,409)
    assert len(client.get(BANK+'/imports').json())==2


def test_encoding_column_mapping_and_decimal_no_float(client):
    content='发生日期,凭证,交易对方,借方,贷方,币种\n2026/09/14,ABC-0001,测试收款人,"1,200.10",0,CNY\n'
    request=body(content,encoding='gb18030',mapping={'occurred_on':'发生日期','reference':'凭证','party':'交易对方','expense':'借方','income':'贷方','currency':'币种'},
        content_base64=base64.b64encode(content.encode('gb18030')).decode())
    b=post(client,BANK+'/imports',request);assert row(client,b)['data']['facts']['amount']=='1200.10'


@pytest.mark.parametrize('content',[CSV.replace('200.00','1.001'),CSV.replace('200.00','NaN'),CSV.replace('200.00','1e3'),
    CSV.replace('200.00','0'),CSV.replace('2026-09-14','2026-09-15'),CSV.replace('BANK-001',''),
    CSV+'\n',CSV.replace('支出','未知方向'),CSV+CSV.split('\n')[1]+'\n'])
def test_invalid_rows_never_partially_import(client,content):
    preview=post(client,BANK+'/preview',body(content));assert preview['errors']
    post(client,BANK+'/imports',body(content),422)
    assert not client.get(BANK+'/imports').json()


def test_tampered_statement_and_cash_evidence_invalidate_close(client,setup):
    from core.store import encoded
    cash=confirmed(client,reference='BANK-001');b=imported(client);r=row(client,b)
    r=change(client,r,'match',entry_id=cash['id'],entry_version=cash['version']);b=close(client,b)
    store=setup[1].state.cashbook.store
    with store.connect() as db:
        original=store.get(cash['data']['originals'][0],db);d=deepcopy(original['data']);d['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(d),original['id']))
    check=detail(client,b);assert not check['closed_current'] and check['problems']


def test_bank_requests_need_csrf_and_mode_boundaries(client):
    token=client.headers.pop('x-csrf-token');assert client.post(BANK+'/imports',json=body()).status_code==403
    client.headers['x-csrf-token']=token
    post(client,BANK+'/imports',body(synthetic=False),422)
    post(client,BANK+'/imports',body(CSV.replace('测试供应商甲','真实资料')),422)


def test_created_cash_cannot_be_silently_abandoned(client):
    b=imported(client);r=change(client,row(client,b),'create-entry',direction='payment',purpose='虚构办公付款')
    other=confirmed(client,reference='DIFFERENT-REF')
    change(client,r,'match',409,entry_id=other['id'],entry_version=other['version'],difference_reason='相同资金但不同编号')
    change(client,r,'exclude',409,reason='排除不能留下重复资金')
    own=client.get(CASH+'/'+r['data']['draft_entry_id']).json()['entry'];action(client,own,'void')
    r=change(client,r,'match',entry_id=other['id'],entry_version=other['version'],difference_reason='已作废重复登记，使用原来已确认流水')
    close(client,b)


def test_second_bank_row_cannot_claim_one_cash_entry(client):
    cash=confirmed(client,reference='BANK-001');b=imported(client)
    change(client,row(client,b),'match',entry_id=cash['id'],entry_version=cash['version'])
    other=imported(client,CSV.replace('BANK-001','BANK-002'))
    change(client,row(client,other),'match',409,entry_id=cash['id'],entry_version=cash['version'],difference_reason='不能重复认领')


def test_closing_fingerprint_and_duplicate_batch_guard(client):
    b=imported(client);before=detail(client,b);r=change(client,row(client,b),'exclude',reason='虚构核准排除')
    post(client,BANK+'/imports/'+b['id']+'/close',cmd(b,note='旧页面不应结案',confirmed=True,check_fingerprint=before['fingerprint']),409)
    b=close(client,b)
    overlap=imported(client,CSV.replace('采购办公用品\n','采购办公用品\r\n'))
    assert detail(client,overlap)['rows'][0]['id']==r['id']
    change(client,r,'restore',409)


def test_import_failure_rolls_back_every_row(client,setup,monkeypatch):
    bank=setup[1].state.cashbook.bank;original=bank.insert
    def fail(db,kind,data,dedupe=None):
        result=original(db,kind,data,dedupe)
        if kind=='bank_row':raise ValueError('虚构中断')
        return result
    monkeypatch.setattr(bank,'insert',fail)
    post(client,BANK+'/imports',body(),422)
    assert not client.get(BANK+'/imports').json()
    assert not bank.store.list('bank_row') and not bank.store.list(bank.files.kind)


def test_production_cold_restore_preserves_bank_original_and_continues(real,tmp_path):
    from deploy.recovery import backup,restore
    from tests.test_real_mode import connect
    c,app,root=real;content=CSV.replace('测试供应商甲','示例供应商甲')
    b=imported(c,content,synthetic=False);r=change(c,row(c,b),'create-entry',direction='payment',purpose='虚构环境恢复后继续办理')
    bundle=tmp_path/'bank-backup.zip';backup(root,bundle)
    target=tmp_path/'restored';restore(bundle,target)
    again,_=connect(target)
    assert again.get(BANK+'/imports/'+b['id']+'/original').content==content.encode('utf-8')
    entry=again.get(CASH+'/'+r['data']['draft_entry_id']).json()['entry'];entry=action(again,entry,'confirm')
    change(again,r,'match',entry_id=entry['id'],entry_version=entry['version']);close(again,b)
    assert detail(again,b)['closed_current']


@pytest.mark.parametrize('changes',[{'filename':'../bank.csv'},{'encoding':'utf-16'},{'content_base64':'%%%%'},
    {'mapping':{**MAPPING,'party':'金额'}},{'mapping':{**MAPPING,'unknown':'用途'}}])
def test_invalid_file_or_mapping_rejected_without_writes(client,changes):
    post(client,BANK+'/imports',body(**changes),422)
    assert not client.get(BANK+'/imports').json()


def test_file_row_limit_and_full_detail(client):
    content=CSV.split('\n')[0]+'\n'+''.join(f'20260914,LIMIT-{i:04},测试供应商甲,支出,0.01,虚构极限行\n' for i in range(500))
    b=imported(client,content);d=detail(client,b)
    assert len(d['rows'])==500 and d['totals']['expense']=='5.00' and len(d['problems'])==500
    post(client,BANK+'/imports',body(content+'20260914,OVER-500,测试供应商甲,支出,0.01,多余行\n'),422)


def test_refund_import_requires_real_parent_and_preserves_refund_limits(client):
    parent=confirmed(client,amount='200');b=imported(client,CSV.replace('支出','收入').replace('200.00','50.00'))
    r=row(client,b);change(client,r,'create-entry',422,direction='refund_in',purpose='缺原付款')
    r=change(client,r,'create-entry',direction='refund_in',purpose='虚构实际退款',parent_id=parent['id'])
    cash=client.get(CASH+'/'+r['data']['draft_entry_id']).json()['entry'];cash=action(client,cash,'confirm')
    assert cash['data']['facts']['parent_id']==parent['id']
    r=change(client,r,'match',entry_id=cash['id'],entry_version=cash['version']);close(client,b)
