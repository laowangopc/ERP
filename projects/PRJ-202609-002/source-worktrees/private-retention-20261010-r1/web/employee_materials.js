'use strict';
const EmployeeMaterialsUI=(()=>{
  const stages={onboarding:'入职办理',record:'在职档案',probation:'转正办理',assignment:'任职变更',offboarding:'离职交接'};
  const labels={missing:'待补交',not_applicable:'本阶段不适用',applicability_unknown:'适用条件待确认',facts_changed:'人员资料变化，需重新核对',waived:'已登记不补收依据',accepted:'原件已核对',original_unavailable:'原件需重新核对',archived:'原核对记录（仅查看，不作为本次办理依据）'};
  const actions={accept:'核对补交或更换材料',waive:'登记不补收依据',followup:'安排补收',reopen:'重新打开材料',assignment_adopt:'材料随任职决定生效'};
  const contextStates={prepared:'待登记决定',used:'已关联决定',applied:'已生效留档',cancelled:'已撤销留档'};
  const s={row:null,stage:null,assessment:null,originals:[],context:null,corrections:[]};
  let opening=0;
  const view=()=>({page:state.page,body:document.querySelector('#dialog-body').firstElementChild,
    dialog:document.querySelector('#detail'),wasOpen:document.querySelector('#detail').open});
  const owns=v=>state.page===v.page&&document.querySelector('#dialog-body').firstElementChild===v.body&&(!v.wasOpen||v.dialog.open);
  document.querySelector('#detail').addEventListener('close',()=>opening++);
  const base=()=>'/api/people/employment/'+s.row.id;
  const button=(text,action,key='')=>`<button type="button" data-mat="${action}" data-key="${esc(key)}">${esc(text)}</button>`;
  const input=(label,name,value='',type='text',extra='')=>`<label>${esc(label)}<input name="${name}" aria-label="${esc(label)}" value="${esc(value)}" type="${type}" ${extra}></label>`;
  async function open(id,stage,contextId=null,stillOwned=()=>true){
    const ticket=++opening,origin=view();
    const query=new URLSearchParams();if(stage)query.set('stage',stage);if(contextId)query.set('context_id',contextId);
    const [detail,evidence]=await Promise.all([api('/api/people/employment/'+id+'/materials'+(query.size?'?'+query:'')),api('/api/people/employment/'+id)]);
    if(ticket!==opening||!owns(origin)||!stillOwned())return false;
    Object.assign(s,{row:detail.employee,stage:detail.stage,assessment:detail.assessment,originals:evidence.originals,context:detail.context,corrections:evidence.assignment_corrections||[]});
    const catalog=s.row.data.material_catalog;
    const historical=!!s.context&&['applied','cancelled'].includes(s.context.status);
    const stale=!!s.context&&['context_stale','invalid'].includes(s.assessment.status);
    const contexts=Object.values(s.row.data.assignment_material_contexts||{}).sort((a,b)=>b.at.localeCompare(a.at));
    const selector=contexts.length?`<label class="section-gap">核对哪份材料<select id="material-context" aria-label="核对哪份材料"><option value="">当前员工材料</option>${contexts.map(c=>`<option value="${esc(c.id)}" ${c.id===contextId?'selected':''}>${esc(c.after.role)} · ${esc(c.effective_on)} · ${esc(contextStates[c.status]||'请核对')}</option>`).join('')}</select></label>`:'';
    const contextInfo=s.context?`<section class="note-block"><h3>${s.context.scope==='historical'?'历史任职更正的目标材料':'目标岗位材料'}</h3><p>${esc(s.context.after.role)} · ${esc(s.context.after.department||'部门未登记')} · ${esc(s.context.after.location||'地点未登记')} · 生效日期 ${esc(s.context.effective_on)}</p><p>批准依据：${esc(s.context.approval_reference)} · ${esc(contextStates[s.context.status]||'请核对')}</p><p>${historical?'这份目标核对仅供回溯，不作为新决定依据；原件和当时核对历史保留。':stale?'清单或任职资料已变化，原核对仅可查看；请撤销旧核对后按最新资料重新准备目标材料。':s.context.status==='used'?'目标核对已关联任职决定，请从任职记录查看计划和生效结果，不要重复登记。':'目标材料独立核对，不覆盖当前员工材料。材料齐全后仍需由你确认任职决定。'}</p></section>`:'';
    const editable=!s.context||(['prepared','used'].includes(s.context.status)&&!['context_stale','invalid'].includes(s.assessment.status));
    const visibleItems=s.assessment.items.length?s.assessment.items:(s.context?.requirements||[]).map(r=>{
      const entry=s.context.entries[r.key];
      return {...r,status:'archived',ready:false,followup:entry.followup,
        original:s.originals.find(o=>o.id===entry.original_id&&!o.error)};
    });
    const items=visibleItems.map(item=>{
      const entry=(s.context?.entries||catalog.entries)[item.key];
      return `<article class="wf-material"><h3>${esc(item.label)}</h3><p>${esc(labels[item.status]||'待核对')} · ${item.required?'必收材料':'可选材料'}</p>${item.original?`<p>当前原件：${esc(item.original.filename)}</p><a href="${base()}/originals/${encodeURIComponent(item.original.id)}">下载核对原件</a>`:''}${item.followup?`<p class="note-block">补收负责人：${esc(item.followup.responsible)} · 约定 ${esc(item.followup.due)} · ${item.ready?'已核对':'待跟进'}</p>`:''}<div class="actions">${button('补交或更换后核对','accept',item.key)}${button('不需补收','waive',item.key)}${button('安排补收','followup',item.key)}${button('重新核对','reopen',item.key)}</div><details><summary>补交与核对历史（${entry.history.length}）</summary>${entry.history.map(event=>`<div class="note-block"><p>${esc(actions[event.action]||'材料核对')} · ${esc(event.actor)}</p><p>${esc(event.note)}</p>${event.approval_reference?`<p>依据：${esc(event.approval_reference)}</p>`:''}${event.previous.original_id?`<a href="${base()}/originals/${encodeURIComponent(event.previous.original_id)}">下载此前核对原件</a>`:''}</div>`).join('')||'<p>尚未登记补交或核对。</p>'}</details></article>`;
    }).join('');
    openDialog(s.row.data.name+' · 员工材料与档案',`<section class="wf-case-intro"><h3>${esc(stages[s.stage])}</h3><p class="${s.assessment.ready?'':'note-block'}">${esc(s.assessment.message)}</p><p>先确认材料清单，再安排补收或核对原件。材料只保存在人力资料中。</p></section>${selector}${contextInfo}<div class="actions">${button(catalog?'修订材料清单':'登记材料清单','catalog')}${button('上传材料原件','upload')}${s.row.data.status==='active'?button('准备目标岗位材料','prepare'):''}${s.context?.status==='prepared'?button('撤销这份目标核对','cancel-context'):''}${s.context?.status==='prepared'&&s.assessment.ready?button('登记这次任职决定','commit-context'):''}${s.context?button('查看任职记录','employment'):''}</div>${!s.context?`<label class="section-gap">查看办理阶段<select id="material-stage" aria-label="查看办理阶段">${Object.entries(stages).map(([key,name])=>`<option value="${key}" ${key===s.stage?'selected':''}>${esc(name)}</option>`).join('')}</select></label>`:''}<p class="small muted">清单和例外必须有人工批准依据。系统不代作专业判断；请勿上传工资、健康或身份证件资料。</p>${catalog?`<p>第 ${catalog.revision} 版员工清单 · 经办 ${esc(catalog.actor)} · 批准依据 ${esc(catalog.approval_reference)}</p>${!catalog.requirements.length?`<p class="note-block">已登记空清单原因：${esc(catalog.empty_reason)}</p>`:''}`:''}<section class="wf-materials">${items||'<p>请按上方提示核对清单、目标和办理阶段。</p>'}</section>${!editable?'<p>这份目标核对已经留档，不能改写原核对结果。</p>':''}<details class="section-gap"><summary>原件库与清单修订历史</summary>${s.originals.map(o=>o.error?`<p class="note-block">${esc(o.error)}</p>`:`<p>${esc(o.filename)} · <a href="${base()}/originals/${encodeURIComponent(o.id)}">下载原件</a></p>`).join('')||'<p>暂无原件。</p>'}${(s.row.data.material_catalog_history||[]).map(old=>`<p>此前第 ${old.revision} 版 · ${old.requirements.length} 项 · ${esc(old.note)} · ${esc(old.actor)}</p>`).join('')}</details>`);
    if(!editable)document.querySelectorAll('[data-mat="accept"],[data-mat="waive"],[data-mat="followup"],[data-mat="reopen"]').forEach(b=>b.hidden=true);
    return true;
  }
  function catalogRow(requirement){
    const r=requirement||{key:'m_'+crypto.randomUUID().replaceAll('-',''),label:'',stages:[s.stage],required:true,when:{}};
    return `<fieldset data-material-row="${esc(r.key)}"><legend>材料条目</legend>${input('材料名称','label',r.label,'text','required minlength="2" maxlength="80"')}<div class="actions">${Object.entries(stages).map(([key,label])=>`<label class="check"><input type="checkbox" name="stages" value="${key}" ${r.stages.includes(key)?'checked':''}>${esc(label)}</label>`).join('')}</div><label class="check"><input name="required" type="checkbox" ${r.required?'checked':''}>本阶段需要核对后才能完成办理</label><p class="small muted">条件按所选当前或目标任职资料同时匹配；留空表示无此限制。条件资料未登记时，需先核对或登记获批例外。</p><div class="field-grid">${input('适用岗位（可空）','role',r.when.role||'','text','maxlength="120"')}${input('适用部门（可空）','department',r.when.department||'','text','maxlength="120"')}${input('适用地点（可空）','location',r.when.location||'','text','maxlength="120"')}</div>${button('从本版清单移除','remove')}</fieldset>`;
  }
  function form(action,key){
    if(action==='prepare'){
      const d=s.row.data;
      if(!s.originals.some(o=>!o.error)){notice('请先上传核准任职决定的依据原件，再准备目标材料。',true);return;}
      openDialog('准备目标岗位材料',`<form id="mat-prepare"><p>先登记经核准的目标与原件，独立核对目标材料；此操作不会改变当前岗位或保存任职决定。</p><label>办理哪种任职事项<select name="correction_event_id" id="target-correction" aria-label="办理哪种任职事项"><option value="">新的任职变更</option>${s.corrections.map(c=>`<option value="${esc(c.id)}">${c.scope==='current'?'更正当前':'更正历史'} · ${esc(c.after.role)} · ${esc(c.effective_on)}</option>`).join('')}</select></label><div class="field-grid">${input('目标岗位','role',d.role,'text','required minlength="2" maxlength="60"')}${input('目标部门','department',d.department||'','text','maxlength="60"')}${input('目标工作地点','location',d.location||'','text','maxlength="120"')}${input('核准的目标生效日期','effective_on',today(),'date','required')}</div>${input('目标任职批准依据','approval_reference','','text','required minlength="2" maxlength="300"')}<label>目标核对说明<textarea name="note" aria-label="目标核对说明" required minlength="2" maxlength="1000"></textarea></label><fieldset><legend>选择目标任职依据原件</legend>${s.originals.filter(o=>!o.error).map(o=>`<label class="check"><input type="checkbox" name="evidence_ids" value="${esc(o.id)}">${esc(o.filename)}</label>`).join('')}</fieldset>${confirmCheck}<div class="form-footer"><button class="primary">保存并核对目标材料</button></div></form>`);return;
    }
    if(action==='cancel-context'){
      openDialog('撤销目标材料核对',`<form id="mat-cancel-context"><p>仅撤销这份尚未关联决定的目标核对，原件和办理历史保留。</p><label>撤销原因<textarea name="note" aria-label="撤销原因" required minlength="2" maxlength="1000"></textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">确认撤销目标核对</button></div></form>`);return;
    }
    if(action==='catalog'){
      const catalog=s.row.data.material_catalog;
      openDialog(catalog?'修订材料清单':'登记材料清单',`<form id="mat-catalog"><p class="note-block">保存后按本版清单核对材料；变化条目需重新核对，旧清单、原件和办理历史仍保留。待生效任职计划的材料依据变化后，需重新核准。</p><div id="material-rows">${(catalog?.requirements||[]).map(catalogRow).join('')}</div>${button('增加材料条目','add')}${input('清单批准依据','approval_reference','','text','required minlength="2" maxlength="300"')}<label>本次清单说明<textarea name="note" aria-label="本次清单说明" required minlength="2" maxlength="1000"></textarea></label><label>不另行补收材料的原因（仅空清单填写）<textarea name="empty_reason" aria-label="不另行补收材料的原因" maxlength="1000"></textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">确认保存材料清单</button></div></form>`);return;
    }
    if(action==='upload'){
      openDialog('上传员工材料原件',`<form id="mat-upload"><p>上传普通工作材料；支持文本、图片、PDF 与 Word，每件不超过 8 MB。上传后仍需选择清单条目并核对。</p><label>选择材料原件<input type="file" name="original" aria-label="选择材料原件" accept=".txt,.png,.jpg,.jpeg,.pdf,.docx" required></label><label>上传说明<textarea name="reason" aria-label="上传说明" required minlength="2" maxlength="1000"></textarea></label><div class="form-footer"><button class="primary">保存材料原件</button></div></form>`);return;
    }
    const requirement=s.row.data.material_catalog?.requirements.find(r=>r.key===key);
    if(!requirement){notice('请重新打开员工材料清单后核对。',true);return;}
    const selection=action==='accept'?`<label>本次核对原件<select name="original_id" aria-label="本次核对原件" required><option value="">请选择已上传的原件</option>${s.originals.filter(o=>!o.error).map(o=>`<option value="${esc(o.id)}">${esc(o.filename)}</option>`).join('')}</select></label><p>此前原件与核对结果会保留；补交不自动视为核对完成。</p>`:action==='followup'?`<div class="field-grid">${input('补收负责人','responsible','','text','required maxlength="80"')}${input('约定补收日期','due',today(),'date','required')}</div>`:action==='waive'?`${input('不补收的批准依据','approval_reference','','text','required minlength="2" maxlength="300"')}<p class="note-block">仅登记已经核准的例外，不代表系统判断材料无需提供。</p>`:'<p class="note-block">保存后本条材料需要重新核对；旧原件、补收安排与历史仍保留。</p>';
    openDialog(actions[action],`<form id="mat-decision" data-action="${action}" data-key="${esc(key)}"><h3>${esc(requirement.label)}</h3>${selection}<label>办理说明或原因<textarea name="note" aria-label="办理说明或原因" required minlength="2" maxlength="1000"></textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">核对并保存材料记录</button></div></form>`);
  }
  document.addEventListener('click',async event=>{
    const b=event.target.closest('[data-employee-materials],[data-mat]');if(!b)return;
    if(b.dataset.mat==='add'){delete b.closest('form')._key;document.querySelector('#material-rows').insertAdjacentHTML('beforeend',catalogRow());return;}
    if(b.dataset.mat==='remove'){delete b.closest('form')._key;b.closest('[data-material-row]').remove();return;}
    b.disabled=true;
    try{if(b.dataset.employeeMaterials)await open(b.dataset.employeeMaterials);else if(b.dataset.mat==='commit-context')await EmploymentUI.openPreparedDecision(s.row.id,s.context.id);else if(b.dataset.mat==='employment')await EmploymentUI.open(s.row.id);else form(b.dataset.mat,b.dataset.key);}
    catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  document.addEventListener('change',async event=>{
    if(event.target.id==='target-correction'){
      const c=s.corrections.find(c=>c.id===event.target.value),form=event.target.form,d=c?.after||s.row.data;
      for(const key of ['role','department','location'])form.elements[key].value=d[key]||'';
      form.elements.effective_on.value=c?.effective_on||today();return;
    }
    if(!['material-stage','material-context'].includes(event.target.id))return;
    try{if(event.target.id==='material-context')await open(s.row.id,event.target.value?'assignment':null,event.target.value||null);else await open(s.row.id,event.target.value);}catch(error){notice(error.message,true);}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!form.id.startsWith('mat-'))return;event.preventDefault();
    const fd=new FormData(form),b=event.submitter,id=s.row.id,stage=s.stage,page=state.page;
    const stillOwned=()=>form.isConnected&&!!form.closest('dialog')?.open&&state.page===page;
    form._key ||= crypto.randomUUID();b.disabled=true;
    try{
      const common={key:form._key,version:s.row.version,confirmed:fd.has('confirmed')};
      let selectedContext=s.context?.id||null;
      if(form.id==='mat-prepare'){
        const evidence_ids=fd.getAll('evidence_ids');if(!evidence_ids.length)throw new Error('请至少选择一件核准任职依据原件。');
        const payload={...common,role:fd.get('role'),department:fd.get('department'),location:fd.get('location'),effective_on:fd.get('effective_on'),approval_reference:fd.get('approval_reference'),note:fd.get('note'),evidence_ids};
        const correction=s.corrections.find(c=>c.id===fd.get('correction_event_id'));
        if(correction)Object.assign(payload,{correction_event_id:correction.id,expected_event_id:correction.expected_event_id,scope:correction.scope});
        const before=new Set(Object.keys(s.row.data.assignment_material_contexts||{}));
        const row=await api(base()+'/materials/assignment-contexts',payload);
        selectedContext=Object.keys(row.data.assignment_material_contexts).find(id=>!before.has(id));
        if(!selectedContext)throw new Error('记录已保存，请重新打开员工材料并选择对应的目标核对。');
      }else if(form.id==='mat-cancel-context'){
        await api(base()+'/materials/assignment-contexts/'+encodeURIComponent(s.context.id)+'/cancel',{...common,note:fd.get('note')});
      }else if(form.id==='mat-catalog'){
        const requirements=[...form.querySelectorAll('[data-material-row]')].map(row=>({
          key:row.dataset.materialRow,label:row.querySelector('[name="label"]').value,
          stages:[...row.querySelectorAll('[name="stages"]:checked')].map(input=>input.value),
          required:row.querySelector('[name="required"]').checked,
          when:Object.fromEntries(['role','department','location'].map(key=>[key,row.querySelector(`[name="${key}"]`).value.trim()]).filter(([,value])=>value))}));
        if(requirements.length>40)throw new Error('材料清单最多 40 项，请核对后再保存。');
        if(requirements.some(r=>!r.stages.length))throw new Error('每条材料都需选择适用的办理阶段。');
        if(!requirements.length&&String(fd.get('empty_reason')).trim().length<10)throw new Error('请说明各办理阶段为何不另行补收材料，并填写批准依据。');
        await api(base()+'/materials/catalog',{...common,requirements,approval_reference:fd.get('approval_reference'),note:fd.get('note'),empty_reason:fd.get('empty_reason')||''});
      }else if(form.id==='mat-upload'){
        const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的原件。');
        const response=await fetch(base()+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form._key,'X-Record-Version':String(s.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason'))},body:file});
        const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'原件未保存，请核对文件后重试。');
      }else{
        const action=form.dataset.action,payload={...common,action,note:fd.get('note')};
        if(s.context)payload.context_id=s.context.id;
        if(action==='accept')payload.original_id=fd.get('original_id');
        if(action==='waive')payload.approval_reference=fd.get('approval_reference');
        if(action==='followup')Object.assign(payload,{responsible:fd.get('responsible'),due:fd.get('due')});
        await api(base()+'/materials/'+encodeURIComponent(form.dataset.key),payload);
      }
      const reopen=stillOwned();await refresh();
      if(reopen&&stillOwned())await open(id,selectedContext?'assignment':stage,selectedContext,stillOwned);
      notice('员工材料记录已保存。');
    }catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  function changed(event){const form=event.target.closest('form[id^="mat-"]');if(form)delete form._key;}
  document.addEventListener('input',changed);
  document.addEventListener('change',changed);
  async function openFromReminder(id,key,contextId=null){
    const target=key?.match(/^context_([0-9a-f-]{36})_(.+)$/);
    if(target){contextId=target[1];key=target[2];}
    state.page='people';const origin=view();await refresh();
    if(!owns(origin)||await open(id,contextId?'assignment':null,contextId)===false)return;
    if(key&&!contextId&&!s.assessment.items.some(item=>item.key===key)){
      const requirement=s.row.data.material_catalog?.requirements.find(item=>item.key===key);
      if(requirement)await open(id,requirement.stages[0]);
    }
  }
  async function openForAssignment(id,correctionId=null){
    if(await open(id,'assignment')===false)return;form('prepare');
    if(correctionId){const select=document.querySelector('#target-correction');if(select){select.value=correctionId;select.dispatchEvent(new Event('change',{bubbles:true}));}}
  }
  return {open,openFromReminder,openForAssignment};
})();
