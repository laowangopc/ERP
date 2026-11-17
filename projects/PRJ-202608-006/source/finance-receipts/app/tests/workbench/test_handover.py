"""Real native upload/review/month publication and owner-recorded handover integration."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4
import zipfile
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from finance_receipts.archive.handover import HandoverService, HandoverConflict
from finance_receipts.persistence.handover_models import HandoverFile, HandoverEvent, MonthlyHandover
from finance_receipts.persistence.models import AuditEvent
from wb_helpers import token


def send(wb, row, action, status=200, **extra):
    body = dict(csrf_token=token(wb), key=str(uuid4()), action=action, response_mode="json", **extra)
    if row:
        body.update(version=str(row["version"]), round=str(len(row["rounds"])))
    response = wb.client.post("/handovers" if row is None else f"/handovers/{row['id']}/action", data=body)
    assert response.status_code == status, response.text
    return response.json()


def upload(wb, row, raw=b"Synthetic named receipt", **extra):
    response = wb.client.post(f"/handovers/{row['id']}/action", data=dict(csrf_token=token(wb),
        key=str(uuid4()), action="upload", response_mode="json", version=row["version"],
        round=len(row["rounds"]), note="测试沟通回执", **extra), files={"file":("测试回执.txt",raw,"text/plain")})
    assert response.status_code == 200, response.text
    return response.json()


def seed(wb):
    rid, _ = wb.review()
    wb.login()
    assert wb.confirm(rid).status_code == 303
    built = wb.client.post("/archive/2026-08/build", data={"csrf_token":token(wb), "confirm_password":"correct"})
    assert built.status_code == 201, built.text
    package = built.json()
    row = send(wb, None, "create", period="2026-08", recipient="测试代账机构 · 张测试")
    row = upload(wb, row)
    return rid, package, row


def submit(wb, row, package, **extra):
    return send(wb, row, "submit", package_id=package["package_id"], manifest_sha256=package["manifest_sha256"],
        person="测试交付人", occurred_on="2026-08-31", channel="测试线下交付", note="本月票据与补件已交付", **extra)


def decision(wb, row, action, **extra):
    values=dict(person="张测试", occurred_on="2026-08-31", note="测试沟通确认",
                file_ids=[row["files"][0]["id"]])
    values.update(extra)
    return send(wb, row, action, **values)


def test_full_roundtrip_receipt_return_supplement_resubmit_accept_and_archive(wb):
    rid, package, row = seed(wb)
    row = submit(wb, row, package)
    assert row["state"] == "delivered"
    assert "已签收" not in wb.client.get(f"/handovers/{row['id']}").text.split("<h2>")[1].split("</h2>")[0]
    row = decision(wb, row, "receive")
    row = decision(wb, row, "return", note="补充费用用途")
    submit(wb, row, package, status=409)
    row = send(wb, row, "answer", issue_id=row["issues"][0]["id"], note="用于测试办公耗材",
               file_ids=[row["files"][0]["id"]])
    row = submit(wb, row, package)
    assert len(row["rounds"]) == 2 and row["rounds"][0]["receive"]["person"] == "张测试"
    decision(wb, row, "accept", status=409)
    row = decision(wb, row, "receive")
    row = decision(wb, row, "accept")
    assert row["state"] == "accepted" and row["issues"][0]["closed_at"]
    html=wb.client.get(f"/handovers/{row['id']}")
    assert html.status_code == 200 and "已最终接收" in html.text and "不是对方在线签名" in html.text
    response=wb.client.get(f"/handovers/{row['id']}/archive")
    assert response.status_code == 200
    assert sha256(response.content).hexdigest() == response.headers["x-content-sha256"]
    with zipfile.ZipFile(BytesIO(response.content)) as archive:
        index=json.loads(archive.read("manifest.json"))
        saved=json.loads(archive.read("handover.json"))
        assert saved["rounds"] == row["rounds"]
        for item in index["files"]:
            assert sha256(archive.read(item["path"])).hexdigest() == item["sha256"]
    original=row["rounds"][0]["package_file"]
    payload=wb.client.get(f"/handovers/{row['id']}/files/{original['id']}")
    assert sha256(payload.content).hexdigest()==original["sha256"]
    row=decision(wb, row, "reopen", note="补收遗漏发票")
    assert row["state"]=="returned" and row["rounds"][-1]["accept"]
    assert len(row["issues"])==2 and not row["issues"][-1]["answers"]
    assert wb.client.get(f"/handovers/{row['id']}/files/{original['id']}").content==payload.content


def test_newly_confirmed_receipt_invalidates_even_consumable_old_month_package(wb):
    rid, package, row=seed(wb)
    row=submit(wb,row,package)
    from support import Ocr,FIELDS,pdf_bytes
    rid2,_=wb.review(body=pdf_bytes("second receipt"),ocr=Ocr(fields=dict(FIELDS, invoice_number="S02")))
    assert wb.confirm(rid2).status_code==303
    assert wb.app.state.package_service.is_consumable(package["package_id"])
    current=wb.client.get(f"/handovers/{row['id']}/record").json()
    assert not current["current"]
    decision(wb,row,"receive",status=409)
    assert "本月票据或交付包已变化" in wb.client.get(f"/handovers/{row['id']}").text
    assert wb.client.get(f"/handovers/{row['id']}/archive").status_code==200


def test_receipt_edit_stales_acceptance_but_retains_exact_sent_file(wb):
    rid, package, row=seed(wb)
    row=submit(wb,row,package)
    row=decision(wb,row,"receive")
    f=row["rounds"][0]["package_file"]
    before=wb.client.get(f"/handovers/{row['id']}/files/{f['id']}").content
    assert wb.client.post(f"/receipts/{rid}/edit",data=wb.form(rid,issuer_name="测试更正供应商")).status_code==303
    decision(wb,row,"accept",status=409)
    assert before==wb.client.get(f"/handovers/{row['id']}/files/{f['id']}").content


def test_idempotency_retry_changed_key_payload_and_stale_round_are_atomic(wb):
    _,package,row=seed(wb)
    service=HandoverService(wb.app.state.package_service)
    body=dict(key=str(uuid4()),action="submit",version=row["version"],round=0,
              package_id=package["package_id"],manifest_sha256=package["manifest_sha256"],
              person="测试",channel="测试",occurred_on="2026-08-31",note="测试交付")
    result=service.command(row["id"],body,"admin")
    assert service.command(row["id"],body,"admin")==result
    for changed in (dict(body,note="不同"),dict(body,key=str(uuid4())),
                    dict(body,key=str(uuid4()),version=result["version"],action="receive")):
        with pytest.raises(HandoverConflict):
            service.command(row["id"],changed,"admin")
    with Session(wb.engine) as session:
        assert session.scalar(select(func.count()).select_from(HandoverFile))==2
        assert session.scalar(select(func.count()).select_from(HandoverEvent))==3


@pytest.mark.parametrize("action",["receive","accept","return","reopen","answer"])
def test_illegal_draft_actions_do_not_change_records(wb,action):
    _,_,row=seed(wb)
    before=wb.client.get(f"/handovers/{row['id']}/record").json()
    decision(wb,row,action,status=409)
    assert wb.client.get(f"/handovers/{row['id']}/record").json()==before


def test_csrf_auth_duplicate_month_and_cross_month_files(wb):
    _,package,row=seed(wb)
    other=send(wb,None,"create",period="2026-09",recipient="另一月份")
    send(wb,None,"create",period="2026-08",recipient="重复月份",status=409)
    row=submit(wb,row,package)
    other=upload(wb,other)
    decision(wb,row,"receive",file_ids=[other["files"][0]["id"]],status=409)
    response=wb.client.post(f"/handovers/{row['id']}/action",data=dict(csrf_token="wrong",action="accept"))
    assert response.status_code==403
    wb.client.cookies.clear()
    for url in (f"/handovers/{row['id']}",f"/handovers/{row['id']}/archive",f"/handovers/{row['id']}/record"):
        assert wb.client.get(url).status_code==401
    assert wb.client.post("/handovers",data={}).status_code==401


def test_signoff_requires_evidence_and_supplement_requires_file_or_reason(wb):
    _,package,row=seed(wb)
    row=submit(wb,row,package)
    decision(wb,row,"receive",file_ids=[],status=409)
    row=decision(wb,row,"return",note="解释用途")
    send(wb,row,"answer",issue_id=row["issues"][0]["id"],note="仅补充文字",status=409)
    row=send(wb,row,"answer",issue_id=row["issues"][0]["id"],note="仅补充文字",no_file_reason="问题仅要求解释用途")
    assert row["issues"][0]["answers"][-1]["no_file_reason"]


@pytest.mark.parametrize("tamper",["body","digest"])
def test_corrupt_saved_evidence_refuses_download_archive_and_signoff(wb,tamper):
    _,package,row=seed(wb)
    row=submit(wb,row,package)
    fid=row["files"][0]["id"]
    with Session(wb.engine) as session:
        file=session.get(HandoverFile,fid)
        if tamper=="body": file.body=b"changed"
        else: file.sha256="0"*64
        session.commit()
    assert wb.client.get(f"/handovers/{row['id']}/files/{fid}").status_code==409
    assert wb.client.get(f"/handovers/{row['id']}/archive").status_code==409
    decision(wb,row,"receive",status=409)


def test_failure_after_upload_or_package_rolls_back_all_files_and_audit(wb,monkeypatch):
    _,package,row=seed(wb)
    from finance_receipts.audit.service import AuditStore
    before=HandoverService(wb.app.state.package_service).detail(row["id"])
    def fail(*args,**kwargs): raise RuntimeError("injected persistence failure")
    monkeypatch.setattr(AuditStore,"append",fail)
    with pytest.raises(RuntimeError,match="injected"):
        submit(wb,row,package)
    assert HandoverService(wb.app.state.package_service).detail(row["id"])==before
    with Session(wb.engine) as session:
        assert session.scalar(select(func.count()).select_from(HandoverFile))==1


def test_two_connections_same_command_commit_once(wb):
    _,_,row=seed(wb)
    service=HandoverService(wb.app.state.package_service)
    body=dict(key=str(uuid4()),action="upload",version=row["version"],round=0,note="并发测试")
    def run(): return service.command(row["id"],body,"admin",raw=b"same",filename="same.txt")
    with ThreadPoolExecutor(max_workers=2) as pool:
        a,b=list(pool.map(lambda _:run(),range(2)))
    assert a==b
    assert len(service.detail(row["id"])["files"])==2


def test_migration_and_new_app_retain_handover_and_blob_bytes(wb):
    _,package,row=seed(wb)
    row=submit(wb,row,package)
    service=HandoverService(wb.app.state.package_service)
    before=service.detail(row["id"])
    from finance_receipts.persistence.migrations import upgrade_database
    from finance_receipts.api.app import create_app
    upgrade_database(wb.root)
    app=create_app(engine=wb.engine,credentials=wb.credentials,clock=wb.clock)
    later=HandoverService(app.state.package_service)
    assert later.detail(row["id"])==before
    fid=row["rounds"][0]["package_file"]["id"]
    assert later.file(row["id"],fid)==service.file(row["id"],fid)


def test_html_escape_and_monthly_entry(wb):
    wb.login()
    row=send(wb,None,"create",period="2026-08",recipient='<img src=x onerror=alert(1)>')
    page=wb.client.get(f"/handovers/{row['id']}")
    assert "&lt;img" in page.text and '<img src=x' not in page.text
    assert f'/handover?period=2026-08' in wb.client.get('/monthly?period=2026-08').text
    assert wb.client.get('/handover?period=2026-08').headers['location']==f"/handovers/{row['id']}"


def test_correct_recipient_preserves_previous_issued_recipient(wb):
    _,package,row=seed(wb)
    row=submit(wb,row,package)
    send(wb,row,"recipient",recipient="新接收人",note="人员交接",status=409)
    row=decision(wb,row,"return")
    row=send(wb,row,"recipient",recipient="新接收人",note="人员交接")
    assert row["recipient"]=="新接收人"
    assert row["rounds"][0]["recipient"]=="测试代账机构 · 张测试"


@pytest.mark.parametrize("value",["2026-08-30","2099-01-01","not-a-date"])
def test_signoff_date_must_follow_delivery_and_not_be_future(wb,value):
    _,package,row=seed(wb)
    row=submit(wb,row,package)
    decision(wb,row,"receive",occurred_on=value,status=409)


@pytest.mark.parametrize("filename",["../x.txt","CON.txt","a.exe:stream","bad\nname.txt"])
def test_unsafe_names_cannot_enter_retained_archive(wb,filename):
    _,_,row=seed(wb)
    service=HandoverService(wb.app.state.package_service)
    with pytest.raises(HandoverConflict):
        service.command(row["id"],dict(key=str(uuid4()),action="upload",version=row["version"],round=0,note="测试"),
                        "admin",raw=b"x",filename=filename)


def test_package_body_corruption_blocks_signoff_even_when_source_is_current(wb):
    _,package,row=seed(wb)
    row=submit(wb,row,package)
    with Session(wb.engine) as session:
        file=session.get(HandoverFile,row["rounds"][0]["package_file"]["id"])
        file.body=b"damaged"
        session.commit()
    decision(wb,row,"receive",status=409)


def test_attachment_and_total_capacity_fail_without_partial_state(wb,monkeypatch):
    _,_,row=seed(wb)
    from finance_receipts.archive import handover
    service=HandoverService(wb.app.state.package_service)
    body=dict(key=str(uuid4()),action="upload",version=row["version"],round=0,note="测试")
    monkeypatch.setattr(handover,"MAX_FILE",4)
    with pytest.raises(HandoverConflict): service.command(row["id"],body,"admin",raw=b"12345",filename="test.txt")
    monkeypatch.setattr(handover,"MAX_TOTAL",1)
    with pytest.raises(HandoverConflict): service.command(row["id"],body,"admin",raw=b"1",filename="test.txt")
    assert service.detail(row["id"])["version"]==row["version"]


def test_signed_off_record_allows_new_problem_evidence_without_rewriting_signoff(wb):
    _,package,row=seed(wb)
    row=decision(wb,decision(wb,submit(wb,row,package),"receive"),"accept")
    accepted=row["rounds"][0]["accept"]
    row=upload(wb,row,raw=b"New correction request")
    assert row["state"]=="accepted" and row["rounds"][0]["accept"]==accepted
    row=decision(wb,row,"reopen",file_ids=[row["files"][-1]["id"]])
    assert row["state"]=="returned" and row["rounds"][0]["accept"]==accepted


def test_native_backup_snapshot_retains_issued_package_and_can_continue_signoff(wb,tmp_path):
    _,package,row=seed(wb)
    row=submit(wb,row,package)
    from finance_receipts.backup.sqlite_snapshot import create_staging_snapshot
    from finance_receipts.backup.verify import verify_restored_truth
    from finance_receipts.persistence.database import create_engine_for_root
    from finance_receipts.archive.package import PackageService
    restored=tmp_path/'restored'
    snapshot=create_staging_snapshot(wb.root,restored)
    snapshot.close()
    verification=verify_restored_truth(restored)
    try: assert verification.ok,verification.errors
    finally: verification.close()
    # Restore verified snapshot layout into a separate live data root.
    import shutil
    recovered=tmp_path/'recovered'
    recovered.mkdir()
    manifest=json.loads(snapshot.manifest_path.read_text(encoding='utf-8'))
    shutil.copyfile(snapshot.database_path,recovered/'finance_receipts.sqlite3')
    for artifact in manifest['artifacts']:
        destination=recovered/artifact['path']
        destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(restored/artifact['path'],destination)
    engine=create_engine_for_root(recovered)
    service=HandoverService(PackageService(engine,recovered))
    try:
        after=service.detail(row["id"])
        assert after["current"] and after["rounds"]==row["rounds"]
        latest=service.command(row["id"],dict(action="receive",key=str(uuid4()),version=row["version"],round=1,
            person="恢复后核对人",occurred_on="2026-08-31",note="恢复后核对当时交付的资料",
            file_ids=[row["files"][0]["id"]]),"admin")
        assert latest["state"]=="received"
        fid=row["rounds"][0]["package_file"]["id"]
        assert service.file(row["id"],fid)==HandoverService(wb.app.state.package_service).file(row["id"],fid)
    finally: engine.dispose()


@pytest.mark.parametrize("operation", ["create", "upload", "submit"])
def test_storage_failure_returns_retry_guidance_rolls_back_and_retries_once(wb, monkeypatch, operation):
    from finance_receipts.audit.service import AuditStore
    from sqlalchemy.exc import OperationalError
    _, package, row = seed(wb)
    service = HandoverService(wb.app.state.package_service)
    before = service.detail(row["id"])
    body = dict(csrf_token=token(wb), key=str(uuid4()), action=operation, response_mode="json",
                version=row["version"], round=0, note="测试存储故障后重试")
    path = f"/handovers/{row['id']}/action"
    kwargs = {}
    if operation == "create":
        path = "/handovers"
        body.update(period="2026-09", recipient="测试接收人")
    elif operation == "upload":
        kwargs["files"] = {"file": ("retry.txt", b"Synthetic retry evidence", "text/plain")}
    else:
        body.update(package_id=package["package_id"], manifest_sha256=package["manifest_sha256"],
                    person="测试交付人", occurred_on="2026-08-31", channel="测试交付")

    def counts():
        with Session(wb.engine) as session:
            return tuple(session.scalar(select(func.count()).select_from(model))
                         for model in (MonthlyHandover, HandoverFile, HandoverEvent, AuditEvent))

    baseline = counts()

    def fail(*args, **kwargs):
        raise OperationalError("SENSITIVE_TEST_SQL", {}, RuntimeError("database or disk is full"))

    with monkeypatch.context() as patch:
        patch.setattr(AuditStore, "append", fail)
        response = wb.client.post(path, data=body, **kwargs)
    assert response.status_code == 503
    assert "刷新查看是否已保存" in response.json()["detail"]
    assert "SENSITIVE_TEST_SQL" not in response.text
    assert service.detail(row["id"]) == before
    assert counts() == baseline
    first = wb.client.post(path, data=body, **kwargs)
    assert first.status_code == 200, first.text
    committed = counts()
    retried = wb.client.post(path, data=body, **kwargs)
    assert retried.status_code == 200 and retried.json() == first.json()
    assert counts() == committed


@pytest.mark.parametrize("method, suffix", [
    ("listing", "list"), ("for_period", "entry"), ("detail", "detail"),
    ("detail", "record"), ("file", "file"), ("archive", "archive"), ("Session", "packages"),
])
def test_read_storage_failure_returns_safe_guidance(wb, monkeypatch, method, suffix):
    from sqlalchemy.exc import OperationalError
    _, _, row = seed(wb)
    base = f"/handovers/{row['id']}"
    path = {"list": "/handovers", "entry": "/handover?period=2026-08", "detail": base,
            "record": base + "/record", "file": base + "/files/" + row["files"][0]["id"],
            "archive": base + "/archive", "packages": base}[suffix]

    def fail(*args, **kwargs):
        raise OperationalError("SENSITIVE_TEST_SQL", {}, RuntimeError("database is locked"))

    if method == "Session":
        from finance_receipts.api import routes_handover
        monkeypatch.setattr(routes_handover, method, fail)
    else:
        monkeypatch.setattr(HandoverService, method, fail)
    response = wb.client.get(path)
    assert response.status_code == 503
    assert "SENSITIVE_TEST_SQL" not in response.text
    assert "联系维护人员" in response.json()["detail"]
