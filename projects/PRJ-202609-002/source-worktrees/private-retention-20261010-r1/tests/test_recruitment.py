"""H-11 candidate decisions, reminders, atomic onboarding and recovery."""

from datetime import date

from fastapi.testclient import TestClient

from app import create_app
from core.store import Store
from tests.test_flows import cmd, key, post


BASE = "/api/people/recruitment"


def candidate(client, **changes):
    body = {"key": key(), "code": "TEST-C-" + key()[:8], "name": "测试候选人甲",
            "role": "测试运营岗位", "applied_on": "2026-09-01", "review_due": "2026-09-12",
            "source_reference": "测试推荐记录 REF-01", "synthetic": True}
    return post(client, BASE, {**body, **changes})


def scheduled(client, row):
    return post(client, BASE + "/" + row["id"] + "/interview",
                cmd(row, interview_on="2026-09-10", note="测试人员已核对面试安排"))


def passed(client, row):
    return post(client, BASE + "/" + row["id"] + "/interview-result",
                cmd(row, result="passed", decided_on="2026-09-10",
                    offer_due="2026-09-14", note="测试面试记录已人工确认"))


def accepted(client, row):
    return post(client, BASE + "/" + row["id"] + "/offer-result",
                cmd(row, result="accepted", decided_on="2026-09-11", note="测试人员已核对录用答复",
                    approval_reference="测试录用批准 APPROVAL-01",
                    acceptance_reference="测试候选人接受记录 ACCEPT-01", handoff_due="2026-09-15"))


def test_recruitment_to_onboarding_is_atomic_and_survives_restart(client, setup, tmp_path):
    row = candidate(client)
    assert row["data"]["status"] == "applied"
    assert client.get(BASE + "/" + row["id"]).json() == row
    assert client.get("/api/people/records").json() == []
    assert any(item["kind"] == "recruitment" and item["id"] == row["id"]
               for item in client.get("/api/people/checks").json())
    notices = post(client, "/api/reminders/people/refresh?source=recruitment", {})
    review = next(n for n in notices if n["data"]["source_type"] == "recruitment"
                  and n["data"]["step"] == "review")
    post(client, "/api/reminders/people/" + review["id"] + "/action?source=employee",
         cmd(review, action="read"), 404)
    read = post(client, "/api/reminders/people/" + review["id"] + "/action?source=recruitment",
                cmd(review, action="read"))
    assert read["data"]["status"] == "open" and not read["data"]["unread"]

    row = scheduled(client, row)
    row = passed(client, row)
    row = accepted(client, row)
    before = client.get("/api/people/records").json()
    assert before == []
    assert row["data"]["status"] == "accepted"
    assert "ACCEPT-01" in str(row["data"]["history"])
    post(client, "/api/people/records/" + row["id"] + "/activate",
         cmd(row, confirmed=True, note="测试错误交叉访问"), 404)

    payload = cmd(row, employee_code="TEST-P-001", start="2026-09-15",
                  probation_end="2026-10-15", note="测试已核对入职交接", confirmed=True)
    row = post(client, BASE + "/" + row["id"] + "/handoff", payload)
    assert post(client, BASE + "/" + row["id"] + "/handoff", payload) == row
    post(client, BASE + "/" + row["id"] + "/handoff",
         {**payload, "employee_code": "TEST-P-OTHER"}, 409)
    assert row["data"]["status"] == "handed_off"
    staff = client.get("/api/people/records").json()
    assert len(staff) == 1 and staff[0]["id"] == row["data"]["employee_id"]
    assert staff[0]["data"]["status"] == "onboarding"
    assert staff[0]["data"]["recruitment_candidate_id"] == row["id"]
    assert not any(item.get("id") == row["id"] for item in client.get("/api/people/checks").json())
    notices = post(client, "/api/reminders/people/refresh?source=recruitment", {})
    assert all(n["data"]["status"] == "closed" for n in notices)

    service = setup[1].state.domains["people_admin"]
    bundle = service.people.export()
    recovered = Store(tmp_path / "recovered", "people")
    recovered.restore_empty(bundle)
    assert recovered.export() == bundle
    assert recovered.get(row["id"]) == row
    assert recovered.get(staff[0]["id"]) == staff[0]
    restarted = create_app(setup[2], password="unused-existing-identity", today=lambda: date(2026, 9, 14))
    assert restarted.state.domains["people_admin"].recruitment.get(row["id"]) == row


def test_recruitment_bad_order_and_stale_approval_do_not_create_staff(client):
    row = candidate(client)
    post(client, BASE + "/" + row["id"] + "/handoff",
         cmd(row, employee_code="TEST-P-101", start="2026-09-15", probation_end="2026-10-15",
             note="错误的提前交接", confirmed=True), 409)
    post(client, BASE + "/" + row["id"] + "/interview-result",
         cmd(row, result="passed", decided_on="2026-09-10", offer_due="2026-09-14",
             note="尚未安排面试"), 409)
    old = row
    row = scheduled(client, row)
    post(client, BASE + "/" + row["id"] + "/interview-result",
         cmd(old, result="passed", decided_on="2026-09-10", offer_due="2026-09-14",
             note="使用过期记录"), 409)
    row = passed(client, row)
    post(client, BASE + "/" + row["id"] + "/offer-result",
         cmd(row, result="accepted", decided_on="2026-09-11", note="缺接受依据",
             approval_reference="测试批准依据", acceptance_reference="", handoff_due="2026-09-15"), 422)
    row = accepted(client, row)
    existing = post(client, "/api/people/records", {"key": key(), "code": "TEST-P-101",
        "name": "测试已有员工", "role": "测试岗位", "start": "2026-09-01",
        "probation_end": "2026-10-01", "synthetic": True})
    post(client, BASE + "/" + row["id"] + "/handoff",
         cmd(row, employee_code="TEST-P-101", start="2026-09-15", probation_end="2026-10-15",
             note="编号重复", confirmed=True), 409)
    assert client.get(BASE + "/" + row["id"]).json() == row
    assert client.get("/api/people/records").json() == [existing]


