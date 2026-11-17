"""Legitimate source navigation survives; unrelated late views remain protected."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

import pytest

NODE=Path(os.environ.get('PRJ002_TEST_NODE_EXECUTABLE','C:/Users/Xiaoniba/AppData/Local/nvm/v26.11.1/node.exe'))
NODE_SHA='a619e2e09eb0d50ef4c733d678b4d22689d2afef138cd67fd3fa107b535f8819'
ROOT=Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('scenario',['from-workflows','already-admin','leave-page','leave-roundtrip',
    'leave-csrf','leave-dialog','leave-hidden','late-page'])
def test_native_source_entry_allows_only_its_own_planned_navigation(scenario,tmp_path):
    assert NODE.is_file() and not NODE.is_symlink() and sha256(NODE.read_bytes()).hexdigest()==NODE_SHA
    asset=ROOT/'web/assets.js';app=ROOT/'web/app.js';runner=Path(__file__).with_name('inventory_navigation_ui_runner.js')
    child=subprocess.run([str(NODE),str(runner),str(asset),str(app),scenario],capture_output=True,text=True,encoding='utf-8',timeout=30)
    evidence=json.dumps(dict(scenario=scenario,actual_exit=child.returncode,stdout=child.stdout,stderr=child.stderr,
        asset_path=str(asset),asset_sha256=sha256(asset.read_bytes()).hexdigest(),app_path=str(app),
        app_sha256=sha256(app.read_bytes()).hexdigest(),runner_sha256=sha256(runner.read_bytes()).hexdigest(),
        node_sha256=NODE_SHA,not_a_browser=True),ensure_ascii=False,indent=2)+'\n'
    (tmp_path/('NAV-'+scenario+'.json')).write_text(evidence,encoding='utf-8')
    directory=os.environ.get('INVENTORY_PACKET_EVIDENCE')
    if directory:(Path(directory)/('NAV-'+scenario+'.json')).write_text(evidence,encoding='utf-8')
    assert child.returncode==0,(child.stdout,child.stderr)
    result=json.loads(child.stdout)
    assert result['result']=='PASS' and result['actual_entire_asset_module']
    assert result['actual_api_dialog_close_and_render_navigation'] and result['not_a_browser']
    assert result['source_asset_sha256']==sha256(asset.read_bytes()).hexdigest()
    assert result['source_app_sha256']==sha256(app.read_bytes()).hexdigest()
