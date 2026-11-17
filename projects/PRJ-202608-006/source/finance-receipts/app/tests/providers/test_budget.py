from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from decimal import Decimal
from pathlib import Path
from threading import Barrier
import uuid

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import ProviderUsage
from finance_receipts.providers.budget import (
    BudgetReservation,
    BudgetService,
    ReservationCommitUncertainError,
    ReservationStateError,
    yuan_to_fen,
)


def run_concurrently(count: int, operation):
    barrier = Barrier(count)

    def after_barrier(index: int):
        barrier.wait(timeout=10)
        return operation(index)

    with ThreadPoolExecutor(max_workers=count) as executor:
        return list(executor.map(after_barrier, range(count)))


@pytest.fixture
def budget(tmp_path: Path) -> BudgetService:
    data_root = tmp_path / "data"
    upgrade_database(data_root)
    return BudgetService(create_engine_for_root(data_root))


def correlation(index: int = 1) -> str:
    return str(uuid.UUID(int=index))


def test_tc_cost_001_warns_at_80_yuan(budget: BudgetService) -> None:
    budget.record_actual(
        provider="fake",
        model="fake-ocr",
        actual_fen=8_000,
        correlation_id=correlation(),
    )

    assert budget.status().warning is True
    assert budget.status().hard_stopped is False


def test_brief_minimal_calls_generate_canonical_usage_identity(
    budget: BudgetService,
) -> None:
    actual = budget.record_actual(
        provider="fake",
        model="fake-ocr",
        actual_fen=100,
    )
    reserved = budget.reserve(max_estimated_fen=100)

    assert actual.accepted is True
    assert reserved.accepted is True
    with Session(budget.engine) as session:
        rows = session.scalars(
            select(ProviderUsage).order_by(ProviderUsage.id)
        ).all()
    assert len(rows) == 2
    assert {(row.provider, row.model) for row in rows} == {("fake", "fake-ocr")}
    assert all(str(uuid.UUID(row.correlation_id)) == row.correlation_id for row in rows)


def test_tc_cost_002_concurrent_reservations_cannot_cross_100_yuan(
    budget: BudgetService,
) -> None:
    budget.record_actual(
        provider="fake",
        model="fake-ocr",
        actual_fen=9_900,
        correlation_id=correlation(),
    )

    outcomes = run_concurrently(
        2,
        lambda index: budget.reserve(
            provider="fake",
            model="fake-ocr",
            max_estimated_fen=100,
            correlation_id=correlation(index + 10),
        ),
    )

    assert sum(item.accepted for item in outcomes) == 1
    assert budget.total_reserved_and_actual_fen() == 10_000
    assert budget.status().hard_stopped is True


@pytest.mark.parametrize(
    ("actual_fen", "warning", "hard_stopped"),
    [
        (7_999, False, False),
        (8_000, True, False),
        (9_900, True, False),
        (10_000, True, True),
    ],
)
def test_budget_thresholds_use_exact_integer_fen(
    budget: BudgetService,
    actual_fen: int,
    warning: bool,
    hard_stopped: bool,
) -> None:
    budget.record_actual(
        provider="fake",
        model="fake-ocr",
        actual_fen=actual_fen,
        correlation_id=correlation(actual_fen),
    )

    assert budget.status().warning is warning
    assert budget.status().hard_stopped is hard_stopped


def test_100_01_yuan_is_rejected_and_a_rejection_row_is_persisted(
    budget: BudgetService,
) -> None:
    outcome = budget.reserve(
        provider="fake",
        model="fake-ocr",
        max_estimated_fen=10_001,
        correlation_id=correlation(),
    )

    assert outcome.accepted is False
    assert outcome.hard_stopped is True
    assert budget.total_reserved_and_actual_fen() == 0
    with Session(budget.engine) as session:
        row = session.get(ProviderUsage, outcome.reservation_id)
        assert row is not None
        assert row.status == "rejected"
        assert row.reserved_fen == 10_001
        assert row.actual_fen == 0


