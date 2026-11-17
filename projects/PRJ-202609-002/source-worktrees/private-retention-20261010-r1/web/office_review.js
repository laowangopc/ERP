'use strict';
window.OfficeReviewUI=(()=>{
  const {input,textarea,table,cell,baseFields}=OfficeUI.controls;
  let epoch=0,detail=null,sources=new Map(),query='',cursor='',sourceKind='receipt';
  const names={'review-duplicates':'核对跨单费用',link:'关联发票或已授权合同',unlink:'解除错误依据关联'};
  function scope(){const n=epoch,csrf=state.csrf,nav=state.navigationGeneration,gen=state.dialogGeneration;return ()=>n===epoch&&csrf===state.csrf&&nav===state.navigationGeneration&&gen===state.dialogGeneration&&state.page==='office'&&state.dialogOwner==='office-review'&&$('#detail').open;}
  const base=()=>'/api/erp/office/'+detail.summary.kind+'/'+encodeURIComponent(detail.summary.id);
  function related(candidate){
    const original=candidate.other_can_open?(candidate.basis?.other_originals||[]).map(file=>`<a target="_blank" rel="noopener" href="/api/erp/office/reimbursement/${encodeURIComponent(candidate.other_claim_id)}/originals/${encodeURIComponent(file.id)}">${esc(file.filename)}</a>`).join(' · '):'';
    const own=candidate.basis?.own?.line||{},other=candidate.other_can_open?candidate.basis?.other?.line:null;
    return `<p>本单：${esc(own.category||candidate.line_key)} · ${esc(own.merchant||'')} · ${esc(own.expense_on||'')} · ${esc(own.amount||'')} 元</p>
      <p>关联申请：${esc(candidate.other_code||'其他申请')} · 对应占用：${esc(candidate.other_amount||'请由审批人核对')}</p>
      ${other?`<p>对应事项：${esc(other.category+' · '+other.merchant+' · '+other.expense_on+' · '+other.description)}</p>`:'<p class="muted">对应申请的详细资料不在本人可查看范围，请先由审批人协助核实；这里保留重复关系。</p>'}
      ${original?'<p>可查看的关联原件：'+original+'</p>':''}`;
  }
  function conflictsHTML(current){
    const check=current.duplicate_check;if(!check)return '';
    const candidates=check.candidates||[],review=check.current_review;
    const rows=candidates.map(candidate=>`<tr>${cell(candidate.basis?.own?.line?.description||candidate.line_key)}${cell(candidate.other_code||'其他申请')}${cell(candidate.classification==='same_source_split'?'同一费用来源，须核对拆分':'疑似同一费用，须对照原件')}${cell(String(candidate.other_amount||'待核对'))}<td>${candidate.other_can_open?`<button data-office-review="other" data-id="${esc(candidate.other_claim_id)}">查看原申请</button>`:'请由有权查看原申请的人员协助核对'}</td></tr>`);
    return `<h3>跨报销单费用核对</h3><p>${candidates.length?review?'当前候选已有具名核对意见，仍须独立审批。':'发现跨单候选，请对照原始费用来源逐项核对。':'当前未发现本规则下的跨单候选，提交和审批仍会重新检查。'}</p>
      ${(check.warnings||[]).map(message=>`<p class="note-block">${esc(message)}</p>`).join('')}${candidates.length?table(['本单明细','关联申请','核对事项','对应占用（元）','原记录'],rows):''}
      ${review?`<p>核对人：${esc(review.actor_identity?.display_name||review.actor)} · ${esc(review.occurred_on)} · ${esc(review.note)}</p>`:''}`;
  }
  function referencesHTML(current){
    const p=current.purchase?.data.procurement;if(!p)return '';
    const checks=new Map((current.reference_checks||[]).map(item=>[item.id,item]));
    return `<h3>采购发票与合同关联</h3>${table(['来源','对方','本单分配（元）','当前依据','处理记录'],(p.references||[]).map(link=>{
      const source=link.source,check=checks.get(link.id);
      return `<tr>${cell((source.kind==='receipt'?'发票':'合同')+' · '+source.label)}${cell(source.party)}${cell(link.allocated_amount)}${cell(link.status==='removed'?'已解除，不计入当前分配':check?.reason||'关联仍占用来源额度，以财务核对为准')}<td>${source.kind==='receipt'?`<button data-office-receipt="open" data-id="${esc(source.id)}">核对原票与处理过程</button>`:''}${esc(' · '+(link.actor_identity?.display_name||link.actor)+' · '+link.occurred_on)}${link.removal?'<p>解除：'+esc((link.removal.actor_identity?.display_name||link.removal.actor)+' · '+link.removal.occurred_on+' · '+link.removal.note)+'</p>':''}</td></tr>`;
    }))}<p class="muted">合同由管理员提供给本采购；撤销后不能新增关联和查阅原文与原件，已经登记的采购依据仍保留。</p>`;
  }
  async function openAction(current,action){
    epoch++;detail=current;sources=new Map();query='';cursor='';sourceKind='receipt';
    if(action==='review-duplicates'){
      const candidates=detail.duplicate_check?.candidates||[];
      if(!candidates.length)throw new Error('当前没有跨单核对候选，请刷新申请查看最新结果。');
      const fields=candidates.map((candidate,n)=>`<fieldset data-review-candidate data-index="${n}"><legend>第 ${n+1} 项 · ${candidate.classification==='same_source_split'?'同一费用来源':'疑似同一费用'}</legend>${related(candidate)}
        <label>对照原件后的结论<select name="conclusion" required><option value="">请先核对，再选择</option>${candidate.classification==='same_source_split'?'<option value="same_source_split">同一来源的合法拆分，合计不超过整笔金额</option>':'<option value="different_expense">属于不同的真实费用，已核对区分依据</option>'}</select></label>${textarea('具体区分或拆分依据','reason','','minlength="10" maxlength="1000"')}</fieldset>`).join('');
      openDialog(names[action],`<form id="office-review-action" data-action="${action}"><p>核对意见不增加可报销额度，也不代替审批。属于重复费用或无法区分时，请先修改、退回或取消相应明细。</p>${fields}${baseFields(detail)}<button type="submit">保存具名核对意见</button></form>`,'office-review');
    }else if(action==='link'){
      openDialog(names[action],`<section class="panel"><form id="office-review-source-query"><label>依据类别<select name="reference_kind"><option value="receipt">本人已确认发票</option><option value="contract">提供给本采购的合同</option></select></label>${input('票号、合同名称、对方或文件名','q','','search','maxlength="160"',false)}<button type="submit">查询本人发票</button></form><div id="office-review-source-list"></div></section>`,'office-review');
      await loadSources();
    }else if(action==='unlink'){
      const active=(detail.purchase?.data.procurement?.references||[]).filter(link=>link.status==='active');
      if(!active.length)throw new Error('本采购当前没有待解除的依据关联。');
      openDialog(names[action],`<form id="office-review-action" data-action="unlink"><label>原关联<select name="link_id">${active.map(link=>`<option value="${esc(link.id)}">${esc(link.source.label+' · '+link.allocated_amount+' 元')}</option>`).join('')}</select></label>${baseFields(detail)}<button type="submit">核对并解除关联</button></form>`,'office-review');
    }
  }
  async function loadSources(){
    epoch++;const valid=scope();let result;
    try{result=await api(base()+'/reference-options?'+new URLSearchParams({reference_kind:sourceKind,q:query,...(cursor?{before:cursor}:{})}),undefined,{},valid);}
    catch(error){if(valid())notice(error.message,true);return;}
    if(!valid()||!result)return;sources=new Map(result.items.filter(item=>item.can_select).map(item=>[item.id,item]));
    $('#office-review-source-list').innerHTML=`${table(['可用发票或合同','总额（元）','全历史占用（元）','当前可用（元）','原记录与核对提示'],result.items.map(item=>`<tr>${cell(item.label||item.filename)}${cell(item.total||'待确认')}${cell(item.used||'待核对')}${cell(item.available||'待核对')}<td>${esc(item.notice||'关联时再次核对当前额度和原件')}${(item.occupations||[]).map(entry=>`<p><button data-office-review="source-record" data-kind="${esc(entry.kind)}" data-id="${esc(entry.id)}">${esc((entry.kind==='purchase'?'采购':'报销')+' '+entry.code+' · '+entry.amount+' 元')}</button></p>`).join('')}${item.hidden_occupation?'<p>另有当前不可查看的占用，已计入合计，请联系财务核对。</p>':''}</td></tr>`))}
      ${result.next?`<button data-office-review="next" data-cursor="${esc(result.next)}">下一页</button>`:''}${cursor?'<button data-office-review="first">返回第一页</button>':''}
      ${sources.size?`<form id="office-review-action" data-action="link"><label>选择本次依据<select name="reference_id" required><option value="">请选择</option>${[...sources.values()].map(item=>`<option value="${esc(item.id)}">${esc(item.label+' · '+item.party+' · 可用 '+item.available+' 元')}</option>`).join('')}</select></label>${input('本次分配到本采购的金额（元）','allocated_amount','','number','min="0.01" step="0.01"')}${textarea('来源对方与供应商不一致时的依据','party_exception','','maxlength="1000"',false)}${baseFields(detail)}<p>下单前新增关联会改变审批材料，请撤回后重新提交审批；已完成财务核对的采购须先重开核对。</p><button type="submit">核对并关联依据</button></form>`:'<p>尚无可用依据，请确认发票、核对合同授权或已有占用。</p>'}`;
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-office-review]');if(!button)return;event.preventDefault();
    try{
      if(button.dataset.officeReview==='other')await OfficeUI.openCase('reimbursement',button.dataset.id);
      else if(button.dataset.officeReview==='source-record')await OfficeUI.openCase(button.dataset.kind,button.dataset.id);
      else if(button.dataset.officeReview==='next'){cursor=button.dataset.cursor;await loadSources();}
      else if(button.dataset.officeReview==='first'){cursor='';await loadSources();}
    }catch(error){notice(error.message,true);}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['office-review-source-query','office-review-action'].includes(form.id))return;event.preventDefault();
    const valid=scope();if(!valid())return;const data=new FormData(form),controls=[...form.elements].map(el=>[el,el.disabled]);
    controls.forEach(([el])=>el.disabled=true);form._key ||=crypto.randomUUID();
    try{
      if(form.id==='office-review-source-query'){query=String(data.get('q')||'');sourceKind=String(data.get('reference_kind')||'receipt');cursor='';await loadSources();return;}
      const action=form.dataset.action,body={key:form._key,version:detail.summary.version,occurred_on:data.get('occurred_on'),note:data.get('note'),evidence_ids:data.getAll('evidence_ids'),confirmed:Boolean(data.get('confirmed'))};
      if(action==='review-duplicates'){
        body.check_fingerprint=detail.fingerprint;body.duplicate_fingerprint=detail.duplicate_check.fingerprint;
        body.decisions=[...form.querySelectorAll('[data-review-candidate]')].map(row=>{
          const candidate=detail.duplicate_check.candidates[Number(row.dataset.index)];
          return {line_key:candidate.line_key,other_claim_id:candidate.other_claim_id,other_line_key:candidate.other_line_key,candidate_fingerprint:candidate.candidate_fingerprint,conclusion:row.querySelector('[name="conclusion"]').value,reason:row.querySelector('[name="reason"]').value};
        });
      }else if(action==='link'){
        const source=sources.get(String(data.get('reference_id')));if(!source)throw new Error('请重新查询并选择本人发票或本采购获授权的合同。');
        Object.assign(body,{reference_kind:source.kind,reference_id:source.id,source_fingerprint:source.fingerprint,allocated_amount:data.get('allocated_amount'),party_exception:data.get('party_exception')});
      }else body.link_id=data.get('link_id');
      const result=await api(base()+'/'+action,body,{},valid);
      if(!valid()||!result)return;delete form._key;
      await OfficeUI.openCase(detail.summary.kind,detail.summary.id);notice('已保存，原核对、关联及处理记录仍保留。');
    }catch(error){if(valid())notice(error.message,true);}finally{controls.forEach(([el,disabled])=>{if(el.isConnected)el.disabled=disabled;});}
  });
  return {handles:action=>Object.hasOwn(names,action),openAction,conflictsHTML,referencesHTML};
})();
