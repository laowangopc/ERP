"""Create a self-contained, deterministic snapshot of the private truth."""

from __future__ import annotations

from dataclasses import dataclass, field
from contextlib import AbstractContextManager, ExitStack, closing
import ctypes
from ctypes import wintypes
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import string
import sys
from typing import BinaryIO, Iterable, Self

if os.name == "nt":
    import msvcrt

from sqlalchemy import create_engine, text

from finance_receipts.audit.service import AuditStore, _analyze_chain
from finance_receipts.ingest.evidence_store import relative_evidence_path
from finance_receipts.persistence.database import DATABASE_FILENAME
from finance_receipts.persistence.models import validate_controlled_relative_path
from finance_receipts.providers.artifacts import relative_provider_artifact_path


MANIFEST_SCHEMA = "finance-backup-manifest/v2"
LEGACY_MANIFEST_SCHEMA = "finance-backup-manifest/v1"
DATABASE_RELATIVE_PATH = Path("database") / DATABASE_FILENAME
MANIFEST_FILENAME = "manifest.json"
MANIFEST_HASH_FILENAME = "manifest.sha256"
MAX_MANIFEST_ENTRIES = 4096
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_DATABASE_REFERENCES = 4096
COPY_CHUNK_BYTES = 1024 * 1024
_ARTIFACT_ROOTS = {
    "evidence": Path("evidence") / "sha256",
    "provider-artifact": Path("provider-artifacts") / "sha256",
}
_SNAPSHOT_CREATE_HOOK = lambda _path, _lock: None
_STANDALONE_ROOT_CREATE_HOOK = lambda _path: None
_DELETE_TRANSITION_HOOK = lambda _path: None


class SnapshotIntegrityError(RuntimeError):
    pass


@dataclass(frozen=True, order=True)
class ManifestArtifact:
    kind: str
    path: str
    byte_size: int
    sha256: str

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "path": self.path,
            "byte_size": self.byte_size,
            "sha256": self.sha256,
        }


@dataclass
class SnapshotResult:
    staging_root: Path
    database_path: Path
    manifest_path: Path
    manifest_sha256: str
    audit_head: str | None
    entry_count: int
    cleanup_entries: tuple["SnapshotEntryIdentity", ...]
    _guard_stack: ExitStack | None = field(default=None, repr=False, compare=False)
    _ownership_locks: dict[str, "PathLock"] = field(
        default_factory=dict, repr=False, compare=False
    )
    _staging_parent_lock: "PathLock | None" = field(
        default=None, repr=False, compare=False
    )

    def close(self) -> None:
        guards = self._guard_stack
        self._guard_stack = None
        if guards is not None:
            guards.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def __del__(self) -> None:  # pragma: no cover - defensive ownership release
        try:
            self.close()
        except BaseException:
            pass


@dataclass(frozen=True)
class SnapshotEntryIdentity:
    relative_path: str
    identity: "PathIdentity"
    native_final_path: str


@dataclass(frozen=True)
class _FileMetadata:
    device: int
    inode: int
    byte_size: int
    modified_ns: int
    link_count: int


@dataclass(frozen=True)
class PathIdentity:
    """Stable native identity used to bind security checks to later use."""

    volume: int
    file_index: int
    byte_size: int
    link_count: int
    attributes: int
    is_directory: bool
    modified_ns: int = 0


if os.name == "nt":
    _GENERIC_READ = 0x80000000
    _GENERIC_WRITE = 0x40000000
    _FILE_READ_ATTRIBUTES = 0x0080
    _FILE_SHARE_READ = 0x00000001
    _FILE_SHARE_WRITE = 0x00000002
    _FILE_SHARE_DELETE = 0x00000004
    _DELETE = 0x00010000
    _SYNCHRONIZE = 0x00100000
    _FILE_LIST_DIRECTORY = 0x0001
    _FILE_ADD_FILE = 0x0002
    _FILE_ADD_SUBDIRECTORY = 0x0004
    _FILE_TRAVERSE = 0x0020
    _OPEN_EXISTING = 3
    _CREATE_NEW = 1
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    _FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class _ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    _CreateFileW = ctypes.windll.kernel32.CreateFileW
    _CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _CreateFileW.restype = wintypes.HANDLE
    _GetFileInformationByHandle = ctypes.windll.kernel32.GetFileInformationByHandle
    _GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_ByHandleFileInformation),
    ]
    _GetFileInformationByHandle.restype = wintypes.BOOL
    _CloseHandle = ctypes.windll.kernel32.CloseHandle
    _CloseHandle.argtypes = [wintypes.HANDLE]
    _CloseHandle.restype = wintypes.BOOL
    _GetFinalPathNameByHandleW = ctypes.windll.kernel32.GetFinalPathNameByHandleW
    _GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    _GetFinalPathNameByHandleW.restype = wintypes.DWORD
    _VOLUME_NAME_NT = 0x2
    _FILE_DISPOSITION_INFO_EX = 21
    _FILE_DISPOSITION_DELETE = 0x1
    _FILE_DISPOSITION_POSIX_SEMANTICS = 0x2
    _FILE_DISPOSITION_IGNORE_READONLY_ATTRIBUTE = 0x10

    class _FileDispositionInfoEx(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD)]

    _SetFileInformationByHandle = ctypes.windll.kernel32.SetFileInformationByHandle
    _SetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _SetFileInformationByHandle.restype = wintypes.BOOL
    _GetCurrentProcess = ctypes.windll.kernel32.GetCurrentProcess
    _GetCurrentProcess.argtypes = []
    _GetCurrentProcess.restype = wintypes.HANDLE
    _DuplicateHandle = ctypes.windll.kernel32.DuplicateHandle
    _DuplicateHandle.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    _DuplicateHandle.restype = wintypes.BOOL
    _DUPLICATE_SAME_ACCESS = 0x2

    class _UnicodeString(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", wintypes.LPWSTR),
        ]

    class _ObjectAttributes(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.ULONG),
            ("RootDirectory", wintypes.HANDLE),
            ("ObjectName", ctypes.POINTER(_UnicodeString)),
            ("Attributes", wintypes.ULONG),
            ("SecurityDescriptor", wintypes.LPVOID),
            ("SecurityQualityOfService", wintypes.LPVOID),
        ]

    class _IoStatusBlock(ctypes.Structure):
        _fields_ = [("Status", wintypes.LPVOID), ("Information", ctypes.c_size_t)]

    _NtCreateFile = ctypes.windll.ntdll.NtCreateFile
    _NtCreateFile.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.ULONG,
        ctypes.POINTER(_ObjectAttributes),
        ctypes.POINTER(_IoStatusBlock),
        wintypes.LPVOID,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.LPVOID,
        wintypes.ULONG,
    ]
    _NtCreateFile.restype = wintypes.LONG
    _RtlNtStatusToDosError = ctypes.windll.ntdll.RtlNtStatusToDosError
    _RtlNtStatusToDosError.argtypes = [wintypes.ULONG]
    _RtlNtStatusToDosError.restype = wintypes.ULONG


def _windows_extended_path(path: Path) -> str:
    value = str(path)
    if value.startswith("\\\\?\\"):
        return value
    if value.startswith("\\\\"):
        return "\\\\?\\UNC\\" + value[2:]
    return "\\\\?\\" + value


