"""Queued for consolidated synthetic acceptance; not executed during development."""
from hashlib import sha256
from io import BytesIO
from threading import RLock
from types import SimpleNamespace

import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.erp_office_policy import OfficePolicy,actor_snapshot,native_receipt_actor
from core.erp_office_receipts import OfficeReceipts,OwnedIngest,ReceiptReview
from core.erp_office_reports import receipt_sheets
from core.office_receipt_extract import suggest_fields,inspect_original,preview_pdf_page
from core.purchase_sources import PurchaseSources
from core.store import Store,encoded,Conflict
from finance_receipts.ingest.service import IngestService


def test_ocr_money_and_identity_suggestions_require_explicit_unique_labels():
    fields,ambiguous=suggest_fields('普通发票\n发票号码：123456789012\n开票日期：2026年10月1日\n销售方：测试办公商店\n价税合计：113.00\n不含税金额：100.00\n税额：13.00')
    assert fields['invoice_number']=='123456789012' and fields['issue_date']=='2026-10-01'
    assert fields['total_fen']==11300 and fields['subtotal_fen']==10000 and fields['tax_fen']==1300
    assert fields['issuer_name']=='测试办公商店' and ambiguous==[]


def test_multiple_totals_are_left_unresolved_and_tax_is_never_inferred():
    fields,ambiguous=suggest_fields('发票\n价税合计：100.00\n价税合计：200.00\n不含税金额：90.00')
    assert fields['total_fen'] is None and fields['tax_fen'] is None
    assert 'total_fen' in ambiguous


def test_explicit_receipt_identifier_does_not_turn_a_receipt_into_an_invoice():
    fields,ambiguous=suggest_fields('停车收据\n票据编号：TEST-RCPT-20261102-01\n日期：2026-10-02\n合计金额：20.00')
    assert fields['invoice_number']=='TEST-RCPT-20261102-01'
    assert fields['total_fen']==2000 and fields['issue_date']=='2026-10-02'
    assert fields['document_kind'] is None and fields['tax_fen'] is None and fields['subtotal_fen'] is None
    assert not ambiguous
    fields,ambiguous=suggest_fields('收据编号：TEST-RCPT-000001\n票据编号：TEST-RCPT-000002')
    assert fields['invoice_number'] is None and 'invoice_number' in ambiguous


def test_invalid_calendar_date_and_unlabelled_amount_are_not_guessed():
    fields,_=suggest_fields('发票\n开票日期：2026-02-30\n12345.67\n合计金额：3.14159')
    assert fields['issue_date'] is None and fields['total_fen'] is None


def test_review_parses_iso_dates_but_rejects_fractional_fen_and_oversized_values():
    body={'key':'synthetic-command','version':2,'reason':'测试核对','reviewed_pages':[1],'confirmed':True,
        'fields':{'document_kind':'ordinary_invoice','issue_date':'2026-10-01','total_fen':100}}
    assert ReceiptReview.model_validate(body).fields.issue_date.isoformat()=='2026-10-01'
    with pytest.raises(ValueError):ReceiptReview.model_validate({**body,'fields':{**body['fields'],'total_fen':1.1}})
    with pytest.raises(ValueError):ReceiptReview.model_validate({**body,'fields':{**body['fields'],'issuer_name':'字'*161}})


