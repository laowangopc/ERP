'use strict';
window.OfficeBusinessUI=(()=>{
  const base='/api/erp/office/business-core';
  const labels={overview:'经营核对',requisition:'采购需求',quotation:'供应商报价',award:'按报价生成订单',order:'采购订单',receipt:'收货入库',bill:'应付发票',bill_correction:'应付发票更正',payment:'付款与退款',return:'供应商退货',stock_document:'库存办理',stock_correction:'库存单更正',inventory:'库存查询',manual_journal:'手工凭证',journal:'记账凭证',item:'品目资料',warehouse:'仓库资料',account:'会计科目',period:'会计月份',report:'历史报告',void_request:'冲销申请',period_request:'结账申请'};
  Object.assign(labels,{fixed_asset:'资产财务卡片',asset_acquisition:'资产入账',asset_depreciation:'资产折旧',asset_operation:'资产保管办理',asset_disposal:'资产处置核销',asset_repair_accrual:'资产维修费用应付',asset_repair_payment:'资产维修付款与退款'});
  Object.assign(labels,{expense_accrual:'报销费用入账',expense_settlement:'报销资金入账'});
  Object.assign(labels,{customer:'客户资料',sale_quotation:'销售报价',sale_order:'销售订单',sale_order_change:'销售订单变更',sale_advance:'客户预收与退款',sale_advance_apply:'客户预收核销',sale_delivery:'交付与应收',sale_invoice:'销售发票登记',sale_return:'销售退回',sale_collection:'客户收款与退款'});
  Object.assign(labels,{budget:'月度预算',budget_adjustment:'预算调整',budget_usage:'预算占用记录'});
  Object.assign(labels,{payroll_native:'工资资料与核准',payroll_accrual:'薪资汇总入账',payroll_settlement:'薪资付款与收回'});
  Object.assign(labels,{social_rule:'社保公积金规则',social_enrollment:'员工参保基数',social_contribution:'社保公积金缴费批次',social_settlement:'社保公积金缴费结果'});
  Object.assign(labels,{native_obligations:'公司往来与履约',service_accrual:'服务履约入账',service_credit:'服务履约抵减',obligation_cash:'公司资金归属入账',service_advance_apply:'预付预收核销'});
  Object.assign(labels,{order_change:'采购订单变更',purchase_advance:'采购预付与退回',purchase_advance_apply:'采购预付核销'});
  Object.assign(labels,{settlement_adjustment:'非现金结算差额'});
  Object.assign(labels,{employee_advance_expense_clearance:'员工借款报销核销',employee_advance_payroll_offset:'员工借款工资抵扣',employee_advance_legacy_adoption:'旧员工借款采用'});
  Object.assign(labels,{expense_commitment:'报销预算预留'});
  Object.assign(labels,{profit_close:'损益结转'});
  labels.native_inventory_adjustment='原生盘点库存调整';
  Object.assign(labels,{period_source_review:'期末来源处理',period_source_receipt:'期末来源核对记录'});
  Object.assign(labels,{native_cash_journal:'原资金分类入账',native_cash_link:'原资金关联已有入账'});
  labels.obligation_conclusion='往来余量取消与最终结清';
  const statusLabels={draft:'草稿',pending:'待审批',approved:'已批准',awarded:'已生成订单',posted:'已记账',returned:'已退回',cancelled:'已取消或冲销',closed:'已结束',open:'未结账',reversed:'已冲销',active:'启用',inactive:'停用',saved:'已保存',rejected:'未通过',disposed:'已处置'};
  Object.assign(statusLabels,{reserved:'预算预留',released:'已释放'});
  const actionLabels={edit:'修改',submit:'提交审批',approve:'审批通过',return:'退回',withdraw:'撤回审批',award:'按报价生成订单',cancel:'取消草稿',receive:'登记收货',close:'结束余量',reopen:'重新申请余量',register:'登记资金结果',request_void:'申请冲销',close_period:'申请结账',reopen_period:'申请反结账'};
  actionLabels.deliver='登记交付';
  Object.assign(actionLabels,{budget_adjust:'调整预算',budget_usage:'更新预算占用'});
  Object.assign(actionLabels,{'expense_submit':'报销提交','expense_approve':'报销核准','expense_return':'报销退回','expense_cancel':'报销取消','expense_reopen':'报销重新核对','expense_edit':'报销修改','expense_review-budget':'预算核对','expense_settle':'报销资金归属','expense_release':'解除报销资金归属','expense_close':'报销办结','expense_review-duplicates':'报销查重核对'});
  let groupHint='';
  let tab='overview',generation=0,profile=null,current=null,query='',status='',cursor='';
  let dateFrom='',dateTo='',summary=null,filters={},inventoryAsOf='',inventoryItem='',inventoryWarehouse='',inventoryLot='';
  const kind=row=>row.kind.replace('erp_business_','');
  const recordState=row=>row.data.status==='posted'&&kind(row)==='native_cash_link'?'已关联':row.data.status==='posted'&&kind(row)==='sale_invoice'?'已登记':row.data.status==='posted'&&(kind(row)==='asset_operation'||row.data.accounting_effect==='no_amount')?'已办理':statusLabels[row.data.status]||'待核对';
  const money=value=>{const [a,b='00']=String(value??'0.00').split('.');return a.replace(/\B(?=(\d{3})+(?!\d))/g,',')+'.'+b.padEnd(2,'0');};
  const table=(headers,rows)=>'<div class="business-table-wrap"><table class="business-table"><thead><tr>'+headers.map(x=>'<th>'+esc(x)+'</th>').join('')+'</tr></thead><tbody>'+(rows.length?rows.join(''):'<tr><td colspan="'+headers.length+'">暂无符合条件的记录。</td></tr>')+'</tbody></table></div>';
  const td=(v,numeric=false)=>'<td'+(numeric?' class="business-number"':'')+'>'+esc(v??'—')+'</td>';
  function scope(dialog=false){const pin={generation,csrf:state.csrf,nav:state.navigationGeneration,dialog:state.dialogGeneration};return ()=>generation===pin.generation&&state.csrf===pin.csrf&&state.navigationGeneration===pin.nav&&state.page==='office-business'&&(!dialog||(state.dialogGeneration===pin.dialog&&state.dialogOwner==='office-business'&&$('#detail').open));}
  const staff=()=>profile?.roles.some(x=>['ADMIN','OPERATOR','REVIEWER'].includes(x));
  const operator=()=>profile?.roles.some(x=>['ADMIN','OPERATOR'].includes(x));
  const admin=()=>profile?.roles.includes('ADMIN');
  const btn=(action,label,more='')=>'<button type="button" data-biz="'+action+'" '+more+'>'+esc(label)+'</button>';
  const typedSurfaces={order:'/procurement/orders',receipt:'/procurement/receipts',return:'/procurement/returns',bill:'/finance/bills',payment:'/finance/payments',journal:'/finance/journals',stock_document:'/inventory/documents',stock_correction:'/inventory/corrections'};
  const reportLinks=(path,id,query)=>{const root=base+path+'/detail/'+encodeURIComponent(id),q=query?.toString()||'',encodedQuery=encodeURIComponent(q);return '<button type="button" class="button secondary" data-biz="integrity-detail" data-integrity-path="'+esc(path)+'" data-integrity-id="'+esc(id)+'" data-integrity-query="'+esc(encodedQuery)+'">查看详情</button> · <a class="button secondary" href="'+esc(root+'?'+q)+'">JSON</a> · '+['xlsx','html','md'].map(format=>'<a class="button secondary" download href="'+esc(root+'/download/'+format+'?'+q)+'">'+({xlsx:'Excel',html:'中文报告',md:'Markdown'}[format])+'</a>').join(' · ');};
  const integrityValue=value=>{if(value===null||value===undefined)return '—';if(typeof value==='object')return JSON.stringify(value);return String(value);};
  async function openIntegrityDetail(path,id,query){
    const valid=scope();
    const result=await api(base+path+'/detail/'+encodeURIComponent(id)+'?'+query,undefined,{},valid);if(!valid()||!result)return;
    const item=result.item||{},rows=Object.entries(item).map(([key,value])=>'<tr><th>'+esc(key)+'</th><td>'+esc(integrityValue(value))+'</td></tr>');
    const root=base+path+'/detail/'+encodeURIComponent(id),links=['xlsx','html','md'].map(format=>'<a class="button secondary" download href="'+esc(root+'/download/'+format+'?'+query)+'">下载'+({xlsx:'Excel',html:'中文报告',md:'Markdown'}[format])+'</a>').join(' · ');
    openDialog('对象详情 · '+id,'<section class="panel"><p>'+esc(result.basis||'按原始业务记录与来源版本只读重建。')+'</p><p>'+links+'</p><table class="business-table"><thead><tr><th>字段</th><th>值</th></tr></thead><tbody>'+rows.join('')+'</tbody></table></section>','office-business');
  }
  const groupCatalog=[
      {id:'procurement',label:'采购到付款',hint:'需求 → 订单 → 收货 → 应付 → 付款',keys:['requisition','quotation','award','order','order_change','purchase_advance','purchase_advance_apply','receipt','bill','bill_correction','payment','return','settlement_adjustment']},
      {id:'inventory',label:'库存与资产',hint:'库存单据、盘点、资产卡片',keys:['stock_document','stock_correction','inventory','item','warehouse','fixed_asset','asset_acquisition','asset_depreciation','asset_operation','asset_disposal','asset_repair_accrual','asset_repair_payment']},
      {id:'finance',label:'费用、资金与总账',hint:'报销、预算、资金、凭证、结账',keys:['overview','budget','budget_adjustment','budget_usage','expense_accrual','expense_settlement','native_cash_journal','native_cash_link','native_obligations','service_accrual','service_credit','obligation_cash','service_advance_apply','obligation_conclusion','manual_journal','journal','void_request','period_request','profit_close','period_source_review','period_source_receipt','report']},
      {id:'sales',label:'销售与收款',hint:'报价、订单、交付、发票、收款',keys:['customer','sale_quotation','sale_order','sale_order_change','sale_advance','sale_advance_apply','sale_delivery','sale_invoice','sale_return','sale_collection']},
      {id:'payroll',label:'工资与社保',hint:'工资核准、入账、缴费和付款',keys:['payroll_native','payroll_accrual','payroll_settlement','social_rule','social_enrollment','social_contribution','social_settlement']},
      {id:'setup',label:'账套与资料',hint:'科目、会计月份和历史报告',keys:['account','period']}
  ];
  function visibleKeys(isStaff=staff(),payrollAccess=!!profile?.payroll_access){
    const visible=isStaff?['overview','budget','budget_adjustment','budget_usage','requisition','quotation','award','order','order_change','sale_order_change','sale_advance','sale_advance_apply','receipt','bill','bill_correction','payment','return','stock_document','stock_correction','inventory','expense_accrual','expense_settlement','sale_quotation','sale_order','sale_delivery','sale_invoice','sale_return','sale_collection','customer','fixed_asset','asset_acquisition','asset_depreciation','asset_operation','asset_disposal','asset_repair_accrual','asset_repair_payment','manual_journal','journal','void_request','period_request','item','warehouse','account','period','report']:['requisition','quotation','order','order_change','sale_order_change','receipt','sale_quotation','sale_order','sale_delivery'];
    if(isStaff)visible.splice(visible.indexOf('payment')+1,0,'purchase_advance','purchase_advance_apply','settlement_adjustment');
    if(isStaff)visible.splice(visible.indexOf('manual_journal'),0,'native_cash_journal','native_cash_link','profit_close');
    if(isStaff)visible.splice(visible.indexOf('profit_close'),0,'period_source_review','period_source_receipt');
    if(payrollAccess)visible.splice(1,0,'payroll_native');
    if(isStaff)visible.splice(1,0,'native_obligations','service_accrual','service_credit','obligation_cash','service_advance_apply','obligation_conclusion');
    visible.splice(visible.indexOf('expense_settlement')+1,0,...(isStaff?['payroll_accrual','payroll_settlement','social_rule','social_enrollment','social_contribution','social_settlement']:[]));
    return visible;
  }
  function tabs(){
    const visible=visibleKeys();
    const groupDefs=groupCatalog.map(group=>({...group,keys:group.keys.filter(key=>visible.includes(key))})).filter(group=>group.keys.length);
    if(groupHint){const hinted=groupDefs.find(group=>group.id===groupHint);groupHint='';if(hinted&&!hinted.keys.includes(tab))tab=hinted.keys[0];}
    let active=groupDefs.find(group=>group.keys.includes(tab))||groupDefs[0];
    if(!active)return '';
    if(!active.keys.includes(tab))tab=active.keys[0];
    const groupNav='<nav class="business-domain-tabs" aria-label="业务域">'+groupDefs.map(group=>'<button type="button" data-biz="group" data-group="'+group.id+'" aria-pressed="'+(active.id===group.id)+'"><strong>'+esc(group.label)+'</strong><small>'+esc(group.hint)+'</small></button>').join('')+'</nav>';
    const subNav='<nav class="business-tabs" aria-label="'+esc(active.label)+'">'+active.keys.map(x=>'<button type="button" data-biz="tab" data-tab="'+x+'" aria-pressed="'+(tab===x)+'">'+labels[x]+'</button>').join('')+'</nav>';
    return groupNav+subNav;
  }  function amount(row){const d=row.data;return d.totals?.total??d.total??d.cost??d.snapshot?.used??'';}
  // 工资准备与结算核对 tab: the React page office-business-payroll (frontend/src/pages/BusinessPayroll.tsx).
  let pendingPayroll=null;
  function renderPayroll(){
    if(!profile.payroll_access)throw Error('当前账号尚无薪资岗位，请联系管理员核对岗位分配。');
    if(!window.ErpReact?.has('office-business-payroll')){$('#business-body').innerHTML='<p>页面资源未能加载，请刷新后重试。</p>';return;}
    const pending=pendingPayroll,fail=error=>notice(error.message,true);pendingPayroll=null;
    window.ErpReact.mount('office-business-payroll',$('#business-body'),{actor:profile.actor_username||'',openId:pending?.batch,openReleaseId:pending?.release,
      onProfile:p=>Object.assign(profile,{roles:p.roles,payroll_access:true,payroll_operator:p.operator,payroll_reviewer:p.reviewer}),
      links:{openCompensation:(kind,id)=>OfficePeopleUI.openCompensation(kind,id).catch(fail),openRoster:(kind,id)=>OfficePeopleUI.openRoster(kind,id).catch(fail),
        openAttendance:id=>OfficePeopleUI.openAttendance(id).catch(fail),openReceipts:options=>OfficePeopleUI.openPayrollReceipts(options).catch(fail),
        openSlips:options=>OfficePeopleUI.openSalarySlips(options).catch(fail),openDocument:id=>open(id).catch(fail)}});
  }
  // 公司往来与履约 tab: the React page office-business-obligations (frontend/src/pages/BusinessObligations.tsx).
  let pendingObligation=null;
  function renderObligations(){
    if(!window.ErpReact?.has('office-business-obligations')){$('#business-body').innerHTML='<p>页面资源未能加载，请刷新后重试。</p>';return;}
    const id=pendingObligation,fail=error=>notice(error.message,true);pendingObligation=null;
    window.ErpReact.mount('office-business-obligations',$('#business-body'),{openId:id||undefined,
      links:{openDocument:documentId=>open(documentId).catch(fail),openForm:(kind,options)=>OfficeBusinessForms.open(kind,null,options).catch(fail)}});
  }
  async function openObligation(id){
    if($('#detail').open)$('#detail').close();
    if(state.page!=='office-business'){if(state.page==='office-people'&&window.OfficePeopleUI)OfficePeopleUI.leave();state.page='office-business';state.renderedPage='office-business';state.navigationGeneration++;
      document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-business'));}
    tab='native_obligations';pendingObligation=id||null;await render();
  }
  async function render(){
    window.ErpReact?.unmount('office-business-payroll');window.ErpReact?.unmount('office-business-obligations');window.ErpReact?.unmount('office-business-inventory');window.ErpReact?.unmount('office-business-overview');
    generation++;current=null;window.ErpReact?.unmount('office-business-documents');const valid=scope();heading('业务办理','按业务域进入链路；采购、报销、库存、工资和总账都从这里回到原单。','');
    $('#content').innerHTML='<p>正在读取业务资料…</p>';
    try{
      profile=await api(base+'/profile',undefined,{},valid);if(!valid()||!profile)return;
      if(!profile.book.length){
        $('#page-actions').innerHTML=admin()?btn('new','设置业务账套','data-kind="book"'):'';
        $('#content').innerHTML='<section class="panel"><h2>先核对公司与会计资料</h2><p>请由管理员设置公司名称、人民币科目和会计年度，再登记业务。</p><p>原有采购、资金和历史报告继续保留在各自入口。</p></section>';return;
      }
      $('#page-actions').innerHTML=operator()&&['settlement_adjustment','purchase_advance','purchase_advance_apply','order_change','obligation_cash','service_advance_apply','sale_advance','sale_advance_apply','service_accrual','service_credit','payroll_accrual','payroll_settlement','social_rule','social_enrollment','social_contribution','social_settlement','budget','requisition','quotation','order','bill','payment','return','stock_document','manual_journal','profit_close','asset_acquisition','asset_depreciation','asset_repair_accrual','asset_repair_payment','expense_accrual','expense_settlement','sale_quotation','sale_order','sale_invoice','sale_return','sale_collection'].includes(tab)?btn('new','新建'+labels[tab],'data-kind="'+tab+'"'):['requisition','quotation','order','order_change','sale_quotation','sale_order'].includes(tab)&&profile.roles.includes('BUSINESS_USER')?btn('new','新建'+labels[tab],'data-kind="'+tab+'"'):admin()&&['item','warehouse','account','customer'].includes(tab)?btn('new','新建'+labels[tab],'data-kind="'+tab+'"')+(tab==='account'?btn('account-mapping','设置业务科目'):''):admin()&&tab==='period'?btn('new-year','开设会计年度'):'';
      $('#content').innerHTML='<div class="business-scope">'+esc(profile.book[0].data.company_name)+' · 人民币</div>'+tabs()+'<section id="business-body"><p>正在读取…</p></section>';
      if(tab==='overview'){renderOverview();return;}
      if(tab==='payroll_native'){renderPayroll();return;}
      if(tab==='native_obligations'){renderObligations();return;}
      if(tab==='inventory'){renderInventory();return;}
      // "按报价生成订单" is an action on approved quotations, not a document kind of its own.
      const awardView=tab==='award';
      const note=tab==='receipt'?'从已批准的采购订单登记收货，保留订单和每次入库记录。':tab==='award'?'这里列出已批准的供应商报价。打开报价后使用“按报价生成订单”，订单保留报价、需求和审批来源。':'';
      if(window.ErpReact?.has('office-business-documents')){
        // React renders the generic list; opening a record still goes through data-biz="open" below.
        window.ErpReact.mount('office-business-documents',$('#business-body'),{base,tab,collection:typedSurfaces[tab]||('/documents/'+(awardView?'quotation':tab)),
          typed:!!typedSurfaces[tab],kindLabels:labels,statusLabels,defaultStatus:awardView?'approved':'',initialQuery:query,initialStatus:status,note,
          onFilters:f=>{query=f.query;status=f.status;cursor='';}});
        return;
      }
      const params=new URLSearchParams({q:query,status:awardView&&!status?'approved':status,limit:'50',...(cursor?{before:cursor}:{})});
      const collection=typedSurfaces[tab]||('/documents/'+(awardView?'quotation':tab));
      const result=await api(base+collection+'?'+params,undefined,{},valid);if(!valid()||!result)return;
      const search='<form id="business-search" class="business-search"><label>编号或名称<input name="q" value="'+esc(query)+'" maxlength="160"></label><label>办理状态<select name="status"><option value="">全部</option>'+Object.entries(statusLabels).map(([k,v])=>'<option value="'+k+'" '+(status===k?'selected':'')+'>'+v+'</option>').join('')+'</select></label><button type="submit">查询</button>'+btn('reset','重置')+'</form>';
    const rows=result.items.map(row=>{const d=row.data,typed=typedSurfaces[tab],downloads=typed?['xlsx','html','md'].map(format=>'<a href="'+base+typed+'/'+encodeURIComponent(row.id)+'/download/'+format+'">下载'+({xlsx:'Excel',html:'中文报告',md:'Markdown'}[format])+'</a>').join(' · '):'';return '<tr>'+td(d.code)+td(d.title||d.name||d.invoice_number||d.month||d.target_code||labels[kind(row)])+'<td><span class="biz-state" data-state="'+esc(row.data.status||'')+'">'+esc(recordState(row))+'</span></td>'+td(d.posting_date||d.effective_on||d.order_date||d.requested_date||d.quoted_on||d.quoted_date||d.month||d.recorded_at?.slice(0,10)||d.date_from||'—')+td(amount(row)?money(amount(row)):'—',true)+'<td>'+ (tab==='report'?['xlsx','html','md'].map(format=>'<a href="'+base+'/reports/'+encodeURIComponent(row.id)+'/'+format+'">下载'+({xlsx:'Excel',html:'中文报告',md:'Markdown'}[format])+'</a>').join(' · '):btn('open','查看与办理','data-id="'+esc(row.id)+'"')+(downloads?' · '+downloads:''))+'</td></tr>';});
      $('#business-body').innerHTML=search+table(['编号','名称或来源','状态','业务日期','金额（元）','办理'],rows)+(result.next?btn('next','下一页','data-id="'+esc(result.next)+'"'):'')+(tab==='receipt'?'<p class="muted">从已批准的采购订单登记收货，保留订单和每次入库记录。</p>':'')+(tab==='award'?'<p class="muted">这里列出已批准的供应商报价。打开报价后使用“按报价生成订单”，订单保留报价、需求和审批来源。</p>':'');
    }catch(error){if(valid()){notice(error.message,true);$('#content').innerHTML='<section class="panel"><p>业务资料暂时无法读取，请刷新重试。</p></section>';}}
  }
  // 库存余额 tab: the React page office-business-inventory (frontend/src/pages/BusinessInventoryPosition.tsx).
  function renderInventory(){
    if(!inventoryAsOf)inventoryAsOf=dateTo||today();
    if(!window.ErpReact?.has('office-business-inventory')){$('#business-body').innerHTML='<p>页面资源未能加载，请刷新后重试。</p>';return;}
    window.ErpReact.mount('office-business-inventory',$('#business-body'),{initial:{as_of:inventoryAsOf,item_id:inventoryItem,warehouse_id:inventoryWarehouse,lot_id:inventoryLot},
      filters,items:profile.items||[],warehouses:profile.warehouses||[],
      onQuery:q=>{inventoryAsOf=q.as_of;inventoryItem=q.item_id;inventoryWarehouse=q.warehouse_id;inventoryLot=q.lot_id;}});
  }
  // 经营核对总览: the React page office-business-overview (frontend/src/pages/BusinessOverview.tsx).
  function renderOverview(){
    if(!dateTo){dateTo=today();dateFrom=dateTo.slice(0,4)+'-01-01';}
    $('#page-actions').innerHTML=btn('save-report','保存本次Excel与中文报告');
    if(!window.ErpReact?.has('office-business-overview')){$('#business-body').innerHTML='<p>页面资源未能加载，请刷新后重试。</p>';return;}
    const fail=error=>notice(error.message,true);
    window.ErpReact.mount('office-business-overview',$('#business-body'),{initial:{dateFrom,dateTo,filters},masters:profile.historical_masters,kindLabels:labels,statusLabels,operator:operator(),
      onQuery:q=>{dateFrom=q.dateFrom;dateTo=q.dateTo;filters=q.filters;},onSummary:result=>{summary=result;},
      links:{open:id=>open(id).catch(fail),tab:key=>{tab=key;cursor='';query='';status='';render().catch(fail);},
        saveReport:()=>OfficeBusinessForms.open('report',null,{dateFrom,dateTo,filters}).catch(fail),
        nativeInventoryAdjustment:id=>{const inventory=(summary?.native_inventory?.items||[]).find(x=>x.id===id);if(!inventory){fail(Error('原生盘点来源已刷新，请重新读取经营核对。'));return;}OfficeBusinessForms.open('native_inventory_adjustment',null,{inventory}).catch(fail);},
        employeeAdvanceAdopt:loanId=>{try{openAdvanceSource('employee_advance_legacy_adoption',{loanId});}catch(error){fail(error);}},
        period:periodLinks}});
  }
  async function open(id){
    generation++;const valid=scope();
    try{const result=await api(base+'/record/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!result)return;current=result;showDetail();}
    catch(error){if(valid())notice(error.message,true);}
  }
  // React business forms open in the classic #detail dialog; after saving the host refreshes and opens the record.
  const FORM_PAGES=['office-business-budget-form','office-business-advance-source-form','office-business-social-form','office-business-payroll-accounting-form','office-business-service-form','office-business-purchase-change-form','office-business-service-cash-form','office-business-purchase-advance-form','office-business-settlement-form','office-business-conclusion-form','office-business-cash-form','office-business-period-source-form','office-business-period-source-view','office-business-sales-form','office-business-purchase-form','office-business-payable-form','office-business-stock-form','office-business-asset-form','office-business-finance-form','office-business-setup-form'];
  function mountForm(page,title,props){
    if(!window.ErpReact?.has(page))throw Error('页面资源未能加载，请刷新后重试。');
    openDialog(title,'<div id="business-form-host"></div>','office-business');
    window.ErpReact.mount(page,$('#business-form-host'),{base,...props,onSaved:result=>OfficeBusinessUI.saved(result).catch(error=>notice(error.message,true))});
  }
  const advanceSourceTitles={employee_advance_expense_clearance:'报销核销员工借款',employee_advance_payroll_offset:'工资抵扣员工借款',employee_advance_legacy_adoption:'采用旧员工借款'};
  function openAdvanceSource(kind,seed={}){
    if(!advanceSourceTitles[kind])throw Error('未支持的员工借款办理类型。');
    const id=seed.fundingId||seed.loanId;if(!id)throw Error('缺少员工借款来源编号。');
    mountForm('office-business-advance-source-form',advanceSourceTitles[kind],{kind,sourceId:id});
  }
  // 期末来源 rows (overview panel and receipt bodies) hand navigation back here.
  const periodLinks={
    review:(month,sourceKey,decision)=>OfficeBusinessForms.open('period_source_review',null,{month,sourceKey,decision}).catch(error=>notice(error.message,true)),
    detail:(month,sourceKey,code)=>mountForm('office-business-period-source-view','期末来源详情 · '+(code||sourceKey),{view:'detail',month,sourceKey}),
    source:(sourceKind,id,parent)=>(async()=>{
      if(['expense_claim','expense_cash'].includes(sourceKind))await OfficeUI.openCase('reimbursement',sourceKind==='expense_claim'?id:parent);
      else if(['obligation','obligation_cash'].includes(sourceKind))await openObligation(sourceKind==='obligation'?id:parent);
      else if(sourceKind==='erp_document')await open(id);
      else if(sourceKind==='cash_entry')await OfficeMoneyUI.openCase(id);
      else if(sourceKind==='payroll_release')mountForm('office-business-period-source-view','核准薪资汇总',{view:'payroll',id});
    })().catch(error=>notice(error.message,true))};
  function showDetail(){
    const row=current.record,k=kind(row),d=row.data;
    if(!window.ErpReact?.has('office-business-detail')){notice('页面资源未能加载，请刷新后重试。',true);return;}
    // React renders the action bar, kind panels, plain actions, originals upload, related records and
    // history; the kind-specific document body stays classic HTML. Full forms keep the data-biz delegation.
    openDialog((labels[k]||'业务记录')+' · '+d.code,'<div id="business-detail-host"></div>','office-business');
    window.ErpReact.mount('office-business-detail',$('#business-detail-host'),{base,detail:current,
      permissions:{operator:!!operator(),admin:!!admin(),businessUser:!!profile?.roles.includes('BUSINESS_USER'),payrollAccess:!!profile?.payroll_access},
      kindLabels:labels,statusLabels,actionLabels,balance:current.balance||null,periodLinks,
      assetActionLabels:OfficeBusinessForms.assetActions,onOpenRecord:id=>open(id).catch(error=>notice(error.message,true)),
      onOpenAdvanceRequest:id=>OfficePeopleUI.openEmployeeAdvance(id).catch(error=>notice(error.message,true)),
      onSaved:id=>{$('#detail').close();notice('办理结果已保存。');render().then(()=>open(id)).catch(error=>notice(error.message,true));},
      onReload:id=>{$('#detail').close();notice('原件已保存。');open(id).catch(error=>notice(error.message,true));}});
  }
  function actionDialog(action){
    const row=current.record;
    if(action==='edit'){OfficeBusinessForms.open(kind(row),row);return;}
    if(action==='award'){if(kind(row)==='sale_quotation'){OfficeBusinessForms.open('sale_quotation_award',row).catch(error=>notice(error.message,true));return;}OfficeBusinessForms.open('award',row).catch(error=>notice(error.message,true));return;}
    if(action==='receive'){OfficeBusinessForms.open('receipt',null,{order:row}).catch(error=>notice(error.message,true));return;}
    if(action==='deliver'){OfficeBusinessForms.open('sale_delivery',null,{order:row});return;}
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-biz]');if(!b||state.page!=='office-business'||b.disabled)return;
    const action=b.dataset.biz;
    (async()=>{if(action==='group'){const groupMap={procurement:'requisition',inventory:'stock_document',finance:'overview',sales:'sale_order',payroll:'payroll_native',setup:'account'};tab=groupMap[b.dataset.group]||'overview';cursor='';query='';status='';await render();} else if(action==='tab'){tab=b.dataset.tab;cursor='';query='';status='';await render();}
      else if(action==='new')await OfficeBusinessForms.open(b.dataset.kind);
      else if(action==='new-repair-accrual')await OfficeBusinessForms.open('asset_repair_accrual',null,{repair_id:b.dataset.repairId});
      else if(action==='native-inventory-adjustment'){const inventory=(summary?.native_inventory?.items||[]).find(x=>x.id===b.dataset.stockId);if(!inventory)throw Error('原生盘点来源已刷新，请重新读取经营核对。');await OfficeBusinessForms.open('native_inventory_adjustment',null,{inventory});}
      else if(action==='new-year')await OfficeBusinessForms.open('open_year');
      else if(action==='account-mapping')await OfficeBusinessForms.open('account_mapping');
      else if(action==='open')await open(b.dataset.id);
      else if(action==='integrity-detail')await openIntegrityDetail(b.dataset.integrityPath,b.dataset.integrityId,decodeURIComponent(b.dataset.integrityQuery||''));
      else if(action==='employee-advance-legacy-adopt')openAdvanceSource('employee_advance_legacy_adoption',{loanId:b.dataset.loanId});
      else if(action==='advance-request')await OfficePeopleUI.openEmployeeAdvance(b.dataset.id);
      else if(action==='next'){cursor=b.dataset.id;await render();}
      else if(action==='reset'){query='';status='';cursor='';await render();}
      else if(action==='action')actionDialog(b.dataset.action);
      else if(action==='from-receipt')await OfficeBusinessForms.open(b.dataset.kind,null,{receipt:current.record});
      else if(action==='bill-correction')await OfficeBusinessForms.open('bill_correction',null,{bill:current.record});
      else if(action==='stock-correction')await OfficeBusinessForms.open('stock_correction',null,{stock:current.record});
      else if(action==='new-purchase-advance')await OfficeBusinessForms.open('purchase_advance',null,{order:current.record,direction:'pay'});
      else if(action==='apply-purchase-advance')await OfficeBusinessForms.open('purchase_advance_apply',null,{advance:current.record});
      else if(action==='refund-purchase-advance')await OfficeBusinessForms.open('purchase_advance',null,{advance:current.record,direction:'refund'});
      else if(action==='bill-advance-apply')await OfficeBusinessForms.open('purchase_advance_apply',null,{bill:current.record});
      else if(action==='from-order-change')await OfficeBusinessForms.open('order_change',null,{order:current.record});
      else if(action==='from-sale-order-change')await OfficeBusinessForms.open('sale_order_change',null,{order:current.record});
      else if(action==='from-settlement')await OfficeBusinessForms.open('settlement_adjustment',null,{target:current.record});
      else if(action==='from-requisition')await OfficeBusinessForms.open('quotation',null,{requisition:current.record});
      else if(action==='from-bill')await OfficeBusinessForms.open('payment',null,{bill:current.record,direction:b.dataset.direction});
      else if(action==='from-asset')await OfficeBusinessForms.open(b.dataset.kind,null,{asset:current.record,native:current.native_asset});
      else if(action==='from-expense')await OfficeBusinessForms.open('expense_settlement',null,{claimId:current.record.data.native_claim_id});
      else if(action==='from-asset-repair-payment')await OfficeBusinessForms.open('asset_repair_payment',null,{accrual:current.record});
      else if(action==='from-payroll')await OfficeBusinessForms.open('payroll_settlement',null,{accrual:current.record});
      else if(action==='from-service')await OfficeBusinessForms.open('service_credit',null,{accrual:current.record});
      else if(action==='clear-company-advance')await OfficeBusinessForms.open('service_advance_apply',null,{cash:current.record});
      else if(action==='native-obligation')await openObligation(current.record.data.native_obligation_id);
      else if(action==='payroll-release'){pendingPayroll={release:current.record.data.release_id};if($('#detail').open)$('#detail').close();tab='payroll_native';await render();}
      else if(action==='from-budget')await OfficeBusinessForms.open('budget_adjustment',null,{budget:current.record});
      else if(action==='from-sale-delivery')await OfficeBusinessForms.open(b.dataset.kind,null,{delivery:current.record,direction:b.dataset.direction});
      else if(action==='apply-sale-advance')await OfficeBusinessForms.open('sale_advance_apply',null,{advance:current.record});
      else if(action==='refund-sale-advance')await OfficeBusinessForms.open('sale_advance',null,{advance:current.record,direction:'refund'});
      else if(action==='native-expense')await OfficeUI.openCase('reimbursement',current.record.data.native_claim_id);
      else if(action==='save-report')await OfficeBusinessForms.open('report',null,{dateFrom,dateTo,filters});
    })().catch(error=>notice(error.message,true));
  });
  // The close event is queued; skip it when the drawer was already reopened (e.g. after saving).
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open){window.ErpReact?.unmount('office-business-detail');FORM_PAGES.forEach(page=>window.ErpReact?.unmount(page));}},true);
  document.addEventListener('submit',event=>{
    const form=event.target;if(state.page!=='office-business'||form.id!=='business-search')return;event.preventDefault();
    const buttons=[...form.querySelectorAll('button')];buttons.forEach(x=>x.disabled=true);
    (async()=>{if(form.id==='business-search'){const f=new FormData(form);query=f.get('q');status=f.get('status');cursor='';await render();}
    })().catch(error=>notice(error.message,true)).finally(()=>buttons.forEach(x=>x.disabled=false));
  });
  function select({group='',tab:next=''}={}){
    const preferred={procurement:'requisition',inventory:'stock_document',finance:'overview',sales:'sale_order',payroll:'payroll_native',setup:'account'};
    if(next&&labels[next])tab=next;
    else if(group){const found=catalog().find(x=>x.id===group),keys=found?found.keys.map(x=>x.key):[];if(keys.length)tab=keys.includes(preferred[group])?preferred[group]:keys[0];groupHint=group;}
    cursor='';query='';status='';
  }
  function active(){const found=catalog().find(group=>group.keys.some(x=>x.key===tab));return {tab,label:labels[tab]||'',group:found?.id||'',groupLabel:found?.label||''};}
  function catalog(roles=state.identity?.roles||[]){const isStaff=profile?staff():roles.some(x=>['ADMIN','OPERATOR','REVIEWER'].includes(x));const visible=visibleKeys(isStaff,!!profile?.payroll_access);return groupCatalog.map(group=>({id:group.id,label:group.label,hint:group.hint,keys:group.keys.filter(key=>visible.includes(key)).map(key=>({key,label:labels[key]}))})).filter(group=>group.keys.length);}
  return {select,catalog,active,render,open,mountForm,openAdvanceSource,
    statusLabels,actionLabels,leave(){generation++;current=null;window.ErpReact?.unmount('office-business-documents');window.ErpReact?.unmount('office-business-detail');window.ErpReact?.unmount('office-business-payroll');window.ErpReact?.unmount('office-business-obligations');window.ErpReact?.unmount('office-business-inventory');window.ErpReact?.unmount('office-business-overview');pendingPayroll=null;pendingObligation=null;},openObligation,scope,base,labels,money,table,td,
    async openPayroll(id=null){
      if(state.page==='office-people'&&window.OfficePeopleUI)OfficePeopleUI.leave();
      if($('#detail').open)$('#detail').close();
      state.page='office-business';state.renderedPage='office-business';state.navigationGeneration++;tab='payroll_native';
      document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-business'));
      pendingPayroll=id?{batch:id}:null;await render();
    },
    async openCashSource(kind,sourceId){
      if(!['native_cash_journal','native_cash_link'].includes(kind))return;
      if(state.page==='office-money')OfficeMoneyUI.leave();
      if($('#detail').open)$('#detail').close();
      state.page='office-business';state.renderedPage='office-business';state.navigationGeneration++;
      document.querySelectorAll('[data-page]').forEach(button=>button.classList.toggle('active',button.dataset.page==='office-business'));
      await render();await OfficeBusinessForms.open(kind,null,{sourceId});
    },
    async openEmployeeAdvanceFunding(request){
      if(state.page==='office-people')OfficePeopleUI.leave();
      if($('#detail').open)$('#detail').close();
      state.page='office-business';state.renderedPage='office-business';state.navigationGeneration++;
      document.querySelectorAll('[data-page]').forEach(button=>button.classList.toggle('active',button.dataset.page==='office-business'));
      await render();await OfficeBusinessForms.open('native_cash_journal',null,{employeeAdvance:request});
    },
    async openEmployeeAdvanceReturn(request){
      if(state.page==='office-people')OfficePeopleUI.leave();
      if($('#detail').open)$('#detail').close();
      state.page='office-business';state.renderedPage='office-business';state.navigationGeneration++;
      document.querySelectorAll('[data-page]').forEach(button=>button.classList.toggle('active',button.dataset.page==='office-business'));
      await render();await OfficeBusinessForms.open('native_cash_journal',null,{employeeAdvanceReturn:request});
    },
    async openEmployeeAdvanceSource(kind,seed={}){
      if(state.page==='office-people'&&window.OfficePeopleUI)OfficePeopleUI.leave();
      if($('#detail').open)$('#detail').close();
      state.page='office-business';state.renderedPage='office-business';state.navigationGeneration++;
      document.querySelectorAll('[data-page]').forEach(button=>button.classList.toggle('active',button.dataset.page==='office-business'));
      await render();openAdvanceSource(kind,seed);
    },
    async openDocument(id){
      if(state.page==='office')OfficeUI.leave();
      if($('#detail').open)$('#detail').close();
      state.page='office-business';state.renderedPage='office-business';state.navigationGeneration++;
      document.querySelectorAll('[data-page]').forEach(button=>button.classList.toggle('active',button.dataset.page==='office-business'));
      await render();await open(id);
    },
    profile:()=>profile,summary:()=>summary,
    async saved(row){if($('#detail').open)$('#detail').close();notice('业务记录已保存。');await render();if(row.kind!=='erp_business_report'&&row.kind!=='erp_business_book')await open(row.id);}};
})();
