"""Private immutable storage for raw provider response bytes."""

from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import stat
import string
import sys
from typing import BinaryIO
import uuid

from finance_receipts.persistence.models import validate_controlled_relative_path
from finance_receipts.providers.base import MAX_PROVIDER_ARTIFACT_BYTES


class ArtifactIntegrityError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderArtifact:
    relative_path: str
    digest: str
    byte_size: int


class ProviderArtifactStore:
    def __init__(self, data_root: Path) -> None:
        root = Path(data_root)
        if not root.is_absolute():
            raise ValueError("data root must be absolute")
        self.data_root = Path(os.path.abspath(root))
        self._root_identity: tuple[int, int] | None = None

    def store(self, raw_body: bytes) -> ProviderArtifact:
        if type(raw_body) is not bytes:
            raise TypeError("provider artifact body must be bytes")
        if len(raw_body) > MAX_PROVIDER_ARTIFACT_BYTES:
            raise ValueError("provider artifact exceeds 25 MiB")
        digest = sha256(raw_body).hexdigest()
        relative = relative_provider_artifact_path(digest)
        target = self.data_root / relative
        staging_root = self.data_root / "provider-artifacts" / ".staging"
        self._ensure_directories(staging_root)
        self._ensure_directories(target.parent)
        target_parent_identity = self._directory_identity(target.parent)

        if os.path.lexists(target):
            self.verify(relative.as_posix(), digest)
            return ProviderArtifact(relative.as_posix(), digest, len(raw_body))

        temporary = staging_root / f".{uuid.uuid4().hex}.tmp"
        stream: BinaryIO | None = None
        temporary_identity: tuple[int, int] | None = None
        try:
            stream = self._open_staging(temporary)
            temporary_identity = self._regular_file_identity(temporary)
            offset = 0
            while offset < len(raw_body):
                try:
                    written = stream.write(raw_body[offset:])
                except OSError as exc:
                    raise ArtifactIntegrityError(
                        "provider artifact staging could not be written"
                    ) from exc
                if type(written) is not int or written <= 0:
                    raise ArtifactIntegrityError(
                        "provider artifact staging write made no progress"
                    )
                offset += written
            self._flush_staging(stream)
            self._close_staging(stream)
            stream = None
            self._verify_file(temporary, digest)
            if self._directory_identity(target.parent) != target_parent_identity:
                raise ArtifactIntegrityError(
                    "provider artifact target parent identity changed"
                )
            try:
                os.link(temporary, target)
            except FileExistsError:
                self.verify(relative.as_posix(), digest)
            except OSError as exc:
                raise ArtifactIntegrityError(
                    "atomic no-clobber provider artifact publication failed"
                ) from exc
            else:
                self.verify(relative.as_posix(), digest)
            if self._directory_identity(target.parent) != target_parent_identity:
                raise ArtifactIntegrityError(
                    "provider artifact target parent identity changed"
                )
            return ProviderArtifact(relative.as_posix(), digest, len(raw_body))
        finally:
            if stream is not None:
                try:
                    self._close_staging(stream)
                except ArtifactIntegrityError:
                    pass
            self._cleanup_staging(temporary, temporary_identity)

    def verify(self, relative_path: str, digest: str) -> Path:
        normalized_digest = _canonical_digest(digest)
        try:
            normalized_relative = validate_controlled_relative_path(relative_path)
        except (TypeError, ValueError) as exc:
            raise ArtifactIntegrityError(
                "provider artifact path is not controlled"
            ) from exc
        expected = relative_provider_artifact_path(normalized_digest).as_posix()
        if normalized_relative != expected:
            raise ArtifactIntegrityError(
                "provider artifact path disagrees with digest"
            )
        path = self.data_root / Path(normalized_relative)
        self._validate_chain(path)
        initial_resolved = self._resolved_inside_root(path)
        before = self._regular_file_metadata(path)
        if before[2] > MAX_PROVIDER_ARTIFACT_BYTES:
            raise ArtifactIntegrityError(
                "existing provider artifact exceeds 25 MiB"
            )
        actual_digest = self._hash_file(path)
        after = self._regular_file_metadata(path)
        self._validate_chain(path)
        final_resolved = self._resolved_inside_root(path)
        if (
            before != after
            or initial_resolved != final_resolved
            or actual_digest != normalized_digest
        ):
            raise ArtifactIntegrityError("existing provider artifact hash mismatch")
        return final_resolved

    def _open_staging(self, path: Path) -> BinaryIO:
        try:
            return path.open("xb")
        except OSError as exc:
            raise ArtifactIntegrityError(
                "provider artifact staging could not be created"
            ) from exc

    @staticmethod
    def _flush_staging(stream: BinaryIO) -> None:
        try:
            stream.flush()
            os.fsync(stream.fileno())
        except OSError as exc:
            raise ArtifactIntegrityError(
                "provider artifact staging could not be synced"
            ) from exc

    @staticmethod
    def _close_staging(stream: BinaryIO) -> None:
        try:
            stream.close()
        except OSError as exc:
            raise ArtifactIntegrityError(
                "provider artifact staging could not be closed"
            ) from exc

    def _hash_file(self, path: Path) -> str:
        try:
            stream = path.open("rb")
        except OSError as exc:
            raise ArtifactIntegrityError(
                "provider artifact could not be opened"
            ) from exc
        hasher = sha256()
        try:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                hasher.update(chunk)
        except OSError as exc:
            raise ArtifactIntegrityError(
                "provider artifact could not be read"
            ) from exc
        finally:
            try:
                stream.close()
            except OSError as exc:
                raise ArtifactIntegrityError(
                    "provider artifact verification could not be closed"
                ) from exc
        return hasher.hexdigest()

    def _verify_file(self, path: Path, digest: str) -> None:
        self._validate_chain(path)
        before = self._regular_file_metadata(path)
        if before[2] > MAX_PROVIDER_ARTIFACT_BYTES:
            raise ArtifactIntegrityError(
                "provider artifact staging exceeds 25 MiB"
            )
        actual_digest = self._hash_file(path)
        after = self._regular_file_metadata(path)
        if before != after or actual_digest != digest:
            raise ArtifactIntegrityError("provider artifact staging hash mismatch")
        self._validate_chain(path)

    def _validate_root(self) -> tuple[int, int]:
        root = self.data_root
        if not os.path.lexists(root):
            raise ArtifactIntegrityError("data root does not exist")
        self._reject_reparse(root)
        try:
            resolved = root.resolve(strict=True)
            root_stat = os.stat(root)
        except OSError as exc:
            raise ArtifactIntegrityError("data root could not be inspected") from exc
        if resolved != root or not stat.S_ISDIR(root_stat.st_mode):
            raise ArtifactIntegrityError("data root is not a controlled directory")
        identity = (int(root_stat.st_dev), int(root_stat.st_ino))
        if self._root_identity is None:
            self._root_identity = identity
        elif self._root_identity != identity:
            raise ArtifactIntegrityError("data root identity changed")
        return identity

    def _ensure_directories(self, path: Path) -> None:
        self._validate_root()
        try:
            relative = path.relative_to(self.data_root)
        except ValueError as exc:
            raise ArtifactIntegrityError("provider artifact path escapes data root") from exc
        current = self.data_root
        for part in relative.parts:
            current = current / part
            if not os.path.lexists(current):
                try:
                    current.mkdir()
                except FileExistsError:
                    pass
                except OSError as exc:
                    raise ArtifactIntegrityError(
                        "provider artifact directory could not be created"
                    ) from exc
            self._reject_reparse(current)
            try:
                current_stat = os.stat(current)
            except OSError as exc:
                raise ArtifactIntegrityError(
                    "provider artifact directory could not be inspected"
                ) from exc
            if not stat.S_ISDIR(current_stat.st_mode):
                raise ArtifactIntegrityError(
                    "provider artifact path component is not a directory"
                )
            self._resolved_inside_root(current)

    def _validate_chain(self, path: Path) -> None:
        self._validate_root()
        try:
            relative = path.relative_to(self.data_root)
        except ValueError as exc:
            raise ArtifactIntegrityError("provider artifact path escapes data root") from exc
        current = self.data_root
        for part in relative.parts:
            current = current / part
            if not os.path.lexists(current):
                raise ArtifactIntegrityError(
                    "provider artifact path component is missing"
                )
            self._reject_reparse(current)
        self._resolved_inside_root(path)

    def _resolved_inside_root(self, path: Path) -> Path:
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(self.data_root)
        except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
            raise ArtifactIntegrityError("provider artifact path escapes data root") from exc
        return resolved

    def _reject_reparse(self, path: Path) -> None:
        try:
            if path.is_symlink():
                raise ArtifactIntegrityError("provider artifact path uses a symlink")
            if sys.platform == "win32":
                if _has_windows_reparse_attribute(path):
                    raise ArtifactIntegrityError(
                        "provider artifact path uses a Windows reparse point"
                    )
                if not hasattr(path, "is_junction"):
                    raise ArtifactIntegrityError(
                        "junction detection is unavailable on Windows"
                    )
                if path.is_junction():
                    raise ArtifactIntegrityError(
                        "provider artifact path uses a junction"
                    )
        except OSError as exc:
            raise ArtifactIntegrityError(
                "provider artifact reparse status could not be read"
            ) from exc

    def _directory_identity(self, path: Path) -> tuple[int, int]:
        self._validate_chain(path)
        try:
            path_stat = os.stat(path)
        except OSError as exc:
            raise ArtifactIntegrityError(
                "provider artifact directory could not be inspected"
            ) from exc
        if not stat.S_ISDIR(path_stat.st_mode):
            raise ArtifactIntegrityError(
                "provider artifact path component is not a directory"
            )
        return int(path_stat.st_dev), int(path_stat.st_ino)

    def _regular_file_identity(self, path: Path) -> tuple[int, int]:
        metadata = self._regular_file_metadata(path)
        return metadata[0], metadata[1]

    def _regular_file_metadata(self, path: Path) -> tuple[int, int, int]:
        self._reject_reparse(path)
        try:
            path_stat = os.stat(path)
        except OSError as exc:
            raise ArtifactIntegrityError(
                "provider artifact file could not be inspected"
            ) from exc
        if not stat.S_ISREG(path_stat.st_mode):
            raise ArtifactIntegrityError("provider artifact is not a regular file")
        return int(path_stat.st_dev), int(path_stat.st_ino), int(path_stat.st_size)

    def _cleanup_staging(
        self, path: Path, expected_identity: tuple[int, int] | None
    ) -> None:
        if expected_identity is None or not os.path.lexists(path):
            return
        try:
            self._validate_chain(path)
            if self._regular_file_identity(path) != expected_identity:
                return
            path.unlink()
        except (OSError, ArtifactIntegrityError):
            return


def relative_provider_artifact_path(digest: str) -> Path:
    normalized = _canonical_digest(digest)
    return (
        Path("provider-artifacts")
        / "sha256"
        / normalized[:2]
        / normalized[2:4]
        / normalized
    )


def _canonical_digest(digest: object) -> str:
    if type(digest) is not str:
        raise TypeError("digest must be text")
    normalized = digest.lower()
    if len(normalized) != 64 or any(
        character not in string.hexdigits for character in normalized
    ):
        raise ValueError("digest must be 64 hexadecimal characters")
    return normalized


def _has_windows_reparse_attribute(path: Path) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    get_attributes = ctypes.WinDLL("kernel32", use_last_error=True).GetFileAttributesW
    get_attributes.argtypes = [wintypes.LPCWSTR]
    get_attributes.restype = wintypes.DWORD
    attributes = get_attributes(str(path))
    if attributes == 0xFFFFFFFF:
        error = ctypes.get_last_error()
        raise OSError(error, "GetFileAttributesW failed", str(path))
    return bool(attributes & 0x00000400)
