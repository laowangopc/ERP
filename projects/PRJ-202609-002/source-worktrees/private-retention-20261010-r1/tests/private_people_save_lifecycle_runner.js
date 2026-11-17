'use strict';
// The complete actual module is loaded unchanged. This bounded DOM is not browser acceptance.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const scenario=process.argv[2],candidate=scenario.startsWith('candidate-'),owner=candidate?'private-candidate':'private-people';
const handlers={},requests=[],notices=[],downloads=[];
let html='',timer=null,now=1000,unlocked=true,hold=null,blobCalls=0,jsonCalls=0,reads=0,uploadCount=0;
const subject={id:'11111111-1111-4111-8111-111111111111',version:4,data:{name:'测试虚构人员',status:'applied'}};
const original={id:'22222222-2222-4222-8222-222222222222',employee_id:subject.id,candidate_id:subject.id,
  filename:'测试原件.txt',category:candidate?'resume':'identity',reason:'测试保管说明',status:'retained',version:1,
  retention_state:scenario.endsWith('-stopped')?'stopped':'active',
  stop_reason:'测试停止原因 <script>不执行</script>',stop_actor:'测试账户 <img>',stop_at:'2026-10-10T08:00:00+08:00',
  retention:{purpose:'测试材料核对',basis:'verified_other',basis_reference:'测试已核对依据',retain_until:'2029-09-14',consent_confirmed:false}};
const detail={open:false,dataset:{},addEventListener:(event,fn)=>handlers[event]=fn};
const body={get innerHTML(){return html;},set innerHTML(value){html=value;}};
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return{promise,resolve};};
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function response(value,status=200){return{ok:status>=200&&status<300,status,
  json:async()=>{jsonCalls++;return value;},blob:async()=>{blobCalls++;return new Blob(['测试下载']);}};}
