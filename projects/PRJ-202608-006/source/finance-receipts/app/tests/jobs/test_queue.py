from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
import importlib
import inspect
import sqlite3
from threading import Barrier
import uuid

import pytest
from sqlalchemy import DDL, Integer, event, func, select, text
from sqlalchemy.orm import Session

from finance_receipts.jobs import queue as queue_module
from finance_receipts.jobs.queue import JobQueue
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import AuditEvent, Job, ProviderUsage
from finance_receipts.providers.budget import BudgetService, ReservationStateError


NOW = datetime(2026, 8, 22, 2, 0, tzinfo=timezone.utc)


def _queue(tmp_path) -> JobQueue:
    data_root = tmp_path / "data"
    upgrade_database(data_root)
    return JobQueue(create_engine_for_root(data_root))


def _enqueue(queue: JobQueue, **overrides: object) -> Job:
    values: dict[str, object] = {
        "receipt_id": "receipt-1",
        "operation": "OCR",
        "input_version": "v1",
        "provider_profile": "fake",
        "now": NOW,
    }
    values.update(overrides)
    return queue.enqueue(**values)


def test_enqueue_is_idempotent_and_returns_the_persisted_winner(tmp_path) -> None:
    queue = _queue(tmp_path)

    first = _enqueue(queue)
    second = _enqueue(queue)

    assert second.id == first.id
    assert first.idempotency_key == "receipt-1:OCR:v1:fake"
    with Session(queue.engine) as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 1


def test_enqueue_participates_in_caller_transaction(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        _enqueue(queue, session=session)
        session.rollback()

    with Session(queue.engine) as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("receipt_id", ""),
        ("operation", "two:parts"),
        ("input_version", "line\nbreak"),
        ("provider_profile", "\x00hidden"),
        ("provider_profile", " padded "),
        ("receipt_id", 123),
        ("receipt_id", "r" * 250),
        ("operation", "o" * 65),
    ],
)
def test_idempotency_key_segments_are_strictly_validated(
    tmp_path, field: str, value: object
) -> None:
    queue = _queue(tmp_path)

    with pytest.raises((TypeError, ValueError)):
        _enqueue(queue, **{field: value})

    with Session(queue.engine) as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 0


@pytest.mark.parametrize("status", ["PENDING", "RETRY", "RUNNING"])
def test_claim_takes_due_unleased_or_expired_supported_status(
    tmp_path, status: str
) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    with Session(queue.engine) as session:
        stored = session.get(Job, job.id)
        assert stored is not None
        stored.status = status
        stored.next_run_at = NOW
        stored.lease_owner = "old-worker" if status == "RUNNING" else None
        stored.lease_until = NOW if status == "RUNNING" else None
        session.commit()

    claimed = queue.claim(
        owner="worker-1", now=NOW, lease_duration=timedelta(minutes=5)
    )

    assert claimed is not None
    assert claimed.id == job.id
    assert claimed.status == "RUNNING"
    assert claimed.lease_owner == "worker-1"
    assert claimed.lease_until == NOW + timedelta(minutes=5)
    assert claimed.attempt == 0


def test_claim_skips_not_due_and_active_lease(tmp_path) -> None:
    queue = _queue(tmp_path)
    not_due = _enqueue(queue, receipt_id="not-due")
    active = _enqueue(queue, receipt_id="active")
    with Session(queue.engine) as session:
        first = session.get(Job, not_due.id)
        second = session.get(Job, active.id)
        assert first is not None and second is not None
        first.next_run_at = NOW + timedelta(seconds=1)
        second.status = "RUNNING"
        second.next_run_at = NOW
        second.lease_owner = "other"
        second.lease_until = NOW + timedelta(microseconds=1)
        session.commit()

    assert (
        queue.claim(owner="worker", now=NOW, lease_duration=timedelta(seconds=30))
        is None
    )


@pytest.mark.parametrize("status", ["PENDING", "RETRY", "RUNNING"])
def test_claim_never_treats_null_next_run_as_due(tmp_path, status: str) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    with Session(queue.engine) as session:
        stored = session.get(Job, job.id)
        assert stored is not None
        stored.status = status
        stored.next_run_at = None
        stored.lease_owner = None
        stored.lease_until = None
        session.commit()

    assert queue.claim(
        owner="worker", now=NOW, lease_duration=timedelta(minutes=1)
    ) is None


def test_two_concurrent_workers_cannot_claim_the_same_job(tmp_path) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    barrier = Barrier(2)

    def claim(index: int):
        barrier.wait(timeout=10)
        return queue.claim(
            owner=f"worker-{index}",
            now=NOW,
            lease_duration=timedelta(minutes=1),
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(claim, index) for index in range(2)]
        claimed = [future.result(timeout=10) for future in futures]

    winners = [item for item in claimed if item is not None]
    assert len(winners) == 1
    assert winners[0].id == job.id


def test_expiry_boundary_allows_takeover_and_stale_owner_cannot_mutate(tmp_path) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    first = queue.claim(
        owner="worker-a", now=NOW, lease_duration=timedelta(minutes=1)
    )
    assert first is not None
    takeover_at = NOW + timedelta(minutes=1)

    second = queue.claim(
        owner="worker-b", now=takeover_at, lease_duration=timedelta(minutes=1)
    )

    assert second is not None
    assert second.id == job.id
    assert second.lease_owner == "worker-b"
    assert second.attempt == 0
    assert not queue.renew(
        job_id=job.id,
        owner="worker-a",
        now=takeover_at,
        lease_duration=timedelta(minutes=1),
    )
    assert not queue.complete(
        job_id=job.id,
        owner="worker-a",
        now=takeover_at,
        result_factory=lambda *_: pytest.fail("stale factory ran"),
    )
    assert not queue.fail(
        job_id=job.id,
        owner="worker-a",
        now=takeover_at,
        error_kind="timeout",
        jitter=lambda _: 0,
    )


