'use strict';
const PrivateCandidatesUI=(()=>{
  const s={row:null,epoch:0,originals:[],timer:null,pending:null,back:null,deadline:0};
  const categories={resume:'简历',interview:'私密面试资料',offer:'私密录用资料',contact:'联系方式'};
  const actions={unlock:'核对密码后打开',lock:'锁定资料',upload:'保存原件',download:'下载原件',package:'下载材料包',retention:'核对保管设置',stop_use:'停止使用原件'};
  const path=(row,suffix='')=>'/api/people/candidate-private-materials/'+encodeURIComponent(row.id)+suffix;
  const current=(row,epoch)=>s.row===row&&s.epoch===epoch&&state.csrf===row.csrf&&state.page===row.page&&state.navigationGeneration===row.navigation&&state.dialogOwner==='private-candidate'&&document.querySelector('#detail').open;
  const dialog=html=>{openDialog((s.row.name||'候选人')+' · 私密资料',html,'private-candidate');document.querySelector('#detail').dataset.privateCandidate='true';};
  function stopTimer(){if(s.timer!==null)clearTimeout(s.timer);s.timer=null;}
  async function quietLock(row){try{await fetch(path(row,'/lock'),{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':row.csrf},body:'{}'});}catch(_){} }
  function usable(row,epoch){
    if(!current(row,epoch))return false;
    if(s.deadline>0&&performance.now()>=s.deadline){locked(s.originals.length);void quietLock(row);return false;}
    return true;
  }
  async function leave(){
    const row=s.row;s.row=null;s.epoch++;s.originals=[];s.pending=null;s.back=null;s.deadline=0;stopTimer();
    const detail=document.querySelector('#detail');
    if(detail?.dataset.privateCandidate==='true'){document.querySelector('#dialog-body').innerHTML='';detail.dataset.privateCandidate='false';}
    if(row)await quietLock(row);
  }
  function locked(count=0){
    stopTimer();s.epoch++;s.originals=[];s.pending=null;s.deadline=0;
    dialog(`<section class="private-people"><p class="eyebrow">资料已锁定</p><h3>核对本人密码后查看</h3><p>已保管 ${Number(count)||0} 件原件。只打开这位候选人的资料，五分钟后自动锁定。</p><form id="private-candidate-unlock"><label>本人账户密码<input name="password" aria-label="本人账户密码" type="password" autocomplete="current-password" required maxlength="256"></label><label class="check"><input name="confirmed" type="checkbox" required>我已核对查看这位候选人资料的权限</label><div class="form-footer"><button class="primary">核对密码并打开</button><button type="button" data-private-candidate="return">返回招聘办理</button></div></form></section>`);
  }
  async function request(row,epoch,suffix,options={}){
    const valid=()=>['/status','/unlock'].includes(suffix)?current(row,epoch):usable(row,epoch);
    if(!valid())return null;
    const headers={'X-CSRF-Token':row.csrf,...options.headers};
    let response;try{response=await fetch(path(row,suffix),{...options,headers});}catch(error){if(!valid())return null;throw error;}
    if(!valid())return null;
    if(response.status===401){showLogin();return null;}
    if(response.status===403){locked(s.originals.length);throw new Error('私密资料已锁定，请重新核对本人密码。');}
    if(!response.ok){const error=new Error(response.status===409?'请先核对保管设置和原件状态，再继续办理。原件仍保留。':response.status===422?'请核对用途、依据材料、保管日期及确认勾选后再试。':'操作未完成，请核对密码、候选人和文件后再试。');error.status=response.status;throw error;}
    return response;
  }
  async function json(row,epoch,suffix,body){
    const valid=()=>['/status','/unlock'].includes(suffix)?current(row,epoch):usable(row,epoch);
    try{
      const response=await request(row,epoch,suffix,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
      if(!response)return null;const value=await response.json();return valid()?value:null;
    }catch(error){if(!valid())return null;throw error;}
  }
  async function render(row,epoch,remaining,started=performance.now()){
    if(!current(row,epoch))return false;
    const calculated=started+Math.max(0,(Math.min(Number(remaining)||0,300)-1))*1000;
    const deadline=s.deadline>0?Math.min(s.deadline,calculated):calculated;
    s.deadline=deadline;if(!usable(row,epoch))return false;stopTimer();
    s.timer=setTimeout(async()=>{if(!current(row,epoch))return;locked(s.originals.length);await quietLock(row);},Math.max(0,deadline-performance.now()));
    const [data,audit]=await Promise.all([json(row,epoch,''),json(row,epoch,'/audit')]);
    if(!current(row,epoch)||!data||!audit)return;
    if(performance.now()>=deadline){locked(data.originals.length);await quietLock(row);return;}
    s.originals=data.originals;
    const writable=!['closed','handed_off'].includes(row.status);
    const allUsable=s.originals.every(item=>item.retention_state==='active');
    dialog(`<section class="private-people"><div class="panel-heading"><h3>仅查看这位候选人的资料</h3><button type="button" data-private-candidate="lock">立即锁定</button></div><p class="note-block">私密资料不进入普通招聘材料或智能体。下载后请妥善保管，不要转存到共享资料或上传给模型。保管到期或停止使用后不能下载，原件和记录仍保留，不会自动销毁。</p><div class="actions">${writable?'<button type="button" data-private-candidate="upload">上传私密原件</button>':'<p>招聘已经结束或交接入职，只保留现有资料。新的人事材料请从员工资料入口保管。</p>'}${s.originals.length?`<button type="button" data-private-candidate="package" ${allUsable?'':'disabled'}>下载这位候选人的材料包</button>${allUsable?'':'<p class="small muted">材料包包含旧版本，请先逐份核对不能下载的资料。</p>'}`:''}<button type="button" data-private-candidate="return">返回招聘办理</button></div><h3 class="section-gap">保管的原件与旧版本</h3>${s.originals.map(item=>`<article class="wf-material"><p><strong>${esc(item.filename)}</strong> <span class="status">${item.status==='superseded'?'旧版本（保留）':'当前资料'}</span></p><p class="small muted">${esc(categories[item.category]||'私密资料')} · ${esc(item.reason)}</p><p>${esc({active:'当前保管设置已核对',expired:'保管已到期',stopped:'已停止使用',review_required:'待核对保管设置'}[item.retention_state]||'待核对保管设置')}${item.retention?.retain_until?` · 保管到 ${esc(item.retention.retain_until)}`:''}</p>${retentionSummary(item)}<div class="actions"><button type="button" data-private-candidate="download" data-id="${esc(item.id)}" ${item.retention_state==='active'?'':'disabled'}>下载原件</button><button type="button" data-private-candidate="retention" data-id="${esc(item.id)}">核对保管设置</button><button type="button" data-private-candidate="stop" data-id="${esc(item.id)}" ${item.retention_state==='stopped'?'disabled':''}>停止使用</button></div></article>`).join('')||'<p class="muted">尚未上传原件。请先核对需要保管的资料及保管权限。</p>'}<h3 class="section-gap">资料操作记录</h3><ul class="next-list">${audit.map(item=>`<li>${esc(actions[item.action]||'资料操作')} · ${esc(item.actor)} · ${esc(item.at.slice(0,16).replace('T',' '))}</li>`).join('')||'<li>尚无操作记录。</li>'}</ul></section>`);
    return true;
  }
  async function open(row,back){
    const previous=s.row;stopTimer();s.pending=null;s.originals=[];s.deadline=0;const epoch=++s.epoch;
    s.row={id:row.id,version:row.version,name:row.data.name,status:row.data.status,page:state.page,csrf:state.csrf,navigation:state.navigationGeneration};s.back=back;
    const selected=s.row;dialog('<p>正在核对资料，请稍候。</p>');
    try{
      if(previous&&(previous.id!==selected.id||previous.csrf!==selected.csrf))await quietLock(previous);
      if(!current(selected,epoch))return;
      const started=performance.now(),status=await json(selected,epoch,'/status');if(!status)return;
      if(!status.unlocked){locked(status.count);return;}
      await render(selected,epoch,status.expires_in,started);
    }catch(error){if(current(selected,epoch)){locked();notice('资料未能打开，请核对本人密码后再试。',true);}}
  }
  function retentionSummary(item){
    if(item.retention_state!=='stopped')return '';
    return `<p class="note-block">停止使用原因：${esc(item.stop_reason||'尚未记录，请核对操作记录。')}</p><p class="small muted">核对人：${esc(item.stop_actor||'待核对')} · 核对时间：${esc(item.stop_at||'待核对')}</p>`;
  }
  function retentionFields(data={}){
    return `<label>使用用途<textarea name="private_purpose" aria-label="使用用途" required minlength="2" maxlength="500">${esc(data.purpose||'')}</textarea></label><label>保管依据<select name="private_basis" aria-label="保管依据" required><option value="">请选择已核对的依据</option><option value="consent" ${data.basis==='consent'?'selected':''}>资料本人已明确同意</option><option value="verified_other" ${data.basis==='verified_other'?'selected':''}>已核对其他适用依据</option></select></label><label>依据材料<textarea name="private_basis_reference" aria-label="依据材料" required minlength="2" maxlength="1000">${esc(data.basis_reference||'')}</textarea></label><p class="small muted">记录同意材料或已核对依据的名称、位置和适用范围。系统只记录核对结果，不代替专业判断。</p><label>保管到<input name="private_retain_until" aria-label="保管到" type="date" required value="${esc(data.retain_until||'')}"></label><label class="check"><input name="private_consent" type="checkbox" ${data.consent_confirmed===true?'checked':''}>已核对资料本人的同意范围和依据材料；选择本人同意时必须勾选</label>`;
  }
  function retentionForm(item,stop=false){
    const history=Array.isArray(item.retention_history)?item.retention_history:[];
    dialog(`<form id="private-candidate-retention" class="private-people" data-id="${esc(item.id)}" data-stop="${stop}"><h3>${stop?'停止使用这份原件':'核对这份原件的保管设置'}</h3><p><strong>${esc(item.filename)}</strong></p><p>${stop?'停止使用后禁止下载原件及含有它的材料包，原件和记录仍保留，不会自动销毁。':'旧资料、到期资料或已停止使用的资料，需要重新核对当前用途、依据和期限，保存后才能恢复下载。日期当天仍可使用，第二天起停止下载。'}</p>${stop?'':retentionFields(item.retention||{})}<label>${stop?'停止使用原因':'本次核对说明'}<textarea name="reason" aria-label="${stop?'停止使用原因':'本次核对说明'}" required minlength="2" maxlength="1000"></textarea></label><label class="check"><input name="confirmed" type="checkbox" required>${stop?'我已核对并确认停止使用这份原件':'我已核对当前用途、依据材料和保管期限'}</label><p id="private-retention-save-status" aria-live="polite"></p><div class="form-footer"><button class="primary">${stop?'确认停止使用':'保存保管设置'}</button><button type="button" data-private-candidate="back">返回资料</button></div><h3 class="section-gap">此前保管设置</h3>${history.map(entry=>`<article class="wf-material"><p>${entry.legacy_unreviewed?'此前未核对保管设置':`使用用途：${esc(entry.purpose||'待核对')} · 保管到 ${esc(entry.retain_until||'待核对')}`}</p><p class="small muted">${esc(entry.basis_reference||'')} ${entry.use_stopped?'· 已停止使用':''} ${esc(entry.stop_reason||entry.retention_change_reason||'')}</p></article>`).join('')||'<p class="muted">尚无保管设置修订记录。</p>'}</form>`);
  }
  function retentionDetails(form){
    const value={purpose:form.elements.private_purpose.value,basis:form.elements.private_basis.value,
      basis_reference:form.elements.private_basis_reference.value,retain_until:form.elements.private_retain_until.value,
      consent_confirmed:form.elements.private_consent.checked,confirmed:form.elements.confirmed.checked};
    if(value.basis==='consent'&&!value.consent_confirmed)throw new Error('请先核对资料本人的同意范围和依据材料。');
    return value;
  }
  function uploadForm(){
    if(['closed','handed_off'].includes(s.row.status))return;
    s.pending=null;
    dialog(`<form id="private-candidate-upload" class="private-people"><h3>上传这位候选人的私密原件</h3><p>支持文本、普通文档、图片和 PDF，每件不超过 8 MB。请勿上传身份证件、工资或健康资料；资料分类不能代替内容核对。</p><label>资料分类<select name="category" aria-label="资料分类">${Object.entries(categories).map(([key,label])=>`<option value="${key}">${label}</option>`).join('')}</select></label><label>替换哪份原件<select name="replace" aria-label="替换哪份原件"><option value="">新增一份资料</option>${s.originals.filter(item=>item.status==='retained').map(item=>`<option value="${esc(item.id)}">${esc(item.filename)}</option>`).join('')}</select></label><p class="small muted">替换时分类需与原件一致，旧文件不会删除。录用后也不会自动复制到员工资料。</p><label>选择私密原件<input name="original" aria-label="选择私密原件" type="file" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg" required></label>${retentionFields()}<label>保管说明<textarea name="reason" aria-label="保管说明" required minlength="2" maxlength="1000"></textarea></label><label class="check"><input name="confirmed" type="checkbox" required>我已核对候选人、资料内容、用途和保管权限</label><p id="private-candidate-save-status" aria-live="polite"></p><div class="form-footer"><button class="primary">保存私密原件</button><button type="button" data-private-candidate="back">返回资料</button></div></form>`);
  }
  async function binary(row,epoch,suffix,filename){
    const response=await request(row,epoch,suffix,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key:crypto.randomUUID()})});
    if(!response)return;const blob=await response.blob();if(!usable(row,epoch))return;
    const url=URL.createObjectURL(blob),anchor=document.createElement('a');
    try{anchor.href=url;anchor.download=filename;anchor.click();}finally{setTimeout(()=>URL.revokeObjectURL(url),0);}
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-private-candidate]');if(!button||!s.row)return;
    const row=s.row,epoch=s.epoch;if(!current(row,epoch))return;button.disabled=true;
    try{
      const action=button.dataset.privateCandidate;
      if(!['lock','back','return'].includes(action)&&!usable(row,epoch))return;
      if(action==='lock'){locked(s.originals.length);await quietLock(row);}
      else if(action==='upload')uploadForm();
      else if(['retention','stop'].includes(action)){const item=s.originals.find(original=>original.id===button.dataset.id);if(item)retentionForm(item,action==='stop');}
      else if(action==='back')await open({id:row.id,version:row.version,data:{name:row.name,status:row.status}},s.back);
      else if(action==='return'){const back=s.back,generation=state.dialogGeneration;await leave();if(state.csrf===row.csrf&&state.page===row.page&&state.dialogOwner==='private-candidate'&&state.dialogGeneration===generation&&back)await back();}
      else if(action==='package')await binary(row,epoch,'/package','候选人私密材料.zip');
      else if(action==='download'){const original=s.originals.find(item=>item.id===button.dataset.id);if(original)await binary(row,epoch,'/originals/'+encodeURIComponent(original.id)+'/download',original.filename);}
    }catch(error){if(usable(row,epoch))notice(error.message,true);}finally{if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['private-candidate-unlock','private-candidate-upload','private-candidate-retention'].includes(form.id)||!s.row)return;
    event.preventDefault();const row=s.row,epoch=s.epoch;if(!current(row,epoch)||form._busy)return;
    form._busy=true;const button=event.submitter;if(button)button.disabled=true;
    try{
      if(form.id!=='private-candidate-unlock'&&!usable(row,epoch))return;
      if(form.id==='private-candidate-unlock'){
        let password=form.elements.password.value;form.elements.password.value='';const started=performance.now();
        try{const result=await json(row,epoch,'/unlock',{password,purpose:'review',confirmed:form.elements.confirmed.checked});if(result)await render(row,epoch,result.expires_in,started);else await quietLock(row);}finally{password='';}
      }else if(form.id==='private-candidate-retention'){
        if(!form._request){
          const item=s.originals.find(original=>original.id===form.dataset.id);if(!item)throw new Error('原件需要重新核对，请返回资料后再打开。');
          const stop=form.dataset.stop==='true',body={key:crypto.randomUUID(),version:item.version,reason:form.elements.reason.value};
          if(stop)body.confirmed=form.elements.confirmed.checked;else body.retention=retentionDetails(form);
          form._request={suffix:'/originals/'+encodeURIComponent(item.id)+'/retention'+(stop?'/stop':''),body,unknown:false};
          form.querySelectorAll('input,select,textarea').forEach(field=>field.disabled=true);
        }
        const saved=await json(row,epoch,form._request.suffix,form._request.body);if(!saved||!current(row,epoch))return;
        if(saved.candidate_id!==row.id||saved.id!==form.dataset.id)throw new Error('保存结果需要重新核对，请返回资料查看。');
        if(await render(row,epoch,Math.max(0,(s.deadline-performance.now())/1000))&&current(row,epoch))notice('保管设置已记录，原件和修订记录仍保留。');
      }else{
        if(!s.pending){
          const file=form.elements.original.files[0];if(!file||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的原件。');
          const replace=s.originals.find(item=>item.id===form.elements.replace.value),retention=retentionDetails(form);
          const headers={'Content-Type':'application/octet-stream','X-Command-Key':crypto.randomUUID(),'X-Record-Version':String(row.version),
            'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(form.elements.reason.value),
            'X-Private-Category':form.elements.category.value,'X-Private-Confirmed':String(form.elements.confirmed.checked),
            'X-Private-Purpose':encodeURIComponent(retention.purpose),'X-Private-Basis':retention.basis,
            'X-Private-Basis-Reference':encodeURIComponent(retention.basis_reference),'X-Private-Retain-Until':retention.retain_until,
            'X-Private-Consent-Confirmed':String(retention.consent_confirmed)};
          if(replace){headers['X-Replace-Original']=replace.id;headers['X-Replace-Version']=String(replace.version);}
          form.querySelectorAll('input,select,textarea').forEach(field=>field.disabled=true);
          let raw;try{raw=await file.arrayBuffer();}catch(error){if(usable(row,epoch))form.querySelectorAll('input,select,textarea').forEach(field=>field.disabled=false);throw error;}
          if(!usable(row,epoch))return;
          s.pending={headers,raw,unknown:false};
        }
        const pending=s.pending;
        const response=await request(row,epoch,'/originals',{method:'POST',headers:pending.headers,body:pending.raw});
        if(!response)return;
        const saved=await response.json();if(!usable(row,epoch))return;
        if(saved.candidate_id!==row.id||!saved.id)throw new Error('保存结果需要重新核对，请先返回资料查看。');
        s.pending=null;if(await render(row,epoch,Math.max(0,(s.deadline-performance.now())/1000))&&current(row,epoch))notice('私密原件已保存，旧版本仍保留。');
      }
    }catch(error){if(form.id==='private-candidate-unlock'?current(row,epoch):usable(row,epoch)){
      if(s.pending){if(!s.pending.unknown&&[409,422].includes(error.status)){s.pending=null;form.querySelectorAll('input,select,textarea').forEach(field=>field.disabled=false);}else s.pending.unknown=true;}
      if(form._request){if(!form._request.unknown&&[409,422].includes(error.status)){form._request=null;form.querySelectorAll('input,select,textarea').forEach(field=>field.disabled=false);}else form._request.unknown=true;}
      const message=s.pending?'保存结果尚未确认。重试只提交原文件；也可返回资料核对。':form._request?'保存结果尚未确认。重试只提交本次设置；也可返回资料核对。':error.message;
      const status=form.querySelector('#private-candidate-save-status')||form.querySelector('#private-retention-save-status');if(status)status.textContent=message;else notice(message,true);
      if(s.pending&&button)button.textContent='重试保存原文件';else if(form._request&&button)button.textContent='重试保存本次设置';
    }}finally{form._busy=false;if(button?.isConnected)button.disabled=false;}
  });
  document.addEventListener('visibilitychange',()=>{if(document.hidden)void leave();});
  document.querySelector('#detail')?.addEventListener('close',()=>{void leave();});
  return {open,leave};
})();
