"""The deterministic workflow matcher is advisory and fail-closed."""

from uuid import uuid4

from tests.test_workflows import template


def test_rule_match_status_is_available_without_a_model(client):
    result = client.get("/api/agents/workflow-intent/status")
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["configured"] is True
    assert body["mode"] == "deterministic-local"
    assert "不会自动建立办理记录" in body["message"]


def active(client, domain, *, code, name):
    definition = {
        "code": code,
        "name": name,
        "purpose": "按事项核对实际结果",
        "materials": [],
        "steps": [{"key": "review", "title": "核对申请", "instructions": "人工核对后记录依据"}],
    }
    row = template(client, f"/api/workflows/{domain}", definition, publish=False)
    result = client.post(f"/api/workflows/{domain}/templates/{row['id']}/action", json={
        "key": str(uuid4()), "version": row["version"], "action": "publish",
        "confirmed": True, "note": "测试启用规则模板",
    })
    assert result.status_code == 200, result.text
    return result.json()


def test_rule_match_uses_only_active_templates_and_does_not_create_case(client):
    active(client, "admin", code="B-10-CUSTOM", name="办公采购与验收")
    result = client.post("/api/agents/admin/workflow-intent", json={
        "question": "需要采购办公设备并登记到货验收", "synthetic": True,
    })
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["mode"] == "deterministic-template-match"
    assert body["match"]["name"] == "办公采购与验收"
    assert body["match"]["preview"]["purpose"] == "按事项核对实际结果"
    assert body["match"]["preview"]["materials"] == []
    assert body["match"]["preview"]["steps"][0]["title"] == "核对申请"
    assert body["requires_human_confirmation"] is True
    assert body["mutated"] is False and body["proposed"] is False
    assert "业务原件" in body["data_boundary"]
    assert client.get("/api/workflows/admin/cases").json() == []


def test_rule_match_preview_contains_only_template_checklist(client):
    definition = {
        "code": "B-10-PREVIEW",
        "name": "采购材料预检",
        "purpose": "先核对采购依据，再办理验收",
        "materials": [{"key": "quote", "label": "供应商报价单", "kind": "file", "required": True}],
        "steps": [{"key": "review", "title": "核对报价", "instructions": "人工核对后记录依据",
                    "materials": ["quote"], "due_days": 3}],
    }
    row = template(client, "/api/workflows/admin", definition, publish=False)
    published = client.post(f"/api/workflows/admin/templates/{row['id']}/action", json={
        "key": str(uuid4()), "version": row["version"], "action": "publish",
        "confirmed": True, "note": "启用预检模板",
    })
    assert published.status_code == 200, published.text
    result = client.post("/api/agents/admin/workflow-intent", json={
        "question": "请先核对采购报价，再安排验收", "synthetic": True,
    })
    assert result.status_code == 200, result.text
    preview = result.json()["match"]["preview"]
    assert preview["materials"] == [{"key": "quote", "label": "供应商报价单", "kind": "file",
                                      "required": True, "choices": []}]
    assert preview["steps"] == [{"key": "review", "title": "核对报价", "optional": False, "due_days": 3}]
    body_text = str(result.json())
    assert "case_id" not in body_text and "attachment_id" not in body_text


def test_rule_match_rejects_ambiguous_question_and_ignores_retired_template(client):
    first = active(client, "admin", code="B-10-FIRST", name="办公采购")
    second = active(client, "admin", code="B-11-SECOND", name="资产盘点")
    stopped = client.post(f"/api/workflows/admin/templates/{first['id']}/action", json={
        "key": str(uuid4()), "version": first["version"], "action": "retire",
        "confirmed": True, "note": "测试停用旧模板",
    })
    assert stopped.status_code == 200, stopped.text
    vague = client.post("/api/agents/admin/workflow-intent", json={
        "question": "帮我处理一下办公室的事情", "synthetic": True,
    })
    assert vague.status_code == 200
    assert vague.json()["match"] is None
    clear = client.post("/api/agents/admin/workflow-intent", json={
        "question": "请做资产盘点", "synthetic": True,
    })
    assert clear.status_code == 200
    assert clear.json()["match"]["template_id"] == second["id"]
    assert first["id"] not in str(clear.json())


def test_rule_match_returns_bounded_candidates_for_human_clarification(client):
    active(client, "admin", code="B-10-FIRST", name="办公采购（一）")
    active(client, "admin", code="B-10-SECOND", name="办公采购（二）")
    result = client.post("/api/agents/admin/workflow-intent", json={
        "question": "采购怎么处理", "synthetic": True,
    })
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["match"] is None
    assert body["needs_clarification"] is True
    assert 0 < len(body["candidates"]) <= 3
    assert {item["name"] for item in body["candidates"]} == {"办公采购（一）", "办公采购（二）"}
    assert all(set(item) == {"template_id", "name", "revision", "preview"}
               for item in body["candidates"])
    assert "case_id" not in str(body) and "attachment_id" not in str(body)
