"""Employee archive (员工档案): field grants, encryption, movement-only fields, contacts, Excel import/export."""
import io
import json
import uuid
from urllib.parse import quote

import pytest
from openpyxl import Workbook, load_workbook

from tests.test_hr_access import command, office, role  # noqa: F401  (fixture reuse)

BASE = "/api/erp/office/hr/archives"


def create_employee(client, code, name):
    response = client.post("/api/erp/office/people/employees", json=command(
        {"code": code, "name": name, "role": "测试岗位", "start": "2024-03-01", "probation_end": "2024-09-01"}, reason="测试入职"))
    assert response.status_code == 200, response.text


def set_department(client, code, department):
    store = client.app.state.office_people.store
    with store.connect() as db:
        for raw in db.execute("SELECT id, data FROM records WHERE kind='employee'").fetchall():
            data = json.loads(raw[1]) if isinstance(raw[1], str) else raw[1]
            if data.get("code") == code:
                data["department"] = department
                db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False), raw[0]))


@pytest.fixture
def staffed(office):  # noqa: F811
    create_employee(office["admin"], "TEST-E001", "测试张研发")
    create_employee(office["admin"], "TEST-E002", "测试李销售")
    set_department(office["admin"], "TEST-E001", "研发中心")
    set_department(office["admin"], "TEST-E002", "华东销售部")
    ids = {item["values"]["employeeNo"]: item["id"] for item in office["admin"].get(BASE).json()["items"]}
    return office, ids


def section(view, key):
    return next(s for s in view["sections"] if s["key"] == key)


def save(client, employee, values, version=0, key="main", sec="BASE", reason="补充档案资料"):
    return client.post(f"{BASE}/{employee}/{sec}/{key}", json=command({"values": values}, version=version, reason=reason))


def test_admin_fills_the_archive_and_sensitive_values_are_encrypted_at_rest(staffed):
    office, ids = staffed
    view = office["admin"].get(f"{BASE}/{ids['TEST-E001']}").json()
    base = section(view, "BASE")
    assert len(base["fields"]) == 95 and base["entries"][0]["values"]["name"] == "测试张研发"
    assert base["entries"][0]["values"]["department"] == "研发中心"
    saved = save(office["admin"], ids["TEST-E001"], {"idNumber": "110101199003071234", "ethnicity": "汉族", "nativePlace": "北京"})
    assert saved.status_code == 200, saved.text
    values = section(saved.json(), "BASE")["entries"][0]["values"]
    assert values["idNumber"] == "110101199003071234" and values["age"] == "36"  # 2026-09-14 test clock
    assert values["companyServiceYears"] == "2.5"
    store = office["admin"].app.state.office_people.store
    with store.connect() as db:
        raw = db.execute("SELECT data FROM records WHERE kind='erp_hr_archive'").fetchone()[0]
    text = raw if isinstance(raw, str) else json.dumps(raw)
    assert "110101199003071234" not in text and '"nativePlace": "北京"' in text.replace('":"', '": "')
    assert json.loads(text)["sealed"].startswith("v1:")


def test_master_movement_dictionary_and_version_rules(staffed):
    office, ids = staffed
    admin, emp = office["admin"], ids["TEST-E001"]
    refused = save(admin, emp, {"name": "改名"})
    assert refused.status_code == 409 and "入职或异动" in refused.json()["detail"]
    first = save(admin, emp, {"residentCity": "上海"})
    assert first.status_code == 200
    again = save(admin, emp, {"residentCity": "杭州"}, version=1)
    assert again.status_code == 409 and "异动管理" in again.json()["detail"]
    bad = save(admin, emp, {"ethnicity": "火星族"}, version=1)
    assert bad.status_code == 409 and "字典" in bad.json()["detail"]
    stale = save(admin, emp, {"nativePlace": "天津"}, version=0)
    assert stale.status_code == 409 and "刷新" in stale.json()["detail"]
    assert save(admin, emp, {"age": "99"}, version=1).status_code == 409


def test_field_grants_scope_and_masking(staffed):
    office, ids = staffed
    save(office["admin"], ids["TEST-E001"], {"idNumber": "110101199003071234", "nativePlace": "北京"})
    office["admin"].post("/api/erp/office/access/roles", json=command(role("rd-read", [office["reader"].actor], [
        {"resource": "ARCHIVE", "actions": ["MENU", "READ", "EXPORT"], "scope": {"type": "DEPARTMENT", "values": ["研发中心"]},
         "fields": {"employeeNo": "READ", "name": "READ", "profile.idNumber": "MASKED"}}])))
    listing = office["reader"].get(BASE).json()["items"]
    assert [x["values"] for x in listing] == [{"employeeNo": "TEST-E001", "name": "测试张研发"}]
    view = office["reader"].get(f"{BASE}/{ids['TEST-E001']}").json()
    base = section(view, "BASE")
    assert {f["key"] for f in base["fields"]} == {"employeeNo", "name", "idNumber"}
    assert base["entries"][0]["values"]["idNumber"] == "110************234"
    assert not base["writable"]
    assert office["reader"].get(f"{BASE}/{ids['TEST-E002']}").status_code == 409
    assert save(office["reader"], ids["TEST-E001"], {"nativePlace": "天津"}, version=1).status_code in {403, 409}
    exported = load_workbook(io.BytesIO(office["reader"].get(f"{BASE}/export.xlsx").content))
    rows = list(exported.active.iter_rows(values_only=True))
    assert rows[0] == ("员工编号", "身份证号码", "姓名") or set(rows[0]) == {"员工编号", "身份证号码", "姓名"}
    assert len(rows) == 2 and "110************234" in rows[1]


