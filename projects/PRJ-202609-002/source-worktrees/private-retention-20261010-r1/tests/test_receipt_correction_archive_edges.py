"""Collector/offline parity for actual historical bindings and native fields."""
from io import BytesIO
import json
from zipfile import ZipFile

from tests.conftest import setup,client
from tests import test_obligations as ob
from tests import test_finance_workflows as wf
from tests.test_flows import key
from tests.test_purchase_references import receipt_fixture,link
from tests.test_purchases import ordered
from tests.test_cashbook import confirmed,allocate,CASH
from tests.test_receipt_correction_integrity import relation_for
from core.archive_bundle import ArchiveBundle
from tests.finance_correction_test_inputs import observation_root, golden_zip
from core.archive_verify import verify
from core.receipt_correction_archive import FinanceArchive
from core.receipt_correction_verify import verify_receipt_corrections
import pytest
from contextlib import contextmanager
from core.store import Conflict
from core import receipt_correction_archive as collector_module


def test_deleted_entire_receipts_tree_cannot_bypass_finance_source_verification(tmp_path):
    from hashlib import sha256
    import os
    from pathlib import Path
    from zipfile import ZIP_DEFLATED
    import pytest
    from core.store import encoded
    original=golden_zip()
    original_raw=original.read_bytes()
    assert verify(original)['result']=='PASS'
    with ZipFile(BytesIO(original_raw)) as package:
        manifest=json.loads(package.read('manifest.json'))
        files={n:package.read(n) for n in package.namelist() if n!='manifest.json' and not n.startswith('receipts/')}
    assert any(n.startswith('receipts/') for n in manifest['files'])
    manifest['files']={n:{**manifest['files'][n],'size':len(raw),'sha256':sha256(raw).hexdigest()} for n,raw in files.items()}
    damaged=tmp_path/'all-invoice-evidence-removed.zip'
    with ZipFile(damaged,'w',compression=ZIP_DEFLATED) as package:
        for name,raw in files.items():package.writestr(name,raw)
        package.writestr('manifest.json',encoded(manifest))
    try:
        result=verify(damaged)
        refused=False
    except ValueError as error:
        result={'result':'FAIL','reason':str(error)};refused=True
    root=observation_root()
    with (root/'all_invoice_evidence_removed.json').open('x',encoding='utf-8') as output:
        json.dump({'reused_original_sha256':sha256(original_raw).hexdigest(),'original_not_changed':original.read_bytes()==original_raw,
            'replayed_business':False,'manifest_rehashed':True,'actual_result':result,'refused':refused},output,ensure_ascii=False,indent=2)
    with (root/'all_invoice_evidence_removed.zip').open('xb') as output:output.write(damaged.read_bytes())
    assert refused,'Rehashed package with every invoice member removed must be refused: '+repr(result)


def settled_obligation(client,**facts):
    subject=ob.active(client,**facts)
    subject=ob.act(client,subject,'followup',contact='测试本人',outcome='虚构往来原件已逐项核对')
    cash=confirmed(client)
    subject=ob.settle(client,subject,cash,'120')
    subject=ob.settle(client,subject,cash,'80','last')
    return ob.close(client,subject)


def test_historical_rebound_purchase_stale_invoice_is_traceable_not_current(client,setup,tmp_path):
    engine,identifier,_,_=receipt_fixture(setup[2],total=30000)
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    purchase=link(client,ordered(client),adapter.receipt(identifier),'200')
    prior=ob.active(client,basis_kind='purchase',basis_id=purchase['id'],basis_reference='')
    prior=ob.act(client,prior,'followup',contact='测试本人',outcome='虚构旧采购应付已核对')
    cash=allocate(client,confirmed(client),purchase,'200')
    allocation=client.get(CASH+'/'+cash['id']).json()['allocations'][0]
    prior=ob.settle(client,prior,cash,'120',purchase_allocation_id=allocation['id'])
    prior=ob.settle(client,prior,cash,'80','last',purchase_allocation_id=allocation['id'])
    prior=ob.close(client,prior)
    subject=settled_obligation(client)
    row=wf.begin(client,prior,'B-04-LINKED')
    row=wf.complete(client,row,'review')
    row=wf.post(client,wf.BASE+'/cases/'+row['id']+'/binding',wf.command(row,
        subject_id=subject['id'],reason='虚构重新绑定当前有效往来；保留旧采购与资金依据',confirmed=True))
    for step in row['data']['definition']['steps']:row=wf.complete(client,row,step['key'])
    row=wf.act(client,row,'close')
    relation,other_engine,other_id,_=relation_for(setup,engine,identifier)
    try:
        # An obligation basis follows demand/order facts, not invoice links.
        # Prove the actual candidate: the historical procurement's invoice
        # reference has become stale while the new binding remains closed.
        from tests.test_purchases import BASE as PURCHASE
        assert client.get(PURCHASE+purchase['id']).json()['reference_checks'][0]['current'] is False
        assert wf.fresh(client,row)['business_check']['closed_current']
        response=client.get(wf.BASE+'/cases/'+row['id']+'/archive')
        assert response.status_code==200,response.text
        path=tmp_path/'historical-purchase-binding.zip';path.write_bytes(response.content)
        with ZipFile(path) as package:
            manifest=json.loads(package.read('manifest.json'))
            assert any(s['id']==prior['id'] and s['relation']=='previous-binding' for s in manifest['sources'])
            assert 'admin/purchase/'+purchase['id']+'/record.json' in package.namelist()
            assert any(n.startswith('receipts/'+other_id+'/original.') for n in package.namelist())
        assert verify(path)['result']=='PASS'
    finally:engine.dispose();other_engine.dispose()


