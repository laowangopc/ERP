import csv
import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import uuid
import warnings

from argon2 import PasswordHasher
import pytest
from sqlalchemy import Engine, event, func, select
from sqlalchemy.orm import Session
from starlette.exceptions import StarletteDeprecationWarning

with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message="Using `httpx` with `starlette.testclient` is deprecated.*",
        category=StarletteDeprecationWarning,
    )
    from starlette.testclient import TestClient

from finance_receipts.archive import package as package_module
from finance_receipts.archive.ledger import LedgerService
from finance_receipts.archive.package import PackageBlocked, PackageService
from finance_receipts.domain.enums import ReceiptState
from finance_receipts.persistence.models import (
    AuditEvent,
    ExportPackage,
    LedgerEntry,
    Receipt,
    ReviewVersion,
)

from conftest import SeededReceipt, seed_receipt


PACKAGE_ID = "00000000-0000-4000-8000-000000000009"
MANIFEST_FIELDS = [
    "receipt_id",
    "confirmed_revision",
    "original_sha256",
    "relative_evidence_path",
    "document_kind",
    "period",
    "total_fen",
    "currency",
]


def test_fix1_shared_csv_projection_preserves_utf8_quotes_lf_and_column_order():
    item = package_module.ManifestItem(
        receipt_id="receipt-1", confirmed_revision=2, original_sha256="ab" * 32,
        relative_evidence_path='evidence/原件,"一".pdf', document_kind="transport",
        period="2026-08", total_fen=12345, currency="CNY",
    )
    header = "receipt_id,confirmed_revision,original_sha256,relative_evidence_path,document_kind,period,total_fen,currency\n"
    expected = header + 'receipt-1,2,' + 'ab' * 32 + ',"evidence/原件,""一"".pdf",transport,2026-08,12345,CNY\n'
    assert package_module.package_csv_bytes((item,)) == expected.encode("utf-8")
    assert package_module.package_csv_bytes(()) == header.encode("utf-8")


class FakeCredentials:
    def __init__(self) -> None:
        self.values = {
            "session-signing-key": "test-signing-key-" + "x" * 48,
            "admin-password-hash": PasswordHasher(
                time_cost=1, memory_cost=1024, parallelism=1
            ).hash("correct"),
        }

    def get_secret(self, account: str) -> str:
        return self.values[account]


def _assign(engine: Engine, receipt: SeededReceipt, *, period: str = "2026-08") -> None:
    LedgerService(engine).assign(
        receipt.id,
        period=period,
        document_kind=str(receipt.fields["document_kind"]),
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )


def _builder(engine: Engine, data_root: Path, **kwargs) -> PackageService:
    return PackageService(engine, data_root, id_factory=lambda: PACKAGE_ID, **kwargs)


def _build_for_test(service: PackageService, period: str = "2026-08"):
    session_binding = "test-session-binding-0001"
    capability = service._mint_after_web_reconfirmation(
        period=period,
        session_binding=session_binding,
        actor="admin",
    )
    return service.publish_with_capability(
        capability,
        period=period,
        session_binding=session_binding,
    )


def _assert_collision_truth(
    engine: Engine, data_root: Path, packager: PackageService
) -> None:
    final = packager.final_root / "2026-08" / PACKAGE_ID
    building = packager.building_root / PACKAGE_ID
    assert os.path.lexists(final)
    assert building.is_dir()
    assert (building / "manifest.json").is_file()
    with Session(engine) as session:
        package = session.get(ExportPackage, PACKAGE_ID)
        failed = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.object_id == PACKAGE_ID,
                AuditEvent.action == "package.failed",
            )
        )
        collisions = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.object_id == PACKAGE_ID,
                AuditEvent.action == "package.collision",
            )
        )
    assert package is not None
    assert package.status == "PUBLISHING"
    assert package.path == f"exports/final/2026-08/{PACKAGE_ID}"
    assert failed == 0
    assert collisions == 1


def _assert_no_final_failed_truth(engine: Engine, data_root: Path) -> None:
    with Session(engine) as session:
        packages = session.scalars(select(ExportPackage)).all()
        failed = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "package.failed")
        )
    for package in packages:
        final = data_root / "exports" / "final" / package.period / package.id
        assert not (package.status == "FAILED" and os.path.lexists(final))
    assert failed == 0


def _assert_retained_intervention(
    engine: Engine,
    packager: PackageService,
    *,
    status: str,
    action: str = "package.intervention",
) -> None:
    building = packager.building_root / PACKAGE_ID
    assert building.is_dir()
    with Session(engine) as session:
        package = session.get(ExportPackage, PACKAGE_ID)
        actions = session.scalars(
            select(AuditEvent.action).where(AuditEvent.object_id == PACKAGE_ID)
        ).all()
    assert package is not None and package.status == status
    assert actions.count(action) == 1
    assert "package.failed" not in actions


