'use strict';
// Actual module with a small bounded DOM substitute. Not browser/visual acceptance.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const scenario=process.argv[2],handlers={},writes=[],downloads=[];
let html='',title='',unlocked=scenario!=='locked'&&scenario!=='password',pendingStatus=null,pendingFetch=null,timer=null,blobCalls=0;
const employee={id:'11111111-1111-4111-8111-111111111111',version:4,data:{name:'虚构员工'}};
const original={id:'22222222-2222-4222-8222-222222222222',filename:'<img src=x onerror=evil()>.txt',category:'identity',reason:'<script>bad</script>',status:'retained',version:1,retention_state:'active',retention:{purpose:'测试核对材料',basis:'verified_other',basis_reference:'测试合成依据',retain_until:'2029-09-14',consent_confirmed:false}};
const detail={open:false,dataset:{},addEventListener:(name,fn)=>{handlers[name]=fn;}};
const body={get innerHTML(){return html;},set innerHTML(value){html=value;}};
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return{promise,resolve};};
const context={console,Promise,Math,Number,String,encodeURIComponent,Error,Blob,
  state:{csrf:'dummy-csrf',page:'people',navigationGeneration:0,dialogOwner:''},performance:{now:()=>1000},crypto:{randomUUID:()=> '33333333-3333-4333-8333-333333333333'},
  esc:escape,notice:()=>{},showLogin:()=>{},
  document:{hidden:false,querySelector:selector=>selector==='#detail'?detail:selector==='#dialog-body'?body:null,
    addEventListener:(name,fn)=>{handlers[name]=fn;},createElement:()=>({click(){downloads.push(this.download);}})},
  URL:{createObjectURL:()=> 'blob:fictional',revokeObjectURL:()=>{}},
  setTimeout:(fn,ms)=>{timer={fn,ms};return 1;},clearTimeout:()=>{timer=null;},
  openDialog:(label,body,owner)=>{assert.equal(owner,'private-people');context.state.dialogOwner=owner;detail.open=true;title=label;html=body;},
  api:async(url,data)=>{
    if(data!==undefined)writes.push({url,data});
    if(url.endsWith('/status'))return pendingStatus?pendingStatus.promise:{unlocked,count:1,expires_in:300};
    if(url.endsWith('/unlock')){assert.equal(form.elements.password.value,'');unlocked=true;return{unlocked:true,expires_in:300};}
    if(url.endsWith('/lock')){unlocked=false;return{unlocked:false};}
    if(url.endsWith('/audit'))return[{action:'unlock',actor:'admin',at:'2026-10-08T12:00:00+08:00'}];
    return{originals:[original]};
  },
  fetch:async()=>pendingFetch?pendingFetch.promise:{ok:true,blob:async()=>{blobCalls++;return new Blob(['fictional']);}},
};
let form;
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../web/private_people.js'),'utf8')+'\nglobalThis.ui=PrivatePeopleUI;',context);
const click=async(action,id='')=>{const button={dataset:{privatePeople:action,id},disabled:false,isConnected:true};await handlers.click({target:{closest:()=>button}});assert.equal(button.disabled,false);};
(async()=>{
  if(scenario==='close-race'){
    pendingStatus=deferred();const opening=context.ui.open(employee);await context.ui.leave();pendingStatus.resolve({unlocked:true,count:1,expires_in:300});await opening;
    assert.equal(html,'');assert.equal(timer,null);
  }else{
    await context.ui.open(employee);
    if(scenario==='locked'){assert(html.includes('资料已锁定'));assert(!html.includes('onerror'));assert(!html.includes('上传私密原件'));assert.equal(writes.length,0);}
    else if(scenario==='password'){
      form={id:'private-people-unlock',elements:{password:{value:'Fictional-Password-Only'},confirmed:{checked:true}}};
      const button={disabled:false,isConnected:true};await handlers.submit({target:form,submitter:button,preventDefault(){}});
      assert.equal(form.elements.password.value,'');assert(writes.some(w=>w.url.endsWith('/unlock')));assert(html.includes('上传私密原件'));assert(!html.includes('Fictional-Password-Only'));
    }else if(scenario==='escape'){assert(!html.includes('<img'));assert(!html.includes('<script>'));assert(html.includes('&lt;img'));assert(html.includes('旧版本'));assert(!html.includes('sha256'));assert.equal(title,'虚构员工 · 私密资料');}
    else if(scenario==='lock'){await click('lock');assert(html.includes('资料已锁定'));assert(!html.includes('onerror'));assert(writes.some(w=>w.url.endsWith('/lock')));}
    else if(scenario==='expiry'){const selected=timer;assert(selected.ms<=299000);await selected.fn();assert(html.includes('资料已锁定'));assert(!html.includes('onerror'));}
    else if(scenario==='download-race'){
      pendingFetch=deferred();const downloading=click('download',original.id);await context.ui.leave();pendingFetch.resolve({ok:true,blob:async()=>{blobCalls++;return new Blob(['fictional']);}});await downloading;
      assert.equal(downloads.length,0);assert.equal(blobCalls,0);assert.equal(html,'');
    }else if(scenario==='upload-race'){
      await click('upload');const bytes=deferred();let called=0;context.fetch=async()=>{called++;return{ok:true};};
      form={id:'private-people-upload',elements:{original:{files:[{name:'fictional.txt',size:4,arrayBuffer:()=>bytes.promise}]},category:{value:'identity'},reason:{value:'Fictional only'},replace:{value:''},confirmed:{checked:true},private_purpose:{value:'测试核对资料'},private_basis:{value:'verified_other'},private_basis_reference:{value:'测试合成依据'},private_retain_until:{value:'2029-09-14'},private_consent:{checked:false}}};
      form.querySelectorAll=()=>[];
      const saving=handlers.submit({target:form,submitter:{disabled:false,isConnected:true},preventDefault(){}});await context.ui.leave();bytes.resolve(new ArrayBuffer(4));await saving;assert.equal(called,0);assert.equal(html,'');
    }else throw new Error('Unknown bounded scenario');
  }
  console.log(JSON.stringify({scenario,actual_module:true,real_network_calls:0,browser_dom_or_visual_acceptance:false}));
})().catch(error=>{console.error(error);process.exitCode=1;});
