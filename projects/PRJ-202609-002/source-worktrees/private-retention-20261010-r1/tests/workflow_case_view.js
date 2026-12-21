'use strict';
// Serializes caseView() (web/workflows.js) the way the React page 'workflow-case' renders it:
// text is escaped, buttons keep data-wf/data-value. Lets the vm runners keep asserting on the
// sidebar, footer and intro of 办理详情 without a browser.
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const button=b=>`<button type="button" data-wf="${escape(b.wf)}" data-value="${escape(b.value)}"${b.operation?` data-operation="${escape(b.operation)}"`:''}${b.primary?' class="primary"':''}>${escape(b.label)}</button>`;
const item=i=>'button' in i?button(i.button):`<p${i.small?' class="small"':''}>${i.lead?'<strong>'+escape(i.lead)+'</strong>':''}${escape(i.text).replace(/\n/g,'<br>')}</p>`;
const policy=p=>p===undefined?'':p===null?'<p class="small muted">尚未关联制度；当前只按流程模板检查。</p>':
  p.problems.map(m=>`<p class="note-block">${escape(m)}</p>`).join('')+p.sources.map(s=>`<details><summary>${escape(s.summary)}</summary>${escape(s.citation.title)}</details>`).join('')+p.requirements.map(r=>`<p class="small">${escape(r)}</p>`).join('');
