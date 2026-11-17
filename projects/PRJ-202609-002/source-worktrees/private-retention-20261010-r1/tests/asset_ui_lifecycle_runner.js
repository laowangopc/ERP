'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const crypto=require('node:crypto');
const [assetFile,appFile,scenario]=process.argv.slice(2);
const assetSource=fs.readFileSync(assetFile,'utf8'),appSource=fs.readFileSync(appFile,'utf8');
const digest=value=>crypto.createHash('sha256').update(value).digest('hex');
const origins={asset:{path:assetFile,sha256:digest(assetSource)},app:{path:appFile,sha256:digest(appSource)}};
function span(start,end){const a=appSource.indexOf(start),b=appSource.indexOf(end,a);assert(a>=0&&b>a,'Unique actual app consumer span required');assert.equal(appSource.indexOf(start,a+1),-1);return appSource.slice(a,b);}
const apiSource=span('async function api(','\nfunction showLogin(');
const dialogSource=span('function openDialog(','\n$(\'#detail\').addEventListener(\'keydown\'');
const closeSource=appSource.split(/\r?\n/).find(line=>line.startsWith("$('#detail').addEventListener('close',"));
assert(closeSource,'Actual close lifecycle registration required');
const escSource=appSource.split(/\r?\n/).find(line=>line.startsWith('const esc = '));
origins.app.actual_spans=[{name:'api',sha256:digest(apiSource)},{name:'openDialog',sha256:digest(dialogSource)},
  {name:'close-registration',sha256:digest(closeSource)},{name:'esc',sha256:digest(escSource)}];
const state={page:'admin',csrf:'synthetic-owner-1',navigationGeneration:0,dialogGeneration:0,dialogOwner:'',
  records:{people:[],admin:[]}};
const handlers={},requests=[],notices=[],renders=[];
let loginCalls=0,refreshCalls=0;
class Element{
  constructor(id){this.id=id;this.open=false;this.hidden=false;this.isConnected=true;this.disabled=false;this.dataset={};this.listeners={};this.textContent='';this._html='';}
  addEventListener(name,fn){(this.listeners[name]||=[]).push(fn);}
  showModal(){this.open=true;}
  close(){this.open=false;for(const fn of this.listeners.close||[])fn({target:this});}
  focus(){}
  querySelectorAll(){return [];}
  querySelector(){return null;}
  insertAdjacentHTML(_,html){this._html+=html;}
  set innerHTML(html){this._html=html;}
  get innerHTML(){return this._html;}
}
const elements=Object.fromEntries(['detail','dialog-title','dialog-body','dialog-error','close-dialog','workspace','notice','actions','intro'].map(id=>[id,new Element(id)]));
elements.intro.querySelector=()=>new Element('intro-child');
function select(selector){if(selector==='#intake-form')return null;if(selector==='#dialog-body .actions')return elements.actions;
  if(selector==='#dialog-body form[id^="asset-"]')return elements.currentForm||null;
  if(selector==='#dialog-body .wf-case-intro')return elements.intro;return elements[selector.replace(/^#/,'')]||null;}
const oldBodySetter=Object.getOwnPropertyDescriptor(Element.prototype,'innerHTML').set;
Object.defineProperty(elements['dialog-body'],'innerHTML',{get(){return this._html;},set(html){
  if(elements.currentForm)elements.currentForm.isConnected=false;
  const match=html.match(/<form id="([^"]+)"(?: data-action="([^"]+)")?/);
  elements.currentForm=match?new Element(match[1]):null;
  if(elements.currentForm)elements.currentForm.dataset={action:match[2]||''};
  oldBodySetter.call(this,html);renders.push({title:elements['dialog-title'].textContent,html});}});
const context=vm.createContext({state,$:select,Node:{TEXT_NODE:3},document:{addEventListener(name,fn){(handlers[name]||=[]).push(fn);}},
  console,Date,JSON,Error,URL,encodeURIComponent,setTimeout,clearTimeout,
  crypto:{randomUUID:()=>crypto.randomUUID()},
  statuses:{available:'可使用',repair:'维修中',loaned:'领用中',disposed:'已处置'},
  summary:rows=>rows.map(([k,v])=>String(k)+':'+String(v)).join('|'),confirmCheck:'<input name="confirmed" type="checkbox">',
  notice(message,error=false){notices.push({message,error});},
  showLogin(){loginCalls++;state.navigationGeneration++;state.csrf='';elements.workspace.hidden=true;if(elements.detail.open)elements.detail.close();},
  async refresh(){refreshCalls++;},
  fetch(path,options){let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});requests.push({path,options,resolve,reject});return promise;},
  FormData:class{constructor(form){this.items=form.values;}get(key){return this.items.find(([k])=>k===key)?.[1]??null;}
    getAll(key){return this.items.filter(([k])=>k===key).map(([,v])=>v);}has(key){return this.items.some(([k])=>k===key);}
    [Symbol.iterator](){return this.items[Symbol.iterator]();}}});
