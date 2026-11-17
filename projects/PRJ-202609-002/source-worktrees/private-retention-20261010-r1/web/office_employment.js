'use strict';
window.OfficeEmploymentUI=(()=>{
  const base='/api/erp/office/people/employment',ui=()=>OfficeBusinessUI;
  const key=()=>crypto.randomUUID();
  let epoch=0,current=null,context=null;
  const phases={onboarding:'入职办理',record:'在职资料',probation:'试用期',assignment:'任职变更',offboarding:'离职交接'};
  const states={onboarding:'入职办理',active:'在职',offboarding:'离职交接',departed:'已离职',scheduled:'待生效',blocked:'需重新核对',applied:'已生效',cancelled:'已取消',prepared:'待核对',used:'已用于任职计划'};
  const actions={recruitment_handoff:'招聘转入职',plan_effect:'核准计划到期核对',task:'核对办理清单',activate:'确认入职',depart:'发起离职交接',finish:'确认离职完成',probation:'登记试用期决定',assignment:'登记任职决定','assignment-correction':'更正任职记录','assignment-cancel':'撤销未生效任职计划',catalog:'保存材料清单',material:'核对员工材料','prepare-context':'准备目标岗位材料','cancel-context':'取消目标材料准备',upload:'上传员工原件',report:'保存 Excel 与中文报告'};
  const kinds={'probation.confirm':'确认转正','probation.extend':'延长试用期',assignment:'任职变更','assignment.correction':'任职更正'};
  const materialStates={missing:'待补充',not_applicable:'当前不适用',facts_changed:'任职资料变化，需重核',waived:'已批准不需补收',applicability_unknown:'适用条件待核对',accepted:'已核对原件',original_unavailable:'原件待重新核对'};
  const val=(f,n)=>f.querySelector('[name="'+n+'"]')?.value??'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const select=(label,name,rows,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(String(value)===String(x.id)?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const btn=(action,label,extra='')=>'<button type="button" data-office-employee="'+action+'" '+extra+'>'+esc(label)+'</button>';
  const td=(x,n=false)=>ui().td(x,n),table=(h,r)=>ui().table(h,r);
  function scope(dialog=false){const pin=epoch,parent=OfficePeopleUI.scope(dialog);return ()=>pin===epoch&&parent();}
  const live=c=>c&&c===context&&c.valid()&&c.form?.isConnected;
  const originals=()=>current.originals.filter(x=>!x.error).map(x=>({id:x.id,label:x.filename}));
  const can=a=>current?.actions.includes(a);
  const labelValue=(v,k)=>v===null||v===undefined?'尚未登记':k==='tasks'?Object.entries(v).map(([n,done])=>n+'：'+(done?'已核对':'待核对')).join('；'):k==='status'?(states[v]||'待核对'):k==='probation_status'?({pending:'待核对',confirmed:'已转正'}[v]||'待核对'):String(v);
  const factNames={status:'员工状态',role:'岗位',department:'部门',location:'地点',start:'入职日期',probation_end:'试用期结束',probation_status:'试用期状态',end:'离职日期',confirmed_on:'转正日期',tasks:'办理清单',name:'姓名',code:'工号'};
  function form(action,html,data={}){
    epoch++;openDialog(actions[action]||'员工办理','<form id="office-employment-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+html+
      '<label>办理说明<textarea name="reason" minlength="2" maxlength="500" required></textarea></label><label class="check-row"><input type="checkbox" required>我已核对本次员工、原件和办理依据</label><button type="submit">保存本次办理</button></div></form>','office-people');
    context={action,result:current,row:current.employee,...data,form:$('#office-employment-form'),valid:scope(true),csrf:state.csrf};
  }
  async function open(id,stage='',target=''){
    epoch++;context=null;const valid=scope(),params=new URLSearchParams();if(stage)params.set('stage',stage);if(target)params.set('context_id',target);
    const result=await api(base+'/'+encodeURIComponent(id)+(params.size?'?'+params:''),undefined,{},valid);if(!valid()||!result)return;current=result;
    const r=result.employee,d=r.data;let html='<div class="actions">'+result.actions.filter(x=>['activate','depart','finish','probation','assignment','upload'].includes(x)).map(x=>btn('action',actions[x],'data-action="'+x+'"')).join(' ')+btn('action',actions.report,'data-action="report"')+'</div><p>'+esc(d.code+' · '+d.name)+' · '+esc(states[d.status])+'</p>'+table(['岗位','部门','地点','入职日期','试用期结束','离职日期'],['<tr>'+td(d.role)+td(d.department)+td(d.location)+td(d.start)+td(d.probation_end)+td(d.end)+'</tr>']);
    if(result.recruitment_source)html+='<p>原招聘与录用：'+btn('recruitment-source',result.recruitment_source.code,'data-id="'+esc(result.recruitment_source.id)+'"')+'</p>';
    else if(result.recruitment_source_pending)html+='<p>原招聘交接关系待核对，请联系人事经办检查，原记录继续保留。</p>';
    html+='<h3>办理清单</h3>'+table(['事项','当前结果','办理'],Object.entries(d.tasks||{}).map(([name,done])=>'<tr>'+td(name)+td(done?'已核对':'待核对')+'<td>'+(can('task')?btn('task',done?'重新核对':'确认已核对','data-task="'+esc(name)+'" data-done="'+(!done)+'"'):'')+'</td></tr>'));
    if(result.staff){
      html+='<h3>当前需核对事项</h3>'+table(['事项','当前结果','下一步'],result.checks.map(x=>'<tr>'+td({materials:'员工材料',labor:'劳动合同',assets:'物品归还',accounts:'办公账号','workbench-account':'工作台账号关联',expenses:'员工报销',settlement:'员工结算'}[x.key])+td(x.ready?(x.exception?'保留缺件说明':'已核对'):'待处理')+td(x.message)+'</tr>'));
      html+='<h3>材料清单与目标岗位</h3><div class="actions">'+(can('catalog')?btn('action',actions.catalog,'data-action="catalog"'):'')+(can('prepare-context')?btn('action',actions['prepare-context'],'data-action="prepare-context"'):'')+'</div>'+
        '<form id="office-employee-stage">'+select('查看阶段','stage',Object.entries(phases).map(([id,label])=>({id,label})),result.stage)+select('目标岗位核对','context_id',Object.values(d.assignment_material_contexts||{}).filter(x=>x.status!=='cancelled').map(x=>({id:x.id,label:x.after.role+' · '+x.effective_on+' · '+(states[x.status]||'待核对')})),result.context_id||'',false)+'<button type="submit">查看材料</button></form><p>'+esc(result.assessment.message)+'</p>'+
        table(['材料','要求','当前结果','办理'],result.assessment.items.map(x=>'<tr>'+td(x.label)+td(x.required?'必需':'可选')+td(materialStates[x.status]||'待核对')+'<td>'+(can('material')?[['accept','核对已补材料'],['followup','安排补收'],['reopen','重新核对']].map(([a,n])=>btn('material',n,'data-key="'+esc(x.key)+'" data-material-action="'+a+'"')).join(' '):'')+(result.can_waive?btn('material','批准不需补收','data-key="'+esc(x.key)+'" data-material-action="waive"'):'')+'</td></tr>'));
      html+=table(['目标岗位','生效日期','状态','办理'],Object.values(d.assignment_material_contexts||{}).map(x=>'<tr>'+td([x.after.role,x.after.department,x.after.location].filter(Boolean).join(' · '))+td(x.effective_on)+td(states[x.status]||'待核对')+'<td>'+(x.status==='prepared'&&can('cancel-context')?btn('cancel-context','取消本次准备','data-id="'+esc(x.id)+'"'):'')+'</td></tr>'));
    }
    html+='<h3>任职决定及历次更正</h3>'+table(['事项','生效日期','岗位或结果','状态','办理'],(d.employment_history||[]).map(x=>{const correction=(result.corrections||[]).find(c=>c.id===x.id);return '<tr>'+td(kinds[x.kind]||'任职办理')+td(x.effective_on)+td(x.kind.startsWith('probation.')?labelValue(x.after?.probation_status,'probation_status'):[x.after?.role,x.after?.department,x.after?.location].filter(Boolean).join(' · '))+td(states[x.status]||'待核对')+'<td>'+(can('assignment-correction')&&correction?btn('correct','核对并更正','data-id="'+esc(x.id)+'"'):'')+(can('assignment-cancel')&&['scheduled','blocked'].includes(x.status)?btn('cancel-assignment','撤销此计划','data-id="'+esc(x.id)+'"'):'')+'</td></tr>'; }));
    html+='<h3>员工原件</h3><ul>'+result.originals.map(x=>x.error?'<li>'+esc(x.error)+'</li>':'<li><a href="'+base+'/'+encodeURIComponent(r.id)+'/originals/'+encodeURIComponent(x.id)+'">'+esc(x.filename)+'</a> · '+esc(x.reason)+(result.staff?' · '+(x.office_employee_visible?'本人可见':'仅人事办理可见'):'')+'</li>').join('')+'</ul><h3>修改与办理轨迹</h3>'+table(['日期','事项','办理人','修改前后'],(d.office_employment_history||[]).map(x=>'<tr>'+td(x.at)+td(actions[x.action]||'员工办理')+td(x.actor.display_name)+td(Object.entries(x.changes||{}).map(([k,v])=>(factNames[k]||'员工资料')+'：'+labelValue(v.before,k)+' → '+labelValue(v.after,k)).join('；')||'已保留本次办理记录')+'</tr>'))+'<section id="office-employee-reports"><p>正在读取历史报告…</p></section>';
    html+='<p><button type="button" data-office-private-open data-domain="employee" data-id="'+esc(r.id)+ '">核对私密资料</button></p>';
    openDialog('员工办理 · '+d.name,html,'office-people');const pin=scope(true);
    const reports=await api(base+'/'+encodeURIComponent(r.id)+'/reports',undefined,{},pin);if(pin()&&reports)$('#office-employee-reports').innerHTML='<h3>历史报告</h3>'+table(['保存日期','查看范围','下载'],reports.items.map(x=>'<tr>'+td(x.at)+td(x.audience==='self'?'本人进度':'人事办理')+'<td>'+['xlsx','html'].map(f=>'<a href="'+base+'/'+encodeURIComponent(r.id)+'/reports/'+encodeURIComponent(x.id)+'/'+f+'">'+(f==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>'));
  }
  function evidence(selected=[]){return '<fieldset><legend>本员工的批准依据原件</legend>'+originals().map(x=>'<label><input type="checkbox" name="evidence_ids" value="'+esc(x.id)+'" '+(selected.includes(x.id)?'checked':'')+'>'+esc(x.label)+'</label>').join('')+'</fieldset>';}
  function targetFields(d={}){return input('目标岗位','role',d.role||'','text','maxlength="60"')+input('目标部门','department',d.department||'','text','maxlength="60"',false)+input('目标地点','location',d.location||'','text','maxlength="120"',false);}
  function catalogRow(x={}){
    const id=x.key||'m_'+key().replaceAll('-','').slice(0,16),stages=x.stages||['onboarding'];
    return '<tr data-requirement-key="'+esc(id)+'"><td>'+input('材料名称','label',x.label||'','text','maxlength="80"')+'</td><td><label><input type="checkbox" name="required" '+(x.required!==false?'checked':'')+'>必需</label></td><td>'+Object.entries(phases).map(([p,label])=>'<label><input type="checkbox" name="stage" value="'+p+'" '+(stages.includes(p)?'checked':'')+'>'+esc(label)+'</label>').join('')+'</td><td>'+input('适用岗位','when_role',x.when?.role||'','text','maxlength="120"',false)+input('适用部门','when_department',x.when?.department||'','text','maxlength="120"',false)+input('适用地点','when_location',x.when?.location||'','text','maxlength="120"',false)+'</td><td>'+btn('remove-requirement','移除此项')+'</td></tr>';
  }
  function assignmentForm(action,correction=null){
    const d=current.employee.data,contexts=Object.values(d.assignment_material_contexts||{}).filter(x=>x.status==='prepared'&&(correction?x.correction_event_id===correction.id&&x.expected_event_id===correction.expected_event_id:!x.correction_event_id));
    const after=correction?.after||d;
    form(action,(correction?'<p>更正'+(correction.scope==='current'?'当前任职':'历史任职')+'，保留原决定和历次更正。</p>':'')+select('已准备的目标材料','material_context_id',contexts.map(x=>({id:x.id,label:x.after.role+' · '+x.effective_on})),'',false)+targetFields(after)+
      input('生效日期','effective_on',correction?.effective_on||today(),'date')+input('已核准的决定或批准依据编号','approval_reference','','text','maxlength="300"')+evidence(),{correction,contexts});
  }
  function actionForm(action){
    const d=current.employee.data;
    if(action==='report')return form('report','<p>按当前可查看的员工进度与资料保存新报告，旧报告继续保留。</p>');
    if(action==='upload')return form('upload',input('员工原件','file','','file','accept=".pdf,.png,.jpg,.jpeg,.docx,.txt"')+(current.staff?'<label><input type="checkbox" name="employee_visible">向员工本人提供此原件</label>':'<p>本人上传的原件供本人及人事经办核对。</p>'));
    if(action==='activate')return form(action,'<p>请核对实际入职日期、材料、合同情况和已完成清单。由其他审批人确认入职结果。</p>');
    if(action==='finish')return form(action,'<p>请核对实际离职日期、工作交接、物品归还、账号关闭、报销及员工结算，再确认完成。</p>');
    if(action==='depart')return form(action,input('预计或实际离职日期','end',today(),'date')+'<p>开始离职交接后，仍需核对合同、工作交接、物品、账号及财务事项。</p>');
    if(action==='assignment')return assignmentForm(action);
    if(action==='probation'){
      form(action,select('已核准的试用期决定','decision',[{id:'confirm',label:'确认转正'},{id:'extend',label:'延长试用期'}],'confirm')+input('决定生效日期','effective_on',today(),'date')+
        '<label>试用期评价（仅人事办理可见）<textarea name="evaluation" minlength="2" maxlength="2000" required></textarea></label><div id="office-probation-extension" hidden>'+input('新试用期结束日期','new_end',d.probation_end,'date')+input('专业复核依据','compliance_reference','','text','maxlength="300"')+'</div>'+input('已核准决定编号','approval_reference','','text','maxlength="300"')+evidence());
      $('#office-probation-extension').querySelectorAll('input').forEach(x=>x.disabled=true);return;
    }
    if(action==='catalog')return form(action,input('材料清单批准依据','approval_reference',d.material_catalog?.approval_reference||'','text','maxlength="300"')+'<p>按实际制度维护材料及阶段；适用条件留空时适用于所有岗位，填写多个条件时须同时满足。</p><div class="business-table-wrap"><table><thead><tr><th>材料</th><th>要求</th><th>适用阶段</th><th>适用条件</th><th>办理</th></tr></thead><tbody id="office-employee-requirements">'+(d.material_catalog?.requirements||[]).map(catalogRow).join('')+'</tbody></table></div>'+btn('add-requirement','添加材料')+'<label><input name="allow_empty" type="checkbox">已核准各阶段均不另行补收材料</label><label>不另补收材料的批准说明<textarea name="empty_reason" maxlength="1000"></textarea></label>');
    if(action==='prepare-context')return form(action,select('需要更正的原任职决定','correction_event_id',(current.corrections||[]).map(x=>({id:x.id,label:x.effective_on+' · '+x.after.role+' · '+(x.scope==='current'?'当前任职':'历史任职')})),'',false)+targetFields()+input('计划或更正生效日期','effective_on',today(),'date')+input('已核准决定编号','approval_reference','','text','maxlength="300"')+evidence(),{corrections:current.corrections||[]});
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-office-employee]');if(!b||b.disabled||state.page!=='office-people')return;event.preventDefault();
    (async()=>{
      const action=b.dataset.officeEmployee;
      if(action==='action')actionForm(b.dataset.action);
      else if(action==='recruitment-source')await OfficeRecruitmentUI.open(b.dataset.id);
      else if(action==='task')form('task','<p>'+esc(b.dataset.task)+'：'+(b.dataset.done==='true'?'确认已核对':'恢复为待核对')+'。</p>',{task:b.dataset.task,done:b.dataset.done==='true'});
      else if(action==='correct'){const c=current.corrections.find(x=>x.id===b.dataset.id);if(c)assignmentForm('assignment-correction',c);}
      else if(action==='cancel-assignment')form('assignment-cancel','<p>仅撤销未生效计划，原决定、材料和处理记录继续保留。</p>',{event_id:b.dataset.id});
      else if(action==='cancel-context')form('cancel-context','<p>取消未使用的目标材料准备，原准备、原件及材料核对记录继续保留。</p>',{context_id:b.dataset.id});
      else if(action==='material'){
        const item=current.assessment.items.find(x=>x.key===b.dataset.key);if(!item)return;
        const a=b.dataset.materialAction,html=a==='accept'?select('已补交的本员工原件','original_id',originals()):a==='waive'?input('批准不需补收的依据','approval_reference','','text','maxlength="300"'):a==='followup'?input('补收负责人','responsible','','text','maxlength="80"')+input('约定补收日期','due',today(),'date'):'<p>保留原核对结果和历史，重新检查本项材料。</p>';
        form('material','<p>'+esc(item.label)+' · '+esc({accept:'核对已补材料',waive:'批准不需补收',followup:'安排补收',reopen:'重新核对'}[a])+'</p>'+html,{material_key:item.key,material_action:a});
      }else if(action==='add-requirement'&&live(context)&&!context.form._saving){$('#office-employee-requirements').insertAdjacentHTML('beforeend',catalogRow());context.form.dataset.key=key();}
      else if(action==='remove-requirement'&&live(context)&&!context.form._saving){b.closest('tr[data-requirement-key]').remove();context.form.dataset.key=key();}
    })().catch(error=>notice(error.message,true));
  });
  document.addEventListener('input',event=>{const c=context;if(event.target.closest('#office-employment-form')&&live(c)&&!c.form._saving)c.form.dataset.key=key();});
  document.addEventListener('change',event=>{
    const view=event.target.closest('#office-employee-stage');
    if(view){
      if(event.target.name==='context_id'&&val(view,'context_id'))view.elements.stage.value='assignment';
      if(event.target.name==='stage'&&val(view,'stage')!=='assignment')view.elements.context_id.value='';
      return;
    }
    const c=context;if(!event.target.closest('#office-employment-form')||!live(c)||c.form._saving)return;c.form.dataset.key=key();const f=c.form;
    if(event.target.name==='decision'&&c.action==='probation'){
      const extend=val(f,'decision')==='extend';$('#office-probation-extension').hidden=!extend;$('#office-probation-extension').querySelectorAll('input').forEach(x=>x.disabled=!extend);
    }
    if(event.target.name==='material_context_id'){
      const chosen=c.contexts?.find(x=>x.id===val(f,'material_context_id'));if(!chosen)return;
      for(const n of ['role','department','location'])f.elements[n].value=chosen.after[n];f.elements.effective_on.value=chosen.effective_on;f.elements.approval_reference.value=chosen.approval_reference;
      f.querySelectorAll('[name="evidence_ids"]').forEach(x=>x.checked=chosen.evidence_ids.includes(x.value));
    }
    if(event.target.name==='correction_event_id'){
      const chosen=c.corrections?.find(x=>x.id===val(f,'correction_event_id'));if(!chosen)return;
      for(const n of ['role','department','location'])f.elements[n].value=chosen.after[n];f.elements.effective_on.value=chosen.effective_on;
    }
  });
  document.addEventListener('submit',event=>{
    const f=event.target;if(state.page!=='office-people'||!['office-employment-form','office-employee-stage'].includes(f.id))return;event.preventDefault();
    if(f.id==='office-employee-stage'){open(current.employee.id,val(f,'stage'),val(f,'context_id')).catch(error=>notice(error.message,true));return;}
    const c=context;if(!live(c)||f._saving)return;
    (async()=>{
      let fields={},path='/actions/'+c.action;
      if(c.action==='task')fields={task:c.task,done:c.done};
      if(c.action==='depart')fields={end:val(f,'end')};
      if(c.action==='material'){
        fields={material_key:c.material_key,action:c.material_action,context_id:c.result.context_id||null,original_id:c.material_action==='accept'?val(f,'original_id'):null};
        if(c.material_action==='waive')fields.approval_reference=val(f,'approval_reference');
        if(c.material_action==='followup')Object.assign(fields,{responsible:val(f,'responsible'),due:val(f,'due')});
      }
      if(c.action==='catalog'){
        const requirements=[...f.querySelectorAll('[data-requirement-key]')].map(tr=>({key:tr.dataset.requirementKey,label:val(tr,'label'),required:tr.querySelector('[name="required"]').checked,
          stages:[...tr.querySelectorAll('[name="stage"]:checked')].map(x=>x.value),when:Object.fromEntries(['role','department','location'].filter(n=>val(tr,'when_'+n).trim()).map(n=>[n,val(tr,'when_'+n).trim()]))}));
        if(requirements.length>40)throw Error('材料较多，请按实际阶段核对并控制在四十项以内。');
        if(!requirements.length&&(!f.elements.allow_empty.checked||val(f,'empty_reason').trim().length<10))throw Error('请添加实际需要的材料；已核准无需另收时，请勾选并填写完整批准说明。');
        fields={requirements,approval_reference:val(f,'approval_reference'),empty_reason:requirements.length?'':val(f,'empty_reason')};
      }
      if(['probation','assignment','assignment-correction','prepare-context'].includes(c.action)){
        fields={effective_on:val(f,'effective_on'),approval_reference:val(f,'approval_reference'),evidence_ids:[...f.querySelectorAll('[name="evidence_ids"]:checked')].map(x=>x.value)};
        if(!fields.evidence_ids.length)throw Error('请先上传并选择本员工的实际批准依据原件。');
        if(c.action==='probation')Object.assign(fields,{decision:val(f,'decision'),evaluation:val(f,'evaluation'),new_end:val(f,'decision')==='extend'?val(f,'new_end'):null,compliance_reference:val(f,'decision')==='extend'?val(f,'compliance_reference'):''});
        else{
          for(const n of ['role','department','location'])fields[n]=val(f,n);
          if(c.action==='prepare-context'){
            const original=c.corrections.find(x=>x.id===val(f,'correction_event_id'));if(original)Object.assign(fields,{correction_event_id:original.id,expected_event_id:original.expected_event_id,scope:original.scope});
          }else{
            fields.material_context_id=val(f,'material_context_id')||null;
            if(c.action==='assignment-correction')Object.assign(fields,{event_id:c.correction.id,expected_event_id:c.correction.expected_event_id,scope:c.correction.scope});
          }
        }
      }
      if(c.action==='assignment-cancel')fields={event_id:c.event_id};if(c.action==='cancel-context')fields={context_id:c.context_id};if(c.action==='report')path='/reports';
      const body={key:f.dataset.key,version:c.row.version,reason:val(f,'reason'),fields};
      const frozen=[...f.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);f._saving=true;frozen.forEach(([x])=>x.disabled=true);
      try{
        let result;
        if(c.action==='upload'){
          const file=f.elements.file.files[0];if(!file)throw Error('请选择员工原件。');
          const response=await fetch(base+'/'+c.row.id+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':c.csrf,'X-Command-Key':f.dataset.key,'X-Record-Version':String(c.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(body.reason),'X-Employee-Visible':String(Boolean(f.elements.employee_visible?.checked))},body:file});
          if(!live(c))return;result=await response.json();if(!response.ok){if(response.status===401)showLogin();throw Error(typeof result.detail==='string'?result.detail:'员工原件未保存，请刷新后核对。');}
        }else result=await api(base+'/'+c.row.id+path,body,{},c.valid);
        if(!live(c)||!result)return;notice('员工办理已保存，原档案、修改和处理记录继续保留。');$('#detail').close();
        await OfficePeopleUI.render();await open(c.row.id,['prepare-context','assignment','assignment-correction'].includes(c.action)?'assignment':'');
      }finally{f._saving=false;frozen.forEach(([x,disabled])=>x.disabled=disabled);}
    })().catch(error=>notice(error.message,true));
  });
  return {open,leave(){epoch++;current=null;context=null;}};
})();
