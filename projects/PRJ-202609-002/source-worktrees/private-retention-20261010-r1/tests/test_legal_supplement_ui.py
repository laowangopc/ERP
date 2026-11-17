"""Actual intake functions/legal module logic; not browser or rendered-DOM acceptance."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("scenario", ["new-entry", "text-intake", "document-intake", "replacement-intake",
                                     "legacy-root", "related-card", "readonly-card", "recheck", "navigation",
                                     "detail-entry", "draft-detail", "module-entry", "parent-card",
                                     "unavailable-card", "history-card", "main-form-owner", "invalid-confirm",
                                     "short-note", "missing-snapshot", "retry-key", "pending-navigation",
                                     "draft-recheck", "draft-return", "history-corrupt", "blocked-reference",
                                     "readonly-forged-form"])
def test_supplement_ui_preserves_explicit_relationship_and_original_contract(scenario):
    node = shutil.which("node")
    assert node, "Existing Node required; no dependency installation or skipped verification"
    result = subprocess.run([node, str(Path(__file__).with_name("legal_supplement_ui_runner.js")), scenario],
                            capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert '"actual_functions":true' in result.stdout and '"real_network_calls":0' in result.stdout
