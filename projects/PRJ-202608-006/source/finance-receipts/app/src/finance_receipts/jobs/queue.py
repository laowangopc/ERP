from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TypeVar
import uuid

from sqlalchemy import Engine, and_, or_, select, update
from sqlalchemy.orm import Session

from finance_receipts.jobs.retry import next_delay_seconds
from finance_receipts.persistence.models import Job
from finance_receipts.persistence.uow import begin_immediate, require_serialized
from finance_receipts.providers.budget import (
    ReservationTransition,
    apply_reservation_transition,
)


_Result = TypeVar("_Result")
_CLAIMABLE = ("PENDING", "RETRY", "RUNNING")


@dataclass(frozen=True)
class JobLeaseView:
    id: str
    idempotency_key: str
    operation: str
    status: str
    attempt: int
    lease_owner: str
    lease_until: datetime


# Keep the former public name importable, but bind it to the controlled DTO.
# Legacy ``kind``/``fields`` construction now fails at the call boundary.
ResultInsert = ReservationTransition


@dataclass(frozen=True, init=False)
class ResultBatch:
    records: tuple[ReservationTransition, ...]

    def __init__(self, records: Iterable[ReservationTransition]) -> None:
        if isinstance(records, (str, bytes, Mapping)):
            raise TypeError(
                "ResultBatch records must be ReservationTransition values"
            )
        try:
            copied = tuple(records)
        except TypeError as exc:
            raise TypeError(
                "ResultBatch records must be ReservationTransition values"
            ) from exc
        if not copied:
            raise ValueError("ResultBatch must contain at least one result")
        if any(type(record) is not ReservationTransition for record in copied):
            raise TypeError(
                "ResultBatch records must be ReservationTransition values"
            )
        object.__setattr__(self, "records", copied)


