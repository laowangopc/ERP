"""The optional same-host model may advise, never approve or mutate a workflow."""

from datetime import date
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from agents.local_workflow_model import AdvisorUnavailable, LocalWorkflowModel
from app import create_app
from core.mode import data_root
from tests.conftest import PASSWORD


def workbench(tmp_path, responder=None, *, mode="synthetic-only", origin="http://127.0.0.1:19437"):
    root = tmp_path / "run"
    root.parent.mkdir(parents=True, exist_ok=True)
    if mode == "production":
        data_root(root, mode, initialize=True)
    else:
        root.mkdir()
        (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    app = create_app(root, password=PASSWORD, mode=mode, today=lambda: date(2026, 9, 24),
                     local_model_origin=origin, local_model_id="local/Qwen3-8B",
                     local_model_transport=httpx.MockTransport(responder or (lambda _: httpx.Response(503))))
    client = TestClient(app, base_url="http://127.0.0.1")
    csrf = client.post("/api/login", json={"username": "admin", "password": PASSWORD}).json()["csrf"]
    client.headers["x-csrf-token"] = csrf
    return client, app


def active_template(client, domain, name="报修登记", code=None):
    base = f"/api/workflows/{domain}/templates"
    draft = client.post(base, json={"key": str(uuid4()), "definition": {
        "code": code or "MODEL-" + domain.upper(), "name": name, "purpose": "按申请登记并核对办理结果",
        "materials": [], "steps": [{"key": "check", "title": "核对申请",
                                  "instructions": "人工核对材料后记录结果"}],
    }}).json()
    assert draft["id"]
    published = client.post(base + "/" + draft["id"] + "/action", json={
        "key": str(uuid4()), "version": draft["version"], "action": "publish",
        "confirmed": True, "note": "经人工核对后启用",
    })
    assert published.status_code == 200, published.text
    return published.json()


def completion(template_id, *, confidence="high", clarification=False):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
        "template_id": template_id, "confidence": confidence,
        "needs_clarification": clarification,
    })}}]})


def read_answer(answer="先核对当前记录，再由你确认办理结果。", *, confidence="high",
                next_steps=None, warnings=None, evidence_indexes=None):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
        "answer": answer,
        "next_steps": next_steps or ["打开办理记录核对依据"],
        "warnings": warnings or [],
        "confidence": confidence,
        "evidence_indexes": evidence_indexes or [0],
    }, ensure_ascii=False)}}]})


def knowledge_answer(answer="资料摘录显示需先核对已生效制度。", *, confidence="high",
                     warnings=None, citation_indexes=None):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
        "answer": answer,
        "citation_indexes": citation_indexes or [0],
        "warnings": warnings or [],
        "confidence": confidence,
    }, ensure_ascii=False)}}]})


@pytest.mark.parametrize("domain", ["finance", "legal", "people", "admin"])
def test_model_advises_domain_template_but_human_approval_starts_workflow(tmp_path, domain):
    observed = []
    selected = []

    def responder(request):
        observed.append(request)
        return completion(selected[0])

    client, _ = workbench(tmp_path, responder)
    template = active_template(client, domain)
    selected.append(template["id"])
    question = "办公室打印机坏了，帮我匹配报修流程"
    response = client.post(f"/api/agents/{domain}/workflow-suggestion", json={
        "question": question, "synthetic": True})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["match"] == {"template_id": template["id"], "name": "报修登记", "revision": 1}
    assert result["requires_human_confirmation"] is True
    assert result["mutated"] is False and result["proposed"] is False
    assert len(observed) == 1
    assert str(observed[0].url) == "http://127.0.0.1:19437/v1/chat/completions"
    sent = json.loads(observed[0].content)
    assert sent["model"] == "local/Qwen3-8B"
    assert question in sent["messages"][1]["content"]
    assert template["id"] in sent["messages"][1]["content"]
    assert client.get(f"/api/workflows/{domain}/cases").json() == []
    assert client.get("/api/agent-runs/proposals").json() == []

    proposal = client.post("/api/agent-runs/proposals", json={
        "domain": domain, "intent": domain + ".workflow.start",
        "payload": {"template_id": result["match"]["template_id"]},
        "request_key": "model-advice-" + domain,
    }).json()
    assert proposal["status"] == "pending_approval"
    assert client.post("/api/agent-runs/proposals/" + proposal["id"] + "/execute").status_code == 409
    assert client.post("/api/agent-runs/proposals/" + proposal["id"] + "/approve", json={}).status_code == 200
    created = client.post("/api/agent-runs/proposals/" + proposal["id"] + "/execute")
    assert created.status_code == 200, created.text
    assert len(client.get(f"/api/workflows/{domain}/cases").json()) == 1


