"""Typed, versioned procurement references; all source documents are fictional."""
from copy import deepcopy
from datetime import date
from hashlib import sha256
from pathlib import Path
import sys
import pytest
from tests.test_flows import intake,confirm,post,cmd,key,completion
from tests.test_purchases import BASE,ordered,operation,receive


def contract(c):
    row=intake(c,text='【测试资料】\n合同名称：测试采购合同'+key()+'\n对方：测试供应商甲\n金额：200.00\n履约日期：2026-09-20\n履约事项：交付测试电脑')
    return post(c,'/api/legal/records/'+row['id']+'/confirm',cmd(row,title='测试采购合同',party='测试供应商甲',amount='200.00',due='2026-09-20',obligation='交付测试电脑',confirmed=True))


def options(c,row,kind):
    result=c.get(BASE+row['id']+'/reference-options',params={'kind':kind})
    assert result.status_code==200,result.text
    return result.json()


def link(c,row,source,amount='200.00',status=200,**values):
    return operation(c,row,'link',status,reference_kind=source['kind'],reference_id=source['id'],
        source_fingerprint=source['fingerprint'],allocated_amount=amount,**values)


def test_purchase_contract_reference_is_typed_versioned_and_minimal(client,setup):
    row=ordered(client);source=contract(client);candidate=options(client,row,'contract')['items'][0]
    row=link(client,row,candidate)
    reference=row['data']['procurement']['references'][0]
    assert reference['source']['id']==source['id'] and reference['status']=='active'
    assert 'source' not in reference['source'] and 'fields' not in reference['source']
    assert source['data']['source'] not in str(row['data'])
    checks=client.get(BASE+row['id']).json()['reference_checks'];assert checks[0]['current'] is True
    post(client,'/api/legal/records/'+source['id']+'/complete',completion(source))
    assert client.get(BASE+row['id']).json()['reference_checks'][0]['current'] is True
    assert client.get('/api/legal/records/'+source['id']).json()['data']['status']=='completed'


def test_contract_source_reuses_legal_transaction_without_second_connection(client,setup,monkeypatch):
    source=contract(client);adapter=setup[1].state.domains['people_admin'].purchases.sources
    expected=adapter.contract(source['id'])
    with adapter.legal.connect() as db:
        def forbidden():raise AssertionError('nested legal transaction would deadlock')
        with monkeypatch.context() as patch:
            patch.setattr(adapter.legal,'connect',forbidden)
            assert adapter.contract(source['id'],db=db)==expected


def test_settled_purchase_stays_current_after_contract_archive(client,setup):
    from tests.test_cashbook import received,confirmed,allocate,settle,check
    engine,_,_,_=receipt_fixture(setup[2]);row=received(client);source=contract(client)
    row=link(client,row,options(client,row,'contract')['items'][0])
    row=link(client,row,options(client,row,'receipt')['items'][0])
    allocate(client,confirmed(client),row);settle(client,row)
    before=check(client,row);assert before['settled_current']
    source=post(client,'/api/legal/records/'+source['id']+'/complete',completion(source))
    source=post(client,'/api/legal/records/'+source['id']+'/archive',completion(source))
    assert check(client,row)==before
    engine.dispose()


@pytest.mark.parametrize('damage',['document','review','amendment-original','amendment-owner'])
def test_contract_financial_source_checks_agreement_originals(client,setup,damage):
    import base64
    from core.store import Conflict,encoded
    from tests.test_legal_milestones import item,upload
    source=contract(client);store=setup[1].state.domains['legal'].store
    source=post(client,'/api/legal/records/'+source['id']+'/plan',cmd(source,confirmed=True,
        reason='测试合同约定原件',items=[item()]))
    source,ref=upload(client,source)
    source=post(client,'/api/legal/records/'+source['id']+'/obligations/'+source['data']['obligations'][0]['id']+'/amend',
        cmd(source,item=item(due='2026-10-01'),reason='原件支持的合同变更',confirmed=True,evidence=[ref]))
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    assert adapter.contract(source['id'])
    with store.connect() as db:
        if damage in {'amendment-original','amendment-owner'}:
            original=store.get(ref,db)
            if damage=='amendment-original':original['data']['content_base64']=base64.b64encode(b'corrupted').decode('ascii')
            else:original['data']['owner_id']=key()
            db.execute('UPDATE records SET data=? WHERE id=?',(encoded(original['data']),ref))
        else:
            if damage=='review':source['data']['review']['source_sha256']='0'*64
            else:source['data']['source_document']={'content_base64':base64.b64encode(b'changed').decode('ascii'),
                'sha256':'0'*64,'size':7,'text_sha256':source['data']['source_sha256']}
            db.execute('UPDATE records SET data=? WHERE id=?',(encoded(source['data']),source['id']))
    with pytest.raises(Conflict):adapter.contract(source['id'])
    assert adapter.options('contract')['items']==[]


