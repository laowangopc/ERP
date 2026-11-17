"""Executable, fail-closed offline evidence gates used by the unified runner."""
from hashlib import sha256
import json
from pathlib import Path
import re
import stat
import sys
import xml.etree.ElementTree as ET

IDS = "ING-001 ING-002 ING-003 ING-004 OCR-001 OCR-002 OCR-003 OCR-004 CLS-001 CLS-002 REV-001 REV-002 REV-003 ARC-001 EXP-001 EXP-002 EXP-003 AUD-001 AUD-002 COST-001 COST-002 SEC-001 SEC-002 WIN-001 IDX-001 BAK-001 BAK-002 UI-001 NET-001".split()
PATTERNS = [rb"AKIA[0-9A-Z]{16}", rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", rb"sk-[A-Za-z0-9]{32,}", rb"LTAI[A-Za-z0-9]{16,}"]


def files(root):
    for path in root.rglob("*"):
        mode = path.lstat()
        if path.is_symlink() or getattr(mode, "st_file_attributes", 0) & 0x400:
            raise ValueError("Reparse entry in scanned source")
        if path.is_file() and "__pycache__" not in path.parts:
            yield path


def scan(root):
    count = 0
    for path in files(root):
        body = path.read_bytes()
        if any(re.search(pattern, body) for pattern in PATTERNS):
            raise ValueError(f"Sensitive pattern in {path.name}")
        count += 1
    print(f"Sensitive scan clean: {count} files")


def coverage(root):
    cases = [case for path in root.glob("pytest-*.xml") for case in ET.parse(path).iter("testcase")]
    numbered = [case for case in cases if case.get("classname", "").endswith("test_numbered_matrix")]
    statuses = {}
    for case_id in IDS:
        name = "test_tc_" + case_id.lower().replace("-", "_")
        matching = [case for case in numbered if case.get("name", "").split("[")[0] == name]
        if not matching:
            raise ValueError(f"Missing numbered coverage: TC-{case_id}")
        if any(case.find("failure") is not None or case.find("error") is not None for case in matching):
            raise ValueError(f"Failed numbered coverage: TC-{case_id}")
        skipped = [case for case in matching if case.find("skipped") is not None]
        if skipped:
            raise ValueError(f"Skipped numbered coverage: TC-{case_id}")
        else:
            statuses["TC-" + case_id] = "PASS-OFFLINE"
    browser = [case for case in cases if case.get("classname", "").endswith("test_playwright_review")]
    if len(browser) < 2 or any(any(case.find(tag) is not None for tag in ("failure", "error", "skipped")) for case in browser):
        raise ValueError("Missing or failed browser coverage")
    workbench = [case for case in cases if case.get("classname", "").endswith("test_playwright_workbench")]
    if len(workbench) < 2 or any(any(case.find(tag) is not None for tag in ("failure", "error", "skipped")) for case in workbench):
        raise ValueError("Missing or failed workbench browser coverage")
    browser.extend(workbench)
    report = {"overall_stage0_acceptance": "INCOMPLETE", "numbered": statuses, "browser_tests": len(browser), "external_gates": ["real-cloud", "installed-Harness-rc.7", "Windows-reboot", "designated-A-B-restores", "physical-media-independence", "BitLocker"], "skipped_tests": [{"name": case.get("classname") + "." + case.get("name"), "reason": case.find("skipped").get("message")} for case in cases if case.find("skipped") is not None]}
    (root / "offline-status.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


def source_hashes(root):
    result = {}
    for relative in ("app/src", "app/tests", "app/migrations", "fixtures", "scripts", "harness-profile/finance-tools/src", "harness-profile/finance-tools/test"):
        for path in files(root / relative):
            result[path.relative_to(root).as_posix()] = sha256(path.read_bytes()).hexdigest()
    for relative in ("app/alembic.ini", "app/pyproject.toml", "app/uv.lock", "harness-profile/package.json", "harness-profile/package-lock.json", "harness-profile/finance-tools/package.json", "harness-profile/finance-tools/package-lock.json", "harness-profile/.gitattributes"):
        path = root / relative
        if path.is_file():
            result[relative] = sha256(path.read_bytes()).hexdigest()
    return result


def main():
    command, path = sys.argv[1], Path(sys.argv[2])
    if command == "scan":
        scan(path)
    elif command == "coverage":
        coverage(path)
    elif command in {"freeze", "unchanged"}:
        destination = Path(sys.argv[3])
        hashes = source_hashes(path)
        if command == "freeze":
            destination.write_text(json.dumps(hashes, indent=2), encoding="utf-8")
        elif hashes != json.loads(destination.read_text(encoding="utf-8")):
            raise ValueError("Frozen source changed during canonical run")
        print(f"Source hashes verified: {len(hashes)}")
    else:
        raise ValueError("unknown evidence check")


if __name__ == "__main__":
    main()
