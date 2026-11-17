'use strict';
window.OfficeSalesForms=(()=>{
  let context=null,epoch=0;
  const ui=()=>OfficeBusinessUI;
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value??'')+'" '+extra+' '+(required?'required':'')+'></label>';
  const select=(label,name,options,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+options.map(x=>'<option value="'+esc(x.id)+'" '+(String(x.id)===String(value??'')?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const val=(el,name)=>el.querySelector('[name="'+name+'"]')?.value??'';
  const positive=s=>/^\d+(?:\.\d{1,6})?$/.test(String(s))&&/[1-9]/.test(String(s));
  const catalog=rows=>rows.map(x=>({id:x.id,label:x.data.code+' · '+x.data.name}));
  const options=kind=>(context.sources[kind]||[]).map(x=>({id:x.id,label:x.data.code+' · '+(x.data.customer?.name||'')+(x.data.title?' · '+x.data.title:'')+(x.data.bank_reference?' · '+x.data.bank_reference:'')}));
  const refs=d=>Object.entries({organization:'组织',supplier:'供应商（可选）',project:'项目',cost_center:'成本中心'}).map(([k,label])=>select(label,'ref_'+k,context.profile.masters[k].map(x=>({id:x.id,label:x.code+' · '+x.name})),d?.[k]?.id||'',false)).join('');
  const qty=(name,value)=>input('本次数量',name,value,'number','min="0" step="0.000001"');
  async function load(kind,valid,q=''){
    const result=await api(ui().base+'/documents/'+kind+'?'+new URLSearchParams({status:'posted',q,limit:'100'}),undefined,{},valid);
    return result?.items||[];
  }
  function lineMarkup(k,line={}){
    const c=context,id=line.id||key();let html='';
    if(['sale_order','sale_quotation','sale_order_change'].includes(k)){
      const type=line.line_type||'goods';
      html=select('销售类型','line_type',[{id:'goods',label:'商品'},{id:'service',label:'服务'}],type);
      html+=type==='goods'?select('销售品目','item_id',catalog(c.profile.items),line.item_id)+select('出库仓库','warehouse_id',catalog(c.profile.warehouses),line.warehouse_id):input('服务内容','description',line.description||line.item_name||'','text','maxlength="200"')+input('计量单位','unit',line.unit||'项','text','maxlength="20"');
      html+=qty('quantity',line.quantity||'1')+input('未税单价（元）','unit_price',line.unit_price||'','number','min="0" step="0.000001"')+input('税额比例（%）','tax_rate',line.tax_rate||'0','number','min="0" max="100" step="0.000001"');
    }else if(k==='sale_delivery'){
      html='<p>'+esc(line.item_name)+' · '+esc(line.line_type==='service'?'服务验收':'商品签收')+'</p>'+qty('quantity',line.quantity||'0');
      if(line.line_type==='goods')html+=select('出库库存批次','lot_id',c.lots.filter(x=>x.item_id===line.item_id&&x.warehouse_id===line.warehouse_id).map(x=>({id:x.lot_id,label:x.source_codes.join('、')+' · '+x.quantity+' '+x.unit})),line.lot_id);
    }else if(['sale_invoice','sale_return'].includes(k)){
      html='<p>'+esc(line.item_name)+' · '+esc(line.delivery_code||'原交付')+' · '+esc(line.invoice_code||'未开票部分')+' · 可办数量 '+esc(line.available_quantity||line.quantity||'0')+'</p>'+qty('quantity',line.quantity||'0');
      if(k==='sale_return'&&line.line_type==='goods')html+=select('退回验收入库仓库','to_warehouse_id',catalog(c.profile.warehouses),line.to_warehouse_id||line.warehouse_id);
    }else if(k==='sale_collection'){
      html=select('对应交付应收','delivery_id',options('sale_delivery'),line.delivery_id)+input('本次分配金额（元）','amount',line.amount||'0.00','number','min="0.01" step="0.01"');
      if(c.direction==='refund')html+=select('退款对应原收款','refund_of',receiptOptions(line.delivery_id),line.refund_of);
      html+='<p class="sales-line-position muted"></p>';
    }
    return '<fieldset class="business-line" data-sales-line="'+esc(id)+'"><legend>业务明细</legend><div class="business-form-grid">'+html+'</div><button type="button" data-sales="remove-line">移除此明细</button></fieldset>';
  }
  function append(line={}){const box=$('#sales-lines');box.insertAdjacentHTML('beforeend',lineMarkup(context.kind,line));box.lastElementChild._source={...line};}
  function receiptOptions(deliveryId){return (context.sources.sale_collection||[]).filter(x=>x.data.direction==='receipt'&&x.data.allocations.some(a=>a.delivery_id===deliveryId)).map(x=>({id:x.id,label:x.data.code+' · '+x.data.bank_reference}));}
  async function open(kind,row=null,seed={},outer=()=>true){
    const number=++epoch,base=ui().scope(),valid=()=>outer()&&base()&&number===epoch,profile=ui().profile();
    const c={kind,row,profile,sources:{},lots:[],direction:row?.data.direction||seed.direction||'receipt',number};
    if(kind==='sale_advance_apply'){c.sources.sale_advance=await load('sale_advance',valid);c.sources.sale_delivery=await load('sale_delivery',valid);}
    if(['sale_invoice','sale_return','sale_collection'].includes(kind))c.sources.sale_delivery=await load('sale_delivery',valid);
    if(kind==='sale_collection')c.sources.sale_collection=await load('sale_collection',valid);
    if(kind==='sale_delivery'){
      const orderId=row?.data.order_id||seed.order?.id;if(!orderId)throw Error('请从已批准的销售订单登记交付。');
      const result=await api(ui().base+'/record/'+encodeURIComponent(orderId),undefined,{},valid);if(!valid()||!result)return;c.order=result.record;c.fulfilled=result.fulfilled||{};
      const date=today(),summary=await api(ui().base+'/summary?'+new URLSearchParams({date_from:date.slice(0,4)+'-01-01',date_to:date}),undefined,{},valid);if(!valid())return;c.lots=(summary?.stock||[]).filter(x=>positive(x.quantity));
    }
    if(seed.delivery&&!c.sources.sale_delivery?.some(x=>x.id===seed.delivery.id))(c.sources.sale_delivery||=[]).unshift(seed.delivery);
    if(seed.advance&&!c.sources.sale_advance?.some(x=>x.id===seed.advance.id))(c.sources.sale_advance||=[]).unshift(seed.advance);
    if(!valid())return;context=c;const d=row?.data||{};let html='',initial=[];
    if(kind==='sale_advance'){
      html=select('办理方向','direction',[{id:'receive',label:'登记客户预收'},{id:'refund',label:'退款原客户预收'}],c.direction)+select('客户','customer_id',catalog(profile.customers),(d.customer||seed.advance?.data?.customer)?.id||'',false)+input('实际资金记账日期','posting_date',d.posting_date||today(),'date')+select('实际资金银行科目','bank_account',profile.accounts.filter(x=>x.data.purpose==='bank').map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),d.bank_account||profile.book[0].data.accounts.bank)+input('本次金额（元）','total',d.total||'0.00','number','min="0.01" step="0.01"')+input('原客户预收ID（退款必填）','advance_id',d.advance_id||seed.advance?.id||'','text','',false)+input('原客户预收版本（退款必填）','advance_version',d.advance_version||seed.advance?.version||'','number','min="1" step="1"',false)+input('更正的原客户预收登记编号（可选）','correction_code','','text','maxlength="50"',false)+refs(d.references||seed.advance?.data?.references||{});
    }else if(kind==='sale_advance_apply'){
      html=select('原客户预收','advance_id',options('sale_advance'),d.advance_id||seed.advance?.id||'')+select('交付应收','delivery_id',options('sale_delivery'),d.delivery_id||seed.delivery?.id||'')+input('原客户预收版本','advance_version',d.advance_version||seed.advance?.version||'','number','min="1" step="1"')+input('交付来源版本','delivery_version',d.delivery_version||seed.delivery?.version||'','number','min="1" step="1"')+input('核销记账日期','posting_date',d.posting_date||today(),'date')+input('核销金额（元）','total',d.total||'0.00','number','min="0.01" step="0.01"');
    }else if(kind==='sale_order_change'){
      c.order=seed.order||row?.data?.order_snapshot;if(!c.order)throw Error('请从已批准的销售订单申请变更。');
      const source=c.order.version||c.order.data?.version||row?.data?.source_version||'';const orderData=c.order.data||c.order;
      html='<p>来源销售订单：'+esc(orderData.code+' · '+orderData.title)+'</p><input type="hidden" name="order_id" value="'+esc(c.order.id||row?.data?.order_id||'')+'"><input type="hidden" name="source_version" value="'+esc(source)+'">'+input('生效日期','effective_on',d.effective_on||today(),'date')+input('变更后销售名称','title',d.title||orderData.title||'','text','maxlength="120"')+input('变更后计划交付日期','expected_date',d.expected_date||orderData.expected_date||today(),'date')+input('变更后销售约定（可选）','note',d.note||orderData.note||'','text','maxlength="1000"',false)+'<p>已交付数量和原订单明细集合由服务端锁定；原订单、审批和后续交付历史继续保留。</p>';initial=d.lines||orderData.lines||[];
    }else if(kind==='sale_order'){
      html=input('销售订单名称','title',d.title||'','text','maxlength="120"')+select('客户','customer_id',catalog(profile.customers),d.customer?.id)+input('下单日期','order_date',d.order_date||today(),'date')+input('计划交付日期','expected_date',d.expected_date||today(),'date')+'<fieldset><legend>业务归属</legend>'+refs(d.references)+'</fieldset>'+input('销售约定（可选）','note',d.note||'','text','maxlength="1000"',false);initial=d.lines||[{}];
    }else if(kind==='sale_quotation'){
      html=input('销售报价名称','title',d.title||'','text','maxlength="120"')+select('客户','customer_id',catalog(profile.customers),d.customer?.id)+input('报价日期','quoted_on',d.quoted_on||today(),'date')+input('有效截止日期','valid_until',d.valid_until||today(),'date')+'<fieldset><legend>业务归属</legend>'+refs(d.references)+'</fieldset>'+input('报价说明（可选）','note',d.note||'','text','maxlength="1000"',false);initial=d.lines||[{}];
    }else if(kind==='sale_quotation_award'){
      html='<p>来源销售报价：'+esc(d.code+' · '+d.title)+'</p>'+input('订单日期','order_date',today(),'date')+input('计划交付日期','expected_date',d.valid_until||today(),'date')+'<p>生成后只建立销售订单草稿，仍须按原订单流程提交审批；原报价和历史版本继续保留。</p>';
    }else if(kind==='sale_delivery'){
      html='<p>来源订单 '+esc(c.order.data.code+' · '+c.order.data.title)+'</p>'+input('实际交付记账日期','posting_date',d.posting_date||today(),'date')+input('约定付款到期日','due_date',d.due_date||today(),'date')+input('签收或验收凭据编号','delivery_reference',d.delivery_reference||'','text','maxlength="120"')+select('增加订单明细','order_line',c.order.data.lines.map(x=>({id:x.id,label:x.item_name+' · 订单数量 '+x.quantity+' '+x.unit})),'',false)+'<button type="button" data-sales="add-order-line">加入本次交付</button>';
      initial=d.lines||[];
    }else if(['sale_invoice','sale_return'].includes(kind)){
      html=input('记账日期','posting_date',d.posting_date||today(),'date');
      if(kind==='sale_invoice')html+=input('已开具发票或结算单号','invoice_number',d.invoice_number||'','text','maxlength="100"')+input('开具日期','invoice_date',d.invoice_date||today(),'date')+'<p>登记已开具单据并核对交付，不再次确认收入，不向税务系统开票。</p>';
      else html+=input('退货或服务终止凭据编号','return_reference',d.return_reference||'','text','maxlength="120"')+input('红字或抵减凭据编号（已开票时必填）','credit_reference',d.credit_reference||'','text','maxlength="120"',false)+'<label class="check-row"><input type="checkbox" name="confirmed_return" '+(d.confirmed_return?'checked':'')+' required>实物已验收入库，或服务终止已由双方核对</label>';
      html+=select('增加交付来源','delivery_source',options('sale_delivery'),'',false)+'<button type="button" data-sales="add-delivery">读取可办明细</button>';initial=d.lines||[];
    }else if(kind==='sale_collection'){
      html=select('资金方向','direction',[{id:'receipt',label:'客户收款'},{id:'refund',label:'客户退款'}],c.direction)+input('实际资金记账日期','posting_date',d.posting_date||today(),'date')+select('实际资金银行科目','bank_account',profile.accounts.filter(x=>x.data.purpose==='bank').map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),d.bank_account||profile.book[0].data.accounts.bank)+input('更正的原收退款单编号（可选）','correction_code','','text','maxlength="50"',false);initial=d.allocations||[seed.delivery?{delivery_id:seed.delivery.id}:{}];
    }
    if(['sale_invoice','sale_return','sale_collection'].includes(kind))html+=input('按客户或编号查找来源','source_query','','text','maxlength="160"',false)+'<button type="button" data-sales="find-source">查找并加入可选来源</button><p id="sales-source-result" class="muted"></p>';
    html+='<div id="sales-lines"></div>'+(['sale_order','sale_quotation','sale_collection'].includes(kind)?'<button type="button" data-sales="add-line">增加明细</button>':'')+'<label>办理说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><p>保存草稿后补充本次原件，再提交审批。交付、开票、退回和资金登记须保留相应签收、验收、票据或银行依据。</p><button type="submit">保存'+(row?'修改':'记录')+'</button>';
    openDialog((row?'修改':'新建')+ui().labels[kind],'<form id="sales-document" data-key="'+esc(key())+'"><div class="business-form-grid">'+html+'</div></form>','office-business');
    c.form=$('#sales-document');c.valid=ui().scope(true);initial.forEach(append);
    if(seed.delivery&&['sale_invoice','sale_return'].includes(kind))await addDelivery(seed.delivery.id);
    if(kind==='sale_collection')for(const line of c.form.querySelectorAll('[data-sales-line]'))await updatePosition(line,false);
  }
  function current(){return context&&context.form?.isConnected&&context.valid()&&context.number===epoch;}
  async function addDelivery(id){
    const c=context;if(!id)throw Error('请选择已确认的交付来源。');
    const result=await api(ui().base+'/sale-delivery-basis/'+encodeURIComponent(id),undefined,{},c.valid);if(!current()||!result||context!==c)return;
    const rows=c.kind==='sale_invoice'?result.billable_lines:result.return_options;if(!rows.length)throw Error('该交付当前没有可办数量，请核对已有发票、退回和待审批记录。');
    rows.forEach(x=>append({...x,id:key(),quantity:'0'}));
  }
  async function updatePosition(line,fill=true){
    const c=context,id=val(line,'delivery_id');if(!id)return;const request=Symbol();line._positionRequest=request;
    const result=await api(ui().base+'/sale-delivery-basis/'+encodeURIComponent(id),undefined,{},c.valid);if(!current()||context!==c||!line.isConnected||line._positionRequest!==request||val(line,'delivery_id')!==id||!result)return;
    line._delivery=result.delivery;const p=result.receivable;line.querySelector('.sales-line-position').textContent='应收未收 '+p.outstanding+' 元 · 待退款 '+p.refund_due+' 元';
    if(fill)line.querySelector('[name="amount"]').value=p[c.direction==='receipt'?'outstanding':'refund_due'];
    if(c.direction==='refund'){const select=line.querySelector('[name="refund_of"]'),old=select.value;select.innerHTML='<option value="">请选择</option>'+receiptOptions(id).map(x=>'<option value="'+esc(x.id)+'">'+esc(x.label)+'</option>').join('');select.value=old;}
  }
  function values(form){
    const c=context,k=c.kind,lines=[...form.querySelectorAll('[data-sales-line]')].map(el=>{
      const id=el.dataset.salesLine,s=el._source||{},read=n=>val(el,n);
      if(['sale_order','sale_quotation','sale_order_change'].includes(k)){const type=read('line_type');return {id,line_type:type,quantity:read('quantity'),unit_price:read('unit_price'),tax_rate:read('tax_rate'),...(type==='goods'?{item_id:read('item_id'),warehouse_id:read('warehouse_id')}:{description:read('description'),unit:read('unit')})};}
      if(k==='sale_delivery')return {id,order_line_id:s.order_line_id,quantity:read('quantity'),lot_id:s.line_type==='goods'?read('lot_id'):null};
      if(k==='sale_invoice')return {id,delivery_id:s.delivery_id,delivery_line_id:s.delivery_line_id,quantity:read('quantity')};
      if(k==='sale_return')return {id,delivery_id:s.delivery_id,delivery_line_id:s.delivery_line_id,quantity:read('quantity'),invoice_id:s.invoice_id||null,invoice_line_id:s.invoice_line_id||null,to_warehouse_id:s.line_type==='goods'?read('to_warehouse_id'):null};
      const source=el._delivery||c.sources.sale_delivery.find(x=>x.id===read('delivery_id'));if(!source)throw Error('请选择交付应收。');
      return {id,delivery_id:source.id,delivery_version:source.version,amount:read('amount'),refund_of:c.direction==='refund'?read('refund_of'):null};
    }).filter(x=>!['sale_delivery','sale_invoice','sale_return'].includes(k)||positive(x.quantity));
    if(k==='sale_order')return {title:val(form,'title'),customer_id:val(form,'customer_id'),order_date:val(form,'order_date'),expected_date:val(form,'expected_date'),note:val(form,'note'),references:Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,val(form,'ref_'+k)||null])),lines};
    if(k==='sale_order_change')return {order_id:val(form,'order_id'),source_version:Number(val(form,'source_version')),effective_on:val(form,'effective_on'),title:val(form,'title'),expected_date:val(form,'expected_date'),note:val(form,'note'),lines};
    if(k==='sale_advance')return {direction:val(form,'direction'),customer_id:val(form,'customer_id')||null,posting_date:val(form,'posting_date'),bank_account:val(form,'bank_account'),total:val(form,'total'),advance_id:val(form,'advance_id')||null,advance_version:val(form,'advance_version')?Number(val(form,'advance_version')):null,correction_of:c.row?.data.correction_of||null,references:Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,val(form,'ref_'+k)||null]))};
    if(k==='sale_advance_apply')return {advance_id:val(form,'advance_id'),advance_version:Number(val(form,'advance_version')),delivery_id:val(form,'delivery_id'),delivery_version:Number(val(form,'delivery_version')),posting_date:val(form,'posting_date'),total:val(form,'total')};
    if(k==='sale_quotation')return {title:val(form,'title'),customer_id:val(form,'customer_id'),quoted_on:val(form,'quoted_on'),valid_until:val(form,'valid_until'),note:val(form,'note'),references:Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,val(form,'ref_'+k)||null])),lines};
    if(k==='sale_delivery')return {order_id:c.order.id,posting_date:val(form,'posting_date'),due_date:val(form,'due_date'),delivery_reference:val(form,'delivery_reference'),lines};
    if(k==='sale_invoice')return {invoice_number:val(form,'invoice_number'),invoice_date:val(form,'invoice_date'),posting_date:val(form,'posting_date'),lines};
    if(k==='sale_return')return {posting_date:val(form,'posting_date'),return_reference:val(form,'return_reference'),credit_reference:val(form,'credit_reference'),confirmed_return:form.elements.confirmed_return.checked,lines};
    return {posting_date:val(form,'posting_date'),bank_account:val(form,'bank_account'),direction:c.direction,allocations:lines};
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-sales]');if(!b||!current()||b.disabled)return;const c=context,action=b.dataset.sales;
    if(action==='remove-line'){b.closest('[data-sales-line]').remove();return;}
    if(action==='add-line'){append({});return;}
    if(action==='add-order-line'){const source=c.order.data.lines.find(x=>x.id===val(c.form,'order_line'));if(!source){notice('请选择订单明细。',true);return;}append({...source,id:key(),order_line_id:source.id,quantity:'0'});return;}
    b.disabled=true;
    (async()=>{if(action==='add-delivery')await addDelivery(val(c.form,'delivery_source'));
      if(action==='find-source'){const q=val(c.form,'source_query'),rows=await load('sale_delivery',c.valid,q);if(!current()||context!==c)return;const merged=new Map(c.sources.sale_delivery.map(x=>[x.id,x]));rows.forEach(x=>merged.set(x.id,x));c.sources.sale_delivery=[...merged.values()];
        for(const select of c.form.querySelectorAll('select[name="delivery_id"],select[name="delivery_source"]')){const chosen=select.value;select.innerHTML='<option value="">请选择</option>'+options('sale_delivery').map(x=>'<option value="'+esc(x.id)+'">'+esc(x.label)+'</option>').join('');select.value=chosen;}
        if(c.kind==='sale_collection'){const receipts=await load('sale_collection',c.valid,q);if(!current()||context!==c)return;const map=new Map(c.sources.sale_collection.map(x=>[x.id,x]));receipts.forEach(x=>map.set(x.id,x));c.sources.sale_collection=[...map.values()];for(const line of c.form.querySelectorAll('[data-sales-line]'))await updatePosition(line,false);}
        $('#sales-source-result').textContent='找到 '+rows.length+' 份交付来源。';
      }
    })().catch(error=>notice(error.message,true)).finally(()=>b.disabled=false);
  });
  document.addEventListener('change',event=>{
    if(!current()||!event.target.closest('#sales-document'))return;const c=context;
    if(event.target.name==='line_type'){const el=event.target.closest('[data-sales-line]'),old={id:el.dataset.salesLine,line_type:event.target.value,quantity:val(el,'quantity'),unit_price:val(el,'unit_price'),tax_rate:val(el,'tax_rate')};el.outerHTML=lineMarkup(c.kind,old);}
    if(event.target.name==='direction'){c.direction=event.target.value;$('#sales-lines').innerHTML='';append({});}
    if(event.target.name==='delivery_id')updatePosition(event.target.closest('[data-sales-line]')).catch(error=>notice(error.message,true));
  });
  document.addEventListener('submit',event=>{
    const form=event.target;if(form.id!=='sales-document'||!current())return;event.preventDefault();if(form._saving)return;const c=context;form._saving=true;const buttons=[...form.querySelectorAll('button')];buttons.forEach(x=>x.disabled=true);
    (async()=>{const data=c.kind==='sale_quotation_award'?{order_date:val(form,'order_date'),expected_date:val(form,'expected_date')}:values(form);if(c.kind==='sale_collection'||c.kind==='sale_advance'){
      const code=val(form,'correction_code').trim();data.correction_of=c.row?.data.correction_of||null;
      if(code){const sourceKind=c.kind==='sale_advance'?'sale_advance':'sale_collection';const result=await api(ui().base+'/documents/'+sourceKind+'?'+new URLSearchParams({q:code,status:'cancelled',limit:'100'}),undefined,{},c.valid);if(!current()||context!==c)return;const matches=result.items.filter(x=>x.data.code===code);if(matches.length!==1)throw Error('未找到已冲销的原登记，请核对编号。');data.correction_of=matches[0].id;}}
      const path=c.kind==='sale_quotation_award'?'/record/sale_quotation/'+encodeURIComponent(c.row.id)+'/actions/award':c.row?'/record/'+c.kind+'/'+encodeURIComponent(c.row.id)+'/actions/edit':'/create/'+c.kind;
      const result=await api(ui().base+path,{key:form.dataset.key,version:c.row?.version||0,reason:val(form,'reason'),fields:data},{},c.valid);if(current()&&context===c&&result)await ui().saved(result);
    })().catch(error=>notice(error.message,true)).finally(()=>{form._saving=false;buttons.forEach(x=>x.disabled=false);});
  });
  return {open};
})();
