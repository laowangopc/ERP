'use strict';
const ReminderUI = (() => {
  const domains={finance:'财务',legal:'法务',people:'人力',admin:'行政'};
  const statuses={open:'待跟进',scheduled:'未到期',snoozed:'稍后提醒',suspended:'办理已暂停',closed:'提醒已关闭',source_missing:'原记录待核对'};
  const statusName=d=>d.source_type==='purchase'&&d.status==='closed'&&d.closed_reason==='blocked'?'前置事项待核对':statuses[d.status];
  const levels={upcoming:'未到期',due:'今天到期',overdue:'已逾期',escalated:'逾期一周及以上'};
  const triggers={created:'新事项到达处理时间',source_changed:'原办理内容发生变化',due:'今天到期',overdue:'已逾期',escalated:'已逾期一周及以上',snooze_elapsed:'已到再次提醒日期',source_missing:'原办理记录待核对'};
  const actions={read:'标为已读',followup:'记录跟进',snooze:'稍后提醒',resume:'恢复提醒'};
  const historyNames={source_changed:'办理期限或步骤已变更',notified:'已加入站内提醒',triggered:'已触发主动跟进',status_changed:'提醒状态已更新',source_missing:'原办理记录已不可用',snooze_elapsed:'已到约定提醒日期',...actions};
  const s={domain:'admin',filter:'open',caseId:null,rows:[],row:null,generation:0};
  const base=()=>'/api/reminders/'+s.domain;
  const button=(label,action,id='',primary=false)=>`<button type="button" data-rem="${action}" data-id="${esc(id)}"${primary?' class="primary"':''}>${esc(label)}</button>`;
  async function render(refresh=false){
    const generation=++s.generation,domain=s.domain;
    heading('提醒留着，事情接着办','已读不等于办结。原办理记录的状态变化后，提醒会自动更新。',button('检查更新','refresh'));
    try{
      const [rows,worker]=await Promise.all([api(base()+(refresh?'/refresh':''),refresh?{}:undefined),api('/api/reminders/status')]);
      if(generation!==s.generation||state.page!=='reminders'||domain!==s.domain)return;
      s.rows=rows;
      const list=rows.filter(r=>(!s.caseId||(r.data.source_type==='workflow'&&r.data.case_id===s.caseId))&&(s.filter==='all'||r.data.status===s.filter||(s.filter==='open'&&r.data.status==='source_missing')));
      const warning=!worker.running||worker.failed_domains.includes(domain);
      $('#content').innerHTML=`<section class="wf-controls"><label>提醒所属职能<select id="rem-domain">${Object.entries(domains).map(([key,name])=>`<option value="${key}"${key===domain?' selected':''}>${name}</option>`).join('')}</select></label><label>显示提醒<select id="rem-filter"><option value="all"${s.filter==='all'?' selected':''}>全部记录</option>${Object.entries(statuses).map(([key,name])=>`<option value="${key}"${key===s.filter?' selected':''}>${name}</option>`).join('')}</select></label></section>${warning?'<p class="note-block" role="status">自动检查暂未就绪，请点击“检查更新”核对提醒；已有记录仍保留。</p>':''}<section class="panel"><div class="panel-heading"><h2>${esc(domains[domain])}流程提醒</h2><span class="small muted">${(s.caseId?list:rows).filter(r=>r.data.unread).length} 条未读</span></div><p class="small muted">服务运行时每 30 秒检查一次，按北京时间计算日期。目前跟踪“流程办理”中的步骤，不发送短信或邮件。</p>${list.length?list.map(r=>{const d=r.data;return `<article class="record rem-record ${d.level==='escalated'&&d.status==='open'?'rem-urgent':''}"><div class="record-main"><p class="record-title">${esc(d.title)}${d.unread?' <span class="status">未读</span>':''}</p><p class="small muted">${esc(d.case_title)}</p><div class="record-meta"><span class="status">${statusName(d)}</span><span>${d.status==='open'?levels[d.level]:''}</span><span>办理期限 <time class="data">${esc(d.due)}</time></span>${d.trigger_reason?`<span>触发：${esc(triggers[d.trigger_reason]||'需要重新核对')}</span>`:''}${d.snoozed_until?`<span>再次提醒 ${esc(d.snoozed_until)}</span>`:''}</div></div>${button('查看跟进','detail',r.id)}</article>`;}).join(''):'<div class="empty"><h3>当前没有这类提醒</h3><p>当前待办到提醒日期后会出现在这里。可切换“全部记录”查看未到期或已关闭事项。</p></div>'}</section>`;
      $('#rem-domain').setAttribute('aria-label','提醒所属职能');
      $('#rem-filter').setAttribute('aria-label','显示提醒');
      if(s.caseId)$('#content').insertAdjacentHTML('afterbegin','<p class="note-block">正在查看关联流程的提醒；未到期和已关闭的记录也会显示。<button type="button" data-rem="all-cases">查看本职能全部提醒</button></p>');
      $('#content .panel-heading h2').textContent=domains[domain]+'办理提醒';
      if(domain==='people')$('#content .panel > p.small').textContent='招聘、考勤与请假、工资资料核对、入离职、试用期、任职变更和劳动合同的待办会显示在这里。已读不代表办结；不会发送短信或邮件。';
      if(domain==='legal')$('#content .panel > p.small').textContent='服务运行时每 30 秒检查流程、合同履约安排及解除/争议/例外决定的跟进日期；按各项约定提醒。已读不代表履约完成，不发送短信或邮件。';
      if(domain==='admin')$('#content .panel > p.small').textContent='服务运行时每 30 秒检查采购当前下一步、流程、订阅与员工账号、续期、会议逐项决议、用印与借还、资产、耗材及报修服务请求，按北京时间计算日期。采购无需先建流程，到货提前 3 天提醒；已读或稍后提醒不代表批准、付款或归档。不发送短信或邮件。';
      if(domain==='finance')$('#content .panel > p.small').textContent='服务运行时每 30 秒检查流程、月度交接、报销、往来分期及约定跟进日期。交接待签收、补件或依据变化时继续提醒；计划付款和分期提前 3 天提醒。已读不代表办结，不发送短信或邮件。';
    }catch(error){if(generation===s.generation&&state.page==='reminders')notice(error.message,true);}
  }
  function detail(row){
    s.row=row;const d=row.data,editable=!['closed','suspended','source_missing'].includes(d.status);
    openDialog(d.title,`<p class="eyebrow">${esc(domains[s.domain])} · ${statusName(d)}</p><h3>${esc(d.case_title)}</h3><p>办理期限：<time class="data">${esc(d.due)}</time>${d.snoozed_until?' · 再次提醒：'+esc(d.snoozed_until):''}</p>${d.trigger_reason?`<p class="note-block">这次提醒是因为：${esc(triggers[d.trigger_reason]||'需要重新核对')}。下一步：${esc(d.next_action||'打开办理记录并核对当前步骤。')}</p>`:''}<p class="note-block">稍后提醒只调整跟进时间，不会更改办理期限，也不会把业务标成完成。</p><div class="actions">${button('打开办理记录','source','',true)}${editable?button('记录跟进','followup')+(d.status==='open'&&d.unread?button('标为已读','read'):'')+button('稍后提醒','snooze')+(d.status==='snoozed'?button('恢复提醒','resume'):''):''}</div><h3 class="section-gap">跟进记录</h3><ol class="wf-history">${[...d.history].reverse().map(h=>`<li>${esc(historyNames[h.action]||'记录已更新')}${h.note?'：'+esc(h.note):''}${h.until?' · '+esc(h.until):''}${h.reason?`：${esc(triggers[h.reason]||'需要重新核对')}`:''}<small>${esc(new Date(h.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))} · ${h.actor==='system'?'工作台自动检查':esc(h.actor)}</small></li>`).join('')||'<li>尚无跟进记录。</li>'}</ol>`);
  }
  function form(action){
    const d=s.row.data;
    openDialog(actions[action],`<form id="rem-action" data-action="${action}"><p>${esc(d.case_title)} · ${esc(d.title)}</p>${action==='snooze'?'<p class="note-block">原办理期限保持不变；到所选日期时，会再次加入待跟进提醒。</p><label>再次提醒日期<input name="until" type="date" required></label>':''}<label>跟进说明<textarea name="note" aria-label="跟进说明" minlength="2" maxlength="1000" required></textarea></label><div class="form-footer"><button class="primary">${actions[action]}</button></div></form>`);
  }
  async function save(action,note='',until=null,key=null){
    const result=await api(base()+'/'+s.row.id+'/action'+(['workflow_period','employee','recruitment','time_request','leave_balance','payroll','labor_contract','legal_resolution','asset','stock','seal','meeting','renewal','document','service_request','purchase','obligation','reimbursement','handover','contract'].includes(s.row.data.source_type)?'?source='+s.row.data.source_type:''),{...command(s.row),...(key?{key}:{}),action,note,until});
    await render();detail(result);notice(action==='read'?'已标为已读，业务仍需继续办理。':'跟进记录已保存。');
  }
  document.addEventListener('click',async event=>{
    const b=event.target.closest('[data-rem]');if(!b)return;b.disabled=true;
    try{
      const action=b.dataset.rem;
      if(action==='refresh')await render(true);
      else if(action==='all-cases'){s.caseId=null;await render();}
      else if(action==='detail')detail(s.rows.find(r=>r.id===b.dataset.id));
      else if(action==='source'){const row=s.row;$('#detail').close();if(row.data.source_type==='workflow_period')await WorkflowRecurringUI.openFromReminder(s.domain,row.data.case_id);else if(row.data.source_type==='contract')await LegalUI.openFromReminder(row.data.case_id);else if(row.data.source_type==='legal_resolution')await LegalResolutionUI.openFromReminder(row.data.source_contract_id,row.data.source_resolution_id||row.data.case_id);else if(row.data.source_type==='employee'){if(row.data.step==='offboarding_settlement')await OffboardingSettlementUI.open(row.data.case_id);else if(row.data.step?.startsWith('material_'))await EmployeeMaterialsUI.openFromReminder(row.data.case_id,row.data.step.slice('material_'.length));else await EmploymentUI.openFromReminder(row.data.case_id);}else if(row.data.source_type==='recruitment')await RecruitmentUI.openFromReminder(row.data.case_id);else if(row.data.source_type==='time_request')await TimeRequestUI.openFromReminder(row.data.case_id);else if(row.data.source_type==='leave_balance')await LeaveBalanceUI.openFromReminder(row.data.case_id);else if(row.data.source_type==='payroll')await PayrollUI.openFromReminder(row.data.case_id);else if(row.data.source_type==='labor_contract')await LaborContractUI.openFromReminder(row.data.case_id);else if(row.data.source_type==='asset')await AssetUI.openFromReminder(row.data.case_id);else if(row.data.source_type==='stock')await StockUI.openFromReminder(row.data.case_id);else if(row.data.source_type==='seal')await SealUI.open(row.data.case_id);else if(row.data.source_type==='meeting')await MeetingUI.open(row.data.case_id);else if(row.data.source_type==='renewal')await RenewalUI.open(row.data.case_id);else if(row.data.source_type==='document')await DocumentUI.open(row.data.case_id);else if(row.data.source_type==='service_request')await ServiceRequestUI.open(row.data.case_id);else if(row.data.source_type==='purchase')await PurchaseUI.open(row.data.case_id,null);else if(row.data.source_type==='obligation')await ObligationUI.openFromReminder(row.data.case_id);else if(row.data.source_type==='reimbursement')await ReimbursementUI.openFromReminder(row.data.case_id);else if(row.data.source_type==='handover')await WorkflowUI.openHandover(row.data.case_id);else await WorkflowUI.openFromReminder(s.domain,row.data.case_id);}
      else if(action==='read')await save(action);
      else form(action);
    }catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  document.addEventListener('change',event=>{
    if(event.target.id==='rem-domain'){s.domain=event.target.value;s.caseId=null;render();}
    if(event.target.id==='rem-filter'){s.filter=event.target.value;render();}
  });
  document.addEventListener('submit',async event=>{
    if(event.target.id!=='rem-action')return;event.preventDefault();
    const f=event.target,b=event.submitter,data=new FormData(f);b.disabled=true;
    try{await save(f.dataset.action,data.get('note'),data.get('until')||null,f._key||(f._key=crypto.randomUUID()));}
    catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  document.addEventListener('input',event=>{if(event.target.closest('#rem-action'))delete event.target.closest('form')._key;});
  setInterval(()=>{if(state.page==='reminders'&&!$('#workspace').hidden&&!$('#detail').open&&!document.hidden)render();},30000);
  async function openCase(domain,caseId){
    if(!Object.prototype.hasOwnProperty.call(domains,domain))throw new Error('请选择有效的职能。');
    s.domain=domain;s.caseId=caseId;s.filter='all';state.page='reminders';
    document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='reminders'));
    await render();
  }
  return {render,openCase};
})();
