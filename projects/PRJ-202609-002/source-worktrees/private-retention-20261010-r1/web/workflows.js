'use strict';
// Domain-local evidence; allowlisted business actions require explicit confirmation.
const WorkflowUI = (() => {
  const domains = {finance:'财务',legal:'法务',people:'人力',admin:'行政'};
  const caseStates = {active:'办理中',paused:'已暂停',completed:'已结案',cancelled:'已取消'};
  const templateStates = {draft:'待核对',active:'已启用',retired:'已停用'};
  const reviewStates = {missing:'需登记复核',overdue:'已逾期复核',due:'今日复核',upcoming:'未到复核日'};
  const incidentStates = {open:'待处理',retry_pending:'等待重试结果',human_takeover:'人工接管中',resolved:'已解决'};
  const incidentKinds = {failure:'执行失败',blocked:'流程阻塞',manual_takeover:'需要人工接管'};
  function workflowRecordDate(value) {
    const unknown='时间待核对';
    if(typeof value!=='string')return unknown;
    const parts=value.match(/^(\d{4}-\d{2}-\d{2})(?:T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:\d{2}))?$/);
    if(!parts||Number(parts[1].slice(0,4))<1)return unknown;
    const calendar=new Date(parts[1]+'T00:00:00Z');
    if(!Number.isFinite(calendar.getTime())||calendar.toISOString().slice(0,10)!==parts[1])return unknown;
    if(!parts[2])return parts[1];
    if(Number(parts[2])>23||Number(parts[3])>59||Number(parts[4])>59)return unknown;
    const instant=new Date(value);
    if(!Number.isFinite(instant.getTime()))return unknown;
    return instant.toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  }
  const businessNames = {record:'仅记录办理依据','people.documents':'核对入职资料','people.arrangements':'确认入职安排','people.accounts':'确认账号办理','people.activate':'更新员工为在职','people.depart':'登记离职办理','people.handover':'确认工作交接','people.close_accounts':'确认账号关闭','people.archive_files':'确认资料归档','people.finish':'检查物品并办结离职','admin.approve':'批准行政申请','admin.reject':'驳回行政申请','admin.fulfill':'登记行政办理结果','admin.loan':'登记资产领用','admin.return':'登记资产归还','admin.archive':'归档行政事项'};
  const stepStates = {pending:'待办理',done:'已记录完成',skipped:'已说明不适用'};
  Object.assign(businessNames,{'people.labor_review':'核对当时劳动合同依据'});
  Object.assign(businessNames,{'legal.contract_review':'核对合同与原件','legal.contract_plan':'核对逐项履约计划','legal.contract_performance':'核对每项办理结果','legal.contract_archive':'核对合同归档结果'});
  Object.assign(businessNames,{'legal.document_review':'核对文稿内容与修订','legal.document_final':'核对本人定稿','legal.document_sign':'核对实际签署登记','legal.document_match':'核对已签文件与定稿','legal.document_materials':'整理文稿交接资料'});
  Object.assign(businessNames,{'legal.review_intake':'核对合同内容与原件','legal.review_opinions':'核对逐项审阅意见','legal.review_revisions':'核对版本修订结果','legal.review_final':'核对本人定稿'});
  Object.assign(businessNames,{'finance.expense_review':'核对报销明细与原件','finance.expense_approval':'核对本人批准结果','finance.expense_payment':'核对实际付款与退款','finance.expense_closed':'核对报销办结材料','finance.obligation_review':'核对已确认往来','finance.obligation_followup':'核对实际跟进结果','finance.obligation_settlement':'核对分期与实际结算','finance.obligation_closed':'核对往来结清结果'});
  const needsReview = r => !['cancelled','paused'].includes(r.data.status) && !!(r.business_check?.stale_steps.length||r.policy_check?.stale_steps.length);
  Object.assign(businessNames,{'finance.handover_review':'核对本次交付月包','finance.handover_delivery':'核对实际交付结果','finance.handover_receive':'核对本次具名签收','finance.handover_supplements':'核对退回问题与补件','finance.handover_accept':'核对最终接收结果'});
  Object.assign(businessNames,{'admin.seal_review':'核对用印申请与文件原件','admin.seal_approval':'核对本人批准与授权','admin.seal_result':'核对线下用印结果','admin.document_review':'核对普通文件原件','admin.document_archive':'核对实际编号归档'});
  Object.assign(businessNames,{'admin.meeting_record':'核对会议记录','admin.meeting_minutes':'核对本版纪要与原件','admin.meeting_decisions':'核对逐项责任和期限','admin.meeting_progress':'核对每项本轮进展','admin.meeting_acceptance':'核对每项本轮验收与结果凭据','admin.meeting_archive':'核对实际会议归档'});
  Object.assign(businessNames,{'admin.renewal_record':'核对指定周期台账','admin.renewal_start':'核对本轮已开始办理','admin.renewal_materials':'核对准备材料与人工确认','admin.renewal_decision':'核对本人续办或停用决定','admin.renewal_result':'核对本轮独立实际结果','admin.renewal_closure':'核对新期限或停用及旧任务关闭'});
  Object.assign(businessNames,{'admin.purchase_record':'核对采购需求与依据','admin.purchase_selection':'核对报价与选用理由','admin.purchase_approval':'核对本人采购批准','admin.purchase_order':'核对实际订单','admin.purchase_delivery':'核对验收、退货与取消余量','admin.purchase_posting':'核对资产或耗材入库','admin.purchase_financial':'核对付款退款与关联凭据','admin.purchase_archive':'核对实际采购归档'});
  const financeKind = spec => spec.steps.some(t=>t.action?.startsWith('finance.expense_'))?'reimbursement':spec.steps.some(t=>t.action?.startsWith('finance.obligation_'))?'obligation':spec.steps.some(t=>t.action?.startsWith('finance.handover_'))?'handover':null;
  const legalDocument = spec => spec.steps.some(step=>step.action?.startsWith('legal.document_'));
  const legalReview = spec => spec.steps.some(step=>step.action?.startsWith('legal.review_'));
  const legalEvidence = spec => legalDocument(spec)||legalReview(spec);
  const documentSelection = binding => 'document:'+binding.id;
  const adminDocument = spec => spec.code==='B-14-LINKED';
  const adminMeeting = spec => spec.code==='B-13-LINKED';
  const adminRenewal = spec => spec.code==='B-12-LINKED';
  const adminPurchase = spec => spec.code==='B-10-LINKED';
  const adminRepair = spec => spec.code==='B-11-REPAIR';
  const adminInventory = spec => spec.code==='B-11-INVENTORY';
  const peopleLifecycle = spec => ({'B-08-PROBATION':'probation','B-08-ASSIGNMENT':'assignment','B-08-LABOR':'labor'})[spec?.code]||null;
  const peoplePayroll = spec => spec?.code==='H10-PAYROLL';
  Object.assign(businessNames,{'people.payroll_prepare':'保存工资准备资料','people.payroll_reconcile':'保存独立结算核对','people.payroll_archive':'保存本批工资核对资料'});
  function lifecycleReadOnlyCopy(spec){return peopleLifecycle(spec)?'先在原员工或劳动合同台账办理，再返回核对。本流程只留存本人核对记录及当时直接原件，不批准转正、不修改岗位、不签署合同。'+(peopleLifecycle(spec)==='labor'?'续签登记不表示新合同约定期间已经开始，也不代替法律效力判断。':''):null;}
  function lifecycleHistoryTitle(history,observation){
    const steps=history.case_record?.data?.definition?.steps,step=observation.data.step;
    const saved=Array.isArray(steps)?steps.find(item=>item.key===step)?.title:null;
    if(saved)return saved;
    if(step==='effective'&&observation.data.receipt.snapshot.kind==='labor')return '核对续签登记结果';
    return businessNames[observation.data.receipt.action]||'本人核对';
  }
  function lifecycleOriginalView(native,ref,index){
    const prefix=native.kind==='labor'&&ref.source_domain==='legal'
      ?native.labor[0]?.data.legal.id===ref.owner_id?'前份合同依据':native.labor[1]?.data.legal.id===ref.owner_id?'续签合同依据':'当时办理依据'
      :'当时办理依据';
    return {label:prefix+' · 原件 '+(index+1)+' · '+ref.filename,filename:prefix+'-'+(index+1)+'-'+ref.filename};
  }
  const subjectsPath = (domain,spec) => '/api/workflows/'+domain+(domain==='people'&&peopleLifecycle(spec)?'/lifecycle-subjects':'/subjects');
  Object.assign(businessNames,{'people.lifecycle_prepare':'核对人力办理材料','people.lifecycle_decision':'核对实际人力决定','people.lifecycle_effective':'核对人力生效结果','people.lifecycle_follow':'核对人力后续提醒'});
  Object.assign(businessNames,{'admin.asset_inventory_scope':'核对盘点范围','admin.asset_inventory_counts':'核对逐件实物记录','admin.asset_inventory_differences':'核对各次差异处理','admin.asset_inventory_closure':'核对盘点结束结果'});
  Object.assign(businessNames,{'admin.asset_repair_start':'登记实际送修','admin.asset_repair_finish':'登记实际维修结果','admin.asset_repair_review':'核对维修结果与归档'});
  const renewalSelection = binding => 'renew:'+binding.id+':'+binding.cycle_id;
  const conditionTerms = when => when?.conditions || (when ? [when] : []);
  const conditionText = (when,materials) => {
    const comparisons={eq:'等于',ne:'不等于',gt:'大于',gte:'大于或等于',lt:'小于',lte:'小于或等于'};
    const terms=conditionTerms(when).map(term=>{
      const field=materials.find(m=>m.key===term.material),label=field?.label||'材料';
      return 'equals' in term?`${label}为“${term.equals}”`:`${label}${comparisons[term.compare]||'符合'}“${term.value}”${field?.kind==='money'?'元':''}`;
    });
    return `仅当${terms.join(when?.operator==='any'?'或':'且')}时办理`;
  };
  const matchingSubjects = (rows,spec) => s.domain==='people'&&peoplePayroll(spec)?rows.filter(r=>r.kind==='people_payroll'):s.domain==='people'&&!peopleLifecycle(spec)?rows.filter(r=>r.kind==='employee'):s.domain==='people'&&peopleLifecycle(spec)?rows.filter(r=>r.kind==='people_lifecycle'&&r.lifecycle_kind===peopleLifecycle(spec)):financeKind(spec)?rows.filter(r=>r.kind===financeKind(spec)):s.domain==='legal'?rows.filter(row=>row.kind===(legalReview(spec)?'contract_review':legalDocument(spec)?'contract_document':'contract')):s.domain==='admin'?rows.filter(r=>adminInventory(spec)?r.kind==='asset_inventory'&&r.evidence_backed&&['open','closed'].includes(r.status):adminRepair(spec)?r.kind==='asset'&&['available','loaned'].includes(r.status):adminDocument(spec)?r.kind==='document_archive':adminMeeting(spec)?r.kind==='meeting'&&r.evidence_backed:adminRenewal(spec)?r.kind==='renewal'&&!!r.cycle_id:adminPurchase(spec)?r.kind==='purchase'&&r.evidence_backed&&!['cancelled','rejected'].includes(r.status):r.kind!=='document_archive'&&!r.evidence_backed&&!r.cycle_id):rows;
  const actionNames = {complete_step:'记录本步完成',skip_step:'说明不适用',reopen_step:'退回重新办理',pause:'暂停办理',resume:'恢复办理',cancel:'取消办理',close:'检查并结案',reopen:'重新打开办理',publish:'核对并启用',review:'登记本次复核',retire:'停用模板'};
  const s = {domain:'admin',tab:'cases',filter:'active',cases:[],templates:[],templateReviews:[],catalog:[],metrics:null,generation:0,detailGeneration:0,detailOwner:null,reviewReadError:false,case:null,template:null,feedback:null,feedbackOrigin:null,editor:null,incidents:[]};
  const base = () => '/api/workflows/' + s.domain;
  const viewIsCurrent = (generation,domain,csrf) => generation===s.generation && state.page==='workflows' && s.domain===domain && state.csrf===csrf && !$('#workspace')?.hidden;
  function clearReviewReadError(){if(s.reviewReadError){s.reviewReadError=false;notice('');}}
  const showDialog=(...args)=>openDialog(...args);
  function startDetail(){
    const owner={generation:++s.detailGeneration,view:s.generation,domain:s.domain,page:state.page,csrf:state.csrf,navigation:state.navigationGeneration||0,dialog:state.dialogGeneration||0,opened:!!$('#detail')?.open};
    s.detailOwner=owner;return owner;
  }
  function detailIsCurrent(owner){
    return owner.generation===s.detailGeneration && owner.view===s.generation && owner.domain===s.domain && owner.page===state.page && owner.csrf===state.csrf && owner.navigation===(state.navigationGeneration||0) && owner.dialog===(state.dialogGeneration||0) && !$('#workspace')?.hidden && (!owner.opened || $('#detail')?.open!==false);
  }
  function openDetail(owner,title,html){
    if(!detailIsCurrent(owner))return false;
    showDialog(title,html,'workflows');owner.dialog=state.dialogGeneration||0;owner.opened=true;return true;
  }
  function pendingDetail(owner,title){return openDetail(owner,title,'<p role="status">正在读取，请稍候。</p>');}
  function failedDetail(owner,title,action,id){return openDetail(owner,title,`<p role="status">${esc(title)}，请检查连接后重新读取。</p>${btn('重新读取',action,id)}`);}
  const btn = (label, action, value='', primary=false, operation='') => `<button type="button" data-wf="${action}" data-value="${esc(value)}"${operation?` data-operation="${esc(operation)}"`:''}${primary?' class="primary"':''}>${esc(label)}</button>`;
  const textArea = (label,name,value='',extra='') => `<label>${esc(label)}<textarea name="${name}" aria-label="${esc(label)}" ${extra}>${esc(value)}</textarea></label>`;
  const fieldInput = (label,name,value='',extra='') => `<label>${esc(label)}<input name="${name}" aria-label="${esc(label)}" value="${esc(value)}" ${extra}></label>`;
  function materials(spec,values={}) {
    return spec.materials.map(m => m.kind==='file'?`<p class="note-block">${esc(m.label)}：建立记录后上传原件。</p>`:m.kind==='choice'?`<label>${esc(m.label)}${m.required?'（结案前必选）':'（选填）'}<select name="m-${esc(m.key)}"><option value="">请选择办理情况</option>${(m.choices||[]).map(option=>`<option value="${esc(option)}" ${values[m.key]===option?'selected':''}>${esc(option)}</option>`).join('')}</select></label>`:m.kind==='text' ? textArea(m.label+(m.required?'（结案前必填）':'（选填）'),'m-'+m.key,values[m.key]||'','maxlength="4000"') : fieldInput(m.label+(m.required?'（结案前必填）':'（选填）'),'m-'+m.key,values[m.key]||'',`type="${m.kind==='date'?'date':'number'}" ${m.kind==='money'?'min="0" step="0.01"':''}`)).join('');
  }
  const values = (spec,form) => Object.fromEntries(spec.materials.filter(m=>m.kind!=='file').map(m=>[m.key,form.get('m-'+m.key)||'']));
  function download(data,name) {
    const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json;charset=utf-8'}));
    const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);
  }
  const workflowJSON=(owner,path)=>api(path,undefined,{},()=>detailIsCurrent(owner));
  function downloadMaterial(owner,raw,name,message){
    if(!detailIsCurrent(owner))return;
    const url=URL.createObjectURL(raw),link=document.createElement('a');
    link.href=url;link.download=name;document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),60000);
    $('#dialog-error').textContent='';notice(message);
  }
  async function render(owner=null) {
    if(typeof WorkflowRecurringUI!=='undefined')WorkflowRecurringUI.invalidate();
    const previous=s.detailOwner;
    // Keep the acknowledged operation's modal alive while reading its own result.
    // Native close events are queued; closing here would invalidate that owner.
    if(!owner && previous && previous.dialog===(state.dialogGeneration||0) && $('#detail')?.open)$('#detail').close();
    const generation=++s.generation, domain=s.domain, csrf=state.csrf;
    if(owner){owner.view=generation;owner.dialog=state.dialogGeneration||0;owner.opened=!!$('#detail')?.open;}
    if(state.page==='workflows' && !$('#workspace')?.hidden)clearReviewReadError();
    heading('按流程，把事情办完整','材料、办理依据和下一步放在同一处。',btn('刷新','reload'));
    $('#content').innerHTML=owner?`<section class="panel"><p role="status">流程列表尚未读取；关闭窗口后，可点击刷新查看。</p>${btn('刷新列表','reload')}</section>`:'<section class="panel"><p role="status">正在读取流程…</p></section>';
    const current=()=>viewIsCurrent(generation,domain,csrf)&&(!owner||detailIsCurrent(owner));
    const read=path=>api(path,undefined,{},current),path='/api/workflows/'+domain;
    try {
      const [cases,templates,templateReviews,catalog,linked,metrics]=await Promise.all([read(path+'/cases'),read(path+'/templates'),read(path+'/template-reviews'),read('/api/workflows/catalog'),read(path+'/linked-templates'),s.tab==='review'?read(path+'/metrics'):Promise.resolve(null)]);
      if(!viewIsCurrent(generation,domain,csrf)||owner&&!detailIsCurrent(owner))return false;
      Object.assign(s,{cases,templates,templateReviews,catalog:[...linked,...catalog],metrics});paint();return true;
    } catch(e) { if(viewIsCurrent(generation,domain,csrf)&&(!owner||detailIsCurrent(owner))) {$('#content').innerHTML=`<section class="panel"><p>流程未读取，请检查连接后重新读取。</p>${btn('重新读取','reload')}</section>`;}return false; }
  }
  function paintBase() {
    heading('按流程，把事情办完整','先核对材料，再记录办理结果；遇到变化可以退回重办。',btn('周期安排','recurring')+btn('新建办理','new-case','',true));
    const list=s.filter==='all'?s.cases:s.cases.filter(r=>r.data.status===s.filter || s.filter==='active'&&needsReview(r));
    $('#content').innerHTML=`<section class="wf-controls"><label>所属职能<select id="wf-domain">${Object.entries(domains).map(([k,v])=>`<option value="${k}" ${s.domain===k?'selected':''}>${v}</option>`).join('')}</select></label><div class="actions" aria-label="流程视图">${['cases','templates','review'].map(k=>`<button data-wf="tab" data-value="${k}" aria-pressed="${s.tab===k}">${{cases:'办理记录',templates:'流程模板',review:'执行复盘'}[k]}</button>`).join('')}</div></section>${s.tab==='cases'?`<section class="panel"><div class="panel-heading"><h2>${esc(domains[s.domain])}办理记录</h2><label class="wf-filter">显示<select id="wf-filter"><option value="all" ${s.filter==='all'?'selected':''}>全部记录</option>${Object.entries(caseStates).map(([k,v])=>`<option value="${k}" ${s.filter===k?'selected':''}>${v}</option>`).join('')}</select></label></div>${list.length?list.map(r=>`<article class="record"><div class="record-main"><p class="record-title">${esc(r.data.title)}</p><div class="record-meta"><span class="status">${caseStates[r.data.status]}</span><span>${esc(r.data.definition.name)} · 第 ${r.data.template_revision} 版</span><span>已处理 ${r.progress.handled} / ${r.progress.total} 步</span></div><p class="small muted">${esc(nextMessage(r))}</p></div>${btn('查看办理','case',r.id)}</article>`).join(''):`<div class="empty"><h3>这里还没有${s.filter==='all'?'':caseStates[s.filter]}记录</h3><p>先核对并启用适用模板，再为每次业务建立独立办理记录。</p>${btn('查看流程模板','tab','templates')}</div>`}</section>`:templateList()}<p class="small muted section-gap">这里记录人工办理依据，不会代替你付款、签约或操作其他业务台账。结案包不包含原件附件，请保留原件所在职能的记录。</p>`;
  }
  function paintReview() {
    heading('执行复盘','找出积压和反复退回的流程，再决定是否修改模板。',btn('周期安排','recurring')+btn('刷新','reload'));
    const m=s.metrics;
    const controls=`<section class="wf-controls"><label>所属职能<select id="wf-domain">${Object.entries(domains).map(([k,v])=>`<option value="${k}" ${s.domain===k?'selected':''}>${v}</option>`).join('')}</select></label><div class="actions" aria-label="流程视图">${['cases','templates','review'].map(k=>`<button data-wf="tab" data-value="${k}" aria-pressed="${s.tab===k}">${{cases:'办理记录',templates:'流程模板',review:'执行复盘'}[k]}</button>`).join('')}</div></section>`;
    if(!m){$('#content').innerHTML=controls+'<section class="panel"><p>复盘数据尚未读取，请刷新后重试。</p></section>';return;}
    const hours=(value,missing='暂不可计算')=>typeof value==='number'&&Number.isFinite(value)&&value>=0?`${value.toFixed(1)} 小时`:missing;
    const averageNote=item=>Number.isInteger(item.completed_duration_samples)?`平均值按 ${item.completed_duration_samples} 次结案记录计算${item.unavailable_completed_cases?`，另有 ${item.unavailable_completed_cases} 次时间待核对`:''}。`:'';
    const emptyAverage=m.completed===0?'暂无已结案数据':'暂不可计算';
    const timeHint=m.duration.unavailable_cases?'<p class="note-block section-gap" role="status">部分办理记录的时间不完整或先后不一致，暂不计入平均历时；仍可查看办理记录。请对照原记录核对时间依据，系统不会改写旧记录。</p>':'';
    const incidents=m.exceptions?.workflow_incidents||{total:0,unresolved:0,retry_requests:0,takeover_events:0};
    const counts=[['办理中',m.active],['已暂停',m.paused],['逾期步骤',m.overdue_steps],['退回/重开次数',m.activity.return_events],['人工修正',m.activity.manual_corrections],['未解决异常',incidents.unresolved],['待处理反馈',m.feedback_counts.open]];
    const versions=m.by_template.map(item=>`<article class="record"><div class="record-main"><p class="record-title">${esc(item.template_name)} · 第 ${item.template_revision} 版</p><p class="small muted">共 ${item.case_count} 次办理 · 已结案 ${item.completed} · 退回/重开 ${item.return_events} 次 · 人工修正 ${item.manual_corrections} 次 · 待处理反馈 ${item.open_feedback} 条</p><p class="small muted">异常 ${item.incident_count||0} 条 · 未解决 ${item.open_incidents||0} 条 · 重试 ${item.retry_attempts||0} 次 · 人工接管 ${item.human_takeovers||0} 次</p><p class="small muted">结案平均历时：${hours(item.average_completed_calendar_hours,item.completed===0?'暂无已结案数据':'暂不可计算')} ${esc(averageNote(item))}</p></div></article>`).join('');
    const cases=m.case_insights.map(item=>`<article class="record"><div class="record-main"><p class="record-title">${esc(item.title)}</p><p class="small muted">${esc(item.template_name)} · 第 ${item.template_revision} 版 · ${esc(caseStates[item.status])} · 历时${hours(item.elapsed_calendar_hours)}</p><p class="small muted">${item.exception_flags.length?`需要核对：${esc(item.exception_flags.join('、'))} · `:''}退回/重开 ${item.return_events} 次 · 人工修正 ${item.manual_corrections} 次 · 待处理反馈 ${item.open_feedback} 条</p><p class="small muted">异常 ${item.incident_count||0} 条 · 未解决 ${item.open_incidents||0} 条 · 重试 ${item.retry_attempts||0} 次 · 人工接管 ${item.human_takeovers||0} 次</p></div>${btn('查看办理','case',item.case_id)}</article>`).join('');
    const feedback=m.feedback.map(item=>{
      const d=item.data,labels={open:'待处理',resolved:'已随新版处理',dismissed:'已说明不采纳'};
      return `<article class="record"><div class="record-main"><p class="record-title">${esc(d.template_name)} · 第 ${d.template_revision} 版 <span class="status">${labels[d.status]||'待核对'}</span></p><p>${esc(d.note)}</p><p class="small muted">来源办理：${esc(m.case_insights.find(row=>row.case_id===d.case_id)?.title||'请核对原记录')} · ${esc(workflowRecordDate(d.created_at))}${d.resolution_template_id?' · 已关联新版':''}</p></div><div class="actions">${btn('查看来源办理','case',d.case_id)}${d.status==='open'?btn('处理反馈','feedback-manage',item.id):btn('重新打开','feedback-reopen',item.id)}</div></article>`;
    }).join('');
    $('#content').innerHTML=controls+`<section class="panel"><div class="panel-heading"><h2>${esc(domains[s.domain])}流程概况</h2><span class="small muted">按当前记录统计</span></div><div class="wf-review-grid">${counts.map(([name,count])=>`<div><strong>${count}</strong><span>${name}</span></div>`).join('')}</div><p class="small muted section-gap">已结案 ${m.completed} 次，平均历时 ${hours(m.duration.average_completed_calendar_hours,emptyAverage)}。${esc(averageNote(m.duration))}异常共 ${incidents.total||0} 条，未解决 ${incidents.unresolved||0} 条，重试请求 ${incidents.retry_requests||0} 次，人工接管 ${incidents.takeover_events||0} 次；系统不会据此声称外部动作已执行。历时按日历时间计算，在办期间含暂停时间；记录完成不代表线下业务已执行。</p>${timeHint}</section><section class="panel section-gap"><h2>按模板版本查看</h2>${versions||'<p class="muted">还没有办理记录；先启用模板并建立办理。</p>'}</section><section class="panel section-gap"><h2>逐条核对</h2>${cases||'<p class="muted">还没有可复盘的办理记录。</p>'}</section><section class="panel section-gap"><h2>流程改版反馈</h2><p class="small muted">反馈绑定提交时的模板版本；只有你确认并启用新版后，才能标记为已处理。在办事项不会被新版静默改动。</p>${feedback||'<p class="muted">还没有流程反馈。打开一条办理记录即可提出建议。</p>'}</section>`;
  }
  function updateScopeHint() {
    const hint=document.querySelector('#content > p:last-child');
    if(hint)hint.textContent='原件保留在所属职能。标有“更新台账”的步骤经你确认后会实际更新记录；不会自动付款、签约或操作外部账号。';
    if(hint&&s.domain==='finance')hint.textContent='关联财务流程用于核对实际结果。批准、收付款和办结须在原业务中处理，再返回确认；旧记录与原件继续保留。';
    if(hint&&s.domain==='legal')hint.textContent='合同审查、文稿签署与合同履约分别核对。先在原合同保存实际结果，再返回流程确认；资料变化后请重新核对。';
    if(hint&&s.domain==='admin')hint.textContent='采购、续期、会议、用印与文件档案核对原台账和原件。资产维修流程经你核对并确认，会登记实际送修和结果；不会联络维修方、付款或维修实物。';
  }
  function nextMessage(row,closeout=null) {
    if(closeout?.unresolved_incident_count)return ['completed','cancelled'].includes(row.data.status)?'仍有未解决异常，请先重新打开办理，再核对处理结果。':'仍有未解决异常，结案前请核对并登记处理结果。';
    if(row.policy_check?.problems?.length)return row.policy_check.problems[0];
    if(needsReview(row))return '原业务结果已变化，请重新打开并退回相关步骤核对。';
    if(row.business_check?.problems?.length)return row.business_check.problems[0];
    if(row.data.status!=='active')return row.data.status==='paused'?'恢复办理后可继续处理。':row.data.status==='completed'?'本次办理已结案，可查看记录或导出。':'本次办理已取消，记录保留。';
    if(row.ready_steps.length)return '下一步：'+row.data.definition.steps.find(t=>t.key===row.ready_steps[0]).title;
    if(row.missing_materials.length)return '待补：'+row.missing_materials.map(m=>m.label).join('、');
    if(row.business_check){
      const pending=row.data.definition.steps.find(step=>row.applicability?.[step.key]==='active'&&row.data.steps[step.key].status==='pending');
      const problem=pending&&row.business_check.stages[pending.key]?.problems[0];
      if(problem)return '下一步：'+problem;
    }
    if(row.progress.handled===row.progress.total&&closeout?.available===false)return '结案检查暂未读取，请重新读取后核对。';
    return row.progress.handled===row.progress.total?(closeout?'步骤已处理，请核对材料、异常和结案条件。':'步骤已处理；请打开记录，核对材料、异常和结案条件。'):'请查看各步骤的待办要求。';
  }
  function templateList() {
    const existing=new Set(s.templates.map(t=>t.data.definition.code));
    return `<section class="panel"><div class="panel-heading"><h2>我的流程模板</h2>${btn('自建模板','custom')}</div><p class="small muted">启用前请按实际工作核对。修改已启用模板需建立新版，原有办理记录仍按旧版继续；到期复核不会自动批准或修改模板。</p>${s.templates.length?s.templates.map(t=>{const review=s.templateReviews.find(item=>item.template_id===t.id);return `<article class="record"><div class="record-main"><p class="record-title">${esc(t.data.definition.name)}</p><div class="record-meta"><span class="status">${templateStates[t.data.status]}</span><span>${esc(t.data.definition.code)} · 第 ${t.data.revision} 版</span><span>${t.data.definition.steps.length} 个步骤</span></div>${t.data.status==='active'&&review?`<p class="small ${review.state==='overdue'||review.state==='missing'?'danger':'muted'}">${esc(reviewStates[review.state]||'待复核')} · ${esc(review.review_due||'未生成日期')}${review.responsible?' · 责任人：'+esc(review.responsible):''}</p>`:''}</div>${btn('查看模板','template',t.id)}</article>`}).join(''):'<p class="muted">尚无模板，可从下方参考流程建立草稿。</p>'}</section><section class="panel section-gap"><h2>参考流程</h2><p class="muted">参考流程不是已生效制度。建立草稿后，可以调整材料、步骤与期限，再决定启用。</p>${s.catalog.filter(c=>c.domain===s.domain).map(c=>`<article class="record"><div class="record-main"><p class="record-title">${esc(c.definition.name)}</p><p class="small muted">${esc(c.definition.purpose)}</p></div>${existing.has(c.definition.code)?'<span class="small muted">已建立模板</span>':btn('建立草稿','catalog',c.definition.code)}</article>`).join('')}</section>`;
  }
  async function showTemplate(id,owner=startDetail()) {
    if(!pendingDetail(owner,'正在读取流程模板'))return;
    s.case=null;s.template=null;
    let row;
    try{row=await api('/api/workflows/'+owner.domain+'/templates/'+encodeURIComponent(id));}
    catch(error){failedDetail(owner,'流程模板未读取','template',id);return;}
    if(!detailIsCurrent(owner))return;
    s.template=row;
    const openDialog=(title,html)=>openDetail(owner,title,html);
    const t=s.template,d=t.data,spec=d.definition;
    const governance=d.governance||{};
    const reviewDue=governance.review_due||'启用后生成';
    const review=s.templateReviews.find(item=>item.template_id===id);
    openDialog(spec.name,`<p class="eyebrow">${esc(domains[s.domain])} · 第 ${d.revision} 版 · ${templateStates[d.status]}</p><p>${esc(spec.purpose)}</p><section class="note-block"><h3>SOP治理信息</h3><p>责任人：${esc(spec.responsible||'待指定')}</p><p>制度依据：${esc(spec.policy_reference||'未填写')}</p><p>复核周期：${esc(spec.review_cycle_days||180)} 天 · 下次复核：${esc(reviewDue)}</p>${review?`<p class="small ${review.state==='overdue'||review.state==='missing'?'danger':'muted'}">复核状态：${esc(reviewStates[review.state]||'待复核')}</p>`:''}${governance.reviewed_by?`<p class="small muted">最近核对：${esc(governance.reviewed_by)} · ${esc(governance.reviewed_at||'')}</p>`:''}</section><h3>材料要求</h3><ul>${spec.materials.map(m=>`<li>${esc(m.label)} · ${m.required?'结案前必填':'选填'}${m.kind==='choice'?' · 可选：'+esc((m.choices||[]).join('、')):''}</li>`).join('')||'<li>没有预设材料。</li>'}</ul><h3>办理步骤</h3><ol class="wf-timeline">${spec.steps.map(step=>`<li><h3>${esc(step.title)}${step.optional?'（选办）':''}</h3><p>${esc(step.instructions)}</p><p class="small muted">开始后 ${step.due_days} 天内办理${step.depends_on.length?' · 前置：'+esc(step.depends_on.map(k=>spec.steps.find(p=>p.key===k).title).join('、')):''}${step.when?' · '+esc(conditionText(step.when,spec.materials)):''}</p></li>`).join('')}</ol><div class="form-footer">${d.status==='draft'?btn('修改草稿','edit-template')+btn('核对并启用','template-action','publish',true):btn('建立新版本','revision')+(d.status==='active'?btn('登记本次复核','template-action','review')+btn('停用模板','template-action','retire'):'')}</div>`);
  }
  function editTemplate(spec, mode) {
    s.editor={spec:structuredClone(spec),mode};paintEditor();
  }
  function readEditor(form) {
    const data=new FormData(form), spec=s.editor.spec;
    spec.code=data.get('code');spec.name=data.get('name');spec.purpose=data.get('purpose');
    spec.responsible=(data.get('responsible')||'').trim()||null;
    spec.policy_reference=(data.get('policy_reference')||'').trim()||null;
    spec.review_cycle_days=Number(data.get('review_cycle_days')||180);
    spec.materials.forEach((m,i)=>{m.label=data.get('ml-'+i);m.kind=data.get('mk-'+i);m.required=data.has('mr-'+i);m.choices=m.kind==='choice'?(data.get('mo-'+i)||'').split(/\r?\n/).map(value=>value.trim()).filter(Boolean):[];});
    spec.steps.forEach((step,i)=>{step.title=data.get('st-'+i);step.instructions=data.get('si-'+i);step.due_days=Number(data.get('sd-'+i));step.optional=data.has('so-'+i);step.depends_on=data.getAll('sp-'+i);step.materials=data.getAll('sm-'+i);});
    spec.steps.forEach((step,i)=>{step.action=data.get('sa-'+i)||'record';step.action_input=['people.depart','admin.loan'].includes(step.action)?data.get('sap-'+i)||null:null;});
    spec.steps.forEach((step,i)=>{
      const mode=data.get('swo-'+i);
      const terms=Array.from({length:5},(_,j)=>{
        const material=data.get(`swm-${i}-${j}`)||'',value=data.get(`swv-${i}-${j}`)||'';
        const compare=data.get(`swc-${i}-${j}`);
        return compare==='choice'?{material,equals:value}:{material,compare,value};
      });
      step.when=mode==='single'?(terms[0].material?terms[0]:null):['all','any'].includes(mode)?
        {operator:mode,conditions:terms.filter(term=>term.material)}:null;
    });
  }
  function paintEditorBase() {
    const spec=s.editor.spec;
    openDialog(s.editor.mode==='edit'?'修改流程草稿':'建立流程草稿',`<form id="wf-template-edit">${fieldInput('模板编号','code',spec.code,`required pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){1,39}" ${s.editor.mode==='new'?'':'readonly'}`)}${fieldInput('模板名称','name',spec.name,'required minlength="2" maxlength="100"')}${textArea('适用目的与范围','purpose',spec.purpose,'required minlength="2" maxlength="1200"')}<section class="note-block"><h3>SOP治理信息</h3><p class="small muted">每个启用版本都要有责任人；启用时会记录核对人和下次复核日期。周期不是法律保留期限。</p>${fieldInput('流程负责人','responsible',spec.responsible||'','required minlength="1" maxlength="120"')}${fieldInput('制度或依据编号（可选）','policy_reference',spec.policy_reference||'','maxlength="240"')}${fieldInput('复核周期（天）','review_cycle_days',spec.review_cycle_days||180,'type="number" min="1" max="3650" required')}</section><h3>材料清单</h3><div class="wf-editor-list">${spec.materials.map((m,i)=>`<fieldset><legend>材料 ${i+1}</legend>${fieldInput('材料名称','ml-'+i,m.label,'required minlength="2" maxlength="80"')}<label>填写类型<select name="mk-${i}">${[['text','文字'],['date','日期'],['money','金额']].map(([k,v])=>`<option value="${k}" ${m.kind===k?'selected':''}>${v}</option>`).join('')}</select></label><label class="check"><input type="checkbox" name="mr-${i}" ${m.required?'checked':''}>结案前必须填写</label>${btn('移除此材料','remove-material',i)}</fieldset>`).join('')}</div>${btn('增加材料','add-material')}<h3 class="section-gap">步骤与要求</h3><p class="small muted">前置步骤和本步材料可以多选；不选前置步骤表示可以直接开始。</p>${spec.steps.map((step,i)=>`<fieldset class="section-gap"><legend>步骤 ${i+1}</legend>${fieldInput('步骤名称','st-'+i,step.title,'required minlength="2" maxlength="100"')}${textArea('办理及完成要求','si-'+i,step.instructions,'required minlength="2" maxlength="1200"')}<div class="field-grid">${fieldInput('开始后多少天内办理','sd-'+i,step.due_days,'type="number" min="0" max="3650" required')}<label class="check"><input type="checkbox" name="so-${i}" ${step.optional?'checked':''}>不适用时允许说明原因并跳过</label></div><div class="field-grid"><div><p>前置步骤</p>${spec.steps.filter(p=>p.key!==step.key).map(p=>`<label class="check"><input type="checkbox" name="sp-${i}" value="${esc(p.key)}" ${step.depends_on.includes(p.key)?'checked':''}>${esc(p.title||'未命名步骤')}</label>`).join('')||'<p class="small muted">没有其他步骤</p>'}</div><div><p>本步必需材料</p>${spec.materials.map(m=>`<label class="check"><input type="checkbox" name="sm-${i}" value="${esc(m.key)}" ${step.materials.includes(m.key)?'checked':''}>${esc(m.label||'未命名材料')}</label>`).join('')||'<p class="small muted">没有材料</p>'}</div></div>${spec.steps.length>1?btn('移除此步骤','remove-step',i):''}</fieldset>`).join('')}<div class="detail-actions">${btn('增加步骤','add-step')}</div><div class="form-footer"><button class="primary" type="submit">保存草稿</button></div></form>`);
  }
  function syncConditionControls(container,i){
    const mode=container.querySelector(`[name="swo-${i}"]`).value;
    container.querySelectorAll('[data-condition-row]').forEach((row,j)=>{row.hidden=mode==='always'||(mode==='single'&&j>0);});
    container.querySelector('[data-condition-hint]').hidden=mode==='always';
  }
  function syncConditionTerm(row){
    const material=row.querySelector('select[name^="swm-"]')?.value;
    const index=s.editor.spec.materials.findIndex(m=>m.key===material);
    const kind=index<0?'':document.querySelector(`[name="mk-${index}"]`)?.value||s.editor.spec.materials[index].kind;
    const comparator=row.querySelector('select[name^="swc-"]');
    for(const option of comparator.options)option.disabled=kind==='choice'?option.value!=='choice':
      ['money','date'].includes(kind)?option.value==='choice':option.value!=='choice';
    if(comparator.selectedOptions[0]?.disabled)comparator.value=kind==='choice'?'choice':'gte';
    row.querySelector('input[name^="swv-"]').placeholder=kind==='date'?'例如 2026-09-24':kind==='money'?'例如 200.00':'与办理情况选项完全一致';
  }
  function enhanceEditor() {
    const spec=s.editor.spec;
    spec.materials.forEach((m,i)=>{
      const select=document.querySelector(`[name="mk-${i}"]`);
      select.add(new Option('原件附件','file',false,m.kind==='file'));
      select.add(new Option('办理情况（分支选择）','choice',false,m.kind==='choice'));
      select.closest('fieldset').insertAdjacentHTML('beforeend',textArea('办理情况选项（每行一个）','mo-'+i,(m.choices||[]).join('\n'),'maxlength="1000"'));
      select.closest('fieldset').querySelector(`[name="mo-${i}"]`).closest('label').hidden=m.kind!=='choice';
    });
    spec.steps.forEach((step,i)=>{
      const container=document.querySelector(`[name="st-${i}"]`).closest('fieldset');
      const terms=conditionTerms(step.when),mode=step.when?.operator||(step.when?'single':'always');
      const conditionRows=Array.from({length:5},(_,j)=>`<div class="field-grid" data-condition-row="${j}"><label>条件 ${j+1} 的材料<select name="swm-${i}-${j}"><option value="">${j<2?'请选择':'不增加'}</option>${spec.materials.map(m=>`<option value="${esc(m.key)}" ${terms[j]?.material===m.key?'selected':''}>${esc(m.label||'未命名材料')}</option>`).join('')}</select></label><label>比较方式<select name="swc-${i}-${j}">${[['choice','办理情况为'],['eq','等于'],['ne','不等于'],['gt','大于'],['gte','大于或等于'],['lt','小于'],['lte','小于或等于']].map(([key,label])=>`<option value="${key}" ${key===(terms[j]?.compare||'choice')?'selected':''}>${label}</option>`).join('')}</select></label>${fieldInput('比较值','swv-'+i+'-'+j,terms[j]?.equals??terms[j]?.value??'','maxlength="80"')}</div>`).join('');
      container.insertAdjacentHTML('beforeend',`<label>何时需要这一步<select name="swo-${i}">${[['always','始终需要'],['single','满足一个条件'],['all','同时满足全部条件'],['any','满足任意一个条件']].map(([key,label])=>`<option value="${key}" ${mode===key?'selected':''}>${label}</option>`).join('')}</select></label>${conditionRows}<p class="small muted" data-condition-hint>选择必填的办理情况、金额或日期材料，再填写对应选项或比较值。组合条件为 2—5 项；条件未确定时不会放行步骤或发送提醒。</p><label>确认完成时执行<select name="sa-${i}">${Object.entries(businessNames).filter(([key])=>key==='record'||key.startsWith(s.domain+'.')).map(([key,label])=>`<option value="${key}" ${key===(step.action||'record')?'selected':''}>${esc(label)}</option>`).join('')}</select></label><label>动作所用材料（离职日期或领用员工编号）<select name="sap-${i}"><option value="">不需要</option>${spec.materials.filter(m=>m.kind==='text'||m.kind==='date').map(m=>`<option value="${esc(m.key)}" ${m.key===step.action_input?'selected':''}>${esc(m.label)}</option>`).join('')}</select></label><p class="small muted">更新台账后不能直接撤销此步；纠正需另建事项保留原结果。</p>`);
      syncConditionControls(container,i);
      container.querySelectorAll('[data-condition-row]').forEach(syncConditionTerm);
      if(['finance','legal'].includes(s.domain)||adminPurchase(spec)){
        container.querySelector(`[name="sap-${i}"]`).closest('label').hidden=true;
        container.querySelector('p:last-child').textContent='核对只记录已发生的业务结果。关联模板须保留完整必办步骤及先后顺序，不能省略或设为选办。';
      }
    });
  }
  function newCaseBase(id,owner=null) {
    const openDialog=(title,html)=>owner?openDetail(owner,title,html):showDialog(title,html);
    const active=s.templates.filter(t=>t.data.status==='active');
    if(!active.length){s.tab='templates';paint();notice('请先核对并启用一个流程模板，再开始办理。');return;}
    const t=active.find(t=>t.id===id)||active[0];s.template=t;
    openDialog('新建办理',`<form id="wf-create"><label>适用模板<select id="wf-case-template">${active.map(a=>`<option value="${a.id}" ${a.id===t.id?'selected':''}>${esc(a.data.definition.name)} · 第 ${a.data.revision} 版</option>`).join('')}</select></label>${fieldInput('本次事项名称','title','','required minlength="2" maxlength="160" placeholder="例如：九月办公电脑采购"')}<p class="small muted">材料可以先留空，保存后会显示待补项。切换模板会重新开始填写。</p><div class="field-grid">${materials(t.data.definition)}</div>${testCheck}<div class="form-footer"><button class="primary">建立办理记录</button></div></form>`);
    if(s.domain==='legal'&&legalEvidence(t.data.definition))$('#wf-create')._documentContext={domain:s.domain,template_id:t.id,template_version:t.version};
  }
  function subjectSelect(rows,selected='',spec=null) {
    if(s.domain==='people'&&peoplePayroll(spec))return `<label>办理对象<select name="subject_id" aria-label="办理对象" required><option value="">请选择本次工资资料批次</option>${rows.map(r=>`<option value="${esc(r.id)}" ${r.id===selected?'selected':''}>${esc(r.label)} · ${esc(codeLabel(r))} · ${esc(r.status_label||'待核对')}</option>`).join('')}</select></label>`;
    if(s.domain==='people'&&peopleLifecycle(spec))return `<label>办理对象<select name="subject_id" aria-label="办理对象" required><option value="">请选择本次人力办理事项</option>${rows.map(r=>`<option value="${esc(r.id)}" ${r.id===selected?'selected':''}>${esc(r.label)} · ${esc(codeLabel(r))} · ${esc(r.status_label||'待核对')}</option>`).join('')}</select></label>`;
    return `<label>办理对象<select name="subject_id" aria-label="办理对象" required><option value="">${s.domain==='legal'?(spec&&legalReview(spec)?'请选择本次审查的合同':spec&&legalDocument(spec)?'请选择本次文稿对应的合同':'请选择已核对的履约合同'):s.domain==='finance'?'请选择对应财务事项':s.domain==='admin'&&spec&&adminInventory(spec)?'请选择本次资产盘点批次':s.domain==='admin'&&spec&&adminMeeting(spec)?'请选择有原件留存的会议':s.domain==='admin'&&spec&&adminRenewal(spec)?'请选择期限台账中的具体办理周期':s.domain==='admin'&&spec&&adminPurchase(spec)?'请选择已登记需求明细的采购':s.domain==='admin'&&rows.length&&rows.every(r=>r.kind==='document_archive')?'请选择专用文件档案':'请选择已有员工或行政记录'}</option>${rows.map(r=>`<option value="${esc(r.id)}" ${r.id===selected?'selected':''}>${esc(r.label)} · ${esc(codeLabel(r))} · ${esc(r.status_label||(r.status==='active'&&s.domain==='people'?'在职':statuses[r.status]||'待核对'))}</option>`).join('')}</select></label>`;
  }
  const codeLabel = row => row.code || row.id;
  function bindDocumentForm(form) {
    if(form&&s.domain==='legal'&&s.case&&legalEvidence(s.case.data.definition))form._documentContext={domain:s.domain,case_id:s.case.id,version:s.case.version,fingerprint:s.case.business_check?.fingerprint};
  }
  function documentFormIsCurrent(form) {
    const owner=form._documentContext;
    if(!owner)return true;
    if(state.page!=='workflows'||s.domain!==owner.domain)return false;
    if(owner.template_id)return s.template?.id===owner.template_id&&s.template.version===owner.template_version;
    return s.case?.id===owner.case_id&&s.case.version===owner.version&&s.case.business_check?.fingerprint===owner.fingerprint;
  }
  async function bindingForm(owner=startDetail()) {
    const row=s.case,domain=s.domain,version=row.version,spec=row.data.definition;
    const rows=await workflowJSON(owner,subjectsPath(domain,spec));
    if(!detailIsCurrent(owner)||state.page!=='workflows'||s.domain!==domain||s.case?.id!==row.id||s.case.version!==version)return;
    const document=s.domain==='legal'&&legalDocument(spec),review=s.domain==='legal'&&legalReview(spec),binding=row.data.binding;
    const selected=binding?(peopleLifecycle(spec)||peoplePayroll(spec)?binding.selection:review?'review:'+binding.id:document?documentSelection(binding):adminRenewal(spec)?renewalSelection(binding):binding.id):'';
    const openDialog=(title,html)=>openDetail(owner,title,html);
    openDialog(review?'重新选择审查合同':document?'重新选择文稿':'重新核对关联台账',`<form id="wf-binding">${subjectSelect(matchingSubjects(rows,spec),selected,spec)}<p class="note-block">${review?'改选合同后需重新完成四步审查核对，原合同与旧核对记录继续保留；不会替你定稿或签署。':document?'改选文稿后需重新完成五步核对，原合同与旧核对记录继续保留；不会替你定稿、签署、付款或办结履约。':adminRenewal(spec)?'明确选择本次要核对的周期。改选后须重新逐步核对，旧周期和旧核对记录继续保留；不会撤销原台账实际办理结果。':'关联对象或资料有变化时，已记录的人工确认需重新办理。已更新台账的步骤不能通过此操作撤销。'}</p>${textArea('重新核对原因','reason','','required minlength="2" maxlength="1000"')}${confirmCheck}<div class="form-footer"><button class="primary">确认关联当前记录</button>${btn('返回办理记录','back')}</div></form>`);
    bindDocumentForm($('#wf-binding'));
  }
  async function enhanceNewCase(owner=null) {
    const spec=s.template.data.definition;
    if(!spec.steps.some(step=>(step.action||'record')!=='record'))return;
    const form=$('#wf-create'), domain=s.domain, id=s.template.id;
    const rows=await api(subjectsPath(domain,spec));
    if(!form?.isConnected||s.domain!==domain||s.template?.id!==id||owner&&!detailIsCurrent(owner))return;
    form.insertAdjacentHTML('afterbegin',subjectSelect(matchingSubjects(rows,spec),'',spec)+`<p class="note-block">${lifecycleReadOnlyCopy(spec)|| (s.domain==='legal'?(legalReview(spec)?'本流程按四步核对合同内容、审阅意见、修订和本人定稿；不会替你定稿或签署。签署与履约另行办理。':legalDocument(spec)?'本流程按五步核对文稿、本人定稿、实际签署登记、已签文件与交接资料；不会替你定稿、签署、付款或办结履约。':'本流程核对合同台账与履约原件，不代替签署、付款或续约。'):s.domain==='finance'?'本流程核对所选财务事项的实际结果，不代替批准、付款、签收或结清。':adminDocument(spec)?'选择专用文件档案。需要用印时另选用印申请；批准、盖章、归档仍在原台账办理。':adminMeeting(spec)?'选择有原件留存的会议。先在原会议完成确认、跟进、验收和归档，再逐步返回核对；本流程不会重复执行这些动作。':adminRenewal(spec)?'选择期限台账的具体办理周期，先在原台账办理，再逐步返回核对。本流程不付款、不通知服务商，也不会用新一轮覆盖旧轮核对记录。':adminPurchase(spec)?'选择已登记需求明细的采购。批准、实际下单、验收入库、付款和归档仍在对应台账办理；这里只核对已发生的结果，不重复执行。':adminInventory(spec)?'选择本次盘点批次。实物核对和本人差异决定仍在原台账办理；这里只逐步核对已有记录和原件，不修改原资产。':'本流程会更新所选对象。确认每一步前请核对办理凭据。')}</p>`);
  }
  async function adminSealInputs(form,spec,values={},owner=null){
    if(!adminDocument(spec)||!form?.isConnected)return;
    const records=await api('/api/admin/seals');if(!form.isConnected||owner&&!detailIsCurrent(owner))return;
    const current=form.elements.namedItem('m-seal_id');if(!current)return;
    const options=records.filter(r=>r.data?.seal_schema===1&&!['rejected','cancelled','revoked'].includes(r.data.status));
    current.closest('label').outerHTML=`<label>关联用印申请（需用印时选择）<select name="m-seal_id" aria-label="关联用印申请"><option value="">先建立专用用印申请，再选择</option>${options.map(r=>`<option value="${esc(r.id)}" ${r.id===values.seal_id?'selected':''}>${esc(r.data.title)} · ${esc(r.data.code)} · ${esc(r.data.document_version)} · ${esc(r.data.status)}</option>`).join('')}</select></label>`;
  }
  async function employeeInputs(form,spec,values={},owner=null) {
    const keys=[...new Set(spec.steps.filter(step=>step.action==='admin.loan').map(step=>step.action_input))];
    if(!keys.length)return;
    const rows=await api('/api/workflows/'+(owner?.domain||s.domain)+'/eligible-people');if(!form.isConnected||owner&&!detailIsCurrent(owner))return;
    keys.forEach(key=>{
      const input=form.elements.namedItem('m-'+key),field=spec.materials.find(m=>m.key===key);if(!input||!field)return;
      input.closest('label').outerHTML=`<label>${esc(field.label)}<select name="m-${esc(key)}" aria-label="${esc(field.label)}"><option value="">请选择在职员工</option>${rows.map(r=>`<option value="${esc(r.id)}" ${r.id===values[key]?'selected':''}>${esc(r.label)} · ${esc(r.code)}</option>`).join('')}</select></label>`;
    });
  }
  async function assetRepairInputs(form,spec,values={},owner=null){
    if(!adminRepair(spec)||!form?.isConnected)return;
    form._assetRepairOwner=owner;
    const generation=form._assetRepairGeneration=(form._assetRepairGeneration||0)+1;
    const identifier=form.elements.namedItem('subject_id')?.value||s.case?.data.binding?.id;
    const input=form.elements.namedItem('m-approval_original');if(!input)return;
    const label=spec.materials.find(field=>field.key==='approval_original')?.label||'送修批准原件';
    const render=rows=>{
      const current=form.elements.namedItem('m-approval_original');if(!current)return;
      current.closest('label').outerHTML=`<label>${esc(label)}<select name="m-approval_original" aria-label="${esc(label)}"><option value="">${identifier?'请选择本资产批准原件':'先选择要维修的资产'}</option>${rows.filter(file=>!file.error).map(file=>`<option value="${esc(file.id)}" ${file.id===values.approval_original?'selected':''}>${esc(file.filename)}</option>`).join('')}</select></label>`;
    };
    if(!identifier){render([]);return;}
    render([]);
    const loaded=await api('/api/admin/assets/'+encodeURIComponent(identifier));
    if(!form.isConnected||state.page!=='workflows'||s.domain!=='admin'||generation!==form._assetRepairGeneration||owner&&!detailIsCurrent(owner)
        ||(form.elements.namedItem('subject_id')?.value||s.case?.data.binding?.id)!==identifier)return;
    if(!Array.isArray(loaded.originals)||loaded.asset?.id!==identifier)throw new Error('资产原件未读取完整，请回原资产核对后重新选择。');
    render(loaded.originals);
  }
  document.addEventListener('change',async event=>{
    if(event.target.name!=='subject_id')return;
    const form=event.target.closest('#wf-create');if(!form||!s.template||!adminRepair(s.template.data.definition))return;
    const identifier=event.target.value||form.elements.namedItem('subject_id')?.value;
    const generation=(form._assetRepairGeneration||0)+1,owner=form._assetRepairOwner;
    try{await assetRepairInputs(form,s.template.data.definition,{},form._assetRepairOwner);}
    catch(error){if(form.isConnected&&state.page==='workflows'&&s.domain==='admin'&&generation===form._assetRepairGeneration
        &&form.elements.namedItem('subject_id')?.value===identifier&&(!owner||detailIsCurrent(owner)))
      notice('批准原件未读取，请检查连接并重新选择资产。',true);}
  });
  async function confirmedHistoryResponse(id, archive=false, original=null, owner=null) {
    let response;
    try{response=await fetch('/api/workflows/people/cases/'+encodeURIComponent(id)+'/confirmed-history'+(original?'/originals/'+encodeURIComponent(original):archive?'/archive':''),{cache:'no-store'});}
    catch(e){throw new Error('连接未完成，请稍后重新打开本次事项再试。');}
    if(owner&&!detailIsCurrent(owner))return null;
    if(response.status===401){showLogin();throw new Error('请重新登录后查看当时确认资料。');}
    if(response.status===409)throw new Error('当时确认资料未保存完整或已无法核对。请保留旧记录，不要用今天的员工资料补填。');
    if(response.status===404)throw new Error('未找到这次确认资料，请返回流程列表重新打开事项。');
    if(!response.ok)throw new Error('当时确认资料暂时无法读取，请稍后重新打开事项再试。');
    return response;
  }
  async function showConfirmedHistory(id,owner=startDetail()) {
    pendingDetail(owner,'正在读取当时确认资料');
    const response=await confirmedHistoryResponse(id,false,null,owner);if(!response)return;
    let history;
    try{history=await response.json();}
    catch(e){throw new Error('当时确认资料未读取完整，请重新打开本次事项再试。');}
    if(!detailIsCurrent(owner)||s.domain!=='people'||s.case?.id!==id||state.page!=='workflows')return;
    if(!Array.isArray(history.employee_snapshots)||!history.employee_snapshots.length||!Array.isArray(history.confirmations)||history.historical_only!==true)
      throw new Error('这次事项没有可查看的当时确认资料，请保留旧记录并核对原件。');
    const openDialog=(title,html)=>openDetail(owner,title,html);
    const locations=new Map(history.confirmations.map(item=>[item.id,item.location]));
    const personStates={onboarding:'入职办理中',active:'在职',offboarding:'离职办理中',departed:'已离职'};
    const personData=data=>`<dl class="summary">${[['姓名',data.name],['员工编号',data.code],['岗位',data.role],['部门',data.department],['工作地点',data.location],['员工状态',personStates[data.status]||'待核对'],['入职日期',data.start],['离职日期',data.end]].map(([label,value])=>`<dt>${esc(label)}</dt><dd>${esc(value||'未登记')}</dd>`).join('')}</dl>`;
    const cards=[...history.employee_snapshots].sort((a,b)=>a.data.at.localeCompare(b.data.at)||a.id.localeCompare(b.id)).map(row=>{
      const d=row.data,originals=[...d.originals,...d.workflow_originals];
      return `<li><h3>${esc(businessNames[d.action]||'本人确认资料')}</h3><p>${esc(d.before.data.name)} · ${esc(d.actor)} · <time>${esc(new Date(d.at).toLocaleString('zh-CN',{hour12:false}))}</time></p>${locations.get(row.id)==='previous'?'<p class="small muted">此前确认，之后已重新核对或重新关联。</p>':''}<p class="wf-evidence">${esc(d.note)}</p><details><summary>查看办理前后资料与当时原件</summary><div class="field-grid"><section><h4>办理前</h4>${personData(d.before.data)}</section><section><h4>${d.receipt.observational?'核对时（未变更员工）':'办理后'}</h4>${personData(d.after.data)}</section></div>${d.material_definitions.length?`<h4>当时步骤材料</h4>${d.material_definitions.map(field=>`<p class="small"><strong>${esc(field.label)}：</strong>${esc(field.kind==='file'?d.workflow_originals.find(item=>item.id===d.workflow_materials[field.key])?.filename||'未留存原件':d.workflow_materials[field.key]||'未填写')}</p>`).join('')}`:''}<h4>本次直接引用的原件</h4>${originals.length?`<ul>${originals.map(item=>`<li><button type="button" data-wf="people-history-original" data-case="${esc(id)}" data-value="${esc(item.id)}" data-filename="${esc(item.filename)}">下载 ${esc(item.filename)}</button></li>`).join('')}</ul>`:'<p class="small muted">这次确认未直接引用员工或流程原件。</p>'}</details></li>`;
    }).join('');
    openDialog('当时确认资料',`<section class="wf-case-intro"><p class="eyebrow">已保存 ${history.employee_snapshots.length} 次本人确认 · 流程${esc(caseStates[history.case_status]||'待核对')}</p><p>这里保留当时办理的资料，不是员工现在的档案。</p><p class="small">重新核对、取消办理或员工后续变更，不会改写旧确认；查看或下载也不会替代当前办理、专业审核和线下结果。</p></section><ol class="wf-timeline">${cards}</ol><p class="small muted section-gap">仅包含本事项实际保存的确认和直接原件，不是完整员工档案，也不包含全部合同、工资、资产或办公账号资料。请只交给有权接收的人。</p><div class="form-footer">${btn('下载当时确认材料','people-history-archive',id,true)}${btn('返回办理记录','back')}</div>`);
  }
  async function lifecycleHistoryResponse(id,archive=false,original=null,owner=null){
    let response;
    try{response=await fetch('/api/workflows/people/cases/'+encodeURIComponent(id)+'/lifecycle-history'+(original?'/originals/'+encodeURIComponent(original):archive?'/archive':''),{cache:'no-store'});}
    catch(error){if(owner&&!detailIsCurrent(owner))return null;throw new Error('当时核对资料未读取，请检查连接后重新打开本事项。');}
    if(owner&&!detailIsCurrent(owner))return null;
    if(response.status===401){showLogin();throw new Error('请重新登录后查看当时核对资料。');}
    if(response.status===409)throw new Error('当时核对资料不完整或已无法核对。请保留旧记录，不能用今天的员工或合同资料补填。');
    if(response.status===404)throw new Error('未找到本事项留存的资料或原件，请从对应人力流程重新打开。');
    if(!response.ok)throw new Error('当时核对资料暂不能读取，请稍后重新打开本事项。');
    return response;
  }
  async function showLifecycleHistory(id,owner=startDetail()){
    pendingDetail(owner,'正在读取当时核对资料');
    const response=await lifecycleHistoryResponse(id,false,null,owner);if(!response)return;
    let history;
    try{history=await response.json();}
    catch(error){if(!detailIsCurrent(owner))return;throw new Error('当时核对资料未读取完整，请重新打开本事项。');}
    if(!detailIsCurrent(owner)||s.domain!=='people'||s.case?.id!==id||state.page!=='workflows')return;
    if(!Array.isArray(history.observations)||!Array.isArray(history.confirmations)||!Array.isArray(history.missing_retention)||history.historical_only!==true)
      throw new Error('当时核对资料未读取完整，请保留旧记录后重新打开本事项。');
    const locations=new Map(history.confirmations.map(item=>[item.id,item.location]));
    const cards=history.observations.map(row=>{
      const d=row.data,p=d.receipt,n=p.snapshot,event=n.kind==='assignment'?n.event?.latest:n.event;
      const facts=n.kind==='labor'?`<p>前份合同截止：${esc(n.labor[0].data.end_on)}</p>${n.labor[1]?`<p>新合同约定期间：${esc(n.labor[1].data.start_on)} 至 ${esc(n.labor[1].data.end_on)}</p>`:'<p>当时尚未登记后续合同。</p>'}<p class="small">这是当时续签登记，不表示今天已到新合同生效日或已经过法律审核。</p>`:event?`<p>当时决定日期：${esc(event.effective_on)} · ${esc({applied:'当时已生效',scheduled:'当时待生效',cancelled:'当时已取消',blocked:'当时待处理'}[event.status]||'当时待核对')}</p><p>批准依据：${esc(event.approval_reference||'当时未登记')}</p>`:'<p>当时尚未登记实际决定。</p>';
      return `<li><h3>${esc(lifecycleHistoryTitle(history,row))}</h3><p>${esc(n.employee.name)} · ${esc(n.employee.code)} · ${esc(p.actor)} · <time>${esc(new Date(p.at).toLocaleString('zh-CN',{hour12:false}))}</time></p>${locations.get(row.id)==='previous'?'<p class="small muted">此前核对；之后已退回重核或改选对象，旧资料仍按当时对象保留。</p>':''}<p class="wf-evidence">${esc(d.note)}</p><details><summary>查看当时办理资料与直接原件</summary>${facts}<ul>${d.originals.map((ref,index)=>{const view=lifecycleOriginalView(n,ref,index);return `<li><button type="button" data-wf="lifecycle-history-original" data-case="${esc(id)}" data-value="${esc(ref.id)}" data-filename="${esc(view.filename)}">下载 ${esc(view.label)}</button></li>`;}).join('')}</ul></details></li>`;
    }).join('');
    const missing=history.missing_retention.length?`<p class="note-block">${history.missing_retention.length} 次旧版本核对没有留存当时原件，只保留原核对引用；不能用今天的资料补造旧原件。</p>`:'';
    openDetail(owner,'当时核对资料',`<section class="wf-case-intro"><p class="eyebrow">已留存 ${history.observations.length} 次本人核对 · 流程${esc(caseStates[history.case_status]||'待核对')}</p><p>这里只查看当时留存，不是员工或合同现在的档案。</p><p class="small">重新核对、改选对象及取消流程不改写旧资料；查看和下载不执行批准、岗位调整、签署或付款。</p></section>${missing}<ol class="wf-timeline">${cards}</ol><p class="small muted section-gap">仅包含本事项核对时直接引用的资料与原件，不是完整私密档案或备份恢复包，不证明真实批准、签署或专业判断。请只交给有权接收的人。</p><div class="form-footer">${btn('下载当时核对材料','lifecycle-history-archive',id,true)}${btn('返回办理记录','back')}</div>`);
  }
  async function assetHistoryResponse(id, archive=false, original=null, owner=null) {
    let response;
    try{response=await fetch('/api/workflows/admin/cases/'+encodeURIComponent(id)+'/confirmed-asset-history'+(original?'/originals/'+encodeURIComponent(original):archive?'/archive':''),{cache:'no-store'});}
    catch(e){throw new Error('连接未完成，请稍后重新打开本次资产事项再试。');}
    if(owner&&!detailIsCurrent(owner))return null;
    if(response.status===401){showLogin();throw new Error('请重新登录后查看当时办理资料。');}
    if(response.status===409)throw new Error('资产当时办理资料未保存完整或已无法核对。请保留旧记录，不能用当前台账补造历史。');
    if(response.status===404)throw new Error('未找到这次资产办理资料，请返回流程列表重新打开事项。');
    if(!response.ok)throw new Error('当时办理资料暂时无法读取，请稍后重新打开事项再试。');
    return response;
  }
  async function showAssetHistory(id,owner=startDetail()) {
    pendingDetail(owner,'正在读取资产当时办理资料');
    const response=await assetHistoryResponse(id,false,null,owner);if(!response)return;
    let history;
    try{history=await response.json();}
    catch(e){throw new Error('当时办理资料未读取完整，请重新打开本次事项再试。');}
    if(!detailIsCurrent(owner)||s.domain!=='admin'||s.case?.id!==id||state.page!=='workflows')return;
    if(!Array.isArray(history.asset_snapshots)||!history.asset_snapshots.length||!Array.isArray(history.confirmations)||history.historical_only!==true)
      throw new Error('这次事项没有可查看的当时办理资料，请保留旧记录并核对原件。');
    const openDialog=(title,html)=>openDetail(owner,title,html);
    const locations=new Map(history.confirmations.map(item=>[item.id,item.location]));
    const assetStates={requested:'待批准',approved:'待登记收到',available:'可领用',loaned:'已领用',rejected:'已驳回',disposed:'已处置',archived:'已归档'};
    const assetData=data=>`<dl class="summary">${[['物品名称',data.title],['资产编号',data.code],['办理状态',assetStates[data.status]||'待核对'],['登记位置',data.location],['物品状况',({working:'可正常使用',repair:'维修中',broken:'损坏'}[data.condition||'working'])||'待核对'],['领用人编号',data.employee_id||'未登记领用人']].map(([label,value])=>`<dt>${esc(label)}</dt><dd>${esc(value||'未登记')}</dd>`).join('')}</dl>`;
    const cards=[...history.asset_snapshots].sort((a,b)=>a.data.at.localeCompare(b.data.at)||a.id.localeCompare(b.id)).map(row=>{
      const d=row.data,originals=[...d.asset_originals,...d.workflow_originals];
      return `<li><h3>${esc(businessNames[d.action]||'资产办理确认')}</h3><p>${esc(d.before.data.title)} · ${esc(d.actor)} · <time>${esc(new Date(d.at).toLocaleString('zh-CN',{hour12:false}))}</time></p>${locations.get(row.id)==='previous'?'<p class="small muted">此前办理，之后已重新核对或重新关联；原实际动作不会撤销。</p>':''}<p class="wf-evidence">${esc(d.note)}</p><details><summary>查看办理前后资料与当时原件</summary><div class="field-grid"><section><h4>办理前</h4>${assetData(d.before.data)}</section><section><h4>办理后</h4>${assetData(d.after.data)}</section></div>${d.eligible_employee?`<p class="small">当时领用资格：${esc(d.eligible_employee.name)} · ${esc(d.eligible_employee.code)} · 在职。不是该员工的当前档案。</p>`:''}${d.material_definitions.length?`<h4>当时步骤材料</h4>${d.material_definitions.map(field=>`<p class="small"><strong>${esc(field.label)}：</strong>${esc(field.kind==='file'?d.workflow_originals.find(item=>item.id===d.workflow_materials[field.key])?.filename||'未留存原件':d.workflow_materials[field.key]||'未填写')}</p>`).join('')}`:''}<h4>本次直接引用的原件</h4>${originals.length?`<ul>${originals.map(item=>`<li><button type="button" data-wf="asset-history-original" data-case="${esc(id)}" data-value="${esc(item.id)}" data-filename="${esc(item.filename)}">下载 ${esc(item.filename)}</button></li>`).join('')}</ul>`:'<p class="small muted">这次办理未直接引用资产或流程原件。</p>'}</details></li>`;
    }).join('');
    openDialog('资产当时办理资料',`<section class="wf-case-intro"><p class="eyebrow">已保存 ${history.asset_snapshots.length} 次办理确认 · 流程${esc(caseStates[history.case_status]||'待核对')}</p><p>这里保留当时办理的资料，不是当前资产台账。</p><p class="small">后续归还、再次领用或员工变更，不会改写旧记录；查看和下载不代替当前库存核对、批准及实物交接。</p></section><ol class="wf-timeline">${cards}</ol><p class="small muted section-gap">仅包含本事项留存的办理事实和直接原件，不是完整资产生命周期或员工档案；未直接引用的采购、付款、盘点、维修及报废依据不在本包内。请只交给有权接收的人。</p><div class="form-footer">${btn('下载当时办理材料','asset-history-archive',id,true)}${btn('返回办理记录','back')}</div>`);
  }
  function enhanceCase() {
    const r=s.case,d=r.data;
    document.querySelector('.wf-case-intro > p:last-child').textContent=d.definition.steps.some(step=>(step.action||'record')!=='record')
      ?`已处理 ${r.progress.handled} / ${r.progress.total} 步。确认“更新台账”步骤会保存实际业务结果。`
      :`已处理 ${r.progress.handled} / ${r.progress.total} 步。流程记录不代替实际办理和原件归档。`;
    if(r.business_check){
      document.querySelector('.wf-case-intro > p:last-child').textContent=`已记录 ${r.progress.handled} / ${r.progress.total} 步。${r.business_check.stale_steps.length?`${r.business_check.stale_steps.length} 步受业务结果变化影响，需重新核对。`:''}${peoplePayroll(d.definition)?'本人确认会保存所选工资批次的对应准备、核对或归档结果；不执行发薪。':'流程确认不会代替实际业务办理。'}`;
      if(needsReview(r))document.querySelector('.wf-case-intro .status').textContent='业务结果待重核';
    }
    const sidebar=document.querySelector('.wf-materials');
    if(s.domain==='people'&&peoplePayroll(d.definition)&&d.binding?.kind==='people_payroll'){
      sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block"><h3>本批工资资料</h3><p>先在工资资料页填写金额、补齐本批原件和独立结算表。本人确认流程步骤会保存对应的准备、核对或归档结果，不执行发薪或申报。</p>${btn('打开工资资料与原件','people-payroll-source')}<p class="small">已保存的工资步骤不能用退回流程撤销；需要更正时，请在原工资批次重新打开，保留旧轮次并另建纠正流程。</p></section>`);
    }
    if(s.domain==='people'&&peopleLifecycle(d.definition)&&d.binding?.kind==='people_lifecycle'){
      sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block"><h3>人力办理与原件</h3><p>${esc(lifecycleReadOnlyCopy(d.definition))}</p>${btn('打开人力办理台账','people-lifecycle-source')}<p class="small">当前归档材料覆盖当前选择；历次核对及直接原件可从“当时核对资料”单独下载，不包含完整员工私密档案。</p></section>`);
    }
    if(s.domain==='admin'&&adminInventory(d.definition)&&d.binding?.kind==='asset_inventory'){
      sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block"><h3>本次资产盘点</h3><p>先在盘点台账逐件核对实物、处理差异并结束批次，再返回完成这四步。流程不修改原资产，也不代替本人批准。</p>${btn('打开本次盘点与原件','inventory-source')}</section>`);
    }
    if(s.domain==='admin'&&adminRepair(d.definition)&&d.binding){
      sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block"><h3>本轮资产维修</h3><p>送修和维修结果会真实更新这件资产；取消流程不撤销已经登记的送修或结果。维修原件不会被模型结论代替。</p>${btn('打开原资产及维修依据','asset-repair-source')}</section>`);
    }
    if(s.domain!=='people'&&!r.business_check&&s.closeout?.archive_ready===true){
      const repair=s.domain==='admin'&&adminRepair(d.definition);
      document.querySelector('#dialog-body > .form-footer').insertAdjacentHTML('beforeend',btn(repair?'下载本轮维修材料包':'下载流程记录归档包','case-archive'));
      sidebar.insertAdjacentHTML('beforeend',repair?'<section class="note-block section-gap"><h3>本轮维修材料</h3><p>包含本流程、当前资产维修记录、本轮批准与独立结果原件。不包含其他资产、人事或财务全库，也不证明实际付款或维修质量。</p><p>仅交给有权接收的人；记录更新后，请重新核对并下载。</p></section>':'<section class="note-block section-gap"><h3>本流程记录归档</h3><p>保存本流程的材料、处理依据、异常与历史记录。它不包含各职能的完整业务档案，也不证明付款、签署或其他线下结果。</p><p>仅交给有权接收的人；记录更新后，请重新核对并下载。</p></section>');
    }
    if(s.domain==='people'){
      if(!peoplePayroll(d.definition)&&Object.values(d.steps).some(step=>[step,...step.history].some(item=>item.result?.business?.domain==='people')))
        sidebar.insertAdjacentHTML('afterbegin',peopleLifecycle(d.definition)?`<section class="note-block section-gap"><h3>当时核对资料</h3><p>查看各次核对留存的办理资料和直接原件，保留改选对象及重核前的旧资料。</p><p class="small">旧版本未留存的原件不会用今天的资料补填。</p>${btn('查看当时核对资料','lifecycle-history',r.id)}</section>`:`<section class="note-block section-gap"><h3>当时确认资料</h3><p>员工后续变更后，仍可查看这次办理留下的旧资料。</p><p class="small">与当前材料核对分开；旧记录缺少当时资料时不会自动补填。</p>${btn('查看当时确认资料','people-history',r.id)}</section>`);
      sidebar.insertAdjacentHTML('afterbegin',`<section class="section-gap"><h3>本事项制度依据</h3>${r.policy_check?`${r.policy_check.problems.map(message=>`<p class="note-block">${esc(message)}</p>`).join('')}${r.policy_check.sources.map(source=>`<details><summary>${esc(source.citation.title)} · 第 ${esc(source.citation.revision)} 版${source.problems.length?'（待重新核对）':source.applicable?'':'（关联步骤本次不适用）'}</summary>${PeoplePolicyUI.citation(source.citation)}</details>`).join('')}${r.policy_check.requirements.map(item=>`<p class="small">${esc(item.policy_material)} → ${esc(item.label)}：${item.status==='missing'?'待补充':item.status==='unreadable'?'原件待核对':'已填写或上传，内容仍需人工核对'}</p>`).join('')}`:'<p class="small muted">尚未关联制度；当前只按流程模板检查。不能据此声称符合公司全部制度。</p>'}${d.status==='active'?btn('核对制度与材料关联','policies'):''}</section>`);
      if(r.policy_check?.stale_steps.length)document.querySelector('.wf-case-intro .status').textContent='制度依据待重核';
      if(d.status==='completed'&&!s.closeout?.unresolved_incident_count){
        document.querySelector('#dialog-body > .form-footer').insertAdjacentHTML('beforeend',btn('下载人力流程材料包','case-archive'));
        sidebar.insertAdjacentHTML('beforeend',peoplePayroll(d.definition)?'<section class="note-block section-gap"><h3>工资流程材料包</h3><p>保存本流程具名办理结果，以及所选工资批次的完整原生材料包，包含本批历史轮次与直接原件。</p><p>不包含其他员工完整档案或无关工资批次，不证明专业审批或工资已发。仅交给有权接收的人，来源变化后请重新核对并下载。</p></section>':peopleLifecycle(d.definition)?'<section class="note-block section-gap"><h3>人力流程材料包</h3><p>保存本流程的核对与重办记录、当前选择的办理资料及直接原件。历次核对时的留存原件从“当时核对资料”单独下载。</p><p>不包含完整员工私密档案、全部合同、工资、资产或账号资料；文件完整性不等于真实审批、签署或专业审核。</p><p>请只交给有权接收的人。当前资料变化后须重核，旧下载不会撤回。</p></section>':'<section class="note-block section-gap"><h3>人力流程材料包</h3><p>保存本流程材料、步骤结果及历史替换、直接引用的员工原件和制度依据。生成前会重新检查材料、制度和员工版本。</p><p>不包含员工全部历史档案，也不代替合同、账号、资产或工资的完整归档；文件完整性不等于真实审批或专业审核。</p><p>请只交给有权接收的人。资料变化后旧下载不会撤回，应重新核对再下载。</p></section>');
      }
    }
    if(s.domain==='admin'&&Object.values(d.steps).some(step=>[step,...step.history].some(item=>item.result?.business?.asset_snapshot||['admin.loan','admin.return'].includes(item.result?.business?.action))))
      sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block section-gap"><h3>资产当时办理资料</h3><p>归还或再次领用后，仍可查看这次办理留下的旧资料。</p><p class="small">与当前资产核对分开；没有保存的旧资料不会自动补造。</p>${btn('查看当时办理资料','asset-history',r.id)}</section>`);
    if(d.binding)sidebar.insertAdjacentHTML('afterbegin',`<h3>办理对象</h3><p>${esc(d.binding.label)} · ${esc(d.binding.code)}${adminRenewal(d.definition)?' · 第 '+esc(d.binding.period_no)+' 轮':''}</p>${d.status==='active'?btn('重新核对关联台账','binding'):''}`);
    if(r.business_check){
      const b=r.business_check.subject;
      if(s.domain!=='people'&&r.business_check.closed_current&&!s.closeout?.unresolved_incident_count){
        const documentCase=s.domain==='legal'&&legalDocument(d.definition),reviewCase=s.domain==='legal'&&legalReview(d.definition);
        document.querySelector('#dialog-body > .form-footer').insertAdjacentHTML('beforeend',btn(reviewCase?'下载审查资料包':documentCase?'下载文稿交接资料':adminInventory(d.definition)?'下载本次盘点材料包':adminPurchase(d.definition)?'下载采购流程材料包':adminMeeting(d.definition)?'下载会议流程材料包':adminRenewal(d.definition)?'下载续期流程材料包':'下载完整归档包','case-archive'));
        sidebar.insertAdjacentHTML('beforeend',`<section class="note-block section-gap"><h3>${reviewCase?'合同审查资料':documentCase?'文稿交接资料':adminInventory(d.definition)?'本次盘点流程材料':'交接前下载归档包'}</h3><p>${reviewCase?'包含四步核对记录、当前合同、明确分开的历史关联合同和直接原件。只记录审查与本人定稿，不代替签署、履约或专业法律意见；这不是备份恢复包。':documentCase?'包含本流程的五步核对记录、当前文稿与已签文件，以及明确区分的历史关联文稿和直接原件。文稿完成不代表履约办结，不证明签名真实性或法律判断；这不是备份恢复包。':adminInventory(d.definition)?'包含本流程核对及重办记录、本次盘点批次的逐件实物记录、各次差异决定和直接原件。不包含所有历史关联批次的完整材料、全部资产生命周期、人事或财务全库；不代替当前库存核对、实物交接或本人批准。':adminPurchase(d.definition)?'包含本次核对与重办历史、当前及曾关联采购的直接原件、付款退款和合同约定依据。资产与耗材只附本采购的入库、退货或更正来源，不包含后续保管责任、全部库存或员工档案。银行原CSV可能含同文件其他流水；不证明原件真伪、批准权限或专业审核。':adminMeeting(d.definition)?'包含本流程的核对及重办历史、当前会议材料包和曾关联会议的直接原件。不是公司完整档案，也不证明参会人签收或专业批准。':adminRenewal(d.definition)?'包含所选周期、曾关联周期的直接凭据和本流程核对历史，保留旧结果用于比较。不会把下一轮资料混入本轮，也不包含全部员工账号或公司档案；不证明服务商签收、付款或专业批准。':s.domain==='legal'?'包含本流程、合同原文、履约原件和历史关联合同；不代替签署或法律判断。':s.domain==='admin'?'包含本流程与文件档案原件；需用印时还包含关联用印申请、授权和实际用印依据。不代替真实用印或档案实物交接。':'包含本流程、关联财务记录和原件。银行原文件可能含其他流水。'}请只交给有权接收的人。</p><p>重新办理后，旧下载文件仍会保留；再次交接前请回到这里核对并重新下载。</p></section>`);
      }
      if(s.domain==='legal'&&legalReview(d.definition)){
        const next=d.definition.steps.find(step=>r.business_check.stale_steps.includes(step.key)||d.steps[step.key].status==='pending');
        const problem=next&&r.business_check.stages[next.key]?.problems?.[0];
        sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block" aria-label="合同审查核对状态"><h3>合同审查与定稿</h3>${b?`<p>${esc(b.label)} · ${esc(b.code)}</p><p>本人定稿：${b.finalized?'已保存':'待定稿'}</p>`:'<p>合同暂不能核对，请保留历史并检查当前合同与原件。</p>'}<p class="small">先在原合同处理意见、修订和定稿，再返回核对。签署与履约另行办理。</p>${next?`<p><strong>下一步：</strong>${esc(problem||next.title)}</p>`:'<p>四步已记录，请按当前合同与核对依据交接。</p>'}${btn('打开原合同','legal-source')}</section>`);
      }
      else if(s.domain==='legal'&&legalDocument(d.definition)){
        const next=d.definition.steps.find(step=>r.business_check.stale_steps.includes(step.key)||d.steps[step.key].status==='pending');
        const problem=next&&r.business_check.stages[next.key]?.problems?.[0];
        sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block" aria-label="合同文稿核对状态"><h3>合同文稿办理</h3>${b?`<p>${esc(b.label)} · ${esc(b.code)}</p><p>本人定稿：${b.finalized?'已保存':'待定稿'}<br>线下签署：${b.signed?'已登记':'待登记'}<br>文件对应：${b.matched?'已核对':'待核对'}</p>`:'<p>文稿暂不能核对，请保留历史并检查原合同与原件。</p>'}<p class="small">文稿完成不代表履约办结。先在原合同处理文稿或签署资料，再返回刷新核对。</p>${next?`<p><strong>下一步：</strong>${esc(problem||next.title)}</p>`:'<p>五步已记录，请对照当前文稿与已签文件核对后交接。</p>'}${btn('打开原合同文稿','legal-source')}</section>`);
      }
      else if(s.domain==='legal')sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block"><h3>合同实际履约</h3>${b?`<p>${esc(statuses[b.status]||'待核对')} · 共 ${esc(b.total)} 项</p><p>待办理 ${esc(b.pending)} 项 · 已完成 ${esc(b.completed)} 项 · 已登记解除 ${esc(b.waived)} 项</p>`:'<p>关联合同暂不可用，请检查原记录或重新关联。</p>'}${btn('打开合同履约清单','legal-source')}</section>`);
      else if(s.domain==='admin'&&adminMeeting(d.definition))sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block"><h3>原会议与决议办理</h3>${b?`<p>${esc(b.label)} · ${esc(b.code)}</p><p>${esc({draft:'纪要待确认',confirmed:'决议跟进中',archived:'会议已归档'}[b.status]||'待核对')}${b.minutes_revision?' · 纪要第 '+esc(b.minutes_revision)+' 版':''}</p><p>共 ${esc(b.decisions)} 项决议，${esc(b.accepted)} 项已验收。</p>`:'<p>原会议暂不能核对，请保留历史并检查资料。</p>'}<p class="small">先在原会议办理，再返回刷新核对；旧轮进展和旧结果不能代替本轮。</p>${btn('打开原会议办理','admin-meeting-source')}</section>`);
      else if(s.domain==='admin'&&adminRenewal(d.definition))sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block"><h3>所选续期周期</h3>${b?`<p>${esc(b.label)} · 第 ${esc(b.period_no)} 轮</p><p>原期限：${esc(b.old_term.valid_from)} 至 ${esc(b.old_term.valid_until)}<br>原周期费用：${esc(b.old_term.fee)} 元</p><p>${esc({preparing:'准备材料中',ready:'待本人决定','awaiting-result':'待登记实际结果',closed:'该轮已办结'}[b.status]||'待核对')} · ${b.decision==='renew'?'本人决定续办':b.decision==='stop'?'本人决定停用':'尚未决定'}</p>`:'<p>所选周期暂不能核对，请保留历史并检查原台账。</p>'}<p class="small">先在原台账办理，再返回刷新核对。后续新一轮不会代替本流程所选周期。</p>${btn('打开原期限台账','admin-renewal-source')}</section>`);
      else if(s.domain==='admin'&&adminPurchase(d.definition)){
        const next=d.definition.steps.find(step=>r.business_check.stale_steps.includes(step.key)||d.steps[step.key].status==='pending');
        const problem=next&&r.business_check.stages[next.key]?.problems?.[0];
        sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block"><h3>实际采购办理</h3>${b?`<p>${esc(b.label)} · ${esc(b.code)}</p><p>${esc({requested:'需求已登记，待选用报价及本人批准',approved:'已批准，待登记实际订单',ordered:'已登记订单，待到货验收',receiving:'分批验收办理中',received:'到货验收已结束',archived:'采购台账已归档'}[b.status]||'待核对')}</p>`:'<p>原采购暂不能核对，请保留历史并检查台账与原件。</p>'}<p class="small">验收结束不等于财务结清。先在采购台账办理，再返回刷新核对；这里不会重复批准、下单、入库或付款。</p>${next?`<p><strong>下一步：</strong>${esc(problem||next.title)}</p>`:'<p>八阶段已记录，请按当前依据核对结案。</p>'}${btn('打开采购台账','admin-purchase-source')}${r.business_check.closed_current?'<p class="small section-gap">可在下方下载采购流程材料包。资料变化后须重新核对，旧下载不会自动撤回；材料包不能独立导入恢复。</p>':''}</section>`);
      }
      else if(s.domain==='admin'&&adminDocument(d.definition))sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block"><h3>实际文件与用印台账</h3>${b?`<p>文件：${esc(b.label)} · ${esc(b.code)} · ${esc({draft:'待归档',archived:'已归档',superseded:'旧版已封存'}[b.status]||'待核对')}</p>${b.seal?`<p>用印：${esc(b.seal.code)} · ${esc({requested:'待批准',approved:'待登记实际用印',completed:'待编号归档',archived:'已归档'}[b.seal.status]||'待核对')}</p>`:'<p>无需用印路径</p>'}`:'<p>关联资料暂不可用，请检查原台账。</p>'}${btn('打开文件档案','admin-document-source')}${b?.seal?btn('打开用印申请','admin-seal-source'):''}</section>`);
      else if(s.domain==='finance')sidebar.insertAdjacentHTML('afterbegin',`<section class="note-block"><h3>实际财务结果</h3>${b?(b.kind==='handover'?`<p>${esc(b.state_label)}<br>已交付 ${esc(b.rounds)} 次</p>`:`<p>已结金额：${esc(b.net)} 元<br>待结金额：${b.remaining===null?'尚未核准':esc(b.remaining)+' 元'}</p>`):'<p>关联记录暂不可用，请检查资料恢复情况或重新关联。</p>'}${btn(d.binding.kind==='handover'?'查看月度交接':d.binding.kind==='reimbursement'?'打开费用报销':'打开往来台账','finance-source')}</section>`);
      if(!d.definition.materials.length){
        const edit=sidebar.querySelector('[data-wf="materials"]');
        if(edit){const description=edit.previousElementSibling;if(description?.tagName==='P')description.textContent='原件随关联业务留存，请打开原业务查看与补充。';edit.remove();}
      }
    }
    document.querySelectorAll('.wf-material').forEach((node,i)=>{
      const field=d.definition.materials[i];if(field.kind!=='file')return;
      const file=r.attachments[field.key];
      node.innerHTML=`<strong>${esc(field.label)}</strong>${file?(file.error?`<p class="error">${esc(file.error)}</p>`:`<p>${esc(file.filename)} · ${(file.size/1024).toFixed(1)} KB</p><a href="${base()}/cases/${encodeURIComponent(r.id)}/attachments/${encodeURIComponent(file.id)}" download>下载核对原件</a>`):'<p>尚未上传</p>'}${d.status==='active'?btn(file?'替换原件':'上传原件','upload',field.key):''}`;
    });
    document.querySelectorAll('.wf-timeline > li').forEach((node,i)=>{
      const step=d.definition.steps[i],result=d.steps[step.key].result;
      if((step.action||'record')!=='record'){
        if(!r.business_check)node.querySelector('h3').insertAdjacentHTML('afterend',`<p class="small">更新台账：${esc(businessNames[step.action]||'核对办理')}</p>`);
        const button=node.querySelector('[data-wf="step"]');if(button)button.textContent=r.business_check?'核对实际结果':'核对并更新台账';
      }
      if(result?.business?.observational){
        const stale=r.business_check?.stale_steps.includes(step.key);
        node.querySelector('.status').textContent=stale?'结果已变化，待重核':'已核对实际结果';
        if(stale){node.classList.remove('wf-handled');node.insertAdjacentHTML('beforeend','<p class="note-block">当前业务结果与此前核对不同，请退回本步重新办理。原业务及历史记录不会撤销。</p>');}
      }else if(result?.business){
        node.querySelector('.status').textContent='台账已更新';
        node.querySelector('[data-wf="reopen-step"]')?.remove();
        node.insertAdjacentHTML('beforeend',`<p class="wf-evidence">已更新关联台账 · ${esc(result.business.status==='active'&&s.domain==='people'?'在职':statuses[result.business.status]||'已保存')}。纠正请另建事项，不会自动撤销既有结果。</p>`);
      }
    });
    sidebar.insertAdjacentHTML('beforeend','<section id="wf-feedback" class="section-gap"><h3>流程改版反馈</h3><p class="small muted">正在读取这条办理的反馈…</p></section>');
    document.querySelector('#dialog-body > .form-footer').insertAdjacentHTML('beforeend',btn('反馈流程模板','feedback-new'));
  }
  async function loadCaseFeedback(owner) {
    const caseId=s.case.id,domain=s.domain,target=$('#wf-feedback');if(!target)return;
    try {
      const rows=await workflowJSON(owner,'/api/workflows/'+domain+'/feedback?case_id='+encodeURIComponent(caseId));
      if(!detailIsCurrent(owner)||!target.isConnected||target!==$('#wf-feedback')||s.case?.id!==caseId||s.domain!==domain)return;
      const labels={open:'待处理',resolved:'已随新版处理',dismissed:'已说明不采纳'};
      target.innerHTML='<h3>流程改版反馈</h3>'+(rows.length?rows.map(row=>`<div class="wf-feedback-item"><p>${esc(row.data.note)}</p><p class="small muted">${labels[row.data.status]||'待核对'} · 第 ${row.data.template_revision} 版 · ${esc(workflowRecordDate(row.data.created_at))}</p>${row.data.status==='open'?btn('处理反馈','feedback-manage',row.id):btn('重新打开','feedback-reopen',row.id)}</div>`).join(''):'<p class="small muted">还没有反馈。发现步骤或材料不合适，可在下方提出改版建议。</p>');
    } catch(error) {if(detailIsCurrent(owner)&&target.isConnected&&target===$('#wf-feedback')&&s.case?.id===caseId&&s.domain===domain)target.innerHTML='<h3>流程改版反馈</h3><p class="small muted">暂时无法读取反馈，请稍后重新打开这条办理记录。</p>';}
  }
  function feedbackActionForm(action,owner=null) {
    const openDialog=(title,html)=>owner?openDetail(owner,title,html):showDialog(title,html);
    const item=s.feedback,d=item.data;
    const revisions=s.templates.filter(t=>t.data.definition.code===d.template_code&&t.data.revision>d.template_revision&&['active','retired'].includes(t.data.status));
    const options=action==='resolve'?`<label>已启用或曾启用的新版<select name="resolution_template_id" required><option value="">请选择已核对的新版</option>${revisions.map(t=>`<option value="${esc(t.id)}">${esc(t.data.definition.name)} · 第 ${t.data.revision} 版${t.data.status==='retired'?'（现已停用）':''}</option>`).join('')}</select></label>`:'';
    const labels={resolve:'标记已随新版处理',dismiss:'说明不采纳',reopen:'重新打开反馈'};
    openDialog(labels[action],`<form id="wf-feedback-action" data-action="${action}"><p>${esc(d.note)}</p>${options}${textArea('处理说明','note','','required minlength="2" maxlength="1000"')}${confirmCheck}<div class="form-footer"><button class="primary">${labels[action]}</button></div></form>`);
  }
  async function showCaseBase(id,owner=null) {
    const path='/api/workflows/'+(owner?.domain||s.domain)+'/cases/'+encodeURIComponent(id);
    const read=path=>owner?workflowJSON(owner,path):api(path);
    const r=await read(path);
    if(owner&&!detailIsCurrent(owner))return false;
    const d=r.data;
    let closeout;
    try{closeout=await read(path+'/closeout');}
    catch(e){closeout={available:false,mutated:false,requires_human_confirmation:true,blockers:['结案检查暂时无法读取，请刷新后重试。']};}
    if(owner&&!detailIsCurrent(owner))return false;
    let incidents,incidentsUnavailable=false;
    try{incidents=await read(path+'/incidents');}
    catch(e){incidents=[];incidentsUnavailable=true;}
    if(owner&&!detailIsCurrent(owner))return false;
    s.case=r;s.incidents=incidents;s.closeout=closeout;
    const openDialog=(title,html)=>owner?openDetail(owner,title,html):showDialog(title,html);
    const blockers=Array.isArray(closeout.blockers)?closeout.blockers:[];
    const closeoutPanel=closeout.available===false
      ?'<section class="note-block section-gap" aria-label="结案与归档检查"><h3>结案与归档检查</h3><p>暂时无法读取检查结果，请刷新后再决定是否结案或导出。</p></section>'
      :`<section class="note-block section-gap" aria-label="结案与归档检查"><h3>结案与归档检查 <span class="status">只读</span></h3><p>${closeout.archive_ready?'结案记录当前可核对，可以下载归档包。':'尚未满足归档条件，请先处理以下事项。'}</p>${closeout.unresolved_incident_count?`<p>未解决异常：${esc(closeout.unresolved_incident_count)} 条。请在“异常与恢复”中核对并记录处理结果。</p>`:''}${blockers.length?`<ul class="wf-blockers">${blockers.map(item=>`<li>${esc(item)}</li>`).join('')}</ul>`:'<p>步骤、必填材料、结果依据和关联记录均可核对。</p>'}<p class="small muted">${closeout.archive_supported?(closeout.archive_ready?'可下载本流程对应的归档包。':'结案后仍需再次核对业务结果，才可下载归档包。'):'当前模板没有专用材料包，可导出流程记录。'}${closeout.open_feedback_count?` 另有 ${esc(closeout.open_feedback_count)} 条流程改版反馈待处理。`:''} 本检查不会替你结案或执行线下业务。</p></section>`;
    openDialog(d.title,`<div class="wf-case-intro"><p><span class="status">${caseStates[d.status]}</span> ${esc(d.definition.name)} · 第 ${d.template_revision} 版</p><p class="wf-next">${esc(nextMessage(r,closeout))}</p><p class="small muted">已处理 ${r.progress.handled} / ${r.progress.total} 步。记录完成表示你已核对线下结果，不代表系统代为办理。</p></div>${closeoutPanel}${incidentsUnavailable?'<section class="note-block section-gap" aria-label="异常与恢复"><h3>异常记录未读取</h3><p>请检查连接后重新打开这条办理记录。</p></section>':incidentPanel(s.incidents)}<div class="wf-case-grid"><section><h3>办理步骤</h3><ol class="wf-timeline">${d.definition.steps.map(step=>{
      const done=d.steps[step.key], blocked=r.step_checks[step.key],active=d.status==='active',pending=done.status==='pending';
      const applicable=r.applicability?.[step.key]||'active',inactive=applicable==='inactive',undecided=applicable==='undecided';
      const condition=step.when?`<p class="small muted">${esc(conditionText(step.when,d.definition.materials))}。</p>`:'';
      const needsValue=conditionTerms(step.when).some(term=>d.definition.materials.find(m=>m.key===term.material)?.kind!=='choice');
      const label=inactive?'本次不适用':undecided?(needsValue?'待补条件材料':'待选择办理情况'):stepStates[done.status];
      const controls=active&&applicable==='active'?`<div class="detail-actions">${pending?(r.ready_steps.includes(step.key)?btn('记录本步完成','step',step.key,true):'')+(step.optional&&!blocked.some(message=>message.startsWith('请先'))?btn('说明不适用','skip',step.key):'')+btn('调整期限','deadline',step.key):btn('退回重新办理','reopen-step',step.key)}</div>`:'';
      return `<li class="${pending&&!inactive?'':'wf-handled'}"><div class="wf-step-heading"><h3>${esc(step.title)}</h3><span class="status">${esc(label)}</span></div><p>${esc(step.instructions)}</p>${condition}${inactive?'<p class="small muted">按本次条件，无需办理这一步。</p>':`<p class="small muted">办理期限：<time>${esc(done.due)}</time>${step.optional?' · 选办':''}</p>`}${pending&&!inactive&&blocked.length?`<ul class="wf-blockers">${blocked.map(b=>`<li>${esc(b)}</li>`).join('')}</ul>`:''}${done.result?`<p class="small">办理说明：${esc(done.result.note)}</p><p class="small muted">${esc(done.result.actor)} · ${esc(workflowRecordDate(done.result.at))}</p>${done.evidence.map(e=>`<p class="wf-evidence">${esc(e.description)}</p>`).join('')}`:''}${controls}${done.history.length?`<details><summary>查看此前办理记录（${done.history.length}）</summary>${done.history.map(h=>`<p class="small">${esc(h.reason)} · ${esc(workflowRecordDate(h.at))}</p><p class="small muted">此前说明：${esc(h.result?.note||'无')}</p>`).join('')}</details>`:''}</li>`;
    }).join('')}</ol></section><aside class="wf-materials"><h3>办理材料</h3>${d.definition.materials.map(m=>`<div class="wf-material"><strong>${esc(m.label)}</strong><p>${esc(d.materials[m.key]||'尚未填写')}</p></div>`).join('')||'<p>此流程未预设材料。</p>'}${d.status==='active'?btn('补充或修改材料','materials'):''}<p class="small muted section-gap">材料发生变化，相关步骤和后续确认会退回待办理，并保留此前记录。</p><h3 class="section-gap">办理记录</h3><ul class="wf-history">${d.history.slice(-15).reverse().map(h=>`<li>${esc(actionNames[h.action]||({'materials.updated':'材料已更新','deadline.changed':'期限已调整'}[h.action])||'办理记录')}<small>${esc(h.note||h.reason||'')} · ${esc(workflowRecordDate(h.at))}</small></li>`).join('')||'<li>尚未记录办理动作</li>'}</ul></aside></div><div class="form-footer">${d.status==='active'?btn('检查并结案','case-action','close',true)+btn('暂停办理','case-action','pause')+btn('取消办理','case-action','cancel'):d.status==='paused'?btn('恢复办理','case-action','resume',true)+btn('取消办理','case-action','cancel'):btn('重新打开办理','case-action','reopen')}${btn('导出本次记录','case-export')}</div>`);
  }
  function caseActionBase(action,step=null) {
    const d=s.case.data, title=step?d.definition.steps.find(t=>t.key===step).title:d.title;
    openDialog(actionNames[action],`<form id="wf-action" data-action="${action}" data-step="${esc(step||'')}"><p>${esc(title)}</p>${action==='reopen_step'?'<p class="note-block">本步和依赖它的后续步骤将退回待办理，此前结果保留在历史中。</p>':''}${action==='close'?'<p class="note-block">结案前会检查材料和每一步结果。原件及实际业务台账仍需另行核对。</p>':''}${textArea('本次说明或原因','note','','required minlength="2" maxlength="1000"')}${action==='complete_step'?textArea('办理结果依据（人工核对记录）','evidence','','required minlength="2" maxlength="2000" placeholder="记录实际核对的凭据编号、时间和结果；不要填写密码或把未办理事项写成已完成。"'):''}${confirmCheck}<div class="form-footer"><button class="primary">${actionNames[action]}</button>${btn('返回办理记录','back')}</div></form>`);
  }
  const incidentActionLabels={retry:'登记重试请求',takeover:'转人工接管',resolve:'标记已解决',reopen:'重新打开异常'};
  function incidentActions(data){
    const options=data.status==='resolved'?['reopen']:data.status==='human_takeover'?['retry','resolve']:['retry','takeover','resolve'];
    return options.filter(action=>action!=='retry'||data.attempts.length<data.attempt_limit);
  }
  function incidentPanel(incidents) {
    const canHandle=['active','paused'].includes(s.case.data.status);
    const rows=incidents.map(row=>{
      const d=row.data;
      const step=d.step?s.case.data.definition.steps.find(item=>item.key===d.step)?.title||d.step:'未指定步骤';
      const buttons=canHandle?incidentActions(d).map(action=>btn(incidentActionLabels[action],'incident-action',row.id,false,action)).join(''):'';
      const prior=d.case_version!==s.case.version&&d.status!=='resolved'?'<p class="small">这条异常登记后，办理记录已有更新。请核对当前材料后继续处理原异常，无需重复登记。</p>':'';
      const result=d.status==='resolved'&&d.resolution?`<p class="small">处理结果：${esc(d.resolution.note||'')}</p>${(d.resolution.evidence||[]).map(item=>`<p class="wf-evidence">${esc(item.description)}</p>`).join('')}`:'';
      return `<article class="record"><div class="record-main"><p class="record-title"><span class="status">${esc(incidentStates[d.status]||'待核对')}</span> ${esc(incidentKinds[d.kind]||d.kind)} · ${esc(step)}</p><p>${esc(d.note)}</p><p class="small muted">${esc(workflowRecordDate(d.created_at))} · ${esc(d.created_by)} · 重试 ${d.attempts.length}/${d.attempt_limit}${d.assignee?' · 接管人 '+esc(d.assignee):''}</p>${prior}${result}</div><div class="actions">${buttons}</div></article>`;
    }).join('');
    return `<section class="note-block section-gap" aria-label="异常与恢复"><div class="panel-heading"><h3>异常与恢复</h3>${canHandle?btn('登记异常','incident-new','',true):''}</div><p class="small muted">异常只记录失败、阻塞和人工接管；重试是人工确认后的请求，不会自动付款、签约或操作外部台账。每条异常最多 3 次重试，解决必须留下结果依据。未解决异常会阻止结案。</p>${!canHandle?'<p>办理已结案或取消。需要继续处理原异常时，请先重新打开办理记录。</p>':''}${rows||'<p class="small muted">当前流程尚未登记异常。</p>'}</section>`;
  }
  function incidentActionForm(row,requestedAction=null) {
    if(!['active','paused'].includes(s.case.data.status)){notice('请先重新打开办理记录，再核对并处理原异常。',true);return;}
    const d=row.data;
    const options=incidentActions(d);
    if(requestedAction&&!options.includes(requestedAction)){notice('处理动作已不适用，请重新打开原异常核对。',true);return;}
    openDialog('处理异常',`<form id="wf-incident-action" data-incident="${esc(row.id)}" data-case-version="${esc(s.case.version)}"><p class="note-block">${esc(d.note)} · 当前状态：${esc(incidentStates[d.status]||d.status)}</p><p>请对照当前办理材料和处理结果核对原异常。保存只记录本次处理依据，原始异常与重试次数继续保留。</p><label>处理动作<select name="action" required><option value="">请选择处理动作</option>${options.map(action=>`<option value="${action}"${action===requestedAction?' selected':''}>${incidentActionLabels[action]}</option>`).join('')}</select></label>${textArea('处理说明','note','','required minlength="2" maxlength="2000"')}${textArea('结果依据（解决时必填）','evidence','','maxlength="2000" placeholder="仅记录人工核对依据；不要填写密码。"')}<label class="check"><input type="checkbox" name="confirmed" required>本人已对照当前办理记录和材料，核对本次处理结果。</label><div class="form-footer"><button class="primary">确认处理</button>${btn('返回办理记录','back')}</div></form>`);
  }
  function incidentCreateForm() {
    if(!['active','paused'].includes(s.case.data.status)){notice('请先重新打开办理记录，再登记异常。',true);return;}
    const d=s.case.data;
    openDialog('登记流程异常',`<form id="wf-incident-create"><p class="note-block">登记失败或阻塞后，系统只保留审计记录。不会自动重试或执行外部业务动作。</p><label>异常类型<select name="kind"><option value="failure">执行失败</option><option value="blocked">流程阻塞</option><option value="manual_takeover">需要人工接管</option></select></label><label>关联步骤（可选）<select name="step"><option value="">不指定步骤</option>${d.definition.steps.map(step=>`<option value="${esc(step.key)}">${esc(step.title)}</option>`).join('')}</select></label>${textArea('异常说明','note','','required minlength="2" maxlength="2000"')}${confirmCheck}<div class="form-footer"><button class="primary">保存异常</button>${btn('返回办理记录','back')}</div></form>`);
  }
  function writeError(message){const error=new Error(message);error.workflowPublic=true;return error;}
  async function workflowWrite(owner,path,options){
    let response,row;
    try{response=await fetch(path,options);row=await response.json();}
    catch(error){throw writeError('保存结果尚未确认，请检查连接并核对原事项；不要另建重复记录。重新提交未修改的内容会沿用本次提交编号。');}
    if(!response.ok){
      if(response.status===401){if(detailIsCurrent(owner))showLogin();throw writeError('登录已失效，请重新登录后核对原事项的保存结果。');}
      if(response.status===409)throw writeError('原事项或版本已变化，请重新打开原记录核对保存结果，再决定是否提交。');
      if(response.status===400||response.status===422)throw writeError('本次提交未通过核对，请检查材料、确认项和原业务结果后再试。');
      throw writeError('保存结果尚未确认，请检查连接并核对原事项，再决定是否重试；不要另建重复记录。');
    }
    return row;
  }
  const workflowPost=(owner,path,data)=>workflowWrite(owner,path,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':owner.csrf},body:JSON.stringify(data)});
  async function savedCase(row,message,owner=null) {
    // Acknowledged writes only read their own continuation; failed reads never resubmit.
    if(!owner){s.filter='all';await render();await showCase(row.id);notice(message);return;}
    if(!detailIsCurrent(owner))return;
    $('#dialog-body').innerHTML='<p role="status">记录已保存，正在读取最新办理结果。</p>';
    s.filter='all';
    const ready=await render(owner);if(!detailIsCurrent(owner))return;
    if(!ready){if($('#detail')?.open)$('#detail').close();notice('记录已保存，列表暂未读取；请刷新后核对，不要重复提交。',true);return;}
    await showCase(row.id,owner);if(!detailIsCurrent(owner))return;
    notice(s.case?.id===row.id?message:'记录已保存，详情暂未读取；请重新读取原事项核对，不要重复提交。',s.case?.id!==row.id);
  }
  async function savedTemplate(row,message,owner){
    if(!detailIsCurrent(owner))return;
    $('#dialog-body').innerHTML='<p role="status">模板已保存，正在读取最新模板。</p>';
    const ready=await render(owner);if(!detailIsCurrent(owner))return;
    if(!ready){if($('#detail')?.open)$('#detail').close();notice('模板已保存，列表暂未读取；请刷新后核对，不要重复提交。',true);return;}
    await showTemplate(row.id,owner);if(!detailIsCurrent(owner))return;
    notice(s.template?.id===row.id?message:'模板已保存，详情暂未读取；请重新读取原模板核对，不要重复提交。',s.template?.id!==row.id);
  }
  document.addEventListener('input',event=>{
    if(!event.target.matches('#wf-template-edit input[name^="ml-"]'))return;
    const index=Number(event.target.name.slice(3)),material=s.editor?.spec.materials[index];
    if(!material)return;
    const label=event.target.value.trim()||'未命名材料';
    document.querySelectorAll('#wf-template-edit select[name^="swm-"] option, #wf-template-edit select[name^="sap-"] option')
      .forEach(option=>{if(option.value===material.key)option.textContent=label;});
    document.querySelectorAll('#wf-template-edit input[name^="sm-"]')
      .forEach(input=>{if(input.value===material.key)input.parentElement.lastChild.textContent=label;});
  });
  document.addEventListener('change',async event=>{
    if(event.target.matches('[name^="mk-"]')){
      const fieldset=event.target.closest('fieldset');
      fieldset.querySelector('[name^="mo-"]').closest('label').hidden=event.target.value!=='choice';
      if(event.target.value==='choice')fieldset.querySelector('[name^="mr-"]').checked=true;
      document.querySelectorAll('[data-condition-row]').forEach(syncConditionTerm);
    }
    if(event.target.matches('select[name^="swm-"]'))syncConditionTerm(event.target.closest('[data-condition-row]'));
    if(event.target.matches('[name^="swo-"]'))syncConditionControls(event.target.closest('fieldset'),Number(event.target.name.slice(4)));
    if(event.target.id==='wf-domain'){s.domain=event.target.value;s.case=null;s.template=null;render();}
    if(event.target.id==='wf-filter'){s.filter=event.target.value;paint();}
    if(event.target.id==='wf-case-template'){try{await newCase(event.target.value);}catch(e){notice(e.message,true);}}
  });
  document.addEventListener('click',async event=>{
    const button=event.target.closest('button[data-wf]');if(!button)return;
    const action=button.dataset.wf,value=button.dataset.value;button.disabled=true;
    const readActions=['binding','feedback-manage','feedback-reopen','people-history','lifecycle-history','asset-history','case-export','case-archive','people-history-original','people-history-archive','lifecycle-history-original','lifecycle-history-archive','asset-history-original','asset-history-archive'];
    let readOwner=null;
    try {
      if(readActions.includes(action)){
        if(state.page!=='workflows'||$('#workspace')?.hidden||button.isConnected===false)return;
        readOwner=startDetail();
      }
      if(action==='reload')await render();
      if(action==='recurring' && state.page==='workflows' && !$('#workspace')?.hidden)await openRecurring(s.domain);
      if(action==='tab'){
        if(!['cases','templates','review'].includes(value) || state.page!=='workflows' || $('#workspace')?.hidden)return;
        s.tab=value;clearReviewReadError();
        if(value==='review'){
          const generation=++s.generation,domain=s.domain,csrf=state.csrf;
          s.metrics=null;paint();
          try{
            const metrics=await api('/api/workflows/'+domain+'/metrics');
            if(viewIsCurrent(generation,domain,csrf) && s.tab==='review'){s.metrics=metrics;paint();}
          }catch(e){if(viewIsCurrent(generation,domain,csrf) && s.tab==='review'){s.reviewReadError=true;notice('复盘数据未读取，请检查连接后重新读取。',true);}}
        }else await render();
      }
      if(action==='catalog'){
        const item=s.catalog.find(c=>c.domain===s.domain && c.definition.code===value);
        button.dataset.key ||= crypto.randomUUID();
        const row=await api(base()+'/templates',{key:button.dataset.key,definition:item.definition});await render();await showTemplate(row.id);notice('草稿已建立，请核对或修改后再启用。');
      }
      if(action==='template')await showTemplate(value);
      if(action==='case')await showCase(value);
      if(action==='handover-retry')await openHandover(value,state.page==='workflows'&&s.case?.data.binding?.kind==='handover');
      if(action==='incident-new')incidentCreateForm();
      if(action==='incident-action'){
        const row=s.incidents.find(item=>item.id===value);
        if(!row)throw new Error('异常记录已变化，请重新打开流程。');
        incidentActionForm(row,button.dataset.operation);
      }
      if(action==='feedback-new')openDialog('反馈流程模板',`<form id="wf-feedback-create"><p class="note-block">反馈会保留在当前流程版本，不会自动修改已在办的事项。请写明实际遇到的问题，不要填写密码。</p><label>建议类型<select name="category"><option value="missing_step">缺少步骤</option><option value="material">材料要求</option><option value="wording">说明不清楚</option><option value="deadline">办理期限</option><option value="other">其他</option></select></label>${textArea('实际问题与建议','note','','required minlength="5" maxlength="1000"')}${testCheck}${confirmCheck}<div class="form-footer"><button class="primary">保存改版反馈</button>${btn('返回办理记录','back')}</div></form>`);
      if(action==='feedback-manage'){
        const origin=button.closest('#wf-feedback')?s.case?.id||null:null;
        pendingDetail(readOwner,'正在读取流程反馈');
        const feedback=await workflowJSON(readOwner,'/api/workflows/'+readOwner.domain+'/feedback/'+encodeURIComponent(value));
        if(!detailIsCurrent(readOwner))return;
        s.feedbackOrigin=origin;s.feedback=feedback;
        const d=s.feedback.data;
        const revisions=s.templates.filter(t=>t.data.definition.code===d.template_code&&t.data.revision>d.template_revision&&['active','retired'].includes(t.data.status));
        const openDialog=(title,html)=>openDetail(readOwner,title,html);
        openDialog('处理流程反馈',`<p>${esc(d.note)}</p><p class="note-block">这条建议来自“${esc(d.template_name)}”第 ${d.template_revision} 版。${revisions.length?'选择已启用或曾启用的新版后，可登记改版处理。':'如需采纳，请先建立并启用新版，再返回处理。'}原办理仍按提交时版本继续。</p><div class="form-footer">${revisions.length?btn('已随新版处理','feedback-resolve'):''}${btn('不采纳并说明','feedback-dismiss')}</div>`);
      }
      if(action==='feedback-resolve')feedbackActionForm('resolve');
      if(action==='feedback-dismiss')feedbackActionForm('dismiss');
      if(action==='feedback-reopen'){
        const origin=button.closest('#wf-feedback')?s.case?.id||null:null;
        pendingDetail(readOwner,'正在读取流程反馈');
        const feedback=await workflowJSON(readOwner,'/api/workflows/'+readOwner.domain+'/feedback/'+encodeURIComponent(value));
        if(!detailIsCurrent(readOwner))return;
        s.feedbackOrigin=origin;s.feedback=feedback;feedbackActionForm('reopen',readOwner);
      }
      if(action==='new-case')await newCase();
      if(action==='back')await showCase(s.case.id);
      if(action==='legal-source'){const binding=s.case.data.binding;$('#detail').close();await LegalUI.openFromReminder(binding.id,{domain:'legal',id:s.case.id});}
      if(action==='admin-document-source'){const id=s.case.data.binding.id;await refresh();await DocumentUI.open(id);}
      if(action==='admin-seal-source'){const id=s.case.business_check.subject.seal.id;await refresh();await SealUI.open(id);}
      if(action==='admin-meeting-source'){await refresh();await MeetingUI.open(s.case.data.binding.id,{domain:'admin',id:s.case.id});}
      if(action==='meeting-templates'){s.tab='templates';$('#detail').close();paint();notice('请选择会议全过程核对参考模板，核对并启用后再新建办理。');}
      if(action==='admin-renewal-source'){const binding=s.case.data.binding;await refresh();await RenewalUI.open(binding.id,{domain:'admin',id:s.case.id,cycle_id:binding.cycle_id});}
      if(action==='renewal-templates'){s.tab='templates';$('#detail').close();paint();notice('请选择续期具体周期核对参考模板，核对并启用后再新建办理。');}
      if(action==='admin-purchase-source'){await refresh();await PurchaseUI.open(s.case.data.binding.id,{domain:'admin',id:s.case.id});}
      if(action==='purchase-templates'){s.tab='templates';$('#detail').close();paint();notice('请选择采购全过程台账核对参考模板，核对并启用后再建立办理。');}
      if(action==='finance-source'){
        const binding=s.case.data.binding;$('#detail').close();
        if(binding.kind==='reimbursement')await ReimbursementUI.openFromReminder(binding.id,true);
        else if(binding.kind==='handover')await openHandover(binding.id,true);
        else await ObligationUI.openFromReminder(binding.id,true);
      }
      if(action==='people-payroll-source'){
        if(!button.isConnected||state.page!=='workflows'||s.domain!=='people'||!peoplePayroll(s.case?.data.definition)||s.case.data.binding?.kind!=='people_payroll')return;
        const identifier=s.case.id,batch=s.case.data.binding.id,csrf=state.csrf,navigation=state.navigationGeneration||0;
        const current=()=>button.isConnected&&$('#detail').open&&state.page==='workflows'&&s.domain==='people'&&state.csrf===csrf&&(state.navigationGeneration||0)===navigation&&s.case?.id===identifier;
        await PayrollUI.openFromReminder(batch,null,current,identifier);return;
      }
      if(action==='people-lifecycle-source'){
        if(!button.isConnected||state.page!=='workflows'||s.domain!=='people'||!peopleLifecycle(s.case?.data.definition)||!s.case.business_check?.subject)return;
        const person=s.case.business_check.subject.employee_id,kind=peopleLifecycle(s.case.data.definition),csrf=state.csrf,identifier=s.case.id;
        if(!person)return;$('#detail').close();
        if(state.page!=='workflows'||s.domain!=='people'||state.csrf!==csrf||s.case?.id!==identifier)return;
        if(kind==='labor')await LaborContractUI.open(person);else await EmploymentUI.openFromReminder(person);
        return;
      }
      if(action==='inventory-source'){
        if(!button.isConnected||state.page!=='workflows'||s.domain!=='admin'||!adminInventory(s.case?.data.definition)||s.case.data.binding?.kind!=='asset_inventory')return;
        const binding=s.case.data.binding,identifier=s.case.id,csrf=state.csrf,navigation=state.navigationGeneration||0;
        $('#detail').close();await refresh();
        if(state.page!=='workflows'||s.domain!=='admin'||state.csrf!==csrf||(state.navigationGeneration||0)!==navigation||s.case?.id!==identifier)return;
        await AssetUI.openFromReminder(binding.id);return;
      }
      if(action==='asset-repair-source'){
        if(!button.isConnected||state.page!=='workflows'||s.domain!=='admin'||!adminRepair(s.case?.data.definition)||s.case.data.binding?.kind!=='asset_repair')return;
        const binding=s.case.data.binding,identifier=s.case.id,csrf=state.csrf,navigation=state.navigationGeneration||0;
        $('#detail').close();await refresh();
        if(state.page!=='workflows'||s.domain!=='admin'||state.csrf!==csrf||(state.navigationGeneration||0)!==navigation
            ||s.case?.id!==identifier||s.case.data.binding?.id!==binding.id)return;
        await AssetUI.open(binding.id);
      }
      if(action==='return-finance'){if($('#detail').open)$('#detail').close();await openFromReminder('finance',s.case.id);}
      if(action==='edit-template')editTemplate(s.template.data.definition,'edit');
      if(action==='revision')editTemplate(s.template.data.definition,'revision');
      if(action==='custom')editTemplate({code:'',name:'',purpose:'',materials:[],steps:[{key:'step_'+crypto.randomUUID().slice(0,8),title:'',instructions:'',depends_on:[],materials:[],optional:false,due_days:7}]},'new');
      if(['add-material','add-step','remove-material','remove-step'].includes(action)) {
        readEditor($('#wf-template-edit'));const spec=s.editor.spec;
        if(action==='add-material'){if(spec.materials.length>=40)throw new Error('每份模板最多 40 项材料，请精简后保存。');spec.materials.push({key:'field_'+crypto.randomUUID().slice(0,8),label:'',kind:'text',required:true});}
        if(action==='add-step'){if(spec.steps.length>=40)throw new Error('每份模板最多 40 个步骤，请拆分流程。');spec.steps.push({key:'step_'+crypto.randomUUID().slice(0,8),title:'',instructions:'',depends_on:[],materials:[],optional:false,due_days:7});}
        if(action==='remove-material'){const [m]=spec.materials.splice(Number(value),1);spec.steps.forEach(step=>{step.materials=step.materials.filter(k=>k!==m.key);if(conditionTerms(step.when).some(term=>term.material===m.key))step.when=null;});}
        if(action==='remove-step'){const [step]=spec.steps.splice(Number(value),1);spec.steps.forEach(t=>t.depends_on=t.depends_on.filter(k=>k!==step.key));}
        paintEditor();
      }
      if(action==='template-action')openDialog(actionNames[value],`<form id="wf-template-action" data-action="${value}"><p>${esc(s.template.data.definition.name)} · 第 ${s.template.data.revision} 版</p><p class="note-block">${value==='publish'?'请核对材料、步骤和办理期限。启用新版后，旧版不再接受新事项；在办事项继续使用原版本。':value==='review'?'请重新核对当前模板、负责人和制度依据；登记复核只更新复核记录与下次复核日期，不会修改流程步骤或自动批准。':'停用后不能按此模板新建办理，在办事项仍可继续。'}</p>${textArea(value==='review'?'本次复核说明':'核对说明','note','','required minlength="2" maxlength="1000"')}${confirmCheck}<div class="form-footer"><button class="primary">${actionNames[value]}</button></div></form>`);
      if(action==='step')caseAction('complete_step',value);
      if(action==='skip')caseAction('skip_step',value);
      if(action==='reopen-step')caseAction('reopen_step',value);
      if(action==='case-action')caseAction(value);
      if(action==='binding')await bindingForm(readOwner);
      if(action==='upload')openDialog('上传办理原件',`<form id="wf-upload" data-material="${esc(value)}"><p>${esc(s.case.data.definition.materials.find(m=>m.key===value).label)}</p><label>选择原件<input type="file" name="file" required accept=".txt,.pdf,.png,.jpg,.jpeg,.docx"></label><p class="small muted">每份不超过 8 MB，支持文本、普通文档、图片和 PDF。替换后保留旧原件，并重新检查相关步骤；已更新台账的结果不会被撤销。</p>${textArea('上传或替换原因','reason','','required minlength="2" maxlength="1000"')}${confirmCheck}<div class="form-footer"><button class="primary">保存原件并检查</button>${btn('返回办理记录','back')}</div></form>`);
      if(action==='materials')openDialog('补充或修改材料',`<form id="wf-materials"><p class="note-block">变更材料会使相关步骤及后续确认失效，请核对后重新办理。</p><div class="field-grid">${materials(s.case.data.definition,s.case.data.materials)}</div>${textArea('补充或修改原因','reason','','required minlength="2" maxlength="1000"')}${confirmCheck}<div class="form-footer"><button class="primary">保存材料并重新检查</button>${btn('返回办理记录','back')}</div></form>`);
      if(action==='deadline')openDialog('调整办理期限',`<form id="wf-deadline" data-step="${esc(value)}">${fieldInput('新的办理期限','due',s.case.data.steps[value].due,'type="date" required')}${textArea('调整原因','reason','','required minlength="2" maxlength="1000"')}${confirmCheck}<div class="form-footer"><button class="primary">保存办理期限</button></div></form>`);
      if(action==='case-export'){
        const id=s.case.id,domain=readOwner.domain;
        const row=await workflowJSON(readOwner,'/api/workflows/'+domain+'/cases/'+encodeURIComponent(id)+'/export');
        if(!detailIsCurrent(readOwner))return;
        download(row,'办理记录-'+domain+'-'+id+'.json');notice('办理记录已导出，包含本流程上传的原件及历史版本，请妥善保管。');
      }
      if(action==='people-history')await showConfirmedHistory(value,readOwner);
      if(action==='lifecycle-history')await showLifecycleHistory(value,readOwner);
      if(action==='lifecycle-history-original'){
        const response=await lifecycleHistoryResponse(button.dataset.case,false,value,readOwner);if(!response)return;
        const raw=await response.blob();downloadMaterial(readOwner,raw,button.dataset.filename,'当时原件已下载，请对照本次核对资料检查。');
      }
      if(action==='lifecycle-history-archive'){
        button.textContent='正在整理当时材料…';
        try{const response=await lifecycleHistoryResponse(value,true,null,readOwner);if(!response)return;
          const raw=await response.blob();downloadMaterial(readOwner,raw,'人力当时核对-'+value+'.zip','当时核对材料已下载，不表示员工或合同的当前状态。');
        }finally{if(button.isConnected)button.textContent='下载当时核对材料';}
      }
      if(action==='people-history-original'){
        const id=button.dataset.case,filename=button.dataset.filename;
        const response=await confirmedHistoryResponse(id,false,value,readOwner);if(!response)return;
        const raw=await response.blob();downloadMaterial(readOwner,raw,filename,'当时原件已下载，请对照本次确认资料核对。');
      }
      if(action==='people-history-archive'){
        button.textContent='正在整理当时材料…';
        try{
          const response=await confirmedHistoryResponse(value,true,null,readOwner);if(!response)return;
          const raw=await response.blob();downloadMaterial(readOwner,raw,'人力当时确认-'+value+'.zip','当时确认材料已下载，请妥善保管。文件不代表员工当前资料。');
        }finally{if(button.isConnected)button.textContent='下载当时确认材料';}
      }
      if(action==='asset-history')await showAssetHistory(value,readOwner);
      if(action==='asset-history-original'){
        const id=button.dataset.case,filename=button.dataset.filename;
        const response=await assetHistoryResponse(id,false,value,readOwner);if(!response)return;
        const raw=await response.blob();downloadMaterial(readOwner,raw,filename,'当时原件已下载，请对照本次资产办理资料核对。');
      }
      if(action==='asset-history-archive'){
        button.textContent='正在整理当时材料…';
        try{
          const response=await assetHistoryResponse(value,true,null,readOwner);if(!response)return;
          const raw=await response.blob();downloadMaterial(readOwner,raw,'资产当时办理-'+value+'.zip','当时办理材料已下载，请妥善保管。文件不代表当前库存或保管人。');
        }finally{if(button.isConnected)button.textContent='下载当时办理材料';}
      }
      if(action==='case-archive'){
        const id=s.case.id,domain=readOwner.domain;
        const genericArchive=domain!=='people'&&!s.case.business_check;
        const repairArchive=domain==='admin'&&adminRepair(s.case.data.definition);
        const inventoryArchive=domain==='admin'&&adminInventory(s.case.data.definition);
        const documentArchive=domain==='legal'&&legalDocument(s.case.data.definition);readOwner.documentArchive=documentArchive;
        const reviewArchive=domain==='legal'&&legalReview(s.case.data.definition);readOwner.reviewArchive=reviewArchive;
        const archiveLabel=repairArchive?'下载本轮维修材料包':inventoryArchive?'下载本次盘点材料包':genericArchive?'下载流程记录归档包':reviewArchive?'下载审查资料包':documentArchive?'下载文稿交接资料':s.domain==='people'?'下载人力流程材料包':adminPurchase(s.case.data.definition)?'下载采购流程材料包':adminMeeting(s.case.data.definition)?'下载会议流程材料包':adminRenewal(s.case.data.definition)?'下载续期流程材料包':'下载完整归档包';
        let documentError=reviewArchive?'审查资料包未下载，请重新打开原合同核对审查结果与原件，再返回重试。':'文稿交接资料未下载，请重新打开原合同核对文稿与原件，再返回重试。';
        button.textContent=reviewArchive?'正在整理审查资料…':documentArchive?'正在整理文稿交接资料…':'正在整理归档材料…';
        try{
          const response=await fetch('/api/workflows/'+domain+'/cases/'+encodeURIComponent(id)+'/archive',{cache:'no-store'});
          if(!detailIsCurrent(readOwner))return;
          if(!response.ok){
            if(response.status===401)showLogin();
            if(documentArchive||reviewArchive){if(response.status===401)documentError=reviewArchive?'登录已失效，请重新登录后重试下载审查资料包。':'登录已失效，请重新登录后重试下载文稿交接资料。';throw new Error(documentError);}
            throw new Error('归档包未生成，请检查连接并重新打开流程核对。');
          }
          const raw=await response.blob();
          downloadMaterial(readOwner,raw,repairArchive?'本轮维修材料-'+id+'.zip':inventoryArchive?'本次盘点材料-'+id+'.zip':genericArchive?'流程记录归档-'+domain+'-'+id+'.zip':reviewArchive?'审查资料-'+id+'.zip':documentArchive?'文稿交接资料-'+id+'.zip':domains[domain]+'流程归档-'+id+'.zip',repairArchive?'本轮维修材料包已下载，请妥善保存；它不证明实际付款或维修质量。':inventoryArchive?'本次盘点材料包已下载，只包含所选批次；不证明当前库存或实物交接。':genericArchive?'流程记录归档包已下载，请妥善保存；它不代表完整业务档案或线下结果。':reviewArchive?'审查资料包已下载，请妥善保存；签署与履约另行办理。':documentArchive?'文稿交接资料已下载，请妥善保存；合同履约另行办理。':'归档包已生成，请妥善保存；后续重新办理时需重新下载。');
        }catch(error){if(documentArchive||reviewArchive)throw new Error(documentError);throw error;
        }finally{if(button.isConnected)button.textContent=archiveLabel;}
      }
      if(action==='materials'){await employeeInputs($('#wf-materials'),s.case.data.definition,s.case.data.materials);await adminSealInputs($('#wf-materials'),s.case.data.definition,s.case.data.materials);await assetRepairInputs($('#wf-materials'),s.case.data.definition,s.case.data.materials);}
      if(['materials','upload','deadline'].includes(action))bindDocumentForm($('#wf-'+action));
    } catch(e){
      if(readOwner){
        if(!detailIsCurrent(readOwner))return;
        const message=readOwner.reviewArchive?'审查资料包未下载，请重新打开原合同核对审查结果与原件，再返回重试。':readOwner.documentArchive?'文稿交接资料未下载，请重新打开原合同核对文稿与原件，再返回重试。':action.includes('archive')||action.includes('original')||action==='case-export'?'资料未下载，请检查连接并重新打开原事项核对后重试。':'资料未读取，请检查连接后重新读取；请保留旧记录，不要补造当时资料。';
        if(['binding','feedback-manage','feedback-reopen','people-history','lifecycle-history','asset-history'].includes(action))failedDetail(readOwner,message,action,value);
        else notice(message,true);
      }else notice(e.message,true);
    } finally{if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;
    if(!['wf-template-edit','wf-template-action','wf-create','wf-materials','wf-action','wf-deadline','wf-binding','wf-incident-create','wf-incident-action','wf-feedback-create','wf-feedback-action','wf-upload'].includes(form.id))return;
    event.preventDefault();if(form._wfSubmitting)return;
    if(!documentFormIsCurrent(form)){notice('文稿资料或办理对象已变化，请重新打开本次流程并核对后再提交。',true);return;}
    if(!form.isConnected||form!==$('#'+form.id)||state.page!=='workflows'||$('#workspace')?.hidden||$('#detail')?.open===false)return;
    form._wfSubmitting=true;
    const button=event.submitter,buttonLabel=button?.textContent;
    const locked=Array.from(form.querySelectorAll?.('input,select,textarea,button')||[],control=>({control,disabled:control.disabled}));
    const owner=startDetail(),path='/api/workflows/'+owner.domain,record=s.case,template=s.template,feedback=s.feedback,origin=s.feedbackOrigin,editor=s.editor;
    const cmd=row=>({key:form._key,version:row.version});
    try {
      const data=new FormData(form);form._key ||= crypto.randomUUID();
      locked.forEach(({control})=>{control.disabled=true;});if(button){button.disabled=true;button.textContent='正在保存…';}
      notice('正在保存，请稍候；请勿重复提交。');
      if(form.id==='wf-template-edit') {
        // Read the form before disabling controls: disabled fields are absent from FormData.
        locked.forEach(({control,disabled})=>{control.disabled=disabled;});readEditor(form);locked.forEach(({control})=>{control.disabled=true;});
        const spec=editor.spec;
        const row=editor.mode==='edit'?await workflowPost(owner,path+'/templates/'+template.id+'/edit',{...cmd(template),definition:spec}):await workflowPost(owner,path+'/templates',{key:form._key,definition:spec,previous_id:editor.mode==='revision'?template.id:null});
        await savedTemplate(row,'草稿已保存，尚未启用。',owner);
      }
      if(form.id==='wf-template-action') {
        const row=await workflowPost(owner,path+'/templates/'+template.id+'/action',{...cmd(template),action:form.dataset.action,note:data.get('note'),confirmed:data.has('confirmed')});
        await savedTemplate(row,form.dataset.action==='publish'?'模板已启用，可以新建办理。':form.dataset.action==='review'?'本次复核已登记，下次复核日期已更新。':'模板已停用，在办事项仍可继续。',owner);
      }
      if(form.id==='wf-create') {
        const row=await workflowPost(owner,path+'/cases',{key:form._key,template_id:template.id,title:data.get('title'),materials:values(template.data.definition,data),subject_id:data.get('subject_id')||null,synthetic:realData?false:data.has('synthetic')});
        if(detailIsCurrent(owner)){s.tab='cases';await savedCase(row,'办理记录已建立，请按步骤核对。',owner);}
      }
      if(form.id==='wf-materials')await savedCase(await workflowPost(owner,path+'/cases/'+record.id+'/materials',{...cmd(record),materials:values(record.data.definition,data),reason:data.get('reason'),confirmed:data.has('confirmed')}),'材料已保存，请核对新的待办步骤。',owner);
      if(form.id==='wf-action')await savedCase(await workflowPost(owner,path+'/cases/'+record.id+'/action',{...cmd(record),...(record.business_check?{source_fingerprint:record.business_check.fingerprint}:{}),...(record.policy_check?{policy_fingerprint:record.policy_check.fingerprint}:{}),action:form.dataset.action,step:form.dataset.step||null,note:data.get('note'),evidence:data.has('evidence')?[{description:data.get('evidence')}]:[],confirmed:data.has('confirmed')}),'办理记录已保存。',owner);
      if(form.id==='wf-deadline')await savedCase(await workflowPost(owner,path+'/cases/'+record.id+'/deadline',{...cmd(record),step:form.dataset.step,due:data.get('due'),reason:data.get('reason'),confirmed:data.has('confirmed')}),'办理期限已保存。',owner);
      if(form.id==='wf-binding')await savedCase(await workflowPost(owner,path+'/cases/'+record.id+'/binding',{...cmd(record),subject_id:data.get('subject_id'),reason:data.get('reason'),confirmed:data.has('confirmed')}),'已关联当前记录，请按最新材料重新核对。',owner);
      if(form.id==='wf-incident-create'){
        await workflowPost(owner,path+'/cases/'+record.id+'/incidents',{...cmd(record),kind:data.get('kind'),step:data.get('step')||null,note:data.get('note'),evidence:[],confirmed:data.has('confirmed')});
        await savedCase({id:record.id},'异常已保存；系统不会自动执行重试。',owner);
      }
      if(form.id==='wf-incident-action'){
        const incident=s.incidents.find(item=>item.id===form.dataset.incident);
        if(!incident)throw writeError('异常记录已变化，请重新打开流程核对。');
        const action=data.get('action'),evidence=data.get('evidence')||'';
        if(!incidentActions(incident.data).includes(action))throw writeError('请选择当前适用的处理动作；重试达到上限后，请核对人工接管或处理结果。');
        if(!data.has('confirmed'))throw writeError('请先对照当前办理记录和材料，核对并确认本次处理结果。');
        if(action==='resolve'&&!evidence.trim())throw writeError('标记解决前，请填写实际核对的结果依据。');
        await workflowPost(owner,path+'/cases/'+record.id+'/incidents/'+encodeURIComponent(incident.id)+'/action',{...cmd(incident),case_version:Number(form.dataset.caseVersion),action,note:data.get('note'),evidence:evidence?[{description:evidence}]:[],confirmed:data.has('confirmed')});
        await savedCase({id:record.id},action==='resolve'?'异常已标记解决，结果依据已保留。':action==='retry'?'重试请求已记录，请人工执行并回填结果。':action==='takeover'?'异常已转人工接管。':'异常已重新打开。',owner);
      }
      if(form.id==='wf-feedback-create'){
        await workflowPost(owner,path+'/feedback',{key:form._key,case_id:record.id,category:data.get('category'),note:data.get('note'),confirmed:data.has('confirmed'),synthetic:realData?false:data.has('synthetic')});
        await savedCase({id:record.id},'反馈已保存。改版需另行核对并启用新模板。',owner);
      }
      if(form.id==='wf-feedback-action'){
        await workflowPost(owner,path+'/feedback/'+encodeURIComponent(feedback.id)+'/action',{...cmd(feedback),action:form.dataset.action,note:data.get('note'),resolution_template_id:data.get('resolution_template_id')||null,confirmed:data.has('confirmed')});
        if(!detailIsCurrent(owner))return;
        const message=form.dataset.action==='resolve'?'已记录随新版处理，原办理版本不变。':form.dataset.action==='dismiss'?'已说明不采纳，反馈记录保留。':'反馈已重新进入待处理列表。';
        if(origin)await savedCase({id:origin},message,owner);
        else{$('#dialog-body').innerHTML='';const ready=await render(owner);if(detailIsCurrent(owner))notice(ready?message:'反馈已保存，列表暂未读取；请刷新后核对，不要重复提交。',!ready);}
      }
      if(form.id==='wf-upload'){
        const file=data.get('file');if(!data.has('confirmed'))throw writeError('请先核对并确认上传。');
        if(!file?.size||file.size>8*1024*1024)throw writeError('文件为空或超过 8 MB，请检查或拆分后上传。');
        const row=await workflowWrite(owner,path+'/cases/'+record.id+'/attachments/'+form.dataset.material,{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':owner.csrf,'X-Command-Key':form._key,'X-Record-Version':String(record.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(data.get('reason'))},body:file});
        await savedCase(row,'原件已保存，请下载核对并继续办理。',owner);
      }
    }catch(e){if(detailIsCurrent(owner))notice(e.workflowPublic?e.message:'保存结果尚未确认，请重新打开原事项核对后再决定是否提交。',true);}
    finally{form._wfSubmitting=false;locked.forEach(({control,disabled})=>{if(control.isConnected)control.disabled=disabled;});if(button?.isConnected){button.disabled=false;button.textContent=buttonLabel;}}
  });
  function paint(){if(s.tab==='review'){paintReview();return;}paintBase();updateScopeHint();if(s.tab==='cases')document.querySelectorAll('[data-wf="case"]').forEach(b=>{const row=s.cases.find(r=>r.id===b.dataset.value);if(row&&needsReview(row))b.closest('.record').querySelector('.status').textContent=row.policy_check?.stale_steps.length?'制度依据待重核':'业务结果待重核';});}
  function paintEditor(){paintEditorBase();enhanceEditor();}
  async function newCase(id,owner=startDetail()){
    if(!detailIsCurrent(owner))return;
    newCaseBase(id,owner);const form=$('#wf-create');if(!form)return;
    const spec=s.template.data.definition;
    try{
      await enhanceNewCase(owner);if(!detailIsCurrent(owner)||!form.isConnected||form!==$('#wf-create'))return;
      await employeeInputs(form,spec,{},owner);if(!detailIsCurrent(owner)||!form.isConnected||form!==$('#wf-create'))return;
      await adminSealInputs(form,spec,{},owner);
      await assetRepairInputs(form,spec,{},owner);
      return detailIsCurrent(owner)&&form.isConnected&&form===$('#wf-create')?form:null;
    }catch(error){if(detailIsCurrent(owner))notice('办理对象未读取，请检查连接后重新打开新建办理。',true);}
  }
  async function showCase(id,owner=startDetail()){
    if(!pendingDetail(owner,'正在读取办理记录'))return;
    s.case=null;s.template=null;
    try{
      await showCaseBase(id,owner);if(!detailIsCurrent(owner)||s.case?.id!==id)return;
      enhanceCase();await loadCaseFeedback(owner);
      if(detailIsCurrent(owner)&&s.case?.id===id&&typeof window!=='undefined')window.AgentContextUI?.workflowCaseRendered?.(owner.domain,id,s.case.version);
    }catch(error){failedDetail(owner,'办理记录未读取','case',id);}
  }
  function caseAction(action,step=null){
    if(action==='close'&&s.closeout?.unresolved_incident_count){notice('还有异常未解决。请在“异常与恢复”中核对当前记录、填写处理依据并确认解决后再结案。',true);return;}
    caseActionBase(action,step);
    if(action==='close')$('#wf-action .note-block').textContent='结案前会检查材料、原件完整性、步骤结果、未解决异常和关联台账。系统检查不能代替你核对文件内容。';
    if(action==='cancel'&&Object.values(s.case.data.steps).some(step=>step.result?.business))$('#wf-action').insertAdjacentHTML('afterbegin','<p class="note-block">取消只会停止后续办理，不会撤销已经保存的员工或资产状态；历史结果继续保留。</p>');
    if(action==='cancel'&&s.domain==='admin'&&adminRepair(s.case.data.definition))$('#wf-action > .note-block').textContent='取消只停止本流程，不撤销已登记的送修、维修结果或原保管责任。未完成维修请回原资产核对处理，历史依据继续保留。';
    else if(action==='cancel'&&s.case.business_check)$('#wf-action > .note-block').textContent=adminInventory(s.case.data.definition)?'取消只停止本核对流程，不撤销实物记录、差异决定或盘点批次的实际结束；原资产与历史依据继续保留。':adminMeeting(s.case.data.definition)?'取消只停止本核对流程，不撤销纪要、实际决议结果或会议归档；历史依据继续保留。':adminRenewal(s.case.data.definition)?'取消只停止本核对流程，不撤销原台账的本人决定、实际续办或停用结果；所选周期及核对历史继续保留。':adminPurchase(s.case.data.definition)?'取消只停止本核对流程，不撤销采购批准、订单、验收、入库、付款或归档；原台账与历史依据继续保留。':s.domain==='admin'?'取消只停止本流程，不撤销原文件档案、用印结果或已发生的借还记录；历史依据继续保留。':'取消只停止本流程，不撤销原合同、报销、往来或已发生的业务结果；历史依据继续保留。';
    const definition=s.case.data.definition.steps.find(s=>s.key===step);
    if(action==='complete_step'&&definition&&(definition.action||'record')!=='record'){
      $('#dialog-title').textContent='核对并更新台账';
      $('#wf-action').insertAdjacentHTML('afterbegin',`<p class="note-block">确认后将${esc(businessNames[definition.action])}，对象为“${esc(s.case.data.binding?.label||'未关联')}”。不会代办线下或外部操作，保存后的业务结果不能直接撤销。</p>`);
      $('#wf-action button.primary').textContent='确认并更新台账';
      if(peoplePayroll(s.case.data.definition)){
        $('#dialog-title').textContent='核对并保存工资资料';
        $('#wf-action button.primary').textContent='确认并保存本步';
        $('#wf-action [name="note"]').maxLength=500;
      }
      if(s.case.business_check&&!peoplePayroll(s.case.data.definition)){
        $('#dialog-title').textContent='核对实际业务结果';
        $('#wf-action > .note-block').textContent=s.domain==='legal'&&legalReview(s.case.data.definition)?`请对照“${s.case.data.binding.label}”的原文和已保存的审查结果，核对本步依据。确认后只保存核对记录，不会替你定稿或签署。`:s.domain==='legal'&&legalDocument(s.case.data.definition)?`请对照“${s.case.data.binding.label}”的完整文稿、本人定稿与已签文件，核对本步实际结果。确认后只保存本次核对依据，不会替你定稿、签署、付款或办结履约。`:adminMeeting(s.case.data.definition)?`请对照“${s.case.data.binding.label}”的本版纪要和本轮实际记录。确认后只保存核对依据，不代办纪要确认、结果验收或会议归档。`:adminRenewal(s.case.data.definition)?`请对照“${s.case.data.binding.label}”第 ${s.case.data.binding.period_no} 轮的台账和实际原件。确认后只保存核对依据，不替你决定、不付款，也不会登记下一轮结果。`:adminPurchase(s.case.data.definition)?`请对照“${s.case.data.binding.label}”的采购明细、实际办理结果和原件。确认后只保存核对依据，不重复批准、下单、验收、入库或付款。`:adminInventory(s.case.data.definition)?`请对照“${s.case.data.binding.label}”本批盘点的范围、逐件实物记录、各次差异决定及对应原件，核对本步实际结果。确认后只保存本人核对记录，不修改原资产，也不代替实物盘点或批准。`:s.domain==='admin'?`请核对“${s.case.data.binding.label}”的文件版本、原件和适用的用印台账。确认后只保存核对依据，不代办批准、线下盖章或编号归档。`:`请核对“${s.case.data.binding.label}”的实际结果及原件。确认后保存本次核对依据，不代办签署、付款、履约或结清。`;
        $('#wf-action button.primary').textContent='确认已核对';
      }
    }
    bindDocumentForm($('#wf-action'));
  }
  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="wf-"]');if(form&&!form._wfSubmitting)delete form._key;});
  async function enterWorkflow(domain){
    s.domain=domain;s.tab='cases';s.filter='all';state.page='workflows';
    document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page===state.page));
    const owner=startDetail(),loading=render(owner);
    if(!pendingDetail(owner,'正在读取相关流程'))return null;
    const ready=await loading;if(!detailIsCurrent(owner))return null;
    if(!ready){failedDetail(owner,'相关流程未读取','reload','');return null;}
    return owner;
  }
  async function openFromReminder(domain,id){
    const owner=await enterWorkflow(domain);if(owner)await showCase(id,owner);
  }
  async function openRecurring(domain){
    if(!Object.hasOwn(domains,domain))return;
    ++s.generation;++s.detailGeneration;s.detailOwner=null;s.domain=domain;
    if($('#detail')?.open)$('#detail').close();
    state.page='workflows';
    document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page===state.page));
    return WorkflowRecurringUI.render(domain);
  }
  function recurringFields(domain,spec,rows){
    if(domain!==s.domain)throw new Error('请重新打开本期安排。');
    return (spec.steps.some(step=>(step.action||'record')!=='record')?subjectSelect(matchingSubjects(rows,spec),'',spec):'')+
      `<div class="field-grid">${materials(spec)}</div>`;
  }
  async function openMeeting(id){
    const owner=await enterWorkflow('admin');if(!owner)return;
    const openDialog=(title,html)=>openDetail(owner,title,html);
    const cases=s.cases.filter(r=>adminMeeting(r.data.definition)&&r.data.binding?.id===id);
    if(cases.length===1){await showCase(cases[0].id,owner);return;}
    if(cases.length){
      openDialog('相关会议核对流程',`<p>同一会议可能有多个办理记录，请选择本次需要核对的流程。</p>${cases.map(r=>`<article class="record"><div class="record-main"><p class="record-title">${esc(r.data.title)}</p><p>${esc(needsReview(r)?'会议结果待重核':caseStates[r.data.status])}</p></div>${btn('打开核对流程','case',r.id)}</article>`).join('')}`);return;
    }
    const active=s.templates.find(t=>t.data.status==='active'&&adminMeeting(t.data.definition));
    if(active){const form=await newCase(active.id,owner);if(!form||!detailIsCurrent(owner))return;const select=$('#wf-create [name="subject_id"]');if(select)select.value=id;return;}
    openDialog('会议核对流程尚未建立',`<p>原会议记录继续保留。先查看会议全过程核对参考模板，核对并启用后，再建立本次办理；系统不会自动启用或完成流程。</p><div class="form-footer">${btn('查看会议参考模板','meeting-templates','',true)}</div>`);
  }
  async function openRenewal(id,cycleId){
    if(!cycleId)throw new Error('请先在原台账明确开始本轮办理，再选择具体周期。');
    const owner=await enterWorkflow('admin');if(!owner)return;
    const openDialog=(title,html)=>openDetail(owner,title,html);
    const cases=s.cases.filter(r=>adminRenewal(r.data.definition)&&r.data.binding?.id===id&&r.data.binding?.cycle_id===cycleId);
    if(cases.length===1){await showCase(cases[0].id,owner);return;}
    if(cases.length){
      openDialog('该轮续期核对流程',`<p>所选周期有多个核对记录，请选择本次办理；这里不会混入其他周期。</p>${cases.map(r=>`<article class="record"><div class="record-main"><p class="record-title">${esc(r.data.title)}</p><p>第 ${esc(r.data.binding.period_no)} 轮 · ${esc(needsReview(r)?'续期结果待重核':caseStates[r.data.status])}</p></div>${btn('打开核对流程','case',r.id)}</article>`).join('')}`);return;
    }
    const active=s.templates.find(t=>t.data.status==='active'&&adminRenewal(t.data.definition));
    if(active){const form=await newCase(active.id,owner);if(!form||!detailIsCurrent(owner))return;const select=$('#wf-create [name="subject_id"]');if(select){select.value=renewalSelection({id,cycle_id:cycleId});if(!select.value)throw new Error('所选周期暂不能选择，请检查原台账。');}return;}
    openDialog('该轮续期核对流程尚未建立',`<p>原台账与该轮办理记录继续保留。先查看续期具体周期核对参考模板，核对并启用后再建立办理；系统不会自动启用或完成流程。</p><div class="form-footer">${btn('查看续期参考模板','renewal-templates','',true)}</div>`);
  }
  async function openPurchase(id){
    const owner=await enterWorkflow('admin');if(!owner)return;
    const openDialog=(title,html)=>openDetail(owner,title,html);
    const cases=s.cases.filter(r=>adminPurchase(r.data.definition)&&r.data.binding?.id===id);
    if(cases.length===1){await showCase(cases[0].id,owner);return;}
    if(cases.length){
      openDialog('相关采购核对流程',`<p>同一采购可能有多个核对记录，请选择本次办理；不会把其他采购的结果混入。</p>${cases.map(r=>`<article class="record"><div class="record-main"><p class="record-title">${esc(r.data.title)}</p><p>${esc(needsReview(r)?'采购结果待重核':caseStates[r.data.status])}</p></div>${btn('打开核对流程','case',r.id)}</article>`).join('')}`);return;
    }
    const active=s.templates.find(t=>t.data.status==='active'&&adminPurchase(t.data.definition));
    if(active){const form=await newCase(active.id,owner);if(!form||!detailIsCurrent(owner))return;const select=$('#wf-create [name="subject_id"]');if(select){select.value=id;if(!select.value)throw new Error('该采购暂不能选择，请先补齐需求明细并检查原台账状态。');}return;}
    openDialog('采购核对流程尚未建立',`<p>原采购与依据继续保留。先查看采购全过程台账核对参考模板，核对并启用后，再建立本次办理；系统不会自动启用或完成流程。</p><div class="form-footer">${btn('查看采购参考模板','purchase-templates','',true)}</div>`);
  }
  async function openHandover(id,fromWorkflow=false,owner=startDetail()){
    if(!pendingDetail(owner,'正在读取月度财务交接'))return;
    let check;
    try{check=await api('/api/finance-operations/handovers/'+encodeURIComponent(id));}
    catch(error){failedDetail(owner,'月度财务交接未读取','handover-retry',id);return;}
    if(!detailIsCurrent(owner))return;
    const openDialog=(title,html)=>openDetail(owner,title,html);
    const n=check.handover.data.native;
    const eventNames={create:'建立交接',upload:'保存材料',submit:'登记交付',receive:'登记签收',return:'登记退回',answer:'补充答复',accept:'登记最终接收',reopen:'重新办理',recipient:'更正接收方'};
    openDialog(n.period+' 月度财务交接',`<p class="eyebrow">${esc(n.state_label)} · 已交付 ${n.rounds.length} 次</p><h3>${esc(n.recipient)}</h3><p class="note-block">这里核对已登记的交接事实。交付、签收、退回及补件请在财务交接页办理，再返回流程确认。</p>${check.problems.map(p=>`<p class="note-block" role="status">${esc(p)}</p>`).join('')}<div id="handover-native-link"><p role="status">正在检查财务入口…</p></div><h3 class="section-gap">每次交付与接收</h3><ol class="wf-timeline">${n.rounds.map(r=>`<li><h3>第 ${r.number} 次交付</h3><p>交付：${esc(r.sent.occurred_on)} · ${esc(r.sent.person)} · ${esc(r.sent.channel)}</p><p>签收：${r.receive?esc(r.receive.occurred_on)+' · '+esc(r.receive.person):'尚未登记'}</p><p>最终接收：${r.accept?esc(r.accept.occurred_on)+' · '+esc(r.accept.person):'尚未登记'}</p><p class="small muted">本次月包：${esc(r.package_file.filename)}</p></li>`).join('')||'<li>尚未交付，请先生成月包并登记实际交付。</li>'}</ol><h3>退回与补件</h3>${n.issues.map(i=>`<section class="note-block"><p>${esc(i.question.note)}</p><p>${i.closed_at?'已随接收关闭':i.answers.length?'已答复，请核对是否随本次交付提交':'待补充答复'}</p>${i.answers.map(a=>`<p>${esc(a.note)}${a.no_file_reason?' · '+esc(a.no_file_reason):''}</p>`).join('')}</section>`).join('')||'<p>没有登记退回问题。</p>'}<h3 class="section-gap">办理历史</h3><ol class="wf-history">${[...n.history].reverse().map(h=>`<li>${esc(eventNames[h.action]||'交接记录已更新')}${h.note?'：'+esc(h.note):''}<small>${esc(h.actor)} · ${esc(workflowRecordDate(h.at))}</small></li>`).join('')}</ol><div class="form-footer">${fromWorkflow?btn('返回流程并刷新','return-finance','',true):''}</div>`);
    const target=$('#handover-native-link');
    try{
      const info=await api('/api/finance');
      if(!detailIsCurrent(owner)||!target.isConnected||target!==$('#handover-native-link'))return;
      target.innerHTML=info.running&&safeFinanceUrl(info.url)?`<a class="link-button" target="_blank" rel="noopener noreferrer" href="${esc(info.url.replace(/\/$/,'')+'/handovers/'+encodeURIComponent(n.id))}">打开财务交接页 ↗</a><p class="small muted">财务页需单独登录。办理后关闭该标签页，返回这里刷新。</p>`:`<p>${esc(info.message)} 请先启动对应财务服务，再重新打开交接记录。</p>`;
    }catch(error){if(detailIsCurrent(owner)&&target.isConnected&&target===$('#handover-native-link'))target.textContent='财务入口未读取，请检查连接后重新打开交接记录。';}
  }
  async function policySaved(row,owner=null){
    owner ||= startDetail();
    if(!detailIsCurrent(owner)||s.domain!=='people'||s.case?.id!==row.id)return;
    await savedCase(row,'制度关联已保存，请按当前依据重新核对材料与步骤。',owner);
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-wf="policies"]');
    if(!button||!button.isConnected||state.page!=='workflows'||s.domain!=='people'||!s.case)return;
    const owner=startDetail(),record=s.case;button.disabled=true;
    const bridge={isCurrent:()=>detailIsCurrent(owner)&&s.case?.id===record.id&&s.case?.version===record.version,
      openDialog:(title,html)=>openDetail(owner,title,html),saved:row=>policySaved(row,owner)};
    try{await PeoplePolicyWorkflowUI.open(record,bridge);}
    catch(error){if(bridge.isCurrent())notice('制度关联未读取，请检查连接后重新打开原事项。',true);}
    finally{if(bridge.isCurrent()&&button.isConnected)button.disabled=false;}
  });
  function sharedAPI(){
  return {render,openFromReminder,openMeeting,openRenewal,openPurchase,openHandover,policySaved,recordDate:workflowRecordDate};
  }
  return Object.assign(sharedAPI(),{openRecurring,recurringFields});
})();
