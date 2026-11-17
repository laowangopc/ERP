from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
from threading import Barrier, local

import pymupdf
import pytest
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from finance_receipts.ingest import service as service_module
from finance_receipts.ingest.service import IngestService
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import AuditEvent, Job, Receipt, ReceiptSource


MAX_FILE_BYTES = 25 * 1024 * 1024


def _write_pdf(path: Path, text: str, *, pages: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = pymupdf.open()
    try:
        for index in range(pages):
            page = document.new_page()
            page.insert_text((72, 72), f"{text}-{index}")
        document.save(path)
    finally:
        document.close()
    return path


def _service(runtime: Path, **service_options: object) -> tuple[IngestService, Path]:
    inbox = runtime / "inbox"
    data_root = runtime / "data"
    inbox.mkdir(parents=True)
    upgrade_database(data_root)
    engine = create_engine_for_root(data_root)
    return (
        IngestService(
            inbox=inbox,
            data_root=data_root,
            engine=engine,
            sleeper=lambda _: None,
            **service_options,
        ),
        inbox,
    )


def _count(service: IngestService, model: type[object]) -> int:
    with Session(service.engine) as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def test_tc_ing_001_stable_file_is_hashed_copied_and_persisted(
    tmp_path: Path,
) -> None:
    ingest, inbox = _service(tmp_path)
    sample = _write_pdf(inbox / "S26.pdf", "receipt-one")
    original = sample.read_bytes()

    result = ingest.accept(sample)

    digest = sha256(original).hexdigest()
    assert result.receipt is not None
    assert result.receipt.state == "EVIDENCE_STORED"
    assert result.receipt.sha256 == digest
    assert result.evidence_path is not None
    assert result.evidence_path.read_bytes() == original
    assert result.evidence_path.name == digest
    assert result.evidence_relative_path == f"evidence/sha256/{digest[:2]}/{digest[2:4]}/{digest}"
    assert sample.exists()
    assert sample.read_bytes() == original

    with Session(ingest.engine) as session:
        stored_source = session.get(ReceiptSource, result.source.id)
        stored_receipt = session.get(Receipt, result.receipt.id)
        jobs = session.scalars(select(Job)).all()
    assert stored_source is not None
    assert stored_source.receipt_id == result.receipt.id
    assert stored_source.state == "HASHED"
    assert stored_receipt is not None
    assert stored_receipt.sha256 == digest
    assert stored_receipt.byte_size == len(original)
    assert stored_receipt.state == "EVIDENCE_STORED"
    assert len(jobs) == 1
    assert result.receipt.id in jobs[0].idempotency_key
    assert jobs[0].operation == "OCR"
    assert jobs[0].status == "PENDING"


def test_same_occurrence_retry_returns_existing_source_and_result(
    tmp_path: Path,
) -> None:
    ingest, inbox = _service(tmp_path)
    sample = _write_pdf(inbox / "stable-occurrence.pdf", "one-occurrence")

    first = ingest.accept(sample)
    retried = ingest.accept(sample)

    assert retried.source.id == first.source.id
    assert retried.source.state == "HASHED"
    assert retried.receipt is not None
    assert first.receipt is not None
    assert retried.receipt.id == first.receipt.id
    assert _count(ingest, ReceiptSource) == 1
    assert _count(ingest, Receipt) == 1
    assert _count(ingest, Job) == 1


def test_in_place_same_identity_same_metadata_content_change_is_new_occurrence(
    tmp_path: Path,
) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / "in-place.pdf", "same-width")
    first = ingest.accept(source)
    before = source.stat()
    original = source.read_bytes()
    changed = original.replace(b"Written", b"written", 1)
    assert changed != original
    with source.open("r+b") as stream:
        stream.write(changed)
        stream.truncate()
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = source.stat()
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
    assert after.st_size == before.st_size
    assert after.st_mtime_ns == before.st_mtime_ns

    second = ingest.accept(source)

    assert first.receipt is not None
    assert second.receipt is not None
    assert second.source.id != first.source.id
    assert second.receipt.id != first.receipt.id
    assert second.receipt.sha256 != first.receipt.sha256
    assert _count(ingest, ReceiptSource) == 2
    assert _count(ingest, Receipt) == 2
    assert _count(ingest, Job) == 2
    assert ingest.count_evidence_objects() == 2


