'use strict';
const EmploymentUI=(()=>{
  const s={row:null,originals:[],corrections:[]};
  let readGeneration=0;
  function readOwner(){return {generation:++readGeneration,page:state.page,csrf:state.csrf,
    navigation:state.navigationGeneration||0,dialog:state.dialogGeneration||0,opened:!!$('#detail')?.open};}
  function readIsCurrent(owner){
    const dialog=state.dialogGeneration||0,opened=!!$('#detail')?.open;
    return owner.generation===readGeneration&&state.page===owner.page&&state.csrf===owner.csrf
      &&(state.navigationGeneration||0)===owner.navigation&&!$('#workspace')?.hidden
      &&opened===owner.opened&&(dialog===owner.dialog||!opened&&!owner.opened&&dialog===owner.dialog+1);
  }
  const names={'probation.confirm':'转正结果','probation.extend':'试用期日期调整',assignment:'任职变更','assignment.correction':'任职资料更正'};
  const eventStates={applied:'已生效',scheduled:'待生效',blocked:'待人工核对',cancelled:'已撤销'};
  const fieldNames={role:'岗位',department:'部门',location:'工作地点',probation_end:'试用期结束',probation_status:'试用期结果'};
  const value=v=>v==='pending'?'待核对':v==='confirmed'?'已转正':v||'未登记';
  const b=(label,action,id='')=>`<button type="button" data-emp="${action}" data-id="${esc(id)}">${esc(label)}</button>`;
  const base=()=>'/api/people/employment/'+s.row.id;
  const field=(label,name,v='',type='text',extra='')=>`<label>${esc(label)}<input name="${name}" aria-label="${esc(label)}" type="${type}" value="${esc(v)}" ${extra}></label>`;
  async function open(id){
    const owner=readOwner(),current=()=>readIsCurrent(owner);let result;
    try{result=await api('/api/people/employment/'+encodeURIComponent(id),undefined,{},current);}
    catch(error){if(current())throw error;return false;}
    if(!current())return false;
    if(!result?.employee||result.employee.id!==id||!Array.isArray(result.originals))throw new Error('人员资料未读取完整，请重新打开记录。');
    s.row=result.employee;s.originals=result.originals;s.corrections=result.assignment_corrections||[];
    const d=s.row.data;
    openDialog(d.name+' · 转正与任职',`<section class="wf-case-intro"><p class="eyebrow">${esc(d.code)} · ${d.status==='active'?'在职':esc(statuses[d.status])}</p><h3>${esc(d.role)}</h3><p>${esc(d.department||'部门未登记')} · ${esc(d.location||'工作地点未登记')}</p><p>${d.probation_status==='confirmed'?'已登记转正 · '+esc(d.confirmed_on):'试用期结果待核对 · 原定结束 '+esc(d.probation_end)}</p></section><div class="actions">${d.status==='active'?(d.probation_status!=='confirmed'?b('登记转正','confirm')+b('登记已核准的延期','extend'):'')+b('登记任职变更','assignment'):''}${b('上传办理依据','upload')}</div><p class="small muted section-gap">只登记经人工核准的事实和材料，不代作人事或法律决定。未来任职变更会在生效日再次检查人员与依据；请勿上传工资、健康或身份证件资料。</p><div class="wf-case-grid"><section><h3>任职历史</h3><ol class="wf-timeline">${[...(d.employment_history||[])].reverse().map(historyItem).join('')||'<li>尚未登记转正或任职变更。</li>'}</ol></section><aside class="wf-materials"><h3>办理原件</h3>${s.originals.map(o=>o.error?`<p class="note-block">${esc(o.error)}</p>`:`<div class="wf-material"><p>${esc(o.filename)}</p><p class="small muted">${esc(o.reason)}</p><a href="${base()}/originals/${encodeURIComponent(o.id)}">下载核对原件</a></div>`).join('')||'<p class="muted">先上传核准依据，再登记决定。</p>'}</aside></div>`);
    document.querySelector('#dialog-body .actions')?.insertAdjacentHTML('beforeend',b('私密资料','private'));
    return true;
  }
  function historyItem(e){
    const correction=s.corrections.find(c=>c.id===e.id);
    const changes=summary(Object.keys(e.before).map(key=>[fieldNames[key],value(e.before[key])+' → '+value(e.after[key])]));
    const dateChange=e.kind==='assignment.correction'?`<p class="small">生效日期核对：${esc(e.previous_effective_on)} → ${esc(e.effective_on)}</p><p class="note-block">${e.scope==='current'?'当时已更正当前任职资料；原决定仍保留。':'仅更正历史记录，不改变后续或当前任职资料。'}</p>`:'';
    const revised=correction&&correction.expected_event_id!==e.id?'<p class="small muted">此为原始决定，后续更正另列保留。</p>':'';
    return `<li><div class="wf-step-heading"><h3>${esc(names[e.kind]||'任职办理记录')}</h3><span class="status">${esc(eventStates[e.status]||'请核对')}</span></div><p class="small muted">生效日期 ${esc(e.effective_on)} · 登记人 ${esc(e.actor)}</p>${changes}${dateChange}${revised}<p>${esc(e.note)}</p>${e.evaluation?`<p>评价：${esc(e.evaluation)}</p>`:''}<p class="small">批准依据：${esc(e.approval_reference)}</p>${e.compliance_reference?`<p class="small">专业复核依据：${esc(e.compliance_reference)}</p>`:''}${e.blocked_reason?`<p class="note-block">${esc(e.blocked_reason)}</p>`:''}${e.cancellation_note?`<p class="small">撤销原因：${esc(e.cancellation_note)}</p>`:''}<p class="small">办理原件 ${e.evidence_ids.length} 件</p>${['scheduled','blocked'].includes(e.status)?b('撤销待生效变更','cancel',e.id):''}${correction?b(correction.scope==='current'?'更正当前任职资料':'更正历史任职记录','correct',e.id):''}</li>`;
  }
  function evidence(){
    return `<fieldset class="emp-evidence"><legend>选择本次依据原件（至少一件）</legend>${s.originals.filter(o=>!o.error).map(o=>`<label class="check"><input type="checkbox" name="evidence_ids" value="${esc(o.id)}">${esc(o.filename)}</label>`).join('')}</fieldset>`;
  }
  function targetSelector(eventId=null){
    const contexts=Object.values(s.row.data.assignment_material_contexts||{}).filter(c=>c.status==='prepared'&&c.correction_event_id===eventId);
    return `<label>使用哪份目标材料核对<select name="material_context_id" aria-label="使用哪份目标材料核对"><option value="">不选择（仍会核对目标岗位材料）</option>${contexts.map(c=>`<option value="${esc(c.id)}">${esc(c.after.role)} · ${esc(c.effective_on)} · ${esc(c.approval_reference)}</option>`).join('')}</select></label><p class="small muted">新岗位材料未核对时，请先准备目标材料；核对齐全不代替这次决定的人工确认。</p>${b('准备目标材料','materials',eventId||'')}`;
  }
  function form(action,id){
    if(action==='upload'){
      openDialog('上传办理依据',`<form id="emp-upload"><p>支持普通文档、文本、图片与 PDF；每件不超过 8 MB，只保存在人力资料中。</p><label>选择原件<input name="original" type="file" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg" required></label><label>上传说明<textarea name="reason" aria-label="上传说明" minlength="2" maxlength="1000" required></textarea></label><div class="form-footer"><button class="primary">保存原件</button></div></form>`);return;
    }
    if(action==='cancel'){
      openDialog('撤销待生效变更',`<form id="emp-cancel" data-id="${esc(id)}"><p>只撤销这次尚未生效的计划，保留已登记的历史。</p><label>撤销原因<textarea name="note" aria-label="撤销原因" minlength="2" maxlength="1000" required></textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">确认撤销</button></div></form>`);return;
    }
    if(!s.originals.some(o=>!o.error)){notice('请先上传并核对办理依据原件。',true);return;}
    if(action==='correct'){
      const c=s.corrections.find(item=>item.id===id);if(!c){notice('请重新打开任职记录后核对。',true);return;}
      openDialog(c.scope==='current'?'更正当前任职资料':'更正历史任职记录',`<form id="emp-correction" data-id="${esc(c.id)}" data-previous="${esc(c.expected_event_id)}" data-scope="${esc(c.scope)}"><p class="note-block">${c.scope==='current'?'保存后更新当前任职资料，受影响的待生效计划需重新核对。':'只补记这段历史的更正，不改变后续任职和当前资料。'}原决定和更正依据都会保留，不撤回实际调岗，不自动修改合同、工资或已确认的办理档案。</p><h3>核对前的记录</h3>${summary([['岗位',c.after.role],['部门',c.after.department||'未登记'],['工作地点',c.after.location||'未登记'],['生效日期',c.effective_on]])}<h3>经批准的正确信息</h3>${targetSelector(c.id)}<div class="field-grid">${field('更正后岗位','role',c.after.role,'text','required minlength="2" maxlength="60"')}${field('更正后部门','department',c.after.department,'text','maxlength="60"')}${field('更正后工作地点','location',c.after.location,'text','maxlength="120"')}${field('核准的生效日期','effective_on',c.effective_on,'date','required')}</div>${field('更正批准依据或决定编号','approval_reference','','text','required minlength="2" maxlength="300"')}<label>更正原因<textarea name="note" aria-label="更正原因" required minlength="2" maxlength="1000"></textarea></label>${evidence()}${confirmCheck}<div class="form-footer"><button class="primary">确认保存更正</button></div></form>`);return;
    }
    const d=s.row.data;
    const content=action==='assignment'?`${targetSelector()}<div class="field-grid">${field('新岗位','role',d.role,'text','required minlength="2" maxlength="60"')}${field('新部门','department',d.department||'','text','maxlength="60"')}${field('新工作地点','location',d.location||'','text','maxlength="120"')}</div><p class="small muted">未来日期先保存为计划；生效日前不会改变当前岗位。已生效记录不能直接撤销。</p>`:`<label>评价与核对结果<textarea name="evaluation" aria-label="评价与核对结果" required minlength="2" maxlength="2000"></textarea></label>${action==='extend'?`<p class="note-block">系统不判断延期是否合法。仅登记已取得必要批准和专业复核的决定，并上传相应依据。</p>${field('核准后的结束日期','new_end','','date','required')}${field('专业复核依据','compliance_reference','','text','required minlength="2" maxlength="300"')}`:''}`;
    openDialog(action==='assignment'?'登记任职变更':action==='confirm'?'登记转正':'登记已核准的延期',`<form id="emp-decision" data-action="${action}">${content}${field('生效日期','effective_on',today(),'date','required')}${field('批准依据或决定编号','approval_reference','','text','required minlength="2" maxlength="300"')}<label>办理说明<textarea name="note" aria-label="办理说明" required minlength="2" maxlength="1000"></textarea></label>${evidence()}${confirmCheck}<div class="form-footer"><button class="primary">核对并保存决定</button></div></form>`);
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-employment],[data-emp]');if(!button)return;button.disabled=true;
    try{if(button.dataset.employment)await open(button.dataset.employment);else if(button.dataset.emp==='private')await PrivatePeopleUI.open(s.row);else if(button.dataset.emp==='materials')await EmployeeMaterialsUI.openForAssignment(s.row.id,button.dataset.id||null);else form(button.dataset.emp,button.dataset.id);}
    catch(error){notice(error.message,true);}finally{if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    if(!event.target.id.startsWith('emp-'))return;event.preventDefault();
    const form=event.target,button=event.submitter,fd=new FormData(form),id=s.row.id;
    form._key ||= crypto.randomUUID();button.disabled=true;
    try{
      if(form.id==='emp-upload'){
        const file=fd.get('original');
        if(!file||!file.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的原件。');
        const response=await fetch(base()+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form._key,'X-Record-Version':String(s.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason'))},body:file});
        const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'原件未保存，请核对文件后重试。');
      }else if(form.id==='emp-cancel')await api(base()+'/assignments/'+form.dataset.id+'/cancel',{key:form._key,version:s.row.version,note:fd.get('note'),confirmed:fd.has('confirmed')});
      else{
        const evidence_ids=fd.getAll('evidence_ids');if(!evidence_ids.length)throw new Error('请至少选择一件已核对的原件。');
        const action=form.id==='emp-correction'?'correct':form.dataset.action;
        const payload={key:form._key,version:s.row.version,effective_on:fd.get('effective_on'),note:fd.get('note'),approval_reference:fd.get('approval_reference'),evidence_ids,confirmed:fd.has('confirmed')};
        if(['assignment','correct'].includes(action))Object.assign(payload,{role:fd.get('role'),department:fd.get('department'),location:fd.get('location')});
        else Object.assign(payload,{decision:action,evaluation:fd.get('evaluation'),new_end:fd.get('new_end')||null,compliance_reference:fd.get('compliance_reference')||''});
        if(action==='correct')Object.assign(payload,{expected_event_id:form.dataset.previous,scope:form.dataset.scope});
        if(fd.get('material_context_id'))payload.material_context_id=fd.get('material_context_id');
        await api(base()+'/'+(action==='correct'?'assignments/'+form.dataset.id+'/correct':action==='assignment'?'assignment':'probation'),payload);
      }
      await refresh();await open(id);notice('人事办理记录已保存。');
    }catch(error){notice(error.message,true);}finally{if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="emp-"]');if(form)delete form._key;});
  document.addEventListener('change',event=>{
    const form=event.target.closest('form[id^="emp-"]');if(form)delete form._key;
    if(event.target.name!=='material_context_id')return;
    const ctx=s.row.data.assignment_material_contexts?.[event.target.value];if(!ctx)return;
    for(const key of ['role','department','location'])form.elements[key].value=ctx.after[key];
    form.elements.effective_on.value=ctx.effective_on;form.elements.approval_reference.value=ctx.approval_reference;
    form.elements.note.value=ctx.note;
    form.querySelectorAll('[name="evidence_ids"]').forEach(input=>input.checked=ctx.evidence_ids.includes(input.value));
  });
  async function openFromReminder(id){
    const generation=++readGeneration,csrf=state.csrf,navigation=state.navigationGeneration||0;
    const rendered=state.renderedPage||state.page,expected=navigation+(rendered!=='people'?1:0);
    state.page='people';await refresh();
    if(generation!==readGeneration||state.page!=='people'||state.csrf!==csrf
        ||(state.navigationGeneration||0)!==expected||$('#workspace')?.hidden)return false;
    return open(id);
  }
  async function openPreparedDecision(id,contextId){
    if(!await open(id))return;const ctx=s.row.data.assignment_material_contexts?.[contextId];
    if(!ctx||ctx.status!=='prepared'){notice('请重新核对目标材料和任职记录后办理。',true);return;}
    form(ctx.correction_event_id?'correct':'assignment',ctx.correction_event_id);
    const select=document.querySelector('form[id^="emp-"] [name="material_context_id"]');
    if(!select){notice('原任职决定已变化，请重新打开对应记录核对。',true);return;}
    select.value=contextId;select.dispatchEvent(new Event('change',{bubbles:true}));
  }
  return {open,openFromReminder,openPreparedDecision};
})();