def test_preview_lists_every_blocker_without_short_circuiting(
    engine: Engine, data_root: Path
) -> None:
    unconfirmed = seed_receipt(
        engine,
        data_root,
        state=ReceiptState.REVIEW_REQUIRED,
        decision=ReceiptState.REVIEW_REQUIRED,
        create_evidence=False,
    )
    missing = seed_receipt(engine, data_root, create_evidence=False)
    _assign(engine, missing)
    mismatched = seed_receipt(engine, data_root)
    _assign(engine, mismatched)
    (data_root / mismatched.evidence_path).write_bytes(b"tampered")
    no_ledger = seed_receipt(engine, data_root)

    preview = PackageService(engine, data_root).preview("2026-08")
    actual = {(item.receipt_id, item.code) for item in preview.blockers}

    assert not preview.is_valid
    assert actual == {
        (unconfirmed.id, "UNCONFIRMED"),
        (unconfirmed.id, "MISSING_EVIDENCE"),
        (unconfirmed.id, "NO_CURRENT_LEDGER_REVISION"),
        (missing.id, "MISSING_EVIDENCE"),
        (mismatched.id, "HASH_MISMATCH"),
        (no_ledger.id, "NO_CURRENT_LEDGER_REVISION"),
    }


def test_noncanonical_database_identity_is_blocked_before_package_path_construction(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    invalid_id = "../escape"
    invalid_evidence = b"synthetic invalid receipt identity"
    invalid_digest = sha256(invalid_evidence).hexdigest()
    invalid_path = (
        f"evidence/sha256/{invalid_digest[:2]}/{invalid_digest[2:4]}/{invalid_digest}"
    )
    evidence_target = data_root / invalid_path
    evidence_target.parent.mkdir(parents=True, exist_ok=True)
    evidence_target.write_bytes(invalid_evidence)
    with Session(engine) as session:
        session.add(
            Receipt(
                id=invalid_id,
                sha256=invalid_digest,
                byte_size=len(invalid_evidence),
                mime_type="application/pdf",
                evidence_path=invalid_path,
                state=ReceiptState.CONFIRMED.value,
                row_version=2,
            )
        )
        session.add(
            ReviewVersion(
                id=str(uuid.uuid4()),
                receipt_id=invalid_id,
                revision=1,
                fields_json=confirmed.fields,
                decision=ReceiptState.CONFIRMED.value,
                reviewed_at=datetime.now(timezone.utc),
                reviewer_id="admin",
            )
        )
        session.commit()
        session.add(
            LedgerEntry(
                id=str(uuid.uuid4()),
                receipt_id=invalid_id,
                confirmed_revision=1,
                period="2026-08",
                document_kind="transport",
                amounts_json={"currency": "CNY", "total_fen": 12_345},
            )
        )
        session.commit()

    preview = PackageService(engine, data_root).preview("2026-08")
    assert (invalid_id, "NO_CURRENT_LEDGER_REVISION") in {
        (blocker.receipt_id, blocker.code) for blocker in preview.blockers
    }
    assert all(item.receipt_id != invalid_id for item in preview.items)


def test_tc_exp_003_missing_evidence_preflight_allocates_and_publishes_nothing(
    engine: Engine, data_root: Path
) -> None:
    confirmed = seed_receipt(engine, data_root, create_evidence=False)
    _assign(engine, confirmed)
    packager = _builder(engine, data_root)

    with pytest.raises(PackageBlocked) as raised:
        _build_for_test(packager)

    assert [blocker.code for blocker in raised.value.preview.blockers] == [
        "MISSING_EVIDENCE"
    ]
    assert not (packager.final_root / "2026-08" / PACKAGE_ID).exists()
    assert not (packager.building_root / PACKAGE_ID).exists()
    with Session(engine) as session:
        package = session.get(ExportPackage, PACKAGE_ID)
        package_actions = session.scalars(
            select(AuditEvent.action).where(AuditEvent.object_id == PACKAGE_ID)
        ).all()
    assert package is None
    assert package_actions == []


def test_tc_exp_001_002_builds_canonical_manifest_csv_and_copied_evidence(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    packager = _builder(engine, data_root)

    result = _build_for_test(packager)

    assert result.status == "COMPLETED"
    assert result.path == Path("exports/final/2026-08") / PACKAGE_ID
    final = data_root / result.path
    manifest_bytes = (final / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    assert manifest_bytes == json.dumps(
        manifest,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    assert result.manifest_sha256 == sha256(manifest_bytes).hexdigest()
    assert list(manifest) == ["items", "package_id", "period", "schema_version"]
    assert list(manifest["items"][0]) == sorted(MANIFEST_FIELDS)
    assert manifest["items"][0] == {
        "receipt_id": confirmed.id,
        "confirmed_revision": confirmed.revision,
        "original_sha256": confirmed.sha256,
        "relative_evidence_path": f"evidence/{confirmed.id}/{confirmed.sha256}",
        "document_kind": "transport",
        "period": "2026-08",
        "total_fen": 12_345,
        "currency": "CNY",
    }
    copied = final / manifest["items"][0]["relative_evidence_path"]
    assert copied.read_bytes() == confirmed.evidence
    assert sha256(copied.read_bytes()).hexdigest() == confirmed.sha256

    csv_bytes = (final / "receipts.csv").read_bytes()
    assert csv_bytes == (
        "receipt_id,confirmed_revision,original_sha256,relative_evidence_path,document_kind,period,total_fen,currency\n"
        f"{confirmed.id},{confirmed.revision},{confirmed.sha256},evidence/{confirmed.id}/{confirmed.sha256},transport,2026-08,12345,CNY\n"
    ).encode("utf-8")
    csv_rows = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8"))))
    assert csv_bytes.startswith(",".join(MANIFEST_FIELDS).encode("utf-8"))
    assert len(csv_rows) == 1
    assert list(csv_rows[0]) == MANIFEST_FIELDS
    assert csv_rows[0]["receipt_id"] == confirmed.id
    assert csv_rows[0]["total_fen"] == "12345"
    assert "tax" not in csv_rows[0]
    assert "bookkeeping" not in csv_bytes.decode("utf-8").lower()
    completion_path = final / ".package-complete.json"
    completion = json.loads(completion_path.read_bytes())
    assert completion["package_id"] == PACKAGE_ID
    assert completion["period"] == "2026-08"
    assert completion["manifest_sha256"] == result.manifest_sha256
    assert packager.is_consumable(PACKAGE_ID) is True

    with Session(engine) as session:
        package = session.get(ExportPackage, PACKAGE_ID)
        completed = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "package.completed")
        )
    assert package is not None
    assert package.status == "COMPLETED"
    assert package.path == result.path.as_posix()
    assert package.manifest_sha256 == result.manifest_sha256
    assert completed == 1


def test_existing_final_is_never_clobbered_and_unrelated_build_is_preserved(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    packager = _builder(engine, data_root)
    existing = packager.final_root / "2026-08" / PACKAGE_ID
    existing.mkdir(parents=True)
    sentinel = existing / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    unrelated = packager.building_root / "00000000-0000-4000-8000-000000000008"
    unrelated.mkdir(parents=True)
    unrelated_sentinel = unrelated / "keep.txt"
    unrelated_sentinel.write_text("keep", encoding="utf-8")

    with pytest.raises(PackageBlocked, match="collision"):
        _build_for_test(packager)

    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert unrelated_sentinel.read_text(encoding="utf-8") == "keep"
    _assert_collision_truth(engine, data_root, packager)


def test_preview_to_publish_stale_state_is_rechecked_before_any_final_publish(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)

    def make_receipt_stale() -> None:
        from finance_receipts.persistence.models import Receipt

        with Session(engine) as session:
            receipt = session.get(Receipt, confirmed.id)
            assert receipt is not None
            receipt.state = ReceiptState.REVIEW_REQUIRED.value
            receipt.row_version += 1
            session.commit()

    packager = _builder(engine, data_root, before_finalize=make_receipt_stale)
    with pytest.raises(PackageBlocked, match="stale"):
        _build_for_test(packager)

    assert not (packager.final_root / "2026-08" / PACKAGE_ID).exists()
    _assert_retained_intervention(engine, packager, status="BUILDING")
    _assert_no_final_failed_truth(engine, data_root)


def test_original_is_rehashed_after_preview_and_tamper_never_reaches_final(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)

    def tamper_after_copy() -> None:
        (data_root / confirmed.evidence_path).write_bytes(b"tampered after preview")

    packager = _builder(engine, data_root, before_finalize=tamper_after_copy)
    with pytest.raises(PackageBlocked, match="evidence"):
        _build_for_test(packager)

    assert not (packager.final_root / "2026-08" / PACKAGE_ID).exists()
    _assert_retained_intervention(engine, packager, status="BUILDING")
    _assert_no_final_failed_truth(engine, data_root)


@pytest.mark.parametrize("failure_kind", ["copy", "write", "hash", "callback"])
def test_post_allocation_operational_failure_is_retained_and_retry_is_idempotent(
    engine: Engine,
    data_root: Path,
    confirmed: SeededReceipt,
    monkeypatch: pytest.MonkeyPatch,
    failure_kind: str,
) -> None:
    _assign(engine, confirmed)
    before_finalize = None
    if failure_kind == "copy":
        def fail_copy(_source: Path, _destination: Path) -> str:
            raise PackageBlocked("synthetic copy failure")

        monkeypatch.setattr(package_module, "_copy_and_hash", fail_copy)
    elif failure_kind == "write":
        def fail_write(_path: Path, _value: bytes) -> None:
            raise PackageBlocked("synthetic write failure")

        monkeypatch.setattr(package_module, "_write_exclusive_bytes", fail_write)
    elif failure_kind == "hash":
        def tamper_for_hash_failure() -> None:
            (data_root / confirmed.evidence_path).write_bytes(b"hash changed")

        before_finalize = tamper_for_hash_failure
    else:
        def fail_callback() -> None:
            raise RuntimeError("synthetic callback failure")

        before_finalize = fail_callback

    packager = _builder(engine, data_root, before_finalize=before_finalize)
    with pytest.raises((PackageBlocked, RuntimeError)):
        _build_for_test(packager)

    _assert_retained_intervention(engine, packager, status="BUILDING")
    with pytest.raises(PackageBlocked, match="intervention"):
        _build_for_test(packager)
    _assert_retained_intervention(engine, packager, status="BUILDING")
    _assert_no_final_failed_truth(engine, data_root)


def test_post_replace_failure_reconciles_to_durable_completed_truth(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)

    def fail_after_replace(_final: Path) -> None:
        raise RuntimeError("synthetic post-replace failure")

    packager = _builder(engine, data_root, after_replace=fail_after_replace)
    result = _build_for_test(packager)

    final = packager.final_root / "2026-08" / PACKAGE_ID
    assert final.is_dir()
    with Session(engine) as session:
        package = session.get(ExportPackage, PACKAGE_ID)
        completed = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "package.completed")
        )
        failed = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "package.failed")
        )
    assert result.status == "COMPLETED"
    assert package is not None and package.status == "COMPLETED"
    assert completed == 1
    assert failed == 0
    assert packager.is_consumable(PACKAGE_ID) is True