def test_reference_allocation_duplicate_release_and_cross_purchase_limit(client):
    row=ordered(client);contract(client);candidate=options(client,row,'contract')['items'][0]
    row=link(client,row,candidate,'150')
    link(client,row,candidate,'1',409)
    other=ordered(client);link(client,other,candidate,'100',409)
    other=link(client,other,candidate,'50')
    ref=row['data']['procurement']['references'][0]
    row=operation(client,row,'unlink',link_id=ref['id'])
    assert row['data']['procurement']['references'][0]['status']=='removed'
    row=link(client,row,candidate,'150')
    assert len(row['data']['procurement']['references'])==2
    assert row['data']['procurement']['financial_status']=='pending'


def test_reference_wrong_owner_stale_source_and_party_exception(client):
    row=ordered(client);draft=intake(client)
    assert options(client,row,'contract')['items']==[]
    operation(client,row,'link',409,reference_kind='contract',reference_id=draft['id'],source_fingerprint='0'*64,allocated_amount='10')
    source=confirm(client,draft);candidate=options(client,row,'contract')['items'][0]
    link(client,row,candidate,'10',409)
    row=link(client,row,candidate,'10',party_exception='虚构分公司关系已核对，依据已附')
    original=row['data']['originals'][0]
    assert client.get(BASE+original+'/reference-options',params={'kind':'contract'}).status_code==404
    source=post(client,'/api/legal/records/'+source['id']+'/reschedule',cmd(source,due='2026-09-25',reason='虚构提醒调整'))
    other=ordered(client);link(client,other,candidate,'10',party_exception='虚构关系已核对')
    revised=intake(client,source['data']['source']+'\n修订合同约定',previous_id=source['id']);confirm(client,revised)
    another=ordered(client);link(client,another,candidate,'10',409,party_exception='虚构关系已核对')


def receipt_fixture(root,*,party='测试供应商甲',total=20000,confirmed=True):
    # Use canonical finance models and the actual native confirmation service, not a mirror table.
    source=Path(__file__).resolve().parents[3]/'PRJ-202608-006/source/finance-receipts/app/src'
    if str(source) not in sys.path:sys.path.insert(0,str(source))
    from sqlalchemy.orm import Session
    from finance_receipts.persistence.database import create_engine_for_root
    from finance_receipts.persistence.migrations import upgrade_database
    from finance_receipts.persistence.models import Receipt
    from finance_receipts.persistence.uow import begin_immediate
    from finance_receipts.review.service import confirm_receipt
    from finance_receipts.domain.schemas import ReceiptFields
    import pymupdf
    finance=root/'finance';finance.mkdir(exist_ok=True)
    upgrade_database(finance);engine=create_engine_for_root(finance)
    identifier=key();doc=pymupdf.open();page=doc.new_page();page.insert_text((72,72),'FICTIONAL INVOICE '+identifier)
    raw=doc.tobytes();doc.close();relative='evidence/'+identifier+'.pdf';(finance/'evidence').mkdir(exist_ok=True);(finance/relative).write_bytes(raw)
    fields=ReceiptFields(document_kind='ordinary_invoice',issuer_name=party,invoice_number='TEST-'+identifier,
        issue_date=date(2026,9,14),currency='CNY',subtotal_fen=total,tax_fen=0,total_fen=total)
    with Session(engine) as session:
        begin_immediate(session);session.add(Receipt(id=identifier,sha256=sha256(raw).hexdigest(),byte_size=len(raw),mime_type='application/pdf',evidence_path=relative,state='REVIEW_REQUIRED',row_version=1));session.flush()
        if confirmed:confirm_receipt(session,identifier,1,fields,'testadmin')
        session.commit()
    return engine,identifier,fields,finance/relative


