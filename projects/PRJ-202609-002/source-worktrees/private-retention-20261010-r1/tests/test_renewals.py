"""Administrative term renewal is a separate, human-confirmed workflow."""
from datetime import date
from urllib.parse import quote
from uuid import uuid4

from fastapi.testclient import TestClient

from app import create_app
from core.mode import data_root
from core.store import Store
from tests.conftest import PASSWORD


def key():
    return str(uuid4())


def post(client, path, body, expected=200):
    response = client.post(path, json=body)
    assert response.status_code == expected, (path, response.status_code, response.text)
    return response.json()


def command(row, **values):
    return {"key": key(), "version": row["version"], **values}


def create(client, *, code="TEST-RENEW-1", synthetic=True):
    return post(client, "/api/admin/renewals", {"key": key(), "code": code,
        "category": "service", "title": "测试办公服务", "provider": "测试服务商",
        "owner": "测试负责人", "valid_from": "2025-10-01", "valid_until": "2026-09-30",
        "lead_days": 30, "fee": "1200.00", "note": "登记当前有效期限", "synthetic": synthetic})


def original(client, row, name):
    response = client.post("/api/admin/renewals/" + row["id"] + "/originals",
        content=("【测试资料】" + name).encode("utf-8"), headers={
            "content-type": "application/octet-stream", "x-command-key": key(),
            "x-record-version": str(row["version"]), "x-file-name": quote(name),
            "x-change-reason": quote("虚构续期凭证")})
    assert response.status_code == 200, response.text
    changed = response.json()
    return changed, changed["data"]["originals"][-1]


def ready(client, row):
    base = "/api/admin/renewals/" + row["id"]
    row = post(client, base + "/start", command(row, note="开始核对本轮到期事项", confirmed=True))
    row, material = original(client, row, "续期准备材料.txt")
    row = post(client, base + "/materials", command(row, evidence_ids=[material],
        note="已核对准备材料", confirmed=True))
    return row, material


def reminders(client, row):
    post(client, "/api/reminders/admin/refresh", {})
    return [item for item in client.get("/api/reminders/admin").json()
            if item["data"].get("source_type") == "renewal"
            and item["data"].get("case_id") == row["id"]]


def test_renewal_requires_material_decision_and_distinct_result(client, setup):
    _, _, root = setup
    row = create(client)
    base = "/api/admin/renewals/" + row["id"]
    assert row["data"]["status"] == "active"
    assert any(item["id"] == row["id"] for item in client.get("/api/admin/checks").json())
    assert any(item["id"] == row["id"] for item in client.get("/api/admin/records").json())
    post(client, "/api/admin/records/" + row["id"] + "/approve",
        command(row, note="不得借通用入口批准", confirmed=True), 409)
    post(client, base + "/decision", command(row, decision="renew",
        reason="决定续办", confirmed=True), 409)
    row, material = ready(client, row)
    assert row["data"]["pending"]["materials"] == [material]
    assert row["data"]["pending"]["status"] == "ready"
    row, premature = original(client, row, "决定前上传的文件.txt")
    row = post(client, base + "/decision", command(row, decision="renew",
        reason="已核对续办费用", confirmed=True))
    post(client, base + "/stopped", command(row, stopped_on="2026-09-14",
        evidence_ids=[material], result_reference="停用回执", note="错误分支", confirmed=True), 409)
    post(client, base + "/renewed", command(row, new_from="2026-10-01",
        new_until="2027-09-30", fee="1300.00", evidence_ids=[material],
        result_reference="TEST-NEW-TERM", note="复用准备材料", confirmed=True), 409)
    post(client, base + "/renewed", command(row, new_from="2026-10-01",
        new_until="2027-09-30", fee="1300.00", evidence_ids=[premature],
        result_reference="TEST-NEW-TERM", note="决定前文件不能冒充结果", confirmed=True), 409)
    row, result_id = original(client, row, "续办结果.txt")
    old = row
    body = command(row, new_from="2026-10-01", new_until="2027-09-30", fee="1300.00",
                   evidence_ids=[result_id], result_reference="TEST-NEW-TERM",
                   note="已核对服务商续办结果", confirmed=True)
    row = post(client, base + "/renewed", body)
    assert post(client, base + "/renewed", body) == row
    assert row["data"]["period_no"] == 2 and row["data"]["pending"] is None
    assert row["data"]["valid_until"] == "2027-09-30"
    assert row["data"]["periods"][0]["renewal"]["result"]["evidence_ids"] == [result_id]
    post(client, base + "/start", command(old, note="旧版本", confirmed=True), 409)
    assert client.get(base).json()["record"] == row
    assert client.get(base).json()["originals"][2]["id"] == result_id
    assert not [item for item in client.get("/api/admin/checks").json() if item["id"] == row["id"]]
    export = client.get("/api/admin/export").json()
    assert any(item["id"] == row["id"] for item in export["payload"]["records"])
    restored = Store(root / "admin-restore", "admin")
    restored.restore_empty(export)
    assert restored.get(row["id"]) == row
    row = post(client, base + "/start", command(row,
        note="开始下一个周期的核对", confirmed=True))
    post(client, base + "/materials", command(row, evidence_ids=[result_id],
        note="不能复用上一周期结果", confirmed=True), 409)


