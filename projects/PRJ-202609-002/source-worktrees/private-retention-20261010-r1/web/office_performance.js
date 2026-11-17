'use strict';
window.OfficePerformanceUI=(()=>{
  const base='/api/erp/office/people/performance',ui=()=>OfficeBusinessUI,key=()=>crypto.randomUUID();
  let epoch=0,profile=null,current=null,context=null,view='cases',q='',cycle=null,reportCursor='',checkinCursor='',dialogMark=null;
  const states={draft:'目标待完善',plan_pending:'目标待核准',tracking:'目标跟踪中',self_submitted:'已提交自评',manager_draft:'主管评价待完善',assessment_pending:'结果待独立核准',published:'结果已发布',acknowledged:'本人已知悉',disputed:'本人提出异议',closed:'本轮已结束',revision_pending:'更正待核准',cancel_pending:'取消待核准',cancelled:'已取消',active:'周期进行中',pending:'周期待核准',returned:'周期已退回',reopen_pending:'重开待核准'};
  const names={edit:'修改周期',submit:'提交周期核准',approve:'核准周期',return:'退回周期',withdraw:'撤回周期',close:'结束本轮',request_reopen:'申请重开周期',approve_reopen:'核准重开',reject_reopen:'保留关闭',cancel:'取消草稿',plan_edit:'填写目标方案',plan_submit:'提交目标核准',plan_approve:'核准目标',plan_return:'退回目标',plan_withdraw:'撤回目标',checkin:'登记实际进度',select_progress:'采用历史进度',self_review:'本人提交自评',record_self:'凭签署依据代录自评',manager_edit:'填写主管评价',manager_submit:'提交结果核准',manager_return:'退回主管核对',manager_withdraw:'撤回主管评价',calibrate:'提出等级校准',clear_calibration:'取消本次校准',publish:'核准并发布结果',acknowledge:'本人确认知悉',record_ack:'凭签署依据登记知悉',dispute:'提出异议',request_revision:'申请更正',approve_revision:'核准更正',reject_revision:'保留原结果',request_cancel:'申请取消',approve_cancel:'核准取消',reject_cancel:'保留原事项',reassign:'调整评价责任人',upload:'补充本事项依据'};
  const val=(f,n)=>f.querySelector('[name="'+n+'"]')?.value||'',td=(x,n=false)=>ui().td(x??'—',n),table=(h,r)=>ui().table(h,r);
  const btn=(a,t,extra='')=>'<button type="button" data-performance="'+a+'" '+extra+'>'+esc(t)+'</button>';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" value="'+esc(value)+'" type="'+type+'" '+extra+' '+(required?'required':'')+'></label>';
  const text=(label,name,value='',max=2000)=>'<label>'+esc(label)+'<textarea name="'+name+'" minlength="2" maxlength="'+max+'" required>'+esc(value)+'</textarea></label>';
  const select=(label,name,rows,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(String(x.id)===String(value)?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const today=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date());
  function scope(dialog=false){const n=epoch,parent=OfficePeopleUI.scope(dialog);return ()=>n===epoch&&parent();}
  const live=c=>c&&c===context&&c.valid()&&c.form?.isConnected;
  function dialog(title,html){openDialog(title,html,'office-people');dialogMark=state.dialogGeneration;}
  function form(type,title,html,data={}){
    epoch++;context=null;dialog(title,'<form id="office-performance-form" data-key="'+key()+'"><div class="business-form-grid">'+html+text('办理说明','reason','',500)+'<label class="check-row"><input type="checkbox" required>已对照原目标和依据核对，保留原结果及历史</label><button type="submit">保存本次办理</button></div></form>');
    context={type,...data,form:$('#office-performance-form'),valid:scope(true),csrf:state.csrf};
  }
  async function render(value,parent){
    epoch++;current=null;context=null;if(parent&&!parent())return;const valid=scope();profile=await api(base+'/profile',undefined,{},valid);if(!valid()||!profile)return;
    $('#office-people-body').innerHTML='<nav class="business-tabs" aria-label="绩效评价">'+btn('cases','本人及负责的事项')+btn('cycles','评价周期')+'</nav><div id="office-performance-body"></div>';
    $('#page-actions').innerHTML=profile.operator?(view==='cycles'?btn('new-cycle','新建评价周期'):cycle?.data.status==='active'?btn('new-case','分配本周期受评事项'):''):'';
    $('#office-performance-body').innerHTML='<form id="office-performance-search">'+input(view==='cycles'?'周期编号或名称':'员工工号或姓名','q',q,'search','maxlength="160"',false)+'<button type="submit">查询</button></form>'+(cycle&&view==='cases'?'<p>当前周期：'+esc(cycle.data.fields.name)+' '+btn('all-cases','查看全部可见周期')+'</p>':'')+'<div id="office-performance-list"></div>';
    const data=await api(base+(view==='cycles'?'/cycles':'/cases')+'?'+new URLSearchParams({q,...(view==='cases'&&cycle?{cycle_id:cycle.id}:{})}),undefined,{},valid);if(!valid()||!data)return;
    $('#office-performance-list').innerHTML=view==='cycles'?table(['编号与周期','评价期间','组成','状态','办理'],data.items.map(r=>'<tr>'+td(r.data.fields.code+' · '+r.data.fields.name)+td(r.data.fields.starts_on+' 至 '+r.data.fields.ends_on)+td('目标 '+r.data.fields.kpi_weight+'% · 能力 '+r.data.fields.competency_weight+'%')+td(r.data.status==='draft'?'周期待完善':states[r.data.status])+'<td>'+btn('cycle-open','查看周期','data-id="'+r.id+'"')+'</td></tr>')):
      table(['员工','周期','当前阶段','更正轮次','保留的发布等级','办理'],data.items.map(r=>'<tr>'+td(r.employee.data.code+' · '+r.employee.data.name)+td(r.cycle_name)+td(states[r.data.status])+td(r.data.round,true)+td(r.published_grade||'尚未发布')+'<td>'+btn('open','查看与办理','data-id="'+r.id+'"')+'</td></tr>'));
  }
  async function cycleOpen(id){
    epoch++;context=null;const valid=scope(),data=await api(base+'/cycles/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!data)return;cycle=data.record;current={kind:'cycle',...data};const d=cycle.data,f=d.fields;
    dialog('评价周期 · '+f.name,'<p>'+esc(f.code+' · '+f.starts_on+' 至 '+f.ends_on)+' · '+esc(d.status==='draft'?'周期待完善':states[d.status])+'</p><p>'+esc('目标确认 '+f.goal_due+' · 自评 '+f.self_due+' · 主管评价 '+f.manager_due)+'</p><p>'+esc('目标 '+f.kpi_weight+'%，能力 '+f.competency_weight+'%，达成率上限 '+f.achievement_cap+'%，能力满分 '+f.max_scale)+'</p><div class="actions">'+data.actions.map(a=>btn('cycle-action',names[a],'data-action="'+a+'"')).join(' ')+btn('cycle-cases','查看本周期受评事项')+'</div>'+table(['能力项','权重'],f.competencies.map(x=>'<tr>'+td(x.name)+td(x.weight+'%')+'</tr>'))+table(['等级','名称','最低分'],f.bands.map(x=>'<tr>'+td(x.grade)+td(x.name)+td(x.minimum,true)+'</tr>'))+'<h3>周期处理历史</h3>'+table(['日期','办理','说明'],(d.history||[]).map(x=>'<tr>'+td(x.at)+td(names[x.action]||'周期办理')+td(x.reason)+'</tr>')));
  }
  const publicFiles=(all=false)=>(current?.originals||[]).filter(x=>!x.error&&(all||x.employee_visible)).map(x=>({id:x.id,label:x.filename+(x.employee_visible?' · 本人可见':' · 管理依据')}));
  function targetRows(check){return table(['目标','权重','目标值与单位','已采用实际值','达成率','依据'],(check.basis?.goals||[]).map(x=>'<tr>'+td(x.goal.title)+td(x.goal.weight+'%')+td(x.goal.target+' '+x.goal.unit)+td(x.observation?.value??'尚未核对',true)+td(x.achievement===null?'尚未评分':x.achievement+'%')+'<td>'+(x.observation?'<a href="'+base+'/cases/'+current.record.id+'/originals/'+x.observation.original_id+'">实际依据</a>':'')+'</td></tr>'));}
  async function open(id){
    epoch++;context=null;reportCursor='';checkinCursor='';const valid=scope(),data=await api(base+'/cases/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!data)return;current=data;const r=data.record,d=r.data,c=data.check,p=d.published;
    dialog('绩效评价 · '+data.employee.data.name,'<p>'+esc(data.cycle.fields.name)+' · '+esc(states[d.status])+' · 第 '+esc(d.round)+' 轮</p><div class="actions">'+data.actions.filter(a=>a!=='select_progress').map(a=>btn('case-action',names[a],'data-action="'+a+'"')).join(' ')+btn('report','保存Excel与中文报告')+'</div>'+
      '<h3>目标与实际进度</h3>'+targetRows(c)+'<p>'+esc(c.kpi?'当前已评 '+c.kpi.scored_goals+' 项，未评 '+c.kpi.unscored_goals+' 项；未填写不当作零分。':'目标或实际依据待核对。')+'</p><ul>'+(c.problems||[]).map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul>'+
      (p?'<h3>保留的发布结果</h3><p>'+esc('原核准版本 '+p.version+' · 总分 '+p.score.overall+' · 计算等级 '+p.score.raw_grade+' · 发布等级 '+p.final_grade)+'</p><p>'+esc(c.published_ready?'当前发布依据一致。':'当前处于更正、异议或待重核阶段，原发布结果继续保留。')+'</p>':'<p>本轮尚未发布最终结果。</p>')+assessmentView(c.self_review_current?'本人自评（对应当前目标与进度）':'保留的原自评（当前依据需另核）',d.self_review?.input)+assessmentView(data.mode==='management'?'当前主管评价':'已发布主管评价',data.mode==='management'?d.manager_review?.input:p?.manager_input)+
      '<h3>本事项依据</h3><ul>'+data.originals.map(x=>'<li>'+(x.error?esc(x.error):'<a href="'+base+'/cases/'+r.id+'/originals/'+x.id+'">'+esc(x.filename)+'</a> · '+(x.employee_visible?'本人可见':'管理依据'))+'</li>').join('')+'</ul><section id="performance-checkins"></section><h3>修改、发布与更正历史</h3>'+table(['日期','办理','办理人','说明','修改前'],d.history.map(x=>'<tr>'+td(x.at)+td(names[x.action]||'补充本事项依据')+td(x.actor?.display_name||'绩效办理')+td(x.reason||'')+'<td><details><summary>查看原记录</summary><p>'+esc('原版本 '+x.previous_version+' · '+(states[x.previous.status]||x.previous.status)+' · 第 '+x.previous.round+' 轮；目标 '+x.previous.goals.length+' 项；原发布等级 '+(x.previous.published?.final_grade||'尚未发布'))+'</p></details></td></tr>'))+'<section id="performance-reports"></section>');
    await Promise.all([loadCheckins(),loadReports()]);
  }
  function assessmentView(title,value){
    if(!value)return '';const namesByCode=Object.fromEntries(current.cycle.fields.competencies.map(x=>[x.code,x.name]));
    return '<h3>'+esc(title)+'</h3>'+table(['能力项','分数','评价依据'],value.ratings.map(x=>'<tr>'+td(namesByCode[x.code]||x.code)+td(x.score,true)+td(x.comment)+'</tr>'))+table(['事项','内容'],[['优势',value.strengths],['改进事项',value.improvements],['发展计划',value.development_plan],['评价说明',value.comment]].map(([k,v])=>'<tr>'+td(k)+td(v)+'</tr>'));
  }
  async function loadCheckins(){
    const valid=scope(true),record=current.record,data=await api(base+'/cases/'+record.id+'/checkins'+(checkinCursor?'?'+new URLSearchParams({before:checkinCursor}):''),undefined,{},valid);if(!valid()||!data)return;
    $('#performance-checkins').innerHTML='<h3>原始进度与采用记录</h3>'+table(['登记日期','原目标与单位','实际值','原件定位','处理'],data.items.map(x=>'<tr>'+td(x.occurred_on)+td(x.goal.title+' · '+x.goal.unit)+td(x.value,true)+td(x.reference)+'<td><a href="'+base+'/cases/'+record.id+'/originals/'+x.original_id+'">原件</a>'+(current.actions.includes('select_progress')?btn('adopt-progress','采用这条事实','data-id="'+x.id+'" data-goal="'+x.goal_id+'"'):'')+'</td></tr>'))+(data.next?btn('checkins-next','更早的原始进度','data-id="'+data.next+'"'):'')+(checkinCursor?btn('checkins-first','返回最新进度'):'');
  }
  async function loadReports(){
    const valid=scope(true),record=current.record,data=await api(base+'/cases/'+record.id+'/reports'+(reportCursor?'?'+new URLSearchParams({before:reportCursor}):''),undefined,{},valid);if(!valid()||!data)return;
    $('#performance-reports').innerHTML='<h3>保留的历史报告</h3>'+table(['保存时间','原事项版本','查看范围','下载'],data.items.map(x=>'<tr>'+td(x.at)+td(x.source_version,true)+td(x.audience==='self'?'本人资料':'负责的绩效资料')+'<td>'+['xlsx','html'].map(f=>'<a href="'+base+'/cases/'+record.id+'/reports/'+x.id+'/'+f+'">'+(f==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>'))+(data.next?btn('reports-next','更早的报告','data-id="'+data.next+'"'):'')+(reportCursor?btn('reports-first','返回最新报告'):'');
  }
  function competencyRow(x={}){return '<fieldset data-competency>'+input('能力项代码','code',x.code||'','text','maxlength="40"')+input('能力项名称','name',x.name||'','text','maxlength="100"')+input('能力项权重（%）','weight',x.weight||'','number','min="0.01" max="100" step="0.01"')+btn('remove-row','移除本项')+'</fieldset>';}
  function bandRow(x={}){return '<fieldset data-band>'+input('等级代码','grade',x.grade||'','text','maxlength="8"')+input('等级名称','name',x.name||'','text','maxlength="60"')+input('最低分','minimum',x.minimum??'','number','min="0" max="200" step="0.01"')+btn('remove-row','移除本项')+'</fieldset>';}
  function cycleForm(row=null){
    const f=row?.data.fields||{},month=today().slice(0,7),start=month+'-01',end=today();
    form('cycle','填写评价周期',input('周期编号','code',f.code||'TEST-PERF-'+today().replaceAll('-',''),'text','maxlength="40" '+(row?'readonly':''))+input('周期名称','name',f.name||'','text','maxlength="100"')+input('开始日期','starts_on',f.starts_on||start,'date')+input('结束日期','ends_on',f.ends_on||end,'date')+input('目标确认期限','goal_due',f.goal_due||start,'date')+input('自评期限','self_due',f.self_due||end,'date')+input('主管评价期限','manager_due',f.manager_due||end,'date')+input('目标组成权重（%）','kpi_weight',f.kpi_weight??70,'number','min="0" max="100" step="1"')+input('能力组成权重（%）','competency_weight',f.competency_weight??30,'number','min="0" max="100" step="1"')+input('目标达成率上限（%）','achievement_cap',f.achievement_cap??150,'number','min="100" max="200" step="1"')+input('能力评分满分','max_scale',f.max_scale??5,'number','min="1" max="10" step="1"')+'<label class="check-row"><input type="checkbox" name="include_self_review" '+(f.include_self_review!==false?'checked':'')+'>发布前需要本轮自评（可凭签署依据代录）</label><div id="performance-competencies">'+(f.competencies||[{code:'COLLAB',name:'协作与履职',weight:'100'}]).map(competencyRow).join('')+'</div>'+btn('add-competency','增加能力项')+'<div id="performance-bands">'+(f.bands||[{grade:'A',name:'优秀',minimum:'90'},{grade:'B',name:'良好',minimum:'75'},{grade:'C',name:'达到要求',minimum:'60'},{grade:'D',name:'待改进',minimum:'0'}]).map(bandRow).join('')+'</div>'+btn('add-band','增加等级')+'<p>请按本次实际采用的制度确认组成与等级；目标或能力组成权重为零时，移除相应项目。</p>',{row});
  }
  function assignmentForm(reassign=false){
    const row=reassign?current.record:null;form(reassign?'reassign':'case','分配受评事项',input('员工工号或姓名','employee_search','','search','maxlength="160"',false)+btn('query-employees','查询员工')+select('员工','employee_id',row?[{id:row.data.employee_id,label:current.employee.data.code+' · '+current.employee.data.name}]:[],row?.data.employee_id||'')+input('评价账号或姓名','assessor_search','','search','maxlength="160"',false)+btn('query-assessors','查询绩效评价账号')+select('主管评价人','manager_actor',row?[{id:row.data.manager_actor,label:row.data.assignment.manager.display_name}]:[],row?.data.manager_actor||'')+select('最终核准人','final_actor',row?[{id:row.data.final_actor,label:row.data.assignment.final.display_name}]:[],row?.data.final_actor||'')+'<p>主管与最终核准人分别办理；受评人及事实准备人不能最终核准。账号权限在实际办理时重新核对。</p>',{row,cycle_id:row?.data.cycle_id||cycle.id});
    if(reassign)context.form.elements.employee_id.disabled=true;
  }
  function goalRow(g={}){const c=current.cycle.fields;return '<fieldset data-goal="'+(g.id||key())+'"><legend>目标及计量依据</legend>'+input('目标名称','title',g.title||'','text','maxlength="200"')+input('目标说明','description',g.description||'','text','maxlength="2000"',false)+input('计量单位','unit',g.unit||'','text','maxlength="32"')+select('达成方向','direction',[{id:'higher',label:'越高越好'},{id:'lower',label:'越低越好'},{id:'exact',label:'符合目标值'}],g.direction||'higher')+input('目标值','target',g.target??'','number','min="0" max="999999999999.9999" step="0.0001"')+input('基线（递增目标选填）','baseline',g.baseline??'','number','min="0" max="999999999999.9999" step="0.0001"',false)+input('本目标权重（%）','weight',g.weight||'','number','min="0.01" max="100" step="0.01"')+input('目标期限','due_on',g.due_on||c.ends_on,'date')+btn('remove-goal','移出本轮目标')+'</fieldset>';}
  function originalGoalName(id){const d=current.record.data;return d.goals.find(x=>x.id===id)?.title||[...d.history].reverse().flatMap(x=>x.previous.goals).find(x=>x.id===id)?.title||'原方案中的目标';}
  const excludedRow=(id,reason='')=>'<fieldset data-excluded-goal="'+esc(id)+'"><p>原目标“'+esc(originalGoalName(id))+'”保留，当前不计入。</p>'+input('排除原因','exclusion_reason',reason,'text','maxlength="500"')+btn('restore-goal','恢复原目标')+'</fieldset>';
  function planForm(){
    const d=current.record.data,archive={};for(const h of d.history)for(const g of h.previous.goals)archive[g.id]=g;for(const g of d.goals)archive[g.id]=g;
    form('plan_edit',names.plan_edit,'<div id="performance-goals">'+d.goals.map(goalRow).join('')+d.goal_exclusions.map(x=>excludedRow(x.goal_id,x.reason)).join('')+'</div>'+btn('add-goal','增加目标')+'<p>目标组成启用时，目标权重合计必须为百分之百；原目标移出须说明原因。</p>',{row:current.record,archive,original_ids:new Set(Object.keys(archive))});
  }
  function ratingForm(action){
    const old=action==='manager_edit'?current.record.data.manager_review?.input:current.record.data.self_review?.input,c=current.cycle.fields;
    const ratings=c.competencies.map(x=>{const r=old?.ratings.find(y=>y.code===x.code);return '<fieldset data-rating="'+esc(x.code)+'"><legend>'+esc(x.name+' · 权重 '+x.weight+'%')+'</legend>'+input('分数','score',r?.score??'','number','min="0" max="'+c.max_scale+'" step="0.01"')+text('该项评价依据','comment',r?.comment||'',1000)+'</fieldset>';}).join('');
    form(action,names[action],ratings+text('优势','strengths',old?.strengths||'')+text('改进事项','improvements',old?.improvements||'')+text('发展计划','development_plan',old?.development_plan||'')+text('评价说明','comment',old?.comment||'')+'<fieldset><legend>评价依据原件（按需选择）</legend>'+publicFiles(action==='manager_edit').map(x=>'<label class="check-row"><input type="checkbox" name="original" value="'+x.id+'" '+(old?.original_ids.includes(x.id)?'checked':'')+'>'+esc(x.label)+'</label>').join('')+'</fieldset>'+(action==='record_self'?select('员工签署的自评依据','signed_original_id',publicFiles()):''),{row:current.record});
  }
  function caseAction(action){
    if(action==='plan_edit'){planForm();return;}if(action==='reassign'){assignmentForm(true);return;}
    if(['self_review','record_self','manager_edit'].includes(action)){ratingForm(action);return;}
    let html='';const r=current.record;
    if(action==='checkin')html=select('当前目标','goal_id',r.data.goals.map(x=>({id:x.id,label:x.title+' · '+x.unit})))+input('实际值','value','','number','min="0" max="999999999999.9999" step="0.0001"')+input('实际发生日期','occurred_on',[today(),current.cycle.fields.ends_on].sort()[0],'date')+select('供本人核对的事实依据','original_id',publicFiles())+input('原件页码或事实定位','reference','','text','maxlength="200"');
    else if(action==='calibrate')html=select('拟校准等级','grade',current.cycle.fields.bands.map(x=>({id:x.grade,label:x.grade+' · '+x.name})))+select('校准依据原件','original_id',publicFiles(true))+text('可向本人说明的校准依据','explanation','',1000);
    else if(['acknowledge','dispute','record_ack'].includes(action))html=text('知悉意见或异议','comment','',1000)+(action==='record_ack'?select('员工签署的知悉依据','signed_original_id',publicFiles()):'');
    else if(action==='upload')html=input('本绩效事项依据','file','','file','accept=".pdf,.png,.jpg,.jpeg,.txt,.docx"')+(current.mode==='self'?'<p>本人上传的依据供本人及本事项负责人核对。</p>':'<label class="check-row"><input type="checkbox" name="employee_visible" checked>向受评本人提供本原件（实际进度和代录签署依据需要本人可见）</label>');
    else html='<p>'+esc(current.employee.data.name+' · '+names[action])+'。原事实、已发布结果和历史报告继续保留。</p>';
    form(action,names[action],html,{row:r});
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-performance]');if(!b||b.disabled||state.page!=='office-people')return;event.preventDefault();
    (async()=>{const a=b.dataset.performance;
      if(['cases','cycles','all-cases'].includes(a)){view=a==='cycles'?'cycles':'cases';if(a==='all-cases')cycle=null;q='';await render();}
      else if(a==='new-cycle')cycleForm();else if(a==='cycle-open')await cycleOpen(b.dataset.id);else if(a==='open')await open(b.dataset.id);
      else if(a==='cycle-cases'){view='cases';q='';dialogMark=null;$('#detail').close();await render();}
      else if(a==='new-case')assignmentForm();
      else if(a==='cycle-action'){if(b.dataset.action==='edit')cycleForm(cycle);else form('cycle-action',names[b.dataset.action],'<p>'+esc(cycle.data.fields.name)+' · '+esc(names[b.dataset.action])+'</p>',{row:cycle,action:b.dataset.action});}
      else if(a==='case-action')caseAction(b.dataset.action);
      else if(a==='report')form('report','保存绩效报告','<p>保存当前可见范围的独立报告，原报告继续保留。</p>',{row:current.record});
      else if(a==='adopt-progress')form('select_progress',names.select_progress,'<p>重新核对这条历史进度及当前目标单位；不改写原始记录。</p>',{row:current.record,selection:{goal_id:b.dataset.goal,checkin_id:b.dataset.id}});
      else if(['checkins-next','checkins-first'].includes(a)){checkinCursor=a==='checkins-next'?b.dataset.id:'';await loadCheckins();}
      else if(['reports-next','reports-first'].includes(a)){reportCursor=a==='reports-next'?b.dataset.id:'';await loadReports();}
      else if(live(context)&&!context.form._saving){const c=context;
        if(a==='add-competency')$('#performance-competencies').insertAdjacentHTML('beforeend',competencyRow());
        else if(a==='add-band')$('#performance-bands').insertAdjacentHTML('beforeend',bandRow());
        else if(a==='remove-row')b.closest('fieldset').remove();else if(a==='add-goal')$('#performance-goals').insertAdjacentHTML('beforeend',goalRow());
        else if(a==='remove-goal'){const row=b.closest('[data-goal]'),id=row.dataset.goal;if(c.original_ids.has(id))row.outerHTML=excludedRow(id);else row.remove();}
        else if(a==='restore-goal'){const row=b.closest('[data-excluded-goal]'),old=c.archive[row.dataset.excludedGoal];if(!old)throw Error('原目标资料待核对，请保留排除记录并联系经办人。');row.outerHTML=goalRow(old);}
        else if(a==='query-employees'||a==='query-assessors'){
          const isEmployee=a==='query-employees',name=isEmployee?'employee_search':'assessor_search',term=val(c.form,name);
          const data=await api(base+(isEmployee?'/employees':'/assessors')+'?'+new URLSearchParams({q:term}),undefined,{},c.valid);if(!live(c)||!data||val(c.form,name)!==term)return;
          const rows=data.items.map(x=>({id:isEmployee?x.id:x.actor,label:isEmployee?x.data.code+' · '+x.data.name:x.display_name+' · '+x.actor}));
          for(const field of isEmployee?['employee_id']:['manager_actor','final_actor']){if(c.form.elements[field].disabled)continue;const old=c.form.elements[field].value;c.form.elements[field].innerHTML='<option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===old?'selected':'')+'>'+esc(x.label)+'</option>').join('');}
        }
        c.form.dataset.key=key();
      }
    })().catch(e=>notice(e.message,true));
  });
  for(const name of ['input','change'])document.addEventListener(name,event=>{if(event.target.closest('#office-performance-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('submit',event=>{
    const f=event.target;if(state.page!=='office-people'||!['office-performance-form','office-performance-search'].includes(f.id))return;event.preventDefault();
    (async()=>{
      if(f.id==='office-performance-search'){q=val(f,'q');await render();return;}
      const c=context;if(!live(c)||f._saving)return;let fields={},path='',version=c.row?.version||0;
      if(c.type==='cycle'){
        fields={...Object.fromEntries(['code','name','starts_on','ends_on','goal_due','self_due','manager_due'].map(k=>[k,val(f,k)])),...Object.fromEntries(['kpi_weight','competency_weight','achievement_cap','max_scale'].map(k=>[k,Number(val(f,k))])),include_self_review:f.elements.include_self_review.checked,
          competencies:[...f.querySelectorAll('[data-competency]')].map(x=>Object.fromEntries(['code','name','weight'].map(k=>[k,val(x,k)]))),bands:[...f.querySelectorAll('[data-band]')].map(x=>Object.fromEntries(['grade','name','minimum'].map(k=>[k,val(x,k)])))};
        path='/cycles'+(c.row?'/'+c.row.id+'/actions/edit':'');
      }else if(c.type==='cycle-action')path='/cycles/'+c.row.id+'/actions/'+c.action;
      else if(['case','reassign'].includes(c.type)){fields={cycle_id:c.cycle_id,employee_id:val(f,'employee_id'),manager_actor:val(f,'manager_actor'),final_actor:val(f,'final_actor')};path='/cases'+(c.row?'/'+c.row.id+'/actions/reassign':'');}
      else{
        path='/cases/'+c.row.id+(c.type==='report'?'/reports':'/actions/'+c.type);
        if(c.type==='plan_edit')fields={goals:[...f.querySelectorAll('[data-goal]')].map(x=>({id:x.dataset.goal,...Object.fromEntries(['title','description','unit','direction','target','weight','due_on'].map(k=>[k,val(x,k)])),baseline:val(x,'baseline')||null})),exclusions:[...f.querySelectorAll('[data-excluded-goal]')].map(x=>({goal_id:x.dataset.excludedGoal,reason:val(x,'exclusion_reason')}))};
        else if(c.type==='checkin')fields=Object.fromEntries(['goal_id','value','occurred_on','original_id','reference'].map(k=>[k,val(f,k)]));
        else if(c.type==='select_progress')fields=c.selection;
        else if(['self_review','record_self','manager_edit'].includes(c.type))fields={ratings:[...f.querySelectorAll('[data-rating]')].map(x=>({code:x.dataset.rating,score:val(x,'score'),comment:val(x,'comment')})),...Object.fromEntries(['strengths','improvements','development_plan','comment'].map(k=>[k,val(f,k)])),original_ids:[...f.querySelectorAll('[name="original"]:checked')].map(x=>x.value),...(c.type==='record_self'?{signed_original_id:val(f,'signed_original_id')}:{})};
        else if(c.type==='calibrate')fields=Object.fromEntries(['grade','original_id','explanation'].map(k=>[k,val(f,k)]));
        else if(['acknowledge','record_ack','dispute'].includes(c.type))fields={comment:val(f,'comment'),...(c.type==='record_ack'?{signed_original_id:val(f,'signed_original_id')}:{})};
      }
      const body={key:f.dataset.key,version,reason:val(f,'reason'),fields},file=c.type==='upload'?f.querySelector('[name="file"]').files[0]:null;
      if(c.type==='upload'&&(!file||file.size>8*1024*1024))throw Error('请选择不超过八兆的本绩效事项依据。');
      const frozen=[...f.querySelectorAll('input,textarea,select,button')].map(x=>[x,x.disabled]);const visible=Boolean(f.elements.employee_visible?.checked);f._saving=true;frozen.forEach(([x])=>x.disabled=true);
      try{
        let data;if(c.type==='upload'){
          const response=await fetch(base+'/cases/'+c.row.id+'/originals',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':c.csrf,'X-Command-Key':body.key,'X-Record-Version':String(version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(body.reason),'X-Employee-Visible':String(visible)},body:file});if(!live(c))return;data=await response.json();if(!live(c))return;if(!response.ok)throw Error(data.detail||'依据未保存，请重新核对。');
        }else data=await api(base+path,body,{},c.valid);
        if(!live(c)||!data)return;context=null;dialogMark=null;$('#detail').close();notice('本次绩效办理已保存，原事实和历史报告继续保留。');
        if(c.type==='report'){await open(c.row.id);}else if(['cycle','cycle-action'].includes(c.type))await cycleOpen(data.id);else await open(data.id);
      }finally{f._saving=false;frozen.forEach(([x,disabled])=>{if(x.isConnected)x.disabled=disabled;});}
    })().catch(e=>notice(e.message,true));
  });
  document.addEventListener('DOMContentLoaded',()=>$('#detail').addEventListener('close',()=>{if(dialogMark===state.dialogGeneration&&!$('#detail').open){epoch++;context=null;current=null;dialogMark=null;$('#dialog-body').replaceChildren();}}));
  let probing=false;
  async function probe(){
    if(probing||state.page!=='office-people'||!current?.cycle||dialogMark!==state.dialogGeneration||!$('#detail').open)return;
    const pinned=current,valid=scope(true);probing=true;
    try{
      const data=await api(base+'/cases/'+pinned.record.id+'/access',undefined,{},valid);if(!valid()||!data||current!==pinned)return;
      const formAction=context?.type,actionLost=formAction&&formAction!=='report'&&!data.actions.includes(formAction);
      if(data.mode!==pinned.mode||actionLost||pinned.actions.some(a=>!data.actions.includes(a))){leave();$('#office-performance-body')?.replaceChildren();$('#page-actions')?.replaceChildren();notice('绩效岗位、负责人或员工关联已有变化，请重新打开当前可见的资料。',true);}
    }catch(error){if(valid()&&[401,403,404].includes(error.status)){leave();$('#office-performance-body')?.replaceChildren();$('#page-actions')?.replaceChildren();notice('当前账号已不能查看本事项，请重新打开本人可见资料。',true);}}
    finally{probing=false;}
  }
  setInterval(()=>{void probe();},15000);
  function leave(){epoch++;context=null;current=null;profile=null;cycle=null;q='';view='cases';reportCursor='';checkinCursor='';if(dialogMark===state.dialogGeneration){if($('#detail').open)$('#detail').close();$('#dialog-body').replaceChildren();}dialogMark=null;}
  return {render,open,leave};
})();
