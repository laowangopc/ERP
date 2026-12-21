'use strict';
// 提醒 is drawn by React pages (frontend/src/pages/Reminders.tsx): 'reminders' in #content,
// 'reminder-detail' and 'reminder-form' in #dialog-body. This module reads, decides every
// text and sends every action; buttons keep data-rem/data-id for the listeners below.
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
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  function mount(page,host,props){
    if(!host)return false;
    if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}
    react().mount(page,host,props);return true;
  }
  const descriptions={
    people:'招聘、考勤与请假、工资资料核对、入离职、试用期、任职变更和劳动合同的待办会显示在这里。已读不代表办结；不会发送短信或邮件。',
    legal:'服务运行时每 30 秒检查流程、合同履约安排及解除/争议/例外决定的跟进日期；按各项约定提醒。已读不代表履约完成，不发送短信或邮件。',
    admin:'服务运行时每 30 秒检查采购当前下一步、流程、订阅与员工账号、续期、会议逐项决议、用印与借还、资产、耗材及报修服务请求，按北京时间计算日期。采购无需先建流程，到货提前 3 天提醒；已读或稍后提醒不代表批准、付款或归档。不发送短信或邮件。',
    finance:'服务运行时每 30 秒检查流程、月度交接、报销、往来分期及约定跟进日期。交接待签收、补件或依据变化时继续提醒；计划付款和分期提前 3 天提醒。已读不代表办结，不发送短信或邮件。'};
  const rem=(label,action,id='',primary=false)=>({label,rem:action,id:String(id??''),primary});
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
      mount('reminders',$('#content'),{domain,filter:s.filter,caseOnly:!!s.caseId,warning,
        domains:Object.entries(domains).map(([value,label])=>({value,label})),
        filters:[{value:'all',label:'全部记录'},...Object.entries(statuses).map(([value,label])=>({value,label}))],
        title:domains[domain]+'办理提醒',unread:(s.caseId?list:rows).filter(r=>r.data.unread).length,
        description:descriptions[domain]||'服务运行时每 30 秒检查一次，按北京时间计算日期。目前跟踪“流程办理”中的步骤，不发送短信或邮件。',
        rows:list.map(r=>{const d=r.data;return {id:r.id,title:String(d.title??''),unread:!!d.unread,caseTitle:String(d.case_title??''),status:statusName(d)||'',
          level:d.status==='open'?levels[d.level]||'':'',due:String(d.due??''),trigger:d.trigger_reason?triggers[d.trigger_reason]||'需要重新核对':null,
          snoozed:d.snoozed_until?String(d.snoozed_until):null,urgent:d.level==='escalated'&&d.status==='open'};})});
    }catch(error){if(generation===s.generation&&state.page==='reminders')notice(error.message,true);}
  }
  function detail(row){
    s.row=row;const d=row.data,editable=!['closed','suspended','source_missing'].includes(d.status);
    openDialog(d.title,'');
    mount('reminder-detail',$('#dialog-body'),{eyebrow:domains[s.domain]+' · '+(statusName(d)||''),caseTitle:String(d.case_title??''),due:String(d.due??''),
      snoozed:d.snoozed_until?String(d.snoozed_until):null,
      reason:d.trigger_reason?`这次提醒是因为：${triggers[d.trigger_reason]||'需要重新核对'}。下一步：${d.next_action||'打开办理记录并核对当前步骤。'}`:null,
      actions:[rem('打开办理记录','source','',true),...(editable?[rem('记录跟进','followup'),...(d.status==='open'&&d.unread?[rem('标为已读','read')]:[]),rem('稍后提醒','snooze'),...(d.status==='snoozed'?[rem('恢复提醒','resume')]:[])]:[])],
      history:[...d.history].reverse().map(h=>({text:(historyNames[h.action]||'记录已更新')+(h.note?'：'+h.note:'')+(h.until?' · '+h.until:'')+(h.reason?'：'+(triggers[h.reason]||'需要重新核对'):''),
        meta:new Date(h.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})+' · '+(h.actor==='system'?'工作台自动检查':h.actor)}))});
  }
  function form(action){
    const d=s.row.data;
    openDialog(actions[action],'');
    mount('reminder-form',$('#dialog-body'),{action,lead:d.case_title+' · '+d.title,snooze:action==='snooze',submit:actions[action]});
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
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)['reminder-detail','reminder-form'].forEach(page=>react()?.unmount(page));},true);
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
