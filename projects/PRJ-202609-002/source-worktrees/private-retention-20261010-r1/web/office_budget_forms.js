'use strict';
window.OfficeBudgetForms=(()=>{
  let context=null,epoch=0;
  const ui=()=>OfficeBusinessUI;
  const val=(el,name)=>el.querySelector('[name="'+name+'"]')?.value??'';
  const input=(label,name,value='',type='text',extra='')=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' required></label>';
  const select=(label,name,options,value='',required=false)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">'+(required?'请选择':'不限')+'</option>'+options.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===value?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  function markup(line={}){
    const refs=line.references||{};
    return '<fieldset data-budget-line="'+esc(line.id||key())+'"><legend>归属额度</legend><div class="business-form-grid">'+input('分配名称','title',line.title||'','text','maxlength="120"')+input('额度（元）','amount',line.amount||'0.00','number','min="0" step="0.01"')+Object.entries({organization:'组织',supplier:'供应商',project:'项目',cost_center:'成本中心'}).map(([k,label])=>select(label,'ref_'+k,(context.kind==='budget_adjustment'?context.profile.historical_masters[k].filter(x=>x.status==='active'||context.target.data.lines.some(line=>line.references[k]?.id===x.id)):context.profile.masters[k]).map(x=>({id:x.id,label:x.code+' · '+x.name+(x.status&&x.status!=='active'?'（历史资料）':'')})),refs[k]?.id||'')).join('')+'</div><button type="button" data-budget="remove">移除此分配</button></fieldset>';
  }
  function append(line){$('#budget-lines').insertAdjacentHTML('beforeend',markup(line));}
  function current(){return context&&context.number===epoch&&context.valid()&&context.form?.isConnected;}
  async function open(kind,row=null,seed={},outer=()=>true){
    const number=++epoch,profile=ui().profile();if(!profile)return;
    let target=seed.budget||null;
    if(kind==='budget_adjustment'){
      const id=row?.data.budget_id||target?.id;if(!id)throw Error('请从已批准的预算发起调整。');
      const result=await api(ui().base+'/record/'+encodeURIComponent(id),undefined,{},outer);if(number!==epoch||!outer()||!result)return;target=result.record;
    }
    const c={kind,row,target,profile,number};context=c;const d=row?.data||target?.data||{};
    let body=kind==='budget'?input('预算名称','title',d.title||'','text','maxlength="120"')+input('预算月份','month',d.month||today().slice(0,7),'month')+select('预算类型','purpose',[{id:'purchase',label:'采购承诺'},{id:'expense',label:'费用入账'}],d.purpose||'purchase',true):'<p>原预算：'+esc(target.data.code)+' · '+esc(target.data.month)+' · '+esc(target.data.title)+' · 当前总额 '+esc(ui().money(target.data.total))+' 元</p>';
    body+=input('预算总额（元）','total',d.total||'0.00','number','min="0" step="0.01"')+'<p>采购按订单月份控制含税承诺，已开票部分与未开票估算合并计算，收货、发票和付款不会重复占用。费用在提交入账时占用额度。</p><p>分配的归属范围不能重叠。未匹配分配的业务使用未分配额度；未分配额度为零时，须先分配或调整预算。</p><div id="budget-lines"></div><button type="button" data-budget="add">增加归属额度</button><label>编制或调整说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><p>保存后提交，由其他审批人批准。原预算、审批和占用记录继续保留。</p><button type="submit">保存预算草稿</button>';
    openDialog((row?'修改':'新建')+ui().labels[kind],'<form id="budget-document" data-key="'+esc(key())+'"><div class="business-form-grid">'+body+'</div></form>','office-business');
    c.form=$('#budget-document');c.valid=ui().scope(true);(d.lines||[]).forEach(append);
  }
  document.addEventListener('click',event=>{
    const button=event.target.closest('[data-budget]');if(!button||!button.closest('#budget-document')||!current())return;
    if(button.dataset.budget==='add')append({});else button.closest('[data-budget-line]')?.remove();
  });
  document.addEventListener('submit',event=>{
    const form=event.target;if(form.id!=='budget-document'||!current())return;event.preventDefault();if(form._saving)return;
    const c=context;form._saving=true;const buttons=[...form.querySelectorAll('button')];buttons.forEach(x=>x.disabled=true);
    (async()=>{
      const lines=[...form.querySelectorAll('[data-budget-line]')].map(el=>({id:el.dataset.budgetLine,title:val(el,'title'),amount:val(el,'amount'),references:Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,val(el,'ref_'+k)||null]))}));
      const fields={total:val(form,'total'),lines};
      if(c.kind==='budget')Object.assign(fields,{title:val(form,'title'),month:val(form,'month'),purpose:val(form,'purpose')});
      else Object.assign(fields,{budget_id:c.target.id,budget_version:c.target.version});
      const path=c.row?'/record/'+c.kind+'/'+encodeURIComponent(c.row.id)+'/actions/edit':'/create/'+c.kind;
      const result=await api(ui().base+path,{key:form.dataset.key,version:c.row?.version||0,reason:val(form,'reason'),fields},{},c.valid);
      if(current()&&context===c&&result)await ui().saved(result);
    })().catch(error=>notice(error.message,true)).finally(()=>{form._saving=false;buttons.forEach(x=>x.disabled=false);});
  });
  return {open};
})();
