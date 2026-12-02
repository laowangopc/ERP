'use strict';
const $ = selector => document.querySelector(selector);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function safeFinanceUrl(value){
  try{
    const url = new URL(value, window.location.href);
    if(url.protocol === 'http:' && url.hostname === '127.0.0.1' && window.location.hostname === '127.0.0.1') return /^\d+$/.test(url.port);
    return url.protocol === 'https:' && url.hostname === window.location.hostname && /^\d+$/.test(url.port) && !url.username && !url.password && (url.pathname === '/' || url.pathname === '');
  }catch(_){ return false; }
}
const labels = {'office-agents':'业务 Agent 工作台','office-workflows':'流程、提醒与助手','office-work':'我的工作项','office-attribution':'归属与月份汇总',overview:'工作总览',erp:'职能公共资料',workflows:'流程办理',reminders:'提醒与跟进',agents:'智能体中心',finance:'财务票据',legal:'合同法务',people:'人力事项',admin:'行政事务'};
const attentionTriggers = {created:'新事项到达处理时间',source_changed:'原办理内容发生变化',due:'今天到期',overdue:'已逾期',escalated:'已逾期一周及以上',snooze_elapsed:'已到再次提醒日期',source_missing:'原办理记录待核对'};
labels.monitoring='运行监控';
labels.stock='耗材库存';
const iaModules={
  'office-work':{kicker:'工作台',title:'今天先把最重要的事办完',description:'所有跨域待办、退回和最近处理集中在这里。',links:[['office-work','我的待办','当前需要你动作的工作项'],['office-workflows','流程中心','审批、提醒和处理轨迹'],['office-attribution','报告与审计','历史报告和操作依据']]},
  'office-business':{kicker:'业务办理',title:'按业务链路办理',description:'从需求到结账，每个对象只保留一个权威入口。',links:[['biz:overview','经营核对','先看异常和待审批'],['biz:requisition','采购到付款','需求 → 订单 → 收货 → 应付 → 付款'],['biz:inventory','库存与资产','库存单据、盘点和资产卡片'],['biz:expense_accrual','费用与报销','申请 → 查重 → 审批 → 付款 → 归档'],['biz:journal','总账与结账','凭证、期间和历史报告']]},
  'erp':{kicker:'基础资料',title:'先把业务对象放在正确的位置',description:'组织、员工、供应商、项目和成本中心是所有业务链路的共同底座。',links:[['erp','基础资料总览','主数据与账套配置'],['office-attribution','归属与月份','按组织、项目和成本中心查看']]},
  'office-attribution':{kicker:'报表与审计',title:'让每个数字都能回到原单',description:'按期间和归属汇总，保留计入依据、排除原因与历史版本。',links:[['office-attribution','归属与月份','组织、供应商、项目、成本中心'],['office-business','业务链路报告','采购、库存、付款与总账'],['office-work','处理轨迹','跨域工作项和修改记录']]},
  'office-people':{kicker:'人员与薪资',title:'围绕员工生命周期办理',description:'员工、假勤、绩效和薪资核对在人员域完成，入账与付款回到财务域。',links:[['people:time','员工事项','请假、加班和考勤更正'],['people:employees','员工与账号','员工档案、账号关联和岗位'],['people:compensation','薪资核对','薪资方案、工资条和来源核对'],['biz:payroll_accrual','工资入账','工资入账、付款和社保在财务域']]},
  'office-workflows':{kicker:'流程中心',title:'所有流程都有下一步',description:'提醒、审批、会话和报告围绕一个工作项组织。',links:[['office-work','我的工作项','跨域待办和异常'],['office-workflows','流程模板','按模板发起和跟踪'],['office-agents','智能助手','带当前对象上下文核对']]},
  'office-agents':{kicker:'智能助手',title:'让助手解释，业务人员确认',description:'助手只读取授权上下文、提出建议并返回依据，实际审批和付款仍由业务页面完成。',links:[['office-agents','业务 Agent','按职能和对象提问'],['office-work','关联工作项','从建议回到可执行任务'],['office-business','业务办理','执行已确认的业务动作']]},
  'office-money':{kicker:'财务登记',title:'把实际发生的资金结果登记下来',description:'登记收付款、退款与资金归属，不在这里发出银行指令。',links:[['office-money','资金登记','付款、退款和实际凭据'],['office-business','应付链路','回到原采购单和应付发票'],['office-attribution','报表与审计','查看汇总与导出']]},
  'office-inventory':{kicker:'库存查询',title:'库存按时点和来源核对',description:'库存余额、批次、流水和盘点调整都能回到原单。',links:[['office-inventory','库存余额','按时点查看数量和金额'],['office-business','库存办理','收货、退货、调整和资产'],['office-attribution','报表与审计','查看归属和历史报告']]},
  'office-receipts':{kicker:'票据收件箱',title:'先识别，再关联，再进入报销',description:'票据原件、识别结果和报销申请保持同一条可追溯链路。',links:[['office-receipts','票据收件箱','上传、识别和查重'],['biz:expense_accrual','费用与报销','关联申请并提交审批'],['office-attribution','报告与审计','查看原件、修改和导出']]}
};
/* Pages rendered entirely by React (frontend/src/pages); app.js only hosts them. */
const REACT_PAGES={
  'office-access':{title:'角色与授权',description:'按功能、动作、数据范围和字段设置角色；平台角色仍是上限，原有职能岗位继续有效。'},
  'office-dictionary':{title:'字典管理',description:'民族、学历、人员级别、奖惩与异动原因等下拉选项，各表单共用。'},
  'office-hr-archive':{title:'员工档案',description:'人员基础信息与紧急联系人；按授权的人员范围和字段显示，敏感字段加密保存。',kicker:'人员与薪资',
    links:[['office-hr-archive','员工档案','基础信息与联系人'],['office-hr-movements','异动管理','级别、部门、地点异动'],['office-people','员工与人事','入转调离、假勤、薪资']]},
  'office-hr-movements':{title:'异动管理',description:'晋升、二级部门、地点变更与修改、档案任职字段更正；并列显示员工与人事中的入职、转正、任职变更和离职。',kicker:'人员与薪资',
    links:[['office-hr-movements','异动管理','级别、部门、地点异动'],['office-hr-archive','员工档案','基础信息与联系人'],['office-people','员工与人事','入转调离（需审批依据）']]},
  'office-hr-travel':{title:'差旅差补',description:'差补标准、不核发区域、住宿差旅差补特殊情况与差补特殊审批；按员工和日期查询适用标准。',kicker:'人员与薪资',
    links:[['office-hr-travel','差旅差补','标准与特殊情况'],['office-hr-archive','员工档案','常驻地、人员级别'],['office-hr-movements','异动管理','地点变更']]},
  'office-hr-assignments':{title:'项目派驻',description:'员工的项目派驻经历：项目、周期、地点；也是“指定项目”数据范围的依据。',kicker:'人员与薪资',
    links:[['office-hr-assignments','项目派驻','派驻经历'],['office-hr-archive','员工档案','基础信息'],['office-access','角色与授权','按项目授权']]},
  'office-hr-rewards':{title:'奖惩管理',description:'奖励登记、修改与作废；惩处记录汇总已确认的违纪单。',kicker:'人员与薪资',
    links:[['office-hr-rewards','奖惩管理','奖励与惩处'],['office-hr-violations','违纪单','登记、审核、送达'],['office-dictionary','字典管理','奖励、惩处类型']]},
  'office-hr-violations':{title:'违纪单',description:'违纪事实登记、提交审核（经办与审核分离）、确认后送达并留存签收回执。',kicker:'人员与薪资',
    links:[['office-hr-violations','违纪单','登记、审核、送达'],['office-hr-rewards','奖惩管理','惩处记录'],['office-hr-archive','员工档案','基础信息']]},
  'office-hr-certificates':{title:'证件与提醒',description:'员工证件台账与原件；证件和劳动合同到期的站内提醒、邮件提醒规则与发送记录。',kicker:'人员与薪资',
    links:[['office-hr-certificates','证件与提醒','台账与到期'],['office-hr-archive','员工档案','员工邮箱'],['office-people','员工与人事','劳动合同']]},
  'office-hr-policies':{title:'制度库',description:'公司制度：草稿、发布版本与原件；员工查看当前发布版本，可按关键词检索。',kicker:'人员与薪资',
    links:[['office-hr-policies','制度库','制度与版本'],['office-hr-violations','违纪单','引用制度依据'],['office-hr-templates','文书模板','通知与表单']]},
  'office-hr-templates':{title:'文书模板',description:'Word / Excel 模板：按员工档案或违纪单生成文书，内容按生成人的字段权限填写。',kicker:'人员与薪资',
    links:[['office-hr-templates','文书模板','生成与管理'],['office-hr-archive','员工档案','基础信息'],['office-hr-violations','违纪单','违纪通知']]}
};
Object.entries(REACT_PAGES).forEach(([page,spec])=>{labels[page]=spec.title;iaModules[page]={kicker:spec.kicker||'系统设置',title:spec.title,description:spec.description,
  links:spec.links||[['office-access','角色与授权','功能 × 范围 × 字段'],['office-dictionary','字典管理','表单下拉选项']]};});
