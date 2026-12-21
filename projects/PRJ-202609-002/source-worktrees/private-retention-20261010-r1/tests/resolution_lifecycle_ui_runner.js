'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const input=process.argv[2],test=process.argv[3],source=fs.readFileSync(input,'utf8');
const listeners={},forms={},posts=[],notices=[],dialog={open:false,close(){this.open=false;}},body={innerHTML:''};
let rendered='',pending=null;
const detail={id:'resolution',version:7,stale:false,data:{kind:'dispute',decision:'escalate',status:test==='existing-reopen'?'closed':'open',reason:'合成理由',impact:'合成影响',occurred_on:'2026-09-14',evidence:['evidence'],responsible:{party:'合成责任方',due:'2026-09-20'},external_review:{required:true,status:'pending'},history:[]}};
const listing=id=>({contract:{id,version:5,status:'active'},originals:[{id:'evidence',filename:'synthetic.txt',size:12}],notice:'记录事实，不改变合同状态',items:[{...detail.data,id:detail.id,version:detail.version,stale:false}]});
const view=require('./legal_resolution_view.js');
const context={window:{ErpReact:{has:page=>page.startsWith('legal-resolution'),mount:(page,host,props)=>context.openDialog('',view.serialize(page,props)),unmount(){}}},console,crypto:{randomUUID:()=>crypto.randomUUID()},state:{current:'legal'},
  today:()=> '2026-09-14',esc:value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;'),
  summary:items=>JSON.stringify(items),confirmCheck:'<input name="confirmed" type="checkbox">',notice:(message,error)=>notices.push({message,error}),
  document:{addEventListener:(name,fn)=>listeners[name]=fn,querySelector:sel=>forms[sel]||null},
  $:selector=>selector==='#detail'?dialog:selector==='#dialog-body'?body:forms[selector]||null,
  FormData:class{constructor(form){this.values=form.values||{};}get(key){return this.values[key]??null;}getAll(key){const v=this.values[key];return Array.isArray(v)?v:v===undefined?[]:[v];}has(key){return this.values[key]!==undefined&&this.values[key]!==false;}},
  openDialog:(title,html)=>{for(const form of Object.values(forms))form.isConnected=false;rendered=html;body.innerHTML=html;body.firstElementChild={};dialog.open=true;const match=html.match(/<form id="([^"]+)"[^>]*>/);if(match)forms['#'+match[1]]={id:match[1],isConnected:true,values:{kind:'dispute',decision:'escalate',reason:'本人核对合成事项',impact:'合成下一步',occurred_on:'2026-09-14',evidence:['evidence'],confirmed:true,reviewer:'合成复核方',reference:'synthetic-reference',outcome:'合成复核事实',reviewed_on:'2026-09-14',note:'本人核对操作'}};},
  api:async(path,payload)=>{if(payload)posts.push({path,payload});if(pending){const deferred=pending;pending=null;return deferred.promise;}return path.endsWith('/resolutions')?listing(path.split('/')[4]):detail;},
};
vm.createContext(context);vm.runInContext(source+'\n;globalThis.UI=LegalResolutionUI;',context,{filename:input});
const click=async(action,id='resolution')=>{const button={dataset:{legalResolutionAction:action,id},isConnected:true,disabled:false};await listeners.click({target:{closest:()=>button}});};
const submit=async(form)=>listeners.submit({target:form,preventDefault(){},submitter:{isConnected:true}});
function defer(){let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return pending={promise,resolve,reject};}
async function turn(){await Promise.resolve();await Promise.resolve();}
(async()=>{
 await context.UI.open('contract');
 if(test.startsWith('existing-')){
  const action=test.slice('existing-'.length),id=action==='create'?'lr-create':action==='review'?'lr-review':'lr-action';
  await click(action==='create'?'new':action);const form=forms['#'+id];assert.ok(form,'Existing action must have an actual form');await submit(form);
  assert.equal(posts.length,1);const {path,payload}=posts[0];assert.equal(payload.version,action==='create'?5:7);assert.equal(payload.confirmed,true);
  assert.equal(path,'/api/legal/records/contract/resolutions'+(action==='create'?'':'/resolution/'+(action==='review'?'review':'action')));
  if(action==='create'){assert.equal(payload.kind,'dispute');assert.equal(payload.reason,'本人核对合成事项');}
  if(action==='review'){assert.equal(payload.reviewer,'合成复核方');assert.equal(payload.reference,'synthetic-reference');}
  if(['close','reopen'].includes(action))assert.equal(payload.action,action);
 }else if(test==='closed-form'){
  await click('close');const form=forms['#lr-action'];dialog.close();await submit(form);assert.equal(posts.length,0,'A closed dialog must not accept the old form');
 }else if(test.startsWith('late-read-')){
  const deferred=defer(),promise=click('detail');await turn();
  if(test.endsWith('navigation'))context.state.current='people';else if(test.endsWith('dialog'))context.openDialog('other','OTHER DIALOG');else dialog.close();
  const expected=rendered,open=dialog.open;
  if(test.includes('-error-'))deferred.reject(Error('Synthetic delayed read error'));else deferred.resolve(detail);
  await promise;assert.equal(rendered,expected,'A delayed read must not replace a different or closed dialog');assert.equal(dialog.open,open);assert.equal(notices.length,0,'An obsolete read error must not leak to another context');
 }else if(test.startsWith('late-submit-')){
  await click('close');const form=forms['#lr-action'],deferred=defer(),promise=submit(form);await turn();assert.equal(posts.length,1);
  if(test.endsWith('navigation'))context.state.current='people';else if(test.endsWith('dialog'))context.openDialog('other','OTHER DIALOG');else dialog.close();
  const expected=rendered,open=dialog.open;
  if(test.includes('-error-'))deferred.reject(Error('Synthetic delayed write error'));else deferred.resolve(detail);
  await promise;assert.equal(rendered,expected,'A committed request must not reopen a closed or foreign dialog');assert.equal(dialog.open,open);assert.equal(notices.length,0,'An obsolete write result must not display in another context');
 }else throw Error('Unknown test '+test);
 process.stdout.write(JSON.stringify({test,result:'PASS',actual_source:input,source_sha256:crypto.createHash('sha256').update(fs.readFileSync(input)).digest('hex'),posts,notices})+'\n');
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