class JobQueue:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def enqueue_index_refresh(self, content_digest: str):
        """Coalesce one derived target; only completed work can begin a new repair cycle."""
        if (type(content_digest) is not str or len(content_digest)!=64
                or any(c not in '0123456789abcdef' for c in content_digest)):
            raise ValueError("index content digest must be canonical")
        key=f"private-index:INDEX:{content_digest}:derived"
        def action(session):
            job=session.scalar(select(Job).where(Job.idempotency_key==key))
            if job is None:
                job=Job(id=str(uuid.uuid4()),idempotency_key=key,operation="INDEX",status="PENDING",attempt=0,
                    next_run_at=datetime.now(timezone.utc),lease_owner=None,lease_until=None,lease_token=str(uuid.uuid4()))
                session.add(job)
            elif job.status=="COMPLETED":
                # A->B->A or an absent restored index is new repair, not old successful output.
                job.status="PENDING";job.next_run_at=datetime.now(timezone.utc);job.attempt=0
                job.lease_owner=None;job.lease_until=None;job.lease_token=str(uuid.uuid4())
            # Pending/retry/paused work is retained, including its bounded retry budget.
            return job.id
        return self._write(action,session=None)

    def claim_fenced(self, *, owner, now, lease_duration):
        from finance_receipts.jobs.fencing import JobFence, ClaimedJob
        valid_owner = _owner(owner)
        at = _utc(now, "now")
        until = at + _duration(lease_duration)
        token = str(uuid.uuid4())

        def action(session):
            eligible = and_(Job.status.in_(_CLAIMABLE), Job.next_run_at <= at,
                            or_(Job.lease_until.is_(None), Job.lease_until <= at))
            candidate = select(Job.id).where(eligible).order_by(Job.next_run_at, Job.id).limit(1).scalar_subquery()
            job = session.scalar(update(Job).where(Job.id == candidate, eligible).values(
                status="RUNNING", lease_owner=valid_owner, lease_until=until,
                lease_token=token).returning(Job))
            if job is None:
                return None
            return ClaimedJob(JobFence(job.id,valid_owner,token),job.idempotency_key,job.operation,job.attempt,until)

        return self._write(action, session=None)

    def renew_fenced(self, fence, *, now, lease_duration):
        from finance_receipts.jobs.fencing import require_job_fence
        at = _utc(now, "now")
        until = at + _duration(lease_duration)
        def action(session):
            job = require_job_fence(session, fence, at)
            job.lease_until = until
        self._write(action, session=None)

    def finish_fenced(self, fence, *, status, session, now=None, retry_at=None):
        """Closed runtime terminal transition, never an ORM callback escape hatch."""
        from finance_receipts.jobs.fencing import require_job_fence
        if status not in {"COMPLETED", "FAILED", "PAUSED_RECONCILE", "MANUAL", "RETRY"}:
            raise ValueError("runtime job disposition is not allowlisted")
        if (status == "RETRY") != (retry_at is not None):
            raise ValueError("only retry disposition may schedule work")
        job = require_job_fence(session, fence, now)
        job.status = status
        job.next_run_at = _utc(retry_at, "retry_at") if retry_at is not None else None
        job.lease_owner = None
        job.lease_until = None
        if status == "RETRY":
            job.attempt += 1

    def enqueue(
        self,
        *,
        receipt_id: str,
        operation: str,
        input_version: str,
        provider_profile: str,
        now: datetime | None = None,
        session: Session | None = None,
    ) -> Job:
        key = _idempotency_key(
            receipt_id, operation, input_version, provider_profile
        )
        scheduled_at = _utc(now or datetime.now(timezone.utc), "now")

        def action(current_session: Session) -> Job:
            winner = current_session.scalar(
                select(Job).where(Job.idempotency_key == key)
            )
            if winner is not None:
                return winner
            job = Job(
                id=str(uuid.uuid4()),
                idempotency_key=key,
                operation=operation,
                status="PENDING",
                attempt=0,
                next_run_at=scheduled_at,
                lease_owner=None,
                lease_until=None,
            )
            current_session.add(job)
            current_session.flush()
            return job

        return self._write(action, session=session)

    def claim(
        self,
        *,
        owner: str,
        now: datetime,
        lease_duration: timedelta,
        session: Session | None = None,
    ) -> Job | None:
        valid_owner = _owner(owner)
        claimed_at = _utc(now, "now")
        duration = _duration(lease_duration)
        lease_until = claimed_at + duration

        def action(current_session: Session) -> Job | None:
            eligible = and_(
                Job.lease_token.is_(None),
                Job.status.in_(_CLAIMABLE),
                Job.next_run_at.is_not(None),
                Job.next_run_at <= claimed_at,
                or_(Job.lease_until.is_(None), Job.lease_until <= claimed_at),
            )
            candidate = (
                select(Job.id)
                .where(eligible)
                .order_by(Job.next_run_at.asc(), Job.id.asc())
                .limit(1)
                .scalar_subquery()
            )
            statement = (
                update(Job)
                .where(Job.id == candidate, eligible)
                .values(
                    status="RUNNING",
                    lease_owner=valid_owner,
                    lease_until=lease_until,
                )
                .returning(Job)
            )
            return current_session.scalars(statement).one_or_none()

        return self._write(action, session=session)

    def renew(
        self,
        *,
        job_id: str,
        owner: str,
        now: datetime,
        lease_duration: timedelta,
        session: Session | None = None,
    ) -> bool:
        valid_job_id = _text(job_id, "job_id", 36)
        valid_owner = _owner(owner)
        renewed_at = _utc(now, "now")
        new_expiry = renewed_at + _duration(lease_duration)

        def action(current_session: Session) -> bool:
            statement = (
                update(Job)
                .where(
                    Job.id == valid_job_id,
                    Job.lease_token.is_(None),
                    Job.status == "RUNNING",
                    Job.lease_owner == valid_owner,
                    Job.lease_until.is_not(None),
                    Job.lease_until > renewed_at,
                )
                .values(lease_until=new_expiry)
                .returning(Job.id)
            )
            return current_session.scalar(statement) is not None

        return self._write(action, session=session)

    def complete(
        self,
        *,
        job_id: str,
        owner: str,
        now: datetime,
        result_factory: Callable[[JobLeaseView], ResultBatch],
    ) -> bool:
        """Apply reservation transitions and completion in one owned transaction.

        The factory must be deterministic and perform no external I/O or side
        effects. It receives immutable scalar lease data and must return a
        frozen ResultBatch, never the Session or a mutable ORM entity. Every
        result binds an existing active reservation; arbitrary new rows are not
        materialized by this boundary.
        """

        valid_job_id = _text(job_id, "job_id", 36)
        valid_owner = _owner(owner)
        completed_at = _utc(now, "now")
        if not callable(result_factory):
            raise TypeError("result_factory must be callable")

        def action(current_session: Session) -> bool:
            conditions = (
                Job.id == valid_job_id,
                Job.lease_token.is_(None),
                Job.status == "RUNNING",
                Job.lease_owner == valid_owner,
                Job.lease_until.is_not(None),
                Job.lease_until > completed_at,
            )
            current = current_session.scalar(select(Job).where(*conditions))
            if current is None:
                return False
            assert current.lease_owner is not None
            assert current.lease_until is not None
            view = JobLeaseView(
                id=current.id,
                idempotency_key=current.idempotency_key,
                operation=current.operation,
                status=current.status,
                attempt=current.attempt,
                lease_owner=current.lease_owner,
                lease_until=current.lease_until,
            )
            produced = result_factory(view)
            if type(produced) is not ResultBatch:
                raise TypeError("result_factory must return ResultBatch")
            for transition in produced.records:
                apply_reservation_transition(current_session, transition)
            statement = (
                update(Job)
                .where(*conditions)
                .values(
                    status="COMPLETED",
                    next_run_at=None,
                    lease_owner=None,
                    lease_until=None,
                )
                .returning(Job.id)
            )
            if current_session.scalar(statement) is None:
                raise RuntimeError("job lease changed while completing result")
            return True

        return self._write(action, session=None)

    def fail(
        self,
        *,
        job_id: str,
        owner: str,
        now: datetime,
        error_kind: str,
        jitter: Callable[[int], int],
        session: Session | None = None,
    ) -> bool:
        valid_job_id = _text(job_id, "job_id", 36)
        valid_owner = _owner(owner)
        failed_at = _utc(now, "now")
        if not isinstance(error_kind, str):
            raise TypeError("error_kind must be text")
        if not callable(jitter):
            raise TypeError("jitter must be callable")

        def action(current_session: Session) -> bool:
            conditions = (
                Job.id == valid_job_id,
                Job.lease_token.is_(None),
                Job.status == "RUNNING",
                Job.lease_owner == valid_owner,
                Job.lease_until.is_not(None),
                Job.lease_until > failed_at,
            )
            current = current_session.scalar(select(Job).where(*conditions))
            if current is None:
                return False
            delay = next_delay_seconds(current.attempt, error_kind, jitter)
            next_attempt = current.attempt + 1
            retry_at = (
                failed_at + timedelta(seconds=delay) if delay is not None else None
            )
            statement = (
                update(Job)
                .where(*conditions)
                .values(
                    status="RETRY" if delay is not None else "FAILED",
                    attempt=next_attempt,
                    next_run_at=retry_at,
                    lease_owner=None,
                    lease_until=None,
                )
                .returning(Job.id)
            )
            if current_session.scalar(statement) is None:
                raise RuntimeError("job lease changed while recording failure")
            return True

        return self._write(action, session=session)

    def _write(
        self,
        action: Callable[[Session], _Result],
        *,
        session: Session | None,
    ) -> _Result:
        if session is not None:
            require_serialized(session)
            return action(session)
        with Session(self.engine, expire_on_commit=False) as own_session:
            begin_immediate(own_session)
            result = action(own_session)
            own_session.commit()
            return result


