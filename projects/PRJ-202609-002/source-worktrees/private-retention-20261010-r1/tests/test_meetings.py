"""Dedicated B-13 meeting decisions do not borrow generic request completion."""
from datetime import date
from urllib.parse import quote
from uuid import uuid4

from fastapi.testclient import TestClient

from app import create_app
from core.mode import data_root
from tests.conftest import PASSWORD


def key():
    return str(uuid4())


def put(client, path, body, expected=200):
    response = client.post(path, json=body)
    assert response.status_code == expected, (path, response.status_code, response.text)
    return response.json()


def command(row, **values):
    return {"key": key(), "version": row["version"], **values}


def meeting(client, *, code="TEST-M001", synthetic=True):
    return put(client, "/api/admin/meetings", {
        "key": key(), "code": code, "title": "测试例会决议", "held_on": "2026-09-14",
        "chair": "测试负责人", "agenda": "核对项目交付和下周事项", "synthetic": synthetic,
    })


def original(client, row, text):
    response = client.post("/api/admin/meetings/" + row["id"] + "/originals",
        content=text.encode("utf-8"), headers={"Content-Type": "application/octet-stream",
            "X-Command-Key": key(), "X-Record-Version": str(row["version"]),
            "X-File-Name": quote("虚构会议核对原件.txt"),
            "X-Change-Reason": quote("仅虚构测试，实际文件人工核对")})
    assert response.status_code == 200, response.text
    return response.json()


def confirm_minutes(client, row, text, note):
    row = original(client, row, "虚构纪要原件：" + text)
    return put(client, "/api/admin/meetings/" + row["id"] + "/minutes",
        command(row, minutes=text, note=note, originals=[row["data"]["originals"][-1]], confirmed=True))


def accept_result(client, row, path, result, reference):
    row = original(client, row, "虚构结果原件：" + result + " / " + reference)
    return put(client, path + "/accept", command(row, result=result,
        evidence_reference=reference, originals=[row["data"]["originals"][-1]], confirmed=True))


def test_meeting_minutes_decisions_acceptance_archive_and_restart(client, setup):
    _, _, root = setup
    row = meeting(client)
    base = "/api/admin/meetings/" + row["id"]
    assert row["data"]["status"] == "draft"
    assert client.get("/api/admin/checks").json()[0]["id"] == row["id"]
    put(client, base + "/decisions", command(row, title="检查交付包", owner="测试同事甲",
        due="2026-09-14", acceptance_criteria="交付包可离线校验", note="明确验收方式", confirmed=True), 409)
    put(client, "/api/admin/records/" + row["id"] + "/approve",
        command(row, note="不能借通用入口批准", confirmed=True), 409)
    row = confirm_minutes(client, row, "确认交付包和后续检查责任。", "对照会议记录确认")
    assert row["data"]["minutes"]["confirmed_by"] == "admin"
    put(client, base + "/archive", command(row, note="尚未拆分决议", confirmed=True), 409)

    first_body = command(row, title="检查交付包", owner="测试同事甲", due="2026-09-14",
                         acceptance_criteria="交付包可离线校验", note="明确验收方式", confirmed=True)
    row = put(client, base + "/decisions", first_body)
    first_id = row["data"]["decisions"][0]["id"]
    assert put(client, base + "/decisions", first_body) == row
    assert len(row["data"]["decisions"]) == 1
    row = put(client, base + "/decisions", command(row, title="通知相关人员", owner="测试同事乙",
        due="2026-09-20", acceptance_criteria="收件人确认收到", note="明确送达要求", confirmed=True))
    second_id = row["data"]["decisions"][1]["id"]
    checks = client.get("/api/admin/checks").json()
    assert len([item for item in checks if item["id"] == row["id"]]) == 2
    first_path = base + "/decisions/" + first_id
    put(client, first_path + "/accept", command(row, result="校验通过",
        evidence_reference="交付包核对记录 1", confirmed=True), 409)
    stale = row
    row = put(client, first_path + "/progress", command(row, update="已核对交付包清单", confirmed=True))
    put(client, first_path + "/progress", command(stale, update="旧页面重复办理", confirmed=True), 409)
    row = accept_result(client, row, first_path, "校验通过", "交付包核对记录 1")
    put(client, base + "/archive", command(row, note="第二项尚未验收", confirmed=True), 409)
    second_path = base + "/decisions/" + second_id
    row = put(client, second_path + "/progress", command(row, update="已发送通知并等待回执", confirmed=True))
    row = accept_result(client, row, second_path, "收件人已确认收到", "回执编号 2")
    assert any(item["id"] == row["id"] and "归档" in item["message"]
               for item in client.get("/api/admin/checks").json())
    row = put(client, base + "/archive", command(row, note="两项均已逐项验收", confirmed=True))
    assert row["data"]["status"] == "archived"
    assert not [item for item in client.get("/api/admin/checks").json() if item["id"] == row["id"]]
    assert client.get(base).json() == row
    assert any(item["id"] == row["id"] for item in client.get("/api/admin/records").json())
    export = client.get("/api/admin/export").json()
    assert any(item["id"] == row["id"] for item in export["payload"]["records"])

    again = TestClient(create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14)),
                       base_url="http://127.0.0.1")
    again.headers["x-csrf-token"] = put(again, "/api/login", {
        "username": "admin", "password": PASSWORD,
    })["csrf"]
    assert again.get(base).json() == row
    assert not [item for item in again.get("/api/admin/checks").json() if item["id"] == row["id"]]


