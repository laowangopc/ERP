"""FC-REC-004/005: explicit single-receipt cloud request, no actual cloud."""
from sqlalchemy import select
from sqlalchemy.orm import Session
import pytest

from finance_receipts.persistence.models import Receipt, Job, FieldCandidate, AuditEvent
from finance_receipts.runtime.worker import RuntimeWorker
from support import csrf


def manual_receipt(wb):
    rid = wb.accept().receipt.id
    RuntimeWorker(wb.engine, wb.root).run_once()
    with Session(wb.engine) as session:
        assert session.get(Receipt, rid).state == 'MANUAL_ONLY'
    return rid


def submit(wb, rid, **overrides):
    page = wb.client.get(f'/receipts/{rid}')
    with Session(wb.engine) as session:
        version = session.get(Receipt, rid).row_version
    data = {'csrf_token': csrf(page.text), 'row_version': str(version), 'cloud_consent': 'yes'}
    return wb.client.post(f'/receipts/{rid}/recognize', data={**data, **overrides})


def test_fc_rec004_person_can_schedule_only_unattempted_manual_receipt(wb):
    rid = manual_receipt(wb)
    wb.login(); wb.app.state.cloud_receipts_enabled = True
    assert '识别这张票据' in wb.client.get(f'/receipts/{rid}').text
    assert submit(wb, rid).status_code == 303
    assert submit(wb, rid).status_code == 409
    with Session(wb.engine) as session:
        assert session.get(Receipt, rid).state == 'OCR_PENDING'
        assert session.scalar(select(Job).where(Job.operation == 'OCR')).status == 'PENDING'
        assert session.scalar(select(FieldCandidate)) is None
        assert len(session.scalars(select(AuditEvent).where(AuditEvent.action == 'OCR_REQUESTED', AuditEvent.actor_type == 'human')).all()) == 1


@pytest.mark.parametrize('case', ['offline', 'consent', 'csrf', 'version'])
def test_fc_rec004_invalid_request_cannot_queue(wb, case):
    rid = manual_receipt(wb); wb.login()
    wb.app.state.cloud_receipts_enabled = case != 'offline'
    args = {'consent': {'cloud_consent': ''}, 'csrf': {'csrf_token': 'wrong'}, 'version': {'row_version': '0'}}.get(case, {})
    assert submit(wb, rid, **args).status_code in {403, 409, 422}
    with Session(wb.engine) as session:
        assert session.get(Receipt, rid).state == 'MANUAL_ONLY'
        assert session.scalar(select(Job).where(Job.operation == 'OCR')).status == 'MANUAL'


def test_fc_rec004_candidate_or_confirmed_receipt_cannot_be_reprocessed(wb):
    rid, _ = wb.review(); wb.login(); wb.app.state.cloud_receipts_enabled = True
    assert submit(wb, rid).status_code == 409
    assert wb.confirm(rid).status_code == 303
    assert submit(wb, rid).status_code == 409


def test_fc_rec005_modes_and_upload_consent(wb):
    rid = manual_receipt(wb); wb.login()
    page = wb.client.get(f'/receipts/{rid}')
    assert '本次没有调用识别模型' in page.text
    assert '识别这张票据' not in page.text
    wb.app.state.cloud_receipts_enabled = True
    page = wb.client.get('/')
    assert '云端识别已开启' in page.text
    assert 'cloud_consent' in page.text
    assert '离线试用 ·' not in page.text
    result = wb.client.post('/receipts/upload', data={'csrf_token': csrf(page.text)}, files={'file': ('example.pdf', b'%PDF-test', 'application/pdf')})
    assert result.status_code == 422


def test_fc_rec004_unauthenticated_and_duplicate_fields_cannot_queue(wb):
    rid = manual_receipt(wb)
    wb.app.state.cloud_receipts_enabled = True
    assert wb.client.post(f'/receipts/{rid}/recognize', data={}).status_code == 401
    wb.login()
    token = csrf(wb.client.get(f'/receipts/{rid}').text)
    body = f'csrf_token={token}&row_version=1&cloud_consent=yes&cloud_consent=yes'
    assert wb.client.post(f'/receipts/{rid}/recognize',content=body,headers={'Content-Type':'application/x-www-form-urlencoded'}).status_code == 422
    with Session(wb.engine) as session:
        assert session.get(Receipt,rid).state == 'MANUAL_ONLY'


def test_fc_rec004_prior_attempt_disables_retry_even_in_manual_state(wb):
    import uuid
    from finance_receipts.persistence.models import OcrAttempt
    rid = manual_receipt(wb)
    with Session(wb.engine) as session:
        session.add(OcrAttempt(id=str(uuid.uuid4()),receipt_id=rid,provider='synthetic',model='synthetic',request_fingerprint='a'*64,status='failed',cost_fen=0))
        session.commit()
    wb.login(); wb.app.state.cloud_receipts_enabled = True
    assert '识别这张票据' not in wb.client.get(f'/receipts/{rid}').text
    assert submit(wb,rid).status_code == 409