def test_native_receipt_reference_and_reedit_invalidate_snapshot(client,setup):
    engine,identifier,fields,path=receipt_fixture(setup[2]);row=ordered(client)
    candidate=options(client,row,'receipt')['items'][0];assert candidate['id']==identifier and candidate['total']=='200.00'
    row=link(client,row,candidate)
    from sqlalchemy.orm import Session
    from finance_receipts.persistence.uow import begin_immediate
    from finance_receipts.review.service import append_review_edit
    with Session(engine) as session:
        begin_immediate(session);append_review_edit(session,identifier,2,fields,'testadmin');session.commit()
    detail=client.get(BASE+row['id']).json()
    assert detail['reference_checks'][0]['current'] is False
    assert options(client,row,'receipt')['items']==[]
    assert detail['purchase']['data']['procurement']['financial_status']=='pending'


def test_unconfirmed_receipt_corrupt_original_and_missing_finance_fail_closed(client,setup):
    row=ordered(client);empty=options(client,row,'receipt');assert empty['items']==[] and empty['notice']
    engine,identifier,fields,path=receipt_fixture(setup[2],confirmed=False)
    assert options(client,row,'receipt')['items']==[]
    engine,identifier,fields,path=receipt_fixture(setup[2])
    candidate=options(client,row,'receipt')['items'][0];path.write_bytes(b'broken')
    link(client,row,candidate,status=409)


@pytest.mark.parametrize('override',[
    {'confirmed':False},{'allocated_amount':'0'},{'allocated_amount':'1.001'},
    {'source_fingerprint':'bad'},{'reference_kind':'employee'},{'reference_id':'../finance'},
    {'evidence_ids':[]},{'actor':'someone-else'},
])
def test_reference_command_validation(client,override):
    row=ordered(client);contract(client);source=options(client,row,'contract')['items'][0]
    values={'reference_kind':'contract','reference_id':source['id'],'source_fingerprint':source['fingerprint'],'allocated_amount':'1'}
    operation(client,row,'link',422,**{**values,**override})


def test_source_and_purchase_limits_and_replay(client):
    row=ordered(client);contract(client);source=options(client,row,'contract')['items'][0]
    link(client,row,source,'200.01',409)
    payload=cmd(row,occurred_on='2026-09-14',note='虚构来源关联依据',confirmed=True,evidence_ids=row['data']['originals'],
        reference_kind='contract',reference_id=source['id'],source_fingerprint=source['fingerprint'],allocated_amount='200')
    linked=post(client,BASE+row['id']+'/link',payload)
    assert post(client,BASE+row['id']+'/link',payload)==linked
    payload['allocated_amount']='100';post(client,BASE+row['id']+'/link',payload,409)
    payload['key']=key();post(client,BASE+row['id']+'/link',payload,409)
    assert len(client.get(BASE+row['id']).json()['purchase']['data']['procurement']['references'])==1


def test_revision_and_superseded_contract_remain_visible_as_invalid(client):
    from tests.test_purchases import approved
    row=approved(client);source=contract(client);candidate=options(client,row,'contract')['items'][0];row=link(client,row,candidate)
    row=operation(client,row,'plan',purpose='虚构需求修订',budget='250',lines=[{'line_id':'computer','description':'测试电脑','specification':'新规格','category':'asset','quantity':'2','unit':'台','estimated_unit_price':'100'}])
    assert '需求已修改' in client.get(BASE+row['id']).json()['reference_checks'][0]['reason']
    successor=intake(client,previous_id=source['id']);confirm(client,successor)
    assert all(item['id']!=source['id'] for item in options(client,row,'contract')['items'])
    assert '替代' in client.get(BASE+row['id']).json()['reference_checks'][0]['reason']


def test_reference_owner_evidence_and_removed_link_cannot_be_reused(client):
    row=ordered(client);other=ordered(client);contract(client);source=options(client,row,'contract')['items'][0]
    link(client,row,source,'100',404,evidence_ids=other['data']['originals'])
    row=link(client,row,source,'100');ref=row['data']['procurement']['references'][0]
    operation(client,other,'unlink',409,link_id=ref['id'])
    row=operation(client,row,'unlink',link_id=ref['id']);operation(client,row,'unlink',409,link_id=ref['id'])
    assert client.get(BASE+row['id']).json()['reference_checks']==[]


