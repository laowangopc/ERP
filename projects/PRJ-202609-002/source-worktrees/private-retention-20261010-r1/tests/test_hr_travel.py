"""差旅差补: ledgers (不核发区域、特殊情况、特殊审批), allowance standards and the per-employee lookup."""
import io
import json
import uuid

from openpyxl import load_workbook

from tests.test_hr_access import command, office, role  # noqa: F401  (fixture reuse)
from tests.test_hr_archive import save as archive_save, staffed  # noqa: F401

LEDGER = "/api/erp/office/hr/ledgers/travel"
TRAVEL = "/api/erp/office/hr/travel"


def add_row(client, section, employee, values, key=None, version=0, reason="登记差旅差补"):
    key = key or str(uuid.uuid4())
    response = client.post(f"{LEDGER}/{section}/{employee}/{key}", json=command({"values": values}, version=version, reason=reason))
    return key, response


def standard(client, **fields):
    body = {"allowance_type": "ALLOWANCE", "region": "", "personnel_level": "", "unit": "DAY", "amount": "100",
            "effective_from": "2026-01-01", "effective_to": None, "enabled": True, "notes": "", **fields}
    version = body.pop("version", 0)
    return client.post(f"{TRAVEL}/standards", json=command(body, version=version, reason="制定差补标准"))


