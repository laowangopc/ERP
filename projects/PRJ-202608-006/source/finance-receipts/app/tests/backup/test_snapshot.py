from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Thread
import time
import uuid

import pytest
from sqlalchemy.orm import Session

from finance_receipts.audit.service import AuditStore
from finance_receipts.ingest.evidence_store import relative_evidence_path
from finance_receipts.persistence.database import (
    DATABASE_FILENAME,
    create_engine_for_root,
)
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import OcrAttempt, Receipt
from finance_receipts.providers.artifacts import relative_provider_artifact_path


def _backup_module():
    return import_module("finance_receipts.backup.sqlite_snapshot")


def _digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def _write_truth_file(data_root: Path, relative: Path, body: bytes) -> None:
    target = data_root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)


def _build_live_truth(tmp_path: Path, *, evidence_body: bytes = b"synthetic receipt"):
    data_root = (tmp_path / "live").resolve()
    data_root.mkdir()
    upgrade_database(data_root)

    evidence_digest = _digest(evidence_body)
    evidence_relative = relative_evidence_path(evidence_digest)
    provider_body = b'{"synthetic":true}'
    provider_digest = _digest(provider_body)
    provider_relative = relative_provider_artifact_path(provider_digest)
    _write_truth_file(data_root, evidence_relative, evidence_body)
    _write_truth_file(data_root, provider_relative, provider_body)

    receipt_id = str(uuid.uuid4())
    engine = create_engine_for_root(data_root)
    with Session(engine) as session:
        session.add(
            Receipt(
                id=receipt_id,
                sha256=evidence_digest,
                byte_size=len(evidence_body),
                mime_type="application/pdf",
                evidence_path=evidence_relative.as_posix(),
                state="REVIEW_REQUIRED",
                row_version=1,
            )
        )
        session.flush()
        session.add(
            OcrAttempt(
                id=str(uuid.uuid4()),
                receipt_id=receipt_id,
                provider="fake",
                model="fake-v1",
                request_fingerprint="a" * 64,
                status="SUCCEEDED",
                raw_response_path=provider_relative.as_posix(),
                cost_fen=0,
            )
        )
        session.commit()

    audit_event = AuditStore(engine).append(
        id=str(uuid.uuid4()),
        occurred_at=datetime(2026, 8, 26, tzinfo=timezone.utc),
        actor_type="system",
        actor_id=None,
        action="synthetic_truth_created",
        object_type="receipt",
        object_id=receipt_id,
        before_version=None,
        after_version=1,
        result="success",
        correlation_id=str(uuid.uuid4()),
    )
    return {
        "data_root": data_root,
        "receipt_id": receipt_id,
        "evidence_body": evidence_body,
        "evidence_digest": evidence_digest,
        "evidence_relative": evidence_relative,
        "provider_body": provider_body,
        "provider_digest": provider_digest,
        "provider_relative": provider_relative,
        "audit_head": audit_event.event_hash,
    }


def test_tc_bak_snapshot_captures_committed_wal_and_complete_manifest(
    tmp_path: Path,
) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    data_root = truth["data_root"]
    database_path = data_root / DATABASE_FILENAME

    writer = sqlite3.connect(database_path)
    try:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute(
            "UPDATE receipts SET row_version = 2 WHERE id = ?",
            (truth["receipt_id"],),
        )
        writer.commit()
        wal_path = database_path.with_name(database_path.name + "-wal")
        assert wal_path.exists() and wal_path.stat().st_size > 0

        staging = (tmp_path / "staging-a").resolve()
        result = module.create_staging_snapshot(data_root, staging)
    finally:
        writer.close()

    with sqlite3.connect(result.database_path) as restored:
        row_version = restored.execute(
            "SELECT row_version FROM receipts WHERE id = ?",
            (truth["receipt_id"],),
        ).fetchone()[0]
    assert row_version == 2, "TC-BAK snapshot omitted committed WAL truth"

    manifest_bytes = result.manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    assert manifest["schema_version"] == "finance-backup-manifest/v2"
    assert manifest["audit_head"] == truth["audit_head"]
    assert manifest["database"] == {
        "path": "database/finance_receipts.sqlite3",
        "byte_size": result.database_path.stat().st_size,
        "sha256": _digest(result.database_path.read_bytes()),
    }
    assert manifest["artifacts"] == [
        {
            "kind": "evidence",
            "path": truth["evidence_relative"].as_posix(),
            "byte_size": len(truth["evidence_body"]),
            "sha256": truth["evidence_digest"],
        },
        {
            "kind": "provider-artifact",
            "path": truth["provider_relative"].as_posix(),
            "byte_size": len(truth["provider_body"]),
            "sha256": truth["provider_digest"],
        },
    ]
    assert result.manifest_sha256 == _digest(manifest_bytes)
    assert (staging / "manifest.sha256").read_text(encoding="ascii") == (
        result.manifest_sha256 + "\n"
    )


