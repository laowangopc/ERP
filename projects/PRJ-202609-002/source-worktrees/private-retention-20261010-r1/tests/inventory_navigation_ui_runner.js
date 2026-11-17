'use strict';
// Real entire AssetUI, real API/dialog/close handlers, and real render navigation statement.
// Synthetic VM routing contract only, not a live browser or approval operation.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),crypto=require('node:crypto');
const [assetPath,appPath,scenario]=process.argv.slice(2);
const asset=fs.readFileSync(assetPath,'utf8'),app=fs.readFileSync(appPath,'utf8');
const digest=raw=>crypto.createHash('sha256').update(raw).digest('hex');
function span(start,end){const at=app.indexOf(start),to=app.indexOf(end,at);assert(at>=0&&to>at);assert.equal(app.indexOf(start,at+1),-1);return app.slice(at,to);}
const api=span('async function api(','\nfunction showLogin(');
const dialog=span('function openDialog(','\n$(\'#detail\').addEventListener(\'keydown\'');
const close=app.split(/\r?\n/).find(line=>line.startsWith("$('#detail').addEventListener('close',"));
const esc=app.split(/\r?\n/).find(line=>line.startsWith('const esc = '));
const navigation=app.split(/\r?\n/).find(line=>line.trim().startsWith('if(state.renderedPage!==state.page)'));
assert(close&&esc&&navigation);assert.equal(app.split(navigation).length,2);
const state={page:scenario==='already-admin'?'admin':'workflows',renderedPage:scenario==='already-admin'?'admin':'workflows',
  csrf:'SYNTHETIC',navigationGeneration:0,dialogGeneration:0,dialogOwner:'',records:{people:[],admin:[]}};
const requests=[],renders=[],notices=[],handlers={};let refreshRelease;
class Element{
  constructor(id){this.id=id;this.open=false;this.hidden=false;this.listeners={};this.textContent='';this.isConnected=true;this.dataset={};this._html='';}
  addEventListener(name,fn){(this.listeners[name]??=[]).push(fn);}
  showModal(){this.open=true;}
  close(){this.open=false;for(const callback of this.listeners.close||[])callback({target:this});}
  querySelector(){return null;}querySelectorAll(){return [];}focus(){}
  set innerHTML(html){this._html=html;if(this.id==='dialog-body')renders.push(html);}get innerHTML(){return this._html;}
}
const elements=Object.fromEntries(['detail','dialog-title','dialog-body','dialog-error','close-dialog','workspace'].map(id=>[id,new Element(id)]));
const context=vm.createContext({console,state,Node:{TEXT_NODE:3},Date,JSON,Error,URL,encodeURIComponent,setTimeout,clearTimeout,
  document:{addEventListener(name,fn){(handlers[name]??=[]).push(fn);}},$:(selector)=>elements[selector.replace(/^#/,'')]||null,
  statuses:{available:'可领用'},summary:rows=>rows.map(([key,value])=>key+':'+value).join('|'),confirmCheck:'',
  crypto:{randomUUID:()=>crypto.randomUUID()},notice:message=>notices.push(message),showLogin(){throw Error('No forced login expected');},
  async refresh(){vm.runInContext(navigation,context);if(scenario.startsWith('leave-'))await new Promise(resolve=>{refreshRelease=resolve;});},
  fetch(path,options){let resolve;const promise=new Promise(yes=>{resolve=yes;});requests.push({path,options,resolve});return promise;}});
vm.runInContext(esc+'\n'+api+'\n'+dialog+'\n'+close,context,{filename:appPath});
vm.runInContext(asset,context,{filename:assetPath});
const ui=vm.runInContext('AssetUI',context),openDialog=vm.runInContext('openDialog',context);
const tick=async()=>{for(let index=0;index<10;index++)await Promise.resolve();};
const response=(request,value)=>request.resolve({ok:true,status:200,json:async()=>value});
(async()=>{
  const waiting=ui.openFromReminder('batch/a?x=1');await tick();
  if(scenario.startsWith('leave-')){
    assert(refreshRelease);
    const kind=scenario.slice(6);
    if(kind==='page'){state.page='legal';vm.runInContext(navigation,context);}
    if(kind==='roundtrip'){state.page='legal';vm.runInContext(navigation,context);state.page='admin';vm.runInContext(navigation,context);}
    if(kind==='csrf')state.csrf='OTHER-SYNTHETIC';
    if(kind==='dialog')openDialog('Unrelated task','<p>Keep other task</p>','different');
    if(kind==='hidden')elements.workspace.hidden=true;
    refreshRelease();await waiting;
    assert.equal(requests.length,0);assert.equal(notices.length,0);
    assert.equal(renders.length,kind==='dialog'?1:0);
  }else{
    assert.equal(requests.length,1,'The planned admin navigation must not invalidate its own owner');
    assert.equal(requests[0].path,'/api/admin/assets/inventories');
    response(requests[0],[{id:'batch/a?x=1'}]);await tick();
    assert.equal(requests.length,2);assert.equal(requests[1].path,'/api/admin/assets/inventories/batch%2Fa%3Fx%3D1');
    if(scenario==='late-page'){state.page='legal';vm.runInContext(navigation,context);}
    response(requests[1],{id:'batch/a?x=1',version:2,kind:'asset_inventory',data:{
      title:'合成独立盘点',status:'closed',due:'2026-09-30',items:{},result:'合成结束依据'}});
    await waiting;
    if(scenario==='late-page'){assert.equal(renders.length,0);assert.equal(elements.detail.open,false);}
    else{
      assert.equal(elements['dialog-title'].textContent,'合成独立盘点 · 盘点');assert.equal(elements.detail.open,true);
      assert(elements['dialog-body'].innerHTML.includes('/api/admin/assets/inventories/batch%2Fa%3Fx%3D1/archive'));
      assert.equal(state.navigationGeneration,scenario==='already-admin'?0:1);
    }
    assert(requests.every(row=>(row.options.method||'GET')==='GET'),'Read navigation must never mutate native facts');
  }
  console.log(JSON.stringify({scenario,result:'PASS',not_a_browser:true,actual_entire_asset_module:true,
    actual_api_dialog_close_and_render_navigation:true,source_asset_sha256:digest(asset),source_app_sha256:digest(app),
    navigation_statement_sha256:digest(navigation),requests:requests.map(row=>row.path)}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