@pytest.mark.parametrize(
    ("owner", "duration"),
    [("", timedelta(seconds=1)), ("bad:owner", timedelta(seconds=1)), ("ok", timedelta(0))],
)
def test_claim_rejects_invalid_owner_or_lease_duration(
    tmp_path, owner: str, duration: timedelta
) -> None:
    queue = _queue(tmp_path)
    _enqueue(queue)
    with pytest.raises((TypeError, ValueError)):
        queue.claim(owner=owner, now=NOW, lease_duration=duration)


def test_renew_requires_current_owner_and_unexpired_lease(tmp_path) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    claimed = queue.claim(
        owner="worker", now=NOW, lease_duration=timedelta(seconds=30)
    )
    assert claimed is not None

    assert queue.renew(
        job_id=job.id,
        owner="worker",
        now=NOW + timedelta(seconds=10),
        lease_duration=timedelta(minutes=1),
    )
    assert not queue.renew(
        job_id=job.id,
        owner="worker",
        now=NOW + timedelta(seconds=70),
        lease_duration=timedelta(minutes=1),
    )


def _usage_orm(job_id: str) -> ProviderUsage:
    return ProviderUsage(
        id=str(uuid.uuid4()),
        provider="fake",
        model="fake-v1",
        reserved_fen=0,
        actual_fen=1,
        status=f"result:{job_id}",
        correlation_id=str(uuid.uuid4()),
    )


def _active_reservation(queue: JobQueue, *, max_estimated_fen: int = 10):
    return BudgetService(queue.engine).reserve(
        provider="fake",
        model="fake-v1",
        max_estimated_fen=max_estimated_fen,
        correlation_id=str(uuid.uuid4()),
    )


def _transition(
    reservation_id: str,
    *,
    action: str = "settle",
    actual_fen: int = 1,
    reason: str | None = None,
) -> object:
    transition_type = getattr(queue_module, "ReservationTransition", None)
    assert transition_type is not None
    return transition_type(
        reservation_id=reservation_id,
        action=action,
        actual_fen=actual_fen,
        reason=reason,
    )


def _usage_batch(reservation_id: str) -> object:
    return queue_module.ResultBatch([_transition(reservation_id)])


def test_complete_api_has_no_external_session_fast_path() -> None:
    assert "session" not in inspect.signature(JobQueue.complete).parameters


def test_result_batch_is_an_explicit_immutable_collection() -> None:
    batch_type = getattr(queue_module, "ResultBatch", None)
    assert batch_type is not None
    batch = batch_type([_transition(str(uuid.uuid4()))])
    assert isinstance(batch.records, tuple)
    with pytest.raises(FrozenInstanceError):
        batch.records = ()


@pytest.mark.parametrize(
    "bare_kind",
    ["none", "provider_usage", "job", "audit_event", "list", "tuple"],
)
def test_complete_rejects_every_non_batch_factory_result_and_rolls_back(
    tmp_path, bare_kind: str
) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    assert queue.claim(
        owner="worker", now=NOW, lease_duration=timedelta(minutes=1)
    )
    if bare_kind == "none":
        bare: object | None = None
    elif bare_kind == "provider_usage":
        bare = _usage_orm(job.id)
    elif bare_kind == "job":
        bare = Job(
            id=str(uuid.uuid4()),
            idempotency_key="other:OCR:v1:fake",
            operation="OCR",
            status="PENDING",
            attempt=0,
            next_run_at=NOW,
            lease_owner=None,
            lease_until=None,
        )
    elif bare_kind == "audit_event":
        bare = AuditEvent(
            id=str(uuid.uuid4()),
            occurred_at=NOW,
            actor_type="system",
            actor_id=None,
            action="forbidden.result",
            object_type="job",
            object_id=job.id,
            before_version=None,
            after_version=None,
            result="ok",
            correlation_id=str(uuid.uuid4()),
            prev_hash=None,
            event_hash="0" * 64,
        )
    elif bare_kind == "list":
        bare = [_transition(str(uuid.uuid4()))]
    else:
        bare = (_transition(str(uuid.uuid4())),)

    with pytest.raises(TypeError, match="ResultBatch"):
        queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=lambda _: bare,
        )

    with Session(queue.engine) as session:
        stored = session.get(Job, job.id)
        assert stored is not None and stored.status == "RUNNING"
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 0
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0
        assert session.scalar(select(func.count()).select_from(Job)) == 1


@pytest.mark.parametrize("mapped", ["provider_usage", "job", "audit_event"])
def test_result_batch_rejects_caller_owned_orm_instances(mapped: str) -> None:
    values = {
        "provider_usage": _usage_orm("job-1"),
        "job": Job(),
        "audit_event": AuditEvent(),
    }
    with pytest.raises(TypeError, match="ReservationTransition"):
        queue_module.ResultBatch([values[mapped]])


def test_reservation_transition_rejects_legacy_insert_and_mutable_reason() -> None:
    transition_type = getattr(queue_module, "ReservationTransition", None)
    assert transition_type is not None
    with pytest.raises(TypeError):
        transition_type(
            kind="provider_usage",
            fields={"id": str(uuid.uuid4())},
        )
    with pytest.raises(TypeError):
        transition_type(
            reservation_id=str(uuid.uuid4()),
            action="release",
            actual_fen=0,
            reason=["mutable"],
        )