async function network(url,options={}){
  const request={url,method:options.method||'GET',headers:{...options.headers},body:options.body};requests.push(request);
  if(hold&&url.endsWith(hold.suffix)&&request.method===hold.method)return hold.wait.promise;
  if(url.endsWith('/status'))return response({unlocked,count:1,expires_in:300});
  if(url.endsWith('/unlock')){unlocked=true;return response({unlocked:true,expires_in:300});}
  if(url.endsWith('/lock')){unlocked=false;return response({unlocked:false});}
  if(url.endsWith('/audit'))return response([{action:'unlock',actor:'admin',at:'2026-10-10T08:00:00+08:00'}]);
  if(url.endsWith('/download'))return response(null);
  if(url.endsWith('/originals')){
    uploadCount++;
    if(['upload-retry','upload-unknown-409'].includes(scenario)&&uploadCount===1)throw new TypeError('测试：服务器已收到请求，但客户端没有取得响应');
    if(scenario==='upload-unknown-409'&&uploadCount===2)return response({detail:'测试：当前请求被拒绝'},409);
    if(scenario==='upload-known-422')return response({detail:'测试：请核对输入'},422);
    if(scenario==='upload-owner-mismatch')return response({...original,employee_id:'99999999-9999-4999-8999-999999999999'});
    return response(original);
  }
  if(url.endsWith('/retention'))return response(scenario==='retention-owner-mismatch'?{...original,employee_id:'99999999-9999-4999-8999-999999999999'}:original);
  return response({originals:[original]});
}
const ctx={console,Promise,Math,Number,String,encodeURIComponent,Error,Blob,performance:{now:()=>now},
  state:{csrf:'session-a',page:'people',navigationGeneration:1,dialogGeneration:0,dialogOwner:''},
  crypto:{randomUUID:()=> '33333333-3333-4333-8333-'+String(requests.length).padStart(12,'0')},
  esc,notice:(message,error)=>notices.push({message,error}),showLogin:()=>{ctx.state.csrf='';detail.open=false;},
  document:{hidden:false,querySelector:selector=>selector==='#detail'?detail:selector==='#dialog-body'?body:null,
    addEventListener:(event,fn)=>handlers[event]=fn,createElement:()=>({click(){downloads.push(this.download);}})},
  URL:{createObjectURL:()=> 'blob:synthetic',revokeObjectURL:()=>{}},
  setTimeout:(fn,ms)=>{timer={fn,ms};return 1;},clearTimeout:()=>{timer=null;},
  openDialog:(title,content,selected)=>{detail.open=true;ctx.state.dialogOwner=selected;ctx.state.dialogGeneration++;html=content;},
  fetch:network,
  api:async(url,data,extra={},isCurrent=null)=>{
    const result=await network(url,{method:data===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':ctx.state.csrf,...extra},body:data===undefined?undefined:JSON.stringify(data)});
    if(isCurrent&&!isCurrent())return null;
    const value=await result.json();if(isCurrent&&!isCurrent())return null;
    if(!result.ok){const error=new Error(value.detail);error.status=result.status;throw error;}return value;
  },
};
vm.createContext(ctx);
const moduleFile=candidate?'private_candidates.js':'private_people.js';
vm.runInContext(fs.readFileSync(path.join(__dirname,'../web',moduleFile),'utf8')+'\nglobalThis.ui='+(candidate?'PrivateCandidatesUI':'PrivatePeopleUI')+';',ctx);
async function click(action){const button={dataset:{[candidate?'privateCandidate':'privatePeople']:action,id:original.id},disabled:false,isConnected:true};await handlers.click({target:{closest:()=>button}});}
function form(id){
  const fields={original:{files:[{name:'测试第一次.txt',size:4,arrayBuffer:async()=>{reads++;return new Uint8Array([1,2,3,4]).buffer;}}]},
    category:{value:'identity'},reason:{value:'测试第一次说明'},replace:{value:''},confirmed:{checked:true},password:{value:'Synthetic-Password'},
    private_purpose:{value:'测试第一次用途'},private_basis:{value:'verified_other'},private_basis_reference:{value:'测试第一次依据'},
    private_retain_until:{value:'2029-09-14'},private_consent:{checked:false}};
  const status={textContent:''};return{id,isConnected:true,dataset:{id:original.id,stop:'false'},elements:fields,status,
    querySelectorAll:()=>Object.values(fields),querySelector:()=>status};
}
const submit=async selected=>{const button={disabled:false,isConnected:true,textContent:'保存'};await handlers.submit({target:selected,submitter:button,preventDefault(){}});return button;};
function pause(suffix,method='POST'){hold={suffix,method,wait:deferred()};return hold.wait;}
function release(responseValue){const selected=hold;hold=null;selected.wait.resolve(responseValue);}
(async()=>{
  if(scenario==='status-csrf'){
    pause('/status','GET');const opening=ctx.ui.open(subject);ctx.state.csrf='session-b';const count=jsonCalls;release(response({unlocked:true,count:1,expires_in:300}));await opening;
    assert.equal(jsonCalls,count,'obsolete status must not be read');assert(!html.includes('测试原件.txt'));assert.equal(timer,null);
  }else{
    await ctx.ui.open(subject);
    if(scenario.endsWith('-stopped')){assert(html.includes('停止使用原因'));assert(html.includes(esc(original.stop_reason)));assert(html.includes(esc(original.stop_actor)));assert(html.includes('2026-10-10'));assert(!html.includes('<script>'));assert(!html.includes('<img>'));}
    else if(scenario.endsWith('-active')){assert(!html.includes(original.stop_reason));assert(!html.includes('测试停止原因'));}
    else if(scenario.startsWith('download-')){
      if(scenario==='download-body-lock'){
        const wait=deferred();ctx.fetch=async()=>({ok:true,status:200,blob:()=>{blobCalls++;return wait.promise;}});
        const downloading=click('download');await Promise.resolve();await click('lock');wait.resolve(new Blob(['测试下载']));await downloading;
      }else{
        pause('/download');const downloading=click('download');
        if(scenario==='download-lock')await click('lock');
        if(scenario==='download-expiry')await timer.fn();
        if(scenario==='download-csrf')ctx.state.csrf='session-b';
        if(scenario==='download-nav'){ctx.state.navigationGeneration++;ctx.state.page='admin';}
        if(scenario==='download-dialog'){ctx.state.dialogOwner='other';detail.open=false;}
        release(response(null));await downloading;assert.equal(blobCalls,0,'obsolete response must not read private bytes');
      }
      assert.equal(downloads.length,0,'obsolete response must never download');
    }else if(['render-expiry','render-lock'].includes(scenario)){
      pause('/audit','GET');const opening=ctx.ui.open(subject);for(let i=0;i<5;i++)await Promise.resolve();
      if(scenario==='render-expiry')now+=301000;else await click('lock');
      release(response([]));await opening;assert(!html.includes('测试原件.txt'),'late detail must not reopen private view');assert(html.includes('资料已锁定'));assert.equal(timer,null);
    }else if(scenario==='unlock-response-lock'){
      await click('lock');pause('/unlock');const unlocking=submit(form('private-people-unlock'));await Promise.resolve();await click('lock');
      release(response({unlocked:true,expires_in:300}));await unlocking;assert(html.includes('资料已锁定'));assert(!html.includes('测试原件.txt'));assert.equal(timer,null);
    }else if(scenario.startsWith('upload-')){
      await click('upload');const selected=form('private-people-upload');
      if(['upload-read-lock','upload-read-csrf'].includes(scenario)){
        const wait=deferred();selected.elements.original.files[0].arrayBuffer=()=>wait.promise;
        const saving=submit(selected);if(scenario==='upload-read-lock')await click('lock');else ctx.state.csrf='session-b';
        wait.resolve(new ArrayBuffer(4));await saving;assert.equal(uploadCount,0,'invalidated file read must never upload');
      }else if(['upload-retry','upload-unknown-409'].includes(scenario)){
        await submit(selected);assert(selected.status.textContent.includes('保存结果尚未确认'));
        assert(Object.values(selected.elements).every(field=>field.disabled===true),'unknown save must freeze controls');
        selected.elements.original.files=[{name:'测试不同文件.txt',size:2,arrayBuffer:async()=>{reads++;return new Uint8Array([9,9]).buffer;}}];
        selected.elements.private_purpose.value='测试偷偷修改';selected.elements.reason.value='测试不同说明';
        const before=notices.length;await submit(selected);const sent=requests.filter(row=>row.url.endsWith('/originals'));
        assert.equal(sent.length,2);assert.deepEqual(sent[1].headers,sent[0].headers);assert.deepEqual(Buffer.from(sent[1].body),Buffer.from(sent[0].body));assert.equal(reads,1);
        if(scenario==='upload-retry')assert.equal(notices.filter(row=>row.message.includes('私密原件已保存')).length,1);
        else{assert(Object.values(selected.elements).every(field=>field.disabled===true));assert.equal(notices.length,before);assert(selected.status.textContent.includes('核对'));}
      }else if(scenario==='upload-known-422'){
        await submit(selected);assert(!Object.values(selected.elements).some(field=>field.disabled===true));assert(selected.status.textContent.includes('核对'));assert(!selected.status.textContent.includes('已保存'));
      }else{
        await submit(selected);assert(!notices.some(row=>row.message.includes('私密原件已保存')));assert(selected.status.textContent.includes('核对'));
      }
    }else if(scenario.startsWith('retention-')){
      await click('retention');const selected=form('private-people-retention');
      if(scenario==='retention-response-lock'){
        pause('/retention');const saving=submit(selected);await click('lock');release(response(original));await saving;
        assert(html.includes('资料已锁定'));assert(!notices.some(row=>row.message.includes('保管设置已记录')));
      }else{await submit(selected);assert(!notices.some(row=>row.message.includes('保管设置已记录')));assert(selected.status.textContent.includes('核对'));}
    }else throw new Error('Unknown scenario');
  }
  console.log(JSON.stringify({scenario,actual_module:true,real_network_calls:0,browser_or_visual_acceptance:false}));
})().catch(error=>{console.error(error);process.exitCode=1;});
