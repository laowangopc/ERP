"""Correct expected boundaries: review not financial reallocation; approval basis."""
from copy import deepcopy
from hashlib import sha256
import json
import pytest
from core.archive_verify import verify
from core.store import encoded
from tests.test_flows import key,post
from tests.test_reimbursements import BASE,facts,draft,detail,act,paid,close
from tests.test_purchase_references import receipt_fixture
from tests.test_expense_source_contract import body
from tests.test_expense_source_archives import closed_pair,contents
from tests.test_expense_source_verify import save,rewrite
from tests.test_reimbursement_duplicate_evidence import original

def test_legacy_owner_opinion_uses_current_reduced_invoice_occupation(client,setup):
    _,identifier,_,_=receipt_fixture(setup[2],total=10000)
    invoice=deepcopy(facts()['lines'][0]);invoice.update(key='invoice',receipt_id=identifier,merchant='测试供应商甲',exception_reason='')
    legacy=deepcopy(facts()['lines'][0]);legacy.update(amount='10')
    def completed(amount,requested):
        l=deepcopy(invoice);l['amount']=requested
        r=original(client,draft(client,lines=[l,legacy]),b'FICTIONAL shared no-invoice expense statement CNY10')
        r=act(client,r,'submit',check_fingerprint=detail(client,r)['fingerprint'])
        r=act(client,r,'approve',check_fingerprint=detail(client,r)['fingerprint'],amounts=[
            dict(key='invoice',amount=amount,reason='本人逐项核减发票相关费用并保留原因'),dict(key='travel',amount='10',reason='本人核对无票费用原始依据')])
        return close(client,paid(client,r,str(int(amount)+10)))
    a=completed('80','100');b=completed('20','20')
    d=detail(client,a);assert d['closed_current'] and d['problems']==[]
    old=deepcopy(a['data']['approval']);p=body(client,a)
    reviewed=post(client,BASE+'/'+a['id']+'/review-duplicates',p)
    assert reviewed['data']['approval']==old and detail(client,reviewed)['closed_current']

def test_offline_current_opinion_must_be_the_actual_approval_basis(client,tmp_path):
    a,b=closed_pair(client);response=client.get(BASE+'/'+b['id']+'/archive');assert response.status_code==200
    files=contents(response.content);value=json.loads(files['claim.json']);data=value['reimbursement']['data']
    assert data['approval']['duplicate_review']==data['duplicate_review']
    data['approval']['duplicate_review']=None
    active=[v for v in value['settlements'] if v['data']['status']=='active']
    fp=sha256(encoded([data['facts'],data['sources'],data['approval'],data['originals'],[(v['id'],v['version']) for v in active],[]]).encode('utf-8')).hexdigest()
    data['closing']['fingerprint']=fp;value['fingerprint']=fp
    files['claim.json']=json.dumps(value,ensure_ascii=False).encode('utf-8')
    manifest=json.loads(files['manifest.json']);manifest['fingerprint']=fp;files['manifest.json']=json.dumps(manifest).encode('utf-8')
    changed=save(tmp_path,'approval-disconnected.zip',rewrite(files))
    with pytest.raises(ValueError):verify(changed)
