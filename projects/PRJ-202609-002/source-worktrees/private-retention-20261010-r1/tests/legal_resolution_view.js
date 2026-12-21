'use strict';
// Serializes the props web/legal_resolution.js mounts into frontend/src/pages/LegalResolution.tsx
// to the markup those pages render, so the vm runners keep asserting without a browser.
const e=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const button=b=>`<button type="button" data-legal-resolution-action="${e(b.action)}" data-id="${e(b.id??'')}" data-contract="${e(b.contract??'')}">${e(b.label)}</button>`;
const actions=a=>a.buttons.map(button).join('')+(a.blocked?'<p class="small muted">当前合同不可办理，请先核对版本或重开合同。</p>':'');
const confirm='<label class="check"><input type="checkbox" name="confirmed" required>我已核对以上内容，确认记录本次操作。</label>';
function serialize(page,p){
  if(page==='legal-resolutions')return `<p class="note-block">${e(p.notice)}</p><p>${e(p.contract)}</p>${p.items.map(i=>`<article class="record"><p>${e(i.title)}</p><p>${e(i.line)}</p>${button({action:'detail',label:'查看决定',id:i.id})}${actions(i.actions)}</article>`).join('')||'<p>尚未登记决定。</p>'}${p.canCreate?button({action:'new',label:'登记新的决定'}):''}${button({action:'back',label:'返回合同详情'})}`;
  if(page==='legal-resolution-detail')return `<p class="note-block">${p.stale?'合同版本或原件上下文已变化，请明确替代重核。':'本记录按登记时的合同与原件上下文留存。'}</p><dl>${p.rows.map(([k,v])=>`<dt>${e(k)}</dt><dd>${e(v)}</dd>`).join('')}</dl><p>${e(p.reason)}</p><p>${e(p.impact)}</p>${p.review?`<p>${e(p.review.line)}</p><p>${e(p.review.outcome)}</p>`:''}${p.evidence.map(x=>`<a href="${e(x.href)}">${e(x.label)}</a>`).join('')||'<p>未选择原件。</p>'}${p.history.map(h=>`<p>${e(h)}</p>`).join('')}${actions(p.actions)}${button({action:'list',label:'返回列表'})}`;
  if(page==='legal-resolution-form'){
    const f=p.fields;
    return `<form id="${e(p.id)}">${p.notes.map(n=>`<p${n.block?' class="note-block"':''}>${e(n.text)}</p>`).join('')}`+
      (p.review?`<input name="reviewer"><input name="reference"><input name="reviewed_on" type="date" value="${e(p.review.today)}"><textarea name="outcome"></textarea>`:'')+
      (f?`${f.recheckKind!==null?`<input name="kind" type="hidden" value="${e(f.recheckKind)}">`:`<select name="kind">${f.kinds.map(([v,l])=>`<option value="${e(v)}"${v===f.kind?' selected':''}>${e(l)}</option>`).join('')}</select>`}<select name="decision">${f.decisions.map(([v,l])=>`<option value="${e(v)}"${v===f.decision?' selected':''}>${e(l)}</option>`).join('')}</select><input name="occurred_on" type="date" value="${e(f.today)}">${f.reviewRequired?'<p class="note-block">新决定必须重新登记专业复核，旧复核不会自动沿用。</p>':'<input name="requires_external_review" type="checkbox">'}<textarea name="reason"></textarea><textarea name="impact">${e(f.impact)}</textarea>`:'')+
      (p.evidence?(p.evidence.items.length?`<fieldset>${p.evidence.items.map(o=>`<input type="checkbox" name="evidence" value="${e(o.id)}"${o.checked?' checked':''}><a href="${e(o.href)}">${e(o.label)}</a> · ${e(o.size)} 字节`).join('')}</fieldset>`:'<p class="small muted">当前合同没有可核对原件。</p>'):'')+
      (p.note?'<textarea name="note"></textarea>':'')+`${confirm}<button class="primary">确认保存</button>${button({action:'list',label:'取消'})}</form>`;
  }
  throw new Error('unknown resolution page '+page);
}
module.exports={serialize};
