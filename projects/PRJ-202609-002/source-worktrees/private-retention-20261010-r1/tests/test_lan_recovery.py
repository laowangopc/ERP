import json
from pathlib import Path
import shutil
import sqlite3
import sys
import uuid
from hashlib import sha256
from zipfile import ZipFile

import pytest

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from deploy.recovery import backup, restore  # noqa: E402
from deploy.recovery import _check_sqlite  # noqa: E402


RUNTIME = Path("D:/CodexRuntime/function-agents-integration")


def _instance():
    root = RUNTIME / ("recovery-test-" + uuid.uuid4().hex)
    root.mkdir(parents=True)
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    (root / "state").mkdir()
    for domain in ("identity", "legal", "people", "admin", "finance"):
        folder = root / domain
        folder.mkdir()
        if domain != "finance":
            with sqlite3.connect(folder / "test.sqlite3") as db:
                db.execute("create table sample (id integer primary key)")
                db.execute("insert into sample values (1)")
    (root / "identity" / "test-auth.json").write_text(json.dumps({"salt": "test", "password_hash": "hash", "secret": "secret"}), encoding="utf-8")
    return root


@pytest.fixture
def instance():
    root = _instance()
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_backup_manifest_and_hash(instance):
    destination = RUNTIME / ("backup-" + uuid.uuid4().hex + ".zip")
    try:
        result = backup(instance, destination)
        assert result["files"] >= 6
        import zipfile
        with zipfile.ZipFile(destination) as archive:
            manifest = json.loads(archive.read("backup_manifest.json"))
            assert {item["path"] for item in manifest["files"]} >= {"SYNTHETIC_ONLY", "identity/test.sqlite3", "legal/test.sqlite3"}
            assert "identity/test-auth.json" in archive.namelist()
    finally:
        destination.unlink(missing_ok=True)


def test_backup_refuses_running_status(instance):
    (instance / "run-status.json").write_text(json.dumps({"state": "running"}), encoding="utf-8")
    with pytest.raises(ValueError, match="not stopped"):
        backup(instance, RUNTIME / ("backup-" + uuid.uuid4().hex + ".zip"))


def test_backup_refuses_running_host_status(instance):
    (instance / "state" / "host-status.json").write_text(json.dumps({"state": "running"}), encoding="utf-8")
    with pytest.raises(ValueError, match="not stopped"):
        backup(instance, RUNTIME / ("backup-" + uuid.uuid4().hex + ".zip"))


def test_restore_new_d_directory_and_sqlite_checks(instance):
    archive = RUNTIME / ("backup-" + uuid.uuid4().hex + ".zip")
    target = RUNTIME / ("restore-" + uuid.uuid4().hex)
    try:
        backup(instance, archive)
        result = restore(archive, target)
        assert Path(result["path"]) == target
        assert (target / "SYNTHETIC_ONLY").exists()
        with pytest.raises(ValueError, match="must not already exist"):
            restore(archive, target)
    finally:
        archive.unlink(missing_ok=True)
        shutil.rmtree(target, ignore_errors=True)


def test_restore_rejects_traversal():
    import zipfile
    archive = RUNTIME / ("bad-" + uuid.uuid4().hex + ".zip")
    manifest = {"schema": 1, "marker": "function-agents-integration/1\n", "files": [{"path": "../escape", "size": 1, "sha256": "00"}]}
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../escape", b"x")
        zf.writestr("backup_manifest.json", json.dumps(manifest))
    target = RUNTIME / ("restore-" + uuid.uuid4().hex)
    try:
        with pytest.raises(ValueError, match="archive path"):
            restore(archive, target)
    finally:
        archive.unlink(missing_ok=True)


@pytest.mark.parametrize('journal_mode', ['WAL', 'DELETE'])
def test_restore_preserves_every_snapshot_payload_byte(tmp_path, journal_mode):
    root = tmp_path / 'source'
    (root / 'finance').mkdir(parents=True)
    (root / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    path = root / 'finance/finance_receipts.sqlite3'
    db = sqlite3.connect(path)
    archive = tmp_path / 'snapshot.zip'
    target = tmp_path / 'restored'
    try:
        assert db.execute('PRAGMA journal_mode=' + journal_mode).fetchone()[0].upper() == journal_mode
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute('CREATE TABLE receipt (id INTEGER PRIMARY KEY, amount_fen INTEGER)')
        db.execute('INSERT INTO receipt VALUES (1, 24300)')
        db.commit()
        # Keep the committed WAL snapshot uncheckpointed deliberately. No app
        # or writer runs, and no test transaction changes after snapshotting.
        backup(root, archive)
        with ZipFile(archive) as z:
            manifest = json.loads(z.read('backup_manifest.json'))
            if journal_mode == 'WAL':
                assert any(f['path'].endswith('-wal') for f in manifest['files'])
            restore(archive, target)
            actual_paths = {p.relative_to(target).as_posix() for p in target.rglob('*') if p.is_file()}
            assert actual_paths == {f['path'] for f in manifest['files']}
            for f in manifest['files']:
                raw = (target / f['path']).read_bytes()
                assert len(raw) == f['size'] and sha256(raw).hexdigest() == f['sha256']
                assert raw == z.read(f['path'])
        restored = sqlite3.connect(target / 'finance/finance_receipts.sqlite3')
        try:
            assert restored.execute('SELECT id, amount_fen FROM receipt').fetchall() == [(1, 24300)]
        finally:
            restored.close()
    finally:
        db.close()


def test_sqlite_validation_does_not_checkpoint_original_wal(tmp_path):
    path = tmp_path / 'snapshot.sqlite3'
    db = sqlite3.connect(path)
    try:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute('CREATE TABLE committed (id INTEGER PRIMARY KEY)')
        db.execute('INSERT INTO committed VALUES (1)')
        db.commit()
        folder = tmp_path / 'independent'
        folder.mkdir()
        for source in tmp_path.glob('snapshot.sqlite3*'):
            shutil.copyfile(source, folder / source.name)
        frozen = {p.name: p.read_bytes() for p in folder.iterdir()}
        _check_sqlite(folder / path.name)
        assert {p.name: p.read_bytes() for p in folder.iterdir()} == frozen
    finally:
        db.close()


@pytest.mark.parametrize('invalid', ['wal-foreign-key', 'corrupt-main'])
def test_snapshot_checks_still_reject_invalid_database_without_target(tmp_path, invalid):
    root = tmp_path / 'source'
    (root / 'finance').mkdir(parents=True)
    (root / 'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    path = root / 'finance/finance_receipts.sqlite3'
    archive = tmp_path / 'invalid.zip'
    target = tmp_path / 'rejected-target'
    db = None
    try:
        if invalid == 'wal-foreign-key':
            db = sqlite3.connect(path)
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA wal_autocheckpoint=0')
            db.execute('CREATE TABLE parent (id INTEGER PRIMARY KEY)')
            db.execute('CREATE TABLE child (parent_id INTEGER REFERENCES parent(id))')
            db.execute('INSERT INTO child VALUES (123)')
            db.commit()
        else:
            path.write_bytes(b'fictional-invalid-sqlite-payload')
        before = {p.name: p.read_bytes() for p in path.parent.iterdir()}
        backup(root, archive)
        with pytest.raises((ValueError, sqlite3.DatabaseError), match='foreign-key|not a database'):
            restore(archive, target)
        assert not target.exists()
        assert {p.name: p.read_bytes() for p in path.parent.iterdir()} == before
        assert not list(tmp_path.glob('restore-*'))
    finally:
        if db is not None:
            db.close()
