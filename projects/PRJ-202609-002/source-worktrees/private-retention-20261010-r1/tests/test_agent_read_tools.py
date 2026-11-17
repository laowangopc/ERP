"""Four-domain read tools: current source data, model boundary and no writes."""

import json
from uuid import uuid4

import httpx
import pytest

from tests.test_local_workflow_model import active_template, workbench
from tests.test_obligations import active as active_obligation, settle as settle_obligation, close as close_obligation
from tests.test_cashbook import confirmed as confirmed_cash
from tests.test_finance_planning import classify as classify_expense, line as expense_line, plan as save_plan
from tests.test_reminders import build as build_reminder, scan as scan_reminders
from tests.test_flows import active as active_employee
from tests.test_time_requests import request as time_request


def choice(tool, focus=None, confidence="high"):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
        "tool": tool, "focus": focus, "confidence": confidence,
    })}}]})


def answer_choice(answer="模型仅重述已核对的只读摘要。", *, evidence_indexes=None):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
        "answer": answer,
        "next_steps": ["打开原记录核对依据"],
        "warnings": ["仍需人工确认"],
        "confidence": "high",
        "evidence_indexes": evidence_indexes or [],
    }, ensure_ascii=False)}}]})


def test_finance_agent_reads_current_operations_not_receipt_originals(client):
    obligation = active_obligation(client)
    before = client.get("/api/finance-operations/obligations/" + obligation["id"]).json()
    response = client.post("/api/agents/finance/ask", json={
        "question": "有哪些待办？", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mutated"] is False
    assert body["tool_call"]["name"] == "finance.review_checks"
    assert "票据仍需" in body["tool_call"]["coverage"]
    matched = [item for item in body["evidence"] if item["id"] == obligation["id"]]
    assert len(matched) == 1 and matched[0]["kind"] == "obligation"
    assert "第一期" in matched[0]["message"] and "第二期" in matched[0]["message"]
    assert client.get("/api/finance-operations/obligations/" + obligation["id"]).json() == before

    payment = confirmed_cash(client, amount="200")
    obligation = settle_obligation(client, obligation, payment, "120")
    obligation = settle_obligation(client, obligation, payment, "80", term="last")
    close_obligation(client, obligation)
    after = client.post("/api/agents/finance/ask", json={
        "question": "有哪些待办？", "synthetic": True,
    })
    assert after.status_code == 200, after.text
    assert all(item["id"] != obligation["id"] for item in after.json()["evidence"])


def test_finance_scoped_tool_rejects_write_cross_domain_and_arguments(client):
    token = client.post("/api/tools/token/finance").json()["token"]
    headers = {"Authorization": "Bearer " + token}
    good = client.post("/api/finance/tools/run", headers=headers,
                       json={"name": "finance.review_checks"})
    assert good.status_code == 200, good.text
    assert good.json()["mutated"] is False
    analysis = client.post("/api/finance/tools/run", headers=headers,
                           json={"name": "finance.spending_analysis"})
    assert analysis.status_code == 200, analysis.text
    assert analysis.json()["tool"] == "finance.spending_analysis"
    assert analysis.json()["mutated"] is False
    assert client.post("/api/finance/tools/run", json={"name": "finance.review_checks"}).status_code == 403
    assert client.post("/api/legal/tools/run", headers=headers,
                       json={"name": "legal.review_checks"}).status_code == 403
    assert client.post("/api/finance/tools/run", headers=headers,
                       json={"name": "finance.payment.approve"}).status_code == 403
    assert client.post("/api/finance/tools/run", headers=headers,
                       json={"name": "finance.review_checks", "arguments": {"path": "../legal"}}).status_code == 403
    assert client.post("/api/finance/tools/run", headers=headers,
                       json={"name": "finance.spending_analysis", "arguments": {"period": "2026-09"}}).status_code == 403
    client.post("/api/logout")
    assert client.post("/api/finance/tools/run", headers=headers,
                       json={"name": "finance.review_checks"}).status_code == 403


def test_people_time_summary_tool_is_bounded_read_only_and_routes_questions(client):
    person = active_employee(client)
    first = time_request(client, person, code="TEST-AGENT-T01", starts_on="2026-09-10",
                         ends_on="2026-09-11", quantity="2", unit="days")
    second = time_request(client, person, code="TEST-AGENT-T02", starts_on="2026-09-11",
                          ends_on="2026-09-12", quantity="1", unit="days")
    before = client.get("/api/people/time-requests").json()
    token = client.post("/api/tools/token/people").json()["token"]
    response = client.post("/api/people/tools/run", headers={"Authorization": "Bearer " + token},
                           json={"name": "people.time_summary"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tool"] == "people.time_summary"
    assert body["mutated"] is False and body["requires_human_confirmation"] is True
    assert body["totals"]["leave_requested_days"] == "3.00"
    assert body["totals"]["potential_overlap_count"] == 1
    encoded = json.dumps(body, ensure_ascii=False)
    assert person["id"] not in encoded and first["id"] not in encoded and second["id"] not in encoded
    assert client.post("/api/people/tools/run", headers={"Authorization": "Bearer " + token},
                       json={"name": "people.time_summary", "arguments": {"employee_id": person["id"]}}).status_code == 403

    routed = client.post("/api/agents/people/ask", json={
        "question": "请汇总本年度请假和加班，并指出日期重叠", "synthetic": True,
    })
    assert routed.status_code == 200, routed.text
    routed_body = routed.json()
    assert routed_body["tool_call"]["name"] == "people.time_summary"
    assert "日期可能重叠" in routed_body["answer"]
    assert routed_body["mutated"] is False
    assert client.get("/api/people/time-requests").json() == before


def test_finance_scoped_spending_analysis_is_bounded_and_read_only(client):
    payment = confirmed_cash(client, amount="50")
    classify_expense(client, payment, [expense_line("office", "50")])
    save_plan(client, outflow="40", lines=[expense_line("office", "40")])
    before = client.get("/api/finance-operations/analysis/overview",
                        params={"period": "2026-09"}).json()
    token = client.post("/api/tools/token/finance").json()["token"]
    response = client.post("/api/finance/tools/run",
                           headers={"Authorization": "Bearer " + token},
                           json={"name": "finance.spending_analysis"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["period"] == "2026-09"
    assert body["actual"]["net_outflow"] == "50.00"
    assert body["issues"][0]["kind"] == "over_plan"
    assert body["mutated"] is False and body["requires_human_confirmation"] is True
    encoded = json.dumps(body, ensure_ascii=False)
    assert "entry_id" not in encoded and "issue_id" not in encoded and "issue_fingerprint" not in encoded
    after = client.get("/api/finance-operations/analysis/overview",
                       params={"period": "2026-09"}).json()
    assert after == before


def test_finance_agent_routes_budget_question_to_deterministic_analysis(client):
    payment = confirmed_cash(client, amount="50")
    classify_expense(client, payment, [expense_line("office", "50")])
    save_plan(client, outflow="40", lines=[expense_line("office", "40")])
    response = client.post("/api/agents/finance/ask", json={
        "question": "本月费用和预算有何异常？", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "deterministic-local"
    assert body["tool_call"]["name"] == "finance.spending_analysis"
    assert "发现 1 项计划或归属差异" in body["answer"]
    assert body["mutated"] is False and body["requires_human_confirmation"] is True
    assert body["analysis"]["actual"]["net_outflow"] == "50.00"
    assert body["evidence"][0]["category"] == "office"


def test_finance_spending_metrics_is_bounded_and_routes_trend_questions(client):
    payment = confirmed_cash(client, amount="50")
    classify_expense(client, payment, [expense_line("office", "50")])
    save_plan(client, outflow="40", lines=[expense_line("office", "40")])
    token = client.post("/api/tools/token/finance").json()["token"]
    response = client.post("/api/finance/tools/run",
                           headers={"Authorization": "Bearer " + token},
                           json={"name": "finance.spending_metrics"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tool"] == "finance.spending_metrics"
    assert body["period_count"] == 6
    current = next(row for row in body["rows"] if row["period"] == "2026-09")
    assert current["operating_net_outflow"] == "50.00"
    assert current["unclassified_net_outflow"] == "0.00"
    encoded = json.dumps(body, ensure_ascii=False)
    assert "entry_id" not in encoded and "issue_id" not in encoded and "source_fingerprint" not in encoded
    assert body["mutated"] is False and body["requires_human_confirmation"] is True

    routed = client.post("/api/agents/finance/ask", json={
        "question": "请看最近几个月费用趋势和环比", "synthetic": True,
    })
    assert routed.status_code == 200, routed.text
    routed_body = routed.json()
    assert routed_body["tool_call"]["name"] == "finance.spending_metrics"
    assert routed_body["metrics"]["period_count"] == 6
    assert routed_body["mutated"] is False


def test_model_can_select_finance_spending_analysis_without_receiving_records(tmp_path):
    observed = []

    def responder(request):
        observed.append(json.loads(request.content))
        return choice("finance.spending_analysis")

    client, _ = workbench(tmp_path, responder)
    response = client.post("/api/agents/finance/ask", json={
        "question": "帮我看看本月经营情况", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "local-model-read-tool"
    assert body["tool_call"]["name"] == "finance.spending_analysis"
    assert body["mutated"] is False
    assert len(observed) == 1
    sent = observed[0]["messages"][1]["content"]
    assert "finance.spending_analysis" in sent
    assert "entry_id" not in sent and "issue_id" not in sent
    assert client.get("/api/agent-runs/proposals").json() == []


def test_model_can_select_legal_obligation_summary_without_receiving_contracts(tmp_path):
    observed = []

    def responder(request):
        observed.append(json.loads(request.content))
        return choice("legal.obligation_summary")

    client, _ = workbench(tmp_path, responder)
    response = client.post("/api/agents/legal/ask", json={
        "question": "帮我看看合同台账", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "local-model-read-tool"
    assert body["tool_call"]["name"] == "legal.obligation_summary"
    assert body["legal_summary"]["mutated"] is False
    assert len(observed) == 1
    sent = observed[0]["messages"][1]["content"]
    assert "legal.obligation_summary" in sent
    assert "record_id" not in sent and "items" not in sent
    assert client.get("/api/agent-runs/proposals").json() == []


@pytest.mark.parametrize("domain", ["finance", "legal", "people", "admin"])
def test_model_can_only_select_this_domains_read_tool(tmp_path, domain):
    observed = []

    def responder(request):
        observed.append(json.loads(request.content))
        return choice(domain + ".review_checks")

    client, _ = workbench(tmp_path, responder)
    response = client.post(f"/api/agents/{domain}/ask", json={
        "question": "帮我查看目前需要留意的事项", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "local-model-read-tool"
    assert body["tool_call"]["name"] == domain + ".review_checks"
    assert body["mutated"] is False
    sent = observed[0]["messages"][1]["content"]
    assert domain + ".review_checks" in sent
    assert "workflow_status" not in sent
    assert "items" not in sent and "case_id" not in sent
    assert client.get("/api/agent-runs/proposals").json() == []


def test_model_can_select_durable_attention_queue_without_source_identifiers(tmp_path):
    observed = []

    def responder(request):
        observed.append(json.loads(request.content))
        return choice("admin.attention")

    client, _ = workbench(tmp_path, responder)
    build_reminder(client)
    scan_reminders(client)
    response = client.post("/api/agents/admin/ask", json={
        "question": "帮我查看目前需要留意的事项", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "local-model-read-tool"
    assert body["tool_call"]["name"] == "admin.attention"
    assert body["mutated"] is False and body["requires_human_confirmation"] is True
    assert body["evidence"][0]["trigger_reason"] == "created"
    assert len(observed) == 2
    plan_payload = observed[0]["messages"][1]["content"]
    assert "admin.attention" in plan_payload
    answer_payload = observed[1]["messages"][1]["content"]
    assert "reminder_id" not in answer_payload and "case_id" not in answer_payload
    assert "打开办理记录" in answer_payload


def test_explicit_attention_question_works_without_model(client):
    build_reminder(client)
    scan_reminders(client)
    response = client.post("/api/agents/admin/ask", json={
        "question": "现在有哪些提醒？", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "deterministic-local"
    assert body["tool_call"]["name"] == "admin.attention"
    assert body["evidence"][0]["next_action"]
    assert body["mutated"] is False and body["requires_human_confirmation"] is True


def test_model_can_rephrase_bounded_read_summary_without_receiving_identifiers(tmp_path):
    observed = []
    replies = [choice("finance.review_checks"), answer_choice()]

    def responder(request):
        observed.append(json.loads(request.content))
        return replies.pop(0)

    client, _ = workbench(tmp_path, responder)
    response = client.post("/api/agents/finance/ask", json={
        "question": "帮我查看目前需要留意的事项", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "local-model-read-answer"
    assert body["answer"] == "模型仅重述已核对的只读摘要。"
    assert body["warnings"] == ["仍需人工确认"]
    assert body["mutated"] is False and body["requires_human_confirmation"] is True
    assert len(observed) == 2
    sent = observed[1]["messages"][1]["content"]
    assert "read_only_context" in sent and "case_id" not in sent and "record_id" not in sent
    assert "原件" in observed[1]["messages"][0]["content"]
    assert "受限的只读摘要请求" in body["data_boundary"]
    assert client.get("/api/agent-runs/proposals").json() == []


def test_model_focuses_selected_case_without_receiving_case_data(tmp_path):
    observed = []

    def responder(request):
        observed.append(json.loads(request.content))
        return choice("admin.workflow_status", "missing")

    client, _ = workbench(tmp_path, responder)
    template = active_template(client, "admin")
    created = client.post("/api/workflows/admin/cases", json={
        "key": str(uuid4()), "template_id": template["id"],
        "title": "测试办公室报修", "materials": {}, "synthetic": True,
    })
    assert created.status_code == 200, created.text
    case_id = created.json()["id"]
    response = client.post("/api/agents/admin/ask", json={
        "question": "帮我看看", "case_id": case_id, "synthetic": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "local-model-read-tool"
    assert body["focus"] == "missing"
    assert body["tool_call"] == {"name": "admin.workflow_status", "mutated": False}
    sent = observed[0]["messages"][1]["content"]
    assert case_id not in sent and "测试办公室报修" not in sent
    assert "admin.workflow_status" in sent
    assert len(client.get("/api/workflows/admin/cases").json()) == 1


def test_user_selected_case_focus_uses_answer_model_without_classification(tmp_path):
    observed = []

    def responder(request):
        observed.append(json.loads(request.content))
        return answer_choice("模型仅依据当前步骤摘要给出核对提示。", evidence_indexes=[0])

    client, _ = workbench(tmp_path, responder)
    template = active_template(client, "admin", name="办公室报修")
    created = client.post("/api/workflows/admin/cases", json={
        "key": str(uuid4()), "template_id": template["id"],
        "title": "用户选择的报修事项", "materials": {}, "synthetic": True,
    })
    assert created.status_code == 200, created.text
    case_id = created.json()["id"]
    response = client.post("/api/agents/admin/ask", json={
        "question": "还缺什么材料？", "case_id": case_id,
        "focus": "missing", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "local-model-read-answer"
    assert body["model"] == "local/Qwen3-8B"
    assert body["answer"] == "模型仅依据当前步骤摘要给出核对提示。"
    assert body["mutated"] is False and body["requires_human_confirmation"] is True
    assert len(observed) == 1
    sent = observed[0]["messages"][1]["content"]
    assert case_id not in sent and "用户选择的报修事项" not in sent
    assert "read_only_context" in sent and "workflow_status" in sent
    assert "受限的只读摘要请求" in body["data_boundary"]


def test_model_cannot_select_write_or_other_domain_tool(tmp_path):
    for selected in ("admin.approve", "people.review_checks"):
        client, _ = workbench(tmp_path / selected.replace(".", "-"),
                              lambda _: choice(selected))
        response = client.post("/api/agents/admin/ask", json={
            "question": "帮我做完", "synthetic": True,
        })
        assert response.status_code == 200, response.text
        assert response.json()["mode"] == "deterministic-local"
        assert response.json()["mutated"] is False
        assert client.get("/api/agent-runs/proposals").json() == []


def test_missing_case_is_rejected_before_model_call(tmp_path):
    def no_model_call(_):
        raise AssertionError("missing case must not reach model")

    client, _ = workbench(tmp_path, no_model_call)
    response = client.post("/api/agents/admin/ask", json={
        "question": "这条流程进展如何", "case_id": str(uuid4()), "synthetic": True,
    })
    assert response.status_code == 404


def test_model_failure_falls_back_and_does_not_claim_all_finance_is_clear(tmp_path):
    client, _ = workbench(tmp_path, lambda _: httpx.Response(503))
    response = client.post("/api/agents/finance/ask", json={
        "question": "有哪些待办？", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "deterministic-local" and body["model"] is None
    assert "已接入的财务往来、报销和月度交接" in body["answer"]
    assert "票据请在独立票据工作台核对" in body["answer"]
