"""An internally rehashed ZIP must still agree with its preserved CSV facts."""
import base64
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import json, subprocess, sys
from pathlib import Path

import pytest

from core.bank_reconciliation_verify import verify_bytes
from core.store import encoded
from tests.test_bank_import import BANK, CSV, MAPPING, body, imported, row, detail, change, close
from tests.test_bank_reconciliation_archive import download, unpack, repack
from tests.test_finance_accounts import account, selection
from tests.test_finance_account_agent import snapshot
from tests.test_flows import post


def record_path(kind,identifier):return 'finance/'+kind+'/'+identifier+'/record.json'
def get(files,path):return json.loads(files[path])
def put(files,path,value):files[path]=encoded(value).encode('utf-8')

def exclude_and_close(client,batch):
    for item in detail(client,batch)['rows']:
        if item['data']['status']=='pending':change(client,item,'exclude',reason='虚构离线核对范围外流水，原始金额保留')
    return close(client,batch)


@pytest.fixture
def package(client):
    batch=exclude_and_close(client,imported(client))
    raw=download(client,batch).content
    assert verify_bytes(raw)['result']=='PASS'
    manifest,files=unpack(raw)
    return batch,manifest,files


def replace_csv(manifest,files,owner,raw):
    batch=get(files,record_path('bank_import',owner));ref=batch['data']['originals'][0]
    raw_path=next(n for n,meta in manifest['files'].items() if meta['role']=='bank_import-original' and meta['owner_id']==owner and meta['original_id']==ref)
    files[raw_path]=raw
    path='finance/bank_import/'+owner+'/originals/'+ref+'/record.json'
    original=get(files,path);original['data'].update(size=len(raw),sha256=sha256(raw).hexdigest());put(files,path,original)
    check_path='finance/bank_import/'+owner+'/check.json'
    if check_path in files:
        check=get(files,check_path);check['original'].update(size=len(raw),sha256=sha256(raw).hexdigest());put(files,check_path,check)


def refresh_excluded_root(files,owner):
    """Keep every previously checked JSON/closing relationship self-consistent."""
    path=record_path('bank_import',owner);root=get(files,path)
    check_path='finance/bank_import/'+owner+'/check.json';check=get(files,check_path)
    totals={k:Decimal(0) for k in ('income','expense','matched','excluded','pending')}
    views=[]
    for old_view,identifier in zip(check['rows'],root['data']['row_ids']):
        record=get(files,record_path('bank_row',identifier));facts=record['data']['facts']
        assert record['data']['status']=='excluded' and not record['data']['match']
        total=Decimal(facts['amount']);totals['income' if facts['direction']=='receipt' else 'expense']+=total;totals['excluded']+=total
        matching=deepcopy(old_view['matching']);matching['matched']='0.00';matching['remaining']=format(total,'.2f')
        views.append({**record,'matching':matching})
    formatted={k:format(v,'.2f') for k,v in totals.items()}
    old_closing=deepcopy(root['data']['closing']);closing={**old_closing,'totals':formatted}
    root['data']['closing']=closing
    root['data']['history']=[deepcopy(closing) if item==old_closing else item for item in root['data']['history']]
    check.update(batch=deepcopy(root),rows=views,totals=formatted)
    put(files,path,root);put(files,check_path,check)


@pytest.mark.parametrize('mutation',[
    'amount','date','reference','party','purpose','direction','precision','not-a-number',
    'missing-row','extra-row','duplicate-row','blank-row','duplicate-header','missing-column','bad-quote','control','invalid-utf8'])
def test_rehashed_csv_mismatches_and_invalid_csv_are_rejected(package,mutation):
    batch,manifest,files=package
    substitutions={'amount':('200.00','201.00'),'date':('2026-09-14','2026-09-13'),
        'reference':('BANK-001','BANK-009'),'party':('测试供应商甲','测试供应商乙'),
        'purpose':('采购办公用品','核对用途不同'),'direction':('支出','收入'),
        'precision':('200.00','200.001'),'not-a-number':('200.00','NaN'),
        'duplicate-header':('日期,流水号','金额,流水号'),
        'missing-column':(',采购办公用品',''),'bad-quote':('200.00','"200.00'),
        'control':('采购办公用品','采购\x00办公用品')}
    if mutation in substitutions:changed=CSV.replace(*substitutions[mutation]).encode('utf-8')
    elif mutation=='missing-row':changed=(CSV.splitlines()[0]+'\n').encode('utf-8')
    elif mutation=='extra-row':changed=(CSV+'2026-09-14,BANK-002,测试供应商乙,收入,12.34,虚构退款\n').encode('utf-8')
    elif mutation=='duplicate-row':changed=(CSV+CSV.splitlines()[1]+'\n').encode('utf-8')
    elif mutation=='blank-row':changed=(CSV+'\n').encode('utf-8')
    else:changed=CSV.encode('utf-8')+b'\xff'
    assert changed!=CSV.encode('utf-8')
    replace_csv(manifest,files,batch['id'],changed)
    with pytest.raises(ValueError):verify_bytes(repack(manifest,files))


