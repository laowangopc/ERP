'use strict';
// Exercise actual WorkflowUI functions in a bounded fake DOM, not a browser.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const scenario=process.argv[2],handlers={},writes=[],notices=[],nativeOpens=[],downloads=[],reads=[];
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const id='11111111-1111-4111-8111-111111111111',caseId='22222222-2222-4222-8222-222222222222';
const keys=['review','final','sign','match','materials'];
const titles=['核对文稿内容与修订','核对本人定稿','核对实际签署登记','核对已签文件与定稿','整理文稿交接资料'];
const actions=['legal.document_review','legal.document_final','legal.document_sign','legal.document_match','legal.document_materials'];
const spec={code:'B-06-DOCUMENTS',name:'合同文稿办理',materials:[],steps:keys.map((key,i)=>({key,title:titles[i],action:actions[i],instructions:'先在原合同保存实际结果，再返回核对。',depends_on:i?[keys[i-1]]:[],optional:false,when:null,materials:[]}))};
const legacy={...spec,code:'B-06-LINKED',name:'合同履约办理',steps:['review','plan','performance','archive'].map((key,i)=>({key,title:'履约步骤 '+i,action:['legal.contract_review','legal.contract_plan','legal.contract_performance','legal.contract_archive'][i],instructions:'核对实际履约。',depends_on:i?['review','plan','performance'][i-1]?[['review','plan','performance'][i-1]]:[]:[],optional:false,when:null,materials:[]}))};
const template={id:'document-template',version:1,data:{status:'active',revision:1,definition:spec}};
const subjects=[{id,kind:'contract',label:'履约合同',code:'FULFILLMENT',status:'active'},
  {id:'document:'+id,kind:'contract_document',label:'文稿 <img src=x onerror=evil()>',code:'DOCUMENT',status:'active'},
  {id:'foreign-employee',kind:'employee',label:'其他员工',status:'active'}];
