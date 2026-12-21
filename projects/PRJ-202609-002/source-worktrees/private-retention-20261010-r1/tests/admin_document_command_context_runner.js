'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const scenario=process.argv[2],handlers={},writes=[],notices=[],forms=new Map();
let html='',dialogTitle='',uuid=0,postCount=0,refreshCount=0,readDeferred=null,writeDeferred=null,bodyDeferred=null,refreshDeferred=null;
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};
const clone=value=>JSON.parse(JSON.stringify(value));
const row=id=>({id,kind:'document_archive',version:id==='doc-A'?4:9,data:{series:'TEST-'+id,version_label:'一版',title:'测试档案 '+id,category:'administrative',status:'archived',retention_until:'2027-09-14',archive:{original_id:id+'-original',number:id+'-number',location:'测试柜'},borrow:scenario.startsWith('return')?{evidence:[id+'-borrow'],borrower:'测试本人',due:'2026-09-14'}:null,history:[]}});
const records={'doc-A':row('doc-A'),'doc-B':row('doc-B')};
const detail={open:true},state={page:'admin',csrf:'synthetic-csrf-A',dialogOwner:'',dialogGeneration:0,navigationGeneration:2,records:{admin:Object.values(records)}};
function makeForm(id,action){
  const controls=[{disabled:false},{disabled:false}];
  return {id,dataset:{action},isConnected:true,values:{note:'第一次核对说明',reason:'第一件原件说明',borrower:'测试本人',due:'2026-09-14',returned_on:'2026-09-14',number:'TEST-A-001',location:'测试柜',retention_until:'2027-09-14',original_id:'doc-A-original',evidence:['doc-A-proof'],series:'TEST-CREATE',title:'测试新建文件',category:'administrative',version_label:'一版',previous_id:'',synthetic:true,confirmed:true,original:{name:'第一件.txt',size:12,bytes:'first-bytes'}},querySelectorAll:()=>controls};
}
function openDialog(title,body,owner=''){
  for(const old of forms.values())old.isConnected=false;
  forms.clear();state.dialogGeneration++;state.dialogOwner=owner;detail.open=true;html=body;dialogTitle=title;
  const match=body.match(/<form id="([^"]+)"(?: data-action="([^"]+)")?/);
  if(match)forms.set(match[1],makeForm(match[1],match[2]));
}
class FormData {
  constructor(form){this.values={...form.values};}
  get(name){return this.values[name]??null;}
  getAll(name){const value=this.values[name];return Array.isArray(value)?value:value==null?[]:[value];}
  has(name){return Boolean(this.values[name]);}
}
const esc=value=>String(value??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
// React pages render through this fake bridge: a page's props become the dialog markup, and a
// form page registers its form the way openDialog does for markup forms.
const host={};
const bridge={has:page=>['documents','document-create','document-detail','document-command'].includes(page),unmount(){},
  mount:(page,target,props)=>{assert.equal(target,host);html=page+':'+JSON.stringify(props);
    if(page==='document-create')forms.set('doc-create',makeForm('doc-create',undefined));
    if(page==='document-command')forms.set('doc-command',makeForm('doc-command',props.action));}};
const context={window:{ErpReact:bridge},console,state,FormData,realData:false,testCheck:'',confirmCheck:'',esc,summary:()=>'',today:()=> '2026-09-14',crypto:{randomUUID:()=> 'synthetic-document-key-'+(++uuid)},command:value=>({key:'incidental-key-'+(++uuid),version:value.version}),
  $:selector=>selector==='#detail'?detail:selector==='#dialog-body'?host:forms.get(selector.slice(1))??null,
  document:{addEventListener:(name,handler)=>(handlers[name]??=[]).push(handler)},openDialog,notice:(text,error=false)=>notices.push({text,error}),
  showLogin:()=>{state.csrf='';detail.open=false;state.navigationGeneration++;},
  refresh:async()=>{refreshCount++;if(scenario==='refresh-failure-retry'&&refreshCount===1)throw new Error('refresh-network-error');if(scenario==='late-refresh'){refreshDeferred=deferred();await refreshDeferred.promise;}},
  fetch:async(url,options)=>{
    if(options.method==='GET'){
      const id=url.split('/').pop();assert(records[id],url);
      if(id==='doc-A'&&scenario.startsWith('read-')&&!readDeferred){readDeferred=deferred();return readDeferred.promise;}
      return response({record:clone(records[id]),originals:[{id:id+'-original',filename:'原件.txt',reason:'测试原件'},{id:id+'-proof',filename:'依据.txt',reason:'测试依据'}],check:{problems:[]}});
    }
    postCount++;
    writes.push({url,headers:{...options.headers},body:typeof options.body==='string'?JSON.parse(options.body):options.body});
    if(scenario==='submit-duplicate'||scenario==='late-write-response'||scenario==='late-write-error'){
      writeDeferred=deferred();return writeDeferred.promise;
    }
    if(scenario==='late-upload-body'){bodyDeferred=deferred();return {ok:true,status:200,json:()=>bodyDeferred.promise};}
    if(scenario==='known-rejection-edit'&&postCount===1)return response({detail:'测试资料未核对'},422);
    if(scenario==='hidden-technical-error')throw new Error('SECRET_INTERNAL_STACK provider_token=never-display');
    if(scenario.endsWith('frozen-retry')&&postCount===1)throw new Error('synthetic-response-lost');
    const id=url==='/api/admin/documents'?'doc-new':url.split('/')[4];
    const saved=clone(records[id]??{...row('doc-new'),id:'doc-new'});saved.version++;
    if(scenario==='wrong-response-owner')saved.id='doc-B';
    if(id==='doc-new')records[id]=saved;
    return response(saved);
  },
};
function response(value,status=200){return {ok:status>=200&&status<300,status,json:async()=>clone(value)};}
vm.createContext(context);
const app=fs.readFileSync(path.join(__dirname,'../web/app.js'),'utf8');
const start=app.indexOf('async function api('),end=app.indexOf('\nfunction showLogin',start);
assert(start>=0&&end>start,'Execute the unchanged shared API implementation');
vm.runInContext(app.slice(start,end),context);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../web/documents.js'),'utf8')+'\nglobalThis.ui=DocumentUI;',context);
async function click(action){
  const target={isConnected:true,disabled:false,dataset:{docAction:action},hasAttribute:()=>false};
  for(const handler of handlers.click??[])await handler({target:{closest:()=>target}});
}
async function submit(form){
  const button={disabled:false,isConnected:true};
  for(const handler of handlers.submit??[])await handler({target:form,submitter:button,preventDefault(){}});
  assert.equal(button.disabled,false);
}
async function edit(form){
  form.values.note='第二次不同的说明';form.values.reason='第二件原件说明';form.values.borrower='另一位测试借阅人';
  form.values.original={name:'第二件.txt',size:13,bytes:'second-bytes'};
  for(const handler of handlers.input??[])await handler({target:{closest:()=>form}});
  for(const handler of handlers.change??[])await handler({target:{closest:()=>form}});
}
const settle=async()=>{for(let i=0;i<8;i++)await Promise.resolve();};
(async()=>{
  if(scenario.startsWith('read-')){
    const reading=context.ui.open('doc-A');await settle();assert(readDeferred);
    if(scenario==='read-list')context.ui.list();
    else if(scenario==='read-create')context.ui.create();
    else if(scenario==='read-foreign-dialog')openDialog('另一职能事项','测试其他事项','other-domain');
    else if(scenario==='read-navigation'){state.page='people';state.navigationGeneration++;}
    else if(scenario==='read-close'){detail.open=false;state.dialogGeneration++;}
    else if(scenario==='read-error-after-other')await context.ui.open('doc-B');
    const before={html,title:dialogTitle,notices:notices.length};
    if(scenario==='read-error-after-other')readDeferred.reject(new Error('late synthetic read error'));
    else readDeferred.resolve(response({record:clone(records['doc-A']),originals:[],check:{problems:[]}}));
    await reading;
    assert.equal(html,before.html,'Obsolete reads cannot replace the current dialog');
    assert.equal(dialogTitle,before.title);assert.equal(notices.length,before.notices,'Obsolete read errors stay silent');
  }else{
    await context.ui.open('doc-A');
    const action=scenario.startsWith('return-')?'return':scenario.startsWith('archive-')?'archive':scenario.startsWith('retention-')?'retention':scenario.includes('upload')?'upload':'borrow';
    if(scenario==='create-frozen-retry')context.ui.create();else await click(action);
    const form=forms.get(scenario==='create-frozen-retry'?'doc-create':'doc-command');assert(form);
    if(scenario==='old-form-other'||scenario==='old-form-same'){
      await context.ui.open(scenario==='old-form-same'?'doc-A':'doc-B');await submit(form);assert.equal(writes.length,0,'Detached forms must not submit against a new record or reopened version');
    }else if(scenario.endsWith('frozen-retry')){
      await submit(form);assert.equal(writes.length,1);await edit(form);await submit(form);assert.equal(writes.length,2);
      assert.equal(writes[0].url,writes[1].url);assert.deepEqual(writes[0].headers,writes[1].headers,'Unknown result preserves key, CSRF, version and original filename');
      assert.deepEqual(writes[0].body,writes[1].body,'Unknown result retries exact content, not edited fields');
    }else if(scenario==='submit-duplicate'){
      const first=submit(form);await settle();await submit(form);assert.equal(writes.length,1,'Repeated submit during a pending request cannot create another command');
      writeDeferred.resolve(response({...records['doc-A'],version:5}));await first;
    }else if(['late-write-response','late-write-error','late-upload-body'].includes(scenario)){
      const first=submit(form);await settle();await context.ui.open('doc-B');const before={html,title:dialogTitle,notices:notices.length,refreshes:refreshCount};
      if(scenario==='late-write-error')writeDeferred.reject(new Error('late synthetic write error'));
      else if(scenario==='late-upload-body')bodyDeferred.resolve({...records['doc-A'],version:5});
      else writeDeferred.resolve(response({...records['doc-A'],version:5}));
      await first;assert.equal(dialogTitle,before.title);assert.equal(html,before.html);assert.equal(notices.length,before.notices);assert.equal(refreshCount,before.refreshes,'A late command cannot refresh or reopen another record');
      assert(writes[0].url.includes('/doc-A/'));assert.equal(writes[0].headers['X-CSRF-Token'],'synthetic-csrf-A');
    }else if(scenario==='late-refresh'){
      const first=submit(form);await settle();assert(refreshDeferred);await context.ui.open('doc-B');const before={html,title:dialogTitle,notices:notices.length};refreshDeferred.resolve();await first;
      assert.equal(dialogTitle,before.title);assert.equal(html,before.html);assert.equal(notices.length,before.notices);
    }else if(scenario==='refresh-failure-retry'){
      await submit(form);await submit(form);assert.equal(writes.length,1,'An observed successful save is not reposted because refresh failed');assert.equal(refreshCount,2);
    }else if(scenario==='wrong-response-owner'){
      await submit(form);assert(!notices.some(item=>!item.error),'Foreign response is not treated as confirmed success');assert.notEqual(dialogTitle,'测试档案 doc-B');
    }else if(scenario==='known-rejection-edit'){
      await submit(form);await edit(form);await submit(form);assert.equal(writes.length,2);assert.notEqual(writes[0].body.key,writes[1].body.key);assert.equal(writes[1].body.note,'第二次不同的说明');
    }else if(scenario==='hidden-technical-error'){
      await submit(form);assert(notices.some(item=>item.error));assert(!notices.some(item=>/SECRET_INTERNAL|provider_token/.test(item.text)),'Technical failure details are not user notices');
    }else throw new Error('Unknown scenario '+scenario);
  }
  console.log(JSON.stringify({actual_UI_and_API:true,scenario,real_network_calls:0,observed_mock_writes:writes.length,browser_or_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
