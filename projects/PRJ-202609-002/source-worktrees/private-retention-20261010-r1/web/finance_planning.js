'use strict';
const FinancePlanningUI=(()=>{
  const base='/api/finance-operations/analysis';
  const categories={personnel:'人员相关',office:'办公行政',technology:'技术与软件',marketing:'市场推广',professional:'专业服务',procurement:'采购物品',other:'其他经营费用'};
  const s={period:new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'}).slice(0,7),report:null,entry:null,issue:null,commitment:null,renderGeneration:0};
  labels.planning='资金计划与费用分析';
  const button=(label,action,id='')=>`<button type="button" data-fp="${action}" data-id="${esc(id)}">${esc(label)}</button>`;
  const amount=value=>`${esc(value??'—')} 元`;
  const categorySelect=value=>`<select name="category" aria-label="费用类别" required><option value="">请选择类别</option>${Object.entries(categories).map(([id,label])=>`<option value="${id}"${value===id?' selected':''}>${label}</option>`).join('')}</select>`;
  const lineRow=(row={},budget=false)=>`<div class="fp-line" data-fp-line><label>费用类别${categorySelect(row.category)}</label><label>项目或用途归属<input name="cost_center" aria-label="项目或用途归属" minlength="2" maxlength="80" required value="${esc(row.cost_center||'')}"></label><label>${budget?'计划支出':'归类金额'}（元）<input name="amount" aria-label="${budget?'计划支出':'归类金额'}（元）" type="number" min="${budget?'0':'0.01'}" step="0.01" required value="${esc(row.amount||'')}"></label>${button('移除这行','remove-line')}</div>`;
  function readLines(form){return [...form.querySelectorAll('[data-fp-line]')].map(row=>Object.fromEntries(['category','cost_center','amount'].map(name=>[name,row.querySelector(`[name="${name}"]`).value])));}
  function issueCard(issue){
    const planDifference=Boolean(issue.issue_id);
    const detail=planDifference?`${esc(categories[issue.category]||'费用')} · ${esc(issue.cost_center)} · 差额 ${amount(issue.amount)}`:`金额 ${amount(issue.amount)}`;
    const c=issue.case||{};
    const result=issue.case_status==='stale'?'<p class="small danger">此前的处理记录已过期，请重新核对最新计划和收付款。</p>':issue.case_status==='closed'?`<p class="small muted">${esc(c.actor||'本人')} 已记录处理结果；计划和收付款未因此改变。${c.owner?`负责人：${esc(c.owner)}。`:''}${c.verified_at?` 已于 ${esc(c.verified_at.slice(0,10))} 完成整改后复核。`:''}</p>`:c.owner?`<p class="small muted">处理中负责人：${esc(c.owner)}。${c.corrective_action?` 整改措施已登记。`:''}</p>`:'';
    const followup=causeSummary(c);
    const primary=issue.entry_id?button(issue.kind==='source_changed'?'核对收付款':'核对资金性质与归属',issue.kind==='source_changed'?'cash':'classify',issue.entry_id):
      button(issue.case_status==='closed'?'重新打开核对':'核对并记录处理',issue.case_status==='closed'?'issue-reopen':'issue-accept',issue.issue_id);
    const verify=(!issue.entry_id&&issue.case_status==='open'&&c.corrective_action&&c.evidence_note)?button('登记整改复核','issue-verify',issue.issue_id):'';
    const actions=verify?`<div class="actions">${primary}${verify}</div>`:primary;
    return `<article class="record fp-record"><div class="record-main"><p class="record-title">${esc(issue.message)}</p><p class="small muted">${detail}</p>${result}${followup}</div>${actions}</article>`;
  }
  function causeSummary(c){
    if(!c||(!c.cause&&!c.corrective_action&&!c.evidence_note&&!c.verification_note))return '';
    return `<details class="section-gap"><summary>查看处理与依据</summary>${c.cause?`<p class="small muted">原因：${esc(c.cause)}</p>`:''}${c.corrective_action?`<p class="small muted">整改措施：${esc(c.corrective_action)}</p>`:''}${c.evidence_note?`<p class="small muted">补充依据：${esc(c.evidence_note)}</p>`:''}${c.verification_note?`<p class="small muted">复核说明：${esc(c.verification_note)}</p>`:''}</details>`;
  }
  function issueForm(identifier,action){
    const issue=s.report.issues.find(row=>row.issue_id===identifier);
    if(!issue)throw new Error('这项差异已变化，请刷新本月情况。');
    s.issue=issue;
    const reopening=action==='issue-reopen';
    const verifying=action==='issue-verify';
    const caseData=issue.case||{};
    const history=issue.case?[...issue.case.history,{at:issue.case.at,actor:issue.case.actor,note:issue.case.note,status:caseData.status}]:[];
    const mode=verifying?'verify':reopening?'reopen':'accept';
    const title=verifying?'登记整改后复核':reopening?'重新打开计划差异':'核对计划差异';
    const fields=verifying?`<label>复核负责人<input name="owner" minlength="2" maxlength="120" required value="${esc(caseData.owner||'')}"></label><label>整改措施<textarea name="corrective_action" minlength="8" maxlength="1000" required>${esc(caseData.corrective_action||'')}</textarea></label><label>补充依据<textarea name="evidence_note" minlength="2" maxlength="1000" required>${esc(caseData.evidence_note||'')}</textarea></label>`:reopening?'':`<label>处理负责人<input name="owner" minlength="2" maxlength="120" required value="${esc(caseData.owner||'')}"></label><label>差异原因<textarea name="cause" minlength="8" maxlength="1000" required>${esc(caseData.cause||'')}</textarea></label><label>整改措施<textarea name="corrective_action" minlength="8" maxlength="1000" required>${esc(caseData.corrective_action||'')}</textarea></label><label>补充依据<textarea name="evidence_note" minlength="2" maxlength="1000" required>${esc(caseData.evidence_note||'')}</textarea></label>`;
    const note=verifying?'整改后复核说明':reopening?'重新核对原因':'处理依据与说明';
    const noteField=verifying?'':`<label>${note}<textarea name="note" minlength="8" maxlength="1000" required>${esc(caseData.note||'')}</textarea></label>`;
    openDialog(title,`<form id="fp-issue-form" data-issue-action="${mode}"><p class="note-block">${esc(categories[issue.category]||'费用')} · ${esc(issue.cost_center)}，差额 ${amount(issue.amount)}。${verifying?'请确认整改措施已落实，并对照当前计划和收付款留下复核说明。':reopening?'重新打开后需要再次处理；不会修改计划或收付款。':'记录你已核对并接受这项差异；不会批准付款、修改计划或消除原始记录。'}</p>${issue.case_status==='stale'?'<p class="danger">此前的处理结果已过期，请对照当前记录重新判断。</p>':''}${fields}${verifying?`<label>${note}<textarea name="verification_note" minlength="8" maxlength="1000" required></textarea></label>`:noteField}${confirmCheck}<button class="primary">${verifying?'保存整改复核':reopening?'重新打开':'记录已核对结果'}</button>${history.length?`<details class="section-gap"><summary>查看处理历史</summary>${history.map(row=>`<p class="small muted">${row.at?esc(row.at.slice(0,10)):''} · ${esc(row.actor||'')}：${esc(row.note||'')}</p>`).join('')}</details>`:''}</form>`);
  }
  function commitmentSection(c,warnings){
    const kinds={purchase:'采购订单',payable:'已确认应付',reimbursement:'已批准报销'};
    const budgetStatus={current:'已归属预算',unassigned:'预算归属待填写',stale:'原预算归属需重核',released:'预算归属已释放',settled:'已无待付款',source_review:'来源需先核对'};
    const rows=c.items.filter(row=>row.status==='needs_review'||Number(row.remaining)>0);
    return `<section class="panel section-gap"><div class="panel-heading"><h2>当前待付款与预算占用</h2><span>${rows.length} 项</span></div><div class="wf-review-grid"><div><span>可核对的未付款合计</span><strong>${amount(c.total)}</strong><small>同一采购及其应付只算一次</small></div><div><span>本月到期未付</span><strong>${amount(c.due_in_month)}</strong><small>不含此前已到期 ${amount(c.overdue)}</small></div><div><span>采购付款日待确定</span><strong>${amount(c.undated_purchase)}</strong><small>订单到货日不是付款日</small></div></div><p class="small muted">${esc(c.data_boundary)}预算归属由本人填写；只有已批准的月度计划才计入预算占用。释放预算归属不结清原单，也不执行付款。</p>${c.needs_review_count?`<p class="note-block danger">${c.needs_review_count} 项依据需要核对，未计入上方合计。请打开原单处理。</p>`:''}${c.budget_unassigned_count||c.budget_stale_count||c.budget_released_count?`<p class="note-block">${c.budget_unassigned_count} 项待填写预算归属，${c.budget_stale_count} 项旧归属需重核，${c.budget_released_count||0} 项已释放；这些金额暂不计入预算占用。</p>`:''}${warnings.length?`<div class="note-block danger"><p>${warnings.length} 项预算归属的“已发生＋当前待付”超过本月计划，仅作预警，不会自动批准或阻止原业务：</p>${warnings.map(row=>`<p>${esc(categories[row.category])} · ${esc(row.cost_center)} 超出 ${amount(row.amount)}</p>`).join('')}</div>`:''}${rows.map(row=>`<article class="record fp-record"><div class="record-main"><p class="record-title">${esc(kinds[row.kind])} · ${esc(row.title)}</p><p class="small muted">${esc(row.party)} · ${row.status==='needs_review'?'金额待核对':'未付 '+amount(row.remaining)}${row.kind==='purchase'&&row.delivery_due?' · 约定到货 '+esc(row.delivery_due):''}</p><p class="small muted">${esc(budgetStatus[row.budget_status])}${row.budget_assignment?' · 归属月份 '+esc(row.budget_assignment.data.period):''}</p>${row.budget_assignment?.data?.release?`<p class="small muted">释放说明：${esc(row.budget_assignment.data.release.reason)}</p>`:''}${row.schedule.length?`<p class="small muted">未结到期：${row.schedule.map(term=>`${esc(term.due)} ${amount(term.remaining)}`).join('；')}</p>`:''}${row.message?`<p class="danger">${esc(row.message)}</p>`:''}</div><div class="actions">${row.status==='current'?button(row.budget_status==='unassigned'||row.budget_status==='released'?'填写预算归属':'核对预算归属','commitment-budget',row.kind+':'+row.id):''}${row.status==='current'&&row.budget_status==='current'?button('释放预算归属','commitment-release',row.kind+':'+row.id):''}${button('打开原单核对','commitment-'+row.kind,row.id)}</div></article>`).join('')||'<p>当前没有已下单未结采购、已确认应付或已批准未结报销。</p>'}${c.linked_purchase_payables.length?`<details class="section-gap"><summary>查看已并入采购的应付（${c.linked_purchase_payables.length} 项）</summary><p class="small muted">这些应付的金额由对应采购订单统一计入，不重复相加。</p>${c.linked_purchase_payables.map(row=>`<p>${esc(row.title)} ${button('查看应付分期','commitment-payable',row.id)}</p>`).join('')}</details>`:''}</section>`;
  }
  function commitmentBudgetForm(identifier){
    const row=s.report.commitments.items.find(item=>item.kind+':'+item.id===identifier);
    if(!row||row.status!=='current'||Number(row.remaining)<=0)throw new Error('这项待付款已变化，请刷新后重新核对。');
    s.commitment=row;
    const assignment=row.budget_assignment?.data;
    openDialog('核对待付款预算归属',`<form id="fp-commitment-form"><p class="note-block">${esc(row.title)}，当前未付 ${amount(row.remaining)}。请把未付金额全部归入一个已批准的计划月份，可拆分费用类别和项目。到期日不会据此改变；这不是采购或付款批准。</p>${row.budget_status==='stale'?'<p class="danger">来源或月度计划已变化，旧归属未计入占用。请重新核对后保存。</p>':''}${row.budget_status==='released'?'<p class="note-block">此前预算归属已释放；重新保存会恢复当前预算占用，并保留释放历史。</p>':''}<label>归属月份<input name="period" type="month" min="2000-01" max="2099-12" required value="${esc(assignment?.period||s.period)}"></label><p class="small muted">所选月份必须先有已批准资金计划，下面的费用类别和项目必须在该计划中。</p><div id="fp-lines">${(assignment?.lines?.length?assignment.lines:[{amount:row.remaining}]).map(x=>lineRow(x)).join('')}</div>${button('增加一行','add-line')}<label>归属依据与说明<textarea name="note" minlength="8" maxlength="1000" required>${esc(assignment?.note||'')}</textarea></label>${confirmCheck}<button class="primary">保存预算归属</button>${assignment?.history?.length?`<details class="section-gap"><summary>查看修改历史</summary>${assignment.history.map(h=>`<p class="small muted">${h.at?esc(h.at.slice(0,10)):''} · ${esc(h.actor||'')}：原归属月份 ${esc(h.period||'')}，${esc(h.note||'')}${h.status==='released'?'（曾释放）':''}</p>`).join('')}</details>`:''}</form>`);
  }
  function commitmentReleaseForm(identifier){
    const row=s.report.commitments.items.find(item=>item.kind+':'+item.id===identifier);
    const assignment=row?.budget_assignment;
    if(!row||row.status!=='current'||row.budget_status!=='current'||!assignment)throw new Error('这项预算归属已变化，请刷新后重新核对。');
    s.commitment=row;
    openDialog('释放预算归属',`<form id="fp-commitment-release-form"><p class="note-block">${esc(row.title)} 当前归属 ${esc(assignment.data.period)}，金额 ${amount(row.remaining)}。释放只移除本月预算占用，不会取消采购、应付或报销，也不会执行付款；原归属和本次说明会保留。</p><label>释放原因<textarea name="reason" minlength="8" maxlength="1000" required></textarea></label>${confirmCheck}<button class="primary">确认释放预算归属</button></form>`);
  }
  function budgetUsageSection(report){
    if(!report.plan)return '';
    return `<section class="panel section-gap"><div class="panel-heading"><h2>本月预算使用</h2><span>${report.breakdown.length} 项</span></div><p class="small muted">已发生取已确认且已归类的收付款；当前待付只算来源有效、由本人归属到本月的余额。两者相加是预算占用视图，不是银行余额或本月必付金额。</p>${report.breakdown.map(row=>`<article class="record fp-record"><div class="record-main"><p class="record-title">${esc(row.category_label)} · ${esc(row.cost_center)}</p><p class="small muted">计划 ${amount(row.planned)} · 已发生 ${amount(row.actual)} · 当前待付占用 ${amount(row.committed)} · 合计 ${amount(row.projected_use)}${row.available_after_commitment!==null?' · 扣除后剩余 '+amount(row.available_after_commitment):''}</p></div>${row.commitment_ids.length?button('查看首笔待付款','commitment-focus',row.commitment_ids[0]):''}</article>`).join('')||'<p>月度计划尚无经营费用明细。</p>'}</section>`;
  }
  function trendStart(period){
    const [year,month]=period.split('-').map(Number),index=year*12+month-1-5;
    return `${String(Math.floor(index/12)).padStart(4,'0')}-${String(index%12+1).padStart(2,'0')}`;
  }
  function metricsSection(metrics){
    if(!metrics||!metrics.rows)return '';
    const totals=metrics.totals||{};
    const rows=metrics.rows||[];
    return `<section class="panel section-gap"><div class="panel-heading"><h2>近六个月经营指标</h2><span>${esc(metrics.start_period||'')} 至 ${esc(metrics.end_period||'')}</span></div><div class="wf-review-grid"><div><span>累计净支出</span><strong>${amount(totals.net_outflow)}</strong><small>付款减收到退款</small></div><div><span>经营归属净支出</span><strong>${amount(totals.operating_net_outflow)}</strong><small>本人确认的经营费用</small></div><div><span>未分类/待核对</span><strong>${amount(totals.unclassified_net_outflow)}</strong><small>不能按空值理解为零</small></div></div><p class="small muted">${esc(metrics.data_boundary||'这是现金管理趋势，不是会计利润或税务结论。')}</p><div class="fp-entries">${rows.map(row=>`<article class="record fp-record"><div class="record-main"><p class="record-title">${esc(row.period)} · 净支出 ${amount(row.actual?.net_outflow)}</p><p class="small muted">经营归属 ${amount(row.operating_net_outflow)} · 非经营 ${amount(row.non_operating_net_outflow)} · 未分类 ${amount(row.unclassified_net_outflow)} · 异常 ${esc(row.issue_count??0)} 项 · 打开 ${esc(row.open_issue_count??0)} 项</p>${row.top_categories?.length?`<p class="small muted">主要类别：${row.top_categories.slice(0,3).map(item=>`${esc(item.category_label||item.category)} ${amount(item.actual)}`).join('；')}</p>`:'<p class="small muted">本月没有可展示的经营费用类别。</p>'}</div></article>`).join('')}</div></section>`;
  }
  async function render(){
    const generation=++s.renderGeneration,period=s.period,csrf=state.csrf,navigation=state.navigationGeneration;
    const current=()=>state.page==='planning'&&s.renderGeneration===generation&&s.period===period&&state.csrf===csrf&&state.navigationGeneration===navigation;
    heading('资金计划与费用分析','查看实际收支、本人归类和月度计划的差异；金额可回查到收付款原件。','<button data-page="finance">返回财务票据</button>');
    $('#content').innerHTML='<section class="panel">正在读取本月记录…</section>';
    try{
      const report=await api(base+'/overview?period='+encodeURIComponent(period),undefined,{},current);
      if(!current()||!report)return;
      let metrics=null;
      try{metrics=await api(`${base}/metrics?start_period=${encodeURIComponent(trendStart(period))}&end_period=${encodeURIComponent(period)}`,undefined,{},current);}catch(_error){/* overview remains usable when trend projection is unavailable */}
      if(!current())return;
      s.report=report;
      const a=report.actual,p=report.plan?.data,v=report.variance;
      const approval=p?.approval||{status:'draft'};
      const approvalLabel={draft:'待批准',approved:'已批准',reopened:'已重新打开'}[approval.status]||'待批准';
      const planActions=p?button('修改本月计划','plan'):button('建立本月计划','plan');
      const approvalAction=p?(approval.status==='approved'?button('重新打开批准','reopen-plan'):button('批准本月计划','approve-plan')):'';
      const pending=report.issues.filter(issue=>issue.case_status!=='closed');
      const closed=report.issues.filter(issue=>issue.case_status==='closed');
      $('#content').innerHTML=`<section class="panel"><div class="panel-heading"><h2>本月资金情况</h2><label class="fp-period">月份<input id="fp-period" type="month" value="${esc(s.period)}" min="2000-01" max="2099-12"></label></div><div class="wf-review-grid"><div><span>实际净流入</span><strong>${amount(a.net_inflow)}</strong><small>收款减退还收款</small></div><div><span>实际净流出</span><strong>${amount(a.net_outflow)}</strong><small>付款减收到退款</small></div><div><span>净现金流</span><strong>${amount(a.net_cashflow)}</strong><small>不含期初余额</small></div></div><p class="small muted">${esc(report.data_boundary)}</p><div class="actions">${planActions}${approvalAction}</div>${p?`<p class="section-gap">计划状态：${esc(approvalLabel)}。计划流入 ${amount(p.planned_inflow)}；计划总支出 ${amount(p.planned_outflow)}（其中未细分至经营费用的支出计划 ${amount(report.planned_other_outflow)}）。与实际相比：流入差 ${amount(v.inflow)}，支出剩余 ${amount(v.outflow)}，净现金流差 ${amount(v.net_cashflow)}。</p><details><summary>查看计划说明与修改历史</summary><p>${esc(p.note)}</p>${approval.status==='approved'?`<p>批准依据：${esc(approval.reference||'未填写')} · ${esc(approval.actor||'本人')}</p>`:''}${report.plan.data.history.map(h=>`<p>${h.at?esc(h.at.slice(0,10)):''} · ${esc(h.actor||'')}：原计划支出 ${amount(h.planned_outflow)}，${esc(h.note||'')}</p>`).join('')}</details>`:'<p class="note-block section-gap">尚未建立本月计划。先填入自己预计的收入和支出，再对照实际收付款。</p>'}</section><section class="panel section-gap"><div class="panel-heading"><h2>需要核对</h2><span>${pending.length} 项</span></div>${pending.map(issue=>issueCard(issue)).join('')||'<p>当前没有需要补齐的归类或计划差异。</p>'}</section>${closed.length?'<section class="panel section-gap"><div class="panel-heading"><h2>已核对的计划差异</h2><span>'+closed.length+' 项</span></div>'+closed.map(issue=>issueCard(issue)).join('')+'</section>':''}<section class="panel section-gap"><div class="panel-heading"><h2>经营费用类别与归属</h2><span>${report.breakdown.length} 项</span></div>${report.breakdown.map(row=>`<article class="record fp-record"><div class="record-main"><p class="record-title">${esc(row.category_label)} · ${esc(row.cost_center)}</p><p class="small muted">实际净支出 ${amount(row.actual)}（付款 ${amount(row.gross)}，退款 ${amount(row.refund)}） · 计划 ${amount(row.planned)}${row.difference!==null?` · 计划剩余 ${amount(row.difference)}`:''}</p><p class="small muted">${row.entry_ids.length} 笔已归类资金</p></div>${row.entry_ids.length?button('查看首笔来源','cash',row.entry_ids[0]):''}</article>`).join('')||'<p>目前没有经营费用归类。先核对付款性质，再补齐费用归属。</p>'}</section><section class="panel section-gap"><div class="panel-heading"><h2>本月已确认收付款</h2><span>${report.entries.length} 笔</span></div><div class="fp-entries">${report.entries.map(row=>`<article class="record fp-record"><div class="record-main"><p class="record-title">${esc(row.party)} · ${amount(row.amount)} · ${esc({payment:'付款',refund_in:'收到退款',receipt:'收款',refund_out:'退还收款'}[row.direction])}</p><p class="small muted">${esc(row.occurred_on)} · ${esc(row.reference)} · ${esc({current:'经营费用已归类',non_operating:'已确认为非经营资金流出',missing:'资金性质待确认',stale:'归类需重核',source_changed:'凭据需重核',not_applicable:'不属于支出归类'}[row.classification])}</p></div><div class="actions">${['payment','refund_in'].includes(row.direction)&&row.classification!=='source_changed'?button(row.classification==='missing'?'核对资金性质':'调整资金归类','classify',row.id):''}${button('核对原件','cash',row.id)}</div></article>`).join('')||'<p>本月还没有已确认的收付款。</p>'}</div></section>`;
      const first=$('#content').querySelector('section.panel');
      first.insertAdjacentHTML('afterend',commitmentSection(report.commitments,report.budget_warnings)+budgetUsageSection(report));
      first.insertAdjacentHTML('afterend',metricsSection(metrics));
      if(typeof FinanceForecastUI!=='undefined')await FinanceForecastUI.renderInto(first,period);
      if(!current())return;
      const cashSection=[...$('#content').querySelectorAll('section.panel')].find(section=>section.querySelector('h2')?.textContent==='经营费用类别与归属');
      if(cashSection){cashSection.querySelector('h2').textContent='已付经营费用归属';cashSection.querySelectorAll('p.small').forEach(p=>{p.textContent=p.textContent.replace('计划剩余','仅扣已付后剩余');});}
    }catch(error){if(current()){notice(error.message,true);$('#content').innerHTML='<section class="panel">暂时无法读取本月情况，请稍后重试。</section>';}}
  }
  function planForm(){
    const row=s.report.plan,p=row?.data;
    openDialog(p?'修改月度资金计划':'建立月度资金计划',`<form id="fp-plan-form"><p class="note-block">这是本人填写的资金计划，不会自动记账或付款。下方经营费用预算明细不能超过计划总支出。</p><div class="field-grid"><label>计划流入（元）<input name="planned_inflow" type="number" min="0" step="0.01" required value="${esc(p?.planned_inflow??'0')}"></label><label>计划总支出（元）<input name="planned_outflow" type="number" min="0" step="0.01" required value="${esc(p?.planned_outflow??'0')}"></label></div><h3>经营费用预算归属</h3><div id="fp-lines">${(p?.lines||[]).map(x=>lineRow(x,true)).join('')}</div>${button('增加一行','add-line')}<label>计划依据与说明<textarea name="note" minlength="2" maxlength="1000" required>${esc(p?.note||'')}</textarea></label>${confirmCheck}<button class="primary">保存本月计划</button></form>`);
  }
  function planApprovalForm(){
    const plan=s.report.plan;
    if(!plan||plan.data.approval?.status==='approved')throw new Error('这份月度计划当前不需要批准，请刷新后查看。');
    openDialog('批准月度资金计划',`<form id="fp-plan-approval-form"><p class="note-block">批准表示你已逐项核对本月计划；它只开放预算归属视图，不批准采购、报销或付款，也不生成会计凭证。</p><label>批准依据或编号<input name="approval_reference" minlength="2" maxlength="300" required></label><label>批准说明<textarea name="note" minlength="8" maxlength="1000" required></textarea></label>${confirmCheck}<button class="primary">确认批准月度计划</button></form>`);
  }
  function planReopenForm(){
    const plan=s.report.plan;
    if(!plan||plan.data.approval?.status!=='approved')throw new Error('这份月度计划当前没有已批准状态。');
    openDialog('重新打开月度计划',`<form id="fp-plan-reopen-form"><p class="note-block">重新打开会让该月预算归属暂时退出占用，直到计划再次批准；原计划、批准记录和预算归属历史都会保留。</p><label>重新打开原因<textarea name="note" minlength="8" maxlength="1000" required></textarea></label>${confirmCheck}<button class="primary">确认重新打开</button></form>`);
  }
  async function classifyForm(identifier){
    const detail=await api(base+'/entries/'+identifier);s.entry=detail;
    const cash=detail.entry.data.facts,tag=detail.attribution?.data;
    const kind=tag?.kind||'operating';
    openDialog('核对资金性质与费用归属',`<form id="fp-classify-form"><p class="note-block">${esc(cash.party)} · ${esc(cash.reference)} · ${amount(cash.amount)}。先判断是否属于经营费用；归类不改变银行记录。</p>${tag&&!detail.attribution_current?'<p class="danger">原归类依据已变化，请对照收付款重新核对后保存。</p>':''}${cash.direction==='refund_in'?`<p>这是原付款的退款，资金性质须与原付款一致。${detail.parent_attribution?`原付款性质：${detail.parent_attribution.data.kind==='non_operating'?'非经营资金流出':detail.parent_attribution.data.lines.map(x=>`${esc(categories[x.category])} / ${esc(x.cost_center)} ${amount(x.amount)}`).join('；')}`:'请先核对原付款归类。'}</p>`:''}<label>资金性质<select id="fp-kind" name="kind" required><option value="operating"${kind==='operating'?' selected':''}>经营费用</option><option value="non_operating"${kind==='non_operating'?' selected':''}>非经营资金流出</option></select></label><div id="fp-lines" ${kind==='non_operating'?'hidden':''}>${(tag?.lines?.length?tag.lines:[{'amount':cash.amount}]).map(x=>lineRow(x)).join('')}</div><div id="fp-add-wrap" ${kind==='non_operating'?'hidden':''}>${button('增加一行','add-line')}</div><label>判断依据与说明<textarea name="note" minlength="2" maxlength="1000" required>${esc(tag?.note||'')}</textarea></label>${confirmCheck}<button class="primary">保存资金归类</button></form>`);
    setKind(kind);
  }
  function setKind(kind){
    const hidden=kind==='non_operating';
    $('#fp-lines').hidden=hidden;$('#fp-add-wrap').hidden=hidden;
    $('#fp-lines').querySelectorAll('input,select').forEach(control=>{control.disabled=hidden;});
  }
  document.addEventListener('change',event=>{
    if(event.target.id==='fp-period'){
      if(!/^20\d\d-(0[1-9]|1[0-2])$/.test(event.target.value)){
        notice('请选择有效月份。',true);
        event.target.value=s.period;
        return;
      }
      s.period=event.target.value;
      render();
    }
    if(event.target.id==='fp-kind'){
      setKind(event.target.value);
    }
  });
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-fp]');if(!target)return;
    const action=target.dataset.fp;
    if(action==='remove-line'){
      const form=target.closest('form');
      target.closest('[data-fp-line]').remove();
      if(form)delete form._key;
      return;
    }
    if(action==='add-line'){
      const form=target.closest('form');
      const limit=form.id==='fp-plan-form'?60:20;
      if(form.querySelectorAll('[data-fp-line]').length>=limit){notice(`一次最多填写 ${limit} 行，请先合并相同归属。`,true);return;}
      form.querySelector('#fp-lines').insertAdjacentHTML('beforeend',lineRow({},form.id==='fp-plan-form'));
      delete form._key;
      return;
    }
    target.disabled=true;
    try{
      if(action==='plan')planForm();
      if(action==='approve-plan')planApprovalForm();
      if(action==='reopen-plan')planReopenForm();
      if(action==='classify')await classifyForm(target.dataset.id);
      if(action==='commitment-budget')commitmentBudgetForm(target.dataset.id);
      if(action==='commitment-release')commitmentReleaseForm(target.dataset.id);
      if(action==='commitment-focus')document.querySelector(`[data-fp="commitment-budget"][data-id$=":${CSS.escape(target.dataset.id)}"]`)?.scrollIntoView({behavior:'smooth',block:'center'});
      if(action==='cash')await CashUI.open(target.dataset.id);
      if(action==='commitment-purchase'){state.page='admin';await refresh();await PurchaseUI.open(target.dataset.id);}
      if(action==='commitment-payable')await ObligationUI.openFromReminder(target.dataset.id);
      if(action==='commitment-reimbursement')await ReimbursementUI.openFromReminder(target.dataset.id);
      if(action==='issue-accept'||action==='issue-reopen'||action==='issue-verify')issueForm(target.dataset.id,action);
    }catch(error){notice(error.message,true);}finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['fp-plan-form','fp-plan-approval-form','fp-plan-reopen-form','fp-classify-form','fp-issue-form','fp-commitment-form','fp-commitment-release-form'].includes(form.id))return;
    event.preventDefault();const submit=event.submitter;submit.disabled=true;form._key ||= crypto.randomUUID();
    try{
      const fd=new FormData(form);
      if(form.id==='fp-plan-form'){
        const lines=readLines(form);
        await api(base+'/plans/'+encodeURIComponent(s.period),{
          key:form._key,version:s.report.plan?.version||0,planned_inflow:fd.get('planned_inflow'),
          planned_outflow:fd.get('planned_outflow'),lines,note:fd.get('note'),confirmed:fd.has('confirmed'),synthetic:!realData});
        notice('月度计划已保存，请对照实际收付款。');
      }else if(form.id==='fp-plan-approval-form'){
        const current=s.report.plan;
        if(!current)throw new Error('请先建立该月资金计划。');
        await api(base+'/plans/'+encodeURIComponent(s.period)+'/approve',{
          key:form._key,version:current.version,approval_reference:fd.get('approval_reference'),
          note:fd.get('note'),confirmed:fd.has('confirmed'),synthetic:!realData});
        notice('月度计划已批准；现在可以登记待付款预算归属。');
      }else if(form.id==='fp-plan-reopen-form'){
        const current=s.report.plan;
        if(!current)throw new Error('请先建立该月资金计划。');
        await api(base+'/plans/'+encodeURIComponent(s.period)+'/reopen',{
          key:form._key,version:current.version,note:fd.get('note'),
          confirmed:fd.has('confirmed'),synthetic:!realData});
        notice('月度计划已重新打开，相关预算占用暂不计入。');
      }else if(form.id==='fp-commitment-form'){
        const row=s.commitment;
        if(!row)throw new Error('这项待付款已变化，请刷新后重新核对。');
        await api(`${base}/commitments/${row.kind}/${row.id}/budget/${encodeURIComponent(fd.get('period'))}`,{
          key:form._key,version:row.budget_assignment?.version||0,
          source_fingerprint:row.fingerprint,lines:readLines(form),note:fd.get('note'),
          confirmed:fd.has('confirmed'),synthetic:!realData});
        notice('待付款预算归属已保存，请核对本月占用和超计划提示。');
      }else if(form.id==='fp-commitment-release-form'){
        const row=s.commitment,assignment=row?.budget_assignment;
        if(!row||!assignment)throw new Error('这项预算归属已变化，请刷新后重新核对。');
        await api(`${base}/commitments/${row.kind}/${row.id}/budget/${encodeURIComponent(assignment.data.period)}/release`,{
          key:form._key,version:assignment.version,source_fingerprint:row.fingerprint,
          reason:fd.get('reason'),confirmed:fd.has('confirmed'),synthetic:!realData});
        notice('预算归属已释放，原单和释放历史仍保留。');
      }else if(form.id==='fp-classify-form'){
        const detail=s.entry;
        const lines=fd.get('kind')==='non_operating'?[]:readLines(form);
        await api(base+'/entries/'+detail.entry.id+'/classify',{
          key:form._key,version:detail.attribution?.version||0,entry_version:detail.entry.version,
          source_fingerprint:detail.fingerprint,kind:fd.get('kind'),lines,note:fd.get('note'),confirmed:fd.has('confirmed'),synthetic:!realData});
        notice('资金归类已保存，月度汇总已更新。');
      }else{
        const issue=s.issue,lifecycle=form.dataset.issueAction;
        const reopening=lifecycle==='reopen',verifying=lifecycle==='verify';
        if(!issue)throw new Error('这项差异已变化，请刷新本月情况。');
        const lifecycleNote=verifying?fd.get('verification_note'):fd.get('note');
        await api(`${base}/issues/${encodeURIComponent(s.period)}/${issue.issue_id}/decision`,{
          key:form._key,version:issue.case?.version||0,
          issue_fingerprint:issue.issue_fingerprint,action:lifecycle,note:lifecycleNote,
          owner:fd.get('owner')||'',cause:fd.get('cause')||'',
          corrective_action:fd.get('corrective_action')||'',evidence_note:fd.get('evidence_note')||'',
          verification_note:fd.get('verification_note')||'',confirmed:fd.has('confirmed'),synthetic:!realData});
        notice(reopening?'差异已重新打开，请继续核对。':verifying?'整改复核已记录；计划与收付款未改变。':'处理结果已记录；计划与收付款未改变。');
      }
      $('#detail').close();await render();
    }catch(error){notice(error.message,true);}finally{if(submit.isConnected)submit.disabled=false;}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="fp-"]');if(form)delete form._key;});
  async function openPeriod(period,months=null){
    if(!/^20\d\d-(0[1-9]|1[0-2])$/.test(period))throw new Error('请重新选择计划月份。');
    if(months!==null)FinanceForecastUI.setMonths(months);
    s.period=period;await render();$('#fp-period')?.focus();
  }
  return {render,openPeriod};
})();
