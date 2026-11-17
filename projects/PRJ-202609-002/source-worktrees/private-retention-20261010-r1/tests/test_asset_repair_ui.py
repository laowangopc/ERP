from hashlib import sha256
import json
from pathlib import Path
import subprocess
import os

import pytest

NODE=Path(os.environ.get('PRJ002_TEST_NODE_EXECUTABLE','C:/Users/Xiaoniba/AppData/Local/nvm/v26.11.1/node.exe'))
NODE_SHA='a619e2e09eb0d50ef4c733d678b4d22689d2afef138cd67fd3fa107b535f8819'
ROOT=Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('scenario',['scope','blank','selection','preserve','wrong-owner','asset-switch',
    'page-leave','form-closed','owner-change','csrf-change','read-error','read-error-leave','source','source-leave','archive-entry'])
def test_actual_repair_ui_uses_scoped_originals_and_discards_late_continuations(scenario,tmp_path):
    assert NODE.is_file() and not NODE.is_symlink()
    assert sha256(NODE.read_bytes()).hexdigest()==NODE_SHA
    result=subprocess.run([str(NODE),str(Path(__file__).with_name('asset_repair_ui_runner.js')),
        str(ROOT/'web/workflows.js'),scenario],capture_output=True,text=True,encoding='utf-8')
    (tmp_path/('NODE-'+scenario+'.json')).write_text(json.dumps({
        'scenario':scenario,'actual_exit':result.returncode,'stdout':result.stdout,'stderr':result.stderr,
        'binary':str(NODE),'binary_sha256':NODE_SHA,
        'loaded_web_source':str(ROOT/'web/workflows.js'),
        'loaded_web_sha256':sha256((ROOT/'web/workflows.js').read_bytes()).hexdigest(),
        'not_a_browser':True},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    assert result.returncode==0,(result.stdout,result.stderr)
    observation=json.loads(result.stdout)
    assert observation['scenario']==scenario and observation['result']=='PASS' and observation['not_a_browser'] is True
