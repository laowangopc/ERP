'use strict';
const LegalLibraryUI=(()=>{
  const root='/api/legal/library/items';
  const view={rows:[],current:null,formMode:null};
  const states={draft:'待本人启用',active:'现行有效',superseded:'已被新版替代',retired:'已停用'};
  const kindName=type=>type==='template'?'合同模板':'标准条款';
  const button=(action,label,id='',extra='')=>`<button type="button" data-legal-library-action="${action}" data-id="${esc(id)}" ${extra}>${label}</button>`;
  const status=row=>states[row.status||row.data?.status]||'待核对';
  const toText=value=>String(value??'');

  async function list(){
    view.rows=await api(root);
    const section=type=>{
      const rows=view.rows.filter(row=>row.item_type===type);
      return `<section class="section-gap"><h3>${kindName(type)}</h3>${rows.map(row=>`<div class="record"><div class="record-main"><p class="record-title">${esc(row.title)}</p><p class="record-meta"><span>${esc(row.code)} · 第 ${row.revision} 版</span><span>${esc(row.category)}</span><span class="status">${status(row)}</span></p></div>${button('detail','查看与办理',row.id)}</div>`).join('')||'<p class="muted">还没有记录。</p>'}</section>`;
    };
    openDialog('合同模板与标准条款库',`<p class="note-block">由你维护适用范围和有效版本。条款库是起草参考，不自动判断法律效力，也不会替你签约。</p><div class="actions">${button('new-template','新建合同模板')}${button('new-clause','新建标准条款')}</div>${section('template')}${section('clause')}`);
  }

  async function detail(id){
    const [row,lineage]=await Promise.all([api(`${root}/${encodeURIComponent(id)}`),api(`${root}/${encodeURIComponent(id)}/lineage`)]);
    view.current=row;
    const d=row.data;
    const linked=d.item_type==='template'?`<section class="section-gap"><h3>引用的标准条款</h3>${row.linked_clauses?.length?row.linked_clauses.map(link=>`<p>${button('detail',`${esc(link.title)} · ${esc(link.code)} 第 ${link.revision} 版`,link.id)} <span class="status">${status(link)}</span></p>`).join(''):'<p class="muted">未引用标准条款。</p>'}${row.needs_review?'<p class="note-block">引用条款的有效状态或版本已变化。现行模板不能直接用于新草稿；请修订模板，重新选择现行条款并人工启用。</p>':''}</section>`:'';
    const actions=d.status==='draft'?button('edit','修改草稿',id)+button('activate','核对并启用',id):d.status==='active'?button('revise','建立修订草稿',id)+button('retire','停用现行版',id)+(d.item_type==='template'&&!row.needs_review?button('use','以此起草合同',id):''):'';
    const timeline=lineage.map(v=>`<li>第 ${v.revision} 版 · ${status(v)} · ${button('detail','查看版本',v.id)}</li>`).join('');
    openDialog(`${kindName(d.item_type)} · ${d.code}`,`<div class="wf-step-heading"><h3>${esc(d.title)}</h3><span class="status">${status(row)}</span></div><p class="small muted">${esc(d.category)} · 第 ${d.revision} 版 · 原文 SHA-256：${esc(d.source_sha256)}</p><div class="actions">${button('list','返回模板库')}${actions}</div><section class="section-gap"><h3>适用范围</h3><p>${esc(d.scope)}</p><h4>适用条件（由你核对，不自动判断）</h4><ul>${d.conditions.map(value=>`<li>${esc(value)}</li>`).join('')}</ul><h4>条款或模板原文</h4><pre class="source">${esc(d.body)}</pre><p class="small muted">来源说明：${esc(d.source_note)}</p></section>${linked}<details class="section-gap"><summary>版本历史与人工决定</summary><ol>${timeline}</ol>${d.approval?`<p>启用：${esc(d.approval.by)} · ${esc(d.approval.at)} · ${esc(d.approval.note)}</p>`:''}${d.retirement?`<p>停用：${esc(d.retirement.by)} · ${esc(d.retirement.at)} · ${esc(d.retirement.note)}</p>`:''}</details><p class="small muted">本库仅保存本地参考内容；合同字段、原件、法务结论、签署和用印仍需分别人工核对。</p>`);
  }

  async function editForm(mode,id=''){
    const row=id?await api(`${root}/${encodeURIComponent(id)}`):null;
    view.current=row;
    view.formMode=mode;
    view.rows=await api(root);
    const d=row?.data||{};
    const type=mode==='new-template'?'template':mode==='new-clause'?'clause':d.item_type;
    const clauses=view.rows.filter(item=>item.item_type==='clause'&&
      (item.status==='active'||(d.clause_ids||[]).includes(item.id)));
    const clausePicker=type==='template'?`<fieldset><legend>引用现行标准条款（可选，最多 20 条）</legend>${clauses.map(item=>`<label class="check"><input type="checkbox" name="clause_ids" value="${esc(item.id)}" ${(d.clause_ids||[]).includes(item.id)?'checked':''}><span>${esc(item.title)} · ${esc(item.code)} 第 ${item.revision} 版 · ${status(item)}</span></label>`).join('')||'<p class="small muted">还没有启用的标准条款。可先保存模板草稿，再补充引用。</p>'}</fieldset>`:'';
    const title=mode==='edit'?'修改草稿':mode==='revise'?'建立修订草稿':'新建'+kindName(type);
    openDialog(title,`<form id="ll-editor" data-mode="${esc(mode)}" data-id="${esc(id)}" data-type="${type}"><p class="note-block">适用条件仅供本人核对；正文不会自动作为法律意见或直接发送。${mode==='revise'?'新草稿启用前，原版本继续有效。':''}</p><div class="field-grid"><label>编号<input name="code" value="${esc(d.code||'')}" pattern="[A-Z0-9][A-Z0-9_\\-]{1,39}" minlength="2" maxlength="40" ${row?'readonly':''} required></label><label>分类<input name="category" value="${esc(d.category||'')}" minlength="2" maxlength="80" required></label><label class="span-all">名称<input name="title" value="${esc(d.title||'')}" minlength="2" maxlength="120" required></label></div><label>适用范围<textarea name="scope" minlength="2" maxlength="500" required>${esc(d.scope||'')}</textarea></label><label>适用条件（每行一条，至少一条）<textarea name="conditions" required>${esc((d.conditions||[]).join('\n'))}</textarea></label><label>模板或条款正文<textarea name="body" class="intake-text" minlength="15" maxlength="50000" required>${esc(d.body||(!realData?'【测试资料】\n':''))}</textarea></label><label>来源和编制说明<textarea name="source_note" minlength="2" maxlength="500" required>${esc(d.source_note||'')}</textarea></label>${clausePicker}${!realData?testCheck:''}${mode==='revise'?confirmCheck:''}<div class="form-footer"><button class="primary">${title}</button>${button(row?'detail':'list','取消',id)}</div></form>`);
  }

  function decision(action){
    const row=view.current;if(!row)return;
    const label=action==='activate'?'启用当前草稿':'停用现行版';
    openDialog(label,`<form id="ll-decision" data-action="${action}" data-id="${esc(row.id)}"><p>${esc(row.data.title)} · ${esc(row.data.code)} 第 ${row.data.revision} 版</p><p class="note-block">${action==='activate'?'启用后可作为现行起草参考；修订版启用会保留并替代旧版本。请逐项检查正文、适用范围和引用条款。':'停用后不能再用作新合同起草参考；历史记录与原文继续保留。'}</p><label>本人决定说明<textarea name="note" minlength="2" maxlength="500" required></textarea></label>${confirmCheck}<div class="form-footer"><button class="primary">${label}</button>${button('detail','返回详情',row.id)}</div></form>`);
  }

  async function useTemplate(id){
    const draft=await api(`${root}/${encodeURIComponent(id)}/draft-text`);
    newForm('legal');
    const textarea=$('#intake-form textarea[name="text"]');
    textarea.value=draft.text;
    textarea.focus();
    notice('已放入合同收件草稿；请核对并改写占位内容、对方、金额、期限和原件，未自动保存。');
  }

  document.addEventListener('click',async event=>{
    const btn=event.target.closest('[data-legal-library-action]');if(!btn)return;
    const action=btn.dataset.legalLibraryAction,id=btn.dataset.id;
    btn.disabled=true;
    try{
      if(action==='list')await list();
      else if(action==='detail')await detail(id);
      else if(action==='new-template'||action==='new-clause')await editForm(action);
      else if(action==='edit'||action==='revise')await editForm(action,id);
      else if(action==='activate'||action==='retire')decision(action);
      else if(action==='use')await useTemplate(id);
    }catch(error){notice(error.message,true);}
    finally{if(btn.isConnected)btn.disabled=false;}
  });

  document.addEventListener('submit',async event=>{
    const form=event.target;if(!form.id.startsWith('ll-'))return;
    event.preventDefault();
    const btn=event.submitter;if(btn)btn.disabled=true;
    try{
      const data=new FormData(form);
      form._key ||= crypto.randomUUID();
      if(form.id==='ll-editor'){
        const mode=form.dataset.mode,id=form.dataset.id,type=form.dataset.type;
        const payload={title:toText(data.get('title')),category:toText(data.get('category')),
          scope:toText(data.get('scope')),conditions:toText(data.get('conditions')).split(/\r?\n/).map(s=>s.trim()).filter(Boolean),
          body:toText(data.get('body')),source_note:toText(data.get('source_note')),
          clause_ids:data.getAll('clause_ids'),key:form._key,synthetic:realData?false:data.has('synthetic')};
        if(type==='clause')payload.clause_ids=[];
        if(mode==='new-template'||mode==='new-clause')Object.assign(payload,{item_type:type,code:toText(data.get('code'))});
        if(mode==='edit')payload.version=view.current.version;
        if(mode==='revise')payload.confirmed=data.has('confirmed');
        const path=mode==='edit'?`${root}/${encodeURIComponent(id)}/edit`:mode==='revise'?`${root}/${encodeURIComponent(id)}/revisions`:root;
        const saved=await api(path,payload);
        await detail(saved.id);
        notice('草稿已保存。请核对适用条件及原文，再由本人决定是否启用。');
      }else if(form.id==='ll-decision'){
        const id=form.dataset.id,action=form.dataset.action;
        const saved=await api(`${root}/${encodeURIComponent(id)}/${action}`,{
          version:view.current.version,key:form._key,note:toText(data.get('note')),confirmed:data.has('confirmed')});
        await detail(saved.id);
        notice(action==='activate'?'已人工启用并保留历史版本。':'已停用，历史记录仍保留。');
      }
    }catch(error){notice(error.message,true);}
    finally{if(btn?.isConnected)btn.disabled=false;}
  });

  return {list,detail};
})();