vm.runInContext(escSource+'\n'+apiSource+'\n'+dialogSource+'\n'+closeSource,context,{filename:appFile});
vm.runInContext(assetSource,context,{filename:assetFile});
const AssetUI=vm.runInContext('AssetUI',context); // The real entire module, never a stub.
const openDialog=vm.runInContext('openDialog',context);
const tick=async()=>{for(let n=0;n<10;n++)await Promise.resolve();};
function asset(id){return {id,kind:'asset',version:id==='A'?4:9,data:{title:'Asset '+id,code:'CODE-'+id,status:'available',
  location:'Location '+id,condition:'working',employee_id:null,asset_history:[],originals:['proof-'+id]}};}
function value(id){return {asset:asset(id),originals:[{id:'proof-'+id,filename:'Proof '+id+'.txt',reason:'Synthetic proof'}]};}
function batch(){return {id:'I',kind:'asset_inventory',version:12,data:{title:'Inventory I',status:'open',due:'2026-10-20',items:{}}};}
function response(request,payload,status=200){request.resolve({ok:status>=200&&status<300,status,json:async()=>payload});}
function click(action,id=''){
  const button=new Element('button');button.dataset={assetAction:action,id};
  const event={target:{closest:selector=>selector==='[data-asset-action]'?button:null}};
  return {button,promise:Promise.all((handlers.click||[]).map(fn=>fn(event)))};
}
function submit(id,values,action='',selectedForm=null){
  const form=selectedForm||elements.currentForm;assert(form&&form.id===id,'Submit must use the actual rendered form');
  if(action)assert.equal(form.dataset.action,action);form.values=values;const button=new Element('submit');
  const event={target:form,submitter:button,preventDefault(){}};
  return {form,button,promise:Promise.all((handlers.submit||[]).map(fn=>fn(event)))};
}
function title(){return elements['dialog-title'].textContent;}
function invalidate(kind){
  if(kind==='page'){state.navigationGeneration++;state.page='legal';}
  if(kind==='same-page'){state.navigationGeneration++;}
  if(kind==='close'){elements.detail.close();}
  if(kind==='other-dialog'){openDialog('Different task','<p>Keep this task</p>','different-owner');}
  if(kind==='csrf'){state.csrf='synthetic-owner-2';}
  if(kind==='login-hidden'){elements.workspace.hidden=true;}
}
async function readStable(id){const p=AssetUI.open(id);const request=requests.at(-1);response(request,value(id));await p;assert.equal(title(),'Asset '+id+' · 资产办理');}
async function readInventory(){const p=click('inventory','I');response(requests.at(-1),batch());await p.promise;assert.equal(title(),'Inventory I · 盘点');}
async function completeWrite(p,expectedRead,payload){await tick();const request=requests.at(-1);assert.equal(request.path,expectedRead);response(request,payload);await p.promise;}
async function run(){
  openDialog('Existing view','<p>Original view</p>','existing-owner');
  const initialRenders=renders.length;
  if(scenario==='stable-read'){
    await readStable('A');assert.match(elements['dialog-body'].innerHTML,/Proof A\.txt/);
    assert.match(elements['dialog-body'].innerHTML,/\/api\/admin\/assets\/A\/originals\/proof-A/);
    assert.equal(notices.length,0);
  }else if(scenario==='current-error'){
    const p=click('open','A');response(requests.at(-1),{detail:'内部供应商秘密 PROBE-RAW'},500);await p.promise;
    assert.equal(renders.length,initialRenders);assert.equal(notices.length,1);
    assert.doesNotMatch(notices[0].message,/PROBE-RAW|供应商秘密/,'Raw response must not appear in user error');
    assert.match(notices[0].message,/重试|刷新/);
  }else if(scenario==='switch-success'||scenario==='switch-error'||scenario==='switch-json'){
    const a=click('open','A'),ra=requests.at(-1);
    let releaseJson;
    if(scenario==='switch-json'){ra.resolve({ok:true,status:200,json:()=>new Promise(resolve=>{releaseJson=resolve;})});await tick();}
    const b=click('open','B'),rb=requests.at(-1);
    response(rb,value('B'));await b.promise;assert.equal(title(),'Asset B · 资产办理');
    if(scenario==='switch-json')releaseJson(value('A'));
    else response(ra,scenario==='switch-error'?{detail:'迟到的内部秘密 PROBE-LATE'}:value('A'),scenario==='switch-error'?500:200);
    await a.promise;
    assert.equal(title(),'Asset B · 资产办理','Late A must not replace selected B');
    assert.equal(notices.length,0,'Late A error must not enter B');
    const f=click('repair_start');await f.promise;
    assert.match(elements['dialog-body'].innerHTML,/proof-B/,'Actual AssetUI shared originals must still belong to B');
    assert.doesNotMatch(elements['dialog-body'].innerHTML,/proof-A/);
  }else if(scenario.startsWith('late:')){
    const parts=scenario.split(':'),kind=parts[1],outcome=parts[2];
    const p=click('open','A'),request=requests.at(-1);invalidate(kind);
    const renderCount=renders.length,visible=title(),wasOpen=elements.detail.open;
    response(request,outcome==='ok'?value('A'):{detail:'迟到内部秘密 PROBE-LATE'},outcome==='ok'?200:outcome==='auth'?401:500);
    await p.promise;
    assert.equal(renders.length,renderCount,'Stale GET must not replace or reopen a view');
    assert.equal(title(),visible);assert.equal(elements.detail.open,wasOpen);
    assert.equal(notices.length,0,'Stale error must not enter unrelated visible task');
    assert.equal(loginCalls,0,'Stale read must not sign out the new visible owner');
  }else if(scenario==='action-payload'){
    await readStable('B');await click('repair_start').promise;
    const p=submit('asset-action',[['vendor','Fictional vendor'],['due','2026-10-20'],['approval_reference','TEST-APPROVAL'],
      ['occurred_on','2026-10-14'],['note','Checked synthetic repair'],['evidence_ids','proof-B'],['confirmed','on']], 'repair_start');
    const write=requests.at(-1),body=JSON.parse(write.options.body);
    assert.equal(write.path,'/api/admin/assets/B/action');assert.equal(body.version,9);assert.equal(body.action,'repair_start');
    assert.equal(body.vendor,'Fictional vendor');assert.equal(body.confirmed,true);assert.deepEqual(body.evidence_ids,['proof-B']);
    assert.match(body.key,/^[0-9a-f-]{36}$/);assert.equal(body.approval_reference,'TEST-APPROVAL');
    response(write,asset('B'));await tick();const get=requests.at(-1);assert.equal(get.path,'/api/admin/assets/B');
    response(get,value('B'));await p.promise;assert.equal(title(),'Asset B · 资产办理');
  }else if(scenario==='action-switch-late'){
    await readStable('A');await click('repair_start').promise;
    const p=submit('asset-action',[['vendor','Vendor A'],['due','2026-10-20'],['approval_reference','TEST-A'],
      ['occurred_on','2026-10-14'],['note','Checked A'],['evidence_ids','proof-A'],['confirmed','on']], 'repair_start');
    const write=requests.at(-1);await readStable('B');const count=renders.length,requestCount=requests.length;
    response(write,asset('A'));await tick();
    // A's write was sent. Its completion may not claim success or reload B as A's result.
    assert.equal(requests.at(-1).path,'/api/admin/assets/B','Late write must not issue an unrelated read');
    assert.equal(requests.length,requestCount,'Late A write must not start another view read');
    await p.promise;assert.equal(renders.length,count);assert.equal(title(),'Asset B · 资产办理');assert.equal(notices.length,0);
  }else if(scenario.startsWith('native-read:')){
    const [,action,mode]=scenario.split(':'),p=click(action,action==='inventory'?'I':'B'),request=requests.at(-1);
    if(mode!=='stable')invalidate(mode==='page-success'?'page':mode==='other-error'?'other-dialog':'csrf');
    const count=renders.length,visible=title();
    const payload=action==='inventories'?[batch()]:action==='inventory'?batch():value('B');
    response(request,mode==='other-error'||mode==='csrf-auth'?{detail:'内部秘密 PROBE-NATIVE'}:payload,
      mode==='other-error'?500:mode==='csrf-auth'?401:200);
    await p.promise;
    if(mode==='stable'){
      assert.equal(renders.length,count+1);assert.equal(notices.length,0);
      if(action==='inventories')assert.equal(title(),'资产盘点批次');
      if(action==='inventory')assert.equal(title(),'Inventory I · 盘点');
      if(action==='count'){assert.equal(title(),'Asset B · 实物核对');assert.match(elements['dialog-body'].innerHTML,/proof-B/);}
    }else{assert.equal(renders.length,count);assert.equal(title(),visible);assert.equal(notices.length,0);assert.equal(loginCalls,0);}
  }else if(scenario.startsWith('reminder:')){
    const mode=scenario.split(':')[1],target=mode==='inventory'?'I':'B';
    const p=AssetUI.openFromReminder(target);await tick();const list=requests.at(-1);assert.equal(list.path,'/api/admin/assets/inventories');
    if(mode.startsWith('late-')){
      invalidate('page');const count=renders.length;response(list,mode==='late-auth'?{detail:'秘密 PROBE-REMINDER'}:[],mode==='late-auth'?401:200);
      await p;assert.equal(renders.length,count);assert.equal(notices.length,0);assert.equal(loginCalls,0);assert.equal(requests.length,1);
    }else{
      response(list,mode==='inventory'?[batch()]:[]);await tick();const get=requests.at(-1);
      assert.equal(get.path,'/api/admin/assets/'+(mode==='inventory'?'inventories/I':'B'));
      response(get,mode==='inventory'?batch():value('B'));await p;
      assert.equal(title(),mode==='inventory'?'Inventory I · 盘点':'Asset B · 资产办理');assert.equal(notices.length,0);
    }
  }else if(scenario==='direct-close'){
    const p=AssetUI.open('A'),request=requests.at(-1);elements.detail.close();const count=renders.length;
    response(request,value('A'));await p;assert.equal(renders.length,count);assert.equal(elements.detail.open,false);assert.equal(notices.length,0);
  }else if(scenario==='transfer-payload'||scenario==='resolve-lost-payload'){
    await readStable('B');const action=scenario==='transfer-payload'?'transfer':'resolve';await click(action).promise;
    const values=[['location','Checked location'],['employee_id','EMPLOYEE-X'],['occurred_on','2026-10-14'],
      ['note','Checked synthetic custody'],['evidence_ids','proof-B'],['confirmed','on']];
    if(action==='resolve')values.push(['outcome','lost'],['approval_reference','TEST-LOSS']);
    const p=submit('asset-action',values,action),write=requests.at(-1),body=JSON.parse(write.options.body);
    assert.equal(write.path,'/api/admin/assets/B/action');assert.equal(body.version,9);assert.equal(body.action,action);
    assert.equal(body.confirmed,true);assert.deepEqual(body.evidence_ids,['proof-B']);
    if(action==='transfer'){assert.equal(body.employee_id,'EMPLOYEE-X');assert.equal(body.location,'Checked location');}
    else{assert.equal(body.outcome,'lost');assert.equal('employee_id' in body,false);assert.equal('location' in body,false);assert.equal(body.approval_reference,'TEST-LOSS');}
    response(write,asset('B'));await completeWrite(p,'/api/admin/assets/B',value('B'));assert.equal(notices.length,1);
  }else if(scenario==='upload-payload'||scenario==='upload-late-other'){
    await readStable('B');await click('upload').promise;
    const file={name:'Fictional proof.txt',size:18},p=submit('asset-upload',[['original',file],['reason','Checked synthetic original']]);
    const write=requests.at(-1);assert.equal(write.path,'/api/admin/assets/B/originals');assert.equal(write.options.body,file);
    assert.equal(write.options.headers['X-Record-Version'],'9');assert.equal(write.options.headers['X-CSRF-Token'],'synthetic-owner-1');
    assert.equal(write.options.headers['X-File-Name'],encodeURIComponent(file.name));
    assert.equal(write.options.headers['X-Change-Reason'],encodeURIComponent('Checked synthetic original'));
    assert.match(write.options.headers['X-Command-Key'],/^[0-9a-f-]{36}$/);
    if(scenario==='upload-late-other'){
      openDialog('Different task','<p>Keep this task</p>','different-owner');const count=renders.length,requestCount=requests.length;
      response(write,{detail:'内部秘密 PROBE-UPLOAD'},500);await p.promise;
      assert.equal(renders.length,count);assert.equal(requests.length,requestCount);assert.equal(notices.length,0);assert.equal(title(),'Different task');
    }else{response(write,{id:'proof-new'});await completeWrite(p,'/api/admin/assets/B',value('B'));assert.equal(notices.length,1);}
  }else if(scenario==='inventory-new-payload'){
    state.records.admin=[asset('B')];await click('inventory-new').promise;
    const p=submit('asset-inventory-new',[['title','New fictional count'],['due','2026-10-20'],['asset_ids','B'],['confirmed','on']]);
    const write=requests.at(-1),body=JSON.parse(write.options.body);
    assert.equal(write.path,'/api/admin/assets/inventories');assert.equal(body.title,'New fictional count');
    assert.deepEqual(body.asset_ids,['B']);assert.equal(body.due,'2026-10-20');assert.equal(body.confirmed,true);assert.match(body.key,/^[0-9a-f-]{36}$/);
    response(write,batch());await completeWrite(p,'/api/admin/assets/inventories/I',batch());assert.equal(title(),'Inventory I · 盘点');assert.equal(notices.length,1);
  }else if(scenario==='inventory-count-payload'){
    await readInventory();const view=click('count','B');response(requests.at(-1),value('B'));await view.promise;
    const p=submit('asset-count',[['observed','missing'],['location','Must clear'],['employee_id','EMPLOYEE-X'],['occurred_on','2026-10-14'],
      ['note','Checked missing item'],['evidence_ids','proof-B'],['confirmed','on']]);
    const write=requests.at(-1),body=JSON.parse(write.options.body);
    assert.equal(write.path,'/api/admin/assets/inventories/I/count');assert.equal(body.version,12);assert.equal(body.asset_version,9);
    assert.equal(body.asset_id,'B');assert.equal(body.location,'');assert.equal(body.employee_id,null);assert.equal(body.confirmed,true);assert.deepEqual(body.evidence_ids,['proof-B']);
    response(write,batch());await completeWrite(p,'/api/admin/assets/inventories/I',batch());assert.equal(notices.length,1);
  }else if(scenario==='inventory-finish-payload'){
    await readInventory();await click('inventory-close').promise;
    const p=submit('asset-inventory-finish',[['note','Checked whole fictional inventory'],['confirmed','on']],'close');
    const write=requests.at(-1),body=JSON.parse(write.options.body);
    assert.equal(write.path,'/api/admin/assets/inventories/I/close');assert.equal(body.version,12);assert.equal(body.note,'Checked whole fictional inventory');assert.equal(body.confirmed,true);
    response(write,batch());await completeWrite(p,'/api/admin/assets/inventories/I',batch());assert.equal(notices.length,1);
  }else if(scenario.startsWith('presubmit:')){
    const mode=scenario.split(':')[1],basis=value('A'),read=AssetUI.open('A');response(requests.at(-1),basis);await read;
    await click('repair_start').promise;let form=elements.currentForm;
    const values=[['vendor','Vendor A'],['due','2026-10-20'],['approval_reference','TEST-A'],
      ['occurred_on','2026-10-14'],['note','Checked A'],['evidence_ids','proof-A'],['confirmed','on']];
    if(mode==='detached'){await readStable('B');assert.equal(form.isConnected,false);}
    if(mode==='closed'){elements.detail.close();assert.equal(form.isConnected,true);}
    if(mode==='foreign'){openDialog('Different owner','<form id="asset-action" data-action="repair_start"></form>','different-owner');form=elements.currentForm;assert.equal(form.isConnected,true);}
    if(['detached','closed','foreign'].includes(mode)){
      const count=requests.length,p=submit('asset-action',values,'repair_start',form);
      assert.equal(requests.length,count,'An obsolete/closed/foreign form must not issue any POST');await p.promise;
    }else if(mode==='immutable'){
      basis.asset.version=88;const p=submit('asset-action',values,'repair_start',form),write=requests.at(-1);
      assert.equal(write.path,'/api/admin/assets/A/action');assert.equal(JSON.parse(write.options.body).version,4,'Submitted version must be the form-approved snapshot');
      response(write,asset('A'));await completeWrite(p,'/api/admin/assets/A',value('A'));
    }else if(mode==='double'){
      const p=submit('asset-action',values,'repair_start',form),write=requests.at(-1),count=requests.length;
      const repeated=submit('asset-action',values,'repair_start',form);assert.equal(requests.length,count,'Pending form must not issue a second POST');await repeated.promise;
      response(write,asset('A'));await completeWrite(p,'/api/admin/assets/A',value('A'));
    }else if(mode==='retry'){
      const p=submit('asset-action',values,'repair_start',form),first=requests.at(-1);first.reject(new Error('Synthetic unknown network result'));await p.promise;
      const count=requests.length,retry=submit('asset-action',values,'repair_start',form),second=requests.at(-1);
      assert.equal(requests.length,count+1,'Current form must remain explicitly retryable after unknown result');
      assert.equal(first.options.body,second.options.body,'An unchanged explicit retry must preserve original request key and basis');
      response(second,asset('A'));await completeWrite(retry,'/api/admin/assets/A',value('A'));
    }else throw new Error('Unknown pre-submit mode');
  }else throw new Error('Unknown scenario '+scenario);
}
run().then(()=>{console.log(JSON.stringify({scenario,result:'PASS',origins,requests:requests.map(({path,options})=>({path,method:options.method})),
  renders:renders.map(({title})=>title),notices,login_calls:loginCalls,refresh_calls:refreshCalls,
  actual_entire_asset_ui:true,actual_app_api_and_openDialog:true,not_a_browser:true,real_network_calls:0}));}).catch(error=>{
  console.log(JSON.stringify({scenario,result:'FAIL',error:error.message,origins,renders:renders.map(({title})=>title),notices,
    actual_entire_asset_ui:true,actual_app_api_and_openDialog:true,not_a_browser:true,real_network_calls:0}));console.error(error.stack);process.exitCode=1;});
