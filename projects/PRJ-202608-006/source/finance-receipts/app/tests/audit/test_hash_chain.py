from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib
from threading import Barrier
import uuid

from PIL import Image
import pytest
from sqlalchemy import DDL, event, func, select, text
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditChainError, AuditStore, event_hash
from finance_receipts.ingest.service import IngestService
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import AuditEvent, Job, Receipt, ReceiptSource


NOW = datetime(2026, 8, 22, 1, 2, 3, 456789, tzinfo=timezone.utc)


def _store(tmp_path) -> AuditStore:
    data_root = tmp_path / "data"
    upgrade_database(data_root)
    return AuditStore(create_engine_for_root(data_root))


def _append(store: AuditStore, *, action: str, offset: int = 0) -> AuditEvent:
    return store.append(
        occurred_at=NOW + timedelta(seconds=offset),
        actor_type="system",
        actor_id=None,
        action=action,
        object_type="receipt",
        object_id=f"receipt-{offset}",
        before_version=None,
        after_version=1,
        result="ok",
        correlation_id=str(uuid.uuid4()),
    )


def _insert_disconnected_cycle(store: AuditStore) -> None:
    with store.engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO audit_events
                    (id, occurred_at, actor_type, actor_id, action, object_type,
                     object_id, before_version, after_version, result,
                     correlation_id, prev_hash, event_hash)
                VALUES
                    ('00000000-0000-4000-8000-000000000071',
                     '2026-08-22T01:02:11.000000Z', 'system', NULL,
                     'disconnected.one', 'receipt', 'receipt-71', NULL, NULL,
                     'ok', '00000000-0000-4000-8000-000000000081', :second, :first),
                    ('00000000-0000-4000-8000-000000000072',
                     '2026-08-22T01:02:12.000000Z', 'system', NULL,
                     'disconnected.two', 'receipt', 'receipt-72', NULL, NULL,
                     'ok', '00000000-0000-4000-8000-000000000082', :first, :second)
                """
            ),
            {"first": "7" * 64, "second": "8" * 64},
        )


def test_canonical_unicode_and_key_order_have_stable_literal_hash() -> None:
    left = {
        "occurred_at": "2026-08-22T01:02:03.456789Z",
        "id": "00000000-0000-4000-8000-000000000001",
        "action": "收据.入库",
    }
    right = {
        "action": "收据.入库",
        "id": "00000000-0000-4000-8000-000000000001",
        "occurred_at": "2026-08-22T01:02:03.456789Z",
    }

    assert event_hash("genesis", left) == event_hash("genesis", right)
    assert event_hash("genesis", left) == (
        "c0944f3f64d52194df63c23a07723eb8577e89b53cd821ed855cde3af93952d5"
    )


def test_tc_aud_001_appends_one_genesis_and_verifies_complete_chain(tmp_path) -> None:
    store = _store(tmp_path)
    first = _append(store, action="receipt.ingested")
    second = _append(store, action="ocr.requested", offset=1)

    result = store.verify()

    assert result.ok, result.errors
    assert first.prev_hash is None
    assert second.prev_hash == first.event_hash
    with Session(store.engine) as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 2


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("result", "changed"),
        ("action", "changed.action"),
        ("correlation_id", "00000000-0000-4000-8000-000000000099"),
        ("prev_hash", "f" * 64),
        ("event_hash", "e" * 64),
    ],
)
def test_tc_aud_002_detects_persisted_field_tampering(
    tmp_path, column: str, value: str
) -> None:
    store = _store(tmp_path)
    first = _append(store, action="receipt.ingested")
    second = _append(store, action="ocr.requested", offset=1)
    target = first if column == "prev_hash" else second
    with store.engine.begin() as connection:
        connection.execute(
            text(f"UPDATE audit_events SET {column} = :value WHERE id = :id"),
            {"value": value, "id": target.id},
        )

    assert not store.verify().ok


def test_verify_rejects_branch_cycle_orphan_and_covers_every_row(tmp_path) -> None:
    branch_store = _store(tmp_path / "branch")
    first = _append(branch_store, action="one")
    _append(branch_store, action="two", offset=1)
    third = _append(branch_store, action="three", offset=2)
    branch_body = {
        "id": third.id,
        "occurred_at": "2026-08-22T01:02:05.456789Z",
        "actor_type": "system",
        "actor_id": None,
        "action": "three",
        "object_type": "receipt",
        "object_id": "receipt-2",
        "before_version": None,
        "after_version": 1,
        "result": "ok",
        "correlation_id": third.correlation_id,
    }
    with branch_store.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE audit_events SET prev_hash=:prev, event_hash=:hash WHERE id=:id"
            ),
            {
                "prev": first.event_hash,
                "hash": event_hash(first.event_hash, branch_body),
                "id": third.id,
            },
        )
    branch_result = branch_store.verify()
    assert not branch_result.ok
    assert any("branch" in error for error in branch_result.errors)

    cycle_store = _store(tmp_path / "cycle")
    cycle_first = _append(cycle_store, action="one")
    cycle_second = _append(cycle_store, action="two", offset=1)
    with cycle_store.engine.begin() as connection:
        connection.execute(
            text("UPDATE audit_events SET prev_hash=:prev WHERE id=:id"),
            {"prev": cycle_second.event_hash, "id": cycle_first.id},
        )
        connection.execute(
            text("UPDATE audit_events SET prev_hash=:prev WHERE id=:id"),
            {"prev": cycle_first.event_hash, "id": cycle_second.id},
        )
    cycle_result = cycle_store.verify()
    assert not cycle_result.ok
    assert any("cycle" in error for error in cycle_result.errors)

    orphan_store = _store(tmp_path / "orphan")
    _append(orphan_store, action="one")
    fake_id = "00000000-0000-4000-8000-000000000099"
    correlation_id = "00000000-0000-4000-8000-000000000098"
    fake_body = {
        "id": fake_id,
        "occurred_at": "2026-08-22T01:02:09.000000Z",
        "actor_type": "system",
        "actor_id": None,
        "action": "fake.inserted",
        "object_type": "receipt",
        "object_id": "receipt-fake",
        "before_version": None,
        "after_version": None,
        "result": "ok",
        "correlation_id": correlation_id,
    }
    missing_parent = "d" * 64
    with orphan_store.engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO audit_events
                    (id, occurred_at, actor_type, actor_id, action, object_type,
                     object_id, before_version, after_version, result,
                     correlation_id, prev_hash, event_hash)
                VALUES
                    (:id, :occurred_at, 'system', NULL, 'fake.inserted', 'receipt',
                     'receipt-fake', NULL, NULL, 'ok', :correlation_id, :prev_hash,
                     :event_hash)
                """
            ),
            {
                "id": fake_id,
                "occurred_at": "2026-08-22T01:02:09.000000Z",
                "correlation_id": correlation_id,
                "prev_hash": missing_parent,
                "event_hash": event_hash(missing_parent, fake_body),
            },
        )
    orphan_result = orphan_store.verify()
    assert not orphan_result.ok
    assert any("orphan" in error or "cover" in error for error in orphan_result.errors)


