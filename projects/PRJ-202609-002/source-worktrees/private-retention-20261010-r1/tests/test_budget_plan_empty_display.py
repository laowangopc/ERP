"""Execute the entire production planning module; no browser or provider needed."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


RUNNER = r'''
const fs=require('node:fs');
const vm=require('node:vm');
const crypto=require('node:crypto');
const assert=require('node:assert/strict');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const bytes=fs.readFileSync(input.source);
const report={
  period:'2026-09',plan:null,
  actual:{net_inflow:'0.00',net_outflow:'50.00',net_cashflow:'-50.00'},
  variance:null,planned_other_outflow:'0.00',issues:[],breakdown:[],entries:[],
  budget_warnings:[],data_boundary:'合成资金视图，不是付款或会计结论。',
  commitments:{total:'200.00',due_in_month:'0.00',overdue:'0.00',undated_purchase:'200.00',
    needs_review_count:0,budget_unassigned_count:0,budget_stale_count:0,budget_released_count:0,
    items:[],linked_purchase_payables:[],data_boundary:'合成待付款，不会办理支付。'}
};
if(input.case==='omitted')delete report.plan;
if(!['none','omitted'].includes(input.case)){
  const data={planned_inflow:'500.00',planned_outflow:'250.00',lines:[],history:[],
    note:'合成月度计划',approval:{status:input.case,reference:'SYNTH-APPROVAL',actor:'本人'}};
  if(input.case==='legacy')delete data.approval;
  report.plan={version:1,data};
  report.variance={inflow:'-500.00',outflow:'200.00',net_cashflow:'-300.00'};
  report.planned_other_outflow='250.00';
}
const apiCalls=[];
const fragments=[];
const errors=[];
const first={insertAdjacentHTML:(where,value)=>{
  assert.equal(where,'afterend');fragments.push(value);
}};
const content={innerHTML:'',querySelector:selector=>{
  assert.equal(selector,'section.panel');return first;
},querySelectorAll:selector=>{
  assert.equal(selector,'section.panel');return [];
}};
const context=vm.createContext({
  labels:{},state:{page:'planning',csrf:'SYNTHETIC-UNIT',navigationGeneration:1},
  document:{addEventListener:()=>{}},
  $:selector=>{
    if(selector==='#fp-period')return {focus:()=>{}};
    assert.equal(selector,'#content');return content;
  },
  esc:value=>String(value??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch])),
  heading:(title)=>assert.equal(title,'资金计划与费用分析'),
  notice:(message)=>errors.push(message),
  api:async(path,body)=>{
    assert.equal(body,undefined,'Rendering must never submit a business command');
    apiCalls.push(path);
    if(path.startsWith('/api/finance-operations/analysis/overview?period='))return report;
    if(path.startsWith('/api/finance-operations/analysis/metrics?'))return {
      start_period:'2026-04',end_period:'2026-09',rows:[],totals:{},data_boundary:'合成指标'
    };
    throw new Error('Unexpected API access: '+path);
  }
});
vm.runInContext(bytes.toString('utf8'),context,{filename:input.source,timeout:2000});
(async()=>{
  await vm.runInContext('FinancePlanningUI.openPeriod("2026-09")',context,{timeout:2000});
  assert.deepEqual(errors,[],'A caught rendering exception is not a successful empty state');
  assert.equal(apiCalls.length,2);
  const html=[content.innerHTML,...fragments].join('\n');
  assert.ok(!html.includes('undefined'),'F12-UI-001: no literal undefined in rendered planning HTML');
  assert.ok(!html.includes('>null<'),'No null value may leak into action text');
  const visibleText=html.replace(/<[^>]*>/g,' ');
  assert.ok(!/\b(?:undefined|null|csrf|fingerprint|reopened|approved|draft|MockTransport|SDK)\b|幂等/.test(visibleText),
    'Ordinary UI text must not leak raw states or engineering terms');
  const action=target=>html.includes('data-fp="'+target+'"');
  if(['none','omitted'].includes(input.case)){
    assert.ok(html.includes('建立本月计划'));
    assert.ok(html.includes('尚未建立本月计划'));
    assert.equal(action('approve-plan'),false);
    assert.equal(action('reopen-plan'),false);
  }else if(input.case==='approved'){
    assert.ok(html.includes('修改本月计划'));
    assert.ok(html.includes('计划状态：已批准'));
    assert.equal(action('approve-plan'),false);
    assert.equal(action('reopen-plan'),true);
  }else{
    assert.ok(html.includes('修改本月计划'));
    assert.ok(html.includes(input.case==='reopened'?'计划状态：已重新打开':'计划状态：待批准'));
    assert.equal(action('approve-plan'),true);
    assert.equal(action('reopen-plan'),false);
  }
  process.stdout.write(JSON.stringify({passed:true,case:input.case,source:input.source,
    source_sha256:crypto.createHash('sha256').update(bytes).digest('hex'),api_calls:apiCalls,
    node:process.version,rendered_characters:html.length,real_provider_calls:0})+'\n');
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


@pytest.mark.parametrize('plan_case',['none','omitted','draft','legacy','approved','reopened'])
def test_plan_actions_render_only_meaningful_text(plan_case, tmp_path):
    source = Path(__file__).resolve().parents[1]/'web/finance_planning.js'
    executable = os.environ.get('PRJ002_TEST_NODE_EXECUTABLE') or shutil.which('node')
    assert executable and Path(executable).is_file(), 'Node.js is required; do not silently skip this regression'
    expected = sha256(source.read_bytes()).hexdigest()
    env = {key:value for key,value in os.environ.items() if key.upper() in
           {'SYSTEMROOT','SYSTEMDRIVE','WINDIR','COMSPEC','PATH','PATHEXT'}}
    env.update(TEMP=str(tmp_path),TMP=str(tmp_path),NO_UPDATE_NOTIFIER='1',CI='1')
    run = subprocess.run([str(executable),'-e',RUNNER],input=json.dumps({'source':str(source),'case':plan_case}),
        text=True,encoding='utf-8',capture_output=True,cwd=tmp_path,env=env,timeout=15)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result['passed'] and result['case'] == plan_case
    assert result['source'] == str(source) and result['source_sha256'] == expected
    assert result['real_provider_calls'] == 0 and len(result['api_calls']) == 2
