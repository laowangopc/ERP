'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const scenario=process.argv[2],handlers={},writes=[],notices=[];
let html='',pending=null,serial=0;
const titleNode={textContent:''},errorNode={textContent:''};
const id='11111111-1111-4111-8111-111111111111',proof='22222222-2222-4222-8222-222222222222';
const person={id:'33333333-3333-4333-8333-333333333333',data:{name:'测试员工',status:'active'}};
const row={id,version:4,data:{employee_id:person.id,code:'TEST-LB-1',label:'<img src=x onerror=evil()>',
  starts_on:'2026-09-01',ends_on:'2026-09-14',status:scenario==='approve'?'draft':'approved',
  originals:[proof],credits:[{id:'credit-one',kind:'opening',days:'5.00'}],allocations:{},exclusions:{},
  history:[{action:'draft',actor:'admin',note:'<script>bad</script>',on:'2026-09-01'}]}};
const sources=[{request_id:'44444444-4444-4444-8444-444444444444',source_version:6,disposition:'unclassified',problems:[],
  source:{id:'44444444-4444-4444-8444-444444444444',version:6,data:{code:'TEST-T1',status:'approved',starts_on:'2026-09-02',ends_on:'2026-09-03',quantity:'1.25'}}},
  {request_id:'55555555-5555-4555-8555-555555555555',source_version:9,disposition:'unclassified',problems:[],
  source:{id:'55555555-5555-4555-8555-555555555555',version:9,data:{code:'TEST-T2',status:'recorded',starts_on:'2026-09-04',ends_on:'2026-09-05',actual_quantity:'0.75'}}}];
const stale=scenario==='stale';
const check={record:row,originals:[{id:proof,filename:'<script>proof</script>.txt',mime:'text/plain'}],
  sources,issues:stale?['请假来源已变化，请重新核对原归属。']:[],credit_problems:[],fingerprint:'a'.repeat(64),
  balance:{approved_days:'5.00',used_days:'0.75',reserved_days:'1.25',remaining_days:stale?null:'4.25',
    ledger_remaining_days:'4.25',available_days:stale?null:'3.00',verified:!stale},reconciliation_current:!stale};
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return{promise,resolve};};
const escape=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fields={starts_on:{value:''},ends_on:{value:''},days:{value:''}};
const detail={dataset:{},open:false,showModal(){this.open=true;},addEventListener:(name,fn)=>{handlers[name]=fn;}};
const body={get innerHTML(){return html;},set innerHTML(value){html=value;},querySelectorAll:()=>[],querySelector:()=>null};
const context={console,Promise,Array,Object,String,Number,Math,JSON,Error,encodeURIComponent,
  crypto:{randomUUID:()=> 'synthetic-key-'+(++serial)},realData:false,testCheck:'<input name="synthetic" type="checkbox">',today:()=> '2026-09-14',
  esc:escape,notice:(message,error)=>notices.push({message,error}),state:{csrf:'dummy-csrf',page:'people'},refresh:async()=>{},
  TimeRequestUI:{open:async()=>{}},
  FormData:class{constructor(form){this.values=form.values;}get(name){return this.values[name]??null;}getAll(name){const v=this.values[name];return v==null?[]:Array.isArray(v)?v:[v];}has(name){return !!this.values[name];}},
  document:{querySelector:selector=>selector==='#detail'?detail:selector==='#dialog-body'?body:selector==='#dialog-title'?titleNode:selector==='#dialog-error'?errorNode:selector==='#close-dialog'?{focus(){}}:selector==='#leave-balance-action'?{elements:fields}:null,
    addEventListener:(name,fn)=>{handlers[name]=fn;}},
  api:async(url,data)=>{
    if(data!==undefined){writes.push({url,data});if(scenario==='retry-change')throw new Error('Internal-SQL-diagnostic-must-not-render');row.version++;return row;}
    if(url==='/api/people/records')return[person];
    if(url.endsWith('/inspection'))return pending?pending.promise:check;
    if(url==='/api/people/leave-balances')return[row];
    throw new Error('Unexpected read: '+url);
  },
};
context.$=selector=>context.document.querySelector(selector);
vm.createContext(context);
// Use the real host title sink, not an invented title-in-body convention.
const host=fs.readFileSync(path.join(__dirname,'../web/app.js'),'utf8');
const hostStart=host.indexOf('function openDialog('),hostEnd=host.indexOf("\n$('#detail').addEventListener('keydown',",hostStart);
assert(hostStart>=0&&hostEnd>hostStart,'The actual dialog host must be exercised.');
vm.runInContext(host.slice(hostStart,hostEnd),context);
const checksStart=host.indexOf('function checkList('),checksEnd=host.indexOf('\nconst monitoringStatus',checksStart);
assert(checksStart>=0&&checksEnd>checksStart,'The actual workbench checks route must be exercised.');
vm.runInContext(host.slice(checksStart,checksEnd),context);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../web/leave_balances.js'),'utf8')+'\nglobalThis.ui=LeaveBalanceUI;',context);
const click=async(action,selected='')=>{const button={dataset:{leaveBalance:action,id:selected},disabled:false,isConnected:true};await handlers.click({target:{closest:()=>button}});assert.equal(button.disabled,false);};
const form=action=>({id:'leave-balance-action',dataset:{action},values:{reference:'测试本人核对',note:'仅合成资料核对',confirmed:'on',evidence_ids:[proof],
  request_id:sources[0].request_id,days:'1.25',starts_on:'2026-09-02',ends_on:'2026-09-03'}});
