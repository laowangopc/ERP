'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const input=process.argv[2],test=process.argv[3],source=fs.readFileSync(input,'utf8');
const listeners={},forms={},posts=[],dialog={open:false,close(){this.open=false;}},body={innerHTML:''};
let rendered='';
const old={id:'old-resolution',version:7,stale:true,recheck_contract:{id:'new-contract',version:13,title:'目标合同',status:'active',originals:[{id:'new-evidence',filename:'new.txt',size:12}]},data:{kind:'dispute',decision:'escalate',status:'open',reason:'旧理由',impact:'旧影响',occurred_on:'2026-09-14',evidence:[],responsible:{party:'合成复核方',due:'2026-09-20'},external_review:{required:true,status:'pending'},history:[]}};
const superseded={...old,stale:true,data:{...old.data,status:'superseded',replaced_by:{contract_id:'new-contract',resolution_id:'new-resolution'}}};
const listing=id=>({contract:{id,version:5,status:'active'},originals:[],recheck_contract:old.recheck_contract,notice:'不会自动改变合同状态',items:[{id:old.id,version:7,kind:'dispute',decision:'escalate',status:test==='history'?'superseded':'open',stale:true,replaced_by:superseded.data.replaced_by}]});
const view=require('./legal_resolution_view.js');
const context={window:{ErpReact:{has:page=>page.startsWith('legal-resolution'),mount:(page,host,props)=>context.openDialog('',view.serialize(page,props)),unmount(){}}},console,crypto:{randomUUID:()=>crypto.randomUUID()},state:{current:'legal'},
  today:()=> '2026-09-14',esc:value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;'),
  summary:items=>JSON.stringify(items),confirmCheck:'<input name="confirmed" type="checkbox">',notice:()=>{},
  document:{addEventListener:(name,fn)=>listeners[name]=fn,querySelector:sel=>forms[sel]||null},
  $:selector=>selector==='#detail'?dialog:selector==='#dialog-body'?body:forms[selector]||null,
  FormData:class{constructor(form){this.values=form.values||{};}get(key){return this.values[key]??null;}getAll(key){const v=this.values[key];return Array.isArray(v)?v:v===undefined?[]:[v];}has(key){return this.values[key]!==undefined&&this.values[key]!==false;}},
  openDialog:(title,html)=>{for(const form of Object.values(forms))form.isConnected=false;rendered=html;body.innerHTML=html;body.firstElementChild={};dialog.open=true;const match=html.match(/<form id="([^"]+)"[^>]*>/);if(match){const attrs=match[0],data={};for(const pair of attrs.matchAll(/data-([\w-]+)="([^"]*)"/g))data[pair[1]]=pair[2];forms['#'+match[1]]={id:match[1],dataset:data,isConnected:true,values:{kind:'dispute',decision:'escalate',reason:'本人对新版本重新核对',impact:'虚构影响和后续动作',occurred_on:'2026-09-14',evidence:['new-evidence'],confirmed:true}};}},
  api:async(path,payload)=>{if(payload){posts.push({path,payload});return {...old,id:'new-resolution'};}if(path.endsWith('/resolutions'))return listing(path.split('/')[4]);return test==='history'?superseded:old;},
};
vm.createContext(context);vm.runInContext(source+'\n;globalThis.UI=LegalResolutionUI;',context,{filename:input});
const click=async(action,id)=>{const button={dataset:{legalResolutionAction:action,id},isConnected:true,disabled:false};await listeners.click({target:{closest:()=>button}});};
const submit=async(form)=>listeners.submit({target:form,preventDefault(){},submitter:{isConnected:true}});
(async()=>{
 await context.UI.open('old-contract');
 if(test==='entry'){
  assert.match(rendered,/data-legal-resolution-action="recheck"/);assert.doesNotMatch(rendered,/data-legal-resolution-action="close"/);
 }else if(test==='history'){
  assert.match(rendered,/已被替代/);assert.doesNotMatch(rendered,/data-legal-resolution-action="reopen"/);assert.doesNotMatch(rendered,/data-legal-resolution-action="close"/);
 }else{
  await click('recheck','old-resolution');
  const form=forms['#lr-recheck'];assert.ok(form,'A real recheck form must be reachable');
  if(test==='payload'){
   await submit(form);assert.equal(posts.length,1);assert.equal(posts[0].path,'/api/legal/records/old-contract/resolutions/old-resolution/recheck');
   const p=posts[0].payload;assert.equal(p.version,7);assert.equal(p.target_contract_id,'new-contract');assert.equal(p.contract_version,13);assert.deepEqual(Array.from(p.evidence),['new-evidence']);assert.equal(p.confirmed,true);
  }else if(test==='stale-form'){
   await context.UI.open('other-contract');await submit(form);assert.equal(posts.length,0,'Detached old form must not mutate another contract');
  }else throw Error('Unknown test');
 }
 process.stdout.write(JSON.stringify({test,result:'PASS',actual_source:input,source_sha256:crypto.createHash('sha256').update(fs.readFileSync(input)).digest('hex'),posts})+'\n');
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