@pytest.fixture
def receipts(tmp_path):
    root=tmp_path/'finance';root.mkdir()
    auth=SimpleNamespace(identity_mode='platform',sessions={},provider=SimpleNamespace(tenant_id='synthetic'))
    def identity(name,roles):
        person={'username':'platform:'+name,'display_name':'测试'+name,'roles':roles,'tenant_id':'synthetic','_sid':name}
        auth.sessions[name]=person;return person
    first=identity('first',['BUSINESS_USER']);second=identity('second',['BUSINESS_USER']);reviewer=identity('reviewer',['REVIEWER'])
    auth.read=lambda request=None:first;auth.write=lambda request=None:first
    policy=OfficePolicy(auth)
    store=Store(tmp_path/'operations','admin')
    finance=SimpleNamespace(store=store,reimbursements=SimpleNamespace(office_policy=OfficePolicy(auth)))
    people=SimpleNamespace(admin=Store(tmp_path/'admin','admin'),purchases=SimpleNamespace(office_policy=OfficePolicy(auth)))
    office=SimpleNamespace(auth=auth,lock=RLock(),policy=policy,finance=finance,people=people,require=lambda:None)
    sources=PurchaseSources(Store(tmp_path/'legal','legal'),root)
    service=OfficeReceipts(office,root,sources);engine=service.engine(lambda:None)
    stream=BytesIO();Image.new('RGB',(80,80),'white').save(stream,format='PNG');raw=stream.getvalue()
    return service,engine,raw,first,second,reviewer


def ingest(service,engine,raw,identity,*,key='synthetic-upload',guard=lambda:None,legacy=False,suffix='png'):
    inbox=service.root/'inbox';inbox.mkdir(exist_ok=True)
    filename=inbox/(str(__import__('uuid').uuid4())+'.'+suffix);filename.write_bytes(raw)
    args=dict(inbox=inbox,data_root=service.root,engine=engine,sleeper=lambda _:None)
    if legacy:instance=IngestService(**args)
    else:instance=OwnedIngest(**args,office=service,identity=identity,guard=guard,digest=sha256(raw).hexdigest(),
        filename='TEST-invoice.'+suffix,pages=1,key=key)
    return instance.accept(filename,source_name='TEST-invoice.'+suffix)


def preview_pdf(width=900,height=600):
    from core.pdf_extract import _fitz
    with _fitz().open() as document:
        page=document.new_page(width=width,height=height)
        page.insert_text((30,50),'Fictional receipt TEST-PREVIEW 120.00')
        return document.tobytes()


def test_pdf_page_preview_bounds_pixels_and_preserves_original_bytes():
    raw=preview_pdf(width=10000,height=9000);before=sha256(raw).hexdigest()
    image=preview_pdf_page(raw,1)
    assert image.startswith(b'\x89PNG\r\n\x1a\n') and sha256(raw).hexdigest()==before
    with Image.open(BytesIO(image)) as document:
        assert max(document.size)<=2001 and document.width*document.height<=8_000_000
    for invalid in (0,2):
        with pytest.raises(ValueError):preview_pdf_page(raw,invalid)


def test_pdf_page_api_keeps_current_scope_and_never_updates_receipt_or_processing_history(receipts):
    service,engine,_,first,second,*_=receipts
    result=ingest(service,engine,preview_pdf(),first,suffix='pdf');identifier=result.receipt.id
    with Session(engine) as session:
        before=service.document(session,identifier,first)
        assert before['preview_pages']==[{'page':1,'url':'/api/erp/office/receipts/'+identifier+'/pages/1'}]
    app=FastAPI();app.include_router(service.router)
    with TestClient(app,base_url='http://127.0.0.1') as client:
        response=client.get('/api/erp/office/receipts/'+identifier+'/pages/1')
        assert response.status_code==200 and response.headers['content-type']=='image/png'
        assert response.headers['cache-control']=='no-store' and response.content.startswith(b'\x89PNG')
        assert client.get('/api/erp/office/receipts/'+identifier+'/pages/2').status_code==404
        app.dependency_overrides[service.auth.read]=lambda:second
        assert client.get('/api/erp/office/receipts/'+identifier+'/pages/1').status_code==404
    with Session(engine) as session:assert service.document(session,identifier,first)==before