function caseRow(definition=spec,status='active',closed=false){
  return{id:caseId,version:11,progress:{handled:closed?definition.steps.length:0,total:definition.steps.length},ready_steps:closed?[]:[definition.steps[0].key],missing_materials:[],attachments:{},step_checks:Object.fromEntries(definition.steps.map(t=>[t.key,[]])),applicability:Object.fromEntries(definition.steps.map(t=>[t.key,'active'])),
    data:{title:'本次文稿核对',status,definition,template_revision:1,materials:{},history:[],binding:{id,kind:definition===legacy?'contract':'contract_document',domain:'legal',label:'测试文稿 <img src=x>',code:'DOC-01'},steps:Object.fromEntries(definition.steps.map(t=>[t.key,{status:closed?'done':'pending',due:'2026-09-25',evidence:[],history:[],result:closed?{actor:'测试本人',at:'2026-09-14T01:00:00Z',note:'对照测试原件核对。',business:{domain:'legal',observational:true}}:null}]))},
    business_check:{fingerprint:'a'.repeat(64),stale_steps:[],closed_current:closed,problems:[],stages:Object.fromEntries(definition.steps.map(t=>[t.key,{problems:[]}])),subject:definition===legacy?{id,kind:'contract',status:'active',total:4,pending:2,completed:1,waived:1}:{id,kind:'contract_document',label:'测试文稿 <img src=x>',code:'DOC-01',status:'active',stage:'finalized',finalized:closed,signed:closed,matched:closed}}};
}
class Region{
  constructor(){this.html='';this.textContent='';this.isConnected=true;this.disabled=false;this.classList={remove(){},toggle(){}};}
  insertAdjacentHTML(where,body){this.html=where==='afterbegin'?body+this.html:this.html+body;}
  querySelector(){return null;}
  remove(){this.isConnected=false;}
}
let html='',dialogTitle='',helper,form=new Region(),binding=new Region(),actionForm,uuid=0;
const sidebar=new Region(),footer=new Region(),intro=new Region(),status=new Region(),error=new Region(),scope=new Region(),note=new Region(),primary=new Region(),detail={open:true,close(){this.open=false;},scrollTop:0};
const $=selector=>({'#wf-create':form,'#wf-binding':binding,'#wf-action':actionForm,'#dialog-title':{set textContent(v){dialogTitle=v;},get textContent(){return dialogTitle;}},'#wf-action > .note-block':note,'#wf-action .note-block':note,'#wf-action button.primary':primary,'#dialog-error':error,'#detail':detail}[selector]??null);
// 办理详情 is the React page 'workflow-case'; the fake bridge writes its serialized view into the regions.
const caseView=require('./workflow_case_view.js');
const paint=view=>{const v=caseView.serialize(view);html=v.html;sidebar.html=v.sidebar;footer.html=v.footer;intro.textContent=v.intro;status.textContent=v.status;};
// Case forms are the React page 'workflow-case-form': render the description to its markup and
// expose the first note and the submit label where the assertions read them.
const paintForm=props=>{context.openDialog(dialogTitle,caseView.serializeForm(props));const target=props.id==='wf-action'?actionForm:props.id==='wf-binding'?(typeof binding==='undefined'?null:binding):null;if(target)target.dataset=Object.assign(target.dataset||{},caseView.formDataset(props));primary.textContent=props.submit||'';note.textContent=(props.notes.find(n=>n.block)||{}).text||'';};
const context={window:{ErpReact:{has:page=>['workflow-case','workflow-case-form'].includes(page),mount:(page,host,props)=>page==='workflow-case'?paint(props):paintForm(props),unmount(){}}},console,esc:escape,state:{page:'workflows',csrf:'fixture-only'},statuses:{active:'已确认'},testCheck:'<input name="synthetic">',confirmCheck:'<input name="confirmed">',realData:false,crypto:{randomUUID:()=>`workflow-doc-ui-key-${++uuid}`},$,notice:(text,error)=>notices.push({text,error}),showLogin:()=>notices.push({text:'需要重新登录'}),refresh:async()=>{},LegalUI:{openFromReminder:async(...args)=>nativeOpens.push(args)},
  Blob,URL:{createObjectURL:()=> 'blob:synthetic-only',revokeObjectURL(){}},setTimeout(){},
  FormData:class{constructor(f){this.values=f.values||{};}get(k){return this.values[k]??null;}has(k){return Object.hasOwn(this.values,k);}},
  document:{addEventListener:(name,fn)=>(handlers[name]??=[]).push(fn),body:{append(){}},createElement:()=>({click(){downloads.push(this.download);},remove(){}}),
    querySelector:selector=>({'.wf-case-intro > p:last-child':intro,'.wf-case-intro .status':status,'.wf-materials':sidebar,'#dialog-body > .form-footer':footer,'#content > p:last-child':scope}[selector]??null),querySelectorAll:()=>[]},
  openDialog:(title,body)=>{dialogTitle=title;html=body;sidebar.html='';footer.html='';note.textContent='';primary.textContent='';if(body.includes('id="wf-action"')){actionForm=new Region();actionForm.id='wf-action';actionForm.dataset={action:'complete_step',step:'review'};actionForm.values={note:'对照完整测试原件核对。',evidence:'本次测试原件与核对说明。',confirmed:'on'};}},
  api:async(url,body)=>{reads.push(url);if(body){writes.push({url,body});throw new Error('unexpected mocked business write');}
    if(url.endsWith('/subjects')){if(scenario==='newcase-domain-change'||scenario==='rebind-domain-change')helper.s.domain='people';if(scenario==='newcase-template-change')helper.s.template={...template,id:'another-template'};if(scenario==='newcase-closed')helper.s.detailGeneration++;if(scenario==='rebind-navigation')helper.s.case={...helper.s.case,id:'another-case'};return subjects;}
    if(url.endsWith('/closeout'))return{available:true,archive_supported:true,archive_ready:helper.s.case.business_check.closed_current,blockers:[],open_feedback_count:0};
    if(url.endsWith('/incidents'))return[];if(url.includes('/cases/'))return helper.s.case;
    throw new Error('Unexpected mocked read '+url);},
  fetch:async()=>{if(scenario==='archive-network')throw new Error('SECRET_INTERNAL_STACK token=not-for-display');if(scenario==='archive-refused')return{ok:false,status:409,json:async()=>({detail:'内部失败 SECRET_INTERNAL_STACK token=not-for-display'})};return{ok:true,status:200,blob:async()=>new Blob(['synthetic document workflow packet'])};}
};
const source=fs.readFileSync(path.resolve(process.argv[3]),'utf8');
const anchor='  function sharedAPI(){';
assert.equal(source.split(anchor).length,2,'Unique actual-module export anchor required');
vm.createContext(context);
vm.runInContext(source.replace(anchor,'  globalThis.actualWorkflowHelpers={s,matchingSubjects,subjectSelect,newCaseProps,startDetail,bindingForm,caseView,showCaseBase,caseAction};\n'+anchor)+'\nglobalThis.ui=WorkflowUI;',context);
helper=context.actualWorkflowHelpers;helper.s.domain='legal';helper.s.template=template;helper.s.case=caseRow();
const rendered=()=>html+sidebar.html+footer.html+intro.textContent+note.textContent;
async function click(action){const button={dataset:{wf:action,value:''},disabled:false,isConnected:true,textContent:'',closest:()=>null};for(const handler of handlers.click)await handler({target:{closest:selector=>selector==='button[data-wf]'?button:null}});assert.equal(button.disabled,false);return button;}
async function show(){assert.equal(await helper.showCaseBase(helper.s.case.id),true);}
// Actual-controller tests; the inherited DOM/API are explicit test doubles.
const reviewKeys=['intake','opinions','revisions','final'];
const reviewTitles=['核对合同内容与原件','核对逐项审阅意见','核对版本修订结果','核对本人定稿'];
const reviewSpec={code:'B-05-LINKED',name:'合同审查与定稿核对',materials:[],steps:reviewKeys.map((key,i)=>({key,title:reviewTitles[i],action:'legal.review_'+key,instructions:'对照原合同已保存的事实核对。',depends_on:i?[reviewKeys[i-1]]:[],optional:false,when:null,materials:[]}))};
const reviewTemplate={id:'review-template',version:1,data:{status:'active',revision:1,definition:reviewSpec}};
subjects.push({id:'review:'+id,kind:'contract_review',label:'审查合同 <img src=x onerror=evil()>',code:'REVIEW',status:'active'});
function reviewCase(status='active',closed=false){
  const row=caseRow(reviewSpec,status,closed);
  row.data.title='测试合同审查';row.data.binding.kind='contract_review';
  row.business_check.subject={id,kind:'contract_review',label:row.data.binding.label,code:'REVIEW',status:'active',finalized:closed};
  return row;
}
const originalDialog=context.openDialog;
context.openDialog=(title,body)=>{
  originalDialog(title,body);
  if(body.includes('id="wf-create"')){form=new Region();form.id='wf-create';form.values={title:'测试审查',subject_id:'review:'+id,synthetic:'on'};}
  if(body.includes('id="wf-binding"')){binding=new Region();binding.id='wf-binding';binding.values={subject_id:'review:'+id,reason:'测试本人核对改绑',confirmed:'on'};}
  if(body.includes('id="wf-action"'))actionForm.dataset.step=body.match(/data-step="([^"]+)"/)?.[1]||'intake';
};
helper.s.template=reviewTemplate;helper.s.templates=[reviewTemplate];helper.s.case=reviewCase();
(async()=>{
  if(['review-choice','custom-review-choice','document-control','fulfillment-control'].includes(scenario)){
    const selected=scenario==='document-control'?spec:scenario==='fulfillment-control'?legacy:scenario==='custom-review-choice'?{...reviewSpec,code:'LOCAL-REVIEW'}:reviewSpec;
    const kind=scenario==='document-control'?'contract_document':scenario==='fulfillment-control'?'contract':'contract_review';
    const rows=helper.matchingSubjects(subjects,selected);assert.equal(rows.length,1);assert.equal(rows[0].kind,kind);
    const choice=helper.subjectSelect(rows,'',selected);assert(!choice.includes('<img'));
    if(kind==='contract_review'){assert(choice.includes('review:'+id));assert(choice.includes('审查'));assert(choice.includes('&lt;img'));assert(!choice.includes('履约合同'));}
  }else if(scenario.startsWith('newcase')){
    // The new-case form is the React page workflow-new-case; the host hands it these props.
    helper.s.template=reviewTemplate;const result=await helper.newCaseProps(reviewTemplate,helper.startDetail());
    if(scenario==='newcase'){const text=JSON.stringify(result);assert(result.subject.options.some(o=>o.value==='review:'+id));assert(result.note.includes('四步'));assert(!result.note.includes('五步'));assert(result.note.includes('不会替你定稿'));assert(!text.includes('FULFILLMENT'));assert.equal(result.documentCheck.templateId,reviewTemplate.id);}
    else assert.equal(result,null);
  }else if(scenario==='rebind'||scenario==='rebind-domain-change'||scenario==='rebind-navigation'){
    await click('binding');
    if(scenario==='rebind'){assert(html.includes(`value="review:${id}" selected`));assert(!html.includes('FULFILLMENT'));assert(html.includes('四步'));assert(html.includes('旧核对记录继续保留'));assert(!html.includes('五步'));}
    else assert.equal(html,'');
  }else if(scenario==='step-confirm'||scenario.startsWith('command-')){
    helper.caseAction('complete_step','intake');
    assert.equal(primary.textContent,'确认已核对');assert(note.textContent.includes('审查'));assert(note.textContent.includes('不会替你定稿'));
    if(scenario.startsWith('command-')){
      if(scenario==='command-case-change')helper.s.case={...helper.s.case,id:'foreign-case'};
      if(scenario==='command-source-change')helper.s.case.business_check={...helper.s.case.business_check,fingerprint:'b'.repeat(64)};
      if(scenario==='command-domain-change')helper.s.domain='people';
      if(scenario==='command-version-change')helper.s.case.version++;
      for(const handler of handlers.submit)await handler({target:actionForm,submitter:primary,preventDefault(){}});
      assert.equal(writes.length,0);assert(notices.some(item=>item.error&&/重新打开|重新核对/.test(item.text)));
    }
  }else if(scenario==='rebind-submit-source-change'){
    await click('binding');helper.s.case.business_check={...helper.s.case.business_check,fingerprint:'b'.repeat(64)};
    for(const handler of handlers.submit)await handler({target:binding,submitter:primary,preventDefault(){}});
    assert.equal(writes.length,0);assert(notices.some(item=>item.error&&/重新打开|重新核对/.test(item.text)));
  }else if(scenario==='original-entry'){
    await click('legal-source');assert.equal(nativeOpens.length,1);assert.equal(nativeOpens[0][0],id);assert.equal(nativeOpens[0][1].id,caseId);
  }else if(['review-detail','review-closed','review-stale'].includes(scenario)){
    helper.s.case=reviewCase(scenario==='review-detail'?'active':'completed',scenario!=='review-detail');
    if(scenario==='review-stale'){helper.s.case.business_check.closed_current=false;helper.s.case.business_check.stale_steps=['final'];}
    await show();const output=rendered();assert(output.includes('合同审查与定稿'));assert(output.includes('打开原合同'));
    assert(!output.includes('合同实际履约'));assert(!output.includes('共 0 项'));assert(!output.includes('下载文稿交接资料'));
    assert(!output.includes('<img'));assert(!output.includes('a'.repeat(64)));
    if(scenario==='review-closed'){
      assert(footer.html.includes('下载审查资料包'));assert(sidebar.html.includes('四步核对记录'));
      assert(!sidebar.html.includes('履约原件'));assert(!sidebar.html.includes('已签文件'));
    }else assert(!footer.html.includes('data-wf="case-archive"'));
    if(scenario==='review-stale')assert(output.includes('重新核对'));
    let position=-1;for(const title of reviewTitles){const next=html.indexOf(title,position+1);assert(next>position);position=next;}
  }else if(scenario.startsWith('archive-')){
    helper.s.case=reviewCase('completed',true);const button=await click('case-archive');
    assert.equal(button.textContent,'下载审查资料包');
    if(scenario==='archive-download'){
      assert.equal(downloads.length,1);assert(downloads[0].startsWith('审查资料-'));
      assert(notices.some(n=>n.text.includes('审查资料包已下载')&&n.text.includes('签署')));
    }else{
      assert.equal(downloads.length,0);assert(notices.some(n=>n.error&&n.text.includes('审查')));
      assert(!notices.some(n=>/SECRET_INTERNAL|token=/.test(n.text)));
    }
  }else if(scenario==='scope-copy'){
    // The list's scope note moved to the React page 'workflows' (frontend/src/pages/WorkflowWorkspace.tsx, scopeHint).
    const page=fs.readFileSync(path.resolve(path.dirname(process.argv[3]),'../frontend/src/pages/WorkflowWorkspace.tsx'),'utf8');
    const legal=page.match(/if \(domain === 'legal'\) return '([^']*)'/);assert(legal,'Legal scope note required');
    assert(legal[1].includes('审查'));assert(legal[1].includes('履约'));
  }else throw new Error('Unknown review UI scenario: '+scenario);
  assert.equal(writes.length,0,'Read/navigation or stale forms must not send a mutation');
  console.log(JSON.stringify({actual_module:true,scenario,real_network_calls:0,browser_dom_or_visual_acceptance:false,source:process.argv[3],mocked_reads:reads.length}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
