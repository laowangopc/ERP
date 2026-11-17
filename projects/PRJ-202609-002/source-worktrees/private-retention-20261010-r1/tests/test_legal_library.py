from uuid import uuid4

from fastapi.testclient import TestClient

from app import create_app


ROOT = "/api/legal/library/items"


def fields(**changes):
    value = {
        "title": "测试服务保密条款", "category": "办公服务", "scope": "仅用于测试服务合同",
        "conditions": ["双方已核对交付范围", "不涉及真实个人信息"],
        "body": "【测试资料】双方对测试服务资料保密，不用于真实交易。",
        "source_note": "根据测试版内部样本人工录入", "clause_ids": [],
    }
    return {**value, **changes}


def create(client, item_type="clause", code="TEST-C01", **changes):
    response = client.post(ROOT, json={**fields(**changes), "item_type": item_type,
                                       "code": code, "key": str(uuid4()), "synthetic": True})
    assert response.status_code == 200, response.text
    return response.json()


def decide(client, row, action="activate", note="本人已核对测试原文和适用范围"):
    response = client.post(f"{ROOT}/{row['id']}/{action}", json={
        "version": row["version"], "key": str(uuid4()), "confirmed": True, "note": note})
    assert response.status_code == 200, response.text
    return response.json()


def revise(client, row, **changes):
    response = client.post(f"{ROOT}/{row['id']}/revisions", json={
        **fields(**changes), "key": str(uuid4()), "synthetic": True, "confirmed": True})
    assert response.status_code == 200, response.text
    return response.json()


def test_library_approval_and_clause_snapshot_support_bounded_draft_text(client):
    clause = create(client)
    assert clause["data"]["status"] == "draft"
    assert client.get(f"{ROOT}/{clause['id']}/draft-text").status_code == 409
    clause = decide(client, clause)
    template = create(client, "template", "TEST-T01", title="测试服务合同模板",
                      body="【测试资料】测试服务合同主文，需由本人逐条核对。", clause_ids=[clause["id"]])
    template = decide(client, template)
    detail = client.get(f"{ROOT}/{template['id']}").json()
    assert detail["needs_review"] is False
    assert detail["data"]["approval"]["by"] == "admin"
    assert detail["data"]["linked_clause_versions"][0]["id"] == clause["id"]
    draft = client.get(f"{ROOT}/{template['id']}/draft-text")
    assert draft.status_code == 200, draft.text
    assert "测试服务合同主文" in draft.json()["text"]
    assert "双方对测试服务资料保密" in draft.json()["text"]
    assert "不会创建" in draft.json()["notice"]
    assert client.get("/api/legal/records").json() == []
    listed = client.get(ROOT, params={"item_type": "template", "status": "active"}).json()
    assert len(listed) == 1 and listed[0]["id"] == template["id"]
    assert "body" not in listed[0]


def test_revision_supersedes_only_after_explicit_approval_and_keeps_lineage(client):
    old = decide(client, create(client))
    newer = revise(client, old, title="测试服务保密条款第二版",
                   body="【测试资料】第二版保密条款，仅用于合成资料核对。")
    assert newer["data"]["revision"] == 2
    assert newer["data"]["previous_id"] == old["id"]
    assert client.get(f"{ROOT}/{old['id']}").json()["data"]["status"] == "active"
    newer = decide(client, newer)
    previous = client.get(f"{ROOT}/{old['id']}").json()
    assert previous["data"]["status"] == "superseded"
    assert previous["data"]["replaced_by"] == newer["id"]
    lineage = client.get(f"{ROOT}/{newer['id']}/lineage").json()
    assert [(r["revision"], r["status"]) for r in lineage] == [(1, "superseded"), (2, "active")]
    assert client.post(f"{ROOT}/{old['id']}/retire", json={"version": previous["version"],
        "key": str(uuid4()), "confirmed": True, "note": "旧版无需另行停用"}).status_code == 409


def test_draft_edit_is_audited_and_active_body_cannot_be_mutated(client):
    row = create(client)
    edited = client.post(f"{ROOT}/{row['id']}/edit", json={
        **fields(title="测试保密条款修正稿"), "version": row["version"], "key": str(uuid4()),
        "synthetic": True})
    assert edited.status_code == 200, edited.text
    row = edited.json()
    assert row["version"] == 2 and row["data"]["edited_by"] == "admin"
    assert row["data"]["title"] == "测试保密条款修正稿"
    row = decide(client, row)
    denied = client.post(f"{ROOT}/{row['id']}/edit", json={
        **fields(), "version": row["version"], "key": str(uuid4()), "synthetic": True})
    assert denied.status_code == 409
    row = decide(client, row, "retire", "本人确认此测试条款不再适用")
    assert row["data"]["status"] == "retired"
    assert client.get(f"{ROOT}/{row['id']}").json()["data"]["body"].startswith("【测试资料】")