def test_pdf_preview_rechecks_current_authority_after_render_before_returning_any_image(receipts,monkeypatch):
    service,engine,_,first,*_=receipts
    result=ingest(service,engine,preview_pdf(),first,suffix='pdf')
    original=preview_pdf_page
    def revoke(raw,page):
        output=original(raw,page);service.auth.sessions.pop(first['_sid']);return output
    monkeypatch.setattr('core.erp_office_receipts.preview_pdf_page',revoke)
    app=FastAPI();app.include_router(service.router)
    with TestClient(app,base_url='http://127.0.0.1') as client:
        response=client.get('/api/erp/office/receipts/'+result.receipt.id+'/pages/1')
        assert response.status_code in {401,403} and not response.content.startswith(b'\x89PNG')


def test_native_ingest_provenance_and_no_paid_jobs_commit_together(receipts):
    service,engine,raw,first,*_=receipts;result=ingest(service,engine,raw,first)
    with Session(engine) as session:
        assert session.execute(text('SELECT state FROM receipts')).scalar()=='REVIEW_REQUIRED'
        assert session.execute(text('SELECT actor FROM office_receipt_owners')).scalar()==first['username']
        assert session.execute(text('SELECT status FROM jobs')).scalar()=='SUPERSEDED_MANUAL'
        document=service.document(session,result.receipt.id,first)
        assert document['version']==2 and document['can_edit']
        assert '_sid' not in encoded(document)


def test_real_length_platform_actor_has_bounded_native_audit_and_full_owner_binding(receipts):
    from finance_receipts.audit.service import AuditStore
    service,engine,raw,first,second,*_=receipts
    first['username']='platform:'+sha256(b'fictional-full-platform-subject').hexdigest()
    assert len(first['username'])==73
    result=ingest(service,engine,raw,first)
    alias=native_receipt_actor(first)
    assert len(alias)==64 and alias!=native_receipt_actor(second)
    assert alias!=native_receipt_actor({**first,'tenant_id':'other-fictional-tenant'})
    with Session(engine) as session:
        assert session.execute(text('SELECT actor FROM office_receipt_owners WHERE receipt_id=:id'),{'id':result.receipt.id}).scalar()==first['username']
        actors=session.execute(text("SELECT actor_id FROM audit_events WHERE actor_type='human'")).scalars().all()
        assert actors and all(actor==alias for actor in actors)
        event=service.history(session,result.receipt.id)['items'][0]
        assert event['actor_identity']['actor']==first['username'] and event['native_actor_id']==alias
        service.access(session,result.receipt.id,first)
        with pytest.raises(HTTPException):service.access(session,result.receipt.id,second)
    assert AuditStore(engine).verify().ok


def test_repeated_upload_key_does_not_create_extra_native_sources(receipts):
    service,engine,raw,first,*_=receipts
    initial=ingest(service,engine,raw,first);repeated=ingest(service,engine,raw,first)
    assert initial.receipt.id==repeated.receipt.id
    with Session(engine) as session:
        assert session.execute(text('SELECT COUNT(*) FROM receipt_sources')).scalar()==1
        assert session.execute(text('SELECT COUNT(*) FROM office_receipt_events')).scalar()==1


def test_same_file_uploaded_by_another_employee_cannot_take_receipt_ownership(receipts):
    service,engine,raw,first,second,_=receipts
    original=ingest(service,engine,raw,first)
    with pytest.raises(HTTPException) as exc:ingest(service,engine,raw,second,key='second-upload')
    assert exc.value.status_code==404 and original.receipt.id not in str(exc.value.detail)
    assert service.receipt_scope(original.receipt.id,first)
    assert not service.receipt_scope(original.receipt.id,second)
    with Session(engine) as session:assert session.execute(text('SELECT COUNT(*) FROM receipt_sources')).scalar()==1


def test_unmarked_legacy_receipt_is_not_silently_assigned_to_current_employee(receipts):
    service,engine,raw,first,*_=receipts
    original=ingest(service,engine,raw,first,legacy=True)
    with pytest.raises(HTTPException):ingest(service,engine,raw,first)
    assert not service.receipt_scope(original.receipt.id,first)


