import os
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Protocol

import pymupdf
from PIL import Image, UnidentifiedImageError


MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_PDF_PAGES = 20
MAX_IMAGE_PIXELS = 40_000_000
STABILITY_INTERVAL_SECONDS = 2.0

_MIME_BY_EXTENSION = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


class StatResult(Protocol):
    st_dev: int
    st_ino: int
    st_size: int
    st_mtime_ns: int


class RejectedInputError(ValueError):
    pass


class StagingStreamError(OSError):
    """A staging handle operation failed independently of decoder content."""


class _StagingStreamGuard:
    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream

    def __getattr__(self, name: str):
        return getattr(self._stream, name)

    def read(self, size: int = -1) -> bytes:
        try:
            return self._stream.read(size)
        except OSError as exc:
            raise StagingStreamError("staging stream read failed") from exc

    def readline(self, size: int = -1) -> bytes:
        try:
            return self._stream.readline(size)
        except OSError as exc:
            raise StagingStreamError("staging stream readline failed") from exc

    def seek(self, offset: int, whence: int = 0) -> int:
        try:
            return self._stream.seek(offset, whence)
        except OSError as exc:
            raise StagingStreamError("staging stream seek failed") from exc

    def tell(self) -> int:
        try:
            return self._stream.tell()
        except OSError as exc:
            raise StagingStreamError("staging stream tell failed") from exc


@dataclass(frozen=True)
class FileSignature:
    device: int
    inode: int
    byte_size: int
    mtime_ns: int

    @classmethod
    def from_stat(cls, result: StatResult) -> "FileSignature":
        try:
            signature = cls(
                device=int(result.st_dev),
                inode=int(result.st_ino),
                byte_size=int(result.st_size),
                mtime_ns=int(result.st_mtime_ns),
            )
        except (AttributeError, TypeError, ValueError) as exc:
            raise RejectedInputError("source metadata could not be read") from exc
        if signature.byte_size < 0:
            raise RejectedInputError("source size is invalid")
        return signature


@dataclass(frozen=True)
class StableSource:
    requested_path: Path
    resolved_path: Path
    inbox_path: Path
    inbox_relative_path: str
    source_name: str
    extension: str
    signature: FileSignature


def prepare_stable_source(
    source: Path,
    inbox: Path,
    *,
    source_name: str,
    sleeper: Callable[[float], None],
    stat_reader: Callable[[Path], StatResult],
) -> StableSource:
    recorded_name = validate_source_name(source_name)
    extension = Path(recorded_name).suffix.lower()
    if extension not in _MIME_BY_EXTENSION:
        raise RejectedInputError("unsupported file extension")

    requested = Path(os.path.abspath(source))
    inbox_resolved, resolved, relative = _resolve_inside_inbox(requested, inbox)
    if not resolved.is_file():
        raise RejectedInputError("source is not a regular file")

    first = _read_signature(resolved, stat_reader)
    sleeper(STABILITY_INTERVAL_SECONDS)
    second = _read_signature(resolved, stat_reader)
    if first != second:
        raise RejectedInputError("source file is unstable")
    if second.byte_size > MAX_FILE_BYTES:
        raise RejectedInputError("source file exceeds 25 MiB")

    return StableSource(
        requested_path=requested,
        resolved_path=resolved,
        inbox_path=inbox_resolved,
        inbox_relative_path=relative.as_posix(),
        source_name=recorded_name,
        extension=extension,
        signature=second,
    )


def ensure_source_unchanged(source: StableSource) -> None:
    _, resolved, _ = _resolve_inside_inbox(source.requested_path, source.inbox_path)
    try:
        current = FileSignature.from_stat(os.stat(resolved))
    except OSError as exc:
        raise RejectedInputError("source metadata could not be read") from exc
    if resolved != source.resolved_path or current != source.signature:
        raise RejectedInputError("source identity changed after stability check")


