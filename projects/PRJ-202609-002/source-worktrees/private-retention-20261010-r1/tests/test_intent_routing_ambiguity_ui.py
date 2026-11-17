"""Execute the actual preview and ask rendering, not a replacement template."""
import json
from pathlib import Path
import shutil,subprocess

import pytest

ROOT=Path(__file__).resolve().parents[1]
SCRIPT=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8').replace(/\r\n/g,'\n'),scenario=process.argv[2],target={},notices=[];
const result={intent:null,intent_label:'请选择查询事项',confidence:'low',needs_clarification:true,
 candidate_intents:['people.recruitment_summary','people.time_summary'],
 message:'你同时提到了招聘进度和请假与考勤，请先选择一项查询。',
 mode:'clarification-local',answer:'你同时提到了招聘进度和请假与考勤，请先选择一项查询。',
 evidence:[],next_steps:['查询招聘进度','查询请假与考勤'],
 data_boundary:'尚未查询记录，没有发送到云端或修改资料。'};
const form={question:{value:'招聘进度和请假情况'},domain:{value:'people'},case_id:{value:''},synthetic:{checked:true}};
const ctx={button:{disabled:false,dataset:{agentIntent:'true'}},realData:false,form,data:{domain:'people'},payload:{},
 $:s=>s==='#agent-form'?form:target,esc:v=>String(v??''),labels:{people:'人力智能体'},
 attentionTriggers:{},notice:text=>notices.push(text),api:async()=>result,
 RecruitmentAgentUI:{ask:async()=>result,render:()=>''},PayrollAgentUI:{render:()=>''}};
if(scenario==='invoice')Object.assign(result,{intent:'finance.receipt.adjustments',intent_label:'红字与作废发票查询',
 confidence:'high',needs_clarification:false,candidate_intents:[],message:'将查询已登记的红字与作废关系。'});
let begin,end;
if(scenario==='ask'){
 begin=source.indexOf('        const result=await RecruitmentAgentUI.ask(');
 end=source.indexOf('\n      }\n    }',begin);
}else{
 begin=source.indexOf('    if(button.dataset.agentIntent){');
 end=source.indexOf('    if(button.dataset.agentCaseOpen)',begin);
}
assert.ok(begin>0&&end>begin);vm.createContext(ctx);
const consentBegin=source.indexOf('function allowsCloud(form){');
const consentEnd=source.indexOf('\nfunction notice(',consentBegin);
assert.ok(consentBegin>0&&consentEnd>consentBegin,'load the actual production consent helper');
vm.runInContext(source.slice(consentBegin,consentEnd),ctx);
vm.runInContext('(async()=>{'+source.slice(begin,end)+'})()',ctx).then(()=>{
 const html=target.innerHTML;assert.ok(html);
 if(scenario==='ask'){
  assert.ok(html.includes('需要选择查询事项'));
  assert.ok(html.includes('查询招聘进度')&&html.includes('查询请假与考勤'));
  assert.ok(notices.at(-1).includes('尚未读取记录'));
  assert.ok(!notices.at(-1).includes('已按现有记录'));
 }else if(scenario==='invoice'){
  assert.ok(html.includes('红字与作废发票查询'));
  assert.ok(!html.includes('finance.receipt.adjustments')&&!html.includes('high'));
 }else{
  assert.ok(html.includes('请选择查询事项')&&html.includes('尚未查询记录'));
  assert.ok(html.includes('请先选择一项查询'));
  assert.ok(!html.includes('low')&&!html.includes('具体流程模板'));
  assert.ok(!html.includes('people.recruitment_summary'));
 }
 process.stdout.write(JSON.stringify({state:'PASS',scenario}));
}).catch(error=>{console.error(error.stack);process.exitCode=1;});
'''

@pytest.mark.parametrize('scenario',['preview','ask','invoice'])
def test_actual_owner_copy_distinguishes_not_yet_queried_and_selected_topic(scenario):
    node=shutil.which('node');assert node,'Use the existing Node runtime, not a new dependency.'
    result=subprocess.run([node,'-e',SCRIPT,str(ROOT/'web/app.js'),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)=={'state':'PASS','scenario':scenario}

CLEAR_SCRIPT=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8').replace(/\r\n/g,'\n'),scenario=process.argv[2];
const begin=source.indexOf('function clearChangedAgentQuery(event){');
const end=source.indexOf("document.addEventListener('input',clearChangedAgentQuery);",begin);
assert.ok(begin>0&&end>begin,'actual existing-query display must be invalidated');
assert.ok(source.includes("document.addEventListener('change',clearChangedAgentQuery);"));
const form={case_id:{value:scenario==='selected-case'?'selected-record':''},_intentRequest:2};
const result={innerHTML:'old-answer'},preview={innerHTML:'old-preview'},notices=[];
const target={name:scenario==='domain'?'domain':scenario==='case-cleared'?'case_id':
 scenario==='unrelated-field'?'focus':'question',closest:()=>scenario==='other-form'?{}:form};
const registered=[];
const ctx={$:s=>({'#agent-form':form,'#agent-result':result,'#agent-intent-result':preview}[s]),
 notice:text=>notices.push(text),document:{addEventListener(type,handler){
  assert.equal(typeof handler,'function');registered.push({type,handler});
 }}};
vm.createContext(ctx);vm.runInContext(source.slice(begin,end),ctx);
assert.deepEqual(registered.map(row=>row.type),['input','change']);
assert.ok(registered.every(row=>row.handler===vm.runInContext('invalidateAgentConversationContext',ctx)));
vm.runInContext('clearChangedAgentQuery',ctx)({target});
const cleared=['question','domain','case-cleared'].includes(scenario);
assert.equal(result.innerHTML,cleared?'':'old-answer');
assert.equal(preview.innerHTML,cleared?'':'old-preview');
assert.equal(form._intentRequest,cleared?3:2);
assert.equal(notices.length,cleared?1:0);
process.stdout.write(JSON.stringify({state:'PASS',scenario}));
'''

