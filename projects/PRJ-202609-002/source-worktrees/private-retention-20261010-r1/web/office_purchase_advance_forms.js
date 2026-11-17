'use strict';
window.OfficePurchaseAdvanceForms=(()=>{
  let context=null,epoch=0;const ui=()=>OfficeBusinessUI;
  const val=(el,name)=>el.querySelector('[name="'+name+'"]')?.value??'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const options=(rows,value='')=>'<option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===value?'selected':'')+'>'+esc(x.label)+'</option>').join('');
  const select=(label,name,rows,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'>'+options(rows,value)+'</select></label>';
  const catalog=rows=>rows.map(r=>({id:r.id,label:r.data.code+' · '+r.data.title}));
  const cents=value=>/^\d+(?:\.\d{1,2})?$/.test(value)?BigInt(value.split('.')[0])*100n+BigInt((value.split('.')[1]||'').padEnd(2,'0')):null;
  const money=n=>(n<0n?'-':'')+(n<0n?-n:n)/100n+'.'+String((n<0n?-n:n)%100n).padStart(2,'0');
  function valid(){return context&&context.number===epoch&&context.valid()&&context.form?.isConnected;}
  function direction(){return context.kind==='purchase_advance_apply'?'apply':val(context.form,'direction');}
  function refundPart(part={}){const rows=(context.basis?.applications||[]).map(x=>({id:x.id,label:x.code+' · '+x.bill_code+' · 当前可退 '+ui().money(x.refundable)+' 元'}));
    return '<fieldset data-purchase-refund="'+esc(part.id||key())+'"><legend>原已核销款退回</legend><div class="business-form-grid">'+select('原预付款核销单','application_id',rows,part.application_id||'')+input('本次退回核销款（元）','amount',part.amount||'','number','min="0.01" step="0.01"')+'</div><button type="button" data-purchase-advance="remove">移除此分配</button></fieldset>';
  }
  function updateRefund(){if(!valid()||direction()!=='refund')return;const total=cents(val(context.form,'amount')),parts=[...context.form.querySelectorAll('[data-purchase-refund]')].map(el=>cents(val(el,'amount')));
    $('#purchase-advance-refund-note').textContent=total===null||parts.some(x=>x===null)?'请填写本次退款总额和各项金额，最多两位小数。':'原核销款退回 '+money(parts.reduce((a,x)=>a+x,0n))+' 元 · 原未用预付款退回 '+money(total-parts.reduce((a,x)=>a+x,0n))+' 元。';
  }
  function showDirection(){const c=context,dir=direction();c.request=(c.request||0)+1;c.order=null;c.basis=null;
    const order=c.form.elements.order_id,advance=c.form.elements.advance_id;
    order.closest('label').hidden=dir!=='pay';order.required=dir==='pay';advance.closest('label').hidden=dir==='pay';advance.required=dir!=='pay';
    $('#purchase-advance-refund-parts').hidden=dir!=='refund';$('#purchase-advance-add-refund').hidden=dir!=='refund';
    if(dir!=='refund'){$('#purchase-advance-refund-parts').innerHTML='';$('#purchase-advance-refund-note').textContent='';}
    if(c.form.elements.bill_id){c.form.elements.bill_id.closest('label').hidden=dir!=='apply';c.form.elements.bill_id.required=dir==='apply';}
    $('#purchase-advance-source-note').textContent='请选择来源后读取并核对原单。';
  }
  async function read(){const c=context,dir=direction(),id=val(c.form,dir==='pay'?'order_id':'advance_id');if(!id)throw Error('请先选择原订单或已登记的原预付款。');
    const ticket=c.request=(c.request||0)+1;c.order=null;c.basis=null;$('#purchase-advance-source-note').textContent='正在读取原单和可用余额…';
    const result=await api(ui().base+(dir==='pay'?'/record/':'/purchase-advances/')+encodeURIComponent(id)+(dir==='pay'?'':'/basis'),undefined,{},c.valid);
    if(!valid()||c!==context||ticket!==c.request||dir!==direction()||!result)return;
    if(dir==='pay'){
      if(result.record.kind!=='erp_business_order'||result.record.data.status!=='approved')throw Error('请选择已审批且仍执行的原订单。');c.order=result.record;
      if(!c.orders.some(x=>x.id===id)){c.orders.push(result.record);c.form.elements.order_id.innerHTML=options(catalog(c.orders),id);}
      $('#purchase-advance-source-note').textContent=result.record.data.code+' · '+result.record.data.references.supplier.name+' · 核准订单合计 '+ui().money(result.record.data.totals.total)+' 元 · 已登记及待办理 '+ui().money(result.purchase_cash_position.used_and_reserved)+' 元 · 当前可申请预付 '+ui().money(result.purchase_cash_position.available)+' 元。';
    }else{
      c.basis=result;c.order=result.order;
      const desiredBill=c.row?.data.bill_id||c.seed.bill?.id,billCode=c.row?.data.bill_code||c.seed.bill?.data.code;
      if(dir==='apply'&&desiredBill&&billCode&&!result.bills.some(x=>x.id===desiredBill)){
        const more=await api(ui().base+'/purchase-advances/'+encodeURIComponent(id)+'/basis?'+new URLSearchParams({q:billCode,limit:'100'}),undefined,{},c.valid);
        if(!valid()||c!==context||ticket!==c.request||!more)return;
        for(const bill of more.bills)if(!result.bills.some(x=>x.id===bill.id))result.bills.push(bill);
      }
      if(!c.advances.some(x=>x.id===id)){c.advances.push(result.record);c.form.elements.advance_id.innerHTML=options(catalog(c.advances),id);}
      $('#purchase-advance-source-note').textContent=result.record.data.code+' · 原订单 '+result.order.code+' · 账面未用 '+ui().money(result.position.unused)+' 元 · 扣除其他待办后可用 '+ui().money(result.available_position.unused)+' 元。'+(result.more_bills?'还有更多发票，可按编号查找。':'');
      if(c.form.elements.bank_account&&!c.row)c.form.elements.bank_account.value=result.record.data.bank_account;
      if(dir==='apply')c.form.elements.bill_id.innerHTML=options(result.bills.map(x=>({id:x.id,label:x.code+' · '+x.invoice_number+' · 本订单可核销 '+ui().money(x.available)+' 元'})),c.row?.data.bill_id||c.seed.bill?.id||'');
      if(dir==='refund'){$('#purchase-advance-refund-parts').innerHTML=(c.row?.data.applications||[]).map(refundPart).join('');updateRefund();}
    }
  }
  async function open(kind,row=null,seed={},outer=()=>true){const number=++epoch,profile=ui().profile();if(!profile)return;
    const [orders,advances,correction]=await Promise.all([api(ui().base+'/documents/order?status=approved&limit=100',undefined,{},outer),api(ui().base+'/documents/purchase_advance?status=posted&limit=100',undefined,{},outer),row?.data.correction_of?api(ui().base+'/record/'+encodeURIComponent(row.data.correction_of),undefined,{},outer):Promise.resolve(null)]);
    if(!outer()||number!==epoch||!orders||!advances)return;
    const c={number,kind,row,seed,profile,orders:orders.items,advances:advances.items.filter(x=>x.data.direction==='pay'),order:null,basis:null,correction:correction?.record||null};context=c;
    const d=row?.data||{},dir=kind==='purchase_advance_apply'?'apply':d.direction||seed.direction||'pay';
    let body=kind==='purchase_advance'?select('办理类型','direction',[{id:'pay',label:'采购预付款申请'},{id:'refund',label:'原采购预付款退回'}],dir):'';
    body+=select('原采购订单','order_id',catalog(c.orders),d.order_id||seed.order?.id||'',false)+select('原已登记采购预付款','advance_id',catalog(c.advances),d.advance_id||seed.advance?.id||'',false)+'<button type="button" data-purchase-advance="read">读取原单与当前余额</button><p id="purchase-advance-source-note"></p>';
    if(kind==='purchase_advance_apply')body+=select('本次核销的原发票','bill_id',[],d.bill_id||seed.bill?.id||'',false);
    body+=input(kind==='purchase_advance_apply'?'本次核销金额（元）':'本次预付或退回总额（元）','amount',d.total||'','number','min="0.01" step="0.01"')+input('记账日期','posting_date',d.posting_date||today(),'date');
    if(kind==='purchase_advance')body+=select('实际资金银行科目','bank_account',profile.accounts.filter(x=>x.data.purpose==='bank').map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),d.bank_account||profile.book[0].data.accounts.bank)+input('更正的原采购资金单编号（可选）','correction_code',c.correction?.data.code||'','text','maxlength="80"',false);
    body+='<div id="purchase-advance-refund-parts"></div><button id="purchase-advance-add-refund" type="button" data-purchase-advance="add">增加已核销款退回分配</button><p id="purchase-advance-refund-note"></p>'+input('按编号查找原单或发票','query','','text','maxlength="160"',false)+select('查找范围','query_kind',[{id:'order',label:'原订单'},{id:'advance',label:'原预付款'},{id:'bill',label:'本订单可核销发票'}],dir==='pay'?'order':dir==='apply'?'bill':'advance')+'<button type="button" data-purchase-advance="find">查找并加入可选记录</button><p id="purchase-advance-find-note"></p><label>办理原因<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><p>保存草稿后补充付款、抵扣或退款核对依据，再提交另一账号审批。预付款与退款由其他财务人员登记已发生的结果；核销不再产生银行付款。</p><button type="submit">保存本次草稿</button>';
    openDialog((row?'修改':'新建')+ui().labels[kind],'<form id="purchase-advance-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+body+'</div></form>','office-business');c.form=$('#purchase-advance-form');c.valid=ui().scope(true);showDirection();
    const sourceId=dir==='pay'?(d.order_id||seed.order?.id):(d.advance_id||seed.advance?.id);if(sourceId){
      const field=c.form.elements[dir==='pay'?'order_id':'advance_id'];if(![...field.options].some(x=>x.value===sourceId))field.insertAdjacentHTML('beforeend','<option value="'+esc(sourceId)+'" selected>读取指定原单</option>');
      await read();
    }
  }
  document.addEventListener('change',event=>{if(valid()&&event.target.closest('#purchase-advance-form')&&event.target.name==='direction')showDirection();});
  document.addEventListener('input',event=>{if(valid()&&event.target.closest('#purchase-advance-form'))updateRefund();});
  document.addEventListener('click',event=>{const b=event.target.closest('[data-purchase-advance]');if(!b||!valid()||!b.closest('#purchase-advance-form')||b.disabled)return;const c=context;
    (async()=>{const a=b.dataset.purchaseAdvance;
      if(a==='read')await read();
      else if(a==='add'){if(!c.basis||direction()!=='refund')throw Error('请先读取原预付款，再选择已核销款。');$('#purchase-advance-refund-parts').insertAdjacentHTML('beforeend',refundPart());}
      else if(a==='remove'){b.closest('[data-purchase-refund]').remove();updateRefund();}
      else if(a==='find'){
        const type=val(c.form,'query_kind'),q=val(c.form,'query').trim(),ticket=c.request;if(!q)throw Error('请填写原单或发票编号。');
        if(type==='bill'){
          if(!c.basis)throw Error('请先读取原预付款。');const result=await api(ui().base+'/purchase-advances/'+encodeURIComponent(c.basis.record.id)+'/basis?'+new URLSearchParams({q,limit:'100'}),undefined,{},c.valid);if(!valid()||c!==context||ticket!==c.request||!result)return;
          for(const x of result.bills){const i=c.basis.bills.findIndex(b=>b.id===x.id);if(i<0)c.basis.bills.push(x);else c.basis.bills[i]=x;}
          if(c.form.elements.bill_id){const el=c.form.elements.bill_id;el.innerHTML=options(c.basis.bills.map(x=>({id:x.id,label:x.code+' · '+x.invoice_number+' · 本订单可核销 '+ui().money(x.available)+' 元'})),el.value);}
          $('#purchase-advance-find-note').textContent='找到 '+result.bills.length+' 份本订单可核销发票。'+(result.more_bills?'还有更多，请缩小编号范围。':'');
        }else{
          const result=await api(ui().base+'/documents/'+(type==='order'?'order':'purchase_advance')+'?'+new URLSearchParams({q,status:type==='order'?'approved':'posted',limit:'100'}),undefined,{},c.valid);if(!valid()||c!==context||!result)return;
          const target=type==='order'?c.orders:c.advances;for(const x of result.items){if(type==='advance'&&x.data.direction!=='pay')continue;const i=target.findIndex(r=>r.id===x.id);if(i<0)target.push(x);else target[i]=x;}
          const el=c.form.elements[type==='order'?'order_id':'advance_id'];el.innerHTML=options(catalog(target),el.value);$('#purchase-advance-find-note').textContent='找到 '+result.items.length+' 项。'+(result.next?'还有更多，请用完整编号缩小范围。':'');
        }
      }
    })().catch(e=>notice(e.message,true));
  });
  document.addEventListener('submit',event=>{const f=event.target;if(f.id!=='purchase-advance-form'||!valid())return;event.preventDefault();if(f._saving)return;const c=context;f._saving=true;const buttons=[...f.querySelectorAll('button')];buttons.forEach(x=>x.disabled=true);
    (async()=>{const dir=direction();if(!c.order||dir==='pay'&&c.order.id!==val(f,'order_id')||dir!=='pay'&&c.basis?.record.id!==val(f,'advance_id'))throw Error('请先读取当前选择的来源并核对余额。');let fields;
      if(dir==='apply'){
        const bill=c.basis.bills.find(x=>x.id===val(f,'bill_id'));if(!bill)throw Error('请选择本订单可核销的发票。');
        fields={advance_id:c.basis.record.id,advance_version:c.basis.record.version,bill_id:bill.id,bill_version:bill.version,posting_date:val(f,'posting_date'),amount:val(f,'amount')};
      }else{
        let correction=null;const code=val(f,'correction_code').trim();if(code){if(c.correction?.data.code===code)correction=c.correction.id;else{const found=await api(ui().base+'/documents/purchase_advance?'+new URLSearchParams({q:code,status:'cancelled',limit:'100'}),undefined,{},c.valid);if(!valid()||c!==context||!found)return;const match=found.items.find(x=>x.data.code===code&&x.data.bank_reference);if(!match)throw Error('未找到已冲销且登记过真实资金的原采购资金单，请核对完整编号。');correction=match.id;}}
        fields={order_id:c.order.id,source_version:c.order.version,direction:dir,posting_date:val(f,'posting_date'),bank_account:val(f,'bank_account'),amount:val(f,'amount'),advance_id:dir==='refund'?c.basis.record.id:null,correction_of:correction,applications:dir==='refund'?[...f.querySelectorAll('[data-purchase-refund]')].map(el=>({id:el.dataset.purchaseRefund,application_id:val(el,'application_id'),amount:val(el,'amount')})):[]};
      }
      const path=c.row?'/record/'+c.kind+'/'+encodeURIComponent(c.row.id)+'/actions/edit':'/create/'+c.kind;
      const result=await api(ui().base+path,{key:f.dataset.key,version:c.row?.version||0,reason:val(f,'reason'),fields},{},c.valid);if(valid()&&c===context&&result)await ui().saved(result);
    })().catch(e=>notice(e.message,true)).finally(()=>{f._saving=false;buttons.forEach(x=>x.disabled=false);});
  });
  return {open};
})();
