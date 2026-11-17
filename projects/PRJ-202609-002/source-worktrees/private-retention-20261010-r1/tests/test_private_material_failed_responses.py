"""Expired rejected reads and writes must clear the actual private view."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import pytest

SCENARIOS = [
    "download-fetch-reject", "download-body-reject", "upload-fetch-reject",
    "upload-body-reject", "file-read-reject", "retention-fetch-reject",
    "retention-body-reject", "stop-fetch-reject", "open-detail-reject",
    "unlock-detail-reject", "detail-body-reject", "overdue-upload-click",
    "overdue-retention-click", "error-before-deadline", "late-error-new-dialog",
]

@pytest.mark.parametrize("domain", ["employee", "candidate"])
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_private_material_failed_responses_respect_deadline(domain, scenario):
    node = shutil.which("node")
    assert node, "Use the installed Node runtime; do not skip or install"
    tests = Path(__file__).parent
    web = Path(os.environ.get("PRIVATE_FAILURE_WEB_ROOT", str(tests.parent / "web")))
    harness = Path(os.environ.get("PRIVATE_FAILURE_HARNESS", str(tests / "private_material_lease_guards_runner.js")))
    result = subprocess.run(
        [node, str(tests / "private_material_failed_responses_runner.js"),
         domain, scenario, str(web), str(harness)],
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert json.loads(result.stdout) == {
        "domain": domain, "scenario": scenario, "actual_module": True,
        "real_network_calls": 0, "browser_or_visual_acceptance": False,
    }
