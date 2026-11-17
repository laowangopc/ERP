from hashlib import sha256
from io import BytesIO
import json
import re
import zipfile
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from finance_receipts.persistence.models import Receipt, LedgerEntry, ReviewVersion, AuditEvent
from support import csrf, pdf_bytes, FIELDS
from wb_helpers import token as session_token

def snapshot(page):
    return re.search(r'name="association_snapshot" value="([^"]*)"',page.text).group(1)

def persisted_truth(wb,rid):
    with Session(wb.engine) as session:
        receipt=session.get(Receipt,rid)
        entry=session.scalar(select(LedgerEntry).where(LedgerEntry.receipt_id==rid))
        return (receipt.state,receipt.row_version,entry.period,entry.document_kind,entry.confirmed_revision,
                session.scalar(select(func.count()).select_from(ReviewVersion)),
                session.scalar(select(func.count()).select_from(AuditEvent)))

def test_wb06_http_upload_manual_yuan_confirm_month_publish_download(wb):
    wb.login()
    token=session_token(wb)
    uploaded=wb.client.post("/receipts/upload",data={"csrf_token":token},files={"file":("S01.pdf",pdf_bytes(),"application/pdf")})
    assert uploaded.status_code==303
    rid=uploaded.headers["location"].rsplit("/",1)[-1]
    assert wb.client.post(f"/receipts/{rid}/manual",data={"csrf_token":token,"row_version":"1"}).status_code==303
    form=wb.form(rid)
    for key in ("subtotal","tax","total"):
        form.pop(key+"_fen")
    form.update(subtotal_yuan="10.00",tax_yuan="1.30",total_yuan="11.30")
    assert wb.client.post(f"/receipts/{rid}/edit",data=form).status_code==303
    assert "修改已保存，请重新核对后确认" in wb.client.get(f"/receipts/{rid}?saved=1").text
    assert wb.confirm(rid).status_code==303
    month=wb.client.get("/monthly?period=2026-08")
    assert month.status_code==200 and "11.30" in month.text and rid in month.text
    response=wb.client.post("/archive/2026-08/build",data={"csrf_token":token,"confirm_password":"correct"})
    assert response.status_code==201
    result=response.json()
    downloaded=wb.client.get(f"/packages/{result['package_id']}/download")
    assert downloaded.status_code==200
    with zipfile.ZipFile(BytesIO(downloaded.content)) as delivery:
        manifest_bytes=delivery.read("manifest.json")
        assert sha256(manifest_bytes).hexdigest()==result["manifest_sha256"]
        manifest=json.loads(manifest_bytes)
        assert len(manifest["items"])==1
        for item in manifest["items"]:
            assert sha256(delivery.read(item["relative_evidence_path"])).hexdigest()==item["original_sha256"]
    with Session(wb.engine) as s:
        ledger=s.scalar(select(LedgerEntry))
        assert ledger.period=="2026-08"
        assert s.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action=="review.confirm"))==1

def test_wb07_reconfirmation_snapshot_and_whole_transaction_rollback(wb):
    rid,_=wb.review()
    wb.login()
    assert wb.confirm(rid).status_code==303
    build=wb.client.post("/archive/2026-08/build",data={"csrf_token":session_token(wb),"confirm_password":"correct"}).json()
    assert wb.client.post(f"/receipts/{rid}/edit",data=wb.form(rid,issuer_name="已修改的供应商")).status_code==303
    assert not wb.app.state.package_service.is_consumable(build["package_id"])
    page=wb.client.get(f"/receipts/{rid}/confirm")
    old=snapshot(page)
    before=persisted_truth(wb,rid)
    for extra,status in [({},422),({"association_snapshot":"forged"},409),
                         ({"association_snapshot":"伪造"},409),
                         ({"association_snapshot":old,"archive_period":""},422),
                         ({"association_snapshot":old,"archive_intent":"","archive_period":""},422)]:
        assert wb.confirm(rid,**{"archive_period":"2026-09",**extra}).status_code==status
        assert persisted_truth(wb,rid)==before
    with Session(wb.engine) as s:
        assert s.get(Receipt,rid).state=="REVIEW_REQUIRED"
        assert s.scalar(select(LedgerEntry)).period=="2026-08"
        assert s.scalar(select(func.count()).select_from(ReviewVersion))==2
    assert wb.confirm(rid,archive_period="2026-09",association_snapshot=old).status_code==303
    with Session(wb.engine) as s:
        entry=s.scalar(select(LedgerEntry))
        assert entry.period=="2026-09" and entry.confirmed_revision==3
        assert s.scalar(select(func.count()).select_from(ReviewVersion))==3

