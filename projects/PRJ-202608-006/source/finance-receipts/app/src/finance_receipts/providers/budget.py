"""SQLite-backed provider cost reservations with a serialized hard stop."""

from dataclasses import dataclass
from decimal import Decimal
import math
import uuid

from sqlalchemy import Engine, case, func, select
from sqlalchemy.orm import Session

from finance_receipts.persistence.models import ProviderUsage
from finance_receipts.persistence.uow import begin_immediate, require_serialized
from finance_receipts.providers.base import canonical_text, canonical_uuid


WARNING_FEN = 8_000
HARD_LIMIT_FEN = 10_000
_ACTIVE = "active"
_OBSERVED_COMPLETE = "complete"
_OBSERVED_ABSENT = "absent"
_OBSERVED_MALFORMED = "malformed"
_OBSERVED_UNCERTAIN = "uncertain"


class ReservationStateError(RuntimeError):
    pass


class ReservationCommitUncertainError(ReservationStateError):
    def __init__(self, reservation_id: str) -> None:
        self.reservation_id = canonical_uuid(reservation_id, "reservation_id")
        super().__init__(
            f"reservation commit truth is uncertain for {self.reservation_id}"
        )


@dataclass(frozen=True)
class BudgetStatus:
    total_fen: int
    warning: bool
    hard_stopped: bool


@dataclass(frozen=True)
class BudgetReservation:
    reservation_id: str
    accepted: bool
    status: str
    reserved_fen: int
    actual_fen: int
    warning: bool
    hard_stopped: bool


@dataclass(frozen=True, init=False)
class ReservationTransition:
    """One immutable transition for an existing active reservation."""

    reservation_id: str
    action: str
    actual_fen: int
    reason: str | None

    def __init__(
        self,
        *,
        reservation_id: str,
        action: str,
        actual_fen: int,
        reason: str | None,
    ) -> None:
        normalized_id = canonical_uuid(reservation_id, "reservation_id")
        if type(action) is not str:
            raise TypeError("reservation transition action must be text")
        if action not in {"settle", "release"}:
            raise ValueError("reservation transition action is not allowlisted")
        normalized_actual = _nonnegative_fen(actual_fen, "actual_fen")
        if action == "settle":
            if reason is not None:
                raise ValueError("settlement must not include a release reason")
            normalized_reason = None
        else:
            if normalized_actual != 0:
                raise ValueError("release actual_fen must be zero")
            normalized_reason = canonical_text(reason, "release reason", 128)
        object.__setattr__(self, "reservation_id", normalized_id)
        object.__setattr__(self, "action", action)
        object.__setattr__(self, "actual_fen", normalized_actual)
        object.__setattr__(self, "reason", normalized_reason)