def test_manifest_is_byte_deterministic_for_unchanged_truth(tmp_path: Path) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    first = (tmp_path / "first").resolve()
    second = (tmp_path / "second").resolve()

    first_result = module.create_staging_snapshot(truth["data_root"], first)
    second_result = module.create_staging_snapshot(truth["data_root"], second)

    assert first_result.manifest_path.read_bytes() == second_result.manifest_path.read_bytes()
    assert first_result.database_path.read_bytes() == second_result.database_path.read_bytes()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows atomic root ownership")
def test_standalone_snapshot_rejects_existing_root_instead_of_adopting_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    staging = (tmp_path / "precreated-staging").resolve()
    displaced = (tmp_path / "precreated-staging-displaced").resolve()
    staging.mkdir()
    original_lock_path = module.lock_path
    state = {"swapped": False}

    def swap_before_adoption(path: Path, *args: object, **kwargs: object):
        if Path(path) == staging and kwargs.get("label") == "staging root":
            os.rename(staging, displaced)
            staging.mkdir()
            (staging / "foreign.keep").write_text("foreign", encoding="utf-8")
            state["swapped"] = True
        return original_lock_path(path, *args, **kwargs)

    monkeypatch.setattr(module, "lock_path", swap_before_adoption)

    with pytest.raises(ValueError, match="must not exist|caller ownership"):
        module.create_staging_snapshot(truth["data_root"], staging)

    assert state["swapped"] is False
    assert list(staging.iterdir()) == []
    assert not displaced.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows atomic root ownership")
def test_standalone_snapshot_root_creation_race_preserves_foreign_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    staging = (tmp_path / "atomic-standalone-root").resolve()
    foreign = staging / "foreign.keep"
    state = {"called": False}

    def precreate_foreign(path: Path) -> None:
        assert path == staging
        state["called"] = True
        path.mkdir()
        foreign.write_text("preserve", encoding="utf-8")

    monkeypatch.setattr(
        module, "_STANDALONE_ROOT_CREATE_HOOK", precreate_foreign, raising=False
    )

    with pytest.raises(module.SnapshotIntegrityError, match="atomically|already exists"):
        module.create_staging_snapshot(truth["data_root"], staging)

    assert state["called"] is True
    assert foreign.read_text(encoding="utf-8") == "preserve"


def test_snapshot_rejects_case_colliding_database_paths_before_file_access(
    tmp_path: Path,
) -> None:
    module = _backup_module()
    data_root = (tmp_path / "live").resolve()
    data_root.mkdir()
    upgrade_database(data_root)
    database_path = data_root / DATABASE_FILENAME
    with sqlite3.connect(database_path) as connection:
        connection.executemany(
            """
            INSERT INTO receipts
                (id, sha256, byte_size, mime_type, evidence_path, state, row_version)
            VALUES (?, ?, 1, 'application/pdf', ?, 'REVIEW_REQUIRED', 1)
            """,
            [
                (str(uuid.uuid4()), "1" * 64, "evidence/Case/File"),
                (str(uuid.uuid4()), "2" * 64, "evidence/case/file"),
            ],
        )
        connection.commit()
    staging = (tmp_path / "staging").resolve()

    with pytest.raises(module.SnapshotIntegrityError, match="case collision"):
        module.create_staging_snapshot(data_root, staging)


