"""Execute the actual document UI module; not browser, layout or mobile acceptance."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize('scenario', [
    'render', 'draft', 'readonly', 'unavailable', 'finalize', 'signed',
    'guard', 'foreign', 'wrong_original', 'retry', 'error', 'navigation',
    'semantic_render', 'semantic_processing', 'semantic_failed', 'semantic_ready_stale',
    'semantic_dismiss', 'semantic_consent', 'semantic_generate', 'semantic_error',
    'semantic_retry', 'semantic_foreign', 'semantic_navigation', 'semantic_late_response',
    'semantic_risk_navigation', 'semantic_risk_retry',
])
def test_actual_document_ui_separates_facts_and_binds_commands(scenario):
    node = shutil.which('node')
    assert node, 'Existing Node required, no skip or dependency download'
    result = subprocess.run([node, str(Path(__file__).with_name('legal_document_ui_runner.js')), scenario],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    assert '"actual_module":true' in result.stdout and '"real_network_calls":0' in result.stdout
