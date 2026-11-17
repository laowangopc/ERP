'use strict';
// Native HR evidence. Deliberately separate from both generic SOP and time forms.
const TimePolicyUI=(()=>{
  const root='/api/people/time-requests';
  const s={context:null,links:[],policies:[],selected:null,generation:0};
  const stages={decision:'登记审核结果',actual:'登记实际结果'};
  const statuses={provided:'已登记人工对照',missing:'待补充原件',unreadable:'原件需要重新核对'};
  const button=(label,action,value='')=>`<button type="button" data-hrtime="${action}" data-value="${esc(value)}">${esc(label)}</button>`;
  const option=(value,label)=>`<option value="${esc(value)}">${esc(label)}</option>`;
  const select=(label,name,options)=>`<label>${esc(label)}<select name="${name}" required><option value="">请选择</option>${options}</select></label>`;
  const reason=(label='核对说明')=>`<label>${esc(label)}<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label>`;
  const footer=label=>`<div class="form-footer"><button class="primary">${esc(label)}</button>${button('返回办理记录','back')}</div>`;
  const inputLink=link=>({policy_id:link.policy_id,policy_version:link.policy_version,clause:link.clause,stage:link.stage});

  function panel(context){
    s.context=context;s.generation++;
    const row=context.record,check=context.policy_check,editable=['requested','approved','recorded'].includes(row.data.status);
    const problems=check?[...new Set([...check.problems,...check.sources.flatMap(source=>source.problems)])]:[];
    return `<section class="section-gap"><h3>本事项的制度与实际材料</h3><p class="small muted">由你对照原文选择适用阶段，再逐项登记实际原件。系统不判断制度适用、审批权限或材料真实性。</p>${problems.length?`<p class="note-block">${problems.map(esc).join('；')}</p>`:''}${check?.needs_recheck?'<p class="note-block">已登记结果的依据需要重新核对。原审核和实际结果保留，不会自动撤销；请先查看制度与材料，再保存重新核对记录。</p>':''}${check?check.sources.map(source=>`<details class="note-block"><summary>${esc(source.citation.title)} · 第 ${esc(source.citation.revision)} 版 · ${esc(stages[source.stage])}${source.problems.length?' · 原引用需重核':''}</summary><p>${esc(source.citation.text)}</p><p class="small">原文来源：${esc(source.citation.source_reference)}；登记的审批依据：${esc(source.citation.approval_reference)}</p><p class="small"><a href="/api/people/policies/${encodeURIComponent(source.citation.policy_id)}/originals/${encodeURIComponent(source.citation.source.original.id)}" download>下载制度原件</a> · ${esc(source.citation.source.locator)}</p></details>`).join(''):'<p>尚未关联制度。办理结果仅按已有线下依据登记，不表示通过制度适用核验。</p>'}${check?.requirements.length?`<div>${check.requirements.map((item,index)=>`<div class="record"><div class="record-main"><p class="record-title">${esc(item.material)}</p><p class="small muted">${esc(stages[item.stage])} · ${esc(statuses[item.status]||'待核对')}</p>${item.proof?.original?`<p class="small"><a href="${root}/${encodeURIComponent(row.id)}/originals/${encodeURIComponent(item.proof.original.id)}" download>${esc(item.proof.original.filename)}</a></p>`:''}${item.error?`<p class="small">${esc(item.error)}</p>`:''}</div>${editable?button('选择并核对原件','material',String(index)):''}</div>`).join('')}</div>`:''}<div class="actions section-gap">${editable?button('选择或调整本事项制度','bind')+button('上传本事项原件','upload'):''}${check?.needs_recheck&&['approved','recorded'].includes(row.data.status)?button('重新核对已登记结果','review'):''}<a class="button" href="${root}/${encodeURIComponent(row.id)}/export" download="time-request-${esc(row.id)}.json">下载办理记录</a><a class="button" href="${root}/${encodeURIComponent(row.id)}/archive-package" download>下载办理资料包</a></div><p class="small muted">资料包保留本事项原件和历史制度引用，可离线核对文件是否完整；下载不等于专业归档或审批已核验。</p><details class="section-gap"><summary>本事项已保存的原件（${context.originals.length}）</summary>${context.originals.map(file=>`<p>${file.error?esc(file.error):`<a href="${root}/${encodeURIComponent(row.id)}/originals/${encodeURIComponent(file.id)}" download>${esc(file.filename)}</a> · ${(file.size/1024).toFixed(1)} KB`}</p>`).join('')||'<p>尚未上传原件。</p>'}</details></section>`;
  }
  async function bind(){
    s.links=(s.context.record.data.policy_links||[]).map(link=>({...inputLink(link),citation:link.citation}));
    const generation=++s.generation;
    const rows=await api('/api/people/policies');
    if(generation!==s.generation)return;
    s.policies=rows.filter(row=>row.data.status==='active'&&row.data.effective_on<=today()&&(!row.data.expires_on||row.data.expires_on>=today()));
    paintLinks();
  }
  function paintLinks(){
    s.selected=null;s.generation++;
    openDialog('选择本事项的制度与阶段',`<p>请按线下确认的适用依据选择；不会自动认定员工符合制度。新版本不会自动接替旧版本，变更后须重新核对材料及已登记结果。</p><h3>本次准备保存的关联</h3>${s.links.map((link,index)=>`<section class="note-block"><p>${esc(link.citation.title)} · 第 ${esc(link.citation.revision)} 版 · 第 ${esc(link.clause)} 条 → ${esc(stages[link.stage])}</p>${button('从本次关联中移除','remove',String(index))}</section>`).join('')||'<p>尚未选择关联。</p>'}<form id="hr-time-links-add">${select('当前制度','policy_id',s.policies.map(row=>option(row.id,row.data.title+' · 第 '+row.data.revision+' 版')).join(''))}<div id="hr-time-link-fields"></div><div class="form-footer"><button>加入本次关联（尚未保存）</button></div></form><form id="hr-time-links-save" class="section-gap"><p class="note-block">保存会替换当前关联；未改变的条目保留已核对材料，新条目需重新补件。已审核事项不能清空全部制度依据。原审核与实际结果始终留存。</p>${reason('关联或调整原因')}${confirmCheck}${footer('确认保存制度关联')}</form>`);
  }
  function form(action,value){
    const context=s.context;if(!context)return;
    if(action==='upload')openDialog('上传本事项原件',`<form id="hr-time-upload"><p>上传本次办理的实际材料，每件不超过 8 MB。不要上传无关员工的资料；材料只保存在人力事项，不发送云模型。</p><label>选择原件<input name="original" type="file" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg" required></label>${reason('保存原件的说明')}${footer('保存原件')}</form>`);
    else if(action==='material'){
      const item=context.policy_check?.requirements[Number(value)];if(!item)return;
      const files=context.originals.filter(file=>!file.error);
      if(!files.length)throw new Error('请先上传本事项的实际原件，再逐项选择并核对。');
      openDialog('核对材料：'+item.material,`<form id="hr-time-material" data-index="${Number(value)}"><p>${esc(stages[item.stage])} · 请人工对照“${esc(item.material)}”，并说明所选原件如何对应。文件可读取不等于内容真实或已满足制度。</p>${select('本事项的原件','original_id',files.map(file=>option(file.id,file.filename)).join('')+option('__remove__','移除当前材料核对（原件和历史保留）'))}${reason()}${confirmCheck}${footer('保存材料核对')}</form>`);
    }else if(action==='review')openDialog('重新核对已登记结果',`<form id="hr-time-review"><p>请重新对照当前制度、实际材料和已登记的线下结果。这里只保留本人的重新核对说明，不撤销或重新批准员工事项，不验证审批权限。</p>${reason('重新核对的依据与说明')}${confirmCheck}${footer('保存重新核对记录')}</form>`);
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-hrtime]');if(!target)return;target.disabled=true;
    try{
      const action=target.dataset.hrtime;
      if(action==='back')await TimeRequestUI.open(s.context.record.id);
      else if(action==='bind')await bind();
      else if(action==='remove'){s.links.splice(Number(target.dataset.value),1);paintLinks();}
      else form(action,target.dataset.value);
    }catch(error){notice(error.message,true);}finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('change',async event=>{
    if(!event.target.closest('#hr-time-links-add'))return;
    try{
      if(event.target.name==='policy_id'){
        const generation=s.generation,id=event.target.value;s.selected=null;$('#hr-time-link-fields').innerHTML='';if(!id)return;
        const result=await api('/api/people/policies/'+encodeURIComponent(id)+'/sources');
        if(generation!==s.generation||!$('#hr-time-links-add')||$('#hr-time-links-add').elements.policy_id.value!==id)return;
        if(!result.source_check.ready)throw new Error(result.source_check.problems[0]);
        s.selected=result.record;
        $('#hr-time-link-fields').innerHTML=select('原文条目','clause',result.record.data.clauses.map((clause,index)=>option(String(index+1),'第 '+(index+1)+' 条 · '+clause.heading)).join(''))+select('核对材料的阶段','stage',Object.entries(stages).map(([key,label])=>option(key,label)).join(''))+'<div id="hr-time-excerpt"></div>';
      }else if(event.target.name==='clause'){
        const clause=s.selected?.data.clauses[Number(event.target.value)-1];
        $('#hr-time-excerpt').innerHTML=clause?`<p class="note-block">${esc(clause.text)}</p><p>该阶段要逐项核对：${clause.materials.map(esc).join('、')||'本条未列材料'}</p>`:'';
      }
    }catch(error){notice(error.message,true);}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!form.id.startsWith('hr-time-'))return;
    event.preventDefault();const submit=event.submitter,fd=new FormData(form),context=s.context;
    submit.disabled=true;form._key ||= crypto.randomUUID();
    try{
      if(form.id==='hr-time-links-add'){
        if(!s.selected||!fd.get('clause')||!fd.get('stage'))throw new Error('请先选择制度、条文和核对阶段。');
        const link={policy_id:s.selected.id,policy_version:s.selected.version,clause:Number(fd.get('clause')),stage:fd.get('stage'),citation:{title:s.selected.data.title,revision:s.selected.data.revision}};
        if(s.links.some(item=>item.policy_id===link.policy_id&&item.clause===link.clause&&item.stage===link.stage))throw new Error('同一阶段已选择这条制度，不用重复添加。');
        if(s.links.length>=20)throw new Error('本事项最多关联 20 条制度内容，请核对后再添加。');
        s.links.push(link);paintLinks();notice('已加入待保存关联；请核对后确认保存。');return;
      }
      const row=context.record,path=root+'/'+encodeURIComponent(row.id),body={key:form._key,version:row.version,confirmed:fd.has('confirmed')};let result;
      if(form.id==='hr-time-links-save')result=await api(path+'/policies',{...body,links:s.links.map(inputLink),reason:fd.get('reason')});
      else if(form.id==='hr-time-material'){
        const item=context.policy_check.requirements[Number(form.dataset.index)];
        result=await api(path+'/materials',{...body,policy_id:item.policy_id,clause:item.clause,stage:item.stage,material:item.material,original_id:fd.get('original_id')==='__remove__'?null:fd.get('original_id'),reason:fd.get('reason')});
      }else if(form.id==='hr-time-review')result=await api(path+'/review',{...body,policy_fingerprint:context.policy_check.fingerprint,note:fd.get('reason')});
      else if(form.id==='hr-time-upload'){
        const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的实际原件。');
        const response=await fetch(path+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form._key,'X-Record-Version':String(row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason'))},body:file});
        result=await response.json();if(!response.ok){if(response.status===401)showLogin();throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'原件未保存，请核对文件后重试。');}
      }else return;
      await TimeRequestUI.open(result.id);notice('本事项材料与核对记录已保存。');
    }catch(error){notice(error.message,true);}finally{if(submit.isConnected)submit.disabled=false;}
  });
  for(const name of ['input','change'])document.addEventListener(name,event=>{
    const form=event.target.closest('form[id^="hr-time-"]');if(form)delete form._key;
  });
  return {panel};
})();
