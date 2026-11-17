"""Late candidate read cannot reopen a closed dialog or steal another workspace."""
from hashlib import sha256
import json,os
from pathlib import Path
import subprocess
import pytest
from tests.conftest import setup,client
from tests.test_bank_import import BANK,detail
from tests.test_finance_account_agent import snapshot
from tests.test_bank_candidate_pagination import many_candidates,observed
from tests.test_bank_candidate_web_controller import NODE,NODE_SHA
from tests.bank_pagination_test_inputs import run_root,web_source,runner_source

@pytest.mark.parametrize('scenario',['navigation','dialog-close','other-dialog'])
def test_pending_page_respects_current_workspace_and_dialog_lifecycle(client,setup,scenario):
    _,batch,current,target=many_candidates(client)
    before=snapshot(setup[1]);path=BANK+'/rows/'+current['id']+'/candidate-page'
    first=client.get(path,params={'offset':0,'limit':50}).json()
    second=client.get(path,params={'offset':50,'limit':50}).json()
    search=client.get(path,params={'query':target['data']['facts']['reference']}).json()
    run=run_root();web=web_source()
    assert sha256(NODE.read_bytes()).hexdigest()==NODE_SHA
    payload={'scenario':scenario,'web':str(web),'batch':batch,'row':current,'check':detail(client,batch),'first':first,
      'second':second,'search':search,'targetId':target['id'],'targetReference':target['data']['facts']['reference']}
    actual=subprocess.run([str(NODE),str(runner_source())],input=json.dumps(payload,ensure_ascii=False),
      encoding='utf-8',capture_output=True,cwd=run,timeout=60)
    observed('web_'+scenario.replace('-','_'),{'actual_exit':actual.returncode,'stdout':actual.stdout,'stderr':actual.stderr,
      'web_SHA256':sha256(web.read_bytes()).hexdigest(),'database_count':len(before),'all_business_exports_unchanged':before==snapshot(setup[1])})
    assert actual.returncode==0,actual.stderr
    result=json.loads(actual.stdout)
    assert result['ok'] and result['no_auto_write'] and result['late_lifecycle_preserved']
    assert before==snapshot(setup[1])
