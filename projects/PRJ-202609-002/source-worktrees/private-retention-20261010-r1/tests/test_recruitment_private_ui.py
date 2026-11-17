"""Controlled async UI guards; these do not replace actual browser acceptance."""
import os
from pathlib import Path
import subprocess
import pytest

WEB=Path(__file__).parents[1]/'web'
NODE=os.environ.get('PRJ002_TEST_NODE_EXECUTABLE','C:/nvm4w/nodejs/node.exe')
RUNNER=r'''
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const mode=process.argv[2],listeners={},requests=[],timers=new Map();let nextTimer=0,downloads=0,login=0,returns=0,held=null,holdSuffix=null,uploadCount=0;
const state={csrf:'OLD-CSRF',page:'people',dialogOwner:'',dialogGeneration:0};
const body={innerHTML:''},detail={open:true,dataset:{},addEventListener:(name,fn)=>listeners['detail:'+name]=fn};
const notices=[],document={hidden:false,addEventListener:(name,fn)=>listeners[name]=fn,
 querySelector:selector=>selector==='#detail'?detail:body,createElement:()=>({click:()=>downloads++})};
const original=id=>({id:'ORIG-'+id,candidate_id:id,filename:'PRIVATE-'+id+'.txt',category:'resume',reason:'fictional',status:'retained',version:1,retention_state:'active',retention:{purpose:'测试核对招聘',basis:'verified_other',basis_reference:'测试合成依据',retain_until:'2029-09-14',consent_confirmed:false}});
const response=(value,status=200)=>({ok:status>=200&&status<300,status,json:async()=>value,blob:async()=>new Blob(['Fictional'])});
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return {promise,resolve,reject};};
const context={state,document,esc:x=>String(x).replace(/[<>]/g,'_'),notice:(...args)=>notices.push(args),
 openDialog:(title,html,owner)=>{state.dialogOwner=owner;state.dialogGeneration++;body.innerHTML=html;detail.open=true;},
 showLogin:()=>login++,setTimeout:(fn,delay)=>{const id=++nextTimer;timers.set(id,{fn,delay});return id;},clearTimeout:id=>timers.delete(id),
 performance:{now:()=>1000},crypto:{randomUUID:()=>String(requests.length)+'-synthetic-key'},Blob,
 URL:{createObjectURL:()=> 'blob:fixture',revokeObjectURL:()=>{}},
 fetch:async(url,options={})=>{
  const id=url.split('/')[4],suffix=url.slice(('/api/people/candidate-private-materials/'+id).length);
  requests.push({url,options,suffix});
  if(suffix===holdSuffix){held=deferred();return held.promise;}
  if(suffix==='/status')return response({unlocked:mode!=='locked-status',count:1,expires_in:300});
  if(suffix==='/audit')return response([{action:'unlock',actor:'admin',at:'2026-09-14T00:00:00'}]);
  if(suffix==='/originals'){
   uploadCount++;if(mode==='unknown-upload'&&uploadCount===1)throw new Error('lost response');
   return response({id:'SAVED-'+id,candidate_id:id});
  }
  if(suffix==='/lock')return response({unlocked:false});
  return response({originals:[original(id)]});
 }};
vm.createContext(context);vm.runInContext(fs.readFileSync(process.argv[1],'utf8')+'\nglobalThis.ui=PrivateCandidatesUI;',context);
const row=id=>({id,version:1,data:{name:'测试候选人'+id,status:'applied'}});
async function flush(){for(let i=0;i<20;i++)await Promise.resolve();}
async function click(action,id){const button={dataset:{privateCandidate:action,id},disabled:false,isConnected:true};return listeners.click({target:{closest:()=>button}});}
function form(){
 const file={name:'original.txt',size:10,arrayBuffer:async()=>new Uint8Array([1,2,3]).buffer};
 const fields={original:{files:[file]},category:{value:'resume'},replace:{value:''},reason:{value:'original reason'},confirmed:{checked:true},private_purpose:{value:'测试核对招聘'},private_basis:{value:'verified_other'},private_basis_reference:{value:'测试合成依据'},private_retain_until:{value:'2029-09-14'},private_consent:{checked:false}};
 const status={textContent:''},button={disabled:false,isConnected:true,textContent:'保存私密原件'};
 return {id:'private-candidate-upload',elements:fields,querySelectorAll:()=>Object.values(fields),querySelector:()=>status,button,status};
}
function submit(f){return listeners.submit({target:f,submitter:f.button,preventDefault:()=>{}});}
async function main(){
 if(mode==='stale-load'){
  holdSuffix='';const opening=context.ui.open(row('A'),()=>returns++);await flush();assert(held);
  state.page='admin';body.innerHTML='NEW-PAGE';held.resolve(response({originals:[original('A')]}));await opening;
  assert.equal(body.innerHTML,'NEW-PAGE');assert.equal(login,0);
 }else{
  await context.ui.open(row('A'),()=>returns++);
  if(mode==='locked-status'){
   assert(body.innerHTML.includes('资料已锁定'));assert(!body.innerHTML.includes('PRIVATE-A'));
   assert.equal(requests.length,1);
  }else if(['late-download-after-lock','late-download-after-leave','late-401-new-session'].includes(mode)){
   holdSuffix='/originals/ORIG-A/download';const downloading=click('download','ORIG-A');await flush();assert(held);
   if(mode==='late-download-after-lock')await click('lock');
   else if(mode==='late-download-after-leave')await context.ui.leave();
   else {state.csrf='NEW-CSRF';body.innerHTML='NEW-SESSION';}
   held.resolve(response({},mode==='late-401-new-session'?401:200));await downloading;
   assert.equal(downloads,0);assert.equal(login,0);assert(!body.innerHTML.includes('PRIVATE-A'));
  }else if(mode==='expired-ui'){
   const timer=[...timers.values()].find(entry=>entry.delay>1000);assert(timer);await timer.fn();
   assert(body.innerHTML.includes('资料已锁定'));assert(!body.innerHTML.includes('PRIVATE-A'));
  }else if(mode==='return-race'){
   holdSuffix='/lock';const returning=click('return');await flush();assert(held);
   state.dialogOwner='other';state.dialogGeneration++;body.innerHTML='NEW-DIALOG';
   held.resolve(response({}));await returning;assert.equal(returns,0);assert.equal(body.innerHTML,'NEW-DIALOG');
  }else if(mode==='unknown-upload'){
   await click('upload');const f=form();await submit(f);
   assert(f.status.textContent.includes('保存结果尚未确认'));assert(Object.values(f.elements).every(field=>field.disabled));
   f.elements.reason.value='changed reason';f.elements.category.value='contact';await submit(f);
   const uploads=requests.filter(entry=>entry.suffix==='/originals');assert.equal(uploads.length,2);
   assert.deepEqual(uploads[0].options.headers,uploads[1].options.headers);
   assert.equal(uploads[0].options.body,uploads[1].options.body);
   assert.equal(uploads[1].options.headers['X-Change-Reason'],encodeURIComponent('original reason'));
  }else if(mode==='duplicate-submit'){
   await click('upload');holdSuffix='/originals';const f=form(),saving=submit(f);await flush();assert(held);
   await submit(f);assert.equal(requests.filter(entry=>entry.suffix==='/originals').length,1);
   held.resolve(response({id:'SAVED-A',candidate_id:'A'}));await saving;
  }else throw new Error('unknown mode');
 }
 console.log('PASS '+mode);
}
main().catch(error=>{console.error(error);process.exitCode=1;});
'''

