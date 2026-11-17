'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const scenario=process.argv[2],appPath=process.argv[3],domain=process.argv[4];
const handlers={},requests=[],notices=[],nodes=new Map();let uuid=0,held=null,bodyHeld=null,logoutCount=0;
const clone=value=>JSON.parse(JSON.stringify(value));
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};
const element=()=>({isConnected:true,hidden:false,open:false,disabled:false,value:'',innerHTML:'',textContent:'',className:'',dataset:{},
 addEventListener(){},querySelectorAll:()=>[],querySelector:()=>null,insertAdjacentHTML(){},close(){this.open=false;},focus(){},closest:()=>null});
function makeForm(){
 const form=element();form.id='agent-form';form._values={domain,case_id:'case-A',question:'这条流程的下一步是什么？',focus:'next',synthetic:'on'};
 for(const name of ['domain','case_id','question','focus']){
  const control={name,id:name==='domain'?'agent-domain':name==='case_id'?'agent-case-id':'',
   get value(){return form._values[name];},set value(value){form._values[name]=value;},closest:()=>form,matches:()=>false};
  form[name]=control;
 }
 form.synthetic={checked:true};form.querySelector=selector=>selector==='[name="focus"]'?form.focus:null;
 return form;
}
let form=makeForm(),target=element(),choice=element();target.innerHTML='CURRENT-OWNER';choice.value='conv-A';
nodes.set('#agent-form',form);nodes.set('#agent-result',target);nodes.set('#agent-conversation-id',choice);
nodes.set('#agent-conversation-tools',element());nodes.set('#agent-domain',form.domain);nodes.set('#agent-case-id',form.case_id);
nodes.set('#detail',element());nodes.set('#notice',element());nodes.set('#login',element());nodes.set('#workspace',element());
function conversation(id='conv-A',caseId='case-A',version=2){return {id,domain,kind:'agent_conversation',version,
 data:{case_id:caseId,turns:[]},case:{id:caseId,title:'合成流程 '+caseId,status:'active',version:4},plan:[],missing_materials:[],data_boundary:'合成只读对话'};}
const response=(value,status=200)=>({ok:status>=200&&status<300,status,json:async()=>clone(value)});
class FormData{
 constructor(value){this.values={...value._values};}
 [Symbol.iterator](){return Object.entries(this.values)[Symbol.iterator]();}
}
const context={console,URL,Number,Date,FormData,encodeURIComponent,crypto:{randomUUID:()=> 'synthetic-key-'+(++uuid)},
 window:{location:{href:'http://127.0.0.1:64000/',hostname:'127.0.0.1'}},
 WorkflowUI:{recordDate:value=>String(value??'')},
 document:{querySelector:selector=>{if(!nodes.has(selector))nodes.set(selector,element());return nodes.get(selector);},
  querySelectorAll:()=>[],addEventListener:(name,fn)=>(handlers[name]??=[]).push(fn)},
 fetch:async(url,options)=>{
  const payload=options.body===undefined?undefined:JSON.parse(options.body);
  requests.push({url,method:options.method,payload,headers:{...options.headers}});
  const isStart=options.method==='POST'&&url.endsWith('/conversations');
  const isTurn=options.method==='POST'&&url.endsWith('/turns');
  const isList=options.method==='GET'&&url.includes('/conversations?');
  if(!held&&((isStart&&(scenario.startsWith('new-')||scenario==='duplicate-new'))||
    (isTurn&&(scenario.startsWith('turn-')||scenario==='duplicate-turn'))||
    (isList&&scenario.startsWith('read-')))){held=deferred();return held.promise;}
  if(isStart)return response(conversation('conv-new',scenario==='wrong-start-owner'?'case-B':payload.case_id,1));
  if(isTurn){
   const id=url.split('/').at(-2);
   return response(conversation(id,scenario==='wrong-turn-owner'?'case-B':'case-A',3));
  }
  if(isList){const caseId=new URL(url,'http://127.0.0.1').searchParams.get('case_id');return response([{id:caseId==='case-B'?'conv-B':'conv-A',case_id:caseId,last_at:'2026-10-14',turn_count:0}]);}
  if(options.method==='GET'&&url.includes('/conversations/')){const id=url.split('/').at(-1);return response(conversation(id,id==='conv-B'?'case-B':'case-A',3));}
  throw new Error('Unexpected synthetic request '+url);
 }};