def test_meeting_reopen_preserves_acceptance_and_blocks_archive(client):
    row = meeting(client)
    base = "/api/admin/meetings/" + row["id"]
    row = confirm_minutes(client, row, "确认需要跟进采购验收。", "核对会议记录")
    row = put(client, base + "/decisions", command(row, title="核对采购验收", owner="测试同事甲",
        due="2026-09-14", acceptance_criteria="实物和订单一致", note="指定负责人", confirmed=True))
    path = base + "/decisions/" + row["data"]["decisions"][0]["id"]
    row = put(client, path + "/progress", command(row, update="收到首轮验收材料", confirmed=True))
    row = accept_result(client, row, path, "首轮已核对", "验收单 A")
    row = put(client, base + "/archive", command(row, note="首轮归档", confirmed=True))
    row = put(client, path + "/reopen", command(row, reason="发现数量差异，需复核", confirmed=True))
    assert row["data"]["status"] == "confirmed"
    decision = row["data"]["decisions"][0]
    assert decision["status"] == "open" and decision["accepted"] is None
    assert any(event["action"] == "decision-accepted" for event in decision["history"])
    assert any(event["action"] == "archived" for event in row["data"]["history"])
    put(client, base + "/archive", command(row, note="尚未复核", confirmed=True), 409)


def test_meeting_minutes_revision_requires_new_evidence_and_new_progress_round(client):
    row = meeting(client, code="TEST-M-REVISION-ROUND")
    base = "/api/admin/meetings/" + row["id"]
    row = confirm_minutes(client, row, "首版会议纪要：确认采购交付待跟进。", "首版核对")
    row = put(client, base + "/decisions", command(row, title="复核采购交付", owner="测试同事甲",
        due="2026-09-14", acceptance_criteria="实际结果与纪要一致", note="拆分跟进事项",
        confirmed=True))
    decision_id = row["data"]["decisions"][0]["id"]
    decision_path = base + "/decisions/" + decision_id
    row = put(client, decision_path + "/progress",
              command(row, update="已收到首版跟进材料", confirmed=True))
    old_original = row["data"]["minutes"]["evidence"]["originals"][0]["id"]
    put(client, base + "/minutes/revise", command(row,
        minutes="修订版会议纪要：补充交付数量差异说明。", note="只使用旧纪要原件不能修订",
        originals=[old_original], confirmed=True), 409)

    revised_original = original(client, row, "修订版会议纪要原件：补充交付数量差异说明。")
    row = put(client, base + "/minutes/revise", command(revised_original,
        minutes="修订版会议纪要：补充交付数量差异说明。", note="已对照新原件修订",
        originals=[revised_original["data"]["originals"][-1]], confirmed=True))
    assert row["data"]["minutes"]["revision"] == 2
    assert len(row["data"]["minutes_history"]) == 2
    decision = row["data"]["decisions"][0]
    assert decision["status"] == "open" and decision["evidence_round"] == 2
    assert any(item["action"] == "minutes-revised" for item in row["data"]["history"])
    result_original = original(client, row, "修订轮实际结果原件：交付数量已重新核对。")
    put(client, decision_path + "/accept", command(result_original, result="修订轮已核对",
        evidence_reference="修订轮结果依据", originals=[result_original["data"]["originals"][-1]],
        confirmed=True), 409)

    row = put(client, decision_path + "/progress",
              command(result_original, update="已按修订版纪要重新登记实际进展", confirmed=True))
    row = accept_result(client, row, decision_path, "修订轮已核对", "修订轮结果依据")
    assert row["data"]["decisions"][0]["status"] == "accepted"


