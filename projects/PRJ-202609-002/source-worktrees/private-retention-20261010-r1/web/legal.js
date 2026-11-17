'use strict';
const LegalUI=(()=>{
  const s={row:null,originals:[],generation:0,workflow:null,financial:{},renewal:{},parents:[],execution:null,proposal:null,renewalProposal:null,riskReview:null,revisionDiff:null,summary:null,relatedContracts:null,documentVersions:null};
  const kinds={delivery:'交付',milestone:'里程碑',payable:'应付',receivable:'应收',renewal:'续约安排',other:'其他义务'};
  const states={pending:'待办理',completed:'已完成',waived:'已登记解除'};
  const actions={plan:'建立履约清单',add:'新增履约事项',amend:'登记约定变更',complete:'登记本项完成',waive:'登记本项解除',not_renew:'登记不续约结果',reopen:'重开本项',reschedule:'调整本项提醒',upload:'上传履约依据',close:'核对并办结合同',archive:'确认归档',reopen_contract:'重开合同',back:'返回履约清单',financial_link:'确认关联财务分期',financial_unlink:'解除本项财务关联',execution_sign:'登记线下签署结果',execution_revoke:'撤回签署结果',renewal_link:'关联已签署的新合同',renewal_unlink:'解除续约关联'};
  const names={confirmed:'核对约定',added:'新增事项',amended:'约定变更',contract_reopened:'合同重开',...actions};
  const b=(action,id='')=>`<button type="button" data-legal-action="${action}" data-id="${esc(id)}">${actions[action]}</button>`;
  const base=()=>'/api/legal/records/'+s.row.id;
  const field=(label,name,value='',type='text',attrs='')=>`<label>${esc(label)}<input name="${name}" type="${type}" value="${esc(value)}" ${attrs} required></label>`;
  const terms=t=>summary([['事项类型',kinds[t.kind]],['责任人',t.responsible],['约定日期',t.due],...(t.amount?[['约定金额',t.amount+' 元']]:[]),['条款或原文位置',t.source_reference]]);
  const refs=ids=>(ids||[]).map(id=>{const o=s.originals.find(x=>x.id===id);return o&&!o.error?`<a href="${base()}/originals/${encodeURIComponent(id)}">${esc(o.filename)}</a>`:'<span class="note-block">依据需要核对</span>';}).join(' · ');
  function history(entries){return `<ol class="wf-history">${entries.map(h=>`<li>${esc(names[h.action]||'记录已更新')}${h.note?'：'+esc(h.note):''}<small>${esc(h.actor)} · ${esc(new Date(h.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))}</small>${h.before?`<details><summary>查看变更前后</summary><h4>变更前</h4>${terms(h.before)}<h4>变更后</h4>${terms(h.after)}</details>`:''}${h.previous_result?`<p>上次结果：${esc(h.previous_result)}</p>`:''}${refs(h.evidence)}</li>`).join('')}</ol>`;}
  function currentBaseSnapshot(){
    const parent=s.relatedContracts?.base_contract,reference=parent?.current_snapshot;
    return parent&&parent.reviewable!==false&&reference&&reference.id===parent.id&&parent.id===s.row?.data.base_contract_id&&Number.isInteger(reference.version)&&reference.version>=1&&typeof reference.source_sha256==='string'&&/^[a-f0-9]{64}$/i.test(reference.source_sha256)?reference:null;
  }
  function relatedContractsCard(){
    const relations=s.relatedContracts;
    if(!relations||relations.unavailable)return '<section class="wf-material" aria-label="原合同与补充协议"><h3>原合同与补充协议</h3><p class="note-block">暂时无法读取合同关联，请刷新后重新核对。</p></section>';
    const parent=relations.base_contract,children=Array.isArray(relations.supplements)?relations.supplements:[],rawHistory=Array.isArray(relations.history)?relations.history:[];
    const historyIssue=relations.history_valid===false||(relations.history!==undefined&&!Array.isArray(relations.history))||rawHistory.some(entry=>!entry||typeof entry!=='object'||Array.isArray(entry));
    const entries=historyIssue?[]:rawHistory;
    const canReview=parent&&['draft','active'].includes(s.row.data.status)&&currentBaseSnapshot();
    const canAdd=['active','completed','archived','superseded'].includes(s.row.data.status);
    return `<section class="wf-material" aria-label="原合同与补充协议"><div class="wf-step-heading"><h3>原合同与补充协议</h3><span class="status">${parent?'独立补充协议':'合同关联'}</span></div>
      ${parent?`<h4>原合同</h4><p>${esc(parent.title||'原合同')}</p><p class="${parent.current?'small muted':'note-block'}">${parent.current?'已对照当前原合同保存关联；仍请核对完整原件。':'原合同记录已变化或资料需要补齐，请对照原件重新核对关联。'}</p><div class="actions"><button type="button" data-legal-open="${esc(parent.id)}">查看原合同与原件</button></div>
        ${canReview?`<form id="legal-base-review" data-record="${esc(s.row.id)}"><label>本次关联核对说明<textarea name="note" required minlength="2" maxlength="500" placeholder="说明本次对照原合同与补充协议的核对结果"></textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">保存关联核对</button></div></form>`:parent.current?'':'<p class="small muted">当前不能保存新的关联核对，请先核对原合同资料及本协议办理状态。</p>'}
        ${s.row.data.status==='draft'?`<div class="actions"><button type="button" data-legal-review-fields="${esc(s.row.id)}">继续核对合同信息</button></div>`:''}`:''}
      ${children.length?`<h4>已登记的补充协议</h4><ul>${children.map(child=>`<li><button type="button" data-legal-open="${esc(child.id)}">${esc(child.title||'补充协议')}</button><p class="small ${child.association_current?'muted':'note-block'}">${esc(statuses[child.status]||'待核对')} · ${child.association_current?'关联已核对':'关联需要重新核对'}</p></li>`).join('')}</ul>`:'<p class="small muted">尚未为这份记录登记其他补充协议。</p>'}
      ${canAdd?`<div class="actions"><button type="button" data-legal-new-supplement="${esc(s.row.id)}">新增补充协议</button></div>`:''}
      ${historyIssue?'<p class="note-block">关联历史资料需要核对，原记录仍保留；请保留原件并检查登记记录。</p>':''}
      ${entries.length?`<details class="section-gap"><summary>查看关联核对历史</summary><ol class="wf-history">${entries.map(entry=>`<li>${esc(entry.note||'关联核对记录')}<small>${esc(entry.by||'处理人待核对')} · ${esc(new Date(entry.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))}</small><details><summary>查看核对前后的原合同资料</summary><h4>核对前</h4><p>${esc(entry.before?.fields?.title||'资料待核对')}</p><h4>核对后</h4><p>${esc(entry.after?.fields?.title||'资料待核对')}</p></details></li>`).join('')}</ol></details>`:''}
      <p class="small muted">原合同与补充协议分别保留，履约和签署结果各自登记。保存关联不代表专业核准、已签署或法律效力。</p></section>`;
  }
  function obligationSummaryCard(v){
    if(!v||v.available===false)return '<section class="wf-material" aria-label="合同履约汇总"><h3>履约汇总</h3><p class="small muted">暂时无法读取履约汇总，请刷新后逐项核对合同。</p></section>';
    const d=v.due_buckets||{},st=v.status_counts||{},a=v.amounts||{};
    return `<section class="wf-material" aria-label="合同履约汇总"><div class="wf-step-heading"><h3>履约汇总</h3><span class="status">只读</span></div>${summary([['事项总数',v.obligation_count??0],['待办理',st.pending??0],['已完成',st.completed??0],['已登记解除',st.waived??0],['逾期',d.overdue??0],['7日内到期',d.due_within_7_days??0],['30日内到期',d.due_within_30_days??0],['登记问题',v.problem_count??0],['应付约定金额',a.payable+' 元'],['应收约定金额',a.receivable+' 元']])}<p class="small muted">日期分层只针对本地登记事项；金额不是会计、税务或付款结论。请对照合同原文、签署依据和履约原件人工确认。</p></section>`;
  }
  function financialCard(i){
    const c=s.financial[i.id];if(!c||i.status==='waived')return '';
    const ids=[...new Set((i.financial_binding?.terms||[]).map(t=>t.obligation_id))];
    return `<section class="wf-material" aria-label="${esc(i.terms.title)}的实际收付款"><h4>实际收付款核对</h4>${c.amount?summary([['约定金额',i.terms.amount+' 元'],['净结算',c.net+' 元'],['未结金额',c.remaining+' 元']]):'<p>尚未关联财务分期。请先在应收应付中确认本合同往来，再回来关联。</p>'}${c.problems?.length?`<ul class="note-block">${c.problems.map(p=>`<li>${esc(p)}</li>`).join('')}</ul>`:''}${ids.map(id=>`<button type="button" data-legal-finance-open="${esc(id)}">查看关联往来</button>`).join('')}</section>`;
  }
  function renewalCard(i,editable){
    if(i.terms.kind!=='renewal')return '';
    const c=s.renewal[i.id]||{},bound=i.renewal_binding,stale=i.status==='completed'&&(!c.current||i.result?.renewal_check?.fingerprint!==c.fingerprint);
    return `<section class="wf-material" aria-label="${esc(i.terms.title)}的续约结果"><h4>续约合同核对</h4>${bound?`<p>已关联：${esc(c.title||'原关联新合同')} ${c.signed_on?'· 签署日期 '+esc(c.signed_on):''}</p><button type="button" data-legal-open="${esc(bound.successor_id)}">查看新合同</button>`:'<p>尚未关联已签署的新合同。若决定不续约，请凭核准依据登记不续约结果。</p>'}${c.problems?.length?`<ul class="note-block">${c.problems.map(p=>`<li>${esc(p)}</li>`).join('')}</ul>`:''}${stale?'<p class="note-block">原续约结果需重开后重新核对。</p>':''}<div class="actions">${editable&&i.status==='pending'?b(bound?'renewal_unlink':'renewal_link',i.id):''}</div></section>`;
  }
  function renewalParentsCard(){return s.parents.length?`<section class="wf-material" aria-label="原合同续约来源"><h3>原合同续约来源</h3>${s.parents.map(p=>`<div class="wf-material"><p>${esc(p.title)} · ${esc(p.item_title)}${p.current?'':' · 关联需要重新核对'}</p><button type="button" data-legal-open="${esc(p.id)}">查看原合同</button></div>`).join('')}</section>`:'';}
  const documentActions={finalize:'确认此稿定稿',confirm_signed:'核对已签文件',withdraw_final:'撤回当前定稿',source:'查看完整合同正文'};
  const documentButton=action=>`<button type="button" data-legal-doc-action="${action}" data-record="${esc(s.row.id)}">${documentActions[action]}</button>`;
  function documentCard(){
    const value=s.documentVersions;
    if(!value||value.unavailable)return '<section class="wf-material" aria-label="合同文稿与签署文件"><h3>文稿与签署文件</h3><p class="note-block">暂时无法读取文稿记录，请刷新后再核对；原签署登记仍保留。</p></section>';
    const final=value.finalization||{},signed=value.signed||{},proposal=value.proposal||{},entries=Array.isArray(value.history)?value.history:[];
    const labels={draft:'先核对合同信息',reviewed:'待本人定稿',finalized:'当前文稿已定稿',signed:'已核对当前签署文件',needs_review:'文稿或签署文件需重核'};
    const stages=[['核对内容与修订',s.row.data.status!=='draft','对照完整正文，处理每处变更'],['本人定稿',final.current,'明确保存当前认可的文稿'],['核对已签文件',signed.current,'对照双方实际签署的原件']];
    const next=stages.findIndex(stage=>!stage[1]);
    const problems=[...(proposal.problems||[]),...(final.problems||[]),...(signed.problems||[])];
    const historyNames={finalize:'本人确认定稿',confirm_signed:'核对签署文件',withdraw_final:'撤回定稿'};
    const displayTime=value=>{const date=new Date(value);return Number.isNaN(date.getTime())?'时间待核对':date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'});};
    return `<section class="wf-material legal-document-chain" aria-label="合同文稿与签署文件"><div class="wf-step-heading"><h3>文稿与签署文件</h3><span class="status">${s.row.data.status==='superseded'?'已被替代，仅保留历史':labels[value.stage]||'请核对文稿记录'}</span></div><ol class="legal-document-steps" aria-label="文稿办理阶段">${stages.map(([label,done,description],index)=>`<li class="${done?'is-done':''}" ${index===next?'aria-current="step"':''}><strong>${label}</strong><span>${done?'已完成本步':description}</span></li>`).join('')}</ol>
      ${[...new Set(problems)].length?`<ul class="note-block">${[...new Set(problems)].map(message=>`<li>${esc(message)}</li>`).join('')}</ul>`:''}
      ${final.record?`<p>最近定稿：${esc(final.record.actor)} · ${esc(displayTime(final.record.at))}${final.current?'':'（当前不适用，历史保留）'}</p>`:''}${signed.record?`<p>最近签署文件核对：${esc(signed.record.actor)} · ${esc(displayTime(signed.record.at))}${signed.current?'':'（需重新核对，原记录保留）'}</p>`:''}
      <div class="actions section-gap">${documentButton('source')}${value.editable&&proposal.ready&&!final.current?documentButton('finalize'):''}${value.editable&&final.current&&value.execution?.current&&!signed.current?documentButton('confirm_signed'):''}${value.editable&&final.record?documentButton('withdraw_final'):''}${value.package_available?`<a class="link-button" href="${base()}/document-versions/package">下载文稿版本材料</a>`:''}</div>
      ${value.editable&&final.current&&!value.execution?.current?'<p class="small muted">下一步：上传实际已签原件，并在下方登记双方线下签署结果，再核对已签文件。</p>':''}${value.package_available?'<p class="small muted">这里只打包文稿及签署文件，不表示履约已经办结。</p>':''}
      ${entries.length?`<details class="section-gap"><summary>查看文稿办理历史（${entries.length}）</summary><ol class="wf-history">${entries.map(entry=>`<li>${esc(historyNames[entry.action]||'文稿记录')}：${esc(entry.note)}<small>${esc(entry.actor)} · ${esc(displayTime(entry.at))}</small></li>`).join('')}</ol></details>`:''}
      <p class="small muted">定稿、实际签署、已签文件核对分别保存；本人核对不验证签名真伪、授权或法律效力，履约事项另行办理。</p></section>`;
  }
  function documentForm(action){
    const value=s.documentVersions;
    if(action==='source'){
      openDialog('完整合同正文',`<pre class="source">${esc(s.row.data.source)}</pre>${s.row.data.source_document?`<p><a href="/api/legal/documents/${encodeURIComponent(s.row.id)}/original">下载合同原件</a></p>`:''}<div class="form-footer">${b('back')}</div>`);
      return;
    }
    if(!value||value.unavailable||!value.editable){notice('这份文稿当前不能继续办理，请刷新并核对合同状态。',true);return;}
    if(action==='finalize'&&(!value.proposal?.ready||value.finalization?.current)){notice('请先核对完整文稿及修订意见，再确认定稿。',true);return;}
    if(action==='confirm_signed'&&(!value.finalization?.current||!value.execution?.current)){notice('请先确认当前定稿并登记实际签署结果。',true);return;}
    if(action==='withdraw_final'&&!value.finalization?.record){notice('当前没有可撤回的定稿。',true);return;}
    const candidates=Array.isArray(value.signed_candidates)?value.signed_candidates:[];
    const content=action==='finalize'?`<p>请对照完整原文和原件，确认这是本人认可的最终文稿。保存不会代替双方签署。</p><details><summary>对照完整合同正文</summary><pre class="source">${esc(s.row.data.source)}</pre></details><label class="check"><input type="checkbox" name="full_document_checked" required>我已核对完整文稿及当前修订意见</label>`:action==='confirm_signed'?`<p>请下载并逐页核对实际已签文件与当前定稿的对应关系；这里只保存本人的核对记录。</p><fieldset class="emp-evidence"><legend>本次签署登记使用的原件</legend>${candidates.map(original=>`<div class="wf-material"><label class="check"><input type="checkbox" name="signed_originals" value="${esc(original.id)}"><span>${esc(original.filename)}</span></label><a href="${base()}/originals/${encodeURIComponent(original.id)}">下载核对原件</a></div>`).join('')||'<p>没有可核对的签署原件，请先返回签署登记补齐。</p>'}</fieldset><label class="check"><input type="checkbox" name="pages_checked" required>我已逐页核对所选签署文件与当前定稿对应</label>`:'<p class="note-block">只撤回当前定稿。线下签署事实、已签原件和既有核对历史都不会删除；需要时重新确认定稿并核对已签文件。</p>';
    openDialog(documentActions[action],`<form id="legal-document-command" data-action="${action}" data-record="${esc(s.row.id)}" data-generation="${s.generation}">${content}<label>本次核对说明<textarea name="note" required minlength="2" maxlength="500"></textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">${documentActions[action]}</button>${b('back')}</div></form>`);
  }
  function executionCard(editable){
    const check=s.execution||{},record=check.record,history=s.row.data.execution_history||[];
    const label=record?(check.current?'线下签署事实已登记':'签署记录需要重新核对'):'尚未登记签署结果';
    return `<section class="wf-material" aria-label="线下签署结果"><div class="wf-step-heading"><h3>线下签署结果</h3><span class="status">${label}</span></div>${record?summary([['签署日期',record.signed_on],['签署方式',record.method==='paper'?'纸质签署':'电子方式签署'],['我方签署人',record.our_signer],['对方签署人',record.counterparty_signer]]):'<p>已确认合同内容，但还没有登记双方实际签署的结果。请先上传双方已签原件。</p>'}${record?`<p>签署依据：${refs(record.evidence)}</p>${record.seal_id?`<p><button type="button" data-seal-open="${esc(record.seal_id)}">查看关联用印记录</button></p>`:'<p class="small muted">本次签署未关联用印记录。</p>'}`:''}${record&&check.problems?.length?`<p class="note-block">${esc(check.problems[0])}${editable?' 请对照原件核对；有误时先撤回，再重新登记。':''}</p>`:''}<p class="small muted">此处仅保存人工核对的线下签署记录，不代替签署或验证签名真伪。</p><div class="actions">${editable?(record?b('execution_revoke'):b('execution_sign')):''}</div>${history.length?`<details class="section-gap"><summary>查看签署记录历史（${history.length}）</summary><ol class="wf-history">${history.map(h=>`<li>${h.action==='sign'?'登记签署结果':'撤回签署结果'}<small>${esc(h.actor)} · ${esc(new Date(h.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))}</small>${h.note?`<p>${esc(h.note)}</p>`:''}${h.action==='sign'?`<p>签署日期 ${esc(h.signed_on)} · 依据 ${refs(h.evidence)}${h.seal_id?` · <button type="button" data-seal-open="${esc(h.seal_id)}">查看用印</button>`:''}</p>`:`<p>撤回依据 ${refs(h.evidence)}</p>`}</li>`).join('')}</ol></details>`:''}</section>`;
  }
  function revisionCard(editable){
    editable=['draft','active'].includes(s.row.data.status);
    const diff=s.revisionDiff;
    if(!diff)return '';
    if(!diff.available)return `<section class="wf-material" aria-label="合同版本差异审阅"><h3>版本差异审阅</h3><p class="small muted">${esc(diff.reason||'暂时无法查看版本差异，请刷新页面重试。')}</p>${diff.previous?.id?`<p><button type="button" data-legal-open="${esc(diff.previous.id)}">查看上一版</button></p>`:''}</section>`;
    const reviewed=diff.reviewed||{};
    const dispositionLabels={accepted:'已核对并接受当前版本',rejected:'已退回修改',deferred:'待专业复核'};
    const status=reviewed.disposition?dispositionLabels[reviewed.disposition]:'待本人逐项核对';
    const comparison=diff.clause_comparison;
    const kind={added:'新增',removed:'删除',changed:'修改'};
    const hunk=h=>`<article class="wf-material"><div class="wf-step-heading"><h4>${kind[h.kind]||'变更'}</h4><span class="status">旧版第 ${h.old_start} 行 · 新版第 ${h.new_start} 行</span></div>${h.old_lines.length?`<pre class="diff-removed">${esc(h.old_lines.join('\n'))}${h.old_omitted?`\n…另有 ${h.old_omitted} 行未展开`:''}</pre>`:''}${h.new_lines.length?`<pre class="diff-added">${esc(h.new_lines.join('\n'))}${h.new_omitted?`\n…另有 ${h.new_omitted} 行未展开`:''}</pre>`:''}</article>`;
    const opinionLabels={accepted:'接受本项变更',rejected:'退回本项修改',deferred:'本项待复核'};
    const opinionHistory=entries=>`<ol class="wf-history">${entries.map(v=>`<li>${esc(opinionLabels[v.disposition]||'已记录')}：${esc(v.note)}<small>${esc(v.by)} · ${esc(new Date(v.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))}</small></li>`).join('')}</ol>`;
    const location=(value,label,cls)=>`<div><h5>${label}</h5>${value?`<p class="small muted">原文第 ${value.line_start}—${value.line_end} 行</p><pre class="${cls}">${esc(value.excerpt)}</pre>${value.truncated?'<p class="note-block">这里只显示节选，请打开完整原文核对。</p>':''}`:'<p class="small muted">此版本没有对应文字。</p>'}</div>`;
    const changes=comparison?.available?comparison.changes.map(change=>{
      const v=change.reviewed||{};
      return `<article class="wf-material legal-clause-change"><div class="wf-step-heading"><h4>${esc(change.label)}</h4><span class="status">${v.disposition?esc(opinionLabels[v.disposition]):'本项待核对'}</span></div><p class="small muted">${kind[change.kind]||(change.kind==='moved'?'移位':'变更')}${change.moved&&change.kind!=='moved'?' · 位置调整':''}</p><div class="legal-clause-sides">${location(change.previous,'上一版','diff-removed')}${location(change.current,'当前版','diff-added')}</div>${editable?`<form class="legal-clause-review section-gap" data-change="${esc(change.id)}" data-record="${esc(s.row.id)}" data-fingerprint="${esc(comparison.comparison_fingerprint)}"><label>本项处理<select name="disposition" required><option value="" ${v.disposition?'':'selected'} disabled>请选择本项意见</option>${Object.entries(opinionLabels).map(([k,label])=>`<option value="${k}" ${v.disposition===k?'selected':''}>${label}</option>`).join('')}</select></label><label>本项说明<textarea name="note" required minlength="2" maxlength="500">${esc(v.note||'')}</textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">保存本项意见</button></div></form>`:v.disposition?`<p>人工意见：${esc(v.note)}</p>`:''}${change.history?.length?`<details class="section-gap"><summary>查看本项意见历史（${change.history.length}）</summary>${opinionHistory(change.history)}</details>`:''}</article>`;
    }).join(''):'';
    const older=comparison?.prior_reviews?.length?`<details class="section-gap"><summary>查看旧版意见（${comparison.prior_reviews.length} 轮，不计入当前版）</summary>${comparison.prior_reviews.map(old=>Object.values(old.decisions||{}).map(v=>`<h4>${esc(v.label||'原文变更')}</h4>${opinionHistory(v.history||[])}`).join('')).join('')}</details>`:'';
    return `<section class="wf-material" aria-label="合同版本差异审阅"><div class="wf-step-heading"><h3>版本差异审阅</h3><span class="status">${status}</span></div><p class="small muted">上一版：${esc(diff.previous.stage)} · 当前版：${esc(diff.current.stage)}。接受修订不代表已签署合同。</p><p><button type="button" data-legal-open="${esc(diff.previous.id)}">查看上一版</button></p>${comparison?`<h4>逐项修订核对</h4><p>${comparison.reviewed_count||0} / ${comparison.change_count} 处已记录明确意见</p><p class="small muted">${esc(comparison.notice)}</p>${comparison.stale?'<p class="note-block">原文已变化，上次意见不计入本版；请重新逐项核对。</p>':''}${comparison.available?changes||'<p>两版正文没有检测到文字变化，请仍对照完整原件核对。</p>':`<p class="note-block">${esc(comparison.reason||'暂时无法逐项核对，请打开完整原件人工复核。')}</p>`}${older}`:'<p class="note-block">暂时无法读取逐项意见，请刷新后重新核对。</p>'}<details class="section-gap"><summary>查看逐行文字差异</summary><p class="small muted">显示 ${diff.change_count} 处文字差异${diff.truncated?'；部分内容未展示，请打开原件核对':''}。</p>${diff.hunks.length?diff.hunks.map(hunk).join(''):'<p>没有检测到逐行文字差异。</p>'}</details>${diff.historical_review?'<p class="note-block">逐项意见已更新，上次总体处理不再适用；请重新作出总体处理。</p>':''}${reviewed.disposition?`<p class="small muted">上次总体处理：${esc(dispositionLabels[reviewed.disposition]||'已记录')} · ${esc(reviewed.by||'')} · ${esc(reviewed.note||'')}</p>`:''}${editable?`<form id="legal-revision-review" class="section-gap" data-record="${esc(s.row.id)}" data-fingerprint="${esc(diff.comparison_fingerprint)}"><label>总体处理<select name="disposition" required><option value="" ${reviewed.disposition?'':'selected'} disabled>请选择总体处理结果</option><option value="accepted" ${comparison?.all_accepted?'':'disabled'} ${reviewed.disposition==='accepted'?'selected':''}>已逐项接受，接受当前版本</option><option value="rejected" ${reviewed.disposition==='rejected'?'selected':''}>退回修改</option><option value="deferred" ${reviewed.disposition==='deferred'?'selected':''}>待专业复核</option></select></label>${comparison?.all_accepted?'':'<p class="small muted">先为每处变更保存接受意见，才能总体接受；退回修改或待复核不受此限制。</p>'}<label>总体处理说明<textarea name="note" minlength="2" maxlength="500" required>${esc(reviewed.note||'')}</textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">保存总体处理</button></div></form>`:''}</section>`;
  }
  function riskCard(editable){
    const signedReview=Boolean(s.documentVersions?.signed?.record);
    editable=editable&&!signedReview;
    const review=s.riskReview;
    if(!review)return '';
    if(review.unavailable)return '<section class="wf-material" aria-label="合同条款审阅"><h3>条款审阅线索</h3><p class="small muted">暂时无法读取条款线索。请刷新页面重试，或直接对照原件人工核对。</p></section>';
    const decisions=Object.fromEntries((review.decisions||[]).map(item=>[item.check_id,item]));
    const decisionLabels={accepted:'已保留线索',rejected:'已驳回线索',deferred:'待专业复核'};
    const status=review.stale?'审阅依据已更新，需重新核对':review.status==='reviewed'?'已逐项处理':'待本人逐项处理';
    const model=review.model_status,modelLabels={processing:'处理未完成',ready:'意见待核对',failed:'未取得可核对意见',outdated:'依据已变化',dismissed:'已转人工审阅',unavailable:'记录待核对'};
    const modelControls=editable?`<div class="section-gap"><h4>智能审阅</h4><p class="small muted">可让模型结合条款含义准备意见，原文摘录和行号仍由系统核对。不会替你修改、批准或签署合同。</p>${model?`<p>本次状态：${esc(modelLabels[model.state]||'待核对')} · ${esc(model.model||'')}</p>${model.failure?`<p class="note-block">${esc(model.failure)}</p>`:''}`:''}${s.row.data.status==='active'?`<form id="legal-semantic-review" data-record="${esc(s.row.id)}" data-generation="${s.generation}"><label class="check"><input type="checkbox" name="allow_cloud" required><span>本次允许将当前合同的完整提取文本发送至硅基流动，产生模型调用。意见只作待核对资料。</span></label><button type="submit" ${model?.state==='processing'?'disabled':''}>${model?'重新生成意见（新增调用）':'生成智能审阅意见'}</button></form>`:'<p class="small muted">请先对照原件核对合同信息，再使用智能审阅。</p>'}${model&&model.state!=='dismissed'?`<form id="legal-semantic-dismiss" data-record="${esc(s.row.id)}" data-generation="${s.generation}" class="section-gap"><label>改为人工审阅的原因<textarea name="note" required minlength="2" maxlength="500"></textarea></label>${confirmCheck}<button type="submit">记录人工接管</button><p class="small muted">这不会把条款标为已核对，仍需逐项记录人工意见。处理中请求须先等待结束；上次中断的记录可经核对后接管。</p></form>`:''}</div>`:'';
    const rows=(review.checks||[]).map(item=>`<article class="wf-material"><div class="wf-step-heading"><h4>${esc(item.label)}</h4><span class="status">${item.status==='candidate'?(decisions[item.id]?esc(decisionLabels[decisions[item.id].disposition]||'已记录处理'):'待核对'):'未命中'}</span></div>${item.evidence?.length?`<p class="small">原文证据：${item.evidence.map(e=>`第 ${e.line} 行“${esc(e.quote)}”`).join('；')}</p>`:'<p class="small muted">本次文本未命中该检查词；不代表不存在问题。</p>'}<p>${esc(item.question)}</p>${item.status==='candidate'&&decisions[item.id]&&!editable?`<p class="small">人工处理说明：${esc(decisions[item.id].note)}</p>`:''}${item.status==='candidate'&&editable?`<label>处理结果<select data-risk-check="${esc(item.id)}" required><option value="" ${decisions[item.id]?'':'selected'} disabled>请选择处理结果</option><option value="rejected" ${decisions[item.id]?.disposition==='rejected'?'selected':''}>驳回此线索</option><option value="accepted" ${decisions[item.id]?.disposition==='accepted'?'selected':''}>接受并保留</option><option value="deferred" ${decisions[item.id]?.disposition==='deferred'?'selected':''}>延期专业复核</option></select></label><label>处理说明<textarea data-risk-note="${esc(item.id)}" minlength="2" maxlength="500">${esc(decisions[item.id]?.note||'')}</textarea></label>`:''}</article>`).join('');
    return `<section class="wf-material" aria-label="合同条款审阅"><div class="wf-step-heading"><h3>条款审阅线索</h3><span class="status">${status}</span></div><p class="small muted">${esc(review.data_boundary||'仅扫描本地正文并引用原文位置。')}未命中不代表没有风险，仍须阅读完整条款。</p>${signedReview?'<p class="note-block">本稿已有核对的签署文件，当前审阅只供查看。请建立新版本后继续审阅，原文、意见和签署记录保留。</p>':''}${modelControls}${rows||'<p>尚无可展示的审阅检查项。</p>'}${editable?`<form id="legal-risk-review" class="section-gap" data-record="${esc(s.row.id)}" data-generation="${s.generation}"><label>本次审阅说明<textarea name="note" minlength="2" maxlength="500" required>${esc(review.reviewed?.note||'')}</textarea></label>${confirmCheck}<div class="form-footer"><button class="primary" ${(model?model.blocked:review.stale)?'disabled':''}>保存人工处理</button></div></form>`:''}</section>`;
  }
  function signingStale(i){
    if(i.status==='pending'||!s.row.data.execution_history?.length)return false;
    const check=s.execution,record=i.result?.execution_check;
    return !check?.current||!record||record.fingerprint!==check.fingerprint||record.event!==(check.record?.event_id||check.record?.at);
  }
  function card(i,editable){
    const c=s.financial[i.id],financialStale=i.status==='completed'&&c&&(!c.settled_current||i.result?.financial_check?.fingerprint!==c.fingerprint),signatureStale=signingStale(i);
    return `<article class="legal-milestone"><div class="wf-step-heading"><h3>${esc(i.terms.title)}</h3><span class="status">${signatureStale||financialStale?'原办理结果需重新核对':i.terms.kind==='renewal'&&i.status==='waived'?'已登记不续约':states[i.status]||'待核对'}</span></div>${terms(i.terms)}<p class="small muted">提醒日期 ${esc(i.reminder_due||i.terms.due)}${i.reminder_due?'（约定日期不变）':' · 提前 '+i.terms.notice_days+' 天提醒'}</p>${signatureStale?'<p class="note-block">签署结果已变化，原办理结果需重新核对。请核对签署原件，再重开本项重新登记；已办结合同须先重开。</p>':''}${financialCard(i)}${renewalCard(i,editable)}${i.result?`<p>${esc(i.result.occurred_on)} · ${esc(i.result.actor)}：${esc(i.result.note)}</p><p>${refs(i.result.evidence)}</p>`:''}<div class="actions">${editable?(i.status==='pending'?(c?b(i.financial_binding?'financial_unlink':'financial_link',i.id):'')+b('complete',i.id)+b(i.terms.kind==='renewal'?'not_renew':'waive',i.id)+b('amend',i.id)+b('reschedule',i.id):b('reopen',i.id)):''}</div><details class="section-gap"><summary>查看本项历史</summary>${history(i.history)}</details></article>`;
  }
  async function open(id,workflow=null){
    const generation=++s.generation,[result,execution,parents,riskReview,revisionDiff,obligationSummary,relatedContracts,documentVersions]=await Promise.all([api('/api/legal/records/'+id+'/milestones'),api('/api/legal/records/'+id+'/execution'),api('/api/legal/records/'+id+'/renewal-parents'),api('/api/legal/records/'+id+'/risk-review').catch(()=>({unavailable:true})),api('/api/legal/records/'+id+'/revision-diff').catch(()=>({unavailable:true})),api('/api/legal/records/'+id+'/milestones/summary').catch(()=>({available:false})),api('/api/legal/records/'+id+'/related-contracts').catch(()=>({unavailable:true})),api('/api/legal/records/'+id+'/document-versions').catch(()=>({unavailable:true}))]);if(generation!==s.generation)return;
    s.row=result.record;s.originals=result.originals;s.workflow=workflow;s.financial=result.financial_checks||{};s.renewal=result.renewal_checks||{};s.parents=parents.items||[];s.execution=execution;s.riskReview=riskReview;s.revisionDiff=revisionDiff;s.summary=obligationSummary;s.relatedContracts=relatedContracts;s.documentVersions=documentVersions;s.proposal=null;s.renewalProposal=null;const d=s.row.data,editable=d.status==='active',items=d.obligations||[];
    const controls=editable?(items.length?b('add')+b('close'):b('plan'))+b('upload'):'';
    const end=items.length&&['completed','archived'].includes(d.status)?b('reopen_contract')+(result.problems.length?'<p class="note-block">原归档包暂不可下载。请先重开合同，逐项核对后重新归档。</p>':`<a class="link-button" href="${base()}/archive-package">下载履约归档包</a>`):'';
    openDialog(title(s.row)+' · 履约清单',`<section class="wf-case-intro"><p class="eyebrow">${esc(statuses[d.status])} · ${esc(d.fields?.party||'待核对')}</p><h3>${items.length?`${items.filter(i=>i.status!=='pending').length} / ${items.length} 项已登记结果`:'尚未拆分履约事项'}</h3><p>每次交付、付款和续约分别跟进。先核对原件，再记录实际办理结果。</p></section>${obligationSummaryCard(obligationSummary)}<div class="actions">${controls}${d.status==='completed'&&!result.problems.length?b('archive'):''}${end}</div>${result.problems.length?`<details class="section-gap"><summary>还有 ${result.problems.length} 项需要核对</summary><ul>${result.problems.map(p=>`<li>${esc(p)}</li>`).join('')}</ul></details>`:''}<p class="small muted section-gap">付款、签署、续约或解除仍须线下办理和核准；这里保存经你核对的记录与依据，不代作法律判断。</p><div class="wf-case-grid"><section aria-label="逐项履约">${relatedContractsCard()}${revisionCard(editable)}${riskCard(editable)}${renewalParentsCard()}${documentCard()}${executionCard(editable)}${items.map(i=>card(i,editable)).join('')||'<p class="muted">先根据合同原文建立完整履约清单，再逐项跟进。旧单事项的办理记录仍保留，不会自动生成完成依据。</p>'}<details class="section-gap"><summary>查看合同原文</summary><pre class="source">${esc(d.source)}</pre></details>${d.obligation_history?.length?`<details class="section-gap"><summary>清单与合同重开记录</summary>${history(d.obligation_history)}</details>`:''}</section><aside class="wf-materials"><h3>合同与履约原件</h3>${d.source_document?`<p><a href="/api/legal/documents/${encodeURIComponent(s.row.id)}/original">下载合同：${esc(d.source_document.filename)}</a></p>`:'<p class="small muted">合同通过粘贴文本登记，原文可在左侧查看。</p>'}${s.originals.map(o=>o.error?`<p class="note-block">${esc(o.error)}</p>`:`<div class="wf-material"><p><a href="${base()}/originals/${encodeURIComponent(o.id)}">${esc(o.filename)}</a></p><p class="small">${esc(o.reason)}</p></div>`).join('')||'<p class="muted">还没有履约依据。上传验收、收付款或其他核准记录后，才可登记完成或解除。</p>'}</aside></div>`);
    if(s.workflow)$('#dialog-body').insertAdjacentHTML('beforeend','<div class="form-footer"><button type="button" class="primary" data-legal-action="return_workflow">返回流程并刷新</button></div>');
  }
  function editor(t={}){return `<fieldset class="legal-edit"><legend>履约事项</legend><div class="field-grid">${field('事项名称','title',t.title||'','text','minlength="2" maxlength="200"')}<label>事项类型<select name="kind" aria-label="事项类型">${Object.entries(kinds).map(([k,v])=>`<option value="${k}"${t.kind===k?' selected':''}>${v}</option>`).join('')}</select></label>${field('责任人','responsible',t.responsible||'','text','minlength="2" maxlength="100"')}${field('合同约定日期','due',t.due||'','date')}${field('提前几天提醒','notice_days',t.notice_days??7,'number','min="0" max="90" step="1"')}<label>人民币金额（仅收付款类）<input name="amount" type="number" step="0.01" min="0.01" value="${esc(t.amount||'')}"></label></div><label>条款编号或原文位置<textarea name="source_reference" required minlength="2" maxlength="1000">${esc(t.source_reference||'')}</textarea></label></fieldset>`;}
  function evidence(){return `<fieldset class="emp-evidence"><legend>选择本次依据（至少一件）</legend>${s.originals.filter(o=>!o.error).map((o,n)=>`<div class="wf-material"><label class="check"><input type="checkbox" name="evidence" value="${esc(o.id)}"><span>第 ${n+1} 件 · ${esc(o.filename)}<small>${esc(o.reason)} · ${esc(new Date(o.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))}</small></span></label><a href="${base()}/originals/${encodeURIComponent(o.id)}">下载核对原件</a></div>`).join('')||'<p>请返回清单，先上传本合同的履约依据。</p>'}</fieldset>`;}
  async function financialForm(id){
    const reply=await api(base()+'/obligations/'+id+'/financial-options');
    s.options=reply.items;s.proposal=null;
    openDialog('选择合同对应的财务分期',`<form id="legal-financial-preview" data-item="${esc(id)}"><p>只显示本合同已确认的同方向往来。可选择多期，合计金额与最后到期日须符合本项约定。</p><fieldset class="emp-evidence"><legend>选择对应分期</legend>${reply.items.map((v,n)=>`<label class="check"><input type="checkbox" name="term" value="${n}" ${v.problems.length?'disabled':''}><span>${esc(v.title)} · ${esc(v.term.title)}<small>${esc(v.code)} · 到期 ${esc(v.term.due)} · 应结 ${esc(v.term.amount)} 元 · 净结算 ${esc(v.term.net)} 元</small>${v.problems.map(p=>`<small>${esc(p)}</small>`).join('')}</span></label>`).join('')||'<p>没有可关联的分期。请先在应收应付中以本合同为依据建立并确认往来。</p>'}</fieldset>${reply.notice?`<p>${esc(reply.notice)}</p>`:''}<div class="form-footer"><button class="primary" ${reply.items.some(v=>!v.problems.length)?'':'disabled'}>核对所选分期</button>${b('back')}</div></form>`);
  }
  async function renewalForm(id){
    const reply=await api(base()+'/obligations/'+id+'/renewal-options');
    s.renewalProposal=null;
    openDialog('选择已签署的新合同',`<form id="legal-renewal-preview" data-item="${esc(id)}"><p>续约是一份独立的新合同，不是替换旧合同版本。请先在合同清单登记新合同，并核对双方签署原件。</p><fieldset class="emp-evidence"><legend>同一对方主体的合同</legend>${reply.items.map(v=>`<label class="check"><input type="radio" name="successor_id" value="${esc(v.id)}" ${v.problems.length?'disabled':''}><span>${esc(v.title)}${v.signed_on?' · 签署于 '+esc(v.signed_on):''}${v.problems.map(p=>`<small>${esc(p)}</small>`).join('')}</span></label>`).join('')||'<p>还没有可关联的新合同。请先返回合同清单登记并核对签署原件。</p>'}</fieldset>${reply.notice?`<p>${esc(reply.notice)}</p>`:''}<div class="form-footer"><button class="primary" ${reply.items.some(v=>!v.problems.length)?'':'disabled'}>核对所选新合同</button>${b('back')}</div></form>`);
  }
  async function form(action,id){
    const item=(s.row.data.obligations||[]).find(i=>i.id===id);let content='';
    if(action==='upload')content='<p>支持普通文档、文本、图片与 PDF；每件不超过 8 MB，仅在中心主机保留。</p><label>选择原件<input type="file" name="original" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg" required></label>';
    else if(action==='execution_sign'){
      const options=await api('/api/admin/seals/options?contract_id='+encodeURIComponent(s.row.id));
      content=`<p>请先取得双方签署后的合同原件，并核对签署日期与签署人。若本合同实际使用了公司印章，请选择已登记完成的对应用印记录。</p><div class="field-grid">${field('实际签署日期','signed_on',today(),'date',`max="${today()}"`)}<label>签署方式<select name="method"><option value="paper">纸质签署</option><option value="electronic">电子方式签署</option></select></label>${field('我方签署人','our_signer','','text','minlength="2" maxlength="120"')}${field('对方签署人','counterparty_signer','','text','minlength="2" maxlength="120"')}</div><label>关联合同用印结果<select name="seal_id"><option value="">未使用印章，或本次不关联</option>${options.items.map(o=>`<option value="${esc(o.id)}" ${o.current?'':'disabled'}>${esc(o.title)} · ${esc(o.code)}${o.current?' · 已核对':' · 需重新核对'}</option>`).join('')}</select></label><p><button type="button" data-seal-new="${esc(s.row.id)}">先办理这份合同的用印</button></p>${evidence()}`;
    }
    else if(action==='execution_revoke')content='<p>撤回后，原签署记录和附件仍保留在历史中；需要重新登记才能显示新的已核对结果。</p>'+evidence();
    else if(action==='renewal_unlink')content='<p>只解除本项与新合同的关联；新合同、签署原件和旧关联记录都不会删除。</p>'+evidence();
    else if(['plan','add','amend'].includes(action))content=`${action==='plan'?'<p>请对照整份合同列齐安排；确认后新增或变更须保留依据。</p>':''}<div id="legal-editors">${editor(item?.terms||{title:action==='plan'?s.row.data.fields.obligation:'',due:s.row.data.fields.due})}</div>${action==='plan'?'<button type="button" data-legal-add-line>再添加一项</button>':evidence()}`;
    else if(['complete','waive','not_renew'].includes(action))content=`<p>${esc(item.terms.title)}</p><p class="note-block">${action==='waive'?'只登记已取得核准和依据的解除结果，不由系统认定义务消灭。':action==='not_renew'?'请核对不续约决定及通知依据；只记录人工核准的结果。':item.terms.kind==='renewal'?'登记续约完成前，须关联已签署的新合同。':'仅登记已经发生的结果，计划付款不能记为实际完成。'}</p>${field('实际办理日期','occurred_on',today(),'date',`max="${today()}"`)}${evidence()}`;
    else if(action==='financial_unlink')content='<p>只解除与本项履约的关联，不删除往来、实际资金或旧办理记录。重新关联后还须核对金额。</p>'+evidence();
    else if(action==='reschedule')content=`<p>只改变跟进提醒，不改变合同约定日期。</p>${field('再次提醒日期','reminder_due',item.reminder_due||item.terms.due,'date')}`;
    else content=`<p>${action==='reopen'||action==='reopen_contract'?'原结果和附件继续保留，重开后重新办理。':'请核对每项结果及原件；未办结事项会阻止保存。'}</p>`;
    openDialog(actions[action],`<form id="legal-command" data-action="${action}" data-item="${esc(id||'')}">${content}<label>${action==='upload'?'上传说明':'办理说明或原因'}<textarea name="note" required minlength="2" maxlength="${['close','archive','reopen_contract','renewal_unlink','financial_unlink'].includes(action)?500:1000}"></textarea></label>${action==='upload'?'':confirmCheck}<div class="form-footer"><button class="primary">${actions[action]}</button>${b('back')}</div></form>`);
  }
  function readItem(el){const v=Object.fromEntries([...el.querySelectorAll('input,select,textarea')].map(e=>[e.name,e.value]));v.notice_days=Number(v.notice_days);v.amount=v.amount||null;if(['payable','receivable'].includes(v.kind)!==Boolean(v.amount))throw new Error('收付款事项请填写人民币金额，其他事项请留空金额。');return v;}
  document.addEventListener('click',async event=>{
    const btn=event.target.closest('[data-legal-action],[data-legal-open],[data-legal-add-line],[data-legal-finance-open],[data-legal-new-supplement],[data-legal-review-fields],[data-legal-doc-action]');if(!btn)return;btn.disabled=true;
    try{if(btn.hasAttribute('data-legal-doc-action')){if(btn.dataset.record!==s.row?.id)throw new Error('合同已切换，请重新打开对应文稿。');documentForm(btn.dataset.legalDocAction);}
      else if(btn.hasAttribute('data-legal-open'))await open(btn.dataset.legalOpen);
      else if(btn.hasAttribute('data-legal-new-supplement')){if(btn.dataset.legalNewSupplement!==s.row?.id||!['active','completed','archived','superseded'].includes(s.row.data.status))throw new Error('请重新打开已确认的原合同，再登记补充协议。');newForm('legal',s.row,'supplement');}
      else if(btn.hasAttribute('data-legal-review-fields')){if(btn.dataset.legalReviewFields!==s.row?.id||s.row.data.status!=='draft')throw new Error('请重新打开待核对的补充协议。');const id=s.row.id,generation=s.generation;await refresh();if(s.row?.id===id&&s.generation===generation)showDetail('legal',id);}
      else if(btn.hasAttribute('data-legal-add-line')){if(document.querySelectorAll('.legal-edit').length>=100)throw new Error('清单最多一百项。');$('#legal-editors').insertAdjacentHTML('beforeend',editor());delete $('#legal-command')._key;}
      else if(btn.dataset.legalAction==='return_workflow'){const origin=s.workflow;await WorkflowUI.openFromReminder(origin.domain,origin.id);}
      else if(btn.hasAttribute('data-legal-finance-open'))await ObligationUI.openFromReminder(btn.dataset.legalFinanceOpen,false,{id:s.row.id,workflow:s.workflow});
      else if(btn.dataset.legalAction==='financial_link')await financialForm(btn.dataset.id);
      else if(btn.dataset.legalAction==='renewal_link')await renewalForm(btn.dataset.id);
      else if(btn.dataset.legalAction==='back')await open(s.row.id,s.workflow);else await form(btn.dataset.legalAction,btn.dataset.id);
    }catch(error){notice(error.message,true);}finally{if(btn.isConnected)btn.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    if(['legal-semantic-review','legal-semantic-dismiss'].includes(event.target.id)){
      event.preventDefault();const f=event.target,btn=event.submitter;if(btn)btn.disabled=true;
      try{
        if(f.dataset.record!==s.row?.id||Number(f.dataset.generation)!==s.generation){notice('合同已切换，请重新打开当前版本核对。',true);return;}
        const generate=f.id==='legal-semantic-review',payload={version:s.row.version};
        if(generate){
          if(!f.querySelector('[name="allow_cloud"]')?.checked){notice('请明确允许本次合同文本发送至硅基流动。',true);return;}
          Object.assign(payload,{source_sha256:s.row.data.source_sha256,allow_cloud:true});
        }else{
          const note=f.elements.note.value.trim();
          if(!f.querySelector('[name="confirmed"]')?.checked||note.length<2||note.length>500){notice('请确认本次人工接管，并填写2至500字的原因。',true);return;}
          Object.assign(payload,{confirmed:true,note});
        }
        const id=s.row.id,generation=s.generation,workflow=s.workflow,signature=JSON.stringify(payload);
        if(f._payload!==signature){f._payload=signature;f._key=crypto.randomUUID();}
        const saved=await api('/api/legal/records/'+encodeURIComponent(id)+'/semantic-review'+(generate?'':'/dismiss'),{...payload,key:f._key});
        if(s.row?.id===id&&s.generation===generation){
          await refresh();
          if(s.row?.id===id&&s.generation===generation){
            await open(id,workflow);
            notice(generate?(saved.data?.semantic_review?.state==='ready'?'模型意见已保存为待核对资料，请逐项记录人工处理。':'本次请求记录已保存，请核对结果或转为人工审阅。'):'人工接管原因已保存，请继续逐项核对条款。');
          }
        }
      }catch(error){notice('审阅请求未能完成，请刷新后核对已保存的请求记录；不要直接重复发起新调用。',true);}finally{if(btn?.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.id==='legal-document-command'){
      event.preventDefault();const f=event.target,btn=event.submitter;if(btn)btn.disabled=true;
      try{
        const value=s.documentVersions,action=f.dataset.action;
        if(f.dataset.record!==s.row?.id||Number(f.dataset.generation)!==s.generation){notice('合同已切换或刷新，请重新打开当前文稿核对。',true);return;}
        if(!value?.editable||value.unavailable||!['finalize','confirm_signed','withdraw_final'].includes(action)){notice('此稿当前不能继续办理，请刷新后核对合同状态。',true);return;}
        if(!f.querySelector('[name="confirmed"]')?.checked){notice('请先确认已对照原件核对本次操作。',true);return;}
        const note=f.elements.note.value.trim();if(note.length<2||note.length>500){notice('请填写2至500字的核对说明。',true);return;}
        const payload={version:s.row.version,confirmed:true,note};
        if(action==='finalize'){
          if(!value.proposal?.ready||!f.querySelector('[name="full_document_checked"]')?.checked){notice('请先对照完整文稿和当前修订意见核对，再确认定稿。',true);return;}
          Object.assign(payload,{full_document_checked:true,source_sha256:value.proposal.source_sha256,review_fingerprint:value.proposal.review_fingerprint});
        }else if(action==='confirm_signed'){
          const refs=[...f.querySelectorAll('[name="signed_originals"]:checked')].map(input=>input.value),allowed=new Set((value.signed_candidates||[]).map(item=>item.id));
          if(!value.finalization?.current||!value.execution?.current||!refs.length||new Set(refs).size!==refs.length||refs.some(id=>!allowed.has(id))||!f.querySelector('[name="pages_checked"]')?.checked){notice('请先确认定稿和签署登记，选择本次签署原件，并逐页核对。',true);return;}
          Object.assign(payload,{pages_checked:true,finalization_id:value.finalization.record.id,signing_event_id:value.execution.record.event_id||value.execution.record.at,signed_originals:refs});
        }else if(!value.finalization?.record){notice('当前没有可撤回的定稿，请刷新核对。',true);return;}
        const id=s.row.id,generation=s.generation,workflow=s.workflow,signature=JSON.stringify(payload);
        if(f._payload!==signature){f._key=crypto.randomUUID();f._payload=signature;}
        await api('/api/legal/records/'+encodeURIComponent(id)+'/document-versions/'+({finalize:'finalize',confirm_signed:'confirm-signed',withdraw_final:'withdraw-final'}[action]),{...payload,key:f._key});
        if(s.row?.id===id&&s.generation===generation){await refresh();if(s.row?.id===id&&s.generation===generation){await open(id,workflow);notice(action==='finalize'?'当前文稿已定稿，实际签署仍需另行办理。':action==='confirm_signed'?'已签文件核对已保存，履约事项请继续逐项办理。':'当前定稿已撤回，签署事实和原件历史仍保留。');}}
      }catch(error){notice('文稿记录未能完成保存，请刷新后核对是否已保存，再继续处理。',true);}finally{if(btn?.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.id==='legal-base-review'){
      event.preventDefault();const f=event.target,btn=event.submitter;if(btn)btn.disabled=true;
      try{
        if(f.dataset.record!==s.row?.id){notice('合同已切换，请重新打开对应协议核对。',true);return;}
        if(!['draft','active'].includes(s.row.data.status)){notice('本协议当前只供查看，请按办理流程核对状态。',true);return;}
        if(!f.querySelector('[name="confirmed"]')?.checked){notice('请先确认已对照原合同与补充协议核对。',true);return;}
        const note=f.elements.note.value.trim(),reference=currentBaseSnapshot();
        if(note.length<2||note.length>500){notice('请填写2至500字的关联核对说明。',true);return;}
        if(!reference){notice('原合同资料需要补齐，请刷新并核对原合同后重试。',true);return;}
        const id=s.row.id,generation=s.generation,workflow=s.workflow;
        const payload={version:s.row.version,base_version:reference.version,base_source_sha256:reference.source_sha256,confirmed:true,note},signature=JSON.stringify(payload);
        if(f._payload!==signature){f._key=crypto.randomUUID();f._payload=signature;}
        await api('/api/legal/records/'+encodeURIComponent(id)+'/base-contract/review',{...payload,key:f._key});
        if(s.row?.id===id&&s.generation===generation){await refresh();if(s.row?.id===id&&s.generation===generation){await open(id,workflow);notice('关联核对已保存，原合同与补充协议各自的办理记录保持。');}}
      }catch(error){notice('关联核对未能完成保存，请刷新后核对是否已保存，再继续处理。',true);}finally{if(btn?.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.classList?.contains('legal-clause-review')||event.target.id==='legal-revision-review'){
      event.preventDefault();const f=event.target,btn=event.submitter,individual=f.classList?.contains('legal-clause-review');if(btn)btn.disabled=true;
      try{
        if(f.dataset.record!==s.row?.id){notice('合同已切换，请刷新后重新打开对应合同核对。',true);return;}
        if(!f.querySelector('[name="confirmed"]')?.checked){notice('请先确认已对照原文核对本次意见。',true);return;}
        const disposition=f.elements.disposition.value,note=f.elements.note.value.trim();
        if(!['accepted','rejected','deferred'].includes(disposition)){notice('请选择本次处理结果。',true);return;}
        if(note.length<2||note.length>500){notice('请填写2至500字的核对说明。',true);return;}
        if(!individual&&disposition==='accepted'&&!s.revisionDiff?.clause_comparison?.all_accepted){notice('请先逐项保存接受意见，再作出总体处理。',true);return;}
        const id=s.row.id,generation=s.generation,workflow=s.workflow;
        const payload={version:s.row.version,confirmed:true,comparison_fingerprint:f.dataset.fingerprint,disposition,note},signature=JSON.stringify(payload);
        if(f._payload!==signature){f._key=crypto.randomUUID();f._payload=signature;}
        const path='/api/legal/records/'+encodeURIComponent(id)+'/revision-diff/'+(individual?'clauses/'+encodeURIComponent(f.dataset.change)+'/review':'review');
        await api(path,{...payload,key:f._key});
        if(s.row?.id===id&&s.generation===generation)await open(id,workflow);
        notice(individual?'本项意见已保存。':'总体处理已保存；签署仍须按实际办理结果登记。');
      }catch(error){notice('意见未能完成保存，请刷新后核对是否已保存，再继续处理。',true);}finally{if(btn?.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.id==='legal-risk-review'){
      event.preventDefault();const f=event.target,btn=event.submitter;btn.disabled=true;
      try{
        if(f.dataset.record!==s.row?.id||Number(f.dataset.generation)!==s.generation)throw new Error('合同已切换或刷新，请重新打开当前版本核对。');
        if(s.riskReview?.unavailable||s.riskReview?.model_status?.blocked)throw new Error('模型意见尚未就绪或依据已变化，请先处理请求记录。');
        if(!f.querySelector('[name="confirmed"]')?.checked)throw new Error('请先确认已逐项核对审阅线索。');
        const riskSection=f.closest('section[aria-label="合同条款审阅"]');
        const selects=[...riskSection.querySelectorAll('select[data-risk-check]')];
        if(selects.length!==s.riskReview.candidate_count)throw new Error('审阅线索已变化，请刷新后重新核对。');
        const decisions=selects.map(select=>({check_id:select.dataset.riskCheck,disposition:select.value,note:riskSection.querySelector(`textarea[data-risk-note="${CSS.escape(select.dataset.riskCheck)}"]`)?.value.trim()||''}));
        if(decisions.some(item=>!item.disposition||item.note.length<2))throw new Error('请为每条待核对线索选择处理结果，并填写处理说明。');
        const id=s.row.id,generation=s.generation,workflow=s.workflow,payload={version:s.row.version,confirmed:true,note:f.elements.note.value,decisions},signature=JSON.stringify(payload);
        if(f._payload!==signature){f._payload=signature;f._key=crypto.randomUUID();}
        await api('/api/legal/records/'+encodeURIComponent(id)+'/risk-review',{...payload,key:f._key});
        if(s.row?.id===id&&s.generation===generation){await open(id,workflow);notice('条款审阅处理已保存；请继续按原件和专业意见核对。');}
      }catch(error){notice(error.message,true);}finally{if(btn.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.id==='legal-renewal-preview'){
      event.preventDefault();const f=event.target,btn=event.submitter;btn.disabled=true;
      try{
        const successor_id=new FormData(f).get('successor_id');
        if(!successor_id)throw new Error('请选择已核对签署结果的新合同。');
        const check=await api(base()+'/obligations/'+f.dataset.item+'/renewal-preview',{successor_id});
        if(check.problems.length)throw new Error(check.problems[0]);
        s.renewalProposal={item:f.dataset.item,successor_id,source_fingerprint:check.fingerprint};
        openDialog('确认续约合同关联',`<form id="legal-command" data-action="renewal_link" data-item="${esc(f.dataset.item)}">${summary([['新合同',check.title],['对方主体',check.party],['实际签署日期',check.signed_on]])}<p>此操作只建立旧合同续约事项与新合同的核对关系，不替你签署合同，也不改变两份合同的状态。</p>${evidence()}<label>关联说明<textarea name="note" required minlength="2" maxlength="500"></textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">确认关联新合同</button>${b('back')}</div></form>`);
      }catch(error){notice(error.message,true);}finally{if(btn.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.id==='legal-financial-preview'){
      event.preventDefault();const f=event.target,btn=event.submitter;btn.disabled=true;
      try{
        const selected=new FormData(f).getAll('term').map(n=>s.options[Number(n)]),terms=selected.map(v=>({obligation_id:v.obligation_id,term_key:v.term_key}));
        if(!terms.length)throw new Error('请至少选择一个对应分期。');
        const check=await api(base()+'/obligations/'+f.dataset.item+'/financial-preview',{terms});
        if(check.problems.length)throw new Error(check.problems[0]);
        s.proposal={terms,source_fingerprint:check.fingerprint,item:f.dataset.item};
        openDialog('确认合同与财务分期',`<form id="legal-command" data-action="financial_link" data-item="${esc(f.dataset.item)}">${summary([['约定金额',check.amount+' 元'],['实际净结算',check.net+' 元'],['未结金额',check.remaining+' 元']])}<ul>${selected.map(v=>`<li>${esc(v.code)} · ${esc(v.term.title)} · ${esc(v.term.amount)} 元 · ${esc(v.term.due)}</li>`).join('')}</ul><p>关联只建立核对关系，不会发起转账。尚有未结金额时，仍可关联并继续跟进。</p>${evidence()}<label>关联说明<textarea name="note" required minlength="2" maxlength="500"></textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">确认关联财务分期</button>${b('back')}</div></form>`);
      }catch(error){notice(error.message,true);}finally{if(btn.isConnected)btn.disabled=false;}
      return;
    }
    const f=event.target;if(f.id!=='legal-command')return;event.preventDefault();const btn=event.submitter;btn.disabled=true;
    const data=new FormData(f),action=f.dataset.action,key=f._key||(f._key=crypto.randomUUID()),common={key,version:s.row.version},note=data.get('note');
    try{
      if(['add','amend','complete','waive','not_renew','financial_link','financial_unlink','renewal_link','renewal_unlink','execution_sign','execution_revoke'].includes(action)&&!data.getAll('evidence').length)throw new Error('请选择至少一件本次依据；没有原件时，请返回履约清单先上传。');
      if(action==='upload'){
        const file=data.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的原件。');
        const response=await fetch(base()+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':key,'X-Record-Version':String(s.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(note)},body:file});
        const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'原件未保存，请核对文件后重试。');
      }else if(action==='plan')await api(base()+'/plan',{...common,confirmed:data.has('confirmed'),reason:note,items:[...f.querySelectorAll('.legal-edit')].map(readItem)});
      else if(['execution_sign','execution_revoke'].includes(action))await api(base()+'/execution/'+(action==='execution_sign'?'sign':'revoke'),{...common,confirmed:data.has('confirmed'),note,evidence:data.getAll('evidence'),...(action==='execution_sign'?{signed_on:data.get('signed_on'),method:data.get('method'),our_signer:data.get('our_signer'),counterparty_signer:data.get('counterparty_signer'),seal_id:data.get('seal_id')||null}:{})});
      else if(['financial_link','financial_unlink'].includes(action)){
        if(action==='financial_link'&&s.proposal?.item!==f.dataset.item)throw new Error('请重新选择并核对财务分期。');
        await api(base()+'/obligations/'+f.dataset.item+'/'+action.replace('_','-'),{...common,confirmed:data.has('confirmed'),note,evidence:data.getAll('evidence'),...(action==='financial_link'?{terms:s.proposal.terms,source_fingerprint:s.proposal.source_fingerprint}:{})});
      }
      else if(['renewal_link','renewal_unlink'].includes(action)){
        if(action==='renewal_link'&&s.renewalProposal?.item!==f.dataset.item)throw new Error('请重新选择并核对新合同。');
        await api(base()+'/obligations/'+f.dataset.item+'/'+action.replace('_','-'),{...common,confirmed:data.has('confirmed'),note,evidence:data.getAll('evidence'),...(action==='renewal_link'?{successor_id:s.renewalProposal.successor_id,source_fingerprint:s.renewalProposal.source_fingerprint}:{})});
      }
      else if(['amend','add'].includes(action))await api(base()+'/obligations'+(action==='amend'?'/'+f.dataset.item+'/amend':''),{...common,confirmed:data.has('confirmed'),reason:note,item:readItem(f.querySelector('.legal-edit')),evidence:data.getAll('evidence')});
      else if(['close','archive','reopen_contract'].includes(action))await api(base()+'/'+({close:'complete',archive:'archive',reopen_contract:'reopen'}[action]),{...common,confirmed:data.has('confirmed'),note});
      else await api(base()+'/obligations/'+f.dataset.item+'/action',{...common,confirmed:data.has('confirmed'),note,action,evidence:data.getAll('evidence'),occurred_on:data.get('occurred_on')||null,reminder_due:data.get('reminder_due')||null,financial_fingerprint:action==='complete'?(s.financial[f.dataset.item]?.fingerprint||null):null,renewal_fingerprint:action==='complete'?(s.renewal[f.dataset.item]?.fingerprint||null):null});
      const id=s.row.id;await refresh();await open(id,s.workflow);notice(action==='upload'?'履约依据已保存。':action==='execution_sign'?'签署结果已登记，请继续核对履约事项。':action==='execution_revoke'?'签署结果已撤回，原记录仍保留。':action==='renewal_link'?'续约合同已关联，请继续核对办理结果。':action==='renewal_unlink'?'续约关联已解除，旧记录仍保留。':'履约记录已保存。');
    }catch(error){notice(error.message,true);}finally{if(btn.isConnected)btn.disabled=false;}
  });
  document.addEventListener('input',event=>{
    const command=event.target.closest('#legal-command,#legal-revision-review');
    if(command)delete command._key;
    if(event.target.closest('section[aria-label="合同条款审阅"]')){
      const riskForm=document.querySelector('#legal-risk-review');if(riskForm)delete riskForm._key;
    }
  });
  async function openFromReminder(id,workflow=null){state.page='legal';await refresh();await open(id,workflow);}
  return {open,openFromReminder};
})();