def _idempotency_key(
    receipt_id: str,
    operation: str,
    input_version: str,
    provider_profile: str,
) -> str:
    segments = (
        _segment(receipt_id, "receipt_id"),
        _segment(operation, "operation", limit=64),
        _segment(input_version, "input_version"),
        _segment(provider_profile, "provider_profile"),
    )
    value = ":".join(segments)
    if len(value) > 260:
        raise ValueError("idempotency key must be at most 260 characters")
    return value


def _segment(value: object, field: str, *, limit: int = 260) -> str:
    text_value = _text(value, field, limit)
    if ":" in text_value:
        raise ValueError(f"{field} must not contain a colon")
    return text_value


def _owner(value: object) -> str:
    owner = _text(value, "owner", 128)
    if ":" in owner:
        raise ValueError("owner must not contain a colon")
    return owner


def _text(value: object, field: str, limit: int) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field} must be text")
    if not value or value != value.strip() or len(value) > limit:
        raise ValueError(f"{field} must be canonical non-empty text <= {limit}")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError(f"{field} must not contain control characters")
    return value


def _utc(value: object, field: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _duration(value: object) -> timedelta:
    if not isinstance(value, timedelta):
        raise TypeError("lease_duration must be a timedelta")
    if value <= timedelta(0):
        raise ValueError("lease_duration must be positive")
    return value
