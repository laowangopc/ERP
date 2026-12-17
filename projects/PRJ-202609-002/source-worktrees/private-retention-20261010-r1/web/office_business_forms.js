'use strict';
window.OfficeBusinessForms=(()=>{
  // Dispatch table only: every business form is a React page mounted into the host dialog by OfficeBusinessUI.mountForm.
  const assetActions={loan:'领用资产',return:'归还资产',transfer:'保管人交接',locate:'变更保管位置',repair_start:'送修登记',repair_finish:'维修结果',dispose_request:'申请资产处置',dispose_approve:'核准资产处置',dispose_complete:'登记实际处置结果',dispose_cancel:'撤销待办处置'};
  const ui=()=>OfficeBusinessUI;
  async function open(kind,row=null,seed={}){
    const profile=ui().profile();if(!profile)return;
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
    if(['book','open_year','account_mapping','report','item','warehouse','account','customer'].includes(kind)){
      // 账套与基础资料 forms are React (office-business-setup-form); the host keeps the dialog and the after-save refresh.
      const title=kind==='account_mapping'?'设置业务科目':(row?'修改':'新建')+(ui().labels[kind]||{book:'业务账套',open_year:'会计年度'}[kind]);
      return ui().mountForm('office-business-setup-form',title,{kind,row,accountPurposes:profile.account_purposes||[],bookAccounts:profile.book[0]?.data.accounts||{},
        accounts:profile.accounts||[],historicalMasters:profile.historical_masters,dateFrom:seed.dateFrom||null,dateTo:seed.dateTo||null,filters:seed.filters||null,kindLabel:title});
    }
    throw Error('请从对应业务入口办理。');
  }
  return {open,assetActions};
})();