@pytest.mark.parametrize(
    "cut_point",
    [
        "after_publishing_commit",
        "before_replace",
        "after_replace",
        "before_completed_commit",
        "after_completed_commit",
    ],
)
def test_publication_cut_points_reconcile_without_final_failed_contradiction(
    engine: Engine,
    data_root: Path,
    confirmed: SeededReceipt,
    cut_point: str,
) -> None:
    _assign(engine, confirmed)
    observed: list[str] = []

    def fail_once(name: str, _path: Path) -> None:
        observed.append(name)
        if name == cut_point and observed.count(name) == 1:
            raise RuntimeError(f"synthetic cut point: {name}")

    packager = _builder(engine, data_root, cut_point=fail_once)
    result = _build_for_test(packager)

    assert cut_point in observed
    assert result.status == "COMPLETED"
    assert packager.is_consumable(PACKAGE_ID) is True
    with Session(engine) as session:
        package = session.get(ExportPackage, PACKAGE_ID)
        failed = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "package.failed")
        )
    assert package is not None and package.status == "COMPLETED"
    assert failed == 0


def test_pre_publishing_failure_remains_hidden_with_retained_intervention_truth(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)

    def fail_before_publishing(name: str, _path: Path) -> None:
        if name == "before_publishing_commit":
            raise RuntimeError("synthetic pre-publishing failure")

    packager = _builder(engine, data_root, cut_point=fail_before_publishing)
    with pytest.raises(RuntimeError, match="pre-publishing"):
        _build_for_test(packager)

    assert not (packager.final_root / "2026-08" / PACKAGE_ID).exists()
    _assert_retained_intervention(engine, packager, status="BUILDING")
    _assert_no_final_failed_truth(engine, data_root)