class BudgetService:
    def __init__(self, engine: Engine) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("budget service requires a SQLAlchemy Engine")
        self.engine = engine

    def reserve_in_session(self, session, *, max_estimated_fen, reservation_id,
                           provider, model, correlation_id):
        """Reserve inside the caller's serialized checkpoint transaction."""
        require_serialized(session)
        usage_id = canonical_uuid(reservation_id, "reservation_id")
        estimated = _positive_fen(max_estimated_fen, "max_estimated_fen")
        provider = canonical_text(provider, "provider", 64)
        model = canonical_text(model, "model", 128)
        correlation = _correlation(correlation_id)
        if session.get(ProviderUsage, usage_id) is not None:
            raise ReservationStateError("reservation identity already exists")
        current = _total(session)
        accepted = current + estimated <= HARD_LIMIT_FEN
        usage = ProviderUsage(id=usage_id,provider=provider,model=model,
                              reserved_fen=estimated,actual_fen=0,
                              status=_ACTIVE if accepted else "rejected",
                              correlation_id=correlation)
        session.add(usage)
        session.flush()
        return _view(usage,accepted=accepted,total=current+estimated if accepted else current,
                     forced_hard_stop=not accepted)

    def reserve(
        self,
        *,
        max_estimated_fen: int,
        provider: str = "fake",
        model: str = "fake-ocr",
        correlation_id: str | None = None,
    ) -> BudgetReservation:
        normalized_provider = canonical_text(provider, "provider", 64)
        normalized_model = canonical_text(model, "model", 128)
        estimated = _positive_fen(max_estimated_fen, "max_estimated_fen")
        normalized_correlation = _correlation(correlation_id)
        usage_id = str(uuid.uuid4())
        transaction_error: BaseException | None = None
        close_error: BaseException | None = None
        accepted: bool | None = None
        outcome: BudgetReservation | None = None

        session = Session(self.engine, expire_on_commit=False)
        try:
            begin_immediate(session)
            current = _total(session)
            accepted = current + estimated <= HARD_LIMIT_FEN
            usage = ProviderUsage(
                id=usage_id,
                provider=normalized_provider,
                model=normalized_model,
                reserved_fen=estimated,
                actual_fen=0,
                status=_ACTIVE if accepted else "rejected",
                correlation_id=normalized_correlation,
            )
            session.add(usage)
            session.flush()
            resulting_total = current + estimated if accepted else current
            outcome = _view(
                usage,
                accepted=accepted,
                total=resulting_total,
                forced_hard_stop=not accepted,
            )
            session.commit()
        except BaseException as exc:
            transaction_error = exc
        finally:
            try:
                session.close()
            except BaseException as exc:
                close_error = exc

        if transaction_error is None and close_error is None:
            if outcome is None:
                raise ReservationCommitUncertainError(usage_id)
            return outcome

        primary_error = (
            transaction_error if transaction_error is not None else close_error
        )
        if primary_error is None:
            raise ReservationCommitUncertainError(usage_id)
        if transaction_error is not None and close_error is not None:
            _record_cleanup_failure(transaction_error)

        expected_status = None
        if accepted is not None:
            expected_status = _ACTIVE if accepted else "rejected"
        observed = self._observe_reserved_usage(
            reservation_id=usage_id,
            correlation_id=normalized_correlation,
            provider=normalized_provider,
            model=normalized_model,
            reserved_fen=estimated,
            status=expected_status,
        )
        if observed == _OBSERVED_COMPLETE:
            if accepted is None or expected_status is None or outcome is None:
                raise ReservationCommitUncertainError(usage_id) from primary_error
            return BudgetReservation(
                reservation_id=usage_id,
                accepted=accepted,
                status=expected_status,
                reserved_fen=estimated,
                actual_fen=0,
                warning=outcome.warning,
                hard_stopped=outcome.hard_stopped,
            )
        if observed in {_OBSERVED_MALFORMED, _OBSERVED_UNCERTAIN}:
            raise ReservationCommitUncertainError(usage_id) from primary_error
        raise primary_error

    def _observe_reserved_usage(
        self,
        *,
        reservation_id: str,
        correlation_id: str,
        provider: str,
        model: str,
        reserved_fen: int,
        status: str | None,
    ) -> str:
        observation: Session | None = None
        observed = _OBSERVED_UNCERTAIN
        try:
            observation = Session(self.engine)
            try:
                usage = observation.get(ProviderUsage, reservation_id)
                if usage is None:
                    observed = _OBSERVED_ABSENT
                elif status is not None and (
                    usage.id == reservation_id
                    and usage.correlation_id == correlation_id
                    and usage.provider == provider
                    and usage.model == model
                    and usage.reserved_fen == reserved_fen
                    and usage.actual_fen == 0
                    and usage.status == status
                ):
                    observed = _OBSERVED_COMPLETE
                else:
                    observed = _OBSERVED_MALFORMED
            except BaseException:
                observed = _OBSERVED_UNCERTAIN
        except BaseException:
            observed = _OBSERVED_UNCERTAIN
        finally:
            if observation is not None:
                try:
                    observation.rollback()
                except BaseException:
                    pass
                try:
                    observation.close()
                except BaseException:
                    pass
        return observed

    def record_actual(
        self,
        *,
        provider: str,
        model: str,
        actual_fen: int,
        correlation_id: str | None = None,
    ) -> BudgetReservation:
        normalized_provider = canonical_text(provider, "provider", 64)
        normalized_model = canonical_text(model, "model", 128)
        actual = _nonnegative_fen(actual_fen, "actual_fen")
        normalized_correlation = _correlation(correlation_id)
        usage_id = str(uuid.uuid4())

        with Session(self.engine, expire_on_commit=False) as session:
            begin_immediate(session)
            current = _total(session)
            accepted = current + actual <= HARD_LIMIT_FEN
            usage = ProviderUsage(
                id=usage_id,
                provider=normalized_provider,
                model=normalized_model,
                reserved_fen=0 if accepted else actual,
                actual_fen=actual if accepted else 0,
                status="settled" if accepted else "rejected",
                correlation_id=normalized_correlation,
            )
            session.add(usage)
            session.flush()
            resulting_total = current + actual if accepted else current
            outcome = _view(
                usage,
                accepted=accepted,
                total=resulting_total,
                forced_hard_stop=not accepted,
            )
            session.commit()
            return outcome

    def settle(
        self, reservation_id: str, *, actual_fen: int
    ) -> BudgetReservation:
        return self._apply_transition(
            ReservationTransition(
                reservation_id=reservation_id,
                action="settle",
                actual_fen=actual_fen,
                reason=None,
            )
        )

    def release(self, reservation_id: str, *, reason: str) -> BudgetReservation:
        return self._apply_transition(
            ReservationTransition(
                reservation_id=reservation_id,
                action="release",
                actual_fen=0,
                reason=reason,
            )
        )

    def _apply_transition(
        self, transition: ReservationTransition
    ) -> BudgetReservation:
        with Session(self.engine, expire_on_commit=False) as session:
            begin_immediate(session)
            outcome = apply_reservation_transition(session, transition)
            session.commit()
            return outcome

    def status(self) -> BudgetStatus:
        with Session(self.engine) as session:
            begin_immediate(session)
            status = _status(_total(session))
            session.commit()
            return status

    def total_reserved_and_actual_fen(self) -> int:
        with Session(self.engine) as session:
            begin_immediate(session)
            total = _total(session)
            session.commit()
            return total


