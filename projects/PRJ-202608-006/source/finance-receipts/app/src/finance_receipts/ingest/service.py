from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from time import sleep
from typing import Callable
import uuid

from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.domain.enums import ReceiptState
from finance_receipts.ingest.evidence_store import (
    EvidenceIntegrityError,
    EvidenceSnapshot,
    EvidenceStore,
)
from finance_receipts.ingest.file_validation import (
    RejectedInputError,
    StableSource,
    StatResult,
    prepare_stable_source,
    safe_rejected_source_name,
    validate_source_name,
)
from finance_receipts.jobs.queue import JobQueue
from finance_receipts.persistence.models import (
    Receipt,
    ReceiptSource,
)
from finance_receipts.persistence.uow import begin_immediate


class IngestPersistenceError(RuntimeError):
    pass


class IngestBusyError(IngestPersistenceError):
    pass


class DuplicateSourceNotFound(LookupError):
    pass


class DuplicateSourceConflict(ValueError):
    pass


@dataclass(frozen=True)
class SourceResult:
    id: str
    source_name: str
    state: str
    receipt_id: str | None
    duplicate_of_receipt_id: str | None


@dataclass(frozen=True)
class ReceiptResult:
    id: str
    sha256: str
    byte_size: int
    mime_type: str
    evidence_path: str
    state: str


@dataclass(frozen=True)
class IngestResult:
    source: SourceResult
    receipt: ReceiptResult | None
    evidence_path: Path | None
    evidence_relative_path: str | None


