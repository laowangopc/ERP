'use strict';
const CashUI=(()=>{
  const base='/api/finance-operations',s={row:null,originals:[],allocations:[],check:null,purchase:null,purchaseOriginals:[],entries:[]};
  const directions={payment:'付款',receipt:'收款',refund_in:'收到退款',refund_out:'退还收款'},states={draft:'待核对',confirmed:'已确认',void:'更正作废'};
  labels.cashbook='收付款记录';
  const day=()=>new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const text=value=>String(value??'');
  const button=(label,action,id='')=>({label,action,id:text(id)});
  const headingButton=(label,action)=>`<button type="button" data-cash="${action}" data-id="">${label}</button>`;
  const field=(label,name,value='',type='text',attrs={})=>({label,name,value:text(value),type,...attrs});
  const area=(label,name,attrs={})=>({label,name,...attrs});
  const usable=items=>items.filter(o=>!o.error).map(o=>({id:o.id,filename:text(o.filename)}));
  // React pages (frontend/src/pages/Cashbook.tsx) lay the data out; this module keeps every read, text,
  // decision and write. Dialog pages are dropped when the dialog closes.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['cash-detail','cash-purchase','cash-new','cash-correct','cash-upload','cash-action'];
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
  async function render(){
    heading('收付款记录','登记已在线下发生的资金事实、上传凭据并核对，不会自动转账。',headingButton('返回财务票据','finance')+'<button type="button" data-bank="list">银行流水导入与核对</button><button type="button" data-finance-account="list">财务账户</button><button type="button" data-obli="list">应收应付与到期跟进</button>'+headingButton('登记收付款','new')+headingButton('导出收付款记录','export'));
    $('#content').innerHTML='<section class="panel">正在读取收付款记录…</section>';
    try{
      const entries=await api(base+'/entries');if(state.page!=='cashbook')return;s.entries=entries;
      mount('cashbook',$('#content'),{rows:entries.map(row=>{const f=row.data.facts;return {id:row.id,title:`${text(f.party)} · ${directions[f.direction]} ${text(f.amount)} 元`,meta:`${states[row.data.status]} · ${text(f.occurred_on)} · ${text(f.reference)}`};})});
    }catch(error){notice(error.message,true);}
  }
  async function open(id){
    const result=await api(base+'/entries/'+id);s.row=result.entry;s.originals=result.originals;s.allocations=result.allocations;
    const d=s.row.data,f={...d.facts,account:FinanceAccountsUI.caption(d.facts,d.account_snapshot)};
    const names={confirm:'确认资金事实',void:'更正作废',allocate:'分配到采购',release:'解除分配',correct:'更正重新登记'},brief=v=>`${text(v.reference)} · ${text(v.party)} · ${text(v.amount)} 元`;
    show(directions[f.direction]+' · '+f.reference,'cash-detail',{
      eyebrow:`${states[d.status]} · ${text(f.occurred_on)}`,title:`${text(f.party)} · ${text(f.amount)} 元`,purpose:text(f.purpose),
      rows:[['账户别名',text(f.account)],['流水编号',text(f.reference)],['币种','人民币']],
      actions:[button('上传收付款凭据','upload'),...(d.status==='draft'?[button('确认资金事实','confirm')]:[]),...(d.status==='confirmed'&&['payment','refund_in'].includes(f.direction)?[button('分配到采购','allocate')]:[]),...(d.status!=='void'?[button('更正作废登记','void')]:[]),...(f.parent_id?[button('查看原收付款','open',f.parent_id)]:[]),...(d.status==='void'?[button('更正后重新登记','correct')]:[])],
      allocations:s.allocations.map(a=>({text:`分配 ${text(a.data.amount)} 元 · ${a.data.status==='active'?'有效':'已解除，历史保留'}`,note:text(a.data.note),exception:a.data.party_exception?'对方关系依据：'+text(a.data.party_exception):'',
        actions:[button('查看采购财务核对','purchase',a.data.purchase_id),...(a.data.status==='active'?[button('解除这笔分配','release',a.id)]:[])]})),
      originals:s.originals.map(o=>o.error?{error:text(o.error)}:{href:`${base}/entries/${id}/originals/${encodeURIComponent(o.id)}`,filename:text(o.filename),reason:text(o.reason)}),
      history:d.history.map(h=>`${text(h.occurred_on)} · ${text(h.actor)} · ${names[h.action]||'更新记录'}：${text(h.note)}`),
      corrections:(d.corrections||[]).map(h=>({meta:`${text(h.correction.occurred_on)} · ${text(h.correction.actor)} · ${text(h.correction.note)}`,rows:[['更正前',brief(h.facts)],['更正后',brief(h.replacement)]]}))});
  }
  async function purchase(id){
    const [check,detail]=await Promise.all([api(base+'/purchases/'+id),api('/api/admin/purchases/'+id)]);s.check=check;s.purchase=detail.purchase;s.purchaseOriginals=detail.originals;
    const p=s.purchase.data.procurement;
    const last=check.last_reconciliation,notes=[];
    if(check.needs_invoice_exception)notes.push(check.settled_current?`本次已按本人核准的发票例外确认：${text(last.invoice_exception)}。此记录不代表税务处理结论。`:'发票金额未匹配净验收额；请补齐关联，或记录本人核准的例外及依据。例外不代表税务处理结论。');
    if(check.needs_contract_exception)notes.push(check.settled_current?`本次已按本人核准的合同例外确认：${text(last.contract_exception)}。`:'合同金额尚未覆盖净验收额；请补关联，或记录无需合同的核准依据。');
    show(s.purchase.data.title+' · 财务核对','cash-purchase',{
      eyebrow:check.settled_current?'财务核对已确认':p.financial_status==='settled'?'此前结果需重新核对':'财务待核对',
      title:`净验收 ${text(check.expected)} 元 / 净付款 ${text(check.net_paid)} 元`,lead:`差额 ${text(check.difference)} 元。核对的是登记事实，不是银行实时余额或会计记账结果。`,
      rows:[['已分配付款',check.paid+' 元'],['已分配退款',check.refunded+' 元'],['发票分配',check.invoice_amount+' 元'],['合同分配',check.contract_amount+' 元']],problems:check.problems.map(text),notes,
      actions:[button('前往收付款台账','list'),button('查看采购办理','procurement',id),...(['received','archived'].includes(s.purchase.data.status)?[button('重新办理验收与退货','reopen-delivery')]:[]),...(p.financial_status==='settled'?[button('重开财务核对','reopen')]:s.purchase.data.status==='received'?[button('确认本次财务核对','reconcile')]:[])],
      allocations:check.allocations.map(a=>({text:`${directions[a.direction]} · ${text(a.reference)} · ${text(a.amount)} 元`,problem:text(a.problem),entry:text(a.entry_id)})),
      previous:last?[text(last.note),`发票例外：${text(last.invoice_exception||'无')}`,`合同例外：${text(last.contract_exception||'无')}`]:null});
  }
  const money={min:'0.01',step:'0.01'};
  const factFields=(f,date)=>[field('流水编号','reference',f.reference,'text',{minLength:2,maxLength:120}),field('收付款对方','party',f.party,'text',{minLength:2,maxLength:160}),field('实际发生日期',date,f.occurred_on,'date'),field('实际金额（元）','amount',f.amount,'number',money)];
  async function form(action,id=''){
    if(action==='new'){
      const accountScope=FinanceAccountsUI.scope();s.entries=await api(base+'/entries');
      if(!FinanceAccountsUI.current(accountScope))return;
      const accounts=await FinanceAccountsUI.choices(accountScope);if(accounts===null)return;
      const parents=direction=>s.entries.filter(r=>r.data.status==='confirmed'&&r.data.facts.direction===direction).map(r=>[r.id,`${text(r.data.facts.reference)} · ${text(r.data.facts.party)} · ${text(r.data.facts.amount)} 元`]);
      show('登记收付款','cash-new',{accounts,directions:Object.entries(directions),fields:factFields({occurred_on:day()},'occurred_on'),parents:{refund_in:parents('payment'),refund_out:parents('receipt')},testCheck:testCheck!==''});return;
    }
    if(action==='correct'){
      const accountScope=FinanceAccountsUI.scope(),f=s.row.data.facts,entries=await api(base+'/entries');
      if(!FinanceAccountsUI.current(accountScope))return;
      const accounts=await FinanceAccountsUI.choices(accountScope,s.row.data.account_snapshot||{alias:f.account});if(accounts===null)return;
      const parents=entries.filter(r=>r.id!==s.row.id&&r.data.status==='confirmed'&&['payment','receipt'].includes(r.data.facts.direction));
      show('更正后重新登记','cash-correct',{accounts,directions:Object.entries(directions),direction:f.direction,parents:parents.map(r=>[r.id,`${text(r.data.facts.reference)} · ${text(r.data.facts.amount)} 元`]),parent:parents.some(r=>r.id===f.parent_id)?f.parent_id:'',
        fields:factFields(f,'fact_occurred_on'),purpose:text(f.purpose),day:day(),items:usable(s.originals)});return;
    }
    if(action==='upload'){show('上传收付款凭据','cash-upload',{});return;}
    const isPurchase=['reconcile','reopen','reopen-delivery'].includes(action),items=isPurchase?s.purchaseOriginals:s.originals;
    if(!items.some(o=>!o.error)){notice('请先上传并核对本记录的依据原件。',true);return;}
    const say=(value,block=false)=>({text:value,block});
    let purchases=null,notes=[],fields=[],areas=[];
    if(action==='allocate'){
      await refresh();const eligible=state.records.admin.filter(r=>r.kind==='purchase'&&r.data.procurement&&['ordered','receiving','received'].includes(r.data.status)&&r.data.procurement.financial_status!=='settled');
      if(!eligible.length){notice('没有可分配的采购，请先完成下单或重开财务核对。',true);return;}
      purchases=eligible.map(p=>[p.id,`${text(p.data.code)} · ${text(p.data.title)}`]);
      fields=[field('本次分配金额（元）','amount',s.row.data.facts.amount,'number',money)];areas=[area('对方不一致时的关系依据','party_exception',{maxLength:1000})];
    }
    if(action==='release')notes=[say('解除只释放分配，不改变实际资金事实。已核对的采购需先重开财务核对。')];
    if(action==='void')notes=[say('仅在登记错误时使用。历史和流水编号保留，不能重复建相同流水。此操作不会撤销银行交易；真实退款应另建退款记录。',true)];
    if(action==='confirm')notes=[say('确认已核对实际收付款及凭据，随后可分配到采购。')];
    if(action==='reconcile'){
      const exception=needed=>({maxLength:1000,...(needed?{required:true,minLength:2}:{})});
      areas=[area('发票差额或无票例外依据','invoice_exception',exception(s.check.needs_invoice_exception)),area('无需合同或合同不足的例外依据','contract_exception',exception(s.check.needs_contract_exception))];
      notes=[say('确认会同时保存财务核对记录和采购核对状态；不会完成税务申报或记账。')];
    }
    if(action==='reopen')notes=[say('重开保留此前核对与归档历史，采购返回财务待核对。之后可解除错误分配并补充凭据。',true)];
    if(action==='reopen-delivery'){notes=[say('重新办理后，之前的验收结束、财务结清和归档结果只作为历史保留。登记退货或更正后，须重新结束验收并核对财务；不会撤销银行交易。',true)];fields=[field('本人核准的重开依据','approval_reference','','text',{minLength:2,maxLength:300})];}
    const names={'reopen-delivery':'重新办理验收与退货',confirm:'确认资金事实',void:'更正作废登记',allocate:'分配到采购',release:'解除这笔分配',reconcile:'确认本次财务核对',reopen:'重开财务核对'};
    show(names[action],'cash-action',{action,submit:action==='reopen-delivery'?'确认重新办理验收':'核对并保存资金办理',day:day(),items:usable(items),allocation:action==='release'?id:'',purchases,notes,fields,areas});
  }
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