def _barrier_stat_reader(parties: int):
    barrier = Barrier(parties)
    per_thread = local()

    def read(path: Path) -> os.stat_result:
        result = os.stat(path)
        count = getattr(per_thread, "count", 0) + 1
        per_thread.count = count
        if count == 2:
            barrier.wait(timeout=10)
        return result

    return read


def test_concurrent_same_occurrence_converges_on_one_source_receipt_and_job(
    tmp_path: Path,
) -> None:
    ingest, inbox = _service(tmp_path, stat_reader=_barrier_stat_reader(2))
    source = _write_pdf(inbox / "concurrent.pdf", "same-occurrence")

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(ingest.accept, source) for _ in range(2)]
        results = [future.result(timeout=20) for future in futures]

    assert results[0].source.id == results[1].source.id
    assert results[0].receipt is not None
    assert results[1].receipt is not None
    assert results[0].receipt.id == results[1].receipt.id
    assert _count(ingest, ReceiptSource) == 1
    assert _count(ingest, Receipt) == 1
    assert _count(ingest, Job) == 1


def test_concurrent_distinct_occurrences_same_content_converge_on_duplicate(
    tmp_path: Path,
) -> None:
    ingest, inbox = _service(tmp_path, stat_reader=_barrier_stat_reader(2))
    source = _write_pdf(inbox / "concurrent-copy.pdf", "same-content")

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(ingest.accept, source, source_name="first.pdf")
        second = executor.submit(ingest.accept, source, source_name="second.pdf")
        results = [first.result(timeout=20), second.result(timeout=20)]

    assert {result.source.state for result in results} == {
        "HASHED",
        "DUPLICATE_HELD",
    }
    assert all(result.receipt is not None for result in results)
    assert len({result.receipt.id for result in results if result.receipt}) == 1
    assert _count(ingest, ReceiptSource) == 2
    assert _count(ingest, Receipt) == 1
    assert _count(ingest, Job) == 1
    assert ingest.count_evidence_objects() == 1


@pytest.mark.parametrize(
    ("extension", "image_format"), [("png", "PNG"), ("jpg", "JPEG")]
)
def test_valid_png_and_jpeg_are_stored_and_enqueued(
    tmp_path: Path, extension: str, image_format: str
) -> None:
    ingest, inbox = _service(tmp_path)
    source = inbox / f"receipt.{extension}"
    with Image.new("RGB", (32, 24), color=(20, 40, 60)) as image:
        image.save(source, format=image_format)

    result = ingest.accept(source)

    assert result.source.state == "HASHED"
    assert result.receipt is not None
    assert result.receipt.mime_type == f"image/{'jpeg' if extension == 'jpg' else 'png'}"
    assert result.evidence_path is not None
    assert result.evidence_path.read_bytes() == source.read_bytes()
    assert _count(ingest, Job) == 1


def test_twenty_page_pdf_boundary_is_accepted(tmp_path: Path) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / "twenty-pages.pdf", "boundary", pages=20)

    result = ingest.accept(source)

    assert result.source.state == "HASHED"
    assert result.receipt is not None
    assert _count(ingest, Job) == 1


def test_twenty_five_mib_boundary_is_accepted(tmp_path: Path) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / "exactly-25-mib.pdf", "boundary")
    with source.open("r+b") as stream:
        stream.seek(MAX_FILE_BYTES - 1)
        stream.write(b"\0")
    assert source.stat().st_size == MAX_FILE_BYTES

    result = ingest.accept(source)

    assert result.source.state == "HASHED"
    assert result.receipt is not None
    assert result.receipt.byte_size == MAX_FILE_BYTES
    assert _count(ingest, Job) == 1


