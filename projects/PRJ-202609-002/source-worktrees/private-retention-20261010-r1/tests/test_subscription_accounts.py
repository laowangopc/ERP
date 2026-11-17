"""Office subscriptions and account access remain human-confirmed local facts."""
from datetime import date
from uuid import uuid4

from fastapi.testclient import TestClient

from app import create_app
from core.mode import data_root
from core.store import Store
from tests.conftest import PASSWORD
from tests.test_flows import active, employee, tasks
from tests.test_renewals import command, original, post, ready, reminders
from tests.test_workflow_evidence import business_spec
from tests.test_workflows import case, complete, template


def key():
    return str(uuid4())


def subscription(client, *, code=None, seat_limit=2, category="subscription",
                 valid_from="2025-10-01", valid_until="2026-09-30"):
    return post(client, "/api/admin/renewals", {"key": key(), "code": code or "TEST-SUB-" + key()[:8],
        "category": category, "title": "测试办公协作平台", "provider": "测试服务商",
        "owner": "测试行政负责人", "valid_from": valid_from, "valid_until": valid_until,
        "lead_days": 30, "fee": "1200.00", "plan": "测试双人套餐" if category == "subscription" else "",
        "seat_limit": seat_limit if category == "subscription" else 0,
        "note": "虚构订阅期限和费用", "synthetic": True})


def access(client, row, person, *, label="测试员工账号"):
    return post(client, f"/api/admin/renewals/{row['id']}/accounts/request",
                command(row, employee_id=person["id"], account_label=label,
                        permission="普通使用权限", note="按岗位申请办公账号", confirmed=True))


def access_action(client, row, account_id, action, *, expected=200):
    body = (command(row, note="确认取消尚未开通的账号", confirmed=True) if action == "cancel" else
            command(row, effective_on="2026-09-14", result_reference="TEST-ACCESS-RESULT",
                    note="已在线下核对平台实际账号状态", confirmed=True))
    return post(client, f"/api/admin/renewals/{row['id']}/accounts/{account_id}/{action}", body, expected)


def test_subscription_requires_plan_and_rejects_secret_fields(client):
    row = subscription(client)
    assert row["data"]["category"] == "subscription"
    assert row["data"]["seat_limit"] == 2
    assert row["data"]["accounts"] == []
    person = active(client)
    post(client, f"/api/admin/renewals/{row['id']}/accounts/request",
         command(row, employee_id=person["id"], account_label="测试员工账号",
                 permission="普通使用权限", note="按岗位申请办公账号", confirmed=True,
                 password="must-not-be-stored"), 422)
    assert "must-not-be-stored" not in str(client.get(f"/api/admin/renewals/{row['id']}").json())
    post(client, "/api/admin/renewals", {"key": key(), "code": "TEST-SUB-BAD",
         "category": "subscription", "title": "测试订阅", "provider": "测试服务商", "owner": "测试负责人",
         "valid_from": "2025-10-01", "valid_until": "2026-09-30", "lead_days": 30,
         "fee": "1200", "note": "缺少套餐与账号数量", "synthetic": True}, 422)
    other = subscription(client, category="service")
    post(client, f"/api/admin/renewals/{other['id']}/accounts/request",
         command(other, employee_id=person["id"], account_label="测试员工账号",
                 permission="普通使用权限", note="不能把普通服务当订阅", confirmed=True), 409)


def test_account_requires_employee_and_seat_limit_then_releases_seat(client):
    row = subscription(client, seat_limit=1)
    first = employee(client)
    row = access(client, row, first)
    account_id = row["data"]["accounts"][0]["id"]
    post(client, f"/api/admin/renewals/{row['id']}/accounts/request",
         command(row, employee_id=first["id"], account_label="另一个账号",
                 permission="普通使用权限", note="超出已购账号数量", confirmed=True), 409)
    access_action(client, row, account_id, "activate", expected=409)
    row = access_action(client, row, account_id, "cancel")
    assert row["data"]["accounts"][0]["status"] == "cancelled"
    first = tasks(client, first)
    first = post(client, f"/api/people/records/{first['id']}/activate",
                 command(first, note="人工确认入职", confirmed=True))
    row = access(client, row, first)
    account_id = row["data"]["accounts"][-1]["id"]
    row = access_action(client, row, account_id, "activate")
    assert row["data"]["accounts"][-1]["status"] == "active"
    access_action(client, row, account_id, "activate", expected=409)
    assert not any("password" in str(item).casefold() for item in row["data"]["accounts"])


def test_future_subscription_cannot_request_access(client):
    row = subscription(client, valid_from="2026-09-20", valid_until="2027-09-30")
    person = active(client)
    post(client, f"/api/admin/renewals/{row['id']}/accounts/request",
         command(row, employee_id=person["id"], account_label="未来账号",
                 permission="普通使用权限", note="期限尚未开始", confirmed=True), 409)
    assert client.get(f"/api/admin/renewals/{row['id']}").json()["record"]["data"]["accounts"] == []


def test_same_account_identity_cannot_be_assigned_twice_and_pending_departure_is_visible(client):
    row = subscription(client)
    first, second = active(client), active(client)
    row = access(client, row, first, label="共享账号标识")
    post(client, f"/api/admin/renewals/{row['id']}/accounts/request",
         command(row, employee_id=second["id"], account_label="共享账号标识",
                 permission="普通使用权限", note="不能重复分配同一个账号", confirmed=True), 409)
    first = post(client, f"/api/people/records/{first['id']}/depart",
                 command(first, end="2026-09-14", confirmed=True))
    checks = [item["message"] for item in client.get("/api/admin/checks").json() if item["id"] == row["id"]]
    assert any("共享账号标识" in message and "取消申请" in message for message in checks)
    row = access_action(client, row, row["data"]["accounts"][0]["id"], "cancel")
    assert not [item for item in client.get("/api/admin/checks").json()
                if item["id"] == row["id"] and item["kind"] == "review"]