def test_final_is_not_consumable_when_completion_marker_no_longer_agrees(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    packager = _builder(engine, data_root)
    result = _build_for_test(packager)
    marker = data_root / result.path / ".package-complete.json"
    marker.write_bytes(b'{"tampered":true}')

    assert packager.is_consumable(PACKAGE_ID) is False


def test_final_target_created_at_last_cut_point_is_not_clobbered(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    sentinel = data_root / "exports" / "final" / "2026-08" / PACKAGE_ID / "keep.txt"

    def race_final(name: str, _path: Path) -> None:
        if name == "before_replace":
            sentinel.parent.mkdir(parents=True)
            sentinel.write_text("keep", encoding="utf-8")

    packager = _builder(engine, data_root, cut_point=race_final)
    with pytest.raises(PackageBlocked, match="collision"):
        _build_for_test(packager)

    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert (packager.building_root / PACKAGE_ID / ".package-complete.json").is_file()
    _assert_collision_truth(engine, data_root, packager)


@pytest.mark.skipif(os.name != "nt", reason="Windows atomic rename regression")
def test_collision_created_inside_atomic_rename_is_not_overwritten(
    engine: Engine,
    data_root: Path,
    confirmed: SeededReceipt,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _assign(engine, confirmed)
    packager = _builder(engine, data_root)
    final = packager.final_root / "2026-08" / PACKAGE_ID
    sentinel = b"atomic rename collision"

    def collide_at_rename(source: Path, destination: Path) -> None:
        assert source == packager.building_root / PACKAGE_ID
        assert destination == final
        destination.write_bytes(sentinel)
        os.rename(source, destination)

    monkeypatch.setattr(
        package_module,
        "_windows_move_file_no_replace",
        collide_at_rename,
        raising=False,
    )

    with pytest.raises(PackageBlocked, match="collision"):
        _build_for_test(packager)

    assert final.read_bytes() == sentinel
    assert (packager.building_root / PACKAGE_ID / ".package-complete.json").is_file()
    _assert_collision_truth(engine, data_root, packager)
    _assert_no_final_failed_truth(engine, data_root)


def test_final_path_file_collision_never_coexists_with_failed_package_truth(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    packager = _builder(engine, data_root)
    final = packager.final_root / "2026-08" / PACKAGE_ID
    final.parent.mkdir(parents=True)
    sentinel = b"unowned final-path file"
    final.write_bytes(sentinel)

    with pytest.raises(PackageBlocked, match="collision"):
        _build_for_test(packager)

    assert final.read_bytes() == sentinel
    _assert_collision_truth(engine, data_root, packager)


def test_collision_created_inside_failure_audit_commit_retains_build_truth(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    final = data_root / "exports" / "final" / "2026-08" / PACKAGE_ID
    sentinel = b"commit-operation collision"

    def fail_after_copy() -> None:
        (data_root / confirmed.evidence_path).write_bytes(b"changed after copy")

    def collide_inside_terminal_commit(session: Session) -> None:
        terminal_package = any(
            isinstance(item, ExportPackage)
            and item.id == PACKAGE_ID
            and item.status in {"BUILDING", "FAILED"}
            for item in session.identity_map.values()
        )
        building = data_root / "exports" / ".building" / PACKAGE_ID
        if terminal_package and building.is_dir():
            final.parent.mkdir(parents=True, exist_ok=True)
            final.write_bytes(sentinel)

    packager = _builder(engine, data_root, before_finalize=fail_after_copy)
    event.listen(Session, "before_commit", collide_inside_terminal_commit)
    try:
        with pytest.raises(PackageBlocked, match="evidence"):
            _build_for_test(packager)
    finally:
        event.remove(Session, "before_commit", collide_inside_terminal_commit)

    assert final.read_bytes() == sentinel
    _assert_retained_intervention(engine, packager, status="BUILDING")
    with Session(engine) as session:
        collisions = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.object_id == PACKAGE_ID,
                AuditEvent.action == "package.collision",
            )
        )
    assert collisions == 1
    _assert_no_final_failed_truth(engine, data_root)


@pytest.mark.skipif(os.name != "nt", reason="Windows junction collision regression")
def test_final_path_junction_collision_is_preserved_with_publishing_truth(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    packager = _builder(engine, data_root)
    outside = data_root / "final-junction-outside"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    final = packager.final_root / "2026-08" / PACKAGE_ID
    final.parent.mkdir(parents=True)
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(final), str(outside)],
        capture_output=True,
        text=False,
        check=False,
    )
    if created.returncode != 0 or not final.is_junction():
        pytest.skip("junction creation is unavailable")

    with pytest.raises(PackageBlocked, match="collision"):
        _build_for_test(packager)

    assert final.is_junction()
    assert sentinel.read_text(encoding="utf-8") == "keep"
    _assert_collision_truth(engine, data_root, packager)


def test_unexpected_descendant_added_immediately_before_replace_is_never_published(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)

    def add_unexpected(name: str, building: Path) -> None:
        if name == "before_replace":
            (building / "unexpected.txt").write_text("not package data", encoding="utf-8")

    packager = _builder(engine, data_root, cut_point=add_unexpected)
    with pytest.raises(PackageBlocked, match="tree"):
        _build_for_test(packager)

    assert not (packager.final_root / "2026-08" / PACKAGE_ID).exists()
    _assert_retained_intervention(engine, packager, status="PUBLISHING")
    _assert_no_final_failed_truth(engine, data_root)


def test_symlinked_evidence_replacement_is_non_consumable_and_never_published(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    source = data_root / confirmed.evidence_path
    probe = data_root / "symlink-capability-probe"
    try:
        os.symlink(source, probe)
        probe.unlink()
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    _assign(engine, confirmed)

    def replace_copy(name: str, building: Path) -> None:
        if name == "before_replace":
            copied = building / f"evidence/{confirmed.id}/{confirmed.sha256}"
            copied.unlink()
            os.symlink(source, copied)

    packager = _builder(engine, data_root, cut_point=replace_copy)
    with pytest.raises(PackageBlocked, match="tree"):
        _build_for_test(packager)

    assert source.read_bytes() == confirmed.evidence
    assert not (packager.final_root / "2026-08" / PACKAGE_ID).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction regression")
def test_windows_junction_replacement_is_rejected_before_publication(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    outside = data_root / "junction-outside"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    probe = data_root / "junction-probe"
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(probe), str(outside)],
        capture_output=True,
        text=False,
        check=False,
    )
    if created.returncode != 0 or not probe.is_junction():
        pytest.skip("junction creation is unavailable")
    os.rmdir(probe)
    _assign(engine, confirmed)

    def replace_directory(name: str, building: Path) -> None:
        if name != "before_replace":
            return
        receipt_directory = building / "evidence" / confirmed.id
        copied = receipt_directory / confirmed.sha256
        copied.unlink()
        receipt_directory.rmdir()
        result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(receipt_directory), str(outside)],
        capture_output=True,
        text=False,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError("junction race setup failed")

    packager = _builder(engine, data_root, cut_point=replace_directory)
    with pytest.raises(PackageBlocked, match="tree"):
        _build_for_test(packager)

    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert not (packager.final_root / "2026-08" / PACKAGE_ID).exists()


def test_durable_completed_commit_callback_error_is_observed_as_success(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    packager = _builder(engine, data_root)

    class DurableCallbackError(RuntimeError):
        pass

    def fail_only_after_completed(session: Session) -> None:
        if any(
            isinstance(item, ExportPackage) and item.status == "COMPLETED"
            for item in session.identity_map.values()
        ):
            raise DurableCallbackError("durable completion callback failed")

    event.listen(Session, "after_commit", fail_only_after_completed)
    try:
        result = _build_for_test(packager)
    finally:
        event.remove(Session, "after_commit", fail_only_after_completed)

    assert result.status == "COMPLETED"
    assert (data_root / result.path).is_dir()
    with Session(engine) as session:
        package = session.get(ExportPackage, PACKAGE_ID)
        failed = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "package.failed")
        )
    assert package is not None and package.status == "COMPLETED"
    assert failed == 0