def test_exactly_100_yuan_reservation_is_accepted_and_hard_stops(
    budget: BudgetService,
) -> None:
    outcome = budget.reserve(
        provider="fake",
        model="fake-ocr",
        max_estimated_fen=10_000,
        correlation_id=correlation(),
    )

    assert outcome.accepted is True
    assert outcome.warning is True
    assert outcome.hard_stopped is True
    assert budget.status().hard_stopped is True


def test_reservation_outcome_is_immutable_and_has_canonical_id(
    budget: BudgetService,
) -> None:
    outcome = budget.reserve(
        provider="fake",
        model="fake-ocr",
        max_estimated_fen=100,
        correlation_id=correlation(),
    )

    assert str(uuid.UUID(outcome.reservation_id)) == outcome.reservation_id
    with pytest.raises(FrozenInstanceError):
        outcome.accepted = False  # type: ignore[misc]


def test_settle_replaces_active_reservation_with_actual_once(
    budget: BudgetService,
) -> None:
    reservation = budget.reserve(
        provider="fake",
        model="fake-ocr",
        max_estimated_fen=500,
        correlation_id=correlation(),
    )

    settled = budget.settle(reservation.reservation_id, actual_fen=321)

    assert settled.status == "settled"
    assert settled.reserved_fen == 500
    assert settled.actual_fen == 321
    assert budget.total_reserved_and_actual_fen() == 321
    with pytest.raises(ReservationStateError, match="active"):
        budget.settle(reservation.reservation_id, actual_fen=321)
    with pytest.raises(ReservationStateError, match="active"):
        budget.release(reservation.reservation_id, reason="duplicate cleanup")


def test_release_removes_active_reservation_once_and_keeps_history(
    budget: BudgetService,
) -> None:
    reservation = budget.reserve(
        provider="fake",
        model="fake-ocr",
        max_estimated_fen=500,
        correlation_id=correlation(),
    )

    released = budget.release(reservation.reservation_id, reason="provider timeout")

    assert released.status == "released"
    assert released.reserved_fen == 500
    assert released.actual_fen == 0
    assert budget.total_reserved_and_actual_fen() == 0
    with pytest.raises(ReservationStateError, match="active"):
        budget.release(reservation.reservation_id, reason="again")


def test_settle_cannot_exceed_reserved_maximum(budget: BudgetService) -> None:
    reservation = budget.reserve(
        provider="fake",
        model="fake-ocr",
        max_estimated_fen=100,
        correlation_id=correlation(),
    )

    with pytest.raises(ValueError, match="reserved maximum"):
        budget.settle(reservation.reservation_id, actual_fen=101)

    assert budget.total_reserved_and_actual_fen() == 100
    with Session(budget.engine) as session:
        assert session.get(ProviderUsage, reservation.reservation_id).status == "active"


def test_record_actual_is_historical_database_truth_after_restart(
    budget: BudgetService,
) -> None:
    budget.record_actual(
        provider="fake",
        model="fake-ocr",
        actual_fen=7_950,
        correlation_id=correlation(),
    )
    restarted = BudgetService(budget.engine)

    assert restarted.total_reserved_and_actual_fen() == 7_950
    rejected = restarted.reserve(
        provider="fake",
        model="fake-ocr",
        max_estimated_fen=2_051,
        correlation_id=correlation(2),
    )
    assert rejected.accepted is False
    assert restarted.total_reserved_and_actual_fen() == 7_950


def test_active_reservation_is_database_truth_after_restart(
    budget: BudgetService,
) -> None:
    reservation = budget.reserve(
        provider="fake",
        model="fake-ocr",
        max_estimated_fen=7_000,
        correlation_id=correlation(),
    )

    restarted = BudgetService(budget.engine)
    assert restarted.total_reserved_and_actual_fen() == 7_000
    restarted.release(reservation.reservation_id, reason="restart recovery")
    assert BudgetService(budget.engine).total_reserved_and_actual_fen() == 0


def test_repeated_multiround_contention_uses_fresh_near_limit_database(
    tmp_path: Path,
) -> None:
    for round_index in range(5):
        data_root = tmp_path / f"round-{round_index}"
        upgrade_database(data_root)
        budget = BudgetService(create_engine_for_root(data_root))
        budget.record_actual(
            provider="fake",
            model="fake-ocr",
            actual_fen=9_900,
            correlation_id=correlation(100 + round_index),
        )
        outcomes = run_concurrently(
            2,
            lambda index: budget.reserve(
                provider="fake",
                model="fake-ocr",
                max_estimated_fen=100,
                correlation_id=correlation(200 + round_index * 10 + index),
            ),
        )
        assert sum(outcome.accepted for outcome in outcomes) == 1
        assert budget.total_reserved_and_actual_fen() == 10_000


