'use strict';
const PurchaseUI=(()=>{
  const base='/api/admin/purchases/',s={row:null,originals:[],totals:null,currentOrder:null,candidates:[],stocks:[],workflow:null,generation:0};
  const names={plan:'填写采购需求',quotes:'登记供应商报价',select:'选择报价',approve:'确认采购批准',order:'登记已下单',receive:'登记分批验收',return:'登记已退货','correct-receipt':'更正错误验收','resume-delivery':'重新办理验收与退货',waive:'登记取消未交数量',finish:'结束到货验收',reopen:'撤回未下单批准',cancel:'取消未下单采购',link:'关联业务来源',unlink:'解除业务关联',archive:'归档已核对采购'};
  const sourceKinds={contract:'合同',receipt:'财务发票'};
  names['post-stock']='补登记旧耗材验收库存';
  Object.assign(names,{'propose-order-change':'提出订单变更','approve-order-change':'核准订单变更',
    'record-order-change':'登记供应商变更结果','withdraw-order-change':'撤回未生效变更'});
  const changeStates={proposed:'待本人核准',approved:'待供应商实际结果',recorded:'已登记生效结果',withdrawn:'已撤回，历史保留'};
  const kinds={asset:'单件资产',consumable:'耗材',service:'服务'};
  const day=()=>new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const button=(label,action,id='')=>`<button type="button" data-purchase="${action}" data-id="${esc(id)}">${esc(label)}</button>`;
  const field=(label,name,value='',type='text',attrs='')=>`<label>${esc(label)}<input aria-label="${esc(label)}" name="${esc(name)}" value="${esc(value)}" type="${type}" ${attrs}></label>`;
  const area=(label,name,value='',attrs='')=>`<label>${esc(label)}<textarea aria-label="${esc(label)}" name="${esc(name)}" ${attrs}>${esc(value)}</textarea></label>`;
  const p=()=>s.row.data.procurement;
  const lineLabel=id=>(p()?.lines?.find(line=>line.line_id===id)?.description||'待核对明细')+'（明细编号：'+id+'）';
  function agentSummary(result){
    const tool=result?.purchase_summary;
    if(result?.agent!=='admin'||result?.tool_call?.name!=='admin.purchase_summary'||tool?.tool!=='admin.purchase_summary')return '';
    const counts=['pending_purchases','completed_purchases','cancelled_purchases','needs_review_purchases','legacy_purchases','outside_period_purchases'];
    const stages={record:'核对需求与原件',selection:'准备报价与选用理由',approval:'登记本人批准',order:'登记实际订单',delivery:'跟进到货与退货',posting:'核对实际入库',financial:'核对付款与依据',archive:'完成采购归档'};
    const states={pending:'待继续办理',completed:'已核对办结',cancelled:'已登记取消',needs_review:'需要重新核对',legacy:'待补采购明细'};
    const count=value=>Number.isSafeInteger(value)&&value>=0;
    const s=tool.summary;
    const valid=tool.available===true&&s&&['registered_purchases','checked_purchases','omitted_purchases',...counts].every(key=>count(s[key]))&&
      s.checked_purchases+s.omitted_purchases===s.registered_purchases&&counts.reduce((n,key)=>n+s[key],0)===s.checked_purchases&&
      Object.keys(stages).every(key=>count(s.stages?.[key]))&&Object.keys(stages).reduce((n,key)=>n+s.stages[key],0)===s.pending_purchases&&
      ['overdue','today','upcoming'].every(key=>count(s.due?.[key]))&&['overdue','today','upcoming'].reduce((n,key)=>n+s.due[key],0)===s.pending_purchases&&
      s.coverage_complete===(s.omitted_purchases===0&&s.needs_review_purchases===0&&s.legacy_purchases===0)&&
      Array.isArray(tool.items)&&tool.items.length<=20&&tool.items.every(row=>row&&typeof row.code==='string'&&row.code.length<=40&&
        Object.hasOwn(states,row.status)&&typeof row.next_action==='string'&&row.next_action.length<=100)&&count(tool.omitted_items)&&
      /^\d{4}-\d{2}-\d{2}$/.test(tool.as_of||'');
    if(!valid)return '<section class="note-block"><h3>采购进度</h3><p>采购进度暂不能完整核对，请打开采购原记录检查。</p></section>';
    return `<section class="note-block"><h3>采购进度</h3><p>待继续 ${s.pending_purchases} 笔 · 已办结 ${s.completed_purchases} 笔 · 已登记取消 ${s.cancelled_purchases} 笔</p>`+
      `<p class="small muted">${esc(tool.scope_note||'按已登记采购核对')} · ${esc(tool.as_of)}</p>`+
      (s.needs_review_purchases?`<p>需要重新核对 ${s.needs_review_purchases} 笔，请检查原记录和当前依据。</p>`:'')+
      (s.legacy_purchases?`<p>旧记录待补采购明细 ${s.legacy_purchases} 笔，尚不能判定办结。</p>`:'')+
      (s.omitted_purchases?`<p>${s.omitted_purchases} 条本次未核对，请到采购列表继续检查。</p>`:'')+
      `<ul>${Object.entries(stages).filter(([key])=>s.stages[key]).map(([key,title])=>`<li>${title}：${s.stages[key]} 笔</li>`).join('')}</ul>`+
      `<ul>${tool.items.map(row=>`<li><strong>采购编号：${esc(row.code)}</strong> · ${states[row.status]}${['pending','needs_review','legacy'].includes(row.status)?' · '+esc(row.next_action):''}</li>`).join('')}</ul>`+
      (tool.omitted_items?`<p class="small muted">另有 ${tool.omitted_items} 条明细未展开，以上数量仍以本次核对范围为准。</p>`:'')+'</section>';
  }
  function stockSelection(line){
    const bound=p().stock_bindings?.[line.line_id],rows=s.stocks.filter(r=>r.data.unit===line.unit&&(!bound||r.id===bound));
    return `<label>库存品目（${esc(line.unit)}）<select name="stock_id" aria-label="库存品目（${esc(line.unit)}）"><option value="">请选择库存品目</option>${rows.map(r=>`<option value="${esc(r.id)}"${r.id===bound?' selected':''}>${esc(r.data.code)} · ${esc(r.data.title)} · ${esc(r.data.specification)}</option>`).join('')}</select></label><p class="small muted">实收耗材须选品目，单位不能自动折算。${rows.length?'':'尚无匹配品目，请先到行政的“耗材库存”建立品目，再回来验收。'}</p>`;
  }
  function legacyReceipts(){return (p()?.receipts||[]).flatMap(r=>r.lines.filter(l=>p().lines.find(v=>v.line_id===l.line_id)?.category==='consumable'&&!p().stock_postings?.some(v=>v.receipt_id===r.id&&v.line_id===l.line_id)).map(l=>{
    const reversed=[...p().returns,...(p().receipt_corrections||[])].filter(v=>v.receipt_id===r.id).flatMap(v=>v.lines).filter(v=>v.line_id===l.line_id).reduce((n,v)=>n+Number(v.quantity),0);
    return {receipt:r,line:l,net:Number((Number(l.accepted)-reversed).toFixed(3))};
  })).filter(v=>v.net>0);}
  function evidence(){return `<fieldset class="emp-evidence"><legend>选择本次依据原件</legend>${s.originals.filter(o=>!o.error).map(o=>`<label class="check"><input name="evidence_ids" type="checkbox" value="${esc(o.id)}">${esc(o.filename)}</label>`).join('')}</fieldset>`;}
  const proofLinks=ids=>ids.map((id,i)=>`<a href="${base+s.row.id}/originals/${encodeURIComponent(id)}">依据 ${i+1}</a>`).join('、');
  function pendingChange(){return p()?.order_changes?.find(change=>['proposed','approved'].includes(change.status));}
  function changeTerms(change){
    return summary([['变更编号',change.reference],['新交期',change.proposed_terms.due],['预计净验收金额',change.anticipated_net_value+' 元']])+
      p().lines.map(line=>{const before=change.before_terms.lines[line.line_id],after=change.proposed_terms.lines[line.line_id];return `<p>${esc(line.description)}：订单总量 ${esc(before.ordered_quantity)} → ${esc(after.ordered_quantity)} ${esc(line.unit)}；后续验收含税单价 ${esc(before.future_unit_price)} → ${esc(after.future_unit_price)} 元/${esc(line.unit)}</p>`;}).join('');
  }
  function orderChangesSection(){
    const changes=p()?.order_changes||[],pending=pendingChange();
    if(!s.currentOrder)return '';
    let html=`<section class="section-gap purchase-order-changes"><h3>当前订单约定</h3>${summary([['当前到货期限',s.currentOrder.due],['约定预计净验收金额',s.currentOrder.anticipated_net_value+' 元']])}<p class="small muted">原订单和旧验收保留。新单价只用于变更生效后的验收，旧批次退货仍按原批价格核对；预计金额不等于已付款或已结清。</p>`;
    if(pending)html+=`<p class="note-block">${esc(changeStates[pending.status])}。本轮变更尚未生效，仍按上方当前约定登记实际到货；请登记独立供应商结果或撤回后，再结束验收。</p>`;
    html+=changes.length?`<h3>订单变更历史</h3>${[...changes].reverse().map(change=>`<details class="wf-material"${change===pending?' open':''}><summary>${esc(change.reference)} · ${esc(changeStates[change.status]||'请核对变更记录')}</summary>${changeTerms(change)}${['proposal','approval','result','withdrawal'].filter(name=>change[name]).map(name=>{const fact=change[name],title={proposal:'提出变更',approval:'本人核准',result:'供应商实际结果',withdrawal:'撤回未生效变更'}[name];return `<article><h4>${title} · ${esc(fact.occurred_on)}</h4>${fact.reference?`<p>${esc(fact.reference)}</p>`:''}<p>${esc(fact.note)} · ${esc(fact.actor)}</p>${fact.budget_exception?`<p>追加预算依据：${esc(fact.budget_exception)}</p>`:''}<p>${proofLinks(fact.evidence_ids)}</p></article>`;}).join('')}</details>`).join('')}`:'<p>尚未登记订单变更。数量、后续单价或交期改变时，请先提出，再核准并登记供应商实际结果。</p>';
    return html+'</section>';
  }
  async function open(id,origin=undefined){
    const current=++s.generation;
    const [result,stocks]=await Promise.all([api(base+id),api('/api/admin/stock')]);
    if(current!==s.generation)return;
    if(origin!==undefined)s.workflow=origin;else if(s.row?.id!==id)s.workflow=null;
    s.row=result.purchase;s.originals=result.originals;s.totals=result.totals;s.currentOrder=result.current_order;s.stocks=stocks;
    const d=s.row.data,data=p(),actions=[];
    if(!data){if(['requested','approved'].includes(d.status))actions.push('plan');}
    else if(d.status==='requested')actions.push('plan','quotes',...(data.selection?['approve']:[]),'cancel');
    else if(d.status==='approved')actions.push('order','reopen','plan','cancel');
    else if(['ordered','receiving'].includes(d.status)){
      const pending=pendingChange();
      if(pending)actions.push(pending.status==='proposed'?'approve-order-change':'record-order-change','withdraw-order-change');
      else actions.push('propose-order-change');
      actions.push('receive','return','correct-receipt','waive',...(!pending?['finish']:[]));
    }
    let html=`<section class="wf-case-intro"><p class="eyebrow">${esc(d.code)} · ${esc(statuses[d.status])}</p><h3>${esc(data?.purpose||d.note||'先补齐需求与采购依据')}</h3><p>到货验收和财务结清分开记录。这里不会对外下单、付款或取消供应商订单。</p></section><div class="actions">${button('上传采购依据','upload')}${actions.map(a=>button(names[a],a,pendingChange()?.id||'')).join('')}</div>`;
    if(data)html+=`<section class="note-block section-gap"><h3>采购全过程核对</h3><p>核对流程使用这笔采购的需求、报价、批准、订单、验收、入库、财务和归档记录。这里办理后，请返回流程刷新核对；旧记录继续保留。</p><div class="actions">${s.workflow?button('返回流程并刷新','workflow-return'):''}${button('查看相关采购流程','workflow')}</div></section>`;
    if(legacyReceipts().length)html+=`<section class="note-block section-gap"><h3>旧耗材验收尚未登记库存</h3><p>原验收记录仍保留，请核对后明确补登记，避免漏记或重复期初。${['ordered','receiving'].includes(d.status)?'':'请先重新办理验收，再补登记库存。'}</p>${['ordered','receiving'].includes(d.status)?button(names['post-stock'],'post-stock'):''}</section>`;
    if(data?.stock_postings?.length)html+=`<section class="section-gap"><h3>耗材入库来源</h3>${data.stock_postings.map(v=>`<p>${esc(data.receipts.find(r=>r.id===v.receipt_id)?.reference||'验收批次')} · ${esc(lineLabel(v.line_id))} · 登记入库 ${esc(v.quantity)} <button type="button" data-stock="open" data-id="${esc(v.stock_id)}">查看库存及后续领还</button></p>`).join('')}</section>`;
    if(data&&result.finance){
      const f=result.finance;
      html+=`<section class="section-gap"><h3>财务核对</h3><p>${f.settled_current?'财务核对已确认，可按实际结果归档。':data.financial_status==='settled'?'此前核对依据已变化，请重开后核对。':'财务尚未结清，请核对实际付款、退款和凭据。'}</p>${summary([['净验收',f.expected+' 元'],['净付款',f.net_paid+' 元'],['待核对差额',f.difference+' 元']])}<div class="actions">${button('查看付款与财务核对','finance',id)}${['received','archived'].includes(d.status)?button(names['resume-delivery'],'resume-delivery',id):''}${d.status==='received'&&f.settled_current?button(names.archive,'archive'):''}</div></section>`;
    }
    if(data){
      html+=`<section class="section-gap"><h3>采购明细 · 人民币含税金额</h3>${summary([['预算',data.budget+' 元'],['当前总额',d.amount+' 元'],['净验收金额',s.totals.accepted_value+' 元']])}<div class="purchase-lines">${data.lines.map(line=>{const t=s.totals.lines[line.line_id],current=s.currentOrder?.lines[line.line_id];return `<article class="wf-material"><h3>${esc(line.description)} · ${esc(kinds[line.category]||'待核对类型')}</h3><p>明细编号：${esc(line.line_id)} · ${esc(line.specification)}</p><p>原需求 ${esc(line.quantity)} ${esc(line.unit)}${current?' · 当前订单 '+esc(current.ordered_quantity)+' '+esc(line.unit)+' · 后续含税单价 '+esc(current.future_unit_price)+' 元':''}</p><p>实收 ${esc(t.accepted)} · 已退 ${esc(t.returned)} · 更正减少 ${esc(t.corrected||'0')} · 净实收 ${esc(t.net)} · 取消余量 ${esc(t.waived)} · 未交 ${esc(t.remaining)}</p></article>`;}).join('')}</div></section>`;
      html+=`<section class="section-gap"><h3>报价与选用依据</h3>${data.quotes.filter(q=>q.revision===data.revision).map(q=>`<article class="record"><div class="record-main"><p class="record-title">${esc(q.supplier)} · ${esc(q.total)} 元</p><p>${esc(q.reference)} · 有效至 ${esc(q.valid_until)}</p><details><summary>查看含税单价</summary>${data.lines.map(l=>`<p>${esc(l.description)}：${esc(q.prices[l.line_id])} 元/${esc(l.unit)} × ${esc(l.quantity)}</p>`).join('')}</details><p>${data.selection?.quote_id===q.id?'已选用：'+esc(data.selection.reason):'尚未选用'}</p><p>${proofLinks(q.evidence_ids)}</p></div>${d.status==='requested'?button('选用这份报价','select',q.id):''}</article>`).join('')||'<p>请上传报价原件并逐项填写含税单价，再比较和选择。</p>'}</section>`;
      if(data.approval)html+=`<section class="section-gap"><h3>采购批准</h3>${summary([['批准依据',data.approval.reference],['核准金额',data.approval.amount+' 元'],['登记人',data.approval.actor]])}${data.approval.budget_exception?`<p>超预算追加依据：${esc(data.approval.budget_exception)}</p>`:''}<p>${proofLinks(data.approval.evidence_ids)}</p></section>`;
      if(data.order)html+=`<section class="section-gap"><h3>已登记订单</h3>${summary([['订单编号',data.order.reference],['供应商',data.order.supplier],['约定到货',data.order.due],['原订单金额',data.order.total+' 元']])}<p>${proofLinks(data.order.evidence_ids)}</p></section>`;
      html+=orderChangesSection();
      html+=`<section class="section-gap purchase-references"><h3>合同与财务发票</h3><p class="small muted">仅引用来源记录，不复制合同正文或票据原件。关联金额不等于已付款，也不代表已对账或结清。</p>${['approved','ordered','receiving','received'].includes(d.status)?button('关联合同或发票','references'):''}${(data.references||[]).map(link=>{
        const check=result.reference_checks.find(c=>c.id===link.id),source=link.source;
        return `<article class="wf-material"><h3>${sourceKinds[source.kind]} · ${esc(source.label)}</h3><p>${esc(source.party)} · 本采购分配 ${esc(link.allocated_amount)} 元 / 来源总额 ${esc(source.total)} 元</p><p class="${check&&!check.current?'danger':''}">${link.status==='removed'?'已解除关联，历史保留':check?.current?'来源记录与关联时一致':esc(check?.reason||'来源待核对')}</p>${link.party_exception?`<p>对方差异依据：${esc(link.party_exception)}</p>`:''}<p>${esc(link.note)}</p><p>${proofLinks(link.evidence_ids)}</p>${link.removal?`<p>解除说明：${esc(link.removal.note)}</p><p>${proofLinks(link.removal.evidence_ids)}</p>`:''}<div class="actions">${button('查看来源记录','source',link.id)}${link.status==='active'?button('解除这条关联','unlink',link.id):''}</div></article>`;
      }).join('')||'<p>尚未关联合同或发票。</p>'}</section>`;
      html+=`<section class="section-gap"><h3>到货、退货与取消余量</h3>${data.receipts.map(r=>`<article class="wf-material"><h3>到货 ${esc(r.reference)} · ${esc(r.occurred_on)}</h3><p>${esc(r.note)}</p>${r.lines.map(l=>`<p>${esc(lineLabel(l.line_id))}：实收 ${esc(l.accepted)}，拒收 ${esc(l.rejected)}${l.rejection_reason?' · '+esc(l.rejection_reason):''} · 当批含税单价 ${esc(l.unit_price||data.order.prices[l.line_id])} 元 · 本批验收金额 ${esc(l.accepted_value)} 元${l.order_change_id?' · 使用本批生效变更':' · 使用原订单价格'}</p><div class="actions">${l.asset_ids.map(id=>`<button type="button" data-asset-action="open" data-id="${esc(id)}">查看资产 ${esc(state.records.admin.find(a=>a.id===id)?.data.code||'入库记录')}</button>`).join('')}</div>`).join('')}<p>${proofLinks(r.evidence_ids)}</p></article>`).join('')||'<p>尚未登记到货。</p>'}${data.returns.map(r=>`<article class="wf-material"><h3>退货 ${esc(r.reference)}</h3><p>${r.lines.map(l=>esc(lineLabel(l.line_id))+'：'+esc(l.quantity)).join('；')}</p><p>${esc(r.note)}</p><p>${proofLinks(r.evidence_ids)}</p></article>`).join('')}${data.waivers.map(w=>`<article class="wf-material"><h3>已核准取消余量</h3><p>${w.lines.map(l=>esc(lineLabel(l.line_id))+'：'+esc(l.quantity)).join('；')}</p><p>${esc(w.approval_reference)} · ${esc(w.note)}</p><p>${proofLinks(w.evidence_ids)}</p></article>`).join('')}</section>`;
      if(data.receipt_corrections?.length)html+=`<section class="section-gap"><h3>验收更正记录</h3><p class="small muted">以下记录更正错误登记，不代表实际退给供应商。原验收记录保留。</p>${data.receipt_corrections.map(r=>`<article class="wf-material"><h3>更正 ${esc(r.reference)} · ${esc(r.occurred_on)}</h3><p>${r.lines.map(l=>esc(lineLabel(l.line_id))+'：减少 '+esc(l.quantity)).join('；')}</p><p>核准依据：${esc(r.approval_reference)}</p><p>${esc(r.note)}</p><p>${proofLinks(r.evidence_ids)}</p></article>`).join('')}</section>`;
      if(data.delivery_history?.length)html+=`<details class="section-gap"><summary>重开前的验收与归档（${data.delivery_history.length} 次）</summary>${data.delivery_history.map(h=>`<article class="wf-material"><h3>${esc(h.reopen.occurred_on)} · 重新办理</h3>${summary([['此前净验收金额',h.result.totals.accepted_value+' 元'],['此前验收结束',h.result.occurred_on],['此前归档',h.archive?.occurred_on||'尚未归档'],['重开核准依据',h.reopen.approval_reference]])}<p>${esc(h.reopen.note)}</p><p>${proofLinks(h.reopen.evidence_ids)}</p></article>`).join('')}</details>`;
      html+=`<details class="section-gap"><summary>查看需求版本与办理历史</summary>${data.plans.map(v=>`<p>需求第 ${v.revision} 版：${esc(v.purpose)} · 预算 ${esc(v.budget)} 元 · ${v.lines.map(l=>esc(l.description)+' × '+esc(l.quantity)).join('；')}</p>`).join('')}<ol class="wf-timeline">${[...data.history].reverse().map(h=>`<li><h3>${esc(names[h.action]||'采购办理')}</h3><p>${esc(h.occurred_on)} · ${esc(h.actor)}</p><p>${esc(h.note)}</p><p>${proofLinks(h.evidence_ids)}</p></li>`).join('')}</ol></details>`;
    }
    html+=`<section class="section-gap"><h3>采购依据原件</h3>${s.originals.map(o=>o.error?`<p>${esc(o.error)}</p>`:`<p>${esc(o.filename)} · ${esc(o.reason)} <a href="${base+id}/originals/${encodeURIComponent(o.id)}">下载采购原件</a></p>`).join('')||'<p>先上传需求或报价依据，再继续填写。</p>'}</section>`;
    openDialog(d.title+' · 采购办理',html);
    const attributionHost=$('#dialog-body'),attributionSession=state.csrf,attributionDialog=state.dialogGeneration;
    void ErpAttributionUI.mount('purchase',id,attributionHost,s.row.version,()=>current===s.generation&&attributionSession===state.csrf&&attributionDialog===state.dialogGeneration);
    if(data?.financial_status==='settled'||d.status==='archived')document.querySelectorAll('#dialog-body [data-purchase="references"],#dialog-body [data-purchase="unlink"]').forEach(b=>b.remove());
  }
  function planLine(line={},index=1){return `<fieldset class="purchase-plan-line"><legend>采购明细 ${index}</legend><div class="field-grid">${field('明细编号','line_id',line.line_id||'item'+index,'text','required pattern="(?:[A-Za-z0-9_]|-){1,32}"')}${field('物品或服务名称','description',line.description||'','text','required minlength="2" maxlength="120"')}${field('规格与验收要求','specification',line.specification||'','text','required maxlength="300"')}<label>明细类型<select aria-label="明细类型" name="category">${Object.entries(kinds).map(([k,v])=>`<option value="${k}"${line.category===k?' selected':''}>${v}</option>`).join('')}</select></label>${field('需求数量','quantity',line.quantity||'1','number','required min="0.001" max="10000" step="0.001"')}${field('计量单位','unit',line.unit||'件','text','required maxlength="20"')}${field('预计含税单价（元）','estimated_unit_price',line.estimated_unit_price||'0','number','required min="0" step="0.01"')}</div>${button('移除此明细','remove-line')}</fieldset>`;}
  function form(action,id=''){
    if(action==='references'){
      s.candidates=[];openDialog('查找合同或财务发票',`<form id="pur-reference-search"><label>来源类型<select aria-label="来源类型" name="kind"><option value="contract">合同</option><option value="receipt">财务发票</option></select></label>${field('名称、对方或编号（选填）','q','','search','maxlength="80"')}<p class="small muted">合同须已人工确认且未被替代。当前发票关联支持已确认、金额一致的人民币普通发票及专票候选；不判断抵扣资格。</p><button class="primary">查找可关联记录</button><div id="purchase-source-results" class="section-gap" aria-live="polite"></div></form>`);return;
    }
    if(action==='upload'){openDialog('上传采购依据',`<form id="pur-upload"><p>仅保存到行政资料，支持 TXT、普通 DOCX、PDF、PNG、JPEG；每件不超过 8 MB。</p><label>采购原件<input aria-label="采购原件" name="original" type="file" accept=".txt,.docx,.pdf,.png,.jpg,.jpeg" required></label>${area('上传说明','reason','','required minlength="2" maxlength="1000"')}<button class="primary">保存采购原件</button></form>`);return;}
    if(!s.originals.some(o=>!o.error)){notice('请先上传并核对采购依据。',true);return;}
    const data=p();let extra='';
    if(action==='propose-order-change'){
      if(!s.currentOrder||pendingChange()){notice('请先处理现有变更，再提出下一轮。',true);return;}
      extra='<p class="note-block">本次只提出变更，不改变当前订单。只可调整既有明细总量、后续验收含税单价和交期；不替换品目、供应商，不重算旧批次价格。</p>'+field('本次变更编号','reference','','text','required minlength="2" maxlength="100"')+field('拟约定新到货期限','due',s.currentOrder.due,'date','required')+data.lines.map(line=>{
        const current=s.currentOrder.lines[line.line_id],counted=s.totals.lines[line.line_id];
        return `<fieldset class="purchase-change-line" data-line="${esc(line.line_id)}"><legend>${esc(line.description)} · ${esc(line.unit)}</legend><p>净实收 ${esc(counted.net)}，此前已取消 ${esc(counted.waived)}；新总量不能少于这两项之和。</p><div class="field-grid">${field('新订单总量 · '+line.description,'ordered_quantity',current.ordered_quantity,'number','required min="0" max="10000" step="'+(line.category==='asset'?'1':'0.001')+'"')}${field('后续含税单价 · '+line.description,'future_unit_price',current.future_unit_price,'number','required min="0" max="999999999999.99" step="0.01"')}</div></fieldset>`;
      }).join('');
    }
    if(['approve-order-change','record-order-change','withdraw-order-change'].includes(action)){
      const change=data.order_changes?.find(value=>value.id===(id||pendingChange()?.id));
      if(!change||!['proposed','approved'].includes(change.status)){notice('这轮变更已处理，请重新打开采购核对。',true);return;}
      extra=`<input name="change_id" type="hidden" value="${esc(change.id)}">`+changeTerms(change);
      if(action==='approve-order-change')extra+='<p class="note-block">本次记录本人核准，不代表供应商已同意，当前订单仍不改变。</p>'+field('本人变更核准依据或编号','approval_reference','','text','required minlength="2" maxlength="300"')+area('超过原预算时的追加核准依据','budget_exception','','maxlength="1000"');
      if(action==='record-order-change')extra+='<p class="note-block">仅记录已实际获得的供应商确认。请选择本轮独立结果原件，提出、核准或旧结果的相同内容不能重复充当新结果。保存后，新价格只用于后续批次。</p>'+field('供应商实际变更结果编号','supplier_reference','','text','required minlength="2" maxlength="300"')+'<label class="check"><input type="checkbox" name="supplier_confirmed" required>我已取得并核对本轮供应商实际确认</label>';
      if(action==='withdraw-order-change')extra+='<p class="note-block">只撤回尚未生效的提案，保留提出与核准记录，不修改原订单、旧验收和付款。</p>';
    }
    if(action==='post-stock'){
      const options=legacyReceipts(),entry=options[Number(id)||0];if(!entry){notice('没有需要补登记的旧耗材验收。',true);return;}
      extra=`<p class="note-block">按原验收扣除已退货和已更正后的净数量 ${esc(entry.net)} 补登记；不会改写原验收。若已计入期初库存，请先核对重复来源。</p><label>旧耗材验收明细<select name="legacy_line" id="purchase-stock-source" aria-label="旧耗材验收明细">${options.map((v,i)=>`<option value="${i}"${v===entry?' selected':''}>${esc(v.receipt.reference)} · ${esc(lineLabel(v.line.line_id))} · 净实收 ${esc(v.net)}</option>`).join('')}</select></label><input type="hidden" name="receipt_id" value="${esc(entry.receipt.id)}"><input type="hidden" name="line_id" value="${esc(entry.line.line_id)}">`+stockSelection(data.lines.find(l=>l.line_id===entry.line.line_id));
    }
    if(action==='link'){
      const source=s.candidates[Number(id)];if(!source)throw new Error('所选来源已改变，请重新查找。');
      extra=summary([['来源类型',sourceKinds[source.kind]],['来源记录',source.label],['对方',source.party],['来源总额',source.total+' 元'],['尚未分配',source.unallocated+' 元']])+`<input name="reference_kind" type="hidden" value="${source.kind}"><input name="reference_id" type="hidden" value="${esc(source.id)}"><input name="source_fingerprint" type="hidden" value="${esc(source.fingerprint)}">`+field('分配到本采购的金额（元）','allocated_amount',Math.min(Number(source.unallocated),Number(s.row.data.amount)).toFixed(2),'number','required min="0.01" step="0.01"')+area('对方不一致时的关系及例外依据','party_exception','','maxlength="1000"');
    }
    if(action==='unlink')extra=`<input name="link_id" type="hidden" value="${esc(id)}"><p class="note-block">解除后释放来源金额占用，历史仍保留。此操作不会修改原合同、票据、付款或退款结果。</p>`;
    if(action==='plan')extra=area('采购用途','purpose',data?.purpose||s.row.data.note,'required minlength="2" maxlength="500"')+field('核准预算（元）','budget',data?.budget||s.row.data.amount,'number','required min="0" step="0.01"')+`<p class="note-block">金额统一为人民币含税金额。修改需求会使此前报价选择和批准失效；历史保留。</p><div id="purchase-plan-lines">${(data?.lines||[{}]).map((l,i)=>planLine(l,i+1)).join('')}</div>${button('增加采购明细','add-line')}`;
    if(action==='quotes')extra=field('供应商名称','supplier','','text','required minlength="2" maxlength="160"')+field('报价编号','reference','','text','required minlength="2" maxlength="100"')+field('报价有效期','valid_until',day(),'date','required')+data.lines.map(l=>field(l.description+' · 含税单价（元）','price:'+l.line_id,'0','number','required min="0" step="0.01"')).join('');
    if(action==='select')extra=`<input name="quote_id" type="hidden" value="${esc(id)}">`+area('选用理由','selection_reason','','required minlength="2" maxlength="1000"');
    if(action==='approve')extra=field('本人批准依据或编号','approval_reference','','text','required minlength="2" maxlength="300"')+area('超预算追加依据（未超预算可不填）','budget_exception','','maxlength="1000"');
    if(action==='order')extra='<p class="note-block">仅登记已在线下完成的订单，不会向供应商发送订单。</p>'+field('实际订单编号','reference','','text','required minlength="2" maxlength="100"')+field('约定到货期限','due',s.row.data.due,'date','required');
    if(action==='receive')extra=field('到货或验收凭据编号','reference','','text','required minlength="2" maxlength="100"')+data.lines.map(l=>`<fieldset class="purchase-receive-line" data-line="${esc(l.line_id)}"><legend>${esc(l.description)} · 未交 ${esc(s.totals.lines[l.line_id].remaining)} ${esc(l.unit)}</legend><div class="field-grid">${field('实收数量','accepted','0','number','required min="0" step="'+(l.category==='asset'?'1':'0.001')+'"')}${field('本次拒收数量','rejected','0','number','required min="0" step="'+(l.category==='asset'?'1':'0.001')+'"')}</div>${area('拒收原因（拒收时必填）','rejection_reason','','maxlength="500"')}${l.category==='consumable'?stockSelection(l):''}${l.category==='asset'?button('填写本项资产编号和位置','receipt-assets',l.line_id)+'<div class="purchase-intake-assets"></div>':''}</fieldset>`).join('');
    if(['return','correct-receipt'].includes(action)){
      const correction=action==='correct-receipt',receipt=data.receipts.find(r=>r.id===id)||data.receipts[0];
      if(!receipt){notice('尚无实收批次，请先核对到货记录。',true);return;}
      const label=correction?'更正来源批次':'退货来源批次';
      extra=(correction?'<p class="note-block">仅更正原验收登记错误，不代表已退货。更正减少后，原资产不能继续领用；核对实际情况后，可在分批验收中选择该资产重新登记。已领用、盘点或处置中的资产须先处理相关事项。</p>':'<p class="note-block">仅登记实际已退回供应商的物品或服务退款依据；填写错误请使用“更正错误验收”。</p>')+`<label>${label}<select aria-label="${label}" name="receipt_id" id="purchase-return-source">${data.receipts.map(r=>`<option value="${esc(r.id)}"${r.id===receipt.id?' selected':''}>${esc(r.reference)} · ${esc(r.occurred_on)}</option>`).join('')}</select></label>`+field(correction?'更正凭据编号':'实际退货凭据编号','reference','','text','required minlength="2" maxlength="100"')+(correction?field('本人核准的更正依据','approval_reference','','text','required minlength="2" maxlength="300"'):'')+receipt.lines.map(l=>{
        const changed=[...data.returns,...(data.receipt_corrections||[])].filter(r=>r.receipt_id===receipt.id).flatMap(r=>r.lines).filter(v=>v.line_id===l.line_id).reduce((n,v)=>n+Number(v.quantity),0);
        const remaining=String(Number(Math.max(0,Number(l.accepted)-changed).toFixed(3)));
        return `<fieldset class="purchase-return-line" data-line="${esc(l.line_id)}"><legend>${esc(lineLabel(l.line_id))} · 原批实收 ${esc(l.accepted)} · 尚可办理 ${remaining}</legend>${field(correction?'本次更正减少数量':'本次退货数量','quantity','0','number','required min="0" step="0.001"')}${l.asset_ids.map(id=>{const a=state.records.admin.find(r=>r.id===id),current=a?.data.purchase_source?.receipt_id===receipt.id&&a?.data.purchase_source?.line_id===l.line_id;return `<label class="check"><input type="checkbox" name="asset_ids" value="${esc(id)}" data-version="${a?.version||0}"${a?.data.status==='available'&&current?'':' disabled'}>${esc(a?.data.code||'资产')} · ${current?esc(statuses[a?.data.status]||'待核对'):'已转入其他验收批次'}</label>`;}).join('')}</fieldset>`;
      }).join('');
    }
    if(action==='waive')extra='<p class="note-block">只登记已与供应商核准的取消结果，不会发出取消通知；已收数量不能直接取消。</p>'+field('取消余量批准依据','approval_reference','','text','required minlength="2" maxlength="300"')+data.lines.map(l=>`<fieldset class="purchase-waive-line" data-line="${esc(l.line_id)}"><legend>${esc(l.description)} · 未交 ${esc(s.totals.lines[l.line_id].remaining)}</legend>${field('本次取消数量','quantity','0','number','required min="0" step="0.001"')}</fieldset>`).join('');
    if(action==='finish')extra='<p class="note-block">须逐项收齐或登记取消余量，所有验收和退货依据可核对。结束后仍需继续财务结清；后续若需退货或更正，请明确重新办理验收，再重新核对财务。</p>';
    if(action==='archive')extra='<p class="note-block">仅在到货和财务核对均完成、来源依据未变时归档。之后如需退货或更正验收，请选择“重新办理验收与退货”；仅修改资金分配可重开财务核对。历史仍保留。</p>';
    if(action==='reopen'||action==='cancel')extra='<p class="note-block">仅适用于未下单采购，历史批准和依据保留。</p>';
    openDialog(names[action],`<form id="pur-action" data-action="${action}" data-purchase-id="${esc(s.row.id)}" data-source-version="${s.row.version}">${extra}${field('实际办理日期','occurred_on',day(),'date','required')}${area('办理说明','note','','required minlength="2" maxlength="1000"')}${evidence()}${confirmCheck}<div class="form-footer"><button class="primary">核对并保存采购办理</button></div></form>`);
  }
  document.addEventListener('click',async event=>{
    const b=event.target.closest('[data-purchase]');if(!b)return;
    const owning=b.closest('form');if(owning)delete owning._key;
    try{
      const action=b.dataset.purchase;
      if(action==='workflow-return'&&s.workflow){b.disabled=true;await WorkflowUI.openFromReminder(s.workflow.domain,s.workflow.id);return;}
      if(action==='workflow'){b.disabled=true;await WorkflowUI.openPurchase(s.row.id);return;}
      if(action==='finance'){await CashUI.purchase(b.dataset.id);return;}
      if(action==='resume-delivery'){await CashUI.resumeDelivery(b.dataset.id);return;}
      if(action==='source'){
        const link=p().references.find(v=>v.id===b.dataset.id);if(!link)throw new Error('关联记录已改变，请重新打开采购。');
        if(link.source.kind==='contract'){state.page='legal';await refresh();showDetail('legal',link.source.id);}
        else{
          const info=await api('/api/finance');
          openDialog('查看关联发票',summary([['发票号',link.source.label],['开票方',link.source.party],['关联时金额',link.source.total+' 元']])+(info.running&&safeFinanceUrl(info.url)?`<a class="link-button" target="_blank" rel="noopener noreferrer" href="${esc(new URL('/receipts/'+encodeURIComponent(link.source.id),info.url).href)}">打开财务发票 ↗</a><p class="small section-gap">财务工作台需单独登录，请以原记录当前状态为准。</p>`:'<p>财务工作台尚未启动。请启动后按发票号核对原记录。</p>'));
        }return;
      }
      if(action==='add-line'){
        const used=new Set([...document.querySelectorAll('.purchase-plan-line [name=line_id]')].map(i=>i.value));let next=1;
        while(used.has('item'+next))next++;
        $('#purchase-plan-lines').insertAdjacentHTML('beforeend',planLine({line_id:'item'+next},document.querySelectorAll('.purchase-plan-line').length+1));return;
      }
      if(action==='remove-line'){b.closest('fieldset').remove();return;}
      if(action==='receipt-assets'){
        const parent=b.closest('fieldset'),count=Number(parent.querySelector('[name=accepted]').value);
        if(!Number.isInteger(count)||count<1||count>200)throw new Error('请先填写 1—200 件整数实收数量。');
        const existing=[...parent.querySelectorAll('.purchase-intake-asset')].map(values);
        parent.querySelector('.purchase-intake-assets').innerHTML=Array.from({length:count},(_,i)=>intakeAsset(existing[i]||{},i+1)).join('');return;
      }
      b.disabled=true;if(action==='open'){state.page='admin';await refresh();await open(b.dataset.id);}else form(action,b.dataset.id);
    }catch(e){notice(e.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  document.addEventListener('change',e=>{
    if(e.target.id==='purchase-return-source')form(e.target.closest('form').dataset.action,e.target.value);
    if(e.target.id==='purchase-stock-source')form('post-stock',e.target.value);
    if(e.target.name==='reuse_id'&&e.target.closest('.purchase-intake-asset')){
      const el=e.target.closest('.purchase-intake-asset'),a=state.records.admin.find(r=>r.id===e.target.value);
      ['code','location','serial'].forEach(k=>el.querySelector('[name='+k+']').value=a?.data[k]||'');
      el.querySelector('[name=reuse_version]').value=a?.version||'';
      el.querySelector('[name=code]').readOnly=Boolean(a);
    }
    const f=e.target.closest('form[id^="pur-"]');if(f)delete f._key;
  });
  const values=element=>Object.fromEntries([...element.querySelectorAll('input,select,textarea')].filter(i=>!['checkbox','file'].includes(i.type)).map(i=>[i.name,i.value]));
  function intakeAsset(v,index){
    const candidates=state.records.admin.filter(r=>r.kind==='asset'&&r.data.status==='receipt_corrected'&&r.data.purchase_source?.purchase_id===s.row.id);
    return `<fieldset class="purchase-intake-asset"><legend>实收资产 ${index}</legend>${candidates.length?`<label>资产登记方式<select aria-label="资产登记方式" name="reuse_id"><option value="">新资产</option>${candidates.map(a=>`<option value="${esc(a.id)}"${v.reuse_id===a.id?' selected':''}>重新登记 ${esc(a.data.code)} · ${esc(a.data.title)}</option>`).join('')}</select></label><input type="hidden" name="reuse_version" value="${esc(v.reuse_version||'')}">`:''}${field('资产编号','code',v.code||'','text','required maxlength="40"'+(v.reuse_id?' readonly':''))}${field('保管位置','location',v.location||'','text','required maxlength="160"')}${field('序列号（选填）','serial',v.serial||'','text','maxlength="100"')}</fieldset>`;
  }
  function intakeValues(el){const v=values(el);if(!v.reuse_id){delete v.reuse_id;delete v.reuse_version;}else v.reuse_version=Number(v.reuse_version);return v;}
  function stockValues(el){const id=el.querySelector('[name=stock_id]')?.value;if(!id)return {};const row=s.stocks.find(r=>r.id===id);if(!row)throw new Error('所选库存品目已变化，请重新打开采购。');return {stock_id:row.id,stock_version:row.version};}
  document.addEventListener('submit',async e=>{
    if(!e.target.id.startsWith('pur-'))return;e.preventDefault();const formEl=e.target,submit=e.submitter,fd=new FormData(formEl),targetId=formEl.dataset.purchaseId||s.row.id,targetVersion=Number(formEl.dataset.sourceVersion||s.row.version);submit.disabled=true;formEl._key ||= crypto.randomUUID();
    try{
      if(formEl.id==='pur-reference-search'){
        const result=await api(base+s.row.id+'/reference-options?kind='+encodeURIComponent(fd.get('kind'))+'&q='+encodeURIComponent(fd.get('q')));
        if(!formEl.isConnected)return;s.candidates=result.items;
        $('#purchase-source-results').innerHTML=`${result.notice?`<p class="note-block">${esc(result.notice)}</p>`:''}${result.items.map((item,index)=>`<article class="record"><div class="record-main"><p class="record-title">${esc(item.label)}</p><p>${esc(item.party)} · 总额 ${esc(item.total)} 元 · 尚未分配 ${esc(item.unallocated)} 元</p></div>${Number(item.unallocated)>0?button('选择此来源','link',String(index)):'<span>已全部分配</span>'}</article>`).join('')||'<p>没有符合条件的记录，请检查来源状态或换个关键词。</p>'}`;return;
      }else if(formEl.id==='pur-upload'){
        const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的采购原件。');
        const response=await fetch(base+s.row.id+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':formEl._key,'X-Record-Version':String(s.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason'))},body:file});
        const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'采购原件未保存，请核对后重试。');
      }else{
        const action=formEl.dataset.action,body={key:formEl._key,version:targetVersion,occurred_on:fd.get('occurred_on'),note:fd.get('note'),evidence_ids:fd.getAll('evidence_ids'),confirmed:fd.has('confirmed')};
        if(!body.evidence_ids.length)throw new Error('请至少选择一件办理依据。');
        const copy=names=>names.forEach(n=>body[n]=fd.get(n));
        if(action==='link')copy(['reference_kind','reference_id','source_fingerprint','allocated_amount','party_exception']);
        if(action==='unlink')copy(['link_id']);
        if(action==='plan'){copy(['purpose','budget']);body.lines=[...formEl.querySelectorAll('.purchase-plan-line')].map(values);}
        if(action==='quotes'){copy(['supplier','reference','valid_until']);body.prices=p().lines.map(l=>({line_id:l.line_id,unit_price:fd.get('price:'+l.line_id)}));}
        if(action==='select')copy(['quote_id','selection_reason']);if(action==='approve')copy(['approval_reference','budget_exception']);if(action==='order')copy(['reference','due']);
        if(action==='receive'){copy(['reference']);body.lines=[...formEl.querySelectorAll('.purchase-receive-line')].map(el=>({line_id:el.dataset.line,accepted:el.querySelector('[name=accepted]').value,rejected:el.querySelector('[name=rejected]').value,rejection_reason:el.querySelector('[name=rejection_reason]').value,assets:[...el.querySelectorAll('.purchase-intake-asset')].map(intakeValues),...stockValues(el)})).filter(l=>Number(l.accepted)+Number(l.rejected)>0);}
        if(action==='post-stock'){copy(['receipt_id','line_id']);Object.assign(body,stockValues(formEl));if(!body.stock_id)throw new Error('请选择本次补登记的库存品目。');}
        if(['return','correct-receipt'].includes(action)){copy(['receipt_id','reference']);if(action==='correct-receipt')copy(['approval_reference']);body.lines=[...formEl.querySelectorAll('.purchase-return-line')].map(el=>({line_id:el.dataset.line,quantity:el.querySelector('[name=quantity]').value,assets:[...el.querySelectorAll('[name=asset_ids]:checked')].map(i=>({id:i.value,version:Number(i.dataset.version)}))})).filter(l=>Number(l.quantity)>0);}
        if(action==='waive'){copy(['approval_reference']);body.lines=[...formEl.querySelectorAll('.purchase-waive-line')].map(el=>({line_id:el.dataset.line,quantity:el.querySelector('[name=quantity]').value})).filter(l=>Number(l.quantity)>0);}
        if(action==='propose-order-change'){copy(['reference','due']);body.price_scope='future_receipts';body.lines=[...formEl.querySelectorAll('.purchase-change-line')].map(el=>({line_id:el.dataset.line,ordered_quantity:el.querySelector('[name=ordered_quantity]').value,future_unit_price:el.querySelector('[name=future_unit_price]').value}));}
        if(['approve-order-change','record-order-change','withdraw-order-change'].includes(action))copy(['change_id']);
        if(action==='approve-order-change')copy(['approval_reference','budget_exception']);
        if(action==='record-order-change'){copy(['supplier_reference']);body.supplier_confirmed=fd.has('supplier_confirmed');}
        await api(base+targetId+'/'+action,body);
      }
      if(formEl.isConnected&&s.row.id===targetId){await refresh();await open(targetId);}notice('采购办理记录已保存。');
    }catch(error){notice(error.message,true);}finally{if(submit.isConnected)submit.disabled=false;}
  });
  document.addEventListener('input',e=>{const f=e.target.closest('form[id^="pur-"]');if(f)delete f._key;});
  return {open,agentSummary};
})();
