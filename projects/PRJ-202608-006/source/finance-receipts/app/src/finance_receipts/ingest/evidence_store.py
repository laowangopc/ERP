from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import shutil
import string
import sys
from typing import BinaryIO
import uuid

from finance_receipts.ingest.file_validation import (
    FileSignature,
    MAX_FILE_BYTES,
    RejectedInputError,
    StableSource,
    ensure_source_unchanged,
    validate_staged_stream,
)
from finance_receipts.persistence.models import validate_controlled_relative_path


class EvidenceIntegrityError(RuntimeError):
    pass


@dataclass(frozen=True)
class EvidenceSnapshot:
    path: Path
    digest: str
    byte_size: int
    signature: FileSignature


class EvidenceStore:
    def __init__(
        self,
        data_root: Path,
        *,
        before_publish: Callable[[Path], None] | None = None,
    ) -> None:
        root = Path(data_root)
        if not root.is_absolute():
            raise ValueError("data root must be absolute")
        self.data_root = Path(os.path.abspath(root))
        self._before_publish = before_publish
        self._root_identity: tuple[int, int] | None = None

    def capture(self, source: StableSource) -> EvidenceSnapshot:
        staging_root = self.data_root / "evidence" / ".staging"
        self._ensure_directories(staging_root)
        staging_identity = self._directory_identity(staging_root)
        temporary = staging_root / f".{uuid.uuid4().hex}.tmp"
        temporary_identity: tuple[int, int] | None = None
        try:
            ensure_source_unchanged(source)
            source_stream = self._open_source(source.requested_path)
            try:
                before = self._source_fstat(source_stream)
                if before != source.signature:
                    raise RejectedInputError(
                        "source identity changed before snapshot capture"
                    )
                target_stream = self._open_staging(temporary)
                try:
                    target_signature = self._evidence_fstat(target_stream)
                    temporary_identity = (
                        target_signature.device,
                        target_signature.inode,
                    )
                    digest, byte_size = self._copy_source_snapshot(
                        source_stream, target_stream
                    )
                    self._flush_staging(target_stream)
                finally:
                    self._close_staging(target_stream)
                after = self._source_fstat(source_stream)
            finally:
                self._close_source(source_stream)

            if before != after or after != source.signature:
                raise RejectedInputError("source changed during snapshot capture")
            ensure_source_unchanged(source)
            if self._directory_identity(staging_root) != staging_identity:
                raise EvidenceIntegrityError("staging directory identity changed")

            signature = self._path_signature(temporary, "staged evidence")
            snapshot = EvidenceSnapshot(temporary, digest, byte_size, signature)
            self._verify_snapshot(snapshot)
            return snapshot
        except BaseException:
            self._cleanup_path(temporary, temporary_identity)
            raise

    def validate_format(self, snapshot: EvidenceSnapshot, extension: str) -> str:
        self._validate_snapshot_identity(snapshot)
        try:
            stream = snapshot.path.open("rb")
        except OSError as exc:
            raise EvidenceIntegrityError(
                "staged evidence could not be opened for validation"
            ) from exc
        before: FileSignature | None = None
        after: FileSignature | None = None
        try:
            before = self._evidence_fstat(stream)
            if before != snapshot.signature:
                raise EvidenceIntegrityError("staged evidence identity changed")
            self._call_validation_hook("after_open", snapshot)
            try:
                mime_type = validate_staged_stream(
                    stream,
                    extension=extension,
                    byte_size=snapshot.byte_size,
                )
                after = self._evidence_fstat(stream)
            except RejectedInputError:
                raise
            except OSError as exc:
                raise EvidenceIntegrityError(
                    "staged evidence could not be decoded"
                ) from exc
            finally:
                self._call_validation_hook("before_close", snapshot)
        finally:
            self._close_evidence(stream, "staged evidence validation")
        if before != after:
            raise EvidenceIntegrityError("staged evidence changed while validating")
        self._validate_snapshot_identity(snapshot)
        return mime_type

    def cleanup(self, snapshot: EvidenceSnapshot) -> None:
        try:
            current = self._path_signature(snapshot.path, "staged evidence")
            self._validate_chain(snapshot.path.parent)
        except EvidenceIntegrityError:
            return
        if current == snapshot.signature:
            self._cleanup_path(
                snapshot.path,
                (snapshot.signature.device, snapshot.signature.inode),
            )

    def publish(self, snapshot: EvidenceSnapshot) -> Path:
        relative = relative_evidence_path(snapshot.digest)
        target = self.data_root / relative
        self._validate_snapshot_identity(snapshot)
        self._ensure_directories(target.parent)
        parent_identity = self._directory_identity(target.parent)

        if os.path.lexists(target):
            self.verify(relative, snapshot.digest, snapshot.byte_size)
            return relative

        if self._before_publish is not None:
            self._before_publish(target)
        self._validate_snapshot_identity(snapshot)
        if self._directory_identity(target.parent) != parent_identity:
            raise EvidenceIntegrityError("evidence target parent identity changed")
        try:
            os.link(snapshot.path, target)
        except FileExistsError:
            self.verify(relative, snapshot.digest, snapshot.byte_size)
            return relative
        except OSError as exc:
            raise EvidenceIntegrityError("atomic no-clobber publication failed") from exc

        if self._directory_identity(target.parent) != parent_identity:
            raise EvidenceIntegrityError("evidence target parent identity changed")
        self.verify(relative, snapshot.digest, snapshot.byte_size)
        return relative

    def verify(self, relative: str | Path, digest: str, byte_size: int) -> Path:
        relative_text = Path(relative).as_posix()
        try:
            validate_controlled_relative_path(relative_text)
        except (TypeError, ValueError) as exc:
            raise EvidenceIntegrityError("receipt evidence path is not controlled") from exc
        expected = relative_evidence_path(digest).as_posix()
        if relative_text != expected:
            raise EvidenceIntegrityError("receipt evidence path disagrees with digest")

        lexical = self.data_root / Path(relative_text)
        self._validate_chain(lexical)
        initial_resolved = self._resolved_inside_root(lexical)
        try:
            stream = lexical.open("rb")
        except OSError as exc:
            raise EvidenceIntegrityError("receipt evidence could not be opened") from exc
        try:
            before = self._evidence_fstat(stream)
            actual_digest, actual_size = _hash_stream(stream)
            after = self._evidence_fstat(stream)
        except OSError as exc:
            raise EvidenceIntegrityError("receipt evidence could not be read") from exc
        finally:
            self._close_evidence(stream, "receipt evidence verification")
        if before != after:
            raise EvidenceIntegrityError("receipt evidence changed while verifying")
        if actual_digest != digest.lower() or actual_size != byte_size:
            raise EvidenceIntegrityError("existing evidence hash mismatch")

        self._validate_chain(lexical)
        final_resolved = self._resolved_inside_root(lexical)
        current = self._path_signature(lexical, "receipt evidence")
        if initial_resolved != final_resolved or current != before:
            raise EvidenceIntegrityError("receipt evidence identity changed")
        return final_resolved

    def _verify_snapshot(self, snapshot: EvidenceSnapshot) -> None:
        self._validate_chain(snapshot.path)
        try:
            stream = snapshot.path.open("rb")
        except OSError as exc:
            raise EvidenceIntegrityError("staged evidence could not be opened") from exc
        try:
            before = self._evidence_fstat(stream)
            actual_digest, actual_size = _hash_stream(stream)
            after = self._evidence_fstat(stream)
        except OSError as exc:
            raise EvidenceIntegrityError("staged evidence could not be read") from exc
        finally:
            self._close_evidence(stream, "staged evidence verification")
        if (
            before != after
            or before != snapshot.signature
            or actual_digest != snapshot.digest
            or actual_size != snapshot.byte_size
        ):
            raise EvidenceIntegrityError("staged evidence hash mismatch")
        self._validate_snapshot_identity(snapshot)

    def _validate_snapshot_identity(self, snapshot: EvidenceSnapshot) -> None:
        self._validate_chain(snapshot.path)
        current = self._path_signature(snapshot.path, "staged evidence")
        if current != snapshot.signature:
            raise EvidenceIntegrityError("staged evidence identity changed")

    def _validate_root(self) -> tuple[int, int]:
        root = self.data_root
        if not os.path.lexists(root):
            raise EvidenceIntegrityError("data root does not exist")
        self._reject_reparse(root)
        try:
            resolved = root.resolve(strict=True)
            stat = os.stat(root)
        except OSError as exc:
            raise EvidenceIntegrityError("data root could not be inspected") from exc
        if resolved != root or not root.is_dir():
            raise EvidenceIntegrityError("data root is not a controlled directory")
        identity = (int(stat.st_dev), int(stat.st_ino))
        if self._root_identity is None:
            self._root_identity = identity
        elif identity != self._root_identity:
            raise EvidenceIntegrityError("data root identity changed")
        return identity

    def _validate_chain(self, path: Path) -> None:
        self._validate_root()
        try:
            relative = path.relative_to(self.data_root)
        except ValueError as exc:
            raise EvidenceIntegrityError("evidence path escapes data root") from exc
        current = self.data_root
        for part in relative.parts:
            current = current / part
            if not os.path.lexists(current):
                raise EvidenceIntegrityError("evidence path component is missing")
            self._reject_reparse(current)
        self._resolved_inside_root(path)

    def _ensure_directories(self, path: Path) -> None:
        self._validate_root()
        try:
            relative = path.relative_to(self.data_root)
        except ValueError as exc:
            raise EvidenceIntegrityError("evidence path escapes data root") from exc
        current = self.data_root
        for part in relative.parts:
            current = current / part
            if not os.path.lexists(current):
                try:
                    current.mkdir()
                except FileExistsError:
                    pass
                except OSError as exc:
                    raise EvidenceIntegrityError(
                        "evidence directory could not be created"
                    ) from exc
            self._reject_reparse(current)
            if not current.is_dir():
                raise EvidenceIntegrityError(
                    "evidence path component is not a directory"
                )
            self._resolved_inside_root(current)

    def _resolved_inside_root(self, path: Path) -> Path:
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(self.data_root)
        except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
            raise EvidenceIntegrityError("evidence path escapes data root") from exc
        return resolved

    def _reject_reparse(self, path: Path) -> None:
        try:
            if path.is_symlink():
                raise EvidenceIntegrityError("evidence path uses a symlink")
            if sys.platform == "win32":
                if _has_windows_reparse_attribute(path):
                    raise EvidenceIntegrityError(
                        "evidence path uses a Windows reparse point"
                    )
                if not hasattr(path, "is_junction"):
                    raise EvidenceIntegrityError(
                        "junction detection is unavailable on Windows"
                    )
                if path.is_junction():
                    raise EvidenceIntegrityError("evidence path uses a junction")
        except OSError as exc:
            raise EvidenceIntegrityError("evidence reparse status could not be read") from exc

    def _directory_identity(self, path: Path) -> tuple[int, int]:
        self._validate_chain(path)
        try:
            stat = os.stat(path)
        except OSError as exc:
            raise EvidenceIntegrityError("evidence directory could not be inspected") from exc
        return int(stat.st_dev), int(stat.st_ino)

    def _path_signature(self, path: Path, label: str) -> FileSignature:
        try:
            return FileSignature.from_stat(os.stat(path))
        except (OSError, RejectedInputError) as exc:
            raise EvidenceIntegrityError(f"{label} could not be inspected") from exc

    def _open_source(self, path: Path) -> BinaryIO:
        try:
            return path.open("rb")
        except OSError as exc:
            raise RejectedInputError("source could not be opened") from exc

    def _source_fstat(self, stream: BinaryIO) -> FileSignature:
        try:
            return FileSignature.from_stat(os.fstat(stream.fileno()))
        except (OSError, RejectedInputError) as exc:
            raise RejectedInputError("source metadata could not be read") from exc

    def _evidence_fstat(self, stream: BinaryIO) -> FileSignature:
        try:
            return FileSignature.from_stat(os.fstat(stream.fileno()))
        except (OSError, RejectedInputError) as exc:
            raise EvidenceIntegrityError("evidence metadata could not be read") from exc

    def _open_staging(self, path: Path) -> BinaryIO:
        try:
            return path.open("xb")
        except OSError as exc:
            raise EvidenceIntegrityError("staging file could not be created") from exc

    def _copy_source_snapshot(
        self, source: BinaryIO, target: BinaryIO
    ) -> tuple[str, int]:
        hasher = sha256()
        byte_size = 0
        while True:
            try:
                chunk = source.read(1024 * 1024)
            except OSError as exc:
                raise RejectedInputError("source could not be read") from exc
            if not chunk:
                break
            byte_size += len(chunk)
            if byte_size > MAX_FILE_BYTES:
                raise RejectedInputError("source file exceeds 25 MiB")
            hasher.update(chunk)
            try:
                target.write(chunk)
            except OSError as exc:
                raise EvidenceIntegrityError("staging file could not be written") from exc
        return hasher.hexdigest(), byte_size

    def _flush_staging(self, stream: BinaryIO) -> None:
        try:
            stream.flush()
            os.fsync(stream.fileno())
        except OSError as exc:
            raise EvidenceIntegrityError("staging file could not be synced") from exc

    @staticmethod
    def _close_source(stream: BinaryIO) -> None:
        try:
            stream.close()
        except OSError as exc:
            raise RejectedInputError("source could not be closed") from exc

    @staticmethod
    def _close_staging(stream: BinaryIO) -> None:
        try:
            stream.close()
        except OSError as exc:
            raise EvidenceIntegrityError("staging file could not be closed") from exc

    @staticmethod
    def _close_evidence(stream: BinaryIO, operation: str) -> None:
        try:
            stream.close()
        except OSError as exc:
            raise EvidenceIntegrityError(f"{operation} could not be closed") from exc

    def _call_validation_hook(
        self, stage: str, snapshot: EvidenceSnapshot
    ) -> None:
        hook = getattr(self, "_validation_hook", None)
        if hook is None:
            return
        try:
            hook(stage, snapshot)
        except OSError as exc:
            raise EvidenceIntegrityError(
                "staged evidence validation hook failed"
            ) from exc

    def _cleanup_path(
        self,
        path: Path,
        expected_identity: tuple[int, int] | None,
    ) -> None:
        if expected_identity is None or not os.path.lexists(path):
            return
        try:
            self._validate_chain(path)
            stat = os.stat(path)
            current_identity = (int(stat.st_dev), int(stat.st_ino))
            if current_identity != expected_identity:
                return
            path.unlink()
        except (OSError, EvidenceIntegrityError):
            return


