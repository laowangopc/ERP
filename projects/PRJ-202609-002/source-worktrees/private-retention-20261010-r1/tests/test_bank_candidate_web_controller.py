"""Actual bank.js controller + genuine backend confirm/close; not visual browser acceptance."""
from hashlib import sha256
import json,os
from pathlib import Path
import subprocess
from tests.conftest import setup,client
from tests.test_flows import post
from tests.test_bank_import import BANK,detail,close
from tests.test_finance_account_agent import snapshot
from tests.test_bank_candidate_pagination import many_candidates,observed
from tests.bank_pagination_test_inputs import run_root,web_source,runner_source

NODE=Path(os.environ.get('PRJ002_TEST_NODE_EXECUTABLE','C:/Users/Xiaoniba/AppData/Local/nvm/v26.11.1/node.exe'))
NODE_SHA='a619e2e09eb0d50ef4c733d678b4d22689d2afef138cd67fd3fa107b535f8819'

def test_real_controller_query_page51_race_and_owner_confirmation_chain(client,setup):
    entries,batch,current,target=many_candidates(client)
    before=snapshot(setup[1])
    path=BANK+'/rows/'+current['id']+'/candidate-page'
    first=client.get(path,params={'offset':0,'limit':50}).json()
    second=client.get(path,params={'offset':50,'limit':50}).json()
    search=client.get(path,params={'query':target['data']['facts']['reference'],'limit':50}).json()
    assert first['total']==51 and second['items'][0]['entry']['id']==target['id'] and search['total']==1
    assert NODE.is_file() and sha256(NODE.read_bytes()).hexdigest()==NODE_SHA
    run=run_root();web=web_source()
    for item in (NODE,web,runner_source()):
        for part in (item,*item.parents):
            info=part.lstat()
            assert not part.is_symlink() and not getattr(info,'st_file_attributes',0)&0x400
    inputs={'web':str(web),'batch':batch,'row':current,'check':detail(client,batch),'first':first,'second':second,
      'search':search,'targetId':target['id'],'targetReference':target['data']['facts']['reference']}
    result=subprocess.run([str(NODE),str(runner_source())],input=json.dumps(inputs,ensure_ascii=False),
      encoding='utf-8',capture_output=True,cwd=run,timeout=60)
    observed('web_controller_actual',{'actual_exit':result.returncode,'stdout':result.stdout,'stderr':result.stderr,
      'Node_SHA256':NODE_SHA,'bank_js_SHA256':sha256(web.read_bytes()).hexdigest(),
      'runner_SHA256':sha256(runner_source().read_bytes()).hexdigest(),
      'no_auto_backend_mutation':before==snapshot(setup[1]),'visual_browser_test':False})
    assert result.returncode==0,result.stderr
    actual=json.loads(result.stdout)
    assert actual['ok'] and actual['no_auto_write'] and actual['stale_selection_refused'] and actual['late_page_cannot_overwrite']
    assert before==snapshot(setup[1])
    posted=actual['posted']
    matched=post(client,posted['url'],posted['body'])
    assert matched['data']['match']['entry_id']==target['id'] and matched['data']['status']=='matched'
    assert post(client,posted['url'],posted['body'])==matched
    final=detail(client,close(client,batch))
    assert final['closed_current'] and not final['problems'] and final['totals']['matched']=='200.00'
    observed('web_controller_completed',{'backend_owner_approved_result':matched,'closed_current':True,
      'genuine_candidate':target['id'],'totals':final['totals'],'real_bank_connection':False,'visual_browser_test':False})
