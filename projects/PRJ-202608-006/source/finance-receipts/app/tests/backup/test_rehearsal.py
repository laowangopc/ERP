"""TC-BC-005..009: read-only restored business and non-published monthly rebuild."""
from hashlib import sha256
from contextlib import closing
from importlib import import_module
import json
from pathlib import Path
import runpy
import os
import shutil
import sqlite3
import subprocess
import sys

import pytest

from finance_receipts.backup.sqlite_snapshot import create_staging_snapshot


def _module():
    return import_module("finance_receipts.backup.rehearsal")


def _hashes(root):
    return {p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def restored(tmp_path):
    helpers=runpy.run_path(str(Path(__file__).parents[1]/"e2e/support.py"))
    wb=helpers["Workbench"](tmp_path/"fixture")
    rid,_=wb.review(); wb.login()
    assert wb.confirm(rid).status_code==303
    root=tmp_path/"restored"
    with create_staging_snapshot(wb.root,root): pass
    wb.client.close()
    return root


def test_tc_bc_005_006_readonly_business_and_monthly_rebuild_preserve_all_source_bytes(restored,tmp_path):
    module=_module(); before=_hashes(restored)
    report=module.verify_restored_business(restored)
    assert report.ok and report.business_ok
    output=tmp_path/"rebuild"; output.mkdir()
    result=module.rebuild_restored_months(restored,output,["2026-08"])
    assert result.ok and len(result.packages)==1
    package=result.packages[0]
    manifest=json.loads((package.path/"manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"]=="finance-monthly-package/v1"
    assert manifest["items"][0]["total_fen"]==1130
    assert (package.path/"receipts.csv").is_file()
    item=manifest["items"][0]
    assert sha256((package.path/item["relative_evidence_path"]).read_bytes()).hexdigest()==item["original_sha256"]
    assert (output/"rehearsal.json").is_file()
    assert json.loads((output/"rehearsal.json").read_text(encoding="utf-8"))["published"] is False
    assert _hashes(restored)==before


@pytest.mark.parametrize("kind",["same","child","ancestor","nonempty"])
def test_tc_bc_008_rebuild_rejects_overlapping_or_nonempty_output(restored,tmp_path,kind):
    module=_module()
    output={"same":restored,"child":restored/"output","ancestor":tmp_path,"nonempty":tmp_path/"not-empty"}[kind]
    if kind=="child": output.mkdir()
    if kind=="nonempty": output.mkdir(); (output/"keep.txt").write_text("keep",encoding="utf-8")
    before=_hashes(restored)
    with pytest.raises((ValueError,RuntimeError)):
        module.rebuild_restored_months(restored,output,["2026-08"])
    assert _hashes(restored)==before


@pytest.mark.parametrize("periods",[["../escape"],["2026-08","2026-08"],"2026-08"])
def test_tc_bc_007_invalid_period_selection_rejected_before_output(restored,tmp_path,periods):
    output=tmp_path/"empty"; output.mkdir()
    with pytest.raises(ValueError):
        _module().rebuild_restored_months(restored,output,periods)
    assert list(output.iterdir())==[]


def test_tc_bc_010_zero_months_is_a_successful_optional_core_rehearsal(restored,tmp_path):
    module=_module(); output=tmp_path/"empty"; output.mkdir()
    before=_hashes(restored)
    result=module.rebuild_restored_months(restored,output,[])
    assert result.ok and result.business.ok and result.packages==()
    receipt=json.loads((output/"rehearsal.json").read_text(encoding="utf-8"))
    assert receipt["published"] is False and receipt["packages"]==[]
    assert _hashes(restored)==before


def test_tc_bc_007_unconfirmed_month_is_not_rebuilt(tmp_path):
    helpers=runpy.run_path(str(Path(__file__).parents[1]/"e2e/support.py"))
    wb=helpers["Workbench"](tmp_path/"fixture")
    wb.review()
    root=tmp_path/"restored"
    with create_staging_snapshot(wb.root,root): pass
    output=tmp_path/"empty"; output.mkdir()
    before=_hashes(root)
    result=_module().rebuild_restored_months(root,output,["2026-08"])
    assert not result.ok and result.packages==()
    assert list(output.iterdir())==[]
    assert _hashes(root)==before


def test_tc_bc_005_damaged_restore_refused_without_output(restored,tmp_path):
    module=_module(); output=tmp_path/"empty"; output.mkdir()
    (restored/"database/finance_receipts.sqlite3").write_bytes(b"synthetic-corrupt")
    assert not module.verify_restored_business(restored).ok
    assert not module.rebuild_restored_months(restored,output,["2026-08"]).ok
    assert list(output.iterdir())==[]


def test_tc_bc_005_database_handle_is_enforced_readonly(restored):
    with _module()._readonly_engine(restored) as engine:
        with engine.connect() as connection:
            with pytest.raises(Exception,match="readonly"):
                connection.exec_driver_sql("DELETE FROM ledger_entries")


def test_tc_bc_005_legacy_metadata_is_explicitly_unknown_not_invented(restored):
    helpers=runpy.run_path(str(Path(__file__).with_name("test_version_metadata.py")))
    def legacy(manifest):
        manifest["schema_version"]="finance-backup-manifest/v1"
        manifest.pop("database_migrations"); manifest.pop("application_version")
    helpers["_rewrite_manifest"](restored,legacy)
    before=_hashes(restored)
    report=_module().verify_restored_business(restored)
    assert report.ok and report.legacy_metadata and report.application_version is None
    assert report.database_migrations==("0005_receipt_adjustments",)
    assert _hashes(restored)==before


def test_tc_bc_005_semantic_ledger_corruption_fails_even_with_matching_file_hashes(restored,tmp_path):
    database=restored/"database/finance_receipts.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.execute('UPDATE ledger_entries SET amounts_json=?',('{"currency":"CNY","total_fen":9999}',))
        db.commit()
    helpers=runpy.run_path(str(Path(__file__).with_name("test_version_metadata.py")))
    def changed(manifest):
        manifest["database"]["sha256"]=sha256(database.read_bytes()).hexdigest()
        manifest["database"]["byte_size"]=database.stat().st_size
    helpers["_rewrite_manifest"](restored,changed)
    from finance_receipts.backup.verify import verify_restored_truth
    with verify_restored_truth(restored) as truth:
        assert truth.ok
    assert not _module().verify_restored_business(restored).ok
    output=tmp_path/"empty"; output.mkdir()
    assert not _module().rebuild_restored_months(restored,output,["2026-08"]).ok
    assert list(output.iterdir())==[]


@pytest.mark.parametrize("mutation",["source-write","output-write","extra-output","extra-source"])
def test_tc_bc_009_mid_rehearsal_mutation_never_reports_success(restored,tmp_path,monkeypatch,mutation):
    module=_module(); output=tmp_path/"empty"; output.mkdir()
    before=_hashes(restored)
    def mutate(source,target):
        if mutation=="source-write":
            (source/"manifest.json").write_bytes(b"tampered")
        elif mutation=="output-write":
            next(target.glob("*/*/receipts.csv")).write_bytes(b"tampered")
        elif mutation=="extra-output":
            (target/"unexpected.txt").write_bytes(b"unexpected")
        else:
            (source/"unexpected.txt").write_bytes(b"unexpected")
    monkeypatch.setattr(module,"_REHEARSAL_FINAL_HOOK",mutate)
    result=module.rebuild_restored_months(restored,output,["2026-08"])
    assert not result.ok and result.packages==()
    if mutation in {"source-write","output-write","extra-output"}:
        assert _hashes(restored)==before


@pytest.mark.skipif(sys.platform!="win32",reason="Windows junction output boundary")
def test_tc_bc_008_junction_output_never_writes_external_target(restored,tmp_path):
    external=tmp_path/"external"; external.mkdir()
    link=tmp_path/"linked-output"
    result=subprocess.run(["cmd.exe","/d","/c","mklink","/J",str(link),str(external)],
                          capture_output=True,check=False,timeout=5)
    assert result.returncode==0
    with pytest.raises((ValueError,RuntimeError)):
        _module().rebuild_restored_months(restored,link,["2026-08"])
    assert list(external.iterdir())==[]


def test_tc_bc_006_rebuilt_projection_matches_actual_package_preview(restored,tmp_path):
    from finance_receipts.archive.package import PackageService,package_csv_bytes
    from dataclasses import asdict
    module=_module(); output=tmp_path/"empty"; output.mkdir()
    with module._readonly_engine(restored) as engine:
        expected=PackageService(engine,restored).preview("2026-08")
    result=module.rebuild_restored_months(restored,output,["2026-08"])
    assert result.ok
    path=result.packages[0].path
    manifest=json.loads((path/"manifest.json").read_text(encoding="utf-8"))
    assert manifest["items"]==[asdict(item) for item in expected.items]
    assert (path/"receipts.csv").read_bytes()==package_csv_bytes(expected.items)


@pytest.mark.parametrize("which",["source","output"])
def test_tc_bc_008_preflight_directory_replacement_is_not_adopted(restored,tmp_path,monkeypatch,which):
    module=_module(); output=tmp_path/"empty"; output.mkdir()
    displaced=tmp_path/"displaced"
    target=restored if which=="source" else output
    original=module._lock_ancestry
    swapped=False
    def swap_before_lock(stack,path):
        nonlocal swapped
        if path==target and not swapped:
            os.rename(target,displaced)
            if which=="source": shutil.copytree(displaced,target)
            else: target.mkdir()
            swapped=True
        return original(stack,path)
    monkeypatch.setattr(module,"_lock_ancestry",swap_before_lock)
    result=module.rebuild_restored_months(restored,output,["2026-08"])
    assert swapped and not result.ok
    assert list(output.iterdir())==[]