def relative_evidence_path(digest: str) -> Path:
    normalized = digest.lower()
    if len(normalized) != 64 or any(
        character not in string.hexdigits for character in normalized
    ):
        raise ValueError("digest must be 64 hexadecimal characters")
    return (
        Path("evidence")
        / "sha256"
        / normalized[:2]
        / normalized[2:4]
        / normalized
    )


def _has_windows_reparse_attribute(path: Path) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    get_attributes = ctypes.WinDLL("kernel32", use_last_error=True).GetFileAttributesW
    get_attributes.argtypes = [wintypes.LPCWSTR]
    get_attributes.restype = wintypes.DWORD
    attributes = get_attributes(str(path))
    invalid_attributes = 0xFFFFFFFF
    if attributes == invalid_attributes:
        error = ctypes.get_last_error()
        raise OSError(error, "GetFileAttributesW failed", str(path))
    return bool(attributes & 0x00000400)


def store_verified(source: Path, data_root: Path, digest: str) -> Path:
    actual_digest, byte_size = stream_sha256(source)
    if actual_digest != digest.lower():
        raise EvidenceIntegrityError("source hash disagrees with requested digest")
    store = EvidenceStore(data_root)
    staging_root = store.data_root / "evidence" / ".staging"
    store._ensure_directories(staging_root)
    temporary = staging_root / f".{uuid.uuid4().hex}.tmp"
    temporary_identity: tuple[int, int] | None = None
    try:
        with Path(source).open("rb") as source_stream, temporary.open("xb") as target_stream:
            shutil.copyfileobj(source_stream, target_stream, length=1024 * 1024)
            target_stream.flush()
            os.fsync(target_stream.fileno())
        signature = store._path_signature(temporary, "staged evidence")
        temporary_identity = (signature.device, signature.inode)
        snapshot = EvidenceSnapshot(temporary, actual_digest, byte_size, signature)
        store._verify_snapshot(snapshot)
        return store.publish(snapshot)
    except OSError as exc:
        raise EvidenceIntegrityError("evidence staging failed") from exc
    finally:
        store._cleanup_path(temporary, temporary_identity)


def stream_sha256(path: Path) -> tuple[str, int]:
    try:
        with Path(path).open("rb") as stream:
            return _hash_stream(stream)
    except OSError as exc:
        raise EvidenceIntegrityError("evidence could not be read") from exc


def _hash_stream(stream: BinaryIO) -> tuple[str, int]:
    hasher = sha256()
    byte_size = 0
    while chunk := stream.read(1024 * 1024):
        hasher.update(chunk)
        byte_size += len(chunk)
    return hasher.hexdigest(), byte_size
