'use strict';
// Serializes the props web/legal.js mounts into the React pages of frontend/src/pages/Legal.tsx
// to the markup those pages render (text escaped, the same ids, classes, data-* and field
// names), so the vm runners keep asserting on 履约清单 and its forms without a browser.
const e=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const attr=(name,value)=>value===undefined||value===null?'':` ${name}="${e(value)}"`;
const button=b=>`<button type="button"${b.primary?' class="primary"':''}${attr('data-legal-action',b.action)}${b.action===undefined?'':attr('data-id',b.id??'')}${attr('data-legal-open',b.open)}${attr('data-legal-finance-open',b.financeOpen)}${attr('data-legal-doc-action',b.docAction)}${attr('data-record',b.record)}${attr('data-legal-new-supplement',b.newSupplement)}${attr('data-legal-review-fields',b.reviewFields)}${attr('data-seal-open',b.sealOpen)}${attr('data-seal-new',b.sealNew)}>${e(b.label)}</button>`;
const buttons=list=>(list||[]).map(button).join('');
const summary=rows=>`<dl class="summary">${rows.map(([k,v])=>`<dt>${e(k)}</dt><dd>${e(v)}</dd>`).join('')}</dl>`;
const refs=list=>list.map(r=>r.href?`<a href="${e(r.href)}">${e(r.label)}</a>`:`<span class="note-block">${e(r.label)}</span>`).join(' · ');
const confirm='<label class="check"><input type="checkbox" name="confirmed" required>我已核对以上内容，确认记录本次操作。</label>';
const back=button({label:'返回履约清单',action:'back'});
const history=entries=>`<ol class="wf-history">${entries.map(h=>`<li>${e(h.title)}${h.note?'：'+e(h.note):''}<small>${e(h.meta)}</small>${h.before?`<details><summary>查看变更前后</summary><h4>变更前</h4>${summary(h.before)}<h4>变更后</h4>${summary(h.after||[])}</details>`:''}${h.previous?`<p>上次结果：${e(h.previous)}</p>`:''}${refs(h.refs)}</li>`).join('')}</ol>`;
const option=(value,label,chosen,disabled)=>`<option value="${e(value)}"${disabled?' disabled':''}${chosen===value?' selected':''}>${e(label)}</option>`;

