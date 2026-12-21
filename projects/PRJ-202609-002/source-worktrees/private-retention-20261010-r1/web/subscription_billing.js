'use strict';
const SubscriptionBillingUI=(()=>{
  let context=null,generation=0;
  const names={unlinked:'尚未关联账单',no_fee_recorded:'本期登记费用为零',unpaid:'账单待付款',partial:'已部分付款',paid_pending_close:'已付足，待财务结清核对',settled:'按当前资料已结清',needs_review:'账单或付款需要重新核对'};
  const path=id=>'/api/admin/renewals/'+encodeURIComponent(id)+'/billing';
  const text=value=>String(value??'');
  const amount=value=>value===null?'尚未核对':text(value)+' 元';
  const totals=p=>[['本期约定费用',amount(p.fee)],['关联账单合计',amount(p.bill_total)],['已登记付款',amount(p.paid)],['已登记退款',amount(p.refunded)],['实际净付款',amount(p.net_paid)],['本期待付金额',amount(p.unpaid)],...(p.overpaid&&Number(p.overpaid)>0?[['超出约定付款',amount(p.overpaid)]]:[])];
  // React pages (frontend/src/pages/SubscriptionBilling.tsx) lay the data out. The card itself is part
  // of the renewal record page, so attach() returns its data; forms keep their owner by form id.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['subscription-billing-preview','subscription-billing-form','subscription-billing-unlink'],contexts={};
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
  function periodView(p,readOnly){
    return {number:text(p.number),title:`第 ${text(p.number)} 期 · ${text(p.valid_from)} 至 ${text(p.valid_until)}`,status:names[p.state]||'请核对原记录',rows:totals(p),problems:p.problems.map(text),
      bills:p.bills.map(b=>({id:b.id,text:`${text(b.code)} · ${text(b.title)} · ${text(b.amount)} 元`})),
      action:readOnly?null:p.binding?{action:'unlink',label:'解除错误账单关联'}:Number(p.fee)>0?{action:'choose',label:'选择本期账单'}:null};
  }
  // The renewal record must already be on screen; its page element marks which dialog this card is for.
  async function attach(owner,readOnly=false,selectedNumber=null){
    const serial=++generation;context=null;
    if(owner.data.category!=='subscription')return null;
    const place=$('#dialog-body')?.firstElementChild;if(!place)return null;
    try{
      const value=await api(path(owner.id));
      if(serial!==generation||!place.isConnected)return null;
      if(value.owner_id!==owner.id||value.owner_version!==owner.version)throw new Error('订阅已更新，请重新打开后核对账单；这里不会使用旧页面金额。');
      const shown=value.periods.find(p=>p.number===(selectedNumber||owner.data.period_no));
      if(!shown)throw new Error('本期账单暂不能核对，请重新打开订阅。');
      const card={shown:periodView(shown,readOnly),others:selectedNumber?null:value.periods.filter(p=>p.number!==shown.number).map(p=>periodView(p,readOnly)),
        history:value.history.map(e=>`${e.action==='linked'?'已确认账单所属周期':'已解除关联，财务原单保留'} · 第 ${text(e.period_no||e.binding.period_no)} 期 · ${text(e.actor)} · ${text(e.note)}`)};
      context={owner:structuredClone(owner),value,place,readOnly};
      return card;
    }catch(error){return serial===generation&&place.isConnected?{error:error.message}:null;}
  }
  async function choose(period){
    const captured=context;if(!captured||!captured.place.isConnected)return;
    const options=await api(path(captured.owner.id)+'/options');
    if(context!==captured||!captured.place.isConnected)return;
    contexts['subscription-billing-form']={id:captured.owner.id,version:captured.owner.version,period_no:period.number};
    show('核对第 '+period.number+' 期账单','subscription-billing-form',{owner:captured.owner.id,
      lead:`对照服务商账单原件，确认账单属于 ${text(period.valid_from)} 至 ${text(period.valid_until)} 这一期。只选择同主体、已确认的应付账单；不要重复建立付款。`,
      fee:`本期约定费用：${text(period.fee)} 元`,notice:text(options.notice),
      items:options.items.map(b=>({id:b.id,claimed:!!b.claimed,label:`${text(b.code)} · ${text(b.title)} · ${text(b.amount)} 元${b.claimed?'（已关联其他周期）':''}`}))});
  }
  const preview=(form,props)=>mount('subscription-billing-preview',form.querySelector('[data-billing-preview]'),props);
  function requireOwner(form){
    const owner=form._billingOwner||=contexts[form.id];
    if(!owner||!context||context.owner.id!==owner.id||context.owner.version!==owner.version)throw new Error('表单对应的订阅已改变，请返回原订阅核对；填写内容已保留。');
    return owner;
  }
  async function saveLink(form){
    if(!form.reportValidity())return;
    const owner=requireOwner(form),checked=form._billingPreview;
    if(!checked)throw new Error('请先重新核对所选账单与金额。');
    const data=new FormData(form),ids=data.getAll('obligation_ids');
    if(JSON.stringify(ids)!==JSON.stringify(checked.ids))throw new Error('账单选择已改变，请重新核对金额。');
    form._billingKey||=crypto.randomUUID();
    await api(path(owner.id)+'/link',{key:form._billingKey,version:owner.version,period_no:owner.period_no,obligation_ids:ids,
      source_fingerprint:checked.value.source_fingerprint,note:data.get('note'),confirmed:data.get('confirmed')==='on'});
    if(!form.isConnected){notice('账单关联已保存，请重新打开原订阅查看当前结果。');return;}
    await refresh();await RenewalUI.open(owner.id,null);notice('账单已关联；付款金额按财务台账的当前实际结果显示。');
  }
  function unlink(period){
    const captured=context;if(!captured||!period.binding)return;
    contexts['subscription-billing-unlink']={id:captured.owner.id,version:captured.owner.version,period_no:period.number,binding_id:period.binding.id};
    show('解除第 '+period.number+' 期账单关联','subscription-billing-unlink',{owner:captured.owner.id});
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
        preview(form,{rows:[['账单合计',amount(value.bill_total)],['实际净付款',amount(value.net_paid)],['本期待付金额',amount(value.unpaid)]],problems:value.problems.map(text)});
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
    form._billingPreview=null;form._billingKey=null;preview(form,{rows:null,problems:[]});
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
