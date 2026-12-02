"""证件台账 and 到期提醒 (in-app notices, e-mail outbox)."""
import io
import uuid
from datetime import date
from urllib.parse import quote

from openpyxl import load_workbook

from core.store import encoded
from tests.test_hr_access import command, office, role  # noqa: F401  (fixture reuse)
from tests.test_hr_archive import save as save_archive, staffed  # noqa: F401

HR = "/api/erp/office/hr"


class FakeMailer:
    def __init__(self, configured=True, fail=False):
        self.configured, self.fail, self.sent = configured, fail, []

    def send(self, recipient, subject, body):
        if self.fail:
            raise ConnectionRefusedError("refused")
        self.sent.append((recipient, subject, body))


def service(client):
    return client.app.state.office_hr_certificates


def grant(office, code, user, resource, actions, scope="ALL", values=(), fields=None):  # noqa: F811
    response = office["admin"].post("/api/erp/office/access/roles", json=command(role(code, [office[user].actor], [
        {"resource": resource, "actions": actions, "scope": {"type": scope, "values": list(values)}, "fields": fields or {"*": "WRITE"}}])))
    assert response.status_code == 200, response.text


def certificate(client, employee, version=0, **fields):
    body = {"certificateType": "职业资格证书", "certificateNo": "ZG-2026-000123", "issuingAuthority": "测试发证机关",
            "issuedOn": "2024-01-01", "expiresOn": "2026-09-30", **fields}
    if employee:
        body["employee_id"] = employee
    return client.post(f"{HR}/certificates", json=command(body, version=version, reason="登记证件"))


def policy(client, version=0, **fields):
    body = {"name": "证件到期", "module": "CERTIFICATE", "days_before": 30, "repeat_days": 7, "in_app": True, "email": True,
            "notify_employee": True, "accounts": [], "emails": ["hr@example.com"], "enabled": True, **fields}
    return client.post(f"{HR}/reminders/policies", json=command(body, version=version, reason="设置提醒"))


