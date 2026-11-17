"""Read-only restored business checks and isolated, non-published monthly copies.

This never instantiates RuntimeService, migrates a DB, obtains a credential or
uses PackageService's publication capability. Source locks are retained through
the final verification; every output is created under a held native directory.
"""
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from finance_receipts.archive.ledger import validate_document_kind, validate_period
from finance_receipts.archive.package import PackageService, package_csv_bytes
from finance_receipts.backup.sqlite_snapshot import (
    DATABASE_RELATIVE_PATH, MANIFEST_FILENAME, MAX_MANIFEST_BYTES,
    SnapshotIntegrityError, _existing_absolute_directory, _is_same_or_within,
    _write_new_synced_file, create_owned_child, lock_path, read_bounded_stable_file,
)
from finance_receipts.backup.verify import _enumerate_tree, verify_restored_truth
from finance_receipts.backup.versions import database_migrations
from finance_receipts.domain.schemas import ReceiptFields
from finance_receipts.ingest.file_validation import MAX_FILE_BYTES
from finance_receipts.persistence.models import LedgerEntry, Receipt, ReviewVersion


_KNOWN_REVISIONS = {"0001_stage0_schema", "0002_runtime_checkpoints", "0003_checkpoint_invariants", "0004_monthly_handovers", "0005_receipt_adjustments"}
_REHEARSAL_FINAL_HOOK = lambda _source, _output: None


@dataclass(frozen=True)
class RestoredBusinessReport:
    integrity_ok: bool
    business_ok: bool
    database_migrations: tuple[str, ...] = ()
    application_version: str | None = None
    legacy_metadata: bool = False
    errors: tuple[str, ...] = ()

    @property
    def ok(self):
        return self.integrity_ok and self.business_ok and not self.errors


@dataclass(frozen=True)
class RebuiltMonthlyPackage:
    period: str
    path: Path
    manifest_sha256: str
    item_count: int


