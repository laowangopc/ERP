'use strict';
// Execute the actual renderer and public click consumers in a synthetic Node VM.
// This is a runtime contract, not a browser, native approval or physical inventory.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const [sourcePath,scenario]=process.argv.slice(2),source=fs.readFileSync(sourcePath,'utf8');
const anchor='  function sharedAPI(){';assert.equal(source.split(anchor).length,2);
const handlers={},reads=[],opens=[],dialogs=[];
const state={page:'workflows',csrf:'SYNTHETIC',navigationGeneration:0,dialogGeneration:0};
const detail={open:true,close(){this.open=false;}};
const region=()=>({html:'',textContent:'',insertAdjacentHTML(where,value){this.html+=value;},querySelector(){return null;}});
const intro=region(),sidebar=region(),footer=region(),note=region(),primary=region(),title=region(),form=region();
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const context={console,state,esc:escape,confirmCheck:'<input name="confirmed" type="checkbox">',testCheck:'',statuses:{},
  crypto:{randomUUID:()=> 'synthetic-command'},structuredClone,Blob,URL,setTimeout,
  $:selector=>({'#detail':detail,'#workspace':{hidden:false},'#wf-action':form,'#dialog-title':title,
    '#wf-action > .note-block':note,'#wf-action .note-block':note,'#wf-action button.primary':primary}[selector]||null),
  document:{addEventListener:(name,fn)=>(handlers[name]??=[]).push(fn),
    querySelector:selector=>({'.wf-case-intro > p:last-child':intro,'.wf-materials':sidebar,'#dialog-body > .form-footer':footer}[selector]||null),
    querySelectorAll:()=>[]},
  api:async url=>{reads.push(url);throw Error('No API calls are expected during rendering or form opening.');},
  fetch:async()=>{throw Error('A renderer must not perform a business write.');},
  refresh:async()=>{if(scenario==='source-leave')state.page='legal';},
  AssetUI:{openFromReminder:async id=>opens.push(id)},notice(){},showLogin(){},heading(){},
  openDialog(dialogTitle,html){dialogs.push({title:dialogTitle,html});form.html=html;},
  // Case forms are the React page 'workflow-case-form': render its description to the page's markup
  // and expose the dialog title, first note and submit label where the assertions read them.
  window:{ErpReact:{has:page=>page==='workflow-case-form',unmount(){},mount(page,host,props){
    const last=dialogs[dialogs.length-1];last.html=form.html=require('./workflow_case_view.js').serializeForm(props);
    title.textContent=last.title;primary.textContent=props.submit||'';note.textContent=(props.notes.find(n=>n.block)||{}).text||'';}}}}
vm.createContext(context);
vm.runInContext(source.replace(anchor,'  globalThis.inventoryHelpers={s,caseView,caseAction,matchingSubjects,subjectChoices};\n'+anchor),context);
const helper=context.inventoryHelpers;
// 办理详情 is the React page 'workflow-case': serialize its view the way the page renders it.
const paintCase=()=>{const v=require('./workflow_case_view.js').serialize(helper.caseView());sidebar.html=v.sidebar;footer.html=v.footer;intro.textContent=v.intro;};
const spec={code:'B-11-INVENTORY',materials:[],steps:['scope','counts','differences','closure'].map(key=>({
  key,title:'合成盘点核对 '+key,action:'admin.asset_inventory_'+key}))};
const steps=Object.fromEntries(spec.steps.map(step=>[step.key,{status:'pending',result:null,history:[]}]))
helper.s.domain='admin';helper.s.case={id:'synthetic-inventory-case',version:1,progress:{handled:0,total:4},ready_steps:[],missing_materials:[],attachments:{},
  business_check:{stale_steps:[],stages:{},closed_current:false,subject:{label:'合成盘点 <svg>',code:'INV-SYNTH',status:'closed'}},
  data:{status:'active',definition:spec,steps,binding:{id:'batch/a?x=1',kind:'asset_inventory',label:'合成盘点 <svg>',code:'INV-SYNTH'}}};