def test_certificates_follow_scope_fields_and_keep_unwritable_values(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    assert certificate(admin, ids["TEST-E001"], certificateType="火箭驾照").status_code == 409
    assert certificate(admin, ids["TEST-E001"], expiresOn="2023-01-01").status_code == 409
    created = certificate(admin, ids["TEST-E001"]).json()
    certificate(admin, ids["TEST-E002"], certificateType="健康证", certificateNo="", expiresOn="2026-08-01")
    certificate(admin, ids["TEST-E002"], certificateType="驾驶证", certificateNo="", expiresOn="")
    items = admin.get(f"{HR}/certificates").json()["items"]
    assert [(x["values"]["certificateType"], x["expiry"]["state"]) for x in items] == [
        ("健康证", "EXPIRED"), ("职业资格证书", "EXPIRING"), ("驾驶证", "NONE")]
    assert items[1]["expiry"]["label"] == "16 天后到期"
    assert [x["values"]["certificateType"] for x in admin.get(f"{HR}/certificates?status=EXPIRED").json()["items"]] == ["健康证"]
    # The number is sealed at rest.
    with service(admin).store.readonly() as db:
        raw = db.execute("SELECT data FROM records WHERE id=?", (created["id"],)).fetchone()[0]
    assert "ZG-2026-000123" not in str(raw)
    grant(office, "rd-files", "operator", "FILES", ["MENU", "READ", "CREATE", "UPDATE"], "DEPARTMENT", ["研发中心"],
          {"*": "WRITE", "certificateNo": "MASKED"})
    clerk = office["operator"]
    seen = clerk.get(f"{HR}/certificates").json()["items"]
    assert len(seen) == 1 and seen[0]["values"]["certificateNo"] == "ZG-********123" and "certificateNo" not in seen[0]["editable"]
    edited = clerk.post(f"{HR}/certificates", json=command({"id": created["id"], **seen[0]["values"], "expiresOn": "2028-09-30"},
                                                           version=1, reason="换证后更新"))
    assert edited.status_code == 200, edited.text
    stored = next(x for x in admin.get(f"{HR}/certificates").json()["items"] if x["id"] == created["id"])
    assert (stored["values"]["certificateNo"], stored["values"]["expiresOn"]) == ("ZG-2026-000123", "2028-09-30")
    assert certificate(clerk, ids["TEST-E002"]).status_code == 409  # outside 研发中心
    assert certificate(clerk, ids["TEST-E001"], certificateNo="X-1").status_code == 409  # masked field cannot be filled
    sheet = load_workbook(io.BytesIO(admin.get(f"{HR}/certificates/export.xlsx").content))["证件台账"]
    assert list(sheet.iter_rows(values_only=True))[1][3] == "健康证"
    assert admin.post(f"{HR}/certificates/{created['id']}/void", json=command({}, version=2, reason="证件注销")).status_code == 200
    assert created["id"] not in [x["id"] for x in admin.get(f"{HR}/certificates").json()["items"]]


def test_certificate_originals_upload_and_download(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    created = certificate(admin, ids["TEST-E001"]).json()
    upload = admin.post(f"{HR}/certificates/{created['id']}/originals", content="证件扫描件（测试文本）".encode(), headers={
        "content-type": "application/octet-stream", "x-command-key": "k-" + uuid.uuid4().hex, "x-record-version": "1",
        "x-file-name": quote("证件.txt"), "x-change-reason": quote("上传证件原件")})
    assert upload.status_code == 200, upload.text
    item = admin.get(f"{HR}/certificates").json()["items"][0]
    assert item["originals"][0]["filename"] == "证件.txt" and item["version"] == 2
    file = admin.get(f"{HR}/certificates/{created['id']}/originals/{item['originals'][0]['id']}")
    assert file.status_code == 200 and "证件扫描件" in file.content.decode()
    assert office["reader"].get(f"{HR}/certificates/{created['id']}/originals/{item['originals'][0]['id']}").status_code == 409


def test_policy_validation(staffed):  # noqa: F811
    office, _ = staffed
    admin = office["admin"]
    assert policy(admin, module="CAR").status_code == 409
    assert policy(admin, days_before=0).status_code == 409
    assert policy(admin, in_app=False, email=False).status_code == 409
    assert policy(admin, accounts=[]).status_code == 409  # in-app needs accounts
    assert policy(admin, in_app=False, emails=["not-an-address"]).status_code == 409
    assert policy(office["operator"], in_app=False).status_code in {403, 409}
    saved = policy(admin, in_app=False)
    assert saved.status_code == 200, saved.text
    listing = admin.get(f"{HR}/reminders").json()
    assert listing["items"][0]["emails"] == ["hr@example.com"] and listing["can_manage"] is True


def test_scanner_notices_and_mail_once_per_slot_and_closes_on_void(staffed):  # noqa: F811
    office, ids = staffed
    admin, reader = office["admin"], office["reader"]
    certs = service(admin)
    certs.mailer = FakeMailer()
    save_archive(admin, ids["TEST-E001"], {"email": "zhang@example.com"})
    created = certificate(admin, ids["TEST-E001"]).json()  # expires 2026-09-30, today 2026-09-14
    certificate(admin, ids["TEST-E002"], certificateType="健康证", expiresOn="2026-12-31")  # outside the 30-day window
    assert policy(admin, accounts=[reader.actor]).status_code == 200
    counts = admin.post(f"{HR}/reminders/run").json()
    assert (counts["notices"], counts["queued"], counts["sent"]) == (1, 2, 2)
    assert sorted(r for r, _, _ in certs.mailer.sent) == ["hr@example.com", "zhang@example.com"]
    assert all("ZG-2026-000123" not in body for _, _, body in certs.mailer.sent)
    assert "剩余 16 天" in certs.mailer.sent[0][2]
    mine = reader.get(f"{HR}/notices").json()
    assert mine["unread"] == 1 and "测试张研发（TEST-E001）的职业资格证书将于2026-09-30到期" == mine["items"][0]["title"]
    assert admin.get(f"{HR}/notices").json()["items"] == []
    # Same day again: nothing new.
    assert admin.post(f"{HR}/reminders/run").json() == {"notices": 0, "closed": 0, "queued": 0, "sent": 0, "failed": 0}
    # A week later is the next repeat slot: e-mail again, but the notice stays one.
    certs.today = lambda: date(2026, 9, 21)
    again = certs.advance()
    assert (again["notices"], again["queued"]) == (0, 2)
    assert reader.post(f"{HR}/notices/{mine['items'][0]['id']}/read").status_code == 200
    assert reader.get(f"{HR}/notices").json()["unread"] == 0
    outbox = admin.get(f"{HR}/reminders/outbox").json()["items"]
    assert len(outbox) == 4 and {x["status"] for x in outbox} == {"SENT"}
    # Voiding the certificate closes the notice.
    assert admin.post(f"{HR}/certificates/{created['id']}/void", json=command({}, version=1, reason="已注销")).status_code == 200
    assert certs.advance()["closed"] == 1
    assert reader.get(f"{HR}/notices").json()["items"][0]["active"] is False


def test_mail_failures_unknown_and_unconfigured(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    certs = service(admin)
    certs.mailer = FakeMailer(configured=False)
    certificate(admin, ids["TEST-E001"])
    policy(admin, accounts=[office["reader"].actor], notify_employee=False)
    counts = certs.advance()
    assert (counts["notices"], counts["queued"]) == (1, 0)  # in-app only while SMTP is not configured
    assert admin.get(f"{HR}/reminders").json()["smtp"]["configured"] is False
    certs.mailer = FakeMailer(fail=True)
    assert certs.advance()["failed"] == 1
    assert admin.get(f"{HR}/reminders/outbox").json()["items"][0]["status"] == "FAILED"
    # A send interrupted mid-way is marked UNKNOWN and never resent.
    with certs.lock, certs.store.connect() as db:
        row = next(r for r in certs.rows(db, "erp_hr_mail", "synthetic"))
        db.execute("UPDATE records SET data=? WHERE id=?", (encoded({**row["data"], "status": "SENDING"}), row["id"]))
    certs.mailer = FakeMailer()
    assert certs.advance()["sent"] == 0 and certs.mailer.sent == []
    assert admin.get(f"{HR}/reminders/outbox").json()["items"][0]["status_label"] == "结果未知"
    assert office["reader"].get(f"{HR}/reminders/outbox").status_code == 409


def test_labor_contract_expiry_mail(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    certs = service(admin)
    certs.mailer = FakeMailer()
    with certs.lock, certs.store.connect() as db:
        db.execute("INSERT INTO records VALUES(?,?,?,?,?)", (str(uuid.uuid4()), "labor_contract", 1, encoded(
            {"employee_id": ids["TEST-E002"], "employee": {"name": "测试李销售", "code": "TEST-E002"},
             "start_on": "2025-10-01", "end_on": "2026-09-20", "status": "current"}), None))
    assert policy(admin, name="合同到期", module="CONTRACT", in_app=False, notify_employee=False).status_code == 200
    assert certs.advance()["sent"] == 1
    assert certs.mailer.sent[0][1] == "到期提醒：劳动合同" and "测试李销售（TEST-E002）的劳动合同将于2026-09-20到期" in certs.mailer.sent[0][2]
