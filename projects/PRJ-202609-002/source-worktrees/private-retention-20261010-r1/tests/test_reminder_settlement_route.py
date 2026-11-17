"""Execute actual reminders.js routes, preserving unrelated employee/contract paths."""
from pathlib import Path
import shutil
import subprocess
import pytest


@pytest.mark.parametrize('scenario',['settlement','material','ordinary','contract'])
def test_actual_reminder_source_route_keeps_employee_identity_and_target(scenario):
    node=shutil.which('node')
    assert node,'Existing Node required; do not skip route verification'
    result=subprocess.run([node,str(Path(__file__).with_name('reminder_settlement_route_runner.js')),scenario],capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stdout+'\n'+result.stderr
    assert '"actual_module":true' in result.stdout and '"api_business_mutations":0' in result.stdout
