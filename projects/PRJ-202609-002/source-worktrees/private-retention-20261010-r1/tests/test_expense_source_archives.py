"""Only selected cross-claim expense snapshots, never another claim's payments."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json,zipfile
from tests.test_reimbursements import BASE,detail,act,approve,paid,close
from tests.test_finance_archive import closed_workflow,archive
from tests.test_expense_source_contract import create,line,review
from tests.test_reimbursement_duplicate_evidence import original

def closed_pair(c):
    a=original(c,create(c,line('60')));b=original(c,create(c,line('40')))
    a=review(c,a);b=review(c,b)
    a=act(c,a,'submit',check_fingerprint=detail(c,a)['fingerprint']);b=act(c,b,'submit',check_fingerprint=detail(c,b)['fingerprint'])
    a=close(c,paid(c,approve(c,a,'60'),'60'));b=close(c,paid(c,approve(c,b,'40'),'40'))
    return a,b
def contents(raw):
    with zipfile.ZipFile(BytesIO(raw)) as z:return {n:z.read(n) for n in z.namelist()}

def test_direct_material_packet_retains_reviewed_counterpart_original(client):
    a,b=closed_pair(client)
    response=client.get(BASE+'/'+b['id']+'/archive');assert response.status_code==200,response.text
    files=contents(response.content)
    assert 'expense-sources.json' in files,'Native packet omitted the counterpart expense/proof used by owner review'
    graph=json.loads(files['expense-sources.json'])
    assert graph['owner_id']==b['id'] and any(r['candidate']['other_claim_id']==a['id'] for r in graph['relations'])
    for item in graph['originals']:
        assert sha256(files[item['path']]).hexdigest()==item['sha256']
    assert any(item['owner_id']==a['id'] for item in graph['originals'])

def test_finance_sop_packet_retains_specific_expense_lineage_without_other_payments(client):
    a,b=closed_pair(client);workflow=closed_workflow(client,b)
    files=contents(archive(client,workflow).content)
    pointer='finance/reimbursement/'+b['id']+'/expense-sources.json'
    assert pointer in files,'B03 packet omitted the selected cross-claim expense lineage'
    graph=json.loads(files[pointer]);assert graph['owner_id']==b['id']
    other_cash={v['data']['entry_id'] for v in detail(client,a)['settlements']}
    assert not any('/cash_entry/'+identifier+'/' in name for identifier in other_cash for name in files)
