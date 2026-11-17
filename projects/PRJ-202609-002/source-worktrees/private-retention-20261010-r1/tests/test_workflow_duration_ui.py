"""Real WorkflowUI module in a fake host; not browser/visual acceptance."""
from pathlib import Path
import json
import shutil
import subprocess

import pytest


RUNNER = r'''
'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=process.argv[1],scenario=process.argv[2],domain=process.argv[3];
const handlers={},reads=[],writes=[],notices=[],content={innerHTML:''};
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const insight=(id,value)=>({case_id:id,title:'合成记录 '+id,template_name:'流程 <img onerror=bad()>',template_revision:1,status:'completed',elapsed_calendar_hours:value,exception_flags:value===null?['办理时间需核对']:[],return_events:0,manual_corrections:0,open_feedback:0});
let report={active:0,paused:0,completed:2,overdue_steps:0,activity:{return_events:0,manual_corrections:0},feedback_counts:{open:0},feedback:[],
  duration:{average_completed_calendar_hours:4,completed_cases:2,completed_duration_samples:1,unavailable_completed_cases:1,unavailable_cases:1,unavailable_case_ids:['bad-case']},
  by_template:[{template_name:'流程 <img onerror=bad()>',template_revision:1,case_count:2,completed:2,return_events:0,manual_corrections:0,open_feedback:0,average_completed_calendar_hours:4,completed_duration_samples:1,unavailable_completed_cases:1}],
  case_insights:[insight('good-case',4),insight('bad-case',null)]};
if(scenario==='all-invalid'){report.duration.average_completed_calendar_hours=null;report.duration.completed_duration_samples=0;report.duration.unavailable_completed_cases=2;report.duration.unavailable_cases=2;report.by_template[0].average_completed_calendar_hours=null;report.by_template[0].completed_duration_samples=0;report.by_template[0].unavailable_completed_cases=2;report.case_insights=[insight('bad-case',null),insight('bad-case-2',null)];}
if(scenario==='empty'){report={...report,completed:0,by_template:[],case_insights:[],duration:{average_completed_calendar_hours:null,completed_cases:0,completed_duration_samples:0,unavailable_completed_cases:0,unavailable_cases:0,unavailable_case_ids:[]}};}
if(scenario==='real-zero'){report.duration.average_completed_calendar_hours=0;report.duration.completed_duration_samples=2;report.duration.unavailable_completed_cases=0;report.duration.unavailable_cases=0;report.by_template[0].average_completed_calendar_hours=0;report.by_template[0].completed_duration_samples=2;report.by_template[0].unavailable_completed_cases=0;report.case_insights=[insight('zero-a',0),insight('zero-b',0)];}
if(['missing-value','negative-value','non-number','infinite-value'].includes(scenario)){const value=scenario==='missing-value'?undefined:scenario==='negative-value'?-1:scenario==='non-number'?'bad-time':Infinity;report.case_insights[1].elapsed_calendar_hours=value;report.duration.average_completed_calendar_hours=value;report.by_template[0].average_completed_calendar_hours=value;}
if(scenario==='legacy'){delete report.duration.completed_duration_samples;delete report.duration.unavailable_completed_cases;delete report.duration.unavailable_cases;delete report.by_template[0].completed_duration_samples;delete report.by_template[0].unavailable_completed_cases;report.case_insights=[insight('good-case',4)];report.completed=report.by_template[0].completed=1;}
const context={console,esc,state:{page:'workflows'},heading(){},notice:(message,error)=>notices.push({message,error}),
  $:selector=>selector==='#content'?content:null,
  document:{addEventListener:(event,handler)=>(handlers[event]??=[]).push(handler),querySelector:()=>null,querySelectorAll:()=>[]},
  api:async(url,body)=>{reads.push(url);if(body){writes.push({url,body});throw Error('Unexpected business write');}if(url.endsWith('/metrics'))return structuredClone(report);return [];}};
vm.createContext(context);vm.runInContext(fs.readFileSync(source,'utf8')+'\nglobalThis.actualUI=WorkflowUI;',context);
(async()=>{
  await context.actualUI.render();
  const target={id:'wf-domain',value:domain,matches:()=>false};
  for(const handler of handlers.change)await handler({target});
  // The actual change handler schedules render; drain only deterministic host microtasks.
  for(let i=0;i<8;i++)await Promise.resolve();
  const button={dataset:{wf:'tab',value:'review'},disabled:false,isConnected:true};
  for(const handler of handlers.click)await handler({target:{closest:selector=>selector==='button[data-wf]'?button:null}});
  const html=content.innerHTML;
  assert(!notices.length,JSON.stringify(notices));assert(reads.includes('/api/workflows/'+domain+'/metrics'));assert.equal(writes.length,0);assert.equal(button.disabled,false);
  assert(html.includes('执行复盘')&&html.includes('逐条核对'));assert(!html.includes('<img'));assert(!/NaN|Infinity|-1\.0 小时/.test(html));
  if(scenario==='empty'){assert(html.includes('暂无已结案数据'));assert(!html.includes('部分办理记录'));}
  else if(scenario==='real-zero'){assert(html.includes('0.0 小时'));assert(!html.includes('历时暂不可计算'));assert(!html.includes('部分办理记录'));}
  else if(scenario==='legacy'){assert(html.includes('4.0 小时'));assert(!html.includes('undefined'));}
  else{assert(html.includes('历时暂不可计算'));assert(html.includes('查看办理'));if(scenario==='all-invalid'){assert(!html.includes('暂无已结案数据'));assert(!html.includes('0.0 小时'));}if(scenario==='mixed'){assert(html.includes('平均值按 1 次结案记录计算'));assert(html.includes('另有 1 次时间待核对'));assert(html.includes('部分办理记录的时间不完整或先后不一致'));}}
  console.log(JSON.stringify({actual_module:true,domain,scenario,business_writes:writes.length,real_network_calls:0,browser_dom_or_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


@pytest.mark.parametrize('domain', ['finance', 'legal', 'people', 'admin'])
@pytest.mark.parametrize('scenario', ['mixed', 'all-invalid', 'empty', 'real-zero',
    'missing-value', 'negative-value', 'non-number', 'infinite-value', 'legacy'])
def test_review_uses_actual_js_and_distinguishes_unavailable_time(domain, scenario):
    node = shutil.which('node')
    assert node, 'Existing Node is required; do not skip or install an environment'
    source = Path(__file__).resolve().parents[1] / 'web/workflows.js'
    result = subprocess.run([node, '-e', RUNNER, str(source), scenario, domain],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    evidence = json.loads(result.stdout)
    assert evidence == {'actual_module': True, 'domain': domain, 'scenario': scenario,
                        'business_writes': 0, 'real_network_calls': 0,
                        'browser_dom_or_visual_acceptance': False}
