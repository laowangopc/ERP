"""Execute actual UI JavaScript with a minimal DOM; not a real-browser substitute."""
import json
import os
from pathlib import Path
import subprocess

import pytest

@pytest.mark.parametrize('scenario',['cloud_only','read_only','both','read_revoked','local_default',
    'local_enabled','closed','case_reloaded','unchecked_handler_rejects'])
def test_read_and_cloud_consent_button_state_and_handler(scenario):
    node=Path(os.environ['PRJ002_TEST_NODE_EXECUTABLE'])
    runner=Path(__file__).with_name('harness_cloud_buttons_runner.js')
    script=runner.parents[1]/'web/harness.js'
    result=subprocess.run([str(node),str(runner),str(script),scenario],capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)==dict(scenario=scenario,passed=True,real_browser=False)
