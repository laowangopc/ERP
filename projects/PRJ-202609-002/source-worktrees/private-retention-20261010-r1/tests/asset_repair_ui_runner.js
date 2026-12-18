'use strict';
// Synthetic Node VM contract, NOT a browser or a running web server.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const [sourcePath,scenario]=process.argv.slice(2);
const source=fs.readFileSync(sourcePath,'utf8');
const anchor='  function sharedAPI(){';assert.equal(source.split(anchor).length,2);
const handlers={},requests=[],notices=[],nativeOpens=[];
const state={page:'workflows',csrf:'SYNTHETIC',navigationGeneration:0,dialogGeneration:0};
const detail={open:true,close(){this.open=false;}};
const region=()=>({html:'',textContent:'',insertAdjacentHTML(where,value){this.html+=value;}});
const intro=region(),sidebar=region(),footer=region(),hint=region();
let html='',fields={subject_id:{value:'asset/a?x=1'},'m-approval_original':{}},resolver,rejecter;
const form={isConnected:true,elements:{namedItem:name=>fields[name]||null}};
const label={set outerHTML(value){html=value;fields['m-approval_original']={closest:()=>label};},get outerHTML(){return html;}};
fields['m-approval_original'].closest=()=>label;
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const proof=(id='selected-proof',filename='本人核对原件 <img src=x>')=>({asset:{id},originals:[{id:'proof-a',filename},{id:'unreadable',filename:'不可用原件',error:'broken'}]});
let response=proof('asset/a?x=1'),deferred=false;
const context={console,state,esc:escape,confirmCheck:'',testCheck:'',statuses:{available:'可领用',loaned:'领用中'},realData:false,
  crypto:{randomUUID:()=> 'synthetic-command'},structuredClone,Blob,URL,setTimeout,
  $:selector=>selector==='#detail'?detail:selector==='#workspace'?{hidden:false}:selector==='#wf-create'?form:null,
  document:{addEventListener:(name,fn)=>(handlers[name]??=[]).push(fn),
    querySelector:selector=>({'.wf-case-intro > p:last-child':intro,'.wf-materials':sidebar,
      '#dialog-body > .form-footer':footer,'#content > p:last-child':hint}[selector]??null),querySelectorAll:()=>[]},
  api:async url=>{requests.push(url);if(deferred)return await new Promise((yes,no)=>{resolver=yes;rejecter=no;});return response;},
  refresh:async()=>{if(scenario==='source-leave')state.page='legal';},
  AssetUI:{open:async id=>nativeOpens.push(id)},notice:(text,error)=>notices.push({text,error}),
  openDialog(){},showLogin(){},heading(){}
};
vm.createContext(context);
vm.runInContext(source.replace(anchor,'  globalThis.repairHelpers={s,matchingSubjects,assetRepairInputs,startDetail,caseView,newCaseProps};\n'+anchor),context);
const helper=context.repairHelpers;
// 办理详情 is the React page 'workflow-case': serialize its view the way the page renders it.
const paintCase=()=>{const v=require('./workflow_case_view.js').serialize(helper.caseView());sidebar.html=v.sidebar;footer.html=v.footer;intro.textContent=v.intro;};
const spec={code:'B-11-REPAIR',steps:[{action:'admin.asset_repair_start'}],materials:[{key:'approval_original',label:'送修批准原件'}]};
helper.s.domain='admin';helper.s.template={data:{definition:spec}};
helper.s.case={id:'case-a',data:{binding:{id:'asset/a?x=1',kind:'asset_repair'},definition:spec}};
const eventTarget={name:'subject_id',closest:selector=>selector==='#wf-create'?form:null};
async function sourceClick(){
  const button={dataset:{wf:'asset-repair-source'},disabled:false,isConnected:true};
  for(const callback of handlers.click)await callback({target:{closest:selector=>selector==='button[data-wf]'?button:null}});
}
(async()=>{
  if(scenario==='scope'){
    const rows=[{id:'available',kind:'asset',status:'available'},{id:'loaned',kind:'asset',status:'loaned'},
      {id:'repair',kind:'asset',status:'repair'},{id:'requested',kind:'asset',status:'requested'},
      {id:'disposed',kind:'asset',status:'disposed'},{id:'office',kind:'office_service',status:'available'},
      {id:'purchase',kind:'purchase',status:'approved'}];
    assert.deepEqual(Array.from(helper.matchingSubjects(rows,spec),x=>x.id),['available','loaned']);
  }else if(scenario==='blank'){
    fields.subject_id.value='';helper.s.case=null;
    await helper.assetRepairInputs(form,spec);
    assert(html.includes('先选择要维修的资产'));assert.equal(requests.length,0);
  }else if(scenario==='selection'||scenario==='preserve'){
    await helper.assetRepairInputs(form,spec,scenario==='preserve'?{approval_original:'proof-a'}:{});
    assert.equal(requests[0],'/api/admin/assets/asset%2Fa%3Fx%3D1');
    assert(html.includes('&lt;img src=x&gt;'));assert(!html.includes('<img'));assert(!html.includes('unreadable'));
    assert(html.includes('请选择本资产批准原件'));assert.equal(html.includes(' selected'),scenario==='preserve');
  }else if(scenario==='wrong-owner'){
    response=proof('another-asset');
    await assert.rejects(helper.assetRepairInputs(form,spec),/原件未读取完整/);
    assert(!html.includes('proof-a'));
  }else if(scenario==='archive-entry'){
    // A completed repair case as the detail page receives it (the shared fixture above is only a binding).
    helper.s.case={id:'case-a',version:1,progress:{handled:1,total:1},ready_steps:[],missing_materials:[],attachments:{},step_checks:{},
      data:{status:'completed',binding:helper.s.case.data.binding,definition:{...spec,steps:[{key:'start',title:'登记送修',action:'admin.asset_repair_start',instructions:'核对送修。'}]},
        materials:{},history:[],steps:{start:{status:'done',due:'2026-10-20',evidence:[],history:[]}}}};
    helper.s.closeout={archive_ready:true};paintCase();
    assert(footer.html.includes('下载本轮维修材料包'));
    assert(sidebar.html.includes('本轮批准与独立结果原件'));
    assert(sidebar.html.includes('不证明实际付款或维修质量'));
    assert(sidebar.html.includes('data-wf="asset-repair-source"'));
  }else if(scenario==='source'||scenario==='source-leave'){
    await sourceClick();assert.deepEqual(nativeOpens,scenario==='source'?['asset/a?x=1']:[]);
  }else if(scenario==='read-error'||scenario==='read-error-leave'){
    // The new-case form is the React page workflow-new-case: it reloads the approval originals
    // through the host's loadRepairOriginals for each chosen asset.
    const saved=response;response=[];helper.s.template={id:'repair-template',data:{definition:spec}};
    const props=await helper.newCaseProps(helper.s.template,helper.startDetail());response=saved;
    assert(props.repairOriginals&&props.loadRepairOriginals,'Use the actual repair selection consumer.');
    deferred=true;
    const waiting=props.loadRepairOriginals('asset/a?x=1').then(rows=>({rows}),error=>({error}));
    await Promise.resolve();
    if(scenario==='read-error-leave')state.page='people';
    rejecter(new Error('INTERNAL_STACK_API_KEY_NOT_FOR_DISPLAY'));
    const outcome=await waiting;
    assert(!JSON.stringify(notices).includes('INTERNAL_STACK'));
    if(scenario==='read-error'){assert(outcome.error?.message.includes('重新选择资产'));assert(!outcome.error.message.includes('INTERNAL_STACK'));}
    else assert.deepEqual(outcome,{rows:null},'Leaving a page must not report a stale approval read failure.');
  }else{
    deferred=true;
    const owner=helper.startDetail(),waiting=helper.assetRepairInputs(form,spec,{},owner);
    await Promise.resolve();
    if(scenario==='asset-switch')fields.subject_id.value='asset-b';
    if(scenario==='page-leave')state.page='people';
    if(scenario==='form-closed')form.isConnected=false;
    if(scenario==='owner-change')helper.startDetail();
    if(scenario==='csrf-change')state.csrf='CHANGED';
    resolver(proof('asset/a?x=1'));await waiting;
    assert(!html.includes('proof-a'),'A late reply cannot repopulate old approval originals.');
  }
  console.log(JSON.stringify({scenario,result:'PASS',not_a_browser:true,reads:requests,native_opens:nativeOpens}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