def test_concurrent_allocations_cannot_exceed_source_total(client,setup):
    from concurrent.futures import ThreadPoolExecutor
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD
    rows=[ordered(client),ordered(client)];contract(client);source=options(client,rows[0],'contract')['items'][0]
    def allocate(row):
        c=TestClient(setup[1],base_url='http://127.0.0.1')
        c.headers['x-csrf-token']=c.post('/api/login',json={'username':'admin','password':PASSWORD}).json()['csrf']
        result=c.post(BASE+row['id']+'/link',json=cmd(row,occurred_on='2026-09-14',note='虚构并发分配核对',
            evidence_ids=row['data']['originals'],confirmed=True,reference_kind='contract',reference_id=source['id'],
            source_fingerprint=source['fingerprint'],allocated_amount='150'))
        c.close();return result.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:statuses=list(pool.map(allocate,rows))
    assert sorted(statuses)==[200,409]
    assert options(client,rows[0],'contract')['items'][0]['unallocated']=='50.00'


def test_receipt_allocation_shared_by_purchases_and_original_no_copy(client,setup):
    engine,identifier,fields,path=receipt_fixture(setup[2]);row=ordered(client);candidate=options(client,row,'receipt')['items'][0]
    row=link(client,row,candidate,'150');other=ordered(client)
    link(client,other,candidate,'51',409);other=link(client,other,candidate,'50')
    assert options(client,row,'receipt')['items'][0]['unallocated']=='0.00'
    reference=row['data']['procurement']['references'][0]
    assert set(reference['source'])=={'kind','id','version','label','party','currency','total','fingerprint'}
    assert path.read_bytes() not in str(row).encode('utf-8')


def test_cold_restore_reference_checks_and_continue_delivery(client,setup,tmp_path):
    from deploy.recovery import backup,restore
    from app import create_app
    from fastapi.testclient import TestClient
    from tests.conftest import PASSWORD
    engine,identifier,fields,path=receipt_fixture(setup[2]);row=ordered(client);contract(client)
    row=link(client,row,options(client,row,'contract')['items'][0]);row=link(client,row,options(client,row,'receipt')['items'][0])
    engine.dispose();bundle=tmp_path/'references.zip';backup(setup[2],bundle);target=tmp_path/'restored';restore(bundle,target)
    app=create_app(target,password=PASSWORD,today=lambda:date(2026,9,14));recovered=TestClient(app,base_url='http://127.0.0.1')
    recovered.headers['x-csrf-token']=recovered.post('/api/login',json={'username':'admin','password':PASSWORD}).json()['csrf']
    detail=recovered.get(BASE+row['id']).json();assert len(detail['reference_checks'])==2 and all(v['current'] for v in detail['reference_checks'])
    row=receive(recovered,row,'2');assert operation(recovered,row,'finish')['data']['procurement']['financial_status']=='pending'


def test_reference_read_and_write_require_login_and_csrf(client,setup):
    from fastapi.testclient import TestClient
    row=ordered(client);contract(client);source=options(client,row,'contract')['items'][0]
    assert TestClient(setup[1],base_url='http://127.0.0.1').get(BASE+row['id']+'/reference-options',params={'kind':'contract'}).status_code==401
    client.headers.pop('x-csrf-token');link(client,row,source,status=403)


@pytest.mark.parametrize('damage',['fields-missing','fields-list','title-empty','party-list','amount-nan','source-missing'])
def test_invalid_contract_source_is_actionable_conflict(client,setup,monkeypatch,damage):
    purchase=ordered(client);agreement=contract(client);candidate=options(client,purchase,'contract')['items'][0]
    purchase=link(client,purchase,candidate)
    adapter=setup[1].state.domains['people_admin'].purchases.sources
    original=adapter.legal.get;row=deepcopy(agreement)
    if damage=='fields-missing':row['data']['fields']=None
    if damage=='fields-list':row['data']['fields']=[]
    if damage=='title-empty':row['data']['fields']['title']=' '
    if damage=='party-list':row['data']['fields']['party']=[]
    if damage=='amount-nan':row['data']['fields']['amount']='NaN'
    if damage=='source-missing':row['data'].pop('source')
    monkeypatch.setattr(adapter.legal,'get',lambda identifier,*a,**kw:row if identifier==agreement['id'] else original(identifier,*a,**kw))
    link(client,purchase,candidate,status=409)
    assert options(client,purchase,'contract')['items']==[]
    detail=client.get(BASE+purchase['id']);assert detail.status_code==200
    assert detail.json()['reference_checks'][0]['current'] is False