@pytest.mark.parametrize('mode',['locked-status','stale-load','late-download-after-lock',
    'late-download-after-leave','late-401-new-session','expired-ui','return-race',
    'unknown-upload','duplicate-submit'])
def test_candidate_private_async_lifecycle_does_not_leak_or_repeat(mode):
    result=subprocess.run([NODE,'-e',RUNNER,str(WEB/'private_candidates.js'),mode],
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stdout+result.stderr
    assert result.stdout.strip()=='PASS '+mode

def test_private_entry_is_explicit_and_cleanup_bound_to_navigation_and_login():
    recruitment=(WEB/'recruitment.js').read_text(encoding='utf-8')
    app=(WEB/'app.js').read_text(encoding='utf-8')
    html=(WEB/'index.html').read_text(encoding='utf-8')
    assert "button('查看候选人私密资料','private')" in recruitment
    assert "PrivateCandidatesUI.open(row,()=>open(row.id))" in recruitment
    assert '/static/private_candidates.js' in html
    assert "owner!=='private-candidate'" in app
    assert app.count('PrivateCandidatesUI.leave()')==2

def test_candidate_private_copy_keeps_classification_retention_and_cloud_boundaries_clear():
    source=(WEB/'private_candidates.js').read_text(encoding='utf-8')
    for phrase in ('资料已锁定','核对本人密码后查看','五分钟后自动锁定','不会删除','不会自动复制',
        '保管权限','不进入普通招聘材料或智能体','不要转存到共享资料或上传给模型'):
        assert phrase in source
    for forbidden in ('版本号冲突','幂等键','innerHTML=item.category','innerHTML=item.status','content_base64'):
        assert forbidden not in source