@pytest.mark.parametrize(
    "values",
    [
        {"reservation_id": "not-a-uuid", "action": "settle", "actual_fen": 1, "reason": None},
        {"reservation_id": str(uuid.uuid4()), "action": "insert", "actual_fen": 1, "reason": None},
        {"reservation_id": str(uuid.uuid4()), "action": "settle", "actual_fen": True, "reason": None},
        {"reservation_id": str(uuid.uuid4()), "action": "settle", "actual_fen": -1, "reason": None},
        {"reservation_id": str(uuid.uuid4()), "action": "settle", "actual_fen": 1, "reason": "forbidden"},
        {"reservation_id": str(uuid.uuid4()), "action": "release", "actual_fen": 1, "reason": "timeout"},
        {"reservation_id": str(uuid.uuid4()), "action": "release", "actual_fen": 0, "reason": " padded "},
    ],
)
def test_reservation_transition_enforces_exact_state_machine(
    values: dict[str, object]
) -> None:
    transition_type = getattr(queue_module, "ReservationTransition", None)
    assert transition_type is not None
    with pytest.raises((TypeError, ValueError)):
        transition_type(**values)


def test_result_batch_copies_input_container_before_factory_can_mutate_it(
    tmp_path,
) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    assert queue.claim(
        owner="worker", now=NOW, lease_duration=timedelta(minutes=1)
    )
    reservation = _active_reservation(queue)
    transition = _transition(reservation.reservation_id)
    records = [transition]
    batch = queue_module.ResultBatch(records)
    records.clear()

    assert queue.complete(
        job_id=job.id,
        owner="worker",
        now=NOW + timedelta(seconds=1),
        result_factory=lambda _: batch,
    )

    with Session(queue.engine) as session:
        usage = session.get(ProviderUsage, reservation.reservation_id)
        assert usage is not None
        assert usage.provider == "fake"
        assert usage.model == "fake-v1"
        assert usage.status == "settled"
        assert usage.reserved_fen == 10
        assert usage.actual_fen == 1
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 1


def test_complete_factory_receives_only_an_immutable_lease_view(tmp_path) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    assert queue.claim(
        owner="worker", now=NOW, lease_duration=timedelta(minutes=1)
    )
    reservation = _active_reservation(queue)
    seen: list[object] = []

    def result_factory(view: object) -> object:
        seen.append(view)
        assert not isinstance(view, Session)
        assert not hasattr(view, "commit")
        assert not hasattr(view, "rollback")
        with pytest.raises(FrozenInstanceError):
            setattr(view, "attempt", 99)
        return _usage_batch(reservation.reservation_id)

    assert queue.complete(
        job_id=job.id,
        owner="worker",
        now=NOW + timedelta(seconds=1),
        result_factory=result_factory,
    )
    assert len(seen) == 1
    with Session(queue.engine) as session:
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 1


def test_complete_factory_exception_rolls_back_job_and_results(tmp_path) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    assert queue.claim(
        owner="worker", now=NOW, lease_duration=timedelta(minutes=1)
    )

    def fail_factory(view: object) -> object:
        del view
        raise RuntimeError("factory failed before persistence")

    with pytest.raises(RuntimeError, match="factory failed"):
        queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=fail_factory,
        )

    with Session(queue.engine) as session:
        stored = session.get(Job, job.id)
        assert stored is not None and stored.status == "RUNNING"
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 0


def test_complete_result_unique_failure_rolls_back_entire_transaction(tmp_path) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    assert queue.claim(
        owner="worker", now=NOW, lease_duration=timedelta(minutes=1)
    )
    reservation = _active_reservation(queue)

    def duplicate_results(view: object):
        del view
        batch_type = getattr(queue_module, "ResultBatch")
        first = _transition(reservation.reservation_id)
        second = _transition(reservation.reservation_id)
        return batch_type((first, second))

    with pytest.raises(ReservationStateError, match="active"):
        queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=duplicate_results,
        )

    with Session(queue.engine) as session:
        stored = session.get(Job, job.id)
        assert stored is not None and stored.status == "RUNNING"
        usage = session.get(ProviderUsage, reservation.reservation_id)
        assert usage is not None and usage.status == "active"
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 1


def test_complete_final_owner_update_failure_rolls_back_flushed_results(
    tmp_path,
) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    assert queue.claim(
        owner="worker", now=NOW, lease_duration=timedelta(minutes=1)
    )
    reservation = _active_reservation(queue)

    def suppress_final_update(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ):
        del connection, cursor, context, executemany
        if statement.lstrip().upper().startswith("UPDATE JOBS SET STATUS"):
            return "UPDATE jobs SET status=status WHERE 0 RETURNING id", ()
        return statement, parameters

    event.listen(
        queue.engine,
        "before_cursor_execute",
        suppress_final_update,
        retval=True,
    )
    try:
        with pytest.raises(RuntimeError, match="lease changed"):
            queue.complete(
                job_id=job.id,
                owner="worker",
                now=NOW + timedelta(seconds=1),
                result_factory=lambda view: _usage_batch(reservation.reservation_id),
            )
    finally:
        event.remove(queue.engine, "before_cursor_execute", suppress_final_update)

    with Session(queue.engine) as session:
        stored = session.get(Job, job.id)
        assert stored is not None and stored.status == "RUNNING"
        usage = session.get(ProviderUsage, reservation.reservation_id)
        assert usage is not None and usage.status == "active"
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 1


@pytest.mark.parametrize("method", ["commit", "rollback"])
def test_old_callback_cannot_commit_or_rollback_queue_transaction(
    tmp_path, method: str
) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    assert queue.claim(
        owner="worker", now=NOW, lease_duration=timedelta(minutes=1)
    )
    reservation = _active_reservation(queue)

    def attempted_transaction_control(view: object, *_: object) -> object:
        getattr(view, method)()
        return _usage_batch(reservation.reservation_id)

    with pytest.raises(AttributeError):
        queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=attempted_transaction_control,
        )

    with Session(queue.engine) as session:
        stored = session.get(Job, job.id)
        assert stored is not None and stored.status == "RUNNING"
        usage = session.get(ProviderUsage, reservation.reservation_id)
        assert usage is not None and usage.status == "active"
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 1


