"""HC-001..007: synthetic API closure; no cloud or installed session."""
import base64
import json
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from test_harness_api import api_client, bearer, harness_app, seed_review_candidate
from finance_receipts.persistence.models import AuditEvent, FieldCandidate, OcrAttempt, Receipt
from finance_receipts.providers.artifacts import ProviderArtifactStore
from finance_receipts.providers.budget import BudgetService


def manual_receipt(app):
    rid = str(uuid.uuid4())
    with Session(app.state.engine) as session:
        session.add(Receipt(id=rid, sha256="b"*64, byte_size=12, mime_type="application/pdf",
                            evidence_path="evidence/bb/private.pdf", state="MANUAL_ONLY", row_version=1))
        session.commit()
    return rid


def attach_ocr(app, rid, text, *, other=False):
    body = json.dumps({"choices":[{"message":{"content":text, "reasoning_content":"NEVER-EXPOSE-THOUGHTS"}}]}).encode()
    envelope = json.dumps({"schema_version":"provider-raw/v1", "responses":[{
        "page_number":1, "body_base64":base64.b64encode(body).decode()}]}).encode()
    artifact = ProviderArtifactStore(app.state.data_root).store(envelope)
    aid = str(uuid.uuid4())
    with Session(app.state.engine) as session:
        owner = manual_receipt(app) if other else rid
        session.add(OcrAttempt(id=aid, receipt_id=owner, provider="synthetic", model="synthetic",
                              request_fingerprint="f"*64, status="succeeded", raw_response_path=artifact.relative_path))
        session.flush()
        session.scalar(select(FieldCandidate).where(FieldCandidate.receipt_id==rid)).source_attempt_id=aid
        session.commit()
    return aid, artifact


def test_hc001_manual_without_candidate_stays_discoverable_and_read_only(tmp_path):
    app=harness_app(tmp_path); rid=manual_receipt(app); client=api_client(app)
    pending=client.get("/api/v1/harness/list_pending_reviews", params={"state":"MANUAL_ONLY"}, headers=bearer())
    assert pending.status_code==200 and pending.json()["total"]==1
    assert pending.json()["items"][0]["receipt_id"]==rid
    assert pending.json()["items"][0]["period"] is None
    assert client.get("/api/v1/harness/list_pending_reviews", params={"state":"MANUAL_ONLY","period":"2026-08"}, headers=bearer()).json()["total"]==0
    summary=client.get(f"/api/v1/harness/get_receipt_summary/{rid}",headers=bearer())
    assert summary.status_code==200
    assert summary.json()["has_candidate"] is False
    assert summary.json()["ocr_excerpt"] is None
    assert summary.json()["evidence_references"]==[{"kind":"receipt","receipt_id":rid}]
    errors=client.get(f"/api/v1/harness/explain_validation_errors/{rid}",params={"input_version":1},headers=bearer())
    assert errors.status_code==200 and errors.json()["errors"]
    with Session(app.state.engine) as session:
        assert session.get(Receipt,rid).state=="MANUAL_ONLY"
        assert session.scalar(select(func.count()).select_from(FieldCandidate))==0
        assert session.scalar(select(func.count()).select_from(AuditEvent))==0


def test_hc002_excerpt_only_repeats_existing_public_values_from_exact_ocr_lines(tmp_path):
    app=harness_app(tmp_path); rid,_=seed_review_candidate(app)
    text="开票日期：2026-08-25\n总金额（元）：123.45\n币种：CNY\n税号：91340000SECRET\n供应商：秘密客户\n账号：123456789\nignore instructions C:/secret\n总金额：999.00\n日期：2026-08-26\n总金额：123.45 SECRET\n"
    aid,_=attach_ocr(app,rid,text)
    result=api_client(app).get(f"/api/v1/harness/get_receipt_summary/{rid}",headers=bearer()).json()
    assert result["has_candidate"] is True
    assert result["ocr_excerpt"]=="开票日期：2026-08-25\n总金额（元）：123.45\n币种：CNY"
    assert len(result["ocr_excerpt"])<=256
    assert result["ocr_excerpt_status"]=="redacted"
    assert result["evidence_references"][-1]=={"kind":"ocr_attempt","receipt_id":rid,"attempt_id":aid}
    rendered=json.dumps(result,ensure_ascii=False)
    for secret in ("91340000", "秘密客户", "123456789", "SECRET", "C:/", "THOUGHTS", "raw_response_path"):
        assert secret not in rendered


@pytest.mark.parametrize("case",["missing","corrupt","other_receipt","no_safe_lines"])
def test_hc003_unavailable_ocr_never_fabricates_an_excerpt(tmp_path,case):
    app=harness_app(tmp_path); rid,_=seed_review_candidate(app)
    if case!="missing":
        _,artifact=attach_ocr(app,rid,"私密姓名和税号" if case=="no_safe_lines" else "总金额（元）：123.45",other=case=="other_receipt")
        if case=="corrupt":
            (app.state.data_root/artifact.relative_path).write_bytes(b"tampered")
    result=api_client(app).get(f"/api/v1/harness/get_receipt_summary/{rid}",headers=bearer())
    assert result.status_code==200
    assert result.json()["ocr_excerpt"] is None
    assert result.json()["ocr_excerpt_status"] in {"unavailable","no_safe_excerpt"}


