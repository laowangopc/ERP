"""奖惩管理、违纪单 and 项目派驻 (project scope)."""
import io
import uuid
from urllib.parse import quote

from openpyxl import load_workbook

from tests.test_hr_access import command, office, role  # noqa: F401  (fixture reuse)
from tests.test_hr_archive import staffed  # noqa: F401

HR = "/api/erp/office/hr"


def grant(office, code, user, resource, actions, scope="ALL", values=(), fields=None):  # noqa: F811
    response = office["admin"].post("/api/erp/office/access/roles", json=command(role(code, [office[user].actor], [
        {"resource": resource, "actions": actions, "scope": {"type": scope, "values": list(values)}, "fields": fields or {"*": "WRITE"}}])))
    assert response.status_code == 200, response.text


def reward(client, employee, version=0, **fields):
    body = {"rewardType": "通报表扬", "title": "季度之星", "awardedOn": "2026-09-01", **fields}
    if employee:
        body["employee_id"] = employee
    return client.post(f"{HR}/rewards", json=command(body, version=version, reason="登记奖励"))


def test_rewards_follow_dictionary_scope_and_field_modes(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    assert reward(admin, ids["TEST-E001"], rewardType="火箭奖").status_code == 409
    assert reward(admin, ids["TEST-E001"], amount="1.234").status_code == 409
    created = reward(admin, ids["TEST-E001"], amount="2000", documentNo="HR-2026-01").json()
    reward(admin, ids["TEST-E002"], title="项目奖", rewardType="项目奖励")
    listing = admin.get(f"{HR}/rewards").json()
    assert {r["values"]["title"] for r in listing["rewards"]} == {"季度之星", "项目奖"}
    grant(office, "rd-reward", "reader", "REWARD", ["MENU", "READ"], "DEPARTMENT", ["研发中心"],
          {"*": "READ", "amount": "MASKED", "documentNo": "HIDDEN"})
    seen = office["reader"].get(f"{HR}/rewards").json()["rewards"]
    assert len(seen) == 1 and seen[0]["values"]["amount"] == "****" and "documentNo" not in seen[0]["values"]
    updated = admin.post(f"{HR}/rewards", json=command({"id": created["id"], "rewardType": "通报表扬", "title": "年度之星",
                                                        "awardedOn": "2026-09-01"}, version=1, reason="更正名称"))
    assert updated.status_code == 200 and updated.json()["version"] == 2
    voided = admin.post(f"{HR}/rewards/{created['id']}/void", json=command({}, version=2, reason="重复登记"))
    assert voided.status_code == 200
    assert [r["values"]["title"] for r in admin.get(f"{HR}/rewards").json()["rewards"]] == ["项目奖"]
    sheet = load_workbook(io.BytesIO(admin.get(f"{HR}/rewards/export.xlsx").content))
    assert sheet.sheetnames == ["奖励记录", "惩处记录"] and list(sheet["奖励记录"].iter_rows(values_only=True))[1][4] == "项目奖"


def violation(client, employee, **fields):
    body = {"employee_id": employee, "title": "多次迟到", "facts": "9 月累计迟到 5 次", "occurredOn": "2026-09-10", **fields}
    return client.post(f"{HR}/violations", json=command(body, reason="登记违纪"))


def act(client, vid, action, version, **fields):
    return client.post(f"{HR}/violations/{vid}/{action}", json=command(fields, version=version, reason="办理" + action))


def item(client, vid):
    return next(v for v in client.get(f"{HR}/violations").json()["items"] if v["id"] == vid)


def test_violation_workflow_review_separation_and_delivery_receipts(staffed):  # noqa: F811
    office, ids = staffed
    admin, reviewer = office["admin"], office["reviewer"]
    assert violation(admin, ids["TEST-E001"], occurredOn="2099-01-01").status_code == 409
    assert violation(admin, ids["TEST-E001"], grade="D").status_code == 409
    vid = violation(admin, ids["TEST-E001"]).json()["id"]
    incomplete = act(admin, vid, "submit", 1)
    assert incomplete.status_code == 409 and "惩处类型" in incomplete.json()["detail"]
    complete = admin.post(f"{HR}/violations", json=command({"id": vid, "title": "多次迟到", "facts": "9 月累计迟到 5 次", "occurredOn": "2026-09-10",
                                                            "typeCode": "批评教育", "grade": "C", "ruleReferences": "考勤制度第 5 条",
                                                            "decisionReason": "按制度批评教育"}, version=1, reason="补充依据"))
    assert complete.status_code == 200
    assert act(admin, vid, "submit", 2).status_code == 200
    own = act(admin, vid, "approve", 3, comment="同意")
    assert own.status_code == 409 and "不能审核" in own.json()["detail"]
    assert act(reviewer, vid, "approve", 3, comment="同意").status_code in {403, 409}  # no VIOLATION grant yet
    grant(office, "conduct-review", "reviewer", "VIOLATION", ["MENU", "READ", "REVIEW", "DOWNLOAD"])
    assert item(reviewer, vid)["can_review"] is True
    assert act(reviewer, vid, "return", 3, comment="请补充证据").status_code == 200
    assert item(admin, vid)["status_label"] == "已退回"
    assert act(admin, vid, "submit", 4).status_code == 200
    assert act(reviewer, vid, "approve", 5, comment="事实清楚，同意").status_code == 200
    confirmed = item(admin, vid)
    assert confirmed["status"] == "CONFIRMED" and [r["action"] for r in confirmed["reviews"]] == ["RETURN", "APPROVE"]
    assert act(admin, vid, "void", 6).status_code == 409
    # Punishments roll-up under 奖惩管理.
    punishments = admin.get(f"{HR}/rewards").json()["punishments"]
    assert [(p["type"], p["grade"], p["delivered"]) for p in punishments] == [("批评教育", "C", False)]
    # Delivery: 签收 needs an uploaded receipt.
    no_receipt = act(admin, vid, "deliver", 6, method="当面送达", delivered_on="2026-09-12", result="RECEIVED", notes="本人签收", original_ids=[])
    assert no_receipt.status_code == 409 and "回执" in no_receipt.json()["detail"]
    upload = admin.post(f"{HR}/violations/{vid}/originals", content="签收回执：已收到违纪处理通知。".encode(), headers={
        "content-type": "application/octet-stream", "x-command-key": "k-" + uuid.uuid4().hex, "x-record-version": "6",
        "x-file-name": quote("签收回执.txt"), "x-change-reason": quote("上传签收回执")})
    assert upload.status_code == 200, upload.text
    original = upload.json()["originals"][0]
    future = act(admin, vid, "deliver", 7, method="当面送达", delivered_on="2099-01-01", result="RECEIVED", notes="x", original_ids=[original["id"]])
    assert future.status_code == 409
    done = act(admin, vid, "deliver", 7, method="当面送达", delivered_on="2026-09-12", result="RECEIVED", notes="本人签收", original_ids=[original["id"]])
    assert done.status_code == 200
    assert item(admin, vid)["deliveries"][0]["result_label"] == "已签收"
    assert admin.get(f"{HR}/rewards").json()["punishments"][0]["delivered"] is True
    file = reviewer.get(f"{HR}/violations/{vid}/originals/{original['id']}")
    assert file.status_code == 200 and "签收回执" in file.content.decode()


def test_drafts_can_be_voided_and_scope_limits_violations(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    draft = violation(admin, ids["TEST-E002"]).json()
    assert act(admin, draft["id"], "void", 1).status_code == 200
    assert item(admin, draft["id"])["status_label"] == "已作废"
    violation(admin, ids["TEST-E001"])
    grant(office, "rd-violations", "reader", "VIOLATION", ["MENU", "READ"], "DEPARTMENT", ["研发中心"])
    seen = office["reader"].get(f"{HR}/violations").json()["items"]
    assert [v["employee"]["code"] for v in seen] == ["TEST-E001"] and seen[0]["can_edit"] is False


def test_project_history_feeds_the_project_scope(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    key = str(uuid.uuid4())
    saved = admin.post(f"{HR}/ledgers/assignments/PROJECT_HISTORY/{ids['TEST-E002']}/{key}",
                       json=command({"values": {"projectName": "门户二期", "projectPeriod": "2026-03 至今", "workLocation": "杭州"}}, reason="登记派驻"))
    assert saved.status_code == 200, saved.text
    grant(office, "portal-archive", "reader", "ARCHIVE", ["MENU", "READ"], "PROJECT", ["门户二期"], {"employeeNo": "READ", "name": "READ"})
    names = [x["values"]["name"] for x in office["reader"].get(f"{HR}/archives").json()["items"]]
    assert names == ["测试李销售"]
    admin.post(f"{HR}/ledgers/assignments/PROJECT_HISTORY/{ids['TEST-E002']}/{key}/void", json=command({}, version=1, reason="派驻结束录错"))
    assert office["reader"].get(f"{HR}/archives").json()["items"] == []


def test_reward_updates_keep_fields_the_editor_cannot_write(staffed):  # noqa: F811
    office, ids = staffed
    created = reward(office["admin"], ids["TEST-E001"], amount="800", documentNo="HR-9").json()
    grant(office, "reward-clerk", "operator", "REWARD", ["MENU", "READ", "CREATE", "UPDATE"], "ALL", (),
          {"*": "WRITE", "amount": "MASKED", "documentNo": "HIDDEN"})
    clerk = office["operator"]
    row = clerk.get(f"{HR}/rewards").json()["rewards"][0]
    assert row["values"]["amount"] == "****" and "amount" not in row["editable"] and "title" in row["editable"]
    edited = clerk.post(f"{HR}/rewards", json=command({"id": created["id"], **row["values"], "title": "年度之星"}, version=1, reason="更正名称"))
    assert edited.status_code == 200, edited.text
    stored = office["admin"].get(f"{HR}/rewards").json()["rewards"][0]["values"]
    assert (stored["title"], stored["amount"], stored["documentNo"]) == ("年度之星", "800.00", "HR-9")
    refused = reward(clerk, ids["TEST-E002"], amount="100")
    assert refused.status_code == 409 and "部分字段" in refused.json()["detail"]
