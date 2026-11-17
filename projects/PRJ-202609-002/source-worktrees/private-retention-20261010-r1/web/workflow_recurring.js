'use strict';
// Calendar reminders are not business results. Each period requires fresh inputs.
const WorkflowRecurringUI = (() => {
  const domains={finance:'财务',legal:'法务',people:'人力',admin:'行政'};
  const rules={draft:'待核对启用',active:'持续生成待办',paused:'已暂停',exhausted:'期次已生成，仍需办理',retired:'已停用'};
  const periods={waiting:'待核对本期',started:'已建立办理记录',skipped:'本期已说明不办理'};
  const units={daily:'天',weekly:'周',monthly:'月',yearly:'年'};
  const names={activate:'启用周期',pause:'暂停周期',resume:'恢复周期',retire:'停用周期',retarget:'重新核对流程版本'};
  const effects={activate:'启用后，到期事项会加入待办。每一期仍需重新核对对象和材料，不会自动办理。',
    pause:'暂停期间不生成新期次，已有办理记录继续保留。恢复后会补齐暂停期间的到期事项。',
    resume:'恢复后会补齐暂停期间的到期事项，每一期仍需单独核对。',
    retire:'停用后不再生成或开始新期次，已建立的办理记录仍可继续。要改变周期，请另建安排。',
    retarget:'仅更换尚未开始的期次及后续安排。已经建立的办理记录仍使用原版本，不会改写原材料或确认。'};
  const s={active:false,domain:'admin',view:0,detail:0,owner:null,rows:[],templates:[],record:null,period:null,spec:null};
  const base=domain=>'/api/workflows/'+domain;
  const button=(label,action,id='',primary=false)=>`<button type="button" data-rc="${action}" data-id="${esc(id)}"${primary?' class="primary"':''}>${esc(label)}</button>`;
  const field=(label,name,value='',type='text',extra='')=>`<label>${esc(label)}<input name="${name}" type="${type}" value="${esc(value)}" ${extra}></label>`;
  const note=()=>'<label>本次核对或操作说明<textarea name="note" aria-label="本次核对或操作说明" minlength="2" maxlength="1000" required></textarea></label>';
  const validRow=(row,kind,id=null)=>row&&row.kind===kind&&typeof row.id==='string'&&(!id||row.id===id)&&Number.isInteger(row.version)&&row.version>0&&row.data;
  const currentView=owner=>s.active&&owner.view===s.view&&owner.domain===s.domain&&state.page==='workflows'&&
    state.csrf===owner.csrf&&state.navigationGeneration===owner.navigation&&!$('#workspace')?.hidden;
  const current=owner=>currentView(owner)&&owner.detail===s.detail&&owner.dialog===state.dialogGeneration&&
    (!owner.opened||$('#detail')?.open)&&state.dialogOwner==='workflow-recurring';
  function invalidate(){
    s.active=false;++s.view;++s.detail;s.owner=null;
    if(state.dialogOwner==='workflow-recurring'&&$('#detail')?.open)$('#detail').close();
  }
  function viewOwner(){return {view:s.view,domain:s.domain,csrf:state.csrf,navigation:state.navigationGeneration};}
  function owner(){const value={...viewOwner(),detail:++s.detail,dialog:state.dialogGeneration,opened:false};s.owner=value;return value;}
  function show(value,title,html){
    if(!currentView(value)||value.detail!==s.detail)return false;
    if(value.opened&&!current(value))return false;
    openDialog(title,html,'workflow-recurring');value.dialog=state.dialogGeneration;value.opened=true;return true;
  }
  const read=(value,path)=>api(path,undefined,{},()=>current(value));
  const failRead=(value,action,id)=>show(value,'资料尚未读取',`<p role="status">请检查连接后重新读取，已有记录不会改变。</p>${button('重新读取',action,id)}`);
  function controls(){return `<section class="wf-controls"><label>所属职能<select id="rc-domain" aria-label="所属职能">${Object.entries(domains).map(([id,label])=>`<option value="${id}"${id===s.domain?' selected':''}>${label}</option>`).join('')}</select></label>${button('返回流程办理','back')}${button('检查到期待办','refresh')}</section>`;}
  async function render(domain=s.domain,refresh=false){
    if(!Object.hasOwn(domains,domain))return false;
    invalidate();s.active=true;s.domain=domain;const view=viewOwner();
    heading('按周期，提前安排下一次','到期只生成待办；每期材料和实际结果都需重新核对。',button('新增周期安排','new','',true));
    $('#content').innerHTML=controls()+'<section class="panel"><p role="status">正在读取周期安排…</p></section>';
    try{
      if(refresh){await api('/api/reminders/'+domain+'/refresh',{}, {},()=>currentView(view));if(!currentView(view))return false;}
      const [rows,templates]=await Promise.all([api(base(domain)+'/schedules',undefined,{},()=>currentView(view)),
        api(base(domain)+'/templates',undefined,{},()=>currentView(view))]);
      if(!currentView(view))return false;
      if(!Array.isArray(rows)||!rows.every(row=>validRow(row,'workflow_schedule'))||!Array.isArray(templates))throw Error('Unreadable schedule response');
      s.rows=rows;s.templates=templates;
      paintList();return true;
    }catch(error){if(currentView(view))$('#content').innerHTML=controls()+'<section class="panel"><p role="status">周期安排未读取，请检查连接后重新读取。</p>'+button('重新读取','reload')+'</section>';return false;}
  }
  function paintList(){
      const rows=s.rows,domain=s.domain;
      $('#content').innerHTML=controls()+`<section class="panel"><h2>${esc(domains[domain])}周期安排</h2>${rows.length?rows.map(row=>{
        const d=row.data;return `<article class="record"><div class="record-main"><p class="record-title">${esc(d.name)}</p><div class="record-meta"><span class="status">${esc(rules[d.status]||'待核对')}</span><span>每 ${esc(d.interval)} ${esc(units[d.cadence]||'待核对')}一次</span><span>负责人：${esc(d.responsible)}</span></div><p class="small muted">${esc(d.template_name)} · 第 ${esc(d.template_revision)} 版 · 已生成 ${esc(d.generated_count)} 期${row.next_due?' · 下一期 '+esc(row.next_due):''}</p>${row.template_check?.valid===false?'<p class="small danger">流程版本已变化，请重新核对后继续。</p>':''}</div>${button('查看安排与期次','schedule',row.id)}</article>`;
      }).join(''):'<div class="empty"><h3>还没有周期安排</h3><p>先启用适用的流程模板，再设置每月或每年的重复事项。</p>'+button('新增周期安排','new')+'</div>'}</section>`;
  }
  function updateList(row){
    const existing=s.rows.findIndex(item=>item.id===row.id);
    if(existing<0)s.rows.unshift(row);else s.rows[existing]=row;
    paintList();
  }
  function settings(row=null){
    const d=row?.data||{},active=s.templates.filter(t=>validRow(t,'workflow_template')&&t.data.status==='active');
    if(!active.length){show(owner(),'尚无可用流程模板','<p>请先返回流程办理，核对并启用一个模板，再建立周期安排。</p>'+button('返回流程办理','back'));return;}
    s.record=row;
    const value=owner();
    show(value,row?'修改周期草稿':'新增周期安排',`<form id="rc-settings" data-edit="${row?'true':'false'}"><label>适用流程模板<select name="template_id" aria-label="适用流程模板" required><option value="">请选择已启用模板</option>${active.map(t=>`<option value="${esc(t.id)}"${t.id===d.template_id?' selected':''}>${esc(t.data.definition.name)} · 第 ${esc(t.data.revision)} 版</option>`).join('')}</select></label><div class="field-grid">${field('安排名称','name',d.name||'','text','required minlength="2" maxlength="160"')}${field('负责人','responsible',d.responsible||'','text','required minlength="2" maxlength="120"')}<label>重复单位<select name="cadence" aria-label="重复单位">${Object.entries(units).map(([id,label])=>`<option value="${id}"${(d.cadence||'monthly')===id?' selected':''}>按${label}重复</option>`).join('')}</select></label>${field('间隔几个单位','interval',d.interval||1,'number','required min="1" max="365" step="1"')}${field('第一期日期','start_on',d.start_on||today(),'date','required')}${field('最后一期日期（选填）','end_on',d.end_on||'','date')}${field('最多生成多少期（选填）','max_runs',d.max_runs||'','number','min="1" max="10000" step="1"')}</div><p class="note-block">月末及闰日按第一期日期计算：当月没有该日期时使用月末，后续仍以原日期为准。保存草稿不会生成待办，核对并启用后才开始。</p>${testCheck}<div class="form-footer"><button class="primary">保存周期草稿</button>${button('返回安排','reload')}</div></form>`);
  }
  async function schedule(id){
    const value=owner();show(value,'正在读取周期安排','<p role="status">正在读取安排与期次…</p>');
    try{
      const [row,items,templates]=await Promise.all([read(value,base(value.domain)+'/schedules/'+encodeURIComponent(id)),
        read(value,base(value.domain)+'/schedules/'+encodeURIComponent(id)+'/periods'),read(value,base(value.domain)+'/templates')]);
      if(!current(value))return;
      if(!validRow(row,'workflow_schedule',id)||!Array.isArray(items)||!items.every(p=>validRow(p,'workflow_period')&&p.data.schedule_id===id)||!Array.isArray(templates))throw Error('Unreadable schedule');
      s.record=row;s.templates=templates;updateList(row);const d=row.data;
      const actions=(d.status==='draft'?button('修改草稿','edit')+button(names.activate,'action','activate',true):d.status==='active'?button(names.pause,'action','pause'):d.status==='paused'?button(names.resume,'action','resume',true):'')+
        (d.status!=='retired'?button(names.retarget,'action','retarget')+button(names.retire,'action','retire'):'');
      show(value,d.name,`<p class="eyebrow">${esc(domains[value.domain])} · ${esc(rules[d.status]||'待核对')}</p><dl class="summary"><dt>周期</dt><dd>每 ${esc(d.interval)} ${esc(units[d.cadence]||'待核对')}一次</dd><dt>第一期</dt><dd>${esc(d.start_on)}</dd><dt>负责人</dt><dd>${esc(d.responsible)}</dd><dt>流程版本</dt><dd>${esc(d.template_name)} · 第 ${esc(d.template_revision)} 版</dd><dt>下一期</dt><dd>${esc(row.next_due||'没有后续期次')}</dd><dt>结束限制</dt><dd>${esc(d.end_on||'未设最后日期')} · ${d.max_runs?'最多 '+esc(d.max_runs)+' 期':'未设期数上限'}</dd></dl>${row.template_check?.valid===false?'<p class="note-block">流程版本已变化。请重新核对流程版本后，再继续生成或开始本期待办。</p>':''}<div class="detail-actions">${actions}</div><h3>各期办理</h3><p class="small muted">“已生成”不等于“已办结”。打开本期查看材料与实际办理进度。</p>${items.length?`<ol class="wf-timeline">${items.map(p=>`<li><p><time class="data">${esc(p.data.due)}</time> · 第 ${esc(p.data.index+1)} 期</p><p>${esc(periods[p.data.status]||'待核对')}</p>${button('打开本期','period',p.id)}</li>`).join('')}</ol>`:'<p>尚无期次。启用后由工作台检查到期事项，也可关闭窗口后点击“检查到期待办”。</p>'}<details class="section-gap"><summary>查看周期变更记录</summary><ol class="wf-history">${d.history.map(h=>`<li>${esc(names[h.action]||({edit:'修改草稿',generated:'生成到期待办'}[h.action])||'安排已更新')}${h.note?'：'+esc(h.note):''}<small>${esc(h.at)} · ${esc(h.actor==='system'?'工作台自动检查':h.actor)}</small></li>`).join('')||'<li>尚无变更记录。</li>'}</ol></details>`);
    }catch(error){if(current(value))failRead(value,'schedule',id);}
  }
  function actionForm(action){
    const row=s.record;if(!row||!Object.hasOwn(names,action))return;
    const active=s.templates.filter(t=>validRow(t,'workflow_template')&&t.data.status==='active'&&t.data.definition.code===row.data.template_code);
    show(owner(),names[action],`<form id="rc-action" data-action="${action}"><p>${esc(row.data.name)}</p><p class="note-block">${esc(effects[action])}</p>${action==='retarget'?`<label>重新核对后使用的流程版本<select name="template_id" aria-label="重新核对后使用的流程版本" required><option value="">请选择同一流程的已启用版本</option>${active.map(t=>`<option value="${esc(t.id)}">${esc(t.data.definition.name)} · 第 ${esc(t.data.revision)} 版</option>`).join('')}</select></label>`:''}${note()}${confirmCheck}<div class="form-footer"><button class="primary">${esc(names[action])}</button>${button('返回周期安排','schedule',row.id)}</div></form>`);
  }
  async function period(id){
    const value=owner();show(value,'正在读取本期','<p role="status">正在读取本期待办…</p>');
    try{
      const row=await read(value,base(value.domain)+'/periods/'+encodeURIComponent(id));if(!current(value))return;
      if(!validRow(row,'workflow_period',id))throw Error('Unreadable period');
      const parent=await read(value,base(value.domain)+'/schedules/'+encodeURIComponent(row.data.schedule_id));if(!current(value))return;
      if(!validRow(parent,'workflow_schedule',row.data.schedule_id))throw Error('Unreadable parent');
      s.period=row;s.record=parent;updateList(parent);const d=row.data;
      const ready=d.status==='waiting'&&['active','exhausted'].includes(parent.data.status)&&parent.template_check?.valid;
      show(value,parent.data.name+' · '+d.due,`<p class="eyebrow">第 ${esc(d.index+1)} 期 · ${esc(periods[d.status]||'待核对')}</p><p>${esc(d.template_name)} · 第 ${esc(d.template_revision)} 版 · 负责人：${esc(d.responsible)}</p><p class="note-block">本期必须重新选择办理对象、核对本期材料。不会沿用上期原件或批准结果。</p>${d.status==='waiting'&&!ready?'<p>本期暂不能开始：请先返回周期安排，核对暂停、停用或流程版本变化。</p>':''}<div class="detail-actions">${ready?button('核对并开始本期','start','',true)+button('本期不办理并说明','skip'):''}${d.status==='started'&&d.case_id?button('打开本期办理记录','case',d.case_id,true):''}${button('返回周期安排','schedule',d.schedule_id)}</div>${d.status==='skipped'?'<p>已记录本期不办理的说明，不代表业务已经完成。</p>':''}<ol class="wf-history">${d.history.map(h=>`<li>${esc({start:'已建立本期办理',skip:'本期不办理',retarget:'重新核对流程版本'}[h.action]||'本期记录已更新')}${h.note?'：'+esc(h.note):''}<small>${esc(h.at)} · ${esc(h.actor)}</small></li>`).join('')}</ol>`);
    }catch(error){if(current(value))failRead(value,'period',id);}
  }
  async function startForm(){
    const row=s.period;if(!row)return;const value=owner();show(value,'核对本期材料','<p role="status">正在读取流程模板与可选对象…</p>');
    try{
      const [template,subjects]=await Promise.all([read(value,base(value.domain)+'/templates/'+encodeURIComponent(row.data.template_id)),read(value,base(value.domain)+'/subjects')]);
      if(!current(value))return;
      if(!validRow(template,'workflow_template',row.data.template_id)||template.data.status!=='active'||template.data.revision!==row.data.template_revision||!Array.isArray(subjects))throw Error('Unreadable current template');
      s.spec=template.data.definition;
      if(value.domain==='people'&&['B-08-PROBATION','B-08-ASSIGNMENT','B-08-LABOR'].includes(s.spec.code)){
        const lifecycleSubjects=await read(value,base(value.domain)+'/lifecycle-subjects');
        if(!current(value))return;
        if(!Array.isArray(lifecycleSubjects))throw Error('Unreadable native people subjects');
        subjects.splice(0,subjects.length,...lifecycleSubjects);
      }
      show(value,'核对并开始本期',`<form id="rc-start"><p>${esc(s.record.data.name)} · ${esc(row.data.due)}</p>${field('本期事项名称','title',s.record.data.name+' · '+row.data.due,'text','required minlength="2" maxlength="160"')}<p class="note-block">请填写本期实际材料；尚未取得的材料可以留空，建立后仍需逐项补齐原件和核对。不会复制上期材料或确认。</p>${WorkflowUI.recurringFields(value.domain,s.spec,subjects)}${note()}${testCheck}${confirmCheck}<div class="form-footer"><button class="primary">建立本期办理记录</button>${button('返回本期待办','period',row.id)}</div></form>`);
    }catch(error){if(current(value))show(value,'本期材料尚未读取','<p>请检查连接、核对当前流程版本，再重新打开本期。已有记录不会改变。</p>'+button('返回本期待办','period',row.id));}
  }
  function skipForm(){const row=s.period;if(row)show(owner(),'本期不办理并说明',`<form id="rc-skip"><p>${esc(s.record.data.name)} · ${esc(row.data.due)}</p><p class="note-block">只记录本期不办理的原因，不会把业务标成完成，也不影响后续期次。</p>${note()}${confirmCheck}<div class="form-footer"><button class="primary">保存本期不办理说明</button>${button('返回本期待办','period',row.id)}</div></form>`);}
  function freeze(form,disabled){form.querySelectorAll('input,select,textarea,button[type="submit"],button:not([type])').forEach(control=>{control.disabled=disabled;});}
  function formError(message){$('#dialog-error').textContent=message;}
  async function write(form,operation){
    const value=operation.owner;if(!current(value)||!form.isConnected||operation.pending)return;
    operation.pending=true;freeze(form,true);formError('正在保存，请稍候。');
    try{
      const row=await api(operation.path,operation.body,{},()=>current(value)&&form.isConnected);
      if(!current(value)||!form.isConnected)return;
      if(!validRow(row,operation.kind,operation.id)||operation.version&&row.version<=operation.version)throw Error('Unverified save response');
      if(operation.kind==='workflow_period'&&(row.data.schedule_id!==operation.parent||operation.started&&(row.data.status!=='started'||!row.data.case_id)))throw Error('Unverified period link');
      form._operation=null;formError('');
      if(operation.kind==='workflow_period')await period(row.id);else await schedule(row.id);
    }catch(error){
      if(!current(value)||!form.isConnected)return;
      if([400,403,404,409,422].includes(error.status)){
        form._operation=null;freeze(form,false);
        formError(error.status===409?'记录已有变化。请返回原安排重新读取，再核对本次操作。':'本次内容未保存。请核对填写内容与当前工作区，再重试。');
      }else{
        // An uncertain acknowledgement must never silently become a new command.
        operation.uncertain=true;formError('尚不能确认保存结果。请检查连接后重试本次保存，或返回原记录核对。');
        if(!form.querySelector('[data-rc="retry"]'))form.insertAdjacentHTML('beforeend','<div class="form-footer">'+button('重试本次保存','retry')+'</div>');
      }
    }finally{operation.pending=false;}
  }
  async function submit(form){
    const value=s.owner;if(!value||!current(value)||!form.isConnected)return;
    if(form._operation){if(!form._operation.uncertain)await write(form,form._operation);return;}
    const data=new FormData(form),path=base(value.domain),body={key:crypto.randomUUID()};let operation;
    if(form.id==='rc-settings'){
      Object.assign(body,{template_id:data.get('template_id'),name:data.get('name'),responsible:data.get('responsible'),cadence:data.get('cadence'),
        interval:Number(data.get('interval')),start_on:data.get('start_on'),end_on:data.get('end_on')||null,max_runs:data.get('max_runs')?Number(data.get('max_runs')):null,synthetic:!realData});
      if(form.dataset.edit==='true')body.version=s.record.version;
      operation={path:path+'/schedules'+(body.version?'/'+encodeURIComponent(s.record.id)+'/edit':''),kind:'workflow_schedule',id:body.version?s.record.id:null,version:body.version};
    }else{
      if(data.get('confirmed')!=='on'){formError('请本人核对本次操作后确认。');return;}
      Object.assign(body,{confirmed:true,note:data.get('note')});
      if(form.id==='rc-action'){
        Object.assign(body,{version:s.record.version,action:form.dataset.action});if(body.action==='retarget')body.template_id=data.get('template_id');
        operation={path:path+'/schedules/'+encodeURIComponent(s.record.id)+'/action',kind:'workflow_schedule',id:s.record.id,version:s.record.version};
      }else{
        body.version=s.period.version;
        if(form.id==='rc-start')Object.assign(body,{title:data.get('title'),synthetic:!realData,subject_id:data.get('subject_id')||null,
          materials:Object.fromEntries(s.spec.materials.filter(m=>m.kind!=='file').map(m=>[m.key,data.get('m-'+m.key)||'']))});
        operation={path:path+'/periods/'+encodeURIComponent(s.period.id)+(form.id==='rc-start'?'/start':'/skip'),kind:'workflow_period',id:s.period.id,version:s.period.version,parent:s.period.data.schedule_id,started:form.id==='rc-start'};
      }
    }
    if(['rc-settings','rc-start'].includes(form.id)&&!realData&&data.get('synthetic')!=='on'){formError('请确认这里只填写测试资料。');return;}
    operation={...operation,owner:value,body:JSON.parse(JSON.stringify(body)),pending:false,uncertain:false};form._operation=operation;await write(form,operation);
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-rc]');if(!target||!target.isConnected||!s.active||state.page!=='workflows'||$('#workspace')?.hidden)return;
    const action=target.dataset.rc,id=target.dataset.id;target.disabled=true;
    try{
      if(action==='back')await WorkflowUI.render();
      else if(action==='reload'||action==='refresh')await render(s.domain,action==='refresh');
      else if(action==='new')settings();else if(action==='schedule')await schedule(id);else if(action==='edit')settings(s.record);
      else if(action==='action')actionForm(id);else if(action==='period')await period(id);else if(action==='start')await startForm();else if(action==='skip')skipForm();
      else if(action==='case')await WorkflowUI.openFromReminder(s.domain,id);
      else if(action==='retry'){const form=target.closest('form');if(form?._operation?.uncertain)await write(form,form._operation);}
    }finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('change',event=>{if(event.target.id==='rc-domain'&&s.active)void WorkflowUI.openRecurring(event.target.value);});
  document.addEventListener('submit',async event=>{if(!['rc-settings','rc-action','rc-start','rc-skip'].includes(event.target.id))return;event.preventDefault();await submit(event.target);});
  async function openFromReminder(domain,id){await WorkflowUI.openRecurring(domain);if(s.active&&s.domain===domain)await period(id);}
  return {render,invalidate,openFromReminder};
})();