def test_wb07_stale_association_snapshot_changes_no_version_ledger_or_audit(wb):
    import uuid
    from finance_receipts.archive.ledger import LedgerService,association_snapshot
    rid,_=wb.review()
    wb.login()
    assert wb.confirm(rid).status_code==303
    with Session(wb.engine) as session:
        entry=session.scalar(select(LedgerEntry))
        old=association_snapshot(entry)
    # A real same-revision reassociation makes the previously captured snapshot stale.
    LedgerService(wb.engine).reclassify(rid,period="2026-09",document_kind="transport",expected_snapshot=old,actor="admin",correlation_id=str(uuid.uuid4()))
    assert wb.client.post(f"/receipts/{rid}/edit",data=wb.form(rid)).status_code==303
    before=persisted_truth(wb,rid)
    assert wb.confirm(rid,archive_period="2026-10",association_snapshot=old).status_code==409
    assert persisted_truth(wb,rid)==before

def test_wb07_yuan_strict_and_security_no_side_effect(wb):
    rid,_=wb.review()
    wb.login()
    version=wb.form(rid)["row_version"]
    for extra,expected in [({"confirm_password":"wrong"},403),({"archive_period":""},422),({"csrf_token":"forged"},403)]:
        assert wb.confirm(rid,**extra).status_code==expected
    form=wb.form(rid,total_yuan="11.301")
    form.pop("total_fen")
    assert wb.client.post(f"/receipts/{rid}/edit",data=form).status_code==422
    with Session(wb.engine) as s:
        assert s.get(Receipt,rid).row_version==int(version)
        assert s.scalar(select(LedgerEntry)) is None


def test_wb07_large_yuan_never_rounded_by_decimal_context(wb):
    rid,_=wb.review()
    wb.login()
    form=wb.form(rid,subtotal_fen="",tax_fen="",total_yuan="12345678901234567890123456789.01")
    form.pop("total_fen")
    response=wb.client.post(f"/receipts/{rid}/edit",data=form)
    assert response.status_code==303
    with Session(wb.engine) as session:
        latest=session.scalar(select(ReviewVersion).where(ReviewVersion.receipt_id==rid).order_by(ReviewVersion.revision.desc()).limit(1))
        assert json.loads(latest.fields_json)["total_fen"]==1234567890123456789012345678901
    assert "12345678901234567890123456789.01" in wb.client.get(f"/receipts/{rid}").text

def test_wb08_empty_blocked_unassigned_and_tampered_download(wb):
    wb.login()
    token=session_token(wb)
    empty=wb.client.get("/monthly?period=2026-07")
    assert "本月暂无票据" in empty.text
    assert wb.client.post("/archive/2026-07/build",data={"csrf_token":token,"confirm_password":"correct"}).status_code==409
    rid,_=wb.review()
    blocked=wb.client.get("/monthly?period=2026-08")
    assert f'/receipts/{rid}' in blocked.text and "尚未确认" in blocked.text
    assert wb.confirm(rid,archive_intent="",archive_period="").status_code==303
    assert "已确认，尚未选择月份" in wb.client.get("/monthly?period=2026-08").text


def test_wb08_download_refuses_tampered_original_and_mid_assembly_edit(wb,monkeypatch):
    from finance_receipts.workbench.evidence import EvidenceReader
    rid,_=wb.review()
    wb.login()
    assert wb.confirm(rid).status_code==303
    built=wb.client.post("/archive/2026-08/build",data={"csrf_token":session_token(wb),"confirm_password":"correct"}).json()
    original=EvidenceReader.original
    changed=False
    form=wb.form(rid)
    def edit_during_download(reader,receipt_id):
        nonlocal changed
        result=original(reader,receipt_id)
        if not changed:
            changed=True
            assert wb.client.post(f"/receipts/{rid}/edit",data=form).status_code==303
        return result
    monkeypatch.setattr(EvidenceReader,"original",edit_during_download)
    download=wb.client.get(f"/packages/{built['package_id']}/download")
    assert download.status_code==409 and not download.content.startswith(b"PK")
    monkeypatch.setattr(EvidenceReader,"original",original)
    page=wb.client.get(f"/receipts/{rid}/confirm")
    assert wb.confirm(rid,association_snapshot=snapshot(page)).status_code==303
    newer=wb.client.post("/archive/2026-08/build",data={"csrf_token":session_token(wb),"confirm_password":"correct"}).json()
    with Session(wb.engine) as s:
        path=wb.root/s.get(Receipt,rid).evidence_path
    path.write_bytes(b"changed-original")
    result=wb.client.get(f"/packages/{newer['package_id']}/download")
    assert result.status_code==409 and not result.content.startswith(b"PK")


def test_wb07_same_revision_reclassification_invalidates_old_package(wb):
    import uuid
    from finance_receipts.archive.ledger import LedgerService,association_snapshot
    rid,_=wb.review()
    wb.login()
    assert wb.confirm(rid).status_code==303
    result=wb.client.post("/archive/2026-08/build",data={"csrf_token":session_token(wb),"confirm_password":"correct"}).json()
    with Session(wb.engine) as session:
        expected=association_snapshot(session.scalar(select(LedgerEntry)))
    LedgerService(wb.engine).reclassify(rid,period="2026-08",document_kind="transport",expected_snapshot=expected,actor="admin",correlation_id=str(uuid.uuid4()))
    assert not wb.app.state.package_service.is_consumable(result["package_id"])
    assert wb.client.get(f"/packages/{result['package_id']}/download").status_code==409
