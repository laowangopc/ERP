"""Whole actual page and API with loss-after-save and precise original-command receipts."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(__file__).with_name('agent_conversation_owner_runner.js')
PRELUDE = BASE.read_text(encoding='utf-8').split('(async()=>{', 1)[0]
SCRIPT = PRELUDE + r'''
let firstPayload=null, saved=null, receiptHeld=null;
const originalFetch=context.fetch;
context.fetch=async(url,options)=>{
 const payload=options.body===undefined?undefined:JSON.parse(options.body);
 if(url.endsWith('/turn-result')){
  requests.push({url,method:options.method,payload,headers:{...options.headers}});
  assert.deepEqual(payload,firstPayload,'Receipt lookup must use the exact original version, key, focus and question');
  if(scenario==='late-receipt'){receiptHeld=deferred();return receiptHeld.promise;}
  if(scenario==='receipt-network-error')throw new Error('SECRET_PROVIDER_ERROR never-display');
  return response({state:saved?'saved':'not_observed',mutated:false,turn_id:saved?'turn-original':null,
   conversation:saved||conversation()});
 }
 if(options.method==='POST'&&url.endsWith('/turns')){
  requests.push({url,method:options.method,payload,headers:{...options.headers}});
  if(!firstPayload){
   firstPayload=clone(payload);
   if(scenario!=='not-observed'){
    saved=conversation('conv-A','case-A',3);
    saved.data.turns=[{id:'turn-original',question:payload.question,focus:payload.focus,answer:'上一轮答复',
     at:'2026-10-14',evidence:[],next_steps:['核对原记录'],needs_recheck:false}];
   }
   throw new Error('SECRET_PROVIDER_ERROR never-display');
  }
  const row=saved||conversation();row.version++;
  row.data.turns.push({id:'turn-next',question:payload.question,focus:payload.focus,answer:'后续答复',
   at:'2026-10-14',evidence:[],next_steps:[],needs_recheck:false});saved=clone(row);return response(row);
 }
 if(options.method==='GET'&&url.includes('/conversations/')&&saved)return response(saved);
 return originalFetch(url,options);
};
(async()=>{
 await submit();assert.equal(requests.filter(row=>row.url.endsWith('/turns')).length,1);
 assert(notices.some(row=>row.error));
 assert(!notices.some(row=>row.text.includes('SECRET_PROVIDER')),'Current failure copy must be actionable, not provider details');
 const beforeVersion=guide.conversation.version;
 if(scenario==='saved-new-question'){form.question.value='现在进度如何？';await input();}
 if(scenario==='saved-same-question'||scenario==='saved-new-question'||scenario==='not-observed'||scenario==='receipt-network-error'){
  await submit();
  const lookups=requests.filter(row=>row.url.endsWith('/turn-result'));assert.equal(lookups.length,1);
  const posts=requests.filter(row=>row.url.endsWith('/turns'));
  if(scenario==='saved-same-question'){assert.equal(posts.length,1,'A saved original question is recovered, not posted again');assert.equal(guide.conversation.version,3);}
  if(scenario==='saved-new-question'){assert.equal(posts.length,2);assert.equal(posts[1].payload.question,'现在进度如何？');assert.equal(posts[1].payload.version,3);assert.notEqual(posts[1].payload.key,posts[0].payload.key);}
  if(scenario==='not-observed'){assert.equal(posts.length,2);assert.deepEqual(posts[1].payload,posts[0].payload,'An unobserved same question retries the exact original command');}
  if(scenario==='receipt-network-error'){assert.equal(posts.length,1);assert.equal(guide.conversation.version,beforeVersion);assert(form._agentPendingTurn);}
 }else if(scenario==='late-receipt'){
  const pending=submit();await settle();assert(receiptHeld);switchContext('case');const before=view();
  receiptHeld.resolve(response({state:'saved',mutated:false,turn_id:'turn-original',conversation:saved}));
  await pending;assert.deepEqual(view(),before,'An old receipt cannot replace a newly selected case');
 }else throw new Error('Unknown receipt scenario '+scenario);
 console.log(JSON.stringify({state:'PASS',domain,scenario,actual_entire_app_and_api:true,real_network_calls:0}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


@pytest.mark.parametrize('domain', ['finance', 'legal', 'people', 'admin'])
@pytest.mark.parametrize('scenario', ['saved-same-question', 'saved-new-question', 'not-observed',
    'receipt-network-error', 'late-receipt'])
def test_unknown_turn_result_is_reconciled_without_wrong_or_duplicate_question(domain, scenario):
    node = shutil.which('node'); assert node
    result = subprocess.run([node, '-e', SCRIPT, 'placeholder', scenario, str(ROOT/'web/app.js'), domain],
        capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['state'] == 'PASS'