def validate_staged_stream(
    stream: BinaryIO,
    *,
    extension: str,
    byte_size: int,
) -> str:
    if byte_size > MAX_FILE_BYTES:
        raise RejectedInputError("source file exceeds 25 MiB")
    expected_mime = _MIME_BY_EXTENSION.get(extension.lower())
    if expected_mime is None:
        raise RejectedInputError("unsupported file extension")
    guarded = _StagingStreamGuard(stream)
    guarded.seek(0)
    header = guarded.read(min(16, byte_size))
    detected_mime = _detect_magic_bytes(header)
    if detected_mime != expected_mime:
        raise RejectedInputError("extension and magic bytes disagree")
    if detected_mime == "application/pdf":
        _decode_pdf_stream(guarded, byte_size, header)
    else:
        guarded.seek(0)
        _decode_image_stream(guarded, detected_mime)
    return detected_mime


def validate_source_name(source_name: object) -> str:
    if (
        not isinstance(source_name, str)
        or not source_name
        or len(source_name) > 260
        or source_name != source_name.strip()
        or "/" in source_name
        or "\\" in source_name
        or source_name in {".", ".."}
        or any(
            ord(character) < 32 or ord(character) == 127
            for character in source_name
        )
    ):
        raise RejectedInputError("source name is not a controlled file name")
    return source_name


def safe_rejected_source_name(source_name: object) -> str:
    if not isinstance(source_name, str):
        return "(invalid-source-name)"
    transformed = "".join(
        character
        if ord(character) >= 32 and ord(character) != 127 and character not in "/\\"
        else "-"
        for character in source_name
    )
    safe = transformed[:260].strip()
    try:
        return validate_source_name(safe)
    except RejectedInputError:
        return "(invalid-source-name)"


def _resolve_inside_inbox(
    source: Path, inbox: Path
) -> tuple[Path, Path, Path]:
    try:
        inbox_resolved = Path(inbox).resolve(strict=True)
        resolved = Path(source).resolve(strict=True)
        relative = resolved.relative_to(inbox_resolved)
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        raise RejectedInputError("source path is outside the fixed inbox") from exc
    if not relative.parts:
        raise RejectedInputError("source path must be a child of the fixed inbox")
    return inbox_resolved, resolved, relative


def _read_signature(
    source: Path, stat_reader: Callable[[Path], StatResult]
) -> FileSignature:
    try:
        return FileSignature.from_stat(stat_reader(source))
    except OSError as exc:
        raise RejectedInputError("source metadata could not be read") from exc


def _detect_magic_bytes(header: bytes) -> str | None:
    if header.startswith(b"%PDF-"):
        return "application/pdf"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def _decode_pdf_stream(
    stream: BinaryIO,
    byte_size: int,
    header: bytes,
) -> None:
    if len(header) > byte_size:
        raise StagingStreamError("staging header exceeds its recorded size")
    chunks = [header]
    remaining = byte_size - len(header)
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            raise StagingStreamError(
                "staging snapshot ended before its recorded size"
            )
        chunks.append(chunk)
        remaining -= len(chunk)
    payload = b"".join(chunks)
    try:
        with pymupdf.open(stream=payload, filetype="pdf") as document:
            if document.needs_pass:
                raise RejectedInputError("encrypted PDF is not accepted")
            if document.page_count < 1 or document.page_count > MAX_PDF_PAGES:
                raise RejectedInputError("PDF page limit exceeded")
            for index in range(document.page_count):
                document.load_page(index)
    except RejectedInputError:
        raise
    except (RuntimeError, ValueError) as exc:
        raise RejectedInputError("PDF cannot be decoded") from exc


def _decode_image_stream(stream: BinaryIO, expected_mime: str) -> None:
    expected_format = "PNG" if expected_mime == "image/png" else "JPEG"
    try:
        with Image.open(stream) as image:
            if image.format != expected_format:
                raise RejectedInputError("image decoder format disagrees")
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise RejectedInputError("image pixel limit exceeded")
            image.verify()
        stream.seek(0)
        with Image.open(stream) as decoded:
            if decoded.format != expected_format:
                raise RejectedInputError("image decoder format disagrees")
            decoded.load()
    except RejectedInputError:
        raise
    except StagingStreamError:
        raise
    except Image.DecompressionBombError as exc:
        raise RejectedInputError("image decompression bomb rejected") from exc
    except (OSError, SyntaxError, UnidentifiedImageError, ValueError) as exc:
        raise RejectedInputError("image cannot be decoded") from exc