def test_native_confirmed_long_invoice_fields_remain_valid_offline(client,setup,tmp_path):
    party='测试'+('合规字段保真'*50)
    engine,identifier,_,_=receipt_fixture(setup[2],party=party,total=30000)
    other_engine,other_id,_,_=receipt_fixture(setup[2],party=party,total=30000)
    from sqlalchemy.orm import Session
    from finance_receipts.persistence.uow import begin_immediate
    from finance_receipts.review.adjustments import add_receipt_adjustment
    with Session(engine) as session:
        begin_immediate(session)
        add_receipt_adjustment(session,original_receipt_id=identifier,adjustment_receipt_id=other_id,
            relation_type='RED_LETTER',reason='虚构已确认字段超过200字符但完整且有原件',
            effective_on='2026-09-14',actor_id='testadmin',correlation_id=key())
        session.commit()
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    try:
        assert adapter.receipt(identifier)['party']==party
        bundle=ArchiveBundle();collector=FinanceArchive(setup[1].state.cashbook,bundle)
        collector.receipt(identifier)
        raw=bundle.finish(format='synthetic-correction-graph-probe/1')
        with ZipFile(BytesIO(raw)) as package:
            manifest=json.loads(package.read('manifest.json'));allowed=set()
            graph=verify_receipt_corrections(package,manifest,identifier,allowed)
            assert graph['receipts'][0]['fields']['issuer_name']==party
            assert allowed==set(manifest['files'])
    finally:engine.dispose();other_engine.dispose()


@pytest.mark.parametrize('budget',['count','bytes'])
def test_native_confirmation_history_budget_refuses_before_materialization(client,setup,monkeypatch,budget):
    engine,identifier,_,_=receipt_fixture(setup[2],total=30000)
    relation,other_engine,_,_=relation_for(setup,engine,identifier)
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    finance=adapter.finance;bulk_reads=[]
    class ObservedRead:
        def __init__(self,db):self.db=db
        def execute(self,sql,args=()):
            if sql.startswith('SELECT * FROM review_versions'):
                bulk_reads.append(sql)
                raise AssertionError('over-budget history was materialized before refusal')
            return self.db.execute(sql,args)
    @contextmanager
    def measured():
        with finance() as db:yield ObservedRead(db)
    try:
        assert adapter.receipt(identifier)
        monkeypatch.setattr(collector_module,'MAX_CORRECTION_NATIVE_VERSIONS' if budget=='count'
            else 'MAX_CORRECTION_NATIVE_HISTORY_BYTES',0 if budget=='count' else 1)
        monkeypatch.setattr(adapter,'finance',measured)
        with pytest.raises(Conflict):FinanceArchive(setup[1].state.cashbook,ArchiveBundle()).receipt(identifier)
        assert not bulk_reads
    finally:engine.dispose();other_engine.dispose()


def test_initial_and_reconfirmation_native_fields_are_sql_bounded_in_one_snapshot(client,setup,monkeypatch):
    from tests.test_receipt_correction_integrity import native_client,reconfirm
    engine,identifier,_,_=receipt_fixture(setup[2],total=30000)
    relation,other_engine,_,_=relation_for(setup,engine,identifier)
    native,csrf=native_client(engine,setup[2])
    _,_,response=reconfirm(native,csrf,identifier,relation)
    assert response.status_code==200,response.text
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    finance=adapter.finance;queries=[]
    class ObservedRead:
        def __init__(self,db):self.db=db
        def execute(self,sql,args=()):
            if 'FROM review_versions WHERE receipt_id=? AND revision=?' in sql or 'FROM review_versions WHERE id=?' in sql:
                assert 'CASE WHEN length(fields_json)<=?' in sql and args[0]==100000
                queries.append(sql)
            assert self.db.in_transaction and self.db.execute('PRAGMA query_only').fetchone()[0]==1
            return self.db.execute(sql,args)
    @contextmanager
    def measured():
        with finance() as db:yield ObservedRead(db)
    try:
        monkeypatch.setattr(adapter,'finance',measured)
        assert adapter.receipt(identifier)
        assert len(queries)==4
    finally:engine.dispose();other_engine.dispose()
