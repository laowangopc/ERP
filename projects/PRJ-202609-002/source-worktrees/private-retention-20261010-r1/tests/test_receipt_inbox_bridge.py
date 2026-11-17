"""Receipt inbox -> finance agent projection tests.

The fixture is an HTTP loopback transport with synthetic metadata only.  It
proves the agent boundary without opening a receipt database or sending an
original to any model/provider.
"""

import json

import httpx
from fastapi.testclient import TestClient

from agents.receipt_inbox import ReceiptInboxGateway
from agents.local_workflow_model import LocalWorkflowModel
from app import create_app


PASSWORD = "Synthetic-Test-2026!"


def _gateway(tmp_path, payload, status_code=200, path_payloads=None):
    credential = tmp_path / "finance-account.json"
    credential.write_text(json.dumps({"harness-api-token": "t" * 48}), encoding="utf-8")
    seen = []

    def handler(request):
        seen.append(request)
        selected = (path_payloads or {}).get(request.url.path, payload)
        return httpx.Response(status_code, json=selected)

    gateway = ReceiptInboxGateway(
        "http://127.0.0.1:8873",
        credential,
        transport=httpx.MockTransport(handler),
    )
    return gateway, seen


def _payload():
    return {
        "items": [{
            "receipt_id": "11111111-1111-4111-8111-111111111111",
            "state": "REVIEW_REQUIRED",
            "row_version": 2,
            "document_kind": "ordinary_invoice",
            "expense_category_candidate": "office",
            "period": "2026-09",
            "currency": "CNY",
            "total_fen": 12345,
        }],
        "page": 1,
        "page_size": 50,
        "total": 1,
    }


def _adjustment_payload():
    return {
        "tool": "finance.receipt.adjustments",
        "domain": "finance",
        "mode": "deterministic-read-only",
        "mutated": False,
        "items": [{
            "relation_type": "RED_LETTER",
            "relation_label": "红字/红冲发票",
            "effective_on": "2026-09-15",
            "stale": True,
            "original_total_fen": 12345,
            "adjustment_total_fen": 1000,
        }],
        "summary": {
            "total_count": 1,
            "returned_count": 1,
            "stale_count": 1,
            "by_relation_type": {"RED_LETTER": 1},
            "original_total_fen": 12345,
            "adjustment_total_fen": 1000,
        },
        "truncated": False,
    }


def test_receipt_inbox_projection_redacts_ids_and_keeps_http_fence(tmp_path):
    gateway, seen = _gateway(tmp_path, _payload())
    result = gateway.search()

    assert result["available"] is True
    assert result["tool"] == "finance.receipt.search"
    assert result["summary"]["pending_count"] == 1
    assert result["summary"]["amount_total"] == "123.45"
    assert result["items"][0]["amount"] == "123.45"
    assert "receipt_id" not in json.dumps(result, ensure_ascii=False)
    assert seen[0].url.path == "/api/v1/harness/list_pending_reviews"
    assert seen[0].headers["host"] == "127.0.0.1:8765"
    assert seen[0].headers["authorization"] == "Bearer " + "t" * 48


def test_receipt_inbox_projection_fails_closed_on_malformed_response(tmp_path):
    gateway, _ = _gateway(tmp_path, {"items": [{"receipt_id": "not-an-id"}], "total": 1})
    result = gateway.search()
    assert result["available"] is False
    assert result["items"] == []
    assert result["mutated"] is False


def test_receipt_adjustment_projection_redacts_ids_and_amounts_are_bounded(tmp_path):
    gateway, seen = _gateway(
        tmp_path,
        _payload(),
        path_payloads={"/api/v1/harness/list_adjustment_summary": _adjustment_payload()},
    )
    result = gateway.adjustment_summary()

    assert result["available"] is True
    assert result["tool"] == "finance.receipt.adjustments"
    assert result["summary"] == {
        "total_count": 1,
        "returned_count": 1,
        "stale_count": 1,
        "by_relation_type": {"RED_LETTER": 1},
        "original_total": "123.45",
        "adjustment_total": "10.00",
    }
    assert result["items"][0]["original_amount"] == "123.45"
    assert result["items"][0]["adjustment_amount"] == "10.00"
    assert "receipt_id" not in json.dumps(result, ensure_ascii=False)
    assert seen[0].url.path == "/api/v1/harness/list_adjustment_summary"
    assert seen[0].headers["host"] == "127.0.0.1:8765"


def test_receipt_adjustment_projection_fails_closed_on_bad_relation(tmp_path):
    bad = _adjustment_payload()
    bad["items"][0]["relation_type"] = "OTHER"
    gateway, _ = _gateway(
        tmp_path,
        _payload(),
        path_payloads={"/api/v1/harness/list_adjustment_summary": bad},
    )
    result = gateway.adjustment_summary()
    assert result["available"] is False
    assert result["items"] == []
    assert result["mutated"] is False


