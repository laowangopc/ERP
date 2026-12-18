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
