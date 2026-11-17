"""Real module response/deadline guards in a bounded DOM, not browser acceptance."""
from pathlib import Path
import json
import shutil
import subprocess
import pytest

SCENARIOS = [
    'positive-upload', 'positive-retention', 'navigation-round-trip',
    'delayed-status-expiry', 'delayed-unlock-expiry', 'download-deadline',
    'file-read-deadline', 'upload-read-error', 'upload-known-422', 'upload-known-409',
    'retention-unknown-409', 'retention-unknown-422', 'stop-unknown-409',
    'retention-known-422', 'retention-owner-mismatch',
    'retention-back-before-response', 'download-back-before-response',
    'late-401-new-session',
]

@pytest.mark.parametrize('domain', ['employee', 'candidate'])
@pytest.mark.parametrize('scenario', SCENARIOS)
def test_private_material_response_deadlines_and_setting_retry(domain, scenario):
    node = shutil.which('node')
    assert node, 'Use the installed runtime; do not skip or install'
    result = subprocess.run([node, str(Path(__file__).with_name('private_material_lease_guards_runner.js')), domain, scenario],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    assert json.loads(result.stdout) == {'domain': domain, 'scenario': scenario,
        'actual_module': True, 'real_network_calls': 0, 'browser_or_visual_acceptance': False}