def test_clause_version_change_marks_template_stale_until_revised(client):
    clause = decide(client, create(client))
    template = decide(client, create(client, "template", "TEST-T01", title="测试合同模板",
                                     clause_ids=[clause["id"]]))
    clause_v2 = decide(client, revise(client, clause, body="【测试资料】第二版测试保密条款，旧版仍留历史。"))
    detail = client.get(f"{ROOT}/{template['id']}").json()
    assert detail["needs_review"] is True
    assert detail["linked_clauses"][0]["status"] == "superseded"
    assert client.get(f"{ROOT}/{template['id']}/draft-text").status_code == 409
    template_v2 = decide(client, revise(client, template, title="测试合同模板修订版",
                                        clause_ids=[clause_v2["id"]]))
    assert client.get(f"{ROOT}/{template_v2['id']}").json()["needs_review"] is False
    assert client.get(f"{ROOT}/{template_v2['id']}/draft-text").status_code == 200


def test_duplicate_code_bad_refs_and_synthetic_boundary_are_rejected(client):
    clause = create(client)
    assert client.post(ROOT, json={**fields(), "item_type": "clause", "code": "TEST-C01",
                                   "key": str(uuid4()), "synthetic": True}).status_code == 409
    assert client.post(ROOT, json={**fields(body="真实合同条款不应进入合成库"),
                                   "item_type": "template", "code": "TEST-T01", "key": str(uuid4()),
                                   "synthetic": True}).status_code == 422
    assert client.post(ROOT, json={**fields(clause_ids=[clause["id"]]),
                                   "item_type": "clause", "code": "TEST-C02", "key": str(uuid4()),
                                   "synthetic": True}).status_code == 422
    assert client.post(ROOT, json={**fields(clause_ids=[str(uuid4())]),
                                   "item_type": "template", "code": "TEST-T02", "key": str(uuid4()),
                                   "synthetic": True}).status_code == 404


def test_command_idempotency_and_stale_version_protect_approval(client):
    payload = {**fields(), "item_type": "clause", "code": "TEST-C01", "key": str(uuid4()), "synthetic": True}
    first = client.post(ROOT, json=payload)
    again = client.post(ROOT, json=payload)
    assert first.status_code == again.status_code == 200
    assert first.json()["id"] == again.json()["id"]
    different = client.post(ROOT, json={**payload, "title": "不同内容"})
    assert different.status_code == 409
    row = first.json()
    decision = {"version": row["version"], "key": str(uuid4()), "confirmed": True,
                "note": "本人确认这条测试条款"}
    saved = client.post(f"{ROOT}/{row['id']}/activate", json=decision)
    assert saved.status_code == 200
    assert client.post(f"{ROOT}/{row['id']}/activate", json=decision).json() == saved.json()
    assert client.post(f"{ROOT}/{row['id']}/activate", json={**decision,
        "key": str(uuid4())}).status_code == 409


def test_library_requires_session_and_csrf(setup, client):
    outsider = TestClient(setup[1], base_url="http://127.0.0.1")
    assert outsider.get(ROOT).status_code == 401
    assert outsider.post(ROOT, json={**fields(), "item_type": "clause", "code": "TEST-C01",
                                         "key": str(uuid4()), "synthetic": True}).status_code == 401
    client.headers.pop("x-csrf-token")
    assert client.post(ROOT, json={**fields(), "item_type": "clause", "code": "TEST-C01",
                                   "key": str(uuid4()), "synthetic": True}).status_code == 403


def test_library_events_export_restore_without_losing_lineage(client, setup, tmp_path):
    first = decide(client, create(client))
    second = decide(client, revise(client, first, body="【测试资料】第二版测试条款，供恢复核对。"))
    bundle = setup[1].state.domains["legal"].store.export()
    assert sum(r["kind"] == "legal-library" for r in bundle["payload"]["records"]) == 2
    assert any(e["action"] == "library-superseded" for e in bundle["payload"]["events"])
    root = tmp_path / "restored"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    restored = create_app(root, password="Synthetic-Restored-2026!")
    restored.state.domains["legal"].store.restore_empty(bundle)
    after = restored.state.domains["legal"].store.get(second["id"])
    assert after["data"]["revision"] == 2 and after["data"]["status"] == "active"
    assert restored.state.domains["legal"].store.get(first["id"])["data"]["status"] == "superseded"