def test_completed_database_truth_is_never_downgraded_to_failed_if_marker_is_mutated(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)

    def mutate_after_completed(name: str, final: Path) -> None:
        if name == "after_completed_commit":
            (final / ".package-complete.json").write_bytes(b'{"tampered":true}')

    packager = _builder(engine, data_root, cut_point=mutate_after_completed)
    with pytest.raises(PackageBlocked, match="not consumable"):
        _build_for_test(packager)

    with Session(engine) as session:
        package = session.get(ExportPackage, PACKAGE_ID)
        failed = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "package.failed")
        )
    assert package is not None and package.status == "COMPLETED"
    assert failed == 0
    assert packager.is_consumable(PACKAGE_ID) is False


@pytest.mark.parametrize("period", ["../2026-08", "2026-8", "2026-08/..", "C:2026-08"])
def test_invalid_period_has_zero_database_audit_or_filesystem_side_effects(
    engine: Engine, data_root: Path, period: str
) -> None:
    packager = _builder(engine, data_root)
    with pytest.raises(ValueError):
        packager.preview(period)
    with pytest.raises(ValueError):
        _build_for_test(packager, period)
    assert not (data_root / "exports").exists()
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ExportPackage)) == 0
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0


def _csrf(response) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
    assert match is not None
    return match.group(1)


