from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Lock
import uuid

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from finance_receipts.jobs import queue as queue_module
from finance_receipts.jobs.queue import JobQueue
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import Job, ProviderUsage
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.providers.budget import (
    BudgetService,
    ReservationStateError,
    apply_reservation_transition,
)


NOW = datetime(2026, 8, 25, 8, 0, tzinfo=timezone.utc)


def _system(tmp_path: Path) -> tuple[JobQueue, BudgetService]:
    data_root = tmp_path / "data"
    upgrade_database(data_root)
    engine = create_engine_for_root(data_root)
    return JobQueue(engine), BudgetService(engine)


def _claimed_job(
    queue: JobQueue, *, receipt_id: str, owner: str
) -> Job:
    job = queue.enqueue(
        receipt_id=receipt_id,
        operation="OCR",
        input_version="v1",
        provider_profile="fake",
        now=NOW,
    )
    claimed = queue.claim(
        owner=owner,
        now=NOW,
        lease_duration=timedelta(minutes=5),
    )
    assert claimed is not None and claimed.id == job.id
    return job


def _transition(
    *,
    reservation_id: str,
    action: str,
    actual_fen: int,
    reason: str | None,
):
    transition_type = getattr(queue_module, "ReservationTransition", None)
    assert transition_type is not None, "controlled reservation transition DTO missing"
    return transition_type(
        reservation_id=reservation_id,
        action=action,
        actual_fen=actual_fen,
        reason=reason,
    )


def _batch(*records: object):
    return queue_module.ResultBatch(records)


def _legacy_insert(*, status: str, actual_fen: int):
    return queue_module.ResultInsert(
        kind="provider_usage",
        fields=(
            ("id", str(uuid.uuid4())),
            ("provider", "fake"),
            ("model", "fake-ocr"),
            ("reserved_fen", 0),
            ("actual_fen", actual_fen),
            ("status", status),
            ("correlation_id", str(uuid.uuid4())),
        ),
    )


def _stored_job(queue: JobQueue, job_id: str) -> Job:
    with Session(queue.engine) as session:
        stored = session.get(Job, job_id)
        assert stored is not None
        session.expunge(stored)
        return stored


def _stored_usage(queue: JobQueue, reservation_id: str) -> ProviderUsage:
    with Session(queue.engine) as session:
        stored = session.get(ProviderUsage, reservation_id)
        assert stored is not None
        session.expunge(stored)
        return stored


def _mutated_transition(reservation_id: str, case: str):
    action = "release" if case.startswith("release_") else "settle"
    transition = _transition(
        reservation_id=reservation_id,
        action=action,
        actual_fen=0 if action == "release" else 10,
        reason="provider timeout" if action == "release" else None,
    )
    mutations: dict[str, tuple[str, object]] = {
        "unknown_action": ("action", "not-allowed"),
        "settle_reason": ("reason", "forged release reason"),
        "release_nonzero_actual": ("actual_fen", 1),
        "release_bool_actual": ("actual_fen", True),
        "noncanonical_reservation_id": ("reservation_id", "NOT-CANONICAL"),
        "negative_actual": ("actual_fen", -1),
        "bool_actual": ("actual_fen", True),
    }
    if case == "missing_reservation_id":
        object.__delattr__(transition, "reservation_id")
    else:
        field, value = mutations[case]
        object.__setattr__(transition, field, value)
    return transition


@pytest.mark.parametrize(
    "case",
    [
        "unknown_action",
        "settle_reason",
        "release_nonzero_actual",
        "release_bool_actual",
        "noncanonical_reservation_id",
        "missing_reservation_id",
        "negative_actual",
        "bool_actual",
    ],
)
def test_post_construction_mutation_is_revalidated_before_transition_sql(
    tmp_path: Path, case: str
) -> None:
    queue, budget = _system(tmp_path)
    correlation_id = str(uuid.uuid4())
    reservation = budget.reserve(
        provider="fake",
        model="fake-ocr",
        max_estimated_fen=100,
        correlation_id=correlation_id,
    )
    job = _claimed_job(
        queue,
        receipt_id=f"mutated-{case}",
        owner="worker",
    )
    transition = _mutated_transition(reservation.reservation_id, case)

    with pytest.raises((AttributeError, TypeError, ValueError)):
        queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=lambda _: _batch(transition),
        )

    assert _stored_job(queue, job.id).status == "RUNNING"
    stored = _stored_usage(queue, reservation.reservation_id)
    assert (
        stored.provider,
        stored.model,
        stored.reserved_fen,
        stored.actual_fen,
        stored.status,
        stored.correlation_id,
    ) == ("fake", "fake-ocr", 100, 0, "active", correlation_id)
    assert budget.total_reserved_and_actual_fen() == 100

    transition_sql: list[str] = []

    def capture_sql(*args: object) -> None:
        transition_sql.append(str(args[2]))

    with Session(queue.engine) as session:
        begin_immediate(session)
        event.listen(queue.engine, "before_cursor_execute", capture_sql)
        try:
            with pytest.raises((AttributeError, TypeError, ValueError)):
                apply_reservation_transition(session, transition)
        finally:
            event.remove(queue.engine, "before_cursor_execute", capture_sql)
            session.rollback()
    assert transition_sql == []