@pytest.mark.parametrize("decision", [
    {"template_id": "missing-id", "confidence": "high", "needs_clarification": False},
    {"template_id": None, "confidence": "high", "needs_clarification": True},
    {"template_id": "selected", "confidence": "low", "needs_clarification": False},
    {"template_id": "selected", "confidence": "high", "needs_clarification": True},
])
def test_unreliable_model_decisions_fall_back_to_manual(tmp_path, decision):
    selected = []

    def responder(_):
        value = {**decision, "template_id": selected[0] if decision["template_id"] == "selected" else decision["template_id"]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(value)}}]})

    client, _ = workbench(tmp_path, responder)
    selected.append(active_template(client, "admin")["id"])
    response = client.post("/api/agents/admin/workflow-suggestion", json={
        "question": "可能需要申请一个东西", "synthetic": True})
    assert response.status_code == 200, response.text
    assert response.json()["match"] is None
    assert client.get("/api/agent-runs/proposals").json() == []


@pytest.mark.parametrize("answer", [
    httpx.Response(302, headers={"location": "https://example.com/v1/chat/completions"}),
    httpx.Response(200, json={"choices": [{"message": {"content": "not-json"}}]}),
    httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]}),
    httpx.Response(200, content=b"x" * 17000, headers={"content-type": "application/json"}),
])
def test_invalid_or_redirected_model_reply_fails_closed(tmp_path, answer):
    client, _ = workbench(tmp_path, lambda _: answer)
    active_template(client, "admin")
    response = client.post("/api/agents/admin/workflow-suggestion", json={
        "question": "帮我登记报修", "synthetic": True})
    assert response.status_code == 503
    assert "example.com" not in response.text
    assert client.get("/api/agent-runs/proposals").json() == []


def test_no_active_template_skips_model_and_unconfigured_status(tmp_path, client):
    def no_call(_):
        raise AssertionError("no model call without an active template")

    configured, _ = workbench(tmp_path / "configured", no_call)
    result = configured.post("/api/agents/admin/workflow-suggestion", json={
        "question": "帮我登记报修", "synthetic": True})
    assert result.status_code == 200 and result.json()["match"] is None
    assert client.get("/api/agents/workflow-suggestion/status").json()["configured"] is False
    assert client.post("/api/agents/admin/workflow-suggestion", json={
        "question": "帮我登记报修", "synthetic": True}).status_code == 503


def test_retired_template_is_not_sent_or_accepted(tmp_path):
    seen = []
    retired_id = []

    def responder(request):
        seen.append(json.loads(request.content))
        return completion(retired_id[0])

    client, _ = workbench(tmp_path, responder)
    retired = active_template(client, "admin", code="MODEL-RETIRED")
    active = active_template(client, "admin", name="办公采购", code="MODEL-ACTIVE")
    retired_id.append(retired["id"])
    stopped = client.post("/api/workflows/admin/templates/" + retired["id"] + "/action", json={
        "key": str(uuid4()), "version": retired["version"], "action": "retire",
        "confirmed": True, "note": "测试停用旧流程",
    })
    assert stopped.status_code == 200, stopped.text
    response = client.post("/api/agents/admin/workflow-suggestion", json={
        "question": "办理办公采购", "synthetic": True})
    assert response.status_code == 200 and response.json()["match"] is None
    sent = seen[0]["messages"][1]["content"]
    assert active["id"] in sent and retired["id"] not in sent