def test_guard_failure_rolls_back_receipt_owner_and_queued_jobs(receipts):
    service,engine,raw,first,*_=receipts
    calls=[]
    def guard():
        calls.append(True)
        if len(calls)>1:raise HTTPException(401,'测试账号已停用')
    with pytest.raises(HTTPException):ingest(service,engine,raw,first,guard=guard)
    with Session(engine) as session:
        for table in ('receipts','receipt_sources','office_receipt_owners','office_receipt_events','jobs'):
            assert session.execute(text('SELECT COUNT(*) FROM '+table)).scalar()==0


def test_reviewers_need_a_visible_linked_claim_and_cannot_edit_employee_receipts(receipts):
    service,engine,raw,first,_,reviewer=receipts
    receipt=ingest(service,engine,raw,first).receipt.id
    with Session(engine) as session:
        with pytest.raises(HTTPException):service.access(session,receipt,reviewer)
    data={'office_schema':1,'office_owner':actor_snapshot(first),'created_by':first['username'],
        'submission':{'actor':first['username']},'status':'submitted','facts':{'lines':[{'receipt_id':receipt}]}}
    with service.office.finance.store.connect() as db:
        db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',('synthetic-claim','reimbursement',1,encoded(data)))
    with Session(engine) as session:
        service.access(session,receipt,reviewer)
        with pytest.raises(HTTPException):service.access(session,receipt,reviewer,write=True)
    with pytest.raises(Conflict):service.editable(receipt)


def test_native_receipt_role_change_revokes_access_without_restarting(receipts):
    service,engine,raw,first,*_=receipts
    receipt=ingest(service,engine,raw,first).receipt.id
    first['roles']=['READER']
    assert not service.receipt_scope(receipt,first)
    with Session(engine) as session:
        with pytest.raises(HTTPException):service.access(session,receipt,first)


def test_report_receipt_observations_are_not_added_again_to_claim_amount():
    detail={'receipt_observations':[{'id':'receipt','state':'CONFIRMED','version':4,
        'fields':{'invoice_number':'00000001','issue_date':'2026-10-01','issuer_name':'测试商户','total_fen':11300},
        'original':{'source_name':'TEST-invoice.png','sha256':'f'*64},
        'history':{'next':None,'items':[{'action':'confirm','at':'2026-10-01','actor_identity':{'display_name':'测试员工'},'reason':'已核对','reviewed_pages':[1]}]}}]}
    sheets=receipt_sheets(detail)
    assert sheets[0][1][1][4]==__import__('decimal').Decimal('113.00')
    assert '不另加计金额' in sheets[0][1][1][-1]
    assert sheets[1][1][1][1]=='人工确认'


def test_file_inspection_rejects_paths_mismatch_and_animation():
    with pytest.raises(ValueError):inspect_original(b'not-image','../TEST-invoice.png')
    with pytest.raises(ValueError):inspect_original(b'%PDF-invalid','TEST-invoice.png')
    stream=BytesIO();Image.new('RGB',(10,10),'white').save(stream,format='PNG')
    assert inspect_original(stream.getvalue(),'TEST-invoice.png')==('image/png',1)
    animated=BytesIO();Image.new('RGB',(10,10),'white').save(animated,format='PNG',save_all=True,
        append_images=[Image.new('RGB',(10,10),'black')],duration=100,loop=0)
    with pytest.raises(ValueError):inspect_original(animated.getvalue(),'TEST-animation.png')


def test_reusing_upload_key_for_a_different_original_is_rejected_without_a_new_receipt(receipts):
    service,engine,raw,first,*_=receipts
    ingest(service,engine,raw,first)
    stream=BytesIO();Image.new('RGB',(80,80),'black').save(stream,format='PNG')
    with pytest.raises(Conflict):ingest(service,engine,stream.getvalue(),first)
    with Session(engine) as session:assert session.execute(text('SELECT COUNT(*) FROM receipts')).scalar()==1


