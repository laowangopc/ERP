'use strict';
window.OfficeEmployeeAdvanceForms=(()=>{
  const base=()=>OfficeBusinessUI.base,ui=()=>OfficeBusinessUI;
  const kinds={
    employee_advance_expense_clearance:{title:'报销核销员工借款',options:'employee-advance-clearance-options',source:'报销来源'},
    employee_advance_payroll_offset:{title:'工资抵扣员工借款',options:'employee-advance-payroll-offset-options',source:'工资来源'},
    employee_advance_legacy_adoption:{title:'采用旧员工借款',options:'employee-advance-legacy-options',source:'旧员工借款'}
  };
  let context=null;
  const field=(form,name)=>form.querySelector('[name="'+name+'"]')?.value??'';
  const input=(label,name,value='',type='text',attributes='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value??'')+'" '+attributes+' '+(required?'required':'')+'></label>';
  const select=(label,name,rows,value='')=>'<label>'+esc(label)+'<select name="'+name+'" required><option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(String(value)===String(x.id)?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const reason=()=>'<label>办理说明<textarea name="reason" minlength="4" maxlength="1000" required></textarea></label>';
  const today=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date());
  const optionLabel=(kind,x)=>{
    if(kind==='employee_advance_expense_clearance')return x.code+' · '+x.title+' · '+x.claimant+' · 已核准 '+x.approved_amount+' 元 · 来源 v'+x.source_version;
    if(kind==='employee_advance_payroll_offset')return x.code+' · '+x.payroll_period+' · 员工 '+x.employee_id+' · 可抵扣 '+x.amount+' 元 · 来源 v'+x.source_version;
    return x.loan_code+' · '+x.employee_code+' · '+x.employee_name+' · 原借款 '+x.amount+' 元 · 余 '+x.remaining+' 元 · 来源 v'+x.loan_version;
  };
  const hiddenBasis=(kind,x)=>{
    if(kind==='employee_advance_expense_clearance')return '<p class="muted">原报销 '+esc(x.code)+'，原件 '+esc(String(x.original_count))+' 份；员工、归属和借款余额由服务端重新核对。</p>';
    if(kind==='employee_advance_payroll_offset')return '<p class="muted">工资月份 '+esc(x.payroll_period)+'，员工维度扣款 '+esc(x.employee_allocation?.amount||x.amount)+' 元；员工分配和工资来源版本会封存。</p>';
    return '<p class="muted">原生往来 '+esc(x.loan_code)+'，原员工 '+esc(x.employee_name)+'；采用只建立历史归属，不新增债权。</p>';
  };
  async function open(kind,row=null,seed={}){
    const spec=kinds[kind];if(!spec)throw Error('未支持的员工借款办理类型。');
    const pageValid=ui().scope(),id=seed.fundingId||seed.loanId;
    if(!id)throw Error('缺少员工借款来源编号。');
    const query=kind==='employee_advance_legacy_adoption'?'':('?'+new URLSearchParams({limit:'100'}));
    const result=await api(base()+'/'+spec.options+'/'+encodeURIComponent(id)+query,undefined,{},pageValid);
    if(!pageValid()||!result)return;
    const items=kind==='employee_advance_legacy_adoption'?[{...result,id:result.loan_id,source_id:result.loan_id}]:result.items||[];
    if(!items.length)throw Error(kind==='employee_advance_legacy_adoption'?'当前旧借款没有可采用的安全依据。':'当前没有满足员工、原件、版本和余额约束的可选来源。');
    context={kind,spec,seed,result,items,valid:null,form:null};
    const first=items[0];
    const sourceRows=items.map(x=>({id:x.id||x.source_id,label:optionLabel(kind,x)}));
    const sourceField=select(spec.source,'source_id',sourceRows,first.id||first.source_id);
    const dateField=kind==='employee_advance_legacy_adoption'?'':input('办理日期','posting_date',today(),'date');
    const amountField=kind==='employee_advance_legacy_adoption'?'':input('本次金额（元）','amount',first.amount||first.approved_amount||'','number','min="0.01" step="0.01"');
    openDialog(spec.title,'<form id="employee-advance-source-form" data-key="'+crypto.randomUUID()+'"><div class="business-form-grid">'+sourceField+dateField+amountField+'<div id="employee-advance-source-preview">'+hiddenBasis(kind,first)+'</div>'+reason()+'<label class="check-row"><input type="checkbox" required>已核对员工、原件、金额、来源版本和历史保留规则</label><button type="submit">保存办理草稿</button></div></form>','office-business');
    context.valid=ui().scope(true);
    context.form=$('#employee-advance-source-form');
    context.form.addEventListener('change',()=>{const selected=items.find(x=>(x.id||x.source_id)===field(context.form,'source_id'));if(!selected)return;$('#employee-advance-source-preview').innerHTML=hiddenBasis(kind,selected);if(context.form.elements.amount)context.form.elements.amount.value=selected.amount||selected.approved_amount||'';});
  }
  document.addEventListener('submit',event=>{
    const form=event.target;if(form.id!=='employee-advance-source-form'||state.page!=='office-business')return;event.preventDefault();if(form._saving)return;
    const c=context;if(!c||!c.valid()||c.form!==form)return;form._saving=true;[...form.querySelectorAll('input,select,textarea,button')].forEach(x=>x.disabled=true);
    (async()=>{
      const id=field(form,'source_id'),item=c.items.find(x=>(x.id||x.source_id)===id);if(!item)throw Error('请重新选择当前仍可用的来源。');
      let fields={};
      if(c.kind==='employee_advance_expense_clearance')fields={source_id:item.source_id,source_version:item.source_version,posting_date:field(form,'posting_date'),employee_advance_funding_id:item.employee_advance_funding_id,employee_advance_loan_basis:item.employee_advance_loan_basis,amount:field(form,'amount'),references:item.references||{}};
      else if(c.kind==='employee_advance_payroll_offset')fields={source_id:item.source_id,source_version:item.source_version,posting_date:field(form,'posting_date'),employee_advance_funding_id:item.employee_advance_funding_id,employee_advance_loan_basis:item.employee_advance_loan_basis,amount:field(form,'amount'),references:item.references||{}};
      else fields={source_id:item.source_id,source_version:item.loan_version,employee_id:item.employee_id,basis_sha256:item.basis_sha256};
      const result=await api(base()+'/create/'+c.kind,{key:form.dataset.key,version:0,fields,reason:field(form,'reason')},{},c.valid);if(c.valid()&&result){context=null;await ui().saved(result);}
    })().catch(error=>{if(c.valid())notice(error.message||'员工借款办理未保存。',true);}).finally(()=>{form._saving=false;[...form.querySelectorAll('input,select,textarea,button')].forEach(x=>x.disabled=false);});
  });
  window.addEventListener('pagehide',()=>{context=null;});
  return {open};
})();
