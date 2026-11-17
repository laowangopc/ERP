'use strict';
const SubscriptionBillingUI=(()=>{
  let context=null,generation=0;
  const names={unlinked:'尚未关联账单',no_fee_recorded:'本期登记费用为零',unpaid:'账单待付款',partial:'已部分付款',paid_pending_close:'已付足，待财务结清核对',settled:'按当前资料已结清',needs_review:'账单或付款需要重新核对'};
  const path=id=>'/api/admin/renewals/'+encodeURIComponent(id)+'/billing';
  const button=(action,label,period='',extra='')=>'<button type="button" data-sub-bill="'+action+'" data-period="'+esc(period)+'" '+extra+'>'+esc(label)+'</button>';
  const amount=value=>value===null?'尚未核对':esc(value)+' 元';
  const totals=p=>summary([['本期约定费用',amount(p.fee)],['关联账单合计',amount(p.bill_total)],['已登记付款',amount(p.paid)],['已登记退款',amount(p.refunded)],['实际净付款',amount(p.net_paid)],['本期待付金额',amount(p.unpaid)],...(p.overpaid&&Number(p.overpaid)>0?[['超出约定付款',amount(p.overpaid)]]:[])]);
  function periodView(p,readOnly){
    return '<section class="note-block" data-billing-period="'+esc(p.number)+'"><h4>第 '+esc(p.number)+' 期 · '+esc(p.valid_from)+' 至 '+esc(p.valid_until)+'</h4><p class="status">'+esc(names[p.state]||'请核对原记录')+'</p>'+totals(p)+
      (p.problems.length?'<div role="alert"><ul>'+p.problems.map(v=>'<li>'+esc(v)+'</li>').join('')+'</ul></div>':'')+
      '<div>'+p.bills.map(b=>'<p>'+esc(b.code)+' · '+esc(b.title)+' · '+esc(b.amount)+' 元 '+button('bill','打开原账单',p.number,'data-bill-id="'+esc(b.id)+'"')+'</p>').join('')+'</div><div class="actions">'+
      (readOnly?'':p.binding?button('unlink','解除错误账单关联',p.number):Number(p.fee)>0?button('choose','选择本期账单',p.number):'')+'</div></section>';
  }
  async function attach(owner,readOnly=false,selectedNumber=null){
    const serial=++generation;context=null;
    if(owner.data.category!=='subscription')return;
    const place=document.createElement('section');place.className='section-gap';place.dataset.subscriptionBillingOwner=owner.id;
    place.innerHTML='<h3>账单与付款</h3><p>正在核对本期账单与实际付款…</p>';
    const anchor=document.querySelector('#dialog-body [data-subscription-changes]')||document.querySelector('#dialog-body .actions.section-gap');
    if(!anchor)return;anchor.after(place);
    try{
      const value=await api(path(owner.id));
      if(serial!==generation||!place.isConnected)return;
      if(value.owner_id!==owner.id||value.owner_version!==owner.version)throw new Error('订阅已更新，请重新打开后核对账单；这里不会使用旧页面金额。');
      const shown=value.periods.find(p=>p.number===(selectedNumber||owner.data.period_no));
      if(!shown)throw new Error('本期账单暂不能核对，请重新打开订阅。');
      context={owner:structuredClone(owner),value,place,readOnly};
      place.innerHTML='<h3>账单与付款</h3><p class="small muted">约定费用不等于已经付款。先对照原件确认账单所属周期，再读取财务台账的实际付款与退款；这里不会转账或扣费。</p>'+periodView(shown,readOnly)+
        (selectedNumber?'':'<details class="section-gap"><summary>查看其他周期账单</summary>'+value.periods.filter(p=>p.number!==shown.number).map(p=>periodView(p,readOnly)).join('')+'</details>')+
        '<details class="section-gap"><summary>查看账单关联历史（'+value.history.length+'）</summary>'+(value.history.map(e=>'<p>'+esc(e.action==='linked'?'已确认账单所属周期':'已解除关联，财务原单保留')+' · 第 '+esc(e.period_no||e.binding.period_no)+' 期 · '+esc(e.actor)+' · '+esc(e.note)+'</p>').join('')||'<p>还没有账单关联历史。</p>')+'</details><div class="actions section-gap">'+button('export','下载账单、付款与直接凭据')+'</div>';
    }catch(error){if(serial===generation&&place.isConnected)place.innerHTML='<h3>账单与付款</h3><p role="alert">'+esc(error.message)+'</p>';}
  }
  async function choose(period){
    const captured=context;if(!captured||!captured.place.isConnected)return;
    const options=await api(path(captured.owner.id)+'/options');
    if(context!==captured||!captured.place.isConnected)return;
    openDialog('核对第 '+period.number+' 期账单','<form id="subscription-billing-form"><p>对照服务商账单原件，确认账单属于 '+esc(period.valid_from)+' 至 '+esc(period.valid_until)+' 这一期。只选择同主体、已确认的应付账单；不要重复建立付款。</p><p>本期约定费用：'+esc(period.fee)+' 元</p><fieldset><legend>选择本期完整账单</legend>'+options.items.map(b=>'<label class="check"><input name="obligation_ids" type="checkbox" value="'+esc(b.id)+'" '+(b.claimed?'disabled':'')+'><span>'+esc(b.code)+' · '+esc(b.title)+' · '+esc(b.amount)+' 元'+(b.claimed?'（已关联其他周期）':'')+'</span></label>').join('')+'</fieldset>'+(options.items.length?'':'<p>没有可选账单。请先在财务“应收应付”中登记、上传原件并确认账单，再返回订阅核对。</p>')+'<p class="small muted">'+esc(options.notice)+'</p><div class="actions"><button class="primary" id="billing-preview">核对所选账单与金额</button>'+button('return','返回订阅','','data-owner-id="'+esc(captured.owner.id)+'"')+'</div><div data-billing-preview></div></form>');
    document.getElementById('subscription-billing-form')._billingOwner={id:captured.owner.id,version:captured.owner.version,period_no:period.number};
  }
  function requireOwner(form){
    const owner=form._billingOwner;
    if(!owner||!context||context.owner.id!==owner.id||context.owner.version!==owner.version)throw new Error('表单对应的订阅已改变，请返回原订阅核对；填写内容已保留。');
    return owner;
  }
  async function saveLink(form){
    if(!form.reportValidity())return;
    const owner=requireOwner(form),preview=form._billingPreview;
    if(!preview)throw new Error('请先重新核对所选账单与金额。');
    const data=new FormData(form),ids=data.getAll('obligation_ids');
    if(JSON.stringify(ids)!==JSON.stringify(preview.ids))throw new Error('账单选择已改变，请重新核对金额。');
    form._billingKey||=crypto.randomUUID();
    await api(path(owner.id)+'/link',{key:form._billingKey,version:owner.version,period_no:owner.period_no,obligation_ids:ids,
      source_fingerprint:preview.value.source_fingerprint,note:data.get('note'),confirmed:data.get('confirmed')==='on'});
    if(!form.isConnected){notice('账单关联已保存，请重新打开原订阅查看当前结果。');return;}
    await refresh();await RenewalUI.open(owner.id,null);notice('账单已关联；付款金额按财务台账的当前实际结果显示。');
  }
  function unlink(period){
    const captured=context;if(!captured||!period.binding)return;
    openDialog('解除第 '+period.number+' 期账单关联','<form id="subscription-billing-unlink"><p>只解除订阅与账单的对应关系，财务账单、实际付款、退款和历史均保留。不会撤销转账。</p><label>解除原因<textarea name="note" required minlength="2" maxlength="1000"></textarea></label>'+confirmCheck+'<div class="actions"><button class="primary">确认解除账单关联</button>'+button('return','返回订阅','','data-owner-id="'+esc(captured.owner.id)+'"')+'</div></form>');
    document.getElementById('subscription-billing-unlink')._billingOwner={id:captured.owner.id,version:captured.owner.version,period_no:period.number,binding_id:period.binding.id};
  }
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['subscription-billing-form','subscription-billing-unlink'].includes(form.id))return;
    event.preventDefault();const submit=event.submitter;if(submit)submit.disabled=true;
    try{
      const owner=requireOwner(form),data=new FormData(form);
      if(form.id==='subscription-billing-form'){
        const ids=data.getAll('obligation_ids');if(!ids.length)throw new Error('请至少选择一张已核对原件的本期账单。');
        const value=await api(path(owner.id)+'/preview',{period_no:owner.period_no,obligation_ids:ids});
        if(!form.isConnected)return;requireOwner(form);form._billingPreview={ids,value};
        form.querySelector('[data-billing-preview]').innerHTML='<section class="note-block section-gap"><h3>所选账单核对结果</h3>'+summary([['账单合计',amount(value.bill_total)],['实际净付款',amount(value.net_paid)],['本期待付金额',amount(value.unpaid)]])+
          (value.problems.length?'<div role="alert"><ul>'+value.problems.map(v=>'<li>'+esc(v)+'</li>').join('')+'</ul></div>':'<label>周期归属核对说明<textarea name="note" required minlength="2" maxlength="1000"></textarea></label><label class="check"><input name="confirmed" type="checkbox" required><span>我已对照账单原件，确认所选账单属于这一订阅周期；关联不代表已付款。</span></label>'+button('link','确认关联本期账单'))+'</section>';
      }else{
        form._billingKey||=crypto.randomUUID();
        await api(path(owner.id)+'/unlink',{key:form._billingKey,version:owner.version,period_no:owner.period_no,binding_id:owner.binding_id,note:data.get('note'),confirmed:data.get('confirmed')==='on'});
        if(!form.isConnected){notice('账单关联已解除，请重新打开原订阅查看。');return;}
        await refresh();await RenewalUI.open(owner.id,null);notice('账单关联已解除，实际付款与财务原单保留。');
      }
    }catch(error){notice(error.message,true);}finally{if(submit?.isConnected)submit.disabled=false;}
  });
  document.addEventListener('change',event=>{
    const form=event.target.closest('#subscription-billing-form');if(!form||event.target.name!=='obligation_ids')return;
    form._billingPreview=null;form._billingKey=null;form.querySelector('[data-billing-preview]').innerHTML='<p>账单选择已改变，请重新核对金额。</p>';
  });
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-sub-bill]');if(!target)return;target.disabled=true;
    try{
      const action=target.dataset.subBill;
      if(action==='return'){ObligationUI.clearSubscriptionReturn();await RenewalUI.open(target.dataset.ownerId,null);return;}
      if(action==='link'){await saveLink(target.closest('form'));return;}
      if(!context)throw new Error('请重新打开原订阅后核对账单。');
      const captured=context,period=captured.value.periods.find(p=>p.number===Number(target.dataset.period));
      if(action==='choose')await choose(period);
      if(action==='unlink')unlink(period);
      if(action==='bill')await ObligationUI.openFromSubscription(target.dataset.billId,captured.owner.id);
      if(action==='export'){
        const value=await api(path(captured.owner.id)+'/export');
        const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json;charset=utf-8'}));
        const anchor=document.createElement('a');anchor.href=url;anchor.download='subscription-billing-'+captured.owner.id+'.json';anchor.click();URL.revokeObjectURL(url);
        notice('账单、付款与直接凭据已下载，请交给有权查看的人。');
      }
    }catch(error){notice(error.message,true);}finally{if(target.isConnected)target.disabled=false;}
  });
  return {attach};
})();
