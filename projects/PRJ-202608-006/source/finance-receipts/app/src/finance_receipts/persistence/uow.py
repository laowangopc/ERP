"""Serialized SQLite units of work for supported SQLAlchemy APIs.

Direct transaction manipulation through ``driver_connection`` is unsupported.
When SQLite exposes its actual root transaction state, verification still
detects a raw DBAPI commit or rollback; raw DBAPI savepoints cannot be fully
intercepted and remain outside the caller contract.

The internal transaction-clause exemption below is deliberately based on the
concrete clause types used by the project's pinned SQLAlchemy 2.0.52. A
SQLAlchemy upgrade must re-run the public compiled and high-level transaction
contract tests before changing that allowlist.
"""

from dataclasses import dataclass
import sqlite3
from threading import RLock
from weakref import ReferenceType, WeakKeyDictionary, ref

from sqlalchemy import Engine, event, text
from sqlalchemy.engine import Connection, RootTransaction
from sqlalchemy.orm import Session, SessionTransaction
from sqlalchemy.sql.elements import (
    ReleaseSavepointClause,
    RollbackToSavepointClause,
    SavepointClause,
)


_STATE_KEY = "finance_receipts.serialized_uow"
_SQLALCHEMY_INTERNAL_TRANSACTION_CLAUSES = (
    SavepointClause,
    RollbackToSavepointClause,
    ReleaseSavepointClause,
)


class SerializedUnitOfWorkError(RuntimeError):
    pass


@dataclass(frozen=True)
class _SerializedMarker:
    transaction: SessionTransaction


@dataclass
class _LifecycleState:
    phase: str = "unused"
    root: ReferenceType[SessionTransaction] | None = None
    connection: ReferenceType[Connection] | None = None
    connection_root: ReferenceType[RootTransaction] | None = None
    ever_used: bool = False
    ever_nested: bool = False


_LIFECYCLES: WeakKeyDictionary[Session, _LifecycleState] = WeakKeyDictionary()
_CONNECTION_LIFECYCLES: WeakKeyDictionary[Connection, _LifecycleState] = (
    WeakKeyDictionary()
)
# Session and Connection remain thread-confined per SQLAlchemy's contract. This
# lock only protects the process-wide weak registries used by distinct sessions.
_REGISTRY_LOCK = RLock()


def _known_lifecycle(session: Session) -> _LifecycleState | None:
    with _REGISTRY_LOCK:
        return _LIFECYCLES.get(session)


def _lifecycle(session: Session) -> _LifecycleState:
    with _REGISTRY_LOCK:
        state = _LIFECYCLES.get(session)
        if state is None:
            state = _LifecycleState()
            _LIFECYCLES[session] = state
        return state


def _invalidate_state(state: _LifecycleState, *, nested: bool = False) -> None:
    state.phase = "invalid"
    state.ever_used = True
    state.ever_nested = state.ever_nested or nested


def _invalidate(session: Session, state: _LifecycleState, *, nested: bool = False) -> None:
    _invalidate_state(state, nested=nested)
    session.info[_STATE_KEY] = "invalid"


def _forget_connection(state: _LifecycleState) -> None:
    connection = state.connection() if state.connection is not None else None
    if connection is not None:
        with _REGISTRY_LOCK:
            _CONNECTION_LIFECYCLES.pop(connection, None)


@event.listens_for(Engine, "savepoint")
def _remember_core_savepoint(connection: Connection, name: str | None) -> None:
    del name
    with _REGISTRY_LOCK:
        state = _CONNECTION_LIFECYCLES.get(connection)
    if state is not None:
        _invalidate_state(state, nested=True)


@event.listens_for(Engine, "commit")
@event.listens_for(Engine, "rollback")
def _remember_core_root_end(connection: Connection) -> None:
    with _REGISTRY_LOCK:
        state = _CONNECTION_LIFECYCLES.pop(connection, None)
    if state is not None:
        _invalidate_state(state)


