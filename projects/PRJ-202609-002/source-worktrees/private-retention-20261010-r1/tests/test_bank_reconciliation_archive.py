"""Closed bank batches export actual local evidence; no banking or cloud calls."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json, subprocess, sys
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from core.store import encoded
from tests.test_bank_import import BANK, CSV, imported, row, detail, change, close
from tests.test_cashbook import confirmed, action
from tests.test_finance_account_agent import snapshot
from tests.test_flows import cmd, post


def finished(c):
    cash = confirmed(c, reference='BANK-001')
    batch = imported(c)
    change(c, row(c,batch),'match',entry_id=cash['id'],entry_version=cash['version'])
    return cash, close(c,batch)


def download(c, batch, status=200):
    response = c.get(BANK+'/imports/'+batch['id']+'/archive')
    assert response.status_code == status, response.text if status != 200 or response.status_code != 200 else ''
    return response


def unpack(raw):
    with ZipFile(BytesIO(raw)) as z:
        assert z.testzip() is None
        manifest = json.loads(z.read('manifest.json'))
        files = {n:z.read(n) for n in z.namelist() if n != 'manifest.json'}
    assert set(files) == set(manifest['files'])
    for n, b in files.items():
        assert manifest['files'][n]['size'] == len(b)
        assert manifest['files'][n]['sha256'] == sha256(b).hexdigest()
    return manifest, files


def verify(raw, tmp_path):
    from core.archive_verify import verify as check
    path = tmp_path/'statement.zip'; path.write_bytes(raw)
    return check(path)


def repack(manifest, files):
    value = deepcopy(manifest)
    value['files'] = {n:{**value['files'].get(n,{'role':'unexpected'}),'size':len(b),'sha256':sha256(b).hexdigest()}
                      for n,b in files.items()}
    out = BytesIO()
    with ZipFile(out,'w',compression=ZIP_DEFLATED) as z:
        for n,b in files.items(): z.writestr(n,b)
        z.writestr('manifest.json',encoded(value))
    return out.getvalue()


def overwrite(store, record, transform):
    value = deepcopy(record['data']); transform(value)
    with store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(value),record['id']))


def test_closed_package_retains_csv_cash_originals_history_and_is_readonly(client,setup,tmp_path):
    cash,batch = finished(client); before = snapshot(setup[1])
    response = download(client,batch)
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['content-type'] == 'application/zip'
    assert response.headers['x-content-sha256'] == sha256(response.content).hexdigest()
    manifest,files = unpack(response.content)
    assert manifest['format'] == 'function-bank-reconciliation-archive/1'
    assert manifest['closed_at_export'] is True
    assert manifest['bank_import'] == {'id':batch['id'],'version':batch['version']}
    assert CSV.encode('utf-8') in files.values() and b'Fictional bank voucher' in files.values()
    assert 'finance/cash_entry/'+cash['id']+'/record.json' in files
    assert any(meta['role'] == 'bank_import-events' for meta in manifest['files'].values())
    assert 'content_base64' not in '\n'.join(b.decode('utf-8',errors='replace') for b in files.values())
    result = verify(response.content,tmp_path)
    assert result['result'] == 'PASS' and result['bank_import_id'] == batch['id']
    assert result['rows'] == 1 and result['totals']['matched'] == '200.00'
    assert snapshot(setup[1]) == before


def test_exclusion_preserves_money_and_reason_not_zero_cash_claim(client,tmp_path):
    batch = imported(client)
    change(client,row(client,batch),'exclude',reason='虚构个人流水不计入本次公司核对，原金额保持')
    batch = close(client,batch)
    result = verify(download(client,batch).content,tmp_path)
    assert result['totals']['expense'] == result['totals']['excluded'] == '200.00'
    assert result['totals']['matched'] == result['totals']['pending'] == '0.00'


@pytest.mark.parametrize('kind',['pending','reopened','cash-original','row-facts'])
def test_unfinished_reopened_and_stale_sources_refuse_download(client,setup,kind):
    if kind == 'pending': batch = imported(client)
    else:
        cash,batch = finished(client)
        if kind == 'reopened':
            batch = post(client,BANK+'/imports/'+batch['id']+'/reopen',cmd(batch,note='测试重核',confirmed=True))
        else:
            store = setup[1].state.cashbook.store
            with store.connect() as db:
                rec = store.get(cash['data']['originals'][0],db) if kind == 'cash-original' else store.get(batch['data']['row_ids'][0],db)
            overwrite(store,rec,lambda d:d.update(sha256='0'*64) if kind == 'cash-original' else d['facts'].update(amount='201.00'))
    response = download(client,batch,409)
    assert 'D:' not in response.text and 'content_base64' not in response.text


def test_prior_archive_is_immutable_after_reopening(client,tmp_path):
    cash,batch = finished(client); old = download(client,batch).content; digest = sha256(old).hexdigest()
    post(client,BANK+'/imports/'+batch['id']+'/reopen',cmd(batch,note='测试补充核对',confirmed=True))
    download(client,batch,409)
    assert verify(old,tmp_path)['result'] == 'PASS' and sha256(old).hexdigest() == digest


def test_overlapping_batch_keeps_actual_source_batch_and_both_csvs(client,tmp_path):
    cash,prior = finished(client)
    content = CSV+'2026-09-14,BANK-002,测试供应商乙,收入,12.34,虚构退款\n'
    batch = imported(client,content)
    current = detail(client,batch)
    change(client,current['rows'][1],'exclude',reason='测试本期范围外记录保留')
    batch = close(client,batch)
    manifest,files = unpack(download(client,batch).content)
    assert CSV.encode() in files.values() and content.encode() in files.values()
    assert 'finance/bank_import/'+prior['id']+'/record.json' in files
    assert verify(repack(manifest,files),tmp_path)['rows'] == 2


def test_split_matches_preserve_decimal_allocations_and_vouchers(client,tmp_path):
    first = confirmed(client,amount='80',reference='BANK-001')
    second = confirmed(client,amount='120',reference='BANK-OTHER')
    batch = imported(client); r = row(client,batch)
    r = change(client,r,'match',entry_id=first['id'],entry_version=first['version'],amount='80',difference_reason='测试分笔付款核对')
    change(client,r,'match',entry_id=second['id'],entry_version=second['version'],amount='120',difference_reason='测试第二笔付款核对')
    batch = close(client,batch); raw = download(client,batch).content
    assert verify(raw,tmp_path)['totals']['matched'] == '200.00'
    _,files = unpack(raw)
    assert all('finance/cash_entry/'+c['id']+'/record.json' in files for c in (first,second))


def test_released_old_match_and_void_cash_history_are_not_erased(client,tmp_path):
    old = confirmed(client,reference='BANK-001'); batch = imported(client); r = row(client,batch)
    r = change(client,r,'match',entry_id=old['id'],entry_version=old['version'])
    r = change(client,r,'unmatch'); action(client,old,'void')
    new = confirmed(client,reference='BANK-NEW'); change(client,r,'match',entry_id=new['id'],entry_version=new['version'],difference_reason='测试新凭据与原流水编号不同，金额及来源已人工核对')
    batch = close(client,batch); raw = download(client,batch).content; _,files = unpack(raw)
    assert json.loads(files['finance/cash_entry/'+old['id']+'/record.json'])['data']['status'] == 'void'
    assert 'finance/cash_entry/'+new['id']+'/record.json' in files
    assert verify(raw,tmp_path)['result'] == 'PASS'


def test_export_does_not_include_unrelated_cash_or_authorize_writes(client,setup):
    cash,batch = finished(client); unrelated = confirmed(client,reference='TEST-UNRELATED')
    before = snapshot(setup[1]); raw = download(client,batch).content; _,files = unpack(raw)
    assert not any(unrelated['id'] in n for n in files)
    assert snapshot(setup[1]) == before


def test_wrong_object_and_logged_out_requests_are_refused(client):
    cash,batch = finished(client)
    download(client,cash,404)
    client.cookies.clear(); download(client,batch,401)


@pytest.mark.parametrize('mutation',['totals','fingerprint','row-id','cash-amount','original-owner','missing-cash','extra-file','duplicate-key'])
def test_rehashed_malformed_and_false_relationship_packages_are_rejected(client,tmp_path,mutation):
    cash,batch = finished(client); manifest,files = unpack(download(client,batch).content)
    root = 'finance/bank_import/'+batch['id']+'/'
    if mutation in {'totals','fingerprint','row-id'}:
        path = root+'check.json'; value = json.loads(files[path])
        if mutation == 'totals': value['totals']['matched'] = '201.00'
        elif mutation == 'fingerprint': value['fingerprint'] = '0'*64
        else: value['rows'][0]['id'] = cash['id']
        files[path] = encoded(value).encode()
    elif mutation in {'cash-amount','original-owner'}:
        path = 'finance/cash_entry/'+cash['id']+'/record.json'
        if mutation == 'original-owner': path = next(n for n in files if n.startswith('finance/cash_entry/'+cash['id']+'/originals/') and n.endswith('/record.json'))
        value = json.loads(files[path])
        if mutation == 'cash-amount': value['data']['facts']['amount'] = '199.00'
        else: value['data']['owner_id'] = batch['id']
        files[path] = encoded(value).encode()
    elif mutation == 'missing-cash':
        files = {n:b for n,b in files.items() if not n.startswith('finance/cash_entry/'+cash['id']+'/')}
    elif mutation == 'extra-file': files['unrelated/secrets.json'] = b'{}'
    else: files[root+'record.json'] = b'{"id":"first","id":"second"}'
    with pytest.raises(ValueError): verify(repack(manifest,files),tmp_path)


def test_cli_is_readonly_and_standard_library_only(client,tmp_path,setup):
    cash,batch = finished(client); path = tmp_path/'closed.zip'; path.write_bytes(download(client,batch).content)
    before = snapshot(setup[1])
    script = Path(__file__).resolve().parents[1]/'core/bank_reconciliation_verify.py'
    result = subprocess.run([sys.executable,'-X','utf8','-B',str(script),str(path)],capture_output=True,text=True,encoding='utf-8')
    assert result.returncode == 0, result.stdout+result.stderr
    assert json.loads(result.stdout)['result'] == 'PASS'
    assert path.read_bytes() == download(client,batch).content or verify(path.read_bytes(),tmp_path)['result'] == 'PASS'
    assert snapshot(setup[1]) == before
