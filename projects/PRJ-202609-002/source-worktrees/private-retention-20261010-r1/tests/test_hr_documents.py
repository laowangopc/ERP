"""制度库 and 文书模板."""
import io
import uuid
import zipfile
from xml.etree import ElementTree
from urllib.parse import quote

from openpyxl import Workbook, load_workbook

from tests.test_hr_access import command, office, role  # noqa: F401  (fixture reuse)
from tests.test_hr_archive import save as save_archive, staffed  # noqa: F401
from tests.test_hr_conduct import act, violation

HR = "/api/erp/office/hr"


def upload(client, path, body, name, version, reason="上传文件"):
    return client.post(path, content=body, headers={
        "content-type": "application/octet-stream", "x-command-key": "k-" + uuid.uuid4().hex, "x-record-version": str(version),
        "x-file-name": quote(name), "x-change-reason": quote(reason)})


def docx(*paragraphs):
    """A minimal Word file; each paragraph is a list of runs."""
    body = "".join("<w:p>" + "".join(f"<w:r><w:t>{run}</w:t></w:r>" for run in runs) + "</w:p>" for runs in paragraphs)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("word/document.xml", '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   f"<w:body>{body}</w:body></w:document>")
    return out.getvalue()


def docx_text(raw):
    import re
    xml = zipfile.ZipFile(io.BytesIO(raw)).read("word/document.xml").decode()
    ElementTree.fromstring(xml)  # still well-formed after filling
    return ["".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", p)) for p in xml.split("</w:p>")[:-1]]


# ------------------------------------------------------------------ 制度库
def test_policy_draft_publish_versions_and_reader_view(staffed):  # noqa: F811
    office, _ = staffed
    admin, reader, staff = office["admin"], office["reader"], office["staff"]
    created = admin.post(f"{HR}/policies", json=command({"title": "考勤管理制度", "category": "人事", "summary": "上下班打卡",
                                                         "content": "第五条 迟到三次以上按违纪处理。"}, reason="起草制度")).json()
    assert reader.get(f"{HR}/policies").json()["items"] == []  # drafts are not visible to readers
    assert reader.get(f"{HR}/policies/{created['id']}").status_code == 404
    pdf_free = upload(admin, f"{HR}/policies/{created['id']}/originals/upload", "考勤制度原文（测试）".encode(), "考勤制度.txt", 1)
    assert pdf_free.status_code == 200, pdf_free.text
    original = pdf_free.json()["originals"][0]["id"]
    bad = admin.post(f"{HR}/policies/{created['id']}/publish", json=command({"version_label": "V1", "effective_on": "2026-10-01",
                                                                             "original_ids": ["nope"]}, version=2, reason="发布"))
    assert bad.status_code == 409
    published = admin.post(f"{HR}/policies/{created['id']}/publish", json=command(
        {"version_label": "2026 版", "effective_on": "2026-10-01", "original_ids": [original]}, version=2, reason="办公会审议通过"))
    assert published.status_code == 200, published.text
    # Editing makes a new draft; readers keep seeing the published text.
    admin.post(f"{HR}/policies", json=command({"id": created["id"], "title": "考勤管理制度", "category": "人事", "summary": "上下班打卡",
                                               "content": "第五条 迟到五次以上按违纪处理。"}, version=3, reason="修订草稿"))
    seen = reader.get(f"{HR}/policies?q=迟到").json()["items"]
    assert [(x["title"], x["version_label"]) for x in seen] == [("考勤管理制度", "2026 版")]
    detail = staff.get(f"{HR}/policies/{created['id']}").json()
    assert "三次" in detail["current"]["content"] and "draft" not in detail and detail["current"]["originals"][0]["id"] == original
    assert reader.get(f"{HR}/policies/{created['id']}/originals/{original}").status_code == 200
    editor = admin.get(f"{HR}/policies/{created['id']}").json()
    assert "五次" in editor["draft"]["content"] and editor["draft_changed"] is True
    assert admin.post(f"{HR}/policies/{created['id']}/publish", json=command(
        {"version_label": "2026 版", "effective_on": "2026-11-01"}, version=4, reason="重复版本")).status_code == 409
    assert admin.post(f"{HR}/policies/{created['id']}/publish", json=command(
        {"version_label": "2026 修订版", "effective_on": "2026-11-01"}, version=4, reason="修订发布")).status_code == 200
    assert [v["version_label"] for v in admin.get(f"{HR}/policies/{created['id']}").json()["versions"]] == ["2026 修订版", "2026 版"]
    assert admin.post(f"{HR}/policies/{created['id']}/retire", json=command({}, version=5, reason="制度废止")).status_code == 200
    assert reader.get(f"{HR}/policies").json()["items"] == []
    assert office["operator"].post(f"{HR}/policies", json=command({"title": "无权起草"}, reason="尝试")).status_code == 409


# ------------------------------------------------------------------ 文书模板
def generate(client, template_id, source_id):
    return client.post(f"{HR}/templates/{template_id}/render", json=command({"source_id": source_id}, reason="生成文书"))


def template(client, code="ARCHIVE_CARD", module="ARCHIVE", name="员工信息表"):
    return client.post(f"{HR}/templates", json=command({"code": code, "name": name, "module": module}, reason="新建模板"))


def test_template_upload_validation_publish_and_generate_docx(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    save_archive(admin, ids["TEST-E001"], {"email": "zhang@example.com", "idNumber": "110101199001011234"})
    created = template(admin).json()
    assert template(admin).status_code == 409  # duplicate code
    path = f"{HR}/templates/{created['id']}/files/upload"
    unknown = upload(admin, path, docx(["姓名：{{name}} 车牌：{{carPlate}}"]), "员工信息表.docx", 1)
    assert unknown.status_code == 409 and "{{carPlate}}" in unknown.json()["detail"]
    assert upload(admin, path, b"not a zip", "x.docx", 1).status_code == 409
    assert upload(admin, path, docx(["没有字段"]), "x.docx", 1).status_code == 409
    # A placeholder split over two runs (as Word often saves it) is still found and filled.
    good = upload(admin, path, docx(["姓名：{{na", "me}}，工号：{{employeeNo}}"], ["邮箱 {{email}} 身份证 {{idNumber}}"], ["日期 {{todayCn}} &amp; 结束"]),
                  "员工信息表.docx", 1)
    assert good.status_code == 200, good.text
    listing = admin.get(f"{HR}/templates").json()["items"][0]
    file_id = listing["files"][0]["id"]
    assert listing["files"][0]["placeholders"] == ["email", "employeeNo", "idNumber", "name", "todayCn"]
    assert generate(admin, created['id'], ids['TEST-E001']).status_code == 409  # not published
    assert admin.post(f"{HR}/templates/{created['id']}/publish", json=command({"file_id": file_id}, version=2, reason="启用")).status_code == 200
    output = generate(admin, created['id'], ids['TEST-E001'])
    assert output.status_code == 200 and "attachment" in output.headers["content-disposition"]
    assert docx_text(output.content) == ["姓名：测试张研发，工号：TEST-E001", "邮箱 zhang@example.com 身份证 110101199001011234", "日期 2026年9月14日 &amp; 结束"]
    # A reader with archive access but the ID number masked gets the masked value, and a check lists what is blank.
    granted = admin.post("/api/erp/office/access/roles", json=command(role("doc-reader", [office["reader"].actor], [
        {"resource": "TEMPLATES", "actions": ["MENU", "READ"], "scope": {"type": "ALL", "values": []}, "fields": {"*": "READ"}},
        {"resource": "ARCHIVE", "actions": ["MENU", "READ"], "scope": {"type": "ALL", "values": []},
         "fields": {"employeeNo": "READ", "name": "READ", "profile.idNumber": "MASKED"}}])))
    assert granted.status_code == 200, granted.text
    masked = generate(office["reader"], created['id'], ids['TEST-E001'])
    assert masked.status_code == 200, masked.text
    assert docx_text(masked.content)[1] == "邮箱  身份证 110************234"
    assert office["reader"].get(f"{HR}/templates/{created['id']}/check?source_id={ids['TEST-E001']}").json() == {"missing": ["邮箱"]}
    assert office["reader"].get(f"{HR}/templates/{created['id']}/files/{file_id}").status_code == 409  # no DOWNLOAD
    assert admin.post(f"{HR}/templates/{created['id']}/disable", json=command({}, version=3, reason="停用")).status_code == 200
    assert office["reader"].get(f"{HR}/templates").json()["items"] == []


def test_violation_xlsx_template(staffed):  # noqa: F811
    office, ids = staffed
    admin = office["admin"]
    vid = violation(admin, ids["TEST-E002"], typeCode="批评教育", grade="C").json()["id"]
    created = template(admin, code="WJ_NOTICE", module="VIOLATION", name="违纪处理通知").json()
    book = Workbook()
    sheet = book.active
    sheet["A1"], sheet["A2"], sheet["B2"], sheet["A3"] = "违纪处理通知 {{code}}", "员工", "{{employeeName}}", "{{facts}}"
    sheet["A4"] = "=1+1"
    raw = io.BytesIO()
    book.save(raw)
    assert upload(admin, f"{HR}/templates/{created['id']}/files/upload", raw.getvalue(), "通知.xlsx", 1).status_code == 200
    file_id = admin.get(f"{HR}/templates").json()["items"][0]["files"][0]["id"]
    admin.post(f"{HR}/templates/{created['id']}/publish", json=command({"file_id": file_id}, version=2, reason="启用"))
    # Facts that look like a formula are written as text.
    admin.post(f"{HR}/violations", json=command({"id": vid, "title": "多次迟到", "facts": "=HYPERLINK(\"x\")", "occurredOn": "2026-09-10",
                                                 "typeCode": "批评教育", "grade": "C"}, version=1, reason="修改"))
    out = load_workbook(io.BytesIO(generate(admin, created['id'], vid).content)).active
    assert out["A1"].value.startswith("违纪处理通知 WJ-") and out["B2"].value == "测试李销售"
    assert out["A3"].value == "'=HYPERLINK(\"x\")" and out["A4"].value == "=1+1"
    act(admin, vid, "void", 2)
    assert generate(admin, created['id'], vid).status_code == 409