def _identity_from_windows_handle(handle: int) -> PathIdentity:
    info = _ByHandleFileInformation()
    if not _GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise OSError(ctypes.get_last_error(), "GetFileInformationByHandle failed")
    return PathIdentity(
        volume=int(info.dwVolumeSerialNumber),
        file_index=(int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow),
        byte_size=(int(info.nFileSizeHigh) << 32) | int(info.nFileSizeLow),
        link_count=int(info.nNumberOfLinks),
        attributes=int(info.dwFileAttributes),
        is_directory=bool(info.dwFileAttributes & _FILE_ATTRIBUTE_DIRECTORY),
        modified_ns=(int(info.ftLastWriteTime.dwHighDateTime) << 32)
        | int(info.ftLastWriteTime.dwLowDateTime),
    )


def _native_final_path_from_windows_handle(handle: int) -> str:
    required = _GetFinalPathNameByHandleW(handle, None, 0, _VOLUME_NAME_NT)
    if required == 0:
        raise OSError(ctypes.get_last_error(), "GetFinalPathNameByHandleW failed")
    buffer = ctypes.create_unicode_buffer(required + 1)
    written = _GetFinalPathNameByHandleW(
        handle, buffer, len(buffer), _VOLUME_NAME_NT
    )
    if written == 0 or written >= len(buffer):
        raise OSError(ctypes.get_last_error(), "GetFinalPathNameByHandleW failed")
    return _normalize_native_final_path(buffer.value)


def _normalize_native_final_path(value: str) -> str:
    normalized = value.replace("/", "\\").rstrip("\\")
    if not normalized:
        normalized = "\\"
    return normalized.casefold()


class PathLock(AbstractContextManager["PathLock"]):
    """Hold a no-delete-sharing handle and revalidate its path identity."""

    def __init__(
        self,
        path: Path,
        *,
        label: str,
        directory: bool,
        allow_write_share: bool,
        read_content: bool = False,
        delete_access: bool = False,
        allow_delete_share: bool = False,
    ) -> None:
        self.path = path
        self.label = label
        self.directory = directory
        self.allow_write_share = allow_write_share
        self.read_content = read_content
        self.delete_access = delete_access
        self.allow_delete_share = allow_delete_share
        self.handle: int | None = None
        self.fd: int | None = None
        self.identity: PathIdentity | None = None
        self.native_final_path: str | None = None

    def __enter__(self) -> Self:
        if os.name == "nt":
            access = (
                _FILE_READ_ATTRIBUTES
                | (_GENERIC_READ if self.read_content else 0)
                | (_DELETE if self.delete_access else 0)
            )
            share = _FILE_SHARE_READ
            if self.allow_write_share:
                share |= _FILE_SHARE_WRITE
            if self.allow_delete_share:
                share |= _FILE_SHARE_DELETE
            flags = _FILE_FLAG_OPEN_REPARSE_POINT
            if self.directory:
                flags |= _FILE_FLAG_BACKUP_SEMANTICS
            handle = _CreateFileW(
                _windows_extended_path(self.path),
                access,
                share,
                None,
                _OPEN_EXISTING,
                flags,
                None,
            )
            if handle == _INVALID_HANDLE_VALUE:
                raise SnapshotIntegrityError(f"{self.label} cannot be identity-locked")
            self.handle = int(handle)
            try:
                self.identity = _identity_from_windows_handle(self.handle)
                self.native_final_path = _native_final_path_from_windows_handle(self.handle)
            except BaseException:
                self.close()
                raise
        else:
            flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
            flags |= getattr(os, "O_NOFOLLOW", 0)
            if self.directory:
                flags |= getattr(os, "O_DIRECTORY", 0)
            self.fd = os.open(self.path, flags)
            metadata = os.fstat(self.fd)
            self.identity = PathIdentity(
                volume=int(metadata.st_dev),
                file_index=int(metadata.st_ino),
                byte_size=int(metadata.st_size),
                link_count=int(metadata.st_nlink),
                attributes=0,
                is_directory=stat.S_ISDIR(metadata.st_mode),
                modified_ns=int(metadata.st_mtime_ns),
            )
            self.native_final_path = os.path.normcase(os.path.realpath(self.path))
        try:
            assert self.identity is not None
            if self.identity.is_directory != self.directory:
                raise SnapshotIntegrityError(f"{self.label} has an unexpected type")
            if self.identity.link_count != 1 and not self.directory:
                raise SnapshotIntegrityError(f"{self.label} must have one hard link")
            if os.name == "nt" and self.identity.attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
                raise SnapshotIntegrityError(f"{self.label} must not be a reparse point")
            self.recheck()
            return self
        except BaseException:
            self.close()
            raise

    def recheck(self) -> None:
        if self.identity is None:
            raise SnapshotIntegrityError(f"{self.label} identity lock is not active")
        probe = PathLock(
            self.path,
            label=self.label,
            directory=self.directory,
            allow_write_share=True,
        )
        if os.name == "nt":
            access = _FILE_READ_ATTRIBUTES
            flags = _FILE_FLAG_OPEN_REPARSE_POINT
            if self.directory:
                flags |= _FILE_FLAG_BACKUP_SEMANTICS
            share = _FILE_SHARE_READ | _FILE_SHARE_WRITE
            if self.delete_access:
                share |= _FILE_SHARE_DELETE
            handle = _CreateFileW(
                _windows_extended_path(self.path),
                access,
                share,
                None,
                _OPEN_EXISTING,
                flags,
                None,
            )
            if handle == _INVALID_HANDLE_VALUE:
                raise SnapshotIntegrityError(f"{self.label} identity changed")
            try:
                current = _identity_from_windows_handle(int(handle))
                current_native_path = _native_final_path_from_windows_handle(int(handle))
            finally:
                _CloseHandle(handle)
        else:
            flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
            flags |= getattr(os, "O_NOFOLLOW", 0)
            if self.directory:
                flags |= getattr(os, "O_DIRECTORY", 0)
            try:
                fd = os.open(self.path, flags)
            except OSError as exc:
                raise SnapshotIntegrityError(f"{self.label} identity changed") from exc
            try:
                metadata = os.fstat(fd)
            finally:
                os.close(fd)
            current = PathIdentity(
                volume=int(metadata.st_dev),
                file_index=int(metadata.st_ino),
                byte_size=int(metadata.st_size),
                link_count=int(metadata.st_nlink),
                attributes=0,
                is_directory=stat.S_ISDIR(metadata.st_mode),
                modified_ns=int(metadata.st_mtime_ns),
            )
            current_native_path = os.path.normcase(os.path.realpath(self.path))
        # File size is intentionally excluded: a live SQLite database may grow.
        if (
            current.volume,
            current.file_index,
            current.link_count,
            current.attributes,
            current.is_directory,
        ) != (
            self.identity.volume,
            self.identity.file_index,
            self.identity.link_count,
            self.identity.attributes,
            self.identity.is_directory,
        ):
            raise SnapshotIntegrityError(f"{self.label} identity changed")
        if self.native_final_path is None or current_native_path != self.native_final_path:
            raise SnapshotIntegrityError(f"{self.label} native path changed")

    def current_identity(self) -> PathIdentity:
        if self.identity is None:
            raise SnapshotIntegrityError(f"{self.label} identity lock is not active")
        if os.name == "nt":
            if self.handle is None:
                raise SnapshotIntegrityError(f"{self.label} identity lock is not active")
            return _identity_from_windows_handle(self.handle)
        if self.fd is None:
            raise SnapshotIntegrityError(f"{self.label} identity lock is not active")
        metadata = os.fstat(self.fd)
        return PathIdentity(
            volume=int(metadata.st_dev),
            file_index=int(metadata.st_ino),
            byte_size=int(metadata.st_size),
            link_count=int(metadata.st_nlink),
            attributes=0,
            is_directory=stat.S_ISDIR(metadata.st_mode),
            modified_ns=int(metadata.st_mtime_ns),
        )

    def close(self) -> None:
        if self.handle is not None:
            _CloseHandle(self.handle)
            self.handle = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def delete_owned(self) -> bool:
        """Delete the exact locked object through its retained Windows handle."""

        self.recheck()
        if os.name == "nt":
            if (
                self.handle is None
                or self.identity is None
                or self.native_final_path is None
            ):
                return False
            if not self.delete_access:
                return False
            disposition = _FileDispositionInfoEx(
                _FILE_DISPOSITION_DELETE
                | _FILE_DISPOSITION_POSIX_SEMANTICS
                | _FILE_DISPOSITION_IGNORE_READONLY_ATTRIBUTE
            )
            deleted = bool(
                _SetFileInformationByHandle(
                    self.handle,
                    _FILE_DISPOSITION_INFO_EX,
                    ctypes.byref(disposition),
                    ctypes.sizeof(disposition),
                )
            )
            if deleted:
                self.close()
            return deleted
        try:
            (os.rmdir if self.directory else os.unlink)(self.path)
            self.close()
            return True
        except OSError:
            return False

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()