def test_uploads_must_belong_to_an_active_cycle(client):
    row = create(client)
    response = client.post("/api/admin/renewals/" + row["id"] + "/originals",
        content="【测试资料】提前上传".encode("utf-8"), headers={
            "content-type": "application/octet-stream", "x-command-key": key(),
            "x-record-version": str(row["version"]), "x-file-name": quote("提前上传.txt"),
            "x-change-reason": quote("尚未开始办理")})
    assert response.status_code == 409
    row = post(client, "/api/admin/renewals/" + row["id"] + "/start",
        command(row, note="现在开始办理", confirmed=True))
    row, _ = original(client, row, "本轮材料.txt")
    assert len(row["data"]["originals"]) == 1


def test_stop_is_separate_from_decision_and_closes_follow_up(client):
    row = create(client)
    base = "/api/admin/renewals/" + row["id"]
    row, _ = ready(client, row)
    row = post(client, base + "/decision", command(row, decision="stop",
        reason="服务不再需要", confirmed=True))
    assert any(item["id"] == row["id"] for item in client.get("/api/admin/checks").json())
    post(client, base + "/renewed", command(row, new_from="2026-10-01", new_until="2027-09-30",
        fee="0", evidence_ids=[row["data"]["pending"]["materials"][0]],
        result_reference="错误分支", note="不能续办", confirmed=True), 409)
    row, proof = original(client, row, "停用回执.txt")
    row = post(client, base + "/stopped", command(row, stopped_on="2026-09-14",
        evidence_ids=[proof], result_reference="TEST-STOP-1", note="已核对停用回执", confirmed=True))
    assert row["data"]["status"] == "stopped"
    assert row["data"]["periods"][0]["renewal"]["decision"]["value"] == "stop"
    assert not [item for item in client.get("/api/admin/checks").json() if item["id"] == row["id"]]
    post(client, base + "/start", command(row, note="已停用不能再续", confirmed=True), 409)


def test_renewal_reminder_rearms_only_for_next_period(client):
    row = create(client)
    base = "/api/admin/renewals/" + row["id"]
    first = next(item for item in reminders(client, row) if item["data"]["step"] == "start")
    assert first["data"]["status"] == "open"
    read = post(client, "/api/reminders/admin/" + first["id"] + "/action?source=renewal",
        command(first, action="read", note=""))
    assert read["data"]["unread"] is False
    assert next(item for item in reminders(client, row) if item["id"] == first["id"])["data"]["status"] == "open"
    row, _ = ready(client, row)
    assert next(item for item in client.get("/api/admin/checks").json()
                if item["id"] == row["id"])["due"] == "2026-09-14"
    assert next(item for item in reminders(client, row) if item["id"] == first["id"])["data"]["status"] == "closed"
    row = post(client, base + "/decision", command(row, decision="renew",
        reason="继续使用", confirmed=True))
    assert any(item["data"]["step"] == "result" and item["data"]["status"] == "open"
               for item in reminders(client, row))
    row, proof = original(client, row, "新期限凭证.txt")
    row = post(client, base + "/renewed", command(row, new_from="2026-10-01",
        new_until="2027-09-30", fee="1000", evidence_ids=[proof],
        result_reference="TEST-NEW-TERM", note="已核对续期结果", confirmed=True))
    assert not [item for item in reminders(client, row) if item["data"]["status"] == "open"]
    assert (root := client.get(base).json()["record"])["data"]["period_no"] == 2


def test_real_mode_uses_production_store_and_legacy_certificate_stays_generic(tmp_path, client, setup):
    _, app, _ = setup
    legacy = app.state.domains["people_admin"].admin.create("certificate", {
        "code": "TEST-LEGACY-CERT", "title": "测试旧证照申请", "due": "2026-09-30",
        "amount": "0", "note": "旧版", "status": "requested", "employee_id": None,
        "result": None}, key(), dedupe="TEST-LEGACY-CERT")
    assert client.get("/api/admin/renewals/" + legacy["id"]).status_code == 404
    post(client, "/api/admin/renewals", {"key": key(), "code": "TEST-LEGACY-CERT",
        "category": "certificate", "title": "测试旧证照申请", "provider": "测试部门",
        "owner": "测试负责人", "valid_from": "2025-10-01", "valid_until": "2026-09-30",
        "lead_days": 30, "fee": "0", "note": "不能冒充专用续期", "synthetic": True}, 409)
    root = data_root(tmp_path / "real", "production", initialize=True)
    real = TestClient(create_app(root, password=PASSWORD, mode="production",
                                 today=lambda: date(2026, 9, 14)), base_url="http://127.0.0.1")
    real.headers["x-csrf-token"] = post(real, "/api/login", {
        "username": "admin", "password": PASSWORD})["csrf"]
    row = create(real, code="R-001", synthetic=False)
    assert row["data"]["renewal_schema"] == 1
    assert (root / "admin" / "records.sqlite3").is_file()
    assert not (root / "admin" / "test.sqlite3").exists()
