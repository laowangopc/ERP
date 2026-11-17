import base64
import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.persistence.models import AuditEvent, FieldCandidate, Receipt, ReviewVersion
from support import Ocr, FIELDS

TEXT = '电子发票（普通发票）\n合计 ￥240.59 ￥2.41\n价税合计（大写）贰佰肆拾叁圆整 （小写）￥243.00'
WRONG = dict(subtotal_fen=237780, tax_fen=2410, total_fen=240190)
RIGHT = dict(subtotal_fen=24059, tax_fen=241, total_fen=24300)


def receipt(wb, text=TEXT):
    body = json.dumps({'choices':[{'index':0, 'finish_reason':'stop', 'message':{'role':'assistant','content':text}}]}).encode()
    raw = json.dumps({'schema_version':'provider-raw/v1','responses':[{'page_number':1,'body_base64':base64.b64encode(body).decode()}]}).encode()
    fields = {**FIELDS, **WRONG}
    normalized = json.dumps({'schema_version':'receipt-ocr/v1','fields':fields,'confidence':{k:.99 for k in fields if k != 'schema_version'},'page_numbers':[1]}).encode()
    rid, _ = wb.review(ocr=Ocr(text=text, fields=fields, raw=raw, normalized=normalized))
    wb.login()
    return rid


def form(wb, rid, **kwargs):
    return wb.form(rid, **{k:str(v) for k,v in WRONG.items()}, **kwargs)


def test_old_candidate_get_shows_conflict_without_rewriting_or_high_scores(wb):
    rid = receipt(wb)
    page = wb.client.get(f'/receipts/{rid}')
    assert 'data-amount-conflict' in page.text
    assert '243.00 元（识别原文）' in page.text
    assert '99%' not in page.text
    assert 'value="2401.90"' in page.text  # original candidate not silently rewritten
    with Session(wb.engine) as session:
        assert json.loads(session.scalar(select(FieldCandidate)).fields_json)['total_fen'] == WRONG['total_fen']
        assert session.scalar(select(ReviewVersion)) is None


def test_conflicting_amount_cannot_be_confirmed_by_posting_directly(wb):
    rid = receipt(wb)
    response = wb.client.post(f'/receipts/{rid}/confirm', data=form(wb, rid))
    assert response.status_code == 422
    assert '金额与识别原文存在冲突' in response.text
    with Session(wb.engine) as session:
        assert session.get(Receipt, rid).state == 'REVIEW_REQUIRED'
        assert session.scalar(select(ReviewVersion)) is None


def test_explicit_evidence_save_then_confirmation_preserves_candidate(wb):
    rid = receipt(wb)
    before = form(wb, rid)
    response = wb.client.post(f'/receipts/{rid}/amounts/from-evidence', data=before)
    assert response.status_code == 303
    page = wb.client.get(f'/receipts/{rid}')
    assert 'value="243.00"' in page.text
    assert 'data-amount-conflict' not in page.text
    assert wb.client.post(f'/receipts/{rid}/amounts/from-evidence', data=before).status_code == 409
    data = wb.form(rid, **{k:str(v) for k,v in RIGHT.items()})
    assert wb.client.post(f'/receipts/{rid}/confirm', data=data).status_code == 303
    with Session(wb.engine) as session:
        assert json.loads(session.scalar(select(FieldCandidate)).fields_json)['total_fen'] == WRONG['total_fen']
        assert len(session.scalars(select(ReviewVersion)).all()) == 2


def test_source_override_requires_explicit_acknowledgement_and_records_reason(wb):
    rid = receipt(wb)
    for overrides in ({'amount_override':'on'}, {'amount_override_reason':'ocr_amount_incorrect'},
                      {'amount_override':'on','amount_override_reason':'unknown'}):
        assert wb.client.post(f'/receipts/{rid}/confirm', data=form(wb,rid,**overrides)).status_code == 422
    response = wb.client.post(f'/receipts/{rid}/confirm', data=form(wb,rid,amount_override='on',amount_override_reason='ocr_amount_incorrect'))
    assert response.status_code == 303
    with Session(wb.engine) as session:
        audit = session.scalar(select(AuditEvent).where(AuditEvent.action=='review.amount_override'))
        assert audit.result == 'ocr_amount_incorrect'


def test_evidence_save_requires_csrf(wb):
    rid = receipt(wb)
    data = form(wb, rid)
    data['csrf_token'] = 'invalid'
    assert wb.client.post(f'/receipts/{rid}/amounts/from-evidence', data=data).status_code == 403


def test_ambiguous_source_cannot_be_saved_as_a_guessed_amount(wb):
    rid = receipt(wb, TEXT+'\n价税合计（小写）：999.00')
    assert wb.client.post(f'/receipts/{rid}/amounts/from-evidence', data=form(wb,rid)).status_code == 422
    assert wb.client.post(f'/receipts/{rid}/confirm', data=form(wb,rid)).status_code == 422