def test_production_mode_subscription_persists_without_synthetic_marker(tmp_path):
    root = data_root(tmp_path / "real-subscription", "production", initialize=True)
    real = TestClient(create_app(root, password=PASSWORD, mode="production",
                                 today=lambda: date(2026, 9, 14)), base_url="http://127.0.0.1")
    real.headers["x-csrf-token"] = post(real, "/api/login", {
        "username": "admin", "password": PASSWORD})["csrf"]
    row = post(real, "/api/admin/renewals", {"key": key(), "code": "SUB-REAL-1",
        "category": "subscription", "title": "测试办公协作平台", "provider": "测试服务商",
        "owner": "测试行政负责人", "valid_from": "2025-10-01", "valid_until": "2026-09-30",
        "lead_days": 30, "fee": "1200.00", "plan": "测试双人套餐", "seat_limit": 2,
        "note": "仅含虚构订阅资料", "synthetic": False})
    assert row["data"]["category"] == "subscription"
    assert (root / "admin" / "records.sqlite3").is_file()
    assert not (root / "admin" / "test.sqlite3").exists()


def test_departure_and_workflow_cannot_close_before_account_is_disabled(client, setup):
    _, app, root = setup
    person = active(client)
    row = subscription(client)
    row = access(client, row, person)
    account_id = row["data"]["accounts"][0]["id"]
    row = access_action(client, row, account_id, "activate")
    person = post(client, f"/api/people/records/{person['id']}/depart",
                  command(person, end="2026-09-14", confirmed=True))
    assert "办公账号待停用" in next(item["message"] for item in client.get("/api/people/checks").json()
                                  if item["id"] == person["id"])
    post(client, f"/api/people/records/{person['id']}/task",
         command(person, task="确认账号关闭", done=True), 409)
    for task in person["data"]["tasks"]:
        if task != "确认账号关闭":
            person = post(client, f"/api/people/records/{person['id']}/task",
                          command(person, task=task, done=True))
    people_base = "/api/workflows/people"
    flow = case(client, template(client, people_base, business_spec("people.close_accounts")),
                people_base, subject_id=person["id"])
    complete(client, flow, "execute", people_base, status=409)
    assert any(item["id"] == row["id"] and item["kind"] == "review"
               for item in client.get("/api/admin/checks").json())
    account_reminder = next(item for item in reminders(client, row)
                            if item["data"]["step"] == "account_" + account_id)
    assert account_reminder["data"]["status"] == "open"
    assert "测试员工账号" in account_reminder["data"]["title"]
    post(client, f"/api/reminders/admin/{account_reminder['id']}/action?source=renewal",
         command(account_reminder, action="read", note=""))
    assert next(item for item in reminders(client, row) if item["id"] == account_reminder["id"])["data"]["status"] == "open"
    row = access_action(client, row, account_id, "disable")
    assert app.state.domains["people_admin"].account_outstanding(person["id"]) == 0
    assert next(item for item in reminders(client, row) if item["id"] == account_reminder["id"])["data"]["status"] == "closed"
    flow = complete(client, flow, "execute", people_base)
    person = app.state.domains["people_admin"].people.get(person["id"])
    assert person["data"]["tasks"]["确认账号关闭"] is True
    from tests.test_offboarding_settlement import reviewed, check
    reviewed(client, person)
    assert check(client, person)['ready']
    person = post(client, f"/api/people/records/{person['id']}/finish",
                  command(person, note="完成虚构离职交接", confirmed=True))
    assert person["data"]["status"] == "departed"
    exported = client.get("/api/admin/export").json()
    restored = Store(root / "subscription-restore", "admin")
    restored.restore_empty(exported)
    assert restored.get(row["id"]) == row


def test_subscription_stop_waits_for_actual_account_disable(client):
    person = active(client)
    row = subscription(client)
    row = access(client, row, person)
    account_id = row["data"]["accounts"][0]["id"]
    row = access_action(client, row, account_id, "activate")
    row, _ = ready(client, row)
    row = post(client, f"/api/admin/renewals/{row['id']}/decision",
               command(row, decision="stop", reason="不再需要办公订阅", confirmed=True))
    row, proof = original(client, row, "订阅停用结果.txt")
    post(client, f"/api/admin/renewals/{row['id']}/stopped",
         command(row, stopped_on="2026-09-14", evidence_ids=[proof],
                 result_reference="TEST-SUB-STOP", note="账号尚未停用", confirmed=True), 409)
    row = access_action(client, row, account_id, "disable")
    row = post(client, f"/api/admin/renewals/{row['id']}/stopped",
               command(row, stopped_on="2026-09-14", evidence_ids=[proof],
                       result_reference="TEST-SUB-STOP", note="确认账号和服务均已停用", confirmed=True))
    assert row["data"]["status"] == "stopped"
    assert row["data"]["accounts"][0]["status"] == "disabled"


def test_stop_decision_prevents_activating_pending_account(client):
    person = active(client)
    row = subscription(client)
    row = access(client, row, person)
    account_id = row["data"]["accounts"][0]["id"]
    row, _ = ready(client, row)
    row = post(client, f"/api/admin/renewals/{row['id']}/decision",
               command(row, decision="stop", reason="不再需要办公订阅", confirmed=True))
    access_action(client, row, account_id, "activate", expected=409)
    row = access_action(client, row, account_id, "cancel")
    assert row["data"]["accounts"][0]["status"] == "cancelled"