const note=n=>`<section${n.className?` class="${n.className}"`:''}${n.aria?` aria-label="${escape(n.aria)}"`:''}><h3>${escape(n.title)}</h3>${policy(n.policy)}${n.items.map(item).join('')}</section>`;
const step=t=>`<li${t.handled?' class="wf-handled"':''}><h3>${escape(t.title)}</h3>${t.ledger?`<p class="small">${escape(t.ledger)}</p>`:''}<span class="status">${escape(t.status)}</span><p>${escape(t.instructions)}</p>${t.blockers.map(b=>`<li>${escape(b)}</li>`).join('')}${t.result?`<p>${escape(t.result.note)}</p>${t.result.evidence.map(e=>`<p class="wf-evidence">${escape(e)}</p>`).join('')}`:''}${(t.buttons||[]).map(button).join('')}${t.stale?`<p class="note-block">${escape(t.stale)}</p>`:''}${t.evidence?`<p class="wf-evidence">${escape(t.evidence)}</p>`:''}</li>`;
function serialize(view){
  return {
    html:`<div class="wf-case-intro"><span class="status">${escape(view.intro.status)}</span>${escape(view.intro.template)}<p class="wf-next">${escape(view.intro.next)}</p><p>${escape(view.intro.progress)}</p></div>`+
      (view.closeout?`<section>${escape(view.closeout.summary)}${view.closeout.blockers.map(b=>`<li>${escape(b)}</li>`).join('')}</section>`:'<section>暂时无法读取检查结果</section>')+
      `<ol class="wf-timeline">${view.steps.map(step).join('')}</ol>`,
    sidebar:view.sidebarTop.map(note).join('')+view.sidebarBottom.map(note).join(''),
    footer:view.footer.map(button).join(''),
    intro:view.intro.progress,status:view.intro.status,
    steps:view.steps,materials:view.materials,
  };
}
module.exports={serialize,escape,button};
// Serializes a 'workflow-case-form' description (web/workflows.js caseForm()) to the markup the
// React page WorkflowCaseForm renders: form id and data-*, notes, fields, checks and buttons.
const attrs=data=>Object.entries(data||{}).map(([k,v])=>` data-${k}="${escape(v)}"`).join('');
function field(f){
  const req=f.required?' required':'';
  if(f.kind==='textarea')return `<label>${escape(f.label)}<textarea name="${f.name}" aria-label="${escape(f.label)}"${req}${f.minLength?` minlength="${f.minLength}"`:''}${f.maxLength?` maxlength="${f.maxLength}"`:''}${f.placeholder?` placeholder="${escape(f.placeholder)}"`:''}></textarea></label>`;
  if(f.kind==='input')return `<label>${escape(f.label)}<input name="${f.name}" aria-label="${escape(f.label)}" type="${f.type}" value="${escape(f.value??'')}"${req}></label>`;
  if(f.kind==='select'){
    const chosen=f.value??(f.placeholder===undefined?f.options[0]?.value:'');
    return `<label>${escape(f.label)}<select name="${f.name}"${req}>${f.placeholder!==undefined?`<option value="">${escape(f.placeholder)}</option>`:''}${f.options.map(o=>`<option value="${escape(o.value)}"${o.value===chosen?' selected':''}>${escape(o.label)}</option>`).join('')}</select></label>`;
  }
  if(f.kind==='file')return `<label>${escape(f.label)}<input type="file" name="${f.name}"${req} accept="${escape(f.accept||'')}"></label>`;
  if(f.kind==='note')return `<p class="${f.block?'note-block':'small muted'}">${escape(f.text)}</p>`;
  if(f.kind==='materials')return `<div class="field-grid">${f.materials.map(m=>m.kind==='file'?`<p class="note-block">${escape(m.label)}：建立记录后上传原件。</p>`:`<label>${escape((f.inputs[m.key]||m).label)}<input name="m-${escape(m.key)}" value="${escape((f.values||{})[m.key]??'')}"></label>`).join('')}</div>`;
  throw new Error('unknown field '+f.kind);
}
function serializeForm(p){
  const inner=p.notes.map(n=>`<p${n.block?' class="note-block"':''}>${escape(n.text)}</p>`).join('')+p.fields.map(field).join('')+
    (p.testCheck?'<label class="check"><input type="checkbox" name="synthetic" required>我确认这里只填写测试资料，不含真实人员或合同信息。</label>':'')+
    (p.confirm!==false?`<label class="check"><input type="checkbox" name="confirmed" required>${escape(p.confirm===true?'我已核对以上内容，确认记录本次操作。':p.confirm)}</label>`:'')+
    `<div class="form-footer">${p.submit?`<button class="primary">${escape(p.submit)}</button>`:''}${p.actions.map(button).join('')}</div>`;
  if(!p.id)return `<div>${inner}</div>`;
  const doc=p.documentCheck;
  return `<form id="${p.id}"${attrs(p.data)}${doc?attrs({'doc-domain':doc.domain,'doc-case':doc.caseId,'doc-case-version':doc.version,...(doc.fingerprint?{'doc-fingerprint':doc.fingerprint}:{})}):''}>${inner}</form>`;
}
module.exports.serializeForm=serializeForm;
// The dataset a browser would expose for that form (data-* camelCased), for fake form objects.
function formDataset(p){
  const doc=p.documentCheck,camel=k=>k.replace(/-([a-z])/g,(_,c)=>c.toUpperCase()),out={};
  for(const [k,v] of Object.entries(p.data||{}))out[camel(k)]=String(v);
  if(doc){out.docDomain=doc.domain;out.docCase=doc.caseId;out.docCaseVersion=doc.version;if(doc.fingerprint)out.docFingerprint=doc.fingerprint;}
  return out;
}
module.exports.formDataset=formDataset;
// 'workflow-history', 'workflow-entry' and 'workflow-handover' (WorkflowHistory/Entry/Handover.tsx).
function serializeHistory(p){
  const card=c=>`<li><h3>${escape(c.title)}</h3><p>${escape(c.meta)} · <time>${escape(c.at)}</time></p>${c.previous?`<p class="small muted">${escape(c.previous)}</p>`:''}<p class="wf-evidence">${escape(c.note)}</p><details><summary>${escape(c.summary)}</summary>`+
    c.facts.map(f=>`<p>${escape(f)}</p>`).join('')+(c.factsNote?`<p class="small">${escape(c.factsNote)}</p>`:'')+
    c.sections.map(x=>`<section><h4>${escape(x.heading)}</h4><dl class="summary">${x.rows.map(([l,v])=>`<dt>${escape(l)}</dt><dd>${escape(v)}</dd>`).join('')}</dl></section>`).join('')+
    c.remarks.map(r=>`<p class="small">${escape(r)}</p>`).join('')+c.materials.map(m=>`<p class="small"><strong>${escape(m.label)}：</strong>${escape(m.value)}</p>`).join('')+
    (c.originalsHeading?`<h4>${escape(c.originalsHeading)}</h4>`:'')+
    (c.originals.length||c.originalsEmpty===null?`<ul>${c.originals.map(o=>`<li><button type="button" data-wf="${escape(o.wf)}" data-case="${escape(o.caseId)}" data-value="${escape(o.id)}" data-filename="${escape(o.filename)}">下载 ${escape(o.label)}</button></li>`).join('')}</ul>`:`<p class="small muted">${escape(c.originalsEmpty)}</p>`)+'</details></li>';
  return `<section class="wf-case-intro"><p class="eyebrow">${escape(p.eyebrow)}</p><p>${escape(p.lead)}</p><p class="small">${escape(p.small)}</p></section>${p.missing?`<p class="note-block">${escape(p.missing)}</p>`:''}<ol class="wf-timeline">${p.cards.map(card).join('')}</ol><p class="small muted section-gap">${escape(p.footnote)}</p><div class="form-footer">${p.footer.map(button).join('')}</div>`;
}
function serializeEntry(p){
  return `<p>${escape(p.lead)}</p>${p.records.map(r=>`<article class="record"><div class="record-main"><p class="record-title">${escape(r.title)}</p><p>${escape(r.status)}</p></div>${button(r.button)}</article>`).join('')}${p.footer.length?`<div class="form-footer">${p.footer.map(button).join('')}</div>`:''}`;
}
function serializeHandover(p){
  const link=p.link.state==='loading'?'<p role="status">正在检查财务入口…</p>':p.link.state==='message'?`<p>${escape(p.link.text)}</p>`:`<a class="link-button" target="_blank" rel="noopener noreferrer" href="${escape(p.link.href)}">打开财务交接页 ↗</a>`;
  return `<p class="eyebrow">${escape(p.eyebrow)}</p><h3>${escape(p.recipient)}</h3>${p.problems.map(m=>`<p class="note-block" role="status">${escape(m)}</p>`).join('')}<div id="handover-native-link">${link}</div>`+
    `<ol class="wf-timeline">${p.rounds.map(r=>`<li><h3>第 ${r.number} 次交付</h3><p>交付：${escape(r.sent)}</p><p>签收：${escape(r.receive)}</p><p>最终接收：${escape(r.accept)}</p></li>`).join('')||`<li>${escape(p.roundsEmpty)}</li>`}</ol>`+
    (p.issues.map(i=>`<section class="note-block"><p>${escape(i.question)}</p><p>${escape(i.status)}</p></section>`).join('')||`<p>${escape(p.issuesEmpty)}</p>`)+
    `<ol class="wf-history">${p.history.map(h=>`<li>${escape(h.text)}<small>${escape(h.meta)}</small></li>`).join('')}</ol><div class="form-footer">${p.footer.map(button).join('')}</div>`;
}
Object.assign(module.exports,{serializeHistory,serializeEntry,serializeHandover});
// 周期安排 pages (frontend/src/pages/WorkflowRecurring.tsx), driven by web/workflow_recurring.js.
const rcButton=b=>`<button type="button" data-rc="${escape(b.rc)}" data-id="${escape(b.id||'')}"${b.primary?' class="primary"':''}>${escape(b.label)}</button>`;
const rcHistory=h=>`<li>${escape(h.text)}<small>${escape(h.meta)}</small></li>`;
function rcField(f){
  if(f.kind==='grid')return `<div class="field-grid">${f.fields.map(rcField).join('')}</div>`;
  if(f.kind==='note')return `<p class="note-block">${escape(f.text)}</p>`;
  if(f.kind==='input')return `<label>${escape(f.label)}<input name="${escape(f.name)}" type="${f.type}" value="${escape(f.value)}"${f.required?' required':''}></label>`;
  if(f.kind==='select'||f.kind==='subject'){
    const name=f.kind==='subject'?'subject_id':f.name,label=f.kind==='subject'?'办理对象':f.label,chosen=f.selected??'';
    return `<label>${escape(label)}<select name="${escape(name)}">${f.placeholder!==undefined?`<option value="">${escape(f.placeholder)}</option>`:''}${f.options.map(o=>`<option value="${escape(o.value)}"${o.value===chosen?' selected':''}>${escape(o.label)}</option>`).join('')}</select></label>`;
  }
  if(f.kind==='materials')return `<div class="field-grid">${f.materials.map(m=>m.kind==='file'?`<p class="note-block">${escape(m.label)}：建立记录后上传原件。</p>`:`<label>${escape(m.label)}<input name="m-${escape(m.key)}"></label>`).join('')}</div>`;
  throw new Error('unknown recurring field '+f.kind);
}
function serializeRecurring(page,p){
  if(page==='workflow-recurring'){
    const head=`<section class="wf-controls"><select id="rc-domain">${p.domains.map(d=>`<option value="${d.value}"${d.value===p.domain?' selected':''}>${escape(d.label)}</option>`).join('')}</select>${rcButton({label:'返回流程办理',rc:'back'})}${rcButton({label:'检查到期待办',rc:'refresh'})}</section>`;
    if(p.state==='loading')return head+'<section class="panel"><p role="status">正在读取周期安排…</p></section>';
    if(p.state==='error')return head+'<section class="panel"><p role="status">周期安排未读取，请检查连接后重新读取。</p>'+rcButton({label:'重新读取',rc:'reload'})+'</section>';
    return head+`<section class="panel"><h2>${escape(p.title)}</h2>${p.rows.length?p.rows.map(r=>`<article class="record"><p class="record-title">${escape(r.name)}</p><span class="status">${escape(r.status)}</span><span>${escape(r.cadence)}</span><p class="small muted">${escape(r.meta)}</p>${r.stale?'<p class="small danger">流程版本已变化，请重新核对后继续。</p>':''}${rcButton({label:'查看安排与期次',rc:'schedule',id:r.id})}</article>`).join(''):'<div class="empty"><h3>还没有周期安排</h3>'+rcButton({label:'新增周期安排',rc:'new'})+'</div>'}</section>`;
  }
  if(page==='workflow-recurring-schedule')
    return `<p class="eyebrow">${escape(p.eyebrow)}</p><dl class="summary">${p.summary.map(([l,v])=>`<dt>${escape(l)}</dt><dd>${escape(v)}</dd>`).join('')}</dl>${p.stale?'<p class="note-block">流程版本已变化。</p>':''}<div class="detail-actions">${p.actions.map(rcButton).join('')}</div><ol class="wf-timeline">${p.periods.map(x=>`<li><p><time>${escape(x.due)}</time> · ${escape(x.label)}</p><p>${escape(x.status)}</p>${rcButton({label:'打开本期',rc:'period',id:x.id})}</li>`).join('')}</ol><ol class="wf-history">${p.history.map(rcHistory).join('')}</ol>`;
  if(page==='workflow-recurring-period')
    return `<p class="eyebrow">${escape(p.eyebrow)}</p><p>${escape(p.info)}</p><p class="note-block">本期必须重新选择办理对象、核对本期材料。不会沿用上期原件或批准结果。</p>${p.blocked?'<p>本期暂不能开始：请先返回周期安排，核对暂停、停用或流程版本变化。</p>':''}<div class="detail-actions">${p.actions.map(rcButton).join('')}</div>${p.skipped?'<p>已记录本期不办理的说明，不代表业务已经完成。</p>':''}<ol class="wf-history">${p.history.map(rcHistory).join('')}</ol>`;
  if(page==='workflow-recurring-form')
    return `<form id="${p.id}"${attrs(p.data)}>${p.lead?`<p>${escape(p.lead)}</p>`:''}${p.fields.map(rcField).join('')}${p.note?'<label>本次核对或操作说明<textarea name="note" required></textarea></label>':''}${p.testCheck?'<label class="check"><input type="checkbox" name="synthetic" required>我确认这里只填写测试资料。</label>':''}${p.confirm?'<label class="check"><input type="checkbox" name="confirmed" required>我已核对以上内容，确认记录本次操作。</label>':''}<div class="form-footer"><button class="primary">${escape(p.submit)}</button>${rcButton(p.back)}</div><div data-rc-retry=""></div></form>`;
  throw new Error('unknown recurring page '+page);
}
module.exports.serializeRecurring=serializeRecurring;
// 制度关联 pages (frontend/src/pages/WorkflowPolicyLinks.tsx), driven by web/people_policy_workflow.js.
const hrButton=b=>`<button type="button" data-hrlinks="${escape(b.action)}" data-value="${escape(b.value||'')}">${escape(b.label)}</button>`;
const hrSelect=(label,name,options)=>`<label>${escape(label)}<select name="${name}" required><option value="">请选择</option>${options.map(o=>`<option value="${escape(o.value)}">${escape(o.label)}</option>`).join('')}</select></label>`;
function serializePolicy(page,p){
  if(page==='workflow-policy-fields')
    return hrSelect('原文条目','clause',p.clauses)+p.clauses.map(c=>`<p class="note-block">${escape(c.text)}</p>`).join('')+hrSelect('适用办理步骤','step',p.steps)+'<div id="hr-links-mapping"></div>';
  return `<h3>本次准备保存的关联</h3><div>${p.links.map((l,i)=>`<section class="note-block"><p>${escape(l.title)}</p><p class="small">${escape(l.materials)}</p>${hrButton({label:'从本次关联中移除',action:'remove',value:String(i)})}</section>`).join('')||'<p>尚未选择关联。</p>'}</div>`+
    `<div id="hr-links-recovery" role="status"></div><form id="hr-links-add">${hrSelect('选择当前制度','policy_id',p.policies)}<div id="hr-links-fields"></div><button>加入本次关联（尚未保存）</button></form>`+
    `<form id="hr-links-save"><textarea name="reason" required></textarea><input type="checkbox" name="confirmed" required><button class="primary">确认保存制度关联</button>${hrButton({label:'返回办理记录',action:'back'})}</form>`;
}
module.exports.serializePolicy=serializePolicy;
// 提醒 pages (frontend/src/pages/Reminders.tsx), driven by web/reminders.js.
const remButton=b=>`<button type="button" data-rem="${escape(b.rem)}" data-id="${escape(b.id||'')}"${b.primary?' class="primary"':''}>${escape(b.label)}</button>`;
function serializeReminder(page,p){
  if(page==='reminders')
    return (p.caseOnly?'<p class="note-block">正在查看关联流程的提醒。'+remButton({label:'查看本职能全部提醒',rem:'all-cases'})+'</p>':'')+
      `<select id="rem-domain">${p.domains.map(d=>`<option value="${d.value}"${d.value===p.domain?' selected':''}>${escape(d.label)}</option>`).join('')}</select><select id="rem-filter">${p.filters.map(f=>`<option value="${f.value}"${f.value===p.filter?' selected':''}>${escape(f.label)}</option>`).join('')}</select>`+
      (p.warning?'<p class="note-block" role="status">自动检查暂未就绪</p>':'')+`<section class="panel"><h2>${escape(p.title)}</h2><span>${p.unread} 条未读</span><p class="small muted">${escape(p.description)}</p>`+
      (p.rows.map(r=>`<article class="record rem-record"><p class="record-title">${escape(r.title)}${r.unread?' <span class="status">未读</span>':''}</p><p>${escape(r.caseTitle)}</p><span class="status">${escape(r.status)}</span><span>${escape(r.level)}</span><time>${escape(r.due)}</time>${r.trigger?`<span>触发：${escape(r.trigger)}</span>`:''}${remButton({label:'查看跟进',rem:'detail',id:r.id})}</article>`).join('')||'<div class="empty"><h3>当前没有这类提醒</h3></div>')+'</section>';
  if(page==='reminder-detail')
    return `<p class="eyebrow">${escape(p.eyebrow)}</p><h3>${escape(p.caseTitle)}</h3><p>办理期限：<time>${escape(p.due)}</time></p>${p.reason?`<p class="note-block">${escape(p.reason)}</p>`:''}<div class="actions">${p.actions.map(remButton).join('')}</div><ol class="wf-history">${p.history.map(h=>`<li>${escape(h.text)}<small>${escape(h.meta)}</small></li>`).join('')||'<li>尚无跟进记录。</li>'}</ol>`;
  if(page==='reminder-form')
    return `<form id="rem-action" data-action="${escape(p.action)}"><p>${escape(p.lead)}</p>${p.snooze?'<input name="until" type="date" required>':''}<textarea name="note" required></textarea><button class="primary">${escape(p.submit)}</button></form>`;
  throw new Error('unknown reminder page '+page);
}
module.exports.serializeReminder=serializeReminder;
