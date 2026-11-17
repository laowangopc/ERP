"""FC-REC-006: ordinary upload to model adapters, human archive, search and ZIP.

Only provider HTTP is stubbed. No existing manifest registration or user data.
"""
from io import BytesIO
import json
from pathlib import Path
import runpy
import zipfile
import httpx
import respx
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.persistence.models import Receipt, FieldCandidate, LedgerEntry, OcrAttempt
from finance_receipts.runtime.receipt_registry import SiliconFlowReceiptRegistry
from finance_receipts.runtime.service import RuntimeService
from support import TestClient, csrf, pdf_bytes

HELPERS = runpy.run_path(str(Path(__file__).parents[1] / 'runtime/test_siliconflow_runtime.py'))
TEXT = ('电子发票（普通发票）\n发票号码：FC-202609-001\n开票日期：2026年09月01日\n'
        '销售方信息\n名称：合成办公供应商\n金额 税率/征收率 税额\n'
        '100.00 13% 13.00\n价税合计（大写）壹佰壹拾叁圆整\n（小写）¥113.00')


def test_fc_rec006_ordinary_upload_to_download_and_restart(tmp_path):
    credentials = HELPERS['credentials']()
    body = pdf_bytes('FC closure synthetic invoice 113.00 2026-09-01')
    vision_json = HELPERS['sf_response']().json()
    vision_json['choices'][0]['message']['content'] = TEXT
    structuring_json = HELPERS['sf_response']().json()
    structuring_json['choices'][0]['message']['content'] = json.dumps({
        'schema_version':'receipt-ocr/v1',
        'fields':{
            'schema_version':'receipt-fields/v1',
            'document_kind':'ordinary_invoice',
            'expense_category_candidate':None,
            'issuer_name':'合成办公供应商',
            'invoice_number':'FC-202609-001',
            'issue_date':'2026-09-01',
            'currency':'CNY',
            'subtotal_fen':10000,
            'tax_fen':1300,
            'total_fen':11300,
        },
        'confidence':{
            'document_kind':0.99,'issuer_name':0.98,'invoice_number':0.99,
            'issue_date':0.99,'currency':0.97,'subtotal_fen':0.98,
            'tax_fen':0.98,'total_fen':0.99,
        },
        'page_numbers':[1],
    },ensure_ascii=False)
    classification_json = HELPERS['sf_response']().json()
    classification_json['choices'][0]['message']['content'] = '{"document_kind":"ordinary_invoice","confidence":0.99}'
    registry = SiliconFlowReceiptRegistry(credentials, allow_receipt_cloud=True)
    with respx.mock(assert_all_mocked=True, assert_all_called=True) as router:
        cloud = router.post(HELPERS['SF_ENDPOINT']).mock(side_effect=[
            httpx.Response(200,json=vision_json),
            httpx.Response(200,json=structuring_json),
            httpx.Response(200,json=classification_json),
        ])
        with RuntimeService(tmp_path, credentials=credentials, registry=registry, execution_kind='PAID') as runtime:
            client = TestClient(runtime.app,base_url='http://127.0.0.1',follow_redirects=False)
            page = client.get('/login')
            assert client.post('/login',data={'username':'admin','password':'correct','csrf_token':csrf(page.text)}).status_code == 303
            page = client.get('/')
            upload = client.post('/receipts/upload',data={'csrf_token':csrf(page.text),'cloud_consent':'yes'},files={'file':('ordinary.pdf',body,'application/pdf')})
            assert upload.status_code == 303
            rid = upload.headers['location'].split('/')[-1]
            runtime.tick()
            with Session(runtime.engine) as session:
                receipt = session.get(Receipt,rid)
                assert receipt.state == 'REVIEW_REQUIRED'
                assert session.scalar(select(LedgerEntry)) is None
                candidate = session.scalar(select(FieldCandidate))
                fields = json.loads(candidate.fields_json)
                metadata = json.loads(candidate.confidence_json)
                assert fields['issuer_name']=='合成办公供应商' and fields['total_fen']==11300
                assert fields['issue_date']=='2026-09-01' and fields['invoice_number']=='FC-202609-001'
                assert fields['document_kind']=='ordinary_invoice' and fields['currency']=='CNY'
                assert fields['subtotal_fen']==10000 and fields['tax_fen']==1300
                assert metadata['field_confidence']['total_fen']==0.99
                assert metadata['validation_errors']==['ocr_page_confidence_below_0.90:1']
                version = receipt.row_version
            page = client.get(f'/receipts/{rid}')
            assert '合成办公供应商' in page.text
            data={key:'' if value is None else str(value) for key,value in fields.items()}
            # The model's classification is advisory; the person chooses it.
            data.update(document_kind='ordinary_invoice',expense_category_candidate='office',csrf_token=csrf(page.text),row_version=str(version),confirm_password='correct',archive_intent='archive',archive_period='2026-09')
            assert client.post(f'/receipts/{rid}/confirm',data=data).status_code==303
            runtime.tick(); runtime.tick()
            found = client.get('/search',params={'q':'合成办公供应商'})
            assert found.status_code==200 and f'/receipts/{rid}' in found.text
            month=client.get('/monthly',params={'period':'2026-09'})
            built=client.post('/archive/2026-09/build',data={'csrf_token':csrf(month.text),'confirm_password':'correct'})
            assert built.status_code==201, built.text
            package_id=built.json()['package_id']
            download=client.get(f'/packages/{package_id}/download')
            assert download.status_code==200
            with zipfile.ZipFile(BytesIO(download.content)) as archive:
                assert any(archive.read(name)==body for name in archive.namelist())
                assert any(name.endswith('.csv') for name in archive.namelist())
            duplicate=client.post('/receipts/upload',data={'csrf_token':csrf(month.text),'cloud_consent':'yes'},files={'file':('again.pdf',body,'application/pdf')})
            assert duplicate.status_code==303 and duplicate.headers['location']=='/?status=duplicate'
        with RuntimeService(tmp_path,credentials=credentials,registry=registry,execution_kind='PAID') as reopened:
            reopened.tick()
            with Session(reopened.engine) as session:
                assert session.get(Receipt,rid).state=='CONFIRMED'
                assert session.scalar(select(LedgerEntry.period))=='2026-09'
                assert len(session.scalars(select(OcrAttempt)).all())==1
            assert reopened.app.state.package_service.is_consumable(package_id)
        assert cloud.call_count==3