@pytest.mark.parametrize(
    "source_name",
    [
        123,
        "nul\0name.pdf",
        "line\nfeed.pdf",
        "\x01control.pdf",
        "del\x7fname.pdf",
        "slash/name.pdf",
        "backslash\\name.pdf",
        " padded.pdf ",
        "a" * 261 + ".pdf",
        ("a" * 259) + " b",
    ],
)
def test_invalid_source_name_is_safely_persisted_as_rejected(
    tmp_path: Path, source_name: object
) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / "valid.pdf", "valid-source")

    result = ingest.accept(source, source_name=source_name)  # type: ignore[arg-type]

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert isinstance(result.source.source_name, str)
    assert result.source.source_name == result.source.source_name.strip()
    assert 0 < len(result.source.source_name) <= 260
    assert all(
        ord(character) >= 32 and ord(character) != 127
        for character in result.source.source_name
    )
    assert "/" not in result.source.source_name
    assert "\\" not in result.source.source_name
    assert _count(ingest, ReceiptSource) == 1
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1


def _operational_error(
    message: str,
    code: int,
    *,
    statement: str = "BEGIN IMMEDIATE",
    params: object = (),
) -> OperationalError:
    original = sqlite3.OperationalError(message)
    original.sqlite_errorcode = code
    return OperationalError(
        statement,
        params,
        original,
    )


def _busy_error(code: int = sqlite3.SQLITE_BUSY) -> OperationalError:
    return _operational_error("opaque transient failure", code)


def _unique_error(
    target: str,
    *,
    code: int = sqlite3.SQLITE_CONSTRAINT_UNIQUE,
    statement: str = "INSERT",
    params: object = (),
) -> IntegrityError:
    original = sqlite3.IntegrityError(f"UNIQUE constraint failed: {target}")
    original.sqlite_errorcode = code
    return IntegrityError(
        statement,
        params,
        original,
    )


def test_busy_retry_uses_fresh_sessions_and_succeeds_after_two_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest, _ = _service(tmp_path)
    attempts = 0
    session_ids: list[int] = []
    monkeypatch.setattr(service_module, "sleep", lambda _: None)

    def action(session: Session) -> str:
        nonlocal attempts
        attempts += 1
        session_ids.append(id(session))
        if attempts == 1:
            raise _busy_error(sqlite3.SQLITE_BUSY | (2 << 8))
        if attempts == 2:
            raise _busy_error(sqlite3.SQLITE_LOCKED | (1 << 8))
        return "winner"

    result = ingest._run_serialized(action)  # type: ignore[arg-type]

    assert result == "winner"
    assert attempts == 3
    assert len(set(session_ids)) == 3


def test_busy_retry_exhaustion_raises_stable_domain_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest, _ = _service(tmp_path)
    attempts = 0
    monkeypatch.setattr(service_module, "sleep", lambda _: None)

    def action(session: Session) -> str:
        nonlocal attempts
        attempts += 1
        raise _busy_error()

    expected = getattr(service_module, "IngestBusyError", RuntimeError)
    with pytest.raises(expected, match="database remained busy") as caught:
        ingest._run_serialized(action)  # type: ignore[arg-type]
    assert attempts == 3
    assert caught.value.__cause__ is None


def test_target_unique_conflict_retries_once_then_returns_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest, _ = _service(tmp_path)
    attempts = 0
    monkeypatch.setattr(service_module, "sleep", lambda _: None)

    def action(session: Session) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _unique_error("receipts.sha256, receipts.byte_size")
        return "verified-winner"

    result = ingest._run_serialized(action)  # type: ignore[arg-type]

    assert result == "verified-winner"
    assert attempts == 2