@pytest.mark.parametrize('field,value',[
    ('amount','201.00'),('occurred_on','2026-09-13'),('reference','BANK-009'),('party','测试另一个对方'),
    ('purpose','更改后的用途'),('direction','receipt'),('account','测试其他账户'),('currency','USD'),('number',3)])
def test_rehashed_self_consistent_json_cannot_override_csv(package,field,value):
    batch,manifest,files=package
    path=record_path('bank_row',batch['data']['row_ids'][0]);record=get(files,path)
    if field=='number':record['data']['number']=value
    else:record['data']['facts'][field]=value
    put(files,path,record);refresh_excluded_root(files,batch['id'])
    with pytest.raises(ValueError):verify_bytes(repack(manifest,files))


@pytest.mark.parametrize('mutation',['mapping-duplicate','mapping-missing','mapping-mixed','encoding','account','filename'])
def test_rehashed_import_contract_must_still_parse_declared_source(package,mutation):
    batch,manifest,files=package;path=record_path('bank_import',batch['id']);root=get(files,path);data=root['data']
    if mutation=='mapping-duplicate':data['mapping']['amount']='流水号'
    elif mutation=='mapping-missing':data['mapping'].pop('occurred_on')
    elif mutation=='mapping-mixed':data['mapping'].update(income='方向',expense='用途')
    elif mutation=='encoding':data['encoding']='latin-1'
    elif mutation=='account':data['account']='测试另一个导入账户'
    else:data['filename']='改成表格.xlsx'
    put(files,path,root);refresh_excluded_root(files,batch['id'])
    with pytest.raises(ValueError):verify_bytes(repack(manifest,files))


@pytest.mark.parametrize('style',['bom','gb18030','compact-date','income-columns','quoted-newline'])
def test_supported_native_formats_remain_readable_without_business_writes(client,setup,style):
    changes={};content=CSV
    if style=='bom':content='\ufeff'+CSV
    elif style in {'gb18030','income-columns'}:
        content='发生日期,凭证,交易对方,借方,贷方,币种\n2026/09/14,ABC-0001,测试收款人,"1,200.10",0,人民币\n'
        changes['mapping']={'occurred_on':'发生日期','reference':'凭证','party':'交易对方','expense':'借方','income':'贷方','currency':'币种'}
        if style=='gb18030':changes['encoding']='gb18030'
        else:content=content.replace('"1,200.10",0','0,"1,200.10"')
    elif style=='compact-date':content=CSV.replace('2026-09-14','20260914')
    else:content=CSV.replace('采购办公用品','"第一行用途\n第二行用途"')
    payload=body(content,**changes)
    payload['content_base64']=base64.b64encode(content.encode(changes.get('encoding','utf-8'))).decode('ascii')
    batch=exclude_and_close(client,post(client,BANK+'/imports',payload))
    before=snapshot(setup[1]);raw=download(client,batch).content
    assert verify_bytes(raw)['result']=='PASS' and snapshot(setup[1])==before


def test_registered_account_snapshot_and_id_remain_supported(client):
    selected=account(client);batch=exclude_and_close(client,imported(client,**selection(selected)))
    assert verify_bytes(download(client,batch).content)['result']=='PASS'


def overlap(client):
    prior=exclude_and_close(client,imported(client))
    # The reused record's number is 2 in its original CSV, but 3 in this CSV.
    content=CSV.splitlines()[0]+'\n2026-09-14,BANK-002,测试供应商乙,收入,12.34,虚构退款\n'+CSV.splitlines()[1]+'\n'
    current=exclude_and_close(client,imported(client,content))
    assert current['data']['duplicate_ids']==prior['data']['row_ids']
    return prior,current


def test_reordered_overlap_preserves_each_csv_logical_record_number(client):
    prior,current=overlap(client)
    assert verify_bytes(download(client,current).content)['rows']==2


def test_reused_row_is_compared_to_its_older_source_not_just_root_csv(client):
    prior,current=overlap(client);manifest,files=unpack(download(client,current).content)
    replace_csv(manifest,files,prior['id'],CSV.replace('200.00','201.00').encode('utf-8'))
    with pytest.raises(ValueError):verify_bytes(repack(manifest,files))


def test_cli_runs_with_isolated_stdlib_only_and_does_not_extract(package,tmp_path):
    batch,manifest,files=package;path=tmp_path/'bank.zip';raw=repack(manifest,files);path.write_bytes(raw)
    script=Path(__file__).resolve().parents[1]/'core/bank_reconciliation_verify.py'
    before={p.name for p in tmp_path.iterdir()}
    result=subprocess.run([sys.executable,'-I','-S','-B',str(script),str(path)],capture_output=True,text=True,encoding='utf-8')
    assert result.returncode==0,result.stdout+result.stderr
    assert json.loads(result.stdout)['result']=='PASS'
    assert {p.name for p in tmp_path.iterdir()}==before and path.read_bytes()==raw
