'use strict';

// Owner-recorded facts only. Rechecking never signs, pays or terminates a contract.
const LegalResolutionUI=(()=>{
  const view={contractId:'',listing:null,generation:0};
  const kinds={termination:'解除决定',dispute:'争议处理',exception:'履约例外'};
  const decisions={terminate:'决定解除',continue:'继续履行',settle:'协商解决',escalate:'升级处理',waive:'放弃/豁免',hold:'暂缓决定'};
  const labels={open:'进行中',closed:'已关闭',superseded:'已被替代'};
  const base=id=>`/api/legal/records/${encodeURIComponent(id)}/resolutions`;
  const text=value=>esc(String(value??''));
  const button=(action,label,id='',contract='')=>`<button type="button" data-legal-resolution-action="${action}" data-id="${text(id)}" data-contract="${text(contract)}">${label}</button>`;
  const options=(items,selected)=>Object.entries(items).map(([value,label])=>`<option value="${value}" ${selected===value?'selected':''}>${label}</option>`).join('');
  function context(increment=false){
    if(increment)view.generation++;
    return {contractId:view.contractId,generation:view.generation,domain:typeof state==='object'?state.current:null,
      dialogOpen:$('#detail')?.open,dialogContent:$('#dialog-body')?.innerHTML};
  }
  function current(ctx,waiting=false){
    return ctx.contractId===view.contractId&&ctx.generation===view.generation
      &&(ctx.domain===null||typeof state!=='object'||ctx.domain===state.current)
      &&(!waiting||(ctx.dialogContent===$('#dialog-body')?.innerHTML&&(!ctx.dialogOpen||$('#detail')?.open)));
  }
  function form(title,id,content,values={}){
    openDialog(title,`<form id="${id}">${content}${confirmCheck}<div class="form-footer"><button class="primary">确认保存</button>${button('list','取消')}</div></form>`);
    const element=document.querySelector('#'+id);
    if(element)element._lrContext=Object.freeze({...context(),...values});
  }
  function evidence(owner,originals,selected=[]){
    const valid=originals.filter(row=>!row.error);
    if(!valid.length)return '<p class="small muted">当前合同没有可核对原件。请返回合同先补原件，再重新核对；关闭或替代决定至少需要一件依据。</p>';
    return `<fieldset><legend>选择本次原件依据</legend>${valid.map(row=>`<label class="check"><input type="checkbox" name="evidence" value="${text(row.id)}" ${selected.includes(row.id)?'checked':''}><a href="/api/legal/records/${encodeURIComponent(owner)}/originals/${encodeURIComponent(row.id)}" target="_blank" rel="noopener noreferrer">${text(row.filename||row.id)}</a> · ${Number(row.size||0).toLocaleString()} 字节</label>`).join('')}</fieldset>`;
  }
  function actions(item,target=view.listing?.recheck_contract){
    if(item.status==='superseded')return item.replaced_by?button('replacement','查看替代决定',item.replaced_by.resolution_id,item.replaced_by.contract_id):'';
    if(item.stale)return target?button('recheck','对照当前原件替代重核',item.id):'<p class="small muted">当前合同不可办理，请先核对版本或重开合同。</p>';
    if(item.status==='closed')return button('reopen','重新打开',item.id);
    const required=item.external_review_required??item.external_review?.required;
    const status=item.external_review_status??item.external_review?.status;
    return (required&&status!=='completed'?button('review','登记外部复核',item.id):'')+button('close','核对并关闭',item.id);
  }
  function render(data){
    openDialog('解除 / 争议 / 例外记录',`<p class="note-block">${text(data.notice)}</p><p>合同版本 ${text(data.contract.version)} · ${text(data.contract.status)}</p>${(data.items||[]).map(item=>`<article class="record"><p>${text(kinds[item.kind])} · ${text(decisions[item.decision])}</p><p>${text(labels[item.status]||item.status)}${item.stale?' · 需重核':''} · 原件依据 ${item.evidence_count||0} 件</p><div class="actions">${button('detail','查看决定',item.id)}${actions(item)}</div></article>`).join('')||'<p>尚未登记决定。</p>'}<div class="actions">${['active','completed'].includes(data.contract.status)?button('new','登记新的决定'):''}${button('back','返回合同详情')}</div><p class="small muted">上传原件或换版后旧决定不能自动沿用。替代重核保留原件和历史，并创建新的待办决定。</p>`);
  }
  async function open(contractId){
    view.contractId=contractId;
    const ctx=context(true);let listing;
    try{listing=await api(base(contractId));}
    catch(error){if(current(ctx,true))throw error;return false;}
    if(!current(ctx,true))return false;
    view.listing=listing;render(listing);return true;
  }
  async function load(id){
    const ctx=context(true);let row;
    try{row=await api(`${base(ctx.contractId)}/${encodeURIComponent(id)}`);}
    catch(error){if(current(ctx,true))throw error;return null;}
    return current(ctx,true)?row:null;
  }
  async function detail(id){
    const row=await load(id);if(!row)return;
    const d=row.data,review=d.external_review||{};
    openDialog('决定详情',`<p class="note-block">${row.stale?'合同版本或原件上下文已变化，请明确替代重核。':'本记录按登记时的合同与原件上下文留存。'}不自动改变合同、付款、签署或用印。</p>${summary([['类型',kinds[d.kind]],['决定',decisions[d.decision]],['状态',labels[d.status]],['发生日期',d.occurred_on],['跟进日期',d.follow_up_due||'未设置'],['责任方',d.responsible?.party||'未设置'],['责任期限',d.responsible?.due||'未设置'],['外部复核',review.required?(review.status==='completed'?'已登记':'待登记'):'未要求']])}<h3>事实与影响</h3><p>${text(d.reason)}</p><p>${text(d.impact)}</p>${review.required?`<p>复核人：${text(review.reviewer||'未登记')} · 参考编号：${text(review.reference||'未登记')}</p><p>${text(review.outcome||'')}</p>`:''}<h3>原件依据</h3>${(d.evidence||[]).map(ref=>`<p><a href="/api/legal/records/${encodeURIComponent(view.contractId)}/originals/${encodeURIComponent(ref)}" target="_blank" rel="noopener noreferrer">${text(ref)}</a></p>`).join('')||'<p>未选择原件。</p>'}<details open><summary>人工办理与替代历史</summary>${(d.history||[]).map(event=>`<p>${text(event.action)} · ${text(event.actor)} · ${text(event.at)}：${text(event.note)}</p>`).join('')}</details><div class="actions">${actions({...d,id:row.id,stale:row.stale},row.recheck_contract)}${button('list','返回列表')}</div>`);
  }
  function decisionFields(data={},recheck=false){
    return `${recheck?`<input name="kind" type="hidden" value="${text(data.kind)}">`:`<label>记录类型<select name="kind">${options(kinds,data.kind||'termination')}</select></label>`}<label>本次决定<select name="decision">${options(decisions,data.decision||'terminate')}</select></label><div class="field-grid"><label>发生日期<input name="occurred_on" type="date" value="${today()}" max="${today()}" required></label><label>跟进日期<input name="follow_up_due" type="date" value="${text(data.follow_up_due||'')}"></label><label>责任方<input name="responsible_party" minlength="2" maxlength="120" value="${text(data.responsible?.party||'')}"></label><label>责任期限<input name="responsible_due" type="date" value="${text(data.responsible?.due||'')}"></label></div>${data.external_review?.required?'<p class="note-block">新决定必须重新登记专业复核，旧复核不会自动沿用。</p>':'<label class="check"><input name="requires_external_review" type="checkbox">需要登记外部专业复核，勾选后须设置责任期限</label>'}<label>本次事实与理由<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><label>业务影响与下一步<textarea name="impact" minlength="2" maxlength="1000" required>${text(data.impact||'')}</textarea></label>`;
  }
  async function actionForm(action,id){
    const row=await load(id);if(!row)return;
    const d=row.data;
    if(action==='recheck'){
      const target=row.recheck_contract;
      if(!row.stale||!target||!['open','closed'].includes(d.status))throw Error('请刷新并查看当前可办理的决定。');
      form('对照当前原件替代重核','lr-recheck',`<p class="note-block">旧决定和原件全部保留。保存后停止旧提醒，新决定仍需核对关闭；不等于解除合同或法律意见。</p><p>目标合同 ${text(target.title||target.id)} · 版本 ${text(target.version)}</p>${decisionFields(d,true)}${evidence(target.id,target.originals||[])}`,{version:row.version,resolutionId:row.id,targetContractId:target.id,contractVersion:target.version,kind:d.kind,externalReviewRequired:d.external_review?.required===true});return;
    }
    if(d.status==='superseded'||(row.stale&&action!=='reopen'))throw Error('旧决定不能继续办理，请先替代重核。');
    if(action==='review'){
      form('登记外部专业复核','lr-review',`<p class="note-block">仅登记本人收到并核对的复核事实，不验证专业资质或生成法律意见。</p><label>复核人/机构<input name="reviewer" minlength="2" maxlength="120" required></label><label>参考编号<input name="reference" minlength="2" maxlength="240" required></label><label>复核日期<input name="reviewed_on" type="date" value="${today()}" max="${today()}" required></label><label>复核结果摘要<textarea name="outcome" minlength="2" maxlength="1000" required></textarea></label>${evidence(view.contractId,view.listing?.originals||[],d.evidence||[])}`,{version:row.version,resolutionId:row.id});return;
    }
    form(action==='close'?'核对并关闭决定':'重新打开决定','lr-action',`<p>只记录本次内部核对，保留历史，不自动改变合同状态。</p>${action==='close'?evidence(view.contractId,view.listing?.originals||[],d.evidence||[]):''}<label>本次操作说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>`,{version:row.version,resolutionId:row.id,action});
  }
  async function openFromReminder(contractId,resolutionId){if(await open(contractId))if(resolutionId)await detail(resolutionId);}
  document.addEventListener('click',async event=>{
    const element=event.target.closest('[data-legal-resolution-action]');if(!element)return;
    if(!element.isConnected||!$('#detail')?.open)return;
    const action=element.dataset.legalResolutionAction,id=element.dataset.id;
    element.disabled=true;
    try{
      if(action==='new')form('登记解除 / 争议 / 例外决定','lr-create',`<p class="note-block">只记录本人已经作出的业务决定，不代替专业意见或外部行动。</p>${decisionFields()}${evidence(view.contractId,view.listing.originals||[])}`,{version:view.listing.contract.version});
      else if(action==='list')await open(view.contractId);
      else if(action==='detail')await detail(id);
      else if(action==='replacement')await openFromReminder(element.dataset.contract,id);
      else if(['recheck','review','close','reopen'].includes(action))await actionForm(action,id);
      else if(action==='back'){$('#detail').close();view.generation++;if(typeof showDetail==='function')showDetail('legal',view.contractId);}
    }catch(error){notice(error.message,true);}finally{if(element.isConnected)element.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const element=event.target;if(!element.id.startsWith('lr-'))return;event.preventDefault();
    const ctx=element._lrContext;if(!element.isConnected||!ctx||!current(ctx,true)){notice('旧表单已失效，请重新打开原记录核对。',true);return;}
    const submitter=event.submitter;if(submitter)submitter.disabled=true;
    try{
      const data=new FormData(element);element._key||=crypto.randomUUID();
      let payload={version:ctx.version,key:element._key,confirmed:data.has('confirmed')},path=base(ctx.contractId);
      if(element.id==='lr-create'||element.id==='lr-recheck'){
        payload={...payload,kind:ctx.kind||data.get('kind'),decision:data.get('decision'),reason:data.get('reason'),impact:data.get('impact'),occurred_on:data.get('occurred_on'),follow_up_due:data.get('follow_up_due')||null,responsible_party:data.get('responsible_party')||null,responsible_due:data.get('responsible_due')||null,requires_external_review:ctx.externalReviewRequired===true||data.has('requires_external_review'),evidence:data.getAll('evidence')};
        if(element.id==='lr-recheck'){payload.target_contract_id=ctx.targetContractId;payload.contract_version=ctx.contractVersion;path+=`/${encodeURIComponent(ctx.resolutionId)}/recheck`;}
      }else if(element.id==='lr-review'){
        payload={...payload,reviewer:data.get('reviewer'),reference:data.get('reference'),outcome:data.get('outcome'),reviewed_on:data.get('reviewed_on'),evidence:data.getAll('evidence')};path+=`/${encodeURIComponent(ctx.resolutionId)}/review`;
      }else if(element.id==='lr-action'){
        payload={...payload,action:ctx.action,note:data.get('note'),evidence:data.getAll('evidence')};path+=`/${encodeURIComponent(ctx.resolutionId)}/action`;
      }else return;
      await api(path,payload);if(!element.isConnected||!current(ctx,true))return;
      if(await open(ctx.contractId))notice('记录已保存，合同状态未自动改变；请继续核对当前待办。');
    }catch(error){if(element.isConnected&&current(ctx,true))notice(error.message,true);}finally{if(submitter?.isConnected)submitter.disabled=false;}
  });
  return {open,openFromReminder};
})();
