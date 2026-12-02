'use strict';
window.OfficeUI=(()=>{
  let kind='reimbursement',query='',cursor='',ticket=0,selected=null,profile=null;
  const names={reimbursement:'报销',purchase:'采购'};
  const statusNames={draft:'待核对',submitted:'待审批',approved:'已批准',returned:'已退回',closed:'已报销',cancelled:'已取消',requested:'待核对',ordered:'已下单',receiving:'验收中',received:'验收已结束',archived:'已归档'};
  const actionNames={'review-budget':'核对预算',edit:'修改申请',submit:'提交审批',approve:'审批通过',return:'退回补充',cancel:'取消申请',reopen:'撤销并重新核对',close:'登记已报销',settle:'登记付款或退款归属',release:'解除付款归属','review-duplicates':'核对跨单费用',link:'关联发票或已提供合同',unlink:'解除错误依据关联',
    plan:'核对采购需求',quotes:'登记报价',select:'选择报价','submit-review':'提交审批','return-review':'退回补充','withdraw-review':'撤回审批',order:'登记下单',finish:'结束验收',archive:'归档',receive:'登记采购验收','correct-receipt':'审核并更正验收','post-stock':'补登记耗材入库',waive:'审核取消未交余量','propose-order-change':'提出订单变更','approve-order-change':'审核订单变更','record-order-change':'登记供应商变更结果','withdraw-order-change':'撤回待办变更'};
  const path=(k,id='')=>'/api/erp/office/'+k+(id?'/'+encodeURIComponent(id):'');
  const input=(label,name,value='',type='text',more='',required=true)=>`<label>${esc(label)}<input name="${esc(name)}" type="${type}" value="${esc(value)}" ${required?'required':''} ${more}></label>`;
  const textarea=(label,name,value='',more='',required=true)=>`<label>${esc(label)}<textarea name="${esc(name)}" ${required?'required':''} ${more}>${esc(value)}</textarea></label>`;
  const key=()=>crypto.randomUUID();
  const check=(n,csrf,nav)=>()=>n===ticket&&csrf===state.csrf&&nav===state.navigationGeneration&&state.page==='office';
  const table=(heads,rows,style='')=>`<div class="table-wrap${style?' '+style:''}"><table><thead><tr>${heads.map(x=>`<th>${esc(x)}</th>`).join('')}</tr></thead><tbody>${rows.join('')||`<tr><td colspan="${heads.length}">暂无记录。</td></tr>`}</tbody></table></div>`;
  const cell=value=>`<td>${esc(value)}</td>`;
  function feeRow(value={}){
    return `<fieldset class="office-line" data-office-line><legend>费用明细</legend><input type="hidden" name="line_key" value="${esc(value.key||'line_'+key().replaceAll('-','').slice(0,24))}">
      ${input('费用项目','category',value.category||'', 'text','minlength="2" maxlength="80"')}${input('发生日期','expense_on',value.expense_on||today(),'date')}
      ${input('商家','merchant',value.merchant||'','text','minlength="2" maxlength="160"')}${input('申请金额（元）','amount',value.amount||'','number','min="0.01" step="0.01"')}
      ${textarea('费用说明','description',value.description||'','minlength="2" maxlength="500"')}
      ${textarea('票据或其他依据说明','exception_reason',value.exception_reason||'','minlength="2" maxlength="1000"',!value.receipt_id)}
      ${textarea('商家名称不一致说明（如有）','merchant_exception',value.merchant_exception||'','maxlength="1000"',false)}
      ${input('交易或行程编号（如有）','source_reference',value.source_reference||'','text','maxlength="160"',false)}
      ${input('该交易整笔金额（填编号时必填）','source_amount',value.source_amount||'','number','min="0.01" step="0.01"',false)}
      <input type="hidden" name="receipt_id" value="${esc(value.receipt_id||'')}"><p data-receipt-label>${value.receipt_id?'已保留原关联票据；可重新查询选择。':'未关联发票'}</p><label>查询本人已确认票据<input type="search" data-receipt-query maxlength="160" placeholder="文件名或发票号码"></label><button type="button" data-office="find-receipts">查询可用发票</button><div data-receipt-choices></div><button type="button" class="quiet" data-office="remove-line">移除此项</button></fieldset>`;
  }
  function planRow(value={}){
    return `<fieldset class="office-line" data-office-plan><legend>采购明细</legend><input type="hidden" name="line_id" value="${esc(value.line_id||'item_'+key().replaceAll('-','').slice(0,24))}">
      ${input('采购项目','description',value.description||'','text','minlength="2" maxlength="120"')}${input('规格','specification',value.specification||'','text','maxlength="300"')}
      <label>类别<select name="category">${[['service','服务'],['consumable','耗材'],['asset','资产']].map(([k,v])=>`<option value="${k}" ${value.category===k?'selected':''}>${v}</option>`).join('')}</select></label>
      ${input('数量','quantity',value.quantity||'1','number','min="0.001" step="0.001"')}${input('单位','unit',value.unit||'项','text','maxlength="20"')}
      ${input('预计单价（元）','estimated_unit_price',value.estimated_unit_price||'0.00','number','min="0" step="0.01"')}<button type="button" class="quiet" data-office="remove-line">移除此项</button></fieldset>`;
  }
  async function render(){
    const n=++ticket,valid=check(n,state.csrf,state.navigationGeneration);
    selected=null;
    heading('业务办理','经办人提交，其他审批人审核；原单、修改记录和历史报告分别保留。','');
    $('#content').innerHTML='<p>正在读取本人可办理的申请…</p>';
    try{
      const [who,list]=await Promise.all([api('/api/erp/office/profile',undefined,{},valid),api('/api/erp/office/applications?'+new URLSearchParams({kind,q:query,...(cursor?{before:cursor}:{})}),undefined,{},valid)]);
      if(!valid()||!who||!list)return;profile=who;state.identity.roles=who.roles;state.identity.display_name=who.display_name;$('.account').textContent=who.display_name;applyOfficeNavigation();
      $('#page-actions').innerHTML=who.can_create?'<button data-office="create" class="primary">新建'+names[kind]+'申请</button>':'';
      $('#content').innerHTML=`<section class="panel office-application-list"><div class="office-list-top"><div class="actions" role="group" aria-label="申请类型"><button data-office="kind" data-kind="reimbursement" aria-pressed="${kind==='reimbursement'}" ${kind==='reimbursement'?'class="primary"':''}>报销申请</button><button data-office="kind" data-kind="purchase" aria-pressed="${kind==='purchase'}" ${kind==='purchase'?'class="primary"':''}>采购申请</button></div><p class="office-list-count">本页 ${list.items.length} 份${names[kind]}申请</p></div>
        <form id="office-search">${input('编号或名称','q',query,'search','maxlength="160"',false)}<button type="submit">查询</button><button type="button" data-office="reset-list" aria-label="重置查询">重置</button></form>
        ${table(['编号与名称','经办人','状态','申请金额（元）','办理'],list.items.map(row=>`<tr><td class="office-identity"><strong>${esc(row.title)}</strong><span class="office-record-code">${esc(row.code)}</span></td><td data-label="经办人">${esc(row.owner.display_name)}</td><td data-label="状态"><span class="office-state-label">${esc(statusNames[row.display_status||row.status]||'待核对')}</span></td><td class="office-amount" data-label="申请金额（元）">${esc(row.amount)}</td><td class="office-row-action"><button data-office="open" data-id="${esc(row.id)}">查看与办理</button></td></tr>`),'office-business-table')}
        ${list.next?`<button data-office="next" data-cursor="${esc(list.next)}">下一页</button>`:''}</section>`;
    }catch(error){if(valid()){notice(error.message,true);$('#content').innerHTML='<section class="panel"><p>暂时无法打开业务办理，请刷新重试；如无办理权限，请联系管理员。</p></section>';}}
  }
  function newForm(edit=false){
    if(!edit)selected=null;
    const data=edit?selected.reimbursement.data.facts:{};
    const code=data.code||((!realData?'TEST-':'')+(kind==='purchase'?'PO-':'RB-')+today().replaceAll('-','')+'-'+key().slice(0,8));
    let fields=input('申请编号','code',code,'text',edit?'readonly':'maxlength="40"')+input('申请名称','title',data.title||'','text','minlength="2" maxlength="120"');
    if(kind==='purchase')fields+=input('计划到货日期','due',today(),'date')+textarea('需求说明','note','','maxlength="500"',false);
    else fields+=`<p>报销人：${esc(data.claimant||profile.display_name)}</p>${input('申请日期','submitted_on',data.submitted_on||today(),'date')}${input('计划报销日期','due',data.due||today(),'date')}${textarea('报销用途','purpose',data.purpose||'','minlength="2" maxlength="1000"')}<p class="muted">请保留交易编号和整笔金额。保存后上传原件，再核对和提交审批。</p><div id="office-lines">${(data.lines||[{}]).map(feeRow).join('')}</div><button type="button" data-office="add-fee">增加费用明细</button>`;
    if(edit)fields+=baseFields(selected);
    openDialog((edit?'修改':'新建')+names[kind]+'申请',`<form id="office-create" data-edit="${edit?'yes':'no'}">${fields}<button type="submit" class="primary">保存申请</button></form>`,'office');
  }
  function baseFields(detail){
    return `${input('办理日期','occurred_on',today(),'date')}${textarea('意见或原因','note','','minlength="2" maxlength="1000"')}
      <fieldset><legend>本次办理依据（最多 10 件）</legend>${detail.originals.filter(x=>!x.error).map((file,i)=>`<label class="check-row"><input type="checkbox" name="evidence_ids" value="${esc(file.id)}" ${i<10?'checked':''}>${esc(file.filename)}</label>`).join('')||'<p>请先上传本申请的原件。</p>'}</fieldset>
      <label class="check-row"><input type="checkbox" name="confirmed" required>我已对照原件核对本次办理内容</label>`;
  }
  function eligible(detail){
    const s=detail.summary.status,p=(detail.purchase?.data.procurement)||{};
    const allowed=detail.summary.kind==='reimbursement'?{edit:['draft','returned'],'review-budget':['draft','returned','submitted','approved','closed','cancelled'],'review-duplicates':['draft','returned','submitted','approved','closed'],submit:['draft','returned'],approve:['submitted'],return:['submitted','approved'],cancel:['draft','returned','submitted','approved'],reopen:['closed'],close:['approved'],settle:['draft','returned','submitted','approved'],release:['draft','returned','submitted','approved']}:
      {plan:['requested','approved'],quotes:['requested'],select:['requested'],approve:['requested'],'submit-review':['requested'],'return-review':['requested','approved'],'withdraw-review':['requested','approved'],order:['approved'],receive:['ordered','receiving'],return:['ordered','receiving'],'correct-receipt':['ordered','receiving'],'post-stock':['ordered','receiving'],waive:['ordered','receiving'],'propose-order-change':['ordered','receiving'],'approve-order-change':['ordered','receiving'],'record-order-change':['ordered','receiving'],'withdraw-order-change':['ordered','receiving'],finish:['ordered','receiving'],reopen:['approved'],cancel:['requested','approved'],archive:['received'],link:['approved','ordered','receiving','received'],unlink:['requested','approved','ordered','receiving','received']};
    return detail.permissions.actions.filter(action=>allowed[action]?.includes(s)&&
      !(action==='approve'&&kind==='purchase'&&!detail.submission_current)&&
      !(action==='review-budget'&&s==='draft'&&!detail.reimbursement.data.submission&&!detail.budget_commitment?.id)&&
      !(action==='review-budget'&&s==='cancelled'&&(!detail.budget_commitment?.id||!detail.budget_commitment.needs_review))&&
      !(kind==='purchase'&&p.financial_status==='settled'&&action!=='archive')&&
      !(action==='approve-order-change'&&!(p.order_changes||[]).some(item=>item.status==='proposed'))&&
      !(action==='record-order-change'&&!(p.order_changes||[]).some(item=>item.status==='approved'))&&
      !(action==='withdraw-order-change'&&!(p.order_changes||[]).some(item=>['proposed','approved'].includes(item.status)))&&
      !(action==='review-duplicates'&&(!detail.duplicate_check?.candidates?.length||(['approved','closed'].includes(s)&&detail.reimbursement.data.facts.lines.some(line=>line.source_reference&&!line.receipt_id))))&&
      !(action==='select'&&!p.quotes?.length)&&!(action==='order'&&!p.approval));
  }
  async function open(id){
    const n=++ticket,valid=check(n,state.csrf,state.navigationGeneration),k=kind;
    const [detail,reports,resources]=await Promise.all([api(path(k,id),undefined,{},valid),api(path(k,id)+'/reports',undefined,{},valid),k==='purchase'?api(path(k,id)+'/resources?limit=100',undefined,{},valid):Promise.resolve(null)]);
    if(!valid()||!detail)return;selected=detail;const summary=detail.summary,row=detail[k],d=row.data;
    const history=k==='reimbursement'?d.history:d.procurement?.history||[];
    const lines=k==='reimbursement'?d.facts.lines:d.procurement?.lines||[];
    const actions=eligible(detail).map(action=>`<button data-office="action" data-action="${action}">${esc(k==='purchase'&&action==='return'?'登记退货':actionNames[action])}</button>`).join('');
    const p=d.procurement||{},financeActions=k==='purchase'&&detail.permissions.can_register&&['ordered','receiving','received','archived'].includes(summary.status)?
      `${p.financial_status!=='settled'?'<button data-office="purchase-money" data-action="allocate">登记采购付款或退款归属</button><button data-office="purchase-money" data-action="release">解除错误资金归属</button>':''}${summary.status==='received'&&p.financial_status!=='settled'?'<button data-office="purchase-money" data-action="reconcile">确认财务核对</button>':''}${p.financial_status==='settled'?'<button data-office="purchase-money" data-action="reopen">重开财务核对</button>':''}${['received','archived'].includes(summary.status)?'<button data-office="purchase-money" data-action="reopen-delivery">重新办理验收或退货</button>':''}`:'';
    const originals=detail.originals.map(file=>file.error?`<li>${esc(file.error)}</li>`:`<li><a href="${path(k,id)+'/originals/'+encodeURIComponent(file.id)}">${esc(file.filename)}</a> · ${esc(file.reason)}</li>`).join('');
    const canImport=detail.permissions.actions.includes(k==='reimbursement'?'edit':'plan')&&
      (k==='reimbursement'?['draft','returned'].includes(summary.status):['requested','approved'].includes(summary.status)&&p.financial_status!=='settled');
    const fileForm=detail.permissions.can_upload?`<form id="office-upload"><label>补充原件<input type="file" name="file" accept=".pdf,.png,.jpg,.jpeg,.docx,.txt,.xlsx" required></label>${input('上传说明','reason','','text','minlength="2" maxlength="1000"')}<button type="submit">上传并保留原件</button></form>`:'';
    const reportRows=(reports||[]).map(report=>`<li>${esc(report.meta.created_at)} · ${esc(report.meta.actor.display_name)} · ${report.can_download?[['xlsx','下载 Excel'],['html','下载中文报告']].map(([ext,label])=>`<a href="${report.files[ext].url}">${label}</a>`).join(' · ')+`<details><summary>其他格式</summary>${[['md','下载文字报告'],['json','下载归档数据']].map(([ext,label])=>`<a href="${report.files[ext].url}">${label}</a>`).join(' · ')}</details>`:'本报告含当前无法查看的资料，请生成当前范围报告。'}</li>`).join('');
    openDialog(summary.code+' · '+summary.title,`<section class="panel"><p>经办人：${esc(summary.owner.display_name)} · ${esc(statusNames[summary.display_status||summary.status]||'待核对')} · 申请金额：${esc(summary.amount)} 元</p>
      ${k==='reimbursement'?`<p>批准合计：${esc(detail.approved??'待审批')} · 净付款：${esc(detail.net)} · 批准未付：${esc(detail.remaining??'待审批')}</p>`:''}
      ${k==='reimbursement'&&detail.budget_commitment?'<section class="note-block"><h3>本申请预算</h3>'+(detail.budget_commitment.status==='not_checked'?'<p>尚未核对预算。已提交的旧申请可先办理“核对预算”；原审批和历史继续保留。</p>':'<p>申请预算月份 '+esc(detail.budget_commitment.month)+' · 原申请或核准预留 '+esc(detail.budget_commitment.amount)+' 元 · 当前申请预留 '+esc(detail.budget_commitment.reserved)+' 元 · 费用来源当前占用 '+esc(detail.budget_commitment.accounting_total)+' 元。</p><p>'+(detail.budget_commitment.accounting_replaces_reservation?'费用已进入会计流程，由费用来源替换申请预留，金额不重复计算。':detail.budget_commitment.basis_kind==='cash_floor'&&detail.budget_commitment.status==='reserved'?'原申请仍有未清理的实际资金，相关预算继续保留。':detail.budget_commitment.status==='released'?'本申请预留已释放，原处理记录继续保留。':'提交和审批时按已批准费用预算核对。')+'</p>')+(detail.budget_commitment.needs_review?'<p>预算依据需要重新核对，请办理“核对预算”。</p>':'')+'</section>':''}
      ${detail.ledger_binding?`<p class="note-block">本申请已计入费用：${esc(detail.ledger_binding.document_code)}。更正原申请前，请先由财务冲销相关资金与费用凭证。${detail.ledger_binding.can_open?'<button data-office="open-ledger">查看费用凭证与更正历史</button>':''}</p>`:''}
      ${(detail.problems||[]).map(message=>`<p class="note-block">${esc(message)}</p>`).join('')}
      ${k==='purchase'&&d.procurement?.office_submission?`<p>审批提交：${['requested','approved'].includes(summary.status)?(detail.submission_current?'当前材料已提交':'需重新核对并提交'):'下单前审批已保存，后续材料与更正见办理记录'}</p>`:''}<div class="actions">${actions}${financeActions}<button data-office="workflow">流程、提醒与助手</button><button data-office="work-item">加入我的工作项</button><button data-office="attribution">核对业务归属</button><button data-oa="summary">归属与月份汇总</button>${k==='purchase'?'<button data-office="contracts">合同授权与资料</button>':''}${canImport?'<button data-office="import-sheet">从 Excel 核对明细</button>':''}</div>
      ${k==='purchase'&&detail.finance?`<p>净验收：${esc(detail.finance.expected)} 元 · 净付款：${esc(detail.finance.net_paid)} 元 · 差额：${esc(detail.finance.difference)} 元</p>${detail.finance.problems.map(message=>`<p class="note-block">${esc(message)}</p>`).join('')}`:''}
      <h3>申请明细</h3>${table(k==='reimbursement'?['费用项目','日期','商家与说明','金额（元）']:['采购项目','规格','数量与单位','预计单价（元）'],lines.map(line=>`<tr>${k==='reimbursement'?cell(line.category)+cell(line.expense_on)+cell(line.merchant+' · '+line.description)+`<td>${esc(line.amount)}${line.receipt_id?` · <button data-office-receipt="open" data-id="${esc(line.receipt_id)}">核对关联发票</button>${detail.permissions.can_upload?` <button data-office="attach-receipt" data-id="${esc(line.receipt_id)}">将原件加入本单依据</button>`:""}`:''}</td>`:cell(line.description)+cell(line.specification)+cell(line.quantity+' '+line.unit)+cell(line.estimated_unit_price)}</tr>`))}
      ${k==='reimbursement'?'<div id="office-travel-reference"></div>':''}
      ${k==='reimbursement'?OfficeReviewUI.conflictsHTML(detail):OfficeProcurementUI.detailsHTML(detail)+OfficeReviewUI.referencesHTML(detail)}
      ${resources?'<button data-office="resources">查询本申请资产与库存轨迹</button>'+OfficeProcurementUI.resourcesHTML(resources):''}
      <h3>原件</h3><ul>${originals||'<li>尚未上传原件。</li>'}</ul>${fileForm}
      ${OfficeSheetUI.historyHTML(detail)}<h3>修改与审批记录</h3>${table(['办理事项','经办账号','办理日期','意见或原因'],history.map(item=>`<tr>${cell(actionNames[item.action]||'办理记录')}${cell(item.actor_identity?.display_name||item.actor)}${cell(item.occurred_on)}${cell(item.note)}</tr>`))}
      <h3>报告</h3><form id="office-report">${input('生成说明','reason','本次申请核对与办理记录','text','minlength="2" maxlength="500"')}<button type="submit">生成 Excel 和中文报告</button></form><ul>${reportRows||'<li>尚未生成报告。</li>'}</ul></section>`,'office');
    if(k==='reimbursement'&&window.ErpReact?.has('office-travel-reference')&&$('#office-travel-reference'))window.ErpReact.mount('office-travel-reference',$('#office-travel-reference'),{employeeId:d.facts.employee_id||null,claimant:d.facts.claimant,lines:d.facts.lines.map(line=>({category:line.category,expense_on:line.expense_on,amount:String(line.amount)}))});
  }
  async function actionForm(action){
    if(OfficeReviewUI.handles(action)){await OfficeReviewUI.openAction(selected,action);return;}
    if(kind==='purchase'&&OfficeProcurementUI.handles(action)){await OfficeProcurementUI.openAction(selected,action);return;}
    if(action==='settle'){await OfficeMoneyUI.settleExpense(selected);return;}
    if(action==='release'){OfficeMoneyUI.releaseExpense(selected);return;}
    if(action==='edit'){newForm(true);return;}
    const d=selected[kind].data,p=d.procurement||{};let extra='';
    if(action==='approve')extra=kind==='reimbursement'?`<h3>逐项批准金额</h3>${d.facts.lines.map(line=>`<fieldset data-office-approval data-key="${esc(line.key)}"><legend>${esc(line.category+' · '+line.description)}</legend>${input('批准金额（元）','approved_amount',line.amount,'number','min="0" step="0.01"')}${input('核减说明（如有）','reduction_reason','','text','maxlength="1000"',false)}</fieldset>`).join('')}`:
      input('批准依据或审批编号','approval_reference','','text','minlength="2" maxlength="300"')+textarea('超预算说明（如有）','budget_exception','','maxlength="1000"',false);
    if(action==='plan')extra=textarea('采购用途','purpose',p.purpose||'','minlength="2" maxlength="500"')+input('预算（元）','budget',p.budget||'0.00','number','min="0" step="0.01"')+`<div id="office-lines">${(p.lines||[{}]).map(planRow).join('')}</div><button type="button" data-office="add-plan">增加采购明细</button>`;
    if(action==='quotes')extra=input('供应商名称','supplier','','text','minlength="2" maxlength="160"')+input('报价编号','reference','','text','minlength="2" maxlength="100"')+input('报价有效期','valid_until',today(),'date')+(p.lines||[]).map(line=>input(line.description+' · 单价（元）','price_'+line.line_id,'0.00','number','min="0" step="0.01"')).join('');
    if(action==='select')extra=`<label>报价<select name="quote_id" required>${(p.quotes||[]).filter(q=>q.revision===p.revision).map(q=>`<option value="${esc(q.id)}">${esc(q.supplier+' · '+q.reference+' · '+q.total+' 元')}</option>`).join('')}</select></label>`+textarea('选择原因','selection_reason','','minlength="2" maxlength="1000"');
    if(action==='order')extra=input('实际订单编号','reference','','text','minlength="2" maxlength="100"')+input('计划到货日期','due',d.due||today(),'date');
    openDialog(actionNames[action],`<form id="office-action" data-action="${esc(action)}">${extra}${baseFields(selected)}<button type="submit" class="primary">确认${esc(actionNames[action])}</button></form>`,'office');
  }
  function readRows(form,selector){return [...form.querySelectorAll(selector)].map(row=>Object.fromEntries([...row.querySelectorAll('input,select,textarea')].filter(el=>el.name).map(el=>[el.name,el.value])));}
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-office]');if(!button)return;event.preventDefault();
    try{
      const action=button.dataset.office;
      if(action==='kind'){kind=button.dataset.kind;cursor='';await render();}
      else if(action==='next'){cursor=button.dataset.cursor;await render();}
      else if(action==='reset-list'){query='';cursor='';await render();}
      else if(action==='create')newForm();
      else if(action==='open')await open(button.dataset.id);
      else if(action==='action')await actionForm(button.dataset.action);
      else if(action==='purchase-money')await OfficeMoneyUI.purchaseAction(selected,button.dataset.action);
      else if(action==='open-ledger')await OfficeBusinessUI.openDocument(selected.ledger_binding.document_id);
      else if(action==='resources')await OfficeProcurementUI.showResources(selected);
      else if(action==='import-sheet')await OfficeSheetUI.open(selected);
      else if(action==='workflow')await OfficeWorkflowUI.openForSource(selected.summary.kind,selected.summary.id);
      else if(action==='work-item')OfficeWorkUI.newForm(selected);
      else if(action==='attribution')await OfficeAttributionUI.show(selected.summary.kind,selected.summary.id);
      else if(action==='contracts')await OfficeContractUI.open(selected);
      else if(action==='find-receipts')await OfficeReceiptsUI.pickForLine(button.closest('[data-office-line]'));
      else if(action==='attach-receipt'){
        const detail=selected,n=ticket,valid=check(n,state.csrf,state.navigationGeneration);
        const result=await api('/api/erp/office/receipts/'+encodeURIComponent(button.dataset.id)+'/attach/'+encodeURIComponent(detail.summary.id),
          {key:crypto.randomUUID(),version:detail.summary.version,reason:'已对照原件，将本申请关联发票原件加入本单办理依据'},{},valid);
        if(valid()&&result){await open(detail.summary.id);notice('发票原件已保存为本单依据，原票据和确认记录仍保留。');}
      }
      else if(action==='add-fee'||action==='add-plan'){
        const target=$('#office-lines');if(target.children.length>=(action==='add-fee'?60:50))throw new Error('本次明细已达上限，请分单办理。');
        target.insertAdjacentHTML('beforeend',action==='add-fee'?feeRow():planRow());
      }else if(action==='remove-line')button.closest('fieldset').remove();
    }catch(error){notice(error.message,true);}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['office-search','office-upload','office-report','office-create','office-action'].includes(form.id))return;event.preventDefault();
    const n=ticket,csrf=state.csrf,nav=state.navigationGeneration,gen=state.dialogGeneration,k=kind,detail=selected;
    const valid=()=>check(n,csrf,nav)()&&(form.id==='office-search'||(state.dialogOwner==='office'&&gen===state.dialogGeneration&&$('#detail').open));
    if(!valid())return;
    const button=event.submitter;if(button)button.disabled=true;
    const data=new FormData(form);
    try{
      if(form.id==='office-search'){query=String(data.get('q')||'');cursor='';await render();return;}
      form._key ||= key();let result;
      if(form.id==='office-upload'){
        const file=data.get('file');if(!(file instanceof File)||!file.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的原件。');
        const response=await fetch(path(k,detail.summary.id)+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':csrf,'X-Command-Key':form._key,'X-Record-Version':String(detail.summary.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(String(data.get('reason')))},body:file});
        if(!valid())return;let body;try{body=await response.json();}catch{throw new Error('上传未完成，请检查连接后重试。');}
        if(!response.ok){if(response.status===401)showLogin();throw new Error(typeof body.detail==='string'&&/[\u4e00-\u9fff]/.test(body.detail)?body.detail:'上传未完成，请重新核对原件。');}result=body;
      }else if(form.id==='office-report')result=await api(path(k,detail.summary.id)+'/reports',{key:form._key,source_version:detail.summary.version,source_fingerprint:detail.summary.source_fingerprint,reason:data.get('reason')},{},valid);
      else if(form.id==='office-create'){
        let body={key:form._key};
        if(k==='purchase')Object.assign(body,{code:data.get('code'),title:data.get('title'),due:data.get('due'),note:data.get('note'),synthetic:!realData});
        else {
          const lines=readRows(form,'[data-office-line]').map(({line_key,...line})=>({key:line_key,...line,receipt_id:line.receipt_id||null,source_amount:line.source_amount||null}));
          const facts={code:data.get('code'),title:data.get('title'),claimant_kind:'self',claimant:detail?.reimbursement?.data.facts.claimant||profile.display_name,employee_id:null,submitted_on:data.get('submitted_on'),due:data.get('due'),purpose:data.get('purpose'),currency:'CNY',lines};
          Object.assign(body,{facts,...(form.dataset.edit==='yes'?{}:{synthetic:!realData})});
        }
        if(form.dataset.edit==='yes')Object.assign(body,{version:detail.summary.version,occurred_on:data.get('occurred_on'),note:data.get('note'),evidence_ids:data.getAll('evidence_ids'),confirmed:true});
        result=await api(path(k,form.dataset.edit==='yes'?detail.summary.id:'')+(form.dataset.edit==='yes'?'/edit':''),body,{},valid);
      }else if(form.id==='office-action'){
        const action=form.dataset.action;
        let body={version:detail.summary.version,key:form._key,occurred_on:data.get('occurred_on'),note:data.get('note'),evidence_ids:data.getAll('evidence_ids'),confirmed:true};
        if(k==='reimbursement'&&['submit','approve','close'].includes(action))body.check_fingerprint=detail.fingerprint;
        if(action==='approve'&&k==='reimbursement')body.amounts=[...form.querySelectorAll('[data-office-approval]')].map(row=>({key:row.dataset.key,amount:row.querySelector('[name="approved_amount"]').value,reason:row.querySelector('[name="reduction_reason"]').value}));
        if(action==='approve'&&k==='purchase')Object.assign(body,{approval_reference:data.get('approval_reference'),budget_exception:data.get('budget_exception')});
        if(action==='plan')Object.assign(body,{purpose:data.get('purpose'),budget:data.get('budget'),currency:'CNY',lines:readRows(form,'[data-office-plan]')});
        if(action==='quotes')Object.assign(body,{supplier:data.get('supplier'),reference:data.get('reference'),valid_until:data.get('valid_until'),prices:detail.purchase.data.procurement.lines.map(line=>({line_id:line.line_id,unit_price:data.get('price_'+line.line_id)}))});
        if(action==='select')Object.assign(body,{quote_id:data.get('quote_id'),selection_reason:data.get('selection_reason')});
        if(action==='order')Object.assign(body,{reference:data.get('reference'),due:data.get('due')});
        result=await api(path(k,detail.summary.id)+'/'+action,body,{},valid);
      }
      if(!valid()||!result)return;delete form._key;
      const id=result.kind===k?result.id:detail?.summary.id;
      if(id){await open(id);notice('已保存，可在办理记录或历史报告中查看。');}
      else{await render();notice('已保存。');}
    }catch(error){if(valid())notice(error.message,true);}finally{if(button?.isConnected)button.disabled=false;}
  });
  function leave(){ticket++;selected=null;}
  async function openCase(k,id){
    if(!Object.hasOwn(names,k))throw new Error('请选择有效申请后继续。');
    kind=k;state.page='office';state.renderedPage='office';state.navigationGeneration++;
    document.querySelectorAll('[data-page]').forEach(button=>button.classList.toggle('active',button.dataset.page==='office'));
    await render();await open(id);
  }
  async function openList(k){
    if(!Object.hasOwn(names,k))throw new Error('请选择有效业务类型。');
    kind=k;cursor='';query='';if($('#detail').open)$('#detail').close();state.navigationGeneration++;state.page='office';await refresh();
  }
  return {render,leave,openCase,openList,controls:{input,textarea,table,cell,baseFields}};
})();
