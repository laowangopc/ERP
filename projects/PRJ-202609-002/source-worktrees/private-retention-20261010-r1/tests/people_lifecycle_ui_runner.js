'use strict';
// Instrument only exports in a test VM; execute the actual ordinary web source.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const [sourcePath,kind,scenario]=process.argv.slice(2),source=fs.readFileSync(sourcePath,'utf8');
const anchor='  function sharedAPI(){';assert.equal(source.split(anchor).length,2);
const handlers={},reads=[],opens=[],dialogs=[];
const state={page:'workflows',csrf:'SYNTHETIC',navigationGeneration:0,dialogGeneration:0};
const detail={open:true,close(){this.open=false;}};
const region=()=>({html:'',textContent:'',isConnected:true,insertAdjacentHTML(where,value){this.html+=value;},querySelector(){return null;}});
const intro=region(),sidebar=region(),footer=region(),note=region(),primary=region(),title=region(),form=region();
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const rows=['probation','assignment','labor'].map(k=>({id:k+':synthetic-native',kind:'people_lifecycle',lifecycle_kind:k,
  label:'合成员工 <svg>',code:'SYNTH',status_label:'待核对'}));
const context={console,state,esc:escape,realData:false,confirmCheck:'<input name="confirmed" type="checkbox">',testCheck:'',statuses:{},
  crypto:{randomUUID:()=> 'synthetic-command'},structuredClone,Blob,URL,setTimeout,
  $:selector=>({'#detail':detail,'#workspace':{hidden:false},'#wf-action':form,'#wf-create':form,'#dialog-title':title,
    '#wf-action > .note-block':note,'#wf-action .note-block':note,'#wf-action button.primary':primary}[selector]||null),
  document:{addEventListener:(name,fn)=>(handlers[name]??=[]).push(fn),
    querySelector:selector=>({'.wf-case-intro > p:last-child':intro,'.wf-materials':sidebar,'#dialog-body > .form-footer':footer}[selector]||null),
    querySelectorAll:()=>[]},
  api:async(url,body)=>{reads.push(url);assert.equal(body,undefined);assert.equal(url,'/api/workflows/people/lifecycle-subjects');return rows;},
  fetch:async()=>{throw Error('No native writes are allowed during a renderer contract.');},
  EmploymentUI:{openFromReminder:async id=>opens.push({kind:'employment',id})},
  LaborContractUI:{open:async id=>opens.push({kind:'labor',id})},
  refresh:async()=>{},notice(){},showLogin(){},heading(){},
  openDialog(dialogTitle,html){dialogs.push({title:dialogTitle,html});form.html=html;},
  // Case forms are the React page 'workflow-case-form': render its description to the page's markup
  // and expose the dialog title, first note and submit label where the assertions read them.
  window:{ErpReact:{has:page=>page==='workflow-case-form',unmount(){},mount(page,host,props){
    const last=dialogs[dialogs.length-1];last.html=form.html=require('./workflow_case_view.js').serializeForm(props);
    title.textContent=last.title;primary.textContent=props.submit||'';note.textContent=(props.notes.find(n=>n.block)||{}).text||'';}}}}
vm.createContext(context);
vm.runInContext(source.replace(anchor,'  globalThis.lifeHelpers={s,caseView,caseAction,matchingSubjects,subjectSelect,newCaseProps,lifecycleHistoryTitle,lifecycleOriginalView};\n'+anchor),context);
const helper=context.lifeHelpers;
// 办理详情 is the React page 'workflow-case': serialize its view the way the page renders it.
const paintCase=()=>{const v=require('./workflow_case_view.js').serialize(helper.caseView());sidebar.html=v.sidebar;footer.html=v.footer;intro.textContent=v.intro;};
const spec={code:'B-08-'+kind.toUpperCase(),materials:[],steps:['prepare','decision','effective','follow'].map(key=>({
  key,title:'合成人力核对 '+key,action:'people.lifecycle_'+key}))};
const steps=Object.fromEntries(spec.steps.map(step=>[step.key,{status:'pending',result:null,history:[]}]))
helper.s.domain='people';helper.s.template={id:'synthetic-template',version:1,data:{definition:spec}};
helper.s.case={id:'synthetic-people-case',version:1,progress:{handled:0,total:4},ready_steps:[],missing_materials:[],attachments:{},
  business_check:{stale_steps:[],stages:{},closed_current:false,subject:{employee_id:'synthetic-employee',label:'合成员工 <svg>',code:'SYNTH'}},
  data:{status:'active',definition:spec,steps,binding:{id:'synthetic-native',kind:'people_lifecycle',subtype:kind,
    selection:kind+':synthetic-native',label:'合成员工 <svg>',code:'SYNTH'}}};
