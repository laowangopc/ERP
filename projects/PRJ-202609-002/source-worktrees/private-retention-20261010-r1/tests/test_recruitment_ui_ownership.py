"""Run actual material UI code with controlled late responses; Chromium evidence is separate."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

SOURCE = Path(__file__).resolve().parents[1] / 'web' / 'recruitment.js'
SCRIPT = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const scenario=process.argv[2],source=fs.readFileSync(process.argv[1],'utf8');
const defer=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};
const events={},closeEvents=[],painted=[],markup=[],notices=[],calls=[];
let form=null,refreshHold=null,loadHold=null,holdEmployee=null;
const save=defer(),body={firstElementChild:null};
const dialog={open:false,addEventListener:(name,fn)=>{if(name==='close')closeEvents.push(fn);},
 close(){this.open=false;for(const fn of closeEvents)fn();}};
const rows=Object.fromEntries(['a','b'].map(id=>[id,{id,version:1,data:{name:'Fictional '+id,
 status:'applied',history:[],code:'TEST-'+id,applied_on:'2026-09-01',role:'Fictional role',material_catalog:{revision:1,actor:'admin',approval_reference:'APPROVED',requirements:[],entries:{}},
 assignment_material_contexts:{},material_catalog_history:[]}}]));
function replace(title,html){if(form)form.isConnected=false;body.firstElementChild={title};dialog.open=true;painted.push(title);markup.push(String(html??''));}
const state={page:'people',csrf:'fictional'};
const context={console,URLSearchParams,encodeURIComponent,state,esc:value=>String(value??''),today:()=> '2026-09-14',
 crypto:{randomUUID:()=> 'fictional-key'},confirmCheck:'',
 document:{querySelector:selector=>{if(selector==='#detail')return dialog;if(selector==='#dialog-body')return body;throw new Error('Unexpected query '+selector);},
 querySelectorAll:()=>[],addEventListener:(name,fn)=>(events[name]||=[]).push(fn)},
 FormData:class {constructor() {this.fields={confirmed:'on',responsible:'Fictional owner',due:'2026-09-14',note:'Fictional followup'};}
 get(key){return this.fields[key]??null;}has(key){return key in this.fields;}getAll(key){return this.has(key)?[this.get(key)]:[];}},
 notice:(message,error)=>notices.push({message,error:!!error}),openDialog:replace,
 refresh:async()=>{calls.push('refresh');if(refreshHold)await refreshHold.promise;},
 api:async(path,payload)=>{
  if(payload){calls.push({path,payload});await save.promise;return rows.a;}
  const id=path.split('/')[4];if(!rows[id])throw new Error('Unknown employee');
  if(loadHold&&id===holdEmployee)await loadHold.promise;
  const broken=['archive-broken','readonly-broken'].includes(scenario);
  return {candidate:rows[id],originals:broken?[{id:'broken',error:'原件无法核对，请保留原记录并重新上传正确依据。'}]:[],
    basis:{ready:scenario==='archive-frozen-broken',message:'请重新核对依据。'},
    archive:{ready:!['archive-broken','archive-frozen-broken','readonly-broken'].includes(scenario),message:'资料无法完整核对，请保留记录并联系维护人员。'}};
 }};
vm.createContext(context);vm.runInContext(source,context);
const ui=vm.runInContext('RecruitmentUI',context);
(async()=>{
 if(['archive-broken','archive-frozen-broken','readonly-handoff','readonly-closed','readonly-broken'].includes(scenario)){
  rows.a.data.status=scenario==='archive-broken'?'accepted':scenario==='readonly-closed'?'closed':'handed_off';
  if(rows.a.data.status==='handed_off')rows.a.data.employee_id='employee-a';
  await ui.open('a');const html=markup.at(-1);
  if(scenario==='readonly-closed'){
   assert.ok(html.includes('只供查阅'));
   assert.ok(!html.includes('员工入职清单'),'closed candidates without an employee must not suggest nonexistent onboarding');
   assert.ok(!html.includes('data-recruitment="upload"'));
  }else if(scenario==='readonly-broken'){
   assert.ok(!html.includes('重新上传'),'readonly records cannot offer an unavailable upload action');
   assert.ok(html.includes('联系维护人员'));
   assert.ok(!html.includes('href="/api/people/recruitment/a/archive-package"'));
  }else if(scenario.startsWith('archive-')){
   assert.ok(!html.includes('href="/api/people/recruitment/a/archive-package"'),'unavailable archive must not navigate to raw API errors');
   assert.ok(html.includes('资料包暂时无法下载'),'explain the unavailable download');
  }else{
   assert.ok(html.includes('href="/api/people/recruitment/a/archive-package"'));
   assert.ok(!html.includes('保存结果前需选择'),'readonly handoff must not suggest editable results');
   assert.ok(html.includes('只供查阅'),'explain readonly records');
  }
 }else if(scenario.startsWith('save-')){
  await ui.open('a');
  form={id:'recruit-schedule',dataset:{candidate:'a',version:'1'},isConnected:true,closest:()=>dialog};
  body.firstElementChild=form;const submitter={disabled:false,isConnected:true};
  const pending=events.submit[0]({target:form,submitter,preventDefault(){}});
  if(scenario==='save-close')dialog.close();
  if(scenario==='save-navigate')state.page='reminders';
  if(scenario==='save-replace')replace('Another record with retained draft');
  if(scenario==='save-close-during-refresh')refreshHold=defer();
  if(scenario==='save-close-during-load'){loadHold=defer();holdEmployee='a';}
  save.resolve();
  if(refreshHold){await new Promise(setImmediate);dialog.close();refreshHold.resolve();}
  if(loadHold){await new Promise(setImmediate);dialog.close();loadHold.resolve();}
  const beforePaint=painted.length;await pending;
  assert.equal(calls.filter(c=>typeof c==='object').length,1,'save exactly once');
  assert.equal(calls.filter(c=>c==='refresh').length,1,'successful result refreshes current data');
  assert.equal(notices.at(-1).message,'招聘记录已保存。');
  if(scenario==='save-active')assert.equal(painted.length,beforePaint+1,'active form refreshed');
  else assert.equal(painted.length,beforePaint,'late result must not reopen or replace the view');
  if(scenario.includes('close'))assert.equal(dialog.open,false);
  if(scenario==='save-replace')assert.equal(body.firstElementChild.title,'Another record with retained draft');
  if(scenario==='save-navigate')assert.equal(state.page,'reminders');
 }else{
  if(scenario==='load-newer'){
   loadHold=defer();holdEmployee='a';const old=ui.open('a');
   await ui.open('b');loadHold.resolve();await old;
   assert.equal(painted.length,1);assert.equal(painted[0],'Fictional b · 招聘办理');
  }else{
   replace('Existing dialog');loadHold=defer();holdEmployee='a';const pending=ui.open('a');
   if(scenario==='load-close')dialog.close();
   if(scenario==='load-navigate')state.page='reminders';
   if(scenario==='load-replace')replace('Another dialog');
   const beforePaint=painted.length;loadHold.resolve();await pending;
   assert.equal(painted.length,beforePaint,'stale load must not paint');
   if(scenario==='load-close')assert.equal(dialog.open,false);
   if(scenario==='load-replace')assert.equal(body.firstElementChild.title,'Another dialog');
  }
 }
 process.stdout.write(JSON.stringify({state:'PASS',scenario,painted:painted.length,posts:calls.filter(c=>typeof c==='object').length}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


@pytest.mark.parametrize('scenario', [
    'save-active', 'save-close', 'save-navigate', 'save-replace',
    'save-close-during-refresh', 'save-close-during-load',
    'load-close', 'load-navigate', 'load-replace', 'load-newer',
    'archive-broken', 'archive-frozen-broken', 'readonly-handoff',
    'readonly-closed', 'readonly-broken',
])
def test_recruitment_ui_only_updates_the_current_owned_view(scenario):
    node = shutil.which('node')
    assert node, 'Development UI regression requires Node.js, not a production dependency.'
    result = subprocess.run([node, '-e', SCRIPT, str(SOURCE), scenario],
                            capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['state'] == 'PASS'
