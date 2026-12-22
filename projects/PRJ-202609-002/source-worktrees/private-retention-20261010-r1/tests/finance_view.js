'use strict';
// Serializes the props web/bank.js and web/reimbursements.js mount into the React pages of
// frontend/src/pages/Bank.tsx and Reimbursements.tsx to the markup those pages render (text escaped,
// the same ids, data-* and field names), so the vm runners keep asserting without a browser.
const e=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const confirm='<label class="check"><input type="checkbox" name="confirmed" required>我已核对以上内容，确认记录本次操作。</label>';
const input=(name,value='',type='text',label='')=>`<label>${e(label)}<input name="${e(name)}" value="${e(value)}" type="${e(type)}"></label>`;
const area=(name,value='',label='')=>`<label>${e(label)}<textarea name="${e(name)}">${e(value)}</textarea></label>`;
const options=(list,chosen)=>list.map(([value,label])=>`<option value="${e(value)}"${String(value)===String(chosen)?' selected':''}>${e(label)}</option>`).join('');
const fields=list=>list.map(f=>input(f.name,f.value,f.type,f.label)).join('');
const paragraphs=list=>list.map(t=>`<p>${e(t)}</p>`).join('');
const summary=rows=>`<dl class="summary">${rows.map(([k,v])=>`<dt>${e(k)}</dt><dd>${e(v)}</dd>`).join('')}</dl>`;

const bankButton=b=>`<button type="button" ${b.cash?'data-cash':'data-bank'}="${e(b.action)}" data-id="${e(b.id)}">${e(b.label)}</button>`;
const facts=f=>`<p>流水号：${e(f.reference)} 发生日期：${e(f.date)} 对方：${e(f.party)} 账户：${e(f.account)} ${e(f.amount)} 摘要：${e(f.purpose)}</p>`;
const balance=b=>b?`<p>已匹配 ${e(b.matched)} 元 · 剩余待核对 ${e(b.remaining)} 元</p>`:'<p>本笔已说明排除，不计入已匹配金额。</p>';
function bank(page,p){
  if(page==='bank')return p.rows.map(r=>`<article>${e(r.title)} ${e(r.meta)}${bankButton({label:'核对本批流水',action:'batch',id:r.id})}</article>`).join('');
  if(page==='bank-batch')return `<p>${e(p.eyebrow)}</p><p>${e(p.totals)}</p>${paragraphs(p.problems)}${bankButton(p.action)}${p.rows.map(r=>`<article>${e(r.status)} · ${e(r.origin)}${facts(r.facts)}${balance(r.balance)}${e(r.excluded)}${bankButton({label:'核对这笔流水',action:'row',id:r.id})}</article>`).join('')}${paragraphs(p.history)}`;
  if(page==='bank-row'){
    const c=p.candidates,g=c?.page;
    return facts(p.facts)+balance(p.balance)+`<p>${e(p.problem)}</p>`+p.actions.map(bankButton).join('')+p.matches.map(m=>`<article>${e(m.reference)} ${e(m.amount)} ${e(m.reason)}${m.actions.map(bankButton).join('')}</article>`).join('')+p.drafts.map(bankButton).join('')+
      (g?`<form id="bank-candidate-search">${input('query',g.query)}</form><p role="status">符合查询的有效候选共 <strong>${e(g.total)}</strong> 条${e(g.range)} · 每页最多 ${e(g.limit)} 条。</p>${g.paging.map(bankButton).join('')}`:'')+
      (c?c.items.map(v=>`<article>${facts(v.facts)}还可匹配 ${e(v.available)} 元 · 本次最多 ${e(v.suggested)} 元 ${e(v.differences)}${bankButton({label:'选择这条收付款',action:'match',id:v.id})}</article>`).join(''):'')+p.history.map(h=>`<p>${e(h.title)} ${h.changes.map(e).join(' ')}</p>`).join('');
  }
  if(page==='bank-action')return `<form id="bank-action" data-action="${e(p.action)}">${p.current?facts(p.current.facts)+balance(p.current.balance):''}${p.chosen?facts(p.chosen):''}${paragraphs(p.notes.map(n=>n.text))}${fields(p.fields)}${p.areas.map(a=>area(a.name,a.value,a.label)).join('')}<p>${e(p.after)}</p>${area('note','','办理说明')}${confirm}<button class="primary">${e(p.submit)}</button></form>`;
}

