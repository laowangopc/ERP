"""H-09 human-recorded time matters, source reminders and recovery."""

from fastapi.testclient import TestClient

from app import create_app
from core.store import Store
from tests.test_flows import active, cmd, completion, key, post, tasks, material_plan


BASE = "/api/people/time-requests"


def request(client, person, status=200, **changes):
    body = {"key": key(), "code": "TEST-T-" + key()[:8], "employee_id": person["id"],
            "category": "leave", "starts_on": "2026-09-12", "ends_on": "2026-09-13",
            "quantity": "1.00", "unit": "days", "request_reference": "测试本人申请 REF-01",
            "note": "测试请假登记，不包含健康资料", "synthetic": True}
    return post(client, BASE, {**body, **changes}, status)


def test_leave_decision_actual_reminders_and_recovery(client, setup, tmp_path):
    person = active(client)
    row = request(client, person)
    assert row["data"]["status"] == "requested"
    assert client.get(BASE + "/" + row["id"]).json() == row
    notices = post(client, "/api/reminders/people/refresh?source=time_request", {})
    due = next(n for n in notices if n["data"]["case_id"] == row["id"])
    assert due["data"]["source_type"] == "time_request" and due["data"]["step"] == "decision"
    post(client, "/api/reminders/people/" + due["id"] + "/action?source=employee",
         cmd(due, action="read"), 404)
    read = post(client, "/api/reminders/people/" + due["id"] + "/action?source=time_request",
                cmd(due, action="read"))
    assert read["data"]["status"] == "open" and not read["data"]["unread"]

    body = cmd(row, outcome="approved", reference="测试人工批准 APP-01", note="测试批准依据已核对", confirmed=True)
    row = post(client, BASE + "/" + row["id"] + "/decision", body)
    assert post(client, BASE + "/" + row["id"] + "/decision", body) == row
    post(client, BASE + "/" + row["id"] + "/decision", {**body, "note": "不同决定"}, 409)
    notices = post(client, "/api/reminders/people/refresh?source=time_request", {})
    assert any(n["data"]["step"] == "actual" and n["data"]["status"] == "open" for n in notices)
    row = post(client, BASE + "/" + row["id"] + "/actual",
               cmd(row, occurred_on="2026-09-14", reference="测试实际结果 RESULT-01",
                   note="测试实际结果已核对", confirmed=True))
    assert row["data"]["status"] == "recorded"
    assert row["data"]["actual_quantity"] == "1.00"
    notices = post(client, "/api/reminders/people/refresh?source=time_request", {})
    assert all(n["data"]["status"] == "closed" for n in notices
               if n["data"]["source_type"] == "time_request")

    source = setup[1].state.domains["people_admin"].people.export()
    restored = Store(tmp_path / "time-restore", "people")
    restored.restore_empty(source)
    assert restored.export() == source and restored.get(row["id"]) == row
    again = create_app(setup[2], password="unused-existing-identity")
    assert again.state.domains["people_admin"].time_requests.get(row["id"]) == row