def test_snapshot_rejects_traversal_even_when_database_constraints_are_bypassed(
    tmp_path: Path,
) -> None:
    module = _backup_module()
    data_root = (tmp_path / "live").resolve()
    data_root.mkdir()
    upgrade_database(data_root)
    database_path = data_root / DATABASE_FILENAME
    with sqlite3.connect(database_path) as connection:
        connection.execute("PRAGMA ignore_check_constraints=ON")
        connection.execute(
            """
            INSERT INTO receipts
                (id, sha256, byte_size, mime_type, evidence_path, state, row_version)
            VALUES (?, ?, 1, 'application/pdf', '../outside', 'REVIEW_REQUIRED', 1)
            """,
            (str(uuid.uuid4()), "1" * 64),
        )
        connection.commit()
    staging = (tmp_path / "staging").resolve()

    with pytest.raises(
        module.SnapshotIntegrityError, match="controlled relative path|integrity"
    ):
        module.create_staging_snapshot(data_root, staging)


def test_snapshot_database_reference_iteration_is_explicitly_bounded(
    tmp_path: Path,
) -> None:
    module = _backup_module()
    data_root = (tmp_path / "bounded-live").resolve()
    data_root.mkdir()
    upgrade_database(data_root)
    rows = []
    for index in range(module.MAX_MANIFEST_ENTRIES + 1):
        digest = sha256(str(index).encode("ascii")).hexdigest()
        rows.append(
            (
                str(uuid.uuid4()),
                digest,
                relative_evidence_path(digest).as_posix(),
            )
        )
    with sqlite3.connect(data_root / DATABASE_FILENAME) as connection:
        connection.executemany(
            """
            INSERT INTO receipts
                (id, sha256, byte_size, mime_type, evidence_path, state, row_version)
            VALUES (?, ?, 1, 'application/pdf', ?, 'REVIEW_REQUIRED', 1)
            """,
            rows,
        )
        connection.commit()
    staging = (tmp_path / "bounded-staging").resolve()

    with pytest.raises(module.SnapshotIntegrityError, match="reference limit"):
        module.create_staging_snapshot(data_root, staging)


def test_snapshot_rejects_hard_linked_artifact(tmp_path: Path) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    evidence_path = truth["data_root"] / truth["evidence_relative"]
    second_link = tmp_path / "second-link"
    os.link(evidence_path, second_link)
    staging = (tmp_path / "staging").resolve()

    with pytest.raises(module.SnapshotIntegrityError, match="link count"):
        module.create_staging_snapshot(truth["data_root"], staging)


def _create_directory_link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        completed = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=False,
            check=False,
        )
        if completed.returncode != 0:
            pytest.skip("Windows junction creation is unavailable")
    else:
        link.symlink_to(target, target_is_directory=True)


def test_snapshot_rejects_symlink_or_windows_reparse_component(tmp_path: Path) -> None:
    module = _backup_module()
    data_root = (tmp_path / "live").resolve()
    external = (tmp_path / "external").resolve()
    data_root.mkdir()
    external.mkdir()
    upgrade_database(data_root)
    body = b"outside"
    digest = _digest(body)
    external_target = external / digest[:2]
    external_target.mkdir()
    (external_target / digest).write_bytes(body)
    link_parent = data_root / "evidence" / "sha256"
    link_parent.mkdir(parents=True)
    link = link_parent / digest[:2]
    _create_directory_link(link, external)
    try:
        with sqlite3.connect(data_root / DATABASE_FILENAME) as connection:
            connection.execute(
                """
                INSERT INTO receipts
                    (id, sha256, byte_size, mime_type, evidence_path, state, row_version)
                VALUES (?, ?, ?, 'application/pdf', ?, 'REVIEW_REQUIRED', 1)
                """,
                    (
                        str(uuid.uuid4()),
                        digest,
                        len(body),
                        relative_evidence_path(digest).as_posix(),
                    ),
            )
            connection.commit()
        staging = (tmp_path / "staging").resolve()
        with pytest.raises(module.SnapshotIntegrityError, match="reparse|symlink"):
            module.create_staging_snapshot(data_root, staging)
    finally:
        if os.path.lexists(link):
            os.rmdir(link)