vm.createContext(context);
const app=fs.readFileSync(appPath,'utf8');
const boot="initialize().catch(()=>{$('#login-error').textContent='无法连接工作台，请检查中心主机是否已启动。';});";
assert.equal(app.split(boot).length,2,'Only the automatic boot call is omitted; execute the complete app unchanged.');
vm.runInContext(app.replace(boot,'')+'\nglobalThis.fixtureState=state;globalThis.fixtureGuide=agentGuide;',context);
const state=context.fixtureState,guide=context.fixtureGuide;
state.page='agents';state.csrf='synthetic-session-A';state.navigationGeneration=2;
guide.domain=domain;guide.selected='case-A';guide.conversation=conversation();
const originalNotice=context.notice;
context.notice=(text,error=false)=>{notices.push({text,error});originalNotice(text,error);};
const originalShowLogin=context.showLogin;
context.showLogin=()=>{logoutCount++;originalShowLogin();};
const settle=async()=>{for(let i=0;i<15;i++)await Promise.resolve();};
async function submit(value=form){
 const button={disabled:false,isConnected:true};
 for(const fn of handlers.submit??[])await fn({target:value,submitter:button,preventDefault(){}});
 assert.equal(button.disabled,false,'The currently connected button is released.');
}
async function input(){for(const fn of handlers.input??[])await fn({target:form.question});}
function switchContext(kind){
 if(kind==='case'){form.case_id.value='case-B';guide.selected='case-B';guide.conversation=conversation('conv-B','case-B');choice.value='conv-B';}
 else if(kind==='domain'){form.domain.value=domain==='admin'?'people':'admin';guide.domain=form.domain.value;guide.conversation=null;}
 else if(kind==='page')state.page='people';
 else if(kind==='navigation-aba'){state.navigationGeneration+=2;}
 else if(kind==='session')state.csrf='synthetic-session-B';
 else if(kind==='form'){form.isConnected=false;const other=makeForm();nodes.set('#agent-form',other);}
 else if(kind==='target'){nodes.set('#agent-result',element());}
 else if(kind==='question')form.question.value='另一项问题';
 else if(kind==='focus')form.focus.value='history';
 else if(kind==='conversation'){guide.conversation=conversation('conv-other');choice.value='conv-other';}
 else if(kind==='choice')choice.value='';
 else throw new Error('Unknown switch '+kind);
}
function view(){return {target:nodes.get('#agent-result').innerHTML,conversation:clone(guide.conversation),choice:choice.value,notices:notices.length,logoutCount,csrf:state.csrf};}
(async()=>{
 if(scenario.startsWith('pre-')){
  const kind=scenario.slice(4);
  if(kind==='detached')form.isConnected=false;
  else if(kind==='session')state.csrf='';
  else if(kind==='case'){guide.selected='case-B';}
  else if(kind==='domain'){guide.domain=domain==='admin'?'people':'admin';}
  else if(kind==='conversation'){guide.conversation=conversation('conv-B','case-B');}
  else switchContext(kind);
  const before=view();await submit();
  assert.equal(requests.filter(row=>row.method==='POST').length,0,'A stale form must not post a question or create a conversation.');
  assert.equal(view().target,before.target);
 }else if(scenario.startsWith('read-')){
  const reading=context.loadAgentConversation('conv-A');await settle();assert(held);
  switchContext(scenario.slice(5));const before=view();
  held.resolve(response([{id:'conv-A',case_id:'case-A',last_at:'2026-10-14',turn_count:0}]));await reading;
  assert.deepEqual(view(),before,'An obsolete list cannot paint or select a current conversation.');
  assert.equal(requests.length,1,'An obsolete list cannot continue to fetch its old detail.');
 }else{
  const newConversation=scenario==='normal-new'||scenario.startsWith('new-')||scenario==='duplicate-new'||scenario==='wrong-start-owner';
  if(newConversation){guide.conversation=null;choice.value='';}
  const pending=submit();await settle();
  if(scenario.startsWith('normal-')){
   await pending;assert(guide.conversation&&guide.conversation.data.case_id==='case-A');
   assert.equal(requests.filter(row=>row.url.endsWith('/turns')).length,1);assert.equal(logoutCount,0);
   assert.notEqual(target.innerHTML,'CURRENT-OWNER');
  }else if(scenario.startsWith('duplicate-')){
   assert(held);const count=requests.filter(row=>row.method==='POST').length;
   const duplicate=submit();await settle();
   assert.equal(requests.filter(row=>row.method==='POST').length,count,'One pending form creates only one command.');
   held.resolve(response(conversation(newConversation?'conv-new':'conv-A','case-A',newConversation?1:3)));
   await Promise.all([pending,duplicate]);assert.equal(requests.filter(row=>row.url.endsWith('/turns')).length,1);
  }else if(scenario.startsWith('wrong-')){
   await pending;assert.equal(guide.conversation?.data.case_id??'case-A','case-A','Foreign response cannot become the current conversation.');
   assert.equal(target.innerHTML,'CURRENT-OWNER');assert(notices.some(row=>row.error),'An active malformed reply asks the owner to recheck.');
   if(scenario==='wrong-start-owner')assert.equal(requests.filter(row=>row.url.endsWith('/turns')).length,0);
  }else{
   assert(held);const kind=scenario.replace(/^(new|turn)-/,'');
   if(kind==='input-aba')await input();
   else if(['late-401','late-error','late-body'].includes(kind))switchContext('session');
   else switchContext(kind);
   const before=view();
   if(kind==='late-error')held.reject(new Error('late synthetic connection error'));
   else if(kind==='late-body'){
    bodyHeld=deferred();held.resolve({ok:true,status:200,json:()=>bodyHeld.promise});await settle();
    bodyHeld.resolve(conversation('conv-A','case-A',3));
   }else held.resolve(response(kind==='late-401'?{detail:'测试登录已失效'}:conversation(newConversation?'conv-new':'conv-A','case-A',newConversation?1:3),kind==='late-401'?401:200));
   await pending;assert.deepEqual(view(),before,'An obsolete response must not replace state, paint, notify or log out the newer owner.');
   if(newConversation)assert.equal(requests.filter(row=>row.url.endsWith('/turns')).length,0,'An obsolete creation must not continue with another POST.');
  }
 }
 console.log(JSON.stringify({state:'PASS',scenario,domain,actual_entire_app_and_api:true,synthetic_requests:requests.length,real_network_calls:0,browser_or_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
