"""Read-only monthly preview and authenticated-Web-only atomic package build."""

import csv
import errno
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import hmac
import io
import os
from pathlib import Path
import secrets
import stat
import threading
import time
from typing import Callable
import uuid

from pydantic import ValidationError
from sqlalchemy import Engine, func, literal_column, or_, select
from sqlalchemy.orm import Session

from finance_receipts.archive.ledger import (
    validate_actor,
    validate_document_kind,
    validate_period,
)
from finance_receipts.audit.service import AuditStore
from finance_receipts.domain.enums import ReceiptState
from finance_receipts.domain.schemas import ReceiptDraftFields, ReceiptFields
from finance_receipts.ingest.evidence_store import EvidenceIntegrityError, EvidenceStore
from finance_receipts.persistence.models import (
    AuditEvent,
    ExportPackage,
    ExportPackageItem,
    FieldCandidate,
    LedgerEntry,
    Receipt,
    ReceiptAdjustment,
    ReviewVersion,
    validate_controlled_relative_path,
)
from finance_receipts.review.adjustments import adjustment_manifest_for_receipts
from finance_receipts.persistence.uow import begin_immediate


_ZERO_DIGEST = "0" * 64
_COMPLETION_MARKER = ".package-complete.json"
_MANIFEST_FIELDS = (
    "receipt_id",
    "confirmed_revision",
    "original_sha256",
    "relative_evidence_path",
    "document_kind",
    "period",
    "total_fen",
    "currency",
)
_BLOCKER_ORDER = {
    "UNCONFIRMED": 0,
    "MISSING_EVIDENCE": 1,
    "HASH_MISMATCH": 2,
    "NO_CURRENT_LEDGER_REVISION": 3,
    "ADJUSTMENT_REVIEW_REQUIRED": 4,
}


@dataclass(frozen=True)
class PreviewBlocker:
    receipt_id: str
    code: str


@dataclass(frozen=True)
class ManifestItem:
    receipt_id: str
    confirmed_revision: int
    original_sha256: str
    relative_evidence_path: str
    document_kind: str
    period: str
    total_fen: int
    currency: str


def package_csv_bytes(items: tuple[ManifestItem, ...]) -> bytes:
    """Exact UTF-8 CSV projection shared by publication and delivery verification."""
    csv_stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        csv_stream, fieldnames=list(_MANIFEST_FIELDS), lineterminator="\n"
    )
    writer.writeheader()
    for item in items:
        writer.writerow(asdict(item))
    return csv_stream.getvalue().encode("utf-8")


@dataclass(frozen=True)
class PackagePreview:
    period: str
    items: tuple[ManifestItem, ...]
    blockers: tuple[PreviewBlocker, ...]

    @property
    def is_valid(self) -> bool:
        return not self.blockers


@dataclass(frozen=True)
class PackageBuildResult:
    package_id: str
    period: str
    status: str
    path: Path
    manifest_sha256: str


class PackageBlocked(RuntimeError):
    def __init__(
        self, message: str, *, preview: PackagePreview | None = None
    ) -> None:
        super().__init__(message)
        self.preview = preview or PackagePreview("", (), ())


class PublicationCapabilityRejected(RuntimeError):
    pass


@dataclass(frozen=True)
class _PublicationGrant:
    period: str
    actor: str
    session_digest: str
    expires_at: float


class _PublicationCapabilityStore:
    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        lifetime_seconds: int = 30,
    ) -> None:
        self._clock = clock or time.monotonic
        self._lifetime_seconds = lifetime_seconds
        self._lock = threading.Lock()
        self._grants: dict[str, _PublicationGrant] = {}

    def mint(self, *, period: str, session_binding: str, actor: str) -> str:
        grant = _PublicationGrant(
            period=validate_period(period),
            actor=validate_actor(actor),
            session_digest=_secret_digest(session_binding),
            expires_at=float(self._clock()) + self._lifetime_seconds,
        )
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._grants[_secret_digest(token)] = grant
        return token

    def consume(
        self, token: str, *, period: object, session_binding: object
    ) -> _PublicationGrant:
        token_digest = _secret_digest(token)
        with self._lock:
            grant = self._grants.pop(token_digest, None)
        if grant is None:
            raise PublicationCapabilityRejected("publication capability is invalid")
        try:
            submitted_session = _secret_digest(session_binding)
        except (TypeError, ValueError) as exc:
            raise PublicationCapabilityRejected(
                "publication capability context is invalid"
            ) from exc
        if (
            not isinstance(period, str)
            or not hmac.compare_digest(grant.period, period)
            or not hmac.compare_digest(grant.session_digest, submitted_session)
            or float(self._clock()) >= grant.expires_at
        ):
            raise PublicationCapabilityRejected(
                "publication capability context is invalid or expired"
            )
        return grant