def test_existing_people_posts_cover_the_archive_and_private_post_unlocks_sensitive_fields(staffed):
    office, ids = staffed
    save(office["admin"], ids["TEST-E001"], {"idNumber": "110101199003071234", "nativePlace": "北京"})
    operator = office["operator"]
    assert operator.post("/api/erp/office/people/directory/self", json=command({}, reason="登记账号")).status_code == 200

    def assign(domain):
        r = office["admin"].post("/api/erp/office/people/assignments", json=command(
            {"actor": operator.actor, "domain": domain, "level": "operator", "active": True}, reason="分配岗位"))
        assert r.status_code == 200, r.text
    assert operator.get(BASE).status_code == 409
    assign("people")
    base = section(operator.get(f"{BASE}/{ids['TEST-E001']}").json(), "BASE")
    keys = {f["key"] for f in base["fields"]}
    assert "nativePlace" in keys and "idNumber" not in keys and "currentSalary" not in keys
    assert save(operator, ids["TEST-E001"], {"nativePlace": "天津"}, version=1).status_code == 200
    assign("people_private")
    base = section(operator.get(f"{BASE}/{ids['TEST-E001']}").json(), "BASE")
    assert base["entries"][0]["values"]["idNumber"] == "110101199003071234"


def test_contacts_add_update_void(staffed):
    office, ids = staffed
    admin, emp = office["admin"], ids["TEST-E001"]
    key = str(uuid.uuid4())
    added = save(admin, emp, {"contactName": "王母", "relationship": "母亲", "contactPhone": "13800000000"}, key=key, sec="CONTACTS")
    assert added.status_code == 200, added.text
    entry = section(added.json(), "CONTACTS")["entries"][0]
    assert entry["values"]["contactPhone"] == "13800000000" and entry["values"]["employeeNo"] == "TEST-E001"
    assert save(admin, emp, {"relationship": "父亲"}, version=1, key=key, sec="CONTACTS").status_code == 200
    voided = admin.post(f"{BASE}/{emp}/CONTACTS/{key}/void", json=command({}, version=2, reason="联系人变更"))
    assert voided.status_code == 200 and section(voided.json(), "CONTACTS")["entries"][0]["voided"]["reason"] == "联系人变更"
    assert save(admin, emp, {"relationship": "兄弟"}, version=3, key=key, sec="CONTACTS").status_code == 409
    assert save(admin, emp, {"relationship": "x"}, key="not-a-uuid", sec="CONTACTS").status_code == 409


def workbook(rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


def upload(client, raw, mode, reason="导入历史档案"):
    return client.post(f"{BASE}/import?mode={mode}", content=raw, headers={
        "content-type": "application/octet-stream", "x-command-key": "k-" + uuid.uuid4().hex, "x-change-reason": quote(reason)})


def test_import_checks_every_row_then_applies_in_one_transaction(staffed):
    office, ids = staffed
    admin = office["admin"]
    template = load_workbook(io.BytesIO(admin.get(f"{BASE}/template.xlsx").content))
    header = [c.value for c in next(template.active.iter_rows(max_row=1))]
    assert header[0] == "员工编号" and "姓名" not in header and "民族" in header
    bad = workbook([["员工编号", "民族", "籍贯"], ["TEST-E001", "汉族", "北京"], ["TEST-E999", "汉族", ""], ["TEST-E002", "火星族", "上海"]])
    report = upload(admin, bad, "check").json()
    assert report["errors"] == 2 and report["total"] == 3
    assert [r["error"] != "" for r in report["rows"]] == [False, True, True]
    refused = upload(admin, bad, "apply")
    assert refused.status_code == 409
    assert section(admin.get(f"{BASE}/{ids['TEST-E001']}").json(), "BASE")["entries"][0]["values"]["nativePlace"] == ""
    good = workbook([["员工编号", "民族", "籍贯"], ["TEST-E001", "汉族", "北京"], ["TEST-E002", "回族", "-北京"]])
    applied = upload(admin, good, "apply")
    assert applied.status_code == 200, applied.text
    assert applied.json()["applied"] is True and applied.json()["employees"] == 2
    values = section(admin.get(f"{BASE}/{ids['TEST-E002']}").json(), "BASE")["entries"][0]["values"]
    assert values["ethnicity"] == "回族" and values["nativePlace"] == "-北京"
    sheet = load_workbook(io.BytesIO(admin.get(f"{BASE}/{ids['TEST-E002']}/export.xlsx").content)).active
    native = next(r for r in sheet.iter_rows(values_only=True) if r[1] == "籍贯")
    assert native[2] == "'-北京"  # formula injection guard
    assert upload(office["reader"], good, "check").status_code in {403, 409}
    assert upload(admin, b"not excel", "check").status_code == 409
