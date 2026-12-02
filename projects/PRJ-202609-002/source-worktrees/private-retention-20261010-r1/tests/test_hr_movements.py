"""异动管理: archive-writing movements, scheduling, blocking, permissions and the unified timeline."""
import io
from datetime import date

from openpyxl import load_workbook

from tests.test_hr_access import command, office, role  # noqa: F401  (fixture reuse)
from tests.test_hr_archive import BASE as ARCHIVE, save, section, staffed  # noqa: F401

MOVEMENTS = "/api/erp/office/hr/movements"


def register(client, employee, kind, values, effective_on="2026-09-14", details=None, reason="按审批登记异动"):
    return client.post(MOVEMENTS, json=command({"type": kind, "employee_id": employee, "effective_on": effective_on,
                                                 "values": values, "details": details or {}}, reason=reason))


def archive_values(client, employee):
    return section(client.get(f"{ARCHIVE}/{employee}").json(), "BASE")["entries"][0]["values"]


def items(client, **params):
    return client.get(MOVEMENTS, params=params).json()["items"]


def test_immediate_location_change_writes_the_archive_and_keeps_before_values(staffed):  # noqa: F811
    office, ids = staffed
    admin, emp = office["admin"], ids["TEST-E001"]
    save(admin, emp, {"currentSocialInsuranceCity": "北京", "residentCity": "北京"})
    refused = register(admin, emp, "LOCATION_CHANGE", {"residentCity": "上海"})
    assert refused.status_code == 409 and "变更类型" in refused.json()["detail"]
    done = register(admin, emp, "LOCATION_CHANGE", {"currentSocialInsuranceCity": "上海", "residentCity": "上海"},
                    details={"changeType": "派驻", "changeReason": "项目派驻"})
    assert done.status_code == 200 and done.json()["status"] == "EFFECTIVE", done.text
    values = archive_values(admin, emp)
    assert values["currentSocialInsuranceCity"] == "上海" and values["previousSocialInsuranceCity"] == "北京" and values["residentCity"] == "上海"
    row = items(admin)[0]
    assert row["type_label"] == "地点变更" and row["status_label"] == "已生效" and row["details"]["changeType"] == "派驻"
    assert {c["label"]: (c["before"], c["after"]) for c in row["changes"]}["常驻地"] == ("北京", "上海")
    # Direct archive edits of these fields stay refused; another movement is the way.
    assert save(admin, emp, {"residentCity": "杭州"}, version=2).status_code == 409
    nothing = register(admin, emp, "LOCATION_CORRECTION", {"residentCity": "上海"})
    assert nothing.status_code == 409 and "没有需要变更" in nothing.json()["detail"]


def test_future_movement_waits_then_the_background_scan_applies_it(staffed):  # noqa: F811
    office, ids = staffed
    admin, emp = office["admin"], ids["TEST-E002"]
    pending = register(admin, emp, "ORG_ADJUST", {"secondLevelDepartment": "华东二组"}, effective_on="2026-10-01")
    assert pending.json()["status"] == "PENDING"
    row = items(admin, status="PENDING")[0]
    assert row["can_effect"] is False and row["can_cancel"] is True
    early = admin.post(f"{MOVEMENTS}/{row['id']}/effect", json=command({}, version=row["version"], reason="提前生效"))
    assert early.status_code == 409 and "未到生效日期" in early.json()["detail"]
    overlap = register(admin, emp, "RECORD_CORRECT", {"secondLevelDepartment": "华东三组"})
    assert overlap.status_code == 409 and "待生效" in overlap.json()["detail"]
    assert archive_values(admin, emp)["secondLevelDepartment"] == ""
    app = admin.app
    app.state.office_hr_movements.today = lambda: date(2026, 10, 1)
    assert app.state.office_hr_movements.advance() == 1
    assert archive_values(admin, emp)["secondLevelDepartment"] == "华东二组"
    assert items(admin)[0]["status_label"] == "已生效"