def test_snapshot_rejects_artifact_mutation_during_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    body = b"x" * (4 * 1024 * 1024)
    truth = _build_live_truth(tmp_path, evidence_body=body)
    staging = (tmp_path / "staging").resolve()
    staged_evidence = staging / truth["evidence_relative"]
    source_evidence = truth["data_root"] / truth["evidence_relative"]
    monkeypatch.setattr(module, "COPY_CHUNK_BYTES", 1024)

    def mutate_after_copy_starts() -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if staged_evidence.stat().st_size >= 1024:
                    with source_evidence.open("r+b", buffering=0) as stream:
                        stream.seek(-1, os.SEEK_END)
                        stream.write(b"y")
                    return
            except FileNotFoundError:
                pass
            time.sleep(0.0005)

    worker = Thread(target=mutate_after_copy_starts)
    worker.start()
    try:
        with pytest.raises(module.SnapshotIntegrityError, match="changed while copying"):
            module.create_staging_snapshot(truth["data_root"], staging)
    finally:
        worker.join(timeout=5)
    assert not worker.is_alive()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows no-delete sharing contract")
def test_live_root_swap_is_blocked_for_entire_snapshot_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path, evidence_body=b"z" * (4 * 1024 * 1024))
    live = truth["data_root"]
    create_engine_for_root(live).dispose()
    moved = (tmp_path / "moved-live").resolve()
    staging = (tmp_path / "locked-staging").resolve()
    staged_evidence = staging / truth["evidence_relative"]
    monkeypatch.setattr(module, "COPY_CHUNK_BYTES", 1024)
    state = {"blocked": False, "swapped": False}

    def attempt_swap() -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if staged_evidence.stat().st_size >= 1024:
                    try:
                        os.rename(live, moved)
                        _create_directory_link(live, moved)
                        state["swapped"] = True
                    except OSError:
                        state["blocked"] = True
                    return
            except FileNotFoundError:
                pass
            time.sleep(0.0005)

    worker = Thread(target=attempt_swap)
    worker.start()
    try:
        result = module.create_staging_snapshot(live, staging)
        assert result.manifest_path.exists()
        assert state["blocked"] is True
        assert state["swapped"] is False
    finally:
        worker.join(timeout=5)
        if os.path.lexists(live) and getattr(live, "is_junction", lambda: False)():
            os.rmdir(live)
        if moved.exists() and not live.exists():
            os.rename(moved, live)
    assert not worker.is_alive()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows no-delete sharing contract")
def test_staging_root_swap_is_blocked_before_sqlite_and_artifact_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    live = truth["data_root"]
    staging = (tmp_path / "locked-staging-root").resolve()
    displaced = (tmp_path / "displaced-staging-root").resolve()
    external = (tmp_path / "external-staging-root").resolve()
    external.mkdir()
    (external / "database").mkdir()
    original_backup = module._online_sqlite_backup
    state = {"blocked": False}

    def swapping_backup(source: Path, destination: Path, parent_lock: object) -> None:
        try:
            os.rename(staging, displaced)
            _create_directory_link(staging, external)
        except OSError:
            state["blocked"] = True
        return original_backup(source, destination, parent_lock)

    monkeypatch.setattr(module, "_online_sqlite_backup", swapping_backup)
    try:
        result = module.create_staging_snapshot(live, staging)
        assert state["blocked"] is True
        assert result.staging_root == staging
        assert list((external / "database").iterdir()) == []
    finally:
        if os.path.lexists(staging) and getattr(staging, "is_junction", lambda: False)():
            os.rmdir(staging)
        if displaced.exists() and not staging.exists():
            os.rename(displaced, staging)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows child identity contract")
def test_database_child_swap_is_rejected_before_any_outside_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    staging = (tmp_path / "child-locked-staging").resolve()
    outside = (tmp_path / "outside-database").resolve()
    outside.mkdir()
    displaced = (tmp_path / "displaced-database").resolve()
    database_parent = staging / "database"
    state = {"blocked": False, "swapped": False}

    def swapping_create(path: Path, _lock: object) -> None:
        if path == database_parent:
            try:
                os.rename(database_parent, displaced)
                _create_directory_link(database_parent, outside)
                state["swapped"] = True
            except OSError:
                state["blocked"] = True

    monkeypatch.setattr(module, "_SNAPSHOT_CREATE_HOOK", swapping_create)
    result = module.create_staging_snapshot(truth["data_root"], staging)
    try:
        assert state == {"blocked": True, "swapped": False}
        assert list(outside.iterdir()) == [], "snapshot wrote through a swapped child"
    finally:
        result.close()