def lock_path(
    path: Path,
    *,
    label: str,
    directory: bool,
    allow_write_share: bool,
    read_content: bool = False,
    delete_access: bool = False,
    allow_delete_share: bool = False,
) -> PathLock:
    return PathLock(
        path,
        label=label,
        directory=directory,
        allow_write_share=allow_write_share,
        read_content=read_content,
        delete_access=delete_access,
        allow_delete_share=allow_delete_share,
    )


def create_owned_child(
    parent_lock: PathLock,
    path: Path,
    *,
    label: str,
    directory: bool,
    read_content: bool = False,
    delete_access: bool | None = None,
) -> PathLock:
    """Atomically create and retain a direct child under a held native parent."""

    if os.name != "nt":
        raise SnapshotIntegrityError("atomic owned creation requires Windows NT handles")
    if parent_lock.handle is None or parent_lock.native_final_path is None:
        raise SnapshotIntegrityError("owned creation parent lock is not active")
    if path.parent != parent_lock.path or path.name in {"", ".", ".."}:
        raise SnapshotIntegrityError("owned creation requires one literal child component")
    if any(character in path.name for character in ("/", "\\", ":", "\x00")):
        raise SnapshotIntegrityError("owned creation child name is invalid")
    parent_lock.recheck()
    name_buffer = ctypes.create_unicode_buffer(path.name)
    unicode_name = _UnicodeString(
        len(path.name.encode("utf-16-le")),
        len(path.name.encode("utf-16-le")),
        ctypes.cast(name_buffer, wintypes.LPWSTR),
    )
    attributes = _ObjectAttributes(
        ctypes.sizeof(_ObjectAttributes),
        parent_lock.handle,
        ctypes.pointer(unicode_name),
        0x40,
        None,
        None,
    )
    status_block = _IoStatusBlock()
    raw_handle = wintypes.HANDLE()
    if delete_access is None:
        delete_access = False
    access = _SYNCHRONIZE | _FILE_READ_ATTRIBUTES
    if delete_access:
        access |= _DELETE
    options = 0x20 | _FILE_FLAG_OPEN_REPARSE_POINT
    if directory:
        access |= (
            _FILE_LIST_DIRECTORY
            | _FILE_ADD_FILE
            | _FILE_ADD_SUBDIRECTORY
            | _FILE_TRAVERSE
        )
        options |= 0x1
    else:
        access |= _GENERIC_READ | _GENERIC_WRITE
        options |= 0x40
    status = _NtCreateFile(
        ctypes.byref(raw_handle),
        access,
        ctypes.byref(attributes),
        ctypes.byref(status_block),
        None,
        0x80,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE,
        2,
        options,
        None,
        0,
    )
    if status < 0:
        error = int(_RtlNtStatusToDosError(ctypes.c_ulong(status).value))
        raise SnapshotIntegrityError(f"{label} could not be created atomically ({error})")
    owned = PathLock(
        path,
        label=label,
        directory=directory,
        allow_write_share=True,
        read_content=read_content,
        delete_access=delete_access,
    )
    owned.handle = int(raw_handle.value)
    try:
        owned.identity = _identity_from_windows_handle(owned.handle)
        owned.native_final_path = _native_final_path_from_windows_handle(owned.handle)
        expected_native = _normalize_native_final_path(
            parent_lock.native_final_path + "\\" + path.name
        )
        if owned.native_final_path != expected_native:
            raise SnapshotIntegrityError(f"{label} escaped its held parent")
        if owned.identity.is_directory != directory:
            raise SnapshotIntegrityError(f"{label} has an unexpected type")
        if not directory and owned.identity.link_count != 1:
            raise SnapshotIntegrityError(f"{label} must have one hard link")
        if owned.identity.attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise SnapshotIntegrityError(f"{label} must not be a reparse point")
        parent_lock.recheck()
        owned.recheck()
        _SNAPSHOT_CREATE_HOOK(path, owned)
        owned.recheck()
        parent_lock.recheck()
        return owned
    except BaseException:
        owned.close()
        raise


def delete_owned_child(parent_lock: PathLock, owned: PathLock) -> bool:
    """Reacquire a non-directory child relative to its held parent, then delete it."""

    if os.name != "nt" or parent_lock.handle is None:
        return False
    owned.recheck()
    expected_identity = owned.identity
    expected_native = owned.native_final_path
    path = owned.path
    owned.close()
    _DELETE_TRANSITION_HOOK(path)
    name_buffer = ctypes.create_unicode_buffer(path.name)
    unicode_name = _UnicodeString(
        len(path.name.encode("utf-16-le")),
        len(path.name.encode("utf-16-le")),
        ctypes.cast(name_buffer, wintypes.LPWSTR),
    )
    attributes = _ObjectAttributes(
        ctypes.sizeof(_ObjectAttributes),
        parent_lock.handle,
        ctypes.pointer(unicode_name),
        0x40,
        None,
        None,
    )
    status_block = _IoStatusBlock()
    raw_handle = wintypes.HANDLE()
    status = _NtCreateFile(
        ctypes.byref(raw_handle),
        _DELETE
        | _SYNCHRONIZE
        | _FILE_READ_ATTRIBUTES
        | (_FILE_LIST_DIRECTORY if owned.directory else 0),
        ctypes.byref(attributes),
        ctypes.byref(status_block),
        None,
        0,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        1,
        0x20
        | _FILE_FLAG_OPEN_REPARSE_POINT
        | (0x1 if owned.directory else 0x40),
        None,
        0,
    )
    if status < 0:
        return False
    deletion_lock = PathLock(
        path,
        label="owned child deletion",
        directory=owned.directory,
        allow_write_share=True,
        read_content=False,
        delete_access=True,
        allow_delete_share=True,
    )
    deletion_lock.handle = int(raw_handle.value)
    try:
        deletion_lock.identity = _identity_from_windows_handle(deletion_lock.handle)
        deletion_lock.native_final_path = _native_final_path_from_windows_handle(
            deletion_lock.handle
        )
        if (
            expected_identity is None
            or expected_native is None
            or not _stable_identity_equal(deletion_lock.identity, expected_identity)
            or deletion_lock.native_final_path != expected_native
        ):
            return False
        parent_lock.recheck()
        return deletion_lock.delete_owned()
    finally:
        deletion_lock.close()