def _authenticated_client(engine: Engine, receipt_id: str) -> tuple[TestClient, str]:
    from finance_receipts.api.app import create_app

    client = TestClient(
        create_app(engine=engine, credentials=FakeCredentials()),
        base_url="http://127.0.0.1",
        follow_redirects=False,
    )
    login_page = client.get("/login")
    logged_in = client.post(
        "/login",
        data={
            "username": "admin",
            "password": "correct",
            "csrf_token": _csrf(login_page),
        },
    )
    assert logged_in.status_code == 303
    review = client.get(f"/receipts/{receipt_id}")
    assert review.status_code == 200
    return client, _csrf(review)


def test_final_build_exists_only_behind_current_web_session_csrf_and_reconfirmation(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    from finance_receipts.api.app import create_app

    anonymous = TestClient(
        create_app(engine=engine, credentials=FakeCredentials()),
        base_url="http://127.0.0.1",
        follow_redirects=False,
    )
    assert anonymous.post("/archive/2026-08/build", data={}).status_code == 401

    client, csrf = _authenticated_client(engine, confirmed.id)
    assert client.post(
        "/archive/2026-08/build",
        data={"confirm_password": "correct"},
    ).status_code == 403
    assert client.post(
        "/archive/2026-08/build",
        data={"csrf_token": csrf, "confirm_password": "wrong"},
    ).status_code == 403
    assert not (data_root / "exports" / "final").exists()

    response = client.post(
        "/archive/2026-08/build",
        data={"csrf_token": csrf, "confirm_password": "correct"},
    )
    assert response.status_code == 201
    payload = response.json()
    assert payload["status"] == "COMPLETED"
    assert (data_root / payload["path"]).is_dir()


def test_archive_http_exposes_preview_but_no_unauthenticated_or_generic_build_api(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    client, _csrf_token = _authenticated_client(engine, confirmed.id)

    preview = client.get("/archive/2026-08/preview")
    assert preview.status_code == 200
    assert preview.json()["is_valid"] is True
    assert not hasattr(PackageService, "build")


def test_direct_service_publication_without_web_capability_is_rejected_before_writes(
    engine: Engine, data_root: Path
) -> None:
    service = _builder(engine, data_root)
    publish = getattr(service, "publish_with_capability", None)
    assert callable(publish), "capability-gated publication API is missing"

    with pytest.raises(RuntimeError, match="capability"):
        publish(
            "not-issued-by-web",
            period="2026-08",
            session_binding="test-session-binding-a",
        )

    assert not (data_root / "exports").exists()
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ExportPackage)) == 0
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0


