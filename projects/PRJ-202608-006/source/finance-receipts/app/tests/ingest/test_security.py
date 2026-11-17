from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pymupdf
import pytest
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finance_receipts.ingest import evidence_store as evidence_store_module
from finance_receipts.ingest import file_validation as file_validation_module
from finance_receipts.ingest import service as service_module
from finance_receipts.ingest.evidence_store import (
    EvidenceIntegrityError,
    relative_evidence_path,
    store_verified,
)
from finance_receipts.ingest.file_validation import (
    RejectedInputError,
    prepare_stable_source,
    validate_staged_stream,
)
from finance_receipts.ingest.service import IngestService
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import AuditEvent, Job, Receipt, ReceiptSource


MAX_FILE_BYTES = 25 * 1024 * 1024


def _write_pdf(path: Path, *, pages: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = pymupdf.open()
    try:
        for index in range(pages):
            page = document.new_page()
            page.insert_text((72, 72), f"page-{index}")
        document.save(path)
    finally:
        document.close()
    return path


def _service(
    runtime: Path,
    *,
    stat_reader=os.stat,
    sleeper=lambda _: None,
    **service_options: object,
) -> tuple[IngestService, Path]:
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
            sleeper=sleeper,
            stat_reader=stat_reader,
            **service_options,
        ),
        inbox,
    )


def _count(service: IngestService, model: type[object]) -> int:
    with Session(service.engine) as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def _create_junction(link: Path, target: Path) -> None:
    completed = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode != 0:
        pytest.fail(
            "junction creation failed: "
            f"stdout={completed.stdout!r}, stderr={completed.stderr!r}"
        )


class _CloseFailingFile:
    def __init__(self, wrapped: object) -> None:
        self._wrapped = wrapped

    def __getattr__(self, name: str):
        return getattr(self._wrapped, name)

    def __enter__(self):
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        self._wrapped.close()
        raise OSError("simulated close failure")


class _FailingStream:
    def __init__(self, wrapped: object, failing_method: str) -> None:
        self._wrapped = wrapped
        self._failing_method = failing_method

    def __getattr__(self, name: str):
        return getattr(self._wrapped, name)

    def read(self, size: int = -1) -> bytes:
        if self._failing_method == "read":
            raise OSError("simulated staging read failure")
        return self._wrapped.read(size)

    def readline(self, size: int = -1) -> bytes:
        if self._failing_method == "readline":
            raise OSError("simulated staging readline failure")
        return self._wrapped.readline(size)

    def seek(self, offset: int, whence: int = 0) -> int:
        if self._failing_method == "seek":
            raise OSError("simulated staging seek failure")
        return self._wrapped.seek(offset, whence)

    def tell(self) -> int:
        if self._failing_method == "tell":
            raise OSError("simulated staging tell failure")
        return self._wrapped.tell()

    def close(self) -> None:
        self._wrapped.close()


class _ReadSizeSpy(BytesIO):
    def __init__(self, payload: bytes) -> None:
        super().__init__(payload)
        self.read_sizes: list[int] = []
        self.returned_sizes: list[int] = []

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        payload = super().read(size)
        self.returned_sizes.append(len(payload))
        return payload


def _corrupt_image_bytes(image_format: str) -> bytes:
    stream = BytesIO()
    Image.new("RGB", (10, 10), (1, 2, 3)).save(stream, image_format)
    payload = stream.getvalue()
    trim = 9 if image_format == "PNG" else 1
    return payload[:-trim]


@pytest.mark.parametrize("outside_name", ["outside.pdf", "../outside.pdf"])
def test_path_escape_and_traversal_are_rejected(
    tmp_path: Path, outside_name: str
) -> None:
    ingest, inbox = _service(tmp_path)
    outside = _write_pdf(tmp_path / "outside.pdf")
    candidate = outside if outside_name == "outside.pdf" else inbox / outside_name

    result = ingest.accept(candidate)

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1
    assert outside.exists()