def test_each_budget_write_uses_fresh_session_and_begin_immediate_first(
    budget: BudgetService,
) -> None:
    statements: list[str] = []

    def capture(*args: object) -> None:
        statements.append(str(args[2]).strip().upper())

    event.listen(budget.engine, "before_cursor_execute", capture)
    try:
        reservation = budget.reserve(
            provider="fake",
            model="fake-ocr",
            max_estimated_fen=100,
            correlation_id=correlation(),
        )
        assert statements[0] == "BEGIN IMMEDIATE"
        statements.clear()
        budget.settle(reservation.reservation_id, actual_fen=90)
        assert statements[0] == "BEGIN IMMEDIATE"
        statements.clear()
        budget.record_actual(
            provider="fake",
            model="fake-classifier",
            actual_fen=10,
            correlation_id=correlation(2),
        )
        assert statements[0] == "BEGIN IMMEDIATE"
    finally:
        event.remove(budget.engine, "before_cursor_execute", capture)


@pytest.mark.parametrize("query", ["status", "total_reserved_and_actual_fen"])
def test_each_budget_read_uses_fresh_session_and_begin_immediate_first(
    budget: BudgetService, query: str
) -> None:
    statements: list[str] = []

    def capture(*args: object) -> None:
        statements.append(str(args[2]).strip().upper())

    event.listen(budget.engine, "before_cursor_execute", capture)
    try:
        getattr(budget, query)()
    finally:
        event.remove(budget.engine, "before_cursor_execute", capture)

    assert statements[0] == "BEGIN IMMEDIATE"


@pytest.mark.parametrize(
    ("method", "kwargs"),
    [
        ("reserve", {"max_estimated_fen": True}),
        ("reserve", {"max_estimated_fen": -1}),
        ("record_actual", {"actual_fen": True}),
        ("record_actual", {"actual_fen": -1}),
        ("reserve", {"provider": "x" * 65, "max_estimated_fen": 1}),
        ("reserve", {"model": "x" * 129, "max_estimated_fen": 1}),
        ("reserve", {"correlation_id": "not-canonical", "max_estimated_fen": 1}),
        (
            "reserve",
            {
                "correlation_id": "00000000-0000-0000-0000-00000000000A",
                "max_estimated_fen": 1,
            },
        ),
    ],
)
def test_invalid_budget_inputs_are_stably_rejected_without_rows(
    budget: BudgetService, method: str, kwargs: dict[str, object]
) -> None:
    values: dict[str, object] = {
        "provider": "fake",
        "model": "fake-ocr",
        "correlation_id": correlation(),
    }
    values.update(kwargs)

    with pytest.raises((TypeError, ValueError)):
        getattr(budget, method)(**values)

    with Session(budget.engine) as session:
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 0


def test_record_actual_refuses_total_above_limit_without_counting_rejection(
    budget: BudgetService,
) -> None:
    budget.record_actual(
        provider="fake",
        model="fake-ocr",
        actual_fen=9_999,
        correlation_id=correlation(),
    )

    rejected = budget.record_actual(
        provider="fake",
        model="fake-ocr",
        actual_fen=2,
        correlation_id=correlation(2),
    )

    assert rejected.accepted is False
    assert rejected.status == "rejected"
    assert budget.total_reserved_and_actual_fen() == 9_999


@pytest.mark.parametrize(
    ("yuan", "fen"),
    [
        (Decimal("79.99"), 7_999),
        (Decimal("80"), 8_000),
        (Decimal("99"), 9_900),
        (Decimal("100"), 10_000),
        (Decimal("100.01"), 10_001),
        (Decimal("0.001"), 1),
    ],
)
def test_yuan_conversion_always_rounds_up(yuan: Decimal, fen: int) -> None:
    assert yuan_to_fen(yuan) == fen


