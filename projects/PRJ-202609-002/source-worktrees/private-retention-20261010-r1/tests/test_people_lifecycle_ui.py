"""Actual JS execution contracts, not browser or center acceptance."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import pytest

NODE=Path(os.environ.get('PRJ002_TEST_NODE_EXECUTABLE','C:/Users/Xiaoniba/AppData/Local/nvm/v26.11.1/node.exe'))
NODE_SHA='a619e2e09eb0d50ef4c733d678b4d22689d2afef138cd67fd3fa107b535f8819'
ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def pinned_node():
    assert NODE.is_file() and not NODE.is_symlink() and sha256(NODE.read_bytes()).hexdigest()==NODE_SHA
    yield NODE
    assert sha256(NODE.read_bytes()).hexdigest()==NODE_SHA


@pytest.mark.parametrize('kind',('probation','assignment','labor'))
@pytest.mark.parametrize('scenario',('selector','create','sidebar','closed','history','history-titles','original-labels','confirm','source'))
def test_people_lifecycle_actual_js_selector_copy_and_source(kind,scenario,pinned_node,tmp_path):
    source=ROOT/'web/workflows.js';runner=Path(__file__).with_name('people_lifecycle_ui_runner.js')
    result=subprocess.run([str(pinned_node),str(runner),str(source),kind,scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=30)
    evidence=dict(kind=kind,scenario=scenario,actual_exit=result.returncode,stdout=result.stdout,stderr=result.stderr,
        node_sha256=NODE_SHA,source_sha256=sha256(source.read_bytes()).hexdigest(),
        runner_sha256=sha256(runner.read_bytes()).hexdigest(),not_a_browser=True)
    (Path(os.environ['LIFECYCLE_EVIDENCE'])/('UI-'+kind+'-'+scenario+'.json')).write_text(
        json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')
    assert result.returncode==0,(result.stdout,result.stderr)
    assert json.loads(result.stdout)['native_writes']==0