def test_symlink_escape_is_rejected(tmp_path: Path) -> None:
    ingest, inbox = _service(tmp_path)
    outside = _write_pdf(tmp_path / "outside.pdf")
    link = inbox / "linked.pdf"
    try:
        link.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    result = ingest.accept(link)

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert _count(ingest, Job) == 0
    assert outside.exists()
    assert link.is_symlink()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junction regression")
def test_parent_junction_swap_to_outside_is_rejected(tmp_path: Path) -> None:
    ingest_root = tmp_path / "runtime"
    inbox = ingest_root / "inbox"
    safe_directory = inbox / "safe-target"
    outside_directory = ingest_root / "outside-target"
    safe_directory.mkdir(parents=True)
    outside_directory.mkdir(parents=True)
    safe_file = _write_pdf(safe_directory / "receipt.pdf")
    outside_file = _write_pdf(outside_directory / "receipt.pdf")
    assert safe_file.stat().st_size == outside_file.stat().st_size

    data_root = ingest_root / "data"
    junction = inbox / "portal"
    _create_junction(junction, safe_directory)
    upgrade_database(data_root)
    engine = create_engine_for_root(data_root)
    stat_calls = 0

    def swap_after_stability(path: Path) -> os.stat_result:
        nonlocal stat_calls
        result = os.stat(path)
        stat_calls += 1
        if stat_calls == 2:
            os.rmdir(junction)
            _create_junction(junction, outside_directory)
        return result

    ingest = IngestService(
        inbox=inbox,
        data_root=data_root,
        engine=engine,
        sleeper=lambda _: None,
        stat_reader=swap_after_stability,
    )
    try:
        result = ingest.accept(junction / "receipt.pdf")
    finally:
        if junction.is_junction():
            os.rmdir(junction)

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert safe_file.exists()
    assert outside_file.exists()


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("image.png", b"\xff\xd8\xff\xe0not-really-png"),
        ("image.jpg", b"\x89PNG\r\n\x1a\nnot-really-jpeg"),
        ("document.pdf", b"\x89PNG\r\n\x1a\nnot-really-pdf"),
    ],
)
def test_extension_and_magic_mismatch_is_rejected(
    tmp_path: Path, name: str, payload: bytes
) -> None:
    ingest, inbox = _service(tmp_path)
    source = inbox / name
    source.write_bytes(payload)

    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert _count(ingest, Job) == 0
    assert source.read_bytes() == payload


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("broken.pdf", b"%PDF-1.7\nthis is truncated"),
        ("broken.png", b"\x89PNG\r\n\x1a\nthis is truncated"),
        ("broken.jpg", b"\xff\xd8\xff\xe0this is truncated"),
    ],
)
def test_corrupt_document_that_matches_magic_is_rejected(
    tmp_path: Path, name: str, payload: bytes
) -> None:
    ingest, inbox = _service(tmp_path)
    source = inbox / name
    source.write_bytes(payload)

    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert _count(ingest, Job) == 0
    assert _count(ingest, Receipt) == 0


def test_pdf_over_twenty_pages_is_rejected(tmp_path: Path) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / "twenty-one-pages.pdf", pages=21)

    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert _count(ingest, Job) == 0
    assert source.exists()


def test_image_over_forty_megapixels_is_rejected(tmp_path: Path) -> None:
    ingest, inbox = _service(tmp_path)
    source = inbox / "too-many-pixels.png"
    image = Image.new("1", (6325, 6325))
    try:
        image.save(source, format="PNG")
    finally:
        image.close()

    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert _count(ingest, Job) == 0
    assert source.exists()


def test_unstable_file_is_rejected_without_sleeping_or_queueing(
    tmp_path: Path,
) -> None:
    sleep_calls: list[float] = []
    calls = iter(
        [
            SimpleNamespace(st_dev=1, st_ino=2, st_size=100, st_mtime_ns=1),
            SimpleNamespace(st_dev=1, st_ino=2, st_size=101, st_mtime_ns=2),
        ]
    )
    ingest, inbox = _service(
        tmp_path,
        stat_reader=lambda _: next(calls),
        sleeper=sleep_calls.append,
    )
    source = _write_pdf(inbox / "changing.pdf")
    original = source.read_bytes()

    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert _count(ingest, Job) == 0
    assert _count(ingest, Receipt) == 0
    assert source.read_bytes() == original
    assert sleep_calls == [2.0]
    with Session(ingest.engine) as session:
        audit = session.scalar(select(AuditEvent))
    assert audit is not None
    assert audit.action == "INGEST_REJECTED"
    assert audit.result == "REJECTED_INPUT"


