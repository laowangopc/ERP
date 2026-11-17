'use strict';
const PeoplePolicyUI=(()=>{
  const root='/api/people/policies';
  const s={rows:[],row:null,originals:[],check:null};
  const states={draft:'待登记审批',active:'正在使用',superseded:'旧版',retired:'已停用'};
  const field=(label,name,value='',type='text',extra='')=>`<label>${esc(label)}<input name="${name}" type="${type}" value="${esc(value)}" ${extra}></label>`;
  const button=(label,action,id='')=>`<button type="button" data-policy="${action}" ${id?`data-id="${esc(id)}"`:''}>${esc(label)}</button>`;
  const footer=label=>`<div class="form-footer"><button class="primary">${esc(label)}</button></div>`;
  const clause=()=>`<fieldset class="policy-clause"><legend>制度内容与材料</legend>${field('小标题','heading','','text','required minlength="2" maxlength="80"')}<label>制度原文摘录<textarea name="text" minlength="10" maxlength="1200" required></textarea></label>${field('查找词（用逗号分隔）','keywords','','text','required maxlength="400" placeholder="例如：请假，申请材料"')}<label>原文要求的材料（每行一项，可不填）<textarea name="materials" maxlength="1200"></textarea></label></fieldset>`;
  const split=(value,separator)=>String(value||'').split(separator).map(item=>item.trim()).filter(Boolean);
  const sourceLink=(id,source)=>`<p class="small">原件：<a href="${root}/${encodeURIComponent(id)}/originals/${encodeURIComponent(source.original.id)}" download>${esc(source.original.filename)}</a> · ${esc(source.locator)}</p><p class="small muted">${source.method==='exact-text-and-human'?'文本内容匹配，并已登记人工核对':'已登记人工对照原件；未自动核验内容'} · 核对人 ${esc(source.actor)} · ${esc(source.on)}</p>`;
  const citation=item=>`<div class="note-block"><strong>${esc(item.title)} · 第 ${esc(item.revision)} 版 · 第 ${esc(item.clause)} 条</strong><p>${esc(item.heading)}：${esc(item.text)}</p><p>${item.materials.length?'原文列出的材料：'+item.materials.map(esc).join('、'):'这条原文未列材料。'}</p><p class="small muted">原文来源：${esc(item.source_reference)} · 生效日 ${esc(item.effective_on)} · 审批依据 ${esc(item.approval_reference)}</p>${item.source?sourceLink(item.policy_id,item.source):''}${button('查看制度版本','open',item.policy_id)}</div>`;
  const citations=(evidence,stale=false)=>(evidence||[]).filter(item=>item.kind==='hr_policy_clause').map(item=>`<details><summary>${esc(item.label)}${stale?'（历史依据，请勿直接沿用）':''}</summary>${citation(item.citation)}</details>`).join('');

  async function list(){
    s.rows=await api(root);
    openDialog('制度与材料查找',`<p>只显示已登记审批并正在使用的制度原文。没有依据时会提示你先核对制度；这里不判断劳动法或审批是否正确。</p><form id="policy-ask"><label>想查什么？<input name="question" minlength="2" maxlength="200" placeholder="例如：请假需要什么材料" required></label>${footer('查找制度原文')}</form><div id="policy-answer" role="status"></div><div class="actions section-gap">${button('登记制度摘录','new')}</div><section class="section-gap"><h3>制度版本</h3>${s.rows.map(row=>`<div class="record"><div class="record-main"><p class="record-title">${esc(row.data.title)} · 第 ${esc(row.data.revision)} 版</p><p class="small muted">${esc(row.data.code)} · ${esc(states[row.data.status]||'待核对')} · 生效日 ${esc(row.data.effective_on)}</p></div>${button('查看','open',row.id)}</div>`).join('')||'<p class="muted">尚未登记制度。请先取得已确认的制度原文和审批依据。</p>'}</section>`);
  }

  async function open(id){
    const result=await api(root+'/'+encodeURIComponent(id)+'/sources');s.row=result.record;s.originals=result.originals;s.check=result.source_check;const d=s.row.data;
    openDialog(d.title,`<p>${esc(d.code)} · 第 ${esc(d.revision)} 版 · ${esc(states[d.status]||'待核对')}</p><p class="small muted">原文来源：${esc(d.source_reference)} · 生效日 ${esc(d.effective_on)}${d.expires_on?' · 截止日 '+esc(d.expires_on):''}</p>${d.approval_reference?`<p class="small muted">登记的审批依据：${esc(d.approval_reference)}</p>`:''}${s.check.ready?'':'<p class="note-block">'+s.check.problems.map(esc).join('；')+(d.status!=='draft'?' 原记录继续保留；补齐依据请登记新版本。':'')+'</p>'}<section class="section-gap"><h3>制度原件</h3>${s.originals.map(item=>`<p>${item.error?esc(item.error):`<a href="${root}/${encodeURIComponent(id)}/originals/${encodeURIComponent(item.id)}" download>${esc(item.filename)}</a> · ${(item.size/1024).toFixed(1)} KB`}</p>`).join('')||'<p>尚未上传原件。</p>'}</section><section class="section-gap"><h3>原文与材料</h3>${d.clauses.map((item,index)=>`<div class="note-block"><strong>第 ${index+1} 条 · ${esc(item.heading)}</strong><p>${esc(item.text)}</p><p class="small">${item.materials.length?'原文列出的材料：'+item.materials.map(esc).join('、'):'这条原文未列材料。'}</p>${(d.source_reviews||[]).find(source=>source.clause===index+1)?sourceLink(id,d.source_reviews.find(source=>source.clause===index+1)):''}</div>`).join('')}</section><div class="actions section-gap">${d.status==='draft'?button('上传制度原件','upload')+button('核对摘录与原件','sources')+(s.check.ready?button('登记已有审批并启用','activate'):''):''}${d.status==='active'?button('停用此版本','retire'):''}${button('返回制度列表','list')}</div>`);
  }

  function uploadForm(){openDialog('上传制度原件',`<form id="policy-upload"><p>原件保存在人力资料中，不发送云模型。请勿上传员工个人资料。单件最大 8 MB。</p><label>选择制度原件<input name="original" type="file" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg" required></label><label>上传说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label>${footer('保存原件')}</form>`);}
  function sourceForm(){
    const originals=s.originals.filter(item=>!item.error);if(!originals.length)throw new Error('请先上传可读取的制度原件。');
    openDialog('核对摘录与原件',`<form id="policy-sources"><p>请逐条对照原件，核对摘录、材料名称和位置。文本文件会检查内容匹配；图片、PDF 和 Word 仅登记你的人工核对，不自动证明内容或审批真实。</p>${s.row.data.clauses.map((item,index)=>`<fieldset><legend>第 ${index+1} 条 · ${esc(item.heading)}</legend><p>${esc(item.text)}</p><label>对应原件<select name="original-${index}" required>${originals.map(file=>`<option value="${esc(file.id)}">${esc(file.filename)}</option>`).join('')}</select></label>${field('页码或原文位置','locator-'+index,'','text','required minlength="2" maxlength="160"')}</fieldset>`).join('')}${confirmCheck}${footer('确认已对照原件')}</form>`);
  }

  function newForm(){
    openDialog('登记制度摘录',`<form id="policy-new"><p>请对照已确认的制度原文填写，勿录入员工个人资料。保存后先核对，再登记已有审批依据并启用。</p><div class="field-grid">${field('制度编号','code','','text',realData?'required maxlength="40"':'required placeholder="TEST-HR-01" pattern="TEST-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"')}${field('版本序号','revision','1','number','required min="1" max="999"')}${field('制度名称','title','','text','required minlength="2" maxlength="120"')}${field('原文来源或文件编号','source_reference','','text','required minlength="2" maxlength="240"')}${field('生效日期','effective_on',today(),'date','required')}${field('截止日期（可不填）','expires_on','','date')}</div><div id="policy-clauses">${clause()}</div><div class="actions">${button('添加另一条内容','add-clause')}</div>${realData?'':testCheck}${footer('保存待核对版本')}</form>`);
  }

  function decision(action){
    if(!s.row)return;
    const activate=action==='activate';
    openDialog(activate?'登记已有审批并启用':'停用制度版本',`<form id="policy-${action}"><p>${activate?'只有取得制度审批结果后才能启用。系统不会核验审批的真实性；启用后，查找结果会引用本版原文。':'停用后，这一版将不再出现在查找结果中，历史记录仍保留。'}</p>${activate?field('审批依据或编号','approval_reference','','text','required minlength="2" maxlength="240"'):'<label>停用原因<textarea name="reason" minlength="2" maxlength="500" required></textarea></label>'}${confirmCheck}${footer(activate?'确认启用':'确认停用')}</form>`);
  }

  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-policy]');if(!target)return;target.disabled=true;
    try{const action=target.dataset.policy;
      if(action==='list')await list();
      else if(action==='open')await open(target.dataset.id);
      else if(action==='new')newForm();
      else if(action==='upload')uploadForm();
      else if(action==='sources')sourceForm();
      else if(action==='add-clause')$('#policy-clauses').insertAdjacentHTML('beforeend',clause());
      else if(action==='activate'||action==='retire')decision(action);
    }catch(error){notice(error.message,true);}finally{if(target.isConnected)target.disabled=false;}
  });

  document.addEventListener('submit',async event=>{
    const form=event.target;if(!form.id.startsWith('policy-'))return;
    event.preventDefault();const submit=event.submitter;submit.disabled=true;form._key ||= crypto.randomUUID();
    try{
      const fd=new FormData(form);let result;
      if(form.id==='policy-ask'){
        const answer=await api(root+'/ask',{question:fd.get('question')});
        $('#policy-answer').innerHTML=answer.status==='source_unavailable'?'<p class="note-block">正在使用的制度缺少可核对的原件，暂不提供摘录答案。请查看制度版本并补齐新版本依据。</p>':answer.status==='no_policy'?'<p class="note-block">目前没有正在使用的制度，请先核对并启用有审批依据的版本。</p>':answer.status==='no_match'?'<p class="note-block">没有找到相关原文。请换一个制度关键词，或核对制度版本。</p>':answer.matches.map(citation).join('');
        return;
      }
      if(form.id==='policy-upload'){
        const file=fd.get('original');if(!file||!file.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的原件。');
        const response=await fetch(root+'/'+encodeURIComponent(s.row.id)+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form._key,'X-Record-Version':String(s.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason'))},body:file});
        result=await response.json();if(!response.ok){if(response.status===401)showLogin();throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'原件未保存，请核对文件后重试。');}
      }else if(form.id==='policy-sources'){
        const clauses=s.row.data.clauses.map((item,index)=>({clause:index+1,original_id:fd.get('original-'+index),locator:fd.get('locator-'+index)}));
        result=await api(root+'/'+encodeURIComponent(s.row.id)+'/sources',{key:form._key,version:s.row.version,clauses,confirmed:fd.has('confirmed')});
      }else if(form.id==='policy-new'){
        const clauses=[...form.querySelectorAll('.policy-clause')].map(part=>({heading:part.querySelector('[name="heading"]').value,text:part.querySelector('[name="text"]').value,keywords:split(part.querySelector('[name="keywords"]').value,/[，,\n]/),materials:split(part.querySelector('[name="materials"]').value,/\r?\n/)}));
        result=await api(root,{key:form._key,code:fd.get('code'),revision:Number(fd.get('revision')),title:fd.get('title'),source_reference:fd.get('source_reference'),effective_on:fd.get('effective_on'),expires_on:fd.get('expires_on')||null,clauses,synthetic:realData?false:fd.has('synthetic')});
      }else{
        const body={key:form._key,version:s.row.version,confirmed:fd.has('confirmed')};
        result=await api(root+'/'+encodeURIComponent(s.row.id)+'/'+(form.id==='policy-activate'?'activate':'retire'),form.id==='policy-activate'?{...body,approval_reference:fd.get('approval_reference')}:{...body,reason:fd.get('reason')});
      }
      await open(result.id);notice('制度记录已保存，请核对当前状态。');
    }catch(error){notice(error.message,true);}finally{if(submit.isConnected)submit.disabled=false;}
  });

  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="policy-"]');if(form)delete form._key;});
  return {list,open,citation,citations};
})();