def test_capability_wrong_context_expires_and_is_single_use_fail_closed(
    engine: Engine, data_root: Path
) -> None:
    now = [1_000]
    service = _builder(engine, data_root, clock=lambda: now[0])
    mint = getattr(service, "_mint_after_web_reconfirmation", None)
    publish = getattr(service, "publish_with_capability", None)
    assert callable(mint), "Web capability mint is missing"
    assert callable(publish), "capability-gated publication API is missing"

    wrong_period = mint(
        period="2026-08", session_binding="test-session-binding-a", actor="admin"
    )
    with pytest.raises(RuntimeError, match="capability"):
        publish(wrong_period, period="2026-09", session_binding="test-session-binding-a")
    with pytest.raises(RuntimeError, match="capability"):
        publish(wrong_period, period="2026-08", session_binding="test-session-binding-a")

    wrong_session = mint(
        period="2026-08", session_binding="test-session-binding-a", actor="admin"
    )
    with pytest.raises(RuntimeError, match="capability"):
        publish(wrong_session, period="2026-08", session_binding="test-session-binding-b")
    with pytest.raises(RuntimeError, match="capability"):
        publish(wrong_session, period="2026-08", session_binding="test-session-binding-a")

    expired = mint(
        period="2026-08", session_binding="test-session-binding-a", actor="admin"
    )
    now[0] += 31
    with pytest.raises(RuntimeError, match="capability"):
        publish(expired, period="2026-08", session_binding="test-session-binding-a")
    with pytest.raises(RuntimeError, match="capability"):
        publish(expired, period="2026-08", session_binding="test-session-binding-a")

    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ExportPackage)) == 0
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0


def test_capability_is_consumed_even_when_authorized_build_is_blocked(
    engine: Engine, data_root: Path
) -> None:
    missing = seed_receipt(engine, data_root, create_evidence=False)
    _assign(engine, missing)
    service = _builder(engine, data_root)
    mint = getattr(service, "_mint_after_web_reconfirmation", None)
    publish = getattr(service, "publish_with_capability", None)
    assert callable(mint) and callable(publish)
    capability = mint(
        period="2026-08", session_binding="test-session-binding-a", actor="admin"
    )

    with pytest.raises(PackageBlocked, match="preview"):
        publish(capability, period="2026-08", session_binding="test-session-binding-a")
    with pytest.raises(RuntimeError, match="capability"):
        publish(capability, period="2026-08", session_binding="test-session-binding-a")