def test_stale_before_values_block_instead_of_overwriting_and_can_be_withdrawn(staffed):  # noqa: F811
    office, ids = staffed
    admin, emp = office["admin"], ids["TEST-E001"]
    register(admin, emp, "PROMOTION", {"personnelLevel": "P5"}, effective_on="2026-12-01")
    save(admin, emp, {"personnelLevel": "P4"})  # first value entered on the archive meanwhile
    movements = admin.app.state.office_hr_movements
    movements.today = lambda: date(2026, 12, 1)
    movements.advance()
    row = items(admin)[0]
    assert row["status_label"] == "待核对" and "人员级别" in row["note"]
    assert archive_values(admin, emp)["personnelLevel"] == "P4"
    retry = admin.post(f"{MOVEMENTS}/{row['id']}/effect", json=command({}, version=row["version"], reason="再次生效"))
    assert retry.status_code == 409
    cancelled = admin.post(f"{MOVEMENTS}/{row['id']}/cancel", json=command({}, version=row["version"], reason="级别已按新审批调整"))
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"
    again = admin.post(f"{MOVEMENTS}/{row['id']}/cancel", json=command({}, version=row["version"] + 1, reason="重复"))
    assert again.status_code == 409


def test_movement_permissions_follow_grants_and_existing_people_posts(staffed):  # noqa: F811
    office, ids = staffed
    register(office["admin"], ids["TEST-E001"], "RECORD_CORRECT", {"leaveReason": "个人发展"})
    register(office["admin"], ids["TEST-E002"], "RECORD_CORRECT", {"leaveReason": "合同到期"})
    assert office["reader"].get(MOVEMENTS).status_code == 409
    office["admin"].post("/api/erp/office/access/roles", json=command(role("rd-moves", [office["reader"].actor], [
        {"resource": "MOVEMENT", "actions": ["MENU", "READ"], "scope": {"type": "DEPARTMENT", "values": ["研发中心"]}, "fields": {"*": "READ"}}])))
    visible = items(office["reader"])
    assert [x["employee"]["code"] for x in visible] == ["TEST-E001"]
    assert visible[0]["can_cancel"] is False
    operator = office["operator"]
    operator.post("/api/erp/office/people/directory/self", json=command({}, reason="登记账号"))
    office["admin"].post("/api/erp/office/people/assignments", json=command(
        {"actor": operator.actor, "domain": "people", "level": "operator", "active": True}, reason="分配岗位"))
    assert register(operator, ids["TEST-E002"], "PROMOTION", {"personnelLevel": "P3"}).status_code == 200
    assert register(office["reader"], ids["TEST-E001"], "PROMOTION", {"personnelLevel": "P3"}).status_code in {403, 409}


def test_type_fields_are_enforced_and_export_lists_both_sources(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    wrong = register(admin, ids["TEST-E001"], "PROMOTION", {"residentCity": "上海"})
    assert wrong.status_code == 409 and "不包含" in wrong.json()["detail"]
    assert register(admin, ids["TEST-E001"], "NOPE", {}).status_code == 409
    register(admin, ids["TEST-E001"], "PROMOTION", {"personnelLevel": "P6"})
    sheet = load_workbook(io.BytesIO(admin.get(f"{MOVEMENTS}/export.xlsx").content)).active
    rows = list(sheet.iter_rows(values_only=True))
    assert rows[0][3] == "异动类型" and rows[1][3] == "晋升" and "人员级别：（空） → P6" in rows[1][4]


def test_employment_flow_events_are_listed_read_only():
    from core.hr_movements import OfficeHrMovements
    row = {"id": "e1", "data": {"code": "TEST-E001", "name": "测试", "department": "研发中心", "employment_history": [
        {"id": "a1", "kind": "assignment", "status": "scheduled", "effective_on": "2026-10-01",
         "before": {"role": "工程师", "department": "研发中心", "location": "北京"}, "after": {"role": "高级工程师", "department": "研发中心", "location": "北京"},
         "actor": {"display_name": "李人事"}, "note": "年度调整", "at": "2026-09-10"},
        {"id": "p1", "kind": "probation.confirm", "status": "applied", "effective_on": "2026-06-01", "before": {}, "after": {}}],
        "office_employment_history": [{"id": "o1", "at": "2024-03-01T01:00:00", "action": "activate", "actor": {"display_name": "王"}, "changes": {"status": {"before": "onboarding", "after": "active"}}}]}}
    movements = OfficeHrMovements.__new__(OfficeHrMovements)
    result = movements.employment_items(row)
    assert [(x["type_label"], x["status_label"]) for x in result] == [("任职变更", "待生效"), ("转正", "已生效"), ("入职", "已办理")]
    assert result[0]["changes"] == [{"field": "role", "label": "岗位", "before": "工程师", "after": "高级工程师"}]
    assert not any(x["can_effect"] or x["can_cancel"] for x in result)
