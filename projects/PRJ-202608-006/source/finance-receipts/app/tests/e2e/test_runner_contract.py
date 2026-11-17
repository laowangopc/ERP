"""The runner must fail closed before invoking dependencies on unsafe roots."""
import subprocess
import sys
from support import PROJECT
import json
import runpy
import xml.etree.ElementTree as ET


def test_runner_rejects_relative_root_before_creating_it(tmp_path):
    script = str(PROJECT / "scripts/Invoke-Stage0Tests.ps1").replace("'", "''")
    result = subprocess.run(["pwsh", "-NoProfile", "-Command", f"function uv {{ throw 'DEPENDENCY_REACHED' }}; & '{script}' -EvidenceRoot relative-evidence"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert not (tmp_path / "relative-evidence").exists()
    assert "absolute" in result.stdout + result.stderr


def test_runner_rejects_nonexistent_parent_before_creating_it(tmp_path):
    script = str(PROJECT / "scripts/Invoke-Stage0Tests.ps1").replace("'", "''")
    target = tmp_path / "missing-parent/evidence"
    result = subprocess.run(["pwsh", "-NoProfile", "-Command", f"function uv {{ throw 'DEPENDENCY_REACHED' }}; & '{script}' -EvidenceRoot '{target}'"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert not target.parent.exists()


def test_evidence_gate_rejects_missing_numbered_coverage(tmp_path):
    xml = tmp_path / "empty.xml"
    xml.write_text('<testsuites><testsuite/></testsuites>', encoding="utf-8")
    result = subprocess.run([sys.executable, str(PROJECT / "app/tests/e2e/evidence_checks.py"), "coverage", str(tmp_path)], capture_output=True, text=True)
    assert result.returncode != 0 and "Missing numbered" in result.stderr


def test_secret_scanner_fails_on_detected_sensitive_bytes(tmp_path):
    fixture = tmp_path / "synthetic.txt"
    fixture.write_text("AKIA" + "Z" * 16, encoding="utf-8")
    result = subprocess.run([sys.executable, str(PROJECT / "app/tests/e2e/evidence_checks.py"), "scan", str(tmp_path)], capture_output=True, text=True)
    assert result.returncode != 0 and "Sensitive pattern" in result.stderr


def test_wb09_gate_requires_workbench_browser_evidence(tmp_path):
    helpers=runpy.run_path(str(PROJECT/"app/tests/e2e/evidence_checks.py"))
    suite=ET.Element("testsuite")
    for case in helpers["IDS"]:
        ET.SubElement(suite,"testcase",classname="tests.e2e.test_numbered_matrix",name="test_tc_"+case.lower().replace("-","_"))
    for number in range(2):
        ET.SubElement(suite,"testcase",classname="tests.e2e.test_playwright_review",name=f"browser{number}")
    ET.ElementTree(suite).write(tmp_path/"pytest-synthetic.xml")
    result=subprocess.run([sys.executable,str(PROJECT/"app/tests/e2e/evidence_checks.py"),"coverage",str(tmp_path)],capture_output=True,text=True)
    assert result.returncode!=0 and "workbench" in result.stderr


def test_wb11_freeze_covers_typescript_source_and_tests(tmp_path):
    helpers=runpy.run_path(str(PROJECT/"app/tests/e2e/evidence_checks.py"))
    for name in ("app/src","app/tests","app/migrations","fixtures","scripts","harness-profile/finance-tools/src","harness-profile/finance-tools/test"):
        (tmp_path/name).mkdir(parents=True)
    source=tmp_path/"harness-profile/finance-tools/src/index.ts"
    source.write_text("first",encoding="utf-8")
    first=helpers["source_hashes"](tmp_path)
    source.write_text("changed",encoding="utf-8")
    second=helpers["source_hashes"](tmp_path)
    assert first!=second


def test_rt12_freeze_covers_migrations_and_alembic_config(tmp_path):
    helpers=runpy.run_path(str(PROJECT/"app/tests/e2e/evidence_checks.py"))
    for name in ("app/src","app/tests","app/migrations","fixtures","scripts","harness-profile/finance-tools/src","harness-profile/finance-tools/test"):
        (tmp_path/name).mkdir(parents=True)
    config=tmp_path/'app/alembic.ini';config.write_text('first',encoding='utf-8')
    migration=tmp_path/'app/migrations/0002.py';migration.write_text('first',encoding='utf-8')
    first=helpers['source_hashes'](tmp_path)
    config.write_text('changed',encoding='utf-8');migration.write_text('changed',encoding='utf-8')
    assert first!=helpers['source_hashes'](tmp_path)