const submit=async(selected)=>{const button={disabled:false,isConnected:true};await handlers.submit({target:selected,submitter:button,preventDefault(){}});assert.equal(button.disabled,false);};
(async()=>{
  if(scenario==='checks-entry'){
    context.state.checks={people:[{source:'leave_balance',kind:'review',id,message:'请核对额度 <script>bad</script>'}]};
    const rendered=context.checkList('people');
    assert(rendered.includes('data-leave-balance="open"'));
    assert(rendered.includes('data-id="'+id+'"'));
    assert(!rendered.includes('data-detail="people:'+id+'"'));
    assert(rendered.includes('&lt;script&gt;bad&lt;/script&gt;'));
    await click('open',id);assert.equal(titleNode.textContent,row.data.label+' · 请假额度');
    context.state.checks.people=[{source:'recruitment',kind:'recruitment',id,message:'招聘待办'}];
    assert(context.checkList('people').includes('data-recruitment="open"'));
    context.state.checks.people=[{source:'employee',kind:'review',id:person.id,message:'人员待办'}];
    assert(context.checkList('people').includes('data-detail="people:'+person.id+'"'));
  }
  else if(scenario==='close-race'){pending=deferred();const opening=context.ui.open(id);context.ui.leave();pending.resolve(check);await opening;assert.equal(html,'');}
  else if(scenario==='list-escape'){await context.ui.list();assert.equal(titleNode.textContent,'请假额度');assert(html.includes('&lt;img'));assert(!html.includes('<img'));}
  else{
    await context.ui.open(id);
    if(scenario==='available'){assert(html.includes('3.00'));assert(html.includes('占用'));assert(html.includes('已用'));assert(!html.includes('fingerprint'));}
    else if(scenario==='stale'){assert(html.includes('待核对'));assert(!html.includes('可用 4.25'));assert(!html.includes('确认当前余额'));}
    else if(scenario==='escape'){assert.equal(titleNode.textContent,row.data.label+' · 请假额度');assert(!html.includes('<img'));assert(!html.includes('<script>'));assert(html.includes('&lt;script&gt;proof&lt;/script&gt;.txt'));assert(html.includes('&lt;script&gt;bad&lt;/script&gt;'));}
    else if(scenario==='approve'){await click('approve');await submit(form('approve'));assert.equal(writes[0].data.confirmed,true);assert.deepEqual(Array.from(writes[0].data.evidence_ids),[proof]);assert.equal(writes[0].data.version,4);}
    else if(scenario==='allocation'){await click('allocations');await submit(form('allocations'));assert.equal(writes[0].data.request_version,6);assert.equal(writes[0].data.days,'1.25');assert.equal(writes[0].data.request_id,sources[0].request_id);}
    else if(scenario==='selection'){await click('allocations');await handlers.change({target:{id:'leave-balance-source',value:sources[1].request_id,closest:()=>null}});assert.equal(fields.days.value,'0.75');assert.equal(fields.starts_on.value,'2026-09-04');}
    else if(scenario==='credit-review'){await click('credit-review','credit-one');const selected=form('credit-review');selected.dataset.creditId='credit-one';await submit(selected);assert(writes[0].url.endsWith('/credits/credit-one/evidence-review'));}
    else if(scenario==='retry-change'){await click('adjust');const selected=form('adjust');selected.values.days='1.00';await submit(selected);await handlers.input({target:{closest:()=>selected}});selected.values.days='2.00';await submit(selected);assert.notEqual(writes[0].data.key,writes[1].data.key);assert(notices.every(item=>!item.message.includes('SQL')));}
    else throw new Error('Unknown scenario');
  }
  console.log(JSON.stringify({scenario,actual_module:true,browser_dom_or_visual_acceptance:false}));
})().catch(error=>{console.error(error);process.exitCode=1;});
