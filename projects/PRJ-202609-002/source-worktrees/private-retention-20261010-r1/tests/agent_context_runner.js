'use strict';
// Real production modules in a small DOM. No browser or real provider claim.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');
const web=process.argv[2],scenario=process.argv[3],elements=new Map(),listeners=[];
const roles=['finance','legal','people','admin'];
const names={finance:'财务',legal:'法务',people:'人力',admin:'行政'};
const rows=d=>[1,2].map(n=>({id:`${d}-case-${n}`,title:`${names[d]}合成事项${n}`,status:'active'}));
let panel=null,created=0,heldRole='',releaseRole=null,delayLegacy=false,releaseLegacy=null;
let heldTemplates='',releaseTemplates=null,failLegacyConversation=false,legacyLoads=0;
const requests=[];
class Element{
 constructor(id=''){this.id=id;this.value='';this.checked=false;this.disabled=false;this.hidden=false;this.open=false;
  this.textContent='';this.className='';this.dataset={};this.children=[];this.parentNode=null;this.isConnected=true;this.attrs={};
  this.classList={add:(...values)=>{this.className+=' '+values.join(' ');},contains:value=>this.className.split(/\s+/).includes(value)};}
 set innerHTML(value){this.html=value;
  if(this.id==='harness-panel'){
   const match=value.match(/<select id="harness-domain">([\s\S]*?)<\/select>/);
   if(match)element('harness-domain').value=match[1].match(/value="([^"]+)" selected/)?.[1]||'finance';
  }
  if(this.id==='harness-case'||this.id==='agent-case-id'||this.id==='harness-history')this.value='';
 }
 get innerHTML(){return this.html||'';}
 append(...nodes){for(const node of nodes){if(node.parentNode){node.parentNode.children=node.parentNode.children.filter(v=>v!==node);}node.parentNode=this;this.children.push(node);if(node.id)elements.set(node.id,node);if(node.id==='harness-panel')panel=node;}}
 prepend(...nodes){this.append(...nodes);this.children=[...nodes,...this.children.filter(n=>!nodes.includes(n))];}
 before(...nodes){assert.ok(this.parentNode,'DOM insertion parent required');const parent=this.parentNode,index=parent.children.indexOf(this);for(const node of nodes){node.parentNode=parent;if(node.id)elements.set(node.id,node);}parent.children.splice(index,0,...nodes);}
 setAttribute(name,value){this.attrs[name]=String(value);}
 getAttribute(name){return this.attrs[name]??null;}
 focus(){this.focused=true;}
 closest(selector){if(selector==='label')return element(this.id+'-label');if(selector==='form')return form;
  if(selector.includes('data-agent')&&this.dataset.agent)return this;
  if(selector.includes('data-harness')&&this.dataset.harness)return this;
  return null;}
 querySelector(selector){if(selector==='.panel-heading')return element('legacy-heading');if(selector==='.agent-cards')return element('role-cards');
  if(selector==='h2')return element('legacy-heading-title');if(selector==='[name="focus"]')return element('legacy-focus');
  if(selector==='[data-cloud-consent]')return element(this.id+'-cloud-consent');if(selector==='button.primary')return element(this.id+'-primary');
  return selector.startsWith('#')?element(selector.slice(1)):element(this.id+'-'+selector);}
 querySelectorAll(selector){return selector.includes('data-agent')?cards:[];}
}
function element(id){if(!elements.has(id))elements.set(id,new Element(id));return elements.get(id);}
const content=element('content'),legacy=element('legacy-panel'),form=element('agent-form');
form.domain=element('agent-domain');form.case_id=element('agent-case-id');form.question=element('legacy-question');
form.querySelector=selector=>selector==='[name="focus"]'?element('legacy-focus'):selector==='[data-cloud-consent]'?element('legacy-cloud'):element('form-'+selector);
const cards=roles.map(d=>{const e=element('card-'+d);e.dataset.agent=d;return e;});
content.append(legacy,element('knowledge-panel'),element('workflow-panel'));
legacy.append(element('legacy-heading'),element('role-cards'),form,element('agent-result'));
const document={
 querySelector(selector){if(selector==='#harness-panel')return panel;if(selector==='.agent-panel')return legacy;
  if(selector.startsWith('#harness-panel #'))return element(selector.slice('#harness-panel #'.length));
  if(selector==='#agent-form [name="focus"]')return element('legacy-focus');
  if(selector.startsWith('#'))return element(selector.slice(1));throw new Error('Unexpected document selector '+selector);},
 querySelectorAll:selector=>selector.includes('data-agent')?cards:[],createElement:()=>new Element(),
 addEventListener:(type,callback,capture=false)=>listeners.push({type,callback,capture:capture===true})
};
const initial=scenario.startsWith('initial_')&&roles.includes(scenario.slice(8))?scenario.slice(8):'admin';
const state={page:'agents',csrf:'synthetic-csrf',navigationGeneration:1};
const agentFlow={domain:initial,templates:[],subjects:[],proposals:[],matchRequest:0};
const agentGuide={domain:initial,cases:[],selected:'',conversation:null};
form.domain.value=initial;element('agent-workflow-domain').value=initial;
const context={window:{},document,state,agentFlow,agentGuide,realData:false,crypto:{randomUUID},
 esc:v=>String(v??''),labels:names,notice:(message)=>{element('notice').textContent=message;},
 showLogin(){throw new Error('Unexpected login');},renderAgentAttention(){},updateAgentWorkflowSubject(){},renderAgentWorkflowProposals(){},
 async loadAgentConversation(){legacyLoads++;if(failLegacyConversation){failLegacyConversation=false;throw new Error('Synthetic legacy history unavailable');}element('agent-conversation-id').innerHTML='<option value="rule-history">旧规则对话</option>';},
 async fetch(url,options={}){
  requests.push({url,method:options.method||'GET',body:options.body?JSON.parse(options.body):null});
  let value,d=url.match(/\/api\/(?:agents|workflows)\/([^/]+)/)?.[1];
  if(url==='/api/agents/harness/status')value={configured:scenario!=='unconfigured',requires_cloud_consent:true,allowed_cloud_domains:roles};
  else if(url.endsWith('/workflow-cases')){
   if(d===heldRole){await new Promise(resolve=>{releaseRole=resolve;});}
   value=rows(d);
  }else if(url.endsWith('/templates')&&d===heldTemplates){
   await new Promise(resolve=>{releaseTemplates=resolve;});
   value=[{id:'late-template',data:{status:'active',revision:1,definition:{name:'迟到模板',steps:[]}}}];
  }else if(url.includes('/attention?'))value={items:[]};
  else if(url.endsWith('/templates')||url.endsWith('/subjects')||url.endsWith('/lifecycle-subjects')||url==='/api/agent-runs/proposals')value=[];
  else if(url.endsWith('/status'))value={configured:false,message:'可直接选择办理模板。'};
  else if(url.includes('harness-step-proposals'))value=scenario==='review_with_proposal'?[{
   id:'synthetic-proposal',domain:d,version:1,status:'pending_approval',payload:{case_id:'admin-case-1'},
   case_title:'行政合成事项1',step_title:'合成步骤',instructions:'请本人核对合成材料。',model_reason:'仅合成建议。',
   can_approve:true,can_execute:false,can_cancel:true,needs_recheck:false}]:[];
  else if(url.includes('/harness-conversations?'))value=[{id:'ai-history',domain:d,active:false,version:1,turns:[{question:'旧模型问题',answer:'旧答复'}]}];
  else if(url.startsWith('/api/workflows/'))value={id:url.split('/').at(-1),version:1};
  else if(url.endsWith('/harness-conversations')&&options.method==='POST'){
   created++;value={id:'live-conversation',domain:d,case_id:JSON.parse(options.body).case_id,version:1,active:true,turns:[]};
  }else if(url.endsWith('/harness-conversations/live-conversation/close'))value={closed:true};
  else if(url.endsWith('/harness-conversations/live-conversation'))value={id:'live-conversation',domain:d,version:2,active:false,turns:[]};
  else throw new Error('Unexpected fetch '+url);
  return {ok:true,status:200,async json(){return value;}};
 }
};
vm.createContext(context);
context.$=selector=>document.querySelector(selector);
const app=fs.readFileSync(path.join(web,'app.js'),'utf8');
function actual(start,end){const lo=app.indexOf(start),hi=app.indexOf(end,lo+start.length);assert.ok(lo>=0&&hi>lo,'Actual app helper not found');return app.slice(lo,hi);}
vm.runInContext(actual('async function api(','function showLogin('),context);
vm.runInContext(actual('async function loadAgentWorkflow(){','function updateAgentWorkflowSubject('),context);
vm.runInContext(actual('async function loadAgentCases(){','function renderAgentConversation('),context);
vm.runInContext(fs.readFileSync(path.join(web,'harness.js'),'utf8'),context);
const coordinator=path.join(web,'agent_context.js');if(fs.existsSync(coordinator))vm.runInContext(fs.readFileSync(coordinator,'utf8'),context);
const asynchronousErrors=[];
const launch=value=>{if(value?.then)value.catch(error=>asynchronousErrors.push(error));};
const deadline=setTimeout(()=>{process.stderr.write('Synthetic UI interaction did not finish');process.exitCode=1;},4000);
const settle=async()=>{for(let n=0;n<100;n++)await Promise.resolve();if(asynchronousErrors.length)throw asynchronousErrors[0];};
async function dispatch(type,target){
 const event={target,stopped:false,preventDefault(){},stopImmediatePropagation(){this.stopped=true;},stopPropagation(){}};
 for(const item of listeners.filter(v=>v.type===type).sort((a,b)=>Number(b.capture)-Number(a.capture))){if(event.stopped)break;launch(item.callback(event));}
 if(type==='click'&&!event.stopped&&target.dataset.agent){context.button=target;
  launch(vm.runInContext('(async()=>{'+actual('    if(button.dataset.agent){','    if(button.dataset.agentIntent)')+'})()',context));}
 if(type==='change'&&!event.stopped&&['agent-domain','agent-case-id','agent-workflow-domain'].includes(target.id)){
  context.event=event;const lo=app.indexOf("  if(event.target.id==='agent-domain'){");const hi=app.indexOf("  if(event.target.id==='agent-workflow-template')",lo);
  launch(vm.runInContext('(async()=>{'+app.slice(lo,hi)+'})()',context));
 }
 await settle();
}
async function choose(id,value){element(id).value=value;await dispatch('change',element(id));}
async function start(){element('harness-consent').checked=true;element('harness-cloud-consent').checked=true;await dispatch('change',element('harness-consent'));await dispatch('change',element('harness-cloud-consent'));await dispatch('submit',element('harness-start-form'));assert.equal(created,1);}
function same(d,caseId=''){
 assert.equal(element('harness-domain').value,d,'The main model conversation must follow the selected role');
 assert.equal(form.domain.value,d,'Record review must follow the selected role');
 assert.equal(element('agent-workflow-domain').value,d,'New workflow must follow the selected role');
 assert.equal(element('harness-case').value,caseId,'The model conversation case must stay bound');
 assert.equal(form.case_id.value,caseId,'Record review and model conversation must select the same case');
}
(async()=>{
 if(context.window.AgentContextUI)context.window.AgentContextUI.mount();else context.window.HarnessUI.render();await settle();
 if(scenario.startsWith('initial_'))same(initial);
 else if(scenario==='idle_sections_hidden'){
  assert.equal(element('harness-step-section').hidden,true,'Do not push the question below an empty approval panel');
  assert.equal(element('harness-history-choice').hidden,true,'No empty history picker before a case or conversation exists');
  assert.equal(element('harness-turns').hidden,true,'The empty transcript does not need a separate block');
 }else if(scenario==='review_with_proposal'){
  await choose('harness-case','admin-case-1');assert.equal(element('harness-step-section').hidden,false);
  assert.ok(element('harness-step-review').innerHTML.includes('请本人核对合成材料。'));
 }else if(scenario==='new_history_choice'){
  await choose('harness-case','admin-case-1');await start();
  assert.ok(element('harness-history').innerHTML.includes('live-conversation'));assert.equal(element('harness-history').value,'live-conversation');
  const close=element('harness-close');close.dataset.harness='close';await dispatch('click',close);
  assert.equal(context.window.HarnessUI.context().active,false);assert.equal(element('harness-history').value,'live-conversation');
  await choose('harness-history','');await choose('harness-history','live-conversation');
  assert.match(element('harness-start').textContent,/继续/);
  await choose('harness-case','admin-case-2');assert.ok(!element('harness-history').innerHTML.includes('live-conversation'));
 }
 else if(scenario==='unconfigured'){
  await choose('harness-case','admin-case-1');same('admin','admin-case-1');
  element('harness-consent').checked=true;element('harness-cloud-consent').checked=true;await dispatch('change',element('harness-consent'));
  assert.equal(element('harness-start').disabled,true);assert.equal(created,0);
 }else if(scenario==='unknown_role'||scenario==='unknown_case'){
  await choose('harness-case','admin-case-1');const before=requests.length;
  const accepted=await (scenario==='unknown_role'?context.window.HarnessUI.selectDomain('other'):context.window.HarnessUI.selectCase('other-case'));
  assert.equal(accepted,false);same('admin','admin-case-1');assert.equal(requests.length,before);
 }else if(scenario==='same_active'){
  await choose('harness-case','admin-case-1');await start();const before=requests.length;
  await dispatch('click',cards.find(c=>c.dataset.agent==='admin'));await choose('agent-case-id','admin-case-1');
  same('admin','admin-case-1');assert.equal(requests.length,before);assert.equal(context.window.HarnessUI.context().active,true);
 }else if(scenario==='permission_legacy'||scenario==='permission_workflow'){
  const workflowCloud=element('agent-workflow-suggest-form').querySelector('[data-cloud-consent]');
  element('legacy-cloud').checked=true;workflowCloud.checked=true;
  await choose(scenario==='permission_legacy'?'agent-domain':'agent-workflow-domain','legal');same('legal');
  assert.equal(element('legacy-cloud').checked,false);assert.equal(workflowCloud.checked,false);
 }else if(scenario==='loading_record_submit'||scenario==='logout_late'||scenario==='navigation_late'){
  heldTemplates='legal';await dispatch('click',cards.find(c=>c.dataset.agent==='legal'));assert.ok(releaseTemplates);
  const before=legacyLoads;
  if(scenario==='loading_record_submit'){
   assert.equal(form.inert,true);await dispatch('submit',form);assert.match(element('notice').textContent,/加载/);
  }else if(scenario==='logout_late')state.csrf='';else state.navigationGeneration++;
  heldTemplates='';releaseTemplates();await settle();
  if(scenario==='loading_record_submit'){assert.equal(form.inert,false);same('legal');}
  else{assert.ok(!element('agent-workflow-template').innerHTML.includes('迟到模板'));assert.equal(legacyLoads,before,'Old owner must not resume history reads');}
 }else if(scenario==='legacy_retry'){
  failLegacyConversation=true;await choose('harness-case','admin-case-1');const before=legacyLoads;
  assert.match(element('notice').textContent,/刷新/);
  const refresh=element('harness-refresh');refresh.dataset.harness='refresh';await dispatch('click',refresh);
  assert.ok(legacyLoads>before,'Refresh must retry the failed record/history binding');assert.equal(form.inert,false);same('admin','admin-case-1');
 }else if(scenario==='draft_role'){
  await choose('harness-case','admin-case-1');element('harness-question').value='行政事项专属草稿';await dispatch('input',element('harness-question'));
  await dispatch('click',cards.find(c=>c.dataset.agent==='legal'));await choose('harness-case','legal-case-1');assert.equal(element('harness-question').value,'');
  await dispatch('click',cards.find(c=>c.dataset.agent==='admin'));await choose('harness-case','admin-case-1');assert.equal(element('harness-question').value,'行政事项专属草稿');
 }
 else if(scenario==='role_cards'||scenario==='legacy_roles'||scenario==='workflow_roles'){
  for(const d of roles){
   if(scenario==='role_cards')await dispatch('click',cards.find(c=>c.dataset.agent===d));
   else await choose(scenario==='legacy_roles'?'agent-domain':'agent-workflow-domain',d);
   same(d);assert.equal(element('harness-consent').checked,false);assert.equal(element('harness-cloud-consent').checked,false);
  }
 }else if(scenario==='case_from_main'){await choose('harness-case','admin-case-1');same('admin','admin-case-1');}
 else if(scenario==='case_from_record'){await choose('agent-case-id','admin-case-1');same('admin','admin-case-1');}
 else if(scenario==='active_role'||scenario==='active_case'){
  await choose('harness-case','admin-case-1');await start();
  if(scenario==='active_role')await dispatch('click',cards.find(c=>c.dataset.agent==='legal'));
  else await choose('agent-case-id','admin-case-2');
  same('admin','admin-case-1');assert.equal(created,1);assert.match(element('harness-message').textContent,/结束/);
 }else if(scenario==='fresh_permission'){
  await choose('harness-case','admin-case-1');element('harness-consent').checked=true;element('harness-cloud-consent').checked=true;element('legacy-cloud').checked=true;
  await dispatch('click',cards.find(c=>c.dataset.agent==='legal'));same('legal');
  assert.equal(element('harness-consent').checked,false);assert.equal(element('harness-cloud-consent').checked,false);assert.equal(element('legacy-cloud').checked,false);
 }else if(scenario==='loading_role'||scenario==='late_role'){
  await choose('harness-case','admin-case-1');element('harness-consent').checked=true;element('harness-cloud-consent').checked=true;
  heldRole='legal';await dispatch('click',cards.find(c=>c.dataset.agent==='legal'));assert.ok(releaseRole);
  if(scenario==='loading_role'){
   assert.equal(element('harness-case').value,'');assert.equal(element('harness-case').disabled,true);
   assert.equal(element('harness-consent').checked,false);assert.equal(element('harness-cloud-consent').checked,false);
  }else{await dispatch('click',cards.find(c=>c.dataset.agent==='people'));same('people');}
  heldRole='';releaseRole();await settle();same(scenario==='late_role'?'people':'legal');
 }else if(scenario==='question_drafts'){
  await choose('harness-case','admin-case-1');element('harness-question').value='只属于第一个事项的问题';await dispatch('input',element('harness-question'));
  await choose('harness-case','admin-case-2');assert.equal(element('harness-question').value,'');
  await choose('harness-case','admin-case-1');assert.equal(element('harness-question').value,'只属于第一个事项的问题');
 }else if(scenario==='history_separate'){
  await choose('harness-case','admin-case-1');same('admin','admin-case-1');
  assert.ok(element('harness-history').innerHTML.includes('ai-history'));assert.ok(!element('harness-history').innerHTML.includes('rule-history'));
  assert.ok(element('agent-conversation-id').innerHTML.includes('rule-history'));assert.ok(!element('agent-conversation-id').innerHTML.includes('ai-history'));
  assert.ok(requests.every(r=>r.method==='GET'));
 }else if(scenario==='layout_and_wiring'){
  const details=element('agent-record-tools'),mount=element('agent-primary-conversation');
  assert.ok(legacy.parentNode===details,'Old record form must stay in the separate expandable history area');assert.equal(details.open,false);
  assert.ok(content.children.indexOf(element('agent-role-picker'))<content.children.indexOf(mount));
  assert.ok(panel.parentNode===mount,'Main conversation must be below the shared role picker');assert.ok(app.includes('AgentContextUI.mount()'));
  const index=fs.readFileSync(path.join(web,'index.html'),'utf8');assert.ok(index.includes('/static/agent_context.js'));
  assert.ok(index.indexOf('/static/harness.js')<index.indexOf('/static/agent_context.js'));
 }else throw new Error('Unknown scenario '+scenario);
 assert.ok(requests.every(r=>r.url.startsWith('/api/')));
 clearTimeout(deadline);process.stdout.write(JSON.stringify({scenario,passed:true,real_browser:false,real_provider_calls:0}));
})().catch(error=>{clearTimeout(deadline);process.stderr.write(String(error.stack));process.exitCode=1;});