def test_target_unique_retry_requeries_and_verifies_real_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / "winner.pdf", "winner-content")
    winner = ingest.accept(source)
    assert winner.receipt is not None
    original_decide = ingest._decide_snapshot
    original_verify = ingest.evidence_store.verify
    attempts = 0
    verify_calls = 0
    sleeps: list[float] = []

    def conflict_once(*args: object, **kwargs: object):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _unique_error("receipts.sha256, receipts.byte_size")
        return original_decide(*args, **kwargs)

    def observed_verify(*args: object, **kwargs: object):
        nonlocal verify_calls
        verify_calls += 1
        return original_verify(*args, **kwargs)

    monkeypatch.setattr(ingest, "_decide_snapshot", conflict_once)
    monkeypatch.setattr(ingest.evidence_store, "verify", observed_verify)
    monkeypatch.setattr(service_module, "sleep", sleeps.append)

    result = ingest.accept(source, source_name="winner-copy.pdf")

    assert result.receipt is not None
    assert result.receipt.id == winner.receipt.id
    assert result.source.state == "DUPLICATE_HELD"
    assert attempts == 2
    assert sleeps == [0.05]
    assert verify_calls >= 1
    assert _count(ingest, ReceiptSource) == 2
    assert _count(ingest, Receipt) == 1
    assert _count(ingest, Job) == 1


def test_target_unique_retry_exhaustion_has_no_sqlalchemy_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest, _ = _service(tmp_path)
    attempts = 0
    monkeypatch.setattr(service_module, "sleep", lambda _: None)

    def action(session: Session) -> str:
        nonlocal attempts
        attempts += 1
        raise _unique_error("jobs.idempotency_key")

    expected = getattr(service_module, "IngestPersistenceError", RuntimeError)
    with pytest.raises(expected, match="did not converge") as caught:
        ingest._run_serialized(action)  # type: ignore[arg-type]
    assert attempts == 3
    assert caught.value.__cause__ is None


def test_non_busy_operational_error_fails_immediately_without_sqlalchemy_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest, _ = _service(tmp_path)
    attempts = 0
    monkeypatch.setattr(service_module, "sleep", lambda _: pytest.fail("slept"))

    def action(session: Session) -> str:
        nonlocal attempts
        attempts += 1
        raise _operational_error(
            "disk I/O error",
            sqlite3.SQLITE_IOERR,
            statement="SELECT 'database is busy'",
            params={"hint": "locked"},
        )

    expected = getattr(service_module, "IngestPersistenceError", RuntimeError)
    with pytest.raises(expected, match="non-convergent") as caught:
        ingest._run_serialized(action)  # type: ignore[arg-type]
    assert attempts == 1
    assert caught.value.__cause__ is None


@pytest.mark.parametrize(
    "target,code,statement,params",
    [
        (
            "receipt_sources.source_fingerprint_extra",
            sqlite3.SQLITE_CONSTRAINT_UNIQUE,
            "INSERT",
            (),
        ),
        (
            "audit_events.id",
            sqlite3.SQLITE_CONSTRAINT_UNIQUE,
            "receipt_sources.source_fingerprint",
            (),
        ),
        (
            "audit_events.id",
            sqlite3.SQLITE_CONSTRAINT_UNIQUE,
            "INSERT",
            {"target": "jobs.idempotency_key"},
        ),
        (
            "receipt_sources.source_fingerprint",
            sqlite3.SQLITE_CONSTRAINT,
            "INSERT",
            (),
        ),
    ],
)
def test_near_target_unique_text_never_retries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    code: int,
    statement: str,
    params: object,
) -> None:
    ingest, _ = _service(tmp_path)
    attempts = 0
    monkeypatch.setattr(service_module, "sleep", lambda _: pytest.fail("slept"))

    def action(session: Session) -> str:
        nonlocal attempts
        attempts += 1
        raise _unique_error(
            target,
            code=code,
            statement=statement,
            params=params,
        )

    expected = getattr(service_module, "IngestPersistenceError", RuntimeError)
    with pytest.raises(expected) as caught:
        ingest._run_serialized(action)  # type: ignore[arg-type]
    assert attempts == 1
    assert caught.value.__cause__ is None


