from pathlib import Path
import json
import os
import subprocess

import pytest
from tests.resolution_test_inputs import ui_source,node_executable,runner_source


@pytest.mark.parametrize('case', ['entry', 'history', 'payload', 'stale-form'])
def test_real_resolution_controller_recheck_and_bound_identity(case):
    source = ui_source()
    node = node_executable()
    runner = runner_source('resolution_recheck_ui_runner.js')
    result = subprocess.run([str(node), str(runner), str(source), case], capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    observation = json.loads(result.stdout)
    assert observation['test'] == case and observation['result'] == 'PASS'
    assert Path(observation['actual_source']) == source
