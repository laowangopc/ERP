"""Actual administrative UI and shared API, bounded DOM; not browser acceptance."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("scenario", [
    "read-list", "read-create", "read-foreign-dialog", "read-navigation", "read-close",
    "read-error-after-other", "old-form-other", "old-form-same", "submit-duplicate",
    "borrow-frozen-retry", "return-frozen-retry", "archive-frozen-retry", "retention-frozen-retry",
    "create-frozen-retry", "upload-frozen-retry", "late-write-response", "late-upload-body",
    "late-write-error", "late-refresh", "refresh-failure-retry", "wrong-response-owner",
    "known-rejection-edit", "hidden-technical-error",
])
def test_administrative_document_command_keeps_identity_and_content(scenario):
    node = shutil.which("node")
    assert node, "Use installed Node; no skip or download"
    result = subprocess.run([node, str(Path(__file__).with_name("admin_document_command_context_runner.js")), scenario],
                            capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert '"actual_UI_and_API":true' in result.stdout
    assert '"real_network_calls":0' in result.stdout
