"""Current confirmation is distinct from immutable initial recognition facts."""
from html.parser import HTMLParser
import json
from uuid import uuid4

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.test_purchase_references import receipt_fixture
from finance_receipts.api.app import create_app
from finance_receipts.persistence.models import FieldCandidate, LedgerEntry, Receipt
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.review.service import append_review_edit, load_review_document
from finance_receipts.security.credentials import ADMIN_PASSWORD_HASH_ACCOUNT, SESSION_SIGNING_KEY_ACCOUNT
from finance_receipts.security.session import SESSION_COOKIE_NAME

PASSWORD='Synthetic-Receipt-Copy-Only-2026!'

class VisibleText(HTMLParser):
    def __init__(self, raw):
        super().__init__(); self.depth=0; self.parts=[]; self.feed(raw)
    def handle_starttag(self,tag,attrs):
        if tag=='details':
            if self.depth or 'open' not in dict(attrs): self.depth+=1
    def handle_endtag(self,tag):
        if tag=='details' and self.depth: self.depth-=1
    def handle_data(self,data):
        if not self.depth: self.parts.append(data)
    @property
    def text(self): return ' '.join(self.parts)

@pytest.fixture
def native(tmp_path):
    engine, identifier, fields, original=receipt_fixture(tmp_path,total=12345,confirmed=False)
    metadata=json.dumps(dict(schema_version='receipt-review-metadata/v1',
        field_confidence={'total_fen':0.99},classification=None,
        validation_errors=['applicable_field_missing:invoice_number','applicable_field_missing:tax_fen',
            'ocr_page_confidence_below_0.90:1']),ensure_ascii=False)
    candidate=fields.model_dump(mode='json'); candidate.update(invoice_number=None,tax_fen=None)
    with Session(engine) as db:
        begin_immediate(db)
        db.add(FieldCandidate(id=str(uuid4()),receipt_id=identifier,schema_version='receipt-fields/v1',
            fields_json=json.dumps(candidate),confidence_json=metadata))
        db.flush()
        append_review_edit(db,identifier,1,fields,'testadmin'); db.commit()
    class Credentials:
        password_hash=PasswordHasher(time_cost=1,memory_cost=8192,parallelism=1).hash(PASSWORD)
        def get_secret(self,account):
            if account==ADMIN_PASSWORD_HASH_ACCOUNT: return self.password_hash
            assert account==SESSION_SIGNING_KEY_ACCOUNT
            return 'fictional-receipt-copy-session-key-only-2026'
    app=create_app(engine=engine,credentials=Credentials())
    identity,token=app.state.session_manager.issue(authenticated=True)
    with TestClient(app,base_url='http://127.0.0.1',follow_redirects=False) as client:
        client.cookies.set(SESSION_COOKIE_NAME,token)
        yield dict(client=client,engine=engine,id=identifier,fields=fields,
            csrf=identity.csrf_token,metadata=metadata,root=tmp_path,original=original)
    engine.dispose()

def body(n,**changes):
    with Session(n['engine']) as db: current=load_review_document(db,n['id'])
    values={key:str(value) if value is not None else '' for key,value in current.fields.model_dump(mode='json').items()}
    values.update(csrf_token=n['csrf'],row_version=str(current.row_version),confirm_password=PASSWORD,
        archive_intent='archive',archive_period='2026-09')
    values.update(changes)
    return values

def confirm(n):
    response=n['client'].post('/receipts/'+n['id']+'/confirm',data=body(n))
    assert response.status_code==303,response.text

def get(n,suffix=''):
    response=n['client'].get('/receipts/'+n['id']+suffix)
    assert response.status_code==200,response.text
    return response.text

def unchanged_metadata(n):
    with Session(n['engine']) as db:
        assert json.loads(db.scalar(select(FieldCandidate.confidence_json)))==json.loads(n['metadata'])