@dataclass(frozen=True)
class RestoreRehearsalResult:
    business: RestoredBusinessReport
    packages: tuple[RebuiltMonthlyPackage, ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def ok(self):
        return self.business.ok and not self.errors


def _connect_readonly(database):
    connection = sqlite3.connect(database.as_uri()+"?mode=ro&immutable=1", uri=True)
    connection.execute("PRAGMA query_only=ON")
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


@contextmanager
def _readonly_engine(root):
    database = root / DATABASE_RELATIVE_PATH
    engine = create_engine("sqlite+pysqlite://", creator=lambda: _connect_readonly(database), poolclass=NullPool)
    try:
        yield engine
    finally:
        engine.dispose()


def _business_locked(root, engine):
    manifest = json.loads(read_bounded_stable_file(root, root/MANIFEST_FILENAME,
                        label="restore business manifest", max_bytes=MAX_MANIFEST_BYTES))
    with closing(_connect_readonly(root/DATABASE_RELATIVE_PATH)) as connection:
        if connection.execute("PRAGMA foreign_key_check").fetchone():
            raise SnapshotIntegrityError("restored business foreign keys are invalid")
        revisions = database_migrations(connection)
        if len(revisions) != 1 or revisions[0] not in _KNOWN_REVISIONS:
            raise SnapshotIntegrityError("restored business schema is unsupported; no migration performed")
        if revisions[0] != "0001_stage0_schema":
            # Share the actual runtime's read-only checkpoint invariants without
            # entering its listener, scanner, worker or credential initialization.
            from finance_receipts.runtime.service import _validate_checkpoint_links
            _validate_checkpoint_links(connection, revisions[0], root)
    with Session(engine) as session:
        for entry in session.scalars(select(LedgerEntry)).all():
            validate_period(entry.period)
            validate_document_kind(entry.document_kind)
            receipt = session.get(Receipt, entry.receipt_id)
            latest = session.scalar(select(ReviewVersion).where(ReviewVersion.receipt_id==entry.receipt_id)
                                    .order_by(ReviewVersion.revision.desc()).limit(1))
            if (receipt is None or receipt.state != "CONFIRMED" or latest is None
                    or latest.decision != "CONFIRMED" or latest.revision != entry.confirmed_revision):
                raise SnapshotIntegrityError("restored ledger does not reference the current human confirmation")
            fields = ReceiptFields.model_validate_json(latest.fields_json)
            amounts = json.loads(entry.amounts_json)
            if (type(amounts) is not dict or set(amounts) != {"total_fen", "currency"}
                    or type(amounts["total_fen"]) is not int
                    or amounts != {"total_fen": fields.total_fen, "currency": fields.currency}):
                raise SnapshotIntegrityError("restored ledger amounts disagree with confirmed fields")
        session.rollback()
    return RestoredBusinessReport(True, True, tuple(revisions),
        manifest.get("application_version"), "application_version" not in manifest)


def verify_restored_business(restored_root: Path) -> RestoredBusinessReport:
    try:
        root = _existing_absolute_directory(Path(restored_root), "restored root")
        with verify_restored_truth(root) as truth:
            if not truth.ok:
                return RestoredBusinessReport(False, False, errors=("restored integrity verification failed",))
            with _readonly_engine(root) as engine:
                report = _business_locked(root, engine)
            with verify_restored_truth(root) as final:
                if not final.ok:
                    raise SnapshotIntegrityError("restored truth changed during business verification")
            return report
    except (ValueError, RuntimeError, OSError, sqlite3.Error, SQLAlchemyError):
        return RestoredBusinessReport(False, False, errors=("restored business verification failed",))


def _periods(values):
    if type(values) not in {list, tuple} or not 0 <= len(values) <= 120:
        raise ValueError("select zero to 120 explicit months for restore rehearsal")
    periods = tuple(validate_period(value) for value in values)
    if len(set(periods)) != len(periods):
        raise ValueError("restore rehearsal months must be unique")
    return periods


def _output_root(root, output):
    target = _existing_absolute_directory(Path(output), "rehearsal output root")
    if _is_same_or_within(root, target) or _is_same_or_within(target, root):
        raise ValueError("rehearsal output must not overlap restored truth")
    if any(target.iterdir()):
        raise ValueError("rehearsal output must be an existing new empty directory")
    return target


def _lock_ancestry(stack, path):
    locks = []
    for ancestor in (*reversed(path.parents), path):
        locks.append(stack.enter_context(lock_path(ancestor, label="rehearsal directory ancestry",
                            directory=True, allow_write_share=True)))
    return locks[-1]


def _directory_identity(path):
    metadata = path.lstat()
    return metadata.st_dev, metadata.st_ino


def rebuild_restored_months(restored_root: Path, output_root: Path, periods) -> RestoreRehearsalResult:
    selected = _periods(periods)
    root = _existing_absolute_directory(Path(restored_root), "restored root")
    output = _output_root(root, output_root)
    source_identity, output_identity = _directory_identity(root), _directory_identity(output)
    failed = RestoredBusinessReport(False, False, errors=("restored business verification failed",))
    try:
        with ExitStack() as stack:
            _lock_ancestry(stack, root)
            output_lock = _lock_ancestry(stack, output)
            if (_directory_identity(root) != source_identity
                    or _directory_identity(output) != output_identity):
                raise SnapshotIntegrityError("rehearsal source or output changed after preflight")
            _output_root(root, output)
            truth = stack.enter_context(verify_restored_truth(root))
            if not truth.ok:
                return RestoreRehearsalResult(failed, errors=("restored integrity verification failed",))
            engine = stack.enter_context(_readonly_engine(root))
            business = _business_locked(root, engine)
            service = PackageService(engine, root)
            previews = [service.preview(period) for period in selected]
            if any(not preview.is_valid or not preview.items for preview in previews):
                return RestoreRehearsalResult(business, errors=("monthly preview is blocked or empty; no output created",))
            # No write occurs before all requested months pass the normal preview.
            directory_locks = {"": output_lock}
            expected_files = {}
            def directory(relative):
                cursor = Path()
                for part in relative.parts:
                    parent = cursor.as_posix() if cursor.parts else ""
                    cursor = cursor/part
                    key = cursor.as_posix()
                    if key not in directory_locks:
                        owned = create_owned_child(directory_locks[parent], output/cursor,
                            label="rehearsal owned directory", directory=True)
                        stack.callback(owned.close)
                        directory_locks[key] = owned
                return directory_locks[cursor.as_posix() if cursor.parts else ""]
            def write(relative, body):
                parent = directory(relative.parent)
                owned = _write_new_synced_file(output/relative, body, parent)
                identity = owned.current_identity()
                owned.close()
                locked = stack.enter_context(lock_path(output/relative,
                    label="rehearsal completed file", directory=False,
                    allow_write_share=False, read_content=True))
                if locked.current_identity() != identity:
                    raise SnapshotIntegrityError("rehearsal output identity changed after write")
                expected_files[relative.as_posix()] = sha256(body).hexdigest()
            packages = []
            for preview in previews:
                package_id = str(uuid4())
                relative = Path(preview.period)/package_id
                directory(relative)
                for item in preview.items:
                    with Session(engine) as session:
                        receipt = session.get(Receipt, item.receipt_id)
                        source = receipt.evidence_path
                        size = receipt.byte_size
                    body = read_bounded_stable_file(root, root/source,
                                label="restored package evidence", max_bytes=MAX_FILE_BYTES)
                    if len(body) != size or sha256(body).hexdigest() != item.original_sha256:
                        raise SnapshotIntegrityError("restored package evidence changed")
                    write(relative/Path(item.relative_evidence_path), body)
                write(relative/"receipts.csv", package_csv_bytes(preview.items))
                manifest = {"items": [asdict(item) for item in preview.items],
                    "package_id": package_id, "period": preview.period,
                    "schema_version": "finance-monthly-package/v1"}
                body = json.dumps(manifest, ensure_ascii=False, allow_nan=False,
                                  sort_keys=True, separators=(",", ":")).encode("utf-8")
                write(relative/"manifest.json", body)
                packages.append(RebuiltMonthlyPackage(preview.period, output/relative,
                                    sha256(body).hexdigest(), len(preview.items)))
            receipt = {"schema_version": "finance-restore-rehearsal/v1", "published": False,
                "source_manifest_sha256": sha256(read_bounded_stable_file(root, root/MANIFEST_FILENAME,
                    label="restore source manifest", max_bytes=MAX_MANIFEST_BYTES)).hexdigest(),
                "packages": [{"period": item.period,"path": item.path.relative_to(output).as_posix(),
                    "manifest_sha256": item.manifest_sha256,"item_count": item.item_count} for item in packages]}
            write(Path("rehearsal.json"), json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("utf-8"))
            _REHEARSAL_FINAL_HOOK(root, output)
            with verify_restored_truth(root) as final:
                if not final.ok:
                    raise SnapshotIntegrityError("restored truth changed during rehearsal")
            for owned in directory_locks.values():
                owned.recheck()
            actual, actual_directories, _ = _enumerate_tree(output)
            if actual != set(expected_files) or actual_directories != set(directory_locks)-{""}:
                raise SnapshotIntegrityError("rehearsal output tree changed")
            for relative, digest in expected_files.items():
                if sha256(read_bounded_stable_file(output,output/relative,
                    label="rehearsal final output",max_bytes=max(MAX_FILE_BYTES,MAX_MANIFEST_BYTES))).hexdigest()!=digest:
                    raise SnapshotIntegrityError("rehearsal output bytes changed")
            output_lock.recheck()
            return RestoreRehearsalResult(business, tuple(packages))
    except (ValueError, RuntimeError, OSError, sqlite3.Error, SQLAlchemyError):
        # Partial outputs are retained for inspection, never deleted or promoted.
        return RestoreRehearsalResult(failed, errors=("restore rehearsal failed; any partial output is unverified",))
