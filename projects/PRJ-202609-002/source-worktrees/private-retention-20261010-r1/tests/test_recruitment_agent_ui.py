"""Execute actual recruitment read UI with delayed and stale replies."""
import json
from pathlib import Path
import shutil, subprocess

import pytest

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'web/recruitment_agent.js'
SCRIPT=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const scenario=process.argv[2], source=fs.readFileSync(process.argv[1],'utf8'), events={},calls=[];
let domain={value:'people'},question={value:'招聘进度'},selected={value:''},target={},paint=0,logouts=0;
const form={isConnected:true,elements:{namedItem:n=>({domain,question,case_id:selected}[n])}};
const state={page:'agents',csrf:'fictional-session',navigationGeneration:1};
const holds=[]; const response={answer:'current reply'};
const ctx={state,console,encodeURIComponent,Number,
 esc:v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
 document:{querySelector:s=>({'#agent-form':form,'#agent-result':target,'#agent-domain':domain}[s]),
  addEventListener:(name,fn)=>(events[name]||=[]).push(fn)},
 notice:()=>assert.fail('unexpected notice'),RecruitmentUI:{list:async()=>{paint++;}},
 api:async(path,payload,extra,current)=>{calls.push({path,payload});await new Promise(resolve=>holds.push(resolve));
  assert.equal(typeof current,'function');if(!current())return null;
  if(scenario==='late-401'||scenario==='current-error'){logouts++;throw new Error('fictional connection failure');}return response;}};
vm.createContext(ctx);vm.runInContext(source,ctx);const ui=vm.runInContext('RecruitmentAgentUI',ctx);
const tool={tool:'people.recruitment_summary',available:true,as_of:'2026-09-14',summary:{
 registered_candidates:8,checked_candidates:8,unreadable_candidates:0,omitted_candidates:0,
 stages:{applied:3,interviewing:1,offer_pending:1,accepted:1,handed_off:1,closed:1},
 due:{overdue:2,today:2,upcoming:2},pending_candidates:6,no_pending_candidates:2,coverage_complete:true}};
