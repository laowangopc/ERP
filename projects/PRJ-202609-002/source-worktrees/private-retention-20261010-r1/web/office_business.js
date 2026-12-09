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
    const fail=error=>notice(error.message,true),chains={purchase:openPurchaseChain,sales:openSalesChain,expense:openExpenseChain,asset:openAssetChain,payroll:openPayrollChain,service:openServiceChain};
    window.ErpReact.mount('office-business-overview',$('#business-body'),{initial:{dateFrom,dateTo,filters},masters:profile.historical_masters,kindLabels:labels,statusLabels,operator:operator(),
      onQuery:q=>{dateFrom=q.dateFrom;dateTo=q.dateTo;filters=q.filters;},onSummary:result=>{summary=result;},
      links:{open:id=>open(id).catch(fail),tab:key=>{tab=key;cursor='';query='';status='';render().catch(fail);},chain:(kind,id)=>chains[kind](id).catch(fail),
        financialClose:()=>openFinancialClose(summary?.financial_close_integrity?.month||dateTo.slice(0,7)).catch(fail),
        saveReport:()=>OfficeBusinessForms.open('report',null,{dateFrom,dateTo,filters}).catch(fail),
        nativeInventoryAdjustment:id=>{const inventory=(summary?.native_inventory?.items||[]).find(x=>x.id===id);if(!inventory){fail(Error('原生盘点来源已刷新，请重新读取经营核对。'));return;}OfficeBusinessForms.open('native_inventory_adjustment',null,{inventory}).catch(fail);},
        employeeAdvanceAdopt:loanId=>OfficeEmployeeAdvanceForms.open('employee_advance_legacy_adoption',null,{loanId}).catch(fail),
        periodSources:(host,data)=>OfficePeriodSources.render(data,host)}});
  }
  async function openAssetChain(assetId){
    const valid=scope();
    const params=new URLSearchParams({date_from:dateFrom,date_to:dateTo,...filters});
    const result=await api(base+'/asset-chain/'+encodeURIComponent(assetId)+'?'+params,undefined,{},valid);
    if(!valid()||!result)return;
    const item=result.item||{},j=item.journal_ids||{},v=item.journal_source_versions||{};
    const journals=[j.acquisition,...(j.depreciation||[]),...(j.disposal||[])].filter(Boolean).join('、')||'未登记';
    const versions=[v.acquisition,...(v.depreciation||[]),...(v.disposal||[])].filter(Boolean).map(x=>(x.journal_id||'未记账')+'：'+(x.version??'历史缺来源版本')).join('、')||'—';
    const rows=(label,values)=>'<tr><th>'+esc(label)+'</th><td>'+esc(Array.isArray(values)?values.join('、'):(values??'—'))+'</td></tr>';
    openDialog('固定资产链路 · '+(item.code||assetId),'<section class="panel">'+chainDownloads('/asset-chain',assetId,params,'固定资产链路')+'<p>统计区间：'+esc(result.date_from)+' 至 '+esc(result.date_to)+'</p><p>'+esc(result.basis||'按资本化、折旧、处置和总账凭证只读重建。')+'</p><table class="business-table"><tbody>'+rows('资产编号',item.code)+rows('资产名称',item.title)+rows('资本化单',item.acquisition_code)+rows('折旧单',item.depreciation_codes)+rows('处置单',item.disposal_code)+rows('资产原值',item.cost)+rows('累计折旧',item.depreciation)+rows('账面净值',item.carrying_value)+rows('处置收入',item.disposal_proceeds)+rows('总账凭证',journals)+rows('凭证来源版本',versions)+rows('链路状态',item.stage)+rows('待核对',item.problems||['当前可核对'])+'</tbody></table></section>','office-business');
  }
  async function openPayrollChain(accrualId){
    const valid=scope();
    const params=new URLSearchParams({date_from:dateFrom,date_to:dateTo,...filters});
    const result=await api(base+'/payroll-chain/'+encodeURIComponent(accrualId)+'?'+params,undefined,{},valid);
    if(!valid()||!result)return;
    const item=result.item||{},j=item.journal_ids||{},v=item.journal_source_versions||{};
    const journals=[j.accrual,...(j.settlements||[])].filter(Boolean).join('、')||'未登记';
    const versions=[v.accrual,...(v.settlements||[])].filter(Boolean).map(x=>(x.journal_id||'未记账')+'：'+(x.version??'历史缺来源版本')).join('、')||'—';
    const rows=(label,values)=>'<tr><th>'+esc(label)+'</th><td>'+esc(Array.isArray(values)?values.join('、'):(values??'—'))+'</td></tr>';
    openDialog('工资连续链路 · '+(item.code||accrualId),'<section class="panel">'+chainDownloads('/payroll-chain',accrualId,params,'工资链路')+'<p>统计区间：'+esc(result.date_from)+' 至 '+esc(result.date_to)+'</p><p>'+esc(result.basis||'按核准汇总、工资费用、付款/收回和总账凭证只读重建；不展示员工明细。')+'</p><table class="business-table"><tbody>'+rows('工资入账',item.code)+rows('核准汇总',item.release_code)+rows('工资月份',item.payroll_period)+rows('工资净额应付',item.net_due)+rows('待缴应付',item.withheld_due)+rows('其他扣款应付',item.other_due)+rows('工资已付',item.salary_paid)+rows('待缴已付',item.withheld_paid)+rows('其他扣款已付',item.other_paid)+rows('资金登记',item.settlement_codes)+rows('重复资金凭据',item.duplicate_payment_references)+rows('总账凭证',journals)+rows('凭证来源版本',versions)+rows('链路状态',item.stage)+rows('待核对',item.problems||['当前可核对'])+'</tbody></table></section>','office-business');
  }

  async function openServiceChain(accrualId){
    const valid=scope();
    const params=new URLSearchParams({date_from:dateFrom,date_to:dateTo,...filters});
    const result=await api(base+'/service-chain/'+encodeURIComponent(accrualId)+'?'+params,undefined,{},valid);
    if(!valid()||!result)return;
    const item=result.item||{},j=item.journal_ids||{},v=item.journal_source_versions||{};
    const journals=[j.accrual,...(j.credits||[]),...(j.cash||[]),...(j.advances||[]),...(j.settlements||[])].filter(Boolean).join('、')||'未登记';
    const versions=[v.accrual,...(v.credits||[]),...(v.cash||[]),...(v.advances||[]),...(v.settlements||[])].filter(Boolean).map(x=>(x.journal_id||'未记账')+'：'+(x.version??'历史缺来源版本')).join('、')||'—';
    const rows=(label,values)=>'<tr><th>'+esc(label)+'</th><td>'+esc(Array.isArray(values)?values.join('、'):(values??'—'))+'</td></tr>';
    openDialog('服务履约链路 · '+(item.code||accrualId),'<section class="panel">'+chainDownloads('/service-chain',accrualId,params,'服务履约链路')+'<p>统计区间：'+esc(result.date_from)+' 至 '+esc(result.date_to)+'</p><p>'+esc(result.basis||'按原公司往来、实际履约、抵减、资金、预付款核销、非现金差额和总账凭证只读重建。')+'</p><table class="business-table"><tbody>'+rows('履约单',item.code)+rows('原公司往来',item.native_obligation_code)+rows('对方',item.party)+rows('方向',item.direction==='payable'?'应付':'应收')+rows('履约名称',item.title)+rows('履约金额',item.total)+rows('抵减',item.credit)+rows('已结算资金',item.paid)+rows('非现金差额',item.settlement)+rows('未结净额',item.outstanding)+rows('抵减单',item.credit_codes)+rows('资金单',item.cash_codes)+rows('预付核销',item.advance_codes)+rows('总账凭证',journals)+rows('凭证来源版本',versions)+rows('链路状态',item.stage)+rows('待核对',item.problems||['当前可核对'])+'</tbody></table></section>','office-business');
  }
  async function openSalesChain(orderId){
    const valid=scope();
    const params=new URLSearchParams({date_from:dateFrom,date_to:dateTo,...filters});
    const result=await api(base+'/sales-chain/'+encodeURIComponent(orderId)+'?'+params,undefined,{},valid);
    if(!valid()||!result)return;
    const item=result.item||{},j=item.journal_ids||{},v=item.journal_source_versions||{};
    const versions=[v.delivery,...(v.returns||[]),...(v.collections||[])].filter(Boolean).map(x=>(x.journal_id||'未记账')+'：'+(x.version??'历史缺来源版本')).join('、')||'—';
    const rows=(label,values)=>'<tr><th>'+esc(label)+'</th><td>'+esc(Array.isArray(values)?values.join('、'):(values??'—'))+'</td></tr>';
    openDialog('销售订单链路 · '+(item.order_code||orderId),'<section class="panel">'+salesChainDownloads(orderId,params)+'<p>统计区间：'+esc(result.date_from)+' 至 '+esc(result.date_to)+'</p><p>'+esc(result.basis||'按订单、交付、发票、退回、收退款、库存流水和总账凭证只读重建。')+'</p><table class="business-table"><tbody>'+rows('销售订单',item.order_code)+rows('客户',item.customer)+rows('交付单',item.delivery_code||'未交付')+rows('订单变更',item.change_codes)+rows('销售发票',item.invoice_codes)+rows('销售退回',item.return_codes)+rows('客户收退款',item.collection_codes)+rows('资金凭据',item.collection_references)+rows('交付 / 退回 / 开票数量',[item.delivery_quantity,item.returned_quantity,item.invoiced_quantity].join(' / '))+rows('交付金额',item.delivered_value)+rows('退回金额',item.returned_value)+rows('开票金额',item.invoiced_total)+rows('收退款净额',item.collected_total)+rows('应收未收',item.outstanding)+rows('总账凭证',[j.delivery,...(j.returns||[]),...(j.collections||[])].filter(Boolean))+rows('凭证来源版本',versions)+rows('链路状态',item.stage)+rows('待核对',item.problems||['当前可核对'])+'</tbody></table></section>','office-business');
  }
  function purchaseChainDownloads(orderId,params){
    const links=[['xlsx','下载 Excel'],['html','下载中文报告'],['md','下载 Markdown']].map(([format,label])=>'<a class="button secondary" download href="'+base+'/purchase-chain/'+encodeURIComponent(orderId)+'/download/'+format+'?'+params.toString()+'">'+label+'</a>').join(' · ');
    return '<p class="report-actions">'+links+'<span class="muted"> 下载为当前统计区间的只读链路快照，原单和历史报告不变。</span></p>';
  }
  function expenseChainDownloads(expenseId,params){
    const links=[['xlsx','下载 Excel'],['html','下载中文报告'],['md','下载 Markdown']].map(([format,label])=>'<a class="button secondary" download href="'+base+'/expense-chain/'+encodeURIComponent(expenseId)+'/download/'+format+'?'+params.toString()+'">'+label+'</a>').join(' · ');
    return '<p class="report-actions">'+links+'<span class="muted"> 下载为当前统计区间的只读报销链路快照，原申请、付款/退款、凭证和历史报告不变。</span></p>';
  }
  function salesChainDownloads(orderId,params){
    const links=[['xlsx','下载 Excel'],['html','下载中文报告'],['md','下载 Markdown']].map(([format,label])=>'<a class="button secondary" download href="'+base+'/sales-chain/'+encodeURIComponent(orderId)+'/download/'+format+'?'+params.toString()+'">'+label+'</a>').join(' · ');
    return '<p class="report-actions">'+links+'<span class="muted"> 下载为当前统计区间的只读销售链路快照，原订单、交付、发票、收退款、凭证和历史报告不变。</span></p>';
  }
  function financialCloseDownloads(month,params){
    const links=[['xlsx','下载 Excel'],['html','下载中文报告'],['md','下载 Markdown']].map(([format,label])=>'<a class="button secondary" download href="'+base+'/financial-close-integrity/'+encodeURIComponent(month)+'/download/'+format+'?'+params.toString()+'">'+label+'</a>').join(' · ');
    return '<p class="report-actions">'+links+'<span class="muted"> 下载当前结账区间的只读快照，原凭证、报表、审批和历史报告不变。</span></p>';
  }
  function chainDownloads(path,id,params,label){
    const links=[['xlsx','下载 Excel'],['html','下载中文报告'],['md','下载 Markdown']].map(([format,text])=>'<a class="button secondary" download href="'+base+path+'/'+encodeURIComponent(id)+'/download/'+format+'?'+params.toString()+'">'+text+'</a>').join(' · ');
    return '<p class="report-actions">'+links+'<span class="muted"> 下载'+label+'只读快照，原记录、审批、凭证和历史报告不变。</span></p>';
  }
  async function openFinancialClose(month){
    const valid=scope();
    const selectedMonth=month||dateTo.slice(0,7);
    const params=new URLSearchParams({date_from:dateFrom,date_to:dateTo,...filters});
    const result=await api(base+'/financial-close-integrity/'+encodeURIComponent(selectedMonth)+'?'+params,undefined,{},valid);
    if(!valid()||!result)return;
    const item=result.item||{},statements=item.financial_statements||{},bank=item.bank_reconciliation||{};
    const rows=(label,values)=>'<tr><th>'+esc(label)+'</th><td>'+esc(Array.isArray(values)?values.join('、'):(values&&typeof values==='object'?JSON.stringify(values):values??'—'))+'</td></tr>';
    openDialog('财务结账完整性 · '+(item.month||selectedMonth),'<section class="panel">'+financialCloseDownloads(item.month||selectedMonth,params)+'<p>统计区间：'+esc(result.date_from)+' 至 '+esc(result.date_to)+'</p><p>'+esc(item.basis||'按试算平衡、管理报表、损益结转、期末来源和银行核对只读重建。')+'</p><table class="business-table"><tbody>'+rows('结账月份',item.month||selectedMonth)+rows('试算平衡',item.trial_balanced?'通过':'待核对')+rows('管理报表差额',item.statement_difference)+rows('期末来源',item.period_ready?'可结账':'待处理')+rows('损益结转',item.profit_close_count)+rows('结转凭证来源版本',item.profit_close_journal_source_version??'历史缺来源版本')+rows('资产负债表',statements.balance_sheet||'—')+rows('损益表',statements.profit_loss||'—')+rows('银行核对',bank)+rows('待核对',item.problems||['当前结账链路可核对'])+'</tbody></table></section>','office-business');
  }
  async function openExpenseChain(expenseId){
    const valid=scope();
    const params=new URLSearchParams({date_from:dateFrom,date_to:dateTo,...filters});
    const result=await api(base+'/expense-chain/'+encodeURIComponent(expenseId)+'?'+params,undefined,{},valid);
    if(!valid()||!result)return;
    const item=result.item||{},j=item.journal_ids||{},v=item.journal_source_versions||{};
    const versions=[v.accrual,...(v.settlements||[])].filter(Boolean).map(x=>(x.journal_id||'未记账')+'：'+(x.version??'历史缺来源版本')).join('、')||'—';
    const rows=(label,values)=>'<tr><th>'+esc(label)+'</th><td>'+esc(Array.isArray(values)?values.join('、'):(values??'—'))+'</td></tr>';
    openDialog('报销连续链路 · '+(item.code||expenseId),'<section class="panel">'+expenseChainDownloads(expenseId,params)+'<p>统计区间：'+esc(result.date_from)+' 至 '+esc(result.date_to)+'</p><p>'+esc(result.basis||'按原报销申请、费用入账、付款/退款、原资金归属和总账凭证只读重建。')+'</p><table class="business-table"><tbody>'+rows('费用入账',item.code)+rows('原报销申请',item.native_claim_code||item.native_claim_id)+rows('原报销申请版本',item.native_claim_version)+rows('报销人',item.claimant)+rows('申请名称',item.title)+rows('核准金额',item.total)+rows('付款合计',item.payment_total)+rows('退款合计',item.refund_total)+rows('已付款净额',item.paid)+rows('应付未付',item.outstanding)+rows('资金登记',item.settlement_codes)+rows('资金凭据',item.payment_references)+rows('总账凭证',[j.accrual,...(j.settlements||[])].filter(Boolean))+rows('凭证来源版本',versions)+rows('链路状态',item.stage)+rows('待核对',item.problems||['当前可核对'])+'</tbody></table></section>','office-business');
  }
  async function openPurchaseChain(orderId){
    const valid=scope();
    const params=new URLSearchParams({date_from:dateFrom,date_to:dateTo,...filters});
    const result=await api(base+'/purchase-chain/'+encodeURIComponent(orderId)+'?'+params,undefined,{},valid);
    if(!valid()||!result)return;
    const item=result.item||{},j=item.journal_ids||{},v=item.source_versions||{};
    const journalVersions=(item.journal_source_versions?.receipt?[(item.journal_source_versions.receipt.journal_id||'未记账')+'：'+(item.journal_source_versions.receipt.version??'历史缺来源版本')]:[])
      .concat([...(item.journal_source_versions?.bills||[]),...(item.journal_source_versions?.payments||[]),...(item.journal_source_versions?.returns||[]),...(item.journal_source_versions?.advances||[])].map(x=>(x.journal_id||'未记账')+'：'+(x.version??'历史缺来源版本'))).join('、')||'—';
    const versions=[v.requisition,v.quotation,v.order,...(v.changes||[]),v.receipt,...(v.returns||[]),...(v.bills||[]),...(v.payments||[]),...(v.pending_payments||[]),...(v.advances||[]),...(v.advance_applications||[])].filter(Boolean).map(x=>(x.code||x.id||'未命名')+'：'+(x.version??'历史缺来源版本')).join('、')||'—';
    const rows=(label,values)=>'<tr><th>'+esc(label)+'</th><td>'+esc(Array.isArray(values)?values.join('、'):(values??'—'))+'</td></tr>';
    openDialog('采购订单链路 · '+(item.order_code||orderId),'<section class="panel">'+purchaseChainDownloads(orderId,params)+'<p>统计区间：'+esc(result.date_from)+' 至 '+esc(result.date_to)+'</p><p>'+esc(result.basis||'按采购需求、报价、订单、收货库存、退货、应付、付款和总账凭证只读重建。')+'</p><table class="business-table"><tbody>'+rows('采购需求',item.requisition_code||'无需求')+rows('供应商报价',item.quotation_code||'无报价')+rows('采购订单',item.order_code)+rows('订单变更',item.change_codes)+rows('收货单',item.receipt_code||'未收货')+rows('退货单',item.return_codes)+rows('库存流水',[...(item.stock_move_ids||[]),...(item.return_stock_move_ids||[])] )+rows('应付发票',item.bill_codes)+rows('付款登记',item.payment_codes)+rows('付款资金凭据',item.payment_references)+rows('预付与核销',[...(item.advance_codes||[]),...(item.advance_application_codes||[])])+rows('收货 / 退货 / 净收 / 开票数量',[item.receipt_quantity,item.returned_quantity,item.net_receipt_quantity,item.billed_quantity].join(' / '))+rows('收货净额',item.received_value)+rows('应付含税',item.billed_total)+rows('已付款净额',item.paid_total)+rows('三单匹配',item.three_way_status)+rows('总账凭证',[j.receipt,...(j.bills||[]),...(j.payments||[]),...(j.returns||[]),...(item.advance_journal_ids||[])].filter(Boolean))+rows('凭证来源版本',journalVersions)+rows('来源版本快照',versions)+rows('链路状态',item.stage)+rows('待核对',item.problems||['当前可核对'])+'</tbody></table></section>','office-business');
  }
  async function open(id){
    generation++;const valid=scope();
    try{const result=await api(base+'/record/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!result)return;current=result;showDetail();}
    catch(error){if(valid())notice(error.message,true);}
  }
  function refLabel(refs){return Object.values(refs||{}).filter(Boolean).map(x=>x.name).join(' · ');}
  function documentBody(row,balance=null){
    const d=row.data,k=kind(row);let body='<dl class="business-facts"><div><dt>单据编号</dt><dd>'+esc(d.code)+'</dd></div><div><dt>办理状态</dt><dd>'+esc(recordState(row))+'</dd></div><div><dt>登记人</dt><dd>'+esc(d.created_by?.display_name||d.created_by?.username||'—')+'</dd></div><div><dt>业务日期</dt><dd>'+esc(d.posting_date||d.effective_on||d.order_date||d.requested_date||d.quoted_on||d.quoted_date||d.month||'—')+'</dd></div></dl>';
    if(d.title)body+='<h3>'+esc(d.title)+'</h3>';
    if(d.name)body+='<h3>'+esc(d.name)+'</h3>';
    if(d.accounting_effect==='no_amount')body+='<p>本次未产生金额变动，原单、数量和办理记录已保留。</p>';
    if(d.customer)body+='<p>客户：'+esc(d.customer.code+' · '+d.customer.name)+'</p>';
    if(k==='sale_quotation')body+='<p>报价有效期至：'+esc(d.valid_until||'待核对')+'</p>';
    if(d.quotation_id)body+='<p>来源销售报价：'+esc(d.quotation_code||d.quotation_id)+' · 保存报价版本 '+esc(d.quotation_version||'—')+'</p>';
    if(d.references)body+='<p>'+esc(refLabel(d.references))+'</p>';
    if(d.invoice_number)body+='<p>发票或结算单号：'+esc(d.invoice_number)+' · 到期日 '+esc(d.due_date)+'</p>';
    if(d.delivery_reference)body+='<p>送货单号：'+esc(d.delivery_reference)+' · 来源订单 '+esc(d.order_code)+'</p>';
    if(d.target_code)body+='<p>原单：'+esc(d.target_code)+'</p>';
    if(k==='bill_correction'){
      body+='<p>更正对象：'+esc(d.target_code||d.target_id||'—')+' · 原版本 '+esc(d.target_version??'—')+'</p>';
      if(d.replacement_code)body+='<p>更正结果：原发票已保留并冲销，替换发票 '+esc(d.replacement_code)+' 已记账。</p>';
      if(d.reversal_journal_id)body+='<p>原凭证反向凭证：'+esc(d.reversal_journal_id)+'</p>';
    }
    if(k==='stock_correction'){
      body+='<p>更正对象：'+esc(d.target_code||d.target_id||'—')+' · 原版本 '+esc(d.target_version??'—')+'</p>';
      if(d.replacement_code)body+='<p>更正结果：原库存单已保留并冲销，替换库存单 '+esc(d.replacement_code)+' 已记账。</p>';
      if(d.reversal_journal_id)body+='<p>原凭证反向凭证：'+esc(d.reversal_journal_id)+'</p>';
    }
    if(d.bank_reference)body+='<p>资金凭据编号：'+esc(d.bank_reference)+'</p>';
    if(k==='sale_advance')body+='<p>办理类型：'+(d.direction==='refund'?'原客户预收退款':'客户预收登记')+(d.advance_code?' · 原预收 '+esc(d.advance_code)+' · 原预收版本 '+esc(d.advance_version||'—'):'')+'</p>';
    if(k==='sale_advance_apply')body+='<p>原客户预收：'+esc(d.advance_code||d.advance_id)+' · 交付应收：'+esc(d.delivery_code||d.delivery_id)+' · 预收版本 '+esc(d.advance_version||'—')+' · 交付版本 '+esc(d.delivery_version||'—')+'</p><p>本次只转出客户预收并核销交付应收，不新增银行资金。</p>';
    if(k==='obligation_conclusion')body+=OfficeConclusionForms.documentBody(row);
    if(['native_cash_journal','native_cash_link'].includes(k))body+=OfficeCashForms.documentBody(row);
    if(['period_source_review','period_source_receipt'].includes(k))body+=OfficePeriodSources.documentBody(row);
    if(d.native_claim_code)body+='<p>原报销申请：'+esc(d.native_claim_code)+' · 报销人 '+esc(d.claimant)+'</p>';
    if(d.native_cash_reference)body+='<p>实际资金凭据：'+esc(d.native_cash_reference)+' · 原账户 '+esc(d.native_cash_account)+'</p>';
    if(d.release_code)body+='<p>核准薪资汇总：'+esc(d.release_code)+' · 工资月份 '+esc(d.payroll_period)+'</p>';
    if(d.native_obligation_code)body+='<p>原公司往来：'+esc(d.native_obligation_code)+' · 对方 '+esc(d.party_name)+' · '+(d.direction==='payable'?'应付':'应收')+'</p>';
    if(k==='payroll_accrual')body+=table(['项目','金额（元）'],[['工资收入总额',d.gross],['原批次扣款',d.deductions],['减少费用扣款',d.expense_reduction],['单位承担部分',d.employer_contribution],['应付工资净额',d.net],['人员款项待缴',d.withheld_due]].map(([n,v])=>'<tr>'+td(n)+td(money(v),true)+'</tr>'));
    if(d.direction&&!['sale_advance','service_accrual','service_credit','obligation_cash','service_advance_apply','purchase_advance','settlement_adjustment','native_cash_journal','native_cash_link'].includes(k))body+='<p>办理类型：'+(k==='payroll_settlement'?(({salary:'工资净额',withheld:'人员待缴款',other_deductions:'其他扣款待结算'}[d.liability])+(d.direction==='refund'?'收回':'付款登记')):k==='sale_collection'?(d.direction==='refund'?'客户退款登记':'客户收款登记'):k==='expense_settlement'?(d.direction==='refund'?'报销退款入账':'报销付款入账'):(d.direction==='refund'?'供应商退款登记':'采购付款登记'))+'</p>';
    if(d.return_reference)body+='<p>退回凭据：'+esc(d.return_reference)+(d.credit_reference?' · 红字或抵减凭据 '+esc(d.credit_reference):'')+'</p>';
    if(d.operation)body+='<p>'+(k==='budget_usage'?'预算办理：'+esc(actionLabels[d.operation]||'业务办理'):'库存办理：'+esc({issue:'领用',loss:'盘亏',transfer:'调拨',gain:'盘盈',opening:'期初登记'}[d.operation]||'库存核对'))+'</p>';
    if(d.native_stock_source){const source=d.native_stock_source;body+='<section><h3>原生盘点来源</h3><p>库存记录 '+esc(source.stock_id)+' · 盘点 '+esc(source.count_id)+' · 原生版本 '+esc(source.stock_version)+' · 预期 '+esc(source.expected)+' · 实数 '+esc(source.counted)+' · 差异 '+esc(source.difference)+'</p><p>本次库存调整引用原生盘点记录，原生库存事件、原件和历史仍保留在原工作区。</p></section>';}
    if(d.asset_code)body+='<p>资产编号：'+esc(d.asset_code)+'</p>';
    if(d.life_months)body+='<p>预计使用 '+esc(d.life_months)+' 个月 · 预计残值 '+esc(money(d.residual_value))+' 元 · 从 '+esc(d.depreciation_start)+' 起按月计提</p>';
    if(d.carrying_value)body+='<p>处置前账面净值 '+esc(money(d.carrying_value))+' 元 · 已登记回收款 '+esc(money(d.proceeds))+' 元</p>';
    if(d.native_fields)body+='<p>资产办理：'+esc(OfficeBusinessForms.assetActions[d.native_fields.action]||'资产核对')+' · '+esc(d.native_fields.occurred_on)+'</p>';
    if(balance)body+='<div class="business-metrics">'+[['原单总额',balance.total],['实际资金与预付核销净额',balance.paid],['退货抵扣',balance.credit],['非现金结算差额',balance.settlement],['未付',balance.outstanding],['待退款',balance.refund_due]].map(([name,n])=>'<div><span>'+name+'（元）</span><strong>'+esc(money(n))+'</strong></div>').join('')+'</div>';
    if(k==='order_change'){
      const old=new Map(d.order_snapshot.data.lines.map(x=>[x.id,x])),updated=new Map(d.lines.map(x=>[x.id,x]));
      body+='<p>原订单 '+esc(d.order_code)+' · 变更日期 '+esc(d.effective_on)+' · '+(d.status==='approved'?'审批已通过，原订单现按本次变更执行。':'本次尚未生效，原订单继续按原约定执行。')+'</p>'+table(['采购明细','原数量','变更后数量','原未税单价（元）','新未税单价（元）','原未税金额（元）','新未税金额（元）'],[...new Set([...old.keys(),...updated.keys()])].map(id=>{const a=old.get(id),b=updated.get(id);return '<tr>'+td((b||a).item_name)+td(a?.quantity??'—',true)+td(b?.quantity??'移除未履约行',true)+td(a?.unit_price??'—',true)+td(b?.unit_price??'—',true)+td(a?money(a.net):'—',true)+td(b?money(b.net):'—',true)+'</tr>';}));
    }
    if(d.lines&&['service_accrual','service_credit'].includes(k))body+=table(['原分期','实际履约或抵减内容','未税金额','税额','含税核准金额'],d.lines.map(x=>'<tr>'+td(x.term_key)+td(x.description)+td(money(x.net),true)+td(money(x.tax),true)+td(money(x.gross),true)+'</tr>'));
    else if(d.lines&&k==='expense_accrual')body+=table(['费用日期','类别','商家','说明','核准金额','核准意见'],d.lines.map(x=>'<tr>'+td(x.expense_on)+td(x.category)+td(x.merchant)+td(x.description)+td(money(x.amount),true)+td(x.approval_reason||'按原申请核准')+'</tr>'));
    else if(d.lines&&k==='asset_depreciation')body+=table(['资产编号','名称','原值','以前累计折旧','本次折旧'],d.lines.map(x=>'<tr>'+td(x.asset_code)+td(x.title)+td(money(x.cost),true)+td(money(x.prior_depreciation),true)+td(money(x.amount),true)+'</tr>'));
    else if(d.lines&&['budget','budget_adjustment'].includes(k))body+='<p>预算月份：'+esc(d.month)+' · '+esc({purchase:'采购承诺',expense:'费用入账'}[d.purpose])+'</p>'+table(['分配名称','归属范围','分配额度（元）'],d.lines.map(x=>'<tr>'+td(x.title)+td(refLabel(x.references))+td(money(x.amount),true)+'</tr>'));
    else if(k==='profit_close')body+='<p>结转月份：'+esc(d.month)+' · 权益科目 '+esc(d.result_account+' · '+d.result_account_name)+' · 结转净利润 '+esc(money(d.profit))+' 元</p><p>'+esc(d.basis)+'</p>'+table(['原科目','名称','原借方净余额','归属'],d.lines.map(x=>'<tr>'+td(x.account)+td(x.name)+td(money(x.balance),true)+td(refLabel(x.references))+'</tr>'));
    else if(d.lines&&['stock_document','stock_correction'].includes(k))body+=table(['品目','出库仓库','调入仓库','批次','数量','来源版本','调入仓库版本','账面金额'],d.lines.map(x=>'<tr>'+td(x.item_name||'库存品目')+td(x.warehouse_name||'—')+td(x.to_warehouse_name||'—')+td(x.lot_id||'—')+td((x.quantity||'')+' '+(x.unit||''),true)+td((x.item_version??'—')+' / '+(x.warehouse_version??'—'))+td(x.to_warehouse_version??'—')+td(x.inventory_net||x.unit_cost||'—',true)+'</tr>'));
    else if(d.lines&&!['order_change','settlement_adjustment','expense_commitment','obligation_conclusion'].includes(k))body+=table(['品目或来源','数量','未税单价','未税金额','税额','关联依据'],d.lines.map(x=>'<tr>'+td(x.item_name||x.receipt_code||'业务明细')+td((x.quantity||'')+' '+(x.unit||''),true)+td(x.unit_price||'—',true)+td(x.net||x.inventory_net||'—',true)+td(x.tax||'—',true)+td(x.receipt_code||refLabel(x.references)||'—')+'</tr>'));
    if(k==='expense_commitment')body+='<p>原报销 '+esc(d.native_claim_code)+' · 申请预算月份 '+esc(d.month)+' · '+esc(d.basis_kind==='cash_floor'?'保留原实际资金对应预算':'申请或核准金额预留')+'</p><p>费用提交入账或入账后，由费用来源替换本预留，不重复计算；当前占用以预算来源表为准。</p>'+table(['原费用明细','预留金额（元）','归属'],d.lines.map(x=>'<tr>'+td(x.description)+td(money(x.amount),true)+td(refLabel(x.references))+'</tr>'));
    if(k==='settlement_adjustment')body+='<p>'+esc(d.direction==='reduce_due'?(d.domain==='payable'?'对方减免应付款':'本方减免应收款'):(d.domain==='payable'?'本方放弃待收退款':'对方减免待退客户款'))+' · 核对编号 '+esc(d.reference)+' · '+esc({rounding:'结算抹零',agreement:'结算协议减免',uncollectible:'经核准不再追收'}[d.reason_kind])+'</p><p>差额科目：'+esc(d.difference_account+' · '+d.difference_account_name)+'</p><p>本次只核销有依据的非现金余额，不改原票金额、税额或银行收付款。</p>'+table(['原结算明细','非现金差额（元）','原单归属'],d.lines.map(x=>'<tr>'+td(x.description)+td(money(x.amount),true)+td(refLabel(x.references))+'</tr>'));
    if(k==='purchase_advance')body+='<p>'+esc(d.direction==='pay'?'库存采购预付':'原采购预付款退回')+' · 原订单 '+esc(d.order_code)+(d.advance_code?' · 原预付款 '+esc(d.advance_code):'')+'</p>'+(d.direction==='refund'?'<p>本次未用款退回 '+esc(money(d.unused_refund))+' 元</p>'+table(['原核销单','原发票','本次核销款退回（元）'],d.applications.map(x=>'<tr>'+td(x.application_code)+td(x.bill_code)+td(money(x.amount),true)+'</tr>')):'');
    if(k==='purchase_advance_apply')body+='<p>原预付款 '+esc(d.advance_code)+' · 原订单 '+esc(d.order_code)+' · 核销发票 '+esc(d.bill_code)+'</p><p>本次只核销原预付款，不再登记银行付款或费用。</p>';
    if(k==='obligation_cash')body+='<p>原流水 '+esc(d.native_cash_reference)+' · 原分期 '+esc(d.term_key)+' · '+esc(({payment:'付款',receipt:'收款',refund_in:'付款收回',refund_out:'退回收款'})[d.direction])+' · 履约核销 '+esc(money(d.applied))+' 元 · 预付预收或退回 '+esc(money(d.advance))+' 元</p>'+table(['对应履约单','原分期','核销或退回金额'],d.applications.map(x=>'<tr>'+td(x.accrual_code)+td(x.term_key)+td(money(x.amount),true)+'</tr>'));
    if(current?.cash_position)body+='<p>当前未核销的原预付或预收 '+esc(money(current.cash_position.advance))+' 元</p>';
    if(d.entries)body+=table(['摘要','科目','借方（元）','贷方（元）'],d.entries.map(x=>'<tr>'+td(x.summary)+td(x.account)+td(money(x.debit),true)+td(money(x.credit),true)+'</tr>'));
    if(d.closing_receipt)body+='<p>本次结账核对的损益结转：'+esc(d.closing_receipt.profit_close_code)+'。结账时的财务核对结果已保留，更正通过新的反结账与结转申请办理。</p>';
    if(d.allocations){
      const supplierRefund=k==='payment'&&d.direction==='refund';
      if(k==='payment'&&d.correction_of)body+='<p>付款更正原单：'+esc(d.correction_of_code||d.correction_of)+' · 原版本 '+esc(d.correction_of_version??'历史缺来源版本')+'。原付款必须先完成批准冲销并保留反向凭证。</p>';
      const columns=[k==='sale_collection'?'交付应收单号':'应付单号','金额（元）'];
      if(supplierRefund)columns.push('退款对应的原付款');
      body+=table(columns,d.allocations.map(x=>'<tr>'+td(x.delivery_code||x.bill_code)+td(money(x.amount),true)+
        (supplierRefund?'<td>'+(x.refund_of?btn('open',x.refund_of_code||'查看原付款','data-id="'+esc(x.refund_of)+'"'):'历史退款未指定原付款')+'</td>':'')+'</tr>'));
    }
    if(amount(row))body+='<p class="business-total">'+(k==='order_change'?'变更后订单含税合计：':k==='obligation_conclusion'?'本次取消未履行余量：':'单据总额：')+esc(money(amount(row)))+' 元</p>';
    if(d.approval)body+='<p>审批人：'+esc(d.approval.display_name||d.approval.username)+' · '+esc(d.approval_reason||'已核对并批准')+'</p>';
    if(d.reason||d.note||d.last_reason)body+='<p>说明：'+esc(d.last_reason||d.reason||d.note)+'</p>';
    return body;
  }
  function showDetail(){
    const row=current.record,k=kind(row),d=row.data;let actions=current.actions.map(x=>btn('action',x==='request_void'&&k==='native_cash_link'?'申请撤销关联':x==='request_void'&&k==='obligation_conclusion'?'申请撤销终结':actionLabels[x]||'办理','data-action="'+x+'"')).join(' ');
    if(k==='requisition'&&d.status==='approved'&&(operator()||profile.roles.includes('BUSINESS_USER')))actions+=btn('from-requisition','录入供应商报价');
    if(k==='order'&&d.status==='approved'&&(operator()||profile.roles.includes('BUSINESS_USER')))actions+=btn('from-order-change','申请订单变更');
    if(k==='sale_order'&&d.status==='approved'&&(operator()||profile.roles.includes('BUSINESS_USER')))actions+=btn('from-sale-order-change','申请销售订单变更');
    if(operator()&&k==='receipt'&&d.status==='posted')actions+=btn('from-receipt','登记应付发票','data-kind="bill"')+btn('from-receipt','申请退货','data-kind="return"');
    if(operator()&&k==='order'&&d.status==='approved')actions+=btn('new-purchase-advance','申请采购预付款');
    if(operator()&&k==='bill'&&d.status==='posted')actions+=btn('bill-advance-apply','用原预付款核销');
    if(operator()&&current.purchase_advance_position)actions+=btn('apply-purchase-advance','核销原预付款')+btn('refund-purchase-advance','登记原预付款退回');
    if(operator()&&k==='bill'&&d.status==='posted')actions+=btn('from-bill','申请付款','data-direction="pay"')+btn('from-bill','登记退款申请','data-direction="refund"')+btn('bill-correction','申请应付更正');
    if(operator()&&k==='stock_document'&&d.status==='posted')actions+=btn('stock-correction','申请库存更正');
    if(operator()&&k==='fixed_asset'&&d.status==='active')actions+=btn('from-asset','办理保管或处置','data-kind="asset_operation"')+btn('from-asset','登记处置核销','data-kind="asset_disposal"');
    if(operator()&&k==='expense_accrual'&&d.status==='posted')actions+=btn('from-expense','登记报销资金入账');
    if(operator()&&k==='asset_repair_accrual'&&d.status==='posted')actions+=btn('from-asset-repair-payment','登记维修付款或退款');
    if(operator()&&k==='payroll_accrual'&&d.status==='posted')actions+=btn('from-payroll','申请薪资付款或收回');
    if(operator()&&k==='service_accrual'&&d.status==='posted')actions+=btn('from-service','登记履约抵减');
    if(operator()&&['bill','service_accrual','sale_delivery'].includes(k)&&d.status==='posted')actions+=btn('from-settlement','登记非现金结算差额');
    if(k==='settlement_adjustment')actions+=btn('open','查看原结算单','data-id="'+esc(d.target_id)+'"');
    if(operator()&&current.cash_position)actions+=btn('clear-company-advance','核销本笔预付或预收');
    if(d.native_obligation_id)actions+=btn('native-obligation','查看原公司往来');
    if(k==='payroll_accrual'&&profile?.payroll_access)actions+=btn('payroll-release','查看原汇总审批');
    if(operator()&&k==='budget'&&d.status==='approved')actions+=btn('from-budget','申请调整预算');
    if(operator()&&k==='sale_delivery'&&d.status==='posted')actions+=btn('from-sale-delivery','登记销售发票','data-kind="sale_invoice"')+btn('from-sale-delivery','登记销售退回','data-kind="sale_return"')+btn('from-sale-delivery','登记客户收款','data-kind="sale_collection" data-direction="receipt"')+btn('from-sale-delivery','登记客户退款','data-kind="sale_collection" data-direction="refund"')+btn('from-sale-delivery','用客户预收核销','data-kind="sale_advance_apply"');
    if(operator()&&k==='sale_advance'&&d.status==='posted'&&d.direction==='receive')actions+=btn('apply-sale-advance','核销客户预收')+btn('refund-sale-advance','登记原预收退款');
    if(d.native_claim_id)actions+=btn('native-expense','查看原报销申请');
    if((['draft','returned'].includes(d.status)&&current.actions.includes('edit')&&(!['payroll_accrual','payroll_settlement'].includes(k)||admin()))||(k==='bill'&&['pending','approved','posted'].includes(d.status)&&operator()))actions+=btn('upload','补充原件');
    const head='<div class="actions">'+actions+'</div>',main=documentBody(row,current.balance);let body=head+main;
    if(current.service_positions)body+='<section><h3>分期履约与会计资金核对</h3>'+table(['原分期','到期日','核准金额','抵减','实际资金与预付核销净额','非现金差额','未结净额','待付或待收','待退款'],current.service_positions.map(x=>'<tr>'+td(x.term_key)+td(x.due_date)+td(money(x.gross),true)+td(money(x.credit),true)+td(money(x.paid),true)+td(money(x.settlement),true)+td(money(x.balance),true)+td(money(x.outstanding),true)+td(money(x.refund_due),true)+'</tr>'))+'</section>';
    if(current.purchase_advance_position){const p=current.purchase_advance_position;body+='<section><h3>原采购预付款核对</h3>'+table(['原预付金额','累计核销','已关联未用款退回','已关联核销款退回','账面未用'],['<tr>'+td(money(d.total),true)+td(money(p.applied),true)+td(money(p.refunded_unused),true)+td(money(p.refunded_applied),true)+td(money(p.unused),true)+'</tr>'])+'</section>';}
    if(current.purchase_budget_preview){const p=current.purchase_budget_preview;
      const decision={pass:'预算预检通过',blocked:'预算不足，提交或审批会被拦截',no_budget:'暂无已批准采购预算',not_applicable:'订单不再占用预算'}[p.decision]||'待核对';
      body+='<section><h3>采购预算预检</h3><p>'+esc(decision)+' · '+esc(p.month||'')+' · '+esc(p.basis||'')+'</p>'+table(['预算单号','预算版本','控制总额','当前占用','可用额度','本订单占用','异常'],(p.plans||[]).map(x=>'<tr>'+td(x.code)+td(x.version)+td(money(x.limit),true)+td(money(x.used),true)+td(money(x.remaining),true)+td(money(x.matched_amount),true)+td((x.violations||[]).join('；')||'当前可核对')+'</tr>'))+(p.problems?.length?'<p class="muted">'+esc(p.problems.join('；'))+'</p>':'')+'</section>';
    }
    if(current.payroll_balance){const p=current.payroll_balance;body+='<section><h3>工资及待缴款核对</h3>'+table(['款项','核准应付','已付或已缴净额','尚未结清'],[['工资净额',p.salary_due,p.salary_paid,p.salary_outstanding],['人员待缴款',p.withheld_due,p.withheld_paid,p.withheld_outstanding]].map(([n,a,b,c])=>'<tr>'+td(n)+td(money(a),true)+td(money(b),true)+td(money(c),true)+'</tr>'))+'</section>';}
    if(current.budget_position){const p=current.budget_position;body+='<section><h3>额度核对</h3><p>'+esc(p.basis)+'</p><p>总额 '+esc(money(p.limit))+' 元 · 当前占用 '+esc(money(p.used))+' 元 · 可用 '+esc(money(p.remaining))+' 元</p>'+table(['分配名称','归属范围','分配额度','占用','可用'],p.lines.map(x=>'<tr>'+td(x.title)+td(refLabel(x.references))+td(money(x.limit),true)+td(money(x.used),true)+td(money(x.remaining),true)+'</tr>'))+budgetSources(p.sources)+'</section>';}
    if(current.budget_usage){const p=current.budget_usage;body+='<section><h3>当时保存的占用依据</h3><p>总额 '+esc(money(p.limit))+' 元 · 占用 '+esc(money(p.used))+' 元 · 可用 '+esc(money(p.remaining))+' 元 · 保存时间 '+esc(d.recorded_at)+'</p>'+budgetSources(p.sources)+'</section>';}
    if(current.stock_movement){const m=current.stock_movement;body+='<section><h3>实物流转</h3><p>'+esc(m.item_code+' · '+m.item_name)+' · '+esc(m.warehouse)+'</p>'+table(['日期','数量变动','账面金额变动','来源单'],['<tr>'+td(d.posting_date)+td(d.quantity+' '+m.unit,true)+td(money(d.value),true)+td(d.source_code)+'</tr>'])+(d.value==='0.00'?'<p>本次只变动实物数量，未改变账面金额。</p>':'')+'</section>';}
    if(current.receivable){const p=current.receivable;body+='<div class="business-metrics">'+[['交付应收',p.total],['退回抵减',p.credit],['已收净额',p.collected],['非现金结算差额',p.settlement],['应收未收',p.outstanding],['待退款',p.refund_due]].map(([label,value])=>'<div><span>'+esc(label)+'（元）</span><strong>'+esc(money(value))+'</strong></div>').join('')+'</div>';}
    if(current.sale_advance_position){const p=current.sale_advance_position;body+='<section><h3>客户预收余额核对</h3>'+table(['原预收金额','已核销','已退款','未核销'],['<tr>'+td(money(p.total),true)+td(money(p.applied),true)+td(money(p.refunded),true)+td(money(p.unused),true)+'</tr>'])+'</section>';}
    if(current.native_asset){const n=current.native_asset.data;body+='<section><h3>资产实物台账</h3><p>当前状态：'+esc({available:'可领用',loaned:'领用中',repair:'维修中',lost:'已核准丢失',disposed:'已处置'}[n.status]||'待核对')+' · 位置 '+esc(n.location||'未登记')+'</p>'+table(['日期','办理事项','经办人','说明'],(n.asset_history||[]).map(h=>'<tr>'+td(h.occurred_on||h.at)+td(OfficeBusinessForms.assetActions[h.action]||{fulfill:'验收入库'}[h.action]||'资产变更')+td(h.actor_identity?.display_name||h.actor)+td(h.note)+'</tr>'))+'</section>';}
    if(window.ErpReact?.has('office-business-detail')){
      // React renders the action bar, originals, related records and history; the kind-specific
      // body above stays classic (escaped HTML). Buttons keep using the data-biz delegation.
      openDialog((labels[k]||'业务记录')+' · '+d.code,'<div id="business-detail-host"></div>','office-business');
      window.ErpReact.mount('office-business-detail',$('#business-detail-host'),{base,detail:current,
        permissions:{operator:!!operator(),admin:!!admin(),businessUser:!!profile?.roles.includes('BUSINESS_USER'),payrollAccess:!!profile?.payroll_access},
        kindLabels:labels,statusLabels,actionLabels,bodyHtml:main,panelsHtml:body.slice(head.length+main.length),balance:current.balance||null});
      return;
    }
    body+='<section><h3>原件</h3><ul>'+(current.originals||[]).map(file=>file.error?'<li>'+esc(file.error)+'</li>':'<li><a href="'+base+'/record/'+k+'/'+encodeURIComponent(row.id)+'/originals/'+encodeURIComponent(file.id)+'">'+esc(file.filename)+'</a> · '+esc(file.reason)+'</li>').join('')+'</ul></section>';
    if(current.private_originals)body+='<p>薪资原件由有薪资资料权限的管理员保管；本页仅展示核准汇总和资金记录。</p>';
    if(d.native_claim_id)body+='<p>原费用票据、核准依据和资金原件保留在原报销申请，可通过上方“查看原报销申请”核对。</p>';
    body+='<section><h3>关联单据与处理凭证</h3>'+table(['类型','编号','状态','查看'],current.related.map(r=>'<tr>'+td(labels[kind(r)]||(kind(r)==='stock_move'?'库存流水':'业务记录'))+td(r.data.code)+td(recordState(r))+'<td>'+btn('open','查看','data-id="'+esc(r.id)+'"')+'</td></tr>'))+'</section>';
    body+='<section><h3>修改与审批历史</h3>'+table(['历史版本','办理事项','办理人','原因','查看'],current.history.map((h,i)=>'<tr>'+td('修改前第 '+h.data.subject_version+' 版')+td(actionLabels[h.data.action]||'业务变更')+td(h.data.actor.display_name||h.data.actor.username)+td(h.data.reason)+'<td>'+btn('revision','查看修改前内容','data-index="'+i+'"')+'</td></tr>'))+'</section>';
    openDialog((labels[k]||'业务记录')+' · '+d.code,body,'office-business');
  }
  function actionDialog(action){
    const row=current.record;
    if(action==='edit'){OfficeBusinessForms.open(kind(row),row);return;}
    if(action==='award'){if(kind(row)==='sale_quotation'){OfficeSalesForms.open('sale_quotation_award',row);return;}OfficeBusinessForms.open('award',row);return;}
    if(action==='receive'){OfficeBusinessForms.open('receipt',null,{order:row});return;}
    if(action==='deliver'){OfficeBusinessForms.open('sale_delivery',null,{order:row});return;}
    const dates=['request_void'].includes(action)?'<label>冲销记账日期<input type="date" name="posting_date" value="'+esc(today())+'" required></label>':'';
    const bank=action==='register'?'<label>银行流水或实际支付凭据编号<input name="bank_reference" maxlength="120" required></label><p>此处登记已经发生的资金结果，不向银行发送付款指令。</p>':'';
    openDialog(actionLabels[action]+' · '+row.data.code,'<form id="business-action" data-action="'+action+'" data-key="'+esc(key())+'">'+dates+bank+'<label>意见或原因<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><label class="check-row"><input type="checkbox" required>我已核对原单及本次办理内容</label><button type="submit">'+esc(actionLabels[action])+'</button></form>','office-business');
  }
  function budgetSources(rows){return table(['来源单号','原单日期','分配归属','承诺或待入账','已入账金额','占用','计入依据','查看'],rows.map(x=>'<tr>'+td(x.source_code)+td(x.source_date)+td(x.allocation_title)+td(money(x.reserved),true)+td(money(x.recognized),true)+td(money(x.amount),true)+td(x.basis)+'<td>'+btn('open','查看原单','data-id="'+esc(x.source_id)+'"')+'</td></tr>'));}
  async function act(form){
    const action=form.dataset.action,row=current.record,valid=scope(true);const data=new FormData(form),fields={};
    if(action==='request_void')fields.posting_date=data.get('posting_date');
    if(action==='register')fields.bank_reference=data.get('bank_reference');
    const result=await api(base+'/record/'+kind(row)+'/'+encodeURIComponent(row.id)+'/actions/'+action,{key:form.dataset.key,version:row.version,reason:data.get('reason'),fields}, {},valid);
    if(!valid()||!result)return;$('#detail').close();notice('办理结果已保存。');await render();await open(result.id);
  }
  async function upload(form){
    const valid=scope(true),row=current.record,k=kind(row),file=form.elements.file.files[0];if(!file)throw Error('请选择原件。');
    const response=await fetch(base+'/record/'+k+'/'+encodeURIComponent(row.id)+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form.dataset.key,'X-Record-Version':String(row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(form.elements.reason.value)},body:file});
    if(!valid())return;const result=await response.json();if(!response.ok)throw Error(typeof result.detail==='string'?result.detail:'上传未完成，请重试。');
    $('#detail').close();notice('原件已保存。');await open(row.id);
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
    else if(action==='sales-chain-detail')await openSalesChain(b.dataset.orderId);
    else if(action==='purchase-chain-detail')await openPurchaseChain(b.dataset.orderId);
      else if(action==='financial-close-detail')await openFinancialClose(summary?.financial_close_integrity?.month||dateTo.slice(0,7));
      else if(action==='expense-chain-detail')await openExpenseChain(b.dataset.expenseId);
      else if(action==='asset-chain-detail')await openAssetChain(b.dataset.assetId);
      else if(action==='payroll-chain-detail')await openPayrollChain(b.dataset.accrualId);
      else if(action==='service-chain-detail')await openServiceChain(b.dataset.accrualId);
      else if(action==='employee-advance-legacy-adopt')await OfficeEmployeeAdvanceForms.open('employee_advance_legacy_adoption',null,{loanId:b.dataset.loanId});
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
      else if(action==='from-sale-order-change')await OfficeSalesForms.open('sale_order_change',null,{order:current.record});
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
      else if(action==='apply-sale-advance')await OfficeSalesForms.open('sale_advance_apply',null,{advance:current.record});
      else if(action==='refund-sale-advance')await OfficeSalesForms.open('sale_advance',null,{advance:current.record,direction:'refund'});
      else if(action==='native-expense')await OfficeUI.openCase('reimbursement',current.record.data.native_claim_id);
      else if(action==='save-report')await OfficeBusinessForms.open('report',null,{dateFrom,dateTo,filters});
      else if(action==='revision'){const r=current.history[Number(b.dataset.index)];if(r)openDialog('修改前第 '+r.data.subject_version+' 版',documentBody({id:r.data.subject_id,kind:r.data.subject_kind,data:r.data.snapshot}),'office-business');}
      else if(action==='upload')openDialog('补充业务原件','<form id="business-upload" data-key="'+esc(key())+'"><label>原件<input type="file" name="file" accept=".pdf,.jpg,.jpeg,.png,.xlsx,.docx" required></label><label>上传说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><button type="submit">保存原件</button></form>','office-business');
    })().catch(error=>notice(error.message,true));
  });
  document.addEventListener('close',event=>{if(event.target?.id==='detail')window.ErpReact?.unmount('office-business-detail');},true);
  document.addEventListener('submit',event=>{
    const form=event.target;if(state.page!=='office-business'||!['business-search','business-action','business-upload'].includes(form.id))return;event.preventDefault();
    const buttons=[...form.querySelectorAll('button')];buttons.forEach(x=>x.disabled=true);
    (async()=>{if(form.id==='business-search'){const f=new FormData(form);query=f.get('q');status=f.get('status');cursor='';await render();}
      else if(form.id==='business-action')await act(form);else await upload(form);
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
  return {select,catalog,active,render,open,
    // Parity checks for the React document body (read-only, no state change).
    documentBodyHtml:(row,balance=null)=>documentBody(row,balance),statusLabels,actionLabels,leave(){generation++;current=null;window.ErpReact?.unmount('office-business-documents');window.ErpReact?.unmount('office-business-detail');window.ErpReact?.unmount('office-business-payroll');window.ErpReact?.unmount('office-business-obligations');window.ErpReact?.unmount('office-business-inventory');window.ErpReact?.unmount('office-business-overview');pendingPayroll=null;pendingObligation=null;},openObligation,scope,base,labels,money,table,td,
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
      await render();await OfficeEmployeeAdvanceForms.open(kind,null,seed);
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
