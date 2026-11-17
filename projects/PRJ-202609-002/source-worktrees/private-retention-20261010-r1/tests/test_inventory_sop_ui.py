"""Actual JavaScript renderer contracts; real browser acceptance is separate."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

import pytest

NODE=Path(os.environ.get('PRJ002_TEST_NODE_EXECUTABLE','C:/Users/Xiaoniba/AppData/Local/nvm/v26.11.1/node.exe'))
NODE_SHA='a619e2e09eb0d50ef4c733d678b4d22689d2afef138cd67fd3fa107b535f8819'
ROOT=Path(__file__).resolve().parents[1]
SCENARIOS=['sidebar-active','sidebar-closed','cancel','confirm-scope','confirm-counts',
    'confirm-differences','confirm-closure','document-active','document-closed','finance-active',
    'source','source-leave','selector']


@pytest.fixture(scope='module')
def pinned_node():
    assert NODE.is_file() and not NODE.is_symlink()
    assert sha256(NODE.read_bytes()).hexdigest()==NODE_SHA
    yield NODE
    assert sha256(NODE.read_bytes()).hexdigest()==NODE_SHA


@pytest.mark.parametrize('scenario',SCENARIOS)
def test_inventory_renderer_keeps_native_copy_and_other_domain_controls(scenario,pinned_node,tmp_path):
    source=ROOT/'web/workflows.js'
    runner=Path(__file__).with_name('inventory_sop_ui_runner.js')
    result=subprocess.run([str(pinned_node),str(runner),str(source),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=30)
    proof=json.dumps(dict(scenario=scenario,actual_exit=result.returncode,stdout=result.stdout,stderr=result.stderr,
        binary=str(NODE),binary_sha256=NODE_SHA,loaded_web_source=str(source),
        loaded_web_sha256=sha256(source.read_bytes()).hexdigest(),
        loaded_runner=str(runner),loaded_runner_sha256=sha256(runner.read_bytes()).hexdigest(),
        not_a_browser=True),ensure_ascii=False,indent=2)+'\n'
    (tmp_path/('NODE-'+scenario+'.json')).write_text(proof,encoding='utf-8')
    evidence=os.environ.get('INVENTORY_PACKET_EVIDENCE')
    if evidence:
        destination=Path(evidence)
        assert destination.is_dir() and not destination.is_symlink()
        (destination/('UI-NODE-'+scenario+'.json')).write_text(proof,encoding='utf-8')
    assert result.returncode==0,(result.stdout,result.stderr)
    observed=json.loads(result.stdout)
    assert observed['scenario']==scenario and observed['result']=='PASS'
    assert observed['not_a_browser'] is True and observed['api_requests']==0