@event.listens_for(Engine, "before_cursor_execute")
def _reject_textual_transaction_control(
    connection: Connection,
    cursor: object,
    statement: str,
    parameters: object,
    context: object,
    executemany: bool,
) -> None:
    del cursor, parameters, executemany
    with _REGISTRY_LOCK:
        state = _CONNECTION_LIFECYCLES.get(connection)
    if state is None:
        # The helper's own BEGIN IMMEDIATE runs before this Connection is
        # registered; it is the sole controlled textual transaction statement.
        return
    compiled = getattr(context, "compiled", None)
    clause = getattr(compiled, "statement", None)
    if isinstance(clause, _SQLALCHEMY_INTERNAL_TRANSACTION_CLAUSES):
        # High-level Connection transaction APIs already latch through the
        # savepoint/commit/rollback lifecycle events above. Only their concrete
        # internal clauses are exempt; public DDL/TextualSelect SQL is scanned.
        return
    control = _transaction_control_kind(statement)
    if control is None:
        return
    _invalidate_state(state, nested=control == "nested")
    raise SerializedUnitOfWorkError(
        "textual transaction-control SQL is not allowed in a serialized unit of work"
    )


@event.listens_for(Session, "after_transaction_create")
def _remember_transaction_create(
    session: Session, transaction: SessionTransaction
) -> None:
    state = _lifecycle(session)
    if transaction.nested:
        _invalidate(session, state, nested=True)
        return
    if transaction.parent is not None:
        return
    if state.phase == "starting" and not state.ever_used and state.root is None:
        state.root = ref(transaction)
        return
    _invalidate(session, state)


@event.listens_for(Session, "after_transaction_end")
def _remember_transaction_end(
    session: Session, transaction: SessionTransaction
) -> None:
    state = _known_lifecycle(session)
    if state is None or state.root is None:
        return
    if state.root() is transaction:
        _forget_connection(state)
        _invalidate(session, state)


def begin_immediate(session: Session) -> None:
    """Start the first and only serialized transaction for a fresh Session."""

    if not isinstance(session, Session):
        raise TypeError("serialized unit of work requires a Session")
    state = _known_lifecycle(session)
    if (
        session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or (
            state is not None
            and (state.phase != "unused" or state.ever_used or state.ever_nested)
        )
        or session.info.get(_STATE_KEY) is not None
    ):
        raise SerializedUnitOfWorkError(
            "serialized unit of work requires a fresh unused session"
        )
    state = _lifecycle(session)
    state.phase = "starting"
    session.info[_STATE_KEY] = "starting"
    try:
        session.execute(text("BEGIN IMMEDIATE"))
        transaction = session.get_transaction()
        connection = session.connection()
        connection_root = connection.get_transaction()
        if (
            transaction is None
            or not transaction.is_active
            or state.root is None
            or state.root() is not transaction
            or connection_root is None
            or not connection_root.is_active
        ):
            raise SerializedUnitOfWorkError(
                "serialized unit of work did not start an active transaction"
            )
        state.connection = ref(connection)
        state.connection_root = ref(connection_root)
        with _REGISTRY_LOCK:
            _CONNECTION_LIFECYCLES[connection] = state
        state.phase = "active"
        session.info[_STATE_KEY] = _SerializedMarker(transaction)
    except BaseException:
        _invalidate(session, state)
        raise


def require_serialized(session: Session) -> None:
    """Reject sessions not inside the exact transaction started above."""

    if not isinstance(session, Session):
        raise TypeError("serialized unit of work requires a Session")
    marker = session.info.get(_STATE_KEY)
    state = _known_lifecycle(session)
    transaction = session.get_transaction()
    connection = (
        state.connection()
        if state is not None and state.connection is not None
        else None
    )
    connection_root = (
        state.connection_root()
        if state is not None and state.connection_root is not None
        else None
    )
    if (
        state is None
        or state.phase != "active"
        or state.ever_used
        or state.ever_nested
        or state.root is None
        or state.root() is not transaction
        or not isinstance(marker, _SerializedMarker)
        or transaction is None
        or transaction is not marker.transaction
        or not transaction.is_active
        or session.in_nested_transaction()
        or connection is None
        or connection.closed
        or connection.invalidated
        or connection_root is None
        or not connection_root.is_active
        or connection.get_transaction() is not connection_root
        or not connection.in_transaction()
        or connection.in_nested_transaction()
        or not _sqlite_driver_root_is_active(connection)
    ):
        raise SerializedUnitOfWorkError(
            "caller session is not in an active serialized unit of work"
        )