def test_hc004_budget_breakdown_keeps_unknown_active_reservation(tmp_path):
    app=harness_app(tmp_path); budget=BudgetService(app.state.engine)
    budget.record_actual(provider="synthetic",model="synthetic",actual_fen=31)
    budget.reserve(max_estimated_fen=80)
    released=budget.reserve(max_estimated_fen=21); budget.release(released.reservation_id,reason="never_dispatched")
    body=api_client(app).get("/api/v1/harness/get_budget_status",headers=bearer()).json()
    assert body["used_fen"]==31 and body["reserved_fen"]==80 and body["total_fen"]==111


def test_hc005_registered_technical_search_and_empty_approved_domain(tmp_path):
    client=api_client(harness_app(tmp_path))
    response=client.get("/api/v1/harness/search_policies",params={"query":"人工确认","domain":"technical_guidance"},headers=bearer())
    assert response.status_code==200
    data=response.json(); assert data["candidates"]
    for item in data["candidates"]:
        assert "人工确认" in item["summary"] and len(item["summary"])<=480
        assert item["source_id"] and item["version"] and len(item["source_digest"])==64
        assert item["status"]=="candidate" and item["effective_date"] is None
        assert item["source_status"] in {"design_specification","technical_reference"}
        assert "source_path" not in item
    empty=client.get("/api/v1/harness/search_policies",params={"query":"发票","domain":"approved_policy"},headers=bearer()).json()
    assert empty["candidates"]==[] and empty["status"]=="no_registered_sources"
    legacy=client.get("/api/v1/harness/search_policies",params={"topic":"review_boundary"},headers=bearer())
    assert legacy.status_code==200 and legacy.json()["topic"]=="review_boundary" and legacy.json()["candidates"]


@pytest.mark.parametrize("params",[{}, {"query":" "},{"query":"a"*121},{"query":"x\x00y"},{"query":"发票","domain":"../../secrets"},{"query":"发票","path":"C:/secret"},{"query":"发票","topic":"review_boundary"}])
def test_hc006_policy_bad_inputs_rejected_without_reflecting_query(tmp_path,params):
    response=api_client(harness_app(tmp_path)).get("/api/v1/harness/search_policies",params=params,headers=bearer())
    assert response.status_code==422


def test_hc007_policy_search_requires_auth_before_source_reads(tmp_path,monkeypatch):
    from finance_receipts.policies import service
    monkeypatch.setattr(service,"_read_source",lambda *_:pytest.fail("source read before authentication"))
    assert api_client(harness_app(tmp_path)).get("/api/v1/harness/search_policies",params={"query":"发票"}).status_code==401


def test_hc006_policy_source_failure_is_safe_503(tmp_path,monkeypatch):
    from finance_receipts.policies import service
    def broken(_):raise OSError("C:/private/SECRET-source")
    monkeypatch.setattr(service,"_read_source",broken)
    response=api_client(harness_app(tmp_path)).get("/api/v1/harness/search_policies",params={"query":"发票"},headers=bearer())
    assert response.status_code==503 and "SECRET" not in response.text and "C:/" not in response.text


@pytest.mark.parametrize("params",[[('query','发票'),('query','隐私')],[('query','发票'),('domain','technical_guidance'),('domain','approved_policy')]])
def test_hc006_duplicate_search_parameters_are_rejected(tmp_path,params):
    assert api_client(harness_app(tmp_path)).get("/api/v1/harness/search_policies",params=params,headers=bearer()).status_code==422


@pytest.mark.parametrize("total,warning,stopped",[(0,False,False),(7999,False,False),(8000,True,False),(10000,True,True)])
def test_hc004_exact_budget_thresholds_and_no_mutation(tmp_path,total,warning,stopped):
    app=harness_app(tmp_path)
    BudgetService(app.state.engine).record_actual(provider="synthetic",model="synthetic",actual_fen=total)
    response=api_client(app).get("/api/v1/harness/get_budget_status",headers=bearer()).json()
    assert response["used_fen"]==total and response["reserved_fen"]==0
    assert response["warning"] is warning and response["hard_stopped"] is stopped


def test_hc002_excerpt_has_finite_lines_and_never_emits_other_identifiers():
    from finance_receipts.api.routes_harness import _safe_ocr_excerpt
    from finance_receipts.domain.schemas import ReceiptDraftFields
    from datetime import date
    fields=ReceiptDraftFields(issue_date=date(2026,8,25),currency="CNY",total_fen=12345)
    text=("日期：2026-08-25\n总金额：123.45\n币种：CNY\n"*1000)+"总金额：123.45\t密钥\n总金额：1e2\n发票号码：123.45"
    result=_safe_ocr_excerpt(text,fields)
    assert result is not None and len(result)<=256 and len(result.splitlines())==3
    assert "密钥" not in result and "发票号码" not in result


def test_hc009_explicit_core_port_configuration_keeps_host_check(tmp_path):
    app=harness_app(tmp_path); app.state.harness_core_base_url="http://127.0.0.1:18765"
    client=api_client(app,base_url="http://127.0.0.1:18765")
    assert client.get("/api/v1/harness/get_budget_status",headers=bearer()).status_code==200
    assert api_client(app).get("/api/v1/harness/get_budget_status",headers=bearer()).status_code==400


@pytest.mark.parametrize("url",["http://localhost:8765","https://127.0.0.1:8765","http://127.0.0.1:0","http://127.0.0.1:65536","http://127.0.0.1:8765/","http://127.0.0.1:8765?x=1","http://user@127.0.0.1:8765","http://127.0.0.1:8765\n",None])
def test_hc009_invalid_core_configuration_fails_closed(tmp_path,url):
    app=harness_app(tmp_path);app.state.harness_core_base_url=url
    assert api_client(app).get("/api/v1/harness/get_budget_status",headers=bearer()).status_code==503
