'use strict';
window.OfficeBusinessForms=(()=>{
  let context=null,requestNumber=0;
  const key=()=>crypto.randomUUID();
  const assetActions={loan:'领用资产',return:'归还资产',transfer:'保管人交接',locate:'变更保管位置',repair_start:'送修登记',repair_finish:'维修结果',dispose_request:'申请资产处置',dispose_approve:'核准资产处置',dispose_complete:'登记实际处置结果',dispose_cancel:'撤销待办处置'};
  const ui=()=>OfficeBusinessUI;
  const input=(label,name,value='',type='text',attributes='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value??'')+'" '+attributes+' '+(required?'required':'')+'></label>';
  const select=(label,name,options,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+options.map(o=>'<option value="'+esc(o.id)+'" '+(String(value??'')===String(o.id)?'selected':'')+'>'+esc(o.label)+'</option>').join('')+'</select></label>';
  const reason=()=>'<label>办理说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label>';
  const refs=(values={},supplierRequired=false,historical=false)=>Object.entries({organization:'组织',supplier:'供应商',project:'项目',cost_center:'成本中心'}).map(([k,label])=>select(label,'ref_'+k,(historical?context.profile.historical_masters[k]:context.profile.masters[k]).map(x=>({id:x.id,label:x.code+' · '+x.name+(historical&&x.status!=='active'?'（历史资料）':'')})),values[k]?.id||values[k]||'',k==='supplier'&&supplierRequired)).join('');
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
    if(['requisition','order','quotation','award','receipt'].includes(kind)){
      // 采购链 forms are React (office-business-purchase-form); the host keeps the dialog and the after-save refresh.
      if(kind==='receipt'&&!seed.order)throw Error('请从已批准的订单登记收货。');
      const title=(row?'修改':'新建')+ui().labels[kind];
      return ui().mountForm('office-business-purchase-form',title,{kind,row,order:seed.order||null,requisition:seed.requisition||null,
        items:profile.items||[],warehouses:profile.warehouses||[],masters:profile.masters,kindLabel:title});
    }
    if(['stock_document','stock_correction','native_inventory_adjustment'].includes(kind)){
      // 库存 forms are React (office-business-stock-form); the host keeps the dialog and the after-save refresh.
      if(kind==='stock_correction'&&!(seed.stock||row))throw Error('请从已记账的库存单发起更正。');
      const n=seed.inventory;
      if(kind==='native_inventory_adjustment'&&(!n||n.adjustment_status!=='待形成ERP调整'||n.count_status!=='resolved'))throw Error('请选择已核准且仍待办理的盘点差异。');
      const title=(row?'修改':'新建')+(ui().labels[kind]||'原生盘点调整');
      return ui().mountForm('office-business-stock-form',title,{kind,row,stock:seed.stock||null,inventory:n||null,
        items:profile.items||[],warehouses:profile.warehouses||[],masters:profile.masters,kindLabel:title});
    }
    if(kind.startsWith('asset_')){
      // 资产 forms are React (office-business-asset-form); the host keeps the dialog and the after-save refresh.
      const assetId=row?.data.asset_id||seed.asset?.id||null;
      if(['asset_operation','asset_disposal'].includes(kind)&&!assetId)throw Error('请从资产财务卡片发起办理。');
      const title=(row?'修改':'新建')+ui().labels[kind];
      return ui().mountForm('office-business-asset-form',title,{kind,row,assetId,repairId:seed.repair_id||null,accrualId:seed.accrual?.id||null,direction:seed.direction||null,
        masters:profile.masters,historicalMasters:profile.historical_masters,accounts:profile.accounts,defaultBank:profile.book[0]?.data.accounts?.bank||'',kindLabel:title});
    }
    if(['manual_journal','profit_close','expense_accrual','expense_settlement'].includes(kind)){
      // 总账与费用 forms are React (office-business-finance-form); the host keeps the dialog and the after-save refresh.
      const title=(row?'修改':'新建')+ui().labels[kind];
      return ui().mountForm('office-business-finance-form',title,{kind,row,claimId:seed.claimId||null,masters:profile.masters,historicalMasters:profile.historical_masters,
        accounts:profile.accounts,defaultBank:profile.book[0]?.data.accounts?.bank||'',profitResult:profile.book[0]?.data.accounts?.profit_result||'',kindLabel:title});
    }
    if(['bill','bill_correction','payment','return'].includes(kind)){
      // 应付链 forms are React (office-business-payable-form); the host keeps the dialog and the after-save refresh.
      if(kind==='bill_correction'&&!(seed.bill||row))throw Error('请从已记账的应付发票发起更正。');
      const title=(row?'修改':'新建')+ui().labels[kind];
      return ui().mountForm('office-business-payable-form',title,{kind,row,receipt:seed.receipt||null,bill:seed.bill||null,direction:seed.direction||null,
        suppliers:profile.historical_masters.supplier||[],accounts:profile.accounts,defaultBank:profile.book[0]?.data.accounts?.bank||'',kindLabel:title});
    }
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
    const c={kind,row,seed,profile,sources:{}};
    if(!valid())return;context=c;
    const d=row?.data||{};
    let body='';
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
    }else throw Error('请从对应业务入口办理。');
    body+=reason()+'<button type="submit" class="primary">保存'+(row?'修改':'记录')+'</button>';
    openDialog((row?'修改':'新建')+(ui().labels[kind]||{book:'业务账套',open_year:'会计年度',report:'汇总报告'}[kind]||'业务记录'),'<form id="business-document" data-key="'+esc(key())+'"><div class="business-form-grid">'+body+'</div></form>','office-business');
  }
  // The remainder collects typed form values; no business amounts are trusted from previews.
  function field(form,name){return form.querySelector('[name="'+name+'"]')?.value??'';}
  function refValues(form){return Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,field(form,'ref_'+k)||null]));}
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
    const path=c.row?'/record/'+k+'/'+encodeURIComponent(c.row.id)+'/actions/edit':['report','open_year','account_mapping'].includes(k)?'/book/'+k:'/create/'+k;
    const result=await api(ui().base+path,{key:form.dataset.key,version:c.row?.version||0,reason:field(form,'reason'),fields:data},{},valid);
    if(valid()&&result)await ui().saved(result);
  }
  document.addEventListener('submit',event=>{
    const form=event.target;if(form.id!=='business-document'||state.page!=='office-business')return;event.preventDefault();if(form._saving)return;form._saving=true;
    const buttons=[...form.querySelectorAll('button')];buttons.forEach(b=>b.disabled=true);
    submit(form).catch(error=>notice(error.message,true)).finally(()=>{form._saving=false;buttons.forEach(b=>b.disabled=false);});
  });
  return {open,assetActions};
})();