LATE_SCRIPT=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8').replace(/\r\n/g,'\n'),scenario=process.argv[2];
const begin=source.indexOf('    if(button.dataset.agentIntent){');
const end=source.indexOf('    if(button.dataset.agentCaseOpen)',begin);assert.ok(begin>0&&end>begin);
const form={isConnected:true,question:{value:'招聘进度'},domain:{value:'people'},case_id:{value:''},synthetic:{checked:true}};
const target={innerHTML:''},state={page:'agents',csrf:'fictional-session',navigationGeneration:1};let release;
const ctx={form,state,button:{disabled:false,dataset:{agentIntent:'true'}},realData:false,
 $:s=>s==='#agent-form'?form:target,esc:v=>String(v??''),notice:()=>{},
 api:async()=>{await new Promise(done=>release=done);return {intent:'people.recruitment_summary',
 confidence:'high',needs_clarification:false,intent_label:'招聘进度查询'};}};
vm.createContext(ctx);
const consentBegin=source.indexOf('function allowsCloud(form){');
const consentEnd=source.indexOf('\nfunction notice(',consentBegin);
assert.ok(consentBegin>0&&consentEnd>consentBegin,'load the actual production consent helper');
vm.runInContext(source.slice(consentBegin,consentEnd),ctx);
const pending=vm.runInContext('(async()=>{'+source.slice(begin,end)+'})()',ctx);
if(scenario==='late-question')form.question.value='请假情况';
if(scenario==='late-domain')form.domain.value='finance';
if(scenario==='late-case')form.case_id.value='selected-record';
if(scenario==='late-navigation')state.navigationGeneration++;
release();pending.then(()=>{
 if(scenario==='current')assert.ok(target.innerHTML.includes('招聘进度查询'));
 else assert.equal(target.innerHTML,'','old preview must not paint the changed question');
 process.stdout.write(JSON.stringify({state:'PASS',scenario}));
}).catch(error=>{console.error(error.stack);process.exitCode=1;});
'''

@pytest.mark.parametrize('scenario',['question','domain','case-cleared','other-form','selected-case','unrelated-field'])
def test_actual_edit_handler_clears_only_unbound_query_outputs(scenario):
    node=shutil.which('node');assert node
    result=subprocess.run([node,'-e',CLEAR_SCRIPT,str(ROOT/'web/app.js'),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)=={'state':'PASS','scenario':scenario}

@pytest.mark.parametrize('scenario',['current','late-question','late-domain','late-case','late-navigation'])
def test_actual_preview_does_not_repaint_a_changed_query(scenario):
    node=shutil.which('node');assert node
    result=subprocess.run([node,'-e',LATE_SCRIPT,str(ROOT/'web/app.js'),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)=={'state':'PASS','scenario':scenario}


CONSENT_SCRIPT=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8').replace(/\r\n/g,'\n');
const checked=JSON.parse(process.argv[2]),expected=JSON.parse(process.argv[3]);
const helperBegin=source.indexOf('function allowsCloud(form){');
const helperEnd=source.indexOf('\nfunction notice(',helperBegin);
const begin=source.indexOf('    if(button.dataset.agentIntent){');
const end=source.indexOf('    if(button.dataset.agentCaseOpen)',begin);
assert.ok(helperBegin>0&&helperEnd>helperBegin&&begin>0&&end>begin);
const calls=[],target={innerHTML:''};
const form={isConnected:true,question:{value:'合成招聘进度'},domain:{value:'people'},
 case_id:{value:''},synthetic:{checked:true},querySelector(selector){
  assert.equal(selector,'[data-cloud-consent]');
  return checked===null?null:{checked};
 }};
const ctx={form,state:{page:'agents',csrf:'SYNTHETIC-ONLY',navigationGeneration:1},
 button:{disabled:false,dataset:{agentIntent:'true'}},realData:false,
 $:selector=>selector==='#agent-form'?form:target,esc:value=>String(value??''),notice:()=>{},
 api:async(path,body)=>{calls.push({path,body});return {intent:'people.recruitment_summary',
  intent_label:'招聘进度查询',confidence:'high',needs_clarification:false};}};
vm.createContext(ctx);
vm.runInContext(source.slice(helperBegin,helperEnd),ctx);
vm.runInContext('(async()=>{'+source.slice(begin,end)+'})()',ctx).then(()=>{
 assert.equal(calls.length,1);
 assert.equal(calls[0].path,'/api/agents/people/intent');
 assert.equal(calls[0].body.allow_cloud,expected);
 assert.equal(calls[0].body.question,'合成招聘进度');
 assert.equal(calls[0].body.case_id,null);
 assert.equal(calls[0].body.synthetic,true);
 assert.ok(target.innerHTML.includes('招聘进度查询'));
 process.stdout.write(JSON.stringify({state:'PASS',cloud_allowed:expected}));
}).catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


@pytest.mark.parametrize('checked,expected',[(False,False),(True,True),(None,False),('true',False)],
                         ids=['unchecked','checked','missing-checkbox','non-boolean-value'])
def test_actual_preview_uses_explicit_cloud_checkbox_only(checked,expected):
    node=shutil.which('node');assert node
    result=subprocess.run([node,'-e',CONSENT_SCRIPT,str(ROOT/'web/app.js'),json.dumps(checked),json.dumps(expected)],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)=={'state':'PASS','cloud_allowed':expected}


@pytest.mark.parametrize('dialog_open',[False,True])
@pytest.mark.parametrize('message,error,expected',[
    ('Failed to fetch',True,'操作未完成，请检查连接后重试。'),
    ('TypeError: 无法读取字段',True,'操作未完成，请检查连接后重试。'),
    ('SQLite 读取失败',True,'操作未完成，请检查连接后重试。'),
    ('请重试 CSRF validation',True,'操作未完成，请检查连接后重试。'),
    ('Traceback: 中文错误正文',True,'操作未完成，请检查连接后重试。'),
    ('JWT 校验失败',True,'操作未完成，请检查连接后重试。'),
    ('payload 校验失败',True,'操作未完成，请检查连接后重试。'),
    ('ReferenceError: 页面变量未定义',True,'操作未完成，请检查连接后重试。'),
    (None,True,'操作未完成，请检查连接后重试。'),
    ({'detail':'内部结果'},True,'操作未完成，请检查连接后重试。'),
    ('请选择原单后重试。',True,'请选择原单后重试。'),
    ('记录已保存。',False,'记录已保存。'),
])
def test_actual_notice_keeps_actionable_Chinese_and_hides_raw_engineering_errors(message,error,expected,dialog_open):
    script=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8').replace(/\r\n/g,'\n');
const begin=source.indexOf('function notice(message, error=false){'),end=source.indexOf('\nasync function api(',begin);
assert(begin>=0&&end>begin);
const args=JSON.parse(process.argv[2]),notice={},detail={open:args.open,scrollTop:100},dialogError={textContent:''};
const context={$:s=>({'#notice':notice,'#detail':detail,'#dialog-error':dialogError}[s])};
vm.createContext(context);vm.runInContext(source.slice(begin,end),context);
context.notice(args.message,args.error);
assert.equal(notice.textContent,args.expected);
assert.equal(notice.className,args.error?'error':'');
assert.equal(dialogError.textContent,args.open&&args.error?args.expected:'');
assert.equal(detail.scrollTop,args.open&&args.error?0:100);
process.stdout.write('PASS');
'''
    node=shutil.which('node');assert node
    result=subprocess.run([node,'-e',script,str(ROOT/'web/app.js'),json.dumps(
        {'message':message,'error':error,'expected':expected,'open':dialog_open})],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert result.stdout=='PASS'


@pytest.mark.parametrize('scenario',[
    'open','toggle-close','navigate','unrelated-click','escape','desktop-resize',
    'mobile-resize','missing-toggle','missing-nav',
])
def test_responsive_office_menu_keeps_background_inert_only_while_open(scenario):
    script=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8').replace(/\r\n/g,'\n');
const scenario=process.argv[2],start=source.indexOf('function setupOfficeShell(){');
const end=source.indexOf('\nsetupOfficeShell();',start);
assert(start>=0&&end>start);
const classes=()=>({values:new Set(),toggle(name,on){on?this.values.add(name):this.values.delete(name);}});
const events={},attrs={'aria-expanded':'false'},main={inert:false};
const toggle={textContent:'菜单',addEventListener:(name,fn)=>events['toggle:'+name]=fn,
 setAttribute:(name,value)=>attrs[name]=value,getAttribute:name=>attrs[name],focus(){this.focused=true;}};
const sidebar={classList:classes()},body={classList:classes()};
const nav={addEventListener:(name,fn)=>events['nav:'+name]=fn};
const window={innerWidth:390,addEventListener:(name,fn)=>events['window:'+name]=fn};
const lookup={'#office-menu-toggle':scenario==='missing-toggle'?null:toggle,
 '#office-sidebar':sidebar,'#office-navigation':scenario==='missing-nav'?null:nav};
const document={body,querySelector:()=>main,addEventListener:(name,fn)=>events['document:'+name]=fn};
const context={document,window,$:selector=>lookup[selector]};vm.createContext(context);
vm.runInContext(source.slice(start,end)+'\nsetupOfficeShell();',context);
if(scenario.startsWith('missing-')){
 assert.equal(main.inert,false);assert.equal(attrs['aria-expanded'],'false');
}else{
 events['toggle:click']();
 assert.equal(attrs['aria-expanded'],'true');assert.equal(main.inert,true);
 assert.equal(toggle.textContent,'收起');assert(sidebar.classList.values.has('menu-open'));
 assert(body.classList.values.has('office-menu-open'));
 if(scenario==='toggle-close')events['toggle:click']();
 if(scenario==='navigate')events['nav:click']({target:{closest:()=>({dataset:{page:'office'}})}});
 if(scenario==='unrelated-click')events['nav:click']({target:{closest:()=>null}});
 if(scenario==='escape'){events['document:keydown']({key:'Escape'});assert.equal(toggle.focused,true);}
 if(scenario.endsWith('resize')){window.innerWidth=scenario==='desktop-resize'?1440:768;events['window:resize']();}
 const staysOpen=['open','unrelated-click','mobile-resize'].includes(scenario);
 assert.equal(main.inert,staysOpen);assert.equal(attrs['aria-expanded'],String(staysOpen));
 assert.equal(body.classList.values.has('office-menu-open'),staysOpen);
 assert.equal(sidebar.classList.values.has('menu-open'),staysOpen);
 assert.equal(toggle.textContent,staysOpen?'收起':'菜单');
}
process.stdout.write('PASS');
'''
    node=shutil.which('node');assert node
    result=subprocess.run([node,'-e',script,str(ROOT/'web/app.js'),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert result.stdout=='PASS'


def test_office_reset_returns_from_empty_search_and_old_page_to_latest_unfiltered_results():
    script=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8').replace(/\r\n/g,'\n');
const begin=source.indexOf("else if(action==='reset-list')"),end=source.indexOf("else if(action==='create')",begin);
assert(begin>0&&end>begin);
const calls=[],ctx={action:'reset-list',query:'TEST-NO-MATCH',cursor:'older-page',
 render:async()=>calls.push([ctx.query,ctx.cursor])};vm.createContext(ctx);
vm.runInContext('(async()=>{if(false){} '+source.slice(begin,end)+'})()',ctx).then(()=>{
 assert.deepEqual(calls,[['','']]);process.stdout.write('PASS');
}).catch(error=>{console.error(error.stack);process.exitCode=1;});
'''
    node=shutil.which('node');assert node
    result=subprocess.run([node,'-e',script,str(ROOT/'web/office.js')],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert result.stdout=='PASS'
