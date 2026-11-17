'use strict';
window.OfficeAttendanceUI=(()=>{
  const base='/api/erp/office/people/attendance',ui=()=>OfficeBusinessUI,key=()=>crypto.randomUUID();
  let epoch=0,profile=null,current=null,context=null,from='',to='',q='',status='',view='days',cursor='';
  const states={draft:'待核对',pending:'待独立审批',returned:'已退回',approved:'已核准'};
  const types={CLOCK_IN:'上班',CLOCK_OUT:'下班',BREAK_START:'开始休息',BREAK_END:'结束休息'};
  const actions={clock:'本人当前打卡',manual:'凭依据补录',edit:'核对本日事实',submit:'提交独立审批',withdraw:'撤回修改',approve:'核准本日结果',return:'退回核对',reopen:'创建更正',upload:'补充依据'};
  const dayStates={present:'已配对出勤',late:'迟到',early_leave:'早退',late_and_early:'迟到与早退',short_hours:'时长短缺',not_started:'缺少打卡',unassigned:'未分配排班',open:'尚有未结束时段',incomplete:'打卡异常',holiday:'节假日',day_off:'休息日',holiday_worked:'节假日有出勤',day_off_worked:'休息日有出勤',on_leave:'全天请假',confirmed_absence:'已凭证确认缺勤',unverifiable:'无法确认',not_applicable:'不适用'};
  const problems={simultaneous_events:'同一时刻存在多条事件',duplicate_clock_in:'上班打卡重复',invalid_break_start:'休息开始顺序异常',orphan_break_end:'休息结束缺少开始',invalid_break_duration:'休息时段异常',unclosed_break:'休息尚未结束',orphan_clock_out:'下班缺少上班',invalid_session_duration:'工作时段异常',unknown_punch_type:'打卡类型待核对',missing_clock_out:'缺少下班',open_session:'本段尚未下班',missing_clock_in:'缺少上班',break_exceeds_sessions:'扣除休息超出工作时段',leave_work_overlap:'请假与出勤重叠',unassigned_shift:'缺少适用排班',missing_punches:'缺少原始打卡',unclassified_raw_punches:'本日原始打卡尚未逐条归类',timezone_mismatch:'工作日与排班时区不一致',work_day_not_closed:'本工作日尚未结束',absence_proof_required:'缺勤结论缺少原件依据',absence_non_working_day:'休息或节假日不能直接登记为缺勤',shortfall_explanation_required:'请说明时长短缺依据'};
  const td=(x,n=false)=>ui().td(x??'—',n),table=(h,r)=>ui().table(h,r),val=(f,n)=>f.querySelector('[name="'+n+'"]')?.value||'';
  const btn=(a,t,x='')=>'<button type="button" data-attendance="'+a+'" '+x+'>'+esc(t)+'</button>';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" value="'+esc(value)+'" type="'+type+'" '+extra+' '+(required?'required':'')+'></label>';
  const select=(label,name,rows,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(String(x.id)===String(value)?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const local=(value,tz)=>value?new Intl.DateTimeFormat('sv-SE',{timeZone:tz==='UTC'?'UTC':'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}).format(new Date(value)).replace(' ','T'):'';
  const aware=(value,tz)=>value?value+(tz==='UTC'?'Z':'+08:00'):null;
  function scope(dialog=false){const n=epoch,outer=OfficePeopleUI.scope(dialog);return ()=>n===epoch&&outer();}
  const live=c=>c&&c===context&&c.valid()&&c.form?.isConnected;
  function form(type,title,html,data={}){
    epoch++;context=null;openDialog(title,'<form id="office-attendance-form" data-key="'+key()+'"><div class="business-form-grid">'+html+
      '<label>办理说明<textarea name="reason" minlength="2" maxlength="500" required></textarea></label><label class="check-row"><input type="checkbox" required>已对照原始记录核对，本次办理保留旧版本</label><button type="submit">保存本次办理</button></div></form>','office-people');
    context={type,...data,form:$('#office-attendance-form'),csrf:state.csrf,valid:scope(true)};
  }
  async function render(value,parent){
    epoch++;profile=value;current=null;context=null;if(parent&&!parent())return;const valid=scope();
    if(!from){const day=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date());from=day.slice(0,7)+'-01';to=day;}
    const p=await api('/api/erp/office/people/profile',undefined,{},valid);if(!valid()||!p)return;profile=p;
    $('#office-people-body').innerHTML='<nav class="business-tabs" aria-label="日考勤">'+btn('days','日考勤核对')+btn('reports','历史报告')+'</nav><div id="office-attendance-body"></div>';
    $('#page-actions').innerHTML=view==='days'?btn('new','登记考勤日')+btn('report','保存Excel与中文报告'):'';
    if(view==='reports'){
      const data=await api(base+'/reports'+(cursor?'?'+new URLSearchParams({before:cursor}):''),undefined,{},valid);if(!valid()||!data)return;
      $('#office-attendance-body').innerHTML=table(['保存时间','日期范围','查看范围','下载'],data.items.map(x=>'<tr>'+td(x.at)+td(x.filter.starts_on+' 至 '+x.filter.ends_on)+td(x.audience==='hr'?'人事办理':'本人记录')+'<td>'+['xlsx','html'].map(f=>'<a href="'+base+'/reports/'+x.id+'/'+f+'">'+(f==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>'))+(data.next?btn('next','下一页历史报告','data-id="'+data.next+'"'):'')+(cursor?btn('first','返回最新报告'):'');return;
    }
    $('#office-attendance-body').innerHTML='<form id="office-attendance-search" class="business-form-grid">'+input('开始工作日','starts_on',from,'date')+input('结束工作日','ends_on',to,'date')+input('员工工号或姓名','q',q,'search','maxlength="160"',false)+select('核对状态','status',Object.entries(states).map(([id,label])=>({id,label})),status,false)+'<button type="submit">查询</button></form><p>未登记的日期不会推定为出勤或旷工；时长不直接换算工资。跨夜打卡按工作日归属核对。</p><div id="office-attendance-list"></div>';
    const data=await api(base+'?'+new URLSearchParams({starts_on:from,ends_on:to,q,status}),undefined,{},valid);if(!valid()||!data)return;
    $('#office-attendance-list').innerHTML=table(['员工','工作日','核对状态','出勤事实','工作分钟','需处理','办理'],data.items.map(x=>'<tr>'+td(x.employee.data.code+' · '+x.employee.data.name)+td(x.work_date)+td(states[x.status])+td(dayStates[x.metrics?.status]||'依据待核对')+td(x.metrics?.worked_minutes,true)+td(x.source_error||x.metrics?.issues.map(p=>problems[p]||p).join('；')||(x.needs_recheck?'尚未核准或更正待重核':'当前依据与核准一致'))+'<td>'+btn('open','查看与核对','data-id="'+x.id+'"')+'</td></tr>'));
  }
  async function open(id){
    epoch++;context=null;const valid=scope(),data=await api(base+'/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!data)return;current=data;
    const r=data.record,d=r.data,a=data.assessment,m=a.metrics,old=d.approved,tz=d.timezone;
    openDialog('日考勤 · '+data.employee.data.name+' · '+d.work_date,'<p>'+esc(states[d.status])+' · '+esc(tz)+'</p><div class="actions">'+data.actions.map(x=>btn('action',actions[x],'data-action="'+x+'"')).join(' ')+'</div>'+
      '<h3>本次核对</h3>'+(m?table(['项目','结果'],Object.entries({'出勤事实':dayStates[m.status]||m.status,'工作分钟':m.worked_minutes,'迟到分钟':m.late_minutes,'早退分钟':m.early_leave_minutes,'短缺秒':m.short_seconds,'候选加班秒':m.candidate_overtime_seconds,'显式休息秒':m.explicit_break_seconds,'按班次扣除休息秒':m.configured_break_seconds,'分段间隔秒':m.inter_session_gap_seconds,'需核对':m.issues.map(x=>problems[x]||x).join('；')||'当前无未处理项'}).map(([k,v])=>'<tr>'+td(k)+td(v)+'</tr>')):'<p>'+esc(a.source_error||'原始依据待核对')+'</p>')+
      '<p>'+esc(a.needs_recheck?'本次结果尚未生效或需重新核对；旧核准结果继续保留。':'当前已核准且依据一致。')+'</p>'+(old?'<h3>保留的核准结果</h3><p>'+esc('版本 '+old.version+' · '+old.at+' · 工作 '+(old.metrics.worked_minutes??'不适用')+' 分钟')+'</p>':'')+
      basisView(a.basis)+'<h3>本日与相邻跨夜原始记录</h3>'+table(['本地时间','类型','来源与依据','原始ID','本次归类'],data.punches.map(p=>'<tr>'+td(local(p.occurred_at,tz))+td(types[p.type])+'<td>'+esc(p.source==='account_clock'?'本人账号当前打卡':'凭原件补录')+(p.original_id?' · <a href="'+base+'/'+p.capture_day_id+'/originals/'+p.original_id+'">原件</a>':'')+(p.capture_day_id!==r.id?btn('open','原工作日','data-id="'+p.capture_day_id+'"'):'')+'</td>'+td(p.id)+td(d.proposal.selected_ids.includes(p.id)?'选用':d.proposal.exclusions.some(x=>x.punch_id===p.id)?'排除':p.capture_day_id===r.id?'待归类':'附近记录，未选用')+'</tr>'))+
      '<h3>本日依据原件</h3><ul>'+data.originals.map(x=>'<li>'+(x.error?esc(x.error):'<a href="'+base+'/'+r.id+'/originals/'+x.id+'">'+esc(x.filename)+'</a>')+'</li>').join('')+'</ul><h3>处理轨迹与原版本</h3>'+table(['日期','办理','办理人','说明','原版本'],d.history.map(h=>'<tr>'+td(h.at)+td(actions[h.action]||'补充考勤依据')+td(h.actor?.display_name||'人事办理')+td(data.staff?h.reason:'')+'<td>'+esc(h.previous_version)+(h.previous?'<details><summary>查看修改前事实</summary><p>'+esc('结论：'+(dayStates[h.previous.proposal?.disposition]||h.previous.proposal?.disposition||'原核对')+'；选用打卡 '+(h.previous.proposal?.selected_ids.length||0)+' 条；保留核准版本 '+(h.previous.approved?.version||'尚未核准')+'；核准工作分钟 '+(h.previous.approved?.metrics.worked_minutes??'不适用'))+'</p></details>':'')+'</td></tr>')),'office-people');
  }
  function basisView(basis){
    if(!basis)return '';const d=basis.roster,f=d.shift?.data.fields;
    const rows=d.plans.map(x=>'<tr>'+td(x.code)+td(x.version)+'<td>'+btn('roster-source','查看原计划','data-kind="'+(d.source==='override'?'override':'assignment')+'" data-id="'+x.id+'"')+'</td></tr>');
    rows.push(...basis.leave_links.concat(basis.extra_time).map(x=>'<tr>'+td(x.code)+td(x.days?x.days+' 天 / 实际 '+x.actual_quantity+' 天':x.category==='overtime'?x.actual_quantity+' 小时':'考勤更正')+'<td>'+btn('time-source','查看原人事事项','data-id="'+x.time_request_id+'"')+'</td></tr>'));
    return '<h3>当日排班与关联人事事项</h3><p>'+esc(d.source==='outside_employment'?'不在已登记任职期间':d.source==='none'?'未分配适用排班':d.holiday?'节假日安排':d.is_day_off?'休息日':f?.name||'待核对')+(f?' · '+esc(f.starts_at+' 至 '+f.ends_at+(f.crosses_midnight?'（次日）':'')+' · 标准 '+f.standard_minutes+' 分钟'):'')+'</p>'+table(['依据','采用版本或实际份额','原记录'],rows);
  }
  async function createForm(){
    const rows=profile.employee?[{id:profile.employee.id,label:profile.employee.data.code+' · '+profile.employee.data.name}]:[];
    form('new','登记考勤日',input('员工工号或姓名','employee_search','','search','maxlength="160"',false)+btn('query-employee','查询可办理员工')+select('员工','employee_id',rows,profile.employee?.id||'')+input('工作日','work_date',to,'date')+select('工作日时区','timezone',[{id:'UTC+08:00',label:'中国标准时间 UTC+08:00'},{id:'UTC',label:'UTC'}],'UTC+08:00'));
  }
  function leaveRow(source={},sources=[]){
    return '<fieldset data-attendance-leave><legend>本日实际请假份额</legend>'+select('已登记实际请假','time_request_id',sources.filter(x=>x.category==='leave').map(x=>({id:x.time_request_id,label:x.code+' · 实际 '+x.actual_quantity+' 天'})),source.time_request_id||'')+input('本日份额（天）','days',source.days||'0.5','number','min="0.01" max="1" step="0.01"')+input('实际开始（不足一天必填）','starts_at',local(source.starts_at,current.record.data.timezone),'datetime-local','step="1"',false)+input('实际结束（不足一天必填）','ends_at',local(source.ends_at,current.record.data.timezone),'datetime-local','step="1"',false)+btn('remove-leave','移除此关联')+'</fieldset>';
  }
  async function editForm(){
    const pinned=current,valid=scope(true),sources=await api(base+'/'+pinned.record.id+'/time-sources',undefined,{},valid);if(!valid()||!sources)return;
    const p=pinned.record.data.proposal;
    form('edit','核对原始事实与关联',table(['选用','原始记录','未选用原因'],pinned.punches.map(x=>{
      const reason=p.exclusions.find(z=>z.punch_id===x.id)?.reason||'';
      return '<tr data-punch="'+x.id+'" data-captured="'+(x.capture_day_id===pinned.record.id)+'"><td><input type="checkbox" name="selected" aria-label="选用该打卡" '+(p.selected_ids.includes(x.id)?'checked':'')+'></td>'+td(local(x.occurred_at,pinned.record.data.timezone)+' · '+types[x.type])+'<td><input name="exclusion" maxlength="300" aria-label="排除原因" value="'+esc(reason)+'"></td></tr>';
    }))+select('休息扣除依据','break_mode',[{id:'recorded_only',label:'仅扣除明确记录的休息'},{id:'recorded_or_shift',label:'单段且无休息记录时，按班次扣除休息'}],p.break_mode)+select('本日结论','disposition',[{id:'normal',label:'正常核对原始事实'},{id:'confirmed_absence',label:'凭原件确认缺勤'},{id:'unverifiable',label:'无法确认，不作为工资时长'},{id:'not_applicable',label:'不适用，不作为工资时长'}],p.disposition)+select('确认缺勤的依据原件','absence_original_id',pinned.originals.filter(x=>!x.error).map(x=>({id:x.id,label:x.filename})),p.absence_original_id||'',false)+input('短缺或异常结论依据','shortfall_reason',p.shortfall_reason,'text','maxlength="500"',false)+
      '<div id="attendance-leave-links">'+p.leave_links.map(x=>leaveRow(x,sources.items)).join('')+'</div>'+btn('add-leave','关联实际请假')+'<fieldset><legend>实际加班与考勤更正参考（不直接计算加班费）</legend>'+sources.items.filter(x=>x.category!=='leave').map(x=>'<label class="check-row"><input type="checkbox" name="extra" value="'+x.time_request_id+'" '+(p.extra_time_ids.includes(x.time_request_id)?'checked':'')+'>'+esc(x.code+' · '+(x.category==='overtime'?'实际加班 '+x.actual_quantity+' 小时':'考勤更正'))+'</label>').join('')+'</fieldset>'+((sources.blocked||[]).length?'<p>以下实际事项待重新核对，暂不可选择：</p><ul>'+sources.blocked.map(x=>'<li>'+esc(x.time_request_id+' · '+x.reason)+'</li>').join('')+'</ul>':''),{row:pinned.record,punches:pinned.punches,sources:sources.items});
  }
  async function action(name){
    if(name==='edit'){await editForm();return;}
    const r=current.record;
    if(name==='clock')form(name,actions[name],select('打卡类型','type',Object.entries(types).map(([id,label])=>({id,label})),'CLOCK_IN')+'<p>以本次提交到达服务器的时间登记，归入当前工作日。</p>',{row:r});
    else if(name==='manual')form(name,actions[name],select('打卡类型','type',Object.entries(types).map(([id,label])=>({id,label})),'CLOCK_IN')+input('原始时刻','occurred_at','','datetime-local','step="1"')+select('原件依据','original_id',current.originals.filter(x=>!x.error).map(x=>({id:x.id,label:x.filename})))+input('原件定位或补录依据','source_ref','','text','maxlength="200"'),{row:r});
    else if(name==='upload')form(name,actions[name],input('考勤依据','file','','file','accept=".pdf,.png,.jpg,.jpeg,.txt,.docx"')+'<p>支持 PDF、图片、文字和 Word，单文件不超过八兆。上传的依据供本员工与当前人事岗位核对。</p>',{row:r});
    else form(name,actions[name],'<p>'+esc(current.employee.data.name+' · '+r.data.work_date)+'。本次办理保留原核准结果和全部历史。</p>',{row:r});
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-attendance]');if(!b||b.disabled||state.page!=='office-people')return;event.preventDefault();
    (async()=>{const a=b.dataset.attendance;
      if(['days','reports','next','first'].includes(a)){view=a==='days'?'days':'reports';cursor=a==='next'?b.dataset.id:'';await render(profile);}
      else if(a==='new')await createForm();else if(a==='open')await open(b.dataset.id);else if(a==='action')await action(b.dataset.action);
      else if(a==='roster-source')await OfficePeopleUI.openRoster(b.dataset.kind,b.dataset.id);
      else if(a==='time-source')await OfficePeopleUI.openTime(b.dataset.id);
      else if(a==='add-leave'&&live(context)&&!context.form._saving){$('#attendance-leave-links').insertAdjacentHTML('beforeend',leaveRow({},context.sources));context.form.dataset.key=key();}
      else if(a==='remove-leave'&&live(context)&&!context.form._saving){b.closest('[data-attendance-leave]').remove();context.form.dataset.key=key();}
      else if(a==='query-employee'&&live(context)&&!context.form._saving){
        const c=context,term=val(c.form,'employee_search');c.form.elements.employee_id.innerHTML='<option value="">请选择</option>';
        const data=await api('/api/erp/office/people/roster/employees?'+new URLSearchParams({q:term}),undefined,{},c.valid);
        if(live(c)&&data&&val(c.form,'employee_search')===term){c.form.elements.employee_id.innerHTML='<option value="">请选择</option>'+data.items.map(x=>'<option value="'+x.id+'">'+esc(x.data.code+' · '+x.data.name)+'</option>').join('');c.form.dataset.key=key();}
      }
      else if(a==='report')form('report','保存日考勤核对报告','<p>'+esc(from+' 至 '+to)+'，保存当前筛选的独立快照；历史报告继续保留。</p>',{query:{starts_on:from,ends_on:to,q,status}});
    })().catch(e=>notice(e.message,true));
  });
  for(const name of ['input','change'])document.addEventListener(name,event=>{if(event.target.closest('#office-attendance-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('submit',event=>{
    const f=event.target;if(state.page!=='office-people'||!['office-attendance-form','office-attendance-search'].includes(f.id))return;event.preventDefault();
    (async()=>{
      if(f.id==='office-attendance-search'){from=val(f,'starts_on');to=val(f,'ends_on');q=val(f,'q');status=val(f,'status');await render(profile);return;}
      const c=context;if(!live(c)||f._saving)return;let fields={},path='',version=c.row?.version||0;
      if(c.type==='new')fields={employee_id:val(f,'employee_id'),work_date:val(f,'work_date'),timezone:val(f,'timezone')};
      else if(c.type==='report'){path='/reports';fields=c.query;}
      else if(c.type==='clock')fields={type:val(f,'type')};
      else if(c.type==='manual')fields={type:val(f,'type'),occurred_at:aware(val(f,'occurred_at'),c.row.data.timezone),original_id:val(f,'original_id'),source_ref:val(f,'source_ref')};
      else if(c.type==='edit'){
        const selected_ids=[],exclusions=[];
        f.querySelectorAll('[data-punch]').forEach(row=>{const selected=row.querySelector('[name="selected"]').checked,reason=row.querySelector('[name="exclusion"]').value.trim();if(selected){if(reason)throw Error('选用的打卡请清空排除原因。');selected_ids.push(row.dataset.punch);}else if(reason)exclusions.push({punch_id:row.dataset.punch,reason});else if(row.dataset.captured==='true')throw Error('本日每条未选用打卡都须填写排除原因。');});
        fields={selected_ids,exclusions,break_mode:val(f,'break_mode'),disposition:val(f,'disposition'),absence_original_id:val(f,'absence_original_id')||null,shortfall_reason:val(f,'shortfall_reason'),
          leave_links:[...f.querySelectorAll('[data-attendance-leave]')].map(x=>({time_request_id:val(x,'time_request_id'),days:val(x,'days'),starts_at:aware(val(x,'starts_at'),c.row.data.timezone),ends_at:aware(val(x,'ends_at'),c.row.data.timezone)})),extra_time_ids:[...f.querySelectorAll('[name="extra"]:checked')].map(x=>x.value)};
      }
      if(!['new','report'].includes(c.type))path='/'+c.row.id+'/actions/'+c.type;
      const body={key:f.dataset.key,version,fields,reason:val(f,'reason')},file=c.type==='upload'?f.querySelector('[name="file"]').files[0]:null;
      if(c.type==='upload'&&(!file||file.size>8*1024*1024))throw Error('请选择不超过八兆的本日依据文件。');
      const frozen=[...f.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);f._saving=true;frozen.forEach(([x])=>x.disabled=true);
      try{
        let result;
        if(c.type==='upload'){
          const response=await fetch(base+'/'+c.row.id+'/originals',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':c.csrf,'X-Command-Key':body.key,'X-Record-Version':String(version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(body.reason)},body:file});
          if(!live(c))return;result=await response.json();if(!live(c))return;if(!response.ok)throw Error(result.detail||'上传未完成，请重新核对。');
        }else result=await api(base+path,body,{},c.valid);
        if(!live(c)||!result)return;context=null;$('#detail').close();notice('本次考勤办理已保存，原始事实和旧版本继续保留。');
        if(c.type==='report'){view='reports';cursor='';await render(profile);}else await open(result.id);
      }finally{f._saving=false;frozen.forEach(([x,disabled])=>{if(x.isConnected)x.disabled=disabled;});}
    })().catch(e=>notice(e.message,true));
  });
  return {render,open,leave(){epoch++;profile=null;current=null;context=null;}};
})();