@pytest.mark.parametrize("bad_root", ["relative-live", "relative-staging"])
def test_snapshot_requires_absolute_live_and_staging_roots(
    tmp_path: Path, bad_root: str
) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    staging = (tmp_path / "staging").resolve()
    live_arg = Path("relative") if bad_root == "relative-live" else truth["data_root"]
    staging_arg = Path("relative") if bad_root == "relative-staging" else staging
    with pytest.raises(ValueError, match="absolute"):
        module.create_staging_snapshot(live_arg, staging_arg)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows handle lifecycle contract")
def test_path_lock_closes_raw_handle_when_identity_query_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    source = (tmp_path / "query-failure.txt").resolve()
    source.write_text("owned", encoding="utf-8")
    moved = source.with_name("query-failure-moved.txt")
    opened: list[int] = []
    original_create = module._CreateFileW
    original_close = module._CloseHandle

    def capture_create(*args: object) -> int:
        handle = int(original_create(*args))
        opened.append(handle)
        return handle

    monkeypatch.setattr(module, "_CreateFileW", capture_create)
    monkeypatch.setattr(
        module,
        "_identity_from_windows_handle",
        lambda _handle: (_ for _ in ()).throw(OSError("injected identity query failure")),
    )
    try:
        with pytest.raises(OSError, match="injected identity query failure"):
            module.lock_path(
                source,
                label="query failure file",
                directory=False,
                allow_write_share=False,
                read_content=True,
            ).__enter__()
        os.rename(source, moved)
        assert moved.read_text(encoding="utf-8") == "owned"
    finally:
        if source.exists() and opened:
            original_close(opened[-1])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows handle lifecycle contract")
def test_path_lock_closes_acquired_handle_when_final_recheck_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    source = (tmp_path / "final-recheck-failure.txt").resolve()
    source.write_text("owned", encoding="utf-8")
    moved = source.with_name("final-recheck-failure-moved.txt")
    path_lock = module.lock_path(
        source,
        label="final recheck failure file",
        directory=False,
        allow_write_share=False,
        read_content=True,
    )

    def fail_final_recheck() -> None:
        raise module.SnapshotIntegrityError("injected final recheck failure")

    monkeypatch.setattr(path_lock, "recheck", fail_final_recheck)
    try:
        with pytest.raises(module.SnapshotIntegrityError, match="injected final recheck"):
            path_lock.__enter__()
        os.rename(source, moved)
        assert moved.read_text(encoding="utf-8") == "owned"
    finally:
        path_lock.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows atomic directory ownership")
def test_snapshot_child_directory_is_owned_before_swap_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    staging = (tmp_path / "atomic-child-staging").resolve()
    displaced = (tmp_path / "displaced-database-directory").resolve()
    state = {"called": False, "blocked": False, "swapped": False}

    def attempt_swap(path: Path, _lock: object) -> None:
        if path.name != "database":
            return
        state["called"] = True
        try:
            os.rename(path, displaced)
            path.mkdir()
            state["swapped"] = True
        except OSError:
            state["blocked"] = True

    monkeypatch.setattr(module, "_SNAPSHOT_CREATE_HOOK", attempt_swap, raising=False)
    result = module.create_staging_snapshot(truth["data_root"], staging)
    try:
        assert state == {"called": True, "blocked": True, "swapped": False}
        assert not displaced.exists()
    finally:
        result.close()


def test_snapshot_rejects_foreign_file_created_before_completion_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    staging = (tmp_path / "foreign-at-completion").resolve()
    foreign = staging / "foreign.keep"
    original_write = module._write_new_synced_file

    def inject_foreign(path: Path, body: bytes, parent_lock: object):
        ownership = original_write(path, body, parent_lock)
        if path.name == module.MANIFEST_HASH_FILENAME:
            foreign.write_text("not operation owned", encoding="utf-8")
        return ownership

    monkeypatch.setattr(module, "_write_new_synced_file", inject_foreign)

    with pytest.raises(module.SnapshotIntegrityError, match="ledger|unexpected"):
        module.create_staging_snapshot(truth["data_root"], staging)
    assert foreign.read_text(encoding="utf-8") == "not operation owned"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows atomic leaf ownership")