def test_retry_sleep_runs_after_previous_session_context_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest, _ = _service(tmp_path)
    real_session = service_module.Session
    open_contexts = 0
    rollback_calls = 0
    attempts = 0

    class TrackingSessionContext:
        def __init__(self, engine: object) -> None:
            self.session = real_session(engine)
            original_rollback = self.session.rollback

            def tracked_rollback() -> None:
                nonlocal rollback_calls
                rollback_calls += 1
                original_rollback()

            self.session.rollback = tracked_rollback  # type: ignore[method-assign]

        def __enter__(self) -> Session:
            nonlocal open_contexts
            open_contexts += 1
            self.session.__enter__()
            return self.session

        def __getattr__(self, name: str):
            return getattr(self.session, name)

        def __exit__(self, *args: object) -> object:
            nonlocal open_contexts
            try:
                return self.session.__exit__(*args)
            finally:
                open_contexts -= 1

    def action(session: Session) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _busy_error()
        return "committed"

    def assert_closed_before_sleep(_: float) -> None:
        assert open_contexts == 0
        assert rollback_calls == 1

    monkeypatch.setattr(service_module, "Session", TrackingSessionContext)
    monkeypatch.setattr(service_module, "sleep", assert_closed_before_sleep)

    result = ingest._run_serialized(action)  # type: ignore[arg-type]

    assert result == "committed"
    assert attempts == 2
    assert open_contexts == 0
    assert rollback_calls == 1


def test_non_target_integrity_error_stops_immediately_as_domain_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest, _ = _service(tmp_path)
    attempts = 0
    monkeypatch.setattr(service_module, "sleep", lambda _: None)

    def action(session: Session) -> str:
        nonlocal attempts
        attempts += 1
        raise _unique_error("audit_events.id")

    expected = getattr(service_module, "IngestPersistenceError", RuntimeError)
    with pytest.raises(expected, match="non-convergent persistence failure") as caught:
        ingest._run_serialized(action)  # type: ignore[arg-type]
    assert attempts == 1
    assert caught.value.__cause__ is None


def test_tc_ing_002_exact_duplicate_keeps_source_only(
    tmp_path: Path,
) -> None:
    ingest, inbox = _service(tmp_path)
    sample = _write_pdf(inbox / "S26.pdf", "same-content")

    first = ingest.accept(sample)
    second = ingest.accept(sample, source_name="S26-copy.pdf")

    assert first.receipt is not None
    assert second.receipt is not None
    assert second.receipt.id == first.receipt.id
    assert second.source.state == "DUPLICATE_HELD"
    assert second.source.duplicate_of_receipt_id == first.receipt.id
    assert ingest.count_evidence_objects() == 1
    assert _count(ingest, Receipt) == 1
    assert _count(ingest, ReceiptSource) == 2
    assert _count(ingest, Job) == 1
    with Session(ingest.engine) as session:
        original = session.get(Receipt, first.receipt.id)
    assert original is not None
    assert original.state == "EVIDENCE_STORED"


def test_tc_ing_003_same_name_different_content_is_not_duplicate(
    tmp_path: Path,
) -> None:
    ingest, inbox = _service(tmp_path)
    first_path = _write_pdf(inbox / "first" / "receipt.pdf", "content-a")
    second_path = _write_pdf(inbox / "second" / "receipt.pdf", "content-b")

    first = ingest.accept(first_path)
    second = ingest.accept(second_path)

    assert first.receipt is not None
    assert second.receipt is not None
    assert first.receipt.sha256 != second.receipt.sha256
    assert _count(ingest, Receipt) == 2
    assert _count(ingest, Job) == 2
    assert ingest.count_evidence_objects() == 2


def test_tc_ing_004_bad_magic_and_oversize_never_enqueue_ocr(
    tmp_path: Path,
) -> None:
    ingest, inbox = _service(tmp_path)
    bad_magic = inbox / "masked.pdf"
    bad_magic.write_bytes(b"not a pdf")
    oversize = inbox / "oversize.pdf"
    with oversize.open("wb") as stream:
        stream.write(b"%PDF-1.7\n")
        stream.seek(MAX_FILE_BYTES)
        stream.write(b"x")

    first = ingest.accept(bad_magic)
    second = ingest.accept(oversize)

    assert first.source.state == "REJECTED_INPUT"
    assert second.source.state == "REJECTED_INPUT"
    assert first.receipt is None
    assert second.receipt is None
    assert _count(ingest, Job) == 0
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, AuditEvent) == 2
    assert bad_magic.read_bytes() == b"not a pdf"
    assert oversize.exists()
