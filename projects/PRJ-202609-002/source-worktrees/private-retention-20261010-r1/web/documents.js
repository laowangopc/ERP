'use strict';
const DocumentUI=(()=>{
  const view={row:null,originals:[],check:null,generation:0,context:null};
  const openDialog=(title,body)=>globalThis.openDialog(title,body,'admin-documents');
  const root=(row=view.row)=>'/api/admin/documents/'+encodeURIComponent(row.id);
  const capture=(form=null)=>({generation:view.generation,dialog:state.dialogGeneration,navigation:state.navigationGeneration,csrf:state.csrf,page:state.page,form});
  const active=context=>Boolean(context&&view.generation===context.generation&&state.dialogGeneration===context.dialog&&state.navigationGeneration===context.navigation&&state.csrf===context.csrf&&state.page===context.page&&state.dialogOwner==='admin-documents'&&$('#detail')?.open&&(!context.form||context.form.isConnected&&$('#'+context.form.id)===context.form));
  function invalidate(){view.generation++;view.row=null;view.originals=[];view.check=null;view.context=null;}
  function bind(selector){view.context=capture();const form=$(selector);if(form)form._docContext={...capture(form),row:view.row?{id:view.row.id,version:view.row.version}:null};}
  function controls(form,locked){
    if(locked){form._docControls??=[...form.querySelectorAll('input,select,textarea')].map(item=>({item,disabled:item.disabled}));for(const saved of form._docControls)saved.item.disabled=true;}
    else{for(const saved of form._docControls||[])saved.item.disabled=saved.disabled;delete form._docControls;}
  }
  const readError='档案暂时无法读取，请检查连接后重新打开。';
  const docs=()=>state.records.admin.filter(row=>row.kind==='document_archive');
  const button=(action,label,cls='')=>`<button type="button" data-doc-action="${action}" class="${cls}">${label}</button>`;
  const field=(label,name,value='',type='text',attrs='')=>`<label>${esc(label)}<input name="${name}" type="${type}" value="${esc(value)}" ${attrs} required></label>`;
  const types={company:'公司资料',policy:'制度文件',administrative:'行政资料'};
  const actions={created:'建立版本',archived:'编号归档',borrowed:'登记借阅',returned:'登记归还',superseded:'由新版替代',retention_extended:'延长保留期限'};
  const msg={archive:'文件已编号归档，可下载档案包。',borrow:'借阅已登记，请按期核对归还。',return:'实际归还已登记。',retention:'保留期限已延长，原期限和依据仍保留。'};
  function list(){
    invalidate();
    openDialog('文件档案与借阅',`<p>原件、版本、编号、保留期限和借还记录放在同一台账。登记保留期限不会自动删除文件。</p><div class="actions">${button('new','建立文件档案','primary')}</div><div class="section-gap">${docs().map(row=>`<div class="record"><div class="record-main"><p class="record-title">${esc(row.data.title)}</p><div class="record-meta"><span class="status">${esc(row.data.status==='draft'?'待归档':row.data.status==='superseded'?'旧版已封存':row.data.borrow?'借阅中':'已归档')}</span><span>${esc(row.data.series)} · ${esc(row.data.version_label)}</span></div></div><button data-doc-open="${esc(row.id)}">查看档案</button></div>`).join('')||'<p class="muted">还没有文件档案。建立后上传原件，再编号归档。</p>'}</div>`);
  }
  function create(previous=null){
    const old=previous?.data;
    invalidate();
    openDialog(old?'建立下一版本':'建立文件档案',`<form id="doc-create"><p class="note-block">请为每个文件版本单独建档。新版正式归档前，旧版仍是当前版本；旧版正在借阅时不能替换。</p><div class="field-grid">${field('文件系列编号','series',old?.series||'','text',realData?'pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){1,39}" maxlength="40"':'pattern="TEST-(?:[A-Za-z0-9]|-){1,30}" maxlength="35"')}${field('版本标识','version_label','','text','maxlength="60"')}${field('文件名称','title',old?.title||'','text','minlength="2" maxlength="120"')}<label>文件分类<select name="category"><option value="company" ${old?.category==='company'?'selected':''}>公司资料</option><option value="policy" ${old?.category==='policy'?'selected':''}>制度文件</option><option value="administrative" ${old?.category==='administrative'?'selected':''}>行政资料</option></select></label>${field('本次跟进日期','due',today(),'date')}</div><label>建档说明<textarea name="note" required minlength="2" maxlength="500"></textarea></label><input type="hidden" name="previous_id" value="${esc(previous?.id||'')}">${testCheck}<div class="form-footer"><button class="primary">保存版本</button>${button('list','返回列表')}</div></form>`);
    bind('#doc-create');
  }
  function originals(){return view.originals.map(item=>item.error?`<p class="note-block">${esc(item.error)}</p>`:`<div class="wf-material"><a href="${root()}/originals/${encodeURIComponent(item.id)}">${esc(item.filename)}</a><p>${esc(item.reason)}</p></div>`).join('')||'<p class="muted">还没有原件。请先上传文件，再办理编号归档。</p>';}
  function choice(title,radio=false,exclude=[]){return `<fieldset class="emp-evidence"><legend>${esc(title)}</legend>${view.originals.filter(item=>!item.error&&!exclude.includes(item.id)).map(item=>`<label class="check"><input type="${radio?'radio':'checkbox'}" name="${radio?'original_id':'evidence'}" value="${esc(item.id)}" ${radio?'required':''}><span>${esc(item.filename)}<small>${esc(item.reason)}</small></span></label>`).join('')||'<p>还没有可选依据。请返回档案，先上传本次记录。</p>'}</fieldset>`;}
  function history(){return `<details class="section-gap"><summary>查看版本与借还历史（${view.row.data.history.length}）</summary><ol class="wf-history">${view.row.data.history.map(item=>`<li>${esc(actions[item.action]||'记录已更新')}<small>${esc(item.actor)} · ${esc(new Date(item.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))}</small>${item.note?`<p>${esc(item.note)}</p>`:''}</li>`).join('')}</ol></details>`;}
  async function open(id){
    invalidate();
    openDialog('读取文件档案',`<p>正在读取本份档案，请稍候。</p>${button('list','返回档案列表')}`);
    const context=capture();
    try{
      const data=await api('/api/admin/documents/'+encodeURIComponent(id),undefined,{},()=>active(context));if(!active(context))return false;
      if(!data||data.record?.id!==id||data.record.kind!=='document_archive'||!Array.isArray(data.originals)||!Array.isArray(data.check?.problems))throw new Error(readError);
      view.row=data.record;view.originals=data.originals;view.check=data.check;
      const d=view.row.data,archived=d.status==='archived',superseded=d.status==='superseded';
      const related=docs().filter(row=>row.data.series?.toLowerCase()===d.series.toLowerCase()&&row.id!==id);
      const options=archived?`${d.borrow?button('return','登记实际归还','primary'):button('borrow','登记借阅')}${!d.borrow?button('next','建立下一版本'):''}${button('retention','延长保留期限')}`:superseded?button('retention','延长保留期限'):button('archive','核对原件并归档','primary');
      const packageLink=!d.borrow&&(archived||superseded)&&!view.check.problems.length?`<a class="link-button" href="${root()}/archive-package">下载档案包</a>`:'';
      openDialog(d.title,`<section class="wf-case-intro"><p class="eyebrow">${esc(types[d.category]||'行政文件')} · ${esc(d.status==='draft'?'待归档':superseded?'旧版已封存':d.borrow?'借阅中':'已归档')}</p><h3>${esc(d.title)}</h3><p>${esc(d.status==='draft'?'请上传文件原件，并核对版本、编号及保留期限。':superseded?'这是保留的历史版本；不能再借阅，但可补充保留期限依据。':'原件仍留在本机档案中；借阅和归还需要分别登记依据。')}</p></section>${view.check.problems.length?`<div class="note-block">${view.check.problems.map(item=>`<p>${esc(item)}</p>`).join('')}</div>`:''}${summary([['文件系列',d.series],['版本',d.version_label],['分类',types[d.category]||'待核对'],['归档编号',d.archive?.number||'尚未编号'],['原件存放位置',d.archive?.location||'尚未登记'],['保留至',d.retention_until||'尚未登记'],['借阅人',d.borrow?.borrower||'未借出'],['应归还日期',d.borrow?.due||'—']])}<div class="actions">${options}${packageLink}${button('list','返回档案列表')}</div><section class="section-gap"><h3>文件原件与办理依据</h3><p class="small muted">每件不超过 8 MB；历史原件和借还依据保留，不会因新版本覆盖。</p>${button('upload',superseded?'补充历史依据':'上传原件或依据')}${originals()}</section>${related.length?`<section class="section-gap"><h3>同系列其他版本</h3>${related.map(row=>`<p><button data-doc-open="${esc(row.id)}">查看 ${esc(row.data.version_label)} · ${esc(row.data.status==='archived'?'当前归档版':row.data.status==='superseded'?'历史版':'待归档')}</button></p>`).join('')}</section>`:''}${history()}`);
      view.context=capture();return true;
    }catch(error){if(active(context))notice(readError,true);return false;}
  }
  function form(action){
    if(!view.row||!active(view.context))return;
    const d=view.row.data;let content='';
    if(action==='upload')content='<p>上传文件原件、借阅或归还依据。每件不超过 8 MB。</p><label>选择文件<input name="original" type="file" accept=".txt,.csv,.pdf,.docx,.png,.jpg,.jpeg,.webp" required></label><label>说明这件文件的用途<textarea name="reason" required minlength="2" maxlength="1000"></textarea></label>';
    if(action==='archive')content=`<p>请对照文件确认版本；归档编号在文件档案中不可重复。保留期限到期时只提醒，不自动删除。</p>${choice('选择正式归档原件',true)}<div class="field-grid">${field('归档编号','number','','text','maxlength="80"')}${field('存放位置','location','','text','maxlength="200"')}${field('保留至','retention_until','','date',`min="${today()}"`)}</div>`;
    if(action==='borrow')content=`<p>请先上传借阅记录，再登记借阅人和应还日期。</p>${choice('选择借阅依据',false,[d.archive.original_id])}<div class="field-grid">${field('借阅人','borrower','','text','maxlength="100"')}${field('应归还日期','due',today(),'date',`min="${today()}"`)}</div>`;
    if(action==='return')content=`<p>核对实际原件已归还后再登记，并选择独立的归还依据。</p>${choice('选择归还依据',false,[d.archive.original_id,...d.borrow.evidence])}${field('实际归还日期','returned_on',today(),'date',`max="${today()}"`)}`;
    if(action==='retention')content=`<p>只能延长保留期限；不会自动删除旧文件。请先上传本次决定的依据。</p>${choice('选择延长依据',false,[d.archive.original_id])}${field('新的保留期限','retention_until',d.retention_until||'','date')}`;
    openDialog({upload:'上传档案原件',archive:'核对原件并归档',borrow:'登记借阅',return:'登记实际归还',retention:'延长保留期限'}[action],`<form id="doc-command" data-action="${action}">${content}${action==='upload'?'':`<label>办理说明<textarea name="note" required minlength="2" maxlength="1000"></textarea></label>${confirmCheck}`}<div class="form-footer"><button class="primary">确认保存</button><button type="button" data-doc-open="${esc(view.row.id)}">返回档案</button></div></form>`);
    bind('#doc-command');
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-doc-list],[data-doc-open],[data-doc-action]');if(!target?.isConnected)return;
    target.disabled=true;
    try{
      if(target.hasAttribute('data-doc-list'))list();
      else if(target.hasAttribute('data-doc-open'))await open(target.dataset.docOpen);
      else if(target.dataset.docAction==='list')list();
      else if(target.dataset.docAction==='new')create();
      else if(target.dataset.docAction==='next'){if(active(view.context))create(view.row);}
      else form(target.dataset.docAction);
    }catch(error){notice('档案操作暂未完成，请重新打开后核对。',true);}finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!form.id.startsWith('doc-'))return;
    event.preventDefault();const context=form._docContext;if(!active(context)||form._busy)return;
    const button=event.submitter;if(button)button.disabled=true;form._busy=true;
    try{
      if(!form._request){
        const data=new FormData(form),key=crypto.randomUUID(),action=form.dataset.action;
        let url,payload,headers={'X-CSRF-Token':context.csrf},file=null;
        if(form.id==='doc-create'){
          url='/api/admin/documents';payload={key,series:data.get('series'),title:data.get('title'),category:data.get('category'),version_label:data.get('version_label'),previous_id:data.get('previous_id')||null,due:data.get('due'),note:data.get('note'),synthetic:realData?false:data.has('synthetic')};
        }else if(action==='upload'){
          file=data.get('original');if(!file?.size||file.size>8*1024*1024){const error=new Error('请选择不超过 8 MB 的文件。');error.status=422;throw error;}
          url=root(context.row)+'/originals';headers={...headers,'Content-Type':'application/octet-stream','X-Command-Key':key,'X-Record-Version':String(context.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(data.get('reason'))};
        }else{
          const common={key,version:context.row.version,confirmed:data.has('confirmed'),note:data.get('note')},refs=data.getAll('evidence');payload=common;
          if(action==='archive')payload={...common,number:data.get('number'),location:data.get('location'),original_id:data.get('original_id'),retention_until:data.get('retention_until')};
          else if(action==='borrow')payload={...common,borrower:data.get('borrower'),due:data.get('due'),evidence:refs};
          else if(action==='return')payload={...common,returned_on:data.get('returned_on'),evidence:refs};
          else if(action==='retention')payload={...common,retention_until:data.get('retention_until'),evidence:refs};
          else{const error=new Error('请重新打开档案操作。');error.status=422;throw error;}
          url=root(context.row)+'/'+action;
        }
        form._request={url,payload,headers,file,action};controls(form,true);
      }
      const pending=form._request;
      if(!form._saved){
        let result;
        if(pending.file){
          const response=await fetch(pending.url,{method:'POST',headers:pending.headers,body:pending.file});if(!active(context))return;
          try{result=await response.json();}catch{throw new Error('尚未核对上传结果。');}if(!active(context))return;
          if(!response.ok){const error=new Error('尚未保存原件。');error.status=response.status;throw error;}
        }else result=await api(pending.url,pending.payload,pending.headers,()=>active(context));
        if(!active(context))return;
        if(!result||result.kind!=='document_archive'||typeof result.id!=='string'||!result.id||!Number.isInteger(result.version)||(context.row&&(result.id!==context.row.id||result.version<=context.row.version)))throw new Error('保存回执与本份档案不一致。');
        form._saved={id:result.id};
      }
      await refresh();if(!active(context))return;
      const opened=await open(form._saved.id);if(!opened)return;
      notice(form.id==='doc-create'?'文件版本已建立，请上传原件并编号归档。':pending.action==='upload'?'文件已保存，请继续核对。':msg[pending.action]);
    }catch(error){
      if(!active(context))return;
      if(form._saved)notice('本次保存已收到回执，但档案尚未刷新。请重试核对；不会再次提交。',true);
      else if(error.status>=400&&error.status<500){delete form._request;controls(form,false);notice(error.status===409?'档案或依据已变化，请重新打开后核对。':'材料或字段未通过核对，请检查后重新填写。',true);}
      else notice('尚未核对本次保存结果。已固定这次内容，请用原内容重试核对；需要修改时请返回档案重新填写。',true);
    }finally{form._busy=false;if(button?.isConnected)button.disabled=false;}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('#doc-create,#doc-command');if(form&&!form._request&&!form._busy)delete form._key;});
  document.addEventListener('change',event=>{const form=event.target.closest('#doc-create,#doc-command');if(form&&!form._request&&!form._busy)delete form._key;});
  return {list,create,open};
})();
