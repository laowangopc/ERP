"""Actual review WorkflowUI behavior; fake DOM is not browser acceptance."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize('scenario', [
    'review-choice', 'custom-review-choice', 'document-control', 'fulfillment-control',
    'newcase', 'newcase-domain-change', 'newcase-template-change', 'newcase-closed',
    'rebind', 'rebind-domain-change', 'rebind-navigation', 'step-confirm',
    'command-case-change', 'command-source-change', 'command-domain-change',
    'command-version-change', 'original-entry', 'review-detail', 'review-closed',
    'review-stale', 'rebind-submit-source-change', 'scope-copy',
    'archive-download', 'archive-refused', 'archive-network',
])
def test_review_workflow_actual_controller_preserves_read_scope(scenario):
    node = shutil.which('node')
    assert node, 'Existing Node required; no skip, download or new environment'
    here = Path(__file__).absolute().parent
    result = subprocess.run([
        node, str(here / 'legal_review_workflow_ui_runner.js'), scenario,
        str(here.parent / 'web/workflows.js'),
    ], capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    assert '"actual_module":true' in result.stdout
    assert '"real_network_calls":0' in result.stdout
    assert '"browser_dom_or_visual_acceptance":false' in result.stdout
