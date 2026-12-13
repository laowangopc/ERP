'use strict';
window.OfficeBusinessForms=(()=>{
  let context=null,requestNumber=0;
  const key=()=>crypto.randomUUID();
  const assetActions={loan:'领用资产',return:'归还资产',transfer:'保管人交接',locate:'变更保管位置',repair_start:'送修登记',repair_finish:'维修结果',dispose_request:'申请资产处置',dispose_approve:'核准资产处置',dispose_complete:'登记实际处置结果',dispose_cancel:'撤销待办处置'};
  const ui=()=>OfficeBusinessUI;
  const input=(label,name,value='',type='text',attributes='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value??'')+'" '+attributes+' '+(required?'required':'')+'></label>';
  const select=(label,name,options,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+options.map(o=>'<option value="'+esc(o.id)+'" '+(String(value??'')===String(o.id)?'selected':'')+'>'+esc(o.label)+'</option>').join('')+'</select></label>';
  const qty=(label,name,value='0')=>input(label,name,value,'number','min="0" step="0.000001"');
  const price=(label,name,value='0')=>input(label,name,value,'number','min="0" step="0.000001"');
  const catalog=(rows)=>rows.map(r=>({id:r.id,label:r.data.code+' · '+r.data.name}));
  const reason=()=>'<label>办理说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label>';
  const dec=value=>{if(!/^-?\d+(?:\.\d{1,6})?$/.test(String(value??'')))return null;const neg=String(value).startsWith('-');const [a,b='']=String(value).replace(/^-/,'').split('.');return BigInt(a)*1000000n*(neg?-1n:1n)+BigInt(b.padEnd(6,'0'))*(neg?-1n:1n);};
  const positive=value=>{const n=dec(value);return n!==null&&n>0n;};
  const cents=value=>{const n=dec(value);return n===null?0n:n/10000n;};
  const strMoney=n=>(n<0n?'-':'')+(n<0n?-n:n)/100n+'.'+String((n<0n?-n:n)%100n).padStart(2,'0');
  const addDays=(value,days)=>{const date=new Date(String(value||'')+'T00:00:00Z');if(Number.isNaN(date.getTime()))return value;date.setUTCDate(date.getUTCDate()+Number(days||0));return date.toISOString().slice(0,10);};
  const refs=(values={},supplierRequired=false,historical=false)=>Object.entries({organization:'组织',supplier:'供应商',project:'项目',cost_center:'成本中心'}).map(([k,label])=>select(label,'ref_'+k,(historical?context.profile.historical_masters[k]:context.profile.masters[k]).map(x=>({id:x.id,label:x.code+' · '+x.name+(historical&&x.status!=='active'?'（历史资料）':'')})),values[k]?.id||values[k]||'',k==='supplier'&&supplierRequired)).join('');
  const repairRefs=(values={},historical=true)=>Object.entries({organization:'组织',project:'项目',cost_center:'成本中心'}).map(([k,label])=>select(label,'ref_'+k,(historical?context.profile.historical_masters[k]:context.profile.masters[k]).map(x=>({id:x.id,label:x.code+' · '+x.name+(historical&&x.status!=='active'?'（历史资料）':'')})),values[k]?.id||values[k]||'',false)).join('');
  function sourceOptions(kind){return (context.sources[kind]||[]).map(r=>({id:r.id,label:r.data.code+' · '+(r.data.title||r.data.invoice_number||r.data.delivery_reference||'')}));}
  function billBalance(bill,direction){const d=bill.data,balance=cents(d.totals.total)-cents(d.paid_total)-cents(d.credit_total)-cents(d.settlement_total||'0');return strMoney(direction==='refund'?(balance<0n?-balance:0n):(balance>0n?balance:0n));}
  function lineMarkup(kind,line={}){
    const id=line.id||key(),operation=context.operation||'issue';let body='';
    if(['requisition','order'].includes(kind))body=select('品目','item_id',catalog(context.profile.items),line.item_id)+select('收货仓库','warehouse_id',catalog(context.profile.warehouses),line.warehouse_id)+qty('采购数量','quantity',line.quantity||'1')+price(kind==='requisition'?'预算未税单价（元，可填零）':'未税单价（元）','unit_price',line.unit_price||(kind==='requisition'?'0':''))+price('税额比例（%）','tax_rate',line.tax_rate||'0');
    if(kind==='quotation')body='<p>'+esc(line.item_name)+'</p>'+qty('报价数量','quantity',line.quantity||'0')+price('报价未税单价（元）','unit_price',line.unit_price||'')+price('税额比例（%）','tax_rate',line.tax_rate||'0');
    if(kind==='award')body='<p>'+esc(line.item_name)+' · 报价单价 '+esc(line.unit_price)+' 元</p>'+qty('本次下单数量','quantity',line.quantity||'0');
    if(kind==='receipt')body='<p>'+esc(line.item_name)+' · 订单计划数量 '+esc(line.quantity)+' '+esc(line.unit||'')+'</p>'+qty('本次实收数量','quantity',line.remaining||'0');
    if(['bill','bill_correction'].includes(kind))body='<p>'+esc(line.item_name)+' · '+esc(line.receipt_code||'收货记录')+'</p>'+qty('本次开票数量','quantity',line.quantity||line.available_quantity||'0')+price('发票未税单价（元）','unit_price',line.unit_price||'')+price('税额比例（%）','tax_rate',line.tax_rate||'0');
    if(kind==='payment'){
      body=select('应付发票','bill_id',sourceOptions('bill'),line.bill_id)+input('本次结算金额（元）','amount',line.amount||'0.00','number','min="0.01" step="0.01"');
      body+='<fieldset data-refund-source'+(context.direction==='refund'?'':' hidden disabled')+'><legend>原付款</legend>'+
        select('本次退款对应的付款单','refund_of',[],null)+
        input('按付款单号查找','refund_query','','search','maxlength="80"',false)+
        '<button type="button" data-biz-form="find-refund-source">查找原付款</button><p class="small muted" data-refund-result role="status">请选择应付发票。</p></fieldset>';
    }
    if(kind==='return')body='<p>'+esc(line.item_name)+' · '+esc(line.bill_code||'未开票部分')+' · 可选数量 '+esc(line.available_quantity||line.quantity||'0')+'</p>'+qty('本次退货数量','quantity',line.quantity||'0');
    if(kind==='manual_journal')body=input('分录摘要','summary',line.summary||'','text','maxlength="200"')+select('会计科目','account',context.profile.accounts.filter(r=>!['inventory','grni','payable','receivable','advance','customer_advance','fixed_asset','depreciation','expense_payable','payroll_payable','payroll_deductions','payroll_other_deductions','employee_advance_receivable','profit_result'].includes(r.data.purpose)).map(r=>({id:r.data.code,label:r.data.code+' · '+r.data.name})),line.account)+input('借方金额（元）','debit',line.debit||'0.00','number','min="0" step="0.01"')+input('贷方金额（元）','credit',line.credit||'0.00','number','min="0" step="0.01"');
    if(['stock_document','stock_correction'].includes(kind)){
      const outgoing=['issue','loss','transfer'].includes(operation);
      body=outgoing?select('可用库存批次','lot_choice',context.lots.map((x,i)=>({id:String(i),label:x.item_name+' · '+x.warehouse_name+' · '+x.source_codes.join('、')+' · '+x.quantity+' '+x.unit})),line.lot_choice):select('品目','item_id',catalog(context.profile.items),line.item_id)+select('入库仓库','warehouse_id',catalog(context.profile.warehouses),line.warehouse_id)+price('单位账面成本（元，可填零）','unit_cost',line.unit_cost||'');
      body+=qty('办理数量','quantity',line.quantity||'1');
      if(operation==='transfer')body+=select('调入仓库','to_warehouse_id',catalog(context.profile.warehouses),line.to_warehouse_id);
    }
    return '<fieldset class="business-line" data-line-id="'+esc(id)+'"><legend>业务明细</legend><div class="business-form-grid">'+body+'</div><button type="button" data-biz-form="remove-line">移除此明细</button></fieldset>';
  }
  function appendLine(kind,line={}){
    const box=$('#business-lines');if(!box)return;
    box.insertAdjacentHTML('beforeend',lineMarkup(kind,line));box.lastElementChild._source={...line};
    if(kind==='payment'&&context.direction==='refund'&&line.bill_id){
      loadRefundSources(box.lastElementChild,{selected:line.refund_of}).catch(error=>notice(error.message,true));
    }
  }
  async function loadRefundSources(line,{query='',selected=''}={}){
    const billId=field(line,'bill_id'),list=line.querySelector('[name="refund_of"]'),status=line.querySelector('[data-refund-result]');
    const prior=context,guard=ui().scope(true),ticket=(line._refundRequest||0)+1;
    line._refundRequest=ticket;
    const current=()=>guard()&&context===prior&&line.isConnected&&line._refundRequest===ticket&&
      context.direction==='refund'&&field(line,'bill_id')===billId;
    list.innerHTML='<option value="">请选择</option>';
    if(!billId){status.textContent='请选择应付发票。';return;}
    status.textContent='正在读取原付款…';
    try{
      const result=await api(ui().base+'/supplier-refund-sources/'+encodeURIComponent(billId)+'?'+new URLSearchParams({q:query}),undefined,{},current);
      if(!current()||!result)return;
      for(const source of result.items){
        const option=document.createElement('option');option.value=source.id;
        option.textContent=source.code+' · '+source.posting_date+' · 原付款未退 '+source.unrefunded+' 元';
        list.append(option);
      }
      list.value=selected;
      if(!list.value)list.selectedIndex=0;
      status.textContent=result.items.length?'请选择实际退款所对应的付款单。':'没有可选原付款。请核对单号，或从原预付款办理退回。';
    }catch(error){
      if(current()){status.textContent='原付款未能读取，请重新查找。';throw error;}
    }
  }
  async function sources(kind,valid,q=''){
    const result=await api(ui().base+'/documents/'+kind+'?'+new URLSearchParams({status:kind==='fixed_asset'?'active':['requisition','order'].includes(kind)?'approved':'posted',limit:'100',q}),undefined,{},valid);
    return result?.items||[];
  }
  async function open(kind,row=null,seed={}){
    const number=++requestNumber,baseGuard=ui().scope(),valid=()=>baseGuard()&&number===requestNumber,profile=ui().profile();if(!profile)return;
    if(kind==='obligation_conclusion')return ui().mountForm('office-business-conclusion-form','往来余量取消与最终结清',{row,sourceId:seed.sourceId||null,decision:seed.decision||null,
      onOpenRecord:id=>ui().open(id).catch(error=>notice(error.message,true))});
    if(['social_rule','social_enrollment','social_contribution','social_settlement'].includes(kind))return ui().mountForm('office-business-social-form',ui().labels[kind],{kind});
    if(['employee_advance_expense_clearance','employee_advance_payroll_offset','employee_advance_legacy_adoption'].includes(kind))return ui().openAdvanceSource(kind,seed);
    if(['native_cash_journal','native_cash_link'].includes(kind))return ui().mountForm('office-business-cash-form',ui().labels[kind],{kind,row,sourceId:seed.sourceId||null,
      employeeAdvance:seed.employeeAdvance||null,employeeAdvanceReturn:seed.employeeAdvanceReturn||null,accounts:profile.accounts,masters:profile.masters,kindLabels:ui().labels,kindLabel:ui().labels[kind]});
    if(kind==='order_change')return ui().mountForm('office-business-purchase-change-form',(row?'修改':'新建')+'采购订单变更',{row,orderId:seed.order?.id||null,
      items:profile.items||[],warehouses:profile.warehouses||[],historicalMasters:profile.historical_masters});
    if(kind==='period_source_review'){
      const month=row?.data.month||seed.month,sourceKey=row?.data.source_key||seed.sourceKey;
      if(!month||!sourceKey)throw Error('请从期末来源清单选择一项待核对事项。');
      const decision=row?.data.decision||seed.decision;
      return ui().mountForm('office-business-period-source-form',{performance_checked:'期末履约核对',cross_period:'期末跨期处理',native_purchase_excluded:'原生采购不纳入 ERP 确认'}[decision]||ui().labels[kind],
        {row,month,sourceKey,onOpenRecord:id=>ui().open(id).catch(error=>notice(error.message,true))});
    }
    if(kind==='settlement_adjustment')return ui().mountForm('office-business-settlement-form',(row?'修改':'新建')+'非现金结算差额',{row,
      target:seed.target?{id:seed.target.id,kind:seed.target.kind,code:seed.target.data?.code||''}:null,accounts:profile.accounts,bookAccounts:profile.book[0]?.data.accounts||{}});
    if(['purchase_advance','purchase_advance_apply'].includes(kind))return ui().mountForm('office-business-purchase-advance-form',(row?'修改':'新建')+ui().labels[kind],{kind,row,
      orderId:seed.order?.id||null,advanceId:seed.advance?.id||null,direction:seed.direction||null,billId:seed.bill?.id||null,billCode:seed.bill?.data.code||null,
      accounts:profile.accounts,defaultBank:profile.book[0]?.data.accounts?.bank||'',kindLabel:ui().labels[kind]});
    if(kind.startsWith('sale_')){
      // 销售与收款 forms are React (office-business-sales-form); the host keeps the dialog and the after-save refresh.
      if(kind==='sale_delivery'&&!(row?.data.order_id||seed.order?.id))throw Error('请从已批准的销售订单登记交付。');
      if(kind==='sale_order_change'&&!(seed.order||row?.data.order_snapshot))throw Error('请从已批准的销售订单申请变更。');
      const title=kind==='sale_quotation_award'?'报价中标生成销售订单':(row?'修改':'新建')+ui().labels[kind];
      return ui().mountForm('office-business-sales-form',title,{kind,row,order:seed.order||null,delivery:seed.delivery||null,advance:seed.advance||null,direction:seed.direction||null,
        customers:profile.customers||[],items:profile.items||[],warehouses:profile.warehouses||[],masters:profile.masters,accounts:profile.accounts,
        defaultBank:profile.book[0]?.data.accounts?.bank||'',kindLabel:title});
    }
    if(['budget','budget_adjustment'].includes(kind)){
      // 预算表单 is React; the host keeps the dialog and the after-save refresh.
      if(kind==='budget_adjustment'&&!(row?.data.budget_id||seed.budget?.id))throw Error('请从已批准的预算发起调整。');
      return ui().mountForm('office-business-budget-form',(row?'修改':'新建')+ui().labels[kind],{kind,row,budgetId:seed.budget?.id||null,
        masters:profile.masters,historicalMasters:profile.historical_masters,kindLabel:ui().labels[kind]});
    }
    if(['payroll_accrual','payroll_settlement'].includes(kind))return ui().mountForm('office-business-payroll-accounting-form',(row?'修改':'新建')+ui().labels[kind],{kind,row,accrualId:seed.accrual?.id||null,
      masters:profile.masters,accounts:profile.accounts,kindLabel:ui().labels[kind]});
    if(['service_accrual','service_credit'].includes(kind))return ui().mountForm('office-business-service-form',(row?'修改':'新建')+ui().labels[kind],{kind,row,sourceId:(kind==='service_accrual'?seed.sourceId:seed.accrual?.id)||null,
      masters:profile.masters,historicalMasters:profile.historical_masters,customers:profile.customers,kindLabel:ui().labels[kind]});
    if(['obligation_cash','service_advance_apply'].includes(kind))return ui().mountForm('office-business-service-cash-form',(row?'修改':'新建')+ui().labels[kind],{kind,row,
      sourceId:seed.sourceId||null,allocationId:seed.allocationId||null,cashId:seed.cash?.id||null,accrualId:seed.accrual?.id||null,
      masters:profile.masters,accounts:profile.accounts,customers:profile.customers,kindLabel:ui().labels[kind]});
    const c={kind,row,seed,profile,sources:{},lots:[],operation:row?.data.operation||'issue'};
    if(['bill','bill_correction','return'].includes(kind))c.sources.receipt=await sources('receipt',valid);
    if(kind==='payment')c.sources.bill=await sources('bill',valid);
    if(kind==='asset_repair_accrual'){
      const result=await api(ui().base+'/asset-repair-sources?limit=100',undefined,{},valid);
      if(!valid()||!result)return;c.sources.repair=result.items||[];
    }
    if(kind==='asset_repair_payment'){
      c.sources.repair_accrual=await sources('asset_repair_accrual',valid);
      c.sources.repair_payment=await sources('asset_repair_payment',valid);
    }
    if(kind==='quotation')c.sources.requisition=await sources('requisition',valid);
    if(['expense_accrual','expense_settlement'].includes(kind)){
      const result=await api(ui().base+'/expense-sources?limit=100',undefined,{},valid);if(!valid())return;c.expenseSources=result?.items||[];
      const claimId=row?.data.native_claim_id||seed.claimId;
      if(claimId){c.expenseBasis=await api(ui().base+'/expense-sources/'+encodeURIComponent(claimId),undefined,{},valid);if(!valid())return;
        if(c.expenseBasis&&!c.expenseSources.some(x=>x.id===claimId))c.expenseSources.unshift(c.expenseBasis.source);}
    }
    if(kind==='asset_depreciation')c.sources.fixed_asset=(await sources('fixed_asset',valid)).filter(x=>cents(x.data.cost)>cents(x.data.residual_value));
    if(['asset_operation','asset_disposal'].includes(kind)){
      const assetId=row?.data.asset_id||seed.asset?.id;if(!assetId)throw Error('请从资产财务卡片发起办理。');
      const result=await api(ui().base+'/record/'+encodeURIComponent(assetId),undefined,{},valid);if(!valid()||!result)return;
      c.asset=result.record;c.native=result.native_asset;
      if(kind==='asset_operation'){
        const workers=await api(ui().base+'/asset-employees?limit=100',undefined,{},valid);if(!valid())return;c.employees=workers?.items||[];
      }
    }
    if(['stock_document','stock_correction','asset_acquisition','native_inventory_adjustment'].includes(kind)){
      const d=today(),result=await api(ui().base+'/summary?'+new URLSearchParams({date_from:d.slice(0,4)+'-01-01',date_to:d}),undefined,{},valid);
      const stockLots=result?.stock||[];
      // A correction may need to select the original lot even when later
      // movements have reduced its current balance to zero. The server
      // re-evaluates availability after reversing the retained source.
      c.lots=kind==='stock_correction'?stockLots:stockLots.filter(x=>positive(x.quantity));
    }
    if(!valid())return;context=c;
    const d=row?.data||{},postingDate=seed.receipt?.data.posting_date>today()?seed.receipt.data.posting_date:today();
    let body='',initial=[];
    if(kind==='book')body=input('公司名称','company_name','','text','maxlength="120"')+input('会计年度','year',today().slice(0,4),'number','min="2000" max="2100" step="1"')+'<p>币种为人民币。初始科目可在会计科目页核对和调整；原有业务和资金记录保留。</p><label class="check-row"><input type="checkbox" name="confirmed" required>我已核对本公司的账套设置</label>';
    else if(kind==='open_year')body=input('新开会计年度','year',today().slice(0,4),'number','min="2000" max="2100" step="1"');
    else if(kind==='account_mapping')body='<p>业务单据将使用所选科目记账。已有余额的库存、往来和资产科目须先结清后调整。</p>'+profile.account_purposes.map(({purpose,name})=>{const code=profile.book[0].data.accounts[purpose]||'';return select(name,'mapping_'+purpose,profile.accounts.filter(x=>x.data.purpose===purpose).map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),code,Boolean(code));}).join('');
    else if(kind==='report')body=input('开始日期','date_from',seed.dateFrom||today(),'date')+input('结束日期','date_to',seed.dateTo||today(),'date')+'<fieldset><legend>归属筛选（可选）</legend>'+refs(seed.filters||{},false,true)+'</fieldset>';
    else if(['item','warehouse','account','customer'].includes(kind)){
      body=(row?'':input('编号','code',d.code||'','text','maxlength="40"'))+input('名称','name',d.name||'','text','maxlength="120"');
      if(row)body+=select('启用状态','status',[{id:'active',label:'启用'},{id:'inactive',label:'停用'}],d.status);
      if(kind==='item')body+=(row?'':input('计量单位','unit',d.unit||'','text','maxlength="20"'))+input('规格','specification',d.specification||'','text','maxlength="200"',false);
      if(kind==='warehouse')body+=input('位置','location',d.location||'','text','maxlength="200"',false);
      if(kind==='account'&&!row){
        body+=select('科目类别','category',[{id:'asset',label:'资产'},{id:'liability',label:'负债'},{id:'equity',label:'权益'},{id:'income',label:'收入'},{id:'expense',label:'费用'}]);
        body+=select('业务用途','purpose',context.profile.account_purposes.map(x=>({id:x.purpose,label:x.name})));
      }
    }else if(['requisition','order'].includes(kind)){
      body=input('采购名称','title',d.title||'','text','maxlength="120"')+input('订单日期','order_date',d.order_date||today(),'date')+input('计划到货日期','expected_date',d.expected_date||today(),'date')+'<fieldset><legend>归属与供应商</legend>'+refs(d.references,true)+'</fieldset><label>采购说明<textarea name="note" maxlength="1000">'+esc(d.note||'')+'</textarea></label>';
      if(kind==='requisition')body=input('需求名称','title',d.title||'','text','maxlength="120"')+input('申请日期','requested_date',d.requested_date||today(),'date')+input('需要日期','needed_date',d.needed_date||today(),'date')+'<fieldset><legend>需求归属</legend>'+refs(d.references)+'</fieldset><label>需求说明<textarea name="note" maxlength="1000">'+esc(d.note||'')+'</textarea></label>';
      initial=d.lines||[{}];
    }else if(kind==='quotation'){
      context.requisition=seed.requisition||null;context.requisitionId=d.requisition_id||seed.requisition?.id||null;
      body=(context.requisitionId?'<p>来源需求：'+esc(d.requisition_code||seed.requisition.data.code)+'</p>':select('采购需求','requisition_source',sourceOptions('requisition'),'',false)+'<button type="button" data-biz-form="add-requisition">加入需求明细</button>')+select('报价供应商','supplier_id',profile.masters.supplier.map(x=>({id:x.id,label:x.code+' · '+x.name})),d.references?.supplier?.id)+input('报价日期','quoted_date',d.quoted_date||today(),'date')+input('有效截止日期','valid_until',d.valid_until||today(),'date')+input('供应商报价凭据编号','reference',d.reference||'','text','maxlength="120"');
      initial=d.lines||[];
      if(!row&&seed.requisition)initial=seed.requisition.data.lines.map(x=>({...x,id:key(),requisition_line_id:x.id,unit_price:''}));
    }else if(kind==='award'){
      body='<p>来源报价：'+esc(d.code)+' · 已选供应商 '+esc(d.references.supplier.name)+'</p><p>累计下单数量不能超过原需求；保存后仍须提交订单审批。</p>'+input('订单日期','order_date',today(),'date')+input('计划到货日期','expected_date',today(),'date');initial=d.lines;
    }else if(kind==='receipt'){
      const order=seed.order;if(!order)throw Error('请从已批准的订单登记收货。');context.order=order;
      const detail=await api(ui().base+'/record/'+encodeURIComponent(order.id),undefined,{},valid);if(!valid())return;
      context.order=detail.record;
      body='<p>来源订单：'+esc(order.data.code)+' · '+esc(order.data.title)+'</p>'+input('收货记账日期','posting_date',order.data.order_date>today()?order.data.order_date:today(),'date')+input('送货单或验收凭据编号','delivery_reference','','text','maxlength="120"');
      initial=order.data.lines.map(x=>({...x,id:key(),order_line_id:x.id,remaining:String((dec(x.quantity)||0n)-(dec(detail.received[x.id]||'0')||0n))})).map(x=>({...x,remaining:decimalQuantity(x.remaining)})).filter(x=>positive(x.remaining));
    }else if(['bill','bill_correction'].includes(kind)){
      const sourceBill=seed.bill||row;
      if(kind==='bill_correction'&&!sourceBill)throw Error('请从已记账的应付发票发起更正。');
      if(kind==='bill_correction')context.target=sourceBill;
      const sourceData=sourceBill?.data||d,supplierId=sourceData.references?.supplier?.id||seed.receipt?.data.references.supplier.id||'',supplier=profile.historical_masters.supplier.find(x=>x.id===supplierId),termDays=Number(supplier?.supplier_profile?.payment_term_days||0),invoiceDate=sourceData.invoice_date||postingDate,suggestedDue=sourceData.due_date||addDays(invoiceDate,termDays);
      body=select('原收货供应商','supplier_id',profile.historical_masters.supplier.map(x=>({id:x.id,label:x.code+' · '+x.name+(x.status!=='active'?'（历史资料）':'')})),supplierId)+input('发票或结算单号','invoice_number',sourceData.invoice_number||'','text','maxlength="100"')+input('开具日期','invoice_date',invoiceDate,'date')+input('到期日期','due_date',suggestedDue,'date')+input('记账日期','posting_date',sourceData.posting_date||postingDate,'date')+(supplier&&termDays?'<p class="small muted">供应商档案账期 '+esc(String(termDays))+' 天，已据此填入到期日建议；如本张发票有单独约定，可直接修改。</p>':'<p class="small muted">当前供应商未登记账期天数，请按发票或合同约定填写到期日。</p>');
      body+=select('增加收货来源','receipt_source',sourceOptions('receipt'),'',false)+'<button type="button" data-biz-form="add-receipt">加入收货明细</button>';initial=sourceData.lines||[];
    }else if(kind==='payment'){
      context.direction=d.direction||seed.direction||'pay';
      body=select('办理类型','direction',[{id:'pay',label:'采购付款'},{id:'refund',label:'供应商退款'}],context.direction)+input('记账日期','posting_date',d.posting_date||today(),'date')+select('银行科目','bank_account',profile.accounts.filter(x=>x.data.purpose==='bank').map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),d.bank_account||profile.book[0].data.accounts.bank)+input('更正的原付款单编号（可选）','correction_code',d.correction_of?seed.correction_code||'':'','text','maxlength="50"',false);
      initial=d.allocations||[seed.bill?{bill_id:seed.bill.id,amount:billBalance(seed.bill,context.direction)}:{}];
      if(seed.bill&&!context.sources.bill.some(x=>x.id===seed.bill.id))context.sources.bill.unshift(seed.bill);
    }else if(kind==='asset_repair_accrual'){
      const selected=d.repair_id||seed.repair_id||'';
      body=select('原生资产维修来源','repair_source',c.sources.repair.map(x=>({id:x.repair_id,label:x.asset_code+' · '+x.asset_title+' · '+x.vendor+' · '+x.cost+' 元 · 完成 '+x.repair_closed})),selected)+
        input('应付记账日期','posting_date',d.posting_date||today(),'date')+
        select('供应商','supplier_id',profile.historical_masters.supplier.map(x=>({id:x.id,label:x.code+' · '+x.name+(x.status!=='active'?'（历史资料）':'')})),d.references?.supplier?.id||'')+
        repairRefs(d.references)+input('维修费用名称','description',d.description||'资产维修费用','text','maxlength="160"')+
        input('维修服务方与供应商关系说明','party_relation',d.party_relation||'','text','maxlength="1000"',false)+
        input('维修发票或结算单号（可留空）','invoice_number',d.invoice_number||'','text','maxlength="100"',false)+
        input('开具日期（有单号时填写）','invoice_date',d.invoice_date||'','date','',false)+
        '<p>来源金额、维修完成日期和原件由原生资产台账提供。应付审批会绑定原生维修版本，费用进入正式总账。</p>';
    }else if(kind==='asset_repair_payment'){
      const accrualId=d.asset_repair_accrual_id||seed.accrual?.id||'';
      body=select('资产维修应付','repair_accrual',c.sources.repair_accrual.map(x=>({id:x.id,label:x.data.code+' · '+x.data.asset_code+' · '+x.data.total+' 元'})),accrualId)+
        select('办理类型','direction',[{id:'payment',label:'维修付款'},{id:'refund',label:'维修退款'}],d.direction||seed.direction||'payment')+
        input('记账日期','posting_date',d.posting_date||today(),'date')+
        select('银行科目','bank_account',profile.accounts.filter(x=>x.data.purpose==='bank').map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),d.bank_account||profile.book[0].data.accounts.bank)+
        input('本次金额（元）','amount',d.amount||'','number','min="0.01" step="0.01"')+
        select('退款对应的原付款','original_payment_id',c.sources.repair_payment.filter(x=>x.data.asset_repair_accrual_id===accrualId&&x.data.direction==='payment').map(x=>({id:x.id,label:x.data.code+' · '+x.data.amount+' 元 · '+x.data.posting_date})),d.original_payment_id||'',false)+
        '<p>退款只允许选择同一维修应付的已登记付款，并受原付款剩余金额限制。</p>';
    }else if(kind==='return'){
      body=input('退货记账日期','posting_date',d.posting_date||postingDate,'date')+input('退货凭据编号','return_reference',d.return_reference||'','text','maxlength="120"')+select('增加退货来源','receipt_source',sourceOptions('receipt'),'',false)+'<button type="button" data-biz-form="add-receipt">加入可退明细</button>';initial=d.lines||[];
    }else if(kind==='native_inventory_adjustment'){
      const n=seed.inventory;if(!n||n.adjustment_status!=='待形成ERP调整'||n.count_status!=='resolved')throw Error('请选择已核准且仍待办理的盘点差异。');
      context.inventory=n;
      const difference=dec(n.count_difference||'0'),operation=difference>0n?'gain':'loss';context.operation=operation;
      const matchingItem=profile.items.find(x=>x.data.code===n.code||x.data.name===n.title);
      const matchingWarehouse=profile.warehouses.find(x=>x.data.name===n.location);
      const lotOptions=c.lots;
      body='<p>原生盘点：'+esc(n.code+' · '+n.title)+' · '+esc(n.count_on||'—')+' · 盘点 '+esc(n.count_expected)+' / '+esc(n.counted)+' '+esc(n.unit)+'，差异 '+esc(n.count_difference)+' '+esc(n.unit)+'</p>'+
        '<input type="hidden" name="operation" value="'+esc(operation)+'">'+input('调整记账日期','posting_date',n.count_on&&n.count_on>today()?n.count_on:today(),'date')+
        select('ERP品目','item_id',catalog(profile.items),matchingItem?.id||'')+
        select('ERP仓库','warehouse_id',catalog(profile.warehouses),matchingWarehouse?.id||'')+
        (operation==='loss'?select('对应库存批次','lot_choice',lotOptions.map(x=>({id:x.lot_id,label:x.item_name+' · '+x.warehouse_name+' · '+x.lot_id+' · '+x.quantity+' '+x.unit})),lotOptions.length===1?lotOptions[0].lot_id:''):input('对应库存批次','lot_id','','text','maxlength="160"'))+
        (operation==='gain'?price('盘盈单位成本（元）','unit_cost','0.00'):'')+
        '<fieldset><legend>业务归属</legend>'+refs({})+'</fieldset><p>请核对 ERP 品目、仓库、批次和成本。保存后会保留盘点来源并生成库存调整草稿，继续按库存审批流程提交和记账。</p>';
    }else if(kind==='stock_document'){
      body=select('办理类型','operation',[{id:'issue',label:'领用出库'},{id:'loss',label:'盘亏'},{id:'transfer',label:'仓库调拨'},{id:'gain',label:'盘盈'},{id:'opening',label:'期初库存'}],context.operation)+input('记账日期','posting_date',d.posting_date||today(),'date')+'<fieldset><legend>业务归属</legend>'+refs(d.references)+'</fieldset>';
      initial=(d.lines||[{}]).map(x=>({...x,lot_choice:String(context.lots.findIndex(l=>l.lot_id===x.lot_id&&l.item_id===x.item_id&&l.warehouse_id===x.warehouse_id))}));
    }else if(kind==='stock_correction'){
      const sourceStock=seed.stock||row;
      if(!sourceStock)throw Error('请从已记账的库存单发起更正。');
      context.target=sourceStock;const sourceData=sourceStock.data;context.operation=sourceData.operation;
      body='<p>原库存单：'+esc(sourceData.code)+' · '+esc({issue:'领用出库',loss:'盘亏',transfer:'仓库调拨',gain:'盘盈',opening:'期初库存'}[sourceData.operation]||'库存办理')+'</p><input type="hidden" name="operation" value="'+esc(sourceData.operation)+'">'+input('更正记账日期','posting_date',sourceData.posting_date||today(),'date')+'<fieldset><legend>业务归属</legend>'+refs(sourceData.references)+'</fieldset><p class="small muted">原库存流水和原凭证会保留；审批通过后按本次新明细生成替换库存单。</p>';
      initial=(sourceData.lines||[]).map(x=>({...x,lot_choice:String(context.lots.findIndex(l=>l.lot_id===x.lot_id&&l.item_id===x.item_id&&l.warehouse_id===x.warehouse_id))}));
    }else if(['expense_accrual','expense_settlement'].includes(kind)){
      const source=context.expenseBasis?.source;
      body=select('已核准的报销申请','expense_source',expenseSourceOptions(),source?.id||'')+'<button type="button" data-biz-form="load-expense">读取当前原单与核准结果</button>'+input('查找报销原单','expense_query','','text','maxlength="160"',false)+'<button type="button" data-biz-form="find-expense">按编号或名称查找</button><p id="business-expense-result" class="muted"></p><section id="business-expense-preview">'+expensePreview(context.expenseBasis)+'</section>'+input('记账日期','posting_date',d.posting_date||today(),'date');
      if(kind==='expense_accrual')body+='<fieldset><legend>原报销预算归属</legend>'+refs(d.references||c.expenseBasis?.budget_commitment?.references,false,true)+'</fieldset><p>沿用原申请预算归属。需要调整时先在原报销申请按流程退回、核对归属并重新审批；入账不会重复预留。</p>';
      else body=body+select('已确认的付款或退款归属','expense_allocation',expenseAllocationOptions(context.expenseBasis),d.native_allocation_id||'')+select('对应银行科目','bank_account',profile.accounts.filter(x=>x.data.purpose==='bank').map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),d.bank_account||profile.book[0].data.accounts.bank)+'<p>只按原报销中已确认的实际资金归属入账，不重复生成付款指令。</p>';
    }else if(kind==='asset_acquisition'){
      const selected=context.lots.findIndex(x=>x.lot_id===d.lot_id&&x.item_id===d.item_id&&x.warehouse_id===d.warehouse_id);
      body=select('资本化库存批次','lot_choice',context.lots.map((x,i)=>({id:String(i),label:x.item_name+' · '+x.warehouse_name+' · '+x.source_codes.join('、')+' · 可用 '+x.quantity+' '+x.unit})),selected<0?'':String(selected))+input('资产编号','asset_code',d.asset_code||'','text','maxlength="40"')+input('资产名称','title',d.title||'','text','maxlength="120"')+input('入账日期','posting_date',d.posting_date||today(),'date')+input('保管位置','location',d.location||'','text','maxlength="160"')+input('序列号（可选）','serial',d.serial||'','text','maxlength="160"',false)+input('预计使用月数','life_months',d.life_months||'36','number','min="1" max="600" step="1"')+input('预计残值（元）','residual_value',d.residual_value||'0.00','number','min="0" step="0.01"')+input('开始折旧月份','depreciation_start',d.depreciation_start||nextMonth(today().slice(0,7)),'month')+'<p>每份入账申请对应一件资产，成本从库存批次计价；零成本也保留实物卡片。有可折旧金额时从下一月份起按累计金额分配，单月可为零。</p><fieldset><legend>资产归属</legend>'+refs(d.references)+'</fieldset>';
    }else if(kind==='asset_depreciation'){
      context.selectedAssets=new Set((d.lines||[]).map(x=>x.asset_id));
      body=input('计提月份','month',d.month||previousMonth(),'month')+input('折旧记账日期','posting_date',d.posting_date||today(),'date')+'<p>须从各资产的开始月份依次计提，记账日期不能早于计提月末。更正后的新记录须晚于原冲销。金额由原值、残值和已计提记录计算。</p><label>选择本次资产<select name="asset_ids" multiple size="8" required>'+assetOptions(context.sources.fixed_asset,context.selectedAssets)+'</select></label>'+input('查找资产','source_query','','text','maxlength="160"',false)+'<button type="button" data-biz-form="find-assets">查找并加入可选资产</button><p id="business-source-result" class="muted">可按住 Ctrl 选择多件资产。</p>';
    }else if(kind==='asset_operation'){
      body='<p>资产：'+esc(context.asset.data.code+' · '+context.asset.data.title)+' · 当前位置 '+esc(context.native.data.location||'未登记')+'</p>'+select('办理事项','asset_action',Object.entries(assetActions).map(([id,label])=>({id,label})),d.native_fields?.action||'locate')+input('实际办理日期','occurred_on',d.native_fields?.occurred_on||today(),'date')+'<div id="asset-operation-fields">'+assetOperationFields(d.native_fields?.action||'locate',d.native_fields||{})+'</div><p>保存后补充本次依据原件，再提交审批；处置结果与原保管、维修记录均保留。</p>';
    }else if(kind==='asset_disposal'){
      body='<p>资产：'+esc(context.asset.data.code+' · '+context.asset.data.title)+' · 实际处置回收款 '+esc(context.native.data.disposal?.recovery_amount||'0.00')+' 元</p>'+input('核销记账日期','posting_date',d.posting_date||today(),'date')+select('回收款银行科目','bank_account',profile.accounts.filter(x=>x.data.purpose==='bank').map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),d.bank_account||profile.book[0].data.accounts.bank,false)+input('实际收款凭据编号（无回收款可留空）','bank_reference',d.bank_reference||'','text','maxlength="120"',false)+'<p>请先完成实物处置并计提至处置月份的折旧；此处登记实际回收款，不向银行发起收款。</p>';
    }else if(kind==='manual_journal'){
      body=input('记账日期','posting_date',d.posting_date||today(),'date')+'<fieldset><legend>业务归属</legend>'+refs(d.entries?.[0]?.dimensions)+'</fieldset>';initial=d.entries||[{},{}];
    }else if(kind==='profit_close'){
      body=input('结转月份','month',d.month||today().slice(0,7),'month')+'<p>权益科目：'+esc(profile.book[0].data.accounts.profit_result||'尚未设置，请先由管理员创建权益科目并设置业务用途')+'</p><p>保存时自动读取原总账，核对收入和费用未结转余额。由另一审批人核准后，在所选月份最后一天结转；无金额月份保留核对记录。来源有变化时重新保存，原结转及历史报告继续保留。</p>';
    }else throw Error('请从对应业务入口办理。');
    if(['bill','return','payment'].includes(kind)||kind==='quotation'&&!context.requisitionId)body+=input('查找更多来源单据','source_query','','text','maxlength="160"',false)+'<button type="button" data-biz-form="find-source">按编号或名称查找来源</button><p id="business-source-result" class="muted"></p>';
    const hasLines=['requisition','quotation','award','order','receipt','bill','bill_correction','payment','return','stock_document','stock_correction','manual_journal'].includes(kind);
    if(hasLines)body+='<div id="business-lines"></div>'+(['requisition','order','payment','bill_correction','stock_document','stock_correction','manual_journal'].includes(kind)?'<button type="button" data-biz-form="add-line">增加明细</button>':'');
    body+=reason()+'<button type="submit" class="primary">保存'+(row?'修改':'记录')+'</button>';
    openDialog((row?'修改':'新建')+(ui().labels[kind]||{book:'业务账套',open_year:'会计年度',report:'汇总报告'}[kind]||'业务记录'),'<form id="business-document" data-key="'+esc(key())+'"><div class="business-form-grid">'+body+'</div></form>','office-business');
    if(kind==='expense_accrual')expenseRefs($('#business-document'),c.expenseBasis);
    for(const line of initial)appendLine(kind,line);
    if(seed.receipt)await addReceipt(seed.receipt.id);
  }
  function decimalQuantity(s){const n=BigInt(s),sign=n<0n?'-':'';const a=n<0n?-n:n;return sign+a/1000000n+'.'+String(a%1000000n).padStart(6,'0');}
  function nextMonth(m){const [y,n]=m.split('-').map(Number);return String(n===12?y+1:y)+'-'+String(n===12?1:n+1).padStart(2,'0');}
  function previousMonth(){const [y,m]=today().split('-').map(Number);return String(m===1?y-1:y)+'-'+String(m===1?12:m-1).padStart(2,'0');}
  function assetOptions(rows,chosen){return rows.map(x=>'<option value="'+esc(x.id)+'" '+(chosen.has(x.id)?'selected':'')+'>'+esc(x.data.code+' · '+x.data.title)+'</option>').join('');}
  function expenseSourceOptions(){return (context.expenseSources||[]).map(x=>({id:x.id,label:x.code+' · '+x.title+' · '+x.claimant+(x.accounting_active?'（费用已入账）':'')}));}
  function expenseRefs(form,basis){
    if(context.kind!=='expense_accrual')return;const held=basis?.budget_commitment?.status==='reserved'?basis.budget_commitment:null;
    for(const name of ['organization','supplier','project','cost_center']){const el=form.querySelector('[name="ref_'+name+'"]');if(!el)continue;el.disabled=Boolean(held);if(held)el.value=held.references[name]?.id||'';}
  }
  function expenseAllocationOptions(basis){return (basis?.settlements||[]).filter(x=>!x.accounting_active).map(x=>({id:x.id,label:(x.direction==='payment'?'付款':'退款')+' · '+x.reference+' · '+x.amount+' 元'}));}
  function expensePreview(basis){
    if(!basis)return '<p>请选择报销申请，读取当前核准结果后再保存。</p>';
    const approved=new Map(basis.approved_amounts.map(x=>[x.key,x]));
    return '<h3>'+esc(basis.source.code+' · '+basis.source.title)+'</h3><p>报销人 '+esc(basis.source.claimant)+' · 核准合计 '+esc(basis.source.approved)+' 元</p><p>'+(basis.budget_commitment?.status==='reserved'?'原申请预算月份 '+esc(basis.budget_commitment.month)+'；入账沿用原预算归属。':'原申请预算尚未核对或未恢复，请先在原报销申请办理“核对预算”。')+'</p>'+ui().table(['费用日期','费用类别','商家','说明','核准金额','核准意见'],basis.lines.map(x=>'<tr>'+ui().td(x.expense_on)+ui().td(x.category)+ui().td(x.merchant)+ui().td(x.description)+ui().td(approved.get(x.key)?.amount||'0.00',true)+ui().td(approved.get(x.key)?.reason||'按原申请核准')+'</tr>'));
  }
  function assetOperationFields(action,d={}){
    if(['loan','return','transfer'].includes(action))return (action==='return'?'':select('新保管人','employee_id',(context.employees||[]).map(x=>({id:x.id,label:x.code+' · '+x.name})),d.employee_id)+input('查找在职人员','employee_query','','text','maxlength="160"',false)+'<button type="button" data-biz-form="find-employee">按工号或姓名查找</button><p id="business-employee-result" class="muted"></p>')+input('实际保管位置','location',d.location||context.native.data.location||'','text','maxlength="160"');
    if(action==='locate')return input('新保管位置','location',d.location||'','text','maxlength="160"');
    if(action==='repair_start')return input('维修服务商','vendor',d.vendor||'','text','maxlength="120"')+input('预计完成日期','due',d.due||today(),'date')+input('送修批准依据','approval_reference',d.approval_reference||'','text','maxlength="300"');
    if(action==='repair_finish')return select('维修后状况','outcome',[{id:'working',label:'可正常使用'},{id:'damaged',label:'仍有损坏'}],d.outcome||'working')+input('实际维修费（元）','amount',d.amount||'0.00','number','min="0" step="0.01"');
    if(action==='dispose_approve')return input('处置批准依据','approval_reference',d.approval_reference||'','text','maxlength="300"');
    if(action==='dispose_complete')return input('实际回收款（元）','amount',d.amount||'0.00','number','min="0" step="0.01"');
    return '';
  }
  async function addReceipt(id){
    const valid=ui().scope(true),form=$('#business-document');if(!id||!form)throw Error('请选择收货来源。');
    const basis=await api(ui().base+'/receipt-basis/'+encodeURIComponent(id)+'?'+new URLSearchParams({posting_date:form.elements.posting_date.value}),undefined,{},valid);
    if(!valid()||!basis)return;
    const billLike=['bill','bill_correction'].includes(context.kind);
    const lines=billLike?basis.billable_lines:basis.return_options;
    if(!lines.length)throw Error(billLike?'此收货没有可开票数量。':'此收货暂时没有可退数量，请核对库存和已退记录。');
    for(const line of lines)appendLine(context.kind,{...line,id:key(),receipt_code:basis.receipt.data.code,...(context.kind==='return'?{quantity:'0'}:{})});
  }
  // The remainder collects typed form values; no business amounts are trusted from previews.
  function field(form,name){return form.querySelector('[name="'+name+'"]')?.value??'';}
  function refValues(form){return Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,field(form,'ref_'+k)||null]));}
  function lineValues(form){
    return [...form.querySelectorAll('.business-line')].map(el=>{
      const val=n=>field(el,n),id=el.dataset.lineId,s=el._source||{},k=context.kind;
      if(['requisition','order'].includes(k))return {id,item_id:val('item_id'),warehouse_id:val('warehouse_id'),quantity:val('quantity'),unit_price:val('unit_price'),tax_rate:val('tax_rate')};
      if(k==='quotation')return {id,requisition_line_id:s.requisition_line_id,quantity:val('quantity'),unit_price:val('unit_price'),tax_rate:val('tax_rate')};
      if(k==='award')return {id,quantity:val('quantity')};
      if(k==='receipt')return {id,order_line_id:s.order_line_id,quantity:val('quantity')};
      if(['bill','bill_correction'].includes(k))return {id,receipt_id:s.receipt_id,receipt_line_id:s.receipt_line_id||s.id,quantity:val('quantity'),unit_price:val('unit_price'),tax_rate:val('tax_rate')};
      if(k==='return')return {id,receipt_id:s.receipt_id,receipt_line_id:s.receipt_line_id,quantity:val('quantity'),bill_id:s.bill_id||null};
      if(k==='payment'){
        const bill=context.sources.bill.find(x=>x.id===val('bill_id'));
        if(!bill)throw Error('请选择应付发票。');
        const allocation={id,bill_id:bill.id,bill_version:bill.version,amount:val('amount')};
        if(context.direction==='refund'){
          allocation.refund_of=val('refund_of');
          if(!allocation.refund_of)throw Error('请选择退款对应的原付款单。');
        }
        return allocation;
      }
      if(k==='manual_journal')return {id,account:val('account'),summary:val('summary'),debit:val('debit'),credit:val('credit'),references:refValues(form)};
      if(['stock_document','stock_correction'].includes(k)){
        const operation=field(form,'operation');
        if(['issue','loss','transfer'].includes(operation)){
          const lot=context.lots[Number(val('lot_choice'))];if(!lot||val('lot_choice')==='')throw Error('请选择可用库存批次。');
          return {id,item_id:lot.item_id,warehouse_id:lot.warehouse_id,lot_id:lot.lot_id,quantity:val('quantity'),...(operation==='transfer'?{to_warehouse_id:val('to_warehouse_id')}:{})};
        }
        return {id,item_id:val('item_id'),warehouse_id:val('warehouse_id'),quantity:val('quantity'),unit_cost:val('unit_cost')};
      }
      return {};
    }).filter(x=>!['receipt','bill','return'].includes(context.kind)||positive(x.quantity));
  }
  async function submit(form){
    const c=context,valid=ui().scope(true),k=c.kind;let data={};
    if(k==='book')data={company_name:field(form,'company_name'),year:Number(field(form,'year')),currency:'CNY',confirmed:form.elements.confirmed.checked};
    if(k==='open_year')data={year:Number(field(form,'year'))};
    if(k==='account_mapping')data=Object.fromEntries(c.profile.account_purposes.map(x=>[x.purpose,field(form,'mapping_'+x.purpose)]).filter(([,code])=>code));
    if(k==='report')data={date_from:field(form,'date_from'),date_to:field(form,'date_to'),filters:Object.fromEntries(Object.entries(refValues(form)).filter(([,v])=>v))};
    if(['item','warehouse','account','customer'].includes(k)){
      data={name:field(form,'name'),...(c.row?{status:field(form,'status')}:{code:field(form,'code')})};
      if(k==='item')Object.assign(data,{specification:field(form,'specification'),...(!c.row?{unit:field(form,'unit')}:{})});
      if(k==='warehouse')data.location=field(form,'location');
      if(k==='account'&&!c.row)Object.assign(data,{category:field(form,'category'),purpose:field(form,'purpose')});
    }
    if(k==='order')data={title:field(form,'title'),order_date:field(form,'order_date'),expected_date:field(form,'expected_date'),references:refValues(form),note:field(form,'note'),lines:lineValues(form)};
    if(k==='requisition')data={title:field(form,'title'),requested_date:field(form,'requested_date'),needed_date:field(form,'needed_date'),references:refValues(form),note:field(form,'note'),lines:lineValues(form)};
    if(k==='quotation')data={requisition_id:c.requisitionId,supplier_id:field(form,'supplier_id'),quoted_date:field(form,'quoted_date'),valid_until:field(form,'valid_until'),reference:field(form,'reference'),lines:lineValues(form)};
    if(k==='award')data={order_date:field(form,'order_date'),expected_date:field(form,'expected_date'),lines:lineValues(form)};
    if(k==='receipt')data={order_id:c.order.id,posting_date:field(form,'posting_date'),delivery_reference:field(form,'delivery_reference'),lines:lineValues(form)};
    if(k==='bill')data={supplier_id:field(form,'supplier_id'),invoice_number:field(form,'invoice_number'),invoice_date:field(form,'invoice_date'),due_date:field(form,'due_date'),posting_date:field(form,'posting_date'),lines:lineValues(form)};
    if(k==='bill_correction')data={bill_id:c.target.id,bill_version:c.target.version,supplier_id:field(form,'supplier_id'),invoice_number:field(form,'invoice_number'),invoice_date:field(form,'invoice_date'),due_date:field(form,'due_date'),posting_date:field(form,'posting_date'),lines:lineValues(form)};
    if(k==='return')data={posting_date:field(form,'posting_date'),return_reference:field(form,'return_reference'),lines:lineValues(form)};
    if(k==='manual_journal')data={posting_date:field(form,'posting_date'),entries:lineValues(form)};
    if(k==='profit_close')data={month:field(form,'month')};
    if(k==='stock_document')data={posting_date:field(form,'posting_date'),operation:field(form,'operation'),references:refValues(form),lines:lineValues(form)};
    if(k==='stock_correction')data={stock_id:c.target.id,stock_version:c.target.version,posting_date:field(form,'posting_date'),operation:field(form,'operation'),references:refValues(form),lines:lineValues(form)};
    if(k==='native_inventory_adjustment'){
      const n=c.inventory,difference=dec(n.count_difference||'0'),operation=field(form,'operation');
      if(!n||difference===null||difference===0n)throw Error('当前盘点没有可办理的数量差异。');
      let line={id:'native-count-adjustment',item_id:field(form,'item_id'),warehouse_id:field(form,'warehouse_id'),quantity:decimalQuantity(difference<0n?-difference:difference)};
      if(operation==='loss')line.lot_id=field(form,'lot_choice');
      else line={...line,lot_id:field(form,'lot_id'),unit_cost:field(form,'unit_cost')};
      data={posting_date:field(form,'posting_date'),operation,references:refValues(form),native_stock_source:{stock_id:n.id,stock_version:n.version,count_id:n.count_id,expected:n.count_expected,counted:n.counted,difference:n.count_difference},lines:[line]};
    }
    if(['expense_accrual','expense_settlement'].includes(k)){
      if(!c.expenseBasis||c.expenseBasis.source.id!==field(form,'expense_source'))throw Error('请先读取当前报销原单与核准结果。');
      if(k==='expense_accrual')data={source_id:c.expenseBasis.source.id,source_version:c.expenseBasis.source.version,posting_date:field(form,'posting_date'),references:refValues(form)};
      else{const allocation=c.expenseBasis.settlements.find(x=>x.id===field(form,'expense_allocation')&&!x.accounting_active);if(!allocation)throw Error('请选择尚未入账的有效资金归属。');data={source_id:allocation.id,source_version:allocation.version,posting_date:field(form,'posting_date'),bank_account:field(form,'bank_account')};}
    }
    if(k==='asset_acquisition'){
      const choice=field(form,'lot_choice'),lot=c.lots[Number(choice)];if(choice===''||!lot)throw Error('请选择资本化库存批次。');
      data={posting_date:field(form,'posting_date'),asset_code:field(form,'asset_code'),title:field(form,'title'),location:field(form,'location'),serial:field(form,'serial'),item_id:lot.item_id,warehouse_id:lot.warehouse_id,lot_id:lot.lot_id,life_months:Number(field(form,'life_months')),residual_value:field(form,'residual_value'),depreciation_start:field(form,'depreciation_start'),references:refValues(form)};
    }
    if(k==='asset_depreciation')data={month:field(form,'month'),posting_date:field(form,'posting_date'),asset_ids:[...form.elements.asset_ids.selectedOptions].map(x=>x.value)};
    if(k==='asset_operation'){
      const native_fields={action:field(form,'asset_action'),occurred_on:field(form,'occurred_on')};
      for(const name of ['location','vendor','due','approval_reference','outcome','amount'])if(form.querySelector('[name="'+name+'"]'))native_fields[name]=field(form,name);
      if(form.querySelector('[name="employee_id"]')){const worker=c.employees.find(x=>x.id===field(form,'employee_id'));if(!worker)throw Error('请选择当前在职人员。');native_fields.employee_id=worker.id;native_fields.employee_version=worker.version;}
      data={asset_id:c.asset.id,native_version:c.native.version,native_fields};
    }
    if(k==='asset_disposal')data={asset_id:c.asset.id,native_version:c.native.version,posting_date:field(form,'posting_date'),bank_account:field(form,'bank_account')||null,bank_reference:field(form,'bank_reference')};
    if(k==='payment'){
      let correction=null;const code=field(form,'correction_code').trim();
      if(code){const response=await api(ui().base+'/documents/payment?'+new URLSearchParams({q:code,status:'cancelled',limit:'100'}),undefined,{},valid);if(!valid()||!response)return;const found=response.items.filter(x=>x.data.code===code);if(found.length!==1)throw Error('未找到已冲销的原付款单，请核对编号。');correction=found[0].id;}
      data={posting_date:field(form,'posting_date'),direction:field(form,'direction'),bank_account:field(form,'bank_account'),correction_of:correction,allocations:lineValues(form)};
    }
    if(k==='asset_repair_accrual'){
      const source=(c.sources.repair||[]).find(x=>x.repair_id===field(form,'repair_source'));
      if(!source)throw Error('请选择当前已关闭且有金额的原生维修来源。');
      data={asset_id:source.asset_card_id,asset_version:source.asset_card_version,repair_id:source.repair_id,
        supplier_id:field(form,'supplier_id'),posting_date:field(form,'posting_date'),
        references:{organization:field(form,'ref_organization')||null,supplier:field(form,'supplier_id'),
          project:field(form,'ref_project')||null,cost_center:field(form,'ref_cost_center')||null},
        party_relation:field(form,'party_relation'),description:field(form,'description'),
        invoice_number:field(form,'invoice_number'),invoice_date:field(form,'invoice_date')||null};
    }
    if(k==='asset_repair_payment'){
      const accrual=(c.sources.repair_accrual||[]).find(x=>x.id===field(form,'repair_accrual'));
      if(!accrual)throw Error('请选择已入账的资产维修应付。');
      data={source_id:accrual.id,source_version:accrual.version,direction:field(form,'direction'),
        posting_date:field(form,'posting_date'),bank_account:field(form,'bank_account'),
        amount:field(form,'amount'),original_payment_id:field(form,'original_payment_id')||null};
    }
    const path=k==='native_inventory_adjustment'?'/inventory-adjustments':k==='award'?'/record/quotation/'+encodeURIComponent(c.row.id)+'/actions/award':c.row?'/record/'+k+'/'+encodeURIComponent(c.row.id)+'/actions/edit':['report','open_year','account_mapping'].includes(k)?'/book/'+k:'/create/'+k;
    const result=await api(ui().base+path,{key:form.dataset.key,version:c.row?.version||0,reason:field(form,'reason'),fields:data},{},valid);
    if(valid()&&result)await ui().saved(result);
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-biz-form]');if(!b||state.page!=='office-business'||state.dialogOwner!=='office-business'||b.disabled)return;
    if(b.dataset.bizForm==='remove-line'){b.closest('.business-line')?.remove();return;}
    if(b.dataset.bizForm==='add-line'){appendLine(context.kind,{});return;}
    if(b.dataset.bizForm==='find-refund-source'){
      const line=b.closest('.business-line');b.disabled=true;
      loadRefundSources(line,{query:field(line,'refund_query'),selected:field(line,'refund_of')})
        .catch(error=>notice(error.message,true)).finally(()=>b.disabled=false);
      return;
    }
    if(b.dataset.bizForm==='find-expense'){
      const valid=ui().scope(true),form=$('#business-document');b.disabled=true;
      api(ui().base+'/expense-sources?'+new URLSearchParams({q:field(form,'expense_query'),limit:'100'}),undefined,{},valid).then(result=>{if(!valid()||!result)return;const chosen=field(form,'expense_source'),merged=new Map((context.expenseSources||[]).map(x=>[x.id,x]));result.items.forEach(x=>merged.set(x.id,x));context.expenseSources=[...merged.values()];form.elements.expense_source.innerHTML='<option value="">请选择</option>'+expenseSourceOptions().map(x=>'<option value="'+esc(x.id)+'">'+esc(x.label)+'</option>').join('');form.elements.expense_source.value=chosen;$('#business-expense-result').textContent='找到 '+result.items.length+' 份报销原单。';}).catch(error=>notice(error.message,true)).finally(()=>b.disabled=false);return;
    }
    if(b.dataset.bizForm==='load-expense'){
      const valid=ui().scope(true),form=$('#business-document'),id=field(form,'expense_source');if(!id){notice('请选择已核准的报销申请。',true);return;}b.disabled=true;
      api(ui().base+'/expense-sources/'+encodeURIComponent(id),undefined,{},valid).then(result=>{if(!valid()||!result||field(form,'expense_source')!==id)return;context.expenseBasis=result;$('#business-expense-preview').innerHTML=expensePreview(result);expenseRefs(form,result);
        if(form.elements.expense_allocation)form.elements.expense_allocation.innerHTML='<option value="">请选择</option>'+expenseAllocationOptions(result).map(x=>'<option value="'+esc(x.id)+'">'+esc(x.label)+'</option>').join('');
      }).catch(error=>notice(error.message,true)).finally(()=>b.disabled=false);return;
    }
    if(b.dataset.bizForm==='find-assets'){
      const valid=ui().scope(true),form=$('#business-document');b.disabled=true;
      sources('fixed_asset',valid,field(form,'source_query')).then(rows=>{if(!valid())return;rows=rows.filter(x=>cents(x.data.cost)>cents(x.data.residual_value));const selected=new Set([...form.elements.asset_ids.selectedOptions].map(x=>x.value)),merged=new Map(context.sources.fixed_asset.map(x=>[x.id,x]));rows.forEach(x=>merged.set(x.id,x));context.sources.fixed_asset=[...merged.values()];form.elements.asset_ids.innerHTML=assetOptions(context.sources.fixed_asset,selected);$('#business-source-result').textContent='找到 '+rows.length+' 件有可折旧金额的资产，已加入可选范围。';}).catch(error=>notice(error.message,true)).finally(()=>b.disabled=false);return;
    }
    if(b.dataset.bizForm==='find-employee'){
      const valid=ui().scope(true),form=$('#business-document');b.disabled=true;
      api(ui().base+'/asset-employees?'+new URLSearchParams({q:field(form,'employee_query'),limit:'100'}),undefined,{},valid).then(result=>{if(!valid()||!result)return;const chosen=field(form,'employee_id'),merged=new Map((context.employees||[]).map(x=>[x.id,x]));result.items.forEach(x=>merged.set(x.id,x));context.employees=[...merged.values()];form.elements.employee_id.innerHTML='<option value="">请选择</option>'+context.employees.map(x=>'<option value="'+esc(x.id)+'">'+esc(x.code+' · '+x.name)+'</option>').join('');form.elements.employee_id.value=chosen;$('#business-employee-result').textContent='找到 '+result.items.length+' 位在职人员。';}).catch(error=>notice(error.message,true)).finally(()=>b.disabled=false);return;
    }
    if(b.dataset.bizForm==='add-requisition'){
      const valid=ui().scope(true),form=$('#business-document'),id=field(form,'requisition_source');if(!id){notice('请选择采购需求。',true);return;}b.disabled=true;
      api(ui().base+'/record/'+encodeURIComponent(id),undefined,{},valid).then(result=>{if(!valid()||!result)return;context.requisitionId=id;$('#business-lines').innerHTML='';result.record.data.lines.forEach(x=>appendLine('quotation',{...x,id:key(),requisition_line_id:x.id,unit_price:''}));}).catch(error=>notice(error.message,true)).finally(()=>b.disabled=false);
    }
    if(b.dataset.bizForm==='add-receipt'){
      b.disabled=true;addReceipt(field($('#business-document'),'receipt_source')).catch(error=>notice(error.message,true)).finally(()=>b.disabled=false);
    }
    if(b.dataset.bizForm==='find-source'){
      const valid=ui().scope(true),form=$('#business-document'),k=context.kind==='payment'?'bill':context.kind==='quotation'?'requisition':'receipt';b.disabled=true;
      sources(k,valid,field(form,'source_query')).then(rows=>{if(!valid())return;const merged=new Map(context.sources[k].map(x=>[x.id,x]));rows.forEach(x=>merged.set(x.id,x));context.sources[k]=[...merged.values()];
        const name=k==='receipt'?'receipt_source':k==='requisition'?'requisition_source':'bill_id';for(const select of form.querySelectorAll('select[name="'+name+'"]')){const value=select.value;select.innerHTML='<option value="">请选择</option>'+sourceOptions(k).map(o=>'<option value="'+esc(o.id)+'">'+esc(o.label)+'</option>').join('');select.value=value;}
        $('#business-source-result').textContent='找到 '+rows.length+' 份来源；可在来源选择框中选择。';
      }).catch(error=>notice(error.message,true)).finally(()=>b.disabled=false);
    }
  });
  document.addEventListener('change',event=>{
    const form=event.target.closest('#business-document');if(!form||state.page!=='office-business')return;
    if(event.target.name==='operation'){context.operation=event.target.value;$('#business-lines').innerHTML='';appendLine('stock_document',{});}
    if(event.target.name==='asset_action')$('#asset-operation-fields').innerHTML=assetOperationFields(event.target.value);
    if(event.target.name==='expense_source'){context.expenseBasis=null;$('#business-expense-preview').innerHTML=expensePreview(null);if(form.elements.expense_allocation)form.elements.expense_allocation.innerHTML='<option value="">请先读取原单</option>';}
    if(event.target.name==='direction'){
      context.direction=event.target.value;
      for(const line of form.querySelectorAll('.business-line')){
        const bill=context.sources.bill.find(x=>x.id===field(line,'bill_id'));
        if(bill)line.querySelector('[name="amount"]').value=billBalance(bill,context.direction);
        const source=line.querySelector('[data-refund-source]');
        source.hidden=source.disabled=context.direction!=='refund';
        if(context.direction==='refund')loadRefundSources(line).catch(error=>notice(error.message,true));
        else line._refundRequest=(line._refundRequest||0)+1;
      }
    }
    if(event.target.name==='bill_id'){
      const line=event.target.closest('.business-line'),bill=context.sources.bill.find(x=>x.id===event.target.value);
      if(bill)line.querySelector('[name="amount"]').value=billBalance(bill,context.direction);
      line.querySelector('[name="refund_query"]').value='';
      if(context.direction==='refund')loadRefundSources(line).catch(error=>notice(error.message,true));
    }
  });
  document.addEventListener('submit',event=>{
    const form=event.target;if(form.id!=='business-document'||state.page!=='office-business')return;event.preventDefault();if(form._saving)return;form._saving=true;
    const buttons=[...form.querySelectorAll('button')];buttons.forEach(b=>b.disabled=true);
    submit(form).catch(error=>notice(error.message,true)).finally(()=>{form._saving=false;buttons.forEach(b=>b.disabled=false);});
  });
  return {open,assetActions};
})();

