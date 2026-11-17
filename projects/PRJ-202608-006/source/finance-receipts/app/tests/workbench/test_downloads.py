"""Fix1: returned ZIP bytes, not a mutable marker, must match package truth."""
from hashlib import sha256
from io import BytesIO
import json
import zipfile

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finance_receipts.persistence.models import AuditEvent, ExportPackage, LedgerEntry, Receipt, ReviewVersion
from finance_receipts.workbench.evidence import EvidenceReader
from wb_helpers import token


CSV_HEADER = "receipt_id,confirmed_revision,original_sha256,relative_evidence_path,document_kind,period,total_fen,currency\n"


def build_delivery(wb):
    rid, _ = wb.review()
    wb.login()
    assert wb.confirm(rid).status_code == 303
    response = wb.client.post("/archive/2026-08/build", data={"csrf_token": token(wb), "confirm_password": "correct"})
    assert response.status_code == 201
    built = response.json()
    final = wb.root / built["path"]
    manifest_bytes = (final / "manifest.json").read_bytes()
    return rid, built, final, manifest_bytes, json.loads(manifest_bytes)


def expected_csv(item):
    # Independent literal schema/values: this synthetic workflow confirms FIELDS.
    return (CSV_HEADER + f"{item['receipt_id']},{item['confirmed_revision']},{item['original_sha256']},{item['relative_evidence_path']},ordinary_invoice,2026-08,1130,CNY\n").encode("utf-8")


def database_truth(wb, rid, package_id):
    with Session(wb.engine) as session:
        receipt = session.get(Receipt, rid)
        package = session.get(ExportPackage, package_id)
        entry = session.scalar(select(LedgerEntry).where(LedgerEntry.receipt_id == rid))
        return (receipt.sha256, receipt.byte_size, receipt.state, receipt.row_version,
                entry.period, entry.document_kind, entry.confirmed_revision,
                package.status, package.path, package.manifest_sha256,
                session.scalar(select(func.count()).select_from(ReviewVersion)),
                session.scalar(select(func.count()).select_from(AuditEvent)))


def test_fix1_positive_zip_matches_database_manifest_and_literal_csv(wb):
    rid, built, final, manifest_bytes, manifest = build_delivery(wb)
    item = manifest["items"][0]
    before = database_truth(wb, rid, built["package_id"])
    response = wb.client.get(f"/packages/{built['package_id']}/download")
    assert response.status_code == 200
    with zipfile.ZipFile(BytesIO(response.content)) as delivery:
        assert len(delivery.namelist()) == 3
        assert set(delivery.namelist()) == {"manifest.json", "receipts.csv", item["relative_evidence_path"]}
        assert delivery.read("manifest.json") == manifest_bytes
        assert sha256(delivery.read("manifest.json")).hexdigest() == before[9]
        assert sha256(delivery.read(item["relative_evidence_path"])).hexdigest() == item["original_sha256"] == before[0]
        assert delivery.read("receipts.csv") == expected_csv(item) == (final / "receipts.csv").read_bytes()
    assert database_truth(wb, rid, built["package_id"]) == before


@pytest.mark.parametrize("member", ["original", "manifest", "csv"])
def test_fix1_cached_marker_cannot_authorize_different_zip_bytes(wb, tmp_path, monkeypatch, member):
    rid, built, final, manifest_bytes, manifest = build_delivery(wb)
    package_id = built["package_id"]
    item = manifest["items"][0]
    relative = {"original": item["relative_evidence_path"], "manifest": "manifest.json", "csv": "receipts.csv"}[member]
    target = final / relative
    trusted_bytes = target.read_bytes()
    poison = {"original": b"SYNTHETIC REVIEW: not the manifest-declared original",
              "manifest": json.dumps({**manifest, "period": "2099-01"}, sort_keys=True, separators=(",", ":")).encode(),
              "csv": b"synthetic,wrong,csv\n"}[member]
    marker_path = final / ".package-complete.json"
    marker_bytes = marker_path.read_bytes()
    marker = json.loads(marker_bytes)
    for entry in marker["files"]:
        if entry["path"] == relative:
            entry["sha256"] = sha256(poison).hexdigest()
    marker_path.write_bytes(json.dumps(marker, sort_keys=True, separators=(",", ":")).encode())

    service = wb.app.state.package_service
    real_consumable = service.is_consumable
    real_original = EvidenceReader.original
    checks = []
    before = database_truth(wb, rid, package_id)

    def switch_after_real_validation(value):
        if not checks:
            marker_path.write_bytes(marker_bytes)
        valid = real_consumable(value)
        checks.append(valid)
        if len(checks) == 1:
            target.write_bytes(poison)
        return valid

    def restore_before_real_original_read(reader, receipt_id):
        target.write_bytes(trusted_bytes)
        return real_original(reader, receipt_id)

    monkeypatch.setattr(service, "is_consumable", switch_after_real_validation)
    monkeypatch.setattr(EvidenceReader, "original", restore_before_real_original_read)
    response = wb.client.get(f"/packages/{package_id}/download")
    returned = {}
    if response.status_code == 200:
        (tmp_path / "returned.zip").write_bytes(response.content)
        with zipfile.ZipFile(BytesIO(response.content)) as delivery:
            returned = {name: sha256(delivery.read(name)).hexdigest() for name in delivery.namelist()}
    (tmp_path / "result.json").write_text(json.dumps({
        "member": member, "status": response.status_code, "real_consumability_checks": checks,
        "database_manifest_sha256": before[9], "expected_member_sha256": sha256(trusted_bytes).hexdigest(),
        "returned_sha256": returned, "method": "controlled timing; unchanged hash/read functions and real validators",
    }, indent=2), encoding="utf-8")
    assert database_truth(wb, rid, package_id) == before
    assert checks and all(checks)
    if member == "manifest" and response.status_code == 200:
        # Reusing the already DB-verified immutable bytes is also safe.
        assert returned["manifest.json"] == before[9]
        assert returned[item["relative_evidence_path"]] == item["original_sha256"]
        assert returned["receipts.csv"] == sha256(expected_csv(item)).hexdigest()
    else:
        assert response.status_code == 409
        assert not response.content.startswith(b"PK")
        assert response.headers["content-type"] != "application/zip"
    # Only the timing seam writes files; the download never repairs a detected mismatch.
    assert target.read_bytes() == (poison if len(checks) == 1 else trusted_bytes)