def test_suggestion_rejects_wrong_data_mode_domain_and_unauthenticated(tmp_path):
    client, _ = workbench(tmp_path)
    assert client.post("/api/agents/admin/workflow-suggestion", json={
        "question": "我要报修", "synthetic": False}).status_code == 422
    assert client.post("/api/agents/unknown/workflow-suggestion", json={
        "question": "我要报修", "synthetic": True}).status_code == 404
    assert TestClient(client.app, base_url="http://127.0.0.1").get(
        "/api/agents/workflow-suggestion/status").status_code == 401
    real, _ = workbench(tmp_path / "real", mode="production")
    assert real.post("/api/agents/admin/workflow-suggestion", json={
        "question": "我要报修", "synthetic": True}).status_code == 422


@pytest.mark.parametrize("origin", [
    "https://api.example.com/v1", "http://192.168.1.10:19437", "http://127.0.0.1:19437/path",
    "http://127.0.0.1:19437@evil.example", "http://127.0.0.1:80", "http://127.0.0.1:19437?x=1", None,
])
def test_model_origin_must_be_exact_same_host_loopback(origin):
    with pytest.raises(ValueError):
        LocalWorkflowModel(origin, "local/Qwen3-8B")


def test_read_answer_rewrites_only_bounded_context(tmp_path):
    observed = []

    def responder(request):
        observed.append(json.loads(request.content))
        return read_answer(warnings=["依据变化后需要重新核对"], evidence_indexes=[0])

    model = LocalWorkflowModel("http://127.0.0.1:19437", "local/Qwen3-8B",
                               transport=httpx.MockTransport(responder))
    result = model.answer_read_tool("admin", "下一步怎么办？", context={
        "tool": "admin.review_checks",
        "coverage": "只读摘要",
        "items": [{"kind": "purchase", "due": "2026-09-30", "message": "办公采购：核对付款"}],
        "evidence": [{"kind": "purchase", "label": "办公采购"}],
    }, evidence_count=1)
    assert result["confidence"] == "high"
    assert result["warnings"] == ["依据变化后需要重新核对"]
    sent = observed[0]["messages"][1]["content"]
    assert "办公采购" in sent
    assert "case_id" not in sent and "record_id" not in sent
    assert "原件" in observed[0]["messages"][0]["content"]


@pytest.mark.parametrize("decision", [
    {"answer": "x", "next_steps": [], "warnings": [], "confidence": "low", "evidence_indexes": []},
    {"answer": "x", "next_steps": [], "warnings": [], "confidence": "high", "evidence_indexes": [1]},
    {"answer": "x", "next_steps": ["a"], "warnings": [], "confidence": "high"},
])
def test_read_answer_rejects_uncertain_or_invalid_reply(decision):
    def responder(_):
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(decision)}}]})

    model = LocalWorkflowModel("http://127.0.0.1:19437", "local/Qwen3-8B",
                               transport=httpx.MockTransport(responder))
    if decision.get("confidence") == "low":
        assert model.answer_read_tool("admin", "下一步？", context={"evidence": []}, evidence_count=0) is None
    else:
        with pytest.raises(AdvisorUnavailable):
            model.answer_read_tool("admin", "下一步？", context={"evidence": []}, evidence_count=0)


def test_knowledge_answer_uses_only_verified_excerpt_metadata():
    observed = []

    def responder(request):
        observed.append(json.loads(request.content))
        return knowledge_answer(warnings=["仍需回看原文状态"])

    model = LocalWorkflowModel("http://127.0.0.1:19437", "local/Qwen3-8B",
                               transport=httpx.MockTransport(responder))
    result = model.answer_knowledge("制度更新怎么确认？", [{
        "title": "知识治理与更新SOP", "excerpt": "批准后更新索引。",
        "citation": "98-公司共享信息/知识库/12-知识治理与更新SOP.md:7",
        "version": "v1.0", "as_of": "2026-09-24", "status": "D",
        "source_hash": "a" * 64,
    }])
    assert result["confidence"] == "high"
    assert result["citation_indexes"] == [0]
    sent = observed[0]["messages"][1]["content"]
    assert "批准后更新索引" in sent
    assert "source_hash" not in sent and "a" * 64 not in sent
    assert "不得补造事实" in observed[0]["messages"][0]["content"]
