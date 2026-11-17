'use strict';
const ServiceRequestUI=(()=>{
  let row=null,originals=[],recurrences=[],generation=0;
  const root='/api/admin/service-requests';
  const path=()=>root+'/'+encodeURIComponent(row.id);
  const button=(action,label,css='')=>`<button type="button" data-service-action="${action}"${css?` class="${css}"`:''}>${esc(label)}</button>`;
  const input=(label,name,value='',type='text',extra='')=>`<label>${esc(label)}<input name="${name}" type="${type}" value="${esc(value)}" ${extra} required></label>`;
  const area=(label,name,value='',limit=2000)=>`<label>${esc(label)}<textarea name="${name}" minlength="2" maxlength="${limit}" required>${esc(value)}</textarea></label>`;
  const statuses={reported:'待指派',assigned:'待处理',working:'处理中',awaiting_acceptance:'待验收',accepted:'已验收办结',cancelled:'已取消'};
  const kinds={repair:'办公报修',service:'服务请求'};
  const items=()=>state.records.admin.filter(item=>item.kind==='service_request'&&item.data.service_request_schema===1);
  const accepted=()=>items().filter(item=>item.data.status==='accepted');

  function list(){
    openDialog('报修与服务请求',`<p>问题单独提报、指派和记录处理；由你对照验收标准决定是否办结。复发请新建请求并关联旧记录。</p><div class="actions">${button('create','提报新请求','primary')}</div><div class="section-gap">${items().map(item=>`<article class="record"><div class="record-main"><p class="record-title">${esc(item.data.title)}</p><p class="small muted">${esc(kinds[item.data.request_type])} · ${esc(statuses[item.data.status]||'待核对')} · ${esc(item.data.location)} · ${esc(item.data.code)}</p></div><button type="button" data-service-open="${esc(item.id)}">查看办理</button></article>`).join('')||'<p class="muted">还没有报修或服务请求。发现问题后，请单独提报并写清验收标准。</p>'}</div>`);
  }

  function create(priorId=''){
    const prior=accepted().find(item=>item.id===priorId);
    const options=accepted().map(item=>`<option value="${esc(item.id)}" ${item.id===priorId?'selected':''}>${esc(item.data.code)} · ${esc(item.data.title)}（${esc(kinds[item.data.request_type])}）</option>`).join('');
    openDialog(prior?'记录复发问题':'提报报修或服务请求',`<form id="service-create"><div class="field-grid"><label>事项类型<select name="request_type"><option value="repair" ${prior?.data.request_type==='repair'?'selected':''}>办公报修</option><option value="service" ${prior?.data.request_type==='service'?'selected':''}>服务请求</option></select></label>${input('请求编号','code','','text',realData?'placeholder="SR001" pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){0,39}"':'placeholder="TEST-SR001" pattern="TEST-(?:[A-Za-z0-9]|-){1,30}"')}${input('问题或服务名称','title',prior?.data.title||'','','minlength="2" maxlength="120"')}${input('地点','location',prior?.data.location||'','','minlength="2" maxlength="160"')}${input('提报人','requester','','text','minlength="2" maxlength="80"')}${input('期望完成日期','due',today(),'date')}<label class="span-all">关联已验收的旧请求（复发时选择）<select name="recurrence_of"><option value="">首次发生，不关联</option>${options}</select></label><label class="span-all">实际问题或服务需求<textarea name="description" minlength="5" maxlength="2000" required></textarea></label><label class="span-all">如何验收<textarea name="acceptance_criteria" minlength="5" maxlength="1000" required>${esc(prior?.data.acceptance_criteria||'')}</textarea></label></div><p class="small muted">关联旧记录只保留复发关系，不会修改原来的验收结果；不同类型不能关联。</p>${testCheck}<div class="form-footer"><button class="primary">保存请求</button>${button('list','返回列表')}</div></form>`);
  }

  const historyLabels={created:'提报请求',assigned:'指派处理', 'progress-recorded':'登记处理进展',
    'result-submitted':'提交处理结果','review-return':'退回整改','review-accept':'验收办结',cancelled:'取消请求'};
  function history(data){
    return `<details class="section-gap"><summary>查看办理历史（${data.history.length}）</summary><ol class="wf-history">${data.history.map(item=>`<li>${esc(historyLabels[item.action]||'记录已更新')}${item.text?`：${esc(item.text)}`:''}${item.reason?`：${esc(item.reason)}`:''}<small>${esc(item.actor)} · ${esc(new Date(item.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))}</small></li>`).join('')}</ol></details>`;
  }
  function rounds(data){
    return data.rounds.map((round,index)=>`<article class="record"><div class="record-main"><p class="record-title">第 ${index+1} 轮处理结果 · ${round.review?round.review.decision==='accept'?'已验收':'退回整改':'待验收'}</p><p>${esc(round.result.summary)}</p><p class="small muted">完成日期：${esc(round.result.completed_on)} · 处理依据：${esc(round.result.result_reference)} · 提交人：${esc(round.result.actor)}</p>${round.review?`<p class="note-block">${round.review.decision==='accept'?'验收结果':'退回原因'}：${esc(round.review.outcome)}<br>核对依据：${esc(round.review.evidence_reference)}<br>确认人：${esc(round.review.actor)}</p>`:''}</div></article>`).join('')||'<p class="muted">还没有提交处理结果。请先指派并登记实际处理进展。</p>';
  }
  async function open(id){
    const current=++generation;
    try{
      const [saved,files,related]=await Promise.all([api(root+'/'+encodeURIComponent(id)),
        api(root+'/'+encodeURIComponent(id)+'/evidence'),api(root+'/'+encodeURIComponent(id)+'/recurrences')]);
      if(current!==generation)return;
      row=saved;originals=files;recurrences=related;
      const d=row.data,live=!['accepted','cancelled'].includes(d.status);
      const actions=d.status==='reported'?button('assign','指派处理','primary'):
        ['assigned','working'].includes(d.status)?button('progress','登记处理进展')+button('result','提交验收','primary'):
        d.status==='awaiting_acceptance'?button('accept','核对并验收','primary')+button('return','退回整改'):'';
      openDialog(d.title,`<section class="wf-case-intro"><p class="eyebrow">${esc(kinds[d.request_type])} · ${esc(statuses[d.status]||'待核对')}</p><h3>${esc(d.title)}</h3><p>${d.status==='accepted'?'本次处理已由你验收。若再次出现，请另建请求并关联本记录。':d.status==='awaiting_acceptance'?'请对照验收标准和处理依据决定是否办结。':'请记录实际处理进展；服务方完成不等于你已验收。'}</p></section>${summary([['请求编号',d.code],['提报人',d.requester],['地点',d.location],['期望完成日期',d.due],['处理负责人',d.assigned_to||'尚未指派'],['服务方',d.provider||'尚未指派'],['处理期限',d.planned_due||'尚未确定']])}<section class="section-gap"><h3>问题与验收标准</h3><p>${esc(d.description)}</p><p class="note-block">验收标准：${esc(d.acceptance_criteria)}</p></section><section class="section-gap"><h3>处理进展</h3>${d.progress.map(entry=>`<p>${esc(entry.update||entry.text)}<small class="muted"> ${esc(entry.occurred_on)} · ${esc(entry.actor)}</small></p>`).join('')||'<p class="muted">尚未登记处理进展。</p>'}</section><section class="section-gap"><h3>处理与验收</h3>${rounds(d)}</section><section class="section-gap"><h3>原件与依据</h3>${originals.map(file=>file.error?`<p class="error">有一份原件无法核对，请保留记录并联系维护人员。</p>`:`<p><a href="${path()}/originals/${encodeURIComponent(file.id)}">下载原件：${esc(file.filename)}</a> · ${esc(file.size)} 字节</p>`).join('')||'<p class="muted">尚未上传原件。没有文件时，提交处理结果仍需填写可核对的处理编号。</p>'}${live?button('upload','上传处理原件'):''}</section><section class="section-gap"><h3>复发关联</h3>${d.recurrence_of?`<p>本次关联之前已验收的请求：<button type="button" data-service-open="${esc(d.recurrence_of)}">查看上次办理</button></p>`:'<p class="small muted">这是单独的请求记录。</p>'}${recurrences.map(item=>`<p>后续复发：<button type="button" data-service-open="${esc(item.id)}">${esc(item.data.title)} · ${esc(item.data.code)}</button></p>`).join('')}${d.status==='accepted'?button('recur','记录同类问题再次发生'):''}</section><div class="actions section-gap">${actions}${live?button('cancel','取消请求'):''}${d.status==='accepted'?`<a class="link-button" href="${path()}/archive-package">下载办结资料</a>`:''}<a class="link-button" href="${path()}/export">查看本单导出</a>${button('list','返回列表')}</div>${history(d)}<p class="small muted">这里保存你登记的处理和验收依据，不会自动联系服务方或证明线下维修已经完成。</p>`);
    }catch(error){notice(error.message,true);}
  }

  function commandForm(action){
    let content='';
    if(action==='assign')content=`<p>明确由谁处理、何时完成。指派只记录安排，不表示服务方已接单。</p><div class="field-grid">${input('处理负责人','assignee',row.data.assigned_to||'','','minlength="2" maxlength="80"')}${input('服务方或实际处理人','provider',row.data.provider||'','','minlength="2" maxlength="120"')}${input('约定完成日期','planned_due',row.data.planned_due||row.data.due,'date')}</div>${area('指派说明','note','',1000)}`;
    if(action==='progress')content=`<p>记录实际发生的处理过程；尚未解决也可以登记检查结果。</p>${input('处理日期','occurred_on',today(),'date')}${area('本次处理进展','update')}`;
    if(action==='result')content=`<p>请核对处理过程，并填写可核对的工单或处理编号；已上传原件时可一并关联，再提交本人验收。</p>${input('实际完成日期','completed_on',today(),'date')}${area('处理结果','summary')}${input('处理工单或依据编号','result_reference','','text','minlength="2" maxlength="300"')}${originals.length?`<fieldset><legend>关联本次处理依据（可选）</legend>${originals.filter(file=>!file.error).map(file=>`<label class="check"><input type="checkbox" name="evidence_ids" value="${esc(file.id)}">${esc(file.filename)}</label>`).join('')}</fieldset>`:''}`;
    if(['accept','return'].includes(action))content=`<p>${action==='accept'?'请对照原定标准核对实际结果；确认后本单办结，历史保留。':'请说明未通过的具体问题，处理人需重新登记进展和结果。'}</p>${area(action==='accept'?'验收结果':'退回整改原因','outcome')}${input('核对依据或记录编号','evidence_reference','','text','minlength="2" maxlength="300"')}`;
    if(action==='cancel')content=`<p class="note-block">取消只停止本次请求，不撤销已保存的处理记录。</p>${area('取消原因','reason','',1000)}`;
    const labels={assign:'指派处理',progress:'登记处理进展',result:'提交验收',accept:'核对并验收',return:'退回整改',cancel:'取消请求'};
    openDialog(labels[action],`<form id="service-command" data-action="${action}">${content}${confirmCheck}<div class="form-footer"><button class="primary">确认保存</button><button type="button" data-service-open="${esc(row.id)}">返回请求</button></div></form>`);
  }
  function uploadForm(){
    openDialog('上传处理原件',`<form id="service-upload"><p>上传现场照片、服务工单或处理记录。原件会留在本次请求中；办结后不能再添加。</p><label>原件文件<input type="file" name="file" accept=".txt,.csv,.pdf,.docx,.png,.jpg,.jpeg,.webp" required></label>${area('上传说明','reason','',1000)}${confirmCheck}<div class="form-footer"><button class="primary">保存原件</button><button type="button" data-service-open="${esc(row.id)}">返回请求</button></div></form>`);
  }

  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-service-list],[data-service-open],[data-service-action]');
    if(!target)return;
    target.disabled=true;
    try{
      if(target.hasAttribute('data-service-list')){await refresh();list();}
      else if(target.hasAttribute('data-service-open'))await open(target.dataset.serviceOpen);
      else if(target.dataset.serviceAction==='list'){await refresh();list();}
      else if(target.dataset.serviceAction==='create')create();
      else if(target.dataset.serviceAction==='recur'){await refresh();create(row.id);}
      else if(target.dataset.serviceAction==='upload')uploadForm();
      else commandForm(target.dataset.serviceAction);
    }catch(error){notice(error.message,true);}finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['service-create','service-command','service-upload'].includes(form.id))return;
    event.preventDefault();const submit=event.submitter;if(submit)submit.disabled=true;
    const values=new FormData(form);form._key ||= crypto.randomUUID();
    try{
      let saved;
      if(form.id==='service-create')saved=await api(root,{
        key:form._key,code:values.get('code'),request_type:values.get('request_type'),
        title:values.get('title'),location:values.get('location'),description:values.get('description'),
        requester:values.get('requester'),acceptance_criteria:values.get('acceptance_criteria'),
        due:values.get('due'),recurrence_of:values.get('recurrence_of')||null,
        synthetic:realData?false:values.has('synthetic'),
      });
      else if(form.id==='service-upload'){
        const file=values.get('file');if(!values.has('confirmed'))throw new Error('请先核对并确认上传。');
        if(!file?.size||file.size>8*1024*1024)throw new Error('文件为空或超过 8 MB，请检查后重试。');
        const response=await fetch(path()+'/originals',{method:'POST',headers:{
          'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,
          'X-Command-Key':form._key,'X-Record-Version':String(row.version),
          'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(values.get('reason')),
        },body:file});
        let payload;try{payload=await response.json();}catch{throw new Error('原件未保存，请检查连接后重试。');}
        if(!response.ok){if(response.status===401)showLogin();throw new Error(typeof payload.detail==='string'&&/[\u4e00-\u9fff]/.test(payload.detail)?payload.detail:'原件未保存，请核对后重试。');}
        saved=payload;
      }else{
        const action=form.dataset.action;
        const endpoint={accept:'review',return:'review'}[action]||action;
        const body={key:form._key,version:row.version,confirmed:values.has('confirmed')};
        for(const name of ['assignee','provider','planned_due','note','update','occurred_on','summary','result_reference','completed_on','outcome','evidence_reference','reason']){
          if(values.has(name))body[name]=values.get(name);
        }
        if(action==='result')body.evidence_ids=values.getAll('evidence_ids');
        if(['accept','return'].includes(action))body.decision=action;
        saved=await api(path()+'/'+endpoint,body);
      }
      await refresh();await open(saved.id);
      notice(form.id==='service-create'?'请求已保存，请指派处理人。':form.id==='service-upload'?'原件已保存，请继续核对处理记录。':form.dataset.action==='accept'?'已验收办结；如问题复发，请新建并关联本记录。':form.dataset.action==='return'?'已退回整改，原处理记录已保留。':'办理已保存，请继续处理下一步。');
    }catch(error){notice(error.message,true);}finally{if(submit?.isConnected)submit.disabled=false;}
  });
  return {list,open};
})();