def delete_exact_path(
    path: Path,
    *,
    expected_identity: PathIdentity,
    expected_native_final_path: str,
    directory: bool,
) -> bool:
    """Delete only the object opened and identity-checked by this call."""

    candidate = Path(path)
    if os.name != "nt":
        try:
            with lock_path(
                candidate,
                label="cleanup entry",
                directory=directory,
                allow_write_share=True,
                read_content=not directory,
            ) as entry_lock:
                if (
                    not _stable_identity_equal(entry_lock.identity, expected_identity)
                    or entry_lock.native_final_path != expected_native_final_path
                ):
                    return False
                entry_lock.recheck()
            (os.rmdir if directory else os.unlink)(candidate)
            return not os.path.lexists(candidate)
        except (OSError, SnapshotIntegrityError):
            return False
    flags = _FILE_FLAG_OPEN_REPARSE_POINT
    if directory:
        flags |= _FILE_FLAG_BACKUP_SEMANTICS
    handle = _CreateFileW(
        _windows_extended_path(candidate),
        _DELETE | _FILE_READ_ATTRIBUTES,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        None,
        _OPEN_EXISTING,
        flags,
        None,
    )
    if handle == _INVALID_HANDLE_VALUE:
        return False
    try:
        identity = _identity_from_windows_handle(int(handle))
        native_path = _native_final_path_from_windows_handle(int(handle))
        if (
            not _stable_identity_equal(identity, expected_identity)
            or native_path != expected_native_final_path
        ):
            return False
        disposition = _FileDispositionInfoEx(
            _FILE_DISPOSITION_DELETE
            | _FILE_DISPOSITION_POSIX_SEMANTICS
            | _FILE_DISPOSITION_IGNORE_READONLY_ATTRIBUTE
        )
        if not _SetFileInformationByHandle(
            handle,
            _FILE_DISPOSITION_INFO_EX,
            ctypes.byref(disposition),
            ctypes.sizeof(disposition),
        ):
            return False
        return True
    finally:
        _CloseHandle(handle)


def _stable_identity_equal(
    first: PathIdentity | None, second: PathIdentity | None
) -> bool:
    if first is None or second is None:
        return False
    return (
        first.volume,
        first.file_index,
        first.link_count,
        first.attributes,
        first.is_directory,
    ) == (
        second.volume,
        second.file_index,
        second.link_count,
        second.attributes,
        second.is_directory,
    )


def create_staging_snapshot(
    data_root: Path,
    staging_root: Path,
    *,
    staging_ownership_lock: PathLock | None = None,
) -> SnapshotResult:
    live = _existing_absolute_directory(data_root, "data root")
    staging_candidate = Path(staging_root)
    if not staging_candidate.is_absolute():
        raise ValueError("staging root must be absolute")
    staging = Path(os.path.abspath(staging_candidate))
    standalone_parent_lock: PathLock | None = None
    parent_transferred = False
    root_created = False
    if staging_ownership_lock is None:
        if os.path.lexists(staging):
            raise ValueError(
                "staging root must not exist without an exact caller ownership lock"
            )
        staging_parent = _existing_absolute_directory(
            staging.parent, "staging root parent"
        )
        standalone_parent_lock = lock_path(
            staging_parent,
            label="staging root parent",
            directory=True,
            allow_write_share=True,
        )
        standalone_parent_lock.__enter__()
        try:
            standalone_parent_lock.recheck()
            _STANDALONE_ROOT_CREATE_HOOK(staging)
            staging_lock = create_owned_child(
                standalone_parent_lock,
                staging,
                label="staging root",
                directory=True,
                delete_access=False,
            )
            root_created = True
        except BaseException:
            standalone_parent_lock.close()
            raise
    else:
        staging = _existing_absolute_directory(staging, "staging root")
        if Path(staging_ownership_lock.path) != staging:
            raise SnapshotIntegrityError(
                "caller staging ownership lock is bound to a different path"
            )
        staging_lock = staging_ownership_lock
    live_lock = lock_path(
        live,
        label="data root",
        directory=True,
        allow_write_share=True,
    )
    live_lock.__enter__()
    result: SnapshotResult | None = None
    staging_transferred = False
    try:
        staging_lock.recheck()
        live_lock.recheck()
        staging_lock.recheck()
        sentinel = staging / f".finance-snapshot-lock-{os.urandom(16).hex()}"
        sentinel_lock = create_owned_child(
            staging_lock,
            sentinel,
            label="staging root anchor",
            directory=False,
            read_content=True,
            delete_access=True,
        )
        try:
            staging_lock.recheck()
            result = _create_staging_snapshot_locked(
                live, staging, sentinel, staging_lock
            )
            live_lock.recheck()
            staging_lock.recheck()
        finally:
            staging_lock.recheck()
            if os.path.lexists(sentinel) and not sentinel_lock.delete_owned():
                raise SnapshotIntegrityError("staging root anchor cleanup failed")
            sentinel_lock.close()
            staging_lock.recheck()
        guards = ExitStack()
        if standalone_parent_lock is not None:
            guards.callback(standalone_parent_lock.close)
            result._staging_parent_lock = standalone_parent_lock
        guards.callback(staging_lock.close)
        if result._guard_stack is not None:
            guards.enter_context(result._guard_stack)
        result._guard_stack = guards
        staging_transferred = True
        parent_transferred = standalone_parent_lock is not None
        return result
    finally:
        if not staging_transferred:
            if result is not None:
                result.close()
            if staging_ownership_lock is None and root_created:
                try:
                    staging_lock.recheck()
                    if (
                        standalone_parent_lock is not None
                        and not any(staging.iterdir())
                    ):
                        delete_owned_child(standalone_parent_lock, staging_lock)
                except (OSError, SnapshotIntegrityError):
                    pass
                finally:
                    staging_lock.close()
        if standalone_parent_lock is not None and not parent_transferred:
            standalone_parent_lock.close()
        live_lock.close()


