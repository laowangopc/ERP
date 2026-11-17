"""TC-BC-001/002: versions describe the captured DB and running distribution."""
from contextlib import closing
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import runpy
import sqlite3

import pytest

from finance_receipts.backup.sqlite_snapshot import create_staging_snapshot
from finance_receipts.backup.verify import verify_restored_truth


def _snapshot(tmp_path):
    fixture = runpy.run_path(str(Path(__file__).with_name("test_snapshot.py")))
    truth = fixture["_build_live_truth"](tmp_path)
    root = tmp_path / "snapshot"
    with create_staging_snapshot(truth["data_root"], root):
        pass
    return root


def _rewrite_manifest(root, mutate):
    path = root / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    mutate(manifest)
    body = (json.dumps(manifest, ensure_ascii=False, allow_nan=False,
                       sort_keys=True, separators=(",", ":"))+"\n").encode("utf-8")
    path.write_bytes(body)
    (root / "manifest.sha256").write_bytes((sha256(body).hexdigest()+"\n").encode("ascii"))


def test_tc_bc_001_new_manifest_records_captured_migrations_and_real_application(tmp_path):
    root = _snapshot(tmp_path)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    with closing(sqlite3.connect((root / "database/finance_receipts.sqlite3").as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        revisions = sorted(row[0] for row in db.execute("SELECT version_num FROM alembic_version"))
    assert manifest["schema_version"] == "finance-backup-manifest/v2"
    assert manifest["database_migrations"] == revisions
    assert manifest["application_version"] == version("finance-receipts")
    with verify_restored_truth(root) as report:
        assert report.ok


def test_tc_bc_002_legacy_v1_remains_verifiable_without_invented_versions(tmp_path):
    root = _snapshot(tmp_path)
    def legacy(value):
        value["schema_version"] = "finance-backup-manifest/v1"
        value.pop("database_migrations", None)
        value.pop("application_version", None)
    _rewrite_manifest(root, legacy)
    with verify_restored_truth(root) as report:
        assert report.ok


@pytest.mark.parametrize("field,value", [
    ("database_migrations", []), ("database_migrations", ["0001_stage0_schema"]),
    ("database_migrations", ["0003_checkpoint_invariants"]*2),
    ("database_migrations", "0003_checkpoint_invariants"),
    ("application_version", ""), ("application_version", "bad\nversion"),
    ("application_version", None),
])
def test_tc_bc_002_rejects_invalid_or_mismatching_version_metadata(tmp_path, field, value):
    root = _snapshot(tmp_path)
    _rewrite_manifest(root, lambda manifest: manifest.update({field: value}))
    with verify_restored_truth(root) as report:
        assert not report.ok


@pytest.mark.parametrize("field", ["database_migrations", "application_version"])
def test_tc_bc_002_v2_missing_metadata_is_not_treated_as_legacy(tmp_path, field):
    root = _snapshot(tmp_path)
    _rewrite_manifest(root, lambda manifest: manifest.pop(field, None))
    with verify_restored_truth(root) as report:
        assert not report.ok


def test_tc_bc_001_version_comes_from_snapshot_not_later_live_database(tmp_path, monkeypatch):
    from finance_receipts.backup import sqlite_snapshot as module
    fixture = runpy.run_path(str(Path(__file__).with_name("test_snapshot.py")))
    truth = fixture["_build_live_truth"](tmp_path)
    original = module._online_sqlite_backup
    def changed_live(source, destination, parent_lock):
        result = original(source, destination, parent_lock)
        with closing(sqlite3.connect(source)) as db:
            db.execute("UPDATE alembic_version SET version_num='0001_stage0_schema'")
            db.commit()
        return result
    monkeypatch.setattr(module, "_online_sqlite_backup", changed_live)
    with module.create_staging_snapshot(truth["data_root"], tmp_path/"snapshot") as result:
        manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
        assert manifest["database_migrations"] == ["0005_receipt_adjustments"]


def test_tc_bc_001_unavailable_application_version_does_not_invent_version(tmp_path, monkeypatch):
    from finance_receipts.backup import versions
    from importlib.metadata import PackageNotFoundError
    fixture = runpy.run_path(str(Path(__file__).with_name("test_snapshot.py")))
    truth = fixture["_build_live_truth"](tmp_path)
    def unavailable(_name):
        raise PackageNotFoundError("finance-receipts")
    monkeypatch.setattr(versions.metadata, "version", unavailable)
    with pytest.raises(PackageNotFoundError):
        create_staging_snapshot(truth["data_root"],tmp_path/"snapshot")
    assert not (tmp_path/"snapshot/manifest.json").exists()