def test_time_request_bounds_wrong_employee_and_stale_decisions(client):
    person = active(client)
    request(client, person, starts_on="2026-08-31", ends_on="2026-09-13", status=409)
    post(client, BASE, {"key": key(), "code": "TEST-T-BAD", "employee_id": person["id"],
         "category": "attendance_correction", "starts_on": "2026-09-12", "ends_on": "2026-09-13",
         "quantity": "1", "unit": "hours", "request_reference": "测试申请", "note": "测试错误组合",
         "synthetic": True}, 422)
    row = request(client, person, code="TEST-T-001")
    assert request(client, person, code="TEST-T-001") == row
    post(client, BASE, {"key": key(), "code": "TEST-T-001", "employee_id": person["id"],
         "category": "overtime", "starts_on": "2026-09-12", "ends_on": "2026-09-12",
         "quantity": "2", "unit": "hours", "request_reference": "测试另一申请", "note": "测试另一事项",
         "synthetic": True}, 409)
    post(client, BASE + "/" + person["id"] + "/decision",
         cmd(person, outcome="approved", reference="测试批准", note="错误对象", confirmed=True), 404)
    post(client, BASE + "/" + row["id"] + "/actual",
         cmd(row, occurred_on="2026-09-14", reference="测试结果", note="尚未批准", confirmed=True), 409)
    prior = row
    row = post(client, BASE + "/" + row["id"] + "/decision",
               cmd(row, outcome="approved", reference="测试人工批准", note="测试审查完成", confirmed=True))
    post(client, BASE + "/" + row["id"] + "/cancel",
         cmd(prior, reason="旧版本不能取消", confirmed=True), 409)
    post(client, BASE + "/" + row["id"] + "/actual",
         cmd(row, occurred_on="2026-09-12", reference="测试过早结果", note="结束之前", confirmed=True), 409)
    assert client.get(BASE + "/" + row["id"]).json() == row


def test_overtime_attendance_rejection_and_cancel(client):
    person = active(client)
    overtime = request(client, person, category="overtime", starts_on="2026-09-10",
                       ends_on="2026-09-10", quantity="2", unit="hours")
    overtime = post(client, BASE + "/" + overtime["id"] + "/decision",
                    cmd(overtime, outcome="rejected", reference="测试人工驳回", note="测试不予批准", confirmed=True))
    assert overtime["data"]["status"] == "rejected"
    post(client, BASE + "/" + overtime["id"] + "/actual",
         cmd(overtime, occurred_on="2026-09-14", reference="测试结果", note="已驳回事项", confirmed=True), 409)
    correction = request(client, person, category="attendance_correction", starts_on="2026-09-11",
                         ends_on="2026-09-11", quantity="0", unit="none")
    correction = post(client, BASE + "/" + correction["id"] + "/cancel",
                      cmd(correction, reason="测试本人撤回申请", confirmed=True))
    assert correction["data"]["status"] == "cancelled"
    assert correction["data"]["history"][-1]["previous_status"] == "requested"
    correction = post(client, BASE + "/" + correction["id"] + "/reopen",
                      cmd(correction, reason="测试撤回取消并恢复待审核", confirmed=True))
    assert correction["data"]["status"] == "requested"
    assert correction["data"]["history"][-1]["action"] == "reopened"
    assert post(client, BASE + "/" + correction["id"] + "/reopen",
                {**cmd(correction, reason="重复重开不应新增", confirmed=True),
                 "version": correction["version"]}, 409)
    correction = post(client, BASE + "/" + correction["id"] + "/cancel",
                      cmd(correction, reason="测试恢复后再次取消", confirmed=True))
    post(client, BASE + "/" + correction["id"] + "/decision",
         cmd(correction, outcome="approved", reference="测试批准", note="已再次取消事项", confirmed=True), 409)


def test_cancel_reopen_restores_approved_state_and_reminder(client):
    person = active(client)
    row = request(client, person, code="TEST-T-REOPEN-APP")
    row = post(client, BASE + "/" + row["id"] + "/decision",
               cmd(row, outcome="approved", reference="测试批准 REOPEN-01",
                   note="批准依据已核对", confirmed=True))
    cancelled = post(client, BASE + "/" + row["id"] + "/cancel",
                     cmd(row, reason="测试误取消已批准事项", confirmed=True))
    assert cancelled["data"]["status"] == "cancelled"
    assert cancelled["data"]["history"][-1]["previous_status"] == "approved"
    reopened = post(client, BASE + "/" + row["id"] + "/reopen",
                    cmd(cancelled, reason="测试恢复原批准状态", confirmed=True))
    assert reopened["data"]["status"] == "approved"
    assert reopened["data"]["history"][-1]["restored_status"] == "approved"
    assert post(client, BASE + "/" + row["id"] + "/reopen",
                {**cmd(cancelled, reason="重复请求", confirmed=True),
                 "version": cancelled["version"]}, 409)
    notices = post(client, "/api/reminders/people/refresh?source=time_request", {})
    assert any(n["data"]["case_id"] == row["id"] and n["data"]["step"] == "actual"
               and n["data"]["status"] == "open" for n in notices)


