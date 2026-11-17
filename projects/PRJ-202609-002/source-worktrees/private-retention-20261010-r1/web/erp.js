'use strict';
const ErpUI = (() => {
  const types={organization:'组织',supplier:'供应商',project:'项目',cost_center:'成本中心'};
  const parents={organization:'organization',project:'cost_center',cost_center:'cost_center'};
  const parentLabels={organization:'上级组织',project:'归属成本中心',cost_center:'上级成本中心'};
  const domains={shared:'跨域',finance:'财务',legal:'法务',people:'人事',admin:'行政'};
  const states={pending:'待处理',in_progress:'办理中',waiting_approval:'待审批',completed:'已完成',blocked:'受阻',cancelled:'已取消'};
  const priorities={normal:'普通',high:'高',low:'低'};
  const businessKinds={reimbursement:'报销',purchase:'采购',expense_accrual:'费用入账',sale_order:'销售订单',sale_delivery:'销售交付',asset_acquisition:'资产入账',asset_repair_accrual:'资产维修应付',payroll_accrual:'工资入账',service_accrual:'服务履约应付'};
  const businessStates={draft:'待补齐',submitted:'待审批',returned:'已退回',approved:'已批准',closed:'已办结',cancelled:'已取消',requested:'待批准',ordered:'已下单',receiving:'分批验收中',received:'验收结束',archived:'已归档',rejected:'已驳回'};
  let rows={},items=[],projectTasks=[],generation=0,dialogRequest=0,removed=false;
  const key=form=>form._key||(form._key=crypto.randomUUID());
  const synthetic=form=>realData?false:form.querySelector('[name="synthetic"]')?.checked===true;
  const field=(label,name,value='',extra='')=>`<label>${label}<input name="${name}" value="${esc(value)}" ${extra}></label>`;
  const work=id=>{const row=items.find(r=>r.id===id);if(!row)throw new Error('工作项已变化，请刷新后重新选择。');return row;};
  function workCard(row){
    const d=row.data,l=row.links||{},business=l.business||{};
    const source=business.current||business.saved_snapshot;
    return `<article class="record erp-work-record"><div class="record-main"><p class="record-title">${esc(d.title)}</p><p class="small muted">${esc(domains[d.domain])} · ${esc(priorities[d.priority])} · ${esc(d.due_date||'未设置截止日期')} · ${esc(states[d.status])}</p><p>${esc(l.available?l.workflow.title:l.message)}</p>${source?`<p>${business.available?'关联原单':'此前关联'}：${esc(businessKinds[source.kind]||source.label||source.kind)} · ${esc(source.code)} · ${esc(source.title)}${business.available?' · '+esc(businessStates[source.status]||'待核对'):''}</p>`:''}${business.needs_recheck?`<p class="note-block">${esc(business.message)}</p>`:''}${l.business_matches_workflow===false?'<p class="note-block">流程与原单关联需重新核对，请在原流程核对版本，或调整工作项关联。</p>':''}<div class="actions"><button data-erp="link" data-id="${esc(row.id)}">${l.available?'修改关联流程':'关联办理流程'}</button>${['shared','finance','people','admin'].includes(d.domain)?`<button data-erp="business-link" data-id="${esc(row.id)}">${business.saved?'核对或修改关联原单':'关联业务原单'}</button>`:''}${business.available?`<button data-erp="business-open" data-id="${esc(row.id)}">打开原单与归属</button><button data-erp="business-summary" data-id="${esc(row.id)}">${business.summary_query?'查看归属汇总与报告':'查看原单核对摘要'}</button>`:''}${l.available?['workflow','reminder','agent','report'].map((mode,i)=>`<button data-erp="${mode}" data-id="${esc(row.id)}">${['打开流程','查看提醒','继续与助手核对','下载事项资料'][i]}</button>`).join(''):''}<button data-erp="status" data-id="${esc(row.id)}" class="quiet">调整工作项状态</button></div></div></article>`;
  }
  function projectTaskCard(row){
    const d=row.data;return `<article class="record erp-work-record"><div class="record-main"><p class="record-title">${esc(d.title)}</p><p class="small muted">项目 ${esc(d.project_code||d.project_id)} · ${esc(d.owner||'未指定负责人')} · ${esc(d.start_date||'未设置开始')} 至 ${esc(d.due_date||'未设置截止')} · ${esc({planned:'计划中',in_progress:'进行中',completed:'已完成',cancelled:'已取消'}[d.status]||d.status)}</p><p>${esc(d.description||'暂无说明')} · 计划 ${esc(d.planned_hours||'0.00')} 小时 · 已登记 ${esc(row.actual_hours||'0.00')} 小时</p><div class="actions"><button data-erp="task-edit" data-id="${esc(row.id)}">查看与编辑</button>${d.status!=='completed'&&d.status!=='cancelled'?`<button data-erp="task-time" data-id="${esc(row.id)}">登记工时</button>`:''}</div></div></article>`;
  }
  function projectTaskReportCard(report){
    const base='/api/erp/project-task-reports/'+encodeURIComponent(report.id);
    const t=report.totals||{};return `<article class="record"><p><strong>${esc(report.created_at||'')}</strong> · ${esc(report.created_by||'')}</p><p>${esc(report.reason||'')} · ${esc(t.task_count||0)} 项任务 · ${esc(t.actual_hours||'0.00')} 小时</p><div class="actions"><a href="${base}/files/xlsx" download="项目任务与工时报告-${esc(report.id)}.xlsx">下载 Excel</a><a href="${base}/files/html" download="项目任务与工时报告-${esc(report.id)}.html">下载中文报告</a><a href="${base}/files/json" download="项目任务与工时报告-${esc(report.id)}.json">下载数据快照</a></div></article>`;
  }
  async function projectTaskReportForm(){
    const options=rows.project.filter(row=>!row.data.deleted).map(row=>`<option value="${esc(row.id)}">${esc(row.data.code)} · ${esc(row.data.name)}</option>`).join('');
    openDialog('保存项目任务报告',`<form id="erp-project-task-report-form"><label>项目（可选）<select name="project_id"><option value="">全部项目</option>${options}</select></label><div class="field-grid">${field('开始日期','date_from','','type="date"')}${field('结束日期','date_to','','type="date"')}</div><label class="check"><input type="checkbox" name="include_cancelled">包含已取消任务</label><label>生成说明<textarea name="reason" minlength="2" maxlength="500" required>保存当前项目任务与工时核对快照</textarea></label>${testCheck}<button class="primary">保存报告</button></form><p class="small muted">报告会保存任务来源版本、工时明细、修改历史和本次统计范围；原任务与旧报告不会被覆盖。</p>`);
  }
  async function projectTaskReports(){
    const result=await api('/api/erp/project-task-reports');
    openDialog('项目任务历史报告',`<p>${esc(result.basis||'每次报告独立保存。')}</p><div id="erp-project-task-reports">${result.items?.map(projectTaskReportCard).join('')||'<p>尚未生成项目任务报告。</p>'}</div>`);
  }
  async function businessForm(id){
    const row=work(id),ticket=++dialogRequest,session=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const current=()=>ticket===dialogRequest&&session===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration&&state.page==='erp';
    const linked=await api(`/api/erp/work-items/${encodeURIComponent(id)}/links`,undefined,{},current);
    if(!current())return;
    const saved=row.data.links?.business_source,allowed=row.data.domain==='shared'?Object.keys(businessKinds):row.data.domain==='finance'?['reimbursement','expense_accrual','sale_order','sale_delivery']:row.data.domain==='people'?['payroll_accrual']:['purchase','asset_acquisition','asset_repair_accrual','service_accrual'];
    const kind=saved?.kind||allowed[0];
    openDialog('关联业务原单',`<form id="erp-business-link-form" data-id="${esc(id)}" data-version="${row.version}"><p>${esc(row.data.title)}</p><label>原单类型<select name="kind" id="erp-business-kind">${allowed.map(k=>`<option value="${k}" ${k===kind?'selected':''}>${businessKinds[k]||k}</option>`).join('')}</select></label><label>编号或名称<input name="source_query" maxlength="160"></label><button type="button" data-erp="source-search">查询原单</button><label>选择原单<select name="source_id"><option value="">解除原单关联</option>${saved?`<option value="${esc(saved.id)}" selected disabled>此前关联：${esc(saved.source_snapshot?.code)} · ${esc(saved.source_snapshot?.title)}</option>`:''}</select></label><p id="erp-business-source-state" class="small muted" role="status">正在读取原单…</p><button type="button" data-erp="source-more" hidden>读取更早原单</button><label>关联、解除或重新核对原因<textarea name="reason" minlength="2" maxlength="500" required></textarea></label><p class="small muted">只调整工作项关联，原业务单据、原件、审批和办理历史继续保留。若已有流程关联，须对应同一原单及版本。</p><button class="primary" disabled>保存原单关联</button></form>${history(row.data)}`,'erp-business-link');
    const form=$('#erp-business-link-form');form._candidate=linked.business?.current||null;form._saved=saved;form._options=new Map();
    await loadSources(form,false,saved?.id||'');
  }
  async function loadSources(form,more=false,selected=null){
    if(!form)return;
    const kind=form.elements.kind.value,query=form.elements.source_query.value.trim(),session=state.csrf,dialog=state.dialogGeneration;
    const ticket=form._sourceRequest=(form._sourceRequest||0)+1;
    const active=()=>form.isConnected&&$('#detail').open&&session===state.csrf&&dialog===state.dialogGeneration&&ticket===form._sourceRequest&&kind===form.elements.kind.value&&query===form.elements.source_query.value.trim();
    const select=form.elements.source_id,chosen=selected??select.value,button=form.querySelector('button.primary');
    select.disabled=true;button.disabled=true;form.querySelector('[data-erp="source-more"]').disabled=true;
    const params=new URLSearchParams({kind,q:query,limit:'50'});if(more&&form._next)params.set('before',form._next);
    try{
      const result=await api('/api/erp/business/source-options?'+params,undefined,{},active);if(!active())return;
      if(!more)form._options=new Map();
      for(const source of result.items)form._options.set(source.id,source);
      const current=form._candidate;if(current?.kind===kind&&!form._options.has(current.id))form._options.set(current.id,current);
      select.innerHTML='<option value="">解除原单关联</option>'+Array.from(form._options.values()).map(source=>`<option value="${esc(source.id)}" ${source.id===chosen?'selected':''}>${esc(source.code)} · ${esc(source.title)} · ${esc(businessStates[source.status]||'待核对')} · ${esc(source.amount||'按原单核对')}${source.amount&&source.amount!=='未单列'?' 元':''}${source.id===current?.id?'（当前关联）':''}</option>`).join('');
      if(chosen&&!form._options.has(chosen)&&form._saved?.id===chosen&&form._saved.kind===kind)select.insertAdjacentHTML('beforeend',`<option value="${esc(chosen)}" selected disabled>此前原单暂不可读，请重新选择或解除关联</option>`);
      form._next=result.next;const next=form.querySelector('[data-erp="source-more"]');next.hidden=!result.next;next.disabled=false;
      $('#erp-business-source-state').textContent='已读取原单。保存时会核对版本和账号范围；修改关联需要填写原因。';
    }catch(error){if(active()){$('#erp-business-source-state').textContent='原单列表暂未读取完成，请重试查询；原关联继续保留。';notice(error.message,true);}}
    finally{if(active()){select.disabled=false;button.disabled=false;}}
  }

  async function render(){
    const current=++generation,session=state.csrf;
    heading('基础资料','维护组织、员工、供应商、项目和成本中心，作为所有业务链路的共同底座。','<button data-attribution-action="summary">报销与采购归属汇总</button><button data-erp="refresh">刷新</button>');
    $('#content').innerHTML='<section class="panel"><p>正在读取公共资料…</p></section>';
    try{
      const result=await Promise.all([api('/api/erp/overview'),api('/api/erp/work-items'),api(`/api/erp/project-tasks?include_cancelled=${removed}`),...Object.keys(types).map(type=>api(`/api/erp/objects/${type}?include_deleted=${removed}`))]);
      if(current!==generation||state.page!=='erp'||session!==state.csrf)return;
      const metrics=result[0].metrics;items=result[1];projectTasks=result[2];rows=Object.fromEntries(Object.keys(types).map((type,i)=>[type,result[i+3]]));
      const cards=Object.entries(types).map(([type,label])=>`<section class="erp-object-card"><div class="panel-heading"><h3>${label}</h3><button data-erp="new" data-type="${type}">新增${label}</button></div><label>查找${label}<input data-erp-search="${type}" placeholder="按编码或名称查找"></label><div id="erp-list-${type}">${list(type)}</div></section>`).join('');
      const tasks=items.map(workCard).join('');
      const projectOptions=rows.project.filter(r=>!r.data.deleted&&r.data.status==='active').map(r=>`<option value="${esc(r.id)}">${esc(r.data.code)} · ${esc(r.data.name)}</option>`).join('');
      const projectTaskRows=projectTasks.map(projectTaskCard).join('');
      $('#content').innerHTML=`<section class="panel"><h2>工作项概览</h2><div class="erp-kpi-grid">${[['work_items','全部'],['open_work_items','待处理'],['waiting_approval','待审批'],['blocked','受阻']].map(([k,label])=>`<div><strong>${esc(metrics[k])}</strong><span>${label}</span></div>`).join('')}</div><p class="small muted">此处统计工作项。审批结果和报销登记请以原办理流程为准。</p></section><section class="panel section-gap"><div class="panel-heading"><h2>公共主数据</h2><label class="check"><input type="checkbox" data-erp-removed ${removed?'checked':''}>包含已移除记录</label></div><div class="erp-object-grid">${cards}</div></section><section class="panel section-gap"><div class="panel-heading"><h2>项目任务与工时</h2><div class="actions"><button data-erp="task-report">保存任务报告</button><button data-erp="task-reports">历史报告</button></div></div><p class="small muted">任务绑定当前项目版本，工时按任务日期边界登记；项目或任务修改保留历史，工时记录只追加不覆盖。</p><form id="erp-project-task-form"><div class="field-grid"><label>项目<select name="project_id" required><option value="">请选择项目</option>${projectOptions}</select></label>${field('任务名称','title','','required minlength="2" maxlength="160"')}${field('负责人','owner','','maxlength="120"')}${field('开始日期','start_date','','type="date"')}${field('截止日期','due_date','','type="date"')}${field('计划工时','planned_hours','0.00','type="number" min="0" step="0.01"') }<label class="span-all">任务说明<textarea name="description" maxlength="1000"></textarea></label></div>${testCheck}<button class="primary">建立项目任务</button></form>${projectTaskRows||'<p class="muted">暂无项目任务。</p>'}</section><section class="panel section-gap"><h2>新建工作项</h2><form id="erp-work-item-form"><div class="field-grid">${field('事项标题','title','','required minlength="2" maxlength="120"')}<label>所属职能<select name="domain">${Object.entries(domains).map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}</select></label><label>优先级<select name="priority">${Object.entries(priorities).map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}</select></label>${field('截止日期','due_date','','type="date"')}</div>${testCheck}<button class="primary">建立工作项</button></form></section><section class="panel section-gap"><h2>跨域工作项</h2><p class="small muted">可关联报销或采购原单，再关联同一原单的办理流程，查看归属、提醒、对话和报告。调整工作项状态不会批准原流程。</p>${tasks||'<p>暂无工作项。</p>'}</section>`;
    }catch(error){if(current===generation&&state.page==='erp'&&session===state.csrf)notice(error.message,true);}
  }
  function list(type,query=''){
    const matches=rows[type].filter(r=>{const profile=type==='supplier'?r.data.supplier_profile||{}:{};return (r.data.code+' '+r.data.name+' '+(profile.tax_id||'')+' '+(profile.bank_name||'')).toLocaleLowerCase().includes(query.toLocaleLowerCase());});
    return matches.map(r=>{const profile=type==='supplier'?r.data.supplier_profile||{}:{};return `<div class="erp-object-row"><div><strong>${esc(r.data.name)}</strong><p class="small muted">${esc(r.data.code)} · ${r.data.deleted?'已移除':r.data.status==='active'?'启用':'停用'}${type==='supplier'&&profile.tax_id?' · 税号 '+esc(profile.tax_id):''}</p></div><button data-erp="edit" data-type="${type}" data-id="${r.id}">${r.data.deleted?'查看历史':'查看与编辑'}</button></div>`;}).join('')||'<p class="muted">暂无符合条件的记录。</p>';
  }
  function history(data){
    const entries=(data.history||[]).slice().reverse().map(h=>{
      const original=h.before?.links?.business_source,source=original?.source_snapshot;
      return `<article><p>${esc(h.action)} · ${esc(h.actor)} · ${esc(new Date(h.at).toLocaleString('zh-CN'))}</p><p class="small muted">修改前：${esc(h.before?.code||'')} ${esc(h.before?.name||h.before?.title||'')} · ${esc(h.before?.description||h.before?.note||'')} · ${esc(h.before?.status==='active'?'启用':h.before?.status==='inactive'?'停用':states[h.before?.status]||'')}</p>${source?`<p>此前关联原单：${esc(businessKinds[source.kind])} · ${esc(source.code)} · ${esc(source.title)}；当时日期 ${esc(source.business_date||'未记录')}，当时金额 ${esc(source.amount)} 元。</p>`:''}${h.before?.link_reason?`<p>此前关联说明：${esc(h.before.link_reason)}</p>`:''}</article>`;
    }).join('');
    return `${data.link_reason?`<p class="small muted">最近关联说明：${esc(data.link_reason)} · ${esc(data.link_changed_by)} · ${esc(new Date(data.link_changed_at).toLocaleString('zh-CN'))}</p>`:''}<details class="section-gap"><summary>查看修改记录</summary>${entries||'<p>尚无修改记录。</p>'}</details>`;
  }
  async function objectForm(type,id){
    const ticket=++dialogRequest,session=state.csrf,dialog=state.dialogGeneration;
    const [row,parentRows]=await Promise.all([id?api(`/api/erp/objects/${type}/${id}`):Promise.resolve(null),parents[type]?api(`/api/erp/objects/${parents[type]}`):Promise.resolve([])]);
    if(ticket!==dialogRequest||session!==state.csrf||state.page!=='erp'||dialog!==state.dialogGeneration)return;
    const d=row?.data||{},locked=d.deleted===true,profile=d.supplier_profile||{};
    const supplierProfile=type==='supplier'?`<fieldset class="span-all"><legend>采购与应付档案</legend><div class="field-grid">${field('统一社会信用代码或税号','tax_id',profile.tax_id,'maxlength="64"')}${field('收款方地址','address',profile.address,'maxlength="240"')}${field('结算条款','payment_terms',profile.payment_terms,'maxlength="120" placeholder="例如：月结 30 天"')}${field('账期天数','payment_term_days',profile.payment_term_days||0,'type="number" min="0" max="365" step="1"')}${field('开户行','bank_name',profile.bank_name,'maxlength="120"')}${field('收款账户','bank_account',profile.bank_account,'maxlength="80"')}</div><p class="small muted">档案会随新采购、收货、应付和付款来源保存快照；账期天数用于应付到期日建议，保存发票时仍可按实际约定调整。修改供应商不会改写旧业务。</p></fieldset>`:'';
    openDialog(`${row?'查看与编辑':'新增'}${types[type]}`,`<form id="erp-object-form" data-type="${type}" data-id="${esc(id||'')}" data-version="${row?.version||''}"><fieldset ${locked?'disabled':''}><div class="field-grid">${field('编码','code',d.code,'required maxlength="60" pattern="[A-Za-z0-9][A-Za-z0-9_.-]*"')}${field('名称','name',d.name,'required minlength="2" maxlength="120"')}${field('负责人或归口人','owner',d.owner,'maxlength="120"')}${field('联系人','contact',d.contact,'maxlength="120"')}${parents[type]?`<label>${parentLabels[type]}<select name="parent_id"><option value="">暂不关联</option>${parentRows.filter(p=>p.id!==id).map(p=>`<option value="${p.id}" ${p.id===d.parent_id?'selected':''}>${esc(p.data.code)} · ${esc(p.data.name)}${p.data.status==='inactive'?'（停用）':''}</option>`).join('')}</select></label>`:''}<label>使用状态<select name="status"><option value="active" ${d.status!=='inactive'?'selected':''}>启用</option><option value="inactive" ${d.status==='inactive'?'selected':''}>停用</option></select></label>${field('开始日期','start_date',d.start_date,'type="date"')}${field('结束日期','end_date',d.end_date,'type="date"')}<label class="span-all">说明<textarea name="description" maxlength="500">${esc(d.description||'')}</textarea></label></div>${supplierProfile}${testCheck}${locked?'':'<button class="primary">保存</button>'}</fieldset></form>${row&&!locked?`<button data-erp="remove" data-type="${type}" data-id="${id}" data-version="${row.version}">移除记录</button>`:''}${history(d)}`);
  }
  async function projectTaskForm(id){
    const ticket=++dialogRequest,session=state.csrf,dialog=state.dialogGeneration;
    const row=await api(`/api/erp/project-tasks/${encodeURIComponent(id)}`);if(ticket!==dialogRequest||session!==state.csrf||state.page!=='erp'||dialog!==state.dialogGeneration)return;
    const d=row.data,project=rows.project.find(x=>x.id===d.project_id),projectVersion=project?.version||d.project_version;
    openDialog('编辑项目任务',`<form id="erp-project-task-form" data-id="${esc(row.id)}" data-version="${esc(row.version)}" data-project-id="${esc(d.project_id)}" data-project-version="${esc(d.project_version)}"><div class="field-grid"><label>项目<select name="project_id" disabled><option value="${esc(d.project_id)}" selected>${esc(d.project_code||d.project_id)} · ${esc(d.project_name||'')}</option></select></label>${field('任务名称','title',d.title,'required minlength="2" maxlength="160"')}${field('负责人','owner',d.owner||'','maxlength="120"')}${field('开始日期','start_date',d.start_date||'','type="date"')}${field('截止日期','due_date',d.due_date||'','type="date"')}${field('计划工时','planned_hours',d.planned_hours||'0.00','type="number" min="0" step="0.01"')}<label>任务状态<select name="status">${[['planned','计划中'],['in_progress','进行中'],['completed','已完成'],['cancelled','已取消']].map(([k,v])=>`<option value="${k}" ${d.status===k?'selected':''}>${v}</option>`).join('')}</select></label><label class="span-all">任务说明<textarea name="description" maxlength="1000">${esc(d.description||'')}</textarea></label><label class="span-all">修改原因<textarea name="reason" minlength="2" maxlength="500" required></textarea></label></div>${testCheck}<p class="small muted">项目来源版本：${esc(d.project_version)}；当前项目版本：${esc(projectVersion)}。如项目主数据已更新，保存会被拒绝并保留当前任务历史。</p><button class="primary">保存任务</button></form>${d.deleted?'':`<form id="erp-project-task-delete-form" data-id="${esc(row.id)}" data-version="${esc(row.version)}"><label>移除原因<textarea name="reason" minlength="2" maxlength="300" required></textarea></label>${testCheck}<button class="quiet">移除任务并保留历史</button></form>`}${history(d)}`);
  }
  async function linkForm(id){
    const row=work(id),ref=row.data.links?.workflow,source=row.data.links?.business_source;
    openDialog('关联办理流程',`<form id="erp-links-form" data-id="${id}" data-version="${row.version}"><p>${esc(row.data.title)}</p><label>流程所属职能<select name="domain" id="erp-link-domain">${Object.entries(domains).filter(([k])=>k!=='shared'&&(row.data.domain==='shared'||row.data.domain===k)&&(!source||source.domain===k)).map(([k,v])=>`<option value="${k}" ${k===(ref?.domain||row.data.domain)?'selected':''}>${v}</option>`).join('')}</select></label><label>选择办理流程<select name="case_id" id="erp-link-case" disabled><option value="">正在读取…</option></select></label><p>流程的提醒、对话和资料将使用同一条关联记录。清除关联会保留原流程和历史对话。已有原单关联时，只列出同一原单及版本的流程；若未列出，请先在原流程核对原单。</p><button class="primary" disabled>保存关联</button></form>${history(row.data)}`);
    await loadCases($('#erp-links-form'),ref?.case_id);
  }
  async function loadCases(form,selected=''){
    const domain=form.elements.domain.value,token=form._loadToken=(form._loadToken||0)+1,session=state.csrf;
    form.elements.case_id.disabled=true;form.querySelector('button').disabled=true;
    const cases=await api(`/api/workflows/${domain}/cases`);
    if(!form.isConnected||token!==form._loadToken||domain!==form.elements.domain.value||session!==state.csrf)return;
    const source=work(form.dataset.id).data.links?.business_source;
    const offered=source?cases.filter(c=>{const binding=c.data.binding;return binding&&binding.domain===source.domain&&binding.kind===source.kind&&binding.id===source.id&&binding.version===source.version;}):cases;
    form._caseOptions=new Set(offered.map(c=>c.id));
    form.elements.case_id.innerHTML='<option value="">不关联流程</option>'+offered.map(c=>`<option value="${esc(c.id)}" ${c.id===selected?'selected':''}>${esc(c.data.title)}</option>`).join('');
    if(selected&&!form._caseOptions.has(selected))form.elements.case_id.insertAdjacentHTML('beforeend',`<option value="${esc(selected)}" selected disabled>原关联需核对，请选择其他流程或明确解除</option>`);
    form.elements.case_id.disabled=false;form.querySelector('button').disabled=false;
  }
  async function navigate(mode,id){
    const session=state.csrf,nav=state.navigationGeneration,view=generation;
    const current=()=>state.page==='erp'&&session===state.csrf&&nav===state.navigationGeneration&&view===generation;
    const linked=await api(`/api/erp/work-items/${id}/links`,undefined,{},current);
    if(!current())return;
    if(mode==='business-open'||mode==='business-summary'){
      const business=linked.business;if(!business?.available)throw new Error(business?.message||'原单暂不可读取，请重新核对关联。');
      if(business.summary_query){
        if(mode==='business-open')await ErpAttributionUI.openSource(business.current.kind,business.current.id);
        else await ErpAttributionUI.summary(business.summary_query);
      }else{
        openDialog('关联业务原单',`<p><strong>${esc(business.current.label||businessKinds[business.current.kind]||business.current.kind)}</strong> · ${esc(business.current.code)} · ${esc(business.current.title)}</p><p>状态：${esc(businessStates[business.current.status]||business.current.status||'待核对')} · 来源版本：${esc(business.current.version)} · 日期：${esc(business.current.business_date||'未单列')}</p><p>${esc(business.current.amount_basis||'金额需在原职能页面核对')}：${esc(business.current.amount||'未单列')}${business.current.amount&&business.current.amount!=='未单列'?' 元':''}</p><p class="small muted">此类 ERP 原单不参与报销/采购归属汇总；请在对应职能页面核对完整明细、审批、原件与历史。</p>${business.detail_url?`<p><a href="${esc(business.detail_url)}" target="_blank" rel="noreferrer">打开原单接口</a></p>`:''}`,'erp-business-source');
      }
      return;
    }
    if(!linked.available)throw new Error(linked.message);
    const {domain,case_id}=linked.workflow;
    if(mode==='workflow')await WorkflowUI.openFromReminder(domain,case_id);
    if(mode==='reminder')await ReminderUI.openCase(domain,case_id);
    if(mode==='agent')await openAgentCase(domain,case_id);
    if(mode==='report'){
      const data=await api(`/api/workflows/${domain}/cases/${case_id}/export`,undefined,{},current);
      if(!current())return;
      const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
      const anchor=document.createElement('a');anchor.href=url;anchor.download=`事项资料-${case_id}.json`;anchor.click();setTimeout(()=>URL.revokeObjectURL(url),3000);
      notice('事项资料已下载，包含流程与核对依据。');
    }
  }
  document.addEventListener('click',async event=>{
    const b=event.target.closest('[data-erp]');if(!b)return;b.disabled=true;
    try{
      const mode=b.dataset.erp;
      if(mode==='refresh')await render();
      else if(mode==='new'||mode==='edit')await objectForm(b.dataset.type,b.dataset.id);
      else if(mode==='link')await linkForm(b.dataset.id);
      else if(mode==='business-link')await businessForm(b.dataset.id);
      else if(mode==='source-search')await loadSources(b.closest('form'));
      else if(mode==='source-more')await loadSources(b.closest('form'),true);
      else if(mode==='remove')openDialog('移除公共资料',`<form id="erp-delete-form" data-type="${esc(b.dataset.type)}" data-id="${esc(b.dataset.id)}" data-version="${esc(b.dataset.version)}"><p>移除后不再显示在默认列表，原记录和修改历史保留。有下级关联的资料需要先调整关联。</p><label>移除原因<textarea name="reason" required minlength="2" maxlength="300"></textarea></label>${testCheck}<button class="primary">确认移除</button></form>`);
      else if(mode==='status'){const r=work(b.dataset.id);openDialog('调整工作项状态',`<form id="erp-status-form" data-id="${r.id}" data-version="${r.version}"><p>${esc(r.data.title)}</p><label>工作项状态<select name="status">${Object.entries(states).map(([k,v])=>`<option value="${k}" ${k===r.data.status?'selected':''}>${v}</option>`).join('')}</select></label><label>说明<textarea name="note" maxlength="300">${esc(r.data.note||'')}</textarea></label><p>此操作只更新工作项，不代表原流程已审批或业务已办结。</p><button class="primary">保存状态</button></form>${history(r.data)}`);}
       else if(mode==='task-time'){const task=projectTasks.find(x=>x.id===b.dataset.id);if(!task)throw new Error('项目任务已变化，请刷新后重新选择。');openDialog('登记项目工时',`<form id="erp-project-time-form" data-id="${esc(task.id)}" data-version="${esc(task.version)}"><p>${esc(task.data.title)} · 当前已登记 ${esc(task.actual_hours||'0.00')} 小时</p>${field('工作日期','work_date','','type="date" required')}${field('工时','hours','0.50','type="number" min="0.01" step="0.01" required')}<label>工作说明<textarea name="description" minlength="2" maxlength="500" required></textarea></label>${testCheck}<button class="primary">保存工时</button></form>`);}
       else if(mode==='task-report')await projectTaskReportForm();
       else if(mode==='task-reports')await projectTaskReports();
      else if(mode==='task-edit')await projectTaskForm(b.dataset.id);
      else await navigate(mode,b.dataset.id);
    }catch(e){notice(e.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  document.addEventListener('input',e=>{
    const type=e.target.dataset.erpSearch;
    if(type)$('#erp-list-'+type).innerHTML=list(type,e.target.value);
    if(e.target.name==='source_query'&&e.target.form?.id==='erp-business-link-form'){
      const form=e.target.form;form._next=null;form.querySelector('button.primary').disabled=true;form.elements.source_id.disabled=true;
      form.querySelector('[data-erp="source-search"]').disabled=false;form.querySelector('[data-erp="source-more"]').hidden=true;
      $('#erp-business-source-state').textContent='查询条件已修改，请点击查询原单后再选择。';
    }
    const f=e.target.closest('form[id^="erp-"]');if(f)delete f._key;
  });
  document.addEventListener('change',async e=>{
    try{
      if(e.target.hasAttribute('data-erp-removed')){removed=e.target.checked;await render();}
      if(e.target.id==='erp-link-domain')await loadCases(e.target.form);
      if(e.target.id==='erp-business-kind'){e.target.form._candidate=null;e.target.form._options=new Map();e.target.form._next=null;await loadSources(e.target.form,false,'');}
      const f=e.target.closest('form[id^="erp-"]');if(f)delete f._key;
    }catch(error){notice(error.message,true);}
  });
  document.addEventListener('submit',async e=>{
    const form=e.target;if(!form.id.startsWith('erp-')||form.id.startsWith('erp-attribution-'))return;e.preventDefault();
    if(form._saving)return;
    const b=e.submitter;if(b)b.disabled=true;form._saving=true;
    const session=state.csrf,navigation=state.navigationGeneration,dialog=state.dialogGeneration,inDialog=!!form.closest('dialog');
    const current=()=>session===state.csrf&&state.page==='erp'&&form.isConnected&&navigation===state.navigationGeneration&&(!inDialog||($('#detail').open&&dialog===state.dialogGeneration));
    const data=Object.fromEntries(new FormData(form)),command={version:Number(form.dataset.version),key:key(form)};
    try{
      if(form.id==='erp-object-form'){
        const body={code:data.code,name:data.name,owner:data.owner,contact:data.contact,description:data.description,parent_id:data.parent_id||null,status:data.status,start_date:data.start_date||null,end_date:data.end_date||null,supplier_profile:form.dataset.type==='supplier'?{tax_id:data.tax_id||'',address:data.address||'',payment_terms:data.payment_terms||'',payment_term_days:Number(data.payment_term_days||0),bank_account:data.bank_account||'',bank_name:data.bank_name||''}:null,synthetic:synthetic(form),key:command.key};
        if(data.start_date&&data.end_date&&data.end_date<data.start_date)throw new Error('结束日期不能早于开始日期。');
        await api(`/api/erp/objects/${form.dataset.type}${form.dataset.id?'/'+form.dataset.id:''}`,{...body,...(form.dataset.id?{version:command.version}:{})});
      }else if(form.id==='erp-delete-form')await api(`/api/erp/objects/${form.dataset.type}/${form.dataset.id}/delete`,{...command,reason:data.reason,synthetic:synthetic(form)});
      else if(form.id==='erp-links-form'){
        const caseId=form.elements.case_id.value;
        if(caseId&&!form._caseOptions?.has(caseId))throw new Error('原流程需重新核对，请选择有效流程或明确解除关联。');
        await api(`/api/erp/work-items/${form.dataset.id}/links`,{...command,workflow:caseId?{domain:data.domain,case_id:caseId}:null});
      }
      else if(form.id==='erp-business-link-form'){
        const id=form.elements.source_id.value,source=id?form._options.get(id):null;
        if(id&&!source)throw new Error('所选原单尚未读取完整，请重新查询后选择，或明确解除关联。');
        const saved=await api(`/api/erp/work-items/${form.dataset.id}/links`,{...command,
          business_source:source?{kind:source.kind,id:source.id,version:source.version,source_fingerprint:source.source_fingerprint}:null,reason:data.reason});
        if(saved.superseded)throw new Error('本次关联已保存，但后来又有调整，请刷新工作项后核对。');
      }
      else if(form.id==='erp-status-form')await api(`/api/erp/work-items/${form.dataset.id}/status`,{...command,status:data.status,note:data.note});
      else if(form.id==='erp-work-item-form')await api('/api/erp/work-items',{title:data.title,domain:data.domain,priority:data.priority,due_date:data.due_date||null,source:'业务工作台',synthetic:synthetic(form),key:command.key});
      else if(form.id==='erp-project-task-form'){
        const project=rows.project.find(row=>row.id===data.project_id);if(!project&&!form.dataset.id)throw new Error('请选择当前启用的项目。');
        const body={project_id:data.project_id||form.dataset.projectId,project_version:form.dataset.projectVersion?Number(form.dataset.projectVersion):project.version,title:data.title,description:data.description,owner:data.owner,start_date:data.start_date||null,due_date:data.due_date||null,planned_hours:data.planned_hours||'0.00',synthetic:synthetic(form),key:command.key};
        if(form.dataset.id){body.version=command.version;body.status=data.status;body.reason=data.reason;await api(`/api/erp/project-tasks/${form.dataset.id}`,body);}else await api('/api/erp/project-tasks',body);
      }else if(form.id==='erp-project-time-form')await api(`/api/erp/project-tasks/${form.dataset.id}/time`,{task_version:Number(form.dataset.version),work_date:data.work_date,hours:data.hours,description:data.description,synthetic:synthetic(form),key:command.key});
      else if(form.id==='erp-project-task-delete-form')await api(`/api/erp/project-tasks/${form.dataset.id}/delete`,{version:command.version,reason:data.reason,synthetic:synthetic(form),key:command.key});
      else if(form.id==='erp-project-task-report-form')await api('/api/erp/project-task-reports',{project_id:data.project_id||null,date_from:data.date_from||null,date_to:data.date_to||null,include_cancelled:data.include_cancelled==='on',reason:data.reason,synthetic:synthetic(form),key:command.key});
      if(!current())return;
      if($('#detail').open)$('#detail').close();await render();if(session===state.csrf&&state.page==='erp')notice('记录已保存。');
    }catch(error){if(current())notice(error.message,true);}finally{form._saving=false;if(b?.isConnected)b.disabled=false;}
  });
  return {render};
})();