def _create_staging_snapshot_locked(
    data_root: Path,
    staging_root: Path,
    sentinel: Path,
    staging_ownership_lock: PathLock,
) -> SnapshotResult:
    live = _existing_absolute_directory(data_root, "data root")
    staging = _existing_absolute_directory(staging_root, "staging root")
    if _is_same_or_within(staging, live):
        raise ValueError("staging root must be outside the live data root")
    if set(staging.iterdir()) != {sentinel}:
        raise ValueError("staging root must be a new empty directory")

    source_database = live / DATABASE_FILENAME
    _validate_regular_file(live, source_database, label="live database")
    with ExitStack() as child_locks:
        anchored_directories: dict[Path, PathLock] = {}
        ledger: dict[str, SnapshotEntryIdentity] = {}
        ownership_locks: dict[str, PathLock] = {"": staging_ownership_lock}
        database_parent = staging / DATABASE_RELATIVE_PATH.parent
        _ensure_anchored_directory_chain(
            staging,
            database_parent,
            child_locks,
            anchored_directories,
            ledger,
            ownership_locks,
        )
        database_path = staging / DATABASE_RELATIVE_PATH
        (
            database_lock,
            database_digest,
            database_size,
            audit_head,
            referenced,
        ) = _online_sqlite_backup(
            source_database,
            database_path,
            ownership_locks[DATABASE_RELATIVE_PATH.parent.as_posix()],
        )
        child_locks.callback(database_lock.close)
        database_lock.recheck()
        _record_snapshot_entry(
            staging, database_path, database_lock, ledger
        )
        ownership_locks[DATABASE_RELATIVE_PATH.as_posix()] = database_lock
        physical = enumerate_physical_artifacts(live)
        _require_references_present(referenced, physical)

        copied: list[ManifestArtifact] = []
        for artifact in physical:
            source = live / Path(artifact.path)
            target = staging / Path(artifact.path)
            _ensure_anchored_directory_chain(
                staging,
                target.parent,
                child_locks,
                anchored_directories,
                ledger,
                ownership_locks,
            )
            digest, byte_size, artifact_lock = _copy_stable_file(
                live,
                source,
                staging,
                target,
                expected_digest=artifact.sha256,
                expected_size=artifact.byte_size,
                target_parent_lock=ownership_locks[
                    target.parent.relative_to(staging).as_posix()
                ],
            )
            copied.append(
                ManifestArtifact(
                    kind=artifact.kind,
                    path=artifact.path,
                    byte_size=byte_size,
                    sha256=digest,
                )
            )
            child_locks.callback(artifact_lock.close)
            _record_snapshot_entry(staging, target, artifact_lock, ledger)
            ownership_locks[target.relative_to(staging).as_posix()] = artifact_lock

        from finance_receipts.backup.versions import application_version, database_migrations
        # Read the already captured SQLite bytes, never the concurrently changing
        # live database. Its ownership lock is retained through manifest creation.
        database_lock.recheck()
        with closing(sqlite3.connect(database_path.as_uri()+"?mode=ro&immutable=1", uri=True)) as version_connection:
            captured_migrations = database_migrations(version_connection)
        database_lock.recheck()
        manifest = {
            "schema_version": MANIFEST_SCHEMA,
            "application_version": application_version(),
            "database_migrations": captured_migrations,
            "database": {
                "path": DATABASE_RELATIVE_PATH.as_posix(),
                "byte_size": database_size,
                "sha256": database_digest,
            },
            "audit_head": audit_head,
            "artifacts": [item.as_dict() for item in copied],
        }
        manifest_bytes = _canonical_manifest_bytes(manifest)
        manifest_path = staging / MANIFEST_FILENAME
        manifest_lock = _write_new_synced_file(
            manifest_path, manifest_bytes, staging_ownership_lock
        )
        child_locks.callback(manifest_lock.close)
        _record_snapshot_entry(staging, manifest_path, manifest_lock, ledger)
        ownership_locks[MANIFEST_FILENAME] = manifest_lock
        manifest_digest = sha256(manifest_bytes).hexdigest()
        manifest_hash_path = staging / MANIFEST_HASH_FILENAME
        manifest_hash_lock = _write_new_synced_file(
            manifest_hash_path,
            f"{manifest_digest}\n".encode("ascii"),
            staging_ownership_lock,
        )
        child_locks.callback(manifest_hash_lock.close)
        _record_snapshot_entry(staging, manifest_hash_path, manifest_hash_lock, ledger)
        ownership_locks[MANIFEST_HASH_FILENAME] = manifest_hash_lock
        cleanup_entries = _capture_snapshot_entries(
            staging,
            exclude={sentinel},
            expected=ledger,
            ownership_locks=ownership_locks,
        )
        owned_guards = child_locks.pop_all()
        return SnapshotResult(
            staging_root=staging,
            database_path=database_path,
            manifest_path=manifest_path,
            manifest_sha256=manifest_digest,
            audit_head=audit_head,
            entry_count=len(copied),
            cleanup_entries=cleanup_entries,
            _guard_stack=owned_guards,
            _ownership_locks=ownership_locks,
        )


def _ensure_anchored_directory_chain(
    root: Path,
    directory: Path,
    locks: ExitStack,
    anchored: dict[Path, PathLock],
    ledger: dict[str, SnapshotEntryIdentity],
    ownership_locks: dict[str, PathLock],
) -> None:
    relative = directory.relative_to(root)
    current = root
    for part in relative.parts:
        parent = current
        current = current / part
        if current in anchored:
            anchored[current].recheck()
            continue
        parent_relative = parent.relative_to(root).as_posix()
        if parent_relative == ".":
            parent_relative = ""
        parent_lock = ownership_locks[parent_relative]
        anchor = create_owned_child(
            parent_lock,
            current,
            label="staging child directory",
            directory=True,
        )
        locks.callback(anchor.close)
        anchor.recheck()
        anchored[current] = anchor
        _record_snapshot_entry(root, current, anchor, ledger)
        ownership_locks[current.relative_to(root).as_posix()] = anchor


def _record_snapshot_entry(
    root: Path,
    path: Path,
    entry_lock: PathLock,
    ledger: dict[str, SnapshotEntryIdentity],
) -> None:
    entry_lock.recheck()
    assert entry_lock.identity is not None
    assert entry_lock.native_final_path is not None
    relative = path.relative_to(root).as_posix()
    if relative in ledger:
        raise SnapshotIntegrityError("snapshot ledger contains a duplicate entry")
    ledger[relative] = SnapshotEntryIdentity(
        relative,
        entry_lock.identity,
        entry_lock.native_final_path,
    )


def _capture_snapshot_entries(
    root: Path,
    *,
    exclude: set[Path],
    expected: dict[str, SnapshotEntryIdentity],
    ownership_locks: dict[str, PathLock],
) -> tuple[SnapshotEntryIdentity, ...]:
    actual: dict[str, bool] = {}
    stack = [root]
    while stack:
        current = stack.pop()
        for entry in sorted(os.scandir(current), key=lambda item: item.name.casefold()):
            path = Path(entry.path)
            if path in exclude:
                continue
            metadata = os.lstat(path)
            if stat.S_ISLNK(metadata.st_mode) or _is_reparse_stat(metadata):
                raise SnapshotIntegrityError("snapshot entry uses a link or reparse point")
            is_directory = entry.is_dir(follow_symlinks=False)
            if not is_directory and not entry.is_file(follow_symlinks=False):
                raise SnapshotIntegrityError("snapshot entry has an unexpected type")
            relative = path.relative_to(root).as_posix()
            actual[relative] = is_directory
            if is_directory:
                stack.append(path)
    if set(actual) != set(expected):
        raise SnapshotIntegrityError("snapshot tree disagrees with its creation ledger")
    for relative, captured in expected.items():
        entry_lock = ownership_locks.get(relative)
        if entry_lock is None or entry_lock.directory != actual[relative]:
            raise SnapshotIntegrityError("snapshot ledger ownership lock is missing")
        entry_lock.recheck()
        if (
            not _stable_identity_equal(captured.identity, entry_lock.identity)
            or captured.native_final_path != entry_lock.native_final_path
        ):
            raise SnapshotIntegrityError("snapshot ledger identity changed")
    return tuple(sorted(expected.values(), key=lambda item: item.relative_path))