def test_complete_writes_result_before_job_and_rolls_both_back_on_callback_error(
    tmp_path,
) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    claimed = queue.claim(
        owner="worker", now=NOW, lease_duration=timedelta(minutes=1)
    )
    assert claimed is not None

    def crash_before_result(current: object) -> object:
        assert getattr(current, "status") == "RUNNING"
        raise RuntimeError("simulated process crash")

    with pytest.raises(RuntimeError, match="simulated process crash"):
        queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=crash_before_result,
        )

    with Session(queue.engine) as session:
        stored = session.get(Job, job.id)
        assert stored is not None
        assert stored.status == "RUNNING"
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 0


def test_restart_takeover_completes_once_without_duplicate_result(tmp_path) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    assert queue.claim(
        owner="worker-a", now=NOW, lease_duration=timedelta(seconds=5)
    )
    assert queue.claim(
        owner="worker-b",
        now=NOW + timedelta(seconds=4),
        lease_duration=timedelta(seconds=5),
    ) is None
    takeover = queue.claim(
        owner="worker-b",
        now=NOW + timedelta(seconds=5),
        lease_duration=timedelta(minutes=1),
    )
    assert takeover is not None
    reservation = _active_reservation(queue)
    factory_calls = 0

    def make_result(current: object) -> object:
        nonlocal factory_calls
        factory_calls += 1
        assert getattr(current, "status") == "RUNNING"
        return _usage_batch(reservation.reservation_id)

    assert queue.complete(
        job_id=job.id,
        owner="worker-b",
        now=NOW + timedelta(seconds=6),
        result_factory=make_result,
    )
    assert not queue.complete(
        job_id=job.id,
        owner="worker-b",
        now=NOW + timedelta(seconds=7),
        result_factory=make_result,
    )

    with Session(queue.engine) as session:
        stored = session.get(Job, job.id)
        assert stored is not None
        assert stored.status == "COMPLETED"
        assert stored.lease_owner is None
        assert stored.lease_until is None
        assert stored.attempt == 0
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 1
    assert factory_calls == 1


def test_unmarked_fresh_or_deferred_queue_session_is_rejected(tmp_path) -> None:
    queue = _queue(tmp_path)
    with Session(queue.engine) as fresh:
        with pytest.raises(RuntimeError, match="serialized"):
            _enqueue(queue, receipt_id="fresh", session=fresh)
        fresh.rollback()
    with Session(queue.engine) as deferred:
        deferred.execute(text("SELECT 1"))
        with pytest.raises(RuntimeError, match="serialized"):
            _enqueue(queue, receipt_id="deferred", session=deferred)
        deferred.rollback()
    with Session(queue.engine) as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 0


def test_pending_caller_session_is_rejected_without_emitting_sql(tmp_path) -> None:
    queue = _queue(tmp_path)
    statements: list[str] = []

    def record_sql(*args: object) -> None:
        statements.append(str(args[2]))

    with Session(queue.engine) as session:
        session.add(
            Job(
                id=str(uuid.uuid4()),
                idempotency_key="pending:OCR:v1:fake",
                operation="OCR",
                status="PENDING",
                attempt=0,
                next_run_at=NOW,
                lease_owner=None,
                lease_until=None,
            )
        )
        event.listen(queue.engine, "before_cursor_execute", record_sql)
        try:
            with pytest.raises(RuntimeError, match="serialized"):
                _enqueue(queue, receipt_id="new", session=session)
        finally:
            event.remove(queue.engine, "before_cursor_execute", record_sql)
            session.rollback()
    assert statements == []