helper.s.closeout={archive_ready:false,unresolved_incident_count:0};
(async()=>{
  if(scenario==='selector'){
    const selected=helper.matchingSubjects([...rows,{id:'plain',kind:'employee'}],spec);
    assert.deepEqual(Array.from(selected,row=>row.lifecycle_kind),[kind]);
    const html=helper.subjectSelect(selected,'',spec);
    assert(html.includes('请选择本次人力办理事项'));assert(html.includes('合成员工 &lt;svg&gt;'));assert(!html.includes('<svg>'));assert(!html.includes('原生'));
  }else if(scenario==='create'){
    // The new-case form is the React page workflow-new-case; the host hands it these props.
    const result=await helper.newCaseProps(helper.s.template);assert.deepEqual(reads,['/api/workflows/people/lifecycle-subjects']);
    const values=result.subject.options.map(option=>option.value);
    assert(values.includes(kind+':synthetic-native'));
    for(const other of ['probation','assignment','labor'].filter(k=>k!==kind))assert(!values.some(value=>value.startsWith(other+':')));
    assert(result.note.includes('不批准转正'));assert(result.note.includes('不修改岗位'));assert(result.note.includes('不签署合同'));
    assert(!result.note.includes('本流程会更新所选对象'));
  }else if(scenario==='sidebar'){
    paintCase();assert(sidebar.html.includes('人力办理与原件'));
    assert(sidebar.html.includes('data-wf="people-lifecycle-source"'));assert(sidebar.html.includes('不批准转正'));
    assert(sidebar.html.includes('当前选择'));assert(!sidebar.html.includes('完整归档包'));
  }else if(scenario==='closed'){
    helper.s.case.data.status='completed';helper.s.case.business_check.closed_current=true;
    paintCase();assert.equal((footer.html.match(/data-wf="case-archive"/g)||[]).length,1);
    assert(!sidebar.html.includes('银行原文件'));assert(!sidebar.html.includes('关联财务记录'));assert(!footer.html.includes('完整归档包'));
    assert(sidebar.html.includes('历次核对时的留存原件'));
  }else if(scenario==='history'){
    helper.s.case.data.steps.prepare.result={business:{domain:'people',observational:true}};
    paintCase();assert(sidebar.html.includes('data-wf="lifecycle-history"'));assert(!sidebar.html.includes('data-wf="people-history"'));
    assert(sidebar.html.includes('旧版本未留存的原件不会用今天的资料补填'));
  }else if(scenario==='history-titles'){
    const title=kind==='labor'?'核对续签登记结果':'核对生效结果';
    const observation={data:{step:'effective',receipt:{action:'people.lifecycle_effective',snapshot:{kind}}}};
    const history={case_record:{data:{definition:{steps:[{key:'effective',title}]}}}};
    assert.equal(helper.lifecycleHistoryTitle(history,observation),title);
    if(kind==='labor')assert.equal(helper.lifecycleHistoryTitle({},observation),'核对续签登记结果');
  }else if(scenario==='original-labels'){
    const native={kind,labor:[{data:{legal:{id:'old'}}},{data:{legal:{id:'new'}}}]};
    const old=helper.lifecycleOriginalView(native,{source_domain:kind==='labor'?'legal':'people',owner_id:'old',filename:'测试依据.txt'},0);
    const newer=helper.lifecycleOriginalView(native,{source_domain:kind==='labor'?'legal':'people',owner_id:'new',filename:'测试依据.txt'},1);
    assert.notEqual(old.filename,newer.filename);
    assert(old.label.includes('测试依据.txt'));assert(newer.label.includes('测试依据.txt'));
    if(kind==='labor'){assert(old.label.startsWith('前份合同依据'));assert(newer.label.startsWith('续签合同依据'));}
  }else if(scenario==='confirm'){
    helper.caseAction('complete_step','decision');assert.equal(title.textContent,'核对实际业务结果');
    assert.equal(primary.textContent,'确认已核对');assert(note.textContent.includes('核对依据'));assert(!note.textContent.includes('更新员工'));
  }else if(scenario==='source'){
    const button={dataset:{wf:'people-lifecycle-source'},disabled:false,isConnected:true};
    for(const callback of handlers.click)await callback({target:{closest:selector=>selector==='button[data-wf]'?button:null}});
    assert.deepEqual(opens,[{kind:kind==='labor'?'labor':'employment',id:'synthetic-employee'}]);
  }else throw Error('Unknown scenario');
  console.log(JSON.stringify({kind,scenario,result:'PASS',native_writes:0,not_a_browser:true,api_reads:reads,native_opens:opens}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