def test_concurrent_standalone_appends_form_one_unbranched_chain(tmp_path) -> None:
    store = _store(tmp_path)
    barrier = Barrier(8)

    def append_after_barrier(index: int) -> AuditEvent:
        barrier.wait(timeout=10)
        return _append(store, action=f"event.{index}", offset=index)

    with ThreadPoolExecutor(max_workers=8) as executor:
        events = list(executor.map(append_after_barrier, range(8)))

    assert len({item.event_hash for item in events}) == 8
    verification = store.verify()
    assert verification.ok, verification.errors


def test_append_rejects_existing_disconnected_cycle_before_new_insert(tmp_path) -> None:
    store = _store(tmp_path)
    _append(store, action="healthy")
    _insert_disconnected_cycle(store)

    with pytest.raises(AuditChainError, match="invalid existing audit chain"):
        _append(store, action="must.not.append", offset=3)

    with Session(store.engine) as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 3


def test_append_rejects_duplicate_event_hash_even_with_one_apparent_head(
    tmp_path,
) -> None:
    store = _store(tmp_path)
    first = _append(store, action="one")
    _append(store, action="two", offset=1)
    with store.engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO audit_events
                    (id, occurred_at, actor_type, actor_id, action, object_type,
                     object_id, before_version, after_version, result,
                     correlation_id, prev_hash, event_hash)
                VALUES
                    ('00000000-0000-4000-8000-000000000073',
                     '2026-08-22T01:02:13.000000Z', 'system', NULL,
                     'duplicate.hash', 'receipt', 'receipt-73', NULL, NULL,
                     'ok', '00000000-0000-4000-8000-000000000083', NULL, :event_hash)
                """
            ),
            {"event_hash": first.event_hash},
        )

    with pytest.raises(AuditChainError, match="invalid existing audit chain"):
        _append(store, action="must.not.append", offset=4)

    with Session(store.engine) as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 3


def test_unmarked_or_deferred_caller_session_is_rejected_before_append(
    tmp_path,
) -> None:
    store = _store(tmp_path)
    with Session(store.engine) as fresh:
        with pytest.raises(RuntimeError, match="serialized"):
            store.append(
                session=fresh,
                action="unmarked",
                actor_type="system",
                object_type="receipt",
                object_id="receipt-unmarked",
                result="ok",
                correlation_id=str(uuid.uuid4()),
            )
        fresh.rollback()
    with Session(store.engine) as deferred:
        deferred.execute(text("SELECT 1"))
        with pytest.raises(RuntimeError, match="serialized"):
            store.append(
                session=deferred,
                action="deferred",
                actor_type="system",
                object_type="receipt",
                object_id="receipt-deferred",
                result="ok",
                correlation_id=str(uuid.uuid4()),
            )
        deferred.rollback()
    with Session(store.engine) as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0


@pytest.mark.parametrize("ending", ["commit", "rollback", "close"])
def test_serialized_marker_is_invalid_after_transaction_ends(
    tmp_path, ending: str
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    store = _store(tmp_path)
    with Session(store.engine) as session:
        uow.begin_immediate(session)
        getattr(session, ending)()
        with pytest.raises(RuntimeError, match="serialized"):
            uow.require_serialized(session)


def test_marked_caller_uow_atomically_appends_and_enqueues(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    store = _store(tmp_path)
    from finance_receipts.jobs.queue import JobQueue

    queue = JobQueue(store.engine)
    with Session(store.engine) as session:
        uow.begin_immediate(session)
        queue.enqueue(
            session=session,
            receipt_id="receipt-uow",
            operation="OCR",
            input_version="v1",
            provider_profile="fake",
            now=NOW,
        )
        store.append(
            session=session,
            occurred_at=NOW,
            actor_type="system",
            action="uow.appended",
            object_type="receipt",
            object_id="receipt-uow",
            result="ok",
            correlation_id=str(uuid.uuid4()),
        )
        session.commit()

    assert store.verify().ok
    with Session(store.engine) as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 1
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 1


def test_compiled_transaction_attempt_invalidates_before_audit_business_sql(
    tmp_path,
) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    store = _store(tmp_path)
    statements: list[str] = []
    with Session(store.engine) as session:
        uow.begin_immediate(session)
        with pytest.raises(RuntimeError, match="transaction-control"):
            session.execute(DDL("\ufeffSAVEPOINT audit_compiled"))

        def record_sql(*args: object) -> None:
            statements.append(str(args[2]))

        event.listen(store.engine, "before_cursor_execute", record_sql)
        try:
            with pytest.raises(RuntimeError, match="serialized"):
                store.append(
                    session=session,
                    occurred_at=NOW,
                    actor_type="system",
                    action="after.compiled.control",
                    object_type="receipt",
                    object_id="receipt-compiled-control",
                    result="ok",
                    correlation_id=str(uuid.uuid4()),
                )
        finally:
            event.remove(store.engine, "before_cursor_execute", record_sql)
            session.rollback()
    assert statements == []


def test_barriered_marked_caller_appends_form_one_chain(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    store = _store(tmp_path)
    barrier = Barrier(2)

    def append(index: int) -> str:
        with Session(store.engine) as session:
            barrier.wait(timeout=10)
            uow.begin_immediate(session)
            item = store.append(
                session=session,
                occurred_at=NOW + timedelta(seconds=index),
                actor_type="system",
                action=f"caller.{index}",
                object_type="receipt",
                object_id=f"receipt-{index}",
                result="ok",
                correlation_id=str(uuid.uuid4()),
            )
            session.commit()
            return item.id

    with ThreadPoolExecutor(max_workers=2) as executor:
        ids = list(executor.map(append, range(2)))

    assert len(set(ids)) == 2
    verification = store.verify()
    assert verification.ok, verification.errors


def test_standalone_append_starts_with_begin_immediate(tmp_path) -> None:
    store = _store(tmp_path)
    statements: list[str] = []

    def record_statement(*args: object) -> None:
        statements.append(str(args[2]).strip().upper())

    event.listen(store.engine, "before_cursor_execute", record_statement)
    try:
        _append(store, action="first.statement")
    finally:
        event.remove(store.engine, "before_cursor_execute", record_statement)

    assert statements[0] == "BEGIN IMMEDIATE"


@pytest.mark.parametrize(
    "payload",
    [
        {"provider": "fake"},
        {"api_token": "must-not-persist"},
        {"Raw_Text": "must-not-persist"},
        {"password_hint": "must-not-persist"},
    ],
)
def test_unknown_or_sensitive_mapping_key_is_rejected_with_zero_insert(
    tmp_path, payload: dict[str, object]
) -> None:
    store = _store(tmp_path)

    with pytest.raises(ValueError):
        store.append(
            action="receipt.ingested",
            payload=payload,
            actor_type="system",
            object_type="receipt",
            object_id="receipt-1",
            result="ok",
            correlation_id=str(uuid.uuid4()),
        )

    with Session(store.engine) as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("correlation_id", "NOT-A-UUID"),
        ("correlation_id", "A3BFC6F0-A7C4-4C9E-B3E7-76748EF76568"),
        ("actor_type", ""),
        ("actor_type", "a" * 33),
        ("action", "a" * 65),
        ("object_id", 123),
        ("before_version", True),
        ("occurred_at", datetime(2026, 8, 22)),
    ],
)
def test_fixed_audit_fields_are_strictly_validated(
    tmp_path, field: str, value: object
) -> None:
    store = _store(tmp_path)
    values: dict[str, object] = {
        "occurred_at": NOW,
        "actor_type": "system",
        "actor_id": None,
        "action": "receipt.ingested",
        "object_type": "receipt",
        "object_id": "receipt-1",
        "before_version": None,
        "after_version": 1,
        "result": "ok",
        "correlation_id": str(uuid.uuid4()),
    }
    values[field] = value

    with pytest.raises((TypeError, ValueError)):
        store.append(**values)


def test_caller_session_rollback_removes_event(tmp_path) -> None:
    uow = importlib.import_module("finance_receipts.persistence.uow")
    store = _store(tmp_path)
    with Session(store.engine) as session:
        uow.begin_immediate(session)
        _append_with_session = dict(
            occurred_at=NOW,
            actor_type="system",
            actor_id=None,
            action="rolled.back",
            object_type="receipt",
            object_id="receipt-1",
            before_version=None,
            after_version=None,
            result="ok",
            correlation_id=str(uuid.uuid4()),
            session=session,
        )
        store.append(**_append_with_session)
        session.rollback()

    assert store.verify().ok
    with Session(store.engine) as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 0


def test_task4_success_and_rejection_use_the_verified_chain_and_queue(tmp_path) -> None:
    data_root = tmp_path / "runtime" / "data"
    inbox = tmp_path / "runtime" / "inbox"
    inbox.mkdir(parents=True)
    upgrade_database(data_root)
    engine = create_engine_for_root(data_root)
    ingest = IngestService(
        inbox=inbox,
        data_root=data_root,
        engine=engine,
        sleeper=lambda _: None,
    )
    accepted = inbox / "accepted.png"
    Image.new("RGB", (4, 4), (1, 2, 3)).save(accepted, "PNG")
    rejected = inbox / "rejected.pdf"
    rejected.write_bytes(b"not a pdf")

    accepted_result = ingest.accept(accepted)
    rejected_result = ingest.accept(rejected)

    assert accepted_result.receipt is not None
    assert rejected_result.receipt is None
    with Session(engine) as session:
        events = session.scalars(select(AuditEvent)).all()
        actions = [item.action for item in events]
        success_correlations = {
            item.correlation_id
            for item in events
            if item.action in {"RECEIPT_INGESTED", "OCR_REQUESTED"}
        }
    assert actions.count("RECEIPT_INGESTED") == 1
    assert actions.count("OCR_REQUESTED") == 1
    assert actions.count("INGEST_REJECTED") == 1
    assert len(success_correlations) == 1
    verification = AuditStore(engine).verify()
    assert verification.ok, verification.errors


def test_task4_rolls_back_database_truth_when_existing_audit_graph_is_damaged(
    tmp_path,
) -> None:
    data_root = tmp_path / "runtime" / "data"
    inbox = tmp_path / "runtime" / "inbox"
    inbox.mkdir(parents=True)
    upgrade_database(data_root)
    engine = create_engine_for_root(data_root)
    store = AuditStore(engine)
    _append(store, action="healthy")
    _insert_disconnected_cycle(store)
    ingest = IngestService(
        inbox=inbox,
        data_root=data_root,
        engine=engine,
        sleeper=lambda _: None,
    )
    source = inbox / "damaged-chain.png"
    Image.new("RGB", (4, 4), (1, 2, 3)).save(source, "PNG")

    with pytest.raises(AuditChainError, match="invalid existing audit chain"):
        ingest.accept(source)

    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ReceiptSource)) == 0
        assert session.scalar(select(func.count()).select_from(Receipt)) == 0
        assert session.scalar(select(func.count()).select_from(Job)) == 0
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 3
    assert ingest.count_evidence_objects() == 1