def test_ledger_rows_are_scoped_encrypted_and_voidable(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    key, saved = add_row(admin, "ALLOWANCE_APPROVALS", ids["TEST-E001"], {"residentCity": "上海", "householdRegistrationPlace": "江苏南通",
                                                                         "allowanceReason": "长期驻场", "approvalResult": "同意"})
    assert saved.status_code == 200, saved.text
    add_row(admin, "NO_ALLOWANCE", ids["TEST-E002"], {"nonPaymentArea": "杭州", "effectiveOn": "2026-09-01", "allowanceAdjustment": "-50/天"})
    listing = admin.get(LEDGER).json()
    assert {s["key"] for s in listing["sections"]} == {"NO_ALLOWANCE", "SPECIAL_TRAVEL", "ALLOWANCE_APPROVALS"}
    approval = next(i for i in listing["items"] if i["section"] == "ALLOWANCE_APPROVALS")
    assert approval["values"]["householdRegistrationPlace"] == "江苏南通" and approval["values"]["employeeNo"] == "TEST-E001"
    store = admin.app.state.office_people.store
    with store.connect() as db:
        texts = [r[0] if isinstance(r[0], str) else json.dumps(r[0], ensure_ascii=False)
                 for r in db.execute("SELECT data FROM records WHERE kind='erp_hr_archive'").fetchall()]
    assert not any("江苏南通" in t for t in texts) and any("长期驻场" in t for t in texts)
    # Reader with TRAVEL on 研发中心 sees only TEST-E001, and not the encrypted household field.
    admin.post("/api/erp/office/access/roles", json=command(role("rd-travel", [office["reader"].actor], [
        {"resource": "TRAVEL", "actions": ["MENU", "READ"], "scope": {"type": "DEPARTMENT", "values": ["研发中心"]},
         "fields": {"*": "READ", "business.ALLOWANCE_APPROVALS.householdRegistrationPlace": "HIDDEN"}}])))
    seen = office["reader"].get(LEDGER).json()["items"]
    assert [i["employee"]["code"] for i in seen] == ["TEST-E001"] and "householdRegistrationPlace" not in seen[0]["values"]
    # Master fields stay read-only; voiding keeps the row out of lists.
    _, bad = add_row(admin, "ALLOWANCE_APPROVALS", ids["TEST-E001"], {"name": "改名"}, key=key, version=1)
    assert bad.status_code == 409
    voided = admin.post(f"{LEDGER}/ALLOWANCE_APPROVALS/{ids['TEST-E001']}/{key}/void", json=command({}, version=1, reason="重复登记"))
    assert voided.status_code == 200, voided.text
    assert all(i["record_key"] != key for i in admin.get(LEDGER).json()["items"])
    assert any(i["record_key"] == key for i in admin.get(LEDGER, params={"voided": "true"}).json()["items"])
    # Archive sections are not writable through the travel ledger and vice versa.
    _, wrong = add_row(admin, "CONTACTS", ids["TEST-E001"], {"contactName": "x"})
    assert wrong.status_code == 404
    assert admin.post(f"/api/erp/office/hr/archives/{ids['TEST-E001']}/NO_ALLOWANCE/{uuid.uuid4()}",
                      json=command({"values": {"nonPaymentArea": "x"}})).status_code == 404


def test_standards_refuse_overlaps_and_the_most_specific_one_applies(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    assert standard(admin, amount="100").status_code == 200
    assert standard(admin, region="上海", amount="150").status_code == 200
    assert standard(admin, region="上海", personnel_level="P5", amount="200").status_code == 200
    assert standard(admin, allowance_type="LODGING", unit="MONTH", amount="1500.50", region="上海").status_code == 200
    overlap = standard(admin, region="上海", amount="160", effective_from="2026-06-01")
    assert overlap.status_code == 409 and "重叠" in overlap.json()["detail"]
    assert standard(admin, amount="1.234").status_code == 409
    assert standard(admin, effective_from="2026-05-01", effective_to="2026-04-01").status_code == 409
    archive_save(admin, ids["TEST-E001"], {"residentCity": "上海", "personnelLevel": "P5"})
    found = admin.get(f"{TRAVEL}/applicable/{ids['TEST-E001']}", params={"on": "2026-09-14"}).json()
    assert [(s["allowance_type"], s["amount"]) for s in found["standards"]] == [("ALLOWANCE", "200.00"), ("LODGING", "1500.50")]
    elsewhere = admin.get(f"{TRAVEL}/applicable/{ids['TEST-E001']}", params={"on": "2026-09-14", "city": "北京"}).json()
    assert [(s["allowance_type"], s["amount"]) for s in elsewhere["standards"]] == [("ALLOWANCE", "100.00")]
    before = admin.get(f"{TRAVEL}/applicable/{ids['TEST-E001']}", params={"on": "2025-12-31"}).json()
    assert before["standards"] == []


def test_standard_updates_are_versioned_and_need_company_wide_rights(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    created = standard(admin, amount="100").json()
    updated = standard(admin, id=created["id"], version=1, amount="120")
    assert updated.status_code == 200 and updated.json()["version"] == 2
    assert standard(admin, id=created["id"], version=1, amount="130").status_code == 409
    items = admin.get(f"{TRAVEL}/standards").json()["items"]
    assert items[0]["amount"] == "120.00" and items[0]["changes"] == 2
    admin.post("/api/erp/office/access/roles", json=command(role("dept-travel", [office["operator"].actor], [
        {"resource": "TRAVEL", "actions": ["MENU", "READ", "UPDATE"], "scope": {"type": "DEPARTMENT", "values": ["研发中心"]}, "fields": {"*": "WRITE"}}])))
    refused = standard(office["operator"], amount="90", region="杭州")
    assert refused.status_code == 409 and "全公司" in refused.json()["detail"]
    sheet = load_workbook(io.BytesIO(admin.get(f"{TRAVEL}/standards/export.xlsx").content)).active
    assert list(sheet.iter_rows(values_only=True))[1][:5] == ("差补", "全部地区", "全部级别", "120.00", "每天")


def test_lookup_lists_active_adjustments_for_the_day(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    add_row(admin, "NO_ALLOWANCE", ids["TEST-E002"], {"nonPaymentArea": "杭州", "effectiveOn": "2026/9/1", "allowanceAdjustment": "-50/天"})
    add_row(admin, "SPECIAL_TRAVEL", ids["TEST-E002"], {"adjustmentDetails": "宿舍补贴", "effectiveOn": "2026年10月1日", "dormitoryAdjustment": "+300/月"})
    found = admin.get(f"{TRAVEL}/applicable/{ids['TEST-E002']}", params={"on": "2026-09-14"}).json()
    assert [(a["label"], a["adjustments"]) for a in found["adjustments"]] == [("不核发区域", {"allowanceAdjustment": "-50/天"})]
    later = admin.get(f"{TRAVEL}/applicable/{ids['TEST-E002']}", params={"on": "2026-10-02"}).json()
    assert len(later["adjustments"]) == 2
    assert office["reader"].get(f"{TRAVEL}/applicable/{ids['TEST-E002']}").status_code == 409