const expButton=b=>`<button type="button" data-exp="${e(b.action)}" data-id="${e(b.id??'')}">${e(b.label)}</button>`;
const expButtons=list=>list.map(expButton).join('');
const review=r=>r?summary(r.rows)+r.decisions.map(d=>`<article><h4>${e(d.title)}</h4><p>${e(d.reason)}</p></article>`).join(''):'';
const common=p=>input('occurred_on',p.day,'date','实际办理日期')+area('note','','办理说明')+p.items.map(o=>`<label><input type="checkbox" name="evidence_ids" value="${e(o.id)}">${e(o.filename)}</label>`).join('')+confirm;
const usable=v=>v&&Number(v.max)>0?v.max:'';
const line=(l,receipts)=>`<fieldset data-line="${e(l.key)}">${['expense_on','category','merchant','amount','source_reference','source_amount'].map(n=>input(n,l[n])).join('')}${area('description',l.description)}<select name="receipt_id">${options([['','无发票或稍后补充'],...receipts],l.receipt_id)}</select>${area('exception_reason',l.exception_reason)}${area('merchant_exception',l.merchant_exception)}</fieldset>`;
function reimbursement(page,p){
  if(page==='reimbursements')return p.rows.map(r=>`<article>${e(r.title)} ${e(r.meta)} ${e(r.money)}${expButton({label:'核对报销',action:'open',id:r.id})}</article>`).join('');
  if(page==='reimbursement-detail'){
    const d=p.duplicates;
    return `<p>${e(p.status)} · ${e(p.code)}</p><h3>${e(p.claimant)}</h3><p>${e(p.purpose)}</p><p>${e(p.dates)}</p>${summary(p.rows)}${paragraphs(p.problems)}<div class="actions">${p.workflow?'<button type="button" data-wf="return-finance">返回财务流程</button>':''}${expButtons(p.actions)}${p.archive?`<a href="${e(p.archive)}">下载报销结案包</a>`:''}</div>`+
      p.lines.map(l=>`<article>${[l.title,l.meta,l.description,l.source,l.invoice,l.relation,l.requested,l.approved,l.reason].map(e).join(' ')}${l.receipt?expButton({label:'查看来源发票',action:'receipt',id:l.receipt}):''}</article>`).join('')+
      (d?`<section><p>${e(d.status)}</p>${paragraphs(d.warnings)}${review(d.current)}${review(d.approved)}${d.candidates.map(v=>`<article><h4>${e(v.title)}</h4><p>${e(v.money)}</p><p>${e(v.reference)}</p>${v.shared?'<p>两项费用的原始依据内容相同，请核对是否为同一笔费用。</p>':''}${expButton({label:'查看对照报销',action:'open',id:v.id})}</article>`).join('')}${d.blocked?'<p>如需更新来源核对，请先退回修改；已发生付款和旧批准仍会保留。</p>':''}</section>`:'')+
      p.originals.map(o=>o.error?`<p class="danger">${e(o.error)}</p>`:`<a href="${e(o.href)}">${e(o.filename)}</a> · ${e(o.reason)}`).join('')+
      p.settlements.map(a=>`<article>${[a.text,a.meta,a.exception,a.release].map(e).join(' ')}${expButtons(a.actions)}</article>`).join('')+
      `<details><summary>旧批准与办理历史</summary>${p.approvals.map(a=>`<h4>${e(a.title)}</h4><p>${e(a.note)}</p>${review(a.review)}${paragraphs(a.amounts)}`).join('')}${p.history.map(h=>`<p>${e(h.text)}</p>${review(h.review)}<p>${e(h.before)}</p>`).join('')}</details>`;
  }
  if(page==='reimbursement-edit')return `<form id="exp-edit" data-new="${p.isNew}">${fields(p.heads)}<select name="claimant_kind" id="exp-kind">${options([['self','本人'],['employee','员工']],p.kind)}</select><select name="employee_id" id="exp-employee">${options([['','请选择员工'],...p.employees.map(v=>[v.id,v.label])],p.employee)}</select>${input('claimant',p.claimant)}${fields(p.dates)}${area('purpose',p.purpose)}<input name="receipt_query" id="exp-receipt-query"><p>${e(p.notice)}</p>${p.lines.map(l=>line(l,p.receipts)).join('')}${p.isNew?'':common(p)}<button class="primary">${e(p.submit)}</button></form>`;
  if(page==='reimbursement-upload')return '<form id="exp-upload"><input type="file" name="original"><textarea name="reason"></textarea><button class="primary">保存报销原件</button></form>';
  if(page==='reimbursement-action')return `<form id="exp-action" data-action="${e(p.action)}">${p.allocation?`<input type="hidden" name="allocation_id" value="${e(p.allocation)}">`:''}${paragraphs(p.notes.map(n=>n.text))}`+
    p.duplicates.map((v,i)=>`<fieldset data-duplicate="${i}"><legend>${e(v.legend)}</legend><p>${e(v.money)}</p><p>${e(v.reference)}</p><select name="conclusion">${options([['','请对照原件后选择'],v.conclusion],'')}</select>${area('reason')}</fieldset>`).join('')+
    p.decisions.map(d=>`<fieldset data-decision="${e(d.key)}"><legend>${e(d.legend)}</legend>${input('approved_amount',d.amount,'number')}${area('reason')}</fieldset>`).join('')+
    (p.settle?`<input name="query" id="exp-candidate-query"><select id="exp-candidate" name="candidate">${options(p.settle.length?p.settle.map((v,i)=>[i,v.label]):[['','没有匹配的可用收付款']])}</select>${input('amount',usable(p.settle[0]),'number')}${area('party_exception')}`:'')+
    `${common(p)}<button class="primary">${e(p.submit)}</button></form>`;
  if(page==='reimbursement-receipt')return summary(p.rows)+(p.href?`<a href="${e(p.href)}">打开财务发票 ↗</a>`:'<p>请启动财务工作台后，按发票号核对原件。</p>');
}
function serialize(page,props){
  const html=bank(page,props)??reimbursement(page,props);
  if(html===undefined)throw new Error('unknown finance page '+page);
  return html;
}
module.exports={serialize,usable};