def test_source_open_error_after_validation_is_persistently_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / "permission-race.pdf")
    original_open = Path.open

    def fail_source_open(path: Path, *args: object, **kwargs: object):
        mode = args[0] if args else kwargs.get("mode", "r")
        if path == source and mode == "rb":
            raise PermissionError("simulated source read denial")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_source_open)

    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert _count(ingest, ReceiptSource) == 1
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1
    assert source.exists()
    staging = ingest.data_root / "evidence" / ".staging"
    assert not staging.exists() or not list(staging.glob("*.tmp"))


@pytest.mark.parametrize(
    "image_format,extension",
    [("PNG", ".png"), ("JPEG", ".jpg")],
)
def test_pillow_plain_oserror_is_classified_as_rejected_content(
    tmp_path: Path,
    image_format: str,
    extension: str,
) -> None:
    payload = _corrupt_image_bytes(image_format)
    with pytest.raises(RejectedInputError) as caught:
        validate_staged_stream(
            BytesIO(payload),
            extension=extension,
            byte_size=len(payload),
        )
    assert type(caught.value.__cause__) is OSError

    ingest, inbox = _service(tmp_path)
    source = inbox / f"corrupt{extension}"
    source.write_bytes(payload)
    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert _count(ingest, ReceiptSource) == 1
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1


@pytest.mark.parametrize("failing_method", ["read", "seek"])
def test_staging_stream_io_failure_has_infrastructure_classification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing_method: str,
) -> None:
    expected_stream_error = getattr(
        file_validation_module,
        "StagingStreamError",
        RuntimeError,
    )
    payload = _corrupt_image_bytes("PNG")
    with pytest.raises(expected_stream_error) as direct_error:
        validate_staged_stream(
            _FailingStream(BytesIO(payload), failing_method),
            extension=".png",
            byte_size=len(payload),
        )
    assert type(direct_error.value.__cause__) is OSError

    ingest, inbox = _service(tmp_path)
    source = inbox / "valid.png"
    Image.new("RGB", (4, 4), (1, 2, 3)).save(source, "PNG")
    stable = prepare_stable_source(
        source,
        inbox,
        source_name=source.name,
        sleeper=lambda _: None,
        stat_reader=os.stat,
    )
    snapshot = ingest.evidence_store.capture(stable)
    original_open = Path.open

    def fail_validation_io(path: Path, *args: object, **kwargs: object):
        stream = original_open(path, *args, **kwargs)
        mode = args[0] if args else kwargs.get("mode", "r")
        if path == snapshot.path and mode == "rb":
            return _FailingStream(stream, failing_method)
        return stream

    monkeypatch.setattr(Path, "open", fail_validation_io)
    try:
        with pytest.raises(EvidenceIntegrityError) as caught:
            ingest.evidence_store.validate_format(snapshot, ".png")
        assert isinstance(caught.value.__cause__, expected_stream_error)
    finally:
        monkeypatch.setattr(Path, "open", original_open)
        ingest.evidence_store.cleanup(snapshot)


