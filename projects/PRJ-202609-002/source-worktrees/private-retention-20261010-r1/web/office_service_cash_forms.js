'use strict';
window.OfficeServiceCashForms=(()=>{
  let context=null,epoch=0;const ui=()=>OfficeBusinessUI;
  const val=(el,name)=>el.querySelector('[name="'+name+'"]')?.value??'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const options=(rows,value='')=>'<option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===value?'selected':'')+'>'+esc(x.label)+'</option>').join('');
  const select=(label,name,rows,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'>'+options(rows,value)+'</select></label>';
  const dirs={payment:'付款',receipt:'收款',refund_in:'付款收回',refund_out:'退回收款'};
  const cents=value=>/^\d+(?:\.\d{1,2})?$/.test(value)?BigInt(value.split('.')[0])*100n+BigInt((value.split('.')[1]||'').padEnd(2,'0')):null;
  const money=n=>(n<0n?'-':'')+(n<0n?-n:n)/100n+'.'+String((n<0n?-n:n)%100n).padStart(2,'0');
  function valid(){return context&&context.number===epoch&&context.valid()&&context.form?.isConnected;}
  const listOptions=rows=>rows.map(r=>({id:r.id,label:r.data.code+' · '+r.data.party_name+' · '+r.data.title}));
  function application(row={}){return '<fieldset data-company-cash-part="'+esc(row.id||key())+'"><legend>本次核销履约</legend><div class="business-form-grid">'+select('本分期的已入账履约单','accrual_id',listOptions(context.accruals),row.accrual_id||'')+input('本次核销或退回履约款（元）','amount',row.amount||'','number','min="0.01" step="0.01"')+'</div><button type="button" data-company-cash="remove">移除此分配</button></fieldset>';}
  function eligibleAccruals(rows){const c=context,source=c.source;
    const nativeId=c.kind==='obligation_cash'?source?.obligation.id:source?.record.data.native_obligation_id;
    const term=c.kind==='obligation_cash'?source?.allocation.data.term_key:source?.record.data.term_key;
    return rows.filter(r=>(!nativeId||r.data.native_obligation_id===nativeId)&&(!term||r.data.lines.some(x=>x.term_key===term)));
  }
  function refreshParts(){const c=context,d=c.row?.data||{};
    if(c.kind==='obligation_cash'){$('#company-cash-parts').innerHTML=(d.applications||[]).map(application).join('');updateRemainder();}
    else c.form.elements.accrual_id.innerHTML=options(listOptions(c.accruals),d.accrual_id||c.seed.accrual?.id||'');
  }
  function updateRemainder(){const c=context;if(c.kind!=='obligation_cash'||!c.source)return;
    const values=[...c.form.querySelectorAll('[data-company-cash-part]')].map(el=>cents(val(el,'amount')));
    const amount=cents(c.source.allocation.data.amount),sum=values.reduce((a,x)=>a+(x??0n),0n),remaining=amount-sum;
    $('#company-cash-remainder').textContent=values.some(x=>x===null)?'请核对各项金额，最多填写两位小数。':'本次原资金 '+money(amount)+' 元 · 履约核销 '+money(sum)+' 元 · '+(c.source.allocation.data.direction.startsWith('refund_')?'退回原未用预付或预收 ':'保留为预付或预收 ')+money(remaining)+' 元。';
  }
  async function loadAllocation(id){const c=context;
    const source=await api(ui().base+'/service-cash-sources/'+encodeURIComponent(id),undefined,{},c.valid);if(!valid()||c!==context||!source)return;c.source=source;
    const a=source.allocation.data,refund=a.direction.startsWith('refund_');
    $('#company-cash-source-note').textContent=source.obligation.code+' · '+source.obligation.party+' · 分期 '+a.term_key+' · '+dirs[a.direction]+' '+ui().money(a.amount)+' 元 · 原流水 '+source.cash.facts.reference;
    c.form.elements.cash_id.closest('label').hidden=!refund;c.form.elements.cash_id.disabled=!refund;
    c.form.elements.cash_id.innerHTML=options(listOptions(c.cashSources.filter(r=>r.data.native_cash_id===source.cash.facts.parent_id&&r.data.native_obligation_id===source.obligation.id&&r.data.term_key===a.term_key)),c.row?.data.cash_id||'');
    c.form.elements.customer_id.closest('label').hidden=source.obligation.direction==='payable'||refund;c.form.elements.customer_id.disabled=source.obligation.direction==='payable'||refund;
    c.form.querySelectorAll('[name^="ref_"], [name="party_relation"]').forEach(el=>{el.disabled=refund;el.closest('label').hidden=refund;});
    c.accruals=eligibleAccruals(c.allAccruals);refreshParts();
  }
  async function loadCash(id){const c=context;
    const source=await api(ui().base+'/record/'+encodeURIComponent(id),undefined,{},c.valid);if(!valid()||c!==context||!source)return;
    if(!source.cash_position)throw Error('请选择已入账的普通收付款，退款和已冲销记录不能作为原预付款。');
    if(!c.cashSources.some(x=>x.id===id)){c.cashSources.push(source.record);c.form.elements.cash_id.innerHTML=options(listOptions(c.cashSources),id);}
    c.source=source;c.accruals=eligibleAccruals(c.allAccruals);refreshParts();
    $('#company-cash-source-note').textContent=source.record.data.code+' · 原分期 '+source.record.data.term_key+' · 当前尚未核销预付或预收 '+ui().money(source.cash_position.advance)+' 元。';
  }
  async function loadObligation(id){const c=context;
    const result=await api(ui().base+'/service-sources/'+encodeURIComponent(id),undefined,{},c.valid);if(!valid()||c!==context||!result)return;
    c.obligation=result;c.form.elements.source_id.innerHTML=options(result.settlements.filter(x=>x.status==='active').map(x=>({id:x.id,label:dirs[x.direction]+' · '+x.reference+' · 分期 '+x.term_key+' · '+ui().money(x.amount)+' 元'})),c.row?.data.native_allocation_id||c.seed.allocationId||'');
    c.source=null;$('#company-cash-parts').innerHTML='';$('#company-cash-source-note').textContent='请选择本往来的实际资金归属，再读取原流水。';
  }
  async function open(kind,row=null,seed={},outer=()=>true){const number=++epoch,profile=ui().profile();if(!profile)return;
    const [sources,accruals,cash]=await Promise.all([api(ui().base+'/service-sources?limit=100',undefined,{},outer),api(ui().base+'/documents/service_accrual?status=posted&limit=100',undefined,{},outer),api(ui().base+'/documents/obligation_cash?status=posted&limit=100',undefined,{},outer)]);
    if(!outer()||number!==epoch||!sources||!accruals||!cash)return;
    const c={kind,row,seed,number,profile,source:null,obligation:null,sources:sources.items,allAccruals:accruals.items,accruals:[],cashSources:cash.items.filter(r=>!r.data.direction.startsWith('refund_'))};context=c;
    const d=row?.data||{};let body='';
    if(kind==='obligation_cash'){
      body=select('原公司往来','obligation_id',c.sources.map(x=>({id:x.id,label:x.code+' · '+x.party+' · '+x.title})),d.native_obligation_id||seed.sourceId||'')+'<button type="button" data-company-cash="load-obligation">读取本往来资金归属</button>'+select('实际资金归属','source_id',[])+'<button type="button" data-company-cash="load-allocation">读取原流水</button>';
      body+=select('退款对应的原资金入账单','cash_id',listOptions(c.cashSources),d.cash_id||'',false)+select('银行存款科目','bank_account',profile.accounts.filter(x=>x.data.purpose==='bank').map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),d.bank_account||'');
      body+=Object.entries({organization:'组织',supplier:'供应商（应付必选）',project:'项目',cost_center:'成本中心'}).map(([k,label])=>select(label,'ref_'+k,profile.masters[k].map(x=>({id:x.id,label:x.code+' · '+x.name})),d.references?.[k]?.id||'',false)).join('');
      body+=select('客户（应收必选）','customer_id',profile.customers.map(x=>({id:x.id,label:x.data.code+' · '+x.data.name})),d.customer?.id||'',false)+input('主体关系说明','party_relation',d.party_relation||'','text','maxlength="1000"',false)+'<div id="company-cash-parts"></div><button type="button" data-company-cash="add">增加本次履约核销</button><p id="company-cash-remainder"></p>';
    }else body=select('原预付或预收资金入账单','cash_id',listOptions(c.cashSources),d.cash_id||seed.cash?.id||'')+'<button type="button" data-company-cash="load-cash">读取原预付款余额</button>'+select('本分期已入账履约单','accrual_id',[],d.accrual_id||'')+input('本次核销金额（元）','amount',d.total||'','number','min="0.01" step="0.01"');
    body+='<p id="company-cash-source-note"></p>'+input('记账日期','posting_date',d.posting_date||today(),'date')+input('按原单编号或名称查找','query','','text','maxlength="160"',false)+select('查找范围','query_kind',[{id:'obligation',label:'公司往来'},{id:'accrual',label:'履约入账单'},{id:'cash',label:'资金入账单'}],'obligation')+'<button type="button" data-company-cash="find">查找并加入可选记录</button><p id="company-cash-find-note"></p><label>办理说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><p>资金以原收付款和归属为准，不另行执行银行支付。保存草稿并补充核对依据后，提交另一账号审批。</p><button type="submit">保存本次草稿</button>';
    openDialog((row?'修改':'新建')+ui().labels[kind],'<form id="company-cash-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+body+'</div></form>','office-business');c.form=$('#company-cash-form');c.valid=ui().scope(true);
    if(kind==='obligation_cash'&&(d.native_obligation_id||seed.sourceId)){
      const id=d.native_obligation_id||seed.sourceId;if(!c.sources.some(x=>x.id===id)){const item=await api(ui().base+'/service-sources/'+encodeURIComponent(id),undefined,{},c.valid);if(!valid()||!item)return;c.sources.push(item);c.form.elements.obligation_id.innerHTML=options(c.sources.map(x=>({id:x.id,label:x.code+' · '+x.party+' · '+x.title})),id);}
      await loadObligation(id);if(valid()&&(d.native_allocation_id||seed.allocationId))await loadAllocation(d.native_allocation_id||seed.allocationId);
    }else if(kind==='service_advance_apply'&&(d.cash_id||seed.cash?.id))await loadCash(d.cash_id||seed.cash.id);
  }
  document.addEventListener('input',event=>{if(valid()&&event.target.closest('#company-cash-form'))updateRemainder();});
  document.addEventListener('click',event=>{const b=event.target.closest('[data-company-cash]');if(!b||!valid()||!b.closest('#company-cash-form')||b.disabled)return;const c=context;
    (async()=>{const a=b.dataset.companyCash;
      if(a==='load-obligation')await loadObligation(val(c.form,'obligation_id'));
      else if(a==='load-allocation')await loadAllocation(val(c.form,'source_id'));
      else if(a==='load-cash')await loadCash(val(c.form,'cash_id'));
      else if(a==='add'){if(!c.source)throw Error('请先读取原流水。');$('#company-cash-parts').insertAdjacentHTML('beforeend',application());updateRemainder();}
      else if(a==='remove'){b.closest('[data-company-cash-part]').remove();updateRemainder();}
      else if(a==='find'){
        const q=val(c.form,'query').trim(),type=val(c.form,'query_kind');if(!q)throw Error('请填写编号或名称。');
        const path=type==='obligation'?'/service-sources?':'/documents/'+(type==='accrual'?'service_accrual':'obligation_cash')+'?status=posted&';
        const result=await api(ui().base+path+new URLSearchParams({q,limit:'100'}),undefined,{},c.valid);if(!valid()||c!==context||!result)return;
        const target=type==='obligation'?c.sources:type==='accrual'?c.allAccruals:c.cashSources;
        for(const x of result.items){if(type==='cash'&&x.data.direction.startsWith('refund_'))continue;const i=target.findIndex(r=>r.id===x.id);if(i<0)target.push(x);else target[i]=x;}
        if(type==='obligation'&&c.kind==='obligation_cash')c.form.elements.obligation_id.innerHTML=options(c.sources.map(x=>({id:x.id,label:x.code+' · '+x.party+' · '+x.title})),val(c.form,'obligation_id'));
        if(type==='accrual'){c.accruals=eligibleAccruals(c.allAccruals);c.form.querySelectorAll('[name="accrual_id"]').forEach(el=>el.innerHTML=options(listOptions(c.accruals),el.value));}
        if(type==='cash')c.form.elements.cash_id.innerHTML=options(listOptions(c.cashSources),val(c.form,'cash_id'));
        $('#company-cash-find-note').textContent='找到 '+result.items.length+' 项。'+(result.next?'还有更多，请用完整编号缩小范围。':'');
      }
    })().catch(e=>notice(e.message,true));
  });
  document.addEventListener('submit',event=>{const f=event.target;if(f.id!=='company-cash-form'||!valid())return;event.preventDefault();if(f._saving)return;const c=context;f._saving=true;const buttons=[...f.querySelectorAll('button')];buttons.forEach(x=>x.disabled=true);
    (async()=>{if(!c.source)throw Error('请先读取原资金和核对余额。');let fields;
      if(c.kind==='obligation_cash'){
        if(c.source.allocation.id!==val(f,'source_id')||c.source.obligation.id!==val(f,'obligation_id'))throw Error('原往来或资金选择已改变，请重新读取。');
        fields={source_id:c.source.allocation.id,source_version:c.source.allocation.version,posting_date:val(f,'posting_date'),bank_account:val(f,'bank_account'),cash_id:val(f,'cash_id')||null,party_relation:val(f,'party_relation'),customer_id:val(f,'customer_id')||null,references:Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,val(f,'ref_'+k)||null])),applications:[...f.querySelectorAll('[data-company-cash-part]')].map(el=>({id:el.dataset.companyCashPart,accrual_id:val(el,'accrual_id'),amount:val(el,'amount')}))};
      }else{if(c.source.record.id!==val(f,'cash_id'))throw Error('原预付款选择已改变，请重新读取余额。');fields={cash_id:c.source.record.id,accrual_id:val(f,'accrual_id'),amount:val(f,'amount'),posting_date:val(f,'posting_date')};}
      const path=c.row?'/record/'+c.kind+'/'+encodeURIComponent(c.row.id)+'/actions/edit':'/create/'+c.kind;
      const result=await api(ui().base+path,{key:f.dataset.key,version:c.row?.version||0,reason:val(f,'reason'),fields},{},c.valid);if(valid()&&c===context&&result)await ui().saved(result);
    })().catch(e=>notice(e.message,true)).finally(()=>{f._saving=false;buttons.forEach(x=>x.disabled=false);});
  });
  return {open};
})();