def test_reviewer_public_api_cannot_bypass_budget_with_10001_actual_fen(
    tmp_path: Path,
) -> None:
    queue, budget = _system(tmp_path)
    job = _claimed_job(queue, receipt_id="critical-bypass", owner="worker")

    with pytest.raises((TypeError, ValueError, ReservationStateError)):
        queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=lambda _: _batch(
                _legacy_insert(status="settled", actual_fen=10_001)
            ),
        )

    assert _stored_job(queue, job.id).status == "RUNNING"
    assert budget.total_reserved_and_actual_fen() == 0
    with Session(queue.engine) as session:
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 0


@pytest.mark.parametrize("forged_status", ["active", "settled", "released", "rejected"])
def test_legacy_arbitrary_new_row_and_forged_status_are_rejected(
    tmp_path: Path, forged_status: str
) -> None:
    queue, _ = _system(tmp_path)
    job = _claimed_job(
        queue,
        receipt_id=f"forged-{forged_status}",
        owner="worker",
    )

    with pytest.raises((TypeError, ValueError)):
        queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=lambda _: _batch(
                _legacy_insert(status=forged_status, actual_fen=1)
            ),
        )

    assert _stored_job(queue, job.id).status == "RUNNING"
    with Session(queue.engine) as session:
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 0


def test_valid_queue_completion_settles_existing_reservation_and_preserves_identity(
    tmp_path: Path,
) -> None:
    queue, budget = _system(tmp_path)
    correlation_id = str(uuid.uuid4())
    reservation = budget.reserve(
        provider="fake",
        model="fake-ocr",
        max_estimated_fen=500,
        correlation_id=correlation_id,
    )
    job = _claimed_job(queue, receipt_id="valid-settle", owner="worker")

    assert queue.complete(
        job_id=job.id,
        owner="worker",
        now=NOW + timedelta(seconds=1),
        result_factory=lambda _: _batch(
            _transition(
                reservation_id=reservation.reservation_id,
                action="settle",
                actual_fen=321,
                reason=None,
            )
        ),
    )

    stored = _stored_usage(queue, reservation.reservation_id)
    assert stored.status == "settled"
    assert stored.provider == "fake"
    assert stored.model == "fake-ocr"
    assert stored.correlation_id == correlation_id
    assert stored.reserved_fen == 500
    assert stored.actual_fen == 321
    assert _stored_job(queue, job.id).status == "COMPLETED"
    assert budget.total_reserved_and_actual_fen() == 321


def test_valid_queue_completion_releases_existing_reservation(tmp_path: Path) -> None:
    queue, budget = _system(tmp_path)
    reservation = budget.reserve(max_estimated_fen=500)
    job = _claimed_job(queue, receipt_id="valid-release", owner="worker")

    assert queue.complete(
        job_id=job.id,
        owner="worker",
        now=NOW + timedelta(seconds=1),
        result_factory=lambda _: _batch(
            _transition(
                reservation_id=reservation.reservation_id,
                action="release",
                actual_fen=0,
                reason="provider timeout",
            )
        ),
    )

    stored = _stored_usage(queue, reservation.reservation_id)
    assert stored.status == "released"
    assert stored.actual_fen == 0
    assert budget.total_reserved_and_actual_fen() == 0


@pytest.mark.parametrize("case", ["missing", "over-reserved"])
def test_missing_or_over_reserved_transition_rolls_back_job_and_reservation(
    tmp_path: Path, case: str
) -> None:
    queue, budget = _system(tmp_path)
    reservation = budget.reserve(max_estimated_fen=100)
    target_id = str(uuid.uuid4()) if case == "missing" else reservation.reservation_id
    actual_fen = 1 if case == "missing" else 101
    job = _claimed_job(queue, receipt_id=case, owner="worker")

    with pytest.raises((ReservationStateError, ValueError)):
        queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=lambda _: _batch(
                _transition(
                    reservation_id=target_id,
                    action="settle",
                    actual_fen=actual_fen,
                    reason=None,
                )
            ),
        )

    assert _stored_job(queue, job.id).status == "RUNNING"
    stored = _stored_usage(queue, reservation.reservation_id)
    assert stored.status == "active"
    assert stored.actual_fen == 0
    assert budget.total_reserved_and_actual_fen() == 100