@pytest.mark.parametrize("failing_method", ["readline", "tell"])
def test_declared_staging_stream_methods_map_to_evidence_integrity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing_method: str,
) -> None:
    stream_error = file_validation_module.StagingStreamError
    guard_type = getattr(file_validation_module, "_StagingStreamGuard")
    direct_guard = guard_type(
        _FailingStream(BytesIO(b"probe\n"), failing_method)
    )
    direct_method = getattr(direct_guard, failing_method)
    with pytest.raises(stream_error) as direct_error:
        direct_method()
    assert type(direct_error.value.__cause__) is OSError

    ingest, inbox = _service(tmp_path)
    source = inbox / f"{failing_method}.png"
    Image.new("RGB", (4, 4), (1, 2, 3)).save(source, "PNG")
    stable = prepare_stable_source(
        source,
        inbox,
        source_name=source.name,
        sleeper=lambda _: None,
        stat_reader=os.stat,
    )
    snapshot = ingest.evidence_store.capture(stable)

    def invoke_declared_method(stream: object, **_: object) -> str:
        guarded = guard_type(_FailingStream(stream, failing_method))
        getattr(guarded, failing_method)()
        return "image/png"

    monkeypatch.setattr(
        evidence_store_module,
        "validate_staged_stream",
        invoke_declared_method,
    )
    try:
        with pytest.raises(EvidenceIntegrityError) as caught:
            ingest.evidence_store.validate_format(snapshot, ".png")
        assert isinstance(caught.value.__cause__, stream_error)
    finally:
        ingest.evidence_store.cleanup(snapshot)


@pytest.mark.parametrize("failing_method", ["read", "seek"])
def test_staging_stream_io_failure_is_persistently_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing_method: str,
) -> None:
    ingest, inbox = _service(tmp_path)
    source = inbox / f"{failing_method}-failure.png"
    Image.new("RGB", (4, 4), (1, 2, 3)).save(source, "PNG")
    original_open = Path.open
    staging_reads = 0

    def fail_second_staging_read(path: Path, *args: object, **kwargs: object):
        nonlocal staging_reads
        stream = original_open(path, *args, **kwargs)
        mode = args[0] if args else kwargs.get("mode", "r")
        if ".staging" in path.parts and mode == "rb":
            staging_reads += 1
            if staging_reads == 2:
                return _FailingStream(stream, failing_method)
        return stream

    monkeypatch.setattr(Path, "open", fail_second_staging_read)
    result = ingest.accept(source)

    assert staging_reads == 2
    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert _count(ingest, ReceiptSource) == 1
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1


def test_format_validation_rb_close_error_is_evidence_integrity_and_persisted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ingest, inbox = _service(tmp_path)
    source = inbox / "validation-close.png"
    Image.new("RGB", (4, 4), (1, 2, 3)).save(source, "PNG")
    stable = prepare_stable_source(
        source,
        inbox,
        source_name=source.name,
        sleeper=lambda _: None,
        stat_reader=os.stat,
    )
    snapshot = ingest.evidence_store.capture(stable)
    original_open = Path.open

    def fail_direct_close(path: Path, *args: object, **kwargs: object):
        stream = original_open(path, *args, **kwargs)
        mode = args[0] if args else kwargs.get("mode", "r")
        if path == snapshot.path and mode == "rb":
            return _CloseFailingFile(stream)
        return stream

    monkeypatch.setattr(Path, "open", fail_direct_close)
    try:
        with pytest.raises(EvidenceIntegrityError) as caught:
            ingest.evidence_store.validate_format(snapshot, ".png")
        assert type(caught.value.__cause__) is OSError
    finally:
        monkeypatch.setattr(Path, "open", original_open)
        ingest.evidence_store.cleanup(snapshot)

    staging_rb_opens = 0

    def fail_service_validation_close(
        path: Path, *args: object, **kwargs: object
    ):
        nonlocal staging_rb_opens
        stream = original_open(path, *args, **kwargs)
        mode = args[0] if args else kwargs.get("mode", "r")
        if ".staging" in path.parts and mode == "rb":
            staging_rb_opens += 1
            if staging_rb_opens == 2:
                return _CloseFailingFile(stream)
        return stream

    monkeypatch.setattr(Path, "open", fail_service_validation_close)
    result = ingest.accept(source, source_name="validation-close-service.png")

    assert staging_rb_opens == 2
    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert source.exists()
    assert _count(ingest, ReceiptSource) == 1
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1
    staging = ingest.data_root / "evidence" / ".staging"
    assert not list(staging.glob("*.tmp"))


