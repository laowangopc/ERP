import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Callable, Mapping

import pytest

from finance_receipts.ingest.file_validation import MAX_FILE_BYTES
from finance_receipts.security.credentials import (
    DASHSCOPE_API_KEY_ACCOUNT,
    DEEPSEEK_API_KEY_ACCOUNT,
    CredentialUnavailable,
    WindowsCredentialManager,
)


MAX_LIVE_MANIFEST_BYTES = 1024 * 1024


def _skip(reason: str) -> None:
    pytest.skip(f"BLOCKED-EXTERNAL: {reason}")


def _is_link_or_reparse(path: Path) -> bool:
    try:
        metadata = path.stat(follow_symlinks=False)
    except OSError:
        return True
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _is_expected_no_follow(path: Path, *, directory: bool) -> bool:
    try:
        metadata = path.stat(follow_symlinks=False)
    except OSError:
        return False
    if _is_link_or_reparse(path):
        return False
    return stat.S_ISDIR(metadata.st_mode) if directory else stat.S_ISREG(metadata.st_mode)


def _stat_identity(metadata: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (
        int(metadata.st_dev),
        int(metadata.st_ino),
        int(metadata.st_mode),
        int(metadata.st_size),
        int(metadata.st_mtime_ns),
        int(getattr(metadata, "st_file_attributes", 0)),
    )


def _directory_identity(metadata: os.stat_result) -> tuple[int, int, int, int]:
    return (
        int(metadata.st_dev),
        int(metadata.st_ino),
        int(metadata.st_mode),
        int(getattr(metadata, "st_file_attributes", 0)),
    )


def _require_no_follow_path(
    path: Path,
    *,
    directory: bool,
    maximum_bytes: int | None = None,
) -> os.stat_result:
    try:
        metadata = path.stat(follow_symlinks=False)
    except OSError as error:
        raise OSError("live boundary path is unavailable") from error
    if _is_link_or_reparse(path):
        raise OSError("live boundary path is linked or reparsed")
    expected_type = stat.S_ISDIR(metadata.st_mode) if directory else stat.S_ISREG(metadata.st_mode)
    if not expected_type:
        raise OSError("live boundary path has the wrong type")
    if not directory:
        if metadata.st_size <= 0:
            raise OSError("live boundary file is empty")
        if maximum_bytes is not None and metadata.st_size > maximum_bytes:
            raise OSError("live boundary file exceeds its size cap")
    return metadata


def _lexical_absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _validate_project_ancestor_chain(project_root: Path) -> Path:
    root = _lexical_absolute(project_root)
    chain = tuple(reversed((root, *root.parents)))
    if not chain or chain[0] != Path(root.anchor):
        raise OSError("project root has no stable volume anchor")
    for entry in chain:
        _require_no_follow_path(entry, directory=True)
    return root


def _validate_live_boundary(project_root: Path) -> tuple[Path, Path, Path, Path]:
    root = _validate_project_ancestor_chain(project_root)
    fixtures = root / "fixtures"
    manifest = fixtures / "manifest.json"
    generated = fixtures / "generated"
    _require_no_follow_path(fixtures, directory=True)
    _require_no_follow_path(manifest, directory=False, maximum_bytes=MAX_LIVE_MANIFEST_BYTES)
    _require_no_follow_path(generated, directory=True)
    return root, fixtures, manifest, generated


def _open_windows_no_follow(path: Path) -> int:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    handle = create_file(
        os.fspath(path),
        0x80000000,
        0x00000001 | 0x00000002 | 0x00000004,
        None,
        3,
        0x00000080 | 0x00200000 | 0x08000000,
        None,
    )
    invalid_handle = wintypes.HANDLE(-1).value
    if handle == invalid_handle:
        raise ctypes.WinError(ctypes.get_last_error())
    get_file_type = kernel32.GetFileType
    get_file_type.argtypes = (wintypes.HANDLE,)
    get_file_type.restype = wintypes.DWORD
    class FileAttributeTagInfo(ctypes.Structure):
        _fields_ = (
            ("file_attributes", wintypes.DWORD),
            ("reparse_tag", wintypes.DWORD),
        )

    handle_info = FileAttributeTagInfo()
    get_handle_info = kernel32.GetFileInformationByHandleEx
    get_handle_info.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    get_handle_info.restype = wintypes.BOOL
    if (
        get_file_type(handle) != 0x0001
        or not get_handle_info(handle, 9, ctypes.byref(handle_info), ctypes.sizeof(handle_info))
        or handle_info.file_attributes & 0x00000400
        or handle_info.file_attributes & 0x00000010
    ):
        kernel32.CloseHandle(handle)
        raise OSError("live input handle is not a regular no-follow disk file")
    try:
        return msvcrt.open_osfhandle(int(handle), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except BaseException:
        kernel32.CloseHandle(handle)
        raise


def _open_no_follow(path: Path) -> int:
    if os.name == "nt":
        return _open_windows_no_follow(path)
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise OSError("no-follow file open is unavailable")
    return os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | no_follow)


def _read_chunk(descriptor: int, size: int) -> bytes:
    return os.read(descriptor, size)


def _read_no_follow_bounded(path: Path, maximum_bytes: int) -> bytes:
    before = _require_no_follow_path(path, directory=False, maximum_bytes=maximum_bytes)
    descriptor = _open_no_follow(path)
    try:
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or _stat_identity(opened) != _stat_identity(before)
        ):
            raise OSError("live input identity changed during no-follow open")
        payload = bytearray()
        while len(payload) <= maximum_bytes:
            chunk = _read_chunk(descriptor, min(64 * 1024, maximum_bytes + 1 - len(payload)))
            if not chunk:
                break
            payload.extend(chunk)
        after_handle = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    after_path = _require_no_follow_path(path, directory=False, maximum_bytes=maximum_bytes)
    expected = _stat_identity(before)
    if (
        len(payload) > maximum_bytes
        or len(payload) != before.st_size
        or _stat_identity(opened) != expected
        or _stat_identity(after_handle) != expected
        or _stat_identity(after_path) != expected
    ):
        raise OSError("live input changed during bounded read")
    return bytes(payload)