function renderIAContext(){
  const wrap=$('#ia-context'),platform=state.identity?.identity_mode==='platform';
  if(!wrap)return;
  wrap.hidden=!platform;
  if(!platform)return;
  const spec=iaModules[state.page]||iaModules['office-work'];
  $('#ia-context-kicker').textContent=spec.kicker;
  $('#ia-context-title').textContent=spec.title;
  $('#ia-context-description').textContent=spec.description;
  $('#ia-context-nav').innerHTML=spec.links.map(([target,label,meta])=>{
    if(target.startsWith('biz:'))return '<button type="button" class="ia-context-link" data-biz="tab" data-tab="'+esc(target.slice(4))+'"><strong>'+esc(label)+'</strong><small>'+esc(meta)+'</small></button>';
    if(target.startsWith('people:'))return '<button type="button" class="ia-context-link" data-people-office="tab" data-tab="'+esc(target.slice(6))+'"><strong>'+esc(label)+'</strong><small>'+esc(meta)+'</small></button>';
    return '<button type="button" class="ia-context-link" data-page="'+esc(target)+'"><strong>'+esc(label)+'</strong><small>'+esc(meta)+'</small></button>';
  }).join('');
}
labels['office-people']='员工与人事';
const statuses = {draft:'待核对',active:'办理中',completed:'已办结',archived:'已归档',superseded:'已被新版替代',onboarding:'入职办理中',offboarding:'离职交接中',departed:'已离职',requested:'待批准',approved:'待办理',rejected:'已驳回',available:'可领用',loaned:'领用中'};
const categories = {asset:'物品与资产',purchase:'办公采购',certificate:'证照与服务期限',meeting:'会议决议',seal:'用印申请',document:'旧文件申请',document_archive:'行政文件档案',renewal:'证照、租赁与服务续期',service_request:'报修与服务请求'};
Object.assign(statuses,{repair:'维修中',lost:'已核准丢失',disposed:'已处置',revoked:'结果已撤回'});
Object.assign(statuses,{ordered:'已下单，待验收',receiving:'分批验收中',received:'验收结束，财务待核对',cancelled:'已取消',returned_to_supplier:'已退供应商',receipt_corrected:'验收登记已更正'});
Object.assign(statuses,{reported:'待指派',assigned:'待处理',working:'处理中',awaiting_acceptance:'待验收',accepted:'已验收办结'});
const state = {page:'overview', csrf:'', navigationGeneration:0,dialogGeneration:0,dialogOwner:'', records:{legal:[],people:[],admin:[]}, checks:{legal:[],people:[],admin:[]}, selected:null};
const agentFlow = {domain:'admin', templates:[], subjects:[], proposals:[], matchRequest:0, modelConfigured:false, intentConfigured:false};
const agentGuide = {domain:'admin', cases:[], selected:'', conversation:null};
let realData = false;
const today = () => new Date().toLocaleDateString('sv-SE');
const command = row => ({key:crypto.randomUUID(),version:row.version});
// Fresh idempotency key for a new form/line; shared by the business form modules.
const key = () => crypto.randomUUID();
let testCheck = '<label class="check"><input type="checkbox" name="synthetic" required>我确认这里只填写测试资料，不含真实人员或合同信息。</label>';
const confirmCheck = '<label class="check"><input type="checkbox" name="confirmed" required>我已核对以上内容，确认记录本次操作。</label>';
const cloudAdviceCheck = '<label class="check"><input type="checkbox" data-cloud-consent>允许本次问题及受限摘要发往硅基流动（仅已配置的授权职能，受调用预算约束；不自动办理业务）。</label>';
function allowsCloud(form){const consent=form?.querySelector?.('[data-cloud-consent]'),allowed=consent?.checked===true;if(consent)consent.checked=false;return allowed;}
function notice(message, error=false){
  const technical=/\b(?:CSRF|JWT|SQLite|Traceback|TypeError|ReferenceError|SyntaxError|payload|stack|nonce)\b/i;
  const visible=error&&(typeof message!=='string'||!/[\u4e00-\u9fff]/.test(message)||technical.test(message))
    ?'操作未完成，请检查连接后重试。':message;
  $('#notice').textContent=visible;$('#notice').className=error?'error':'';
  const dialog=$('#detail');
  if(dialog.open&&error){$('#dialog-error').textContent=visible;dialog.scrollTop=0;}
}
async function api(path, body, extra={}, isCurrent=null){
  const response = await fetch(path,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':state.csrf,...extra},body:body===undefined?undefined:JSON.stringify(body)});
  if(isCurrent&&!isCurrent())return null;
  let data; try{data=await response.json();}catch{throw new Error('操作未完成，请检查连接后重试。');}
  if(isCurrent&&!isCurrent())return null;
  if(!response.ok){if(response.status===401 && path!='/api/login'){showLogin();}const error=new Error(typeof data.detail==='string' && /[\u4e00-\u9fff]/.test(data.detail)?data.detail:'操作未完成，请刷新后重试。');error.status=response.status;throw error;} return data;
}
function showLogin(){state.navigationGeneration++;if(window.OfficeEmployeeAdvancesUI)OfficeEmployeeAdvancesUI.leave();if(window.OfficePayrollReceiptsUI)OfficePayrollReceiptsUI.leave();if(window.OfficeSalarySlipsUI)OfficeSalarySlipsUI.leave();if(window.OfficeCompensationUI)OfficeCompensationUI.leave();if(window.OfficePerformanceUI)OfficePerformanceUI.leave();if(window.OfficeAttendanceUI)OfficeAttendanceUI.leave();if(window.OfficeRosterUI)OfficeRosterUI.leave();if(window.OfficePayrollUI)OfficePayrollUI.leave();if(window.OfficePrivateUI)window.OfficePrivateUI.leave();if(typeof PrivatePeopleUI!=='undefined')void PrivatePeopleUI.leave();if(typeof PrivateCandidatesUI!=='undefined')void PrivateCandidatesUI.leave();if(window.HarnessUI)window.HarnessUI.reset();if(window.AgentContextUI?.resetJourney)window.AgentContextUI.resetJourney();if(typeof OffboardingSettlementUI!=='undefined')OffboardingSettlementUI.reset();state.csrf='';$('#workspace').hidden=true;$('#login').hidden=false;if($('#detail').open)$('#detail').close();}
async function refresh(){
  if(state.identity?.identity_mode==='platform'){
    if(!['office','office-business','office-people','office-money','office-inventory','office-receipts','office-attribution','office-work','office-workflows','office-agents','erp',...Object.keys(REACT_PAGES)].includes(state.page))state.page='office-work';
    render();
    return;
  }
  await Promise.all(['legal','people','admin'].map(async domain=>{const [records,checks]=await Promise.all([api(`/api/${domain}/records`),api(`/api/${domain}/checks`)]);state.records[domain]=records;state.checks[domain]=checks;}));
  render();
}
function heading(title, description, actions=''){ $('#page-title').textContent=title;$('#page-description').textContent=description;$('#page-actions').innerHTML=actions;$('#eyebrow').textContent=labels[state.page]; }
function status(row,domain){const seal=domain==='admin'&&row.kind==='seal';const meeting=domain==='admin'&&row.kind==='meeting'&&row.data.meeting_schema===1;const renewal=domain==='admin'&&row.kind==='renewal';const sealLabels={requested:'待核对授权',approved:'待登记实际用印',completed:'待编号归档',archived:'已编号归档',rejected:'申请已驳回',cancelled:'申请已取消',revoked:'用印结果已撤回'};const meetingLabels={draft:'待确认纪要',confirmed:'决议跟进中',archived:'已归档'};const renewalLate=renewal&&row.data.status==='active'&&!row.data.pending&&row.data.valid_until<today();const renewalLabel=row.data.status==='stopped'?'已停用':row.data.pending?'续期办理中':renewalLate?'已到期，待核对':'当前期限有效';return `<span class="status ${['draft','requested','onboarding','offboarding'].includes(row.data.status)||seal&&['approved','completed','revoked'].includes(row.data.status)||renewal&&(row.data.pending||renewalLate)?'attention':''}">${seal?esc(sealLabels[row.data.status]||'待核对'):meeting?esc(meetingLabels[row.data.status]||'待核对'):renewal?esc(renewalLabel):domain==='people'&&row.data.status==='active'?'在职':esc(statuses[row.data.status]||'待核对')}</span>`;}
function status(row,domain){const seal=domain==='admin'&&row.kind==='seal';const meeting=domain==='admin'&&row.kind==='meeting'&&row.data.meeting_schema===1;const renewal=domain==='admin'&&row.kind==='renewal';const documentFile=domain==='admin'&&row.kind==='document_archive';const sealLabels={requested:'待核对授权',approved:'待登记实际用印',completed:'待编号归档',archived:'已编号归档',rejected:'申请已驳回',cancelled:'申请已取消',revoked:'用印结果已撤回'};const meetingLabels={draft:'待确认纪要',confirmed:'决议跟进中',archived:'已归档'};const renewalLate=renewal&&row.data.status==='active'&&!row.data.pending&&row.data.valid_until<today();const renewalLabel=row.data.status==='stopped'?'已停用':row.data.pending?'续期办理中':renewalLate?'已到期，待核对':'当前期限有效';return `<span class="status ${['draft','requested','onboarding','offboarding'].includes(row.data.status)||seal&&['approved','completed','revoked'].includes(row.data.status)||renewal&&(row.data.pending||renewalLate)?'attention':''}">${seal?esc(sealLabels[row.data.status]||'待核对'):meeting?esc(meetingLabels[row.data.status]||'待核对'):documentFile?esc({draft:'待上传并归档',archived:'已归档',superseded:'旧版已封存'}[row.data.status]||'待核对'):renewal?esc(renewalLabel):domain==='people'&&row.data.status==='active'?'在职':esc(statuses[row.data.status]||'待核对')}</span>`;}
function title(row){return row.data.fields?.title || row.data.candidates?.title?.value || row.data.title || row.data.name || '未命名合同';}
function recordList(domain){
  const records=state.records[domain];
  if(!records.length)return `<div class="empty"><h3>还没有${labels[domain]}记录</h3><p>新增资料后，可在这里继续核对和办理。</p><button data-new="${domain}" class="primary">新增事项</button></div>`;
  return records.map(row=>`<div class="record"><div class="record-main"><p class="record-title">${esc(title(row))}</p><div class="record-meta">${status(row,domain)}<span>${domain==='admin'&&row.kind==='renewal'&&row.data.category==='subscription'?'办公账号与订阅':domain==='admin'?esc(categories[row.kind]):domain==='people'?esc(row.data.role):'合同记录'}</span><span class="data">${esc(row.data.reminder_due || row.data.fields?.due || row.data.due || row.data.valid_until || row.data.held_on || row.data.start || '')}</span></div></div><button data-detail="${domain}:${row.id}">查看办理</button></div>`).join('');
}
function checkList(domain){const items=state.checks[domain];return items.length?`<ul class="next-list">${items.map(item=>`<li><p>${esc(item.message)}</p>${item.due?`<small class="data">${esc(item.due)}</small><br>`:''}${domain==='people'&&item.source==='leave_balance'?`<button data-leave-balance="open" data-id="${esc(item.id)}">去处理</button>`:domain==='people'&&item.kind==='recruitment'?`<button data-recruitment="open" data-id="${esc(item.id)}">去处理</button>`:`<button data-detail="${domain}:${esc(item.id)}">去处理</button>`}</li>`).join('')}</ul>`:'<p class="muted">当前没有需要提醒的事项。已办结内容仍可在列表中查看。</p>';}
const monitoringStatus={pass:'运行正常',warning:'需要检查',blocked:'无法核对',critical:'需要立即处理',not_applicable:'当前模式不检查'};
const monitoringAlertState={new:'待处理',reopened:'再次出现',acknowledged:'已确认'};
function monitoringValue(check){if(check.id==='disk'&&check.free_gib!==undefined)return `剩余约 ${esc(check.free_gib)} GB`;if(check.id==='certificate'&&check.days_remaining!==undefined)return `剩余约 ${esc(check.days_remaining)} 天`;if(check.id==='backups'&&check.archive_count!==undefined)return `已有 ${esc(check.archive_count)} 份备份`;if(check.id==='business_stagnation'&&check.open_count!==undefined)return `开放 ${esc(check.open_count)} 项 · 逾期 ${esc(check.overdue_count||0)} 项 · 已逾期一周以上 ${esc(check.escalated_count||0)} 项`;return '';}
function monitoringAction(check){
  if(!check.alert_key)return '';
  if(check.alert_state==='acknowledged')return '<p class="small muted">已记录你已看到这条问题；处理完成前仍会保留。</p>';
  return `<div class="actions"><button type="button" data-monitor-ack="true" data-alert-id="${esc(check.id)}" data-alert-key="${esc(check.alert_key)}">我已看到，记录待处理</button></div>`;
}
function monitoringNotificationAction(item){
  return item.read_at?'<span class="small muted">已读</span>':`<button type="button" data-monitor-notification-read="true" data-notification-id="${esc(item.id)}">标记已读</button>`;
}
async function renderMonitoring(){
  heading('运行监控','先看运行状态，再决定是否需要在中心主机处理。','<button data-monitor-refresh="true" class="primary">刷新状态</button>');
  $('#content').innerHTML='<section class="panel"><p class="muted">正在检查工作台运行状态…</p></section>';
  try{
    const [result,release]=await Promise.all([api('/api/system/monitoring'),api('/api/system/release')]);
    if(state.page!=='monitoring')return;
    const summary=result.status==='pass'?'当前运行正常':result.status==='warning'?'有事项需要检查':result.status==='critical'?'有事项需要立即处理':'有状态暂时无法核对';
    const alerts=result.alerts||[];
    const notifications=result.notifications||[];
    const version=release.status==='pass'?`<strong>${esc(release.version)}</strong>`:'<strong>暂时无法核对</strong>';
    const releaseHistory=Array.isArray(release.history)?release.history.slice(0,5):[];
    const releaseHistoryHtml=releaseHistory.length?`<ul class="next-list release-history">${releaseHistory.map(item=>`<li><p>${esc({upgrade:'升级',rollback:'回退'}[item.operation]||'发布操作')} · ${esc({success:'成功',failed:'失败',rollback_failed:'恢复失败',started:'进行中'}[item.status]||'待核对')}</p><small>${esc(item.from_version)} → ${esc(item.to_version)} · ${esc(WorkflowUI.recordDate(item.finished_utc||item.started_utc||''))}</small></li>`).join('')}</ul>`:'<p class="muted">尚无升级或回退记录。</p>';
    const unack=result.unacknowledged_alert_count??alerts.filter(check=>check.alert_state!=='acknowledged').length;
    const inbox=`<section class="panel section-gap"><div class="panel-heading"><h2>通知收件箱</h2><span class="small muted">${notifications.filter(item=>!item.read_at).length} 条未读</span></div><p class="small muted">仅记录运行告警出现、恢复和再次出现；不发送邮件或外部通知，也不会改变告警确认状态。</p>${notifications.length?`<ul class="next-list">${notifications.slice().reverse().map(item=>`<li><p>${esc(item.title)} · ${esc({opened:'首次出现',reopened:'再次出现',resolved:'已恢复'}[item.action]||'运行变化')}</p><small>${esc(item.message)} · ${esc(WorkflowUI.recordDate(item.created_at))}</small> ${monitoringNotificationAction(item)}</li>`).join('')}</ul>`:'<p class="muted">暂时没有通知事件。</p>'}</section>`;
    $('#content').innerHTML=`<section class="panel"><div class="panel-heading"><h2>${esc(summary)}</h2><span class="small muted">${esc(result.alert_count||0)} 项需要关注 · ${esc(unack)} 项待确认</span></div><p class="small muted">${esc(result.data_boundary)}</p>${inbox}<div class="two-column monitoring-list"><div>${result.checks.map(check=>`<article class="record"><div class="record-main"><p class="record-title">${esc(check.title)} <span class="status ${check.status!=='pass'&&check.status!=='not_applicable'?'attention':''}">${esc(monitoringStatus[check.status]||'需要检查')}</span>${check.alert_state?` <span class="small muted">${esc(monitoringAlertState[check.alert_state]||'')}</span>`:''}</p><p>${esc(check.detail)}</p>${monitoringValue(check)?`<p class="small muted">${monitoringValue(check)}</p>`:''}${check.next_step?`<p class="small muted">下一步：${esc(check.next_step)}</p>`:''}${check.status!=='pass'&&check.status!=='not_applicable'?monitoringAction(check):''}</div></article>`).join('')}</div><aside class="panel side-check"><div class="panel-heading"><h2>当前版本</h2></div><p>${version}</p><p class="small muted">${esc(release.message)}</p>${release.next_step?`<p class="small muted">下一步：${esc(release.next_step)}</p>`:''}<hr><div class="panel-heading"><h2>发布操作记录</h2></div>${releaseHistoryHtml}<hr><div class="panel-heading"><h2>需要关注</h2></div>${alerts.length?`<ul class="next-list">${alerts.map(check=>`<li><p>${esc(check.title)}：${esc(check.detail)}</p>${check.next_step?`<small>${esc(check.next_step)}</small>`:''}${monitoringAction(check)}</li>`).join('')}</ul>`:'<p class="muted">目前没有需要立即处理的运行问题。</p>'}</aside></div></section>`;
  }catch(error){if(state.page==='monitoring')notice(error.message,true);}
}
function render(){
  if(state.renderedPage!==state.page){state.renderedPage=state.page;state.navigationGeneration++;if(state.dialogOwner.startsWith('office')&&$('#detail').open)$('#detail').close();}
  if(state.page!=='agents'&&window.HarnessUI)window.HarnessUI.leave();
  document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page===(['cashbook','bank','obligations','reimbursements','planning'].includes(state.page)?'finance':state.page==='stock'?'admin':state.page)));renderIAContext();
  if(state.page!=='office'&&window.OfficeUI){window.OfficeUI.leave();if(state.dialogOwner==='office'&&$('#detail').open)$('#detail').close();}
  if(state.page!=='office-money'&&window.OfficeMoneyUI)window.OfficeMoneyUI.leave();
  if(state.page!=='office-inventory'&&window.OfficeInventoryUI)window.OfficeInventoryUI.leave();
  if(state.page!=='office-people'&&window.OfficePeopleUI)window.OfficePeopleUI.leave();
  if(state.page!=='office-business'&&window.OfficeBusinessUI)window.OfficeBusinessUI.leave();
  if(!['office','office-receipts'].includes(state.page)&&window.OfficeReceiptsUI)window.OfficeReceiptsUI.leave();
  if(state.page!=='office-attribution'&&window.OfficeAttributionUI)OfficeAttributionUI.leave();
  if(state.page!=='office-work'&&window.OfficeWorkUI)OfficeWorkUI.leave();
  if(state.page!=='office-workflows'&&window.OfficeWorkflowUI)OfficeWorkflowUI.leave();
  if(state.page!=='office-agents'&&window.OfficeAgentUI)OfficeAgentUI.leave();
  Object.keys(REACT_PAGES).forEach(page=>{if(state.page!==page)window.ErpReact?.unmount(page);});
  if(REACT_PAGES[state.page]){
    heading(REACT_PAGES[state.page].title,REACT_PAGES[state.page].description,'');
    if(window.ErpReact?.has(state.page))window.ErpReact.mount(state.page,$('#content'));
    else $('#content').innerHTML='<section class="panel"><p>页面组件未加载，请刷新后重试。</p></section>';
  }else if(state.page==='office-agents'){
    void OfficeAgentUI.render();
  }else if(state.page==='office-workflows'){
    void OfficeWorkflowUI.render();
  }else if(state.page==='office-work'){
    void OfficeWorkUI.render();
  }else if(state.page==='office-attribution'){
    void OfficeAttributionUI.render();
  }else if(state.page==='office-receipts'){
    void OfficeReceiptsUI.render();
  }else if(state.page==='office-people'){
    void OfficePeopleUI.render();
  }else if(state.page==='office-business'){
    void OfficeBusinessUI.render();
  }else if(state.page==='office-inventory'){
    void OfficeInventoryUI.render();
  }else if(state.page==='office-money'){
    void OfficeMoneyUI.render();
  }else if(state.page==='office'){
    void OfficeUI.render();
  }else if(state.page==='erp'){
    void ErpUI.render();
  }else if(state.page==='overview'){
    heading('今天，把这些事办完','先核对，再确认。每个职能夹里的事项都能继续办理。','<button data-refresh="true">刷新事项</button>');
    $('#content').innerHTML=`<div class="domain-strip">${['legal','people','admin'].map(d=>`<button data-page="${d}"><strong>${labels[d]}</strong><span>${state.records[d].length} 条记录 · ${state.checks[d].length} 项待跟进</span></button>`).join('')}</div><section class="panel"><div class="panel-heading"><h2>需要你处理</h2><span class="small muted">按各职能的记录汇总</span></div>${['legal','people','admin'].map(d=>`<section class="section-gap"><h3>${labels[d]}</h3>${checkList(d)}</section>`).join('')}</section>`;
  }else if(state.page==='monitoring'){
    renderMonitoring();
  }else if(state.page==='workflows'){
    WorkflowUI.render();
  }else if(state.page==='reminders'){
    ReminderUI.render();
  }else if(state.page==='cashbook'){
    CashUI.render();
  }else if(state.page==='bank'){
    BankUI.render();
  }else if(state.page==='obligations'){
    ObligationUI.render();
  }else if(state.page==='reimbursements'){
    ReimbursementUI.render();
  }else if(state.page==='planning'){
    FinancePlanningUI.render();
  }else if(state.page==='stock'){
    StockUI.render();
  }else if(state.page==='finance'){
    heading('财务票据与收付款','票据、费用报销、实际收付款与往来结算分别留存依据。','<button data-page="planning">资金计划与费用分析</button><button data-exp="list">费用报销</button><button data-obli="list">应收应付与到期跟进</button><button data-cash="list" class="primary">收付款记录与采购核对</button>');
    $('#content').innerHTML='<section class="panel intro"><h2>票据独立工作台</h2><p>票据使用原有应用和独立票据数据。打开后需单独登录，不与人力、行政和合同台账混存。</p><ul class="finance-steps"><li>收件 / 上传</li><li>识别与核对</li><li>确认归档</li><li>搜索 / 月包</li></ul><p id="finance-status" class="muted">正在核对启动状态…</p><div id="finance-link"></div></section>';
    api('/api/finance').then(info=>{if(state.page!=='finance')return;$('#finance-status').textContent=info.message;if(info.running && safeFinanceUrl(info.url))$('#finance-link').innerHTML=`<a class="link-button" target="_blank" rel="noopener noreferrer" href="${esc(info.url)}">打开票据工作台 ↗</a>`;}).catch(e=>notice(e.message,true));
  }else if(state.page==='agents'){
    heading('智能体中心','先让助手整理线索，再由你确认任何业务动作。');
    $('#content').innerHTML=`<section class="panel agent-panel"><div class="panel-heading"><h2>选择职能助手</h2><span class="small muted">按现有记录核对，不代替专业判断</span></div><div class="agent-cards">${[['finance','财务智能体','票据核对与归档'],['legal','法务智能体','合同事实与履约提醒'],['people','人力智能体','入离职与交接清单'],['admin','行政智能体','申请、资产与办理']].map(([id,name,purpose])=>`<button class="agent-card" data-agent="${id}"><strong>${name}</strong><span>${purpose}</span></button>`).join('')}</div><form id="agent-form" hidden><label>当前助手<select id="agent-domain" name="domain"><option value="finance">财务智能体</option><option value="legal">法务智能体</option><option value="people">人力智能体</option><option value="admin">行政智能体</option></select></label><label>关联办理记录（可选）<select id="agent-case-id" name="case_id"><option value="">不关联记录，只查看本职能待办</option></select></label><p class="small muted">想核对某条流程的下一步、缺件、进度或历史依据，请先选中这条记录。票据原件仍在独立票据工作台核对。</p><label>你想了解什么？<textarea name="question" minlength="2" maxlength="2000" placeholder="例如：这条流程还缺什么材料？" required></textarea></label><label>重点核对<select name="focus"><option value="">按问题判断</option><option value="next">下一步</option><option value="missing">缺少材料</option><option value="blockers">受阻原因</option><option value="progress">办理进度</option><option value="history">历史依据</option></select></label>${testCheck}<div class="form-footer"><button type="button" class="quiet" data-agent-intent="true">识别意图</button><button class="primary">核对当前记录</button></div></form><div id="agent-intent-result" role="status"></div><div id="agent-result"></div></section><section class="panel section-gap"><div class="panel-heading"><h2>由助手发起办理</h2><span class="small muted">先提议，经你确认后才建立流程记录</span></div><p class="small muted">仅能从已启用模板建立待办；不会自动完成步骤、付款、签署、用印或发薪。业务材料请在流程页填写。</p><form id="agent-workflow-form"><div class="field-grid"><label>职能<select id="agent-workflow-domain" name="domain">${['finance','legal','people','admin'].map(id=>`<option value="${id}" ${agentFlow.domain===id?'selected':''}>${labels[id]}</option>`).join('')}</select></label><label>办理模板<select id="agent-workflow-template" name="template_id" required><option value="">正在加载…</option></select></label><label id="agent-workflow-subject-wrap" hidden>办理对象<select id="agent-workflow-subject" name="subject_id"><option value="">请选择办理对象</option></select></label></div><div class="form-footer"><button class="primary">生成待确认建议</button></div></form><div id="agent-workflow-proposals" role="status"></div></section>`;
    $('#agent-form textarea[name="question"]').closest('label').insertAdjacentHTML('beforebegin','<p id="agent-read-model-warning" class="small muted" hidden>未指定核对重点时，提问可能交给中心主机上的模型判断方向。请勿填写密码或粘贴完整原件；台账内容不会交给模型。</p>');
    $('#agent-workflow-form').insertAdjacentHTML('beforebegin',`<form id="agent-workflow-suggest-form"><label>描述想办理的事<textarea name="question" minlength="2" maxlength="500" placeholder="例如：办公室打印机坏了，需要安排报修" required></textarea></label>${testCheck}<div class="form-footer"><button class="primary" disabled>匹配办理模板</button></div></form><p id="agent-workflow-suggest-status" class="small muted" role="status">正在检查流程匹配…</p><div id="agent-workflow-suggest-result" role="status"></div><p class="small muted">也可以直接在下面手动选择模板。请先核对匹配结果，再确认是否建立办理记录。</p>`);
    $('#agent-result').insertAdjacentHTML('beforebegin','<div id="agent-conversation-tools" class="section-gap" hidden><label>这条流程的对话<select id="agent-conversation-id"><option value="">开始新对话</option></select></label><p class="small muted">提问和答复保存在内网中心主机，重新登录后可以继续。请勿填写密码；旧答复如遇办理记录变化，请重新核对。</p></div>');
    $('#content').lastElementChild.insertAdjacentHTML('beforebegin',`<section class="panel section-gap knowledge-panel"><div class="panel-heading"><h2>查公司制度与知识</h2><span class="small muted">原文摘录与票据元数据分开显示，不生成专业结论</span></div><p class="small muted">输入制度或业务关键词；也可输入“票据/发票/收件箱”查看当前待核摘要。不要粘贴票据、合同、员工资料；使用前请再核对原文。</p><form id="knowledge-form"><label>想查什么？<input name="query" minlength="2" maxlength="300" placeholder="例如：知识库的更新流程，或待核发票" required></label><div class="form-footer"><button class="primary" disabled>检索知识</button></div></form><p id="knowledge-status" class="small muted" role="status">正在检查知识检索…</p><div id="knowledge-result"></div></section>`);
    loadAgentKnowledgeStatus().catch(error=>{$('#knowledge-status').textContent=error.message;});
    for(const id of ['agent-form','agent-workflow-suggest-form','knowledge-form']){
      const form=$('#'+id);form.querySelector('.form-footer').insertAdjacentHTML('beforebegin',cloudAdviceCheck);
    }
    $('#agent-read-model-warning').textContent='独立问答可在本次授权后使用硅基流动。关联流程的已保存对话目前仍按本地规则核对；请勿填写密码。模型不能批准、付款、签署、用印或发薪。';
    if(window.AgentContextUI&&window.HarnessUI)window.AgentContextUI.mount();
    else{loadAgentWorkflow().catch(error=>notice(error.message,true));if(window.HarnessUI)window.HarnessUI.render();}
  }else{
    const d=state.page;
    heading(labels[d],{legal:'对照原文确认事实，再跟进履约和到期事项。',people:'入职、在职与离职事项，按清单逐项核对。',admin:'申请、批准、办理和归档；物品领用与员工交接关联。'}[d],`<button data-export="${d}">导出本职能记录</button><button class="primary" data-new="${d}">新增${d==='legal'?'合同':d==='people'?'员工':'行政申请'}</button>`);
    if(d==='legal')$('#page-actions').insertAdjacentHTML('afterbegin','<button data-legal-library-action="list">合同模板与标准条款</button>');
    if(d==='people')$('#page-actions').insertAdjacentHTML('afterbegin','<button data-payroll="list">工资资料与结算核对</button><button data-policy="list">制度与材料查找</button><button data-recruitment="list">招聘与入职交接</button><button data-time-request="list">考勤、请假与加班</button>');
    if(d==='admin')$('#page-actions').insertAdjacentHTML('afterbegin','<button data-service-list>报修与服务请求</button><button data-renew-list="subscription">办公账号与订阅</button><button data-renew-list>证照与服务续期</button><button data-meet-list>会议决议</button><button data-doc-list>文件档案与借阅</button><button data-seal-list>用印办理</button><button data-stock="list">耗材库存</button><button data-asset-action="inventories">资产盘点</button>');
    $('#content').innerHTML=`<div class="two-column"><section class="panel"><div class="panel-heading"><h2>事项台账</h2><span class="count">${state.records[d].length} 条</span></div>${recordList(d)}</section><aside class="panel side-check"><div class="panel-heading"><h2>办理检查</h2><button class="quiet small" data-check="${d}">重新检查</button></div><p class="readonly-check">依据现有记录检查缺项和期限，未使用云模型。</p>${checkList(d)}</aside></div>`;
  }
}
async function loadAgentKnowledgeStatus(){
  const result=await api('/api/agents/knowledge/status');
  if(state.page!=='agents'||!$('#knowledge-form'))return;
  $('#knowledge-status').textContent=result.message;
  $('#knowledge-form button.primary').disabled=!(result.configured||result.receipt_metadata_configured);
}
function renderAgentKnowledge(result){
  const rows=result.results||[];
  const receiptRows=result.receipt_results||[];
  const warnings=result.warnings||[];
  const answerCitations=result.answer_citations||[];
  const renderRow=row=>`<article class="knowledge-hit"><h3>${esc(row.title)}</h3><p class="small muted">状态 ${esc(row.status)} · ${row.source_kind==='receipt_inbox_metadata'?'来源 票据工作台元数据':'原文件 '+esc(row.version)} · 截至 ${esc(row.as_of)}</p><p class="knowledge-excerpt">${esc(row.excerpt)}</p><p class="small muted">${row.source_kind==='receipt_inbox_metadata'?'当前摘要：':'原文：'}${esc(row.citation)}</p></article>`;
  const receiptHeading=receiptRows.length?'<h3 class="section-gap">票据收件箱元数据摘要</h3>':'';
  const receiptAnswer=result.receipt_answer||'';
  $('#knowledge-result').innerHTML=`<div class="agent-result"><p>${esc(result.answer||receiptAnswer)}</p>${receiptAnswer&&result.answer?`<p>${esc(receiptAnswer)}</p>`:''}${warnings.length?`<div class="note-block danger"><strong>仍需人工核对</strong><ul>${warnings.map(item=>`<li>${esc(item)}</li>`).join('')}</ul></div>`:''}${answerCitations.length?`<p class="small muted">回答引用：${esc(answerCitations.join('、'))}</p>`:''}${rows.map(renderRow).join('')}${receiptHeading}${receiptRows.map(renderRow).join('')}${result.skipped?`<p class="small muted">另有 ${esc(result.skipped)} 条结果未通过原文件或权限核对，已隐藏。</p>`:''}${result.receipt_skipped?`<p class="small muted">另有 ${esc(result.receipt_skipped)} 条票据摘要未匹配当前检索词。</p>`:''}<p class="small muted">${esc(result.data_boundary)}</p></div>`;
}
async function loadAgentWorkflow(){
  const domain=agentFlow.domain;
  const loadToken=agentFlow.workflowLoadToken=(agentFlow.workflowLoadToken||0)+1;
  const loadSession=state.csrf,loadNavigation=state.navigationGeneration;
  const [templates,subjects,proposals,modelStatus,intentStatus,lifecycleSubjects]=await Promise.all([
    api(`/api/workflows/${domain}/templates`),api(`/api/workflows/${domain}/subjects`),api('/api/agent-runs/proposals'),
    api('/api/agents/workflow-suggestion/status').catch(()=>({configured:false,message:'流程匹配暂不可用，请直接选择模板。'})),
    api('/api/agents/workflow-intent/status').catch(()=>({configured:false,message:'规则匹配暂不可用，请直接选择模板。'})),
    domain==='people'?api('/api/workflows/people/lifecycle-subjects'):Promise.resolve([])]);
  if(state.page!=='agents'||agentFlow.domain!==domain||agentFlow.workflowLoadToken!==loadToken||state.csrf!==loadSession||state.navigationGeneration!==loadNavigation)return;
  agentFlow.templates=templates.filter(row=>row.data.status==='active');
  agentFlow.subjects=subjects.concat(lifecycleSubjects);agentFlow.proposals=proposals;
  agentFlow.modelConfigured=modelStatus.configured===true;
  agentFlow.intentConfigured=intentStatus.configured===true;
  $('#agent-read-model-warning').hidden=!agentFlow.modelConfigured;
  const select=$('#agent-workflow-template');
  select.innerHTML=agentFlow.templates.length?'<option value="">请选择办理模板</option>'+agentFlow.templates.map(row=>`<option value="${esc(row.id)}">${esc(row.data.definition.name)} · 第 ${row.data.revision} 版</option>`).join(''):'<option value="">请先到流程办理页启用模板</option>';
  $('#agent-workflow-suggest-status').textContent=agentFlow.modelConfigured?'可按问题匹配流程；需要云端处理时，请先确认。':agentFlow.intentConfigured?'可按关键词匹配流程；也可以直接选择模板。':'暂时不能匹配流程，请直接选择模板。';
  $('#agent-workflow-suggest-form button.primary').disabled=!(agentFlow.modelConfigured||agentFlow.intentConfigured)||!agentFlow.templates.length;
  $('#agent-workflow-form button.primary').disabled=true;
  updateAgentWorkflowSubject();renderAgentWorkflowProposals();
}
function updateAgentWorkflowSubject(){
  const row=agentFlow.templates.find(item=>item.id===$('#agent-workflow-template')?.value);
  const bound=row?.data.definition.steps.some(step=>(step.action||'record')!=='record');
  const wrap=$('#agent-workflow-subject-wrap');if(!wrap)return;
  wrap.hidden=!bound;
  const select=$('#agent-workflow-subject');
  select.required=!!bound;
  const definition=row?.data.definition||{steps:[]},code=definition.code;
  const uses=prefix=>definition.steps.some(step=>step.action?.startsWith(prefix));
  const legalKind=uses('legal.review_')?'contract_review':uses('legal.document_')?'contract_document':'contract';
  const financeKind=uses('finance.expense_')?'reimbursement':uses('finance.obligation_')?'obligation':uses('finance.handover_')?'handover':null;
  const lifecycleKind=({'B-08-PROBATION':'probation','B-08-ASSIGNMENT':'assignment','B-08-LABOR':'labor'})[code];
  const payroll=code==='H10-PAYROLL';
  const subjects=agentFlow.subjects.filter(item=>{
    if(agentFlow.domain==='legal')return item.kind===legalKind;
    if(agentFlow.domain==='finance')return !financeKind||item.kind===financeKind;
    if(agentFlow.domain==='people')return payroll?item.kind==='people_payroll':lifecycleKind?item.kind==='people_lifecycle'&&item.lifecycle_kind===lifecycleKind:item.kind==='employee';
    if(agentFlow.domain==='admin'){
      if(code==='B-11-INVENTORY')return item.kind==='asset_inventory'&&item.evidence_backed&&['open','closed'].includes(item.status);
      if(code==='B-11-REPAIR')return item.kind==='asset'&&['available','loaned'].includes(item.status);
      if(code==='B-14-LINKED')return item.kind==='document_archive';
      if(code==='B-13-LINKED')return item.kind==='meeting'&&item.evidence_backed;
      if(code==='B-12-LINKED')return item.kind==='renewal'&&!!item.cycle_id;
      if(code==='B-10-LINKED')return item.kind==='purchase'&&item.evidence_backed&&!['cancelled','rejected'].includes(item.status);
      if(uses('admin.loan')||uses('admin.return'))return item.kind==='asset';
      return item.kind!=='document_archive'&&!item.evidence_backed&&!item.cycle_id;
    }
    return true;
  });
  const subjectValue=item=>{
    if(agentFlow.domain==='admin'&&code==='B-12-LINKED')return item.cycle_id;
    if(agentFlow.domain==='legal'&&legalKind!=='contract'||agentFlow.domain==='people'&&(payroll||lifecycleKind)||agentFlow.domain==='finance'&&financeKind==='handover')return item.id.slice(item.id.indexOf(':')+1);
    return item.id;
  };
  select.innerHTML='<option value="">请选择办理对象</option>'+subjects.map(item=>`<option value="${esc(subjectValue(item))}">${esc(item.label)} · ${esc(item.code||'')}</option>`).join('');
  let hint=$('#agent-workflow-hint');
  if(!hint){$('#agent-workflow-form .form-footer').insertAdjacentHTML('beforebegin','<p id="agent-workflow-hint" class="small muted" hidden>此模板需要已有办理对象。请先到对应职能建立记录，再回来发起办理。</p>');hint=$('#agent-workflow-hint');}
  hint.hidden=!bound||subjects.length>0;
  $('#agent-workflow-form button.primary').disabled=!row||(bound&&!subjects.length);
}
function renderAgentAttention(result){
  const form=$('#agent-form');if(!form)return;
  let target=$('#agent-attention');
  if(!target){form.insertAdjacentHTML('afterend','<section id="agent-attention" class="panel section-gap" aria-live="polite"></section>');target=$('#agent-attention');}
  const items=(result?.items||[]).slice(0,5);
  target.innerHTML=items.length?`<div class="panel-heading"><h3>已触发的主动提醒</h3><span class="small muted">${items.length} 条 · 仍需人工核对</span></div><ul class="next-list">${items.map(item=>`<li><strong>${esc(item.case_title)}：${esc(item.title)}</strong><p class="small muted">${esc(attentionTriggers[item.trigger_reason]||'需要重新核对')} · 到期 ${esc(item.due||'未登记')}</p><p class="small">下一步：${esc(item.next_action||'打开办理记录并核对当前步骤。')}</p></li>`).join('')}</ul><p class="small muted">提醒队列只读，不会自动办理；请打开原办理记录核对后再操作。</p>`:'<p class="small muted">当前没有已经触发的主动提醒；扫描结果会在这里显示，仍需你人工核对。</p>';
}
async function loadAgentCases(){
  const form=$('#agent-form');if(!form)return;
  const domain=form.domain.value;
  const loadToken=form._agentCasesRequest=(form._agentCasesRequest||0)+1;
  const loadSession=state.csrf,loadNavigation=state.navigationGeneration;
  const [rows,attention]=await Promise.all([
    api(`/api/agents/${encodeURIComponent(domain)}/workflow-cases`),
    api(`/api/reminders/${encodeURIComponent(domain)}/attention?limit=5`).catch(()=>({items:[]})),
  ]);
  if(state.page!=='agents'||!form.isConnected||$('#agent-form')!==form||form.domain.value!==domain||form._agentCasesRequest!==loadToken||state.csrf!==loadSession||state.navigationGeneration!==loadNavigation)return;
  renderAgentAttention(attention);
  const selected=agentGuide.domain===domain?agentGuide.selected:'';
  const previousConversation=agentGuide.domain===domain?agentGuide.conversation?.id:'';
  agentGuide.domain=domain;agentGuide.cases=rows;
  const control=$('#agent-case-id');
  control.innerHTML='<option value="">不关联记录，只查看本职能待办</option>'+rows.map(row=>`<option value="${esc(row.id)}">${esc(row.title)} · ${esc({active:'办理中',paused:'已暂停',completed:'已结案',cancelled:'已取消'}[row.status]||'待核对')}</option>`).join('');
  control.value=rows.some(row=>row.id===selected)?selected:'';
  agentGuide.selected=control.value;
  const focus=form.querySelector('[name="focus"]');
  focus.disabled=!control.value;
  if(focus.disabled)focus.value='';
  await loadAgentConversation(previousConversation);
}
async function openAgentCase(domain,caseId){
  if(!['finance','legal','people','admin'].includes(domain))throw new Error('请选择有效的职能。');
  agentFlow.domain=domain;agentGuide.domain=domain;agentGuide.selected=caseId;agentGuide.conversation=null;
  state.page='agents';render();
  const form=$('#agent-form');form.hidden=false;form.domain.value=domain;
  $('#agent-workflow-domain').value=domain;
  await loadAgentCases();
  if(state.page!=='agents'||!form.isConnected)return;
  if(form.case_id.value!==caseId)throw new Error('原流程暂不可用，请回到工作项重新选择。');
  form.question.focus();
}
function renderAgentConversation(result){
  const target=$('#agent-result');if(!target)return;
  if(!result){target.innerHTML='<div class="agent-result"><p>这条流程还没有选中的对话。提出问题后，会从当前办理记录开始核对。</p></div>';return;}
  const turns=result.data.turns||[];
  const stateLabels={pending:'待办理',done:'已记录完成',skipped:'已说明不适用'};
  const applicabilityLabels={active:'本次需要',inactive:'本次不适用',undecided:'待补条件'};
  const stale=turns.some(turn=>turn.needs_recheck);
  const staleMessage=turns.at(-1)?.needs_recheck?'办理记录后来发生了变化，请按当前状态重新提问。':'历史答复包含旧版本，请以最新核对结果为准。';
  const history=turns.slice().reverse().map((turn,index)=>{
    const evidence=(turn.evidence||[]).map(item=>item.label||item.message).filter(Boolean);
    return `<details class="agent-turn" ${index===0?'open':''}><summary>${esc(turn.question)} · ${esc(WorkflowUI.recordDate(turn.at))}${turn.needs_recheck?' · 需重新核对':''}</summary><p>${esc(turn.answer)}</p>${turn.needs_recheck?'<p class="small attention">这条旧答复需要重新核对，请勿直接沿用。</p>':''}${evidence.length?`<p class="small muted">依据：${esc(evidence.join('、'))}</p>`:''}<p class="small muted">接下来：${esc((turn.next_steps||[]).join('；'))}</p></details>`;
  }).join('');
  const plan=result.plan.map(step=>`<li><strong>${esc(step.title)}</strong> · ${esc(applicabilityLabels[step.applicability]||'待核对')} · ${esc(stateLabels[step.status]||'待核对')}${step.blockers?.length?`<small>${esc(step.blockers[0])}</small>`:''}</li>`).join('');
  target.innerHTML=`<div class="agent-result"><p class="eyebrow">${esc(labels[agentGuide.domain])} · ${esc(result.case.title)}</p>${stale?`<p class="attention">${staleMessage}</p>`:''}<h3>对话记录</h3>${history||'<p>还没有提问。输入问题后，会按这条流程的现状给出提示。</p>'}<h3 class="section-gap">${result.current_plan_available===false?'当前办理情况':'当前办理计划'}</h3>${result.current_plan_available===false?'<p>本次只核对保存的历史依据。要了解当前待办，请重新选择“下一步”或打开办理记录。</p>':''}${result.missing_materials.length?`<p>待补材料：${esc(result.missing_materials.join('、'))}</p>`:''}<ol class="agent-plan">${plan}</ol><button type="button" data-agent-case-open="${esc(result.case.id)}" data-agent-case-domain="${esc(agentGuide.domain)}">打开这条办理记录</button><p class="small muted">${esc(result.data_boundary)}</p></div>`;
  target.querySelectorAll('.agent-turn').forEach((node,index)=>{const turn=turns.slice().reverse()[index];node.insertAdjacentHTML('beforeend',PeoplePolicyUI.citations(turn.evidence,turn.needs_recheck));});
}
function agentConversationContext(form=$('#agent-form')){
  const target=$('#agent-result'),choice=$('#agent-conversation-id');
  const domain=form?.domain?.value,caseId=form?.case_id?.value;
  const csrf=state.csrf,navigation=state.navigationGeneration,revision=form?._agentContextRevision||0;
  const question=form?.question?.value,focus=form?.querySelector('[name="focus"]')?.value;
  const synthetic=form?.synthetic?.checked;
  const isCurrent=()=>state.page==='agents'&&Boolean(csrf)&&state.csrf===csrf&&
    state.navigationGeneration===navigation&&form?.isConnected!==false&&$('#agent-form')===form&&
    $('#agent-result')===target&&$('#agent-conversation-id')===choice&&
    ['finance','legal','people','admin'].includes(domain)&&form.domain.value===domain&&
    form.case_id.value===caseId&&agentGuide.domain===domain&&agentGuide.selected===caseId&&
    (form._agentContextRevision||0)===revision&&form.question.value===question&&
    form.querySelector('[name="focus"]')?.value===focus&&form.synthetic?.checked===synthetic;
  return {form,target,choice,domain,caseId,isCurrent};
}
function validAgentConversation(result,owner,id=null){
  return result&&result.kind==='agent_conversation'&&typeof result.id==='string'&&
    Number.isInteger(result.version)&&result.version>0&&result.data?.case_id===owner.caseId&&
    result.case?.id===owner.caseId&&(result.domain===undefined||result.domain===owner.domain)&&
    (id===null||result.id===id)&&Array.isArray(result.data.turns)&&Array.isArray(result.plan)&&
    Array.isArray(result.missing_materials);
}
async function submitAgentConversation(form,data,payload){
  const owner=agentConversationContext(form);
  form._agentQuestionOwner=owner.isCurrent;
  if(!owner.isCurrent()||!owner.caseId)return false;
  const request=form._agentAskRevision=(form._agentAskRevision||0)+1;
  let conversation=agentGuide.conversation;
  if(conversation&&!validAgentConversation(conversation,owner))throw new Error('对话与所选流程不一致，请刷新页面重新核对。');
  let id=conversation?.id||'',choice=owner.choice.value;
  const current=()=>owner.isCurrent()&&form._agentAskRevision===request&&
    owner.choice.value===choice&&(agentGuide.conversation?.id||'')===id;
  form._agentQuestionOwner=current;
  if(!current())return false;
  if(!conversation){
    form._startKey ||= crypto.randomUUID();
    let started;
    try{
      started=await api('/api/agents/'+encodeURIComponent(owner.domain)+'/conversations',
        {case_id:owner.caseId,key:form._startKey,synthetic:payload.synthetic},{},current);
    }catch(error){
      if(!current())return false;
      if(error.status)throw error;
      throw new Error('新对话结果尚未确认，请检查连接后重试，或重新选择这条流程核对。',{cause:error});
    }
    if(!current()||!started)return false;
    if(!validAgentConversation(started,owner))throw new Error('新对话与所选流程不一致，请刷新页面重新核对。');
    conversation=started;id=started.id;agentGuide.conversation=started;delete form._startKey;
  }
  const previous=form._agentPendingTurn;
  if(previous){
    const bound=JSON.parse(previous.identity);
    if(bound.domain!==owner.domain||bound.case_id!==owner.caseId||bound.id!==id||bound.csrf!==state.csrf)
      throw new Error('上一轮提问已不属于当前对话，请重新选择对话后核对。');
    let receipt;
    try{
      receipt=await api('/api/agents/'+encodeURIComponent(owner.domain)+'/conversations/'+encodeURIComponent(id)+'/turn-result',
        previous.payload,{},current);
    }catch(error){
      if(!current())return false;
      throw new Error('上一轮提问结果暂时无法核实，请检查连接后重试，或重新选择这条对话。',{cause:error});
    }
    if(!current()||!receipt)return false;
    if(receipt.mutated!==false||!['saved','not_observed'].includes(receipt.state)||
       !validAgentConversation(receipt.conversation,owner,id))
      throw new Error('上一轮回执与所选对话不一致，请重新选择对话后核对。');
    const sameQuestion=data.question===previous.payload.question&&(data.focus||null)===previous.payload.focus&&
      payload.synthetic===previous.payload.synthetic;
    if(receipt.state==='saved'){
      const recovered=receipt.conversation.data.turns.find(turn=>turn.id===receipt.turn_id);
      if(!recovered||recovered.question!==previous.payload.question)
        throw new Error('上一轮回执与原问题不一致，请重新核对对话。');
      if(form._agentPendingTurn===previous){delete form._agentPendingTurn;delete form._turnKey;}
      conversation=receipt.conversation;agentGuide.conversation=conversation;
      if(sameQuestion){
        renderAgentConversation(conversation);
        const refreshed=await loadAgentConversation(conversation.id);
        if(refreshed&&owner.isCurrent()&&form._agentAskRevision===request)
          notice('已找回上一轮答复，没有重复提问。');
        return true;
      }
    }else if(!sameQuestion){
      throw new Error('上一轮结果还没有查到，请先重试原问题，或重新选择这条对话核对。');
    }
  }
  const values={question:data.question,focus:data.focus||null,synthetic:payload.synthetic,
    version:conversation.version};
  const identity=JSON.stringify({domain:owner.domain,case_id:owner.caseId,id,csrf:state.csrf,...values});
  if(form._agentPendingTurn&&form._agentPendingTurn.identity!==identity)
    throw new Error('上一轮提问结果尚未核实，请刷新页面核对对话后再提交新问题。');
  form._turnKey ||= crypto.randomUUID();
  const pending=form._agentPendingTurn ||= {identity,payload:{...values,key:form._turnKey}};
  let result;
  try{
    result=await api('/api/agents/'+encodeURIComponent(owner.domain)+'/conversations/'+encodeURIComponent(id)+'/turns',
      pending.payload,{},current);
  }catch(error){
    if(current()&&error.status&&error.status<500&&form._agentPendingTurn===pending){
      delete form._agentPendingTurn;delete form._turnKey;
    }
    if(!current())return false;
    if(error.status)throw error;
    throw new Error('这轮提问结果尚未确认，请检查连接后重试相同问题，或重新选择对话核对。',{cause:error});
  }
  if(!current()||!result)return false;
  if(!validAgentConversation(result,owner,id))throw new Error('这轮答复与所选对话不一致，请刷新页面重新核对。');
  if(form._agentPendingTurn===pending){delete form._agentPendingTurn;delete form._turnKey;}
  agentGuide.conversation=result;renderAgentConversation(result);
  const refreshed=await loadAgentConversation(result.id);
  if(!refreshed||!owner.isCurrent()||form._agentAskRevision!==request)return false;
  choice=owner.choice.value;id=agentGuide.conversation?.id||'';
  if(id===result.id&&choice===id)notice('已保存这轮对话，请按当前办理记录核对。');
  return true;
}
async function loadAgentConversation(preferredId=''){
  const strictPreferred=arguments[1]===true;
  const owner=agentConversationContext(),{form,domain,caseId,choice}=owner;
  const tools=$('#agent-conversation-tools');
  if(!tools||!choice||!owner.isCurrent())return false;
  const request=form._agentConversationRead=(form._agentConversationRead||0)+1;
  let selectedChoice=choice.value;
  const current=()=>owner.isCurrent()&&form._agentConversationRead===request&&choice.value===selectedChoice;
  tools.hidden=!caseId;
  if(!caseId){agentGuide.conversation=null;owner.target.innerHTML='';return true;}
  try{
    const rows=await api('/api/agents/'+encodeURIComponent(domain)+'/conversations?case_id='+encodeURIComponent(caseId),undefined,{},current);
    if(!current()||!rows)return false;
    if(!Array.isArray(rows)||rows.some(row=>typeof row.id!=='string'||row.case_id!==caseId))
      throw new Error('对话列表与所选流程不一致，请刷新页面重新核对。');
    rows.sort((left,right)=>(right.last_at||'').localeCompare(left.last_at||''));
    choice.innerHTML='<option value="">开始新对话</option>'+rows.map(row=>'<option value="'+esc(row.id)+'">'+(row.last_at?esc(WorkflowUI.recordDate(row.last_at)):'尚未提问')+' · '+row.turn_count+' 轮</option>').join('');
    const selected=rows.find(row=>row.id===preferredId)||(strictPreferred&&preferredId?null:rows[0]);
    choice.value=selected?.id||'';selectedChoice=choice.value;
    if(!selected){agentGuide.conversation=null;renderAgentConversation(null);return !(strictPreferred&&preferredId);}
    const result=await api('/api/agents/'+encodeURIComponent(domain)+'/conversations/'+encodeURIComponent(selected.id),undefined,{},current);
    if(!current()||!result)return false;
    if(!validAgentConversation(result,owner,selected.id))throw new Error('对话与所选流程不一致，请刷新页面重新核对。');
    agentGuide.conversation=result;renderAgentConversation(result);return true;
  }catch(error){if(!current())return false;throw new Error('对话暂时无法读取，请检查连接后重新选择这条流程。',{cause:error});}
}
function renderAgentWorkflowProposals(){
  const target=$('#agent-workflow-proposals');if(!target)return;
  const rows=agentFlow.proposals.filter(item=>item.domain===agentFlow.domain&&item.intent===item.domain+'.workflow.start');
  target.innerHTML=rows.length?`<h3 class="section-gap">等待你处理</h3>${rows.map(item=>`<article class="record"><div class="record-main"><p class="record-title">${esc(labels[item.domain])} · ${esc(item.template_name||'模板待核对')}</p><p class="small muted">${item.subject_label?'办理对象：'+esc(item.subject_label)+' · ':''}${item.status==='approved'?'已批准，尚未确认建单结果':'待你确认'}${item.template_active===false?(item.status==='approved'?' · 模板已变化；可核对原建单结果，或撤销建议':' · 模板已变化，请撤销后重新发起'):''}</p></div><div class="actions"><button data-agent-run="${item.status==='approved'?'execute':'confirm'}" data-proposal-id="${esc(item.id)}" ${item.template_active===false&&item.status!=='approved'?'disabled':''}>${item.status==='approved'?'继续核对建单结果':'确认并建立记录'}</button><button data-agent-run="cancel" data-proposal-id="${esc(item.id)}">撤销建议</button></div></article>`).join('')}`:'<p class="small muted section-gap">没有待确认的助手建议。</p>';
  if(typeof window!=='undefined'&&window.AgentRequestUI)window.AgentRequestUI.proposalsChanged();
}
function openDialog(titleText,html,owner=''){
  state.dialogGeneration++;state.dialogOwner=owner;
  if(owner!=='private-people'&&typeof PrivatePeopleUI!=='undefined')void PrivatePeopleUI.leave();
  if(owner!=='private-candidate'&&typeof PrivateCandidatesUI!=='undefined')void PrivateCandidatesUI.leave();
  $('#dialog-title').textContent=titleText;$('#dialog-body').innerHTML=html;$('#dialog-error').textContent='';
  $('#dialog-body').querySelectorAll('select:not([aria-label])').forEach(select=>{
    const label=select.closest('label');
    if(label){const name=[...label.childNodes].filter(node=>node.nodeType===Node.TEXT_NODE).map(node=>node.textContent).join(' ').trim();if(name)select.setAttribute('aria-label',name);}
  });
  if(!$('#detail').open)$('#detail').showModal();$('#detail').scrollTop=0;const first=$('#dialog-body').querySelector('input:not([type="hidden"]),textarea,select,button');(first||$('#close-dialog')).focus({preventScroll:true});
}
$('#detail').addEventListener('keydown',event=>{
  if(event.key!=='Tab'||!$('#detail').open)return;
  const items=[...$('#detail').querySelectorAll('button,a[href],input,select,textarea,[tabindex]')].filter(el=>!el.disabled&&el.tabIndex>=0&&el.getClientRects().length);
  if(!items.length){event.preventDefault();return;}
  const first=items[0],last=items[items.length-1];
  if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
  else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
});
function input(label,name,value='',type='text',extra=''){return `<label>${label}<input name="${name}" type="${type}" value="${esc(value)}" ${extra} required></label>`;}
function summary(rows){return `<dl class="summary">${rows.map(([label,value])=>`<dt>${label}</dt><dd>${esc(value)}</dd>`).join('')}</dl>`;}
function evidenceLocation(sourceDocument,candidate){
  const location=sourceDocument?.locators?.find(item=>candidate.start>=item.start && candidate.end<=item.end);
  if(location?.part==='pdf')return `PDF 第 ${location.page} 页 · 提取文本第 ${location.line} 行`;
  if(location?.part==='word/document.xml')return `Word 正文第 ${location.paragraph} 段`;
  return `提取文本第 ${candidate.line} 行`;
}
const legalFactLabels={title:'合同名称',party:'对方',amount:'金额（元）',due:'履约日期',obligation:'履约事项'};
function renderLegalFactCandidates(form,row){
  const target=form.querySelector('[data-legal-fact-results]');if(!target)return;
  const candidates=form._factCandidates||[];
  candidates.forEach(fact=>{fact.shownCurrent=form.elements.namedItem(fact.field)?.value||'';});
  target.innerHTML=`<p class="small">请对照完整原文选择候选。对方角色、总价/预付款和日期含义仍需你核对；填入候选不会保存或确认合同。</p>${candidates.map((fact,index)=>`<article class="wf-material"><h4>${esc(legalFactLabels[fact.field])}</h4><p>候选：${esc(fact.value)}</p><p class="small">${esc(evidenceLocation(row.data.source_document,fact))}：“${esc(fact.quote)}”</p><p class="small muted">当前填写：${esc(fact.shownCurrent||'空白')}</p><button type="button" data-legal-fact-apply="${index}">填入此候选${fact.shownCurrent&&fact.shownCurrent!==fact.value?'（替换当前填写）':''}</button></article>`).join('')||'<p>未取得可核对候选，请对照原件手动填写；不代表合同没有相关事实。</p>'}`;
}
async function loadLegalFactCandidates(button){
  const form=$('#contract-review'),selection=state.selected;
  if(!form||selection?.domain!=='legal'||form._factPending)return;
  const row=state.records.legal.find(item=>item.id===selection.id);
  if(!row||row.data.status!=='draft')return;
  const csrf=state.csrf,navigation=state.navigationGeneration,dialog=state.dialogGeneration;
  const current=()=>state.csrf===csrf&&state.navigationGeneration===navigation&&state.dialogGeneration===dialog&&state.selected?.domain==='legal'&&state.selected.id===row.id&&$('#detail').open&&$('#contract-review')===form&&form.isConnected&&state.records.legal.some(item=>item.id===row.id&&item.version===row.version&&item.data.source_sha256===row.data.source_sha256&&item.data.status==='draft');
  form._factPending=true;button.disabled=true;form._factCandidates=[];form._factReadCurrent=null;
  const target=form.querySelector('[data-legal-fact-results]');target.textContent='正在提取候选，尚未修改填写内容。';
  try{
    const allow_cloud=allowsCloud(form);
    const result=await api(`/api/legal/records/${encodeURIComponent(row.id)}/fact-candidates`,{version:row.version,source_sha256:row.data.source_sha256,...(!allow_cloud?{confirmed_local_processing:true}:{}),allow_cloud},{},current);
    if(!current()||!result)return;
    if(result.schema!=='legal-fact-candidates/1'||result.record_id!==row.id||result.version!==row.version||result.source_sha256!==row.data.source_sha256||result.mutated!==false||result.requires_human_confirmation!==true||!Array.isArray(result.candidates))throw new Error('候选来源未通过核对，请重新打开合同。');
    form._factCandidates=result.candidates;form._factReadCurrent=current;
    renderLegalFactCandidates(form,row);
    target.insertAdjacentHTML('beforeend',`<p class="small muted">${esc(result.data_boundary||'请对照完整原件核对候选。')}</p>`);
  }catch(error){if(current()){target.textContent=error.message;notice(error.message,true);}}
  finally{if(current()){form._factPending=false;button.disabled=false;}}
}
function applyLegalFactCandidate(button){
  const form=$('#contract-review');
  if(!form||!form._factReadCurrent?.())return;
  const fact=form._factCandidates?.[Number(button.dataset.legalFactApply)];
  if(!fact||!Object.hasOwn(legalFactLabels,fact.field))return;
  const input=form.elements.namedItem(fact.field);
  if(!input)return;
  if(input.value!==fact.shownCurrent){
    const row=state.records.legal.find(item=>item.id===state.selected.id);
    renderLegalFactCandidates(form,row);notice('当前填写已变化，对照已更新。请核对后再选择候选。',true);return;
  }
  input.value=fact.value;delete form._key;
  const check=form.querySelector('[name="confirmed"]');if(check)check.checked=false;
  input.dispatchEvent(new Event('input',{bubbles:true}));input.focus();
  notice('候选已填入，尚未保存。请对照原文核对后再确认合同信息。');
  renderLegalFactCandidates(form,state.records.legal.find(item=>item.id===state.selected.id));
}
function newForm(domain, previous=null, relationship='replacement'){
  state.selected=null;
  const supplement=domain==='legal'&&previous&&relationship==='supplement';
  if(domain==='legal')openDialog(supplement?'新增补充协议':previous?'导入合同新版本':'新增合同',`<form id="intake-form" data-previous="${esc(supplement?'':previous?.id||'')}"${supplement?` data-base="${esc(previous.id)}"`:''}>${supplement?`<p class="note-block">原合同：${esc(previous.data.fields?.title||'已确认合同')}。原合同和已有事项保留；请单独填写或上传补充协议，不自动复制原合同正文。</p>`:''}<p class="note-block">支持${realData?'':'带“【测试资料】”标识的 '}TXT、普通 DOCX 和 PDF，仅在中心主机处理，不发送云端。扫描或混合 PDF 的 OCR 转录必须逐页对照原件核对；修订和复杂 DOCX 请先人工整理。</p><div class="actions"><button type="button" id="sample-contract">填入测试示例</button><button type="button" id="clear-document">改为粘贴文本</button></div><label>${supplement?'补充协议':'合同'}文本<textarea name="text" class="intake-text" required maxlength="100000">${esc(supplement?'':previous?.data.source||'')}</textarea></label><label>或选择${supplement?'补充协议':'合同'}文件<input id="text-file" type="file" accept=".txt,.docx,.pdf,text/plain,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"></label><p id="document-status" class="small muted" role="status">PDF 不超过 4 MB；TXT、普通 DOCX 不超过 300 KB。保存后保留原件。</p><div id="ocr-review"></div>${testCheck}<div class="form-footer"><button class="primary">保存并核对</button></div></form>`);
  if(domain==='people')openDialog('新增员工',`<form id="employee-form"><p class="note-block">仅登记${realData?'':'测试'}姓名、岗位与任职日期，不接收身份证件、工资或健康资料。</p><div class="field-grid">${input('姓名','name','', 'text',realData?'maxlength="80"':'placeholder="测试同事甲" pattern="测试.{1,40}"')}${input('员工编号','code','','text',realData?'placeholder="P001" pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){0,39}"':'placeholder="TEST-P001" pattern="TEST-(?:[A-Za-z0-9]|-){1,30}"')}${input('岗位','role','','text','maxlength="60"')}${input('入职日期','start',today(),'date')}${input('试用期结束','probation_end','','date')}</div>${testCheck}<div class="form-footer"><button class="primary">建立入职清单</button></div></form>`);
  if(domain==='admin')openDialog('新增行政申请',`<form id="admin-form"><div class="field-grid"><label>事项类型<select name="category">${Object.entries(categories).filter(([v])=>!['seal','meeting','renewal','document','document_archive'].includes(v)).map(([v,t])=>`<option value="${v}">${t}</option>`).join('')}</select></label>${input('事项编号','code','','text',realData?'placeholder="A001" pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){0,39}"':'placeholder="TEST-A001" pattern="TEST-(?:[A-Za-z0-9]|-){1,30}"')}${input('事项名称','title','','text','maxlength="120"')}${input('跟进日期','due',today(),'date')}${input('申请金额（元，无金额填 0）','amount','0','number','min="0" step="0.01"')}<label class="span-all">申请说明<textarea name="note" maxlength="500"></textarea></label></div><p class="note-block">续期、会议决议、文件档案和用印请从行政事务顶部的专用入口办理；采购和其他事项仍由你人工核对。</p>${testCheck}<div class="form-footer"><button class="primary">保存申请</button></div></form>`);
}
function showDetail(domain,id){
  const row=state.records[domain].find(item=>item.id===id);if(!row){notice('记录已变化，请刷新后重试。',true);return;}
  if(domain==='admin'&&row.kind==='seal'){SealUI.open(id);return;}
  if(domain==='admin'&&row.kind==='document_archive'){DocumentUI.open(id);return;}
  if(domain==='admin'&&row.kind==='meeting'&&row.data.meeting_schema===1){MeetingUI.open(id);return;}
  if(domain==='admin'&&row.kind==='renewal'&&row.data.renewal_schema===1){RenewalUI.open(id);return;}
  if(domain==='admin'&&row.kind==='service_request'&&row.data.service_request_schema===1){ServiceRequestUI.open(id);return;}
  if(domain==='admin'&&row.kind==='purchase'&&row.data.procurement){PurchaseUI.open(id);return;}
  state.selected={domain,id};const d=row.data;
  if(domain==='legal'){
    const fields=d.fields||Object.fromEntries(Object.entries(d.candidates).map(([k,v])=>[k,v.value]));
    let right;
    if(d.status==='draft')right=`${d.base_contract_id?`<div class="actions"><button type="button" data-legal-open="${esc(row.id)}">核对原合同关联</button></div><p class="small muted">补充协议与原合同分别保留。确认信息前，请对照原件核对关联。</p>`:''}<form id="contract-review"><section class="wf-material"><button type="button" data-legal-fact-extract>提取合同信息候选</button><p class="small muted">默认仅使用已配置的本机模型；若使用硅基流动，须勾选下方本次云端处理。发送的是本合同完整提取文本，不含原件文件；候选需逐项核对，不会自动保存或确认合同。</p><label class="check"><input type="checkbox" data-cloud-consent>允许将本合同完整提取文本发往硅基流动（需要法务职能已授权，计入调用台账和预算）。</label><div data-legal-fact-results aria-live="polite"></div></section><div class="field-grid">${input('合同名称','title',fields.title||'')}${input('对方','party',fields.party||'')}${input('金额（元）','amount',fields.amount||'','number','min="0.01" step="0.01"')}${input('履约日期','due',fields.due||'','date')}<label class="span-all">履约事项<textarea name="obligation" required maxlength="500">${esc(fields.obligation||'')}</textarea></label></div>${confirmCheck}<div class="form-footer"><button class="primary">确认合同信息</button></div></form>`;
    else right=summary([['当前状态',statuses[d.status]],['对方',fields.party],['金额',fields.amount+' 元'],['合同履约日期',fields.due],['跟进提醒日期',d.reminder_due||fields.due],['履约事项',fields.obligation],['办理结果',d.result||'尚未登记']])+`<div class="detail-actions">${d.status==='active'?'<button data-operate="complete" class="primary">登记履约结果</button><button data-operate="reschedule">调整提醒日期</button>':''}${d.status==='completed'?'<button data-operate="archive" class="primary">确认归档</button>':''}${['active','completed'].includes(d.status)?'<button id="new-revision">导入新版本</button>':''}${['active','completed','archived','superseded'].includes(d.status)?'<button id="new-supplement">新增补充协议</button>':''}</div>`;
    openDialog(title(row),`<div class="detail-columns"><section><h3>原始文本</h3>${d.source_document?`<p><a class="link-button" href="/api/legal/documents/${encodeURIComponent(row.id)}/original">下载原件：${esc(d.source_document.filename)}</a></p><p class="small muted">${d.source_document.format==='pdf'?'字段提取位置保留 PDF 原件页码；页内行号指提取文本，不代表版式。':'以下为提取正文，行号不代表原件页码。'}请同时核对下载的原件。</p>${d.source_document.pdf_extraction==='ocr'?`<p class="note-block">扫描/混合页由本地 OCR 转录：第 ${esc(d.source_document.ocr_reviewed_pages.join('、'))} 页已在导入时勾选核对。OCR 分数不是正确率；确认合同信息前仍请对照原件全文。</p>`:''}`:''}<pre class="source">${esc(d.source)}</pre><p class="small muted">原始文本保留不变。字段候选请对照文本逐项核对。</p>${Object.entries(d.candidates).length?`<details><summary>查看提取位置</summary>${Object.entries(d.candidates).map(([k,v])=>`<p class="small">${esc(evidenceLocation(d.source_document,v))}：${esc(v.value)}</p>`).join('')}</details>`:''}</section><section><h3>核对与办理</h3>${right}</section></div>`);
  if(d.status!=='draft')$('#dialog-body .detail-actions').insertAdjacentHTML('afterbegin',`<button data-legal-open="${esc(row.id)}">查看履约清单</button><button data-legal-resolution="${esc(row.id)}">解除 / 争议 / 例外</button>`);
  }else if(domain==='people'){
    const tasks=['onboarding','offboarding'].includes(d.status)?Object.entries(d.tasks).map(([t,done])=>`<div class="task-row"><span class="${done?'task-done':''}">${done?'✓ ':''}${esc(t)}</span><button data-task="${esc(t)}" ${done?'disabled':''}>${done?'已核对':'确认已办'}</button></div>`).join(''):'';
    const priorLabor=d.labor_review?`<p class="note-block">上次${d.labor_review.stage==='onboarding'?'入职':'离职'}办理时的合同核对：${esc(d.labor_review.message)} 这是历史快照；请打开“劳动合同与续签”查看当前依据。</p>`:'';
    openDialog(d.name,summary([['员工编号',d.code],['当前状态',d.status==='active'?'在职':statuses[d.status]],['岗位',d.role],['入职日期',d.start],['试用期结束',d.probation_end],['离职日期',d.end||'未登记']])+tasks+priorLabor+`<div class="detail-actions">${d.status==='onboarding'?'<button data-operate="activate" class="primary">确认入职完成</button>':d.status==='active'?'<button data-operate="depart">开始离职交接</button>':d.status==='offboarding'?'<button data-operate="finish" class="primary">确认离职完成</button>':''}<button data-renew-list="subscription">核对办公账号</button></div><p class="small muted">账号开通和停用由你在服务商平台办理并核对；物品未归还或账号未停用时，不能结束离职交接。</p>`);
    $('#dialog-body .detail-actions').insertAdjacentHTML('beforeend',`<button type="button" data-expense-check="${esc(row.id)}">核对员工报销</button>`);
    if(['offboarding','departed'].includes(d.status))$('#dialog-body .detail-actions').insertAdjacentHTML('beforeend',`<button type="button" data-settlement-open="${esc(row.id)}">${d.status==='departed'?'查看离职结算':'核对离职结算'}</button>`);
    if(d.offboarding_expense_review)$('#dialog-body').insertAdjacentHTML('beforeend','<p class="small muted">上次离职办理保存了当时的关联报销核对结果；后续费用请打开报销台账重新核对，不代表工资、补偿等事项全部结清。</p>');
  }else{
    const holder=state.records.people.find(p=>p.id===d.employee_id);
    openDialog(d.title,summary([['事项类型',categories[row.kind]],['事项编号',d.code],['当前状态',statuses[d.status]],['跟进日期',d.due],['金额',d.amount+' 元'],['申请说明',d.note||'未填写'],['领用人',holder?.data.name||'无'],['办理结果',d.result||'尚未登记']])+`<div class="detail-actions">${d.status==='requested'?'<button data-operate="approve" class="primary">确认批准</button><button data-operate="reject">驳回申请</button>':''}${d.status==='approved'?`<button data-operate="fulfill" class="primary">${row.kind==='asset'?'登记验收入库':'登记办理结果'}</button>`:''}${d.status==='available'?'<button data-operate="loan" class="primary">登记领用</button>':''}${d.status==='loaned'?'<button data-operate="return" class="primary">登记归还</button>':''}${['completed','rejected'].includes(d.status)?'<button data-operate="archive">确认归档</button>':''}</div>`);
  }
  if(domain==='people')$('#dialog-body').insertAdjacentHTML('beforeend',`<div class="section-gap"><button data-employee-materials="${esc(row.id)}" class="primary">员工材料与档案</button><button data-employment="${esc(row.id)}">转正与任职记录</button><button data-labor-contract="${esc(row.id)}">劳动合同与续签</button><p class="small muted">先核对材料清单和缺件，再登记已核准的人事决定，保留此前记录。</p></div>`);
  if(domain==='admin'&&row.kind==='purchase'){
    if(d.procurement||['requested','approved'].includes(d.status))$('#dialog-body .detail-actions').innerHTML='';
    $('#dialog-body').insertAdjacentHTML('beforeend',`<div class="section-gap"><button data-purchase="open" data-id="${esc(row.id)}" class="primary">采购明细与验收</button><p class="small muted">需求、报价、批准和分批验收分别留痕；验收结束不等于财务结清。</p></div>`);
  }
  if(domain==='admin'&&row.kind==='asset')$('#dialog-body').insertAdjacentHTML('beforeend',`<div class="section-gap"><button data-asset-action="open" data-id="${esc(row.id)}" class="primary">资产办理与历史</button>${d.status==='disposed'?'<button data-operate="archive">确认归档</button>':''}<p class="small muted">核对位置、保管人、盘点差异、维修和报废结果。</p></div>`);
}
function selected(){const s=state.selected;return {domain:s.domain,row:state.records[s.domain].find(r=>r.id===s.id)};}
const actionTitles={approve:'确认批准',reject:'驳回申请',fulfill:'登记办理结果',loan:'登记领用',return:'登记归还',archive:'确认归档',activate:'确认入职完成',depart:'开始离职交接',finish:'确认离职完成',complete:'登记履约结果',reschedule:'调整提醒日期'};
function actionForm(action){const {domain,row}=selected();let html='';
  if(action==='loan'){const people=state.records.people.filter(p=>p.data.status==='active');html=`<label>领用人<select name="employee_id" required><option value="">请选择在职员工</option>${people.map(p=>`<option value="${p.id}">${esc(p.data.name)} · ${esc(p.data.code)}</option>`).join('')}</select></label><p class="small muted">如无可选人员，请先在人力事项中完成入职清单。</p>`;}
  else if(action==='depart')html=input('离职日期','end',today(),'date');
  else if(action==='reschedule')html=input('新的提醒日期','due',row.data.reminder_due||row.data.fields.due,'date')+'<label>调整原因<textarea name="reason" required minlength="2" maxlength="500"></textarea></label>';
  else html='<label>办理说明 / 结果依据<textarea name="note" required minlength="2" maxlength="500" placeholder="记录人工核对或线下办理的结果"></textarea></label>';
  const laborNote=['activate','finish'].includes(action)?'<p class="note-block">请先在“劳动合同与续签”核对当前状态。若没有已登记合同，办理说明须写明实际情况和后续补收；签署依据失效或离职时合同仍未登记终止结果会阻止办结。</p>':'';
  const expenseNote=action==='finish'?`<p class="note-block">请先核对员工报销和离职结算。工资、补偿、借款的金额、原件及本人实际收付款均须核对；未登记费用及历史欠款还需在依据中说明。</p><div class="actions"><button type="button" data-expense-check="${esc(row.id)}">核对员工报销</button><button type="button" data-settlement-open="${esc(row.id)}">核对离职结算</button></div>`:'';
  openDialog(actionTitles[action],`<form id="action-form" data-action="${action}"><p>${esc(title(row))}</p>${laborNote}${expenseNote}${html}${action==='reschedule'?'':confirmCheck}<div class="form-footer"><button class="primary">${actionTitles[action]}</button><button type="button" id="back-detail">返回详情</button></div></form>`);
}
async function mutate(path,body,message){await api(path,body);$('#detail').close();await refresh();notice(message);}
function clearDocumentSelection(form){
  if(form._documentUrl)URL.revokeObjectURL(form._documentUrl);
  form._documentUrl=null;form._ocrPages=[];form.querySelector('#ocr-review').innerHTML='';
  form._document=null;form._loading=false;form._loadId=(form._loadId||0)+1;form._documentError=false;
  form.querySelector('textarea').readOnly=false;form.querySelector('#text-file').value='';
  form.querySelector('.primary').disabled=false;$('#dialog-error').textContent='';
  form.querySelector('#document-status').textContent='当前使用粘贴文本，保存时不会附带文件原件。';
}
$('#detail').addEventListener('cancel',()=>{state.dialogGeneration++;});
$('#detail').addEventListener('close',()=>{if(!$('#detail').open)state.dialogGeneration++;const form=$('#intake-form');if(form?._documentUrl){URL.revokeObjectURL(form._documentUrl);form._documentUrl=null;}});
document.addEventListener('click',async event=>{
  const button=event.target.closest('button');if(!button)return;
  try{
    if(Object.hasOwn(button.dataset,'legalFactExtract')){await loadLegalFactCandidates(button);return;}
    if(Object.hasOwn(button.dataset,'legalFactApply')){applyLegalFactCandidate(button);return;}
    if(button.dataset.page){state.navigationGeneration++;state.page=button.dataset.page;if(state.dialogOwner==='workflows'&&$('#detail').open)$('#detail').close();notice('');if(['overview','people','admin','legal'].includes(state.page))await refresh();else render();}
    if(button.dataset.agent){$('#agent-form').hidden=false;$('#agent-form').domain.value=button.dataset.agent;$('#agent-result').innerHTML='';$('#agent-form').question.focus();agentFlow.domain=button.dataset.agent;$('#agent-workflow-domain').value=agentFlow.domain;delete $('#agent-form')._startKey;delete $('#agent-form')._turnKey;delete $('#agent-form')._agentPendingTurn;await Promise.all([loadAgentWorkflow(),loadAgentCases()]);}
    if(button.dataset.agentIntent){
      const form=$('#agent-form');
      const question=form.question.value.trim();
      if(question.length<2)throw new Error('请先描述要查询或办理的事项。');
      button.disabled=true;
      const domain=form.domain.value;
      const target=$('#agent-intent-result'),selectedCase=form.case_id.value;
      const requestId=(form._intentRequest||0)+1;form._intentRequest=requestId;
      const owner=typeof state==='undefined'?null:{page:state.page,csrf:state.csrf,generation:state.navigationGeneration};
      const result=await api(`/api/agents/${encodeURIComponent(domain)}/intent`,{
        question,case_id:form.case_id.value||null,synthetic:realData?false:form.synthetic?.checked!==false,allow_cloud:allowsCloud(form)});
      if(form.isConnected===false||$('#agent-form')!==form||$('#agent-intent-result')!==target||
         form._intentRequest!==requestId||form.question.value.trim()!==question||
         form.domain.value!==domain||form.case_id.value!==selectedCase)return;
      if(owner&&(state.page!==owner.page||state.csrf!==owner.csrf||state.navigationGeneration!==owner.generation))return;
      const multiQuery=result.needs_clarification&&Array.isArray(result.candidate_intents)&&result.candidate_intents.length>1;
      const recruitmentIntent=result.intent==='people.recruitment_summary';
      const workflowIntent=result.request_kind==='workflow',requestChoice=result.request_kind==='clarification';
      const label=workflowIntent?'发起办理':requestChoice?'请选择要处理的事项':result.intent_label||(recruitmentIntent?'招聘进度查询':result.intent||'需要补充说明');
      const certainty=workflowIntent||requestChoice?'尚未查询或办理':multiQuery?'尚未查询记录':(result.intent_label||recruitmentIntent)?'按已登记记录核对':result.confidence||'low';
      const intentMessage=workflowIntent||requestChoice?result.message:recruitmentIntent?'将按已登记的招聘记录查询进度；请点击“核对当前记录”继续。':result.intent_label&&!multiQuery?'将按已登记记录查询；请点击“核对当前记录”继续。':result.message||'请继续补充事项类别。';
      const intentBoundary=workflowIntent||requestChoice?'没有查询业务台账，也没有建立办理记录。请核对要查询还是要办理，再选择具体流程。':multiQuery?'尚未查询记录，没有发送到云端或修改资料。':recruitmentIntent?'这里只理解你要查询的事项，尚未读取候选人记录；没有查看简历等私密原件，也没有新建或修改办理记录。':result.intent_label?'这里只理解要查询的事项，尚未读取业务记录；没有查看原件，也没有新建或修改办理记录。':result.data_boundary||'只分析问题文本，没有修改业务资料。';
      target.innerHTML=`<div class="note-block"><p><strong>意图预览：</strong>${esc(label)} · ${esc(certainty)}</p><p>${esc(intentMessage)}</p>${result.needs_clarification&&!multiQuery?'<p class="small muted">这是建议，不会建立办理记录；请补充事项类别或直接选择具体流程模板。</p>':''}<p class="small muted">${esc(intentBoundary)}</p></div>`;
      notice('意图预览已生成，未修改业务记录。');
      return;
    }
    if(button.dataset.agentCaseOpen){await WorkflowUI.openFromReminder(button.dataset.agentCaseDomain,button.dataset.agentCaseOpen);}
    if(button.dataset.agentRequestChoice){
      const form=$('#agent-form');
      if(!form||form.case_id.value||form.domain.value!==button.dataset.agentRequestDomain||
         !button.isConnected||button.closest('#agent-result')!==$('#agent-result'))return;
      form.question.value=button.dataset.agentRequestChoice;
      const consent=form.querySelector?.('[data-cloud-consent]');if(consent)consent.checked=false;
      form.question.dispatchEvent(new Event('input',{bubbles:true}));
      form.requestSubmit();return;
    }
    if(button.dataset.agentSource){
      const id=button.dataset.id;
      if(button.dataset.agentSource==='obligation')await ObligationUI.openFromReminder(id);
      else if(button.dataset.agentSource==='reimbursement')await ReimbursementUI.openFromReminder(id);
      else if(button.dataset.agentSource==='handover')await WorkflowUI.openHandover(id);
      else if(button.dataset.agentSource==='employee_materials')await EmployeeMaterialsUI.openFromReminder(id,null,button.dataset.agentContext||null);
      else if(button.dataset.agentSource==='stock'){
        if(!/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(id||''))throw new Error('耗材记录暂不可核对，请重新查询。');
        await StockUI.openFromReminder(id);
      }
      else if(button.dataset.agentSource==='purchase'){
        if(button.dataset.agentStep==='financial')await CashUI.purchase(id);
        else await PurchaseUI.open(id,null);
      }
      return;
    }
    if(button.dataset.agentTemplate){
      const row=agentFlow.templates.find(item=>item.id===button.dataset.agentTemplate&&String(item.data.revision)===String(button.dataset.agentRevision));
      if(!row){await loadAgentWorkflow();throw new Error('模板状态已变化，请重新核对后再选择。');}
      $('#agent-workflow-template').value=row.id;
      updateAgentWorkflowSubject();
      notice('已选择候选模板，请继续核对适用范围和办理对象。');
      if(typeof window!=='undefined'&&window.AgentRequestUI)window.AgentRequestUI.templateChosen();
      return;
    }
    if(button.dataset.agentRun){
      const id=button.dataset.proposalId;
      if(button.dataset.agentRun==='cancel'){
        await api(`/api/agent-runs/proposals/${encodeURIComponent(id)}/cancel`,{});
        await loadAgentWorkflow();notice('建议已撤销，未建立办理记录。');return;
      }
      if(button.dataset.agentRun==='confirm')await api(`/api/agent-runs/proposals/${encodeURIComponent(id)}/approve`,{});
      const result=await api(`/api/agent-runs/proposals/${encodeURIComponent(id)}/execute`,{});
      await loadAgentWorkflow();
      notice('办理记录已建立，请在流程办理页核对并补齐材料。');
      await WorkflowUI.openFromReminder(result.domain,result.business_result.case_id);
    }
    if(button.dataset.new)newForm(button.dataset.new);
    if(button.dataset.detail){const [domain,id]=button.dataset.detail.split(':');showDetail(domain,id);}
    if(button.dataset.legalResolution){await LegalResolutionUI.open(button.dataset.legalResolution);return;}
    if(button.dataset.operate)actionForm(button.dataset.operate);
    if(button.id==='close-dialog'){state.dialogGeneration++;$('#detail').close();}
    if(button.id==='back-detail'){const s=state.selected;showDetail(s.domain,s.id);}
    if(button.id==='new-revision'){const {row}=selected();newForm('legal',row);}
    if(button.id==='new-supplement'){const {row}=selected();if(!['active','completed','archived','superseded'].includes(row.data.status))throw new Error('请先核对并确认原合同，再登记补充协议。');newForm('legal',row,'supplement');}
    if(button.id==='clear-document')clearDocumentSelection($('#intake-form'));
    if(button.id==='change-password'){openDialog('修改登录密码',`<form id="password-form">${input('原密码','old_password','','password','autocomplete="current-password"')}${input('新密码（至少 12 位）','new_password','','password','minlength="12" maxlength="256" autocomplete="new-password"')}${input('再次输入新密码','confirm_password','','password','minlength="12" maxlength="256" autocomplete="new-password"')}<p>修改后需要重新登录。票据工作台的独立密码不受影响。</p><button class="primary">保存新密码</button></form>`);}
    if(button.id==='sample-contract'){clearDocumentSelection($('#intake-form'));$('#intake-form textarea').value='【测试资料】\n合同名称：测试办公服务\n对方：测试公司甲\n金额：200.00\n履约日期：2026-09-30\n履约事项：交付测试办公材料';}
    if(button.dataset.refresh){button.disabled=true;await refresh();notice('事项已刷新。');}
    if(button.dataset.monitorRefresh){button.disabled=true;await renderMonitoring();notice('运行状态已刷新。');}
    if(button.dataset.monitorAck){
      button.disabled=true;
      await api(`/api/system/monitoring/alerts/${encodeURIComponent(button.dataset.alertId)}/acknowledge`,{alert_key:button.dataset.alertKey,confirmed:true});
      await renderMonitoring();
      notice('已记录你已看到这条运行问题；处理完成前仍会保留。');
      return;
    }
    if(button.dataset.monitorNotificationRead){
      button.disabled=true;
      await api(`/api/system/notifications/${encodeURIComponent(button.dataset.notificationId)}/read`,{confirmed:true});
      await renderMonitoring();
      notice('通知已标记为已读；告警状态未改变。');
      return;
    }
    if(button.dataset.task){button.disabled=true;const {domain,row}=selected();await api(`/api/people/records/${row.id}/task`,{...command(row),task:button.dataset.task,done:true});await refresh();showDetail(domain,row.id);}
    if(button.dataset.check){button.disabled=true;const d=button.dataset.check;const {token}=await api('/api/tools/token/'+d,{});const result=await api(`/api/${d}/tools/run`,{name:d+'.review_checks'},{Authorization:'Bearer '+token});state.checks[d]=result.items;render();notice('记录检查完成，未修改业务信息。');}
    if(button.dataset.export){button.disabled=true;const d=button.dataset.export;const data=await api(`/api/${d}/export`);const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download=`${d}-test-records-${today()}.json`;a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);notice('本职能记录已导出，请妥善保存。');}
    if(button.id==='logout'){const out=await api('/api/logout',{});if(out?.next){location.assign(out.next);return;}showLogin();}
  }catch(error){
    if(button.dataset.agentRun&&state.page==='agents'){
      try{await loadAgentWorkflow();}catch(_){/* Keep the original actionable error. */}
    }
    notice(error.message,true);
  }finally{if(button.isConnected)button.disabled=false;}
});
function invalidateCloudConsent(event){
  const target=event.target;
  if(!['question','query','domain','case_id','focus','synthetic'].includes(target?.name))return;
  const consent=target.closest?.('form')?.querySelector?.('[data-cloud-consent]');
  if(consent)consent.checked=false;
}
document.addEventListener('input',invalidateCloudConsent);
document.addEventListener('change',invalidateCloudConsent);