def test_time_request_summary_and_overlap_conflicts_are_read_only(client):
    person = active(client)
    first = request(client, person, code="TEST-T-SUM-01", starts_on="2026-09-10",
                    ends_on="2026-09-11", quantity="2", unit="days")
    second = request(client, person, code="TEST-T-SUM-02", starts_on="2026-09-11",
                     ends_on="2026-09-12", quantity="1", unit="days")
    summary = client.get(BASE + "/summary/" + person["id"] + "/2026")
    assert summary.status_code == 200
    summary = summary.json()
    assert summary["tool"] == "people.time_request_summary"
    assert summary["leave"]["requested_days"] == "3.00"
    assert summary["leave"]["approved_days"] == "0.00"
    assert summary["balance"] == {
        "entitlement_days": None, "used_recorded_days": "0.00",
        "remaining_days": None, "manual_entitlement_required": True,
    }
    assert summary["potential_overlap_count"] == 1
    assert summary["potential_overlaps"][0]["overlap_start"] == "2026-09-11"
    conflicts = client.get(BASE + "/conflicts/" + person["id"])
    assert conflicts.status_code == 200 and len(conflicts.json()["conflicts"]) == 1
    approved = post(client, BASE + "/" + first["id"] + "/decision",
                    cmd(first, outcome="approved", reference="测试批准 SUM-01",
                        note="仅用于摘要测试", confirmed=True))
    assert approved["data"]["status"] == "approved"
    summary = client.get(BASE + "/summary/" + person["id"] + "/2026").json()
    assert summary["leave"]["approved_days"] == "2.00"
    post(client, BASE + "/" + second["id"] + "/cancel",
         cmd(second, reason="测试取消重叠事项", confirmed=True))
    assert client.get(BASE + "/conflicts/" + person["id"]).json()["conflicts"] == []
    assert client.get(BASE + "/summary/" + person["id"] + "/1999").status_code == 409


def test_actual_quantity_is_recorded_and_used_for_summary(client):
    person = active(client)
    row = request(client, person, code="TEST-T-ACTUAL-01", quantity="4", unit="days")
    row = post(client, BASE + "/" + row["id"] + "/decision",
               cmd(row, outcome="approved", reference="测试批准 ACTUAL-01",
                   note="批准事实已核对", confirmed=True))
    row = post(client, BASE + "/" + row["id"] + "/actual",
               cmd(row, actual_quantity="2.50", occurred_on="2026-09-14",
                   reference="测试实际 ACTUAL-01", note="实际只发生两天半", confirmed=True))
    assert row["data"]["actual_quantity"] == "2.50"
    assert row["data"]["history"][-1]["actual_quantity"] == "2.50"
    summary = client.get(BASE + "/summary/" + person["id"] + "/2026").json()
    assert summary["leave"]["requested_days"] == "4.00"
    assert summary["leave"]["approved_days"] == "4.00"
    assert summary["leave"]["recorded_days"] == "2.50"
    correction = cmd(row, previous_actual_quantity="2.50", actual_quantity="1.75",
                     occurred_on="2026-09-14", reference="测试实际更正 ACTUAL-01-CORR",
                     note="复核后更正为一天四分之三", confirmed=True)
    corrected = post(client, BASE + "/" + row["id"] + "/actual-correction", correction)
    assert corrected["data"]["status"] == "recorded"
    assert corrected["data"]["actual_quantity"] == "1.75"
    assert corrected["data"]["history"][-1]["action"] == "actual.corrected"
    assert corrected["data"]["history"][-1]["previous_actual_quantity"] == "2.50"
    assert post(client, BASE + "/" + row["id"] + "/actual-correction", correction) == corrected
    summary = client.get(BASE + "/summary/" + person["id"] + "/2026").json()
    assert summary["leave"]["recorded_days"] == "1.75"
    post(client, BASE + "/" + row["id"] + "/actual-correction",
         cmd(corrected, previous_actual_quantity="2.50", actual_quantity="1.50",
             occurred_on="2026-09-14", reference="测试实际更正 ACTUAL-01-STALE",
             note="旧数量不应覆盖新数量", confirmed=True), 409)
    post(client, BASE + "/" + row["id"] + "/actual-correction",
         cmd(corrected, previous_actual_quantity="1.75", actual_quantity="0",
             occurred_on="2026-09-14", reference="测试实际更正 ACTUAL-01-BAD",
             note="请假实际数量不能为零", confirmed=True), 409)
    post(client, BASE + "/" + row["id"] + "/actual",
         cmd(row, actual_quantity="0", occurred_on="2026-09-14",
             reference="测试实际 ACTUAL-01-重放", note="不应重复写入", confirmed=True), 409)