function related(c){
  if(c.unavailable)return '<section class="wf-material" aria-label="原合同与补充协议"><h3>原合同与补充协议</h3><p class="note-block">暂时无法读取合同关联，请刷新后重新核对。</p></section>';
  const p=c.parent;
  return `<section class="wf-material" aria-label="原合同与补充协议"><h3>原合同与补充协议</h3><span class="status">${p?'独立补充协议':'合同关联'}</span>`+
    (p?`<h4>原合同</h4><p>${e(p.title)}</p><p class="${p.current?'small muted':'note-block'}">${p.current?'已对照当前原合同保存关联；仍请核对完整原件。':'原合同记录已变化或资料需要补齐，请对照原件重新核对关联。'}</p>${button({label:'查看原合同与原件',open:p.id})}`+
      (p.review?`<form id="legal-base-review" data-record="${e(p.review)}"><label>本次关联核对说明<textarea name="note" required minlength="2" maxlength="500"></textarea></label>${confirm}<button class="primary">保存关联核对</button></form>`:p.current?'':'<p class="small muted">当前不能保存新的关联核对，请先核对原合同资料及本协议办理状态。</p>')+
      (p.reviewFields?button({label:'继续核对合同信息',reviewFields:p.reviewFields}):''):'')+
    (c.children.length?`<h4>已登记的补充协议</h4><ul>${c.children.map(x=>`<li>${button({label:x.title,open:x.id})}<p>${e(x.status)} · ${x.current?'关联已核对':'关联需要重新核对'}</p></li>`).join('')}</ul>`:'<p class="small muted">尚未为这份记录登记其他补充协议。</p>')+
    (c.addFor?button({label:'新增补充协议',newSupplement:c.addFor}):'')+
    (c.historyIssue?'<p class="note-block">关联历史资料需要核对，原记录仍保留；请保留原件并检查登记记录。</p>':'')+
    (c.entries.length?`<details><summary>查看关联核对历史</summary><ol class="wf-history">${c.entries.map(x=>`<li>${e(x.note)}<small>${e(x.meta)}</small><h4>核对前</h4><p>${e(x.before)}</p><h4>核对后</h4><p>${e(x.after)}</p></li>`).join('')}</ol></details>`:'')+
    '<p class="small muted">原合同与补充协议分别保留，履约和签署结果各自登记。保存关联不代表专业核准、已签署或法律效力。</p></section>';
}
const opinions=list=>`<ol class="wf-history">${list.map(v=>`<li>${e(v.title)}：${e(v.note)}<small>${e(v.meta)}</small></li>`).join('')}</ol>`;
const side=(v,label,cls)=>`<div><h5>${label}</h5>${v?`<p class="small muted">${e(v.lines)}</p><pre class="${cls}">${e(v.excerpt)}</pre>${v.truncated?'<p class="note-block">这里只显示节选，请打开完整原文核对。</p>':''}`:'<p class="small muted">此版本没有对应文字。</p>'}</div>`;
function revision(c){
  if(!c)return '';
  if(!c.available)return `<section class="wf-material" aria-label="合同版本差异审阅"><h3>版本差异审阅</h3><p class="small muted">${e(c.reason)}</p>${c.previous?button({label:'查看上一版',open:c.previous}):''}</section>`;
  const k=c.comparison,o=c.overall;
  const change=x=>`<article class="wf-material legal-clause-change"><h4>${e(x.label)}</h4><span class="status">${e(x.status)}</span><p class="small muted">${e(x.kind)}</p>${side(x.previous,'上一版','diff-removed')}${side(x.current,'当前版','diff-added')}`+
    (x.form?`<form class="legal-clause-review section-gap" data-change="${e(x.id)}" data-record="${e(x.form.record)}" data-fingerprint="${e(x.form.fingerprint)}"><label>本项处理<select name="disposition" required>${option('','请选择本项意见',x.form.value,true)}${[['accepted','接受本项变更'],['rejected','退回本项修改'],['deferred','本项待复核']].map(([v,l])=>option(v,l,x.form.value)).join('')}</select></label><label>本项说明<textarea name="note" required minlength="2" maxlength="500">${e(x.form.note)}</textarea></label>${confirm}<button class="primary">保存本项意见</button></form>`:x.opinion?`<p>人工意见：${e(x.opinion)}</p>`:'')+
    (x.history.length?`<details><summary>查看本项意见历史（${x.history.length}）</summary>${opinions(x.history)}</details>`:'')+'</article>';
  return `<section class="wf-material" aria-label="合同版本差异审阅"><h3>版本差异审阅</h3><span class="status">${e(c.status)}</span><p class="small muted">${e(c.stages)}接受修订不代表已签署合同。</p>${button({label:'查看上一版',open:c.previous})}`+
    (k?`<h4>逐项修订核对</h4><p>${e(k.progress)}</p><p class="small muted">${e(k.notice)}</p>${k.stale?'<p class="note-block">原文已变化，上次意见不计入本版；请重新逐项核对。</p>':''}`+
      (k.available?(k.changes.length?k.changes.map(change).join(''):'<p>两版正文没有检测到文字变化，请仍对照完整原件核对。</p>'):`<p class="note-block">${e(k.reason)}</p>`)+
      (k.older?`<details><summary>查看旧版意见（${k.older.count} 轮，不计入当前版）</summary>${k.older.groups.map(g=>`<h4>${e(g.label)}</h4>${opinions(g.history)}`).join('')}</details>`:''):'<p class="note-block">暂时无法读取逐项意见，请刷新后重新核对。</p>')+
    `<details><summary>查看逐行文字差异</summary><p class="small muted">${e(c.diff.count)}</p>${c.diff.hunks.length?c.diff.hunks.map(h=>`<article class="wf-material"><h4>${e(h.kind)}</h4><span class="status">${e(h.place)}</span>${h.removed!==null?`<pre class="diff-removed">${e(h.removed)}</pre>`:''}${h.added!==null?`<pre class="diff-added">${e(h.added)}</pre>`:''}</article>`).join(''):'<p>没有检测到逐行文字差异。</p>'}</details>`+
    (c.historical?'<p class="note-block">逐项意见已更新，上次总体处理不再适用；请重新作出总体处理。</p>':'')+(c.last?`<p class="small muted">${e(c.last)}</p>`:'')+
    (o?`<form id="legal-revision-review" class="section-gap" data-record="${e(o.record)}" data-fingerprint="${e(o.fingerprint)}"><label>总体处理<select name="disposition" required>${option('','请选择总体处理结果',o.value,true)}${option('accepted','已逐项接受，接受当前版本',o.value,!o.allAccepted)}${option('rejected','退回修改',o.value)}${option('deferred','待专业复核',o.value)}</select></label>${o.allAccepted?'':'<p class="small muted">先为每处变更保存接受意见，才能总体接受；退回修改或待复核不受此限制。</p>'}<label>总体处理说明<textarea name="note" minlength="2" maxlength="500" required>${e(o.note)}</textarea></label>${confirm}<button class="primary">保存总体处理</button></form>`:'')+'</section>';
}
function risk(c){
  if(!c)return '';
  if(c.unavailable)return '<section class="wf-material" aria-label="合同条款审阅"><h3>条款审阅线索</h3><p class="small muted">暂时无法读取条款线索。请刷新页面重试，或直接对照原件人工核对。</p></section>';
  const m=c.model,f=c.form;
  return `<section class="wf-material" aria-label="合同条款审阅"><h3>条款审阅线索</h3><span class="status">${e(c.status)}</span><p class="small muted">${e(c.boundary)}未命中不代表没有风险，仍须阅读完整条款。</p>${c.locked?'<p class="note-block">本稿已有核对的签署文件，当前审阅只供查看。请建立新版本后继续审阅，原文、意见和签署记录保留。</p>':''}`+
    (m?'<div><h4>智能审阅</h4><p class="small muted">可让模型结合条款含义准备意见，原文摘录和行号仍由系统核对。不会替你修改、批准或签署合同。</p>'+(m.state?`<p>${e(m.state)}</p>`:'')+(m.failure?`<p class="note-block">${e(m.failure)}</p>`:'')+
      (m.generate?`<form id="legal-semantic-review" data-record="${e(m.generate.record)}" data-generation="${e(m.generate.generation)}"><label class="check"><input type="checkbox" name="allow_cloud" required><span>本次允许将当前合同的完整提取文本发送至硅基流动，产生模型调用。意见只作待核对资料。</span></label><button type="submit"${m.generate.disabled?' disabled':''}>${e(m.generate.label)}</button></form>`:'<p class="small muted">请先对照原件核对合同信息，再使用智能审阅。</p>')+
      (m.dismiss?`<form id="legal-semantic-dismiss" data-record="${e(m.dismiss.record)}" data-generation="${e(m.dismiss.generation)}"><label>改为人工审阅的原因<textarea name="note" required minlength="2" maxlength="500"></textarea></label>${confirm}<button type="submit">记录人工接管</button></form>`:'')+'</div>':'')+
    (c.rows.length?c.rows.map(r=>`<article class="wf-material"><h4>${e(r.label)}</h4><span class="status">${e(r.status)}</span>${r.evidence?`<p class="small">原文证据：${e(r.evidence)}</p>`:'<p class="small muted">本次文本未命中该检查词；不代表不存在问题。</p>'}<p>${e(r.question)}</p>${r.note!==null?`<p class="small">人工处理说明：${e(r.note)}</p>`:''}${r.edit?`<label>处理结果<select data-risk-check="${e(r.id)}" required>${option('','请选择处理结果',r.edit.value,true)}${[['rejected','驳回此线索'],['accepted','接受并保留'],['deferred','延期专业复核']].map(([v,l])=>option(v,l,r.edit.value)).join('')}</select></label><label>处理说明<textarea data-risk-note="${e(r.id)}" minlength="2" maxlength="500">${e(r.edit.note)}</textarea></label>`:''}</article>`).join(''):'<p>尚无可展示的审阅检查项。</p>')+
    (f?`<form id="legal-risk-review" class="section-gap" data-record="${e(f.record)}" data-generation="${e(f.generation)}"><label>本次审阅说明<textarea name="note" minlength="2" maxlength="500" required>${e(f.note)}</textarea></label>${confirm}<button class="primary"${f.disabled?' disabled':''}>保存人工处理</button></form>`:'')+'</section>';
}
function documentCard(c){
  if(c.unavailable)return '<section class="wf-material" aria-label="合同文稿与签署文件"><h3>文稿与签署文件</h3><p class="note-block">暂时无法读取文稿记录，请刷新后再核对；原签署登记仍保留。</p></section>';
  return `<section class="wf-material legal-document-chain" aria-label="合同文稿与签署文件"><h3>文稿与签署文件</h3><span class="status">${e(c.status)}</span><ol class="legal-document-steps" aria-label="文稿办理阶段">${c.stages.map(s=>`<li${s.done?' class="is-done"':''}${s.current?' aria-current="step"':''}><strong>${e(s.label)}</strong><span>${s.done?'已完成本步':e(s.description)}</span></li>`).join('')}</ol>`+
    (c.problems.length?`<ul class="note-block">${c.problems.map(p=>`<li>${e(p)}</li>`).join('')}</ul>`:'')+(c.finalized?`<p>${e(c.finalized)}</p>`:'')+(c.signed?`<p>${e(c.signed)}</p>`:'')+
    `<div class="actions">${buttons(c.buttons)}${c.packageHref?`<a class="link-button" href="${e(c.packageHref)}">下载文稿版本材料</a>`:''}</div>`+
    (c.nextHint?'<p class="small muted">下一步：上传实际已签原件，并在下方登记双方线下签署结果，再核对已签文件。</p>':'')+(c.packageHref?'<p class="small muted">这里只打包文稿及签署文件，不表示履约已经办结。</p>':'')+
    (c.history.length?`<details><summary>查看文稿办理历史（${c.history.length}）</summary><ol class="wf-history">${c.history.map(x=>`<li>${e(x.title)}：${e(x.note)}<small>${e(x.meta)}</small></li>`).join('')}</ol></details>`:'')+
    '<p class="small muted">定稿、实际签署、已签文件核对分别保存；本人核对不验证签名真伪、授权或法律效力，履约事项另行办理。</p></section>';
}
function execution(c){
  const r=c.record;
  return `<section class="wf-material" aria-label="线下签署结果"><h3>线下签署结果</h3><span class="status">${e(c.label)}</span>`+
    (r?`${summary(r.rows)}<p>签署依据：${refs(r.evidence)}</p>${r.seal?`<p>${button({label:'查看关联用印记录',sealOpen:r.seal})}</p>`:'<p class="small muted">本次签署未关联用印记录。</p>'}${r.problem?`<p class="note-block">${e(r.problem)}</p>`:''}`:'<p>已确认合同内容，但还没有登记双方实际签署的结果。请先上传双方已签原件。</p>')+
    `<p class="small muted">此处仅保存人工核对的线下签署记录，不代替签署或验证签名真伪。</p><div class="actions">${buttons(c.buttons)}</div>`+
    (c.history.length?`<details><summary>查看签署记录历史（${c.history.length}）</summary><ol class="wf-history">${c.history.map(h=>`<li>${e(h.title)}<small>${e(h.meta)}</small>${h.note?`<p>${e(h.note)}</p>`:''}${h.signed!==null?`<p>签署日期 ${e(h.signed)} · 依据 ${refs(h.refs)}${h.seal?' · '+button({label:'查看用印',sealOpen:h.seal}):''}</p>`:`<p>撤回依据 ${refs(h.refs)}</p>`}</li>`).join('')}</ol></details>`:'')+'</section>';
}
function milestone(m){
  const f=m.financial,r=m.renewal;
  return `<article class="legal-milestone"><h3>${e(m.title)}</h3><span class="status">${e(m.status)}</span>${summary(m.terms)}<p class="small muted">${e(m.reminder)}</p>`+
    (m.signatureStale?'<p class="note-block">签署结果已变化，原办理结果需重新核对。请核对签署原件，再重开本项重新登记；已办结合同须先重开。</p>':'')+
    (f?`<section class="wf-material" aria-label="${e(f.aria)}"><h4>实际收付款核对</h4>${f.rows?summary(f.rows):'<p>尚未关联财务分期。请先在应收应付中确认本合同往来，再回来关联。</p>'}${f.problems.length?`<ul class="note-block">${f.problems.map(p=>`<li>${e(p)}</li>`).join('')}</ul>`:''}${f.opens.map(id=>button({label:'查看关联往来',financeOpen:id})).join('')}</section>`:'')+
    (r?`<section class="wf-material" aria-label="${e(r.aria)}"><h4>续约合同核对</h4>${r.bound?`<p>${e(r.bound.label)}</p>${button({label:'查看新合同',open:r.bound.id})}`:'<p>尚未关联已签署的新合同。若决定不续约，请凭核准依据登记不续约结果。</p>'}${r.problems.length?`<ul class="note-block">${r.problems.map(p=>`<li>${e(p)}</li>`).join('')}</ul>`:''}${r.stale?'<p class="note-block">原续约结果需重开后重新核对。</p>':''}<div class="actions">${buttons(r.buttons)}</div></section>`:'')+
    (m.result?`<p>${e(m.result.line)}</p><p>${refs(m.result.refs)}</p>`:'')+`<div class="actions">${buttons(m.buttons)}</div><details><summary>查看本项历史</summary>${history(m.history)}</details></article>`;
}
function record(p){
  return `<section class="wf-case-intro"><p class="eyebrow">${e(p.eyebrow)}</p><h3>${e(p.heading)}</h3></section>`+
    (p.summary?`<section class="wf-material" aria-label="合同履约汇总"><h3>履约汇总</h3>${summary(p.summary)}</section>`:'<section class="wf-material" aria-label="合同履约汇总"><h3>履约汇总</h3><p class="small muted">暂时无法读取履约汇总，请刷新后逐项核对合同。</p></section>')+
    `<div class="actions">${buttons(p.actions)}${p.archive?(p.archive.problem?'<p class="note-block">原归档包暂不可下载。请先重开合同，逐项核对后重新归档。</p>':`<a class="link-button" href="${e(p.archive.href)}">下载履约归档包</a>`):''}</div>`+
    (p.problems.length?`<details><summary>还有 ${p.problems.length} 项需要核对</summary><ul>${p.problems.map(t=>`<li>${e(t)}</li>`).join('')}</ul></details>`:'')+
    '<p class="small muted section-gap">付款、签署、续约或解除仍须线下办理和核准；这里保存经你核对的记录与依据，不代作法律判断。</p>'+
    `<section aria-label="逐项履约">${related(p.related)}${revision(p.revision)}${risk(p.risk)}`+
    (p.parents.length?`<section class="wf-material" aria-label="原合同续约来源"><h3>原合同续约来源</h3>${p.parents.map(x=>`<p>${e(x.label)}</p>${button({label:'查看原合同',open:x.id})}`).join('')}</section>`:'')+
    documentCard(p.document)+execution(p.execution)+
    (p.milestones.length?p.milestones.map(milestone).join(''):'<p class="muted">先根据合同原文建立完整履约清单，再逐项跟进。旧单事项的办理记录仍保留，不会自动生成完成依据。</p>')+
    `<details><summary>查看合同原文</summary><pre class="source">${e(p.source)}</pre></details>${p.obligationHistory.length?`<details><summary>清单与合同重开记录</summary>${history(p.obligationHistory)}</details>`:''}</section>`+
    `<aside class="wf-materials"><h3>合同与履约原件</h3>${p.sourceDocument?`<p><a href="${e(p.sourceDocument.href)}">下载合同：${e(p.sourceDocument.filename)}</a></p>`:'<p class="small muted">合同通过粘贴文本登记，原文可在左侧查看。</p>'}${p.originals.length?p.originals.map(o=>o.error?`<p class="note-block">${e(o.error)}</p>`:`<p><a href="${e(o.href)}">${e(o.filename)}</a></p><p class="small">${e(o.reason)}</p>`).join(''):'<p class="muted">还没有履约依据。上传验收、收付款或其他核准记录后，才可登记完成或解除。</p>'}</aside>`+
    (p.workflowReturn?button({label:'返回流程并刷新',action:'return_workflow',primary:true}):'');
}
const evidence=items=>`<fieldset class="emp-evidence"><legend>选择本次依据（至少一件）</legend>${items.length?items.map(o=>`<label class="check"><input type="checkbox" name="evidence" value="${e(o.id)}"><span>${e(o.label)}<small>${e(o.meta)}</small></span></label><a href="${e(o.href)}">下载核对原件</a>`).join(''):'<p>请返回清单，先上传本合同的履约依据。</p>'}</fieldset>`;
const input=(label,name,value,type='text')=>`<label>${e(label)}<input name="${name}" type="${type}" value="${e(value)}" required></label>`;
const editor=(t,kinds)=>`<fieldset class="legal-edit"><legend>履约事项</legend>${input('事项名称','title',t.title)}<label>事项类型<select name="kind">${kinds.map(([k,v])=>option(k,v,t.kind)).join('')}</select></label>${input('责任人','responsible',t.responsible)}${input('合同约定日期','due',t.due,'date')}${input('提前几天提醒','notice_days',t.notice_days,'number')}<label>人民币金额（仅收付款类）<input name="amount" type="number" value="${e(t.amount)}"></label><label>条款编号或原文位置<textarea name="source_reference" required>${e(t.source_reference)}</textarea></label></fieldset>`;
function content(c){
  switch(c.kind){
    case 'upload':return '<label>选择原件<input type="file" name="original" required></label>';
    case 'sign':return `${input('实际签署日期','signed_on',c.today,'date')}<label>签署方式<select name="method"><option value="paper">纸质签署</option><option value="electronic">电子方式签署</option></select></label>${input('我方签署人','our_signer','')}${input('对方签署人','counterparty_signer','')}<label>关联合同用印结果<select name="seal_id"><option value="">未使用印章，或本次不关联</option>${c.seals.map(o=>option(o.id,o.label,null,!o.current)).join('')}</select></label>${button({label:'先办理这份合同的用印',sealNew:c.record})}${evidence(c.evidence)}`;
    case 'evidence':return `<p>${e(c.text)}</p>${evidence(c.evidence)}`;
    case 'editors':return `<div id="legal-editors">${editor(c.terms,c.kinds)}</div>${c.plan?'<button type="button">再添加一项</button>':evidence(c.evidence)}`;
    case 'result':return `<p>${e(c.title)}</p><p class="note-block">${e(c.note)}</p>${input('实际办理日期','occurred_on',c.today,'date')}${evidence(c.evidence)}`;
    case 'reschedule':return input('再次提醒日期','reminder_due',c.due,'date');
    case 'plain':return `<p>${e(c.text)}</p>`;
    case 'renewal':return summary(c.rows)+evidence(c.evidence);
    case 'financial':return `${summary(c.rows)}<ul>${c.items.map(t=>`<li>${e(t)}</li>`).join('')}</ul>${evidence(c.evidence)}`;
  }
  throw new Error('unknown content '+c.kind);
}
function serialize(page,p){
  if(page==='legal-record')return record(p);
  if(page==='legal-source')return `<pre class="source">${e(p.source)}</pre>${p.original?`<p><a href="${e(p.original)}">下载合同原件</a></p>`:''}${back}`;
  if(page==='legal-document-form')return `<form id="legal-document-command" data-action="${e(p.action)}" data-record="${e(p.record)}" data-generation="${e(p.generation)}">`+
    (p.action==='finalize'?`<details><summary>对照完整合同正文</summary><pre class="source">${e(p.source)}</pre></details><label class="check"><input type="checkbox" name="full_document_checked" required>我已核对完整文稿及当前修订意见</label>`:
      p.action==='confirm_signed'?`<fieldset class="emp-evidence"><legend>本次签署登记使用的原件</legend>${p.candidates.map(c=>`<label class="check"><input type="checkbox" name="signed_originals" value="${e(c.id)}"><span>${e(c.filename)}</span></label><a href="${e(c.href)}">下载核对原件</a>`).join('')||'<p>没有可核对的签署原件，请先返回签署登记补齐。</p>'}</fieldset><label class="check"><input type="checkbox" name="pages_checked" required>我已逐页核对所选签署文件与当前定稿对应</label>`:
      '<p class="note-block">只撤回当前定稿。</p>')+
    `<label>本次核对说明<textarea name="note" required minlength="2" maxlength="500"></textarea></label>${confirm}<button class="primary">${e(p.label)}</button>${back}</form>`;
  if(page==='legal-command')return `<form id="legal-command" data-action="${e(p.action)}" data-item="${e(p.item)}">${content(p.content)}<label>${e(p.noteLabel)}<textarea name="note" required minlength="2" maxlength="${p.noteMax}"></textarea></label>${p.confirm?confirm:''}<button class="primary">${e(p.label)}</button>${back}</form>`;
  if(page==='legal-preview'){
    const financial=p.kind==='financial';
    return `<form id="${financial?'legal-financial-preview':'legal-renewal-preview'}" data-item="${e(p.item)}">${p.options.map(o=>`<label class="check"><input type="${financial?'checkbox':'radio'}" name="${financial?'term':'successor_id'}" value="${e(o.value)}"${o.disabled?' disabled':''}><span>${e(o.label)}${o.meta?`<small>${e(o.meta)}</small>`:''}${o.problems.map(t=>`<small>${e(t)}</small>`).join('')}</span></label>`).join('')}${p.notice?`<p>${e(p.notice)}</p>`:''}<button class="primary"${p.canSubmit?'':' disabled'}>${financial?'核对所选分期':'核对所选新合同'}</button>${back}</form>`;
  }
  throw new Error('unknown legal page '+page);
}
// A fake window.ErpReact for vm runners: every legal page renders through serialize() into paint.
function bridge(paint){return {has:page=>page.startsWith('legal-'),mount:(page,host,props)=>paint(serialize(page,props),page,props),unmount(){}};}
module.exports={serialize,bridge,escape:e};