def referenced_artifacts_from_database(database_path: Path) -> tuple[ManifestArtifact, ...]:
    database = Path(database_path)
    try:
        with closing(
            sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as connection:
            return referenced_artifacts_from_connection(connection)
    except sqlite3.Error as exc:
        raise SnapshotIntegrityError("snapshot database truth could not be read") from exc


def referenced_artifacts_from_connection(
    connection: sqlite3.Connection,
) -> tuple[ManifestArtifact, ...]:
    references: list[ManifestArtifact] = []
    checkpoint_queries = ""
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_checkpoints'").fetchone():
        checkpoint_queries = (
            "UNION ALL SELECT 'provider-artifact', raw_response_path, NULL, NULL "
            "FROM provider_checkpoints WHERE raw_response_path IS NOT NULL "
            "UNION ALL SELECT 'provider-artifact', normalized_response_path, NULL, NULL "
            "FROM provider_checkpoints WHERE normalized_response_path IS NOT NULL "
        )
    rows = connection.execute(
        "SELECT 'evidence', evidence_path, sha256, byte_size FROM receipts "
        "UNION ALL "
        "SELECT 'provider-artifact', raw_response_path, NULL, NULL "
        "FROM ocr_attempts WHERE raw_response_path IS NOT NULL "
        + checkpoint_queries + "LIMIT ?",
        (MAX_DATABASE_REFERENCES + 1,),
    ).fetchall()
    if len(rows) > MAX_DATABASE_REFERENCES:
        raise SnapshotIntegrityError("database artifact reference limit exceeded")
    receipt_rows = [row[1:] for row in rows if row[0] == "evidence"]
    provider_rows = [(row[1],) for row in rows if row[0] == "provider-artifact"]
    raw_paths = [
        _controlled_path(relative)
        for relative, _digest, _byte_size in receipt_rows
    ] + [_controlled_path(relative) for (relative,) in provider_rows]
    _reject_case_collisions(raw_paths)
    for relative, digest, byte_size in receipt_rows:
        normalized_digest = _canonical_digest(digest)
        normalized_path = _controlled_path(relative)
        if normalized_path != relative_evidence_path(normalized_digest).as_posix():
            raise SnapshotIntegrityError(
                "evidence path is not canonical for its digest"
            )
        if type(byte_size) is not int or byte_size < 0:
            raise SnapshotIntegrityError("evidence byte size is invalid")
        references.append(
            ManifestArtifact(
                "evidence", normalized_path, byte_size, normalized_digest
            )
        )
    for (relative,) in provider_rows:
        normalized_path = _controlled_path(relative)
        digest = _canonical_digest(Path(normalized_path).name)
        if normalized_path != relative_provider_artifact_path(digest).as_posix():
            raise SnapshotIntegrityError(
                "provider artifact path is not canonical for its digest"
            )
        references.append(
            ManifestArtifact("provider-artifact", normalized_path, -1, digest)
        )
    return _deduplicate_artifacts(references, allow_unknown_size=True)


def enumerate_physical_artifacts(data_root: Path) -> tuple[ManifestArtifact, ...]:
    live = _existing_absolute_directory(data_root, "data root")
    artifacts: list[ManifestArtifact] = []
    for kind, relative_root in _ARTIFACT_ROOTS.items():
        root = live / relative_root
        if not os.path.lexists(root):
            continue
        _validate_directory_chain(live, root)
        for path in _walk_regular_files_no_follow(live, root):
            relative = path.relative_to(live).as_posix()
            digest = _canonical_digest(path.name)
            expected = (
                relative_evidence_path(digest)
                if kind == "evidence"
                else relative_provider_artifact_path(digest)
            ).as_posix()
            if relative != expected:
                raise SnapshotIntegrityError(
                    f"unexpected {kind} path structure: {relative}"
                )
            file_digest, byte_size = hash_stable_file(live, path, label=kind)
            if file_digest != digest:
                raise SnapshotIntegrityError(f"{kind} content hash mismatch")
            artifacts.append(
                ManifestArtifact(
                    kind=kind,
                    path=relative,
                    byte_size=byte_size,
                    sha256=digest,
                )
            )
            if len(artifacts) > MAX_MANIFEST_ENTRIES:
                raise SnapshotIntegrityError("manifest artifact limit exceeded")
    return _deduplicate_artifacts(artifacts, allow_unknown_size=False)


def audit_head_from_database(database_path: Path) -> str | None:
    database = Path(database_path)
    engine = create_engine(f"sqlite+pysqlite:///{database.as_posix()}")
    try:
        result = AuditStore(engine).verify()
        if not result.ok:
            raise SnapshotIntegrityError(
                "snapshot audit chain is invalid: " + "; ".join(result.errors)
            )
        with engine.connect() as connection:
            heads = connection.execute(
                text(
                    "SELECT event_hash FROM audit_events "
                    "WHERE event_hash NOT IN "
                    "(SELECT prev_hash FROM audit_events WHERE prev_hash IS NOT NULL)"
                )
            ).scalars().all()
        if not heads:
            return None
        if len(heads) != 1 or not _is_digest(heads[0]):
            raise SnapshotIntegrityError("snapshot audit head is invalid")
        return heads[0]
    finally:
        engine.dispose()


def audit_head_from_connection(connection: sqlite3.Connection) -> str | None:
    columns = (
        "id, occurred_at, actor_type, actor_id, action, object_type, object_id, "
        "before_version, after_version, result, correlation_id, prev_hash, event_hash"
    )
    cursor = connection.execute(f"SELECT {columns} FROM audit_events")
    names = tuple(item[0] for item in cursor.description)
    analysis = _analyze_chain(
        [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
    )
    if not analysis.ok:
        raise SnapshotIntegrityError(
            "snapshot audit chain is invalid: " + "; ".join(analysis.errors)
        )
    return analysis.head


def hash_stable_file(root: Path, path: Path, *, label: str) -> tuple[str, int]:
    root_path = Path(root)
    file_path = Path(path)
    before = _validate_regular_file(root_path, file_path, label=label)
    descriptor = _open_readonly_no_follow(file_path)
    try:
        opened_before = _metadata_from_stat(os.fstat(descriptor))
        if opened_before != before:
            raise SnapshotIntegrityError(f"{label} changed before reading")
        hasher = sha256()
        byte_size = 0
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            while True:
                chunk = stream.read(COPY_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
                byte_size += len(chunk)
        opened_after = _metadata_from_stat(os.fstat(descriptor))
    except OSError as exc:
        raise SnapshotIntegrityError(f"{label} could not be read") from exc
    finally:
        os.close(descriptor)
    after = _validate_regular_file(root_path, file_path, label=label)
    if before != opened_before or opened_before != opened_after or opened_after != after:
        raise SnapshotIntegrityError(f"{label} changed while reading")
    return hasher.hexdigest(), byte_size


def read_bounded_stable_file(
    root: Path,
    path: Path,
    *,
    label: str,
    max_bytes: int,
) -> bytes:
    """Read once through one no-follow descriptor after a pre-size check."""

    root_path = Path(root)
    file_path = Path(path)
    before = _validate_regular_file(root_path, file_path, label=label)
    if before.byte_size > max_bytes:
        raise SnapshotIntegrityError(f"{label} exceeds the size limit")
    descriptor = _open_readonly_no_follow(file_path)
    try:
        opened_before = _metadata_from_stat(os.fstat(descriptor))
        if opened_before != before:
            raise SnapshotIntegrityError(f"{label} changed before reading")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(descriptor, min(COPY_CHUNK_BYTES, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        content = b"".join(chunks)
        opened_after = _metadata_from_stat(os.fstat(descriptor))
    except OSError as exc:
        raise SnapshotIntegrityError(f"{label} could not be read") from exc
    finally:
        os.close(descriptor)
    if len(content) > max_bytes:
        raise SnapshotIntegrityError(f"{label} exceeds the size limit")
    after = _validate_regular_file(root_path, file_path, label=label)
    if before != opened_before or opened_before != opened_after or opened_after != after:
        raise SnapshotIntegrityError(f"{label} changed while reading")
    return content


def _online_sqlite_backup(
    source: Path, destination: Path, parent_lock: PathLock
) -> tuple[PathLock, str, int, str | None, tuple[ManifestArtifact, ...]]:
    transient_lock = create_owned_child(
        parent_lock,
        destination,
        label="database snapshot destination",
        directory=False,
        read_content=True,
    )
    try:
        with lock_path(
            source,
            label="live database",
            directory=False,
            allow_write_share=True,
        ) as source_lock:
            source_uri = source.as_uri() + "?mode=ro"
            try:
                source_lock.recheck()
                with closing(sqlite3.connect(source_uri, uri=True)) as source_connection:
                    source_lock.recheck()
                    transient_lock.recheck()
                    with closing(sqlite3.connect(":memory:")) as destination_connection:
                        source_connection.backup(destination_connection)
                        source_lock.recheck()
                        transient_lock.recheck()
                        integrity = destination_connection.execute(
                            "PRAGMA integrity_check"
                        ).fetchone()
                        if integrity != ("ok",):
                            raise SnapshotIntegrityError(
                                "database snapshot failed SQLite integrity check"
                            )
                        audit_head = audit_head_from_connection(destination_connection)
                        referenced = referenced_artifacts_from_connection(
                            destination_connection
                        )
                        serialized = destination_connection.serialize()
                        with _write_stream_for_lock(transient_lock) as target_stream:
                            target_stream.write(serialized)
                            target_stream.flush()
                            os.fsync(target_stream.fileno())
                        source_lock.recheck()
                        transient_lock.recheck()
            except sqlite3.Error as exc:
                raise SnapshotIntegrityError("SQLite online backup failed") from exc
        return (
            transient_lock,
            sha256(serialized).hexdigest(),
            len(serialized),
            audit_head,
            referenced,
        )
    except BaseException:
        transient_lock.close()
        raise


def _copy_stable_file(
    source_root: Path,
    source: Path,
    target_root: Path,
    target: Path,
    *,
    expected_digest: str,
    expected_size: int,
    target_parent_lock: PathLock,
) -> tuple[str, int, PathLock]:
    before = _validate_regular_file(source_root, source, label="artifact")
    if before.link_count != 1:
        raise SnapshotIntegrityError("artifact link count must be exactly one")
    _validate_directory_chain(target_root, target.parent)
    if os.path.lexists(target):
        raise SnapshotIntegrityError("staging artifact already exists")
    descriptor = _open_readonly_no_follow(source)
    target_stream: BinaryIO | None = None
    target_lock = create_owned_child(
        target_parent_lock,
        target,
        label="staged artifact ownership",
        directory=False,
        read_content=True,
    )
    try:
        opened_before = _metadata_from_stat(os.fstat(descriptor))
        if opened_before != before:
            raise SnapshotIntegrityError("artifact changed before copying")
        target_stream = _write_stream_for_lock(target_lock)
        hasher = sha256()
        byte_size = 0
        with os.fdopen(descriptor, "rb", closefd=False) as source_stream:
            while True:
                chunk = source_stream.read(COPY_CHUNK_BYTES)
                if not chunk:
                    break
                target_stream.write(chunk)
                hasher.update(chunk)
                byte_size += len(chunk)
        target_stream.flush()
        os.fsync(target_stream.fileno())
        target_stream.close()
        target_stream = None
        target_lock.recheck()
        opened_after = _metadata_from_stat(os.fstat(descriptor))
    except OSError as exc:
        target_lock.close()
        raise SnapshotIntegrityError("artifact copy failed") from exc
    finally:
        if target_stream is not None:
            target_stream.close()
        os.close(descriptor)
    after = _validate_regular_file(source_root, source, label="artifact")
    digest = hasher.hexdigest()
    if (
        before != opened_before
        or opened_before != opened_after
        or opened_after != after
        or digest != expected_digest
        or byte_size != expected_size
    ):
        target_lock.close()
        raise SnapshotIntegrityError("artifact changed while copying")
    target_metadata = _validate_regular_file(target_root, target, label="staged artifact")
    if target_metadata.link_count != 1:
        target_lock.close()
        raise SnapshotIntegrityError("staged artifact link count must be exactly one")
    target_lock.recheck()
    return digest, byte_size, target_lock


def _open_new_write_stream(path: Path) -> BinaryIO:
    if os.name != "nt":
        return path.open("xb")
    handle = _CreateFileW(
        _windows_extended_path(path),
        _GENERIC_WRITE | _FILE_READ_ATTRIBUTES,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE,
        None,
        _CREATE_NEW,
        _FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle == _INVALID_HANDLE_VALUE:
        raise SnapshotIntegrityError("staged artifact could not be created exclusively")
    try:
        descriptor = msvcrt.open_osfhandle(
            int(handle), os.O_WRONLY | getattr(os, "O_BINARY", 0)
        )
    except BaseException:
        _CloseHandle(handle)
        raise
    return os.fdopen(descriptor, "wb")


def _write_stream_for_lock(owned: PathLock) -> BinaryIO:
    if os.name != "nt" or owned.handle is None:
        raise SnapshotIntegrityError("owned write requires a Windows native handle")
    process = _GetCurrentProcess()
    duplicate = wintypes.HANDLE()
    if not _DuplicateHandle(
        process,
        owned.handle,
        process,
        ctypes.byref(duplicate),
        0,
        False,
        _DUPLICATE_SAME_ACCESS,
    ):
        raise SnapshotIntegrityError("owned staged handle could not be duplicated")
    try:
        descriptor = msvcrt.open_osfhandle(
            int(duplicate.value), os.O_WRONLY | getattr(os, "O_BINARY", 0)
        )
    except BaseException:
        _CloseHandle(duplicate)
        raise
    return os.fdopen(descriptor, "wb")


def _require_references_present(
    referenced: Iterable[ManifestArtifact], physical: Iterable[ManifestArtifact]
) -> None:
    physical_by_path = {artifact.path: artifact for artifact in physical}
    for reference in referenced:
        actual = physical_by_path.get(reference.path)
        if actual is None:
            raise SnapshotIntegrityError(
                f"database-referenced artifact is missing: {reference.path}"
            )
        if actual.kind != reference.kind or actual.sha256 != reference.sha256:
            raise SnapshotIntegrityError(
                f"database-referenced artifact disagrees with storage: {reference.path}"
            )
        if reference.byte_size >= 0 and actual.byte_size != reference.byte_size:
            raise SnapshotIntegrityError(
                f"database-referenced artifact size mismatch: {reference.path}"
            )


def _deduplicate_artifacts(
    artifacts: Iterable[ManifestArtifact], *, allow_unknown_size: bool
) -> tuple[ManifestArtifact, ...]:
    by_path: dict[str, ManifestArtifact] = {}
    by_case: dict[str, str] = {}
    for artifact in artifacts:
        case_key = artifact.path.casefold()
        prior_case = by_case.get(case_key)
        if prior_case is not None and prior_case != artifact.path:
            raise SnapshotIntegrityError(
                f"artifact path case collision: {prior_case} / {artifact.path}"
            )
        by_case[case_key] = artifact.path
        prior = by_path.get(artifact.path)
        if prior is None:
            by_path[artifact.path] = artifact
            continue
        same = (
            prior.kind == artifact.kind
            and prior.sha256 == artifact.sha256
            and (
                prior.byte_size == artifact.byte_size
                or (
                    allow_unknown_size
                    and (prior.byte_size < 0 or artifact.byte_size < 0)
                )
            )
        )
        if not same:
            raise SnapshotIntegrityError(f"duplicate artifact path: {artifact.path}")
        if prior.byte_size < 0 <= artifact.byte_size:
            by_path[artifact.path] = artifact
    return tuple(
        sorted(by_path.values(), key=lambda item: (item.path.casefold(), item.path))
    )


def _walk_regular_files_no_follow(root: Path, directory: Path) -> Iterable[Path]:
    pending = [directory]
    while pending:
        current = pending.pop()
        _validate_directory_chain(root, current)
        try:
            entries = sorted(os.scandir(current), key=lambda item: item.name.casefold())
        except OSError as exc:
            raise SnapshotIntegrityError("artifact directory could not be read") from exc
        directories: list[Path] = []
        for entry in entries:
            path = Path(entry.path)
            try:
                metadata = os.lstat(path)
            except OSError as exc:
                raise SnapshotIntegrityError("artifact entry could not be inspected") from exc
            if _is_reparse_stat(metadata) or entry.is_symlink():
                raise SnapshotIntegrityError("artifact path uses a symlink or reparse point")
            if stat.S_ISDIR(metadata.st_mode):
                directories.append(path)
            elif stat.S_ISREG(metadata.st_mode):
                if metadata.st_nlink != 1:
                    raise SnapshotIntegrityError("artifact link count must be exactly one")
                yield path
            else:
                raise SnapshotIntegrityError("unexpected artifact file type")
        pending.extend(reversed(directories))


def _reject_case_collisions(paths: Iterable[str]) -> None:
    seen: dict[str, str] = {}
    for path in paths:
        key = path.casefold()
        prior = seen.get(key)
        if prior is not None and prior != path:
            raise SnapshotIntegrityError(
                f"artifact path case collision: {prior} / {path}"
            )
        seen[key] = path


def _existing_absolute_directory(path: Path, label: str) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        raise ValueError(f"{label} must be absolute")
    lexical = Path(os.path.abspath(candidate))
    if not os.path.lexists(lexical):
        raise ValueError(f"{label} must exist")
    _validate_existing_ancestors_no_reparse(lexical)
    metadata = os.lstat(lexical)
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError(f"{label} must be a directory")
    return lexical


def _validate_existing_ancestors_no_reparse(path: Path) -> None:
    parts = path.parts
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        if not os.path.lexists(current):
            continue
        metadata = os.lstat(current)
        if _is_reparse_stat(metadata) or current.is_symlink() or _is_junction(current):
            raise SnapshotIntegrityError("path uses a symlink or Windows reparse point")


def _validate_directory_chain(root: Path, path: Path) -> None:
    try:
        relative = Path(path).relative_to(root)
    except ValueError as exc:
        raise SnapshotIntegrityError("path escapes controlled root") from exc
    current = root
    _validate_existing_ancestors_no_reparse(root)
    for part in relative.parts:
        current = current / part
        if not os.path.lexists(current):
            raise SnapshotIntegrityError("controlled path component is missing")
        metadata = os.lstat(current)
        if _is_reparse_stat(metadata) or current.is_symlink() or _is_junction(current):
            raise SnapshotIntegrityError("path uses a symlink or Windows reparse point")
        if not stat.S_ISDIR(metadata.st_mode):
            raise SnapshotIntegrityError("controlled path component is not a directory")


def _validate_regular_file(root: Path, path: Path, *, label: str) -> _FileMetadata:
    _validate_directory_chain(root, Path(path).parent)
    try:
        metadata = os.lstat(path)
    except OSError as exc:
        raise SnapshotIntegrityError(f"{label} is missing or unreadable") from exc
    if _is_reparse_stat(metadata) or Path(path).is_symlink() or _is_junction(Path(path)):
        raise SnapshotIntegrityError(f"{label} uses a symlink or reparse point")
    if not stat.S_ISREG(metadata.st_mode):
        raise SnapshotIntegrityError(f"{label} is not a regular file")
    if metadata.st_nlink != 1:
        raise SnapshotIntegrityError(f"{label} link count must be exactly one")
    return _metadata_from_stat(metadata)


def _metadata_from_stat(metadata: os.stat_result) -> _FileMetadata:
    return _FileMetadata(
        device=metadata.st_dev,
        inode=metadata.st_ino,
        byte_size=metadata.st_size,
        modified_ns=metadata.st_mtime_ns,
        link_count=metadata.st_nlink,
    )


def _open_readonly_no_follow(path: Path) -> int:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        return os.open(path, flags)
    except OSError as exc:
        raise SnapshotIntegrityError("regular file could not be opened without following links") from exc


def _controlled_path(value: object) -> str:
    try:
        return validate_controlled_relative_path(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise SnapshotIntegrityError("artifact must use a controlled relative path") from exc


def _canonical_digest(value: object) -> str:
    if type(value) is not str:
        raise SnapshotIntegrityError("artifact digest must be text")
    if not _is_digest(value) or value != value.lower():
        raise SnapshotIntegrityError("artifact digest must be canonical SHA-256")
    return value


def _is_digest(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 64
        and all(character in string.hexdigits for character in value)
    )


def _canonical_manifest_bytes(manifest: dict[str, object]) -> bytes:
    encoded = (
        json.dumps(
            manifest,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise SnapshotIntegrityError("manifest exceeds bounded size")
    return encoded


def _write_new_synced_file(
    path: Path, body: bytes, parent_lock: PathLock
) -> PathLock:
    stream: BinaryIO | None = None
    ownership_lock = create_owned_child(
        parent_lock,
        path,
        label="snapshot metadata ownership",
        directory=False,
        read_content=True,
    )
    try:
        stream = _write_stream_for_lock(ownership_lock)
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())
        stream.close()
        stream = None
        ownership_lock.recheck()
        return ownership_lock
    except OSError as exc:
        ownership_lock.close()
        raise SnapshotIntegrityError("snapshot metadata could not be written") from exc
    finally:
        if stream is not None:
            stream.close()


def _is_reparse_stat(metadata: os.stat_result) -> bool:
    attributes = getattr(metadata, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & reparse_flag)


def _is_junction(path: Path) -> bool:
    checker = getattr(path, "is_junction", None)
    return bool(checker is not None and checker())


def _is_same_or_within(candidate: Path, parent: Path) -> bool:
    try:
        common = os.path.commonpath((os.path.normcase(candidate), os.path.normcase(parent)))
    except ValueError:
        return False
    return common == os.path.normcase(parent)
