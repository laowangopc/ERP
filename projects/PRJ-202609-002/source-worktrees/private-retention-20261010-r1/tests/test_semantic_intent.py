"""G-03 bounded semantic intent routing and fail-closed model fallback."""

from datetime import date
import json

import httpx
from fastapi.testclient import TestClient

from agents.semantic_intent import route_deterministic
from app import create_app
from tests.conftest import PASSWORD


def test_deterministic_router_prefers_specific_read_intents():
    receipt = route_deterministic("finance", "请看一下发票收件箱")
    assert receipt["intent"] == "finance.receipt.search"
    assert receipt["confidence"] == "high"
    assert receipt["mutated"] is False

    reminder = route_deterministic("legal", "合同有哪些逾期事项需要催办")
    assert reminder["intent"] == "legal.attention"
    assert reminder["needs_clarification"] is False


def test_workflow_language_is_never_treated_as_approved_write():
    result = route_deterministic("admin", "办公室空调坏了，安排报修")
    assert result["intent"] == "admin.workflow.start"
    assert result["needs_clarification"] is True
    assert result["requires_human_confirmation"] is True
    assert result["mutated"] is False


def test_generic_workflow_word_requires_domain_or_matter_context():
    result = route_deterministic("admin", "我想办理")
    assert result["intent"] is None
    assert result["needs_clarification"] is True
    assert "职能或事项类别" in result["message"]
    assert result["mutated"] is False


def test_each_domain_matter_can_open_only_a_clarified_workflow_candidate():
    cases = {
        "finance": "我要申请费用报销",
        "legal": "我要发起合同审查",
        "people": "我要办理员工入职",
        "admin": "我要登记办公采购",
    }
    for domain, question in cases.items():
        result = route_deterministic(domain, question)
        assert result["intent"] == f"{domain}.workflow.start"
        assert result["confidence"] == "medium"
        assert result["needs_clarification"] is True
        assert result["requires_human_confirmation"] is True
        assert result["mutated"] is False


def test_api_returns_allowlisted_intent_without_mutation(client):
    response = client.post("/api/agents/finance/intent", json={
        "question": "我想知道本月费用趋势", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["intent"] == "finance.spending_metrics"
    assert result["intent"] in result["allowed_intents"]
    assert result["mutated"] is False
    assert client.get("/api/agent-runs/proposals").json() == []


def test_model_fallback_can_only_select_allowlisted_intent(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")

    def responder(request):
        payload = json.loads(request.content)
        assert payload["messages"][1]["content"]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
            "intent": "legal.review_checks", "confidence": "high", "needs_clarification": False,
        })}}]})

    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 24),
                     local_model_origin="http://127.0.0.1:19437", local_model_id="local/test",
                     local_model_transport=httpx.MockTransport(responder))
    client = TestClient(app, base_url="http://127.0.0.1")
    login = client.post("/api/login", json={"username": "admin", "password": PASSWORD})
    client.headers["x-csrf-token"] = login.json()["csrf"]
    response = client.post("/api/agents/legal/intent", json={
        "question": "帮我看一下", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    assert response.json()["intent"] == "legal.review_checks"
    assert response.json()["mode"] == "local-model-intent-router"
    assert response.json()["mutated"] is False


def test_model_out_of_allowlist_fails_closed_to_clarification(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")

    def responder(_request):
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
            "intent": "finance.pay_now", "confidence": "high", "needs_clarification": False,
        })}}]})

    app = create_app(root, password=PASSWORD,
                     local_model_origin="http://127.0.0.1:19437", local_model_id="local/test",
                     local_model_transport=httpx.MockTransport(responder))
    client = TestClient(app, base_url="http://127.0.0.1")
    login = client.post("/api/login", json={"username": "admin", "password": PASSWORD})
    client.headers["x-csrf-token"] = login.json()["csrf"]
    response = client.post("/api/agents/finance/intent", json={
        "question": "帮我看一下", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["intent"] is None
    assert result["needs_clarification"] is True
    assert result["model_used"] is True