def test_receipt_inbox_metadata_projection_is_ephemeral_and_redacted(tmp_path):
    gateway, seen = _gateway(tmp_path, _payload())
    result = gateway.knowledge_search("待核发票")

    assert result["mode"] == "receipt-metadata-local-retrieval"
    assert result["available"] is True
    assert result["results"][0]["source_kind"] == "receipt_inbox_metadata"
    assert "123.45" in result["results"][0]["excerpt"]
    assert "11111111-1111-4111-8111-111111111111" not in json.dumps(result, ensure_ascii=False)
    assert all("ocr" not in key.lower() for key in result["results"][0])
    assert len(seen) == 1


def test_local_model_may_select_only_the_bounded_receipt_tool():
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        allowed = body["messages"][1]["content"]
        assert "finance.receipt.search" in allowed
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps({"tool": "finance.receipt.search", "focus": None,
                                    "confidence": "high"})
        }}]})

    model = LocalWorkflowModel("http://127.0.0.1:19001", "synthetic-model",
                               transport=httpx.MockTransport(handler))
    decision = model.plan_read_tool("finance", "帮我看发票收件箱", has_case=False)
    assert decision["tool"] == "finance.receipt.search"
    assert len(seen) == 1


def test_local_model_may_select_only_the_bounded_adjustment_tool():
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        allowed = body["messages"][1]["content"]
        assert "finance.receipt.adjustments" in allowed
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps({"tool": "finance.receipt.adjustments", "focus": None,
                                    "confidence": "high"})
        }}]})

    model = LocalWorkflowModel("http://127.0.0.1:19001", "synthetic-model",
                               transport=httpx.MockTransport(handler))
    decision = model.plan_read_tool("finance", "帮我看红字发票和作废关系", has_case=False)
    assert decision["tool"] == "finance.receipt.adjustments"
    assert len(seen) == 1


def test_finance_agent_receipt_search_is_read_only_and_bounded(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    gateway, _ = _gateway(tmp_path, _payload())
    app = create_app(root, password=PASSWORD, receipt_inbox=gateway)
    client = TestClient(app, base_url="http://127.0.0.1")
    login = client.post("/api/login", json={"username": "admin", "password": PASSWORD})
    assert login.status_code == 200
    client.headers["x-csrf-token"] = login.json()["csrf"]
    token = client.post("/api/tools/token/finance").json()["token"]
    headers = {"Authorization": "Bearer " + token}

    direct = client.post("/api/finance/tools/run", headers=headers,
                         json={"name": "finance.receipt.search"})
    assert direct.status_code == 200, direct.text
    assert direct.json()["mutated"] is False
    assert direct.json()["summary"]["pending_count"] == 1
    assert "11111111-1111-4111-8111-111111111111" not in direct.text

    asked = client.post("/api/agents/finance/ask", json={
        "question": "票据收件箱有哪些待核票据？", "synthetic": True,
    })
    assert asked.status_code == 200, asked.text
    body = asked.json()
    assert body["tool_call"]["name"] == "finance.receipt.search"
    assert body["mutated"] is False
    assert body["receipt_inbox"]["summary"]["pending_count"] == 1
    assert "11111111-1111-4111-8111-111111111111" not in asked.text


def test_finance_agent_receipt_adjustments_is_read_only_and_bounded(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    gateway, _ = _gateway(
        tmp_path,
        _payload(),
        path_payloads={"/api/v1/harness/list_adjustment_summary": _adjustment_payload()},
    )
    app = create_app(root, password=PASSWORD, receipt_inbox=gateway)
    client = TestClient(app, base_url="http://127.0.0.1")
    login = client.post("/api/login", json={"username": "admin", "password": PASSWORD})
    assert login.status_code == 200
    client.headers["x-csrf-token"] = login.json()["csrf"]
    token = client.post("/api/tools/token/finance").json()["token"]
    headers = {"Authorization": "Bearer " + token}

    direct = client.post("/api/finance/tools/run", headers=headers,
                         json={"name": "finance.receipt.adjustments"})
    assert direct.status_code == 200, direct.text
    assert direct.json()["mutated"] is False
    assert direct.json()["summary"]["stale_count"] == 1

    asked = client.post("/api/agents/finance/ask", json={
        "question": "红字发票和作废关系有哪些？", "synthetic": True,
    })
    assert asked.status_code == 200, asked.text
    body = asked.json()
    assert body["tool_call"]["name"] == "finance.receipt.adjustments"
    assert body["mutated"] is False
    assert body["receipt_adjustments"]["summary"]["total_count"] == 1


def test_knowledge_search_can_show_receipt_metadata_without_company_kb(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    gateway, _ = _gateway(tmp_path, _payload())
    app = create_app(root, password=PASSWORD, receipt_inbox=gateway)
    client = TestClient(app, base_url="http://127.0.0.1")
    login = client.post("/api/login", json={"username": "admin", "password": PASSWORD})
    assert login.status_code == 200
    client.headers["x-csrf-token"] = login.json()["csrf"]

    status = client.get("/api/agents/knowledge/status")
    assert status.status_code == 200
    assert status.json()["configured"] is False
    assert status.json()["receipt_metadata_configured"] is True
    result = client.post("/api/agents/knowledge/search", json={"query": "待核发票"})
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["mode"] == "receipt-metadata-local-retrieval"
    assert body["receipt_results"][0]["source_kind"] == "receipt_inbox_metadata"
    assert "11111111-1111-4111-8111-111111111111" not in result.text
