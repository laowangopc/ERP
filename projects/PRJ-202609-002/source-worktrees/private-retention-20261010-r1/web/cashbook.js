'use strict';
const CashUI=(()=>{
  const base='/api/finance-operations',s={row:null,originals:[],allocations:[],check:null,purchase:null,purchaseOriginals:[],entries:[]};
  const directions={payment:'付款',receipt:'收款',refund_in:'收到退款',refund_out:'退还收款'},states={draft:'待核对',confirmed:'已确认',void:'更正作废'};
  labels.cashbook='收付款记录';
  const day=()=>new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const button=(text,action,id='')=>`<button type="button" data-cash="${action}" data-id="${esc(id)}">${esc(text)}</button>`;
  const field=(label,name,value='',type='text',attrs='')=>`<label>${esc(label)}<input aria-label="${esc(label)}" name="${name}" value="${esc(value)}" type="${type}" ${attrs}></label>`;
  const area=(label,name,attrs='')=>`<label>${esc(label)}<textarea aria-label="${esc(label)}" name="${name}" ${attrs}></textarea></label>`;
  const evidence=items=>`<fieldset class="emp-evidence"><legend>选择本次依据原件</legend>${items.filter(o=>!o.error).map(o=>`<label class="check"><input type="checkbox" name="evidence_ids" value="${esc(o.id)}">${esc(o.filename)}</label>`).join('')}</fieldset>`;
  const common=items=>field('实际办理日期','occurred_on',day(),'date','required')+area('办理说明','note','required minlength="2" maxlength="1000"')+evidence(items)+confirmCheck;
  async function render(){
    heading('收付款记录','登记已在线下发生的资金事实、上传凭据并核对，不会自动转账。',button('返回财务票据','finance')+'<button type="button" data-bank="list">银行流水导入与核对</button><button type="button" data-finance-account="list">财务账户</button><button type="button" data-obli="list">应收应付与到期跟进</button>'+button('登记收付款','new')+button('导出收付款记录','export'));
    $('#content').innerHTML='<section class="panel">正在读取收付款记录…</section>';
    try{
      const entries=await api(base+'/entries');if(state.page!=='cashbook')return;s.entries=entries;
      $('#content').innerHTML=`<section class="panel"><div class="panel-heading"><h2>收付款凭据台账</h2><span>${entries.length} 条</span></div><p class="note-block">更正作废只纠正登记错误，不代表银行撤销或退款。真实退款应另建退款记录并关联原收付款。</p>${entries.map(row=>`<article class="record"><div class="record-main"><p class="record-title">${esc(row.data.facts.party)} · ${directions[row.data.facts.direction]} ${esc(row.data.facts.amount)} 元</p><p>${states[row.data.status]} · ${esc(row.data.facts.occurred_on)} · ${esc(row.data.facts.reference)}</p></div>${button('核对收付款','open',row.id)}</article>`).join('')||'<p>尚未登记流水。先登记实际收付款，再上传银行回单等依据。</p>'}</section>`;
    }catch(error){notice(error.message,true);}
  }
  async function open(id){
    const result=await api(base+'/entries/'+id);s.row=result.entry;s.originals=result.originals;s.allocations=result.allocations;
    const d=s.row.data,f={...d.facts,account:FinanceAccountsUI.caption(d.facts,d.account_snapshot)};
    openDialog(directions[f.direction]+' · '+f.reference,`<section class="wf-case-intro"><p class="eyebrow">${states[d.status]} · ${esc(f.occurred_on)}</p><h3>${esc(f.party)} · ${esc(f.amount)} 元</h3><p>${esc(f.purpose)}</p></section>${summary([['账户别名',f.account],['流水编号',f.reference],['币种','人民币']])}<div class="actions">${button('上传收付款凭据','upload')}${d.status==='draft'?button('确认资金事实','confirm'):''}${d.status==='confirmed'&&['payment','refund_in'].includes(f.direction)?button('分配到采购','allocate'):''}${d.status!=='void'?button('更正作废登记','void'):''}${f.parent_id?button('查看原收付款','open',f.parent_id):''}</div><section class="section-gap"><h3>采购分配及历史</h3>${s.allocations.map(a=>`<article class="wf-material"><p>分配 ${esc(a.data.amount)} 元 · ${a.data.status==='active'?'有效':'已解除，历史保留'}</p><p>${esc(a.data.note)}</p>${a.data.party_exception?`<p>对方关系依据：${esc(a.data.party_exception)}</p>`:''}<div class="actions">${button('查看采购财务核对','purchase',a.data.purchase_id)}${a.data.status==='active'?button('解除这笔分配','release',a.id):''}</div></article>`).join('')||'<p>尚未分配到采购。</p>'}</section><section class="section-gap"><h3>原始凭据</h3>${s.originals.map(o=>o.error?`<p class="danger">${esc(o.error)}</p>`:`<p><a href="${base}/entries/${id}/originals/${encodeURIComponent(o.id)}">${esc(o.filename)}</a> · ${esc(o.reason)}</p>`).join('')||'<p>请先上传银行回单或其他收付款依据，再确认。</p>'}</section><details class="section-gap"><summary>查看办理历史</summary>${d.history.map(h=>`<p>${esc(h.occurred_on)} · ${esc(h.actor)} · ${esc(({confirm:'确认资金事实',void:'更正作废',allocate:'分配到采购',release:'解除分配',correct:'更正重新登记'})[h.action])}：${esc(h.note)}</p>`).join('')}</details>`);
    correctionHistory();
  }
  function correctionHistory(){
    if(s.row.data.status==='void')$('#dialog-body .actions').insertAdjacentHTML('beforeend',button('更正后重新登记','correct'));
    const history=s.row.data.corrections||[];
    if(history.length)$('#dialog-body').insertAdjacentHTML('beforeend',`<details class="section-gap"><summary>查看更正前后事实（${history.length} 次）</summary>${history.map(h=>`<article class="wf-material"><p>${esc(h.correction.occurred_on)} · ${esc(h.correction.actor)} · ${esc(h.correction.note)}</p>${summary([['更正前',h.facts.reference+' · '+h.facts.party+' · '+h.facts.amount+' 元'],['更正后',h.replacement.reference+' · '+h.replacement.party+' · '+h.replacement.amount+' 元']])}</article>`).join('')}</details>`);
  }
  async function purchase(id){
    const [check,detail]=await Promise.all([api(base+'/purchases/'+id),api('/api/admin/purchases/'+id)]);s.check=check;s.purchase=detail.purchase;s.purchaseOriginals=detail.originals;
    const p=s.purchase.data.procurement;
    openDialog(s.purchase.data.title+' · 财务核对',`<section class="wf-case-intro"><p class="eyebrow">${check.settled_current?'财务核对已确认':p.financial_status==='settled'?'此前结果需重新核对':'财务待核对'}</p><h3>净验收 ${esc(check.expected)} 元 / 净付款 ${esc(check.net_paid)} 元</h3><p>差额 ${esc(check.difference)} 元。核对的是登记事实，不是银行实时余额或会计记账结果。</p></section>${summary([['已分配付款',check.paid+' 元'],['已分配退款',check.refunded+' 元'],['发票分配',check.invoice_amount+' 元'],['合同分配',check.contract_amount+' 元']])}${check.problems.length?`<div class="note-block"><h3>还需处理</h3><ul>${check.problems.map(v=>`<li>${esc(v)}</li>`).join('')}</ul></div>`:''}${check.needs_invoice_exception?(check.settled_current?`<p class="note-block">本次已按本人核准的发票例外确认：${esc(check.last_reconciliation.invoice_exception)}。此记录不代表税务处理结论。</p>`:'<p class="note-block">发票金额未匹配净验收额；请补齐关联，或记录本人核准的例外及依据。例外不代表税务处理结论。</p>'):''}${check.needs_contract_exception?(check.settled_current?`<p class="note-block">本次已按本人核准的合同例外确认：${esc(check.last_reconciliation.contract_exception)}。</p>`:'<p class="note-block">合同金额尚未覆盖净验收额；请补关联，或记录无需合同的核准依据。</p>'):''}<div class="actions">${button('前往收付款台账','list')}${button('查看采购办理','procurement',id)}${['received','archived'].includes(s.purchase.data.status)?button('重新办理验收与退货','reopen-delivery'):''}${p.financial_status==='settled'?button('重开财务核对','reopen'):s.purchase.data.status==='received'?button('确认本次财务核对','reconcile'):''}</div><section class="section-gap"><h3>关联收付款</h3>${check.allocations.map(a=>`<article class="wf-material"><p>${directions[a.direction]} · ${esc(a.reference)} · ${esc(a.amount)} 元</p>${a.problem?`<p class="danger">${esc(a.problem)}</p>`:''}${button('核对收付款','open',a.entry_id)}</article>`).join('')||'<p>尚未分配收付款。</p>'}</section>${check.last_reconciliation?`<details class="section-gap"><summary>查看此前核对依据</summary><p>${esc(check.last_reconciliation.note)}</p><p>发票例外：${esc(check.last_reconciliation.invoice_exception||'无')}</p><p>合同例外：${esc(check.last_reconciliation.contract_exception||'无')}</p></details>`:''}`);
  }
  async function form(action,id=''){
    if(action==='new'){
      const accountScope=FinanceAccountsUI.scope();s.entries=await api(base+'/entries');
      if(!FinanceAccountsUI.current(accountScope))return;
      const accountPicker=await FinanceAccountsUI.picker(accountScope);if(accountPicker===null)return;
      openDialog('登记收付款',`<form id="cash-new"><p class="note-block">填写实际发生的金额和流水编号。选择已登记的账户，或沿用旧记录的账户别名；不要填写密码。</p>${accountPicker}<label>资金方向<select aria-label="资金方向" name="direction" id="cash-direction">${Object.entries(directions).map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}</select></label><label id="cash-parent-label" hidden>原收付款<select aria-label="原收付款" name="parent_id" id="cash-parent" disabled></select></label><div class="field-grid">${field('流水编号','reference','','text','required minlength="2" maxlength="120"')}${field('收付款对方','party','','text','required minlength="2" maxlength="160"')}${field('实际发生日期','occurred_on',day(),'date','required')}${field('实际金额（元）','amount','','number','required min="0.01" step="0.01"')}</div>${area('业务用途','purpose','required minlength="2" maxlength="500"')}${testCheck}<button class="primary">保存待核对记录</button></form>`);return;
    }
    if(action==='correct'){
      const accountScope=FinanceAccountsUI.scope(),f=s.row.data.facts,entries=await api(base+'/entries');
      if(!FinanceAccountsUI.current(accountScope))return;
      const accountPicker=await FinanceAccountsUI.picker(accountScope,s.row.data.account_snapshot||{alias:f.account});if(accountPicker===null)return;
      const parents=entries.filter(r=>r.id!==s.row.id&&r.data.status==='confirmed'&&['payment','receipt'].includes(r.data.facts.direction));
      openDialog('更正后重新登记',`<form id="cash-correct"><p class="note-block">旧事实、原件和更正理由都会保留。更正后返回待核对，须重新确认和分配，不会改变实际银行流水。</p>${accountPicker}<label>资金方向<select name="direction" aria-label="资金方向">${Object.entries(directions).map(([k,v])=>`<option value="${k}"${f.direction===k?' selected':''}>${v}</option>`).join('')}</select></label><label>退款对应的原收付款<select name="parent_id" aria-label="退款对应的原收付款"><option value="">非退款不选择</option>${parents.map(r=>`<option value="${r.id}"${f.parent_id===r.id?' selected':''}>${esc(r.data.facts.reference)} · ${esc(r.data.facts.amount)} 元</option>`).join('')}</select></label><div class="field-grid">${field('流水编号','reference',f.reference,'text','required minlength="2" maxlength="120"')}${field('收付款对方','party',f.party,'text','required minlength="2" maxlength="160"')}${field('实际发生日期','fact_occurred_on',f.occurred_on,'date','required')}${field('实际金额（元）','amount',f.amount,'number','required min="0.01" step="0.01"')}</div><label>业务用途<textarea name="purpose" aria-label="业务用途" required minlength="2" maxlength="500">${esc(f.purpose)}</textarea></label>${common(s.originals)}<button class="primary">保存更正并重新核对</button></form>`);return;
    }
    if(action==='upload'){
      openDialog('上传收付款凭据',`<form id="cash-upload"><label>收付款原件<input aria-label="收付款原件" type="file" name="original" accept=".txt,.docx,.pdf,.png,.jpg,.jpeg" required></label>${area('凭据说明','reason','required minlength="2" maxlength="1000"')}<button class="primary">保存收付款凭据</button></form>`);return;
    }
    const isPurchase=['reconcile','reopen','reopen-delivery'].includes(action),items=isPurchase?s.purchaseOriginals:s.originals;
    if(!items.some(o=>!o.error)){notice('请先上传并核对本记录的依据原件。',true);return;}
    let extra='';
    if(action==='allocate'){
      await refresh();const eligible=state.records.admin.filter(r=>r.kind==='purchase'&&r.data.procurement&&['ordered','receiving','received'].includes(r.data.status)&&r.data.procurement.financial_status!=='settled');
      if(!eligible.length){notice('没有可分配的采购，请先完成下单或重开财务核对。',true);return;}
      extra=`<label>目标采购<select aria-label="目标采购" name="purchase_id">${eligible.map(p=>`<option value="${p.id}">${esc(p.data.code)} · ${esc(p.data.title)}</option>`).join('')}</select></label>${field('本次分配金额（元）','amount',s.row.data.facts.amount,'number','required min="0.01" step="0.01"')}${area('对方不一致时的关系依据','party_exception','maxlength="1000"')}`;
    }
    if(action==='release')extra=`<input name="allocation_id" type="hidden" value="${esc(id)}"><p>解除只释放分配，不改变实际资金事实。已核对的采购需先重开财务核对。</p>`;
    if(action==='void')extra='<p class="note-block">仅在登记错误时使用。历史和流水编号保留，不能重复建相同流水。此操作不会撤销银行交易；真实退款应另建退款记录。</p>';
    if(action==='confirm')extra='<p>确认已核对实际收付款及凭据，随后可分配到采购。</p>';
    if(action==='reconcile')extra=area('发票差额或无票例外依据','invoice_exception',(s.check.needs_invoice_exception?'required minlength="2" ':'')+'maxlength="1000"')+area('无需合同或合同不足的例外依据','contract_exception',(s.check.needs_contract_exception?'required minlength="2" ':'')+'maxlength="1000"')+'<p>确认会同时保存财务核对记录和采购核对状态；不会完成税务申报或记账。</p>';
    if(action==='reopen')extra='<p class="note-block">重开保留此前核对与归档历史，采购返回财务待核对。之后可解除错误分配并补充凭据。</p>';
    if(action==='reopen-delivery')extra='<p class="note-block">重新办理后，之前的验收结束、财务结清和归档结果只作为历史保留。登记退货或更正后，须重新结束验收并核对财务；不会撤销银行交易。</p>'+field('本人核准的重开依据','approval_reference','','text','required minlength="2" maxlength="300"');
    const names={'reopen-delivery':'重新办理验收与退货',confirm:'确认资金事实',void:'更正作废登记',allocate:'分配到采购',release:'解除这笔分配',reconcile:'确认本次财务核对',reopen:'重开财务核对'};
    openDialog(names[action],`<form id="cash-action" data-action="${action}">${extra}${common(items)}<button class="primary">${action==='reopen-delivery'?'确认重新办理验收':'核对并保存资金办理'}</button></form>`);
  }
  document.addEventListener('change',event=>{
    if(event.target.id!=='cash-direction')return;const direction=event.target.value,refund=direction.startsWith('refund_'),select=$('#cash-parent');$('#cash-parent-label').hidden=!refund;select.disabled=!refund;select.required=refund;
    select.innerHTML='<option value="">请选择原收付款</option>'+s.entries.filter(r=>r.data.status==='confirmed'&&r.data.facts.direction===(direction==='refund_in'?'payment':'receipt')).map(r=>`<option value="${r.id}">${esc(r.data.facts.reference)} · ${esc(r.data.facts.party)} · ${esc(r.data.facts.amount)} 元</option>`).join('');
  });
  document.addEventListener('click',async event=>{
    const b=event.target.closest('[data-cash]');if(!b)return;b.disabled=true;
    try{
      const action=b.dataset.cash;
      if(action==='list'||action==='finance'){if($('#detail').open)$('#detail').close();state.page=action==='list'?'cashbook':'finance';await refresh();}
      else if(action==='open')await open(b.dataset.id);
      else if(action==='purchase')await purchase(b.dataset.id);
      else if(action==='procurement'){state.page='admin';await refresh();await PurchaseUI.open(b.dataset.id);}
      else if(action==='export'){const data=await api(base+'/export'),url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='finance-cashbook-'+day()+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);}
      else await form(action,b.dataset.id);
    }catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    if(!event.target.id.startsWith('cash-'))return;event.preventDefault();const formEl=event.target,fd=new FormData(formEl),button=event.submitter;button.disabled=true;formEl._key ||= crypto.randomUUID();
    try{
      if(formEl.id==='cash-new'){
        const body=Object.fromEntries(fd);delete body.synthetic;delete body.account_choice;
        Object.assign(body,FinanceAccountsUI.values(formEl));if(!body.parent_id)delete body.parent_id;
        const row=await api(base+'/entries',{...body,key:formEl._key,synthetic:!realData});await open(row.id);
      }else if(formEl.id==='cash-correct'){
        const facts=Object.fromEntries(['direction','account','reference','party','amount','purpose'].map(k=>[k,fd.get(k)]));
        Object.assign(facts,FinanceAccountsUI.values(formEl));
        Object.assign(facts,{occurred_on:fd.get('fact_occurred_on'),currency:'CNY',parent_id:fd.get('parent_id')||null});
        await api(base+'/entries/'+s.row.id+'/correct',{key:formEl._key,version:s.row.version,facts,note:fd.get('note'),occurred_on:fd.get('occurred_on'),evidence_ids:fd.getAll('evidence_ids'),confirmed:fd.has('confirmed')});await open(s.row.id);
      }else if(formEl.id==='cash-upload'){
        const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的凭据文件。');
        const response=await fetch(base+'/entries/'+s.row.id+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':formEl._key,'X-Record-Version':String(s.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason'))},body:file});
        const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'凭据未保存，请核对文件后重试。');await open(s.row.id);
      }else{
        const action=formEl.dataset.action,isPurchase=['reconcile','reopen','reopen-delivery'].includes(action),row=isPurchase?s.purchase:s.row;
        const body={key:formEl._key,version:row.version,note:fd.get('note'),occurred_on:fd.get('occurred_on'),evidence_ids:fd.getAll('evidence_ids'),confirmed:fd.has('confirmed')};
        if(!body.evidence_ids.length)throw new Error('请至少选择一件办理依据。');
        if(action==='allocate'){const p=state.records.admin.find(r=>r.id===fd.get('purchase_id'));Object.assign(body,{purchase_id:p.id,purchase_version:p.version,amount:fd.get('amount'),party_exception:fd.get('party_exception')});}
        if(action==='release')body.allocation_id=fd.get('allocation_id');
        if(action==='reopen-delivery')body.approval_reference=fd.get('approval_reference');
        if(action==='reconcile')Object.assign(body,{check_fingerprint:s.check.fingerprint,invoice_exception:fd.get('invoice_exception'),contract_exception:fd.get('contract_exception')});
        await api(base+(isPurchase?'/purchases/':'/entries/')+row.id+'/'+action,body);
        if(action==='reopen-delivery'){state.page='admin';await refresh();await PurchaseUI.open(row.id);}
        else if(isPurchase){await refresh();await purchase(row.id);}else await open(row.id);
      }
      notice(formEl.dataset.action==='reopen-delivery'?'已重新打开验收，请登记实际退货或更正。':'资金办理记录已保存。');
      if(state.page==='cashbook')await render();
    }catch(error){notice(error.message,true);}finally{if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('input',event=>{const f=event.target.closest('form[id^="cash-"]');if(f)delete f._key;});
  async function resumeDelivery(id){await purchase(id);await form('reopen-delivery');}
  return {render,open,purchase,resumeDelivery};
})();
