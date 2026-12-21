"""Public forms in the actual app/workflows; fake DOM/network, not browser QA."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


RUNNER = r'''
'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const [root,operation,stage,transition,outcome,domain]=process.argv.slice(1);
const handlers={},requests=[],writes=[],authWrites=[],buttons=[],pending=new Map(),nodes=new Map();
const rawFailure='SYNTHETIC_SECRET_TRACE /internal/private-path 内部错误不得显示';
let children=new Map(),uuid=0,sessionNo=1,realNetwork=0;
class Region {
  constructor(id=''){this.id=id;this.html='';this.textContent='';this.hidden=false;this.isConnected=true;this.disabled=false;this.dataset={};this.value='';this.listeners={};this.classList={toggle(){},remove(){}};this.elements={namedItem:()=>null};}
  get innerHTML(){return this.html;}
  set innerHTML(value){this.html=value;if(this.id==='dialog-body'){for(const item of children.values())item.isConnected=false;children=new Map();}}
  insertAdjacentHTML(where,html){this.html=where==='afterbegin'?html+this.html:this.html+html;}
  addEventListener(name,fn){(this.listeners[name]??=[]).push(fn);}
  querySelector(selector){if(this.id==='dialog-body')return query(selector);const item=child(this.id+' '+selector);if(selector.startsWith('[name="swo-'))item.value='always';return item;}
  querySelectorAll(){return [];}
  closest(selector){return ['fieldset','label'].includes(selector)?child(this.id+' '+selector):null;}
  matches(){return false;}
  focus(){}
  add(){}
  remove(){this.isConnected=false;}
}
for(const id of ['workspace','login','login-form','sso-login','change-password','content','notice','dialog-title','dialog-body','dialog-error','close-dialog','detail','page-title','page-description','page-actions','eyebrow','runtime-label','login-scope','login-error'])nodes.set('#'+id,new Region(id));
nodes.set('.account',new Region('account'));nodes.set('.test-notice',new Region('test-notice'));
const body=nodes.get('#dialog-body'),detail=nodes.get('#detail');detail.open=false;
detail.showModal=()=>{detail.open=true;};detail.close=()=>{detail.open=false;for(const fn of detail.listeners.close||[])fn({target:detail});};
function child(key){if(!children.has(key))children.set(key,new Region(key));return children.get(key);}
function query(selector){
  if(nodes.has(selector))return nodes.get(selector);
  if(selector==='#intake-form')return null;
  if(selector==='#wf-feedback')return child('.wf-materials').innerHTML.includes('id="wf-feedback"')?child(selector):null;
  if(/^#wf-[a-z-]+$/.test(selector)){
    const id=selector.slice(1),match=body.innerHTML.match(new RegExp('<form id="'+id+'"([^>]*)>'));
    if(!match)return null;
    const form=child(selector);form.id=id;
    for(const attr of match[1].matchAll(/data-([a-z]+)="([^"]*)"/g))form.dataset[attr[1]]=attr[2];
    return form;
  }
  if(selector==='#content > p:last-child')return child('scope');
  if(['.wf-case-intro > p:last-child','.wf-case-intro .status','.wf-materials','#dialog-body > .form-footer'].includes(selector))return body.innerHTML.includes('wf-case-intro')?child(selector):null;
  if(selector.startsWith('[name="'))return child(selector);
  return null;
}
const document={title:'',addEventListener:(name,fn)=>(handlers[name]??=[]).push(fn),querySelector:query,querySelectorAll:()=>[],createElement:()=>new Region(),body:new Region()};
function spec(id='old'){return {code:'PROBE-'+id,name:'合成模板 '+id,purpose:'核对合成办理依据',responsible:'合成负责人',review_cycle_days:180,
  materials:[{key:'note',label:'说明',kind:'text',required:true},{key:'original',label:'原件',kind:'file',required:false}],
  steps:[{key:'check',title:'人工核对步骤',action:'record',instructions:'核对原件后记录依据',depends_on:[],materials:['note'],due_days:7,optional:false}]};}
function caseRow(id,d=domain,version=11){const definition=spec(id);return {id,version,ready_steps:['check'],missing_materials:[],attachments:{},progress:{handled:0,total:1},step_checks:{check:[]},applicability:{check:'active'},
  data:{title:'合成办理 '+d+' '+id,status:'active',definition,template_revision:1,materials:{note:'原说明'},history:[],steps:{check:{status:'pending',due:'2026-10-20',evidence:[],history:[]}}}};}
function templateRow(id,d=domain){return {id,version:7,data:{status:operation==='template-publish'?'draft':'active',revision:1,definition:spec(id)}};}
function feedbackRow(id='feedback-old'){return {id,version:2,data:{case_id:'old',note:'合成流程建议',status:'open',category:'wording',template_name:'合成模板 old',template_code:'PROBE-old',template_revision:1,created_at:'2026-10-09T00:00:00Z'}};}
const incident={id:'incident-old',version:5,data:{kind:'failure',status:'open',note:'合成异常待核对',created_at:'2026-10-09T00:00:00Z',created_by:'合成人员',attempts:[],attempt_limit:3,evidence:[]}};
const reply=(data,status=200)=>({ok:status<400,status,json:async()=>data});
const closeout={available:true,archive_supported:false,archive_ready:false,blockers:[],open_feedback_count:0};
function defaultData(url){
  if(url==='/api/runtime')return {real_data:false};if(url==='/api/session')return {csrf:'synthetic-session-'+sessionNo};
  if(url.endsWith('/closeout'))return closeout;if(url.endsWith('/incidents'))return [incident];
  if(url.endsWith('/subjects'))return [{id:'synthetic-subject',label:'合成业务对象',code:'SYNTHETIC',status:'active',kind:domain==='legal'?'contract':domain==='people'?'person':'asset'}];
  if(url.includes('/feedback?'))return [feedbackRow()];
  if(url.match(/\/feedback\/[^/]+$/))return feedbackRow(url.split('/').at(-1));
  if(url.match(/^\/api\/workflows\/[^/]+\/templates$/))return [templateRow('old'),templateRow('fresh')];
  const match=url.match(/^\/api\/workflows\/(finance|legal|people|admin)\/(cases|templates)\/([^/]+)$/);
  if(match)return match[2]==='cases'?caseRow(match[3],match[1]):templateRow(match[3],match[1]);
  return [];
}
function queue(url,method='GET'){let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});const item={url,method,promise,resolve,reject,seen:0};const key=method+' '+url;if(!pending.has(key))pending.set(key,[]);pending.get(key).push(item);return item;}
const context={console,document,window:{location:{href:'http://127.0.0.1:8765/',hostname:'127.0.0.1'},HarnessUI:null,ErpReact:{has:page=>['workflows','workflow-template','workflow-template-editor','workflow-template-action','workflow-new-case','workflow-case','workflow-case-form','workflow-history','workflow-entry','workflow-handover','workflow-recurring','workflow-recurring-schedule','workflow-recurring-period','workflow-recurring-form','workflow-policy-links','workflow-policy-fields','reminders','reminder-detail','reminder-form'].includes(page),unmount(){},mount(page,host,props){if(page==='workflows')host.innerHTML='<div data-react-page="workflows" data-tab="'+props.tab+'" data-domain="'+props.domain+'">'+props.cases.map(row=>'<button data-wf="case" data-value="'+row.id+'"></button>').join('')+'</div>';else if(page==='workflow-template')host.innerHTML='<div data-react-page="workflow-template">'+String(props.template.data.definition.name).replace(/</g,'&lt;')+'</div>';else if(page==='workflow-template-editor'){host.innerHTML='<form id="wf-template-edit"></form>';child('#wf-template-edit').wfSpec=structuredClone(props.spec);}else if(page==='workflow-new-case')host.innerHTML='<form id="wf-create" data-subject="'+(props.subject?.selected||'')+'"></form>';else if(page==='workflow-case-form')host.innerHTML=require(root+'/tests/workflow_case_view.js').serializeForm(props);else if(page.startsWith('reminder'))host.innerHTML=require(root+'/tests/workflow_case_view.js').serializeReminder(page,props);else if(page.startsWith('workflow-policy-'))host.innerHTML=require(root+'/tests/workflow_case_view.js').serializePolicy(page,props);else if(page.startsWith('workflow-recurring'))host.innerHTML=require(root+'/tests/workflow_case_view.js').serializeRecurring(page,props);else if(['workflow-history','workflow-entry','workflow-handover'].includes(page))host.innerHTML=require(root+'/tests/workflow_case_view.js')['serialize'+{'workflow-history':'History','workflow-entry':'Entry','workflow-handover':'Handover'}[page]](props);else if(page==='workflow-case'){const f=props.feedback,text=value=>String(value).replace(/</g,'&lt;');host.innerHTML='<div data-react-page="workflow-case" class="wf-case-intro">'+text(props.intro.template)+(props.closeout?'':'暂时无法读取检查结果')+(props.incidents?'':'异常记录未读取')+'</div>'+(v=>v.sidebar+v.footer)(require(root+'/tests/workflow_case_view.js').serialize(props));child('.wf-materials').innerHTML='<section id="wf-feedback"></section>';child('#wf-feedback').innerHTML=f.state==='ready'?f.rows.map(row=>text(row.note)+require(root+'/tests/workflow_case_view.js').button(row.button)).join(''):f.state==='error'?'暂时无法读取反馈':'正在读取这条办理的反馈…';}else host.innerHTML='<form id="wf-template-action" data-action="'+props.action+'"></form>';}}},Node:{TEXT_NODE:3},Blob,URL,structuredClone,setTimeout(){},Option:class {constructor(text,value){this.text=text;this.value=value;}},crypto:{randomUUID:()=> 'synthetic-submit-'+(++uuid)},
  FormData:class {constructor(form){this.values={...form.values};}*[Symbol.iterator](){yield* Object.entries(this.values);}get(key){return this.values[key]??null;}getAll(key){const value=this.get(key);return value===null?[]:Array.isArray(value)?value:[value];}has(key){return Object.hasOwn(this.values,key);}},
  fetch:async(url,options={})=>{
    if(!url.startsWith('/api/')){realNetwork++;throw Error('Unexpected network');}
    const method=options.method||'GET';requests.push({url,method});
    if(method==='POST'){
      if(['/api/login','/api/logout'].includes(url)){authWrites.push(url);if(url==='/api/login')sessionNo++;return reply({csrf:'synthetic-session-'+sessionNo});}
      writes.push({url,headers:{...options.headers},body:typeof options.body==='string'?JSON.parse(options.body):options.body});
    }
    const item=pending.get(method+' '+url)?.shift();if(item){item.seen++;return item.promise;}
    if(method==='POST')return reply(resultRow());
    return reply(defaultData(url));
  }};
vm.createContext(context);vm.runInContext(fs.readFileSync(root+'/web/app.js','utf8'),context);vm.runInContext(fs.readFileSync(root+'/web/workflows.js','utf8')+'\nglobalThis.publicUI=WorkflowUI;',context);
const flush=async()=>{for(let i=0;i<55;i++)await Promise.resolve();};
function eventTarget(button){return {closest:selector=>selector==='button'||selector==='button[data-wf]'&&button.dataset.wf?button:null};}
function click(action,value='',type='wf'){const button=new Region();button.dataset=type==='wf'?{wf:action,value}:type==='page'?{page:action}:{};if(type==='id')button.id=action;buttons.push(button);return Promise.all((handlers.click||[]).map(fn=>fn({target:eventTarget(button)})));}
async function changeDomain(d){const target=new Region('wf-domain');target.value=d;for(const fn of handlers.change||[])await fn({target});await flush();}
function submit(form,submitter){return Promise.all((handlers.submit||[]).map(fn=>fn({target:form,preventDefault(){},submitter})));}
const rendered=()=>body.innerHTML+[...children.values()].map(item=>item.innerHTML+' '+item.textContent).join('');
const snap=()=>({title:nodes.get('#dialog-title').textContent,html:rendered(),open:detail.open,notice:nodes.get('#notice').textContent,content:nodes.get('#content').innerHTML,hidden:nodes.get('#workspace').hidden});
const templateOperation=operation.startsWith('template-');
const savedId=operation==='create'?'created':'old';
const recordPath='/api/workflows/'+domain+(templateOperation?'/templates/':'/cases/')+savedId;
function writePath(){
  const base='/api/workflows/'+domain;
  if(['template-new','template-revision'].includes(operation))return base+'/templates';
  if(operation==='template-edit')return base+'/templates/old/edit';
  if(templateOperation)return base+'/templates/old/action';
  if(operation==='create')return base+'/cases';
  if(operation==='feedback-create')return base+'/feedback';
  if(operation==='feedback-action')return base+'/feedback/feedback-old/action';
  if(operation==='incident-create')return base+'/cases/old/incidents';
  if(operation==='incident-action')return base+'/cases/old/incidents/incident-old/action';
  if(operation==='upload')return base+'/cases/old/attachments/original';
  return base+'/cases/old/'+operation;
}
function resultRow(){if(templateOperation)return templateRow('old');if(operation.startsWith('incident-'))return incident;if(operation.startsWith('feedback-'))return feedbackRow();return caseRow(savedId,domain,12);}
const successMessages={create:'办理记录已建立，请按步骤核对。',materials:'材料已保存，请核对新的待办步骤。',action:'办理记录已保存。',deadline:'办理期限已保存。',binding:'已关联当前记录，请按最新材料重新核对。',
  'incident-create':'异常已保存；系统不会自动执行重试。','incident-action':'异常已标记解决，结果依据已保留。','feedback-create':'反馈已保存。改版需另行核对并启用新模板。','feedback-action':'已说明不采纳，反馈记录保留。',upload:'原件已保存，请下载核对并继续办理。',
  'template-edit':'草稿已保存，尚未启用。','template-new':'草稿已保存，尚未启用。','template-revision':'草稿已保存，尚未启用。','template-publish':'模板已启用，可以新建办理。','template-review':'本次复核已登记，下次复核日期已更新。','template-retire':'模板已停用，在办事项仍可继续。'};
async function openForm(){
  if(templateOperation){await click('template','old');await flush();
    if(operation==='template-edit')await click('edit-template');
    else if(operation==='template-new')await click('custom');
    else if(operation==='template-revision')await click('revision');
    else await click('template-action',operation.slice('template-'.length));
  }else if(operation==='create'){await click('new-case');}
  else{await click('case','old');await flush();
    if(operation==='action')await click('step','check');
    else if(operation==='deadline')await click('deadline','check');
    else if(operation==='upload')await click('upload','original');
    else if(operation==='incident-create')await click('incident-new');
    else if(operation==='incident-action')await click('incident-action','incident-old');
    else if(operation==='feedback-create')await click('feedback-new');
    else if(operation==='feedback-action'){const sourceButton=new Region();sourceButton.dataset={wf:'feedback-manage',value:'feedback-old'};sourceButton.closest=selector=>selector==='#wf-feedback'?query('#wf-feedback'):null;await Promise.all((handlers.click||[]).map(fn=>fn({target:eventTarget(sourceButton)})));await click('feedback-dismiss');}
    else await click(operation);
  }
  await flush();
  const formId=operation==='create'?'wf-create':operation.startsWith('template-')?(['template-new','template-revision','template-edit'].includes(operation)?'wf-template-edit':'wf-template-action'):operation==='feedback-action'?'wf-feedback-action':'wf-'+operation;
  const form=query('#'+formId);assert(form&&form.isConnected,'Public action must open the actual form '+formId+' '+rendered());
  form.values={title:'合成新事项',confirmed:'on',synthetic:'on','m-note':'合成修改说明',note:'本人已核对合成办理',reason:'合成更正原因',evidence:'合成凭据已核对',due:'2026-10-21',subject_id:'synthetic-subject',kind:'failure',action:'resolve',category:'wording',resolution_template_id:'fresh',
    code:'PROBE-old',name:'合成模板名称',purpose:'合成核对用途',responsible:'合成负责人',review_cycle_days:'180','ml-0':'说明','mk-0':'text','mr-0':'on','ml-1':'原件','mk-1':'file','st-0':'人工核对步骤','si-0':'核对原件后记录依据','sd-0':'7','sm-0':'note','sa-0':'record','swo-0':'always',file:{name:'synthetic-original.txt',size:24}};
  return form;
}
async function applyTransition(){
  if(transition==='other-id'){await click(templateOperation?'template':'case','fresh');await flush();}
  else if(transition==='domain-roundtrip'){await changeDomain(domain==='people'?'admin':'people');await changeDomain(domain);}
  else if(transition==='close'){await click('close-dialog','','id');}
  else if(transition==='leave-return'){await click('overview','','page');await flush();await click('workflows','','page');await flush();}
  else if(transition==='foreign-dialog'){await click('change-password','','id');}
  else if(transition==='logout-login'){await click('logout','','id');await flush();const form=new Region('login-form');form.values={username:'synthetic-user',password:'synthetic-only'};form.password={value:'synthetic-only'};await submit(form,null);await flush();await click('workflows','','page');await flush();}
  else if(!['normal','current-error','duplicate'].includes(transition))throw Error('Unknown transition');
}
function finish(item,data=defaultData(item.url)){
  assert.equal(item.seen,1,'Must control a real public request');
  if(outcome==='error')item.reject(Error(rawFailure));else if(outcome==='unauthorized')item.resolve(reply({detail:rawFailure},401));else item.resolve(reply(data));
}
(async()=>{
  await flush();await click('workflows','','page');await flush();await changeDomain(domain);
  const form=await openForm(),button=new Region();buttons.push(button);
  const primary=queue(writePath(),'POST'),later=stage==='detail'?queue(recordPath):stage==='list'?queue('/api/workflows/'+domain+'/cases'):null;
  const saving=submit(form,button);await flush();assert.equal(primary.seen,1);assert.equal(writes.length,1);
  const written=writes[0];assert.equal(written.url,writePath());assert.equal(written.headers['X-CSRF-Token'],'synthetic-session-1');
  if(operation==='upload'){assert.equal(written.headers['X-Record-Version'],'11');assert.equal(written.headers['X-File-Name'],'synthetic-original.txt');assert.equal(written.body,form.values.file);}
  else if(!['create','template-new','template-revision','feedback-create'].includes(operation)){assert.equal(written.body.version,templateOperation?7:operation==='incident-action'?5:operation==='feedback-action'?2:11);assert.equal(written.body.confirmed,operation==='template-edit'?undefined:true);}
  const key=operation==='upload'?written.headers['X-Command-Key']:written.body.key;assert(key&&key.startsWith('synthetic-submit-'));
  if(later){primary.resolve(reply(resultRow()));await flush();assert.equal(later.seen,1,'Current success must continue the actual saved-record/list read');}
  if(transition==='duplicate'){await submit(form,null);await flush();assert.equal(writes.length,1,'A pending form must not send a second command, including Enter without submitter');}
  else await applyTransition();
  const before=snap(),requestCount=requests.length;
  finish(later||primary,later?defaultData(later.url):resultRow());await flush();await saving;
  if(transition==='normal'||transition==='duplicate'){
    assert(detail.open);assert.equal(nodes.get('#workspace').hidden,false);assert.equal(nodes.get('#notice').textContent,successMessages[operation]);
    assert(nodes.get('#dialog-title').textContent.includes('old')||operation==='create'&&nodes.get('#dialog-title').textContent.includes('created'));
  }else if(transition==='current-error'){
    assert(!JSON.stringify(snap()).includes(rawFailure),'Raw supplier/internal error must not enter the interface');
    if(stage==='list'){
      assert(!detail.open&&!form.isConnected);assert(/未读取|重新读取/.test(nodes.get('#content').innerHTML));
      assert(/已保存|刷新|核对/.test(nodes.get('#notice').textContent));
      await click('reload');await flush();assert.equal(writes.length,1,'An acknowledged write with a failed list read must not be reposted');
    }else if(stage==='detail'){
      assert(detail.open);
      assert(!form.isConnected);assert(/未读取|重新读取/.test(rendered()));
      await click(templateOperation?'template':'case',savedId);await flush();assert.equal(writes.length,1,'An acknowledged write is recovered by reading, never reposting');
    }else{
      assert(detail.open&&form.isConnected);assert(/核对|重试|连接|重新/.test(nodes.get('#notice').textContent));
      const retry=submit(form,null);await flush();await retry;assert.equal(writes.length,2,'Only an explicit retry starts a new attempt');
      const retryKey=operation==='upload'?writes[1].headers['X-Command-Key']:writes[1].body.key;assert.equal(retryKey,key,'Unconfirmed result retry must retain the original command identity');
    }
  }else{
    assert.deepEqual(snap(),before,'Older write/read must not reopen, navigate, clear or report into a new view');
    assert.equal(requests.length,requestCount,'No stale post-write continuation requests');
  }
  assert.equal(realNetwork,0);assert(!JSON.stringify(snap()).includes(rawFailure));
  for(const control of buttons)if(control.isConnected)assert.equal(control.disabled,false);
  assert([...pending.values()].every(items=>items.length===0));
  console.log(JSON.stringify({actual_app_and_workflow:true,operation,stage,transition,outcome,domain,commands:writes.length,real_network_calls:0,browser_or_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


OPERATIONS = ['create', 'materials', 'action', 'deadline', 'binding', 'incident-create',
              'incident-action', 'feedback-create', 'feedback-action', 'upload',
              'template-edit', 'template-new', 'template-revision',
              'template-publish', 'template-review', 'template-retire']
CASES = []
for operation in OPERATIONS:
    for domain in ('finance', 'legal', 'people', 'admin'):
        CASES.extend([(operation, 'primary', 'normal', 'success', domain),
                      (operation, 'primary', 'current-error', 'error', domain),
                      (operation, 'primary', 'duplicate', 'success', domain),
                      (operation, 'primary', 'logout-login', 'unauthorized', domain)])
        for transition in ('other-id', 'domain-roundtrip', 'close', 'leave-return', 'foreign-dialog', 'logout-login'):
            for outcome in ('success', 'error'):
                CASES.append((operation, 'primary', transition, outcome, domain))
for operation in ('action', 'create', 'template-publish', 'feedback-create'):
    for domain in ('finance', 'legal', 'people', 'admin'):
        for stage in ('list', 'detail'):
            CASES.extend([(operation, stage, 'normal', 'success', domain),
                          (operation, stage, 'current-error', 'error', domain)])
            for transition in ('other-id', 'domain-roundtrip', 'close', 'foreign-dialog'):
                for outcome in ('success', 'error'):
                    CASES.append((operation, stage, transition, outcome, domain))


@pytest.mark.parametrize('operation,stage,transition,outcome,domain', CASES)
def test_public_write_and_saved_read_stay_with_the_original_operation(operation, stage, transition, outcome, domain):
    node=shutil.which('node')
    assert node, 'Existing Node required; no install or skipping'
    root=Path(__file__).resolve().parents[1]
    result=subprocess.run([node,'-e',RUNNER,str(root),operation,stage,transition,outcome,domain],
                          capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0, result.stdout+'\n'+result.stderr
    observed=json.loads(result.stdout)
    assert observed=={'actual_app_and_workflow':True,'operation':operation,'stage':stage,
                     'transition':transition,'outcome':outcome,'domain':domain,
                     'commands':2 if transition=='current-error' and stage=='primary' else 1,
                     'real_network_calls':0,'browser_or_visual_acceptance':False}
