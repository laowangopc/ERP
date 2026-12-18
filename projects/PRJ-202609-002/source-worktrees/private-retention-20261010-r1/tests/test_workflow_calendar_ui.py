"""Actual readonly workflow renderer in three host time zones; no browser claim."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


RUNNER = r'''
'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=process.argv[1],scenario=process.argv[2],domain=process.argv[3],hostZone=process.argv[4];
const values={
  'utc-evening':['2026-10-11T20:12:55.972982+00:00','2026-10-12'],
  'positive-offset':['2026-10-12T04:12:55+08:00','2026-10-12'],
  'negative-offset':['2026-10-11T23:12:55-07:00','2026-10-12'],
  'same-day':['2026-10-12T01:12:00Z','2026-10-12'],
  'calendar-date':['2026-10-11','2026-10-11'],
  'previous-day-offset':['2026-10-12T00:30:00+14:00','2026-10-11'],
  'invalid-calendar':['2026-02-30T12:00:00Z','时间待核对'],
  'invalid-text':['<img src=x onerror=bad()>','时间待核对'],
  'missing-value':[null,'时间待核对'],
  'numeric-value':[1234,'时间待核对'],
  'timezone-missing':['2026-10-11T20:12:55','时间待核对'],
  'impossible-time':['2026-10-11T24:00:00Z','时间待核对'],
  'impossible-offset':['2026-10-11T20:12:55+25:00','时间待核对'],
  'leap-day':['2024-02-29T20:12:55Z','2024-03-01'],
  'non-leap-day':['2025-02-29T20:12:55Z','时间待核对'],
};
const [at,expected]=values[scenario];
assert.equal(Intl.DateTimeFormat().resolvedOptions().timeZone,hostZone,'Real child time-zone binding must be observed');
const handlers={},reads=[],body={innerHTML:''};
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const record={id:'SYN-calendar-case',version:4,ready_steps:[],missing_materials:[],progress:{handled:1,total:1},step_checks:{review:[]},
  data:{title:'合成日期显示',status:'active',template_revision:1,materials:{},
    definition:{code:'SYN-CALENDAR',name:'合成办理记录',materials:[],steps:[{key:'review',title:'核对结果',instructions:'SYN-人工核对'}]},
    history:[{at,action:'complete_step',note:'SYN-只读办理历史'}],
    steps:{review:{status:'done',result:{at,actor:'SYN-核对人',note:'SYN-原始结果保持'},evidence:[{description:'SYN-处理依据'}],
      history:[{at,reason:'SYN-历史依据',result:{note:'SYN-旧结果保持'}}]}}}};
const incidents=[{id:'SYN-calendar-incident',version:4,data:{status:'resolved',kind:'blocked',step:'review',
  case_version:2,note:'SYN-原异常说明',created_at:at,created_by:'SYN-记录人',attempts:[{}],attempt_limit:3,
  resolution:{note:'SYN-已核对解决',evidence:[{description:'SYN-解决依据'}]}}}];
const closeout={available:true,archive_ready:false,archive_supported:true,unresolved_incident_count:0,
  blockers:['流程尚未结案'],open_feedback_count:0};
const original=JSON.stringify({record,incidents,closeout});
let unexpectedWrites=0;
// 办理详情 is the React page 'workflow-case'; this fake bridge keeps the props it is given.
let caseProps=null;
const window={ErpReact:{has:page=>page==='workflow-case',mount(page,host,props){caseProps=props;host.innerHTML=JSON.stringify(props);},unmount(){}}};
const context={console,esc,window,state:{page:'workflows'},notice(){},heading(){},openDialog:(title,html)=>{body.innerHTML=html;},
  $:selector=>selector==='#dialog-body'?body:null,
  document:{addEventListener:(name,handler)=>(handlers[name]??=[]).push(handler),querySelector:()=>null,querySelectorAll:()=>[]},
  fetch:async()=>{unexpectedWrites++;throw Error('Unexpected write');},
  api:async(url,command)=>{reads.push(url);if(command){unexpectedWrites++;throw Error('Unexpected business command');}
    if(url.endsWith('/incidents'))return incidents;if(url.endsWith('/closeout'))return closeout;return record;}};
vm.createContext(context);
let code=fs.readFileSync(source,'utf8');
const anchor='return Object.assign(sharedAPI(),{openRecurring,recurringFields});';
assert.equal(code.split(anchor).length,2);
code=code.replace(anchor,'globalThis.SYN_CALENDAR={s,showCaseBase};'+anchor);
vm.runInContext(code,context);
context.SYN_CALENDAR.s.domain=domain;
(async()=>{
  await context.SYN_CALENDAR.showCaseBase(record.id);
  const html=body.innerHTML;
  assert(html.includes('SYN-原始结果保持')&&html.includes('SYN-旧结果保持'));
  assert(!html.includes('<img'));assert(!html.includes('Invalid Date'));
  const observed=html.split(expected).length-1;
  assert(observed>=4,'All four actual case/step/incident timestamp slots must use the expected calendar day: '+expected);
  const intro=caseProps?.intro.next;
  assert(intro&&intro.includes('结案条件')&&!intro.includes('请打开记录'),'An already-open detail must not tell the owner to open it again');
  if(expected!=='时间待核对'&&typeof at==='string'&&at.slice(0,10)!==expected)assert(!html.includes(at.slice(0,10)),'Do not display the raw UTC/source-offset day');
  assert.equal(JSON.stringify({record,incidents,closeout}),original,'Readonly rendering must preserve raw timestamps and evidence');
  assert.equal(unexpectedWrites,0);
  assert.deepEqual(reads,['/api/workflows/'+domain+'/cases/'+record.id,
    '/api/workflows/'+domain+'/cases/'+record.id+'/closeout','/api/workflows/'+domain+'/cases/'+record.id+'/incidents']);
  console.log(JSON.stringify({actual_module:true,readonly_render:true,domain,scenario,host_time_zone:hostZone,
    company_calendar:'Asia/Shanghai',expected_calendar_day:expected,raw_records_unchanged:true,
    business_writes:0,real_network_calls:0,browser_dom_or_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


SCENARIOS = [
    'utc-evening', 'positive-offset', 'negative-offset', 'same-day', 'calendar-date',
    'previous-day-offset', 'invalid-calendar', 'invalid-text', 'missing-value', 'numeric-value',
    'timezone-missing', 'impossible-time', 'impossible-offset', 'leap-day', 'non-leap-day',
]


@pytest.mark.parametrize('domain', ['finance', 'legal', 'people', 'admin'])
@pytest.mark.parametrize('host_zone', ['UTC', 'Asia/Shanghai', 'America/Los_Angeles'])
@pytest.mark.parametrize('scenario', SCENARIOS)
def test_workflow_history_calendar_is_explicit_and_readonly(domain, host_zone, scenario):
    node = shutil.which('node')
    assert node, 'Existing Node is required; do not skip or install an environment'
    source = Path(__file__).resolve().parents[1] / 'web/workflows.js'
    values = dict(os.environ)
    values['TZ'] = host_zone
    result = subprocess.run([node, '-e', RUNNER, str(source), scenario, domain, host_zone],
        capture_output=True, text=True, encoding='utf-8', timeout=20, env=values)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    evidence = json.loads(result.stdout)
    assert evidence['actual_module'] is True and evidence['readonly_render'] is True
    assert evidence['domain'] == domain and evidence['scenario'] == scenario and evidence['host_time_zone'] == host_zone
    assert evidence['company_calendar'] == 'Asia/Shanghai' and evidence['raw_records_unchanged'] is True
    assert evidence['business_writes'] == evidence['real_network_calls'] == 0
    assert evidence['browser_dom_or_visual_acceptance'] is False


def test_all_seven_timestamp_output_sites_use_the_same_calendar_formatter():
    source = (Path(__file__).resolve().parents[1] / 'web/workflows.js').read_text(encoding='utf-8')
    for raw_slice in ('d.created_at.slice(0,10)', 'row.data.created_at.slice(0,10)',
                      'done.result.at.slice(0,10)', 'h.at.slice(0,10)', "(d.created_at||'').slice(0,10)"):
        assert raw_slice not in source
    # One implementation and six classic output sites; the review's feedback date is rendered by the
    # React page 'workflows' with the same formatter passed in as its recordDate prop.
    assert source.count('workflowRecordDate(') == 7
    assert source.count('metrics:s.metrics,recordDate:workflowRecordDate});') == 1
