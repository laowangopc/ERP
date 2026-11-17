'use strict';
window.OfficePayrollForms=(()=>{
  let context=null,epoch=0;
  const ui=()=>OfficeBusinessUI;
  const val=(el,name)=>el.querySelector('[name="'+name+'"]')?.value??'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const select=(label,name,options,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+options.map(x=>'<option value="'+esc(x.id)+'" '+(String(x.id)===String(value)?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  function refs(values){return Object.entries({organization:'组织',supplier:'供应商（可选）',project:'项目',cost_center:'成本中心'}).map(([k,label])=>select(label,'ref_'+k,context.profile.masters[k].map(x=>({id:x.id,label:x.code+' · '+x.name})),values?.[k]?.id||'',false)).join('');}
  function current(){return context&&context.epoch===epoch&&context.valid()&&context.form?.isConnected;}
  async function open(kind,row=null,seed={},outer=()=>true){
    const number=++epoch,profile=ui().profile(),c={kind,row,profile,epoch:number,sources:[],payments:[]};if(!profile)return;
    if(kind==='payroll_accrual'){
      const result=await api(ui().base+'/payroll-sources?limit=100',undefined,{},outer);if(!outer()||number!==epoch||!result)return;c.sources=result.items;
      if(row&&!c.sources.some(x=>x.id===row.data.release_id)){
        const source=await api(ui().base+'/payroll-sources/'+encodeURIComponent(row.data.release_id),undefined,{},outer);if(!outer()||number!==epoch||!source)return;c.sources.unshift(source);
      }
    }else{
      const result=await api(ui().base+'/documents/payroll_accrual?status=posted&limit=100',undefined,{},outer);if(!outer()||number!==epoch||!result)return;c.sources=result.items;
      const id=row?.data.accrual_id||seed.accrual?.id;
      if(id&&!c.sources.some(x=>x.id===id)){const source=await api(ui().base+'/record/'+encodeURIComponent(id),undefined,{},outer);if(!outer()||number!==epoch||!source)return;c.sources.unshift(source.record);}
      const payments=await api(ui().base+'/documents/payroll_settlement?status=posted&limit=100',undefined,{},outer);if(!outer()||number!==epoch||!payments)return;c.payments=payments.items.filter(x=>x.data.direction==='pay');
    }
    context=c;const d=row?.data||{};let html='';
    if(kind==='payroll_accrual')html=select('已核准薪资汇总','release_id',c.sources.filter(x=>!x.accounting_active||x.id===d.release_id).map(x=>({id:x.id,label:x.code+' · '+x.period+' · 收入 '+ui().money(x.totals.gross)+' 元 · 应付净额 '+ui().money(x.totals.net)+' 元'})),d.release_id)+input('记账日期','posting_date',d.posting_date||today(),'date')+'<p>这里只读取核准总额和来源编号。员工明细、个人账户和工资原件保留在人事工资资料页。</p><fieldset><legend>费用归属</legend>'+refs(d.references)+'</fieldset>';
    else html=select('已入账薪资汇总','accrual_id',c.sources.map(x=>({id:x.id,label:x.data.code+' · '+x.data.payroll_period+' · 净额 '+ui().money(x.data.net)+' 元'})),d.accrual_id||seed.accrual?.id||'')+select('款项类别','liability',[{id:'salary',label:'工资净额'},{id:'withheld',label:'代扣及单位承担待缴款'},{id:'other_deductions',label:'其他扣款待结算'}],d.liability||'salary')+select('办理方向','direction',[{id:'pay',label:'登记已发生的付款'},{id:'refund',label:'登记已付款项收回'}],d.direction||'pay')+input('本次金额（元）','total',d.total||'','number','min="0.01" step="0.01"')+input('实际资金记账日期','posting_date',d.posting_date||today(),'date')+select('银行科目','bank_account',profile.accounts.filter(x=>x.data.purpose==='bank').map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),d.bank_account||'')+select('收回对应的原付款','refund_of',c.payments.map(x=>({id:x.id,label:x.data.code+' · '+x.data.title+' · '+ui().money(x.data.total)+' 元'})),d.refund_of||'',false)+input('更正的已冲销资金单号（可选）','correction_code','','text','maxlength="80"',false)+'<p>付款和收回分别保留原登记与审批，不向银行发送指令。工资原件由有薪资资料权限的管理员上传和核对。</p>';
    html+=input('按汇总编号或工资月份查找来源','source_query','','text','maxlength="160"',false)+'<button type="button" data-payroll-form="find-source">查找并加入来源</button>';
    if(kind==='payroll_settlement')html+=input('按原付款编号查找收回来源','payment_query','','text','maxlength="160"',false)+'<button type="button" data-payroll-form="find-payment">查找并加入原付款</button>';
    html+='<p id="payroll-source-result" class="muted"></p><label>办理说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><button type="submit">保存草稿</button>';
    openDialog((row?'修改':'新建')+ui().labels[kind],'<form id="payroll-accounting-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+html+'</div></form>','office-business');
    c.form=$('#payroll-accounting-form');c.valid=ui().scope(true);
  }
  document.addEventListener('click',event=>{
    const button=event.target.closest('[data-payroll-form]');if(!button||!current()||!button.closest('#payroll-accounting-form'))return;
    const c=context;button.disabled=true;
    (async()=>{
      const payment=button.dataset.payrollForm==='find-payment',query=val(c.form,payment?'payment_query':'source_query').trim();if(!query)throw Error('请先填写来源编号或工资月份。');
      const path=payment?'/documents/payroll_settlement?'+new URLSearchParams({status:'posted',limit:'100',q:query}):c.kind==='payroll_accrual'?'/payroll-sources?'+new URLSearchParams({limit:'100',q:query}):'/documents/payroll_accrual?'+new URLSearchParams({status:'posted',limit:'100',q:query});
      const result=await api(ui().base+path,undefined,{},c.valid);if(!current()||context!==c||!result)return;
      const found=result.items.filter(x=>payment?x.data.direction==='pay':c.kind==='payroll_accrual'?!x.accounting_active||x.id===c.row?.data.release_id:true),target=payment?c.payments:c.sources;
      for(const row of found){const index=target.findIndex(x=>x.id===row.id);if(index<0)target.push(row);else target[index]=row;}
      const name=payment?'refund_of':c.kind==='payroll_accrual'?'release_id':'accrual_id',element=c.form.elements[name],previous=element.value;
      element.innerHTML='<option value="">请选择</option>'+target.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===previous?'selected':'')+'>'+esc(payment?x.data.code+' · '+x.data.title+' · '+ui().money(x.data.total)+' 元':c.kind==='payroll_accrual'?x.code+' · '+x.period+' · 净额 '+ui().money(x.totals.net)+' 元':x.data.code+' · '+x.data.payroll_period)+'</option>').join('');
      $('#payroll-source-result').textContent='本次找到 '+found.length+' 项。'+(result.next?'还有更多记录，请用完整编号缩小范围。':'');
    })().catch(error=>notice(error.message,true)).finally(()=>button.disabled=false);
  });
  document.addEventListener('submit',event=>{
    const form=event.target;if(form.id!=='payroll-accounting-form'||!current())return;event.preventDefault();if(form._saving)return;
    const c=context;form._saving=true;const buttons=[...form.querySelectorAll('button')];buttons.forEach(x=>x.disabled=true);
    (async()=>{let fields;
      if(c.kind==='payroll_accrual'){
        const source=c.sources.find(x=>x.id===val(form,'release_id'));if(!source)throw Error('请选择当前核准薪资汇总。');
        fields={release_id:source.id,release_version:source.version,posting_date:val(form,'posting_date'),references:Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,val(form,'ref_'+k)||null]))};
      }else{
        const source=c.sources.find(x=>x.id===val(form,'accrual_id'));if(!source)throw Error('请选择已入账薪资汇总。');
        fields={accrual_id:source.id,accrual_version:source.version,posting_date:val(form,'posting_date'),liability:val(form,'liability'),direction:val(form,'direction'),total:val(form,'total'),bank_account:val(form,'bank_account'),refund_of:val(form,'direction')==='refund'?val(form,'refund_of')||null:null,correction_of:c.row?.data.correction_of||null};
        const code=val(form,'correction_code').trim();if(code){const result=await api(ui().base+'/documents/payroll_settlement?'+new URLSearchParams({q:code,status:'cancelled',limit:'100'}),undefined,{},c.valid);if(!current()||!result)return;const matches=result.items.filter(x=>x.data.code===code);if(matches.length!==1)throw Error('未找到对应的已冲销薪资资金单，请核对编号。');fields.correction_of=matches[0].id;}
      }
      const path=c.row?'/record/'+c.kind+'/'+encodeURIComponent(c.row.id)+'/actions/edit':'/create/'+c.kind;
      const result=await api(ui().base+path,{key:form.dataset.key,version:c.row?.version||0,reason:val(form,'reason'),fields},{},c.valid);
      if(current()&&context===c&&result)await ui().saved(result);
    })().catch(error=>notice(error.message,true)).finally(()=>{form._saving=false;buttons.forEach(x=>x.disabled=false);});
  });
  return {open};
})();
