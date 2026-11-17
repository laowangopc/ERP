"""Actual legal.js rendering and events, not browser/DOM/visual acceptance."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("scenario", ["active", "draft", "readonly", "submit", "guard", "retry", "error", "navigation"])
def test_actual_legal_clause_ui_keeps_each_opinion_bound_to_its_source(scenario):
    node = shutil.which("node")
    assert node, "Existing Node required; no skip or dependency download"
    result = subprocess.run([node, str(Path(__file__).with_name("legal_clause_ui_runner.js")), scenario],
                            capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert '"actual_module":true' in result.stdout and '"real_network_calls":0' in result.stdout
