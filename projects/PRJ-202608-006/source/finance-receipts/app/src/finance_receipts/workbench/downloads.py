"""Bounded all-or-nothing delivery ZIP from verified package truth."""
from hashlib import sha256
from io import BytesIO
import json
import uuid
import zipfile
from sqlalchemy.orm import Session
from finance_receipts.persistence.models import ExportPackage, validate_controlled_relative_path
from finance_receipts.archive.ledger import validate_period
from finance_receipts.archive.package import ManifestItem, package_csv_bytes
from finance_receipts.workbench.evidence import read_bounded, EvidenceReader, EvidenceUnavailable

MAX_DELIVERY_BYTES=128*1024*1024

def delivery_zip(package_service, package_id):
    if str(uuid.UUID(package_id))!=package_id:
        raise LookupError("package missing")
    with Session(package_service.engine) as session:
        package=session.get(ExportPackage,package_id)
        if package is None:
            raise LookupError("package missing")
        period=validate_period(package.period)
        relative=f"exports/final/{period}/{package_id}"
        if package.status!="COMPLETED" or package.path!=relative:
            raise EvidenceUnavailable("package incomplete")
        manifest_digest=package.manifest_sha256
    root=package_service.data_root
    manifest_bytes=read_bounded(root,relative+"/manifest.json",4*1024*1024,manifest_digest)
    manifest=json.loads(manifest_bytes)
    marker=json.loads(read_bounded(root,relative+"/.package-complete.json",1024*1024))
    entries=marker["files"]
    if not isinstance(entries,list) or not 1<=len(entries)<=1002 or not manifest["items"]:
        raise EvidenceUnavailable("package exceeds download limit")
    items=tuple(ManifestItem(**item) for item in manifest["items"])
    csv_bytes=package_csv_bytes(items)
    # Only the DB-anchored manifest can authorize returned bytes. The mutable
    # completion marker and live tree checks remain additional consistency checks.
    expected_digests={item.relative_evidence_path:item.original_sha256 for item in items}
    expected_digests.update({"manifest.json":manifest_digest,"receipts.csv":sha256(csv_bytes).hexdigest()})
    if len(expected_digests)!=len(items)+2 or len(entries)!=len(expected_digests) or {entry["path"] for entry in entries}!=set(expected_digests):
        raise EvidenceUnavailable("package file set differs")
    total=0
    for entry in entries:
        path=validate_controlled_relative_path(entry["path"])
        size=(root/relative/path).lstat().st_size
        if size>25*1024*1024:
            raise EvidenceUnavailable("package file exceeds limit")
        total+=size
    if total>MAX_DELIVERY_BYTES or not package_service.is_consumable(package_id):
        raise EvidenceUnavailable("package unavailable")
    output=BytesIO()
    with zipfile.ZipFile(output,"w",compression=zipfile.ZIP_DEFLATED) as delivery:
        actual_total=0
        for entry in entries:
            path=entry["path"]
            # Reuse immutable manifest bytes already checked against the database;
            # verify each other actual member against its authoritative expectation.
            body=manifest_bytes if path=="manifest.json" else read_bounded(root,relative+"/"+path,min(25*1024*1024,MAX_DELIVERY_BYTES-actual_total),expected_digests[path])
            if path=="receipts.csv" and body!=csv_bytes:
                raise EvidenceUnavailable("CSV differs from manifest projection")
            actual_total+=len(body)
            if actual_total>MAX_DELIVERY_BYTES:
                raise EvidenceUnavailable("package exceeds download limit")
            delivery.writestr(path,body)
        for item in manifest["items"]:
            original,_=EvidenceReader(package_service.engine,root).original(item["receipt_id"])
            if sha256(original).hexdigest()!=item["original_sha256"]:
                raise EvidenceUnavailable("original changed")
    if not package_service.is_consumable(package_id):
        raise EvidenceUnavailable("package became stale")
    return output.getvalue(),f"receipts-{period}-{package_id}.zip"
