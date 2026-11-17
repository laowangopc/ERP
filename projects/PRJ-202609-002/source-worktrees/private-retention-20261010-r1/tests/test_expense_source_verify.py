"""Trusted checker only; tampered copies never execute ZIP-provided code."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json,os,subprocess,sys,zipfile
import pytest
from core.archive_verify import verify,source
from tests.test_finance_archive import closed_workflow,archive
from tests.test_reimbursements import BASE,detail,act,approve,paid,close
from tests.test_expense_source_archives import closed_pair,contents
from tests.test_expense_source_contract import create,line,review
from tests.test_reimbursement_duplicate_evidence import original

def save(tmp_path,name,raw):
    p=tmp_path/name;p.write_bytes(raw);return p
def rewrite(files):
    files=deepcopy(files);manifest=json.loads(files.pop('manifest.json'))
    roles=manifest['files'];manifest['files']={n:{**roles.get(n,{}),'size':len(raw),'sha256':sha256(raw).hexdigest()} for n,raw in files.items()}
    files['manifest.json']=json.dumps(manifest,ensure_ascii=False).encode('utf-8')
    output=BytesIO()
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as z:
        for n,raw in files.items():z.writestr(n,raw)
    return output.getvalue()
def both(c,tmp_path):
    a,b=closed_pair(c);raw=c.get(BASE+'/'+b['id']+'/archive').content
    workflow=closed_workflow(c,b);sop=archive(c,workflow).content
    return a,b,[save(tmp_path,'direct.zip',raw),save(tmp_path,'B03.zip',sop)]

def test_native_and_b03_trusted_stdlib_checker_isolated_actual_exit_zero(client,tmp_path):
    a,b,paths=both(client,tmp_path);tool=save(tmp_path,'Trusted-Verify.py',source())
    for p in paths:
        assert verify(p)['result']=='PASS'
        cp=subprocess.run([sys.executable,'-I','-S','-B',str(tool),str(p)],capture_output=True,text=True,timeout=30,cwd=tmp_path)
        assert cp.returncode==0,(cp.stdout,cp.stderr)
        assert json.loads(cp.stdout)['result']=='PASS'

def test_rehashed_graph_tampering_is_rejected_with_fixed_scope(client,tmp_path):
    a,b,paths=both(client,tmp_path)
    for packet in paths:
        original_files=contents(packet.read_bytes());native=packet.name=='direct.zip'
        pointer='expense-sources.json' if native else 'finance/reimbursement/'+b['id']+'/expense-sources.json'
        variants=['graph','all-fee-tree','original','line','reverse','self','candidate','truncated','authority','extra','duplicate-json','path','opinion']
        for name in variants:
            files=deepcopy(original_files);g=json.loads(files[pointer]);root='claim.json' if native else 'finance/reimbursement/'+b['id']+'/record.json'
            if name=='graph':files.pop(pointer)
            elif name=='all-fee-tree':
                files={n:r for n,r in files.items() if n!=pointer and 'expense-originals/' not in n}
            elif name=='original':files.pop(g['originals'][0]['path'])
            elif name=='line':g['relations'][0]['candidate']['other_line_key']='other_line'
            elif name=='reverse':g['relations'][0]['candidate']['basis']['other_originals'][0]['owner_id']=b['id']
            elif name=='self':g['relations'][0]['candidate']['other_claim_id']=b['id']
            elif name=='candidate':g['duplicate_check']['candidates']=[]
            elif name=='truncated':g['relations']=[]
            elif name=='authority':g['source_authenticity_verified']=True
            elif name=='extra':files['expense-originals/'+a['id']+'/unrelated.txt']=b'FICTIONAL unrelated data'
            elif name=='duplicate-json':files[pointer]=('"owner_id":"bad",'+json.dumps(g)[1:]).join(['{','']).encode('utf-8')
            elif name=='path':g['originals'][0]['path']='../escape.txt'
            elif name=='opinion':
                value=json.loads(files[root]);row=value['reimbursement'] if native else value
                row['data']['duplicate_review']['decisions'][0]['conclusion']='different_expense'
                files[root]=json.dumps(value,ensure_ascii=False).encode('utf-8')
            if name not in {'graph','all-fee-tree','duplicate-json'}:files[pointer]=json.dumps(g,ensure_ascii=False).encode('utf-8')
            tampered=save(tmp_path,packet.stem+'-'+name+'.zip',rewrite(files))
            with pytest.raises(ValueError):verify(tampered)
        assert contents(packet.read_bytes())==original_files

def test_changed_counterpart_proof_preserves_previous_owner_opinion_and_originals(client,tmp_path):
    a=original(client,create(client,line('60')));b=original(client,create(client,line('40')))
    b=review(client,b);old=deepcopy(b['data']['duplicate_review'])
    a=original(client,a,b'FICTIONAL changed source clarification TX-LEAF-701, old document retained')
    b=review(client,b);a=review(client,a)
    a=act(client,a,'submit',check_fingerprint=detail(client,a)['fingerprint']);b=act(client,b,'submit',check_fingerprint=detail(client,b)['fingerprint'])
    a=close(client,paid(client,approve(client,a,'60'),'60'));b=close(client,paid(client,approve(client,b,'40'),'40'))
    response=client.get(BASE+'/'+b['id']+'/archive');assert response.status_code==200,response.text
    p=save(tmp_path,'history.zip',response.content);assert verify(p)['result']=='PASS'
    g=json.loads(contents(p.read_bytes())['expense-sources.json'])
    assert len(g['originals'])==3
    assert any(r['relation']=='review-history' and r['candidate']['candidate_fingerprint']==old['candidates'][0]['candidate_fingerprint'] for r in g['relations'])
    assert b['data']['history'][-5]['previous_duplicate_review']==old or any(h.get('previous_duplicate_review')==old for h in b['data']['history'])

def test_owner_review_archive_capacity_fails_without_mutating_business(client,setup,monkeypatch):
    a,b=closed_pair(client);before=setup[1].state.cashbook.store.export()
    import finance_operations.expense_sources as m
    with monkeypatch.context() as patch:
        patch.setattr(m,'MAX_CONTEXT_BYTES',20)
        assert client.get(BASE+'/'+b['id']+'/archive').status_code==409
    assert setup[1].state.cashbook.store.export()==before

def test_counterpart_changed_basis_blocks_new_packet_without_erasing_old_packet(client,tmp_path):
    a,b,paths=both(client,tmp_path);old=paths[0].read_bytes();old_sha=sha256(old).hexdigest()
    a=original(client,a,b'FICTIONAL later source evidence changed after approved expense, old retained')
    assert detail(client,b)['duplicate_check']['current_review'] is None and not detail(client,b)['closed_current']
    assert client.get(BASE+'/'+b['id']+'/archive').status_code==409
    assert sha256(paths[0].read_bytes()).hexdigest()==old_sha and verify(paths[0])['result']=='PASS'

def test_unreadable_counterpart_original_cannot_become_clear_candidate_set(client,setup):
    import base64
    a,b=closed_pair(client);store=setup[1].state.cashbook.store
    ref=a['data']['originals'][0]
    with store.connect() as db:
        meta=store.get(ref,db);data=deepcopy(meta['data']);data['content_base64']=base64.b64encode(b'FICTIONAL corrupt retained source').decode('ascii')
        db.execute('UPDATE records SET data=? WHERE id=?',(json.dumps(data),ref))
    d=detail(client,b)
    assert d['duplicate_check'] is None and d['problems'] and not d['closed_current']
    assert client.get(BASE+'/'+b['id']+'/archive').status_code==409