def test_pdf_decoder_never_requests_more_than_the_hard_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_pdf(tmp_path / "bounded.pdf")
    payload = source.read_bytes()
    payload += b"\0" * (MAX_FILE_BYTES - len(payload))
    stream = _ReadSizeSpy(payload)
    opened_payload_lengths: list[int] = []
    original_pdf_open = file_validation_module.pymupdf.open

    def observed_pdf_open(*args: object, **kwargs: object):
        opened_payload = kwargs.get("stream")
        assert isinstance(opened_payload, bytes)
        opened_payload_lengths.append(len(opened_payload))
        return original_pdf_open(*args, **kwargs)

    monkeypatch.setattr(file_validation_module.pymupdf, "open", observed_pdf_open)

    mime_type = validate_staged_stream(
        stream,
        extension=".pdf",
        byte_size=MAX_FILE_BYTES,
    )

    assert mime_type == "application/pdf"
    assert opened_payload_lengths == [MAX_FILE_BYTES]
    assert sum(stream.returned_sizes) == MAX_FILE_BYTES
    remaining_budget = MAX_FILE_BYTES
    for requested, returned in zip(stream.read_sizes, stream.returned_sizes):
        assert 0 <= requested <= remaining_budget
        assert 0 <= returned <= requested
        remaining_budget -= returned
    assert remaining_budget == 0


def test_pdf_early_eof_is_evidence_integrity_and_persistently_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / "short.pdf")
    original = source.read_bytes()
    stable = prepare_stable_source(
        source,
        inbox,
        source_name=source.name,
        sleeper=lambda _: None,
        stat_reader=os.stat,
    )
    snapshot = ingest.evidence_store.capture(stable)
    declared = replace(snapshot, byte_size=snapshot.byte_size + 32)
    try:
        with pytest.raises(EvidenceIntegrityError) as caught:
            ingest.evidence_store.validate_format(declared, ".pdf")
        assert isinstance(
            caught.value.__cause__,
            file_validation_module.StagingStreamError,
        )
    finally:
        ingest.evidence_store.cleanup(snapshot)

    original_capture = ingest.evidence_store.capture

    def declare_larger_snapshot(stable_source: object):
        captured = original_capture(stable_source)
        return replace(captured, byte_size=captured.byte_size + 32)

    monkeypatch.setattr(
        ingest.evidence_store,
        "capture",
        declare_larger_snapshot,
    )
    result = ingest.accept(source, source_name="short-service.pdf")

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert source.read_bytes() == original
    assert _count(ingest, ReceiptSource) == 1
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junction regression")
@pytest.mark.parametrize("junction_component", ["evidence", ".staging", "sha256"])
def test_data_root_evidence_reparse_components_fail_closed(
    tmp_path: Path, junction_component: str
) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / f"{junction_component}.pdf")
    outside = tmp_path / f"outside-{junction_component}"
    outside.mkdir()
    evidence = ingest.data_root / "evidence"
    if junction_component == "evidence":
        link = evidence
    else:
        evidence.mkdir()
        link = evidence / junction_component
    _create_junction(link, outside)
    try:
        result = ingest.accept(source)
    finally:
        if link.is_junction():
            os.rmdir(link)

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert _count(ingest, ReceiptSource) == 1
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1
    assert list(outside.iterdir()) == []
    assert source.exists()


