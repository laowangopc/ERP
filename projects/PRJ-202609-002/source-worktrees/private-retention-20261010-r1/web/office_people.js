'use strict';
window.OfficePeopleUI=(()=>{
  const base='/api/erp/office/people',ui=()=>OfficeBusinessUI;
  const key=()=>crypto.randomUUID();
  let epoch=0,pendingTime='',pendingRoster=null,pendingAttendance='',pendingPerformance='',pendingCompensation=null,pendingSlips=null,pendingReceipts=null,pendingAdvance='',pendingEmployee='',pendingRecruitment='',pendingPrivate=null,profile=null,tab='time',q='',status='',employees=[],items=[],principals=[],assignments=[],current=null,context=null,legacy=false;
  const types={leave:'请假',overtime:'加班',attendance_correction:'考勤更正'},states={requested:'待审批',approved:'已批准',rejected:'未批准',recorded:'已登记实际结果',cancelled:'已取消'};
  const actionNames={decision:'审批',actual:'登记实际结果','actual-correction':'核对并更正实际结果',cancel:'取消事项',reopen:'审批恢复办理',revise:'修改后重新提交',policies:'关联制度',materials:'核对制度材料',review:'重新核对制度',upload:'补充原件'};
  const val=(form,name)=>form.querySelector('[name="'+name+'"]')?.value||'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const opts=(rows,value='')=>'<option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(String(x.id)===String(value)?'selected':'')+'>'+esc(x.label)+'</option>').join('');
  const select=(label,name,rows,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'>'+opts(rows,value)+'</select></label>';
  const btn=(action,label,extra='')=>'<button type="button" data-people-office="'+action+'" '+extra+'>'+esc(label)+'</button>';
  const td=(x,n=false)=>ui().td(x,n),table=(head,rows)=>ui().table(head,rows);
  const staff=()=>profile?.operator||profile?.reviewer||profile?.admin;
  const actorLabel=x=>x.display_name+' · '+x.actor.slice(-8);
  function scope(dialog=false){const pin={epoch,csrf:state.csrf,nav:state.navigationGeneration,dialog:state.dialogGeneration};return ()=>epoch===pin.epoch&&state.csrf===pin.csrf&&state.navigationGeneration===pin.nav&&state.page==='office-people'&&(!dialog||(state.dialogOwner==='office-people'&&state.dialogGeneration===pin.dialog&&$('#detail').open));}
  const live=c=>c&&c===context&&c.valid()&&c.form?.isConnected;
  function form(type,title,html,data={}){
    epoch++;openDialog(title,'<form id="office-people-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+html+'<label>办理说明<textarea name="reason" minlength="2" maxlength="500" required></textarea></label><label class="check-row"><input type="checkbox" required>我已核对本次人员、账号或业务事实</label><button type="submit">保存本次办理</button></div></form>','office-people');
    context={type,...data,form:$('#office-people-form'),valid:scope(true),csrf:state.csrf};
  }
  const labelsMap={time:'请假、加班与考勤更正',leave:'假额与请假归属',roster:'排班计划',attendance:'打卡与日考勤',performance:'绩效与发展',compensation:'薪资方案与测算',salary_slips:'工资条与本人核对',payroll_receipts:'实际发生与累计来源',employee_advances:'借款与备用金申请',private:'私密资料',recruitment:'招聘与录用',employees:'员工与账号关联',accounts:'职能岗位与操作记录'};
  const peopleGroups=[
      {id:'employee',label:'员工事项',hint:'员工生命周期、假勤和绩效',keys:['time','leave','roster','attendance','performance']},
      {id:'payroll',label:'薪资与福利',hint:'薪资核对、工资条和员工借款',keys:['compensation','salary_slips','payroll_receipts','employee_advances']},
      {id:'people-admin',label:'人事管理',hint:'档案、招聘、账号和私密资料',keys:['recruitment','employees','accounts','private']}
  ];
  function peopleNav(tabs){
    const groups=peopleGroups.map(group=>({...group,keys:group.keys.filter(key=>tabs.includes(key))})).filter(group=>group.keys.length);
    const active=groups.find(group=>group.keys.includes(tab))||groups[0];
    if(!active)return '';
    if(!active.keys.includes(tab))tab=active.keys[0];
    return '<nav class="people-domain-tabs" aria-label="人员域">'+groups.map(group=>'<button type="button" data-people-office="group" data-group="'+group.id+'" aria-pressed="'+(group.id===active.id)+'"><strong>'+esc(group.label)+'</strong><small>'+esc(group.hint)+'</small></button>').join('')+'</nav><nav class="business-tabs" aria-label="'+esc(active.label)+'">'+active.keys.map(x=>btn('tab',labelsMap[x],'data-tab="'+x+'" aria-pressed="'+(x===tab)+'"')).join('')+'</nav>';
  }  const reactTime=()=>Boolean(window.ErpReact?.has('office-people-time'));
  // Tabs migrated to React (tab -> bridge page). Others still render classic modules.
  const REACT_TABS={time:'office-people-time',leave:'office-people-leave',roster:'office-people-roster',attendance:'office-people-attendance',performance:'office-people-performance',compensation:'office-people-compensation',salary_slips:'office-people-slips',payroll_receipts:'office-people-receipts',employee_advances:'office-people-advances',recruitment:'office-people-recruitment',employees:'office-people-employees',accounts:'office-people-accounts',private:'office-people-private'};
  const reactTab=t=>Boolean(REACT_TABS[t]&&window.ErpReact?.has(REACT_TABS[t]));
  // The React bundle is a module script and can finish after a boot-time resume (return from the fresh sign-in).
  const reactReady=()=>window.ErpReact?Promise.resolve():new Promise(done=>{document.addEventListener('erp-react:ready',done,{once:true});setTimeout(done,5000);});
  const unmountTabs=()=>Object.values(REACT_TABS).forEach(page=>window.ErpReact?.unmount(page));
  async function render(){
    unmountTabs();
    if(window.OfficePrivateUI)OfficePrivateUI.leave();
    if(window.OfficeRosterUI)OfficeRosterUI.leave();
    if(window.OfficeAttendanceUI)OfficeAttendanceUI.leave();
    if(window.OfficePerformanceUI)OfficePerformanceUI.leave();
    if(window.OfficeCompensationUI)OfficeCompensationUI.leave();if(window.OfficeSalarySlipsUI)OfficeSalarySlipsUI.leave();if(window.OfficePayrollReceiptsUI)OfficePayrollReceiptsUI.leave();if(window.OfficeEmployeeAdvancesUI)OfficeEmployeeAdvancesUI.leave();
    epoch++;context=null;current=null;const valid=scope();heading('人员与薪资','围绕员工生命周期办理；薪资入账和社保缴费回到业务财务域。','');$('#content').innerHTML='<p>正在读取本人及人事岗位可办理资料…</p>';
    try{
      await api(base+'/directory/self',{key:key(),reason:'核对当前账号的员工与职能关联',fields:{}},{},valid);if(!valid())return;
      profile=await api(base+'/profile',undefined,{},valid);if(!valid()||!profile)return;
      state.identity.roles=profile.roles;applyOfficeNavigation();
      if(tab==='accounts'&&!profile.admin||tab==='recruitment'&&!staff())tab='time';if(tab==='employees'&&!staff()&&!profile.employee)tab='time';
      const tabs=['time','leave','roster','attendance','performance','compensation','salary_slips','payroll_receipts','employee_advances','private',...(staff()?['recruitment']:[]),...(staff()||profile.employee?['employees']:[]),...(profile.admin?['accounts']:[])];
      $('#content').innerHTML=peopleNav(tabs)+'<p>'+
        esc(profile.employee?'本人档案：'+profile.employee.data.code+' · '+profile.employee.data.name:'当前账号尚未关联员工档案，请管理员在员工名册中核对并关联。')+'</p><div id="office-people-body"></div>';
      $('#page-actions').innerHTML=tab==='time'&&!reactTime()&&(profile.operator||profile.admin||profile.employee&&profile.roles.includes('BUSINESS_USER'))?btn('new-time','提交人事事项'):
        tab==='employees'&&!reactTab('employees')?(profile.operator||profile.admin?btn('new-employee','登记员工档案'):'')+(profile.admin?btn('legacy',legacy?'返回已分配名册':'分配旧员工档案'):''):
        tab==='accounts'&&!reactTab('accounts')?btn('new-assignment','分配或调整职能岗位'):'';
      if(tab==='time'&&reactTime()){window.ErpReact.mount('office-people-time',$('#office-people-body'),{profile,openId:pendingTime||undefined});pendingTime='';}else if(tab==='time')await renderTime(valid);else if(tab==='leave'&&reactTab('leave'))window.ErpReact.mount('office-people-leave',$('#office-people-body'),{profile,openTime:id=>openTime(id).catch(error=>notice(error.message,true))});else if(tab==='leave')await OfficeLeaveUI.render(profile,valid);else if(tab==='roster'&&reactTab('roster')){window.ErpReact.mount('office-people-roster',$('#office-people-body'),{profile,openPlan:pendingRoster||undefined});pendingRoster=null;}else if(tab==='roster')await OfficeRosterUI.render(profile,valid);else if(tab==='attendance'&&reactTab('attendance')){window.ErpReact.mount('office-people-attendance',$('#office-people-body'),{profile,openId:pendingAttendance||undefined,openTime:id=>openTime(id).catch(error=>notice(error.message,true)),openRoster:(kind,id)=>openRoster(kind,id).catch(error=>notice(error.message,true))});pendingAttendance='';}else if(tab==='attendance')await OfficeAttendanceUI.render(profile,valid);else if(tab==='performance'&&reactTab('performance')){window.ErpReact.mount('office-people-performance',$('#office-people-body'),{profile,openId:pendingPerformance||undefined});pendingPerformance='';}else if(tab==='performance')await OfficePerformanceUI.render(profile,valid);else if(tab==='compensation'&&reactTab('compensation')){window.ErpReact.mount('office-people-compensation',$('#office-people-body'),{profile,open:pendingCompensation||undefined,openReceipt:(kind,id)=>openPayrollReceipts({kind,id}).catch(error=>notice(error.message,true))});pendingCompensation=null;}else if(tab==='compensation')await OfficeCompensationUI.render(profile,valid);else if(tab==='salary_slips'&&reactTab('salary_slips')){window.ErpReact.mount('office-people-slips',$('#office-people-body'),{profile,open:pendingSlips||undefined,openPayroll:id=>OfficeBusinessUI.openPayroll(id).catch(error=>notice(error.message,true))});pendingSlips=null;}else if(tab==='salary_slips')await OfficeSalarySlipsUI.render(profile,valid);else if(tab==='payroll_receipts'&&reactTab('payroll_receipts')){window.ErpReact.mount('office-people-receipts',$('#office-people-body'),{profile,open:pendingReceipts||undefined,openPayroll:id=>OfficeBusinessUI.openPayroll(id).catch(error=>notice(error.message,true))});pendingReceipts=null;}else if(tab==='payroll_receipts')await OfficePayrollReceiptsUI.render(profile,valid);else if(tab==='employee_advances'&&reactTab('employee_advances')){const fail=error=>notice(error.message,true);window.ErpReact.mount('office-people-advances',$('#office-people-body'),{profile,openId:pendingAdvance||undefined,openFunding:request=>OfficeBusinessUI.openEmployeeAdvanceFunding(request).catch(fail),openReturn:options=>OfficeBusinessUI.openEmployeeAdvanceReturn(options).catch(fail),openSource:(kind,fundingId)=>OfficeBusinessUI.openEmployeeAdvanceSource(kind,{fundingId}).catch(fail),openDocument:id=>OfficeBusinessUI.openDocument(id).catch(fail)});pendingAdvance='';}else if(tab==='employee_advances')await OfficeEmployeeAdvancesUI.render(profile,valid);else if(tab==='recruitment'&&reactTab('recruitment')){window.ErpReact.mount('office-people-recruitment',$('#office-people-body'),{profile,openId:pendingRecruitment||undefined,openEmployee:id=>openEmployee(id).catch(error=>notice(error.message,true))});pendingRecruitment='';}else if(tab==='recruitment')await OfficeRecruitmentUI.render(profile,valid);else if(tab==='private'&&reactTab('private')){window.ErpReact.mount('office-people-private',$('#office-people-body'),{open:pendingPrivate||undefined});pendingPrivate=null;}else if(tab==='private')await OfficePrivateUI.render(profile,valid);else if(tab==='employees'&&reactTab('employees')){window.ErpReact.mount('office-people-employees',$('#office-people-body'),{profile,openId:pendingEmployee||undefined,openRecruitment:id=>openRecruitment(id).catch(error=>notice(error.message,true))});pendingEmployee='';}else if(tab==='employees')await renderEmployees(valid);else if(reactTab('accounts'))window.ErpReact.mount('office-people-accounts',$('#office-people-body'),{});else await renderAccounts(valid);
    }catch(error){if(valid()){$('#content').innerHTML='<p>暂时无法读取当前账号可办理的人事资料，请刷新或联系人事经办核对。</p>';notice(error.message,true);}}
  }
  async function renderEmployees(valid){
    const result=await api(base+'/employees?'+new URLSearchParams({q,legacy:String(legacy)}),undefined,{},valid);if(!valid()||!result)return;employees=result.items;
    $('#office-people-body').innerHTML='<form id="office-people-search">'+input('工号或姓名','q',q,'search','maxlength="160"',false)+'<button type="submit">查询</button></form>'+table(['工号','姓名','岗位','状态','当前账号','办理'],employees.map(r=>'<tr>'+td(r.data.code)+td(r.data.name)+td(r.data.role)+td({active:'在职',onboarding:'入职办理',offboarding:'离职办理',departed:'已离职'}[r.data.status]||r.data.status)+td(profile.admin?(r.binding?.data.active?r.binding.data.display_name:'尚未关联'):(profile.employee?.id===r.id?'本人账号':'由管理员维护'))+'<td>'+(!legacy?btn('employee-open','查看与办理','data-id="'+esc(r.id)+'"'):'')+(profile.admin?legacy?btn('adopt','核对并分配','data-id="'+esc(r.id)+'"'):btn('bind','关联或解除账号','data-id="'+esc(r.id)+'"')+(r.binding?btn('binding-history','查看关联历史','data-id="'+esc(r.id)+'"'):''):'')+'</td></tr>'));
  }
  async function renderTime(valid){
    const result=await api(base+'/time?'+new URLSearchParams({q,status}),undefined,{},valid);if(!valid()||!result)return;items=result.items;
    $('#office-people-body').innerHTML='<form id="office-people-search">'+input('事项编号','q',q,'search','maxlength="160"',false)+select('状态','status',Object.entries(states).map(([id,label])=>({id,label})),status,false)+'<button type="submit">查询</button></form>'+table(['员工','事项编号','类别','日期','申请数量','实际数量','状态','办理'],items.map(x=>{const d=x.record.data;return '<tr>'+td(x.employee.data.name)+td(d.code)+td(types[d.category])+td(d.starts_on+' 至 '+d.ends_on)+td(d.quantity,true)+td(d.actual_quantity??'待登记',true)+td(states[d.status])+'<td>'+btn('open','查看与办理','data-id="'+esc(x.record.id)+'"')+'</td></tr>';}));
  }
  async function renderAccounts(valid){
    const [a,b]=await Promise.all([api(base+'/directory',undefined,{},valid),api(base+'/assignments',undefined,{},valid)]);if(!valid()||!a||!b)return;
    principals=a.items;assignments=b.items;
    $('#office-people-body').innerHTML='<p>职能岗位配合统一账号的经办、审批角色使用。账号停用、角色或岗位调整后，下次办理会重新核对权限。已登记账号为登录本工作台后核对过的身份，账号和密码由统一平台管理。</p>'+table(['账号','职能','岗位','状态','办理'],assignments.map(r=>'<tr>'+td(r.data.display_name)+td({people:'人事',people_private:'人事私密资料',performance:'绩效',payroll:'薪资',employee_finance:'员工资金',legal:'法务',admin:'行政'}[r.data.domain])+td(r.data.level==='operator'?'经办':'审批')+td(r.data.active?'启用':'已停用')+'<td>'+btn('assignment-history','查看权限变更','data-id="'+esc(r.id)+'"')+'</td></tr>'));
  }
  async function open(id){
    epoch++;const valid=scope();const result=await api(base+'/time/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!result)return;current=result;
    const r=result.record,d=r.data;let html='<div class="actions">'+result.actions.map(x=>btn('time-action',actionNames[x],'data-action="'+x+'"')).join(' ')+btn('report','保存Excel与中文报告')+'</div><p>'+esc(result.employee.data.name+' · '+d.code)+' · '+esc(types[d.category])+' · '+esc(states[d.status])+'</p><p>'+esc(d.starts_on+' 至 '+d.ends_on)+' · 申请 '+esc(d.quantity)+' '+esc(d.unit==='days'?'天':d.unit==='hours'?'小时':'')+' · 实际 '+esc(d.actual_quantity??'尚未登记')+'</p><p>'+esc(d.note||'原登记说明请联系人事经办核对。')+'</p>';
    if(result.policy){const p=result.policy;html+='<h3>制度与材料核对</h3>'+table(['办理阶段','制度','条款','需处理事项'],p.sources.map(x=>'<tr>'+td(x.stage==='decision'?'审批':'实际结果')+td(x.citation.title)+td(x.citation.heading)+td(x.problems.join('；')||'当前依据可核对')+'</tr>'))+table(['办理阶段','材料','状态'],p.requirements.map(x=>'<tr>'+td(x.stage==='decision'?'审批':'实际结果')+td(x.material)+td(x.status==='provided'?'已提供':'待补充或重核')+'</tr>'))+(p.needs_recheck?'<p>制度或材料已有变化，请重新核对后再继续办理。</p>':'');}
    html+='<h3>本事项原件</h3><ul>'+result.originals.map(x=>x.error?'<li>'+esc(x.error)+'</li>':'<li><a href="'+base+'/time/'+encodeURIComponent(r.id)+'/originals/'+encodeURIComponent(x.id)+'">'+esc(x.filename)+'</a> · '+esc(x.reason)+(result.staff?' · '+(x.office_employee_visible?'本人可见':'仅人事办理可见'):'')+'</li>').join('')+'</ul><h3>修改、审批与实际处理记录</h3>'+table(['日期','事项','办理人','说明'],(d.history||[]).map(h=>'<tr>'+td(h.on)+td({requested:'提出申请',approved:'审批通过',rejected:'未批准',recorded:'实际结果登记','actual.corrected':'实际结果更正',cancelled:'取消',reopened:'审批恢复',revised:'修改后重新提交','original.uploaded':'上传本事项原件','policies.updated':'制度关联','material.compared':'材料核对','policy.reviewed':'重新核对制度'}[h.action]||'人事办理')+td(h.actor_identity?.display_name||h.actor||'原记录未分列')+td(h.note)+'</tr>'))+'<section id="office-people-reports"><p>正在读取历史报告…</p></section>';
    openDialog('人事事项 · '+d.code,html,'office-people');const pin=scope(true);
    const reports=await api(base+'/time/'+encodeURIComponent(r.id)+'/reports',undefined,{},pin);if(pin()&&reports)$('#office-people-reports').innerHTML='<h3>历史报告</h3>'+table(['保存时间','范围','下载'],reports.items.map(x=>'<tr>'+td(x.at)+td(x.audience==='self'?'本人可见':'人事办理')+'<td>'+['xlsx','html'].map(f=>'<a href="'+base+'/time/'+encodeURIComponent(r.id)+'/reports/'+encodeURIComponent(x.id)+'/'+f+'">'+(f==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>'));
  }
  async function timeForm(revise=false){
    const valid=scope(),result=await api(base+'/employees',undefined,{},valid);if(!valid()||!result)return;
    const d=revise?current.record.data:{},choices=result.items.filter(x=>x.data.status==='active');if(!choices.length)throw Error('当前没有可提交事项的在职员工档案，请先核对账号关联与在职状态。');
    const code=(profile.mode==='production'?'HR-':'TEST-HR-')+key().replaceAll('-','').slice(0,12);
    form(revise?'revise':'create-time',revise?'修改后重新提交人事事项':'提交请假、加班或考勤更正',
      (revise?'<p>'+esc(d.code)+' · 保留原申请和审批，修改后重新交由其他审批人审核。</p>':input('事项编号','code',code,'text','maxlength="39"')+select('员工','employee_id',choices.map(x=>({id:x.id,label:x.data.code+' · '+x.data.name})),profile.employee?.id||''))+
      select('事项类别','category',Object.entries(types).map(([id,label])=>({id,label})),d.category||'leave')+input('开始日期','starts_on',d.starts_on||today(),'date')+input('结束日期','ends_on',d.ends_on||today(),'date')+
      input('申请数量','quantity',d.quantity||'1.00','number','min="0" step="0.01"')+input('申请或事实依据编号','request_reference',d.request_reference||'','text','maxlength="200"')+'<p>请假按天、加班按小时填写；单日考勤更正填写数量 0，开始和结束日期相同。</p>',{row:revise?current.record:null});
  }
  async function actionForm(action){
    const r=current.record,d=r.data;
    if(action==='revise')return timeForm(true);
    if(action==='upload')return form('upload','补充人事事项原件',input('本事项文件','file','','file','accept=".pdf,.png,.jpg,.jpeg,.docx,.txt"')+(current.staff?'<label><input name="employee_visible" type="checkbox">向员工本人提供此原件</label>':'<p>本人上传的原件可由本人及已授权的人事岗位核对。</p>'),{row:r});
    let html='';
    if(action==='decision')html=select('审批决定','outcome',[{id:'approved',label:'通过'},{id:'rejected',label:'不批准'}])+input('审批依据或决定编号','reference','','text','maxlength="200"');
    if(['actual','actual-correction'].includes(action))html=input('实际结果日期','occurred_on',today(),'date')+input('实际数量','actual_quantity',d.actual_quantity??d.quantity,'number','min="0" step="0.01"')+input('实际结果或更正依据编号','reference','','text','maxlength="200"')+(action==='actual-correction'?'<p>原实际数量 '+esc(d.actual_quantity??d.quantity)+' 将保留，本次更正另行记录。</p>':'');
    if(action==='policies'){
      const valid=scope(),result=await api(base+'/policies',undefined,{},valid);if(!valid()||!result)return;
      html=select('有效制度条款','policy_choice',result.items.flatMap(p=>p.clauses.map(c=>({id:p.id+':'+c.number,label:p.title+' · '+c.heading}))))+select('办理阶段','stage',[{id:'decision',label:'审批依据'},{id:'actual',label:'实际结果依据'}],'decision')+'<p>本次选择加入已有制度关联；已有原关联与历次变更记录继续保留。</p>';
      return form('action','关联本事项制度',html,{row:r,action,policies:result.items});
    }
    if(action==='materials'){
      const list=current.policy?.requirements||[];if(!list.length)throw Error('本事项没有待核对的制度材料。请先关联适用制度。');
      html=select('所需制度材料','requirement',list.map((x,i)=>({id:String(i),label:(x.stage==='decision'?'审批':'实际结果')+' · '+x.material})))+select('本事项原件','original_id',current.originals.filter(x=>!x.error).map(x=>({id:x.id,label:x.filename})))+'<p>请先核对原件确实满足所选材料要求，再保存对应关系。</p>';
      return form('action','核对本事项制度材料',html,{row:r,action,requirements:list});
    }
    if(action==='review')html='<p>请核对当前制度、所需材料与实际办理记录，再保存本次独立核对结果。</p>';
    if(action==='cancel')html='<p>本次取消保留原申请、原审批和全部历史。已批准事项由其他审批人核对。</p>';
    if(action==='reopen')html='<p>核对原取消原因和当前依据后恢复办理；保留原取消与审批记录。</p>';
    form('action',actionNames[action],html,{row:r,action,policy:current.policy});
  }
  async function accountForm(employee){
    const valid=scope(),result=await api(base+'/directory',undefined,{},valid);if(!valid()||!result)return;principals=result.items;
    if(!principals.length)throw Error('尚无已登记账号，请让本人登录并打开“员工与人事”。');
    form('bind','核对员工与统一账号','<p>'+esc(employee.data.code+' · '+employee.data.name)+'。请对照实际任职信息和统一账号核对人员身份。</p>'+select('统一账号','actor',principals.map(x=>({id:x.actor,label:actorLabel(x)})),employee.binding?.data.actor||'')+select('本次处理','active',[{id:'yes',label:'关联此账号'},{id:'no',label:'解除当前关联'}],'yes'),{employee});
  }
  async function assignmentForm(){
    const valid=scope(),result=await api(base+'/directory',undefined,{},valid);if(!valid()||!result)return;principals=result.items;
    form('assignment','分配或调整职能岗位',select('统一账号','actor',principals.map(x=>({id:x.actor,label:actorLabel(x)})))+
      select('业务职能','domain',[{id:'people',label:'人事'},{id:'people_private',label:'人事私密资料'},{id:'performance',label:'绩效'},{id:'payroll',label:'薪资'},{id:'employee_finance',label:'员工资金'},{id:'legal',label:'法务'},{id:'admin',label:'行政'}],'people')+select('职能岗位','level',[{id:'operator',label:'经办'},{id:'reviewer',label:'审批'}],'operator')+
      select('状态','active',[{id:'yes',label:'启用'},{id:'no',label:'停用'}],'yes')+'<p>职能岗位沿用统一平台的经办或审批角色，不新增统一账号权限。</p>');
  }
  function history(title,events){epoch++;openDialog(title,table(['记录时间','办理人','处理说明'],events.map(x=>'<tr>'+td(x.at)+td(x.actor?.display_name||'原记录')+td(x.reason)+'</tr>')),'office-people');}
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-people-office]');if(!b||b.disabled||state.page!=='office-people')return;event.preventDefault();
    (async()=>{
      const action=b.dataset.peopleOffice;
      if(action==='group'){const groupMap={employee:'time',payroll:'compensation','people-admin':'employees'};tab=groupMap[b.dataset.group]||'time';q='';status='';legacy=false;await render();} else if(action==='tab'){tab=b.dataset.tab;q='';status='';legacy=false;await render();}
      else if(action==='open')await open(b.dataset.id);
      else if(action==='new-time')await timeForm();
      else if(action==='employee-open')await OfficeEmploymentUI.open(b.dataset.id);
      else if(action==='time-action')await actionForm(b.dataset.action);
      else if(action==='legacy'){legacy=!legacy;q='';await render();}
      else if(action==='new-employee')form('employee','登记员工档案',input('工号','code',(profile.mode==='production'?'EMP-':'TEST-EMP-')+key().replaceAll('-','').slice(0,8),'text','maxlength="39"')+input('姓名','name','','text','maxlength="80"')+input('岗位','role','','text','maxlength="60"')+input('入职日期','start',today(),'date')+input('试用期结束日期','probation_end',today(),'date')+(profile.mode==='production'?'':'<p>当前为演示工作区，姓名请以“测试”开头。</p>'));
      else if(action==='adopt'){const employee=employees.find(x=>x.id===b.dataset.id);if(employee)form('adopt','分配旧员工档案','<p>'+esc(employee.data.code+' · '+employee.data.name)+'。请确认原档案属于当前公司。分配保留原资料与版本，不修改原任职事实。</p>',{employee});}
      else if(action==='bind'){const employee=employees.find(x=>x.id===b.dataset.id);if(employee)await accountForm(employee);}
      else if(action==='binding-history'){const employee=employees.find(x=>x.id===b.dataset.id);if(employee?.binding)history('员工账号关联记录',employee.binding.data.history);}
      else if(action==='new-assignment')await assignmentForm();
      else if(action==='assignment-history'){const r=assignments.find(x=>x.id===b.dataset.id);if(r)history('职能岗位变更记录',r.data.history);}
      else if(action==='report')form('report','保存人事事项报告','<p>按当前有权查看的内容保存新报告，原报告继续保留；本人报告与人事办理报告分别控制访问。</p>',{row:current.record});
    })().catch(error=>notice(error.message,true));
  });
  document.addEventListener('input',event=>{if(event.target.closest('#office-people-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('change',event=>{if(event.target.closest('#office-people-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('submit',event=>{
    const f=event.target;if(state.page!=='office-people'||!['office-people-search','office-people-form'].includes(f.id))return;event.preventDefault();
    if(f.id==='office-people-search'){q=val(f,'q').trim();status=val(f,'status');render();return;}
    const c=context;if(!live(c)||f._saving)return;
    (async()=>{
      let path='',fields={},version=c.row?.version||0,refreshID=c.row?.id;
      if(c.type==='employee'){path='/employees';fields=Object.fromEntries(['code','name','role','start','probation_end'].map(k=>[k,val(f,k)]));}
      else if(c.type==='adopt'){path='/employees/'+c.employee.id+'/adopt';version=c.employee.version;}
      else if(c.type==='bind'){path='/employees/'+c.employee.id+'/account';version=c.employee.binding?.version||0;fields={actor:val(f,'actor'),active:val(f,'active')==='yes',employee_version:c.employee.version};}
      else if(c.type==='assignment'){
        path='/assignments';fields={actor:val(f,'actor'),domain:val(f,'domain'),level:val(f,'level'),active:val(f,'active')==='yes'};
        const prior=assignments.find(x=>x.data.actor===fields.actor&&x.data.domain===fields.domain&&x.data.level===fields.level);version=prior?.version||0;
      }else if(['create-time','revise'].includes(c.type)){
        const category=val(f,'category');fields={category,starts_on:val(f,'starts_on'),ends_on:val(f,'ends_on'),quantity:val(f,'quantity'),unit:category==='leave'?'days':category==='overtime'?'hours':'none',request_reference:val(f,'request_reference')};
        if(c.type==='create-time'){path='/time';Object.assign(fields,{code:val(f,'code'),employee_id:val(f,'employee_id')});}else path='/time/'+c.row.id+'/actions/revise';
      }else if(c.type==='action'){
        path='/time/'+c.row.id+'/actions/'+c.action;
        if(c.action==='decision')fields={outcome:val(f,'outcome'),reference:val(f,'reference')};
        if(['actual','actual-correction'].includes(c.action)){fields={occurred_on:val(f,'occurred_on'),actual_quantity:val(f,'actual_quantity'),reference:val(f,'reference')};if(c.action==='actual-correction')fields.previous_actual_quantity=c.row.data.actual_quantity??c.row.data.quantity;}
        if(c.action==='policies'){
          const chosen=val(f,'policy_choice'),[id,n]=chosen.split(':'),p=c.policies.find(x=>x.id===id);if(!p)throw Error('请选择当前有效制度条款。');
          const link={policy_id:p.id,policy_version:p.version,clause:Number(n),stage:val(f,'stage')};
          const links=(c.row.data.policy_links||[]).map(x=>Object.fromEntries(['policy_id','policy_version','clause','stage'].map(k=>[k,x[k]]))).filter(x=>!(x.policy_id===link.policy_id&&x.clause===link.clause&&x.stage===link.stage));fields={links:[...links,link]};
        }
        if(c.action==='materials'){
          const i=val(f,'requirement');if(i==='')throw Error('请选择本次核对材料。');const item=c.requirements[Number(i)];fields={policy_id:item.policy_id,clause:item.clause,stage:item.stage,material:item.material,original_id:val(f,'original_id')};
        }
        if(['decision','actual','actual-correction','review'].includes(c.action)&&current.policy)fields.policy_fingerprint=current.policy.fingerprint;
      }else if(c.type==='report')path='/time/'+c.row.id+'/reports';
      const body={key:f.dataset.key,version,reason:val(f,'reason'),fields};
      const frozen=[...f.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);f._saving=true;frozen.forEach(([x])=>x.disabled=true);
      try{
        let result;
        if(c.type==='upload'){
          const file=f.elements.file.files[0];if(!file)throw Error('请选择原件。');
          const response=await fetch(base+'/time/'+c.row.id+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':c.csrf,'X-Command-Key':f.dataset.key,'X-Record-Version':String(c.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(body.reason),'X-Employee-Visible':String(Boolean(f.elements.employee_visible?.checked))},body:file});
          result=await response.json();if(!response.ok)throw Error(typeof result.detail==='string'?result.detail:'原件未保存，请刷新后核对。');
        }else result=await api(base+path,body,{},c.valid);
        if(!live(c)||!result)return;
        if(c.type==='create-time')refreshID=result.id;
        $('#detail').close();notice('本次办理已保存，原记录与历史继续保留。');await render();if(refreshID)await open(refreshID);
      }finally{f._saving=false;frozen.forEach(([x,disabled])=>x.disabled=disabled);}
    })().catch(error=>notice(error.message,true));
  });
  async function openPrivate(domain,id,purpose='review'){tab='private';pendingPrivate={domain,id,purpose};await reactReady();await render();if(pendingPrivate&&state.page==='office-people'&&tab==='private'){pendingPrivate=null;await OfficePrivateUI.open(domain,id,purpose);}}
  async function openRoster(kind,id){if(window.OfficePayrollUI)OfficePayrollUI.leave();state.page='office-people';state.renderedPage='office-people';state.navigationGeneration++;document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-people'));tab='roster';if(reactTab('roster')){pendingRoster={kind,id};await render();return;}await render();if(state.page==='office-people'&&tab==='roster')await OfficeRosterUI.open(kind,id);}
  async function openAttendance(id){if(window.OfficePayrollUI)OfficePayrollUI.leave();state.page='office-people';state.renderedPage='office-people';state.navigationGeneration++;document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-people'));tab='attendance';if(reactTab('attendance')){pendingAttendance=id;await render();return;}await render();if(state.page==='office-people'&&tab==='attendance')await OfficeAttendanceUI.open(id);}
  async function openTime(id){if(window.OfficePayrollUI)OfficePayrollUI.leave();state.page='office-people';state.renderedPage='office-people';state.navigationGeneration++;document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-people'));tab='time';if(reactTime()){pendingTime=id;await render();return;}await render();if(state.page==='office-people'&&tab==='time')await open(id);}
  async function openPerformance(id){if(window.OfficePayrollUI)OfficePayrollUI.leave();state.page='office-people';state.renderedPage='office-people';state.navigationGeneration++;document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-people'));tab='performance';if(reactTab('performance')){pendingPerformance=id;await render();return;}await render();if(state.page==='office-people'&&tab==='performance')await OfficePerformanceUI.open(id);}
  async function openCompensation(kind,id){if(window.OfficePayrollUI)OfficePayrollUI.leave();state.page='office-people';state.renderedPage='office-people';state.navigationGeneration++;document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-people'));tab='compensation';if(reactTab('compensation')){pendingCompensation=kind?{kind,id}:null;await render();return;}await render();if(state.page==='office-people'&&tab==='compensation'&&id)await OfficeCompensationUI.open(kind,id);}
  async function openSalarySlips(options={}){if(window.OfficePayrollUI)OfficePayrollUI.leave();state.page='office-people';state.renderedPage='office-people';state.navigationGeneration++;document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-people'));tab='salary_slips';if(reactTab('salary_slips')){pendingSlips=options.id||options.batchId?options:null;await render();return;}await render();if(state.page!=='office-people'||tab!=='salary_slips')return;if(options.id)await OfficeSalarySlipsUI.open(options.id);else if(options.batchId)await OfficeSalarySlipsUI.compose(options);}
  async function openPayrollReceipts(options={}){if(window.OfficePayrollUI)OfficePayrollUI.leave();state.page='office-people';state.renderedPage='office-people';state.navigationGeneration++;document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-people'));tab='payroll_receipts';if(reactTab('payroll_receipts')){pendingReceipts=options.id||options.batchId?options:null;await render();return;}await render();if(state.page!=='office-people'||tab!=='payroll_receipts')return;if(options.id)await OfficePayrollReceiptsUI.open(options.kind,options.id);else if(options.batchId)await OfficePayrollReceiptsUI.fromBatch(options.batchId,options.employee);}
  async function openEmployee(id){if(window.OfficePayrollUI)OfficePayrollUI.leave();state.page='office-people';state.renderedPage='office-people';state.navigationGeneration++;document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-people'));tab='employees';if(reactTab('employees')){pendingEmployee=id;await render();return;}await render();if(state.page==='office-people'&&tab==='employees')await OfficeEmploymentUI.open(id);}
  async function openRecruitment(id){if(window.OfficePayrollUI)OfficePayrollUI.leave();state.page='office-people';state.renderedPage='office-people';state.navigationGeneration++;document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-people'));tab='recruitment';if(reactTab('recruitment')){pendingRecruitment=id;await render();return;}await render();if(state.page==='office-people'&&tab==='recruitment')await OfficeRecruitmentUI.open(id);}
  async function openEmployeeAdvance(id){if(window.OfficePayrollUI)OfficePayrollUI.leave();state.page='office-people';state.renderedPage='office-people';state.navigationGeneration++;document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-people'));tab='employee_advances';if(reactTab('employee_advances')){pendingAdvance=id;await render();return;}await render();if(state.page==='office-people'&&tab==='employee_advances')await OfficeEmployeeAdvancesUI.open(id);}
  function selectView({group='',tab:next=''}={}){const preferred={employee:'time',payroll:'compensation','people-admin':'employees'};if(next&&labelsMap[next])tab=next;else if(group){const found=peopleGroups.find(x=>x.id===group);if(found)tab=preferred[group]||found.keys[0];}q='';status='';legacy=false;}
  function catalog(roles=state.identity?.roles||[]){const isStaff=profile?!!staff():roles.some(x=>['ADMIN','OPERATOR','REVIEWER'].includes(x));const isAdmin=profile?!!profile.admin:roles.includes('ADMIN');const hidden=new Set([...(isStaff?[]:['recruitment']),...(isAdmin?[]:['accounts'])]);return peopleGroups.map(group=>({id:group.id,label:group.label,hint:group.hint,keys:group.keys.filter(key=>!hidden.has(key)).map(key=>({key,label:labelsMap[key]}))})).filter(group=>group.keys.length);}
  function activeView(){const found=peopleGroups.find(group=>group.keys.includes(tab));return {tab,label:labelsMap[tab]||'',group:found?.id||'',groupLabel:found?.label||''};}
  return {select:selectView,catalog,active:activeView,render,open,scope,openPrivate,openRoster,openAttendance,openTime,openPerformance,openCompensation,openSalarySlips,openPayrollReceipts,openEmployeeAdvance,openEmployee,openRecruitment,leave(){epoch++;current=null;context=null;unmountTabs();if(window.OfficePrivateUI)OfficePrivateUI.leave();if(window.OfficeRosterUI)OfficeRosterUI.leave();if(window.OfficeAttendanceUI)OfficeAttendanceUI.leave();if(window.OfficePerformanceUI)OfficePerformanceUI.leave();if(window.OfficeCompensationUI)OfficeCompensationUI.leave();if(window.OfficeSalarySlipsUI)OfficeSalarySlipsUI.leave();if(window.OfficePayrollReceiptsUI)OfficePayrollReceiptsUI.leave();if(window.OfficeEmployeeAdvancesUI)OfficeEmployeeAdvancesUI.leave();if(window.OfficeEmploymentUI)OfficeEmploymentUI.leave();if(window.OfficeLeaveUI)OfficeLeaveUI.leave();if(window.OfficeRecruitmentUI)OfficeRecruitmentUI.leave();}};
})();