def apply_reservation_transition(
    session: Session, transition: ReservationTransition, *, fence=None
) -> BudgetReservation:
    """Apply a controlled transition inside the caller's serialized UoW."""

    if type(transition) is not ReservationTransition:
        raise TypeError("transition must be a ReservationTransition")
    validated = ReservationTransition(
        reservation_id=transition.reservation_id,
        action=transition.action,
        actual_fen=transition.actual_fen,
        reason=transition.reason,
    )
    require_serialized(session)
    from finance_receipts.jobs.fencing import require_usage_fence
    require_usage_fence(session, validated.reservation_id, fence)
    usage = session.get(ProviderUsage, validated.reservation_id)
    _require_active(usage)
    current = _total(session)
    if validated.action == "settle":
        if validated.actual_fen > usage.reserved_fen:
            raise ValueError("actual cost exceeds reserved maximum")
        resulting_total = current - usage.reserved_fen + validated.actual_fen
        if resulting_total > HARD_LIMIT_FEN:
            raise ValueError("actual cost exceeds budget hard limit")
        usage.actual_fen = validated.actual_fen
        usage.status = "settled"
    elif validated.action == "release":
        resulting_total = current - usage.reserved_fen
        usage.actual_fen = 0
        usage.status = "released"
    else:
        raise ValueError("reservation transition action is not allowlisted")
    session.flush()
    return _view(usage, accepted=True, total=resulting_total)


def yuan_to_fen(value: Decimal | int | float) -> int:
    if type(value) not in {Decimal, int, float}:
        raise TypeError("yuan value must be Decimal, int, or float")
    decimal_value = value if type(value) is Decimal else Decimal(str(value))
    if not decimal_value.is_finite() or decimal_value < 0:
        raise ValueError("yuan value must be finite and nonnegative")
    return math.ceil(decimal_value * 100)


def _total(session: Session) -> int:
    active_reserved = case(
        (ProviderUsage.status == _ACTIVE, ProviderUsage.reserved_fen), else_=0
    )
    value = session.scalar(
        select(
            func.coalesce(
                func.sum(ProviderUsage.actual_fen + active_reserved),
                0,
            )
        )
    )
    return int(value or 0)


def _status(total: int) -> BudgetStatus:
    return BudgetStatus(
        total_fen=total,
        warning=total >= WARNING_FEN,
        hard_stopped=total >= HARD_LIMIT_FEN,
    )


def _view(
    usage: ProviderUsage,
    *,
    accepted: bool,
    total: int,
    forced_hard_stop: bool = False,
) -> BudgetReservation:
    status = _status(total)
    return BudgetReservation(
        reservation_id=usage.id,
        accepted=accepted,
        status=usage.status,
        reserved_fen=usage.reserved_fen,
        actual_fen=usage.actual_fen,
        warning=status.warning,
        hard_stopped=forced_hard_stop or status.hard_stopped,
    )


def _require_active(usage: ProviderUsage | None) -> None:
    if usage is None or usage.status != _ACTIVE:
        raise ReservationStateError("reservation must exist and be active")


def _positive_fen(value: object, field: str) -> int:
    normalized = _nonnegative_fen(value, field)
    if normalized == 0:
        raise ValueError(f"{field} must be positive")
    return normalized


def _nonnegative_fen(value: object, field: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{field} must be an integer number of fen")
    if value < 0:
        raise ValueError(f"{field} must be nonnegative")
    return value


def _correlation(value: object | None) -> str:
    if value is None:
        return str(uuid.uuid4())
    return canonical_uuid(value, "correlation_id")


def _record_cleanup_failure(primary_error: BaseException) -> None:
    try:
        primary_error.add_note("reservation session cleanup also failed")
    except BaseException:
        pass