def test_report_observation_preserves_processing_evidence_without_copying_transcripts(receipts):
    service,engine,raw,first,*_=receipts
    receipt=ingest(service,engine,raw,first).receipt.id
    with Session(engine) as session:
        service.event(session,receipt,'extract',first,{'pages':[{'page':1,'method':'local-ocr','text':'测试票据识别原文'}],
            'fields':{'total_fen':100},'reason':'测试识别'})
        session.commit()
    detail={'reimbursement':{'data':{'facts':{'lines':[{'receipt_id':receipt}]}}}}
    observations=service.report_snapshots(detail,first)
    event=next(item for item in observations[0]['history']['items'] if item['action']=='extract')
    assert event['pages']==[{'page':1,'method':'local-ocr'}] and 'fields' not in event
    with Session(engine) as session:
        assert next(item for item in service.history(session,receipt)['items'] if item['action']=='extract')['pages'][0]['text']=='测试票据识别原文'


def test_purchase_link_locks_invoice_changes_but_keeps_original_visible_after_unlink(receipts):
    service,engine,raw,first,_,reviewer=receipts
    receipt=ingest(service,engine,raw,first).receipt.id
    data={'office_schema':1,'office_owner':actor_snapshot(first),'status':'approved',
        'procurement':{'office_submission':{'actor':first['username']},'references':[
            {'status':'active','source':{'kind':'receipt','id':receipt}}]}}
    store=service.office.people.admin
    with store.connect() as db:db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',('test-purchase','purchase',1,encoded(data)))
    with Session(engine) as session:service.access(session,receipt,reviewer)
    with pytest.raises(Conflict):service.editable(receipt)
    data['procurement']['references'][0]['status']='removed'
    with store.connect() as db:db.execute('UPDATE records SET data=?,version=2 WHERE id=?',(encoded(data),'test-purchase'))
    service.editable(receipt)
    with Session(engine) as session:service.access(session,receipt,reviewer)


def test_purchase_and_reimbursement_policies_share_the_same_owned_receipt_provenance(receipts):
    service,engine,raw,first,second,_=receipts
    receipt=ingest(service,engine,raw,first).receipt.id
    service.office.people.purchases.office_policy.purchase_source('receipt',receipt,first)
    with pytest.raises(HTTPException):service.office.people.purchases.office_policy.purchase_source('receipt',receipt,second)
    assert service.office.finance.reimbursements.office_policy.receipt_scope(receipt,first,None)


def test_provisional_processing_does_not_change_confirmed_invoice_or_financial_fingerprint(receipts,monkeypatch):
    from datetime import date
    from finance_receipts.domain.schemas import ReceiptDraftFields
    from finance_receipts.persistence.uow import begin_immediate
    from finance_receipts.review.service import confirm_receipt
    from core.erp_office_receipts import ReceiptCommand
    import core.erp_office_receipts as module
    service,engine,raw,first,*_=receipts
    receipt=ingest(service,engine,raw,first).receipt.id
    with Session(engine) as session:
        begin_immediate(session)
        confirm_receipt(session,receipt,2,ReceiptDraftFields(document_kind='ordinary_invoice',currency='CNY',
            issuer_name='测试商家',invoice_number='123456789012',issue_date=date(2026,10,1),
            subtotal_fen=10000,tax_fen=1300,total_fen=11300),first['username'])
        session.commit()
    before=service.sources.receipt(receipt)
    # Isolate this assertion to native fields/fingerprint, without claiming a
    # mock request guard proves real login/CSRF/role acceptance.
    monkeypatch.setattr(module,'protected_write',lambda auth,lock,request,identity,operation:operation(lambda:None))
    body=ReceiptCommand(key='synthetic-processing',version=before['version'],reason='本机重新识别建议')
    result=service.mutate(None,first,receipt,body,'extract',lambda session:service.event(session,receipt,'extract',first,
        {'pages':[{'page':1,'method':'local-ocr','text':'测试重新读取建议'}],'fields':{'total_fen':999}}))
    after=service.sources.receipt(receipt)
    assert result['state']=='CONFIRMED' and after==before
    assert result['fields']['total_fen']==11300