def _transaction_control_kind(statement: object) -> str | None:
    if not isinstance(statement, str):
        return None
    for top_level_statement in _top_level_statements(statement):
        tokens = _leading_sql_tokens(top_level_statement, limit=3)
        if not tokens:
            continue
        first = tokens[0]
        if first in {"SAVEPOINT", "RELEASE"}:
            return "nested"
        if first == "ROLLBACK":
            remainder = tokens[1:]
            if remainder[:1] == ("TRANSACTION",):
                remainder = remainder[1:]
            return "nested" if remainder[:1] == ("TO",) else "root"
        if first in {"BEGIN", "COMMIT", "END"}:
            return "root"
    return None


def _top_level_statements(statement: str) -> tuple[str, ...]:
    statements: list[str] = []
    start = 0
    for index, character in enumerate(statement):
        if character != ";":
            continue
        candidate = statement[start : index + 1]
        if sqlite3.complete_statement(_sqlite_completion_view(candidate)):
            statements.append(candidate)
            start = index + 1
    statements.append(statement[start:])
    return tuple(statements)


def _sqlite_completion_view(statement: str) -> str:
    fragments: list[str] = []
    copy_start = 0
    index = 0
    length = len(statement)
    while index < length:
        if statement[index].isspace() or statement[index] == ";":
            index += 1
            continue
        if statement[index] == "\ufeff":
            fragments.append(statement[copy_start:index])
            copy_start = index + 1
            index += 1
            continue
        if statement.startswith("--", index):
            line_end = _line_comment_end(statement, index + 2)
            index = length if line_end is None else line_end
            continue
        if statement.startswith("/*", index):
            block_end = statement.find("*/", index + 2)
            index = length if block_end < 0 else block_end + 2
            continue
        break
    if not fragments:
        return statement
    fragments.append(statement[copy_start:])
    return "".join(fragments)


def _line_comment_end(statement: str, start: int) -> int | None:
    carriage_return = statement.find("\r", start)
    line_feed = statement.find("\n", start)
    endings = [
        position for position in (carriage_return, line_feed) if position >= 0
    ]
    return min(endings) + 1 if endings else None


def _leading_sql_tokens(statement: str, *, limit: int) -> tuple[str, ...]:
    tokens: list[str] = []
    index = 0
    length = len(statement)
    while index < length and len(tokens) < limit:
        while index < length and (
            statement[index].isspace() or statement[index] == "\ufeff"
        ):
            index += 1
        if statement.startswith("--", index):
            line_end = _line_comment_end(statement, index + 2)
            if line_end is None:
                break
            index = line_end
            continue
        if statement.startswith("/*", index):
            end = statement.find("*/", index + 2)
            if end < 0:
                break
            index = end + 2
            continue
        if index >= length or not (
            "A" <= statement[index] <= "Z"
            or "a" <= statement[index] <= "z"
            or statement[index] == "_"
        ):
            break
        start = index
        index += 1
        while index < length and (
            "A" <= statement[index] <= "Z"
            or "a" <= statement[index] <= "z"
            or "0" <= statement[index] <= "9"
            or statement[index] in {"_", "$"}
        ):
            index += 1
        tokens.append(statement[start:index].upper())
    return tuple(tokens)


def _sqlite_driver_root_is_active(connection: Connection) -> bool:
    if connection.dialect.name != "sqlite":
        return True
    try:
        driver_connection = connection.connection.driver_connection
        actual_state = driver_connection.in_transaction
    except (AttributeError, RuntimeError):
        return False
    return actual_state is True
