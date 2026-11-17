'use strict';
window.OfficeRosterUI=(()=>{
  const base='/api/erp/office/people/roster',key=()=>crypto.randomUUID(),ui=()=>OfficeBusinessUI;
  let epoch=0,profile=null,view='calendar',q='',status='',from='',to='',current=null,items=[],context=null,reportCursor='';
  const labels={calendar:'排班日历',shift:'班次',schedule:'周排班',assignment:'员工周排班',override:'单日调班',reports:'历史报告'};
  const actions={edit:'修改',submit:'提交审批',withdraw:'撤回',approve:'核准计划',return:'退回修改',cancel:'取消草稿',revise:'创建更正计划',request_cancel:'申请取消已核准计划',approve_cancel:'核准取消',reject_cancel:'保留原计划'};
  const states={draft:'待完善',pending:'待审批',approved:'已核准',returned:'已退回',cancelled:'已取消',superseded:'已由新计划替代',cancellation_pending:'取消待审批'};
  const dayNames=['周一','周二','周三','周四','周五','周六','周日'];
  const td=(x,n=false)=>ui().td(x,n),table=(h,r)=>ui().table(h,r),val=(f,n)=>f.querySelector('[name="'+n+'"]')?.value||'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const opts=(rows,value='')=>'<option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(String(x.id)===String(value)?'selected':'')+'>'+esc(x.label)+'</option>').join('');
  const select=(label,name,rows,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'>'+opts(rows,value)+'</select></label>';
  const btn=(action,label,extra='')=>'<button type="button" data-roster-office="'+action+'" '+extra+'>'+esc(label)+'</button>';
  const check=(label,name,value)=>'<label class="check-row"><input type="checkbox" name="'+name+'" '+(value?'checked':'')+'>'+esc(label)+'</label>';
  const staff=()=>profile?.operator||profile?.reviewer;
  function scope(dialog=false){const n=epoch,outer=OfficePeopleUI.scope(dialog);return ()=>epoch===n&&outer();}
  const live=c=>c&&c===context&&c.valid()&&c.form?.isConnected;
  function form(type,title,html,data={}){
    epoch++;openDialog(title,'<form id="office-roster-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+html+
      '<label>办理说明<textarea name="reason" minlength="2" maxlength="500" required></textarea></label><label class="check-row"><input type="checkbox" required>我已核对人员、日期和本次安排</label><button type="submit">保存本次办理</button></div></form>','office-people');
    context={type,...data,form:$('#office-roster-form'),csrf:state.csrf,valid:scope(true)};
    dayOffVisibility();
  }
  function dayOffVisibility(){if(!live(context)||!context.form.elements.is_day_off)return;const off=val(context.form,'is_day_off')==='yes';const el=context.form.elements.shift_id;if(el){el.disabled=off;el.closest('label').hidden=off;}}
  async function render(value,parent){
    epoch++;profile=value;current=null;context=null;if(parent&&!parent())return;
    if(!from){const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date());from=today.slice(0,7)+'-01';const [y,m]=today.slice(0,7).split('-').map(Number);to=today.slice(0,7)+'-'+String(new Date(y,m,0).getDate()).padStart(2,'0');}
    const valid=scope(),refreshed=await api('/api/erp/office/people/profile',undefined,{},valid);if(!valid()||!refreshed)return;profile=refreshed;
    const tabs=['calendar',...(staff()?['shift','schedule']:[]),'assignment','override','reports'];
    if(!tabs.includes(view))view='calendar';
    $('#office-people-body').innerHTML='<nav class="business-tabs" aria-label="排班业务">'+tabs.map(x=>btn('tab',labels[x],'data-view="'+x+'" aria-pressed="'+(view===x)+'"')).join('')+'</nav><div id="office-roster-body"></div>';
    $('#page-actions').innerHTML=profile.operator&&['shift','schedule','assignment','override'].includes(view)?btn('new','新建'+labels[view]):view==='calendar'?btn('report','保存Excel与中文报告'):'';
    if(view==='calendar'){
      $('#office-roster-body').innerHTML='<form id="office-roster-search" class="business-form-grid">'+input('开始日期','starts_on',from,'date')+input('结束日期','ends_on',to,'date')+input('员工工号或姓名','q',q,'search','maxlength="160"',false)+'<button type="submit">查询排班</button></form><div id="office-roster-list"><p>正在读取已核准安排…</p></div>';
      const data=await api(base+'/calendar?'+new URLSearchParams({starts_on:from,ends_on:to,q}),undefined,{},valid);if(!valid()||!data)return;
      $('#office-roster-list').innerHTML=table(['员工','日期','安排','时段','标准分钟','原安排'],data.employees.flatMap(x=>x.days.map(d=>{
        const s=d.shift?.data.fields,text=d.source==='outside_employment'?'不在任职期间':d.source==='none'?'未排班':d.holiday?'节假日安排':d.is_day_off?'休息':s?.name||'待核对';
        return '<tr>'+td(x.employee.data.code+' · '+x.employee.data.name)+td(d.work_date)+td(text)+td(s?s.starts_at+' 至 '+s.ends_at+(s.crosses_midnight?'（次日）':''):'—')+td(s?.standard_minutes??'—',true)+
          '<td>'+d.plans.map(p=>btn('open',p.code,'data-kind="'+(d.source==='override'?'override':'assignment')+'" data-id="'+esc(p.id)+'"')).join(' ')+(profile.operator?btn('day','调整这一天','data-employee="'+esc(x.employee.id)+'" data-day="'+d.work_date+'"'):'')+'</td></tr>';
      })));
    }else if(view==='reports'){
      const data=await api(base+'/reports'+(reportCursor?'?'+new URLSearchParams({before:reportCursor}):''),undefined,{},valid);if(!valid()||!data)return;
      $('#office-roster-body').innerHTML=table(['保存日期','计划期间','查看范围','下载'],data.items.map(x=>'<tr>'+td(x.at)+td(x.starts_on+' 至 '+x.ends_on)+td(x.audience==='hr'?'人事办理':'本人安排')+'<td>'+['xlsx','html'].map(f=>'<a href="'+base+'/reports/'+x.id+'/'+f+'">'+(f==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>'))+(data.next?btn('report-next','下一页历史报告','data-id="'+data.next+'"'):'')+(reportCursor?btn('report-first','返回最新报告'):'');
    }else{
      const definitions=['shift','schedule'].includes(view),query=new URLSearchParams({q,...(!definitions?{kind:view,status}:{})});
      $('#office-roster-body').innerHTML='<form id="office-roster-search">'+input(definitions?'编号或名称':'计划编号','q',q,'search','maxlength="160"',false)+(!definitions?select('办理状态','status',Object.entries(states).map(([id,label])=>({id,label})),status,false):'')+'<button type="submit">查询</button></form><div id="office-roster-list"></div>';
      const data=await api(base+(definitions?'/definitions/'+view:'/plans')+'?'+query,undefined,{},valid);if(!valid()||!data)return;items=data.items;
      $('#office-roster-list').innerHTML=definitions?table(['编号','名称','状态','安排','办理'],items.map(r=>'<tr>'+td(r.data.fields.code)+td(r.data.fields.name)+td(r.data.active?'启用':'已停用')+td(view==='shift'?r.data.fields.starts_at+' 至 '+r.data.fields.ends_at+(r.data.fields.crosses_midnight?'（次日）':''):r.data.fields.working_days.map(d=>dayNames[d-1]).join('、')||'整周休息')+'<td>'+btn('definition-open','查看与修改','data-id="'+r.id+'"')+'</td></tr>')):
        table(['编号','员工','安排日期','状态','办理'],items.map(x=>{const r=x.record,d=r.data;return '<tr>'+td(d.fields.code)+td(d.basis.employee.data.name)+td(view==='assignment'?d.fields.starts_on+' 至 '+d.fields.ends_on:d.fields.work_date)+td(states[d.status])+'<td>'+btn('open','查看与办理','data-kind="'+view+'" data-id="'+r.id+'"')+'</td></tr>';}));
    }
  }
  function oldFacts(d){
    const f=d.fields||{},s=d.basis?.schedule?.data.fields||d.basis?.shift?.data.fields;
    const week=d.basis?.schedule?.data.fields.working_days??f.working_days,shift=d.basis?.shift?.data.fields||d.basis?.schedule?.data.shift_snapshot?.data.fields;
    const timing=shift?shift.starts_at+' 至 '+shift.ends_at+(shift.crosses_midnight?'（次日）':'')+'，标准 '+shift.standard_minutes+' 分钟，休息 '+shift.break_minutes+' 分钟':'';
    return Object.entries({每周工作日:week?week.map(x=>dayNames[x-1]).join('、')||'整周休息':undefined,计划班次时段:timing||undefined,编号:f.code,名称:f.name,开始日期:f.starts_on,结束日期:f.ends_on,工作日:f.work_date,开始时间:f.starts_at,结束时间:f.ends_at,班次或周排班:s?.name,状态:states[d.status],安排依据:f.reference}).filter(([,v])=>v!==undefined).map(([k,v])=>k+'：'+v).join('；');
  }
  async function definitionOpen(id){
    epoch++;const valid=scope(),result=await api(base+'/definitions/'+view+'/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!result)return;current={record:result.record,kind:view};profile.operator=result.operator;const r=current.record,d=r.data;
    openDialog(labels[view]+' · '+d.fields.name,'<p>'+esc(oldFacts(d))+'</p><p>'+esc(d.reason||'原登记安排')+'</p><div class="actions">'+(profile.operator?btn('definition-edit','修改')+btn('definition-state',d.active?'停用':'启用','data-action="'+(d.active?'deactivate':'activate')+'"'):'')+'</div>'+
      '<h3>修改历史</h3>'+table(['日期','办理人','说明','修改前'],d.history.map(x=>'<tr>'+td(x.at)+td(x.actor.display_name)+td(x.reason)+td(oldFacts(x.previous))+'</tr>')),'office-people');
  }
  async function open(kind,id){
    epoch++;context=null;const valid=scope(),result=await api(base+'/plans/'+kind+'/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!result)return;current={...result,kind};const r=result.record,d=r.data;
    openDialog(labels[kind]+' · '+d.fields.code,'<p>'+esc(d.basis.employee.data.name)+' · '+esc(states[d.status])+'</p><p>'+esc(oldFacts(d))+'</p>'+
      '<div class="actions">'+result.actions.map(a=>btn('action',actions[a],'data-action="'+a+'"')).join(' ')+(d.replaces_id?btn('open','查看被更正的原计划','data-kind="'+kind+'" data-id="'+d.replaces_id+'"'):'')+(d.replaced_by?btn('open','查看新计划','data-kind="'+kind+'" data-id="'+d.replaced_by+'"'):'')+'</div><h3>办理记录</h3>'+
      table(['日期','办理','办理人','说明','修改前'],d.history.map(x=>'<tr>'+td(x.at)+td(actions[x.action]||'安排变更')+td(x.actor?.display_name||'人事办理')+td(result.staff?x.reason:'')+td(x.previous?oldFacts(x.previous):'')+'</tr>')),'office-people');
  }
  async function definitionForm(row=null){
    const kind=current?.kind&&row?current.kind:view,d=row?.data.fields||{},valid=scope();let shifts=[];
    if(kind==='schedule'){const data=await api(base+'/definitions/shift',undefined,{},valid);if(!valid()||!data)return;shifts=data.items.filter(x=>x.data.active);}
    const html=input('编号','code',d.code||(profile.mode==='production'?'RS-':'TEST-RS-')+key().slice(0,8),'text','maxlength="40"')+input('名称','name',d.name||'','text','minlength="2" maxlength="100"')+
      (kind==='shift'?input('上班时间','starts_at',d.starts_at||'09:00','time')+input('下班时间','ends_at',d.ends_at||'18:00','time')+check('下班在次日','crosses_midnight',d.crosses_midnight)+
        input('休息分钟','break_minutes',d.break_minutes??60,'number','min="0" max="720" step="1"')+input('标准工作分钟','standard_minutes',d.standard_minutes??480,'number','min="1" max="1440" step="1"')+
        input('上班宽限分钟','grace_in_minutes',d.grace_in_minutes??0,'number','min="0" max="180" step="1"')+input('下班宽限分钟','grace_out_minutes',d.grace_out_minutes??0,'number','min="0" max="180" step="1"')+
        check('弹性班次','is_flexible',d.is_flexible)+select('安排时间','timezone',[{id:'UTC+08:00',label:'中国时间（UTC+8）'},{id:'UTC',label:'UTC 时间'}],d.timezone||'UTC+08:00'):
        '<fieldset><legend>每周工作日</legend>'+dayNames.map((label,i)=>'<label class="check-row"><input name="weekday" type="checkbox" value="'+(i+1)+'" '+((d.working_days||[1,2,3,4,5]).includes(i+1)?'checked':'')+'>'+label+'</label>').join('')+'</fieldset>'+
        select('默认班次','shift_id',shifts.map(x=>({id:x.id,label:x.data.fields.code+' · '+x.data.fields.name})),d.shift_id||'',false)+'<p>新安排采用保存时选定的班次；已核准计划继续保留原班次依据。</p>');
    form('definition',row?'修改'+labels[kind]:'新建'+labels[kind],html,{kind,row,shifts});
  }
  async function planForm(kind,row=null,action='',seed={}){
    const valid=scope(),d=row?.data.fields||{};let employees=[];
    const definitions=await api(base+'/definitions/'+(kind==='assignment'?'schedule':'shift'),undefined,{},valid);if(!valid()||!definitions)return;
    try{const response=await api(base+'/employees',undefined,{},valid);if(response)employees=response.items;}catch(e){if(!valid())return;notice('请在表单中输入工号或姓名查询员工。');}
    const list=definitions.items.filter(x=>x.data.active);
    form('plan',(action==='revise'?'更正':row?'修改':'新建')+labels[kind],input('计划编号','code',action==='revise'||!row?(profile.mode==='production'?'RP-':'TEST-RP-')+key().slice(0,8):d.code,'text','maxlength="40"')+
      input('查询员工','employee_search','','search','maxlength="160"',false)+btn('query-employee','查询员工')+
      select('员工','employee_id',employees.map(x=>({id:x.id,label:x.data.code+' · '+x.data.name})),d.employee_id||seed.employee_id||profile.employee?.id||'')+
      (kind==='assignment'?input('开始日期','starts_on',d.starts_on||from,'date')+input('结束日期','ends_on',d.ends_on||to,'date')+
        select('周排班','schedule_id',list.map(x=>({id:x.id,label:x.data.fields.code+' · '+x.data.fields.name})),d.schedule_id||''):
        input('工作日','work_date',d.work_date||seed.work_date||from,'date')+select('本日安排','is_day_off',[{id:'no',label:'工作日'},{id:'yes',label:'休息日'}],d.is_day_off?'yes':'no')+
        check('公司已明确为节假日安排','holiday',d.holiday)+select('班次','shift_id',list.map(x=>({id:x.id,label:x.data.fields.code+' · '+x.data.fields.name})),d.shift_id||''))+
      input('安排依据编号','reference',d.reference||'','text','minlength="2" maxlength="200"')+
      (action==='revise'?'<p>新计划核准后取代原计划的全部日期范围，原计划和历史继续保留。仅调整一天可另建单日调班。</p>':''),
      {kind,row,action,employees,definitions:list});
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-roster-office]');if(!b||b.disabled||state.page!=='office-people')return;event.preventDefault();
    (async()=>{
      const a=b.dataset.rosterOffice;
      if(a==='tab'){view=b.dataset.view;q='';status='';reportCursor='';await render(profile);}
      else if(a==='report-next'){reportCursor=b.dataset.id;await render(profile);}
      else if(a==='report-first'){reportCursor='';await render(profile);}
      else if(a==='new'){if(['shift','schedule'].includes(view))await definitionForm();else await planForm(view);}
      else if(a==='definition-open')await definitionOpen(b.dataset.id);
      else if(a==='definition-edit')await definitionForm(current.record);
      else if(a==='definition-state')form('definition-state',b.textContent+'本安排','<p>保留原配置和历史；已核准的员工计划继续采用原依据。</p>',{kind:current.kind,row:current.record,action:b.dataset.action});
      else if(a==='open')await open(b.dataset.kind,b.dataset.id);
      else if(a==='day')await planForm('override',null,'',{employee_id:b.dataset.employee,work_date:b.dataset.day});
      else if(a==='action'){if(['edit','revise'].includes(b.dataset.action))await planForm(current.kind,current.record,b.dataset.action);else form('action',actions[b.dataset.action],'<p>'+esc(current.record.data.fields.code)+' · '+esc(actions[b.dataset.action])+'</p>',{kind:current.kind,row:current.record,action:b.dataset.action});}
      else if(a==='report')form('report','保存排班计划报告','<p>'+esc(from+' 至 '+to)+' · '+esc(q||'当前全部可见员工')+'</p>',{query:{starts_on:from,ends_on:to,q}});
      else if(a==='query-employee'&&live(context)&&!context.form._saving){
        const c=context,f=c.form;f.elements.employee_id.innerHTML=opts([]);c.employees=[];
        const result=await api(base+'/employees?'+new URLSearchParams({q:val(f,'employee_search')}),undefined,{},c.valid);if(live(c)&&result){c.employees=result.items;f.elements.employee_id.innerHTML=opts(result.items.map(x=>({id:x.id,label:x.data.code+' · '+x.data.name})));f.dataset.key=key();}
      }
    })().catch(e=>notice(e.message,true));
  });
  for(const name of ['input','change'])document.addEventListener(name,event=>{if(event.target.closest('#office-roster-form')&&live(context)&&!context.form._saving){context.form.dataset.key=key();dayOffVisibility();}});
  document.addEventListener('submit',event=>{
    const f=event.target;if(state.page!=='office-people'||!['office-roster-form','office-roster-search'].includes(f.id))return;event.preventDefault();
    (async()=>{
      if(f.id==='office-roster-search'){q=val(f,'q').trim();status=val(f,'status');if(view==='calendar'){from=val(f,'starts_on');to=val(f,'ends_on');}await render(profile);return;}
      const c=context;if(!live(c)||f._saving)return;
      let fields={},path='',version=c.row?.version||0;
      if(c.type==='definition'){
        fields={code:val(f,'code'),name:val(f,'name')};
        if(c.kind==='shift')Object.assign(fields,Object.fromEntries(['starts_at','ends_at','timezone'].map(k=>[k,val(f,k)])),Object.fromEntries(['break_minutes','standard_minutes','grace_in_minutes','grace_out_minutes'].map(k=>[k,Number(val(f,k))])),{crosses_midnight:f.elements.crosses_midnight.checked,is_flexible:f.elements.is_flexible.checked});
        else{const shift=c.shifts.find(x=>x.id===val(f,'shift_id'));Object.assign(fields,{working_days:[...f.querySelectorAll('[name="weekday"]:checked')].map(x=>Number(x.value)),shift_id:shift?.id||null,shift_version:shift?.version||null});}
        path='/definitions/'+c.kind+(c.row?'/'+c.row.id+'/actions/edit':'');
      }else if(c.type==='definition-state')path='/definitions/'+c.kind+'/'+c.row.id+'/actions/'+c.action;
      else if(c.type==='plan'){
        const employee=c.employees.find(x=>x.id===val(f,'employee_id'));if(!employee)throw Error('请先查询并选择当前员工。');
        fields={code:val(f,'code'),employee_id:employee.id,employee_version:employee.version,reference:val(f,'reference')};
        if(c.kind==='assignment'){const selected=c.definitions.find(x=>x.id===val(f,'schedule_id'));if(!selected)throw Error('请选择当前启用的周排班。');Object.assign(fields,{starts_on:val(f,'starts_on'),ends_on:val(f,'ends_on'),schedule_id:selected.id,schedule_version:selected.version});}
        else{const off=val(f,'is_day_off')==='yes',selected=c.definitions.find(x=>x.id===val(f,'shift_id'));if(!off&&!selected)throw Error('工作日请选择当前班次。');Object.assign(fields,{work_date:val(f,'work_date'),is_day_off:off,holiday:f.elements.holiday.checked,shift_id:off?null:selected.id,shift_version:off?null:selected.version});}
        path='/plans/'+c.kind+(c.row?'/'+c.row.id+'/actions/'+(c.action||'edit'):'');
      }else if(c.type==='action')path='/plans/'+c.kind+'/'+c.row.id+'/actions/'+c.action;
      else if(c.type==='report'){path='/reports';fields=c.query;}
      const body={key:f.dataset.key,version,reason:val(f,'reason'),fields},frozen=[...f.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);f._saving=true;frozen.forEach(([x])=>x.disabled=true);
      try{
        const result=await api(base+path,body,{},c.valid);if(!live(c)||!result)return;
        $('#detail').close();notice('本次安排已保存，原记录和历史继续保留。');
        if(c.type==='report'){view='reports';reportCursor='';await render(profile);}
        else if(['plan','action'].includes(c.type))await open(c.kind,result.id);
        else await render(profile);
      }finally{f._saving=false;frozen.forEach(([x,disabled])=>{if(x.isConnected)x.disabled=disabled;});}
    })().catch(e=>notice(e.message,true));
  });
  return {render,open,leave(){epoch++;current=null;context=null;items=[];profile=null;}};
})();
