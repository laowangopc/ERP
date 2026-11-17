from hashlib import sha256
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from finance_receipts.persistence.models import Receipt, ReceiptSource, Job, ReviewVersion
from finance_receipts.ingest.service import IngestService
from support import csrf, pdf_bytes
from wb_helpers import token as session_token

def upload(wb, name="receipt.pdf", body=None, mime="application/pdf", token=None):
    return wb.client.post("/receipts/upload", data={"csrf_token": token or session_token(wb)}, files={"file": (name, body if body is not None else pdf_bytes(), mime)})

def test_wb02_upload_provenance_duplicate_no_overwrite_and_rescan(wb):
    wb.login()
    body = pdf_bytes()
    response = upload(wb, body=body)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/receipts/")
    assert upload(wb, body=body).status_code == 303
    assert upload(wb, body=pdf_bytes("different")).status_code == 303
    with Session(wb.engine) as s:
        assert s.scalar(select(func.count()).select_from(Receipt)) == 2
        assert s.scalar(select(func.count()).select_from(ReceiptSource)) == 3
        assert s.scalar(select(func.count()).select_from(Job)) == 2
        receipt = s.scalar(select(Receipt).where(Receipt.sha256 == sha256(body).hexdigest()))
        assert (wb.root / receipt.evidence_path).read_bytes() == body
    paths = list((wb.root / "inbox").glob("*/receipt.pdf"))
    assert len(paths) == 3
    ingester = IngestService(inbox=wb.root / "inbox", data_root=wb.root, engine=wb.engine, sleeper=lambda _: None)
    ingester.accept(paths[0])
    with Session(wb.engine) as s:
        assert s.scalar(select(func.count()).select_from(ReceiptSource)) == 3

def test_wb03_upload_boundaries(wb):
    wb.login()
    for name, mime in (("../escape.pdf", "application/pdf"), ("C:escape.pdf", "application/pdf"), ("receipt.pdf", "text/html")):
        assert upload(wb, name=name, mime=mime).status_code == 422
    assert upload(wb, token="forged").status_code == 403
    assert upload(wb, body=b"x" * (25 * 1024 * 1024 + 1)).status_code == 413
    assert wb.client.post("/receipts/upload", content=b"bad", headers={"content-type":"multipart/form-data"}).status_code in (400, 422)
    with Session(wb.engine) as s:
        assert s.scalar(select(func.count()).select_from(Receipt)) == 0
        assert s.scalar(select(func.count()).select_from(ReviewVersion)) == 0


def test_wb03_chunked_and_misdeclared_upload_bounded_before_multipart(wb):
    import asyncio
    from finance_receipts.security.session import SESSION_COOKIE_NAME
    wb.login()
    for declared in (None,b"1"):
        messages=[{"type":"http.request","body":b"x"*(26*1024*1024),"more_body":True},{"type":"http.request","body":b"never-consumed","more_body":False}]
        sent=[]
        consumed=0
        async def receive():
            nonlocal consumed
            consumed+=1
            return messages.pop(0)
        async def send(message):
            sent.append(message)
        headers=[(b"host",b"127.0.0.1"),(b"cookie",(SESSION_COOKIE_NAME+"="+wb.client.cookies.get(SESSION_COOKIE_NAME)).encode()),(b"content-type",b"multipart/form-data; boundary=unused")]
        if declared:
            headers.append((b"content-length",declared))
        scope={"type":"http","asgi":{"version":"3.0","spec_version":"2.4"},"http_version":"1.1","method":"POST","scheme":"http","path":"/receipts/upload","raw_path":b"/receipts/upload","query_string":b"","root_path":"","headers":headers,"client":("127.0.0.1",54444),"server":("127.0.0.1",80)}
        asyncio.run(wb.app(scope,receive,send))
        assert sent[0]["status"]==413 and consumed==1
    with Session(wb.engine) as session:
        assert session.scalar(select(Receipt)) is None