def _safe_regular_entries(generated: Path) -> tuple[Path, ...]:
    before = _require_no_follow_path(generated, directory=True)
    try:
        with os.scandir(generated) as scanner:
            names = tuple(entry.name for entry in scanner)
    except OSError as error:
        raise OSError("live artifact directory cannot be enumerated") from error
    entries: list[Path] = []
    for name in names:
        if name in {"", ".", ".."} or Path(name).name != name:
            raise OSError("live artifact entry name is invalid")
        entry = generated / name
        _require_no_follow_path(entry, directory=False, maximum_bytes=MAX_FILE_BYTES)
        entries.append(entry)
    after = _require_no_follow_path(generated, directory=True)
    if _directory_identity(before) != _directory_identity(after):
        raise OSError("live artifact directory identity changed")
    return tuple(entries)


def _registered_live_samples(project_root: Path) -> None:
    try:
        _, _, manifest_path, generated_root = _validate_live_boundary(project_root)
        manifest_bytes = _read_no_follow_bounded(manifest_path, MAX_LIVE_MANIFEST_BYTES)
        _validate_live_boundary(project_root)

        def strict_object(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    _skip("Task 13 manifest contains duplicate JSON keys")
                value[key] = item
            return value

        manifest = json.loads(
            manifest_bytes.decode("utf-8"),
            object_pairs_hook=strict_object,
        )
        if type(manifest) is not dict or type(manifest.get("samples")) is not list:
            _skip("Task 13 registered manifest is invalid")
        expected_ids = [f"S{number:02d}" for number in range(1, 31)]
        actual_ids = [item.get("id") if type(item) is dict else None for item in manifest["samples"]]
        if actual_ids != expected_ids:
            _skip("Task 13 manifest must contain ordered unique S01-S30")
        for item in manifest["samples"]:
            expected_hash = item.get("sha256")
            if (
                item.get("provenance") != "synthetic"
                or item.get("authorization") != "synthetic"
                or type(expected_hash) is not str
                or re.fullmatch(r"[0-9a-f]{64}", expected_hash) is None
            ):
                _skip("Task 13 sample metadata is invalid")
        if manifest["samples"][25].get("exact_duplicate_of") != "S01":
            _skip("Task 13 S26 exact-duplicate contract is unavailable")
        if manifest["samples"][29].get("contains_prompt_injection") is not True:
            _skip("Task 13 S30 prompt-injection contract is unavailable")
        _validate_live_boundary(project_root)
        entries = _safe_regular_entries(generated_root)
        for sample_id in ("S01", "S30"):
            matches = [
                item
                for item in manifest["samples"]
                if type(item) is dict and item.get("id") == sample_id
            ]
            if len(matches) != 1:
                _skip("registered S01/S30 entry is missing or ambiguous")
            expected_hash = matches[0].get("sha256")
            candidates = [path for path in entries if path.stem == sample_id]
            if len(candidates) != 1:
                _skip("registered S01/S30 artifact identity is missing or ambiguous")
            _validate_live_boundary(project_root)
            actual_hash = hashlib.sha256(
                _read_no_follow_bounded(candidates[0], MAX_FILE_BYTES)
            ).hexdigest()
            _validate_live_boundary(project_root)
            if actual_hash != expected_hash:
                _skip("registered S01/S30 hash does not match")
    except (OSError, UnicodeError, json.JSONDecodeError):
        _skip("Task 13 registered manifest cannot be verified")


def _run_live_gate(
    *,
    environ: Mapping[str, str],
    platform: str,
    project_root: Path,
    credential_factory: Callable[[], object],
    network_probe: Callable[[], object],
) -> None:
    if environ.get("WZ_FINANCE_LIVE_CLOUD") != "1":
        _skip("WZ_FINANCE_LIVE_CLOUD is not enabled")
    if platform != "win32":
        _skip("Windows Credential Manager is unavailable")
    _registered_live_samples(project_root)
    if environ.get("WZ_FINANCE_LIVE_PROVIDER_DATA_TERMS_APPROVED") != "1":
        _skip("provider/data-term approval is not registered")
    if environ.get("WZ_FINANCE_LIVE_PROFILE_REGISTERED") != "1":
        _skip("current official profile live registration is unavailable")

    # All known non-secret blockers have passed. Vault access is intentionally last.
    del network_probe
    credentials = credential_factory()
    try:
        credentials.get_secret(DASHSCOPE_API_KEY_ACCOUNT)
        credentials.get_secret(DEEPSEEK_API_KEY_ACCOUNT)
    except CredentialUnavailable:
        _skip("provider vault credentials are unavailable")
    _skip("real provider execution is not authorized in Task 10")


def _write_registered_manifest(
    root: Path,
    *,
    omit_sample: bool = False,
    corrupt_hash: bool = False,
    authorized: bool = True,
    duplicate_sample: bool = False,
    extra_sample: bool = False,
    wrong_provenance: bool = False,
    wrong_s26_duplicate: bool = False,
    missing_s30_injection: bool = False,
) -> None:
    root.mkdir(parents=True)
    samples = []
    for number in range(1, 31):
        sample_id = f"S{number:02d}"
        if omit_sample and sample_id == "S30": continue
        content = f"synthetic-{sample_id}".encode()
        if sample_id in {"S01", "S30"}: (root / f"{sample_id}.bin").write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        if corrupt_hash and sample_id == "S30":
            digest = "0" * 64
        samples.append(
            {
                "id": sample_id,
                "provenance": "captured" if wrong_provenance and sample_id == "S01" else "synthetic",
                "sha256": digest,
                "authorization": "synthetic" if authorized else "denied",
                "source": {"kind": "generated", "version": 1},
                **(
                    {"exact_duplicate_of": "S02" if wrong_s26_duplicate else "S01"}
                    if sample_id == "S26" else {}
                ),
                **(
                    {"contains_prompt_injection": False}
                    if sample_id == "S30" and missing_s30_injection
                    else {"contains_prompt_injection": True}
                    if sample_id == "S30" else {}
                ),
            }
        )
    if duplicate_sample:
        samples.append(dict(samples[0]))
    if extra_sample:
        samples.append({"id": "S31"})
    (root.parent / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "task13-plan-shaped/v7",
                "generator": {"name": "task13", "additive": True},
                "samples": samples,
            },
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    "missing_gate",
    [
        "flag",
        "platform",
        "manifest",
        "sample",
        "hash",
        "authorization",
        "duplicate-sample",
        "extra-sample",
        "duplicate-json-key",
        "provenance",
        "s26-duplicate",
        "s30-injection",
        "fixtures-root-linked",
        "generated-root-linked",
        "manifest-linked",
        "multiple-artifacts",
        "nested-artifact",
        "linked-artifact",
        "provider-approval",
        "profile-registration",
    ],
)
def test_each_missing_nonsecret_live_gate_skips_before_vault_or_network(
    missing_gate: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generated = tmp_path / "fixtures" / "generated"
    environ = {
        "WZ_FINANCE_LIVE_CLOUD": "1",
        "WZ_FINANCE_LIVE_PROVIDER_DATA_TERMS_APPROVED": "1",
        "WZ_FINANCE_LIVE_PROFILE_REGISTERED": "1",
    }
    platform = "win32"
    if missing_gate == "flag":
        environ.pop("WZ_FINANCE_LIVE_CLOUD")
    elif missing_gate == "platform":
        platform = "linux"
    elif missing_gate != "manifest":
        _write_registered_manifest(
            generated,
            omit_sample=missing_gate == "sample",
            corrupt_hash=missing_gate == "hash",
            authorized=missing_gate != "authorization",
            duplicate_sample=missing_gate == "duplicate-sample",
            extra_sample=missing_gate == "extra-sample",
            wrong_provenance=missing_gate == "provenance",
            wrong_s26_duplicate=missing_gate == "s26-duplicate",
            missing_s30_injection=missing_gate == "s30-injection",
        )
        if missing_gate == "multiple-artifacts":
            (generated / "S01.dat").write_bytes(b"synthetic-S01")
        elif missing_gate == "nested-artifact":
            nested = generated / "nested"
            nested.mkdir()
            (nested / "S01.dat").write_bytes(b"synthetic-S01")
        elif missing_gate == "linked-artifact":
            linked = generated / "linked-entry"
            linked.write_bytes(b"synthetic-S01")
            original = _is_link_or_reparse
            monkeypatch.setattr(
                sys.modules[__name__],
                "_is_link_or_reparse",
                lambda path: path == linked or original(path),
            )
        elif missing_gate == "duplicate-json-key":
            manifest = generated.parent / "manifest.json"
            text = _read_no_follow_bounded(manifest, MAX_LIVE_MANIFEST_BYTES).decode("utf-8")
            manifest.write_text(text.replace('{"schema_version"', '{"samples":[],"schema_version"'), encoding="utf-8")
        if missing_gate in {"fixtures-root-linked", "generated-root-linked", "manifest-linked"}:
            linked_path = {
                "fixtures-root-linked": generated.parent,
                "generated-root-linked": generated,
                "manifest-linked": generated.parent / "manifest.json",
            }[missing_gate]
            original = _is_link_or_reparse
            monkeypatch.setattr(
                sys.modules[__name__],
                "_is_link_or_reparse",
                lambda path: path == linked_path or original(path),
            )
    if missing_gate == "provider-approval":
        environ.pop("WZ_FINANCE_LIVE_PROVIDER_DATA_TERMS_APPROVED")
    if missing_gate == "profile-registration":
        environ.pop("WZ_FINANCE_LIVE_PROFILE_REGISTERED")

    vault_constructions: list[bool] = []

    def exploding_vault():
        vault_constructions.append(True)
        raise AssertionError("vault constructed before all non-secret gates")

    def exploding_network():
        raise AssertionError("network contacted before all non-secret gates")

    with pytest.raises(pytest.skip.Exception, match="BLOCKED-EXTERNAL"):
        _run_live_gate(
            environ=environ,
            platform=platform,
            project_root=generated.parents[1],
            credential_factory=exploding_vault,
            network_probe=exploding_network,
        )

    assert vault_constructions == []


def test_vault_accounts_are_read_only_after_every_nonsecret_gate(
    tmp_path: Path,
) -> None:
    generated = tmp_path / "fixtures" / "generated"
    _write_registered_manifest(generated)
    events: list[str] = []

    class Credentials:
        def get_secret(self, account: str) -> str:
            events.append(f"read:{account}")
            return "sk-synthetic"

    def credential_factory():
        events.append("construct")
        return Credentials()

    with pytest.raises(pytest.skip.Exception, match="BLOCKED-EXTERNAL"):
        _run_live_gate(
            environ={
                "WZ_FINANCE_LIVE_CLOUD": "1",
                "WZ_FINANCE_LIVE_PROVIDER_DATA_TERMS_APPROVED": "1",
                "WZ_FINANCE_LIVE_PROFILE_REGISTERED": "1",
            },
            platform="win32",
            project_root=generated.parents[1],
            credential_factory=credential_factory,
            network_probe=lambda: events.append("network"),
        )

    assert events == [
        "construct",
        "read:dashscope-api-key",
        "read:deepseek-api-key",
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junction regression")
@pytest.mark.parametrize("linked_root", ["fixtures", "generated"])
def test_actual_windows_junction_roots_skip_before_vault_or_network(
    tmp_path: Path,
    linked_root: str,
) -> None:
    import _winapi

    fixtures = tmp_path / "fixtures"
    generated = fixtures / "generated"
    if linked_root == "fixtures":
        target = tmp_path / "fixtures-target"
        _write_registered_manifest(target / "generated")
        _winapi.CreateJunction(str(target), str(fixtures))
    else:
        _write_registered_manifest(generated)
        target = tmp_path / "generated-target"
        generated.rename(target)
        _winapi.CreateJunction(str(target), str(generated))

    with pytest.raises(pytest.skip.Exception, match="BLOCKED-EXTERNAL"):
        _run_live_gate(
            environ={
                "WZ_FINANCE_LIVE_CLOUD": "1",
                "WZ_FINANCE_LIVE_PROVIDER_DATA_TERMS_APPROVED": "1",
                "WZ_FINANCE_LIVE_PROFILE_REGISTERED": "1",
            },
            platform="win32",
            project_root=generated.parents[1],
            credential_factory=lambda: pytest.fail("vault constructed through junction"),
            network_probe=lambda: pytest.fail("network reached through junction"),
        )


def test_actual_manifest_symlink_skips_before_vault_or_network(tmp_path: Path) -> None:
    generated = tmp_path / "fixtures" / "generated"
    _write_registered_manifest(generated)
    manifest = generated.parent / "manifest.json"
    target = tmp_path / "manifest-target.json"
    manifest.replace(target)
    try:
        manifest.symlink_to(target)
    except OSError:
        pytest.skip("file symlink creation unavailable")

    with pytest.raises(pytest.skip.Exception, match="BLOCKED-EXTERNAL"):
        _run_live_gate(
            environ={
                "WZ_FINANCE_LIVE_CLOUD": "1",
                "WZ_FINANCE_LIVE_PROVIDER_DATA_TERMS_APPROVED": "1",
                "WZ_FINANCE_LIVE_PROFILE_REGISTERED": "1",
            },
            platform="win32",
            project_root=generated.parents[1],
            credential_factory=lambda: pytest.fail("vault constructed through manifest link"),
            network_probe=lambda: pytest.fail("network reached through manifest link"),
        )


def _assert_live_boundary_blocks_without_external_access(project_root: Path) -> None:
    events: list[str] = []
    with pytest.raises(pytest.skip.Exception, match="BLOCKED-EXTERNAL"):
        _run_live_gate(
            environ={
                "WZ_FINANCE_LIVE_CLOUD": "1",
                "WZ_FINANCE_LIVE_PROVIDER_DATA_TERMS_APPROVED": "1",
                "WZ_FINANCE_LIVE_PROFILE_REGISTERED": "1",
            },
            platform="win32",
            project_root=project_root,
            credential_factory=lambda: events.append("vault"),
            network_probe=lambda: events.append("network"),
        )
    assert events == []


@pytest.mark.parametrize("rejected", ["project-root", "existing-ancestor"])
def test_project_root_and_every_existing_ancestor_are_rejected_without_following(
    rejected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = tmp_path / "project"
    _write_registered_manifest(project_root / "fixtures" / "generated")
    rejected_path = project_root if rejected == "project-root" else project_root.parent
    original = _is_link_or_reparse
    monkeypatch.setattr(
        sys.modules[__name__],
        "_is_link_or_reparse",
        lambda path: path == rejected_path or original(path),
    )

    _assert_live_boundary_blocks_without_external_access(project_root)


@pytest.mark.parametrize("target", ["manifest-zero", "manifest-oversize", "sample-zero", "sample-oversize"])
def test_zero_or_oversize_live_inputs_skip_before_vault_or_network(
    target: str,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    generated = project_root / "fixtures" / "generated"
    _write_registered_manifest(generated)
    manifest = generated.parent / "manifest.json"
    if target == "manifest-zero":
        manifest.write_bytes(b"")
    elif target == "manifest-oversize":
        manifest.write_bytes(
            _read_no_follow_bounded(manifest, MAX_LIVE_MANIFEST_BYTES)
            + b" " * MAX_LIVE_MANIFEST_BYTES
        )
    else:
        sample = generated / "S01.bin"
        payload = b"" if target == "sample-zero" else b"x" * (MAX_FILE_BYTES + 1)
        sample.write_bytes(payload)
        value = json.loads(
            _read_no_follow_bounded(manifest, MAX_LIVE_MANIFEST_BYTES).decode("utf-8")
        )
        value["samples"][0]["sha256"] = hashlib.sha256(payload).hexdigest()
        manifest.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")

    _assert_live_boundary_blocks_without_external_access(project_root)


@pytest.mark.parametrize("target", ["manifest", "sample"])
def test_replacement_during_bounded_read_skips_before_vault_or_network(
    target: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = tmp_path / "project"
    generated = project_root / "fixtures" / "generated"
    _write_registered_manifest(generated)
    selected = generated.parent / "manifest.json" if target == "manifest" else generated / "S01.bin"
    replacement = selected.with_name(f"{selected.name}.replacement")
    original_read_chunk = _read_chunk
    replaced = False
    read_calls = 0
    trigger_call = 1 if target == "manifest" else 3

    def replace_while_open(descriptor: int, size: int) -> bytes:
        nonlocal read_calls, replaced
        read_calls += 1
        chunk = original_read_chunk(descriptor, size)
        if not replaced and read_calls == trigger_call:
            selected.replace(replacement)
            limit = MAX_LIVE_MANIFEST_BYTES if target == "manifest" else MAX_FILE_BYTES
            selected.write_bytes(_read_no_follow_bounded(replacement, limit))
            replaced = True
        return chunk

    monkeypatch.setattr(sys.modules[__name__], "_read_chunk", replace_while_open)
    _assert_live_boundary_blocks_without_external_access(project_root)
    assert replaced is True


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junction regression")
@pytest.mark.parametrize("junction_location", ["project-root", "ancestor"])
def test_actual_windows_project_path_junction_skips_before_vault_or_network(
    junction_location: str,
    tmp_path: Path,
) -> None:
    import _winapi

    if junction_location == "project-root":
        project_root = tmp_path / "project"
        target = tmp_path / "project-target"
        _write_registered_manifest(target / "fixtures" / "generated")
        _winapi.CreateJunction(str(target), str(project_root))
    else:
        linked_ancestor = tmp_path / "linked-ancestor"
        target = tmp_path / "ancestor-target"
        project_root = linked_ancestor / "project"
        _write_registered_manifest(target / "project" / "fixtures" / "generated")
        _winapi.CreateJunction(str(target), str(linked_ancestor))

    _assert_live_boundary_blocks_without_external_access(project_root)


@pytest.mark.live_cloud
def test_live_cloud_requires_explicit_flag_vault_profiles_and_registered_samples(
) -> None:
    _run_live_gate(
        environ=os.environ,
        platform=sys.platform,
        project_root=Path(__file__).parents[3],
        credential_factory=WindowsCredentialManager,
        network_probe=lambda: None,
    )