def test_factory_failure_leaves_job_running_and_reservation_active(tmp_path: Path) -> None:
    queue, budget = _system(tmp_path)
    reservation = budget.reserve(max_estimated_fen=100)
    job = _claimed_job(queue, receipt_id="factory-failure", owner="worker")

    def fail_factory(_: object):
        raise RuntimeError("factory failed")

    with pytest.raises(RuntimeError, match="factory failed"):
        queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=fail_factory,
        )

    assert _stored_job(queue, job.id).status == "RUNNING"
    assert _stored_usage(queue, reservation.reservation_id).status == "active"


def test_final_job_update_failure_rolls_back_reservation_transition(
    tmp_path: Path,
) -> None:
    queue, budget = _system(tmp_path)
    reservation = budget.reserve(max_estimated_fen=100)
    job = _claimed_job(queue, receipt_id="update-failure", owner="worker")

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

    event.listen(queue.engine, "before_cursor_execute", suppress_final_update, retval=True)
    try:
        with pytest.raises(RuntimeError, match="lease changed"):
            queue.complete(
                job_id=job.id,
                owner="worker",
                now=NOW + timedelta(seconds=1),
                result_factory=lambda _: _batch(
                    _transition(
                        reservation_id=reservation.reservation_id,
                        action="settle",
                        actual_fen=90,
                        reason=None,
                    )
                ),
            )
    finally:
        event.remove(queue.engine, "before_cursor_execute", suppress_final_update)

    assert _stored_job(queue, job.id).status == "RUNNING"
    assert _stored_usage(queue, reservation.reservation_id).status == "active"
    assert budget.total_reserved_and_actual_fen() == 100


def test_commit_failure_rolls_back_job_and_reservation_transition(tmp_path: Path) -> None:
    queue, budget = _system(tmp_path)
    reservation = budget.reserve(max_estimated_fen=100)
    job = _claimed_job(queue, receipt_id="commit-failure", owner="worker")

    def fail_commit(session: Session) -> None:
        del session
        raise RuntimeError("commit failed")

    event.listen(Session, "before_commit", fail_commit)
    try:
        with pytest.raises(RuntimeError, match="commit failed"):
            queue.complete(
                job_id=job.id,
                owner="worker",
                now=NOW + timedelta(seconds=1),
                result_factory=lambda _: _batch(
                    _transition(
                        reservation_id=reservation.reservation_id,
                        action="settle",
                        actual_fen=90,
                        reason=None,
                    )
                ),
            )
    finally:
        event.remove(Session, "before_commit", fail_commit)

    assert _stored_job(queue, job.id).status == "RUNNING"
    assert _stored_usage(queue, reservation.reservation_id).status == "active"
    assert budget.total_reserved_and_actual_fen() == 100


def test_two_concurrent_completions_competing_for_one_reservation_have_one_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue, budget = _system(tmp_path)
    reservation = budget.reserve(max_estimated_fen=500)
    first = _claimed_job(queue, receipt_id="concurrent-a", owner="worker-a")
    second = _claimed_job(queue, receipt_id="concurrent-b", owner="worker-b")
    barrier = Barrier(2)
    capture_lock = Lock()
    transition_session_ids: list[int] = []
    first_sql_by_connection: dict[int, str] = {}
    original_transition = queue_module.apply_reservation_transition

    def capture_transition(session: Session, transition: object):
        with capture_lock:
            transition_session_ids.append(id(session))
        return original_transition(session, transition)

    def capture_first_sql(*args: object) -> None:
        with capture_lock:
            first_sql_by_connection.setdefault(id(args[0]), str(args[2]).strip())

    monkeypatch.setattr(
        queue_module,
        "apply_reservation_transition",
        capture_transition,
    )

    def complete(job: Job, owner: str) -> tuple[bool, Exception | None]:
        transition = _transition(
            reservation_id=reservation.reservation_id,
            action="settle",
            actual_fen=300,
            reason=None,
        )
        barrier.wait(timeout=10)
        try:
            return (
                queue.complete(
                    job_id=job.id,
                    owner=owner,
                    now=NOW + timedelta(seconds=1),
                    result_factory=lambda _: _batch(transition),
                ),
                None,
            )
        except Exception as exc:  # the losing transition is the observed result
            return False, exc

    event.listen(queue.engine, "before_cursor_execute", capture_first_sql)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda args: complete(*args),
                    ((first, "worker-a"), (second, "worker-b")),
                )
            )
    finally:
        event.remove(queue.engine, "before_cursor_execute", capture_first_sql)

    assert sum(success for success, _ in results) == 1
    errors = [error for _, error in results if error is not None]
    assert len(errors) == 1 and isinstance(errors[0], ReservationStateError)
    statuses = {_stored_job(queue, item.id).status for item in (first, second)}
    assert statuses == {"COMPLETED", "RUNNING"}
    stored = _stored_usage(queue, reservation.reservation_id)
    assert stored.status == "settled"
    assert stored.actual_fen == 300
    assert budget.total_reserved_and_actual_fen() == 300
    assert len(set(transition_session_ids)) == 2
    assert len(first_sql_by_connection) == 2
    assert set(first_sql_by_connection.values()) == {"BEGIN IMMEDIATE"}