helper.s.closeout={archive_ready:false,unresolved_incident_count:0};
async function sourceClick(){
  const button={dataset:{wf:'inventory-source'},disabled:false,isConnected:true};
  for(const callback of handlers.click)await callback({target:{closest:selector=>selector==='button[data-wf]'?button:null}});
}
(async()=>{
  if(scenario==='sidebar-active'||scenario==='sidebar-closed'){
    if(scenario==='sidebar-closed'){
      helper.s.case.data.status='completed';helper.s.case.business_check.closed_current=true;
      helper.s.case.progress.handled=4;helper.s.closeout.archive_ready=true;
    }
    paintCase();
    assert(sidebar.html.includes('本次资产盘点'));assert(sidebar.html.includes('data-wf="inventory-source"'));
    assert(!sidebar.html.includes('实际文件与用印台账'));assert(!sidebar.html.includes('无需用印路径'));
    assert(!sidebar.html.includes('实际财务结果'));assert(!sidebar.html.includes('data-wf="admin-document-source"'));
    assert(sidebar.html.includes('合成盘点 &lt;svg&gt;'));assert(!sidebar.html.includes('<svg>'));
    if(scenario==='sidebar-closed'){
      assert(footer.html.includes('下载本次盘点材料包'));assert(!footer.html.includes('下载完整归档包'));
      assert(sidebar.html.includes('本次盘点批次'));assert(sidebar.html.includes('各次差异决定'));
      assert(sidebar.html.includes('不包含所有历史关联批次的完整材料'));
      assert(!sidebar.html.includes('需用印时'));assert(!sidebar.html.includes('文件档案原件'));
    }
  }else if(scenario.startsWith('confirm-')){
    const step=scenario.slice('confirm-'.length);assert(spec.steps.some(row=>row.key===step));
    helper.caseAction('complete_step',step);
    assert(dialogs[0].html.includes('办理结果依据（人工核对记录）'));
    assert(dialogs[0].html.includes('type="checkbox"'));
    assert(note.textContent.includes('逐件实物记录'));assert(note.textContent.includes('各次差异决定'));
    assert(note.textContent.includes('不修改原资产'));assert(!note.textContent.includes('用印台账'));
    assert.equal(title.textContent,'核对实际业务结果');assert.equal(primary.textContent,'确认已核对');
  }else if(scenario==='cancel'){
    steps.scope.result={business:{observational:true}};
    helper.caseAction('cancel');assert(note.textContent.includes('实物记录'));
    assert(note.textContent.includes('差异决定'));assert(note.textContent.includes('历史'));
    assert(!note.textContent.includes('用印'));assert(!note.textContent.includes('文件档案'));
  }else if(scenario.startsWith('document-')){
    spec.code='B-14-LINKED';helper.s.case.data.binding.kind='document_archive';
    if(scenario==='document-closed'){helper.s.case.data.status='completed';helper.s.case.business_check.closed_current=true;}
    paintCase();assert(sidebar.html.includes('实际文件与用印台账'));
    assert(sidebar.html.includes('data-wf="admin-document-source"'));assert(!sidebar.html.includes('本次资产盘点'));
    if(scenario==='document-closed')assert(sidebar.html.includes('需用印时'));
  }else if(scenario==='finance-active'){
    helper.s.domain='finance';spec.code='F-SYNTH';helper.s.case.data.binding.kind='reimbursement';
    helper.s.case.business_check.subject={kind:'reimbursement',net:'20.00',remaining:'10.00'};
    paintCase();assert(sidebar.html.includes('实际财务结果'));
    assert(sidebar.html.includes('打开费用报销'));assert(!sidebar.html.includes('本次资产盘点'));
  }else if(scenario==='selector'){
    const rows=[{id:'open',kind:'asset_inventory',status:'open',evidence_backed:true},
      {id:'closed',kind:'asset_inventory',status:'closed',evidence_backed:true},
      {id:'cancelled',kind:'asset_inventory',status:'cancelled',evidence_backed:true},
      {id:'unsupported',kind:'asset_inventory',status:'open',evidence_backed:false},
      {id:'bare-asset',kind:'asset',status:'available',evidence_backed:true}];
    const selected=helper.matchingSubjects(rows,spec);assert.deepEqual(Array.from(selected,row=>row.id),['open','closed']);
    const html=JSON.stringify(helper.subjectChoices(selected,'',spec));
    assert(html.includes('请选择本次资产盘点批次'));assert(!html.includes('请选择已有员工或行政记录'));
  }else if(scenario==='source'||scenario==='source-leave'){
    await sourceClick();assert.deepEqual(opens,scenario==='source'?['batch/a?x=1']:[]);
  }else throw Error('Unknown UI scenario '+scenario);
  assert.equal(reads.length,0,'Opening a form or rendering cannot submit business writes.');
  console.log(JSON.stringify({scenario,result:'PASS',not_a_browser:true,api_requests:reads.length,native_opens:opens}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