def test_staging_leaf_swap_cannot_validate_different_inode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    store = evidence_store_module.EvidenceStore(data_root)
    ingest, inbox = _service(tmp_path, evidence_store=store)
    source = inbox / "invalid.pdf"
    invalid = b"not a PDF despite its extension"
    source.write_bytes(invalid)
    valid_leaf = _write_pdf(tmp_path / "valid-leaf.pdf")
    swap_state: dict[str, Path | bool] = {"active": False}

    def swap_in(path: Path) -> None:
        if swap_state["active"]:
            return
        held = path.with_name(f"{path.name}.held-invalid")
        os.replace(path, held)
        os.replace(valid_leaf, path)
        swap_state.update(active=True, held=held, snapshot=path)

    def restore() -> None:
        if not swap_state["active"]:
            return
        path = swap_state["snapshot"]
        held = swap_state["held"]
        assert isinstance(path, Path)
        assert isinstance(held, Path)
        os.replace(path, valid_leaf)
        os.replace(held, path)
        swap_state["active"] = False

    def validation_hook(stage: str, snapshot: object) -> None:
        path = getattr(snapshot, "path")
        if stage == "after_open":
            swap_in(path)
        elif stage == "before_close":
            restore()

    store._validation_hook = validation_hook
    old_validator = getattr(service_module, "validate_staged_file", None)
    if old_validator is not None:
        def swapped_old_validator(path: Path, **kwargs: object) -> str:
            swap_in(path)
            try:
                return old_validator(path, **kwargs)
            finally:
                restore()

        monkeypatch.setattr(service_module, "validate_staged_file", swapped_old_validator)

    result = ingest.accept(source)

    restore()
    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert source.read_bytes() == invalid
    assert valid_leaf.exists()
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows reparse attribute")
def test_windows_generic_reparse_attribute_detects_junction(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    junction = tmp_path / "junction"
    _create_junction(junction, target)
    try:
        detector = getattr(
            evidence_store_module,
            "_has_windows_reparse_attribute",
        )
        assert detector(junction) is True
    finally:
        if junction.is_junction():
            os.rmdir(junction)


@pytest.mark.parametrize("failing_close", ["source", "staging"])
def test_close_io_error_is_persistently_rejected_without_staging_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing_close: str,
) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / f"{failing_close}-close.pdf")
    original_open = Path.open
    wrapped_once = False

    def fail_close(path: Path, *args: object, **kwargs: object):
        nonlocal wrapped_once
        stream = original_open(path, *args, **kwargs)
        mode = args[0] if args else kwargs.get("mode", "r")
        is_source = failing_close == "source" and path == source and mode == "rb"
        is_staging = (
            failing_close == "staging"
            and ".staging" in path.parts
            and mode == "xb"
        )
        if not wrapped_once and (is_source or is_staging):
            wrapped_once = True
            return _CloseFailingFile(stream)
        return stream

    monkeypatch.setattr(Path, "open", fail_close)

    result = ingest.accept(source)

    assert wrapped_once is True
    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert source.exists()
    assert _count(ingest, ReceiptSource) == 1
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1
    staging = ingest.data_root / "evidence" / ".staging"
    assert not staging.exists() or not list(staging.glob("*.tmp"))


def test_same_size_same_mtime_path_exchange_is_rejected(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    inbox = runtime / "inbox"
    data_root = runtime / "data"
    inbox.mkdir(parents=True)
    source = _write_pdf(inbox / "receipt.pdf")
    replacement = runtime / "replacement.pdf"
    original_bytes = source.read_bytes()
    replacement_bytes = original_bytes.replace(b"Written", b"written", 1)
    assert replacement_bytes != original_bytes
    replacement.write_bytes(replacement_bytes)
    assert source.stat().st_size == replacement.stat().st_size
    original_stat = source.stat()
    original_identity = (original_stat.st_dev, original_stat.st_ino)
    stat_calls = 0

    def exchange_after_stability(path: Path) -> os.stat_result:
        nonlocal stat_calls
        result = os.stat(path)
        stat_calls += 1
        if stat_calls == 2:
            os.replace(replacement, source)
            os.utime(
                source,
                ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns),
            )
            exchanged = source.stat()
            assert (exchanged.st_dev, exchanged.st_ino) != original_identity
            assert exchanged.st_size == result.st_size
            assert exchanged.st_mtime_ns == result.st_mtime_ns
        return result

    upgrade_database(data_root)
    ingest = IngestService(
        inbox=inbox,
        data_root=data_root,
        engine=create_engine_for_root(data_root),
        sleeper=lambda _: None,
        stat_reader=exchange_after_stability,
    )

    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1


def test_twenty_five_mib_limit_is_hard_and_source_is_preserved(
    tmp_path: Path,
) -> None:
    ingest, inbox = _service(tmp_path)
    source = inbox / "too-large.pdf"
    with source.open("wb") as stream:
        stream.write(b"%PDF-1.7\n")
        stream.seek(MAX_FILE_BYTES)
        stream.write(b"x")

    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert source.stat().st_size == MAX_FILE_BYTES + 1
    assert _count(ingest, Job) == 0


