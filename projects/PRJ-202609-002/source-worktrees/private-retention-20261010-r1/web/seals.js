'use strict';
const SealUI=(()=>{
  const s={row:null,originals:[],check:null,generation:0};
  const base=()=>'/api/admin/seals/'+s.row.id;
  const labels={requested:'待核对授权',approved:'待登记实际用印',completed:'待编号归档',
    archived:'已编号归档',rejected:'申请已驳回',cancelled:'申请已取消',revoked:'用印结果已撤回'};
  const names={requested:'提交申请',approved:'核对并批准',rejected:'驳回申请',used:'登记实际用印',
    archived:'编号归档',borrowed:'登记借阅',returned:'登记归还',cancelled:'取消申请',revoked:'撤回用印结果'};
  const btn=(action,label,cls='')=>`<button type="button" data-seal-action="${action}" class="${cls}">${label}</button>`;
  const field=(label,name,value='',type='text',attrs='')=>`<label>${esc(label)}<input name="${name}" type="${type}" value="${esc(value)}" ${attrs} required></label>`;
  const rows=()=>state.records.admin.filter(row=>row.kind==='seal');
  function originals(){return s.originals.map(meta=>meta.error?`<p class="note-block">${esc(meta.error)}</p>`:
    `<div class="wf-material"><a href="${base()}/originals/${encodeURIComponent(meta.id)}">${esc(meta.filename)}</a><p>${esc(meta.reason)}</p></div>`).join('')||'<p class="muted">还没有上传原件。请先上传待用印文件和授权依据。</p>';}
  function checks(){return s.check?.problems?.length?`<div class="note-block"><p>这条记录还需要核对：</p><ul>${s.check.problems.map(p=>`<li>${esc(p)}</li>`).join('')}</ul></div>`:'';}
  function history(){return `<details class="section-gap"><summary>查看办理和借还历史（${s.row.data.history?.length||0}）</summary><ol class="wf-history">${(s.row.data.history||[]).map(h=>`<li>${esc(names[h.action]||'记录已更新')}<small>${esc(h.actor)} · ${esc(new Date(h.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))}</small>${h.note?`<p>${esc(h.note)}</p>`:''}${h.number?`<p>归档编号：${esc(h.number)}</p>`:''}</li>`).join('')}</ol></details>`;}
  function list(){
    openDialog('用印与文件档案',`<p>从申请、版本和授权核对，到线下用印、原件归档及借还，逐步登记。这里不会实际盖章。</p><div class="actions">${btn('new','新增用印申请','primary')}</div><div class="section-gap">${rows().map(row=>`<div class="record"><div class="record-main"><p class="record-title">${esc(row.data.title)}</p><div class="record-meta"><span class="status">${esc(labels[row.data.status]||'待核对')}</span><span>${esc(row.data.code)}</span><span>${esc(row.data.seal_name||'旧通用申请')}</span></div></div><button data-seal-open="${esc(row.id)}">查看办理</button></div>`).join('')||'<p class="muted">尚无用印记录。新增申请后先上传待用印文件和授权依据。</p>'}</div>`);
  }
  function create(contractId=''){
    const contracts=state.records.legal.filter(r=>r.data.status==='active');
    openDialog('新增用印申请',`<form id="seal-create"><p class="note-block">请填文件版本、印章、用途和份数；合同只选择已确认的当前版本。批准前还需上传待用印文件与授权依据。</p><div class="field-grid">${field('申请编号','code','','text',realData?'placeholder="S001" pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){0,39}"':'placeholder="TEST-S001" pattern="TEST-(?:[A-Za-z0-9]|-){1,30}"')}${field('事项名称','title','','text','minlength="2" maxlength="120"')}${field('跟进日期','due',today(),'date')}${field('使用的印章','seal_name','','text','minlength="2" maxlength="100"')}${field('申请份数','copies','1','number','min="1" max="100"')}${field('文件版本标识','document_version','','text','maxlength="100"')}<label class="span-all">关联合同定稿（可不选）<select name="contract_id"><option value="">其他文件，不关联合同</option>${contracts.map(row=>`<option value="${esc(row.id)}" ${contractId===row.id?'selected':''}>${esc(row.data.fields?.title||row.data.candidates?.title?.value||'合同')} · ${esc(row.data.fields?.party||'')}</option>`).join('')}</select></label><label class="span-all">本次用印用途<textarea name="purpose" required minlength="2" maxlength="500"></textarea></label><label class="check span-all"><input type="checkbox" name="exceptional">这次属于例外用印，需要登记升级核准</label><label class="span-all">例外原因（普通用印留空）<textarea name="exception_reason" maxlength="1000"></textarea></label></div>${testCheck}<div class="form-footer"><button class="primary">保存申请</button>${btn('list','返回列表')}</div></form>`);
  }
  async function open(id){
    const generation=++s.generation;
    try{
      const result=await api('/api/admin/seals/'+id);if(generation!==s.generation)return;
      s.row=result.record;s.originals=result.originals;s.check=result.check;
      const d=s.row.data,legacy=d.seal_schema!==1,working=['requested','approved','completed','archived'].includes(d.status);
      const actions=legacy?'':`${d.status==='requested'?btn('approve','核对并批准','primary')+btn('reject','驳回申请'):''}${d.status==='approved'?btn('result','登记线下用印结果','primary'):''}${d.status==='completed'&&s.check.current?btn('archive','编号归档','primary'):''}${d.status==='archived'&&s.check.current?(d.borrow?btn('return','登记归还','primary'):btn('borrow','登记借阅')):''}${working?btn('cancel',d.status==='completed'||d.status==='archived'?'撤回用印结果':'取消申请','danger'):''}`;
      const archive=d.status==='archived'&&s.check.current&&!d.borrow?`<a class="link-button" href="${base()}/archive-package">下载用印归档包</a>`:'';
      const contract=d.contract_binding?.contract_id?`<p><button type="button" data-legal-open="${esc(d.contract_binding.contract_id)}">查看关联合同</button></p>`:'';
      openDialog(d.title||'用印记录',`<section class="wf-case-intro"><p class="eyebrow">${esc(labels[d.status]||'旧用印申请')}</p><h3>${esc(d.title)}</h3><p>${legacy?'这条旧申请缺少文件、授权及实际用印证据，不能作为合同签署的用印依据。':s.check.current?'线下用印结果已核对；请继续核对归档和借还。':'请按顺序核对文件、授权和实际用印结果。'}</p></section>${checks()}${summary([['申请编号',d.code],['使用的印章',d.seal_name||'未登记'],['文件版本',d.document_version||'未登记'],['用途',d.purpose||'未登记'],['申请份数',d.copies||'未登记'],['实际用印日期',d.result?.used_on||'尚未登记'],['实际份数',d.result?.used_copies||'尚未登记'],['归档编号',d.archive?.number||'尚未编号'],['存放位置',d.archive?.location||'尚未归档'],['借阅人',d.borrow?.borrower||'未借出'],['归还期限',d.borrow?.due||'—']])}${contract}${d.exceptional?`<p class="note-block">此申请已标记例外。原因：${esc(d.exception_reason)}；核准出处：${esc(d.approval?.escalation_reference||'尚未登记')}</p>`:''}<div class="actions">${actions}${archive}${btn('list','返回用印列表')}</div><section class="section-gap"><h3>文件与授权依据</h3><p class="small muted">文件、批准依据和用印后的结果须分别上传。每件不超过 8 MB，保留历史。</p>${legacy?'':btn('upload','上传原件')}${originals()}</section>${history()}`);
    }catch(error){notice(error.message,true);}
  }
  function pick(name,kind='checkbox',exclude=[]){
    return `<fieldset class="emp-evidence"><legend>${esc(name)}</legend>${s.originals.filter(o=>!o.error&&!exclude.includes(o.id)).map(o=>`<label class="check"><input type="${kind}" name="${kind==='radio'?'document_original_id':'evidence'}" value="${esc(o.id)}"><span>${esc(o.filename)}<small>${esc(o.reason)}</small></span></label>`).join('')||'<p>没有可选原件。请返回记录，先上传本次依据。</p>'}</fieldset>`;
  }
  function form(action){
    const d=s.row.data;let content='';
    if(action==='upload')content='<p>上传待用印文件、授权记录、实际盖章结果或借还记录。每件不超过 8 MB。</p><label>选择原件<input name="original" type="file" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg,.webp" required></label><label>这件原件用于什么核对<textarea name="reason" required minlength="2" maxlength="1000"></textarea></label>';
    else if(action==='approve')content=`<p>请核对申请版本与待用印文件是否一致，并核对真实的授权记录。这里只登记你的人工批准。</p>${pick('选择待用印文件','radio')}${pick('选择授权依据（可多选）')}<div class="field-grid">${field('授权编号或出处','authorization_reference','','text','maxlength="300"')}${d.exceptional?field('例外升级核准编号或出处','escalation_reference','','text','maxlength="300"'):''}</div>`;
    else if(action==='result')content=`<p>线下用印完成后，上传实际盖章文件；不能拿申请文件或授权材料代替结果。</p><div class="field-grid">${field('实际用印日期','used_on',today(),'date',`max="${today()}"`)}${field('实际份数','used_copies','1','number',`min="1" max="${esc(d.copies)}"`)}</div>${pick('选择实际用印结果（可多选）','checkbox',[d.approval.document_original_id,...d.approval.authorization_evidence])}`;
    else if(action==='archive')content=`<p>请核对实际盖章文件并登记编号和存放地点。归档包可以随后下载。</p><div class="field-grid">${field('归档编号','number','','text','maxlength="80"')}${field('存放位置','location','','text','maxlength="200"')}</div>`;
    else if(action==='borrow')content=`<p>借出的是已归档文件；请上传借阅记录并登记应归还日期。</p><div class="field-grid">${field('借阅人','borrower','','text','maxlength="100"')}${field('应归还日期','due',today(),'date',`min="${today()}"`)}</div>${pick('选择借阅依据（可多选）')}`;
    else if(action==='return')content=`<p>核对实物归还后再登记，并上传归还凭据。</p>${field('实际归还日期','returned_on',today(),'date',`max="${today()}"`)}${pick('选择归还依据（可多选）')}`;
    else if(action==='cancel')content='<p class="note-block">撤回会保留此前的批准、用印和归档历史；若合同签署引用本结果，签署及后续办理也须重新核对。</p>'+pick('撤回依据（有则选择）');
    else if(action==='reject')content='<p>驳回后不能在本申请上重新批准；如需继续，请新建申请。</p>';
    openDialog(({upload:'上传用印原件',approve:'核对并批准',result:'登记线下用印结果',archive:'编号归档',borrow:'登记借阅',return:'登记归还',cancel:'撤回或取消申请',reject:'驳回用印申请'})[action],`<form id="seal-command" data-action="${action}">${content}${action==='upload'?'':`<label>办理说明<textarea name="note" required minlength="2" maxlength="1000"></textarea></label>${confirmCheck}`}<div class="form-footer"><button class="primary">确认保存</button><button type="button" data-seal-open="${esc(s.row.id)}">返回记录</button></div></form>`);
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-seal-list],[data-seal-new],[data-seal-open],[data-seal-action]');if(!button)return;
    button.disabled=true;
    try{
      if(button.hasAttribute('data-seal-list'))list();
      else if(button.hasAttribute('data-seal-new'))create(button.dataset.sealNew||'');
      else if(button.hasAttribute('data-seal-open'))await open(button.dataset.sealOpen);
      else if(button.dataset.sealAction==='list')list();
      else if(button.dataset.sealAction==='new')create();
      else form(button.dataset.sealAction);
    }catch(error){notice(error.message,true);}finally{if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const f=event.target;if(!f.id.startsWith('seal-'))return;
    event.preventDefault();const button=event.submitter;button.disabled=true;
    const data=new FormData(f),key=f._key||(f._key=crypto.randomUUID()),action=f.dataset.action;
    try{
      if(f.id==='seal-create'){
        if(data.has('exceptional')&&!String(data.get('exception_reason')||'').trim())throw new Error('例外用印请先写明原因。');
        const row=await api('/api/admin/seals',{key,code:data.get('code'),title:data.get('title'),due:data.get('due'),seal_name:data.get('seal_name'),purpose:data.get('purpose'),copies:Number(data.get('copies')),document_version:data.get('document_version'),contract_id:data.get('contract_id')||null,exceptional:data.has('exceptional'),exception_reason:data.has('exceptional')?data.get('exception_reason'):null,synthetic:realData?false:data.has('synthetic')});
        await refresh();await open(row.id);notice('用印申请已保存。请上传待用印文件和授权依据。');return;
      }
      if(action==='upload'){
        const file=data.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的原件。');
        const response=await fetch(base()+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':key,'X-Record-Version':String(s.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(data.get('reason'))},body:file});
        const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'原件未保存，请核对文件后重试。');
      }else{
        const common={...command(s.row),key,confirmed:data.has('confirmed'),note:data.get('note')};
        const refs=data.getAll('evidence');let path='',payload=common;
        if(action==='approve'||action==='reject'){
          path='/decision';payload={...common,action,document_original_id:action==='approve'?data.get('document_original_id'):null,authorization_evidence:action==='approve'?refs:[],authorization_reference:action==='approve'?data.get('authorization_reference'):null,escalation_reference:action==='approve'&&s.row.data.exceptional?data.get('escalation_reference'):null};
        }else if(action==='result'){
          path='/result';payload={...common,used_on:data.get('used_on'),used_copies:Number(data.get('used_copies')),result_evidence:refs};
        }else if(action==='archive'){
          path='/archive';payload={...common,number:data.get('number'),location:data.get('location')};
        }else if(action==='borrow'){
          path='/borrow';payload={...common,borrower:data.get('borrower'),due:data.get('due'),evidence:refs};
        }else if(action==='return'){
          path='/return';payload={...common,returned_on:data.get('returned_on'),evidence:refs};
        }else if(action==='cancel'){
          path='/cancel';payload={...common,evidence:refs};
        }
        await api(base()+path,payload);
      }
      const id=s.row.id;await refresh();await open(id);notice(action==='upload'?'原件已保存，请继续核对。':action==='approve'?'已记录人工批准；线下办理后请上传用印结果。':action==='result'?'线下用印结果已登记；请编号归档。':action==='archive'?'文件已编号归档。':'办理记录已保存。');
    }catch(error){notice(error.message,true);}finally{if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('input',event=>{const f=event.target.closest('#seal-create,#seal-command');if(f)delete f._key;});
  document.addEventListener('change',event=>{const f=event.target.closest('#seal-create,#seal-command');if(f)delete f._key;});
  return {list,create,open};
})();
