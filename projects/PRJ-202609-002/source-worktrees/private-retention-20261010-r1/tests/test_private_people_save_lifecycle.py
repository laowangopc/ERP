"""Exercise the shipped modules' save/lease state, not a replacement implementation."""
from pathlib import Path
import json
import shutil
import subprocess
import pytest


SCENARIOS = [
    'download-lock', 'download-expiry', 'download-csrf', 'download-nav',
    'download-dialog', 'download-body-lock', 'render-expiry', 'render-lock',
    'upload-read-lock', 'upload-read-csrf', 'upload-retry', 'upload-unknown-409',
    'upload-known-422', 'upload-owner-mismatch', 'retention-owner-mismatch',
    'retention-response-lock', 'status-csrf', 'unlock-response-lock',
    'employee-stopped', 'employee-active', 'candidate-stopped', 'candidate-active',
]


@pytest.mark.parametrize('scenario', SCENARIOS)
def test_private_material_save_and_lease_lifecycle(scenario):
    node = shutil.which('node')
    assert node, 'Use the already installed runtime; never skip or install for this test'
    result = subprocess.run([
        node, str(Path(__file__).with_name('private_people_save_lifecycle_runner.js')), scenario,
    ], capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    result_data = json.loads(result.stdout)
    assert result_data == {'scenario': scenario, 'actual_module': True,
        'real_network_calls': 0, 'browser_or_visual_acceptance': False}