def test_restart_does_not_repeat_settlement(tmp_path: Path) -> None:
    queue, budget = _system(tmp_path)
    reservation = budget.reserve(max_estimated_fen=500)
    first = _claimed_job(queue, receipt_id="restart-a", owner="worker-a")
    transition = _transition(
        reservation_id=reservation.reservation_id,
        action="settle",
        actual_fen=250,
        reason=None,
    )
    assert queue.complete(
        job_id=first.id,
        owner="worker-a",
        now=NOW + timedelta(seconds=1),
        result_factory=lambda _: _batch(transition),
    )

    restarted_queue = JobQueue(queue.engine)
    restarted_budget = BudgetService(queue.engine)
    second = _claimed_job(
        restarted_queue,
        receipt_id="restart-b",
        owner="worker-b",
    )
    with pytest.raises(ReservationStateError, match="active"):
        restarted_queue.complete(
            job_id=second.id,
            owner="worker-b",
            now=NOW + timedelta(seconds=2),
            result_factory=lambda _: _batch(transition),
        )

    assert _stored_job(restarted_queue, second.id).status == "RUNNING"
    stored = _stored_usage(restarted_queue, reservation.reservation_id)
    assert stored.status == "settled"
    assert stored.actual_fen == 250
    assert restarted_budget.total_reserved_and_actual_fen() == 250


def test_multi_transition_failure_rolls_back_prior_transition(tmp_path: Path) -> None:
    queue, budget = _system(tmp_path)
    first = budget.reserve(max_estimated_fen=100)
    second = budget.reserve(max_estimated_fen=100)
    job = _claimed_job(queue, receipt_id="batch-rollback", owner="worker")

    with pytest.raises(ValueError, match="reserved maximum"):
        queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=lambda _: _batch(
                _transition(
                    reservation_id=first.reservation_id,
                    action="settle",
                    actual_fen=50,
                    reason=None,
                ),
                _transition(
                    reservation_id=second.reservation_id,
                    action="settle",
                    actual_fen=101,
                    reason=None,
                ),
            ),
        )

    assert _stored_job(queue, job.id).status == "RUNNING"
    assert _stored_usage(queue, first.reservation_id).status == "active"
    assert _stored_usage(queue, second.reservation_id).status == "active"
    assert budget.total_reserved_and_actual_fen() == 200


def test_reservation_transition_is_flushed_before_job_completion_update(
    tmp_path: Path,
) -> None:
    queue, budget = _system(tmp_path)
    reservation = budget.reserve(max_estimated_fen=100)
    job = _claimed_job(queue, receipt_id="result-first", owner="worker")
    statements: list[str] = []

    def capture(*args: object) -> None:
        statements.append(str(args[2]).strip().upper())

    event.listen(queue.engine, "before_cursor_execute", capture)
    try:
        assert queue.complete(
            job_id=job.id,
            owner="worker",
            now=NOW + timedelta(seconds=1),
            result_factory=lambda _: _batch(
                _transition(
                    reservation_id=reservation.reservation_id,
                    action="settle",
                    actual_fen=90,
                    reason=None,
                )
            ),
        )
    finally:
        event.remove(queue.engine, "before_cursor_execute", capture)

    usage_update = next(
        index
        for index, statement in enumerate(statements)
        if statement.startswith("UPDATE PROVIDER_USAGE")
    )
    job_update = next(
        index
        for index, statement in enumerate(statements)
        if statement.startswith("UPDATE JOBS SET STATUS")
    )
    assert usage_update < job_update
