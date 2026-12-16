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
  const refs=(values={},supplierRequired=false,historical=false)=>Object.entries({organization:'组织',supplier:'供应商',project:'项目',cost_center:'成本中心'}).map(([k,label])=>select(label,'ref_'+k,(historical?context.profile.historical_masters[k]:context.profile.masters[k]).map(x=>({id:x.id,label:x.code+' · '+x.name+(historical&&x.status!=='active'?'（历史资料）':'')})),values[k]?.id||values[k]||'',k==='supplier'&&supplierRequired)).join('');
  function lineMarkup(kind,line={}){
    const id=line.id||key();let body='';
    if(kind==='manual_journal')body=input('分录摘要','summary',line.summary||'','text','maxlength="200"')+select('会计科目','account',context.profile.accounts.filter(r=>!['inventory','grni','payable','receivable','advance','customer_advance','fixed_asset','depreciation','expense_payable','payroll_payable','payroll_deductions','payroll_other_deductions','employee_advance_receivable','profit_result'].includes(r.data.purpose)).map(r=>({id:r.data.code,label:r.data.code+' · '+r.data.name})),line.account)+input('借方金额（元）','debit',line.debit||'0.00','number','min="0" step="0.01"')+input('贷方金额（元）','credit',line.credit||'0.00','number','min="0" step="0.01"');
    return '<fieldset class="business-line" data-line-id="'+esc(id)+'"><legend>业务明细</legend><div class="business-form-grid">'+body+'</div><button type="button" data-biz-form="remove-line">移除此明细</button></fieldset>';
  }
  function appendLine(kind,line={}){
    const box=$('#business-lines');if(!box)return;
    box.insertAdjacentHTML('beforeend',lineMarkup(kind,line));box.lastElementChild._source={...line};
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
    if(['expense_accrual','expense_settlement'].includes(kind)){
      const result=await api(ui().base+'/expense-sources?limit=100',undefined,{},valid);if(!valid())return;c.expenseSources=result?.items||[];
      const claimId=row?.data.native_claim_id||seed.claimId;
      if(claimId){c.expenseBasis=await api(ui().base+'/expense-sources/'+encodeURIComponent(claimId),undefined,{},valid);if(!valid())return;
        if(c.expenseBasis&&!c.expenseSources.some(x=>x.id===claimId))c.expenseSources.unshift(c.expenseBasis.source);}
    }
    if(!valid())return;context=c;
    const d=row?.data||{};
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
    }else if(['expense_accrual','expense_settlement'].includes(kind)){
      const source=context.expenseBasis?.source;
      body=select('已核准的报销申请','expense_source',expenseSourceOptions(),source?.id||'')+'<button type="button" data-biz-form="load-expense">读取当前原单与核准结果</button>'+input('查找报销原单','expense_query','','text','maxlength="160"',false)+'<button type="button" data-biz-form="find-expense">按编号或名称查找</button><p id="business-expense-result" class="muted"></p><section id="business-expense-preview">'+expensePreview(context.expenseBasis)+'</section>'+input('记账日期','posting_date',d.posting_date||today(),'date');
      if(kind==='expense_accrual')body+='<fieldset><legend>原报销预算归属</legend>'+refs(d.references||c.expenseBasis?.budget_commitment?.references,false,true)+'</fieldset><p>沿用原申请预算归属。需要调整时先在原报销申请按流程退回、核对归属并重新审批；入账不会重复预留。</p>';
      else body=body+select('已确认的付款或退款归属','expense_allocation',expenseAllocationOptions(context.expenseBasis),d.native_allocation_id||'')+select('对应银行科目','bank_account',profile.accounts.filter(x=>x.data.purpose==='bank').map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),d.bank_account||profile.book[0].data.accounts.bank)+'<p>只按原报销中已确认的实际资金归属入账，不重复生成付款指令。</p>';
    }else if(kind==='manual_journal'){
      body=input('记账日期','posting_date',d.posting_date||today(),'date')+'<fieldset><legend>业务归属</legend>'+refs(d.entries?.[0]?.dimensions)+'</fieldset>';initial=d.entries||[{},{}];
    }else if(kind==='profit_close'){
      body=input('结转月份','month',d.month||today().slice(0,7),'month')+'<p>权益科目：'+esc(profile.book[0].data.accounts.profit_result||'尚未设置，请先由管理员创建权益科目并设置业务用途')+'</p><p>保存时自动读取原总账，核对收入和费用未结转余额。由另一审批人核准后，在所选月份最后一天结转；无金额月份保留核对记录。来源有变化时重新保存，原结转及历史报告继续保留。</p>';
    }else throw Error('请从对应业务入口办理。');
    const hasLines=kind==='manual_journal';
    if(hasLines)body+='<div id="business-lines"></div>'+'<button type="button" data-biz-form="add-line">增加明细</button>';
    body+=reason()+'<button type="submit" class="primary">保存'+(row?'修改':'记录')+'</button>';
    openDialog((row?'修改':'新建')+(ui().labels[kind]||{book:'业务账套',open_year:'会计年度',report:'汇总报告'}[kind]||'业务记录'),'<form id="business-document" data-key="'+esc(key())+'"><div class="business-form-grid">'+body+'</div></form>','office-business');
    if(kind==='expense_accrual')expenseRefs($('#business-document'),c.expenseBasis);
    for(const line of initial)appendLine(kind,line);
  }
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
  // The remainder collects typed form values; no business amounts are trusted from previews.
  function field(form,name){return form.querySelector('[name="'+name+'"]')?.value??'';}
  function refValues(form){return Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,field(form,'ref_'+k)||null]));}
  function lineValues(form){
    return [...form.querySelectorAll('.business-line')].map(el=>{
      const val=n=>field(el,n),id=el.dataset.lineId,s=el._source||{},k=context.kind;
      if(k==='manual_journal')return {id,account:val('account'),summary:val('summary'),debit:val('debit'),credit:val('credit'),references:refValues(form)};
      return {};
    });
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
    if(k==='manual_journal')data={posting_date:field(form,'posting_date'),entries:lineValues(form)};
    if(k==='profit_close')data={month:field(form,'month')};
    if(['expense_accrual','expense_settlement'].includes(k)){
      if(!c.expenseBasis||c.expenseBasis.source.id!==field(form,'expense_source'))throw Error('请先读取当前报销原单与核准结果。');
      if(k==='expense_accrual')data={source_id:c.expenseBasis.source.id,source_version:c.expenseBasis.source.version,posting_date:field(form,'posting_date'),references:refValues(form)};
      else{const allocation=c.expenseBasis.settlements.find(x=>x.id===field(form,'expense_allocation')&&!x.accounting_active);if(!allocation)throw Error('请选择尚未入账的有效资金归属。');data={source_id:allocation.id,source_version:allocation.version,posting_date:field(form,'posting_date'),bank_account:field(form,'bank_account')};}
    }
    const path=c.row?'/record/'+k+'/'+encodeURIComponent(c.row.id)+'/actions/edit':['report','open_year','account_mapping'].includes(k)?'/book/'+k:'/create/'+k;
    const result=await api(ui().base+path,{key:form.dataset.key,version:c.row?.version||0,reason:field(form,'reason'),fields:data},{},valid);
    if(valid()&&result)await ui().saved(result);
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-biz-form]');if(!b||state.page!=='office-business'||state.dialogOwner!=='office-business'||b.disabled)return;
    if(b.dataset.bizForm==='remove-line'){b.closest('.business-line')?.remove();return;}
    if(b.dataset.bizForm==='add-line'){appendLine(context.kind,{});return;}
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
  });
  document.addEventListener('change',event=>{
    const form=event.target.closest('#business-document');if(!form||state.page!=='office-business')return;
    if(event.target.name==='expense_source'){context.expenseBasis=null;$('#business-expense-preview').innerHTML=expensePreview(null);if(form.elements.expense_allocation)form.elements.expense_allocation.innerHTML='<option value="">请先读取原单</option>';}
  });
  document.addEventListener('submit',event=>{
    const form=event.target;if(form.id!=='business-document'||state.page!=='office-business')return;event.preventDefault();if(form._saving)return;form._saving=true;
    const buttons=[...form.querySelectorAll('button')];buttons.forEach(b=>b.disabled=true);
    submit(form).catch(error=>notice(error.message,true)).finally(()=>{form._saving=false;buttons.forEach(b=>b.disabled=false);});
  });
  return {open,assetActions};
})();

