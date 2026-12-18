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