class IngestService:
    def __init__(
        self,
        *,
        inbox: Path,
        data_root: Path,
        engine: Engine,
        sleeper: Callable[[float], None] = sleep,
        stat_reader: Callable[[Path], StatResult] = os.stat,
        evidence_store: EvidenceStore | None = None,
    ) -> None:
        self.inbox = Path(inbox)
        self.data_root = Path(data_root)
        self.engine = engine
        self.sleeper = sleeper
        self.stat_reader = stat_reader
        self.evidence_store = evidence_store or EvidenceStore(self.data_root)
        self.audit_store = AuditStore(self.engine)
        self.job_queue = JobQueue(self.engine)
        if self.evidence_store.data_root.resolve() != self.data_root.resolve():
            raise ValueError("evidence store data root must match service data root")

    def accept(self, source: Path, *, source_name: str | None = None) -> IngestResult:
        source_path = Path(source)
        supplied_name: object = (
            source_name if source_name is not None else source_path.name
        )
        try:
            recorded_name = validate_source_name(supplied_name)
        except RejectedInputError as exc:
            return self._persist_preparation_rejection(
                source_path,
                safe_rejected_source_name(supplied_name),
                reason=str(exc),
            )
        try:
            stable = prepare_stable_source(
                source_path,
                self.inbox,
                source_name=recorded_name,
                sleeper=self.sleeper,
                stat_reader=self.stat_reader,
            )
        except RejectedInputError as exc:
            return self._persist_preparation_rejection(
                source_path,
                recorded_name,
                reason=str(exc),
            )

        snapshot: EvidenceSnapshot | None = None
        try:
            snapshot = self.evidence_store.capture(stable)
            mime_type = self.evidence_store.validate_format(
                snapshot,
                stable.extension,
            )
        except (RejectedInputError, EvidenceIntegrityError) as exc:
            fingerprint = self._occurrence_fingerprint(
                stable,
                snapshot.digest if snapshot is not None else "unavailable",
            )
            if snapshot is not None:
                self.evidence_store.cleanup(snapshot)
            return self._persist_snapshot_rejection(
                stable,
                fingerprint=fingerprint,
                reason=str(exc),
            )

        fingerprint = self._occurrence_fingerprint(stable, snapshot.digest)
        correlation_id = str(uuid.uuid4())
        try:
            return self._run_serialized(
                lambda session: self._decide_snapshot(
                    session,
                    stable=stable,
                    snapshot=snapshot,
                    mime_type=mime_type,
                    fingerprint=fingerprint,
                    correlation_id=correlation_id,
                )
            )
        finally:
            self.evidence_store.cleanup(snapshot)

    def close_duplicate(self, source_id: str, *, actor: str) -> IngestResult:
        """Close one duplicate occurrence, never the original receipt or files."""
        try:
            if not isinstance(source_id, str) or str(uuid.UUID(source_id)) != source_id:
                raise ValueError()
        except (ValueError, AttributeError) as exc:
            raise ValueError("source id must be a canonical UUID") from exc
        if (
            not isinstance(actor, str)
            or not actor
            or actor != actor.strip()
            or len(actor) > 64
            or any(ord(character) < 32 or ord(character) == 127 for character in actor)
        ):
            raise ValueError("human actor must be canonical non-empty text")

        def close_in_session(session: Session) -> IngestResult:
            source = session.get(ReceiptSource, source_id)
            if source is None:
                raise DuplicateSourceNotFound("receipt source not found")
            if source.state not in {
                ReceiptState.DUPLICATE_HELD.value,
                ReceiptState.CLOSED_DUPLICATE.value,
            }:
                raise DuplicateSourceConflict("source is not a duplicate occurrence")
            if not source.receipt_id or source.receipt_id != source.duplicate_of_receipt_id:
                raise DuplicateSourceConflict("duplicate original link is inconsistent")
            receipt = session.get(Receipt, source.receipt_id)
            if receipt is None:
                raise DuplicateSourceConflict("duplicate original is unavailable")
            self.evidence_store.verify(receipt.evidence_path, receipt.sha256, receipt.byte_size)
            if source.state == ReceiptState.DUPLICATE_HELD.value:
                source.state = ReceiptState.CLOSED_DUPLICATE.value
                self.audit_store.append(
                    session=session,
                    occurred_at=datetime.now(timezone.utc),
                    actor_type="human",
                    actor_id=actor,
                    action="source.close_duplicate",
                    object_type="receipt_source",
                    object_id=source.id,
                    before_version=None,
                    after_version=None,
                    result=ReceiptState.CLOSED_DUPLICATE.value,
                    correlation_id=str(uuid.uuid4()),
                )
                session.flush()
            return self._result(source, receipt, Path(receipt.evidence_path))

        return self._run_serialized(close_in_session)

    def _decide_snapshot(
        self,
        session: Session,
        *,
        stable: StableSource,
        snapshot: EvidenceSnapshot,
        mime_type: str,
        fingerprint: str,
        correlation_id: str,
    ) -> IngestResult:
        existing_source = session.scalar(
            select(ReceiptSource).where(
                ReceiptSource.source_fingerprint == fingerprint
            )
        )
        if existing_source is not None:
            return self._return_existing_occurrence(
                session,
                existing_source,
                correlation_id=correlation_id,
            )

        source_record = self._new_source(
            fingerprint=fingerprint,
            source_name=stable.source_name,
        )
        session.add(source_record)
        session.flush()
        try:
            source_record.state = ReceiptState.HASHED.value
            duplicate = session.scalar(
                select(Receipt).where(
                    Receipt.sha256 == snapshot.digest,
                    Receipt.byte_size == snapshot.byte_size,
                )
            )
            if duplicate is not None:
                self.evidence_store.verify(
                    duplicate.evidence_path,
                    duplicate.sha256,
                    duplicate.byte_size,
                )
                source_record.state = ReceiptState.DUPLICATE_HELD.value
                source_record.receipt_id = duplicate.id
                source_record.duplicate_of_receipt_id = duplicate.id
                session.flush()
                return self._result(
                    source_record,
                    duplicate,
                    Path(duplicate.evidence_path),
                )

            relative = self.evidence_store.publish(snapshot)
            self.evidence_store.verify(
                relative,
                snapshot.digest,
                snapshot.byte_size,
            )
            receipt = Receipt(
                id=str(uuid.uuid4()),
                sha256=snapshot.digest,
                byte_size=snapshot.byte_size,
                mime_type=mime_type,
                evidence_path=relative.as_posix(),
                state=ReceiptState.EVIDENCE_STORED.value,
                row_version=1,
            )
            session.add(receipt)
            session.flush()
            source_record.receipt_id = receipt.id
            occurred_at = datetime.now(timezone.utc)
            self.audit_store.append(
                session=session,
                occurred_at=occurred_at,
                actor_type="system",
                actor_id=None,
                action="RECEIPT_INGESTED",
                object_type="receipt",
                object_id=receipt.id,
                before_version=None,
                after_version=receipt.row_version,
                result=receipt.state,
                correlation_id=correlation_id,
            )
            job = self.job_queue.enqueue(
                session=session,
                receipt_id=receipt.id,
                operation="OCR",
                input_version="v1",
                provider_profile="default",
                now=occurred_at,
            )
            self.audit_store.append(
                session=session,
                occurred_at=occurred_at,
                actor_type="system",
                actor_id=None,
                action="OCR_REQUESTED",
                object_type="job",
                object_id=job.id,
                before_version=None,
                after_version=None,
                result=job.status,
                correlation_id=correlation_id,
            )
            return self._result(source_record, receipt, relative)
        except (RejectedInputError, EvidenceIntegrityError) as exc:
            self._reject_source(
                session,
                source_record,
                correlation_id=correlation_id,
                reason=str(exc),
            )
            session.flush()
            return self._result(source_record, None, None)

    def count_evidence_objects(self) -> int:
        evidence_root = self.data_root / "evidence" / "sha256"
        if not evidence_root.exists():
            return 0
        return sum(
            1
            for path in evidence_root.rglob("*")
            if path.is_file()
            and len(path.name) == 64
            and all(character in "0123456789abcdef" for character in path.name)
        )

    def _persist_preparation_rejection(
        self,
        source: Path,
        source_name: str,
        *,
        reason: str,
    ) -> IngestResult:
        fingerprint = self._fallback_fingerprint(source, source_name)
        return self._run_serialized(
            lambda session: self._persist_rejection_in_session(
                session,
                fingerprint=fingerprint,
                source_name=source_name,
                reason=reason,
            )
        )

    def _persist_snapshot_rejection(
        self,
        stable: StableSource,
        *,
        fingerprint: str,
        reason: str,
    ) -> IngestResult:
        return self._run_serialized(
            lambda session: self._persist_rejection_in_session(
                session,
                fingerprint=fingerprint,
                source_name=stable.source_name,
                reason=reason,
            )
        )

    def _persist_rejection_in_session(
        self,
        session: Session,
        *,
        fingerprint: str,
        source_name: str,
        reason: str,
    ) -> IngestResult:
        existing = session.scalar(
            select(ReceiptSource).where(
                ReceiptSource.source_fingerprint == fingerprint
            )
        )
        if existing is not None:
            return self._result(existing, None, None)
        source_record = self._new_source(
            fingerprint=fingerprint,
            source_name=source_name,
        )
        session.add(source_record)
        session.flush()
        self._reject_source(
            session,
            source_record,
            correlation_id=str(uuid.uuid4()),
            reason=reason,
        )
        session.flush()
        return self._result(source_record, None, None)

    def _return_existing_occurrence(
        self,
        session: Session,
        source: ReceiptSource,
        *,
        correlation_id: str,
    ) -> IngestResult:
        if source.state == ReceiptState.REJECTED_INPUT.value:
            return self._result(source, None, None)
        receipt_id = source.receipt_id or source.duplicate_of_receipt_id
        receipt = session.get(Receipt, receipt_id) if receipt_id is not None else None
        try:
            if receipt is None:
                raise EvidenceIntegrityError(
                    "existing occurrence does not reference a receipt"
                )
            self.evidence_store.verify(
                receipt.evidence_path,
                receipt.sha256,
                receipt.byte_size,
            )
        except EvidenceIntegrityError as exc:
            self._reject_source(
                session,
                source,
                correlation_id=correlation_id,
                reason=str(exc),
            )
            session.flush()
            return self._result(source, None, None)
        return self._result(source, receipt, Path(receipt.evidence_path))

    def _run_serialized(
        self,
        action: Callable[[Session], IngestResult],
    ) -> IngestResult:
        last_error: IntegrityError | OperationalError | None = None
        for attempt in range(3):
            with Session(self.engine) as session:
                try:
                    begin_immediate(session)
                    result = action(session)
                    session.commit()
                    return result
                except IntegrityError as exc:
                    session.rollback()
                    if not self._is_target_unique_error(exc):
                        raise IngestPersistenceError(
                            "non-convergent persistence failure"
                        ) from None
                    last_error = exc
                except OperationalError as exc:
                    session.rollback()
                    if not self._is_busy_error(exc):
                        raise IngestPersistenceError(
                            "non-convergent persistence failure"
                        ) from None
                    last_error = exc
            if attempt < 2:
                sleep(0.05 * (attempt + 1))
        assert last_error is not None
        if isinstance(last_error, OperationalError):
            raise IngestBusyError(
                "database remained busy after 3 attempts"
            ) from None
        raise IngestPersistenceError(
            "target uniqueness conflict did not converge after 3 attempts"
        ) from None

    @staticmethod
    def _is_busy_error(error: OperationalError) -> bool:
        code = getattr(error.orig, "sqlite_errorcode", None)
        if not isinstance(code, int):
            return False
        primary_code = code & 0xFF
        return primary_code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}

    @staticmethod
    def _is_target_unique_error(error: IntegrityError) -> bool:
        code = getattr(error.orig, "sqlite_errorcode", None)
        if code != sqlite3.SQLITE_CONSTRAINT_UNIQUE:
            return False
        message = str(error.orig)
        return message in {
            "UNIQUE constraint failed: receipt_sources.source_fingerprint",
            "UNIQUE constraint failed: receipts.sha256, receipts.byte_size",
            "UNIQUE constraint failed: jobs.idempotency_key",
        }

    def _new_source(self, *, fingerprint: str, source_name: str) -> ReceiptSource:
        return ReceiptSource(
            id=str(uuid.uuid4()),
            channel="inbox",
            source_name=source_name,
            source_fingerprint=fingerprint,
            state=ReceiptState.RECEIVED.value,
            discovered_at=datetime.now(timezone.utc),
            duplicate_of_receipt_id=None,
            receipt_id=None,
        )

    def _occurrence_fingerprint(self, source: StableSource, digest: str) -> str:
        identity = source.signature
        canonical_relative = source.inbox_relative_path
        if os.name == "nt":
            canonical_relative = canonical_relative.casefold()
        material = json.dumps(
            {
                "byte_size": identity.byte_size,
                "channel": "inbox",
                "device": identity.device,
                "digest": digest,
                "inode": identity.inode,
                "mtime_ns": identity.mtime_ns,
                "relative_path": canonical_relative,
                "source_name": source.source_name,
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        return sha256(material.encode("utf-8")).hexdigest()

    def _fallback_fingerprint(self, source: Path, source_name: str) -> str:
        absolute = os.path.abspath(source)
        if os.name == "nt":
            absolute = absolute.casefold()
        identity: dict[str, int] | None = None
        try:
            stat = os.stat(source)
            identity = {
                "byte_size": int(stat.st_size),
                "device": int(stat.st_dev),
                "inode": int(stat.st_ino),
                "mtime_ns": int(stat.st_mtime_ns),
            }
        except OSError:
            pass
        material = json.dumps(
            {
                "absolute_path": absolute,
                "identity": identity,
                "kind": "rejected",
                "source_name": source_name,
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        return sha256(material.encode("utf-8")).hexdigest()

    def _reject_source(
        self,
        session: Session,
        source: ReceiptSource,
        *,
        correlation_id: str,
        reason: str,
    ) -> None:
        source.state = ReceiptState.REJECTED_INPUT.value
        del reason
        self.audit_store.append(
            session=session,
            occurred_at=datetime.now(timezone.utc),
            actor_type="system",
            actor_id=None,
            action="INGEST_REJECTED",
            object_type="receipt_source",
            object_id=source.id,
            before_version=None,
            after_version=None,
            result=ReceiptState.REJECTED_INPUT.value,
            correlation_id=correlation_id,
        )

    def _result(
        self,
        source: ReceiptSource,
        receipt: Receipt | None,
        relative: Path | None,
    ) -> IngestResult:
        source_result = SourceResult(
            id=source.id,
            source_name=source.source_name,
            state=source.state,
            receipt_id=source.receipt_id,
            duplicate_of_receipt_id=source.duplicate_of_receipt_id,
        )
        receipt_result = None
        if receipt is not None:
            receipt_result = ReceiptResult(
                id=receipt.id,
                sha256=receipt.sha256,
                byte_size=receipt.byte_size,
                mime_type=receipt.mime_type,
                evidence_path=receipt.evidence_path,
                state=receipt.state,
            )
            if relative is None:
                relative = Path(receipt.evidence_path)
        relative_text = relative.as_posix() if relative is not None else None
        absolute = self.data_root / relative if relative is not None else None
        return IngestResult(
            source=source_result,
            receipt=receipt_result,
            evidence_path=absolute,
            evidence_relative_path=relative_text,
        )
