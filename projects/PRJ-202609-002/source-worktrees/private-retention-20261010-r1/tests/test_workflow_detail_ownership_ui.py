"""Actual app/workflow public events; bounded fake host, not browser acceptance."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


RUNNER = r'''
'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const root=process.argv[1],kind=process.argv[2],stage=process.argv[3],transition=process.argv[4],outcome=process.argv[5],domain=process.argv[6];
const handlers={},reads=[],businessWrites=[],authWrites=[],buttons=[],pending=new Map(),nodes=new Map();
const rawFailure='SECRET_SYNTHETIC_TRACE /internal/private-path owner=must-not-display';
let children=new Map(),realNetwork=0,sessionNo=1,uuid=0;
class Region {
  constructor(id=''){this.id=id;this.html='';this.textContent='';this.hidden=false;this.isConnected=true;this.disabled=false;this.dataset={};this.value='';this.classList={toggle(){},remove(){}};this.listeners={};}
  get innerHTML(){return this.html;}
  set innerHTML(value){this.html=value;if(this.id==='dialog-body'){for(const item of children.values())item.isConnected=false;children=new Map();}}
  insertAdjacentHTML(where,html){this.html=where==='afterbegin'?html+this.html:this.html+html;}
  querySelector(selector){if(this.id==='dialog-body')return query(selector.startsWith('#')?selector:'#dialog-body '+selector);return null;}
  querySelectorAll(){return [];}
  addEventListener(name,fn){(this.listeners[name]??=[]).push(fn);}
  focus(){}
  matches(){return false;}
  closest(){return null;}
  remove(){this.isConnected=false;}
}
for(const id of ['workspace','login','content','notice','dialog-title','dialog-body','dialog-error','close-dialog','detail','page-title','page-description','page-actions','eyebrow','runtime-label','login-scope','login-error'])nodes.set('#'+id,new Region(id));
const body=nodes.get('#dialog-body'),detail=nodes.get('#detail');detail.open=false;
detail.showModal=()=>{detail.open=true;};
detail.close=()=>{detail.open=false;for(const fn of detail.listeners.close||[])fn({target:detail});};
function child(key){if(!children.has(key))children.set(key,new Region(key));return children.get(key);}
function query(selector){
  if(nodes.has(selector))return nodes.get(selector);
  if(selector==='#intake-form'||selector==='#wf-action'||selector==='#wf-template-edit')return null;
  if(selector==='#content > p:last-child')return child('scope');
  if(['.wf-case-intro > p:last-child','.wf-case-intro .status','.wf-materials','#dialog-body > .form-footer'].includes(selector))return body.innerHTML.includes('wf-case-intro')?child(selector):null;
  if(selector==='#wf-feedback')return child('.wf-materials').innerHTML.includes('id="wf-feedback"')?child(selector):null;
  if(selector==='#handover-native-link')return body.innerHTML.includes('id="handover-native-link"')?child(selector):null;
  if(selector==='#wf-create')return body.innerHTML.includes('id="wf-create"')?child(selector):null;
  if(selector.startsWith('#wf-create '))return query('#wf-create')?child(selector):null;
  return null;
}
const document={title:'',addEventListener:(name,fn)=>(handlers[name]??=[]).push(fn),querySelector:query,querySelectorAll:()=>[],createElement:()=>new Region(),body:new Region()};
function spec(id='probe',code='probe',action='record'){
  return{code,name:'合成模板 '+id,purpose:'合成用途 <img onerror=synthetic()>',materials:[],steps:action==='record'?[]:[{key:'review',title:'合成核对步骤',action,instructions:'先核对原件。',depends_on:[],materials:[],due_days:7,optional:false}]};
}
function caseRow(id,d=domain,definition=spec(id)){
  return{id,version:1,ready_steps:[],missing_materials:[],attachments:{},progress:{handled:0,total:definition.steps.length},step_checks:Object.fromEntries(definition.steps.map(t=>[t.key,[]])),applicability:{},
    data:{title:'合成办理 '+d+' '+id,status:'active',definition,template_revision:1,materials:{},history:[],steps:Object.fromEntries(definition.steps.map(t=>[t.key,{status:'pending',due:'2026-10-20',evidence:[],history:[]}]))}};
}
function templateRow(id,d=domain,definition=spec(id)){return{id,version:1,data:{status:'active',revision:1,definition}};}
const closeout={available:true,archive_supported:false,archive_ready:false,blockers:[],open_feedback_count:0};
const reply=data=>({ok:true,status:200,json:async()=>data});
function queue(url){let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});const item={url,promise,resolve,reject,seen:0};if(!pending.has(url))pending.set(url,[]);pending.get(url).push(item);return item;}
const endpoint=(k,id,d=domain)=>'/api/workflows/'+d+'/'+(k==='template'?'templates':'cases')+'/'+encodeURIComponent(id);
const urlFor=(k,phase,id)=>phase==='feedback'?'/api/workflows/'+domain+'/feedback?case_id='+encodeURIComponent(id):endpoint(k,id)+(phase==='primary'?'':'/'+phase);
const defaultData=url=>{
  if(url==='/api/runtime')return{real_data:false};if(url==='/api/session')return{csrf:'synthetic-session-'+sessionNo};
  if(url==='/api/finance')return{running:false,message:'合成财务服务尚未启动'};
  if(url.startsWith('/api/finance-operations/handovers/'))return{problems:[],handover:{data:{native:{id:url.split('/').at(-1),period:'2026-10',state_label:'合成交接待核对',recipient:'合成接收方',rounds:[],issues:[],history:[]}}}};
  if(url.endsWith('/closeout'))return closeout;if(url.endsWith('/incidents')||url.includes('/feedback?'))return[];
  const match=url.match(/^\/api\/workflows\/(finance|legal|people|admin)\/(cases|templates)\/([^/]+)$/);
  if(match)return match[2]==='cases'?caseRow(decodeURIComponent(match[3]),match[1]):templateRow(decodeURIComponent(match[3]),match[1]);
  return[];
};
const context={console,document,window:{location:{href:'http://127.0.0.1:8765/',hostname:'127.0.0.1'},HarnessUI:null,ErpReact:{has:page=>['workflows','workflow-template','workflow-template-editor','workflow-template-action','workflow-new-case','workflow-case','workflow-case-form','workflow-history','workflow-entry','workflow-handover','workflow-recurring','workflow-recurring-schedule','workflow-recurring-period','workflow-recurring-form','workflow-policy-links','workflow-policy-fields','reminders','reminder-detail','reminder-form'].includes(page),unmount(){},mount(page,host,props){if(page==='workflows')host.innerHTML='<div data-react-page="workflows" data-tab="'+props.tab+'" data-domain="'+props.domain+'">'+props.cases.map(row=>'<button data-wf="case" data-value="'+row.id+'"></button>').join('')+'</div>';else if(page==='workflow-template')host.innerHTML='<div data-react-page="workflow-template">'+String(props.template.data.definition.name).replace(/</g,'&lt;')+'</div>';else if(page==='workflow-template-editor'){host.innerHTML='<form id="wf-template-edit"></form>';child('#wf-template-edit').wfSpec=structuredClone(props.spec);}else if(page==='workflow-new-case')host.innerHTML='<form id="wf-create" data-subject="'+(props.subject?.selected||'')+'"></form>';else if(page==='workflow-case-form')host.innerHTML=require(root+'/tests/workflow_case_view.js').serializeForm(props);else if(page.startsWith('reminder'))host.innerHTML=require(root+'/tests/workflow_case_view.js').serializeReminder(page,props);else if(page.startsWith('workflow-policy-'))host.innerHTML=require(root+'/tests/workflow_case_view.js').serializePolicy(page,props);else if(page.startsWith('workflow-recurring'))host.innerHTML=require(root+'/tests/workflow_case_view.js').serializeRecurring(page,props);else if(['workflow-history','workflow-entry','workflow-handover'].includes(page))host.innerHTML=require(root+'/tests/workflow_case_view.js')['serialize'+{'workflow-history':'History','workflow-entry':'Entry','workflow-handover':'Handover'}[page]](props);else if(page==='workflow-case'){const f=props.feedback,text=value=>String(value).replace(/</g,'&lt;');host.innerHTML='<div data-react-page="workflow-case" class="wf-case-intro">'+text(props.intro.template)+(props.closeout?'':'暂时无法读取检查结果')+(props.incidents?'':'异常记录未读取')+'</div>';child('.wf-materials').innerHTML='<section id="wf-feedback"></section>';child('#wf-feedback').innerHTML=f.state==='ready'?f.rows.map(row=>text(row.note)).join(''):f.state==='error'?'暂时无法读取反馈':'正在读取这条办理的反馈…';}else host.innerHTML='<form id="wf-template-action" data-action="'+props.action+'"></form>';}}},Node:{TEXT_NODE:3},Blob,URL,crypto:{randomUUID:()=> 'synthetic-ui-'+(++uuid)},setTimeout(){},
  FormData:class {constructor(form){this.values=form.values||{};}*[Symbol.iterator](){yield* Object.entries(this.values);}get(key){return this.values[key]??null;}has(key){return Object.hasOwn(this.values,key);}},
  fetch:async(url,options={})=>{
    if(!url.startsWith('/api/')){realNetwork++;throw Error('Unexpected network');}
    reads.push(url);
    if(options.method==='POST'){
      if(['/api/login','/api/logout'].includes(url)){authWrites.push(url);if(url==='/api/login')sessionNo++;return reply({csrf:'synthetic-session-'+sessionNo});}
      businessWrites.push(url);throw Error('Unexpected business write');
    }
    const item=pending.get(url)?.shift();if(item){item.seen++;return item.promise;}
    return reply(defaultData(url));
  }};
vm.createContext(context);
vm.runInContext(fs.readFileSync(root+'/web/app.js','utf8'),context);
vm.runInContext(fs.readFileSync(root+'/web/workflows.js','utf8')+'\nglobalThis.publicUI=WorkflowUI;',context);
const flush=async()=>{for(let i=0;i<45;i++)await Promise.resolve();};
function eventTarget(button){return{closest:selector=>selector==='button'||selector==='button[data-wf]'&&button.dataset.wf?button:null};}
function click(action,value='',type='wf'){
  const button=new Region();button.dataset=type==='wf'?{wf:action,value}:type==='page'?{page:action}:{};if(type==='id')button.id=action;buttons.push(button);
  return Promise.all((handlers.click||[]).map(fn=>fn({target:eventTarget(button)})));
}
async function changeDomain(d){const target=new Region('wf-domain');target.value=d;for(const fn of handlers.change||[])await fn({target});await flush();}
const rendered=()=>body.innerHTML+[...children.values()].map(item=>item.innerHTML+' '+item.textContent).join('');
const snap=()=>({title:nodes.get('#dialog-title').textContent,html:rendered(),open:detail.open,notice:nodes.get('#notice').textContent,content:nodes.get('#content').innerHTML});
function noRaw(){assert(!JSON.stringify(snap()).includes(rawFailure));assert(!rendered().includes('<img'));}
async function settle(item,data){assert.equal(item.seen,1,'Must control an actual public read');if(outcome==='error')item.reject(Error(rawFailure));else item.resolve(reply(data));await flush();}
async function navigate(){await click('overview','','page');await flush();}
async function loginAgain(){const form=new Region('login-form');form.values={username:'synthetic-user',password:'synthetic-only'};form.password={value:'synthetic-only'};form.matches=()=>false;for(const fn of handlers.submit||[])await fn({target:form,preventDefault(){},submitter:null});await flush();}
async function applyTransition(){
  if(transition==='same-id'||transition==='other-id'){await click(kind,transition==='same-id'?'old':'fresh');await flush();}
  else if(transition==='other-kind'){await click(kind==='case'?'template':'case','fresh');await flush();}
  else if(transition==='domain'||transition==='domain-roundtrip'){await changeDomain(domain==='people'?'admin':'people');if(transition==='domain-roundtrip')await changeDomain(domain);}
  else if(transition==='close'){await click('close-dialog','','id');}
  else if(transition==='cancel'){for(const fn of detail.listeners.cancel||[])fn({target:detail});detail.close();}
  else if(transition==='leave'||transition==='leave-return'){await navigate();if(transition==='leave-return'){await click('workflows','','page');await flush();}}
  else if(transition==='foreign-dialog'){await click('change-password','','id');}
  else if(transition==='logout'||transition==='logout-login'){await click('logout','','id');await flush();if(transition==='logout-login'){await loginAgain();await click('workflows','','page');await flush();}}
  else if(transition==='reload'){await click('reload');await flush();}
  else if(transition==='tab'){await click('templates','', 'wf');}
  else if(transition==='tab-change'){await click('tab','templates');await flush();}
  else if(!['normal','current-error'].includes(transition))throw Error('Unknown transition '+transition);
}
function linkedCall(type,id='source-old'){
  if(type==='reminder')return context.publicUI.openFromReminder(domain,id);
  if(type==='meeting')return context.publicUI.openMeeting(id);
  if(type==='renewal')return context.publicUI.openRenewal(id,'synthetic-cycle');
  if(type==='purchase')return context.publicUI.openPurchase(id);
  if(type==='handover')return context.publicUI.openHandover(id);
  throw Error(type);
}
(async()=>{
  await flush();await click('workflows','','page');await flush();await changeDomain(domain);assert.equal(nodes.get('#workspace').hidden,false);
  if(kind==='case'||kind==='template'){
    const item=queue(urlFor(kind,stage,'old')),reading=click(kind,'old');await flush();assert.equal(item.seen,1);
    const oldFeedback=query('#wf-feedback');await applyTransition();const before=snap();
    const value=stage==='primary'?(kind==='case'?caseRow('old'):templateRow('old')):stage==='closeout'?closeout:stage==='incidents'?[]:[{id:'old-feedback',data:{note:'旧反馈唯一标记',status:'open',template_revision:1,created_at:'2026-10-09T00:00:00Z'}}];
    await settle(item,value);await reading;
    if(transition==='normal'){
      assert.equal(detail.open,true);assert(nodes.get('#dialog-title').textContent.includes('old'));
      assert.equal(nodes.get('#notice').textContent,'');
      if(stage==='feedback')assert(query('#wf-feedback').innerHTML.includes('旧反馈唯一标记'));
    }else if(transition==='current-error'){
      assert.equal(detail.open,true);assert(/未读取|无法读取|门禁|反馈/.test(rendered()),rendered());noRaw();
      if(stage==='incidents')assert(/异常.*未读取|无法读取异常/.test(rendered()),'Unavailable incidents must not look like no incidents');
      if(stage==='primary'){assert(rendered().includes('重新读取'),rendered());await click(kind,'old');await flush();assert(nodes.get('#dialog-title').textContent.includes('old'));}
    }else{
      assert.deepEqual(snap(),before,'An older detail must not alter the newer view/dialog/notice');
      if(oldFeedback)assert(!oldFeedback.innerHTML.includes('旧反馈唯一标记'),'Closed/detached old feedback must not change');
    }
    const oldSuffix='/'+(stage==='primary'?'closeout':stage==='closeout'?'incidents':'feedback?case_id=old');
    if(['domain','domain-roundtrip'].includes(transition))assert(!reads.some(url=>url.includes('/'+(domain==='people'?'admin':'people')+'/cases/old'+oldSuffix)),'Must never continue the old chain through a new domain');
  }else if(['reminder','meeting','renewal','purchase'].includes(kind)){
    const item=queue('/api/workflows/'+domain+'/cases');const reading=linkedCall(kind);await flush();assert.equal(item.seen,1);
    await applyTransition();const before=snap();await settle(item,[]);await reading;
    if(transition==='normal')assert(detail.open&&nodes.get('#dialog-title').textContent!=='');
    else if(transition==='current-error'){assert(/未读取|无法读取/.test(rendered()+nodes.get('#content').innerHTML));noRaw();}
    else assert.deepEqual(snap(),before,'An obsolete linked entry must not reopen or issue later reads');
    if(transition!=='normal'&&transition!=='current-error')assert(!reads.includes(endpoint('case','source-old')),'No stale reminder continuation');
  }else if(kind==='handover'){
    const item=queue(stage==='primary'?'/api/finance-operations/handovers/source-old':'/api/finance');const reading=linkedCall(kind);await flush();assert.equal(item.seen,1);
    const old=query('#handover-native-link');await applyTransition();const before=snap();await settle(item,defaultData(item.url));await reading;
    if(transition==='normal')assert(detail.open&&nodes.get('#dialog-title').textContent.includes('月度财务交接'));
    else if(transition==='current-error'){assert(/未读取|无法读取|检查|重试/.test(rendered()));noRaw();}
    else {assert.deepEqual(snap(),before);if(old)assert(!old.textContent.includes(rawFailure));}
  }else throw Error('Unknown kind '+kind);
  noRaw();assert.equal(businessWrites.length,0);assert.equal(realNetwork,0);
  for(const button of buttons)if(button.isConnected)assert.equal(button.disabled,false);
  assert([...pending.values()].every(items=>items.length===0));
  console.log(JSON.stringify({actual_app_and_workflow:true,kind,stage,transition,outcome,domain,business_writes:0,real_network_calls:0,browser_or_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


CASES = []
TRANSITIONS = ['same-id', 'other-id', 'other-kind', 'domain', 'domain-roundtrip',
               'close', 'cancel', 'leave', 'leave-return', 'foreign-dialog',
               'logout', 'logout-login', 'reload', 'tab-change']
for kind in ('case', 'template'):
    for domain in ('finance', 'legal', 'people', 'admin'):
        CASES.append((kind, 'primary', 'normal', 'success', domain))
        CASES.append((kind, 'primary', 'current-error', 'error', domain))
        for transition in TRANSITIONS:
            for outcome in ('success', 'error'):
                CASES.append((kind, 'primary', transition, outcome, domain))
for stage in ('closeout', 'incidents', 'feedback'):
    for domain in ('finance', 'legal', 'people', 'admin'):
        CASES.append(('case', stage, 'normal', 'success', domain))
        CASES.append(('case', stage, 'current-error', 'error', domain))
        for transition in ('other-id', 'domain', 'close', 'foreign-dialog', 'logout'):
            for outcome in ('success', 'error'):
                CASES.append(('case', stage, transition, outcome, domain))
for kind in ('reminder', 'meeting', 'renewal', 'purchase', 'handover'):
    stages = ('primary', 'link') if kind == 'handover' else ('entry',)
    for stage in stages:
        CASES.append((kind, stage, 'normal', 'success', 'admin'))
        CASES.append((kind, stage, 'current-error', 'error', 'admin'))
        for transition in ('domain', 'close', 'leave-return', 'foreign-dialog', 'logout-login'):
            for outcome in ('success', 'error'):
                CASES.append((kind, stage, transition, outcome, 'admin'))


@pytest.mark.parametrize('kind,stage,transition,outcome,domain', CASES)
def test_public_detail_and_linked_entry_owns_all_late_continuations(kind, stage, transition, outcome, domain):
    node = shutil.which('node')
    assert node, 'Existing Node required; no installation or skipping'
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([node, '-e', RUNNER, str(root), kind, stage, transition, outcome, domain],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    assert json.loads(result.stdout) == {
        'actual_app_and_workflow': True, 'kind': kind, 'stage': stage,
        'transition': transition, 'outcome': outcome, 'domain': domain,
        'business_writes': 0, 'real_network_calls': 0,
        'browser_or_visual_acceptance': False,
    }
