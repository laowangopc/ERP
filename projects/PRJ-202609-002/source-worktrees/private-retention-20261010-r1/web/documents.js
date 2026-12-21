'use strict';
const DocumentUI=(()=>{
  const view={row:null,originals:[],check:null,generation:0,context:null};
  const openDialog=(title,body)=>globalThis.openDialog(title,body,'admin-documents');
  const root=(row=view.row)=>'/api/admin/documents/'+encodeURIComponent(row.id);
  const capture=(form=null)=>({generation:view.generation,dialog:state.dialogGeneration,navigation:state.navigationGeneration,csrf:state.csrf,page:state.page,form});
  const active=context=>Boolean(context&&view.generation===context.generation&&state.dialogGeneration===context.dialog&&state.navigationGeneration===context.navigation&&state.csrf===context.csrf&&state.page===context.page&&state.dialogOwner==='admin-documents'&&$('#detail')?.open&&(!context.form||context.form.isConnected&&$('#'+context.form.id)===context.form));
  function invalidate(){view.generation++;view.row=null;view.originals=[];view.check=null;view.context=null;}
  // React pages (frontend/src/pages/DocumentArchive.tsx) render after mount returns, so a form's
  // context is kept here by form id; the submit handler adds the submitted form itself.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['documents','document-create','document-detail','document-command'];
  const contexts={};
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
  function bind(id){view.context=capture();contexts[id]={...capture(),row:view.row?{id:view.row.id,version:view.row.version}:null};}
  function controls(form,locked){
    if(locked){form._docControls??=[...form.querySelectorAll('input,select,textarea')].map(item=>({item,disabled:item.disabled}));for(const saved of form._docControls)saved.item.disabled=true;}
    else{for(const saved of form._docControls||[])saved.item.disabled=saved.disabled;delete form._docControls;}
  }
  const readError='档案暂时无法读取，请检查连接后重新打开。';
  const docs=()=>state.records.admin.filter(row=>row.kind==='document_archive');
  const button=(action,label,className)=>({action,label,...(className?{className}:{})});
  const field=(label,name,value='',type='text',attrs={})=>({label,name,value:String(value??''),type,...attrs});
  const text=value=>String(value??'');
  const status=d=>d.status==='draft'?'待归档':d.status==='superseded'?'旧版已封存':d.borrow?'借阅中':'已归档';
  const types={company:'公司资料',policy:'制度文件',administrative:'行政资料'};
  const actions={created:'建立版本',archived:'编号归档',borrowed:'登记借阅',returned:'登记归还',superseded:'由新版替代',retention_extended:'延长保留期限'};
  const msg={archive:'文件已编号归档，可下载档案包。',borrow:'借阅已登记，请按期核对归还。',return:'实际归还已登记。',retention:'保留期限已延长，原期限和依据仍保留。'};
  function list(){
    invalidate();
    show('文件档案与借阅','documents',{rows:docs().map(row=>({id:row.id,title:text(row.data.title),status:status(row.data),version:`${text(row.data.series)} · ${text(row.data.version_label)}`}))});
  }
  function create(previous=null){
    const old=previous?.data;
    invalidate();
    show(old?'建立下一版本':'建立文件档案','document-create',{
      fields:[field('文件系列编号','series',old?.series||'','text',realData?{pattern:'[A-Za-z0-9](?:[A-Za-z0-9_]|-){1,39}',maxLength:40}:{pattern:'TEST-(?:[A-Za-z0-9]|-){1,30}',maxLength:35}),field('版本标识','version_label','','text',{maxLength:60}),field('文件名称','title',old?.title||'','text',{minLength:2,maxLength:120})],
      category:['company','policy','administrative'].includes(old?.category)?old.category:'company',due:field('本次跟进日期','due',today(),'date'),
      previous:text(previous?.id||''),testCheck:testCheck!==''});
    bind('doc-create');
  }
  function choice(title,radio=false,exclude=[]){return {kind:'choice',choice:{legend:title,radio,items:view.originals.filter(item=>!item.error&&!exclude.includes(item.id)).map(item=>({id:item.id,filename:text(item.filename),reason:text(item.reason)}))}};}
  async function open(id){
    invalidate();
    show('读取文件档案','document-detail',{loading:true});
    const context=capture();
    try{
      const data=await api('/api/admin/documents/'+encodeURIComponent(id),undefined,{},()=>active(context));if(!active(context))return false;
      if(!data||data.record?.id!==id||data.record.kind!=='document_archive'||!Array.isArray(data.originals)||!Array.isArray(data.check?.problems))throw new Error(readError);
      view.row=data.record;view.originals=data.originals;view.check=data.check;
      const d=view.row.data,archived=d.status==='archived',superseded=d.status==='superseded';
      const related=docs().filter(row=>row.data.series?.toLowerCase()===d.series.toLowerCase()&&row.id!==id);
      const options=archived?[d.borrow?button('return','登记实际归还','primary'):button('borrow','登记借阅'),...(!d.borrow?[button('next','建立下一版本')]:[]),button('retention','延长保留期限')]:superseded?[button('retention','延长保留期限')]:[button('archive','核对原件并归档','primary')];
      show(d.title,'document-detail',{
        eyebrow:`${types[d.category]||'行政文件'} · ${status(d)}`,title:text(d.title),
        lead:d.status==='draft'?'请上传文件原件，并核对版本、编号及保留期限。':superseded?'这是保留的历史版本；不能再借阅，但可补充保留期限依据。':'原件仍留在本机档案中；借阅和归还需要分别登记依据。',
        problems:view.check.problems.map(text),
        rows:[['文件系列',d.series],['版本',d.version_label],['分类',types[d.category]||'待核对'],['归档编号',d.archive?.number||'尚未编号'],['原件存放位置',d.archive?.location||'尚未登记'],['保留至',d.retention_until||'尚未登记'],['借阅人',d.borrow?.borrower||'未借出'],['应归还日期',d.borrow?.due||'—']].map(([k,v])=>[k,text(v)]),
        actions:options,packageHref:!d.borrow&&(archived||superseded)&&!view.check.problems.length?`${root()}/archive-package`:null,
        uploadLabel:superseded?'补充历史依据':'上传原件或依据',
        originals:view.originals.map(item=>item.error?{error:text(item.error)}:{href:`${root()}/originals/${encodeURIComponent(item.id)}`,filename:text(item.filename),reason:text(item.reason)}),
        related:related.map(row=>({id:row.id,label:`查看 ${text(row.data.version_label)} · ${row.data.status==='archived'?'当前归档版':row.data.status==='superseded'?'历史版':'待归档'}`})),
        history:d.history.map(item=>({title:actions[item.action]||'记录已更新',meta:`${text(item.actor)} · ${new Date(item.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})}`,note:text(item.note)})),
      });
      view.context=capture();return true;
    }catch(error){if(active(context))notice(readError,true);return false;}
  }
  const say=value=>({kind:'text',text:value});
  const fields=(...list)=>({kind:'fields',fields:list});
  function form(action){
    if(!view.row||!active(view.context))return;
    const d=view.row.data;let parts=[];
    if(action==='upload')parts=[say('上传文件原件、借阅或归还依据。每件不超过 8 MB。')];
    if(action==='archive')parts=[say('请对照文件确认版本；归档编号在文件档案中不可重复。保留期限到期时只提醒，不自动删除。'),choice('选择正式归档原件',true),fields(field('归档编号','number','','text',{maxLength:80}),field('存放位置','location','','text',{maxLength:200}),field('保留至','retention_until','','date',{min:today()}))];
    if(action==='borrow')parts=[say('请先上传借阅记录，再登记借阅人和应还日期。'),choice('选择借阅依据',false,[d.archive.original_id]),fields(field('借阅人','borrower','','text',{maxLength:100}),field('应归还日期','due',today(),'date',{min:today()}))];
    if(action==='return')parts=[say('核对实际原件已归还后再登记，并选择独立的归还依据。'),choice('选择归还依据',false,[d.archive.original_id,...d.borrow.evidence]),fields(field('实际归还日期','returned_on',today(),'date',{max:today()}))];
    if(action==='retention')parts=[say('只能延长保留期限；不会自动删除旧文件。请先上传本次决定的依据。'),choice('选择延长依据',false,[d.archive.original_id]),fields(field('新的保留期限','retention_until',d.retention_until||'','date'))];
    show({upload:'上传档案原件',archive:'核对原件并归档',borrow:'登记借阅',return:'登记实际归还',retention:'延长保留期限'}[action],'document-command',{action,record:view.row.id,parts});
    bind('doc-command');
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
    event.preventDefault();const saved=contexts[form.id],context=saved&&{...saved,form};if(!active(context)||form._busy)return;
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
