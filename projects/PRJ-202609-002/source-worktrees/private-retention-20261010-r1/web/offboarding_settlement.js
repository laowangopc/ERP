/* Employee-owned settlement evidence and live sources; no inferred zero or payment. */
const OffboardingSettlementUI=(()=>{
  const base='/api/people/settlements';
  const categories={salary:'工资',compensation:'补偿',loan:'员工借款归还'};
  const drafts=new Map();
  let current=null,generation=0;
  const money=value=>Number(value).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})+' 元';
  const button=(label,action,value='')=>`<button type="button" data-settlement="${action}" data-value="${esc(value)}">${esc(label)}</button>`;
  const returnButton=id=>`<button type="button" data-settlement-return="${esc(id)}">返回离职结算</button>`;
  function capture(){
    const form=$('#settlement-review');
    if(!form||!current)return;
    const old=drafts.get(current.employee.id);
    const items=Object.keys(categories).map(category=>{
      const card=form.querySelector(`[data-settlement-category="${category}"]`);
      return {category,...Object.fromEntries(['amount','original_id','reference','explanation'].map(name=>[name,card.querySelector(`[name="${name}"]`).value]))};
    });
    drafts.set(current.employee.id,{items,note:form.elements.note.value,
      source_fingerprint:old?.source_fingerprint||current.check.source_fingerprint,
      plan_version:old?.plan_version||current.plan.record.version});
  }
  function report(error,action){
    const message=error.userMessage||(error.status===409?'资料或办理结果有变化，请重新打开离职结算，逐项核对后重试。':
      error.status===422?'内容未保存，请补齐三项金额、原件和依据说明后重试。':
      error.status===401?'请重新登录，再打开员工离职结算。':`${action}未完成，请检查连接后重试。`);
    notice(message,true);
  }
  function refuse(message){const error=new Error(message);error.userMessage=message;throw error;}
  async function open(id,{acceptCurrent=false}={}){
    const token=++generation;
    const [employment,check]=await Promise.all([
      api('/api/people/employment/'+encodeURIComponent(id)),
      api('/api/people/employment/'+encodeURIComponent(id)+'/settlement-check')]);
    const plan=check.plan_id?await api(base+'/'+encodeURIComponent(check.plan_id)):null;
    if(token!==generation)return;
    current={employee:employment.employee,check,plan};
    if(plan){
      let draft=drafts.get(id);
      if(!draft){
        draft={items:plan.record.data.items.map(item=>({...item})),note:plan.record.data.review?.note||'',
          source_fingerprint:plan.record.data.review?.source_fingerprint||check.source_fingerprint,
          plan_version:plan.record.version};
      }
      if(acceptCurrent)draft={...draft,source_fingerprint:check.source_fingerprint,plan_version:plan.record.version};
      drafts.set(id,draft);
    }
    notice('');render();
  }
  function card(category,draft){
    const item=draft.items.find(item=>item.category===category)||{};
    const originals=current.plan.originals.filter(original=>!original.error);
    return `<fieldset class="settlement-card" data-settlement-category="${category}"><legend>${esc(categories[category])}</legend><p class="small muted">本人已登记往来合计 <strong class="settlement-money">${esc(money(current.check.totals[category]))}</strong></p><div class="field-grid"><label>核对金额（元）<input aria-label="${categories[category]}核对金额" name="amount" type="number" min="0" max="999999999999.99" step="0.01" required value="${esc(item.amount??'')}"></label><label>依据原件<select aria-label="${categories[category]}依据原件" name="original_id" required><option value="">请先上传并选择依据</option>${originals.map(original=>`<option value="${esc(original.id)}"${original.id===item.original_id?' selected':''}>${esc(original.filename)}</option>`).join('')}</select></label><label class="span-all">人工核对依据编号<input aria-label="${categories[category]}依据编号" name="reference" minlength="2" maxlength="200" required value="${esc(item.reference||'')}"></label><label class="span-all">核对说明<textarea aria-label="${categories[category]}核对说明" name="explanation" minlength="2" maxlength="1000" required>${esc(item.explanation||'')}</textarea></label></div><p class="small muted">没有应结金额也须明确填 0，并保留支持零金额的依据；不能把没有登记当作没有欠款。</p></fieldset>`;
  }
  function sources(){
    const check=current.check;
    return `<section class="section-gap"><h3>本人实际往来</h3><p class="small muted">按这位员工的归属查找；同名员工不会合并。这里不会发起付款。</p>${check.financial.map(item=>`<article class="wf-material"><h4>${esc(categories[item.category])} · ${esc(item.title)}</h4><p>${esc(item.code)} · ${item.status==='cancelled'?'已取消':item.ready?'已有效结清':'尚待结清或重新核对'}</p>${summary([['登记金额',money(item.amount)],['已结净额',money(item.net)],['未结金额',money(item.remaining)]])}${button('打开原往来单','financial',item.id)}</article>`).join('')||'<p>尚无本人关联往来。请核对未登记欠款，不能据此自动填零。</p>'}${current.employee.data.status==='offboarding'?`<div class="actions">${Object.entries(categories).map(([key,label])=>button('登记'+label+'往来','new-financial',key)).join('')}</div>`:''}</section><section class="section-gap"><h3>离职当月工资资料</h3>${check.payroll.map(item=>`<article class="wf-material"><h4>${esc(item.period)} · ${esc(item.code)}</h4><p>本人净额 ${esc(money(item.amount))} · ${item.ready?'资料已核对':'资料待核对'}</p>${button('打开工资批次','payroll',item.id)}</article>`).join('')||'<p>尚无相关工资批次。工资有应付金额时须先核对独立工资资料，再关联实际付款。</p>'}</section>`;
  }
  function render(){
    const {employee,check,plan}=current,id=employee.id,editable=employee.data.status==='offboarding';
    const draft=drafts.get(id);
    const stale=plan&&draft&&(draft.source_fingerprint!==check.source_fingerprint||draft.plan_version!==plan.record.version);
    const title=editable?'核对离职结算':'查看离职结算';
    const heading=check.ready?'三项结算已核对，请返回员工详情继续办理':editable?'请逐项核对工资、补偿和借款':'离职办理时的结算结果已保留';
    let content='';
    if(!plan)content=`<section class="note-block"><h3>尚无结算清单</h3><p>请先核对未登记费用和历史欠款，再依据原件明确填写三项金额。</p>${editable?button('建立结算清单','create'):''}</section>`;
    else{
      const originals=`<section class="section-gap"><h3>结算依据原件</h3>${plan.originals.map(original=>original.error?'<p class="note-block">有原件暂不可读取，请保留资料并核对维护方案。</p>':`<p><a href="${base}/${encodeURIComponent(plan.record.id)}/originals/${encodeURIComponent(original.id)}">${esc(original.filename)}</a> · ${esc(original.reason)}</p>`).join('')||'<p>尚未上传依据。请上传核对资料，再在每项中选择。</p>'}${editable?`<form id="settlement-upload"><label>选择依据原件<input name="original" aria-label="结算依据文件" type="file" required></label><label>原件说明<input name="reason" aria-label="结算原件说明" required minlength="2" maxlength="500"></label><p class="small muted">单件不超过 8 MB。保留原件，上传不会确认金额或发起付款。</p><button class="primary">保存结算依据</button></form>`:''}</section>`;
      const detail=editable?`<form id="settlement-review">${stale?'<p class="note-block">员工、工资、往来或清单有变化。填写内容已保留，请点击“重新核对当前来源”，再对照原单确认。</p>':''}${Object.keys(categories).map(category=>card(category,draft)).join('')}<label>本次整体核对说明<textarea name="note" aria-label="整体结算核对说明" required minlength="2" maxlength="1000">${esc(draft.note)}</textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">保存三项结算核对</button></div></form>`:`<section><h3>已保存的三项核对</h3>${plan.record.data.items.map(item=>`<article class="settlement-card"><h4>${esc(categories[item.category])} · ${esc(money(item.amount))}</h4><p>${esc(item.reference)}</p><p>${esc(item.explanation)}</p><p>依据 ${esc(item.original.filename)}</p></article>`).join('')}<p class="small muted">${esc(plan.record.data.review?.note||'尚未保存完整核对结果')}</p></section>`;
      content=`<div class="settlement-layout"><section>${detail}${originals}</section><aside>${sources()}</aside></div><details class="section-gap"><summary>此前核对记录</summary>${[...plan.record.data.history].reverse().map(history=>`<article class="wf-material"><p>${esc(history.previous?.note||'首次建立核对内容')}</p>${history.items.map(item=>`<p>${esc(categories[item.category])} ${esc(money(item.amount))} · ${esc(item.reference)}</p>`).join('')}</article>`).join('')||'<p>尚无此前核对记录。</p>'}</details>`;
    }
    openDialog(title,`<section class="wf-case-intro"><p class="eyebrow">${esc(employee.data.code)} · ${esc(employee.data.name)}</p><h3>${esc(heading)}</h3><p>离职日期 ${esc(employee.data.end||'尚未登记')}</p></section><div class="actions">${editable?button('重新核对当前来源','refresh'):''}${button('返回员工详情','employee')}</div><p class="small muted section-gap">${esc(check.notice)}</p>${check.problems.length&&editable?`<section class="note-block"><h3>还需处理</h3><ul>${check.problems.map(problem=>`<li>${esc(problem)}</li>`).join('')}</ul></section>`:''}${content}`);
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-settlement-open],[data-settlement-return],[data-settlement]');
    if(!target)return;target.disabled=true;
    try{
      if(target.dataset.settlementOpen||target.dataset.settlementReturn){capture();await open(target.dataset.settlementOpen||target.dataset.settlementReturn);return;}
      if(!current)refuse('请先重新打开员工离职结算。');
      capture();const action=target.dataset.settlement,id=current.employee.id;
      if(action==='refresh')await open(id,{acceptCurrent:true});
      else if(action==='create'){
        target._key ||= crypto.randomUUID();await api(base,{key:target._key,employee_id:id});await open(id);
      }else if(action==='employee'){state.page='people';await refresh();showDetail('people',id);}
      else if(action==='financial')await ObligationUI.openFromReminder(target.dataset.value,false,null,id);
      else if(action==='new-financial')await ObligationUI.newForEmployee(id,target.dataset.value);
      else if(action==='payroll')await PayrollUI.openFromReminder(target.dataset.value,id);
    }catch(error){report(error,'打开结算资料');}finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['settlement-review','settlement-upload'].includes(form.id))return;
    event.preventDefault();const submitter=event.submitter;submitter.disabled=true;form._key ||= crypto.randomUUID();capture();
    try{
      const {employee,plan,check}=current,id=employee.id;
      if(employee.data.status!=='offboarding')refuse('离职历史不能直接改写，请先核对后续办理方案。');
      const data=new FormData(form);
      if(form.id==='settlement-upload'){
        const file=data.get('original');if(!file?.size||file.size>8*1024*1024)refuse('请选择非空且不超过 8 MB 的结算依据。');
        const response=await fetch(base+'/'+plan.record.id+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form._key,'X-Record-Version':String(plan.record.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(data.get('reason'))},body:file});
        if(!response.ok){const error=new Error('upload failed');error.status=response.status;throw error;}
        const updated=await response.json(),draft=drafts.get(id);if(draft)draft.plan_version=updated.version;
        await open(id);notice('结算依据已保存，请逐项选择并核对。');
      }else{
        const draft=drafts.get(id);
        if(draft.source_fingerprint!==check.source_fingerprint||draft.plan_version!==plan.record.version)refuse('来源有变化，填写内容已保留。请重新核对当前来源后再保存。');
        if(!data.has('confirmed'))refuse('请先逐项核对并勾选本人确认。');
        if(draft.items.some(item=>item.amount===''||!item.original_id||item.reference.trim().length<2||item.explanation.trim().length<2))refuse('请补齐三项金额、原件和核对依据；零金额也需明确填写。');
        await api(base+'/'+plan.record.id+'/review',{key:form._key,version:plan.record.version,confirmed:true,note:draft.note,source_fingerprint:draft.source_fingerprint,items:draft.items});
        drafts.delete(id);await open(id);notice('三项结算核对已保存。请返回员工详情继续办理。');
      }
    }catch(error){report(error,'保存结算核对');}finally{if(submitter.isConnected)submitter.disabled=false;}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('#settlement-review,#settlement-upload');if(form){delete form._key;capture();}});
  function reset(){generation++;current=null;drafts.clear();}
  return {open,returnButton,reset};
})();