@pytest.mark.parametrize('suffix',['','/confirm'])
def test_confirmed_current_fields_have_no_active_recognition_tasks(native,suffix):
    n=native;confirm(n);raw=get(n,suffix);visible=VisibleText(raw).text
    assert '待核对' not in visible
    assert '需核对的识别问题' not in visible
    assert '未识别到发票号码' not in visible and '未识别到税额' not in visible
    assert 'data-recognition-history' in raw
    assert '未识别到发票号码' in raw and '未识别到税额' in raw
    assert '99%' not in visible and '100%' not in visible
    assert '123.45' in visible
    unchanged_metadata(n)
    with Session(n['engine']) as db:
        assert db.get(Receipt,n['id']).state=='CONFIRMED'
        assert json.loads(db.scalar(select(LedgerEntry)).amounts_json)['total_fen']==12345

def test_confirmed_detail_is_summary_with_explicit_edit_consequence(native):
    n=native;confirm(n);raw=get(n);visible=VisibleText(raw).text
    assert '<h1>已确认的票据信息</h1>' in raw
    assert '已归档至 2026-09' in visible
    assert '修改已确认信息' in raw
    assert '保存修改后，需要重新确认才能交付。' in raw
    assert '<details class="receipt-edit"' in raw and '<details class="receipt-edit" open' not in raw
    assert '123.45' in visible and n['fields'].invoice_number in visible

def test_unconfirmed_receipt_keeps_actions_and_original_warning(native):
    raw=get(native);visible=VisibleText(raw).text
    assert '复核票据信息' in visible and '需核对的识别问题' in visible
    assert '未识别到发票号码' in visible
    assert '进入确认页面' in visible and '保存修改并重新复核' in visible
    assert 'data-recognition-history' not in raw
    unchanged_metadata(native)

def test_historical_saved_revision_is_not_presented_as_current_confirmation(native):
    n=native;confirm(n);raw=get(n,'?revision=1');visible=VisibleText(raw).text
    assert '<h1>历史票据记录</h1>' in raw
    assert '当时保存' in visible and '当前信息以票据详情为准' in visible
    assert '已归档至 2026-09' not in visible
    assert '待核对' not in visible and '需核对的识别问题' not in visible
    assert 'data-review-form' not in raw
    assert 'data-recognition-history' in raw
    unchanged_metadata(n)

def test_stale_saved_query_does_not_revive_review_after_confirmation(native):
    n=native;confirm(n);visible=VisibleText(get(n,'?saved=1')).text
    assert '修改已保存，请重新核对后确认' not in visible
    assert '已归档至 2026-09' in visible

def test_editing_confirmed_fields_returns_to_review_and_blocks_month_delivery(native):
    n=native;confirm(n)
    values=body(n,subtotal_fen='32100',tax_fen='0',total_fen='32100')
    response=n['client'].post('/receipts/'+n['id']+'/edit',data=values)
    assert response.status_code==303,response.text
    visible=VisibleText(get(n)).text
    assert '复核票据信息' in visible and '进入确认页面' in visible and '待核对' in visible
    with Session(n['engine']) as db:
        assert db.get(Receipt,n['id']).state=='REVIEW_REQUIRED'
    preview=n['client'].app.state.package_service.preview('2026-09')
    assert n['id'] not in {row.receipt_id for row in preview.items}
    unchanged_metadata(n)

@pytest.mark.parametrize('change,expected',[
    ({'confirm_password':'wrong-synthetic-password'},403),
    ({'csrf_token':'wrong-synthetic-csrf'},403),
    ({'row_version':'1'},409),
    ({'invoice_number':''},422),
    ({'total_fen':'99999'},422),
])
def test_copy_change_does_not_relax_confirmation_guards(native,change,expected):
    n=native
    response=n['client'].post('/receipts/'+n['id']+'/confirm',data=body(n,**change))
    assert response.status_code==expected,response.text
    with Session(n['engine']) as db:
        assert db.get(Receipt,n['id']).state=='REVIEW_REQUIRED'
        assert db.scalar(select(LedgerEntry)) is None