def test_existing_evidence_hash_mismatch_fails_closed_without_touching_source(
    tmp_path: Path,
) -> None:
    data_root = tmp_path / "data"
    source = tmp_path / "source.pdf"
    payload = b"immutable source"
    source.write_bytes(payload)
    digest = sha256(payload).hexdigest()
    relative = relative_evidence_path(digest)
    target = data_root / relative
    target.parent.mkdir(parents=True)
    target.write_bytes(b"corrupt existing object")

    with pytest.raises(EvidenceIntegrityError, match="existing evidence hash mismatch"):
        store_verified(source, data_root, digest)

    assert source.read_bytes() == payload
    assert target.read_bytes() == b"corrupt existing object"
    assert not list(target.parent.glob(f".{digest}.*.tmp"))


def test_duplicate_with_corrupt_existing_evidence_is_persistently_rejected(
    tmp_path: Path,
) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / "original.pdf")
    first = ingest.accept(source)
    assert first.evidence_path is not None
    first.evidence_path.write_bytes(b"tampered evidence")

    duplicate = ingest.accept(source, source_name="copy.pdf")

    assert duplicate.source.state == "REJECTED_INPUT"
    assert duplicate.receipt is None
    assert _count(ingest, ReceiptSource) == 2
    assert _count(ingest, Receipt) == 1
    assert _count(ingest, Job) == 1
    assert _count(ingest, AuditEvent) == 3


def test_corrupt_target_without_receipt_is_persistently_rejected(
    tmp_path: Path,
) -> None:
    ingest, inbox = _service(tmp_path)
    source = _write_pdf(inbox / "new.pdf")
    digest = sha256(source.read_bytes()).hexdigest()
    target = ingest.data_root / relative_evidence_path(digest)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"untracked corrupt target")

    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert target.read_bytes() == b"untracked corrupt target"
    assert _count(ingest, ReceiptSource) == 1
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1


def test_racing_mismatched_target_is_never_clobbered_or_committed(
    tmp_path: Path,
) -> None:
    data_root = tmp_path / "data"
    racer_bytes = b"racing writer bytes"

    def create_racing_target(target: Path) -> None:
        target.write_bytes(racer_bytes)

    store_type = getattr(evidence_store_module, "EvidenceStore")
    store = store_type(data_root, before_publish=create_racing_target)
    ingest, inbox = _service(tmp_path, evidence_store=store)
    source = _write_pdf(inbox / "race.pdf")
    digest = sha256(source.read_bytes()).hexdigest()
    target = data_root / relative_evidence_path(digest)

    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert target.read_bytes() == racer_bytes
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1


def test_pillow_decompression_bomb_is_persistently_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest, inbox = _service(tmp_path)
    source = inbox / "small-but-over-test-threshold.png"
    with Image.new("RGB", (11, 11), color="white") as image:
        image.save(source, format="PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 50)

    result = ingest.accept(source)

    assert result.source.state == "REJECTED_INPUT"
    assert result.receipt is None
    assert _count(ingest, Receipt) == 0
    assert _count(ingest, Job) == 0
    assert _count(ingest, AuditEvent) == 1


def test_exact_forty_megapixel_image_boundary_is_accepted(tmp_path: Path) -> None:
    ingest, inbox = _service(tmp_path)
    source = inbox / "exactly-forty-megapixels.png"
    with Image.new("1", (8000, 5000)) as image:
        image.save(source, format="PNG")

    result = ingest.accept(source)

    assert result.source.state == "HASHED"
    assert result.receipt is not None
    assert _count(ingest, Job) == 1


def test_evidence_path_is_controlled_posix_relative_path() -> None:
    digest = "abcdef" + "0" * 58

    relative = relative_evidence_path(digest)

    assert not relative.is_absolute()
    assert relative.as_posix() == f"evidence/sha256/ab/cd/{digest}"
    assert ".." not in relative.parts