function clearChangedAgentQuery(event){
  const form=$('#agent-form');
  if(!form||event.target.closest?.('form')!==form||form.case_id.value||
     !['question','domain','case_id'].includes(event.target.name))return;
  form._intentRequest=(form._intentRequest||0)+1;
  for(const selector of ['#agent-result','#agent-intent-result']){
    const target=$(selector);if(target)target.innerHTML='';
  }
  notice('查询事项已修改，请重新查询。');
}
function invalidateAgentConversationContext(event){
  const form=$('#agent-form');
  if(!form)return;
  const inForm=event.target.closest?.('form')===form&&
    ['question','focus','domain','case_id','synthetic'].includes(event.target.name);
  const inChoice=event.target===$('#agent-conversation-id');
  if(inForm||inChoice){form._agentContextRevision=(form._agentContextRevision||0)+1;notice('');}
}
document.addEventListener('input',invalidateAgentConversationContext);
document.addEventListener('change',invalidateAgentConversationContext);
document.addEventListener('input',clearChangedAgentQuery);
document.addEventListener('change',clearChangedAgentQuery);
document.addEventListener('input',event=>{
  if(event.target.matches('#agent-workflow-suggest-form textarea')){
    agentFlow.matchRequest++;
    $('#agent-workflow-suggest-result').textContent='';
    $('#agent-workflow-template').value='';
    delete $('#agent-workflow-form')._key;
    updateAgentWorkflowSubject();
    notice('问题已修改，旧匹配建议已清除；请重新匹配或手动选择模板。');
  }
});
document.addEventListener('change',async event=>{
  if(event.target.id==='agent-domain'){
    agentFlow.matchRequest++;
    agentFlow.domain=event.target.value;$('#agent-workflow-domain').value=agentFlow.domain;$('#agent-result').innerHTML='';
    agentGuide.conversation=null;delete $('#agent-form')._startKey;delete $('#agent-form')._turnKey;delete $('#agent-form')._agentPendingTurn;
    try{await Promise.all([loadAgentWorkflow(),loadAgentCases()]);}catch(error){notice(error.message,true);}
    return;
  }
  if(event.target.id==='agent-case-id'){
    agentGuide.selected=event.target.value;
    const focus=$('#agent-form [name="focus"]');
    focus.disabled=!agentGuide.selected;
    if(focus.disabled)focus.value='';
    agentGuide.conversation=null;delete $('#agent-form')._startKey;delete $('#agent-form')._turnKey;delete $('#agent-form')._agentPendingTurn;
    try{await loadAgentConversation();}catch(error){notice(error.message,true);}
    return;
  }
  if(event.target.id==='agent-conversation-id'){
    if(state.page!=='agents'||event.target!==$('#agent-conversation-id'))return;
    const id=event.target.value;
    agentGuide.conversation=null;delete $('#agent-form')._startKey;delete $('#agent-form')._turnKey;delete $('#agent-form')._agentPendingTurn;
    if(!id){renderAgentConversation(null);return;}
    try{await loadAgentConversation(id);}catch(error){notice(error.message,true);}
    return;
  }
  if(event.target.id==='agent-workflow-domain'){
    agentFlow.matchRequest++;
    agentFlow.domain=event.target.value;
    $('#agent-workflow-suggest-result').textContent='';
    delete $('#agent-workflow-form')._key;
    try{await loadAgentWorkflow();}catch(error){notice(error.message,true);}
    return;
  }
  if(event.target.id==='agent-workflow-template'){agentFlow.matchRequest++;$('#agent-workflow-suggest-result').textContent='';delete $('#agent-workflow-form')._key;updateAgentWorkflowSubject();return;}
  if(event.target.id!=='text-file')return;
  const file=event.target.files[0],form=event.target.closest('form');if(!file){clearDocumentSelection(form);return;}
  const loadId=form._loadId=(form._loadId||0)+1;
  if(form._documentUrl)URL.revokeObjectURL(form._documentUrl);
  form._documentUrl=null;form._ocrPages=[];form.querySelector('#ocr-review').innerHTML='';
  form._document=null;form._loading=true;form._documentError=true;form.querySelector('.primary').disabled=true;
  form.querySelector('#document-status').textContent='正在本地读取文件…';
  try{
    if(!/\.(txt|docx|pdf)$/i.test(file.name)||file.size>(/\.pdf$/i.test(file.name)?4000000:300000))throw new Error('请选择不超过 4 MB 的 PDF，或不超过 300 KB 的 TXT、普通 DOCX。');
    const bytes=new Uint8Array(await file.arrayBuffer());let binary='';for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));
    const document={filename:file.name,content_base64:btoa(binary)};
    const parsed=await api('/api/legal/documents/preview',{...document,synthetic:!realData});
    if(!form.isConnected||form._loadId!==loadId)return;
    form._document=document;form._documentError=false;form.querySelector('textarea').value=parsed.text;form.querySelector('textarea').readOnly=true;
    form._ocrPages=parsed.pdf_needs_ocr_pages||[];
    if(form._ocrPages.length){
      form._documentUrl=URL.createObjectURL(file);
      form.querySelector('#ocr-review').innerHTML=`<section class="note-block"><h3>逐页核对扫描内容</h3><p><a href="${form._documentUrl}" target="_blank" rel="noopener noreferrer">在本机浏览器打开 PDF 原件</a>，对照上方转录全文。模型分数不是正确率；漏字、金额、期限等必须人工核对。</p>${(parsed.pdf_page_review||[]).map(page=>`<label class="check"><input type="checkbox" name="ocr_reviewed_page" value="${page.page}"><span>已核对原件第 ${page.page} 页与转录文字（${page.lines} 行，最低模型分数 ${page.min_score}）</span></label>`).join('')}</section>`;
    }
    form.querySelector('#document-status').textContent=parsed.message+' 保存时将一并保留原件。';$('#dialog-error').textContent='';
  }catch(error){if(form.isConnected&&form._loadId===loadId){$('#dialog-error').textContent=error.message;form.querySelector('#document-status').textContent='文件尚未导入，请重新选择，或点击“改为粘贴文本”。';}}
  finally{if(form.isConnected&&form._loadId===loadId){form._loading=false;form.querySelector('.primary').disabled=false;}}
});
document.addEventListener('submit',async event=>{
  if(event.target.id==='legal-base-review')return;
  if(['office-','erp-','wf-','rem-','emp-','lc-','asset-','pur-','cash-','fp-','seal-','meet-','renew-','ll-','lr-'].some(prefix=>event.target.id.startsWith(prefix)))return;
  if(event.target.id==='agent-form'&&event.target._agentQuestionPending?.current()){event.preventDefault();return;}
  event.preventDefault();const form=event.target;const button=event.submitter;const data=Object.fromEntries(new FormData(form));if(button)button.disabled=true;
  let agentQuestionRequest=null;
  if(form.id==='agent-form'){
    const owner=agentConversationContext(form);
    agentQuestionRequest={current:owner.isCurrent};form._agentQuestionPending=agentQuestionRequest;
    form._agentQuestionOwner=owner.isCurrent;
  }
  try{
    if(form.id==='password-form'){if(data.new_password!==data.confirm_password)throw new Error('两次新密码不一致，请重新输入。');await api('/api/account/password',{old_password:data.old_password,new_password:data.new_password});showLogin();$('#login-error').textContent='密码已修改，请用新密码登录。';return;}
    if(form.id==='login-form'){const result=await api('/api/login',data);state.csrf=result.csrf;$('#login').hidden=true;$('#workspace').hidden=false;$('#login-error').textContent='';form.password.value='';await refresh();return;}
    if(form.id==='intake-form'){
      if(form._loading||form._documentError)throw new Error('文件尚未读完或未能导入，请重新选择，或改为粘贴文本。');
      const common={synthetic:realData?false:data.synthetic==='on',key:crypto.randomUUID(),previous_id:form.dataset.previous||null};
      if(form.dataset.base)common.base_contract_id=form.dataset.base;
      const reviewed=[...form.querySelectorAll('input[name="ocr_reviewed_page"]:checked')].map(item=>Number(item.value));
      if(form._document&&reviewed.length!==(form._ocrPages||[]).length)throw new Error('请打开原件，逐页核对 OCR 转录并勾选所有扫描页。');
      await mutate(form._document?'/api/legal/documents/intake':'/api/legal/intake',form._document?{...form._document,...common,reviewed_ocr_pages:reviewed}:{text:data.text,...common},'合同已保存，请打开记录核对字段。');
    }
    if(form.id==='employee-form')await mutate('/api/people/records',{...data,key:crypto.randomUUID(),synthetic:realData?false:data.synthetic==='on'},'入职清单已建立，请逐项核对。');
    if(form.id==='admin-form')await mutate('/api/admin/records',{...data,key:crypto.randomUUID(),synthetic:realData?false:data.synthetic==='on'},'行政申请已保存，等待人工批准。');
    if(form.id==='contract-review'){const {row}=selected();await mutate(`/api/legal/records/${row.id}/confirm`,{...data,...command(row),confirmed:data.confirmed==='on'},'合同信息已确认，履约事项已进入跟进清单。');}
    if(form.id==='action-form'){const {domain,row}=selected();const payload={...data,...command(row)};if('confirmed' in payload)payload.confirmed=payload.confirmed==='on';await mutate(`/api/${domain}/records/${row.id}/${form.dataset.action}`,payload,'办理结果已保存。');}
    if(form.id==='agent-form'){
      const payload={question:data.question,synthetic:realData?false:data.synthetic==='on',allow_cloud:allowsCloud(form)};
      if(data.case_id){
        await submitAgentConversation(form,data,payload);
      }else{
        const result=await RecruitmentAgentUI.ask(data.domain,payload,form);
        if(!result)return;
        const evidence=result.evidence?.map(item=>item.label||item.message||(item.case_title&&item.title?`${item.case_title}：${item.title}${item.trigger_reason?' · 触发 '+(attentionTriggers[item.trigger_reason]||'需要重新核对'):''}`:'')).filter(Boolean)||[];
        const allowedSources=data.domain==='finance'?['obligation','reimbursement','handover','purchase']:data.domain==='admin'?['purchase','stock']:[];
        const recordSources=data.domain==='people'
          ?(result.evidence||[]).filter(item=>item.kind==='review'&&item.source==='employee_materials'&&item.id).map(item=>({...item,kind:'employee_materials'}))
          :(result.evidence||[]).filter(item=>allowedSources.includes(item.kind)&&item.id);
        const sourceLabels={obligation:'打开往来记录',reimbursement:'打开报销申请',handover:'打开月度交接',purchase:'打开采购记录',employee_materials:'打开员工材料',stock:'打开耗材库存记录'};
        const sourceActions=recordSources.length?`<h3>查看原记录</h3><div class="actions">${recordSources.map((item,index)=>`<button type="button" data-agent-source="${esc(item.kind)}" data-agent-step="${esc(item.step||'')}" data-agent-context="${esc(item.context_id||'')}" data-id="${esc(item.id)}">${item.kind==='purchase'&&item.step==='financial'?'核对采购付款':item.kind==='employee_materials'&&item.context_id?'打开目标岗位材料':sourceLabels[item.kind]}${recordSources.length>1?' '+(index+1):''}</button>`).join('')}</div>`:'';
        const stockUnknown=data.domain==='admin'&&(result.evidence||[]).some(item=>item.kind==='stock_status');
        const stockReviewAction=stockUnknown?'<div class="actions"><button type="button" data-page="stock">打开耗材库存逐项核对</button></div>':'';
        const analysis=result.analysis;
        const analysisBlock=analysis?.available===true?(()=>{
          const actual=analysis.actual||{};
          const plan=analysis.plan;
          const rows=(analysis.breakdown||[]).slice(0,5).map(row=>`<li><strong>${esc(row.category_label||row.category||'未分类')}</strong> · ${esc(row.cost_center||'归属待登记')}：实际 ${esc(row.actual??'待核对')} 元${row.planned!==null&&row.planned!==undefined?`，计划 ${esc(row.planned)} 元`:''}${row.difference!==null&&row.difference!==undefined?`，差异 ${esc(row.difference)} 元`:''}</li>`).join('');
          const issueRows=(analysis.issues||[]).slice(0,5).map(row=>`<li>${esc(row.message||'存在待核对差异')}${row.amount?`（${esc(row.amount)} 元）`:''}</li>`).join('');
          return `<section class="note-block"><h3>当月费用分析 · ${esc(analysis.period||'当前月份')}</h3><p>净现金流：${esc(actual.net_cashflow||'待核对')} 元；已确认收付款 ${esc(analysis.evidence_counts?.entries??0)} 笔。</p>${plan?`<p>月度计划：计划流入 ${esc(plan.planned_inflow||'0.00')} 元，计划流出 ${esc(plan.planned_outflow||'0.00')} 元。</p>`:'<p>本月尚未建立资金计划，预算差异暂不能完整判断。</p>'}${rows?`<p>分类明细：</p><ul>${rows}</ul>`:''}${issueRows?`<p>需要人工核对：</p><ul>${issueRows}</ul>`:''}${!rows&&!issueRows?'<p>当前没有可展示的分类差异；这不代表费用为零或财务事项已办结。</p>':''}</section>`;
        })():'';
         const warnings=result.warnings||[];
         const showEvidence=data.domain!=='finance'||(result.evidence||[]).some(item=>item.reminder_id);
        const clarification=result.mode==='clarification-local'&&result.needs_clarification===true;
        const workflowRequest=result.mode==='workflow-request-local';
        const workflowRows=workflowRequest?[...new Map([result.workflow_suggestion?.match,...(result.workflow_suggestion?.candidates||[])].filter(row=>row?.template_id).map(row=>[row.template_id,row])).values()]:[];
        const workflowChoices=workflowRows.length?`<section class="note-block"><h3>请选择适用流程</h3>${workflowRows.map(row=>`<div><button type="button" data-agent-template="${esc(row.template_id)}" data-agent-revision="${esc(row.revision)}">选择模板：${esc(row.name)}</button><p class="small muted">需要准备：${esc((row.preview?.materials||[]).filter(item=>item.required).map(item=>item.label).join('、')||'请选择后核对所需材料')}</p></div>`).join('')}</section>`:'';
        const requestChoices=clarification?(result.clarification_options||[]).filter(row=>typeof row.question==='string'&&row.question.trim()).map(row=>{
          const question=result.request_kind==='clarification'||row.question.startsWith('查询')?row.question:'查询'+row.question;
          return `<button type="button" data-agent-request-choice="${esc(question)}" data-agent-request-domain="${esc(data.domain)}">${esc(question)}</button>`;
        }).join(''):'';
        const forecastBlock=typeof FinanceForecastAgentUI==='undefined'?'':FinanceForecastAgentUI.render(result);
        const purchaseBlock=typeof PurchaseUI==='undefined'||typeof PurchaseUI.agentSummary!=='function'?'':PurchaseUI.agentSummary(result);
        $('#agent-result').innerHTML=`<div class="agent-result"><p class="eyebrow">${esc(labels[data.domain])} · ${workflowRequest?'选择办理流程':clarification?(result.request_kind==='clarification'?'选择要处理的事项':'需要选择查询事项'):'本职能待办'}</p><p>${esc(result.answer)}</p>${workflowChoices}${requestChoices?`<div class="actions">${requestChoices}</div>`:''}${RecruitmentAgentUI.render(result)}${PayrollAgentUI.render(result)}${forecastBlock}${purchaseBlock}${analysisBlock}${warnings.length?`<div class="note-block danger"><strong>仍需核对</strong><ul>${warnings.map(item=>`<li>${esc(item)}</li>`).join('')}</ul></div>`:''}${showEvidence&&evidence.length?`<p class="small muted">依据：${esc(evidence.join('、'))}</p>`:''}${sourceActions}${stockReviewAction}<h3>接下来</h3><ul>${result.next_steps.map(step=>`<li>${esc(step)}</li>`).join('')}</ul><p class="small muted">${esc(result.data_boundary)}</p></div>`;
        notice(workflowRequest?'请选择并核对流程，尚未建立办理记录。':clarification?(result.request_kind==='clarification'?'请先选择要查询或办理的事项，尚未读取记录。':'请先选择一项查询，尚未读取记录。'):'已按现有记录给出核对提示，未修改业务记录。');
        if(typeof window!=='undefined'&&window.AgentRequestUI)window.AgentRequestUI.answer(result);
      }
    }
    if(form.id==='knowledge-form'){
      const result=await api('/api/agents/knowledge/search',{query:data.query,allow_cloud:allowsCloud(form)});
      renderAgentKnowledge(result);
      notice('已检索公司知识，请核对原文出处和资料状态。');
    }
    if(form.id==='agent-workflow-suggest-form'){
      const domain=agentFlow.domain;
      const request=form._matchRequest=++agentFlow.matchRequest;
      $('#agent-workflow-suggest-result').textContent='';
      $('#agent-workflow-template').value='';
      delete $('#agent-workflow-form')._key;
      updateAgentWorkflowSubject();
      const matchPayload={question:data.question,synthetic:realData?false:data.synthetic==='on',allow_cloud:allowsCloud(form)};
      let result;
      try{
        result=await api(`/api/agents/${domain}/workflow-suggestion`,matchPayload);
      }catch(error){
        if(error.status!==503)throw error;
        result=await api(`/api/agents/${domain}/workflow-intent`,matchPayload);
      }
      if(state.page!=='agents'||agentFlow.domain!==domain||agentFlow.matchRequest!==request)return;
      const current=agentFlow.templates.find(row=>row.id===result.match?.template_id&&row.data.revision===result.match?.revision);
      if(result.match&&!current){await loadAgentWorkflow();throw new Error('模板状态已变化，请重新核对后再匹配。');}
      if(current){$('#agent-workflow-template').value=current.id;updateAgentWorkflowSubject();}
      const modeHint=result.mode==='deterministic-template-match'?'本机规则匹配':result.mode==='siliconflow-model-template-advice'?'硅基流动模型建议':'本机模型建议';
      const preview=result.match?.preview;
      const materialSummary=preview?.materials?.length?`<p>核对材料：${preview.materials.map(item=>`${esc(item.label)}${item.required?'（必填）':'（可选）'}`).join('、')}</p>`:'<p>核对材料：模板未预置材料字段，办理时仍需按实际情况补充依据。</p>';
      const stepSummary=preview?.steps?.length?`<p>首步：${esc(preview.steps[0].title)}${preview.steps[0].optional?'（可选）':''}</p>`:'';
      const candidates=(result.candidates||[]).filter(item=>item?.template_id&&item?.name).slice(0,3);
      const candidateSummary=!current&&candidates.length?`<div class="note-block"><p>${esc(result.clarification_question||'请从候选模板中选择，并核对适用范围。')}</p><div class="actions">${candidates.map(item=>`<button type="button" data-agent-template="${esc(item.template_id)}" data-agent-revision="${esc(item.revision)}">选择“${esc(item.name)}” · 第 ${esc(item.revision)} 版</button>`).join('')}</div><p class="small muted">选择只会填入模板，不会建立办理记录或提交材料。</p></div>`:'';
      $('#agent-workflow-suggest-result').innerHTML=`<div class="agent-result"><p>${esc(result.message)}</p>${candidateSummary}${current?`<p>建议模板：${esc(current.data.definition.name)} · 第 ${esc(current.data.revision)} 版</p>`:''}${preview?`<div class="note-block"><p>用途：${esc(preview.purpose)}</p>${materialSummary}${stepSummary}<p class="small muted">这是模板元数据预览，不代表材料已提交或步骤已完成。</p></div>`:''}<p class="small muted">${esc(modeHint)} · ${esc(result.data_boundary)}</p></div>`;
      notice(current?'已匹配一个模板，请核对后再生成待确认建议。':'未能可靠匹配，请手动选择模板。');
    }
    if(form.id==='agent-workflow-form'){
      const payload={template_id:data.template_id};if(data.subject_id)payload.subject_id=data.subject_id;
      form._key ||= crypto.randomUUID();
      await api('/api/agent-runs/proposals',{domain:data.domain,intent:data.domain+'.workflow.start',payload,request_key:form._key});
      delete form._key;
      await loadAgentWorkflow();notice('建议已准备好，请核对后确认建立办理记录。');
    }
  }catch(error){
    if(form.id==='agent-form'&&form._agentQuestionOwner&&!form._agentQuestionOwner())return;
    if(form.id==='agent-workflow-suggest-form'&&form._matchRequest!==agentFlow.matchRequest)return;
    if(form.id==='login-form')$('#login-error').textContent=error.message;else notice(error.message,true);
  }finally{
    const ownsAgentRequest=!agentQuestionRequest||form._agentQuestionPending===agentQuestionRequest;
    if(agentQuestionRequest&&ownsAgentRequest)delete form._agentQuestionPending;
    if(button?.isConnected&&ownsAgentRequest){
      if(form.id==='agent-workflow-suggest-form')button.disabled=!(agentFlow.modelConfigured||agentFlow.intentConfigured)||!agentFlow.templates.length;
      else if(form.id==='agent-workflow-form')updateAgentWorkflowSubject();
      else button.disabled=false;
    }
  }
});
async function initialize(){
  const runtime = await api('/api/runtime');
  const platformIdentity=runtime.identity_mode==='platform';
  $('#login-form').hidden=platformIdentity;
  $('#sso-login').hidden=!platformIdentity;
  $('#change-password').hidden=platformIdentity;
  realData = runtime.real_data === true;
  document.title = realData ? '职能工作台' : '职能工作台 · 测试版';
  $('#runtime-label').textContent = realData ? '公司事务工作区' : '内部测试工作区';
  $('#login-scope').textContent = realData ? '使用安装时设置的账户密码登录。资料按配置和本人授权处理，发送到云端前需确认。' : '当前为测试版，请勿录入真实合同或员工资料。';
  if(realData){testCheck='';$('.test-notice').textContent='资料按配置和本人授权处理，发送到云端前需确认；付款、签约和用印仍需你在线下办理。';}
  if(platformIdentity){
    $('#login-scope').textContent='使用公司统一账号登录；账号权限由管理员统一分配。';
    if(runtime.synthetic_identity_fixture===true){
      $('#runtime-label').textContent='虚构业务演示工作区';
      $('#login-scope').textContent='本机虚构身份演示：选择测试角色进入；这里没有真实账号认证，请只使用虚构资料。';
      $('#sso-login a').textContent='选择虚构测试身份';
      $('.test-notice').textContent='仅供虚构资料演示，请勿录入真实资料。';
    }
    const error=new URLSearchParams(location.search).get('sso_error');
    if(error){$('#login-error').textContent=error==='unavailable'?'暂时无法登录，请稍后重试。':'登录未完成或尚无使用权限，请重新登录或联系管理员。';history.replaceState(null,'',location.pathname);}
  }
  try{const session=await api('/api/session');state.csrf=session.csrf;state.identity=session;$('.account').textContent=session.display_name||session.username;$('#login').hidden=true;$('#workspace').hidden=false;if(platformIdentity){state.page='office-work';applyOfficeNavigation();}await refresh();if(platformIdentity)await openOfficeFromURL();}catch{showLogin();}
}
async function openOfficeFromURL(){
  if(window.OfficePrivateUI&&await OfficePrivateUI.resume())return;
  const params=new URLSearchParams(location.search),kind=params.get('office_kind'),id=params.get('office_id');
  if(!['reimbursement','purchase'].includes(kind)||!id||!(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i).test(id))return;
  try{await OfficeUI.openCase(kind,id);}catch(error){notice(error.message,true);}
}
function applyOfficeNavigation(){
  const platform=state.identity?.identity_mode==='platform';
  document.querySelectorAll('[data-ia-platform]').forEach(node=>node.hidden=!platform);
  document.querySelectorAll('[data-ia-classic]').forEach(node=>node.hidden=platform);
  document.querySelectorAll('[data-ia-legacy]').forEach(node=>node.hidden=platform);
  if(!platform)return;
  const roles=state.identity.roles||[];
  document.querySelectorAll('[data-ia-top],[data-ia-secondary]').forEach(button=>{
    const page=button.dataset.page;
    const allowed=(page!=='erp'&&!button.hasAttribute('data-requires-admin'))||roles.includes('ADMIN');
    const moneyAllowed=page!=='office-money'||roles.some(role=>['ADMIN','OPERATOR'].includes(role));
    const receiptsAllowed=page!=='office-receipts'||roles.includes('BUSINESS_USER');
    button.hidden=!(allowed&&moneyAllowed&&receiptsAllowed);
  });
}
function setupOfficeShell(){
  const toggle=$('#office-menu-toggle'),sidebar=$('#office-sidebar');
  if(!toggle||!sidebar||typeof toggle.addEventListener!=='function')return;
  const nav=$('#office-navigation'),main=document.querySelector('#workspace > main');
  if(!nav||typeof nav.addEventListener!=='function')return;
  const setOpen=open=>{
    sidebar.classList.toggle('menu-open',open);
    toggle.setAttribute('aria-expanded',String(open));
    toggle.textContent=open?'收起':'菜单';
    document.body.classList.toggle('office-menu-open',open);
    if(main)main.inert=open;
  };
  toggle.addEventListener('click',()=>setOpen(toggle.getAttribute('aria-expanded')!=='true'));
  nav.addEventListener('click',event=>{if(event.target.closest('button[data-page]'))setOpen(false);});
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&toggle.getAttribute('aria-expanded')==='true'){
      setOpen(false);toggle.focus();
    }
  });
  if(typeof window.addEventListener==='function')window.addEventListener('resize',()=>{
    if(window.innerWidth>1100&&toggle.getAttribute('aria-expanded')==='true')setOpen(false);
  });
}
setupOfficeShell();
initialize().catch(()=>{$('#login-error').textContent='无法连接工作台，请检查中心主机是否已启动。';});
