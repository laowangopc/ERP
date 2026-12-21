'use strict';
// 流程中心 is drawn by React pages (frontend/src/pages/OfficeWorkflows.tsx): the source list in
// #content and the source, case, conversation, reports and form pages in #dialog-body. This
// module reads, guards, builds every text and sends every write. Buttons keep data-of and forms
// keep their office-flow-* ids. React renders after mount returns, so each form's context
// (flow, origin, reminder…) is kept in `contexts` by form id instead of on the form element.
const OfficeWorkflowUI=(()=>{
  const base='/api/erp/office/workflows';
  const kinds={reimbursement:'报销',purchase:'采购'},states={active:'核对中',paused:'已暂停',cancelled:'已取消',completed:'核对已结束',pending:'待核对',done:'已记录核对',skipped:'已跳过'};
  const actionNames={complete_step:'登记本步核对',reopen_step:'退回本步重核',pause:'暂停核对',resume:'恢复核对',cancel:'取消本流程',close:'核对结案',reopen:'重新核对'};
  let generation=0,dialogs=0,kind='reimbursement',query='',cursor='',origin=null,selected=null,caseData=null;
  const contexts={};
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const dialogPages=['office-flow-source','office-flow-case','office-flow-reports','office-flow-conversation','office-flow-form'];
  function mount(page,host,props){
    if(!host)return false;
    if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}
    react().mount(page,host,props);return true;
  }
  function show(title,page,props){openDialog(title,'','office-flow');return mount(page,$('#dialog-body'),props);}
  const of=(label,action,extra={})=>({label,of:action,...extra});
  const area=(label,name,maxLength=1000)=>({kind:'textarea',label,name,maxLength});
  const who=identity=>identity?.display_name;
  const path=flow=>base+'/'+flow.kind+'/cases/'+flow.id;
  function capture(){const n=++dialogs,csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;return ()=>n===dialogs&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;}
  const reportCard=report=>({meta:`${report.meta.created_at} · ${report.meta.actor.display_name} · ${report.meta.reason}`,
    files:{xlsx:report.files.xlsx.url,html:report.files.html.url,md:report.files.md.url,json:report.files.json.url}});
  async function render(){
    const n=++generation,csrf=state.csrf,nav=state.navigationGeneration;
    const valid=()=>n===generation&&csrf===state.csrf&&nav===state.navigationGeneration&&state.page==='office-workflows';
    heading('流程中心','围绕一个业务对象管理审批、提醒、会话和处理轨迹。','');
    const list=(state,result={items:[],next:null})=>mount('office-workflows',$('#content'),{state,kind,query,next:result.next||null,
      kinds:Object.entries(kinds).map(([value,label])=>({value,label})),
      rows:result.items.map(row=>({id:row.id,kind:row.kind,label:row.code+' · '+row.title,owner:String(row.owner.display_name??''),amount:String(row.amount??'')}))});
    list('loading');
    try{
      const result=await api('/api/erp/office/applications?'+new URLSearchParams({kind,q:query,...(cursor?{before:cursor}:{})}),undefined,{},valid);if(!valid())return;
      list('ready',result);
    }catch(error){if(valid())notice(error.message,true);}
  }
  async function openForSource(k,id,workItem=null,before=''){
    if(!Object.hasOwn(kinds,k))return;
    const valid=capture();
    const [cases,templates]=await Promise.all([api(base+'/'+k+'/sources/'+encodeURIComponent(id)+'/cases?'+new URLSearchParams(before?{before}:{}),undefined,{},valid),api(base+'/'+k+'/templates',undefined,{},valid)]);
    if(!valid())return;origin={kind:k,id,workItem,source:cases.source,templates};selected=null;
    const active=templates.items.filter(row=>row.status==='active');
    contexts['office-flow-create']=origin;
    show(cases.source.code+' · 流程、提醒与助手','office-flow-source',{source:`原单：${cases.source.title} · ${cases.source.amount} 元`,
      cases:cases.items.map(row=>({id:row.id,title:row.title,meta:`${states[row.status]} · ${row.created_at}`})),next:cases.next||null,
      create:cases.can_manage?{title:'核对'+cases.source.title,testCheck:testCheck!=='',templates:active.map(row=>({value:row.id,label:`${row.definition.name} · 第 ${row.revision} 版`}))}:null,
      templates:templates.can_manage?templates.items.map(row=>({label:`${row.definition.name} · 第 ${row.revision} 版 · ${{draft:'草稿',active:'已启用',retired:'已停用'}[row.status]}`,
        buttons:row.status==='draft'?[of('核对并启用','template',{action:'publish',id:row.id})]:row.status==='active'?[of('记录模板复核','template',{action:'review',id:row.id}),of('停用','template',{action:'retire',id:row.id})]:[]})):null});
  }
  async function openCase(k,id){
    if(!Object.hasOwn(kinds,k))return;
    const valid=capture(),root=base+'/'+k+'/cases/'+encodeURIComponent(id);
    const [flow,reminders,conversations,reports]=await Promise.all([api(root,undefined,{},valid),api(root+'/reminders',undefined,{},valid),api(root+'/conversations',undefined,{},valid),api(root+'/reports',undefined,{},valid)]);
    if(!valid())return;selected=flow;
    selected._reminders=reminders.items;caseData={reminders,conversations,reports};paintCase();
  }
  function paintCase(){
    const flow=selected,{reminders,conversations,reports}=caseData;
    const actions=flow.status==='active'?['pause','cancel','close']:flow.status==='paused'?['resume','cancel']:['reopen'];
    contexts['office-flow-conversation-start']={flow};contexts['office-flow-report']={flow};
    show(flow.title,'office-flow-case',{
      summary:`${states[flow.status]} · 已记录 ${flow.progress.handled}/${flow.progress.total} 步；原单 ${flow.source.code} · ${flow.source.amount} 元`,
      recheck:!!flow.binding_needs_recheck,
      actions:[of('原单办理与报告','native'),...(flow.can_manage?[...actions.map(action=>of(actionNames[action],'action',{action})),...(flow.status==='active'?[of('重核原单版本并保留旧确认','recheck')]:[])]:[]),
        ...(origin?.workItem?[of('关联到当前工作项','link',{disabled:!!flow.binding_needs_recheck})]:[])],
      steps:flow.definition.steps.map(step=>{const st=flow.steps[step.key],result=st.result;return {key:step.key,title:step.title,status:states[st.status],due:String(st.due??''),
        checks:flow.step_checks[step.key],result:result?`${who(result.actor_identity)||'业务处理人'} · ${result.at} · ${result.note}`:null,
        history:st.history.map(old=>`${states[old.status]} · ${old.result?.note||''} · ${old.reason||''}`),
        button:flow.can_manage&&flow.status==='active'?(st.status==='pending'?of('登记本步核对','action',{action:'complete_step',step:step.key}):of('退回重核','action',{action:'reopen_step',step:step.key})):null};}),
      history:flow.history.map(event=>`${event.at} · ${who(event.actor_identity)||'业务处理人'} · ${actionNames[event.action]||'原单版本核对'} · ${event.note||event.reason||''}`),
      scanner:reminders.scanner.last_scan||'尚未扫描',
      reminders:reminders.items.map(row=>({id:row.id,title:`${row.data.title} · ${{scheduled:'待到提醒时间',open:'待跟进',closed:'已关闭',snoozed:'已延期',suspended:'已暂停',source_missing:'来源待核对'}[row.data.status]||'待核对'} · ${row.data.due}`,
        next:row.data.next_action||'请查看本流程的当前步骤。',
        buttons:reminders.can_manage&&['open','snoozed'].includes(row.data.status)?['read','followup','snooze',...(row.data.status==='snoozed'?['resume']:[])].map(action=>of({read:'标记已读',followup:'登记跟进',snooze:'稍后提醒',resume:'恢复提醒'}[action],'reminder',{id:row.id,action})):[],
        history:(row.data.history||[]).map(event=>`${event.at} · ${who(event.actor_identity)||(event.actor==='system'?'系统':'业务处理人')} · ${event.note||'按原流程状态更新'}`)})),
      conversations:conversationList(conversations),testCheck:testCheck!=='',reports:reports.items.map(reportCard),reportsNext:reports.next||null});
  }
  const conversationList=value=>({rows:value.items.map(row=>({id:row.id,text:`${row.turn_count} 轮 · ${row.last_at||'尚未提问'}`})),next:value.next||null});
  async function openConversation(id){
    const flow=selected;if(!flow)return;const valid=capture();
    const conversation=await api(path(flow)+'/conversations/'+encodeURIComponent(id),undefined,{},valid);if(!valid())return;
    const mine=conversation.data.office_owner.actor===state.identity.username;
    contexts['office-flow-conversation-turn']={conversation,flow};
    show(flow.title+' · 本地核对会话','office-flow-conversation',{boundary:conversation.data_boundary,mine,testCheck:testCheck!=='',
      turns:conversation.data.turns.map(turn=>({question:turn.question,answer:turn.answer,recheck:!!turn.needs_recheck,historical:!!turn.historical_only,
        nextSteps:turn.next_steps,evidence:turn.evidence.map(item=>item.label)}))});
  }
  const form=(title,id,context,props)=>{contexts[id]=context;show(title,'office-flow-form',{id,lead:null,confirm:true,primary:false,...props});};
  function actionForm(action,step){
    const flow=selected;if(!flow)return;
    form(actionNames[action],'office-flow-action',{flow,action,step:step||null},{primary:true,submit:'保存核对记录',
      fields:[area('核对结果或调整原因','note'),...(action==='complete_step'?[area('对照原单的核对依据','evidence',2000)]:[])]});
  }
  function recheckForm(){
    const flow=selected;
    form('重新核对同一张原单的当前版本','office-flow-recheck',{flow},{lead:'将核对原单当前版本，并将原步骤确认移入历史，重新核对各步骤。不能将流程换到另一张原单。',
      fields:[area('重核原因','reason')],submit:'保留旧确认并重新核对'});
  }
  function templateForm(action,id){
    const target=origin.templates.items.find(row=>row.id===id);
    form(action==='prepare'?'准备标准观察模板':{publish:'核对并启用模板',retire:'停用观察模板',review:'登记模板复核'}[action],'office-flow-template',{origin,action,target},
      {fields:[area('操作说明','note')],submit:'保存模板记录'});
  }
  function reminderForm(id,action){
    const flow=selected,row=flow._reminders.find(item=>item.id===id);if(!row)return;
    form('提醒跟进','office-flow-reminder',{flow,reminder:row,action},{confirm:false,submit:'保存提醒记录',
      fields:[area('跟进或调整说明','note'),...(action==='snooze'?[{kind:'input',label:'再次提醒日期',name:'until',type:'date',required:true}]:[])]});
  }
  async function linkForm(){
    const flow=selected,valid=capture();if(!origin?.workItem)return;
    const row=await api('/api/erp/office/work-items/'+origin.workItem.id,undefined,{},valid);if(!valid())return;
    form('关联到工作项','office-flow-link',{flow,workItem:row},{lead:`工作项：${row.data.title}；将关联到 ${flow.source.code} 和当前流程。旧原单及流程关系保留。`,
      fields:[area('关联原因','reason')],submit:'保存工作项关联'});
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-of]');if(!button)return;event.preventDefault();const csrf=state.csrf,nav=state.navigationGeneration;
    try{
      const action=button.dataset.of;
      if(action==='source')await openForSource(button.dataset.kind,button.dataset.id);
      else if(action==='case')await openCase(origin.kind,button.dataset.id);
      else if(action==='refresh'&&selected)await openCase(selected.kind,selected.id);
      else if(action==='native'&&selected)await OfficeUI.openCase(selected.kind,selected.source.id);
      else if(action==='prepare')templateForm('prepare');
      else if(action==='template')templateForm(button.dataset.action,button.dataset.id);
      else if(action==='action')actionForm(button.dataset.action,button.dataset.step);
      else if(action==='recheck')recheckForm();
      else if(action==='reminder')reminderForm(button.dataset.id,button.dataset.action);
      else if(action==='conversation')await openConversation(button.dataset.id);
      else if(action==='link')await linkForm();
      else if(action==='more-cases'||action==='latest-cases')await openForSource(origin.kind,origin.id,origin.workItem,action==='more-cases'?button.dataset.cursor:'');
      else if(action==='more-conversations'){
        const valid=capture();const value=await api(path(selected)+'/conversations?before='+encodeURIComponent(button.dataset.cursor),undefined,{},valid);if(valid()){caseData={...caseData,conversations:value};paintCase();}
      }else if(action==='more-reports'){
        const valid=capture(),value=await api(path(selected)+'/reports?before='+encodeURIComponent(button.dataset.cursor),undefined,{},valid);if(valid())show('本流程历史报告','office-flow-reports',{reports:value.items.map(reportCard),next:value.next||null});
      }else if(action==='reset'){query='';cursor='';await render();}
      else if(action==='next'){cursor=button.dataset.cursor;await render();}
    }catch(error){if(csrf===state.csrf&&nav===state.navigationGeneration)notice(error.message,true);}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!form.id.startsWith('office-flow-'))return;event.preventDefault();if(form._busy)return;
    const data=new FormData(form),csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const valid=()=>form.isConnected&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;
    const button=event.submitter;form._busy=true;if(button)button.disabled=true;
    try{
      if(form.id==='office-flow-search'){kind=data.get('kind');query=data.get('q');cursor='';await render();return;}
      form._key ||= crypto.randomUUID();const ctx=contexts[form.id]||{};let url,body={key:form._key},flow=ctx.flow;
      if(['office-flow-create','office-flow-conversation-start','office-flow-conversation-turn','office-flow-report'].includes(form.id)){
        if(!realData&&!data.has('synthetic'))throw new Error('请确认只使用测试资料。');body.synthetic=!realData;
      }
      if(form.id==='office-flow-template'){
        const context=ctx.origin,target=ctx.target;
        if(!data.has('confirmed'))throw new Error('请先核对并确认本次模板操作。');body.note=data.get('note');body.confirmed=true;
        if(ctx.action==='prepare'){url=base+'/'+context.kind+'/templates';body.previous_id=context.templates.items.find(row=>row.status==='active'||row.status==='retired')?.id||null;}
        else{url=base+'/'+context.kind+'/templates/'+target.id+'/action';body.version=target.version;body.action=ctx.action;}
        const result=await api(url,body,{},valid);if(!valid()||!result)return;delete form._key;await openForSource(context.kind,context.id,context.workItem);notice('模板操作已保存。');return;
      }else if(form.id==='office-flow-create'){
        const context=ctx,source=context.source;
        url=base+'/'+context.kind+'/cases';Object.assign(body,{template_id:data.get('template_id'),title:data.get('title'),source:{kind:context.kind,id:source.id,version:source.version,source_fingerprint:source.source_fingerprint},confirmed:data.has('confirmed')});
        const result=await api(url,body,{},valid);if(!valid()||!result)return;delete form._key;await openCase(context.kind,result.id);notice('流程已建立；可在此核对，或另行关联到工作项。');return;
      }else if(form.id==='office-flow-action'){
        url=path(flow)+'/action';Object.assign(body,{version:flow.version,action:ctx.action,step:ctx.step,note:data.get('note'),confirmed:data.has('confirmed'),source_fingerprint:flow.source_fingerprint,evidence:ctx.action==='complete_step'?[{kind:'manual',description:data.get('evidence')}]:[]});
      }else if(form.id==='office-flow-recheck'){
        url=path(flow)+'/recheck';Object.assign(body,{version:flow.version,source_version:flow.source.version,source_fingerprint:flow.source.source_fingerprint,reason:data.get('reason'),confirmed:data.has('confirmed')});
      }else if(form.id==='office-flow-reminder'){
        url=path(flow)+'/reminders/'+ctx.reminder.id;Object.assign(body,{version:ctx.reminder.version,action:ctx.action,note:data.get('note'),until:data.get('until')||null});
      }else if(form.id==='office-flow-conversation-start')url=path(flow)+'/conversations';
      else if(form.id==='office-flow-conversation-turn'){
        url=path(flow)+'/conversations/'+ctx.conversation.id+'/turns';Object.assign(body,{version:ctx.conversation.version,question:data.get('question'),focus:data.get('focus')||null});
      }else if(form.id==='office-flow-report'){
        url=path(flow)+'/reports';Object.assign(body,{version:flow.version,expected_fingerprint:flow.fingerprint,reason:data.get('reason')});
      }else if(form.id==='office-flow-link'){
        if(!data.has('confirmed'))throw new Error('请先确认工作项关联调整。');
        url='/api/erp/office/work-items/'+ctx.workItem.id+'/links';Object.assign(body,{version:ctx.workItem.version,reason:data.get('reason'),business_source:{kind:flow.kind,id:flow.source.id,version:flow.source.version,source_fingerprint:flow.source.source_fingerprint},workflow:{domain:flow.kind==='reimbursement'?'finance':'admin',case_id:flow.id}});
      }else return;
      const result=await api(url,body,{},valid);if(!valid()||!result)return;delete form._key;
      if(form.id==='office-flow-conversation-start'||form.id==='office-flow-conversation-turn')await openConversation(result.id);
      else if(form.id==='office-flow-link'){await OfficeWorkUI.open(result.id);notice('工作项关联已保存，旧关系继续保留。');}
      else{await openCase(flow.kind,flow.id);notice(form.id==='office-flow-report'?'已保存新的流程报告，历史报告继续保留。':'已保存核对或提醒记录。');}
    }catch(error){if(valid())notice(error.message,true);}finally{form._busy=false;if(button?.isConnected)button.disabled=false;}
  });
  async function fromWorkItem(row){
    const source=row.data.links.business_source;if(!source?.available)throw new Error('请先核对当前可查看的原单关联。');
    origin={kind:source.kind,id:source.id,workItem:row};const flow=row.data.links.workflow;
    if(flow?.available)await openCase(source.kind,flow.case_id);else await openForSource(source.kind,source.id,row);
  }
  function leave(){generation++;dialogs++;selected=null;origin=null;caseData=null;for(const id of Object.keys(contexts))delete contexts[id];react()?.unmount('office-workflows');}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)dialogPages.forEach(page=>react()?.unmount(page));},true);
  return {render,leave,openForSource,openCase,fromWorkItem};
})();
window.OfficeWorkflowUI=OfficeWorkflowUI;
