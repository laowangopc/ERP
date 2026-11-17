'use strict';

// Employment-contract facts are linked to signed legal records. The UI never
// signs, decides legal validity, or changes the employee's active status.
const LaborContractUI=(()=>{
  const s={employeeId:'',listing:null,current:null};
  let readGeneration=0;
  function readOwner(){return {generation:++readGeneration,page:state.page,csrf:state.csrf,
    navigation:state.navigationGeneration||0,dialog:state.dialogGeneration||0,opened:!!$('#detail')?.open};}
  function readIsCurrent(owner){
    const dialog=state.dialogGeneration||0,opened=!!$('#detail')?.open;
    return owner.generation===readGeneration&&state.page===owner.page&&state.csrf===owner.csrf
      &&(state.navigationGeneration||0)===owner.navigation&&!$('#workspace')?.hidden
      &&opened===owner.opened&&(dialog===owner.dialog||!opened&&!owner.opened&&dialog===owner.dialog+1);
  }
  const base=()=>`/api/people/employment/${encodeURIComponent(s.employeeId)}/labor-contracts`;
  const detailBase=id=>`/api/people/labor-contracts/${encodeURIComponent(id)}`;
  const text=value=>esc(String(value??''));
  const status={current:'当前合同',renewed:'已续签',ended:'已登记终止'};
  const button=(action,label,id='',primary=false)=>`<button type="button" data-lc="${action}" data-id="${text(id)}"${primary?' class="primary"':''}>${label}</button>`;
  const current=()=>s.listing.items.find(item=>item.status==='current');
  const evidence=()=>`<fieldset><legend>选择员工档案中的原件依据（至少一件）</legend>${s.listing.originals.filter(item=>!item.error).map(item=>`<label class="check"><input type="checkbox" name="evidence_ids" value="${text(item.id)}">${text(item.filename)} · ${Number(item.size||0).toLocaleString()} 字节</label>`).join('')||'<p class="small muted">暂无可用原件。请返回员工档案中的“转正与任职记录”上传。</p>'}</fieldset>`;
  const options=(exclude='')=>s.listing.candidates.filter(item=>item.id!==exclude).map(item=>`<option value="${text(item.id)}">${text(item.title)} · ${text(item.signed_on)} · ${text(item.id.slice(0,8))}</option>`).join('');

  function render(focus=''){
    const data=s.listing,employee=data.employee,active=current();
    const rows=data.items.map(item=>{
      const check=item.source_check||{};
      const legal=item.legal||{};
      const original=(legal.originals||[]).map(file=>`<a href="/api/legal/records/${encodeURIComponent(legal.id)}/originals/${encodeURIComponent(file.id)}" target="_blank" rel="noopener noreferrer">${text(file.filename)}</a>`).join('、')||'无';
      return `<article class="record lc-record" ${item.id===focus?'data-lc-focus="true"':''}><div class="record-main"><p class="record-title">${text(legal.title)} · ${text(status[item.status]||item.status)}</p><p class="record-meta"><span>${text(item.start_on)} 至 ${text(item.end_on)}</span><span class="status ${!check.current&&item.status==='current'?'attention':''}">${check.current?'签署依据可核对':'签署依据需复核'}</span></p><p class="small muted">法务合同：${text(legal.id)} · 原件：${original}</p>${!check.current?`<p class="note-block">${text(check.problem)}${item.status!=='current'?'（历史记录不自动更改）':''}</p>`:''}${item.end_result?`<p class="small">终止结果：${item.end_result.type==='early'?'提前终止':'到期终止'} · ${text(item.end_result.effective_on)} · ${text(item.end_result.reason)}</p>`:''}</div><div class="actions">${item.status==='current'?button('renew','登记续签',item.id)+button('end','登记终止结果',item.id):''}${button('legal','查看法务合同',legal.id)}</div></article>`;
    }).join('')||'<p class="muted">尚未关联劳动合同。</p>';
    const eligible=['onboarding','active'].includes(employee.status);
    const review=data.readiness;
    openDialog(`${text(employee.name)} · 劳动合同`, `<p class="note-block">${text(data.notice)} 到期提醒提前 60 天在站内出现；已读不等于续签或终止。</p>${review?`<p class="note-block">${review.stage==='onboarding'?'入职':'离职'}办理核对：${text(review.message)}${review.exception?' 请在办理说明中写明缺件情况，后续补收。':''}</p>`:''}<div class="actions">${!active&&eligible?button('create','关联已签劳动合同','',true):''}${button('employment','查看员工原件')}${button('refresh','刷新核对')}</div>${!active&&eligible&&!data.candidates.length?'<p class="small muted">还没有与该员工姓名一致、且签署原件可核对的法务合同。请先在法务事项完成合同确认、上传双方签署原件并登记线下签署结果。</p>':''}<section class="section-gap"><h3>合同期限与历史</h3>${rows}</section>`);
  }

  async function open(employeeId,focus=''){
    const owner=readOwner(),current=()=>readIsCurrent(owner);let listing;
    try{listing=await api('/api/people/employment/'+encodeURIComponent(employeeId)+'/labor-contracts',undefined,{},current);}
    catch(error){if(current())throw error;return false;}
    if(!current())return false;
    if(!listing?.employee||listing.employee.id!==employeeId||!Array.isArray(listing.items))throw new Error('劳动合同资料未读取完整，请重新打开记录。');
    s.employeeId=employeeId;s.listing=listing;
    s.current=null;
    render(focus);
    return true;
  }

  function linkForm(previous){
    const old=previous? s.listing.items.find(item=>item.id===previous):null;
    if(previous&&!old)throw new Error('原劳动合同记录已变化，请刷新后重试。');
    const choices=options(old?.legal.id||'');
    if(!choices){notice('没有可关联的新签署合同，请先在法务事项核对续签原件。',true);return;}
    s.current=old;
    const start=old?old.end_on:today();
    openDialog(old?'登记劳动合同续签':'关联已签劳动合同',`<form id="lc-link" data-previous="${text(previous||'')}"><p class="note-block">请对照线下双方签署的完整原件逐项核对合同期限。续签必须选择另一份已签法务合同；不会自动改变员工在职状态。</p><label>已签法务合同<select name="legal_contract_id" required>${choices}</select></label><div class="field-grid"><label>合同开始日期<input name="start_on" type="date" value="${text(start)}" required></label><label>合同结束日期<input name="end_on" type="date" required></label></div><label>核对说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">${old?'确认续签':'确认关联'}</button>${button('refresh','取消')}</div></form>`);
  }

  async function endForm(id){
    const row=s.listing.items.find(item=>item.id===id);
    if(!row||row.status!=='current')throw new Error('当前合同记录已变化，请刷新后重试。');
    s.current=row;
    const decisions=await api(`/api/legal/records/${encodeURIComponent(row.legal.id)}/resolutions`);
    const allowed=(decisions.items||[]).filter(item=>item.kind==='termination'&&item.decision==='terminate'&&item.status==='closed'&&!item.stale&&item.evidence_count>0);
    openDialog('登记劳动合同终止结果',`<form id="lc-end"><p class="note-block">只记录线下已经发生且已核对的结果。提前终止必须关联法务合同上已关闭的解除决定，并选择员工原件；本操作不会自动办理离职或改变在职状态。</p><div class="field-grid"><label>结果类型<select name="result" required><option value="expired">到期终止</option><option value="early">提前终止</option></select></label><label>实际生效日期<input name="effective_on" type="date" value="${today()}" max="${today()}" required></label></div><p class="small muted">本期合同结束日期：${text(row.end_on)}</p><label>提前解除决定<select name="legal_resolution_id"><option value="">到期终止无需选择</option>${allowed.map(item=>`<option value="${text(item.id)}">${text(item.occurred_on)} · ${text(item.id.slice(0,8))}</option>`).join('')}</select></label>${allowed.length?'':'<p class="small muted">当前没有可用于提前终止的已关闭解除决定。可先在法务合同的“解除 / 争议 / 例外”中登记并关闭。</p>'}<label>事实与依据说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label>${evidence()}${confirmCheck}<div class="form-footer"><button class="primary">确认登记结果</button>${button('refresh','取消')}</div></form>`);
  }

  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-labor-contract],[data-lc]');
    if(!target)return;
    target.disabled=true;
    try{
      if(target.dataset.laborContract)await open(target.dataset.laborContract);
      else if(target.dataset.lc==='create')linkForm('');
      else if(target.dataset.lc==='renew')linkForm(target.dataset.id);
      else if(target.dataset.lc==='end')await endForm(target.dataset.id);
      else if(target.dataset.lc==='refresh')await open(s.employeeId);
      else if(target.dataset.lc==='employment')await EmploymentUI.open(s.employeeId);
      else if(target.dataset.lc==='legal'){state.page='legal';await refresh();showDetail('legal',target.dataset.id);}
    }catch(error){notice(error.message,true);}
    finally{if(target.isConnected)target.disabled=false;}
  });

  document.addEventListener('submit',async event=>{
    const form=event.target;
    if(!form.id.startsWith('lc-'))return;
    event.preventDefault();
    const button=event.submitter,data=new FormData(form);
    form._key ||= crypto.randomUUID();
    if(button)button.disabled=true;
    try{
      if(form.id==='lc-link'){
        const previous=form.dataset.previous;
        const row=s.listing.items.find(item=>item.id===previous);
        const payload={key:form._key,version:previous?row.version:s.listing.employee.version,
          legal_contract_id:data.get('legal_contract_id'),start_on:data.get('start_on'),end_on:data.get('end_on'),
          note:data.get('note'),confirmed:data.has('confirmed')};
        await api(previous?detailBase(previous)+'/renew':base(),payload);
      }else if(form.id==='lc-end'){
        const row=s.current,refs=data.getAll('evidence_ids'),early=data.get('result')==='early';
        if(!refs.length)throw new Error('请先选择至少一件已核对的员工原件。');
        if(early&&!data.get('legal_resolution_id'))throw new Error('提前终止须先选择已关闭的法务解除决定。');
        await api(detailBase(row.id)+'/end',{key:form._key,version:row.version,result:data.get('result'),
          effective_on:data.get('effective_on'),reason:data.get('reason'),evidence_ids:refs,
          legal_resolution_id:early?data.get('legal_resolution_id'):null,confirmed:data.has('confirmed')});
      }
      await refresh();await open(s.employeeId);notice('劳动合同办理记录已保存；员工在职状态未自动改变。');
    }catch(error){notice(error.message,true);}
    finally{if(button?.isConnected)button.disabled=false;}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="lc-"]');if(form)delete form._key;});

  async function openFromReminder(recordId){
    const owner=readOwner(),current=()=>readIsCurrent(owner);let result;
    try{result=await api(detailBase(recordId),undefined,{},current);}
    catch(error){if(current())throw error;return false;}
    if(!current())return false;
    const navigation=state.navigationGeneration||0,rendered=state.renderedPage||state.page;
    const expected=navigation+(rendered!=='people'?1:0);
    state.page='people';await refresh();
    if(owner.generation!==readGeneration||state.page!=='people'||state.csrf!==owner.csrf
        ||(state.navigationGeneration||0)!==expected||$('#workspace')?.hidden)return false;
    return open(result.employee.id,recordId);
  }
  return {open,openFromReminder};
})();