def test_candidate_code_conflict_and_date_guards(client):
    row = candidate(client, code="TEST-C-SAME")
    assert candidate(client, code="TEST-C-SAME") == row
    post(client, BASE, {"key": key(), "code": "TEST-C-SAME", "name": "测试另一候选人",
        "role": "测试行政岗位", "applied_on": "2026-09-01", "review_due": "2026-09-12",
        "source_reference": "测试另一来源", "synthetic": True}, 409)
    post(client, BASE + "/" + row["id"] + "/interview",
         cmd(row, interview_on="2026-08-31", note="早于申请日期"), 409)
    row = scheduled(client, row)
    post(client, BASE + "/" + row["id"] + "/interview-result",
         cmd(row, result="passed", decided_on="2026-09-28", offer_due="2026-09-29",
             note="不能预先登记未来的结果"), 409)
    row = passed(client, row)
    post(client, BASE + "/" + row["id"] + "/offer-result",
         cmd(row, result="accepted", decided_on="2026-09-28", note="未来结果",
             approval_reference="测试批准依据", acceptance_reference="测试接受依据",
             handoff_due="2026-09-29"), 409)
    row = accepted(client, row)
    post(client, BASE + "/" + row["id"] + "/handoff",
         cmd(row, employee_code="TEST-P-NEW", start="2026-09-10",
             probation_end="2026-10-10", note="入职早于接受录用", confirmed=True), 409)
    assert client.get(BASE + "/" + row["id"]).json() == row
    assert client.get("/api/people/records").json() == []


def test_decline_close_cross_kind_auth_and_csrf(client, setup):
    row = candidate(client)
    wrong_kind = post(client, "/api/people/records", {"key": key(), "code": "TEST-P-900",
        "name": "测试已有员工", "role": "测试岗位", "start": "2026-09-01",
        "probation_end": "2026-10-01", "synthetic": True})
    assert client.get(BASE + "/" + wrong_kind["id"]).status_code == 404
    post(client, BASE + "/" + wrong_kind["id"] + "/interview",
         cmd(wrong_kind, interview_on="2026-09-10", note="错误的对象"), 404)
    row = scheduled(client, row)
    row = passed(client, row)
    row = post(client, BASE + "/" + row["id"] + "/offer-result",
               cmd(row, result="declined", decided_on="2026-09-11", note="测试候选人未接受录用"))
    assert row["data"]["status"] == "closed"
    post(client, BASE + "/" + row["id"] + "/handoff",
         cmd(row, employee_code="TEST-P-999", start="2026-09-15", probation_end="2026-10-15",
             note="不能把未接受者交接入职", confirmed=True), 409)
    other = candidate(client)
    other = post(client, BASE + "/" + other["id"] + "/close",
                 cmd(other, reason="测试本人决定结束招聘", confirmed=True))
    assert other["data"]["status"] == "closed"
    outsider = TestClient(setup[1], base_url="http://127.0.0.1")
    assert outsider.get(BASE).status_code == 401
    post(outsider, BASE, {"key": key(), "code": "TEST-C-OUT", "name": "测试访客",
        "role": "测试岗位", "applied_on": "2026-09-01", "review_due": "2026-09-12",
        "source_reference": "", "synthetic": True}, 401)
    client.headers.pop("x-csrf-token")
    post(client, BASE + "/" + other["id"] + "/close",
         cmd(other, reason="缺少页面校验", confirmed=True), 403)


def test_production_candidate_handoff_uses_real_employee_boundary(tmp_path):
    from core.mode import data_root
    from tests.test_real_mode import connect
    root = data_root(tmp_path / "recruitment-real", "production", initialize=True)
    client, app = connect(root)
    row = post(client, BASE, {"key": key(), "code": "CAND-001", "name": "虚构生产候选人",
        "role": "虚构岗位", "applied_on": "2026-09-01", "review_due": "2026-09-12",
        "source_reference": "虚构来源", "synthetic": False})
    row = scheduled(client, row)
    row = passed(client, row)
    row = accepted(client, row)
    row = post(client, BASE + "/" + row["id"] + "/handoff",
        cmd(row, employee_code="EMP-001", start="2026-09-15", probation_end="2026-10-15",
            note="虚构入职交接", confirmed=True))
    staff = client.get("/api/people/records").json()
    assert len(staff) == 1 and staff[0]["data"]["code"] == "EMP-001"
    assert staff[0]["data"]["recruitment_candidate_id"] == row["id"]
    assert app.state.domains["people_admin"].recruitment.get(row["id"]) == row
