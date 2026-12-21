'use strict';
const LegalLibraryUI=(()=>{
  const root='/api/legal/library/items';
  const view={rows:[],current:null,formMode:null};
  const states={draft:'待本人启用',active:'现行有效',superseded:'已被新版替代',retired:'已停用'};
  const kindName=type=>type==='template'?'合同模板':'标准条款';
  const status=row=>states[row.status||row.data?.status]||'待核对';
  const toText=value=>String(value??'');
  // React pages (frontend/src/pages/LegalLibrary.tsx) lay the data out; this module keeps
  // every read, text and write. Dialog pages are dropped when the dialog closes.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['legal-library','legal-library-detail','legal-library-editor','legal-library-decision'];
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);

  async function list(){
    view.rows=await api(root);
    show('合同模板与标准条款库','legal-library',{sections:['template','clause'].map(type=>({title:kindName(type),rows:view.rows.filter(row=>row.item_type===type).map(row=>({id:row.id,title:toText(row.title),version:`${row.code} · 第 ${row.revision} 版`,category:toText(row.category),status:status(row)}))}))});
  }

  async function detail(id){
    const [row,lineage]=await Promise.all([api(`${root}/${encodeURIComponent(id)}`),api(`${root}/${encodeURIComponent(id)}/lineage`)]);
    view.current=row;
    const d=row.data;
    const actions=d.status==='draft'?[{action:'edit',label:'修改草稿',id},{action:'activate',label:'核对并启用',id}]:d.status==='active'?[{action:'revise',label:'建立修订草稿',id},{action:'retire',label:'停用现行版',id},...(d.item_type==='template'&&!row.needs_review?[{action:'use',label:'以此起草合同',id}]:[])]:[];
    show(`${kindName(d.item_type)} · ${d.code}`,'legal-library-detail',{
      title:toText(d.title),status:status(row),meta:`${d.category} · 第 ${d.revision} 版 · 原文 SHA-256：${d.source_sha256}`,actions,
      scope:toText(d.scope),conditions:d.conditions.map(toText),body:toText(d.body),sourceNote:toText(d.source_note),
      linked:d.item_type==='template'?{items:(row.linked_clauses||[]).map(link=>({id:link.id,label:`${link.title} · ${link.code} 第 ${link.revision} 版`,status:status(link)})),needsReview:Boolean(row.needs_review)}:null,
      versions:lineage.map(v=>({id:v.id,label:`第 ${v.revision} 版 · ${status(v)}`})),
      approval:d.approval?`启用：${d.approval.by} · ${d.approval.at} · ${d.approval.note}`:null,
      retirement:d.retirement?`停用：${d.retirement.by} · ${d.retirement.at} · ${d.retirement.note}`:null,
    });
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
    const title=mode==='edit'?'修改草稿':mode==='revise'?'建立修订草稿':'新建'+kindName(type);
    show(title,'legal-library-editor',{mode,id,type,title,revise:mode==='revise',locked:Boolean(row),
      values:{code:toText(d.code),category:toText(d.category),title:toText(d.title),scope:toText(d.scope),conditions:(d.conditions||[]).join('\n'),body:toText(d.body||(!realData?'【测试资料】\n':'')),source_note:toText(d.source_note)},
      clauses:type==='template'?clauses.map(item=>({id:item.id,label:`${item.title} · ${item.code} 第 ${item.revision} 版 · ${status(item)}`,checked:(d.clause_ids||[]).includes(item.id)})):null,
      testCheck:!realData&&testCheck!=='',cancel:{action:row?'detail':'list',label:'取消',id}});
  }

  function decision(action){
    const row=view.current;if(!row)return;
    const label=action==='activate'?'启用当前草稿':'停用现行版';
    show(label,'legal-library-decision',{action,id:row.id,label,item:`${row.data.title} · ${row.data.code} 第 ${row.data.revision} 版`,note:action==='activate'?'启用后可作为现行起草参考；修订版启用会保留并替代旧版本。请逐项检查正文、适用范围和引用条款。':'停用后不能再用作新合同起草参考；历史记录与原文继续保留。'});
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
