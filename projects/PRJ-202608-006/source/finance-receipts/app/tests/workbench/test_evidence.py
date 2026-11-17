from hashlib import sha256
from io import BytesIO
import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session
from finance_receipts.persistence.models import Receipt, ReceiptSource

def test_wb04_original_raster_auth_hash_and_pages(wb):
    result = wb.accept()
    rid = result.receipt.id
    assert wb.client.get(f"/receipts/{rid}/pages/1").status_code == 401
    wb.login()
    response = wb.client.get(f"/receipts/{rid}/pages/1")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert Image.open(BytesIO(response.content)).format == "PNG"
    assert wb.client.get(f"/receipts/{rid}/pages/0").status_code == 422
    assert wb.client.get(f"/receipts/{rid}/pages/2").status_code == 404
    assert wb.client.get("/receipts/00000000-0000-0000-0000-000000000000/pages/1").status_code == 404
    result.evidence_path.write_bytes(b"changed synthetic bytes")
    assert wb.client.get(f"/receipts/{rid}/pages/1").status_code == 409

def test_wb04_image_raster_exact_pixels_and_escaped_source(wb):
    out = BytesIO()
    Image.new("RGB", (20, 15), (23, 107, 135)).save(out, format="PNG")
    result = wb.accept(out.getvalue(), "image.png")
    with Session(wb.engine) as s:
        s.scalar(select(ReceiptSource)).source_name = "<script>alert(1)</script>.png"
        s.commit()
    wb.login()
    response = wb.client.get(f"/receipts/{result.receipt.id}/pages/1")
    assert response.status_code == 200
    assert Image.open(BytesIO(response.content)).getpixel((0, 0)) == (23, 107, 135)
    assert "<script>alert(1)</script>" not in wb.client.get("/").text


def test_wb04_returned_bytes_rehashed_after_initial_verify(wb, monkeypatch):
    from finance_receipts.ingest.evidence_store import EvidenceStore
    result=wb.accept()
    wb.login()
    original=EvidenceStore.verify
    def change_after_verify(self,*args):
        path=original(self,*args)
        path.write_bytes(b"tampered-after-verify")
        return path
    monkeypatch.setattr(EvidenceStore,"verify",change_after_verify)
    assert wb.client.get(f"/receipts/{result.receipt.id}/pages/1").status_code==409


def test_wb04_reparse_inspection_rejected_without_traversal(wb, monkeypatch):
    import finance_receipts.ingest.evidence_store as evidence
    result=wb.accept()
    wb.login()
    existing=evidence._has_windows_reparse_attribute
    monkeypatch.setattr(evidence,"_has_windows_reparse_attribute",lambda path: path==result.evidence_path or existing(path))
    assert wb.client.get(f"/receipts/{result.receipt.id}/pages/1").status_code==409
