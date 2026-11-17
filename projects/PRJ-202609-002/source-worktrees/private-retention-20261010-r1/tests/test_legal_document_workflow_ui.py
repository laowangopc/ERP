"""Actual WorkflowUI behavior, explicitly not browser/layout/mobile acceptance."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize('scenario', [
    'document-choice', 'custom-document-choice', 'fulfillment-choice',
    'newcase', 'newcase-domain-change', 'newcase-template-change', 'newcase-closed',
    'open-checks', 'closed-doc', 'closed-stale-doc', 'escaped-doc-title', 'legacy-sidebar',
    'rebind', 'rebind-navigation', 'rebind-domain-change', 'step-confirm',
    'command-case-change', 'command-source-change', 'command-domain-change', 'command-version-change',
    'original-entry', 'archive-download', 'archive-refused', 'archive-network', 'scope-copy',
])
def test_document_workflow_uses_native_facts_and_scope_safe_ui(scenario):
    node = shutil.which('node')
    assert node, 'Existing Node required; no skip, download or new environment'
    result = subprocess.run([node, str(Path(__file__).with_name('legal_document_workflow_ui_runner.js')), scenario],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    assert '"actual_module":true' in result.stdout and '"real_network_calls":0' in result.stdout
    assert '"browser_dom_or_visual_acceptance":false' in result.stdout
