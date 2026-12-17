"""Execute actual hub renderers in three host zones; preserve all raw records."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


RUNNER = r'''
'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=process.argv[1],scenario=process.argv[2],hostZone=process.argv[3];
const values={
  'utc-evening':['2026-10-11T21:49:35+00:00','2026-10-12'],
  'positive-offset':['2026-10-12T05:49:35+08:00','2026-10-12'],
  'negative-offset':['2026-10-11T23:49:35-07:00','2026-10-12'],
  'same-day':['2026-10-12T01:49:35Z','2026-10-12'],
  'calendar-date':['2026-10-11','2026-10-11'],
  'previous-day-offset':['2026-10-12T00:30:00+14:00','2026-10-11'],
  'invalid-calendar':['2026-02-30T12:00:00Z','时间待核对'],
  'invalid-text':['<img src=x onerror=bad()>','时间待核对'],
  'missing-value':[null,'时间待核对'],
  'numeric-value':[1234,'时间待核对'],
  'timezone-missing':['2026-10-11T21:49:35','时间待核对'],
  'impossible-time':['2026-10-11T24:00:00Z','时间待核对'],
  'impossible-offset':['2026-10-11T21:49:35+25:00','时间待核对'],
  'leap-day':['2024-02-29T21:49:35Z','2024-03-01'],
  'non-leap-day':['2025-02-29T21:49:35Z','时间待核对'],
};
const [at,expected]=values[scenario];
assert.equal(Intl.DateTimeFormat().resolvedOptions().timeZone,hostZone);
const domains=['finance','legal','people','admin'],reads=[],writes=[],notices=[];
const elements={};
for(const name of ['#content','#page-title','#page-description','#page-actions','#eyebrow',
  '#agent-result','#agent-conversation-tools','#agent-conversation-id']){
  elements[name]={innerHTML:'',textContent:'',value:'',hidden:false,querySelectorAll:()=>[]};
}
elements['#detail']={open:false,addEventListener(){}};
elements['#notice']={className:'',set textContent(value){notices.push(value);}};
const focus={value:''};
elements['#agent-form']={isConnected:true,domain:{value:'admin'},case_id:{value:''},
  question:{value:''},synthetic:{checked:true},querySelector:selector=>selector==='[name="focus"]'?focus:null};
const records={},choices={};
for(const domain of domains){
  records[domain]={id:'SYN-conversation-'+domain,kind:'agent_conversation',domain,version:3,case:{id:'SYN-case-'+domain,title:'SYN-日期核对-'+domain},
    data:{case_id:'SYN-case-'+domain,turns:[{question:'SYN-旧答复',at,needs_recheck:true,answer:'SYN-原答复保留',evidence:[],next_steps:['SYN-重新核对']},
      {question:'SYN-新答复',at,needs_recheck:false,answer:'SYN-当前答复保留',evidence:[],next_steps:['SYN-核对结果']}]},
    plan:[{title:'SYN-待核步骤',applicability:'active',status:'pending',blockers:[]}],
    missing_materials:[],data_boundary:'SYN-仅本机合成资料'};
  choices[domain]=[{id:records[domain].id,case_id:records[domain].case.id,turn_count:2,last_at:at}];
}
const monitoring={status:'pass',alerts:[],checks:[],alert_count:0,unacknowledged_alert_count:0,
  notifications:[{id:'SYN-date-event',title:'SYN-合成通知',action:'opened',message:'SYN-原通知保持',created_at:at,read_at:null}],
  data_boundary:'SYN-只读运行记录'};
const release={status:'pass',version:'SYN-0.1',message:'SYN-合成版本资料',history:[
  {operation:'upgrade',status:'success',from_version:'SYN-a',to_version:'SYN-b',finished_utc:at,started_utc:null},
  {operation:'rollback',status:'started',from_version:'SYN-b',to_version:'SYN-a',finished_utc:null,started_utc:at}]};
const original=JSON.stringify({records,choices,monitoring,release});
const context={console,URL,window:{location:{href:'http://127.0.0.1/',hostname:'127.0.0.1'}},
  document:{addEventListener(){},querySelector:selector=>elements[selector]??null,querySelectorAll:()=>[]},
  fetch:async(path,options)=>{
    if(options.method!=='GET'||options.body!==undefined){writes.push(path);throw Error('Unexpected write');}
    reads.push(path);let payload;
    if(path==='/api/system/monitoring')payload=monitoring;
    else if(path==='/api/system/release')payload=release;
    else{
      const domain=domains.find(name=>path.startsWith('/api/agents/'+name+'/conversations'));
      assert(domain,'Unexpected route '+path);
      payload=path.includes('?case_id=')?choices[domain]:records[domain];
    }
    return {ok:true,status:200,json:async()=>payload};
  }};
vm.createContext(context);
let app=fs.readFileSync(source+'/web/app.js','utf8');
const bootstrap="initialize().catch(()=>{$('#login-error').textContent='无法连接工作台，请检查中心主机是否已启动。';});";
assert.equal(app.split(bootstrap).length,2,'Actual production bootstrap must be present unchanged');
app=app.replace(bootstrap,'globalThis.SYN_HUB={state,agentGuide,renderAgentConversation,loadAgentConversation,renderMonitoring};');
vm.runInContext(app,context);
vm.runInContext(fs.readFileSync(source+'/web/workflows.js','utf8'),context);
const seen=[];
(async()=>{
  for(const domain of domains){
    const hub=context.SYN_HUB;hub.state.page='agents';hub.state.csrf='SYN-calendar-session';
    elements['#agent-form'].domain.value=domain;elements['#agent-form'].case_id.value=records[domain].case.id;
    hub.agentGuide.domain=domain;hub.agentGuide.selected=records[domain].case.id;
    hub.renderAgentConversation(records[domain]);
    let html=elements['#agent-result'].innerHTML;
    assert(html.includes('SYN-原答复保留')&&html.includes('SYN-当前答复保留'));
    assert.equal(html.split(expected).length-1,2,'Both current and historical turns must use company day');
    assert(!html.includes('<img')&&!html.includes('Invalid Date'));
    await hub.loadAgentConversation(records[domain].id);
    const choice=elements['#agent-conversation-id'].innerHTML;
    assert(choice.includes(at?expected:'尚未提问'),'Conversation chooser uses the same company day or existing empty-state label');
    assert(!choice.includes('<img')&&!choice.includes('Invalid Date'));
    html=elements['#agent-result'].innerHTML;
    assert.equal(html.split(expected).length-1,2);
    if(expected!=='时间待核对'&&typeof at==='string'&&at.slice(0,10)!==expected){
      assert(!html.includes(at.slice(0,10)));assert(!choice.includes(at.slice(0,10)));
    }
    seen.push({domain,current_and_historical_turns:2,choice_verified:true});
  }
  context.SYN_HUB.state.page='monitoring';
  await context.SYN_HUB.renderMonitoring();
  const html=elements['#content'].innerHTML;
  assert(html.includes('SYN-原通知保持'));
  assert.equal(html.split(expected).length-1,3,'Finished release, started release and notification use company day');
  assert(!html.includes('<img')&&!html.includes('Invalid Date'));
  assert.equal(JSON.stringify({records,choices,monitoring,release}),original);
  assert.equal(writes.length,0);assert.equal(notices.length,0);assert.equal(reads.length,10);
  assert.equal(reads.filter(path=>path.startsWith('/api/system/')).length,2);
  console.log(JSON.stringify({actual_modules:true,domains:seen,scenario,host_time_zone:hostZone,
    company_calendar:'Asia/Shanghai',expected_day:expected,raw_records_unchanged:true,
    business_writes:0,real_network_calls:0,monitoring_timestamp_slots:3,browser_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


SCENARIOS = [
    'utc-evening', 'positive-offset', 'negative-offset', 'same-day', 'calendar-date',
    'previous-day-offset', 'invalid-calendar', 'invalid-text', 'missing-value', 'numeric-value',
    'timezone-missing', 'impossible-time', 'impossible-offset', 'leap-day', 'non-leap-day',
]


@pytest.mark.parametrize('host_zone', ['UTC', 'Asia/Shanghai', 'America/Los_Angeles'])
@pytest.mark.parametrize('scenario', SCENARIOS)
def test_all_hub_timestamp_outputs_use_company_day_without_mutating_raw_data(host_zone, scenario):
    node = shutil.which('node')
    assert node, 'Existing Node required; do not skip or install an environment'
    source = Path(__file__).resolve().parents[1]
    values = dict(os.environ)
    values['TZ'] = host_zone
    result = subprocess.run([node, '-e', RUNNER, str(source), scenario, host_zone],
        capture_output=True, text=True, encoding='utf-8', timeout=20, env=values)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    proof = json.loads(result.stdout)
    assert proof['actual_modules'] and proof['raw_records_unchanged']
    assert {row['domain'] for row in proof['domains']} == {'finance', 'legal', 'people', 'admin'}
    assert all(row['current_and_historical_turns'] == 2 and row['choice_verified'] for row in proof['domains'])
    assert proof['host_time_zone'] == host_zone and proof['scenario'] == scenario
    assert proof['company_calendar'] == 'Asia/Shanghai' and proof['monitoring_timestamp_slots'] == 3
    assert proof['business_writes'] == proof['real_network_calls'] == 0
    assert proof['browser_visual_acceptance'] is False


def test_hub_calls_one_existing_formatter_and_preserves_the_workflow_renderer_contract():
    root = Path(__file__).resolve().parents[1]
    app = (root / 'web/app.js').read_text(encoding='utf-8')
    workflow = (root / 'web/workflows.js').read_text(encoding='utf-8')
    assert 'recordDate:workflowRecordDate' in workflow
    # One implementation and six classic output sites; the review's feedback date is rendered by the
    # React page 'workflows' with the same formatter passed in as its recordDate prop.
    assert workflow.count('workflowRecordDate(') == 7
    assert workflow.count('metrics:s.metrics,recordDate:workflowRecordDate});') == 1
    assert 'return Object.assign(sharedAPI(),{openRecurring,recurringFields});' in workflow
    assert app.count('WorkflowUI.recordDate(') == 4
    for value in ('turn.at.slice(0,10)', 'row.last_at.slice(0,10)', 'item.created_at.slice(0,10)',
                  "(item.finished_utc||item.started_utc||'').slice(0,10)"):
        assert value not in app
