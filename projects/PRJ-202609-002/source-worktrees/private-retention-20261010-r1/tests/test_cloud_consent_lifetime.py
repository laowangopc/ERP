"""Production JS regression; synthetic DOM/Node only, never a provider request."""
import json
import os
from pathlib import Path
import subprocess

import pytest

OWN=Path(__file__).resolve().parents[1]
WEB=Path(os.environ.get('PRJ002_TEST_CLOUD_CONSENT_WEB',str(OWN/'web')))
NODE=Path(os.environ['PRJ002_TEST_NODE_EXECUTABLE'])
ROLES=('finance','legal','people','admin')

HELPERS=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8'),mode=process.argv[2],listeners=[];
const start=source.indexOf('function allowsCloud('),end=source.indexOf('function notice(',start);
assert.ok(start>=0&&end>start,'Read the actual product helper block');
const context={document:{addEventListener:(type,callback)=>listeners.push({type,callback})}};
vm.createContext(context);vm.runInContext(source.slice(start,end),context);
const eventStart=source.indexOf('function invalidateCloudConsent(');
const eventEnd=source.indexOf('\nfunction clearChangedAgentQuery(',eventStart);
if(eventStart>=0&&eventEnd>eventStart)vm.runInContext(source.slice(eventStart,eventEnd),context);
const ownGrant={checked:true},otherGrant={checked:true};
const form={querySelector:selector=>{assert.equal(selector,'[data-cloud-consent]');return ownGrant;}};
if(mode==='one-shot'){
 assert.equal(context.allowsCloud(form),true);
 assert.equal(ownGrant.checked,false,'A grant for this request must be consumed before awaiting the request');
 assert.equal(context.allowsCloud(form),false,'A second request needs a fresh grant');
 assert.equal(otherGrant.checked,true);
}else if(mode==='missing'){
 assert.equal(context.allowsCloud(null),false);assert.equal(context.allowsCloud({}),false);
 assert.equal(context.allowsCloud({querySelector:()=>null}),false);
}else if(mode.startsWith('edit:')){
 const [,kind,name]=mode.split(':');
 const target={name,closest:selector=>{assert.equal(selector,'form');return form;}};
 const handlers=listeners.filter(row=>row.type===kind);
 assert.ok(handlers.length,'Consent invalidation must be wired to the actual DOM event');
 for(const row of handlers)row.callback({target});
 assert.equal(ownGrant.checked,false,'Edited question/scope must not retain the previous cloud grant');
 assert.equal(otherGrant.checked,true,'Do not consume another form permission');
}else if(mode==='grant-control'){
 for(const row of listeners)row.callback({target:{name:'',closest:()=>form}});
 assert.equal(ownGrant.checked,true,'Checking the grant itself must remain possible');
}else throw new Error('Unknown scenario');
process.stdout.write(JSON.stringify({passed:true,mode,real_provider_calls:0}));
'''

def node(script,*args):
    result=subprocess.run([str(NODE),'-e',script,*map(str,args)],
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    return json.loads(result.stdout)

@pytest.mark.parametrize('mode',['one-shot','missing','grant-control']+
    [f'edit:{kind}:{name}' for kind in ('input','change')
     for name in ('question','query','domain','case_id','focus','synthetic')])
def test_cloud_permission_is_bound_to_one_unchanged_request(mode):
    assert node(HELPERS,WEB/'app.js',mode)==dict(passed=True,mode=mode,real_provider_calls=0)

@pytest.mark.parametrize('before,after',[(a,b) for a in ROLES for b in ROLES if a!=b])
def test_knowledge_permission_does_not_follow_role_selection(before,after):
    # Reuse the full existing context interaction runner without changing its tests.
    source=(OWN/'tests/agent_context_runner.js').read_text(encoding='utf-8')
    old='const web=process.argv[2],scenario=process.argv[3]'
    assert source.count(old)==1
    source=source.replace(old,'const web=process.argv[1],scenario=process.argv[2]')
    anchor=" if(scenario.startsWith('initial_'))same(initial);"
    assert source.count(anchor)==1
    injected=""" if(scenario.startsWith('consent_')){
  const [,before,after]=scenario.split('_');
  await dispatch('click',cards.find(c=>c.dataset.agent===before));same(before);
  element('knowledge-form-cloud-consent').checked=true;
  await dispatch('click',cards.find(c=>c.dataset.agent===after));same(after);
  assert.equal(element('knowledge-form-cloud-consent').checked,false,'Knowledge grant must not follow a different selected role');
 }else if(scenario.startsWith('initial_'))same(initial);"""
    source=source.replace(anchor,injected)
    scenario=f'consent_{before}_{after}'
    assert node(source,WEB,scenario)==dict(scenario=scenario,passed=True,
        real_browser=False,real_provider_calls=0)