const reply={agent:'people',tool_call:{name:tool.tool},recruitment_summary:tool};
(async()=>{
 if(scenario==='counts'){const html=ui.render(reply);assert.ok(html.includes('已核对 8 / 8'));assert.ok(html.includes('今天跟进 2 位'));assert.ok(html.includes('待核对申请：3 位'));assert.ok(html.includes('打开招聘工作台'));}
 else if(scenario==='incomplete'){tool.summary.checked_candidates=7;tool.summary.unreadable_candidates=1;tool.summary.stages.applied=2;
  tool.summary.pending_candidates=5;tool.summary.due.overdue=1;tool.summary.coverage_complete=false;
  const html=ui.render(reply);assert.ok(html.includes('1 条暂不可读取'));assert.ok(html.includes('7 / 8'));}
 else if(scenario==='unavailable'){tool.available=false;tool.summary=null;const html=ui.render(reply);assert.ok(html.includes('暂不可完整展示'));assert.ok(!html.includes('0 位'));}
 else if(scenario==='other-domain'){reply.agent='finance';assert.equal(ui.render(reply),'');}
 else if(scenario==='malformed'){tool.summary.stages.applied='<script>private()</script>';const html=ui.render(reply);
  assert.ok(html.includes('暂不可完整展示'));assert.ok(!html.includes('<script>'));assert.ok(!html.includes('private'));}
 else if(scenario==='entry'||scenario==='wrong-entry'){
  if(scenario==='wrong-entry')domain.value='finance';const button={disabled:false,isConnected:true,closest:()=>target};
  await events.click[0]({target:{closest:()=>button}});assert.equal(paint,scenario==='entry'?1:0);assert.equal(button.disabled,false);assert.equal(calls.length,0);
 }else{
  const pending=ui.ask('people',{question:'招聘进度',synthetic:true},form);
  if(scenario==='late-navigate')state.page='people';if(scenario==='late-generation')state.navigationGeneration++;
  if(scenario==='late-session'||scenario==='late-401')state.csrf='new-session';
  if(scenario==='late-domain')domain.value='finance';if(scenario==='late-question')question.value='新的问题';
  if(scenario==='late-case')selected.value='selected-record';if(scenario==='late-detach')form.isConnected=false;
  if(scenario==='late-target')target={};
  if(scenario==='late-input-return'){events.input[0]({target:{closest:()=>form}});}
  if(scenario==='late-newer'){const newer=ui.ask('people',{question:'招聘进度',synthetic:true},form);holds[1]();assert.deepEqual(await newer,response);}
  holds[0]();
  if(scenario==='current-error'){await assert.rejects(pending,/fictional connection failure/);assert.equal(logouts,1);}
  else{const result=await pending;assert.deepEqual(result,scenario==='current'?response:null);assert.equal(logouts,0);}
  assert.ok(calls.every(call=>call.path==='/api/agents/people/ask'));
 }
 process.stdout.write(JSON.stringify({state:'PASS',scenario,reads:calls.length}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''

@pytest.mark.parametrize('scenario',['counts','incomplete','unavailable','other-domain','malformed','entry','wrong-entry',
    'current','current-error','late-navigate','late-generation','late-session','late-domain','late-question',
    'late-case','late-detach','late-target','late-input-return','late-newer','late-401'])
def test_actual_ui_keeps_read_results_in_the_current_owner_view(scenario):
    node=shutil.which('node'); assert node, 'Existing Node.js is required for development UI regression.'
    result=subprocess.run([node,'-e',SCRIPT,str(SOURCE),scenario],capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['state']=='PASS'

def test_workbench_loads_and_calls_guarded_read_and_summary_render():
    index=(ROOT/'web/index.html').read_text(encoding='utf-8'); app=(ROOT/'web/app.js').read_text(encoding='utf-8')
    assert '/static/recruitment_agent.js' in index
    assert 'await RecruitmentAgentUI.ask(data.domain,payload,form)' in app
    assert 'if(!result)return;' in app and 'RecruitmentAgentUI.render(result)' in app

INTENT_SCRIPT=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const app=fs.readFileSync(process.argv[1],'utf8'),begin=app.indexOf('    if(button.dataset.agentIntent){');
const end=app.indexOf('    if(button.dataset.agentCaseOpen)',begin);assert.ok(begin>0&&end>begin);
const form={question:{value:'招聘进度'},domain:{value:'people'},case_id:{value:''},synthetic:{checked:true}};
const target={},ctx={button:{disabled:false,dataset:{agentIntent:'true'}},realData:false,
 $:selector=>selector==='#agent-form'?form:target,esc:v=>String(v??''),notice:()=>{},
 api:async(path,payload)=>{
  assert.equal(path,'/api/agents/people/intent');
  assert.equal(payload.question,'招聘进度');assert.equal(payload.allow_cloud,false);
  return {intent:'people.recruitment_summary',confidence:'high',needs_clarification:false,
   message:'已识别为只读汇总查询。',data_boundary:'只核对已登记记录。'};}};
vm.createContext(ctx);
const helperBegin=app.indexOf('function allowsCloud(form){');
const helperEnd=app.indexOf('\nfunction notice(',helperBegin);
assert.ok(helperBegin>0&&helperEnd>helperBegin,'use the real page consent helper');
vm.runInContext(app.slice(helperBegin,helperEnd),ctx);
vm.runInContext('(async()=>{'+app.slice(begin,end)+'})()',ctx).then(()=>{
 assert.ok(target.innerHTML.includes('招聘进度查询'),'owner label must describe the question');
 assert.ok(target.innerHTML.includes('按已登记记录核对'));
 assert.ok(!target.innerHTML.includes('people.recruitment_summary')&&!target.innerHTML.includes('high'));
 process.stdout.write(JSON.stringify({state:'PASS'}));
}).catch(error=>{console.error(error.stack);process.exitCode=1;});
'''

def test_recruitment_intent_preview_uses_owner_copy_not_tool_name_or_raw_confidence():
    node=shutil.which('node');assert node
    result=subprocess.run([node,'-e',INTENT_SCRIPT,str(ROOT/'web/app.js')],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['state']=='PASS'


def test_recruitment_intent_boundary_uses_plain_language_and_keeps_read_limits():
    node=shutil.which('node');assert node
    script=INTENT_SCRIPT.replace("data_boundary:'只核对已登记记录。'",
        "data_boundary:'只分析问题文本和固定意图白名单；没有读取业务记录、原件或凭据，也没有建立办理记录。'")
    anchor="process.stdout.write(JSON.stringify({state:'PASS'}));"
    assert script.count(anchor)==1
    script=script.replace(anchor,"""
 assert.ok(!target.innerHTML.includes('固定意图白名单'));
 assert.ok(!target.innerHTML.includes('只读汇总查询'));
 assert.ok(target.innerHTML.includes('尚未读取候选人记录'));
 assert.ok(target.innerHTML.includes('没有新建或修改办理记录'));
 assert.ok(target.innerHTML.includes('核对当前记录'));
"""+anchor)
    result=subprocess.run([node,'-e',script,str(ROOT/'web/app.js')],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['state']=='PASS'
