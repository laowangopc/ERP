"""Actual owner re-review -> business reapproval -> SOP archives -> offline proof."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.conftest import setup, client
from tests.test_flows import cmd, post, key
from tests import test_purchases as purchases
from tests import test_cashbook as cash
from tests import test_purchase_references as references
from tests import test_purchase_linked_workflow as purchase_sop
from tests import test_reimbursements as expenses
from tests import test_finance_workflows as finance_sop
from finance_receipts.persistence.models import ReceiptAdjustmentReview
from core.store import encoded
from tests.finance_correction_test_inputs import observation_root
from core.archive_verify import verify, source as finance_verifier_source
from core.purchase_archive_verify import source as purchase_verifier_source
from tests.test_receipt_adjustment_closure_gap import established
from tests import test_receipt_adjustment_closure_gap as evidence
from tests.test_receipt_correction_integrity import relation_for, native_client, reconfirm, revise


def reopen_purchase(client,purchase):
    post(client,cash.RECON+purchase['id']+'/reopen',cmd(purchase,occurred_on='2026-09-14',
        note='虚构更正关系已变化，本人保留原核对并重新办理',evidence_ids=purchase['data']['originals'],confirmed=True))
    return client.get(purchases.BASE+purchase['id']).json()['purchase']


def reclose_expense(client,expense):
    expense=expenses.act(client,expense,'reopen')
    expense=expenses.act(client,expense,'return')
    expense=expenses.act(client,expense,'edit',facts=deepcopy(expense['data']['facts']))
    expense=expenses.act(client,expense,'submit',check_fingerprint=expenses.detail(client,expense)['fingerprint'])
    return expenses.close(client,expenses.approve(client,expense))


def changed_zip(raw,path,change):
    with ZipFile(BytesIO(raw)) as package:
        files={name:package.read(name) for name in package.namelist() if name!='manifest.json'}
        manifest=json.loads(package.read('manifest.json'))
    change(files,manifest)
    manifest['files']={name:{**manifest['files'].get(name,{'role':'unrelated'}),
        'size':len(content),'sha256':sha256(content).hexdigest()} for name,content in files.items()}
    with ZipFile(path,'w',compression=ZIP_DEFLATED) as package:
        for name,content in files.items():package.writestr(name,content)
        package.writestr('manifest.json',encoded(manifest))


def retained_artifact(name,raw):
    root=observation_root()
    assert name and all(c.isalnum() or c in {'_','-','.'} for c in name)
    for parent in (root,*root.parents):
        info=parent.lstat()
        assert not parent.is_symlink() and not getattr(info,'st_file_attributes',0)&0x400
    with (root/name).open('xb') as output:output.write(raw)


@pytest.mark.parametrize('relation_type',['RED_LETTER','VOID'])
def test_reconfirmation_reapproval_sop_and_independent_archive_chain(client,setup,tmp_path,relation_type):
    engine,identifier,fields,_,adapter,purchase,expense,before=established(client,setup)
    purchase=purchases.operation(client,purchase,'archive')
    _,purchase_case=purchase_sop.completed(client,purchase)
    finance_case=finance_sop.begin(client,expense)
    for step in ('review','approve','payment','archive'):finance_case=finance_sop.complete(client,finance_case,step)
    finance_case=finance_sop.act(client,finance_case,'close')
    old_purchase=client.get(purchase_sop.BASE+'/cases/'+purchase_case['id']+'/archive').content
    old_finance=client.get(finance_sop.BASE+'/cases/'+finance_case['id']+'/archive').content
    old_hashes=[sha256(raw).hexdigest() for raw in (old_purchase,old_finance)]
    relation,other_engine,other_id,_=relation_for(setup,engine,identifier,relation_type)
    native,csrf=native_client(engine,setup[2])
    try:
        first_relation=deepcopy(relation.manifest_dict())
        assert client.get(expenses.BASE+'/'+expense['id']+'/archive').status_code==409
        assert client.get(purchase_sop.BASE+'/cases/'+purchase_case['id']+'/archive').status_code==409
        assert client.get(finance_sop.BASE+'/cases/'+finance_case['id']+'/archive').status_code==409
        snapshots=[]
        for round_number in (1,2):
            revise(engine,other_id,fields.model_copy(update={'invoice_number':f'TEST-CORRECTION-{round_number}-'+key()}))
            path,body,response=reconfirm(native,csrf,identifier,relation)
            assert response.status_code==200,response.text
            snapshots.append(response.json())
            assert adapter.receipt(identifier)
        preview=native.get(path+'/review').json()
        assert preview['review_history']==snapshots and len(snapshots)==2
        assert preview['review_history'][0]['snapshot']!=preview['review_history'][1]['snapshot']
        assert native.post(path+'/reconfirm',data=body).json()==snapshots[-1]
        with Session(engine) as session:
            history=list(session.scalars(select(ReceiptAdjustmentReview).order_by(ReceiptAdjustmentReview.sequence)))
            assert len(history)==2 and history[1].previous_id==history[0].id
        assert not cash.check(client,purchase)['settled_current']
        assert not expenses.detail(client,expense)['closed_current']
        purchase=reopen_purchase(client,purchase)
        old_link=next(ref for ref in purchase['data']['procurement']['references'] if ref['status']=='active')
        purchase=purchases.operation(client,purchase,'unlink',link_id=old_link['id'])
        purchase=references.link(client,purchase,adapter.receipt(identifier),'200.00')
        cash.settle(client,purchase,contract_exception='虚构小额采购合同例外依据本人重新核对')
        purchase=client.get(purchases.BASE+purchase['id']).json()['purchase']
        purchase=purchases.operation(client,purchase,'archive')
        expense=reclose_expense(client,expense)
        assert cash.check(client,purchase)['settled_current'] and expenses.detail(client,expense)['closed_current']
        purchase_case=purchase_sop.case_action(client,purchase_sop.reload(client,purchase_case),'reopen')
        purchase_case=purchase_sop.case_action(client,purchase_sop.reload(client,purchase_case),'reopen_step',step=purchase_sop.STEPS[0])
        for step in purchase_sop.STEPS:
            purchase_case=purchase_sop.observe(client,purchase_sop.reload(client,purchase_case),step)
        purchase_case=purchase_sop.case_action(client,purchase_case,'close')
        finance_case=finance_sop.act(client,finance_sop.fresh(client,finance_case),'reopen')
        finance_case=finance_sop.act(client,finance_sop.fresh(client,finance_case),'reopen_step','review')
        for step in ('review','approve','payment','archive'):
            finance_case=finance_sop.complete(client,finance_sop.fresh(client,finance_case),step)
        finance_case=finance_sop.act(client,finance_case,'close')
        packages={
            'subject':client.get(expenses.BASE+'/'+expense['id']+'/archive'),
            'finance_sop':client.get(finance_sop.BASE+'/cases/'+finance_case['id']+'/archive'),
            'purchase_sop':client.get(purchase_sop.BASE+'/cases/'+purchase_case['id']+'/archive'),
        }
        observations=[]
        for label,response in packages.items():
            assert response.status_code==200,response.text
            path=tmp_path/(label+'.zip');path.write_bytes(response.content)
            retained_artifact(relation_type.lower()+'-'+label+'.zip',response.content)
            proof=verify(path);assert proof['result']=='PASS'
            with ZipFile(path) as package:
                manifest=json.loads(package.read('manifest.json'))
                graph_path=next(n for n in package.namelist() if n.startswith('receipts/corrections/'))
                graph=json.loads(package.read(graph_path))
                assert len(graph['receipts'])==2 and graph['relations'][0]['review_history']==snapshots
                assert {n['id'] for n in graph['receipts']}=={identifier,other_id}
                assert all(any(n.startswith('receipts/'+ref+'/original.') for n in package.namelist()) for ref in (identifier,other_id))
            trusted=tmp_path/(label+'-trusted-verify.py')
            trusted.write_bytes(purchase_verifier_source() if label=='purchase_sop' else finance_verifier_source())
            retained_artifact(relation_type.lower()+'-'+label+'-trusted.py',trusted.read_bytes())
            result=subprocess.run([sys.executable,'-I','-B',str(trusted),str(path)],cwd=tmp_path,
                capture_output=True,text=True,encoding='utf-8',timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
            assert result.returncode==0,result.stdout+result.stderr
            assert json.loads(result.stdout)['result']=='PASS'
            retained_artifact(relation_type.lower()+'-'+label+'-verifier.json',encoded({
                'actual_exit':result.returncode,'stdout':result.stdout,'stderr':result.stderr,
                'input_sha256':sha256(response.content).hexdigest(),
                'trusted_source_sha256':sha256(trusted.read_bytes()).hexdigest()}).encode('utf-8'))
            mutation_results=[]
            for fault in ('counterpart-original','history','unrelated','graph-removed'):
                damaged=tmp_path/(label+'-'+fault+'.zip')
                def mutate(files,manifest,fault=fault):
                    if fault=='counterpart-original':del files[next(n for n in files if n.startswith('receipts/'+other_id+'/original.'))]
                    elif fault=='history':
                        value=json.loads(files[graph_path]);value['relations'][0]['review_history'][0]['actor_id']='forged-actor'
                        files[graph_path]=encoded(value).encode('utf-8')
                    elif fault=='unrelated':files['unrelated/private.json']=b'{"fictional":true}'
                    else:
                        del files[graph_path]
                        for n in list(files):
                            if n.startswith('receipts/') and n.endswith('/record.json'):
                                value=json.loads(files[n]);value.pop('corrections_file',None);files[n]=encoded(value).encode('utf-8')
                changed_zip(response.content,damaged,mutate)
                with pytest.raises(ValueError):verify(damaged)
                retained_artifact(relation_type.lower()+'-'+label+'-'+fault+'-refused.zip',damaged.read_bytes())
                mutation_results.append({'fault':fault,'rehashed_manifest':True,'refused':True})
            observations.append({'package':label,'sha256':sha256(response.content).hexdigest(),'proof':proof,
                'trusted_stdlib_exit':result.returncode,'trusted_source_sha256':sha256(trusted.read_bytes()).hexdigest(),
                'review_history_count':len(snapshots),'graph_sha256':sha256(encoded(graph).encode('utf-8')).hexdigest(),
                'counterpart_originals':2,'semantic_mutations':mutation_results})
        assert old_hashes==[sha256(raw).hexdigest() for raw in (old_purchase,old_finance)]
        assert cash.check(client,purchase)['net_paid']=='200.00' and expenses.detail(client,expense)['net']=='100.00'
        evidence.observed('archive_chain_'+relation_type.lower(),{'relation_type':relation_type,
            'original_relation':first_relation,'review_history':snapshots,'packages':observations,
            'old_archive_sha256_unchanged':old_hashes,'purchase_net':'200.00','expense_net':'100.00',
            'no_cloud':True,'no_real_data':True})
    finally:engine.dispose();other_engine.dispose()
