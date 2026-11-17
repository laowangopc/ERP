"""Actual JS consumers under a small Node VM, explicitly not a browser test."""
import os
from pathlib import Path
import subprocess
from tests.admin_legal_test_inputs import stock_navigation_command


def test_stock_agent_navigation_actual_consumer_and_stale_context_contracts():
    result=subprocess.run(stock_navigation_command(),
                          capture_output=True,text=True,encoding='utf-8',timeout=30,check=False)
    assert result.returncode==0,result.stdout+'\n'+result.stderr
    assert 'NODE_NAVIGATION_CONTRACT_VERIFIED_NOT_BROWSER_QA' in result.stdout