def test_time_request_auth_csrf_and_onboarding_boundary(client, setup):
    new = post(client, "/api/people/records", {"key": key(), "code": "TEST-P-NEW",
        "name": "测试同事甲", "role": "测试岗位", "start": "2026-09-01",
        "probation_end": "2026-10-01", "synthetic": True})
    post(client, BASE, {"key": key(), "code": "TEST-T-NEW", "employee_id": new["id"],
         "category": "leave", "starts_on": "2026-09-12", "ends_on": "2026-09-13",
         "quantity": "1", "unit": "days", "request_reference": "测试申请",
         "note": "员工未在职", "synthetic": True}, 409)
    outsider = TestClient(setup[1], base_url="http://127.0.0.1")
    assert outsider.get(BASE).status_code == 401
    post(outsider, BASE, {"key": key(), "code": "TEST-T-OUT", "employee_id": new["id"],
         "category": "leave", "starts_on": "2026-09-12", "ends_on": "2026-09-13",
         "quantity": "1", "unit": "days", "request_reference": "测试申请",
         "note": "未登录申请", "synthetic": True}, 401)
    client.headers.pop("x-csrf-token")
    post(client, BASE, {"key": key(), "code": "TEST-T-CSRF", "employee_id": new["id"],
         "category": "leave", "starts_on": "2026-09-12", "ends_on": "2026-09-13",
         "quantity": "1", "unit": "days", "request_reference": "测试申请",
         "note": "缺少校验", "synthetic": True}, 403)


def test_production_time_request_uses_real_boundary(tmp_path):
    from core.mode import data_root
    from tests.test_real_mode import connect
    root = data_root(tmp_path / "time-real", "production", initialize=True)
    client, app = connect(root)
    person = post(client, "/api/people/records", {"key": key(), "code": "EMP-TIME-01",
        "name": "虚构人事员工", "role": "虚构岗位", "start": "2026-09-01",
        "probation_end": "2026-10-01", "synthetic": False})
    person = material_plan(client, person)
    person = tasks(client, person)
    person = post(client, "/api/people/records/" + person["id"] + "/activate", completion(person))
    body = {"key": key(), "code": "TIME-01", "employee_id": person["id"],
            "category": "leave", "starts_on": "2026-09-12", "ends_on": "2026-09-13",
            "quantity": "1", "unit": "days", "request_reference": "虚构本人申请",
            "note": "虚构人事登记", "synthetic": False}
    row = post(client, BASE, body)
    post(client, BASE, {**body, "key": key(), "synthetic": True}, 422)
    assert row["data"]["status"] == "requested"
    assert app.state.domains["people_admin"].time_requests.get(row["id"]) == row