def test_digest_leaf_cannot_be_substituted_between_copy_and_ownership_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    staging = (tmp_path / "leaf-substitution").resolve()
    displaced = (tmp_path / "original-staged-leaf").resolve()
    state = {"blocked": False, "substituted": False}
    original_copy = module._copy_stable_file

    def substitute_after_copy(*args: object, **kwargs: object):
        value = original_copy(*args, **kwargs)
        if state["blocked"] or state["substituted"]:
            return value
        target = Path(args[3])
        try:
            os.rename(target, displaced)
            target.write_bytes(b"foreign replacement")
            state["substituted"] = True
        except OSError:
            state["blocked"] = True
        return value

    monkeypatch.setattr(module, "_copy_stable_file", substitute_after_copy)
    result = module.create_staging_snapshot(truth["data_root"], staging)
    try:
        assert state["blocked"] is True
        assert state["substituted"] is False
        assert not displaced.exists()
    finally:
        result.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows atomic leaf ownership")
@pytest.mark.parametrize("leaf_name", ["manifest.json", "manifest.sha256"])
def test_manifest_leaf_cannot_be_substituted_before_ownership_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leaf_name: str
) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    staging = (tmp_path / f"metadata-{leaf_name.replace('.', '-')}").resolve()
    displaced = (tmp_path / f"original-{leaf_name}").resolve()
    state = {"blocked": False, "substituted": False}
    original_write = module._write_new_synced_file

    def substitute_after_write(path: Path, body: bytes, parent_lock: object):
        value = original_write(path, body, parent_lock)
        if path.name == leaf_name:
            try:
                os.rename(path, displaced)
                path.write_bytes(b"foreign replacement")
                state["substituted"] = True
            except OSError:
                state["blocked"] = True
        return value

    monkeypatch.setattr(module, "_write_new_synced_file", substitute_after_write)
    result = module.create_staging_snapshot(truth["data_root"], staging)
    try:
        assert state == {"blocked": True, "substituted": False}
        assert not displaced.exists()
    finally:
        result.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows retained ownership contract")
def test_snapshot_result_retains_leaf_ownership_until_closed(tmp_path: Path) -> None:
    module = _backup_module()
    truth = _build_live_truth(tmp_path)
    staging = (tmp_path / "owned-result").resolve()
    displaced = staging / "manifest.displaced"

    result = module.create_staging_snapshot(truth["data_root"], staging)
    try:
        with pytest.raises(OSError):
            os.rename(result.manifest_path, displaced)
    finally:
        result.close()
    os.rename(result.manifest_path, displaced)
    assert displaced.is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows retained deletion contract")
def test_owned_file_deletion_uses_original_delete_capable_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    owned = (tmp_path / "same-handle-delete.txt").resolve()
    owned.write_text("owned", encoding="utf-8")
    ownership = module.lock_path(
        owned,
        label="same handle delete",
        directory=False,
        allow_write_share=True,
        read_content=True,
        delete_access=True,
        allow_delete_share=True,
    )
    ownership.__enter__()
    original_create = module._CreateFileW

    def refuse_delete_reopen(*args: object):
        if int(args[1]) & module._DELETE:
            raise AssertionError("owned deletion reopened the pathname for DELETE")
        return original_create(*args)

    monkeypatch.setattr(module, "_CreateFileW", refuse_delete_reopen)
    try:
        assert ownership.delete_owned()
    finally:
        ownership.close()
    assert not owned.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows retained deletion contract")
def test_relative_delete_transition_preserves_substituted_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _backup_module()
    parent = (tmp_path / "delete-transition-parent").resolve()
    parent.mkdir()
    owned = parent / "owned.txt"
    displaced = parent / "owned.displaced"
    with module.lock_path(
        parent,
        label="delete transition parent",
        directory=True,
        allow_write_share=True,
    ) as parent_lock:
        ownership = module.create_owned_child(
            parent_lock,
            owned,
            label="delete transition owned file",
            directory=False,
            read_content=True,
        )
        with module._write_stream_for_lock(ownership) as stream:
            stream.write(b"original")

        def substitute(path: Path) -> None:
            os.rename(path, displaced)
            path.write_bytes(b"foreign")

        monkeypatch.setattr(module, "_DELETE_TRANSITION_HOOK", substitute, raising=False)
        assert not module.delete_owned_child(parent_lock, ownership)

    assert owned.read_bytes() == b"foreign"
    assert displaced.read_bytes() == b"original"
