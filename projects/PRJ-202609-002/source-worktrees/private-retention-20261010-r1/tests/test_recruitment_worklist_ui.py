"""Actual worklist JS with delayed read responses; real Chromium evidence is separate."""
import json
from pathlib import Path
import shutil, subprocess

import pytest

SOURCE = Path(__file__).resolve().parents[1] / 'web/recruitment.js'
SCRIPT = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const scenario=process.argv[2],source=fs.readFileSync(process.argv[1],'utf8');
const events={},closeEvents=[],painted=[],markup=[],calls=[],notices=[],body={firstElementChild:null};
let hold=null,resolve=null,form=null;
const dialog={open:true,addEventListener:(n,f)=>{if(n==='close')closeEvents.push(f);},close(){this.open=false;closeEvents.forEach(f=>f());}};
const state={page:'people',csrf:'fictional'};
const make=(page=1)=>({schema:'recruitment-worklist/1',as_of:'2026-09-14',page,page_size:15,page_count:2,
 total_candidates:16,matching_total:16,stage_counts:{applied:15,closed:1},due_counts:{overdue:15,today:0,upcoming:0,none:1},
 items:[{id:'a',version:1,code:'TEST-A',name:'测试<script>alert(1)</script>',role:'测试研发',status:'applied',
 due_on:'2026-09-12',due_state:'overdue',next_action:'核对申请并安排面试'}]});
function replace(title,html){if(form)form.isConnected=false;body.firstElementChild={title};dialog.open=true;painted.push(title);markup.push(html);}
const context={console,URLSearchParams,encodeURIComponent,state,esc:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;'),
 today:()=> '2026-09-14',crypto:{randomUUID:()=> 'fictional-key'},confirmCheck:'',
 document:{querySelector:s=>s==='#detail'?dialog:s==='#dialog-body'?body:null,addEventListener:(n,f)=>(events[n]||=[]).push(f)},
 FormData:class{get(k){return {q:'  测试研发  ',stage:'applied',due:'overdue'}[k]??null;}},
 notice:(message,error)=>notices.push({message,error}),openDialog:replace,refresh:async()=>{},
 api:async(path,payload)=>{calls.push({path,payload});if(hold)await hold;
 if(path.includes('worklist'))return make(new URL('http://localhost'+path).searchParams.get('page')==='2'?2:1);
 return {candidate:{id:'a',version:1,data:{name:'测试候选人甲',code:'TEST-A',status:'applied',role:'测试研发',applied_on:'2026-09-01',history:[]}},
 originals:[],basis:{ready:false},archive:{ready:true}};}};
vm.createContext(context);vm.runInContext(source,context);const ui=vm.runInContext('RecruitmentUI',context);
async function click(action){const target={disabled:false,isConnected:true,dataset:{recruitment:action},closest(){return this;}};await events.click[0]({target});}
(async()=>{
 if(scenario.startsWith('late-')){
  replace('Existing view','');hold=new Promise(r=>resolve=r);const pending=ui.list();
  if(scenario==='late-close')dialog.close();if(scenario==='late-navigate')state.page='reminders';
  if(scenario==='late-replace')replace('Another form','');
  if(scenario==='late-detail'){hold=null;await ui.open('a');}
  const before=painted.length;resolve();await pending;assert.equal(painted.length,before);
 }else{
  await ui.list();
  if(scenario==='escaped'){assert.ok(markup.at(-1).includes('&lt;script&gt;'));assert.ok(!markup.at(-1).includes('<script>'));}
  else if(scenario==='next-page'){await click('next-page');assert.ok(calls.at(-1).path.includes('page=2'));assert.ok(markup.at(-1).includes('第 2 / 2 页'));}
  else if(scenario==='overdue'){await click('overdue');assert.ok(calls.at(-1).path.includes('due=overdue'));assert.ok(calls.at(-1).path.includes('page=1'));}
  else if(scenario==='today'){await click('due-today');assert.ok(calls.at(-1).path.includes('due=today'));}
  else if(scenario==='reset'){await click('overdue');await click('reset-filters');assert.ok(calls.at(-1).path.includes('due=all'));}
  else if(scenario==='search'){
   form={id:'recruit-filter',dataset:{},isConnected:true};body.firstElementChild=form;
   await events.submit[0]({target:form,submitter:{disabled:false,isConnected:true},preventDefault(){}});
   const url=new URL('http://localhost'+calls.at(-1).path);assert.equal(url.searchParams.get('q'),'测试研发');
   assert.equal(url.searchParams.get('stage'),'applied');assert.equal(url.searchParams.get('due'),'overdue');
  }
 }
 assert.ok(calls.every(c=>c.payload===undefined),'queue actions must never issue business writes');
 assert.equal(notices.length,0);process.stdout.write(JSON.stringify({state:'PASS',scenario,reads:calls.length}));
})().catch(e=>{console.error(e.stack);process.exitCode=1;});
'''

@pytest.mark.parametrize('scenario',['escaped','next-page','overdue','today','reset','search',
    'late-close','late-navigate','late-replace','late-detail'])
def test_recruitment_worklist_uses_only_current_view_and_read_requests(scenario):
    node = shutil.which('node')
    assert node, 'Existing Node.js is required for development UI regression.'
    result = subprocess.run([node,'-e',SCRIPT,str(SOURCE),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['state'] == 'PASS'