def test_successful_publication_capability_cannot_be_replayed(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    service = _builder(engine, data_root)
    session_binding = "test-session-binding-success"
    capability = service._mint_after_web_reconfirmation(
        period="2026-08", session_binding=session_binding, actor="admin"
    )

    result = service.publish_with_capability(
        capability, period="2026-08", session_binding=session_binding
    )
    with pytest.raises(RuntimeError, match="capability"):
        service.publish_with_capability(
            capability, period="2026-08", session_binding=session_binding
        )

    assert result.status == "COMPLETED"
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ExportPackage)) == 1


@pytest.mark.parametrize("cut_point", ["before_building_commit", "after_building_commit"])
def test_building_commit_cut_points_never_publish_or_leave_ambiguous_truth(
    engine: Engine,
    data_root: Path,
    cut_point: str,
) -> None:
    observed: list[str] = []

    def fail(name: str, _path: Path) -> None:
        observed.append(name)
        if name == cut_point:
            raise RuntimeError(f"synthetic cut point: {name}")

    service = _builder(engine, data_root, cut_point=fail)
    with pytest.raises(RuntimeError, match=cut_point):
        _build_for_test(service)

    assert cut_point in observed
    assert not (service.final_root / "2026-08" / PACKAGE_ID).exists()
    with Session(engine) as session:
        package = session.get(ExportPackage, PACKAGE_ID)
        failed = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "package.failed")
        )
    if cut_point == "before_building_commit":
        assert package is None
        assert failed == 0
    else:
        assert package is not None and package.status == "BUILDING"
        assert failed == 0
        with Session(engine) as session:
            interventions = session.scalar(
                select(func.count())
                .select_from(AuditEvent)
                .where(
                    AuditEvent.object_id == PACKAGE_ID,
                    AuditEvent.action == "package.intervention",
                )
            )
        assert interventions == 1


@pytest.mark.parametrize("cut_point", ["before_replace", "before_completed_commit"])
def test_pending_publication_is_retryable_with_a_fresh_web_capability(
    engine: Engine,
    data_root: Path,
    confirmed: SeededReceipt,
    cut_point: str,
) -> None:
    _assign(engine, confirmed)
    failures_remaining = [2]

    def fail_twice(name: str, _path: Path) -> None:
        if name == cut_point and failures_remaining[0] > 0:
            failures_remaining[0] -= 1
            raise RuntimeError(f"synthetic retryable cut point: {name}")

    service = _builder(engine, data_root, cut_point=fail_twice)
    with pytest.raises(PackageBlocked, match="retryable"):
        _build_for_test(service)
    with Session(engine) as session:
        package = session.get(ExportPackage, PACKAGE_ID)
    assert package is not None and package.status == "PUBLISHING"

    result = _build_for_test(service)

    assert result.status == "COMPLETED"
    assert service.is_consumable(PACKAGE_ID) is True


def test_password_and_package_build_run_off_event_loop_with_same_session_binding(
    engine: Engine,
    data_root: Path,
    confirmed: SeededReceipt,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _assign(engine, confirmed)
    from finance_receipts.api import routes_archive
    from finance_receipts.api.app import create_app

    password_threads: list[int] = []
    build_threads: list[int] = []
    real_verify = routes_archive.verify_admin_password

    def checked_verify(credentials, password: str) -> bool:
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        password_threads.append(threading.get_ident())
        return real_verify(credentials, password)

    app = create_app(engine=engine, credentials=FakeCredentials())
    real_publish = getattr(app.state.package_service, "publish_with_capability", None)
    assert callable(real_publish), "capability-gated publication API is missing"

    def checked_publish(capability: str, *, period: str, session_binding: str):
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        build_threads.append(threading.get_ident())
        return real_publish(
            capability, period=period, session_binding=session_binding
        )

    monkeypatch.setattr(routes_archive, "verify_admin_password", checked_verify)
    monkeypatch.setattr(app.state.package_service, "publish_with_capability", checked_publish)
    client = TestClient(
        app,
        base_url="http://127.0.0.1",
        follow_redirects=False,
    )
    login_page = client.get("/login")
    logged_in = client.post(
        "/login",
        data={
            "username": "admin",
            "password": "correct",
            "csrf_token": _csrf(login_page),
        },
    )
    assert logged_in.status_code == 303
    review = client.get(f"/receipts/{confirmed.id}")
    response = client.post(
        "/archive/2026-08/build",
        data={"csrf_token": _csrf(review), "confirm_password": "correct"},
    )

    assert response.status_code == 201
    assert len(password_threads) == 1
    assert len(build_threads) == 1