def test_begin_immediate_rejects_pending_session_without_emitting_sql(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    statements: list[str] = []

    def record_sql(*args: object) -> None:
        statements.append(str(args[2]))

    with Session(queue.engine) as session:
        session.add(
            Job(
                id=str(uuid.uuid4()),
                idempotency_key="pending-uow:OCR:v1:fake",
                operation="OCR",
                status="PENDING",
                attempt=0,
                next_run_at=NOW,
                lease_owner=None,
                lease_until=None,
            )
        )
        event.listen(queue.engine, "before_cursor_execute", record_sql)
        try:
            with pytest.raises(RuntimeError, match="serialized"):
                uow.begin_immediate(session)
        finally:
            event.remove(queue.engine, "before_cursor_execute", record_sql)
            session.rollback()
    assert statements == []


def test_begin_immediate_rejects_session_used_before_a_rollback(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        session.execute(text("SELECT 1"))
        session.rollback()

        with pytest.raises(RuntimeError, match="serialized"):
            uow.begin_immediate(session)


def test_begin_immediate_rejects_core_connection_use_after_rollback_without_sql(
    tmp_path,
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    statements: list[str] = []
    with Session(queue.engine) as session:
        session.connection().exec_driver_sql("SELECT 1")
        session.rollback()

        def record_sql(*args: object) -> None:
            statements.append(str(args[2]))

        event.listen(queue.engine, "before_cursor_execute", record_sql)
        try:
            with pytest.raises(RuntimeError, match="fresh unused"):
                uow.begin_immediate(session)
        finally:
            event.remove(queue.engine, "before_cursor_execute", record_sql)
    assert statements == []


def test_begin_immediate_rejects_flushed_session_after_rollback(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        session.add(
            Job(
                id=str(uuid.uuid4()),
                idempotency_key="flushed:OCR:v1:fake",
                operation="OCR",
                status="PENDING",
                attempt=0,
                next_run_at=NOW,
                lease_owner=None,
                lease_until=None,
            )
        )
        session.flush()
        session.rollback()

        with pytest.raises(RuntimeError, match="fresh unused"):
            uow.begin_immediate(session)


def test_begin_immediate_rejects_add_only_session_after_rollback(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        session.add(
            Job(
                id=str(uuid.uuid4()),
                idempotency_key="added:OCR:v1:fake",
                operation="OCR",
                status="PENDING",
                attempt=0,
                next_run_at=NOW,
                lease_owner=None,
                lease_until=None,
            )
        )
        session.rollback()

        with pytest.raises(RuntimeError, match="fresh unused"):
            uow.begin_immediate(session)


def test_begin_immediate_rejects_explicit_begin_after_rollback(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        with session.begin():
            pass
        with pytest.raises(RuntimeError, match="fresh unused"):
            uow.begin_immediate(session)


def test_helper_begin_is_the_only_transaction_create_exemption(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        uow.require_serialized(session)
        session.rollback()


def test_failed_helper_begin_permanently_invalidates_session(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)

    def fail_begin(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        del connection, cursor, parameters, context, executemany
        if statement.strip().upper() == "BEGIN IMMEDIATE":
            raise RuntimeError("injected begin failure")

    with Session(queue.engine) as session:
        event.listen(queue.engine, "before_cursor_execute", fail_begin)
        try:
            with pytest.raises(RuntimeError, match="injected begin failure"):
                uow.begin_immediate(session)
        finally:
            event.remove(queue.engine, "before_cursor_execute", fail_begin)
        if session.in_transaction():
            session.rollback()
        with pytest.raises(RuntimeError, match="fresh unused"):
            uow.begin_immediate(session)


def test_nested_savepoint_active_invalidates_serialized_uow_before_business_sql(
    tmp_path,
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    statements: list[str] = []
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        nested = session.begin_nested()

        def record_sql(*args: object) -> None:
            statements.append(str(args[2]))

        event.listen(queue.engine, "before_cursor_execute", record_sql)
        try:
            with pytest.raises(RuntimeError, match="serialized"):
                _enqueue(queue, receipt_id="nested-active", session=session)
        finally:
            event.remove(queue.engine, "before_cursor_execute", record_sql)
            nested.rollback()
            session.rollback()
    assert statements == []


def test_ended_nested_savepoint_never_restores_serialized_qualification(
    tmp_path,
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        nested = session.begin_nested()
        nested.rollback()
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


def test_restoring_captured_info_marker_cannot_hide_nested_history(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        captured_info = dict(session.info)
        nested = session.begin_nested()
        nested.rollback()
        session.info.clear()
        session.info.update(captured_info)

        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


def test_core_savepoint_active_rejects_queue_before_business_sql(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    statements: list[str] = []
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()
        nested = connection.begin_nested()

        def record_sql(*args: object) -> None:
            statements.append(str(args[2]))

        event.listen(queue.engine, "before_cursor_execute", record_sql)
        try:
            with pytest.raises(RuntimeError, match="serialized"):
                _enqueue(queue, receipt_id="core-savepoint-active", session=session)
        finally:
            event.remove(queue.engine, "before_cursor_execute", record_sql)
            if nested.is_active:
                nested.rollback()
            session.rollback()
    assert statements == []


@pytest.mark.parametrize("ending", ["rollback", "commit"])
def test_core_savepoint_end_never_restores_serialized_qualification(
    tmp_path, ending: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        nested = session.connection().begin_nested()
        getattr(nested, ending)()

        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


@pytest.mark.parametrize("ending", ["commit", "rollback"])
def test_core_root_end_invalidates_session_marker(tmp_path, ending: str) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()
        getattr(connection, ending)()

        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)


def test_failed_core_savepoint_still_permanently_invalidates_uow(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)

    def fail_savepoint(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        del connection, cursor, parameters, context, executemany
        if statement.lstrip().upper().startswith("SAVEPOINT"):
            raise RuntimeError("injected core savepoint failure")

    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()
        event.listen(queue.engine, "before_cursor_execute", fail_savepoint)
        try:
            with pytest.raises(RuntimeError, match="injected core savepoint failure"):
                connection.begin_nested()
        finally:
            event.remove(queue.engine, "before_cursor_execute", fail_savepoint)

        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


def test_core_tracking_isolated_per_session_and_harmless_connection_access_is_valid(
    tmp_path,
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as invalidated:
        uow.begin_immediate(invalidated)
        invalidated.connection().begin_nested().rollback()
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(invalidated)
        invalidated.rollback()

    with Session(queue.engine) as fresh:
        uow.begin_immediate(fresh)
        fresh.connection()
        uow.require_serialized(fresh)
        job = _enqueue(queue, receipt_id="fresh-after-core", session=fresh)
        job_id = job.id
        fresh.commit()

    with Session(queue.engine) as verification:
        assert verification.get(Job, job_id) is not None


@pytest.mark.parametrize(
    "statement",
    [
        "SAVEPOINT blocked",
        ";SAVEPOINT blocked",
        ";;/* separator comment */ COMMIT",
        "; -- between empty statements\n ; SAVEPOINT blocked",
        "SELECT '; not control'; /* next statement */ SAVEPOINT blocked",
        "  -- leading line comment\nSaVePoInT blocked",
        "\t/* leading block comment */\nSAVEPOINT blocked",
        "/* first */ -- second\r\n  cOmMiT",
        " -- first\n /* second */ RoLlBaCk",
    ],
)
def test_exec_driver_sql_transaction_control_variants_latch_before_driver(
    tmp_path, statement: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()

        with pytest.raises(RuntimeError, match="transaction-control"):
            connection.exec_driver_sql(statement)
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


def test_session_execute_textual_savepoint_latches_before_driver(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)

        with pytest.raises(RuntimeError, match="transaction-control"):
            session.execute(text("/* session path */ SAVEPOINT blocked"))
        raw = session.connection().connection.driver_connection
        with pytest.raises(sqlite3.OperationalError, match="no such savepoint"):
            raw.execute("RELEASE blocked")
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


def test_semicolon_prefixed_root_end_cannot_rebuild_a_qualified_root(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()

        for statement in ("; COMMIT", "; BEGIN IMMEDIATE"):
            with pytest.raises(RuntimeError, match="transaction-control"):
                connection.exec_driver_sql(statement)
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


@pytest.mark.parametrize(
    ("api", "savepoint_name"),
    [
        ("connection_driver", "bom_driver"),
        ("session_text", "bom_session_text"),
        ("connection_ddl", "bom_connection_ddl"),
    ],
)
def test_bom_prefixed_savepoint_is_rejected_before_driver(
    tmp_path, api: str, savepoint_name: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()
        statement = f"\ufeffSAVEPOINT {savepoint_name}"

        with pytest.raises(RuntimeError, match="transaction-control"):
            if api == "connection_driver":
                connection.exec_driver_sql(statement)
            elif api == "session_text":
                session.execute(text(statement))
            else:
                connection.execute(DDL(statement))
        raw = connection.connection.driver_connection
        with pytest.raises(sqlite3.OperationalError, match="no such savepoint"):
            raw.execute(f"RELEASE {savepoint_name}")
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


@pytest.mark.parametrize(
    "statement",
    [
        "\ufeffROLLBACK TO bom_control_probe",
        "\ufeffRELEASE bom_control_probe",
        "\ufeffCOMMIT",
    ],
)
def test_bom_prefixed_transaction_end_attempt_never_reaches_driver(
    tmp_path, statement: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()
        raw = connection.connection.driver_connection
        raw.execute("CREATE TEMP TABLE bom_control_probe(value INTEGER)")
        raw.execute("SAVEPOINT bom_control_probe")
        raw.execute("INSERT INTO bom_control_probe VALUES (1)")

        with pytest.raises(RuntimeError, match="transaction-control"):
            connection.exec_driver_sql(statement)
        assert raw.in_transaction
        assert raw.execute(
            "SELECT count(*) FROM bom_control_probe"
        ).fetchone()[0] == 1
        raw.execute("ROLLBACK TO bom_control_probe")
        raw.execute("RELEASE bom_control_probe")
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


@pytest.mark.parametrize(
    "statement",
    [
        " \t-- leading comment\n;\ufeffSAVEPOINT bom_after_empty",
        "/* leading */;;\ufeff\ufeffSAVEPOINT bom_repeated",
    ],
)
def test_bom_after_supported_leading_separators_is_rejected(
    tmp_path, statement: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)

        with pytest.raises(RuntimeError, match="transaction-control"):
            session.connection().exec_driver_sql(statement)
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


def test_bom_commit_cannot_persist_prior_job_insert(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        job = _enqueue(queue, receipt_id="bom-atomicity", session=session)
        job_id = job.id

        with pytest.raises(RuntimeError, match="transaction-control"):
            session.connection().exec_driver_sql("\ufeffCOMMIT")
        assert session.connection().connection.driver_connection.in_transaction
        session.rollback()

    with Session(queue.engine) as verification:
        assert verification.get(Job, job_id) is None


@pytest.mark.parametrize(
    ("api", "statement"),
    [
        ("connection_ddl", "SAVEPOINT compiled_connection"),
        ("connection_textual_select", "SAVEPOINT compiled_connection_select"),
        ("session_ddl", "COMMIT"),
        ("session_textual_select", "SAVEPOINT compiled_session_select"),
    ],
)
def test_public_compiled_transaction_control_is_rejected_before_driver(
    tmp_path, api: str, statement: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()

        with pytest.raises(RuntimeError, match="transaction-control"):
            if api == "connection_ddl":
                connection.execute(DDL(statement))
            elif api == "connection_textual_select":
                connection.execute(text(statement).columns(marker=Integer))
            elif api == "session_ddl":
                session.execute(DDL(statement))
            else:
                session.execute(text(statement).columns(marker=Integer))
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


def test_failed_compiled_transaction_attempt_permanently_invalidates(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)

        with pytest.raises(RuntimeError, match="transaction-control"):
            session.execute(DDL("RELEASE missing_savepoint"))
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


def test_compiled_transaction_attempt_invalidates_before_queue_business_sql(
    tmp_path,
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    statements: list[str] = []
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        with pytest.raises(RuntimeError, match="transaction-control"):
            session.connection().execute(DDL("\ufeffSAVEPOINT queue_compiled"))

        def record_sql(*args: object) -> None:
            statements.append(str(args[2]))

        event.listen(queue.engine, "before_cursor_execute", record_sql)
        try:
            with pytest.raises(RuntimeError, match="serialized"):
                _enqueue(queue, receipt_id="after-compiled-control", session=session)
        finally:
            event.remove(queue.engine, "before_cursor_execute", record_sql)
            session.rollback()
    assert statements == []


def test_public_compiled_ordinary_sql_is_not_misclassified(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()
        connection.execute(DDL("CREATE TEMP TABLE compiled_probe(value INTEGER)"))
        connection.execute(
            DDL(
                "CREATE TEMP TRIGGER compiled_probe_trigger "
                "AFTER INSERT ON compiled_probe BEGIN "
                "UPDATE compiled_probe SET value = value WHERE rowid = NEW.rowid; "
                "END"
            )
        )
        session.execute(
            text("INSERT INTO compiled_probe VALUES (:value)"), {"value": 7}
        )
        selected = connection.execute(
            text("SELECT value FROM compiled_probe").columns(value=Integer)
        ).scalar_one()
        assert selected == 7
        assert (
            session.execute(text("SELECT '\ufeffSAVEPOINT literal'")).scalar_one()
            == "\ufeffSAVEPOINT literal"
        )
        assert session.execute(
            text("SELECT :message"), {"message": "\ufeffCOMMIT parameter"}
        ).scalar_one() == "\ufeffCOMMIT parameter"
        assert connection.exec_driver_sql(
            "SELECT 1 AS prefix\ufeffsuffix"
        ).scalar_one() == 1
        assert connection.exec_driver_sql(
            'SELECT 1 AS "\ufeffSAVEPOINT identifier"'
        ).scalar_one() == 1
        uow.require_serialized(session)
        job = _enqueue(queue, receipt_id="ordinary-compiled-sql", session=session)
        job_id = job.id
        session.commit()

    with Session(queue.engine) as verification:
        assert verification.get(Job, job_id) is not None


@pytest.mark.parametrize(
    ("api", "prefix"),
    [
        ("connection_driver", "\ufeff"),
        ("connection_ddl", "\ufeff"),
        ("session_ddl", "\ufeff"),
        ("connection_driver", " \t\ufeff"),
        ("connection_ddl", "-- leading\n\ufeff"),
        ("session_ddl", "/* leading */\ufeff"),
        ("connection_driver", ";\ufeff"),
        ("connection_ddl", " \t-- leading\n;\ufeff"),
        ("session_ddl", "/* leading */;;\ufeff\ufeff"),
    ],
)
def test_supported_bom_prefixed_temp_trigger_executes_without_sql_rewrite(
    tmp_path, api: str, prefix: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    trigger_sql = prefix + (
        'CREATE TEMP TRIGGER "bom\ufeff;trigger" '
        "AFTER INSERT ON bom_trigger_source BEGIN "
        'INSERT INTO bom_trigger_target("payload\ufeff;field") '
        "VALUES ('body\ufeff;value'); END"
    )
    observed: list[str] = []
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()
        connection.execute(DDL("CREATE TEMP TABLE bom_trigger_source(value INTEGER)"))
        connection.execute(
            DDL('CREATE TEMP TABLE bom_trigger_target("payload\ufeff;field" TEXT)')
        )

        def record_sql(*args: object) -> None:
            observed.append(str(args[2]))

        event.listen(queue.engine, "before_cursor_execute", record_sql)
        try:
            if api == "connection_driver":
                connection.exec_driver_sql(trigger_sql)
            elif api == "connection_ddl":
                connection.execute(DDL(trigger_sql))
            else:
                session.execute(DDL(trigger_sql))
            session.execute(text("INSERT INTO bom_trigger_source VALUES (1)"))
            fired = session.execute(
                text('SELECT "payload\ufeff;field" FROM bom_trigger_target')
            ).scalar_one()
        finally:
            event.remove(queue.engine, "before_cursor_execute", record_sql)

        assert observed[0] == trigger_sql
        assert fired == "body\ufeff;value"
        uow.require_serialized(session)
        session.rollback()


@pytest.mark.parametrize("ending", ["close", "invalidate"])
def test_ended_connection_wrapper_is_rejected_before_queue_business_sql(
    tmp_path, ending: str
) -> None:
    queue = _queue(tmp_path)
    uow = importlib.import_module("finance_receipts.persistence.uow")
    statements: list[str] = []
    session = Session(queue.engine)
    try:
        uow.begin_immediate(session)
        getattr(session.connection(), ending)()

        def record_sql(*args: object) -> None:
            statements.append(str(args[2]))

        event.listen(queue.engine, "before_cursor_execute", record_sql)
        try:
            with pytest.raises(RuntimeError, match="serialized"):
                _enqueue(queue, receipt_id=f"after-wrapper-{ending}", session=session)
        finally:
            event.remove(queue.engine, "before_cursor_execute", record_sql)
    finally:
        session.close()
    assert statements == []


@pytest.mark.parametrize(
    "statement",
    [
        "RELEASE raw_probe",
        "ROLLBACK TO raw_probe",
        "; RELEASE raw_probe",
        ";; ROLLBACK TO raw_probe",
    ],
)
def test_textual_savepoint_end_attempt_is_latched_even_when_it_would_succeed(
    tmp_path, statement: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()
        raw = connection.connection.driver_connection
        raw.execute("CREATE TEMP TABLE rollback_probe(value INTEGER)")
        raw.execute("SAVEPOINT raw_probe")
        raw.execute("INSERT INTO rollback_probe VALUES (1)")

        with pytest.raises(RuntimeError, match="transaction-control"):
            connection.exec_driver_sql(statement)
        assert raw.execute("SELECT count(*) FROM rollback_probe").fetchone()[0] == 1
        raw.execute("ROLLBACK TO raw_probe")
        raw.execute("RELEASE raw_probe")
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


@pytest.mark.parametrize("statement", ["RELEASE missing", "ROLLBACK TO missing"])
def test_failed_textual_savepoint_end_attempt_still_permanently_invalidates(
    tmp_path, statement: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)

        with pytest.raises(RuntimeError, match="transaction-control"):
            session.execute(text(statement))
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)
        session.rollback()


@pytest.mark.parametrize("statement", [" COMMIT", "--x\nROLLBACK"])
def test_textual_root_end_attempt_invalidates_before_queue_business_sql(
    tmp_path, statement: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    statements: list[str] = []
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        with pytest.raises(RuntimeError, match="transaction-control"):
            session.connection().exec_driver_sql(statement)

        def record_sql(*args: object) -> None:
            statements.append(str(args[2]))

        event.listen(queue.engine, "before_cursor_execute", record_sql)
        try:
            with pytest.raises(RuntimeError, match="serialized"):
                _enqueue(queue, receipt_id="after-textual-root", session=session)
        finally:
            event.remove(queue.engine, "before_cursor_execute", record_sql)
            session.rollback()
    assert statements == []


def test_parameterized_business_sql_and_control_words_in_literals_are_allowed(
    tmp_path,
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        connection = session.connection()
        assert connection.exec_driver_sql(
            "SELECT ?", ("SAVEPOINT COMMIT ROLLBACK",)
        ).scalar_one() == "SAVEPOINT COMMIT ROLLBACK"
        assert session.execute(
            text("SELECT :message"), {"message": "RELEASE ROLLBACK TO"}
        ).scalar_one() == "RELEASE ROLLBACK TO"
        session.execute(
            text("UPDATE jobs SET operation = operation WHERE :word = :word"),
            {"word": "COMMIT"},
        )
        session.execute(text("SELECT 'text; SAVEPOINT literal', 'COMMIT literal'"))
        uow.require_serialized(session)
        job = _enqueue(queue, receipt_id="ordinary-sql", session=session)
        job_id = job.id
        session.commit()

    with Session(queue.engine) as verification:
        assert verification.get(Job, job_id) is not None


@pytest.mark.parametrize("ending", ["commit", "rollback"])
def test_raw_sqlite_root_end_is_detected_from_actual_driver_state(
    tmp_path, ending: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as session:
        uow.begin_immediate(session)
        raw = session.connection().connection.driver_connection
        assert raw.in_transaction
        getattr(raw, ending)()
        assert not raw.in_transaction

        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)


def test_textual_latch_does_not_leak_through_connection_pool_to_fresh_session(
    tmp_path,
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as first:
        uow.begin_immediate(first)
        with pytest.raises(RuntimeError, match="transaction-control"):
            first.execute(text("SAVEPOINT blocked"))
        first.rollback()

    with Session(queue.engine) as fresh:
        uow.begin_immediate(fresh)
        uow.require_serialized(fresh)
        job = _enqueue(queue, receipt_id="fresh-after-textual", session=fresh)
        job_id = job.id
        fresh.commit()

    with Session(queue.engine) as verification:
        assert verification.get(Job, job_id) is not None


def test_bom_latch_does_not_leak_through_connection_pool_to_fresh_session(
    tmp_path,
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    with Session(queue.engine) as first:
        uow.begin_immediate(first)
        with pytest.raises(RuntimeError, match="transaction-control"):
            first.execute(text("\ufeffSAVEPOINT bom_blocked"))
        first.rollback()

    with Session(queue.engine) as fresh:
        uow.begin_immediate(fresh)
        uow.require_serialized(fresh)
        job = _enqueue(queue, receipt_id="fresh-after-bom", session=fresh)
        job_id = job.id
        fresh.commit()

    with Session(queue.engine) as verification:
        assert verification.get(Job, job_id) is not None


def test_barriered_concurrent_enqueue_returns_one_persisted_winner(tmp_path) -> None:
    queue = _queue(tmp_path)
    barrier = Barrier(2)

    def enqueue(_: int) -> str:
        barrier.wait(timeout=10)
        return _enqueue(queue).id

    with ThreadPoolExecutor(max_workers=2) as executor:
        ids = list(executor.map(enqueue, range(2)))

    assert ids[0] == ids[1]
    with Session(queue.engine) as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 1


def test_barriered_marked_caller_enqueue_converges_without_unique_leak(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    queue = _queue(tmp_path)
    barrier = Barrier(2)

    def enqueue(_: int) -> str:
        with Session(queue.engine) as session:
            barrier.wait(timeout=10)
            uow.begin_immediate(session)
            job = _enqueue(queue, session=session)
            session.commit()
            return job.id

    with ThreadPoolExecutor(max_workers=2) as executor:
        ids = list(executor.map(enqueue, range(2)))

    assert ids[0] == ids[1]
    with Session(queue.engine) as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 1


def test_retry_schedule_counts_each_failed_attempt_once_then_terminates(tmp_path) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    current_time = NOW
    expected_delays = [120, 600, 1800]

    for expected_attempt, delay in enumerate(expected_delays, start=1):
        claimed = queue.claim(
            owner="worker",
            now=current_time,
            lease_duration=timedelta(minutes=1),
        )
        assert claimed is not None
        assert queue.fail(
            job_id=job.id,
            owner="worker",
            now=current_time,
            error_kind="timeout",
            jitter=lambda _: 0,
        )
        with Session(queue.engine) as session:
            stored = session.get(Job, job.id)
            assert stored is not None
            assert stored.status == "RETRY"
            assert stored.attempt == expected_attempt
            assert stored.next_run_at == current_time + timedelta(seconds=delay)
            assert stored.lease_owner is None
            assert stored.lease_until is None
        current_time += timedelta(seconds=delay)

    claimed = queue.claim(
        owner="worker",
        now=current_time,
        lease_duration=timedelta(minutes=1),
    )
    assert claimed is not None
    assert queue.fail(
        job_id=job.id,
        owner="worker",
        now=current_time,
        error_kind="timeout",
        jitter=lambda _: 0,
    )
    with Session(queue.engine) as session:
        stored = session.get(Job, job.id)
        assert stored is not None
        assert stored.status == "FAILED"
        assert stored.attempt == 4
        assert stored.next_run_at is None
        assert stored.lease_owner is None
        assert stored.lease_until is None


def test_terminal_failure_is_owner_bound_and_does_not_store_error_body(tmp_path) -> None:
    queue = _queue(tmp_path)
    job = _enqueue(queue)
    assert queue.claim(
        owner="worker", now=NOW, lease_duration=timedelta(minutes=1)
    )

    assert queue.fail(
        job_id=job.id,
        owner="worker",
        now=NOW,
        error_kind="bad_schema",
        jitter=lambda _: 0,
    )

    with Session(queue.engine) as session:
        stored = session.get(Job, job.id)
        assert stored is not None
        assert stored.status == "FAILED"
        assert stored.attempt == 1
        assert stored.next_run_at is None
    with queue.engine.connect() as connection:
        columns = {row[1] for row in connection.execute(text("PRAGMA table_info(jobs)"))}
    assert not columns.intersection({"error", "error_kind", "error_body", "raw_text"})