@pytest.mark.parametrize('problem',['parent','missing','symlink','wrong-currency','unbalanced','bad-date'])
def test_receipt_untrusted_source_failures(client,setup,problem,monkeypatch):
    import sqlite3
    engine,identifier,fields,path=receipt_fixture(setup[2]);row=ordered(client);candidate=options(client,row,'receipt')['items'][0]
    with sqlite3.connect(str(path.parent.parent/'finance_receipts.sqlite3')) as db:
        if problem=='parent':
            with pytest.raises(sqlite3.IntegrityError,match='ck_receipt_evidence_path_controlled'):
                db.execute("UPDATE receipts SET evidence_path='../foreign.pdf' WHERE id=?",(identifier,))
            from contextlib import contextmanager
            from types import SimpleNamespace
            from core.purchase_sources import PurchaseSources
            original_finance=PurchaseSources.finance
            class InvalidPathRead:
                def __init__(self,connection):self.connection=connection
                def execute(self,sql,args):
                    cursor=self.connection.execute(sql,args)
                    if sql.startswith('SELECT * FROM receipts'):
                        receipt=dict(cursor.fetchone());receipt['evidence_path']='../foreign.pdf'
                        return SimpleNamespace(fetchone=lambda:receipt)
                    return cursor
            @contextmanager
            def invalid_path_read(adapter):
                with original_finance(adapter) as connection:yield InvalidPathRead(connection)
            monkeypatch.setattr(PurchaseSources,'finance',invalid_path_read)
        if problem=='missing':db.execute("UPDATE receipts SET evidence_path='evidence/missing.pdf' WHERE id=?",(identifier,))
        if problem in {'wrong-currency','unbalanced','bad-date'}:
            import json
            value=json.loads(db.execute('SELECT fields_json FROM review_versions WHERE receipt_id=?',(identifier,)).fetchone()[0])
            if problem=='wrong-currency':value['currency']='USD'
            if problem=='unbalanced':value['total_fen']=19999
            if problem=='bad-date':value['issue_date']='2026-99-99'
            # Native confirmed reviews must remain immutable. Simulate an invalid
            # read at the adapter boundary, never disable or remove that trigger.
            with pytest.raises(sqlite3.IntegrityError,match='confirmed review versions are immutable'):
                db.execute('UPDATE review_versions SET fields_json=? WHERE receipt_id=?',(json.dumps(value),identifier))
            from contextlib import contextmanager
            from types import SimpleNamespace
            from core.purchase_sources import PurchaseSources
            original_finance=PurchaseSources.finance
            class InvalidRead:
                def __init__(self,connection):self.connection=connection
                def execute(self,sql,args):
                    cursor=self.connection.execute(sql,args)
                    if sql.startswith('SELECT * FROM review_versions'):
                        review=dict(cursor.fetchone());review['fields_json']=json.dumps(value)
                        return SimpleNamespace(fetchone=lambda:review)
                    return cursor
            @contextmanager
            def corrupted_read(adapter):
                with original_finance(adapter) as connection:yield InvalidRead(connection)
            monkeypatch.setattr(PurchaseSources,'finance',corrupted_read)
    if problem=='symlink':
        # Reject links before opening; emulate the file type without needing Windows link privilege.
        from unittest.mock import patch
        from core.purchase_sources import PurchaseSources
        original=PurchaseSources.ordinary
        def linked(target):
            if target==path:
                from core.store import Conflict
                raise Conflict('关联资料位置发生变化，请检查本机部署后重试。')
            return original(target)
        with patch.object(PurchaseSources,'ordinary',staticmethod(linked)):link(client,row,candidate,status=409)
    else:link(client,row,candidate,status=409)
    assert client.get(BASE+row['id']).json()['purchase']['version']==row['version']
