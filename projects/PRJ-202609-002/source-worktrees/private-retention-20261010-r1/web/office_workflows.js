'use strict';
const OfficeWorkflowUI=(()=>{
  const base='/api/erp/office/workflows';
  const kinds={reimbursement:'报销',purchase:'采购'},states={active:'核对中',paused:'已暂停',cancelled:'已取消',completed:'核对已结束',pending:'待核对',done:'已记录核对',skipped:'已跳过'};
  const actionNames={complete_step:'登记本步核对',reopen_step:'退回本步重核',pause:'暂停核对',resume:'恢复核对',cancel:'取消本流程',close:'核对结案',reopen:'重新核对'};
  let generation=0,dialogs=0,kind='reimbursement',query='',cursor='',origin=null,selected=null;
  const cell=value=>OfficeUI.controls.cell(value),table=(headers,rows)=>OfficeUI.controls.table(headers,rows);
  const field=(label,name,value='',type='text',extra='')=>OfficeUI.controls.input(label,name,value,type,extra,false);
  const text=(label,name,extra='')=>`<label>${label}<textarea name="${name}" required minlength="2" ${extra||'maxlength="1000"'}></textarea></label>`;
  const confirmed='<label class="check-row"><input type="checkbox" name="confirmed" required>我已对照原单核对；此处只记录核对，不作审批、下单或付款</label>';
  const path=flow=>base+'/'+flow.kind+'/cases/'+flow.id;
  function capture(){const n=++dialogs,csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;return ()=>n===dialogs&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;}
  function reportCard(report){return `<article><p>${esc(report.meta.created_at)} · ${esc(report.meta.actor.display_name)} · ${esc(report.meta.reason)}</p>${[['xlsx','下载 Excel'],['html','下载中文报告'],['md','下载文字报告']].map(([format,label])=>`<a href="${esc(report.files[format].url)}">${label}</a>`).join(' · ')}<details><summary>其他格式</summary><a href="${esc(report.files.json.url)}">下载归档数据</a></details></article>`;}
  async function render(){
    const n=++generation,csrf=state.csrf,nav=state.navigationGeneration;
    const valid=()=>n===generation&&csrf===state.csrf&&nav===state.navigationGeneration&&state.page==='office-workflows';
    heading('流程中心','围绕一个业务对象管理审批、提醒、会话和处理轨迹。','');
    $('#content').innerHTML='<p>正在读取当前可查看原单…</p>';
    try{
      const result=await api('/api/erp/office/applications?'+new URLSearchParams({kind,q:query,...(cursor?{before:cursor}:{})}),undefined,{},valid);if(!valid())return;
      $('#content').innerHTML=`<section class="panel"><form id="office-flow-search"><label>业务类型<select name="kind">${Object.entries(kinds).map(([key,label])=>`<option value="${key}" ${kind===key?'selected':''}>${label}</option>`).join('')}</select></label>${field('原单编号或名称','q',query,'search','maxlength="160"')}<button>查询</button><button type="button" data-of="reset">回到最新</button></form>${table(['原单','经办人','金额（元）','核对入口'],result.items.map(row=>`<tr>${cell(row.code+' · '+row.title)}${cell(row.owner.display_name)}${cell(row.amount)}<td><button data-of="source" data-kind="${row.kind}" data-id="${esc(row.id)}">流程、提醒与助手</button></td></tr>`))}${result.next?`<button data-of="next" data-cursor="${esc(result.next)}">下一页</button>`:''}</section>`;
    }catch(error){if(valid())notice(error.message,true);}
  }
  async function openForSource(k,id,workItem=null,before=''){
    if(!Object.hasOwn(kinds,k))return;
    const valid=capture();
    const [cases,templates]=await Promise.all([api(base+'/'+k+'/sources/'+encodeURIComponent(id)+'/cases?'+new URLSearchParams(before?{before}:{}),undefined,{},valid),api(base+'/'+k+'/templates',undefined,{},valid)]);
    if(!valid())return;origin={kind:k,id,workItem,source:cases.source,templates};selected=null;
    const active=templates.items.filter(row=>row.status==='active');
    const templateRows=templates.can_manage?`<details><summary>核对模板管理</summary><p>只准备原生台账观察模板，不在这里设计审批或付款动作。</p>${templates.items.map(row=>`<p>${esc(row.definition.name)} · 第 ${row.revision} 版 · ${esc({draft:'草稿',active:'已启用',retired:'已停用'}[row.status])} ${row.status==='draft'?`<button data-of="template" data-action="publish" data-id="${esc(row.id)}">核对并启用</button>`:row.status==='active'?`<button data-of="template" data-action="review" data-id="${esc(row.id)}">记录模板复核</button><button data-of="template" data-action="retire" data-id="${esc(row.id)}">停用</button>`:''}</p>`).join('')}<button data-of="prepare">准备标准模板新版本</button></details>`:'';
    openDialog(cases.source.code+' · 流程、提醒与助手',`<p>原单：${esc(cases.source.title)} · ${esc(cases.source.amount)} 元</p><p>原单的审批和实际付款仍在业务办理中完成。此处只记录核对过程。</p>${cases.items.map(row=>`<article><h3>${esc(row.title)}</h3><p>${esc(states[row.status])} · ${esc(row.created_at)}</p><button data-of="case" data-id="${esc(row.id)}">打开核对、提醒和会话</button></article>`).join('')||'<p>尚无账号范围内的核对流程。</p>'}${cases.next?`<button data-of="more-cases" data-cursor="${esc(cases.next)}">下一页流程</button>`:''}<button data-of="latest-cases">最新流程</button>${cases.can_manage?`<form id="office-flow-create">${field('流程名称','title','核对'+cases.source.title,'text','required minlength="2" maxlength="160"')}<label>已启用模板<select name="template_id" required><option value="">请选择</option>${active.map(row=>`<option value="${esc(row.id)}">${esc(row.definition.name)} · 第 ${row.revision} 版</option>`).join('')}</select></label>${testCheck}${confirmed}<button class="primary" ${active.length?'':'disabled'}>建立核对流程</button></form>${active.length?'':'<p>请管理员先准备并启用核对模板。</p>'}`:'<p>原单经办人或管理员可建立和登记核对流程。</p>'}${templateRows}`,'office-flow');
    const form=$('#office-flow-create');if(form)form._origin=origin;
  }
  async function openCase(k,id){
    if(!Object.hasOwn(kinds,k))return;
    const valid=capture(),root=base+'/'+k+'/cases/'+encodeURIComponent(id);
    const [flow,reminders,conversations,reports]=await Promise.all([api(root,undefined,{},valid),api(root+'/reminders',undefined,{},valid),api(root+'/conversations',undefined,{},valid),api(root+'/reports',undefined,{},valid)]);
    if(!valid())return;selected=flow;
    const rows=flow.definition.steps.map(step=>{
      const state=flow.steps[step.key],result=state.result;
      return `<tr>${cell(step.title)}${cell(states[state.status])}${cell(state.due)}<td>${flow.step_checks[step.key].map(message=>`<p>${esc(message)}</p>`).join('')}${result?`<p>${esc(result.actor_identity?.display_name||'业务处理人')} · ${esc(result.at)} · ${esc(result.note)}</p>`:''}${state.history.length?`<details><summary>旧确认与退回（${state.history.length} 次）</summary>${state.history.map(old=>`<p>${esc(states[old.status])} · ${esc(old.result?.note||'')} · ${esc(old.reason||'')}</p>`).join('')}</details>`:''}</td><td>${flow.can_manage&&flow.status==='active'?(state.status==='pending'?`<button data-of="action" data-action="complete_step" data-step="${step.key}">登记本步核对</button>`:`<button data-of="action" data-action="reopen_step" data-step="${step.key}">退回重核</button>`):''}</td></tr>`;
    });
    const actions=flow.status==='active'?['pause','cancel','close']:flow.status==='paused'?['resume','cancel']:['reopen'];
    const remindersHTML=reminders.items.map(row=>`<article><p>${esc(row.data.title)} · ${esc({scheduled:'待到提醒时间',open:'待跟进',closed:'已关闭',snoozed:'已延期',suspended:'已暂停',source_missing:'来源待核对'}[row.data.status]||'待核对')} · ${esc(row.data.due)}</p><p>${esc(row.data.next_action||'请查看本流程的当前步骤。')}</p>${reminders.can_manage&&['open','snoozed'].includes(row.data.status)?['read','followup','snooze',...(row.data.status==='snoozed'?['resume']:[])].map(action=>`<button data-of="reminder" data-id="${esc(row.id)}" data-action="${action}">${{read:'标记已读',followup:'登记跟进',snooze:'稍后提醒',resume:'恢复提醒'}[action]}</button>`).join(''):''}<details><summary>提醒处理记录</summary>${(row.data.history||[]).map(event=>`<p>${esc(event.at)} · ${esc(event.actor_identity?.display_name||(event.actor==='system'?'系统':'业务处理人'))} · ${esc(event.note||'按原流程状态更新')}</p>`).join('')||'<p>尚无记录。</p>'}</details></article>`).join('');
    openDialog(flow.title,`<section class="panel"><p>${esc(states[flow.status])} · 已记录 ${flow.progress.handled}/${flow.progress.total} 步；原单 ${esc(flow.source.code)} · ${esc(flow.source.amount)} 元</p><p>只观察原台账，不作审批、下单或付款。</p>${flow.binding_needs_recheck?'<p class="note-block">原单版本已变化。重新关联工作项或整体重核时，请先重新核对原单版本。</p>':''}<div class="actions"><button data-of="native">原单办理与报告</button>${flow.can_manage?actions.map(action=>`<button data-of="action" data-action="${action}">${actionNames[action]}</button>`).join('')+`${flow.status==='active'?'<button data-of="recheck">重核原单版本并保留旧确认</button>':''}`:''}${origin?.workItem?`<button data-of="link" ${flow.binding_needs_recheck?'disabled':''}>关联到当前工作项</button>`:''}</div>${table(['核对步骤','状态','截止日期','结果与待核对事项','办理'],rows)}<details><summary>流程处理轨迹</summary>${flow.history.map(event=>`<p>${esc(event.at)} · ${esc(event.actor_identity?.display_name||'业务处理人')} · ${esc(actionNames[event.action]||'原单版本核对')} · ${esc(event.note||event.reason||'')}</p>`).join('')||'<p>尚无处理记录。</p>'}</details><h3>本流程提醒</h3><p>站内提醒；最近扫描 ${esc(reminders.scanner.last_scan||'尚未扫描')}。查看列表不会触发扫描，不代表已向外部发送通知。</p>${remindersHTML||'<p>尚无已生成提醒，请稍后刷新核对。</p>'}<h3>本人核对会话</h3><p>使用本地规则读取当前流程，回答下一步、缺件、受阻、进度及历史依据；不发送模型或云端。</p><div id="office-flow-conversations">${conversationList(conversations)}</div><form id="office-flow-conversation-start">${testCheck}<button>新建本人会话</button></form><h3>事项资料与报告</h3><form id="office-flow-report">${field('生成说明','reason','保存本次流程核对与处理轨迹','text','required minlength="2" maxlength="500"')}${testCheck}<button>生成 Excel 和中文报告</button></form>${reports.items.map(reportCard).join('')||'<p>尚无本人生成的流程报告。</p>'}${reports.next?`<button data-of="more-reports" data-cursor="${esc(reports.next)}">更多历史报告</button>`:''}<button data-of="refresh">刷新当前流程</button></section>`,'office-flow');
    $('#office-flow-conversation-start')._flow=flow;$('#office-flow-report')._flow=flow;
    selected._reminders=reminders.items;
  }
  function conversationList(value){return value.items.map(row=>`<p>${row.turn_count} 轮 · ${esc(row.last_at||'尚未提问')} <button data-of="conversation" data-id="${esc(row.id)}">继续查看与提问</button></p>`).join('')+(value.next?`<button data-of="more-conversations" data-cursor="${esc(value.next)}">下一页会话</button>`:'');}
  async function openConversation(id){
    const flow=selected;if(!flow)return;const valid=capture();
    const conversation=await api(path(flow)+'/conversations/'+encodeURIComponent(id),undefined,{},valid);if(!valid())return;
    const mine=conversation.data.office_owner.actor===state.identity.username;
    openDialog(flow.title+' · 本地核对会话',`<p>${esc(conversation.data_boundary)}</p>${conversation.data.turns.map(turn=>`<article class="attribution-history"><p>提问：${esc(turn.question)}</p><p>${esc(turn.answer)}</p>${turn.needs_recheck?'<p class="note-block">原流程或原单已变化，这条旧答复需重新核对。</p>':''}${turn.historical_only?'<p>此答复只涉及保存的历史，不代表当前业务仍然有效。</p>':''}<ul>${turn.next_steps.map(step=>`<li>${esc(step)}</li>`).join('')}</ul><details><summary>所用流程依据</summary>${turn.evidence.map(item=>`<p>${esc(item.label)}</p>`).join('')}</details></article>`).join('')||'<p>尚无提问。</p>'}${mine?`<form id="office-flow-conversation-turn"><label>问题<textarea name="question" required minlength="2" maxlength="2000" placeholder="下一步先核对什么？"></textarea></label><label>核对主题<select name="focus"><option value="">按问题判断</option>${[['next','下一步'],['missing','缺少材料'],['blockers','受阻原因'],['progress','办理进度'],['history','历史依据']].map(([key,label])=>`<option value="${key}">${label}</option>`).join('')}</select></label>${testCheck}<button>保存提问并查看指引</button></form>`:'<p>此为其他账号的对话，只可查阅。请新建本人会话提问。</p>'}<button data-of="refresh">返回当前流程与提醒</button>`,'office-flow');
    const form=$('#office-flow-conversation-turn');if(form){form._conversation=conversation;form._flow=flow;}
  }
  function actionForm(action,step){
    const flow=selected;if(!flow)return;
    openDialog(actionNames[action],`<form id="office-flow-action">${text('核对结果或调整原因','note')}${action==='complete_step'?text('对照原单的核对依据','evidence','maxlength="2000"'):''}${confirmed}<button class="primary">保存核对记录</button></form>`,'office-flow');
    const form=$('#office-flow-action');form._flow=flow;form._action=action;form._step=step||null;
  }
  function recheckForm(){
    const flow=selected;
    openDialog('重新核对同一张原单的当前版本',`<form id="office-flow-recheck"><p>将核对原单当前版本，并将原步骤确认移入历史，重新核对各步骤。不能将流程换到另一张原单。</p>${text('重核原因','reason')}${confirmed}<button>保留旧确认并重新核对</button></form>`,'office-flow');$('#office-flow-recheck')._flow=flow;
  }
  function templateForm(action,id){
    const target=origin.templates.items.find(row=>row.id===id);
    openDialog(action==='prepare'?'准备标准观察模板':{publish:'核对并启用模板',retire:'停用观察模板',review:'登记模板复核'}[action],`<form id="office-flow-template">${text('操作说明','note')}${confirmed}<button>保存模板记录</button></form>`,'office-flow');
    const form=$('#office-flow-template');form._origin=origin;form._action=action;form._target=target;
  }
  function reminderForm(id,action){
    const flow=selected,row=flow._reminders.find(item=>item.id===id);if(!row)return;
    openDialog('提醒跟进',`<form id="office-flow-reminder">${text('跟进或调整说明','note')}${action==='snooze'?field('再次提醒日期','until','','date','required'):''}<button>保存提醒记录</button></form>`,'office-flow');
    const form=$('#office-flow-reminder');form._flow=flow;form._reminder=row;form._action=action;
  }
  async function linkForm(){
    const flow=selected,valid=capture();if(!origin?.workItem)return;
    const row=await api('/api/erp/office/work-items/'+origin.workItem.id,undefined,{},valid);if(!valid())return;
    openDialog('关联到工作项',`<p>工作项：${esc(row.data.title)}；将关联到 ${esc(flow.source.code)} 和当前流程。旧原单及流程关系保留。</p><form id="office-flow-link">${text('关联原因','reason')}${confirmed}<button>保存工作项关联</button></form>`,'office-flow');
    const form=$('#office-flow-link');form._flow=flow;form._workItem=row;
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
        const valid=capture();const value=await api(path(selected)+'/conversations?before='+encodeURIComponent(button.dataset.cursor),undefined,{},valid);if(valid())$('#office-flow-conversations').innerHTML=conversationList(value);
      }else if(action==='more-reports'){
        const valid=capture(),value=await api(path(selected)+'/reports?before='+encodeURIComponent(button.dataset.cursor),undefined,{},valid);if(valid())openDialog('本流程历史报告',value.items.map(reportCard).join('')+`${value.next?`<button data-of="more-reports" data-cursor="${esc(value.next)}">下一页</button>`:''}<button data-of="refresh">返回当前流程</button>`,'office-flow');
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
      form._key ||= crypto.randomUUID();let url,body={key:form._key},flow=form._flow;
      if(['office-flow-create','office-flow-conversation-start','office-flow-conversation-turn','office-flow-report'].includes(form.id)){
        if(!realData&&!data.has('synthetic'))throw new Error('请确认只使用测试资料。');body.synthetic=!realData;
      }
      if(form.id==='office-flow-template'){
        const context=form._origin,target=form._target;
        if(!data.has('confirmed'))throw new Error('请先核对并确认本次模板操作。');body.note=data.get('note');body.confirmed=true;
        if(form._action==='prepare'){url=base+'/'+context.kind+'/templates';body.previous_id=context.templates.items.find(row=>row.status==='active'||row.status==='retired')?.id||null;}
        else{url=base+'/'+context.kind+'/templates/'+target.id+'/action';body.version=target.version;body.action=form._action;}
        const result=await api(url,body,{},valid);if(!valid()||!result)return;delete form._key;await openForSource(context.kind,context.id,context.workItem);notice('模板操作已保存。');return;
      }else if(form.id==='office-flow-create'){
        const context=form._origin,source=context.source;
        url=base+'/'+context.kind+'/cases';Object.assign(body,{template_id:data.get('template_id'),title:data.get('title'),source:{kind:context.kind,id:source.id,version:source.version,source_fingerprint:source.source_fingerprint},confirmed:data.has('confirmed')});
        const result=await api(url,body,{},valid);if(!valid()||!result)return;delete form._key;await openCase(context.kind,result.id);notice('流程已建立；可在此核对，或另行关联到工作项。');return;
      }else if(form.id==='office-flow-action'){
        url=path(flow)+'/action';Object.assign(body,{version:flow.version,action:form._action,step:form._step,note:data.get('note'),confirmed:data.has('confirmed'),source_fingerprint:flow.source_fingerprint,evidence:form._action==='complete_step'?[{kind:'manual',description:data.get('evidence')}]:[]});
      }else if(form.id==='office-flow-recheck'){
        url=path(flow)+'/recheck';Object.assign(body,{version:flow.version,source_version:flow.source.version,source_fingerprint:flow.source.source_fingerprint,reason:data.get('reason'),confirmed:data.has('confirmed')});
      }else if(form.id==='office-flow-reminder'){
        url=path(flow)+'/reminders/'+form._reminder.id;Object.assign(body,{version:form._reminder.version,action:form._action,note:data.get('note'),until:data.get('until')||null});
      }else if(form.id==='office-flow-conversation-start')url=path(flow)+'/conversations';
      else if(form.id==='office-flow-conversation-turn'){
        url=path(flow)+'/conversations/'+form._conversation.id+'/turns';Object.assign(body,{version:form._conversation.version,question:data.get('question'),focus:data.get('focus')||null});
      }else if(form.id==='office-flow-report'){
        url=path(flow)+'/reports';Object.assign(body,{version:flow.version,expected_fingerprint:flow.fingerprint,reason:data.get('reason')});
      }else if(form.id==='office-flow-link'){
        if(!data.has('confirmed'))throw new Error('请先确认工作项关联调整。');
        url='/api/erp/office/work-items/'+form._workItem.id+'/links';Object.assign(body,{version:form._workItem.version,reason:data.get('reason'),business_source:{kind:flow.kind,id:flow.source.id,version:flow.source.version,source_fingerprint:flow.source.source_fingerprint},workflow:{domain:flow.kind==='reimbursement'?'finance':'admin',case_id:flow.id}});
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
  function leave(){generation++;dialogs++;selected=null;origin=null;}
  return {render,leave,openForSource,openCase,fromWorkItem};
})();
window.OfficeWorkflowUI=OfficeWorkflowUI;
