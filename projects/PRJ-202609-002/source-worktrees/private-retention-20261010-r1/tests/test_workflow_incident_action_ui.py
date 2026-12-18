"""Actual incident UI handlers in a controlled host; not native/browser acceptance."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


RUNNER = r'''
'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=process.argv[1],scenario=process.argv[2],domain=process.argv[3];
const handlers={},writes=[],notices=[],dialog={open:true},body={innerHTML:''},workspace={hidden:false};
let currentForm=null;
const state={page:'workflows',csrf:'SYN-only-csrf',navigationGeneration:1,dialogGeneration:0};
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const decode=value=>value.replace(/&quot;/g,'"').replace(/&#39;/g,"'").replace(/&lt;/g,'<').replace(/&gt;/g,'>').replace(/&amp;/g,'&');
const incident={id:'SYN-incident',version:2,data:{case_id:'SYN-case',case_version:1,status:'open',kind:'blocked',step:'review',
  note:'合成原异常 <img onerror=bad()>',created_at:'2026-10-12T01:00:00+08:00',created_by:'SYN-owner',
  attempts:[],attempt_limit:3,history:[],resolution:null}};
const record={id:'SYN-case',version:5,ready_steps:[],missing_materials:[],progress:{handled:1,total:1},step_checks:{review:[]},
  data:{title:'合成本机办理',status:'active',template_revision:1,materials:{},history:[],
    definition:{code:'SYN-UI',name:'合成异常核对',materials:[],steps:[{key:'review',title:'核对实际结果'}]},
    steps:{review:{status:'completed'}}}};
const labels={retry:'登记重试请求',takeover:'转人工接管',resolve:'标记已解决',reopen:'重新打开异常'};
function openDialog(title,html){
  state.dialogGeneration++;dialog.open=true;body.innerHTML=html;
  if(!html.includes('id="wf-incident-action"')){currentForm=null;return;}
  const choices=Array.from(html.matchAll(/<option\b([^>]*)value="([^"]*)"([^>]*)>/g),match=>({value:decode(match[2]),selected:/\bselected\b/.test(match[1]+match[3])}));
  const selected=choices.find(item=>item.selected)||choices[0];
  currentForm={id:'wf-incident-action',isConnected:true,dataset:{incident:'SYN-incident',caseVersion:html.match(/data-case-version="([^"]+)"/)?.[1]},
    fields:{action:selected?.value??null,note:'SYN-本人核对本次处理',evidence:'SYN-实际人工核对依据',confirmed:true},
    querySelectorAll:()=>[],choices,html};
}
// Case forms are the React page 'workflow-case-form'; this fake renders its description to the
// same markup (tests/workflow_case_view.js) and hands it to the form double above.
const caseFormMarkup=require(require('node:path').resolve(source,'../../tests/workflow_case_view.js')).serializeForm;
const window={ErpReact:{has:page=>page==='workflow-case-form',mount:(page,host,props)=>openDialog('',caseFormMarkup(props)),unmount(){}}};
const context={console,esc,state,openDialog,window,notice:(message,error)=>notices.push({message,error}),heading(){},
  $:selector=>selector==='#detail'?dialog:selector==='#workspace'?workspace:selector==='#dialog-body'?body:
    selector==='#wf-incident-action'?currentForm:selector==='#content'?{innerHTML:''}:null,
  document:{addEventListener:(event,handler)=>(handlers[event]??=[]).push(handler),querySelector:()=>null,querySelectorAll:()=>[]},
  crypto:{randomUUID:require('node:crypto').randomUUID},
  FormData:class{constructor(form){this.fields=form.fields;}get(name){return this.fields[name]??null;}has(name){return this.fields[name]===true;}},
  fetch:async(url,options)=>{writes.push({url,body:JSON.parse(options.body)});return {ok:true,status:200,json:async()=>structuredClone(incident)};},
  // Stop at the acknowledged write. A controlled follow-up read failure must not
  // cause another write; this is not a real HTTP/product acceptance claim.
  api:async()=>{throw Error('SYN-controlled-follow-up-read-unavailable');},showLogin(){}};
dialog.close=()=>{dialog.open=false;};
vm.createContext(context);
let code=fs.readFileSync(source,'utf8');
const anchor='return Object.assign(sharedAPI(),{openRecurring,recurringFields});';
assert.equal(code.split(anchor).length,2,'The actual module must contain exactly one test hook point');
code=code.replace(anchor,'globalThis.SYN_TEST={s,incidentPanel,incidentActionForm,nextMessage};'+anchor);
vm.runInContext(code+'\nglobalThis.actualUI=WorkflowUI;',context);
const hooks=context.SYN_TEST;
hooks.s.domain=domain;hooks.s.case=record;hooks.s.incidents=[incident];
async function clickButton(button){
  for(const handler of handlers.click)await handler({target:{closest:selector=>selector==='button[data-wf]'?button:null}});
  assert.equal(button.disabled,false);
}
async function openChoice(operation,{direct=false}={}){
  let button;
  if(direct)button={dataset:{wf:'incident-action',value:incident.id,operation},disabled:false,isConnected:true};
  else{
    // The React page 'workflow-case' renders these view buttons with the same data-wf/data-value/data-operation.
    const panel=hooks.incidentPanel([incident]);
    assert.equal(panel.rows[0].note,incident.data.note,'Original text is passed as text, never as markup');
    const raw=panel.rows[0].buttons.find(item=>item.label===labels[operation]);
    assert(raw,'Requested user-facing action button must exist: '+operation);
    button={dataset:{wf:raw.wf,value:raw.value,operation:raw.operation},disabled:false,isConnected:true};
  }
  await clickButton(button);return currentForm;
}
async function submit(form){
  const submitter={textContent:'确认处理',disabled:false,isConnected:true};
  for(const handler of handlers.submit)await handler({target:form,submitter,preventDefault(){}});
  assert.equal(form._wfSubmitting,false);assert.equal(submitter.disabled,false);
}
(async()=>{
  if(scenario.startsWith('choice-')){
    const parts=scenario.split('-'),status=parts[1],operation=parts[2];
    incident.data.status=status;incident.data.resolution=status==='resolved'?{note:'SYN-已解决',evidence:[{description:'SYN-结果依据'}]}:null;
    if(parts[3]==='paused')record.data.status='paused';
    const form=await openChoice(operation);
    assert(form,'Click must open its handling form');
    assert.equal(form.fields.action,operation,'The clicked label must not silently default to another business action');
    assert.equal(form.dataset.caseVersion,'5');
    assert(form.html.includes('本人已对照当前办理记录和材料'));
    assert(!form.html.includes('<img'));
    await submit(form);
    assert.equal(writes.length,1,'Acknowledge exactly one synthetic host write');
    const expected={key:writes[0].body.key,version:2,case_version:5,action:operation,note:'SYN-本人核对本次处理',
      evidence:[{description:'SYN-实际人工核对依据'}],confirmed:true};
    assert.deepEqual(writes[0].body,expected);assert.match(expected.key,/^[0-9a-f-]{36}$/);
    assert.equal(writes[0].url,'/api/workflows/'+domain+'/cases/SYN-case/incidents/SYN-incident/action');
  }else if(scenario==='generic-choice-required'){
    const form=await openChoice(undefined,{direct:true});
    assert(form);assert.equal(form.fields.action,'','A non-specific entrance must require an explicit choice');
    assert(/<select name="action" required>/.test(form.html));
    await submit(form);assert.equal(writes.length,0);
    assert(notices.some(item=>item.error&&item.message.includes('处理动作')));
  }else if(scenario==='invalid-button-operation'){
    await openChoice('SYN-invalid-action',{direct:true});
    assert.equal(currentForm,null);assert.equal(writes.length,0);
    assert(notices.some(item=>item.error&&item.message.includes('处理动作')));
  }else if(scenario==='retry-limit'){
    incident.data.attempts=[{}, {}, {}];
    const labelsShown=hooks.incidentPanel([incident]).rows[0].buttons.map(item=>item.label);
    assert(!labelsShown.includes('登记重试请求'));
    assert(labelsShown.includes('标记已解决')&&labelsShown.includes('转人工接管'));
    const form=await openChoice('resolve');assert(form);assert(!form.choices.some(item=>item.value==='retry'));
    form.fields.action='retry';await submit(form);assert.equal(writes.length,0);
    assert(notices.some(item=>item.error&&item.message.includes('处理动作')));
  }else if(scenario==='resolve-empty-evidence'||scenario==='resolve-whitespace-evidence'){
    const form=await openChoice('resolve');form.fields.evidence=scenario.endsWith('whitespace-evidence')?' \t\n ':'';
    await submit(form);assert.equal(writes.length,0);
    assert(notices.some(item=>item.error&&item.message.includes('结果依据')));
  }else if(scenario==='confirmation-required'){
    const form=await openChoice('takeover');form.fields.confirmed=false;
    await submit(form);assert.equal(writes.length,0);
    assert(notices.some(item=>item.error&&item.message.includes('核对')));
  }else if(scenario==='detail-unresolved'||scenario==='legacy-closed-unresolved'){
    if(scenario.startsWith('legacy'))record.data.status='completed';
    const message=hooks.nextMessage(record,{unresolved_incident_count:1,blockers:['SYN-未解决异常']});
    assert(message.includes('未解决异常'));assert(!message.includes('核对后结案'));
    if(scenario.startsWith('legacy'))assert(message.includes('重新打开'));
    assert.equal(writes.length,0);
  }else if(scenario==='list-readiness-not-assumed'){
    const message=hooks.nextMessage(record);
    assert(message.includes('异常')&&message.includes('结案条件'));assert(!message.includes('核对后结案'));
    assert.equal(writes.length,0);
  }else if(scenario==='detail-check-unavailable'){
    const message=hooks.nextMessage(record,{available:false});
    assert(message.includes('检查')&&message.includes('重新读取'));assert(!message.includes('核对后结案'));
    assert.equal(writes.length,0);
  }else throw Error('Unknown synthetic scenario');
  console.log(JSON.stringify({actual_module:true,public_click_and_submit:true,domain,scenario,
    synthetic_host_writes:writes.length,real_network_calls:0,product_business_writes:0,browser_dom_or_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


SCENARIOS = [
    'choice-open-retry', 'choice-open-takeover', 'choice-open-resolve',
    'choice-retry_pending-takeover', 'choice-retry_pending-resolve',
    'choice-human_takeover-retry', 'choice-human_takeover-resolve',
    'choice-resolved-reopen', 'choice-open-resolve-paused',
    'generic-choice-required', 'invalid-button-operation', 'retry-limit',
    'resolve-empty-evidence', 'resolve-whitespace-evidence', 'confirmation-required',
    'detail-unresolved', 'legacy-closed-unresolved', 'list-readiness-not-assumed',
    'detail-check-unavailable',
]


@pytest.mark.parametrize('domain', ['finance', 'legal', 'people', 'admin'])
@pytest.mark.parametrize('scenario', SCENARIOS)
def test_incident_button_matches_explicit_action_and_readiness(domain, scenario):
    node = shutil.which('node')
    assert node, 'Existing Node is required; do not skip or install an environment'
    source = Path(__file__).resolve().parents[1] / 'web/workflows.js'
    result = subprocess.run([node, '-e', RUNNER, str(source), scenario, domain],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    evidence = json.loads(result.stdout)
    expected_writes = 1 if scenario.startswith('choice-') else 0
    assert evidence == {'actual_module': True, 'public_click_and_submit': True, 'domain': domain,
                        'scenario': scenario, 'synthetic_host_writes': expected_writes,
                        'real_network_calls': 0, 'product_business_writes': 0,
                        'browser_dom_or_visual_acceptance': False}