def test_each_meeting_decision_has_durable_reminder_until_business_acceptance(client, setup):
    _, _, root = setup
    row = meeting(client)
    base = "/api/admin/meetings/" + row["id"]

    def reminders():
        put(client, "/api/reminders/admin/refresh", {})
        return [item for item in client.get("/api/reminders/admin").json()
                if item["data"].get("source_type") == "meeting" and item["data"]["case_id"] == row["id"]]

    assert any(item["data"]["step"] == "minutes" and item["data"]["status"] == "open"
               for item in reminders())
    row = confirm_minutes(client, row, "确认两项事项逐项跟进。", "核对记录")
    assert any(item["data"]["step"] == "split" and item["data"]["status"] == "open"
               for item in reminders())
    for index in (1, 2):
        row = put(client, base + "/decisions", command(row, title=f"测试决议{index}",
            owner="测试同事甲", due="2026-09-14", acceptance_criteria="核对结果与标准一致",
            note="明确负责人", confirmed=True))
    active = [item for item in reminders() if item["data"]["step"].startswith("decision_")
              and item["data"]["status"] == "open"]
    assert len(active) == 2
    first = active[0]
    read = put(client, "/api/reminders/admin/" + first["id"] + "/action?source=meeting",
        command(first, action="read", note=""))
    assert read["data"]["unread"] is False
    assert any(item["id"] == first["id"] and item["data"]["status"] == "open"
               for item in reminders())
    decision_id = first["data"]["step"].removeprefix("decision_")
    path = base + "/decisions/" + decision_id
    row = put(client, path + "/progress", command(row, update="已核对当前进度", confirmed=True))
    row = accept_result(client, row, path, "按标准核对完成", "测试验收依据")
    items = reminders()
    assert next(item for item in items if item["id"] == first["id"])["data"]["status"] == "closed"
    assert len([item for item in items if item["data"]["step"].startswith("decision_")
                and item["data"]["status"] == "open"]) == 1
    assert (root / "admin" / "test.sqlite3").is_file()


def test_legacy_meeting_stays_generic_and_cannot_claim_minutes(client, setup):
    _, app, _ = setup
    old = app.state.domains["people_admin"].admin.create("meeting", {
        "code": "TEST-OLDM", "title": "测试旧会议待办", "due": "2026-09-14",
        "amount": "0", "note": "历史申请", "status": "requested",
        "employee_id": None, "result": None,
    }, key(), dedupe="TEST-OLDM")
    assert client.get("/api/admin/meetings/" + old["id"]).status_code == 404
    assert not client.get("/api/admin/meetings").json()
    put(client, "/api/admin/records", {"key": key(), "code": "TEST-NEW-M",
        "category": "meeting", "title": "测试新会议待办", "due": "2026-09-14",
        "amount": "0", "note": "应使用专用办理", "synthetic": True}, 409)
    put(client, "/api/admin/meetings", {"key": key(), "code": "TEST-OLDM",
        "title": "测试旧会议待办", "held_on": "2026-09-14",
        "chair": "测试负责人", "agenda": "旧编号不能冒充纪要", "synthetic": True}, 409)
    assert put(client, "/api/admin/records/" + old["id"] + "/approve",
        command(old, note="按原通用流程办理", confirmed=True))["data"]["status"] == "approved"


def test_fictional_production_meeting_uses_real_mode_database(tmp_path):
    root = data_root(tmp_path / "real", "production", initialize=True)
    client = TestClient(create_app(root, password=PASSWORD, mode="production",
                                   today=lambda: date(2026, 9, 14)), base_url="http://127.0.0.1")
    client.headers["x-csrf-token"] = put(client, "/api/login", {
        "username": "admin", "password": PASSWORD,
    })["csrf"]
    row = meeting(client, code="M-001", synthetic=False)
    assert row["data"]["meeting_schema"] == 1
    assert (root / "admin" / "records.sqlite3").is_file()
    assert not (root / "admin" / "test.sqlite3").exists()
    assert client.get("/api/admin/meetings/" + row["id"]).json() == row


def test_meeting_and_reminder_export_restore_empty(client, tmp_path):
    from core.store import Store

    row = meeting(client)
    row = confirm_minutes(client, row, "确认归档两项资料。", "核对记录")
    row = put(client, "/api/admin/meetings/" + row["id"] + "/decisions",
        command(row, title="核对资料", owner="测试同事甲", due="2026-09-14",
                acceptance_criteria="资料齐全", note="明确负责人", confirmed=True))
    put(client, "/api/reminders/admin/refresh", {})
    bundle = client.get("/api/admin/export").json()
    restored = Store(tmp_path / "admin-restore", "admin")
    restored.restore_empty(bundle)
    assert restored.get(row["id"]) == row
    assert restored.export() == bundle