class PackageService:
    def __init__(
        self,
        engine: Engine,
        data_root: Path,
        *,
        id_factory: Callable[[], str] | None = None,
        clock: Callable[[], float] | None = None,
        before_finalize: Callable[[], None] | None = None,
        after_replace: Callable[[Path], None] | None = None,
        cut_point: Callable[[str, Path], None] | None = None,
    ) -> None:
        self.engine = engine
        self.data_root = _controlled_root(data_root)
        self.building_root = self.data_root / "exports" / ".building"
        self.final_root = self.data_root / "exports" / "final"
        self._id_factory = id_factory or (lambda: str(uuid.uuid4()))
        self._capabilities = _PublicationCapabilityStore(clock=clock)
        self._before_finalize = before_finalize
        self._after_replace = after_replace
        self._cut_point = cut_point
        self._publication_lock = threading.RLock()
        self.audit = AuditStore(engine)

    def preview(self, period: str) -> PackagePreview:
        normalized_period = validate_period(period)
        blockers: list[PreviewBlocker] = []
        items: list[ManifestItem] = []
        evidence_store = EvidenceStore(self.data_root)
        with Session(self.engine) as session:
            receipts = session.scalars(select(Receipt).order_by(Receipt.id)).all()
            for receipt in receipts:
                ledger = session.scalar(
                    select(LedgerEntry).where(LedgerEntry.receipt_id == receipt.id)
                )
                latest = session.scalar(
                    select(ReviewVersion)
                    .where(ReviewVersion.receipt_id == receipt.id)
                    .order_by(ReviewVersion.revision.desc())
                    .limit(1)
                )
                draft = _fields_for_preview(session, receipt.id, latest)
                fields = _parse_fields(draft.model_dump(mode="python")) if draft is not None else None
                receipt_period = ledger.period if ledger is not None else _field_period(draft)
                if receipt_period != normalized_period:
                    continue

                receipt_blockers: list[str] = []
                identity_is_canonical = True
                try:
                    _canonical_uuid(receipt.id)
                    _canonical_digest(receipt.sha256)
                    if ledger is not None:
                        validate_document_kind(ledger.document_kind)
                    package_evidence_path = (
                        f"evidence/{receipt.id}/{receipt.sha256}"
                    )
                    validate_controlled_relative_path(package_evidence_path)
                except (TypeError, ValueError):
                    identity_is_canonical = False
                current = (
                    identity_is_canonical
                    and receipt.state == ReceiptState.CONFIRMED.value
                    and latest is not None
                    and latest.decision == ReceiptState.CONFIRMED.value
                    and fields is not None
                )
                if receipt.state != ReceiptState.CONFIRMED.value:
                    receipt_blockers.append("UNCONFIRMED")
                if not os.path.lexists(self.data_root / receipt.evidence_path):
                    receipt_blockers.append("MISSING_EVIDENCE")
                else:
                    try:
                        evidence_store.verify(
                            receipt.evidence_path, receipt.sha256, receipt.byte_size
                        )
                    except (EvidenceIntegrityError, ValueError):
                        if not os.path.lexists(self.data_root / receipt.evidence_path):
                            receipt_blockers.append("MISSING_EVIDENCE")
                        else:
                            receipt_blockers.append("HASH_MISMATCH")
                ledger_is_current = (
                    current
                    and ledger is not None
                    and latest is not None
                    and ledger.confirmed_revision == latest.revision
                )
                if not ledger_is_current:
                    receipt_blockers.append("NO_CURRENT_LEDGER_REVISION")
                if receipt_blockers:
                    blockers.extend(
                        PreviewBlocker(receipt.id, code)
                        for code in sorted(set(receipt_blockers), key=_BLOCKER_ORDER.get)
                    )
                    continue
                assert ledger is not None and latest is not None and fields is not None
                items.append(
                    ManifestItem(
                        receipt_id=receipt.id,
                        confirmed_revision=latest.revision,
                        original_sha256=receipt.sha256,
                        relative_evidence_path=(
                            package_evidence_path
                        ),
                        document_kind=ledger.document_kind,
                        period=ledger.period,
                        total_fen=fields.total_fen,
                        currency=fields.currency,
                    )
                )
            item_ids = {item.receipt_id for item in items}
            if item_ids:
                relation_rows = session.scalars(
                    select(ReceiptAdjustment).where(
                        or_(
                            ReceiptAdjustment.original_receipt_id.in_(item_ids),
                            ReceiptAdjustment.adjustment_receipt_id.in_(item_ids),
                        )
                    )
                ).all()
                for relation in relation_rows:
                    relation_payload = adjustment_manifest_for_receipts(
                        session,
                        {
                            relation.original_receipt_id,
                            relation.adjustment_receipt_id,
                        },
                    )
                    if relation_payload and relation_payload[0].get("stale"):
                        for receipt_id in item_ids.intersection(
                            {
                                relation.original_receipt_id,
                                relation.adjustment_receipt_id,
                            }
                        ):
                            blockers.append(
                                PreviewBlocker(
                                    receipt_id,
                                    "ADJUSTMENT_REVIEW_REQUIRED",
                                )
                            )
            session.rollback()
        return PackagePreview(
            normalized_period,
            tuple(sorted(items, key=lambda item: item.receipt_id)),
            tuple(sorted(blockers, key=lambda item: (item.receipt_id, _BLOCKER_ORDER[item.code]))),
        )

    def _mint_after_web_reconfirmation(
        self, *, period: str, session_binding: str, actor: str
    ) -> str:
        return self._capabilities.mint(
            period=period, session_binding=session_binding, actor=actor
        )

    def publish_with_capability(
        self, capability: str, *, period: str, session_binding: str
    ) -> PackageBuildResult:
        grant = self._capabilities.consume(
            capability, period=period, session_binding=session_binding
        )
        with self._publication_lock:
            reconciled = self._reconcile_period(grant.period, grant.actor)
            if reconciled is not None:
                return reconciled
            return self._build_authorized(grant.period, actor=grant.actor)

    def _build_authorized(self, period: str, *, actor: str) -> PackageBuildResult:
        normalized_period = validate_period(period)
        normalized_actor = validate_actor(actor)
        preview = self.preview(normalized_period)
        if not preview.is_valid:
            raise PackageBlocked("monthly package preview is blocked", preview=preview)
        package_id = _canonical_uuid(self._id_factory())
        building_relative = Path("exports/.building") / package_id
        final_relative = Path("exports/final") / normalized_period / package_id
        building = self.data_root / building_relative
        final = self.data_root / final_relative
        correlation_id = str(uuid.uuid4())
        building_identity: tuple[int, int] | None = None
        manifest_digest = _ZERO_DIGEST
        try:
            self._record_building(
                package_id,
                normalized_period,
                building_relative,
                normalized_actor,
                correlation_id,
            )
            self._cut("after_building_commit", building)
            _ensure_directory(self.data_root, self.building_root)
            _ensure_directory(self.data_root, final.parent)
            building.mkdir()
            building_identity = _identity(building)
            manifest_digest = self._write_package(
                building, building_identity, normalized_period, preview.items
            )
            if self._before_finalize is not None:
                self._before_finalize()
            self._prepare_publishing(
                package_id=package_id,
                period=normalized_period,
                actor=normalized_actor,
                correlation_id=correlation_id,
                building=building,
                building_identity=building_identity,
                final_relative=final_relative,
                manifest_digest=manifest_digest,
                items=preview.items,
            )
            return self._reconcile_publishing(
                package_id,
                actor=normalized_actor,
                correlation_id=correlation_id,
                building_identity=building_identity,
            )
        except BaseException as original:
            completed = self._completed_result(package_id)
            if completed is not None:
                return completed
            status = self._package_status(package_id)
            owns_final = bool(
                building_identity is not None
                and _is_owned_final(final, building_identity)
            )
            if status == "COMPLETED":
                raise PackageBlocked(
                    "completed package truth is not consumable; intervention required"
                ) from original
            if status == "PUBLISHING":
                try:
                    return self._reconcile_publishing(
                        package_id,
                        actor=normalized_actor,
                        correlation_id=correlation_id,
                        building_identity=building_identity,
                    )
                except BaseException as reconciliation_error:
                    completed = self._completed_result(package_id)
                    if completed is not None:
                        return completed
                    if os.path.lexists(final) and os.path.lexists(building):
                        self._record_retained_event(
                            package_id,
                            normalized_actor,
                            correlation_id,
                            action="package.collision",
                        )
                        raise PackageBlocked(
                            "final target collision requires intervention"
                        ) from reconciliation_error
                    self._record_retained_event(
                        package_id,
                        normalized_actor,
                        correlation_id,
                        action="package.intervention",
                    )
                    if owns_final or (
                        os.path.lexists(final) and not os.path.lexists(building)
                    ):
                        raise PackageBlocked(
                            "published package remains non-consumable and retryable"
                        ) from original
                    if isinstance(reconciliation_error, PackageBlocked):
                        raise reconciliation_error
                    raise PackageBlocked(
                        "publishing package remains hidden and retryable"
                    ) from original
            if status == "BUILDING":
                action = (
                    "package.collision"
                    if os.path.lexists(final)
                    else "package.intervention"
                )
                self._record_retained_event(
                    package_id,
                    normalized_actor,
                    correlation_id,
                    action=action,
                )
                if os.path.lexists(final) and action != "package.collision":
                    self._record_retained_event(
                        package_id,
                        normalized_actor,
                        correlation_id,
                        action="package.collision",
                    )
            elif status is None:
                raise
            raise

    def _cut(self, name: str, path: Path) -> None:
        if self._cut_point is not None:
            self._cut_point(name, path)

    def _record_building(
        self,
        package_id: str,
        period: str,
        path: Path,
        actor: str,
        correlation_id: str,
    ) -> None:
        with Session(self.engine) as session:
            begin_immediate(session)
            if session.get(ExportPackage, package_id) is not None:
                raise PackageBlocked("package id already exists")
            session.add(
                ExportPackage(
                    id=package_id,
                    period=period,
                    created_at=datetime.now(timezone.utc),
                    manifest_sha256=_ZERO_DIGEST,
                    status="BUILDING",
                    path=path.as_posix(),
                )
            )
            session.flush()
            self.audit.append(
                action="package.building",
                actor_type="human",
                actor_id=actor,
                object_type="export_package",
                object_id=package_id,
                before_version=None,
                after_version=1,
                result="started",
                correlation_id=correlation_id,
                session=session,
            )
            self._cut("before_building_commit", self.data_root / path)
            session.commit()
        self._cut("after_building_commit", self.data_root / path)

    def _record_retained_event(
        self,
        package_id: str,
        actor: str,
        correlation_id: str,
        *,
        action: str,
    ) -> None:
        if action not in {"package.collision", "package.intervention"}:
            raise ValueError("retained package audit action is invalid")
        with Session(self.engine) as session:
            begin_immediate(session)
            package = session.get(ExportPackage, package_id)
            if package is None or package.status not in {"BUILDING", "PUBLISHING"}:
                raise PackageBlocked("retained package truth is not recordable")
            existing = session.scalar(
                select(AuditEvent.id).where(
                    AuditEvent.action == action,
                    AuditEvent.object_id == package_id,
                    AuditEvent.correlation_id == correlation_id,
                )
            )
            if existing is None:
                version = 2 if package.status == "PUBLISHING" else 1
                self.audit.append(
                    action=action,
                    actor_type="human",
                    actor_id=actor,
                    object_type="export_package",
                    object_id=package_id,
                    before_version=version,
                    after_version=version,
                    result="blocked",
                    correlation_id=correlation_id,
                    session=session,
                )
            session.commit()

    def _write_package(
        self,
        building: Path,
        building_identity: tuple[int, int],
        period: str,
        items: tuple[ManifestItem, ...],
    ) -> str:
        _validate_owned_directory(building, building_identity, self.building_root)
        evidence_store = EvidenceStore(self.data_root)
        for item in items:
            with Session(self.engine) as session:
                receipt_data = session.execute(
                    select(
                        Receipt.evidence_path,
                        Receipt.sha256,
                        Receipt.byte_size,
                    ).where(Receipt.id == item.receipt_id)
                ).one_or_none()
                session.rollback()
            if receipt_data is None:
                raise PackageBlocked("receipt disappeared during package build")
            evidence_path, original_digest, byte_size = receipt_data
            source = _verify_evidence(
                evidence_store,
                evidence_path, original_digest, byte_size
            )
            destination = building / item.relative_evidence_path
            _ensure_directory(building, destination.parent)
            parent_identity = _identity(destination.parent)
            copied_digest = _copy_and_hash(source, destination)
            _validate_directory(building, destination.parent)
            if _identity(destination.parent) != parent_identity:
                raise PackageBlocked("evidence destination directory changed")
            _verify_evidence(
                evidence_store,
                evidence_path, original_digest, byte_size
            )
            if copied_digest != item.original_sha256:
                raise PackageBlocked("copied evidence hash mismatch")
            _validate_owned_directory(
                building, building_identity, self.building_root
            )

        _write_exclusive_bytes(
            building / "receipts.csv", package_csv_bytes(items)
        )

        with Session(self.engine) as session:
            adjustments = adjustment_manifest_for_receipts(
                session, {item.receipt_id for item in items}
            )
            session.rollback()
        if adjustments:
            _write_exclusive_bytes(
                building / "adjustments.json",
                _canonical_json_bytes(list(adjustments)),
            )

        manifest = {
            "items": [asdict(item) for item in items],
            "package_id": building.name,
            "period": period,
            "schema_version": "finance-monthly-package/v1",
        }
        if adjustments:
            manifest["adjustments_file"] = "adjustments.json"
        manifest_bytes = json.dumps(
            manifest,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        _write_exclusive_bytes(building / "manifest.json", manifest_bytes)
        _validate_owned_directory(building, building_identity, self.building_root)
        return sha256(manifest_bytes).hexdigest()

    def _prepare_publishing(
        self,
        *,
        package_id: str,
        period: str,
        actor: str,
        correlation_id: str,
        building: Path,
        building_identity: tuple[int, int],
        final_relative: Path,
        manifest_digest: str,
        items: tuple[ManifestItem, ...],
    ) -> None:
        _validate_owned_directory(building, building_identity, self.building_root)
        with Session(self.engine) as session:
            begin_immediate(session)
            package = session.get(ExportPackage, package_id)
            if package is None or package.status != "BUILDING":
                raise PackageBlocked("package build state is stale")
            self._validate_current_items(session, items, building, manifest_digest)
            package.path = final_relative.as_posix()
            package.manifest_sha256 = manifest_digest
            package.status = "PUBLISHING"
            for item in items:
                session.add(
                    ExportPackageItem(
                        package_id=package_id,
                        receipt_id=item.receipt_id,
                        confirmed_revision=item.confirmed_revision,
                        original_sha256=item.original_sha256,
                    )
                )
            self.audit.append(
                action="package.publishing",
                actor_type="human",
                actor_id=actor,
                object_type="export_package",
                object_id=package_id,
                before_version=1,
                after_version=2,
                result="prepared",
                correlation_id=correlation_id,
                session=session,
            )
            session.flush()
            self._cut("before_publishing_commit", building)
            session.commit()
        self._cut("after_publishing_commit", building)

    def _reconcile_period(
        self, period: str, actor: str
    ) -> PackageBuildResult | None:
        with Session(self.engine) as session:
            pending = session.execute(
                select(ExportPackage.id, ExportPackage.status)
                .where(
                    ExportPackage.period == period,
                    ExportPackage.status.in_(("BUILDING", "PUBLISHING")),
                )
                .order_by(ExportPackage.created_at, ExportPackage.id)
            ).all()
            session.rollback()
        if len(pending) > 1:
            raise PackageBlocked("multiple pending publications require intervention")
        if not pending:
            return None
        package_id = pending[0].id
        status = pending[0].status
        audit_action = (
            "package.publishing" if status == "PUBLISHING" else "package.building"
        )
        with Session(self.engine) as session:
            correlation_id = session.scalar(
                select(AuditEvent.correlation_id)
                .where(
                    AuditEvent.action == audit_action,
                    AuditEvent.object_id == package_id,
                )
                .order_by(AuditEvent.occurred_at.desc())
                .limit(1)
            )
            session.rollback()
        if correlation_id is None:
            raise PackageBlocked("pending publication audit truth is missing")
        if status == "BUILDING":
            action = (
                "package.collision"
                if os.path.lexists(self.final_root / period / package_id)
                else "package.intervention"
            )
            self._record_retained_event(
                package_id,
                actor,
                correlation_id,
                action=action,
            )
            raise PackageBlocked("retained build requires intervention")
        return self._reconcile_publishing(
            package_id,
            actor=actor,
            correlation_id=correlation_id,
            building_identity=None,
        )

    def _reconcile_publishing(
        self,
        package_id: str,
        *,
        actor: str,
        correlation_id: str,
        building_identity: tuple[int, int] | None,
    ) -> PackageBuildResult:
        completed = self._completed_result(package_id)
        if completed is not None:
            return completed
        with Session(self.engine) as session:
            package = session.get(ExportPackage, package_id)
            if package is None or package.status != "PUBLISHING":
                raise PackageBlocked("package is not retryable publication truth")
            period = validate_period(package.period)
            manifest_digest = _canonical_digest(package.manifest_sha256)
            final_relative = Path("exports/final") / period / package_id
            if package.path != final_relative.as_posix():
                raise PackageBlocked("publishing path truth is invalid")
            session.rollback()
        building = self.building_root / package_id
        final = self.final_root / period / package_id
        _ensure_directory(self.data_root, final.parent)
        building_exists = os.path.lexists(building)
        final_exists = os.path.lexists(final)
        if building_exists and final_exists:
            self._record_retained_event(
                package_id, actor, correlation_id, action="package.collision"
            )
            raise PackageBlocked("final target collision requires intervention")
        if building_exists:
            if building_identity is not None:
                _validate_owned_directory(
                    building, building_identity, self.building_root
                )
            else:
                _validate_exact_package_directory(building, self.building_root)
            self._ensure_completion_marker(
                building, package_id, period, manifest_digest
            )
            _validate_package_tree(building, package_id, period, manifest_digest)
            self._cut("before_replace", building)
            _validate_package_tree(building, package_id, period, manifest_digest)
            if os.path.lexists(final):
                self._record_retained_event(
                    package_id, actor, correlation_id, action="package.collision"
                )
                raise PackageBlocked("final target collision requires intervention")
            try:
                _atomic_publish_no_replace(building, final)
            except FileExistsError as exc:
                self._record_retained_event(
                    package_id, actor, correlation_id, action="package.collision"
                )
                raise PackageBlocked(
                    "final target collision requires intervention"
                ) from exc
            except OSError as exc:
                raise PackageBlocked("atomic package publication failed") from exc
            if building_identity is not None and _identity(final) != building_identity:
                raise PackageBlocked("published package identity changed")
            _validate_package_tree(final, package_id, period, manifest_digest)
            if self._after_replace is not None:
                self._after_replace(final)
            self._cut("after_replace", final)
        elif final_exists:
            _validate_exact_package_directory(final, final.parent)
            _validate_package_tree(final, package_id, period, manifest_digest)
        else:
            raise PackageBlocked("publishing content is unavailable")
        return self._complete_publishing(
            package_id,
            actor=actor,
            correlation_id=correlation_id,
            final=final,
            final_relative=final_relative,
            manifest_digest=manifest_digest,
        )

    def _ensure_completion_marker(
        self, root: Path, package_id: str, period: str, manifest_digest: str
    ) -> None:
        marker_path = root / _COMPLETION_MARKER
        if os.path.lexists(marker_path):
            _validate_package_tree(root, package_id, period, manifest_digest)
            return
        manifest = _read_canonical_manifest(root / "manifest.json")
        if (
            manifest.get("package_id") != package_id
            or manifest.get("period") != period
            or sha256(_read_regular_bytes(root / "manifest.json")).hexdigest()
            != manifest_digest
        ):
            raise PackageBlocked("built manifest does not match publishing truth")
        expected_files = {
            "manifest.json",
            "receipts.csv",
            *(
                (manifest["adjustments_file"],)
                if isinstance(manifest.get("adjustments_file"), str)
                else ()
            ),
            *(
                item["relative_evidence_path"]
                for item in manifest.get("items", [])
                if isinstance(item, dict)
                and isinstance(item.get("relative_evidence_path"), str)
            ),
        }
        _validate_tree_entries(root, expected_files, marker_expected=False)
        files = [
            {
                "path": relative,
                "sha256": sha256(_read_regular_bytes(root / relative)).hexdigest(),
            }
            for relative in sorted(expected_files)
        ]
        marker = {
            "files": files,
            "manifest_sha256": manifest_digest,
            "package_id": package_id,
            "period": period,
            "schema_version": "finance-monthly-package-completion/v1",
        }
        _write_exclusive_bytes(marker_path, _canonical_json_bytes(marker))

    def _complete_publishing(
        self,
        package_id: str,
        *,
        actor: str,
        correlation_id: str,
        final: Path,
        final_relative: Path,
        manifest_digest: str,
    ) -> PackageBuildResult:
        _validate_package_tree(
            final, package_id, final_relative.parts[-2], manifest_digest
        )
        with Session(self.engine) as session:
            begin_immediate(session)
            package = session.get(ExportPackage, package_id)
            if package is None or package.status != "PUBLISHING":
                raise PackageBlocked("package publishing truth is stale")
            self._validate_database_items_against_tree(session, package_id, final)
            publishing_audit = session.scalar(
                select(AuditEvent.id).where(
                    AuditEvent.action == "package.publishing",
                    AuditEvent.object_id == package_id,
                    AuditEvent.result == "prepared",
                )
            )
            if publishing_audit is None:
                raise PackageBlocked("package publishing audit truth is missing")
            package.status = "COMPLETED"
            self.audit.append(
                action="package.completed",
                actor_type="human",
                actor_id=actor,
                object_type="export_package",
                object_id=package_id,
                before_version=2,
                after_version=3,
                result="success",
                correlation_id=correlation_id,
                session=session,
            )
            session.flush()
            self._cut("before_completed_commit", final)
            session.commit()
        self._cut("after_completed_commit", final)
        completed = self._completed_result(package_id)
        if completed is None:
            raise PackageBlocked("completed package truth is not consumable")
        return completed

    def _validate_database_items_against_tree(
        self, session: Session, package_id: str, root: Path
    ) -> None:
        manifest = _read_canonical_manifest(root / "manifest.json")
        raw_items = manifest.get("items")
        if not isinstance(raw_items, list):
            raise PackageBlocked("manifest items are invalid")
        stored = session.execute(
            select(
                ExportPackageItem.receipt_id,
                ExportPackageItem.confirmed_revision,
                ExportPackageItem.original_sha256,
            )
            .where(ExportPackageItem.package_id == package_id)
            .order_by(ExportPackageItem.receipt_id)
        ).all()
        expected = sorted(raw_items, key=lambda item: item.get("receipt_id", ""))
        if len(stored) != len(expected) or any(
            not isinstance(item, dict)
            or set(item) != set(_MANIFEST_FIELDS)
            or row.receipt_id != item["receipt_id"]
            or row.confirmed_revision != item["confirmed_revision"]
            or row.original_sha256 != item["original_sha256"]
            for row, item in zip(stored, expected, strict=True)
        ):
            raise PackageBlocked("database package items do not match manifest")

    def is_consumable(self, package_id: str) -> bool:
        try:
            _canonical_uuid(package_id)
        except (TypeError, ValueError):
            return False
        return self._completed_result(package_id) is not None

    def _validate_current_items(
        self,
        session: Session,
        items: tuple[ManifestItem, ...],
        building: Path,
        manifest_digest: str,
    ) -> None:
        try:
            current_manifest = sha256(
                _read_regular_bytes(building / "manifest.json")
            ).hexdigest()
        except OSError as exc:
            raise PackageBlocked("built manifest is unavailable") from exc
        if current_manifest != manifest_digest:
            raise PackageBlocked("built manifest hash mismatch")
        evidence_store = EvidenceStore(self.data_root)
        for item in items:
            receipt = session.get(Receipt, item.receipt_id)
            latest = session.scalar(
                select(ReviewVersion)
                .where(ReviewVersion.receipt_id == item.receipt_id)
                .order_by(ReviewVersion.revision.desc())
                .limit(1)
            )
            ledger = session.scalar(
                select(LedgerEntry).where(LedgerEntry.receipt_id == item.receipt_id)
            )
            if (
                receipt is None
                or receipt.state != ReceiptState.CONFIRMED.value
                or latest is None
                or latest.decision != ReceiptState.CONFIRMED.value
                or latest.revision != item.confirmed_revision
                or ledger is None
                or ledger.confirmed_revision != item.confirmed_revision
                or ledger.period != item.period
                or ledger.document_kind != item.document_kind
                or receipt.sha256 != item.original_sha256
            ):
                raise PackageBlocked("package preview became stale before publication")
            fields = _parse_fields(latest.fields_json)
            if (
                fields is None
                or fields.total_fen != item.total_fen
                or fields.currency != item.currency
            ):
                raise PackageBlocked("package preview became stale before publication")
            _verify_evidence(
                evidence_store,
                receipt.evidence_path, receipt.sha256, receipt.byte_size
            )
            try:
                copied_digest = sha256(
                    _read_regular_bytes(building / item.relative_evidence_path)
                ).hexdigest()
            except OSError as exc:
                raise PackageBlocked("copied evidence is unavailable") from exc
            if copied_digest != item.original_sha256:
                raise PackageBlocked("copied evidence hash mismatch")
        relation_payload = adjustment_manifest_for_receipts(
            session, {item.receipt_id for item in items}
        )
        if any(item.get("stale") is True for item in relation_payload):
            raise PackageBlocked("receipt adjustment relation changed before publication")

    def _completed_result(self, package_id: str) -> PackageBuildResult | None:
        try:
            with Session(self.engine) as session:
                package = session.get(ExportPackage, package_id)
                completed_audits = session.scalar(
                    select(func.count())
                    .select_from(AuditEvent)
                    .where(
                        AuditEvent.action == "package.completed",
                        AuditEvent.object_id == package_id,
                        AuditEvent.result == "success",
                    )
                )
                package_truth = (
                    None
                    if package is None
                    else (
                        package.period,
                        package.status,
                        package.path,
                        package.manifest_sha256,
                    )
                )
                session.rollback()
            if (
                package_truth is None
                or package_truth[1] != "COMPLETED"
                or completed_audits != 1
            ):
                return None
            period = validate_period(package_truth[0])
            digest = _canonical_digest(package_truth[3])
            final_relative = Path("exports/final") / period / package_id
            if package_truth[2] != final_relative.as_posix():
                return None
            final = self.data_root / final_relative
            _validate_package_tree(final, package_id, period, digest)
            with Session(self.engine) as session:
                self._validate_database_items_against_tree(session, package_id, final)
                manifest = _read_canonical_manifest(final / "manifest.json")
                self._validate_current_items(
                    session,
                    tuple(ManifestItem(**item) for item in manifest["items"]),
                    final,
                    digest,
                )
                session.rollback()
            if not self.audit.verify().ok:
                return None
            return PackageBuildResult(
                package_id=package_id,
                period=period,
                status="COMPLETED",
                path=final_relative,
                manifest_sha256=digest,
            )
        except BaseException:
            return None

    def _package_status(self, package_id: str) -> str | None:
        try:
            with Session(self.engine) as session:
                status = session.scalar(
                    select(ExportPackage.status).where(ExportPackage.id == package_id)
                )
                session.rollback()
            return status
        except BaseException:
            return None


def _fields_for_preview(
    session: Session, receipt_id: str, latest: ReviewVersion | None
) -> ReceiptDraftFields | None:
    raw: object | None = latest.fields_json if latest is not None else None
    if raw is None:
        candidate = session.scalar(
            select(FieldCandidate)
            .where(FieldCandidate.receipt_id == receipt_id)
            .order_by(literal_column("field_candidates.rowid").desc())
            .limit(1)
        )
        raw = candidate.fields_json if candidate is not None else None
    try:
        if isinstance(raw, str):
            return ReceiptDraftFields.model_validate_json(raw, strict=True)
        return ReceiptDraftFields.model_validate(raw, strict=True)
    except (TypeError, ValueError, ValidationError):
        return None


def _parse_fields(raw: object) -> ReceiptFields | None:
    try:
        if isinstance(raw, str):
            return ReceiptFields.model_validate_json(raw, strict=True)
        return ReceiptFields.model_validate(raw, strict=True)
    except (TypeError, ValueError, ValidationError):
        return None


def _field_period(fields: ReceiptDraftFields | None) -> str | None:
    return fields.issue_date.strftime("%Y-%m") if fields and fields.issue_date else None


def _controlled_root(data_root: Path) -> Path:
    root = Path(data_root)
    if not root.is_absolute():
        raise ValueError("data root must be absolute")
    if not root.exists() or not root.is_dir() or _is_reparse(root):
        raise ValueError("data root must be a controlled directory")
    resolved = root.resolve(strict=True)
    if resolved != root:
        raise ValueError("data root must be canonical")
    return resolved


def _canonical_uuid(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("package id must be text")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError("package id must be a canonical UUID") from exc
    if str(parsed) != value:
        raise ValueError("package id must be a canonical UUID")
    return value


def _canonical_digest(value: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or value != value.lower()
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError("digest must be canonical lowercase SHA-256")
    return value


def _secret_digest(value: object) -> str:
    if not isinstance(value, str) or len(value) < 16:
        raise ValueError("capability material must be non-empty opaque text")
    return sha256(value.encode("utf-8")).hexdigest()


def _atomic_publish_no_replace(source: Path, destination: Path) -> None:
    if os.name != "nt":
        raise OSError(
            errno.ENOTSUP,
            "atomic no-replace package publication is unsupported",
            os.fspath(destination),
        )
    _windows_move_file_no_replace(source, destination)


def _windows_move_file_no_replace(source: Path, destination: Path) -> None:
    import ctypes
    from ctypes import wintypes

    move_file_ex = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
    move_file_ex.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    move_file_ex.restype = wintypes.BOOL
    movefile_write_through = 0x00000008
    if move_file_ex(
        os.fspath(source), os.fspath(destination), movefile_write_through
    ):
        return
    error = ctypes.get_last_error()
    if error in {80, 183}:
        raise FileExistsError(error, "final target already exists", destination)
    raise ctypes.WinError(error)


def _ensure_directory(root: Path, target: Path) -> None:
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise PackageBlocked("package path escapes private root") from exc
    if any(part in {"", ".", ".."} for part in relative.parts):
        raise PackageBlocked("package path is not canonical")
    current = root
    _validate_directory(root, current)
    for part in relative.parts:
        current = current / part
        if not os.path.lexists(current):
            current.mkdir()
        _validate_directory(root, current)


def _validate_directory(root: Path, path: Path) -> None:
    if not os.path.lexists(path) or _is_reparse(path) or not path.is_dir():
        raise PackageBlocked("package path is not a controlled directory")
    try:
        path.resolve(strict=True).relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise PackageBlocked("package path escapes private root") from exc


def _identity(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return int(stat.st_dev), int(stat.st_ino)


def _is_reparse(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        if hasattr(path, "is_junction") and path.is_junction():
            return True
        return bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
    except OSError:
        return True


def _copy_and_hash(source: Path, destination: Path) -> str:
    hasher = sha256()
    source_fd: int | None = None
    destination_fd: int | None = None
    try:
        source_fd = _open_regular_read_fd(source)
        destination_fd = _open_exclusive_write_fd(destination)
        while chunk := os.read(source_fd, 1024 * 1024):
            _write_fd_all(destination_fd, chunk)
            hasher.update(chunk)
        os.fsync(destination_fd)
        _validate_open_identity(destination, destination_fd)
        _validate_open_identity(source, source_fd)
    except OSError as exc:
        raise PackageBlocked("evidence copy failed") from exc
    finally:
        if destination_fd is not None:
            os.close(destination_fd)
        if source_fd is not None:
            os.close(source_fd)
    return hasher.hexdigest()


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _write_exclusive_bytes(path: Path, value: bytes) -> None:
    descriptor: int | None = None
    try:
        descriptor = _open_exclusive_write_fd(path)
        _write_fd_all(descriptor, value)
        os.fsync(descriptor)
        _validate_open_identity(path, descriptor)
    except OSError as exc:
        raise PackageBlocked("package file write failed") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _write_fd_all(descriptor: int, value: bytes) -> None:
    view = memoryview(value)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("short package write")
        view = view[written:]


def _read_regular_bytes(path: Path) -> bytes:
    descriptor: int | None = None
    chunks: list[bytes] = []
    try:
        descriptor = _open_regular_read_fd(path)
        while chunk := os.read(descriptor, 1024 * 1024):
            chunks.append(chunk)
        _validate_open_identity(path, descriptor)
    except OSError as exc:
        raise PackageBlocked("package tree contains an unsafe file") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    return b"".join(chunks)


def _open_regular_read_fd(path: Path) -> int:
    before = path.lstat()
    if _stat_is_reparse(before) or not stat.S_ISREG(before.st_mode):
        raise OSError("path is not a no-follow regular file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or _stat_identity(opened) != _stat_identity(before):
            raise OSError("regular file identity changed during open")
        _validate_open_identity(path, descriptor)
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _open_exclusive_write_fd(path: Path) -> int:
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = os.open(path, flags, 0o600)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise OSError("created package path is not a regular file")
        _validate_open_identity(path, descriptor)
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _validate_open_identity(path: Path, descriptor: int) -> None:
    opened = os.fstat(descriptor)
    current = path.lstat()
    if (
        _stat_is_reparse(current)
        or not stat.S_ISREG(current.st_mode)
        or _stat_identity(opened) != _stat_identity(current)
    ):
        raise OSError("package file identity changed")


def _stat_identity(value: os.stat_result) -> tuple[int, int]:
    return int(value.st_dev), int(value.st_ino)


def _stat_is_reparse(value: os.stat_result) -> bool:
    return bool(getattr(value, "st_file_attributes", 0) & 0x400)


def _read_canonical_manifest(path: Path) -> dict[str, object]:
    raw = _read_regular_bytes(path)
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageBlocked("manifest is not canonical JSON") from exc
    base_keys = {"items", "package_id", "period", "schema_version"}
    if (
        not isinstance(value, dict)
        or set(value) not in (base_keys, base_keys | {"adjustments_file"})
        or value.get("schema_version") != "finance-monthly-package/v1"
        or _canonical_json_bytes(value) != raw
    ):
        raise PackageBlocked("manifest is not canonical JSON")
    if "adjustments_file" in value and value.get("adjustments_file") != "adjustments.json":
        raise PackageBlocked("manifest adjustment file is invalid")
    items = value.get("items")
    if not isinstance(items, list):
        raise PackageBlocked("manifest items are invalid")
    for item in items:
        if not isinstance(item, dict) or set(item) != set(_MANIFEST_FIELDS):
            raise PackageBlocked("manifest item fields are invalid")
        _canonical_uuid(item.get("receipt_id"))
        if type(item.get("confirmed_revision")) is not int or item["confirmed_revision"] < 1:
            raise PackageBlocked("manifest revision is invalid")
        _canonical_digest(item.get("original_sha256"))
        relative = item.get("relative_evidence_path")
        if not isinstance(relative, str):
            raise PackageBlocked("manifest evidence path is invalid")
        validate_controlled_relative_path(relative)
        validate_document_kind(item.get("document_kind"))
        validate_period(item.get("period"))
        if type(item.get("total_fen")) is not int or item["total_fen"] < 0:
            raise PackageBlocked("manifest total is invalid")
        if item.get("currency") != "CNY":
            raise PackageBlocked("manifest currency is invalid")
    return value


def _read_canonical_adjustments(path: Path) -> list[dict[str, object]]:
    raw = _read_regular_bytes(path)
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageBlocked("adjustment evidence is not canonical JSON") from exc
    if not isinstance(value, list) or not value or _canonical_json_bytes(value) != raw:
        raise PackageBlocked("adjustment evidence is invalid")
    required = {
        "id",
        "original_receipt_id",
        "adjustment_receipt_id",
        "relation_type",
        "relation_label",
        "reason",
        "effective_on",
        "original_revision",
        "adjustment_revision",
        "original_fields",
        "adjustment_fields",
        "created_at",
        "actor_id",
        "correlation_id",
        "stale",
    }
    for item in value:
        if not isinstance(item, dict) or set(item) != required:
            raise PackageBlocked("adjustment evidence fields are invalid")
        for key in ("id", "original_receipt_id", "adjustment_receipt_id", "correlation_id"):
            _canonical_uuid(item.get(key))
        if item.get("relation_type") not in {"RED_LETTER", "VOID"}:
            raise PackageBlocked("adjustment relation type is invalid")
        if item.get("relation_label") not in {"红字/红冲发票", "作废发票"}:
            raise PackageBlocked("adjustment relation label is invalid")
        if not isinstance(item.get("reason"), str) or not item["reason"].strip():
            raise PackageBlocked("adjustment reason is invalid")
        try:
            date.fromisoformat(str(item.get("effective_on")))
        except ValueError as exc:
            raise PackageBlocked("adjustment effective date is invalid") from exc
        if type(item.get("original_revision")) is not int or item["original_revision"] < 1:
            raise PackageBlocked("adjustment original revision is invalid")
        if type(item.get("adjustment_revision")) is not int or item["adjustment_revision"] < 1:
            raise PackageBlocked("adjustment revision is invalid")
        if not isinstance(item.get("original_fields"), dict) or not isinstance(item.get("adjustment_fields"), dict):
            raise PackageBlocked("adjustment field snapshots are invalid")
        if not isinstance(item.get("created_at"), str) or not isinstance(item.get("actor_id"), str):
            raise PackageBlocked("adjustment audit fields are invalid")
        if type(item.get("stale")) is not bool:
            raise PackageBlocked("adjustment status is invalid")
    return value


def _validate_package_tree(
    root: Path, package_id: str, period: str, manifest_digest: str
) -> dict[str, object]:
    _validate_exact_package_directory(root, root.parent)
    marker_raw = _read_regular_bytes(root / _COMPLETION_MARKER)
    try:
        marker = json.loads(marker_raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageBlocked("completion marker is invalid") from exc
    if (
        not isinstance(marker, dict)
        or set(marker)
        != {"files", "manifest_sha256", "package_id", "period", "schema_version"}
        or marker.get("schema_version")
        != "finance-monthly-package-completion/v1"
        or marker.get("package_id") != package_id
        or marker.get("period") != period
        or marker.get("manifest_sha256") != manifest_digest
        or _canonical_json_bytes(marker) != marker_raw
    ):
        raise PackageBlocked("completion marker does not match package truth")
    manifest = _read_canonical_manifest(root / "manifest.json")
    if manifest.get("package_id") != package_id or manifest.get("period") != period:
        raise PackageBlocked("manifest identity does not match package truth")
    if sha256(_read_regular_bytes(root / "manifest.json")).hexdigest() != manifest_digest:
        raise PackageBlocked("manifest hash does not match package truth")
    raw_files = marker.get("files")
    if not isinstance(raw_files, list):
        raise PackageBlocked("completion marker file list is invalid")
    files: dict[str, str] = {}
    for entry in raw_files:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
            raise PackageBlocked("completion marker file entry is invalid")
        relative = entry.get("path")
        digest = entry.get("sha256")
        if not isinstance(relative, str) or relative == _COMPLETION_MARKER:
            raise PackageBlocked("completion marker file path is invalid")
        validate_controlled_relative_path(relative)
        _canonical_digest(digest)
        if relative in files:
            raise PackageBlocked("completion marker contains duplicate paths")
        files[relative] = digest
    if list(files) != sorted(files):
        raise PackageBlocked("completion marker paths are not canonical")
    expected_files = {
        "manifest.json",
        "receipts.csv",
        *(
            (manifest["adjustments_file"],)
            if isinstance(manifest.get("adjustments_file"), str)
            else ()
        ),
        *(
            item["relative_evidence_path"]
            for item in manifest["items"]
            if isinstance(item, dict)
        ),
    }
    if set(files) != expected_files:
        raise PackageBlocked("completion marker files do not match manifest")
    if isinstance(manifest.get("adjustments_file"), str):
        _read_canonical_adjustments(root / manifest["adjustments_file"])
    before = _validate_tree_entries(root, expected_files, marker_expected=True)
    for relative, digest in files.items():
        if sha256(_read_regular_bytes(root / relative)).hexdigest() != digest:
            raise PackageBlocked("package tree hash mismatch")
    after = _validate_tree_entries(root, expected_files, marker_expected=True)
    if before != after:
        raise PackageBlocked("package tree changed during validation")
    return marker


def _validate_tree_entries(
    root: Path, expected_files: set[str], *, marker_expected: bool
) -> dict[str, tuple[object, ...]]:
    expected_directories: set[str] = set()
    for relative in expected_files:
        validate_controlled_relative_path(relative)
        parent = Path(relative).parent
        while parent != Path("."):
            expected_directories.add(parent.as_posix())
            parent = parent.parent
    expected = set(expected_files)
    if marker_expected:
        expected.add(_COMPLETION_MARKER)
    snapshot: dict[str, tuple[object, ...]] = {}

    def walk(directory: Path) -> None:
        directory_before = directory.lstat()
        if _stat_is_reparse(directory_before) or not stat.S_ISDIR(directory_before.st_mode):
            raise PackageBlocked("package tree contains a reparse directory")
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            raise PackageBlocked("package tree cannot be enumerated") from exc
        for entry in entries:
            target = Path(entry.path)
            relative = target.relative_to(root).as_posix()
            value = target.lstat()
            if entry.is_symlink() or _stat_is_reparse(value):
                raise PackageBlocked("package tree contains a reparse descendant")
            identity = (
                int(value.st_dev),
                int(value.st_ino),
                int(value.st_size),
                int(value.st_mtime_ns),
            )
            if stat.S_ISDIR(value.st_mode):
                if relative not in expected_directories:
                    raise PackageBlocked("package tree contains an unexpected directory")
                snapshot[relative] = ("directory", *identity)
                walk(Path(entry.path))
            elif stat.S_ISREG(value.st_mode):
                if relative not in expected:
                    raise PackageBlocked("package tree contains an unexpected file")
                snapshot[relative] = ("file", *identity)
            else:
                raise PackageBlocked("package tree contains a non-regular entry")
        directory_after = directory.lstat()
        if _stat_identity(directory_before) != _stat_identity(directory_after):
            raise PackageBlocked("package directory changed during enumeration")

    walk(root)
    actual_files = {
        relative for relative, identity in snapshot.items() if identity[0] == "file"
    }
    actual_directories = {
        relative
        for relative, identity in snapshot.items()
        if identity[0] == "directory"
    }
    if actual_files != expected or actual_directories != expected_directories:
        raise PackageBlocked("package tree is incomplete")
    return snapshot


def _validate_exact_package_directory(path: Path, expected_parent: Path) -> None:
    if path.parent != expected_parent or _is_reparse(path) or not path.is_dir():
        raise PackageBlocked("package directory is not an exact controlled target")
    try:
        if path.resolve(strict=True) != path:
            raise PackageBlocked("package directory is not canonical")
    except (OSError, RuntimeError) as exc:
        raise PackageBlocked("package directory cannot be resolved") from exc


def _verify_evidence(
    store: EvidenceStore,
    evidence_path: str,
    digest: str,
    byte_size: int,
) -> Path:
    try:
        return store.verify(evidence_path, digest, byte_size)
    except EvidenceIntegrityError as exc:
        raise PackageBlocked("receipt evidence failed integrity verification") from exc


def _validate_owned_directory(
    path: Path, expected_identity: tuple[int, int], building_root: Path
) -> None:
    if (
        path.parent != building_root
        or _is_reparse(building_root)
        or _is_reparse(path)
        or not path.is_dir()
    ):
        raise PackageBlocked("building target is not owned by this build")
    try:
        if building_root.resolve(strict=True) != building_root:
            raise PackageBlocked("building root is not canonical")
        if path.resolve(strict=True) != path:
            raise PackageBlocked("building target is not canonical")
    except (OSError, RuntimeError) as exc:
        raise PackageBlocked("building target could not be resolved") from exc
    if _identity(path) != expected_identity:
        raise PackageBlocked("building target identity changed")


def _is_owned_final(path: Path, expected_identity: tuple[int, int]) -> bool:
    try:
        return (
            os.path.lexists(path)
            and not _is_reparse(path)
            and path.is_dir()
            and path.resolve(strict=True) == path
            and _identity(path) == expected_identity
        )
    except OSError:
        return False
