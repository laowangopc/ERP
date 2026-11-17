'use strict';
window.OfficePurchaseChangeForms=(()=>{
  let context=null,epoch=0;const ui=()=>OfficeBusinessUI;
  const val=(el,name)=>el.querySelector('[name="'+name+'"]')?.value??'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const options=(rows,value='')=>'<option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===value?'selected':'')+'>'+esc(x.label)+'</option>').join('');
  const select=(label,name,rows,value='',extra='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+extra+' '+(required?'required':'')+'>'+options(rows,value)+'</select></label>';
  const catalog=(rows)=>rows.map(r=>({id:r.id,label:r.data.code+' · '+r.data.name}));
  const orderOptions=()=>context.orders.map(r=>({id:r.id,label:r.data.code+' · '+r.data.title}));
  const quoteOptions=()=>context.quotes.filter(r=>r.data.requisition_id===context.source?.record.data.requisition_id).map(r=>({id:r.id,label:r.data.code+' · '+r.data.references.supplier.name+' · '+r.data.reference}));
  function valid(){return context&&context.number===epoch&&context.valid()&&context.form?.isConnected;}
  function withOld(rows,id,label){return id&&!rows.some(x=>x.id===id)?[...rows,{id,label:label+'（原订单）'}]:rows;}
  function line(item={}){const c=context,source=c.source?.record.data,old=source?.lines.find(x=>x.id===item.id),rule=c.source?.change_constraints.lines[item.id],protectedRow=Boolean(rule?.protected),disabled=protectedRow?'disabled':'';
    const items=withOld(catalog(c.profile.items),old?.item_id,old?.item_code+' · '+old?.item_name),warehouses=withOld(catalog(c.profile.warehouses),old?.warehouse_id,old?.warehouse_name);
    const quoteLines=(c.quote?.data.lines||[]).map(x=>({id:x.id,label:x.item_name+' · '+x.quantity+' '+x.unit+' · 单价 '+x.unit_price+' 元'}));
    let body=select('采购品目','item_id',items,item.item_id||'',disabled)+select('收货仓库','warehouse_id',warehouses,item.warehouse_id||'',disabled)+input('变更后总数量','quantity',item.quantity??'1','number','min="'+(rule?.minimum||'0.000001')+'" step="0.000001"')+input('变更后未税单价（元）','unit_price',item.unit_price??'','number','min="0.000001" step="0.000001" '+disabled)+input('税额比例（%）','tax_rate',item.tax_rate??'0','number','min="0" max="100" step="0.000001" '+disabled);
    if(c.quote)body+=select('对应新报价明细','quotation_line_id',quoteLines,item.change_quotation_line_id||item.quotation_line_id||'','',false);
    const description=old?'原数量 '+old.quantity+' '+old.unit+' · 原未税单价 '+old.unit_price+' 元 · 原未税金额 '+ui().money(old.net)+' 元':'新增明细，审批通过后才增加采购承诺。';
    return '<fieldset data-purchase-change-line="'+esc(item.id||key())+'"><legend>'+esc(old?'原订单明细':'新增采购明细')+'</legend><p>'+esc(description)+'</p>'+(protectedRow?'<p>原行已有收货历史，品目、仓库、价格和税率保持原样；总数量至少保留 '+esc(rule.minimum)+'。剩余改价请另加明细。</p>':'')+'<div class="business-form-grid">'+body+'</div>'+(!protectedRow?'<button type="button" data-purchase-change="remove">移除此未履约明细</button>':'')+'</fieldset>';
  }
  function currentLines(){return [...context.form.querySelectorAll('[data-purchase-change-line]')].map(el=>({id:el.dataset.purchaseChangeLine,item_id:val(el,'item_id'),warehouse_id:val(el,'warehouse_id'),quantity:val(el,'quantity'),unit_price:val(el,'unit_price'),tax_rate:val(el,'tax_rate'),...(val(el,'quotation_line_id')?{quotation_line_id:val(el,'quotation_line_id')}:{})}));}
  function showLines(rows){$('#purchase-change-lines').innerHTML=rows.map(line).join('');}
  async function readQuote(id,retain=true){const c=context,rows=retain?currentLines():null,ticket=c.quoteRequest=(c.quoteRequest||0)+1,sourceTicket=c.sourceRequest;
    const quote=id?(await api(ui().base+'/record/'+encodeURIComponent(id),undefined,{},c.valid))?.record:null;
    if(!valid()||c!==context||ticket!==c.quoteRequest||sourceTicket!==c.sourceRequest)return;c.quote=quote;
    if(c.quote){
      if(c.quote.kind!=='erp_business_quotation'||c.quote.data.status!=='approved')throw Error('请选择已审批的新报价。');
      if(!c.quotes.some(x=>x.id===c.quote.id))c.quotes.push(c.quote);
      c.form.elements.quotation_id.innerHTML=options(quoteOptions(),id);
    }
    showLines(rows||(c.row?.data.lines||c.source?.record.data.lines||[]));
    $('#purchase-change-quote-note').textContent=c.quote?c.quote.data.references.supplier.name+' · 有效期 '+c.quote.data.quoted_date+' 至 '+c.quote.data.valid_until+'。变更新增或改价明细须对应报价，累计数量仍受原需求控制。':'仅减少原数量或调整交期可保留原报价。需求生成的订单增加数量、改价或更换供应商时，请先取得新的有效报价。';
  }
  async function readOrder(id){const c=context,ticket=c.sourceRequest=(c.sourceRequest||0)+1;c.quoteRequest=(c.quoteRequest||0)+1;
    const result=await api(ui().base+'/record/'+encodeURIComponent(id),undefined,{},c.valid);if(!valid()||c!==context||ticket!==c.sourceRequest||!result)return;
    if(result.record.kind!=='erp_business_order'||result.record.data.status!=='approved')throw Error('请选择已审批且仍在执行的采购订单。');
    c.source=result;c.quote=null;const d=c.row?.data||result.record.data;
    c.form.elements.title.value=d.title;c.form.elements.expected_date.value=d.expected_date;c.form.elements.note.value=d.note||'';
    for(const k of ['organization','supplier','project','cost_center']){const el=c.form.elements['ref_'+k];el.value=d.references?.[k]?.id||'';el.disabled=result.change_constraints.has_activity||Boolean(result.record.data.requisition_id&&k!=='supplier');}
    c.form.elements.quotation_id.innerHTML=options(quoteOptions(),c.row?.data.new_quotation_id||'');
    $('#purchase-change-source-note').textContent=result.record.data.code+' · 原订单含税合计 '+ui().money(result.record.data.totals.total)+' 元。'+(result.change_constraints.has_activity?'已有收货或资金记录，原供应商和归属保持原样。':'本次可核对供应商和归属，审批通过后生效。');
    if(!c.orders.some(x=>x.id===id)){c.orders.push(result.record);c.form.elements.order_id.innerHTML=options(orderOptions(),id);}
    if(c.row?.data.new_quotation_id)await readQuote(c.row.data.new_quotation_id,false);else{showLines(d.lines);$('#purchase-change-quote-note').textContent='原订单与修改记录继续保留；实际收货、发票和已登记付款不会因变更而改写。';}
  }
  async function open(row=null,seed={},outer=()=>true){const number=++epoch,profile=ui().profile();if(!profile)return;
    const [orders,quotes]=await Promise.all([api(ui().base+'/documents/order?status=approved&limit=100',undefined,{},outer),api(ui().base+'/documents/quotation?status=approved&limit=100',undefined,{},outer)]);
    if(!outer()||number!==epoch||!orders||!quotes)return;
    const c={number,row,seed,profile,orders:orders.items,quotes:quotes.items,source:null,quote:null};context=c;const d=row?.data||{},id=d.order_id||seed.order?.id||'';
    let body=select('申请变更的原订单','order_id',orderOptions(),id)+'<button type="button" data-purchase-change="read-order">读取当前订单并核对</button><p id="purchase-change-source-note"></p>'+input('变更日期','effective_on',d.effective_on||today(),'date')+input('变更后采购名称','title',d.title||'','text','maxlength="120"')+input('变更后计划到货日','expected_date',d.expected_date||today(),'date');
    body+=Object.entries({organization:'组织',supplier:'供应商',project:'项目',cost_center:'成本中心'}).map(([k,label])=>select(label,'ref_'+k,profile.historical_masters[k].map(x=>({id:x.id,label:x.code+' · '+x.name+(x.status!=='active'?'（历史资料）':'')})),d.references?.[k]?.id||'','',k==='supplier')).join('');
    body+='<label>变更后采购说明<textarea name="note" maxlength="1000">'+esc(d.note||'')+'</textarea></label>'+select('本次变更新报价（按需要选择）','quotation_id',[],'','',false)+'<button type="button" data-purchase-change="read-quote">读取新报价</button><button type="button" data-purchase-change="add-quote">加入新报价明细</button><p id="purchase-change-quote-note"></p><div id="purchase-change-lines"></div><button type="button" data-purchase-change="add">增加剩余量或新品目明细</button>';
    body+=input('按订单或报价编号查找','query','','text','maxlength="160"',false)+select('查找范围','query_kind',[{id:'order',label:'原订单'},{id:'quotation',label:'新报价'}],'order')+'<button type="button" data-purchase-change="find">查找并加入可选记录</button><p id="purchase-change-find-result"></p><label>本次变更原因<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><p>保存草稿后补充变更确认或新报价原件，交由另一账号审批。审批前原订单继续按原约定执行。</p><button type="submit">保存订单变更草稿</button>';
    openDialog((row?'修改':'新建')+'采购订单变更','<form id="purchase-change-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+body+'</div></form>','office-business');c.form=$('#purchase-change-form');c.valid=ui().scope(true);if(id)await readOrder(id);
  }
  document.addEventListener('click',event=>{const b=event.target.closest('[data-purchase-change]');if(!b||!valid()||!b.closest('#purchase-change-form')||b.disabled)return;const c=context;
    (async()=>{const a=b.dataset.purchaseChange;
      if(a==='read-order')await readOrder(val(c.form,'order_id'));
      else if(a==='read-quote'){if(!c.source)throw Error('请先读取当前订单。');await readQuote(val(c.form,'quotation_id'));}
      else if(a==='add'){if(!c.source)throw Error('请先读取当前订单。');$('#purchase-change-lines').insertAdjacentHTML('beforeend',line());}
      else if(a==='remove')b.closest('[data-purchase-change-line]').remove();
      else if(a==='add-quote'){
        if(!c.quote||c.quote.id!==val(c.form,'quotation_id'))throw Error('请先读取当前选择的新报价。');
        c.quote.data.lines.forEach(x=>$('#purchase-change-lines').insertAdjacentHTML('beforeend',line({...x,id:key(),quotation_line_id:x.id})));
      }else if(a==='find'){
        const type=val(c.form,'query_kind'),q=val(c.form,'query').trim();if(!q)throw Error('请填写完整编号或名称。');
        const result=await api(ui().base+'/documents/'+type+'?'+new URLSearchParams({status:'approved',q,limit:'100'}),undefined,{},c.valid);if(!valid()||c!==context||!result)return;
        const target=type==='order'?c.orders:c.quotes;for(const r of result.items){const i=target.findIndex(x=>x.id===r.id);if(i<0)target.push(r);else target[i]=r;}
        const el=c.form.elements[type==='order'?'order_id':'quotation_id'];el.innerHTML=options(type==='order'?orderOptions():quoteOptions(),el.value);
        $('#purchase-change-find-result').textContent='找到 '+result.items.length+' 项。'+(result.next?'还有更多，请用完整编号缩小范围。':'');
      }
    })().catch(e=>notice(e.message,true));
  });
  document.addEventListener('submit',event=>{const f=event.target;if(f.id!=='purchase-change-form'||!valid())return;event.preventDefault();if(f._saving)return;const c=context;f._saving=true;const buttons=[...f.querySelectorAll('button')];buttons.forEach(x=>x.disabled=true);
    (async()=>{if(!c.source||c.source.record.id!==val(f,'order_id'))throw Error('请先读取当前所选订单并核对变更。');
      if(val(f,'quotation_id')&&(c.quote?.id!==val(f,'quotation_id')))throw Error('请先读取当前选择的新报价。');
      const fields={order_id:c.source.record.id,source_version:c.source.record.version,effective_on:val(f,'effective_on'),title:val(f,'title'),expected_date:val(f,'expected_date'),note:val(f,'note'),quotation_id:val(f,'quotation_id')||null,quotation_version:val(f,'quotation_id')?c.quote.version:null,references:Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,val(f,'ref_'+k)||null])),lines:currentLines()};
      const path=c.row?'/record/order_change/'+encodeURIComponent(c.row.id)+'/actions/edit':'/create/order_change';
      const result=await api(ui().base+path,{key:f.dataset.key,version:c.row?.version||0,reason:val(f,'reason'),fields},{},c.valid);if(valid()&&c===context&&result)await ui().saved(result);
    })().catch(e=>notice(e.message,true)).finally(()=>{f._saving=false;buttons.forEach(x=>x.disabled=false);});
  });
  return {open};
})();