@pytest.mark.parametrize("value", [True, -1, Decimal("NaN"), "1.00"])
def test_yuan_conversion_rejects_noncanonical_values(value: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        yuan_to_fen(value)


@pytest.mark.parametrize(
    ("estimated_fen", "accepted", "expected_status"),
    [(100, True, "active"), (10_001, False, "rejected")],
)
def test_fix4_reserve_recovers_exact_durable_row_after_commit_callback_failure(
    budget: BudgetService,
    estimated_fen: int,
    accepted: bool,
    expected_status: str,
) -> None:
    expected_correlation = correlation(700 + estimated_fen)
    after_commit_calls = 0

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["fix4_reserve_armed"] = True

    def fail_after_reserve_commit(session: Session) -> None:
        nonlocal after_commit_calls
        if session.info.get("fix4_reserve_armed"):
            after_commit_calls += 1
            raise RuntimeError("persistent reserve after-commit failure")

    event.listen(Session, "after_flush", arm_reserve)
    event.listen(Session, "after_commit", fail_after_reserve_commit)
    try:
        outcome = budget.reserve(
            provider="exact-provider",
            model="exact-model",
            max_estimated_fen=estimated_fen,
            correlation_id=expected_correlation,
        )
    finally:
        event.remove(Session, "after_commit", fail_after_reserve_commit)
        event.remove(Session, "after_flush", arm_reserve)

    assert after_commit_calls == 1
    assert outcome.accepted is accepted
    assert outcome.status == expected_status
    assert outcome.reserved_fen == estimated_fen
    assert outcome.actual_fen == 0
    with Session(budget.engine) as session:
        row = session.get(ProviderUsage, outcome.reservation_id)
        assert row is not None
        assert row.id == outcome.reservation_id
        assert row.correlation_id == expected_correlation
        assert row.provider == "exact-provider"
        assert row.model == "exact-model"
        assert row.reserved_fen == estimated_fen
        assert row.actual_fen == 0
        assert row.status == expected_status
    if accepted:
        budget.release(outcome.reservation_id, reason="test cleanup")
        assert budget.total_reserved_and_actual_fen() == 0


def test_fix4_reserve_precommit_failure_preserves_original_and_persists_no_row(
    budget: BudgetService,
) -> None:
    expected_correlation = correlation(811)
    original = RuntimeError("reserve failed before commit")

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["fix4_reserve_armed"] = True

    def fail_before_reserve_commit(session: Session) -> None:
        if session.info.get("fix4_reserve_armed"):
            raise original

    event.listen(Session, "after_flush", arm_reserve)
    event.listen(Session, "before_commit", fail_before_reserve_commit)
    try:
        with pytest.raises(RuntimeError, match="reserve failed before commit") as captured:
            budget.reserve(
                provider="exact-provider",
                model="exact-model",
                max_estimated_fen=100,
                correlation_id=expected_correlation,
            )
    finally:
        event.remove(Session, "before_commit", fail_before_reserve_commit)
        event.remove(Session, "after_flush", arm_reserve)

    assert captured.value is original
    with Session(budget.engine) as session:
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 0


def test_fix4_malformed_exact_committed_row_raises_id_bearing_typed_failure(
    budget: BudgetService,
) -> None:
    expected_correlation = correlation(812)
    committed_ids: list[str] = []

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["fix4_reserve_armed"] = True

    def alter_exact_row_then_fail(session: Session) -> None:
        if not session.info.get("fix4_reserve_armed"):
            return
        with budget.engine.begin() as connection:
            usage_id = connection.execute(
                select(ProviderUsage.id).where(
                    ProviderUsage.correlation_id == expected_correlation
                )
            ).scalar_one()
            committed_ids.append(usage_id)
            connection.execute(
                ProviderUsage.__table__.update()
                .where(ProviderUsage.id == usage_id)
                .values(model="altered-model")
            )
        raise RuntimeError("reserve after-commit row alteration")

    event.listen(Session, "after_flush", arm_reserve)
    event.listen(Session, "after_commit", alter_exact_row_then_fail)
    try:
        with pytest.raises(ReservationCommitUncertainError) as captured:
            budget.reserve(
                provider="exact-provider",
                model="exact-model",
                max_estimated_fen=100,
                correlation_id=expected_correlation,
            )
    finally:
        event.remove(Session, "after_commit", alter_exact_row_then_fail)
        event.remove(Session, "after_flush", arm_reserve)

    assert len(committed_ids) == 1
    assert captured.value.reservation_id == committed_ids[0]


def test_fix4_observation_failure_raises_id_bearing_typed_failure(
    budget: BudgetService,
) -> None:
    expected_correlation = correlation(813)
    committed = False

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["fix4_reserve_armed"] = True

    def fail_after_reserve_commit(session: Session) -> None:
        nonlocal committed
        if session.info.get("fix4_reserve_armed"):
            committed = True
            raise RuntimeError("reserve after-commit failure before observation")

    def fail_exact_observation(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        del connection, cursor, parameters, context, executemany
        if committed and statement.lstrip().upper().startswith("SELECT"):
            raise OSError("exact reservation observation unavailable")

    event.listen(Session, "after_flush", arm_reserve)
    event.listen(Session, "after_commit", fail_after_reserve_commit)
    event.listen(budget.engine, "before_cursor_execute", fail_exact_observation)
    try:
        with pytest.raises(ReservationCommitUncertainError) as captured:
            budget.reserve(
                provider="exact-provider",
                model="exact-model",
                max_estimated_fen=100,
                correlation_id=expected_correlation,
            )
    finally:
        event.remove(
            budget.engine,
            "before_cursor_execute",
            fail_exact_observation,
        )
        event.remove(Session, "after_commit", fail_after_reserve_commit)
        event.remove(Session, "after_flush", arm_reserve)

    with Session(budget.engine) as session:
        exact_id = session.scalar(
            select(ProviderUsage.id).where(
                ProviderUsage.correlation_id == expected_correlation
            )
        )
    assert exact_id is not None
    assert captured.value.reservation_id == exact_id


@pytest.mark.parametrize("callback_error", [KeyboardInterrupt(), SystemExit(), GeneratorExit()])
def test_fix4_reserve_returns_durable_outcome_for_control_flow_callback_error(
    budget: BudgetService,
    callback_error: BaseException,
) -> None:
    expected_correlation = correlation(814)

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["fix4_reserve_armed"] = True

    def interrupt_after_reserve_commit(session: Session) -> None:
        if session.info.get("fix4_reserve_armed"):
            raise callback_error

    event.listen(Session, "after_flush", arm_reserve)
    event.listen(Session, "after_commit", interrupt_after_reserve_commit)
    try:
        outcome = budget.reserve(
            provider="exact-provider",
            model="exact-model",
            max_estimated_fen=100,
            correlation_id=expected_correlation,
        )
    finally:
        event.remove(Session, "after_commit", interrupt_after_reserve_commit)
        event.remove(Session, "after_flush", arm_reserve)

    assert outcome.accepted is True and outcome.status == "active"
    budget.release(outcome.reservation_id, reason="test cleanup")
    assert budget.total_reserved_and_actual_fen() == 0


@pytest.mark.parametrize(
    ("estimated_fen", "accepted", "expected_status"),
    [(100, True, "active"), (10_001, False, "rejected")],
)
def test_fix5_commit_and_transaction_end_failures_still_recover_exact_truth(
    budget: BudgetService,
    estimated_fen: int,
    accepted: bool,
    expected_status: str,
) -> None:
    expected_correlation = correlation(900 + estimated_fen)
    commit_error = RuntimeError("primary reserve after-commit failure")
    close_error = RuntimeError("secondary transaction-end cleanup failure")
    close_failures = 0

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["fix5_original_reserve"] = True

    def fail_after_commit(session: Session) -> None:
        if session.info.get("fix5_original_reserve"):
            raise commit_error

    def fail_root_transaction_end(session: Session, transaction: object) -> None:
        nonlocal close_failures
        if (
            session.info.get("fix5_original_reserve")
            and getattr(transaction, "parent", None) is None
        ):
            close_failures += 1
            raise close_error

    event.listen(Session, "after_flush", arm_reserve)
    event.listen(Session, "after_commit", fail_after_commit)
    event.listen(Session, "after_transaction_end", fail_root_transaction_end)
    try:
        outcome = budget.reserve(
            provider="exact-provider",
            model="exact-model",
            max_estimated_fen=estimated_fen,
            correlation_id=expected_correlation,
        )
    finally:
        event.remove(Session, "after_transaction_end", fail_root_transaction_end)
        event.remove(Session, "after_commit", fail_after_commit)
        event.remove(Session, "after_flush", arm_reserve)

    assert close_failures == 1
    assert outcome.accepted is accepted and outcome.status == expected_status
    with Session(budget.engine) as session:
        row = session.get(ProviderUsage, outcome.reservation_id)
        assert row is not None and row.status == expected_status
        assert row.actual_fen == 0 and row.reserved_fen == estimated_fen
    if accepted:
        budget.release(outcome.reservation_id, reason="test cleanup")


@pytest.mark.parametrize(
    ("estimated_fen", "accepted", "expected_status"),
    [(100, True, "active"), (10_001, False, "rejected")],
)
def test_fix5_close_only_failure_still_observes_exact_durable_truth(
    budget: BudgetService,
    monkeypatch: pytest.MonkeyPatch,
    estimated_fen: int,
    accepted: bool,
    expected_status: str,
) -> None:
    expected_correlation = correlation(1_000 + estimated_fen)
    original_close = Session.close

    def close_then_fail(session: Session) -> None:
        original_close(session)
        if session.info.get("fix5_original_reserve"):
            raise RuntimeError("original reserve Session close failure")

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["fix5_original_reserve"] = True

    monkeypatch.setattr(Session, "close", close_then_fail)
    event.listen(Session, "after_flush", arm_reserve)
    try:
        outcome = budget.reserve(
            provider="exact-provider",
            model="exact-model",
            max_estimated_fen=estimated_fen,
            correlation_id=expected_correlation,
        )
    finally:
        event.remove(Session, "after_flush", arm_reserve)

    assert outcome.accepted is accepted and outcome.status == expected_status
    with Session(budget.engine) as session:
        row = session.get(ProviderUsage, outcome.reservation_id)
        assert row is not None and row.status == expected_status
    if accepted:
        budget.release(outcome.reservation_id, reason="test cleanup")


@pytest.mark.parametrize("cleanup_method", ["rollback", "close"])
def test_fix5_observation_cleanup_failure_cannot_replace_verified_outcome(
    budget: BudgetService,
    monkeypatch: pytest.MonkeyPatch,
    cleanup_method: str,
) -> None:
    expected_correlation = correlation(1_101)
    original_cleanup = getattr(Session, cleanup_method)
    committed = False

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["fix5_original_reserve"] = True

    def fail_after_commit(session: Session) -> None:
        nonlocal committed
        if session.info.get("fix5_original_reserve"):
            committed = True
            raise RuntimeError("reserve after-commit failure")

    def cleanup_then_fail(session: Session) -> None:
        original_cleanup(session)
        if committed and not session.info.get("fix5_original_reserve"):
            raise RuntimeError(f"observation {cleanup_method} failure")

    monkeypatch.setattr(Session, cleanup_method, cleanup_then_fail)
    event.listen(Session, "after_flush", arm_reserve)
    event.listen(Session, "after_commit", fail_after_commit)
    try:
        outcome = budget.reserve(
            provider="exact-provider",
            model="exact-model",
            max_estimated_fen=100,
            correlation_id=expected_correlation,
        )
    finally:
        event.remove(Session, "after_commit", fail_after_commit)
        event.remove(Session, "after_flush", arm_reserve)

    assert outcome.accepted is True and outcome.status == "active"
    monkeypatch.setattr(Session, cleanup_method, original_cleanup)
    budget.release(outcome.reservation_id, reason="test cleanup")


def test_fix5_observation_lifecycle_failures_keep_typed_error_and_primary_cause(
    budget: BudgetService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_correlation = correlation(1_102)
    primary = RuntimeError("primary reserve after-commit failure")
    committed = False
    original_rollback = Session.rollback
    original_close = Session.close

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["fix5_original_reserve"] = True

    def fail_after_commit(session: Session) -> None:
        nonlocal committed
        if session.info.get("fix5_original_reserve"):
            committed = True
            raise primary

    def fail_exact_read(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        del connection, cursor, parameters, context, executemany
        if (
            committed
            and statement.lstrip().upper().startswith("SELECT")
            and "provider_usage" in statement.lower()
        ):
            raise OSError("exact observation read failure")

    def rollback_then_fail(session: Session) -> None:
        original_rollback(session)
        if committed and not session.info.get("fix5_original_reserve"):
            raise KeyboardInterrupt("observation rollback failure")

    def close_then_fail(session: Session) -> None:
        original_close(session)
        if committed and not session.info.get("fix5_original_reserve"):
            raise SystemExit("observation close failure")

    monkeypatch.setattr(Session, "rollback", rollback_then_fail)
    monkeypatch.setattr(Session, "close", close_then_fail)
    event.listen(Session, "after_flush", arm_reserve)
    event.listen(Session, "after_commit", fail_after_commit)
    event.listen(budget.engine, "before_cursor_execute", fail_exact_read)
    try:
        with pytest.raises(ReservationCommitUncertainError) as captured:
            budget.reserve(
                provider="exact-provider",
                model="exact-model",
                max_estimated_fen=100,
                correlation_id=expected_correlation,
            )
    finally:
        event.remove(budget.engine, "before_cursor_execute", fail_exact_read)
        event.remove(Session, "after_commit", fail_after_commit)
        event.remove(Session, "after_flush", arm_reserve)

    assert captured.value.__cause__ is primary
    monkeypatch.setattr(Session, "rollback", original_rollback)
    monkeypatch.setattr(Session, "close", original_close)
    with Session(budget.engine) as session:
        exact_id = session.scalar(
            select(ProviderUsage.id).where(
                ProviderUsage.correlation_id == expected_correlation
            )
        )
    assert exact_id is not None and captured.value.reservation_id == exact_id


def test_fix5_precommit_and_close_failure_reraises_primary_with_no_exact_row(
    budget: BudgetService,
) -> None:
    expected_correlation = correlation(1_103)
    primary = RuntimeError("primary reserve precommit failure")
    cleanup = RuntimeError("secondary transaction-end cleanup failure")

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["fix5_original_reserve"] = True

    def fail_before_commit(session: Session) -> None:
        if session.info.get("fix5_original_reserve"):
            raise primary

    def fail_root_transaction_end(session: Session, transaction: object) -> None:
        if (
            session.info.get("fix5_original_reserve")
            and getattr(transaction, "parent", None) is None
        ):
            raise cleanup

    event.listen(Session, "after_flush", arm_reserve)
    event.listen(Session, "before_commit", fail_before_commit)
    event.listen(Session, "after_transaction_end", fail_root_transaction_end)
    try:
        with pytest.raises(RuntimeError, match="primary reserve precommit") as captured:
            budget.reserve(
                provider="exact-provider",
                model="exact-model",
                max_estimated_fen=100,
                correlation_id=expected_correlation,
            )
    finally:
        event.remove(Session, "after_transaction_end", fail_root_transaction_end)
        event.remove(Session, "before_commit", fail_before_commit)
        event.remove(Session, "after_flush", arm_reserve)

    assert captured.value is primary
    with Session(budget.engine) as session:
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 0


def test_exception_falsey_precommit_error_stays_primary_when_close_also_fails(
    budget: BudgetService,
) -> None:
    class FalseyTransactionError(RuntimeError):
        def __bool__(self) -> bool:
            return False

    expected_correlation = correlation(1_105)
    primary = FalseyTransactionError("falsey primary reserve precommit failure")
    cleanup = RuntimeError("secondary transaction-end cleanup failure")

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["exception_original_reserve"] = True

    def fail_before_commit(session: Session) -> None:
        if session.info.get("exception_original_reserve"):
            raise primary

    def fail_root_transaction_end(session: Session, transaction: object) -> None:
        if (
            session.info.get("exception_original_reserve")
            and getattr(transaction, "parent", None) is None
        ):
            raise cleanup

    event.listen(Session, "after_flush", arm_reserve)
    event.listen(Session, "before_commit", fail_before_commit)
    event.listen(Session, "after_transaction_end", fail_root_transaction_end)
    try:
        with pytest.raises(RuntimeError) as captured:
            budget.reserve(
                provider="exact-provider",
                model="exact-model",
                max_estimated_fen=100,
                correlation_id=expected_correlation,
            )
    finally:
        event.remove(Session, "after_transaction_end", fail_root_transaction_end)
        event.remove(Session, "before_commit", fail_before_commit)
        event.remove(Session, "after_flush", arm_reserve)

    assert captured.value is primary
    with Session(budget.engine) as session:
        assert session.scalar(select(func.count()).select_from(ProviderUsage)) == 0


def test_exception_falsey_committed_error_remains_uncertainty_cause(
    budget: BudgetService,
) -> None:
    class FalseyTransactionError(RuntimeError):
        def __bool__(self) -> bool:
            return False

    expected_correlation = correlation(1_106)
    primary = FalseyTransactionError("falsey primary reserve after-commit failure")
    cleanup = RuntimeError("secondary transaction-end cleanup failure")
    committed = False

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["exception_original_reserve"] = True

    def fail_after_commit(session: Session) -> None:
        nonlocal committed
        if session.info.get("exception_original_reserve"):
            committed = True
            raise primary

    def fail_root_transaction_end(session: Session, transaction: object) -> None:
        if (
            session.info.get("exception_original_reserve")
            and getattr(transaction, "parent", None) is None
        ):
            raise cleanup

    def fail_exact_observation(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        del connection, cursor, parameters, context, executemany
        if (
            committed
            and statement.lstrip().upper().startswith("SELECT")
            and "provider_usage" in statement.lower()
        ):
            raise OSError("exact reservation observation unavailable")

    event.listen(Session, "after_flush", arm_reserve)
    event.listen(Session, "after_commit", fail_after_commit)
    event.listen(Session, "after_transaction_end", fail_root_transaction_end)
    event.listen(budget.engine, "before_cursor_execute", fail_exact_observation)
    try:
        with pytest.raises(ReservationCommitUncertainError) as captured:
            budget.reserve(
                provider="exact-provider",
                model="exact-model",
                max_estimated_fen=100,
                correlation_id=expected_correlation,
            )
    finally:
        event.remove(budget.engine, "before_cursor_execute", fail_exact_observation)
        event.remove(Session, "after_transaction_end", fail_root_transaction_end)
        event.remove(Session, "after_commit", fail_after_commit)
        event.remove(Session, "after_flush", arm_reserve)

    assert captured.value.__cause__ is primary
    with Session(budget.engine) as session:
        row = session.scalar(
            select(ProviderUsage).where(
                ProviderUsage.correlation_id == expected_correlation
            )
        )
    assert row is not None
    assert captured.value.reservation_id == row.id
    assert row.status == "active"
    assert row.reserved_fen == 100
    assert row.actual_fen == 0


@pytest.mark.parametrize("cleanup_error", [KeyboardInterrupt(), SystemExit(), GeneratorExit()])
def test_fix5_control_flow_close_failure_cannot_skip_exact_truth_recovery(
    budget: BudgetService,
    cleanup_error: BaseException,
) -> None:
    expected_correlation = correlation(1_104)
    original_close = Session.close

    def arm_reserve(session: Session, flush_context: object) -> None:
        del flush_context
        if any(
            isinstance(item, ProviderUsage)
            and item.correlation_id == expected_correlation
            for item in session.new
        ):
            session.info["fix5_original_reserve"] = True

    def close_then_interrupt(session: Session) -> None:
        original_close(session)
        if session.info.get("fix5_original_reserve"):
            raise cleanup_error

    event.listen(Session, "after_flush", arm_reserve)
    original_method = Session.close
    Session.close = close_then_interrupt
    try:
        outcome = budget.reserve(
            provider="exact-provider",
            model="exact-model",
            max_estimated_fen=100,
            correlation_id=expected_correlation,
        )
    finally:
        Session.close = original_method
        event.remove(Session, "after_flush", arm_reserve)

    assert outcome.accepted is True and outcome.status == "active"
    budget.release(outcome.reservation_id, reason="test cleanup")
