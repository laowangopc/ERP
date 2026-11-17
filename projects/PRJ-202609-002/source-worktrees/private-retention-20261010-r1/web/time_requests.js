'use strict';
const TimeRequestUI=(()=>{
  const root='/api/people/time-requests';
  const s={row:null,employees:[],check:null,generation:0};
  const categories={leave:'请假',overtime:'加班',attendance_correction:'考勤更正'};
  const states={requested:'待登记审核结果',approved:'已批准，待记录实际结果',rejected:'未批准',recorded:'实际结果已记录',cancelled:'已取消'};
  const actions={requested:'已登记申请',approved:'已登记批准',rejected:'已登记不批准',recorded:'已登记实际结果','actual.corrected':'已更正实际结果',cancelled:'已取消',reopened:'已重新打开','policies.updated':'已核对制度关联','material.compared':'已核对实际材料','policy.reviewed':'已重新核对既有结果','original.upload':'已保存原件'};
  const button=(label,action,id='')=>`<button type="button" data-time-request="${action}"${id?` data-id="${esc(id)}"`:''}>${esc(label)}</button>`;
  const field=(label,name,value='',type='text',extra='')=>`<label>${esc(label)}<input name="${name}" type="${type}" value="${esc(value)}" ${extra}></label>`;
  const footer=label=>`<div class="form-footer"><button class="primary">${esc(label)}</button></div>`;
  async function list(){
    const [rows,employees]=await Promise.all([api(root),api('/api/people/records')]);
    s.employees=employees;
    const names=Object.fromEntries(employees.map(row=>[row.id,row.data.name]));
    const active=employees.filter(row=>row.data.status==='active');
    const summaries=active.map(row=>`<span class="record"><span class="record-main"><strong>${esc(row.data.name)}</strong><span class="small muted">${esc(row.data.code)}</span></span>${button('年度摘要 / 重叠','summary',row.id)}</span>`).join('')||'<p class="muted">当前没有在职员工可汇总。</p>';
    const records=rows.map(row=>`<div class="record"><div class="record-main"><p class="record-title">${esc(names[row.data.employee_id]||'员工记录待核对')} · ${esc(categories[row.data.category])}</p><p class="small muted">${esc(row.data.code)} · ${esc(states[row.data.status]||'待核对')} · ${esc(row.data.starts_on)}${row.data.ends_on!==row.data.starts_on?' — '+esc(row.data.ends_on):''}</p></div><button type="button" data-time-request="open" data-id="${esc(row.id)}">查看办理</button></div>`).join('')||'<p class="muted">还没有此类事项。请先确认员工在职，再登记申请。</p>';
    openDialog('考勤、请假与加班',`<p>登记申请、人工审核和实际结果。这里只保存办理事实，不计算法定假额、考勤工资或加班费。</p><p class="small muted">不要在说明中填写病情、证件或薪酬资料；没有员工本人入口，也不会自动通知员工。</p><div class="actions">${button('登记请假申请','new-leave')}${button('登记加班申请','new-overtime')}${button('登记考勤更正','new-attendance_correction')}${button('请假额度','balances')}</div><section class="section-gap"><h3>年度事实摘要</h3><p class="small muted">摘要只统计已登记事项，并提示同一员工日期可能重叠；法定假额、排班和工资影响仍需人工核对。</p><div class="section-gap">${summaries}</div></section><div class="section-gap"><h3>事项登记</h3>${records}</div>`);
  }
  async function summary(id){
    const year=new Date().getFullYear();
    const [data,conflicts]=await Promise.all([api(root+'/summary/'+id+'/'+year),api(root+'/conflicts/'+id)]);
    const employee=s.employees.find(item=>item.id===id);
    const leave=data.leave||{},overtime=data.overtime||{};
    const conflictRows=(conflicts.conflicts||[]).map(item=>`<li>${esc(item.overlap_start)} — ${esc(item.overlap_end)}：${esc(item.left?.code||'事项')} / ${esc(item.right?.code||'事项')}（${esc(item.message||'需人工核对')}）</li>`).join('')||'<li>当前没有发现登记日期重叠。</li>';
    openDialog((employee?.data.name||'员工记录待核对')+' · '+year+' 年度摘要',`<p class="small muted">这是只读的人事事实登记摘要，不是法定假额、排班、考勤机或工资结算。</p><div class="field-grid"><p><strong>请假申请</strong><br>${esc(leave.requested_days||'0.00')} 天</p><p><strong>请假已批准</strong><br>${esc(leave.approved_days||'0.00')} 天</p><p><strong>请假已记录实际</strong><br>${esc(leave.recorded_days||'0.00')} 天</p><p><strong>加班申请</strong><br>${esc(overtime.requested_hours||'0.00')} 小时</p><p><strong>加班已批准</strong><br>${esc(overtime.approved_hours||'0.00')} 小时</p><p><strong>加班已记录实际</strong><br>${esc(overtime.recorded_hours||'0.00')} 小时</p></div><p>考勤更正：${esc(data.attendance_correction_count||0)} 条；日期可能重叠：${esc(data.potential_overlap_count||0)} 处。</p><section class="section-gap"><h3>需要人工确认的重叠</h3><ul>${conflictRows}</ul></section><div class="actions">${button('返回事项列表','list')}</div>`);
  }
  async function open(id){
    const generation=++s.generation,context=await api(root+'/'+id+'/materials'),row=context.record,d=row.data;
    const employee=s.employees.find(item=>item.id===d.employee_id)||await api('/api/people/records').then(rows=>rows.find(item=>item.id===d.employee_id));
    if(generation!==s.generation)return;s.row=row;s.check=context.policy_check;
    const cancellation=d.history?.slice().reverse().find(event=>event.action==='cancelled');
    const canReopen=d.status==='cancelled'&&['requested','approved'].includes(cancellation?.previous_status);
    const controls=d.status==='requested'&&(!s.check||s.check.can_decide)?button('登记批准','approved')+button('登记不批准','rejected'):
      d.status==='approved'&&(!s.check||s.check.can_record_actual)?button('登记实际结果','actual'):
      d.status==='recorded'&&(!s.check||s.check.can_record_actual)?button('更正实际结果','actual-correction'):'';
    const quantityText=d.category==='attendance_correction'?'':` · 申请 ${esc(d.quantity)} ${d.unit==='days'?'天':'小时'}${d.actual_quantity!=null?' · 实际 '+esc(d.actual_quantity)+' '+(d.unit==='days'?'天':'小时'):''}`;
    openDialog((employee?.data.name||'员工记录待核对')+' · '+categories[d.category],`<section class="wf-case-intro"><p class="eyebrow">${esc(d.code)} · ${esc(states[d.status]||'待核对')}</p><h3>${esc(categories[d.category])}</h3><p>${esc(d.starts_on)}${d.ends_on!==d.starts_on?' — '+esc(d.ends_on):''}${quantityText}</p></section><div class="actions">${controls}${canReopen?button('重新打开此事项','reopen'):''}${['requested','approved'].includes(d.status)?button('取消此事项','cancel'):''}${button('查看员工','employee')}${button('返回事项列表','list')}</div><p class="small muted section-gap">批准只是人工结果记录；实际发生须另行核对。这里不计算假额或工资，也不自动发通知。</p>${TimePolicyUI.panel(context)}<section class="section-gap"><h3>办理经过</h3><ol class="wf-timeline">${d.history.map(event=>`<li><strong>${esc(actions[event.action]||'已办理')}</strong><p class="small muted">${esc(event.on||event.at||'')} · ${esc(event.actor||'本人')}</p><p>${esc(event.note||event.reason||'原件和历史已保留。')}</p>${event.reference?`<p class="small">依据参考：${esc(event.reference)}</p>`:''}${event.actual_quantity!=null?`<p class="small">实际数量：${esc(event.actual_quantity)} ${d.unit==='days'?'天':d.unit==='hours'?'小时':''}</p>`:''}${event.restored_status?`<p class="small">恢复为：${esc(states[event.restored_status]||event.restored_status)}</p>`:''}</li>`).join('')}</ol></section>`);
  }
  function form(action){
    if(action.startsWith('new-')){
      const category=action.slice(4),active=s.employees.filter(row=>row.data.status==='active');
      if(!active.length){notice('请先在人力事项中确认员工已在职。',true);return;}
      const unit=category==='leave'?'days':category==='overtime'?'hours':'none';
      const options=active.map(row=>`<option value="${esc(row.id)}">${esc(row.data.name)} · ${esc(row.data.code)}</option>`).join('');
      openDialog('登记'+categories[category],`<form id="time-new"><p>请依据已有的员工申请或线下记录登记；本页不是员工自助申请。</p><input type="hidden" name="category" value="${category}"><input type="hidden" name="unit" value="${unit}"><label>员工<select name="employee_id" required>${options}</select></label><div class="field-grid">${field('事项编号','code','','text',realData?'required maxlength="40"':'required placeholder="TEST-T001" pattern="TEST-(?:[A-Za-z0-9]|-){1,30}"')}${field(category==='attendance_correction'?'更正日期':'开始日期','starts_on',today(),'date','required')}${category==='attendance_correction'?'<input type="hidden" name="quantity" value="0">':field('结束日期','ends_on',today(),'date','required')+field(category==='leave'?'申请天数':'申请小时数','quantity','','number','required min="0.01" step="0.01" max="999999"')}</div>${field('申请依据或编号','request_reference','','text','required minlength="2" maxlength="200"')}<label>情况说明（不填写病情、证件或薪酬）<textarea name="note" minlength="2" maxlength="500" required></textarea></label>${realData?'':testCheck}${footer('保存申请')}</form>`);return;
    }
    if(!s.row)return;
    if(action==='approved'||action==='rejected'){
      openDialog(action==='approved'?'登记人工批准':'登记不批准',`<form id="time-decision" data-outcome="${action}"><p>仅记录已有的人工审核结果；不会通知员工或改变工资。</p>${field('审核依据或编号','reference','','text','required minlength="2" maxlength="200"')}<label>审核说明<textarea name="note" minlength="2" maxlength="500" required></textarea></label>${confirmCheck}${footer('保存审核结果')}</form>`);return;
    }
    if(action==='actual'){
      const actualLabel=s.row.data.category==='leave'?'实际请假天数':'实际加班小时数';
      const quantity=s.row.data.category==='attendance_correction'?'':field(actualLabel,'actual_quantity',s.row.data.quantity,'number','required min="0.01" step="0.01" max="999999"');
      openDialog('登记实际结果',`<form id="time-actual"><p>请在事项结束后依据线下事实填写。审批不等于实际发生；实际数量可与申请数量不同。</p>${quantity}${s.row.data.category==='attendance_correction'?'<input type="hidden" name="actual_quantity" value="0">':''}${field('实际结果日期','occurred_on',today(),'date','required')}${field('结果依据或编号','reference','','text','required minlength="2" maxlength="200"')}<label>结果说明<textarea name="note" minlength="2" maxlength="500" required></textarea></label>${confirmCheck}${footer('保存实际结果')}</form>`);return;
    }
    if(action==='actual-correction'){
      const actualLabel=s.row.data.category==='leave'?'更正后的实际请假天数':'更正后的实际加班小时数';
      const current=s.row.data.actual_quantity??s.row.data.quantity;
      const quantity=s.row.data.category==='attendance_correction'?'<input type="hidden" name="actual_quantity" value="0">':field(actualLabel,'actual_quantity',current,'number','required min="0.01" step="0.01" max="999999"');
      openDialog('更正实际结果',`<form id="time-actual-correction"><p>仅在复核原始事实后更正当前实际数量；系统要求携带当前值，旧版本不能覆盖新更正。</p><input type="hidden" name="previous_actual_quantity" value="${esc(current)}">${quantity}${s.row.data.category==='attendance_correction'?'<input type="hidden" name="previous_actual_quantity" value="0">':''}${field('实际结果日期','occurred_on',s.row.data.ends_on,'date','required')}${field('更正依据或编号','reference','','text','required minlength="2" maxlength="200"')}<label>更正说明<textarea name="note" minlength="2" maxlength="500" required></textarea></label>${confirmCheck}${footer('保存实际更正')}</form>`);return;
    }
    if(action==='reopen')openDialog('重新打开已取消事项',`<form id="time-reopen"><p>仅恢复系统已记录的原状态；不会删除取消历史。恢复后仍需按原流程继续核对。</p><label>重新打开原因<textarea name="reason" minlength="2" maxlength="500" required></textarea></label>${confirmCheck}${footer('确认重新打开')}</form>`);
    if(action==='cancel')openDialog('取消此事项',`<form id="time-cancel"><p>取消后不能再批准或登记实际结果；已保存的历史仍可查看。若确认是误取消，可从事项详情重新打开。</p><label>取消原因<textarea name="reason" minlength="2" maxlength="500" required></textarea></label>${confirmCheck}${footer('确认取消')}</form>`);
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-time-request]');if(!target)return;target.disabled=true;
    try{const action=target.dataset.timeRequest;
      if(action==='list')await list();
      else if(action==='balances')await LeaveBalanceUI.list();
      else if(action==='open')await open(target.dataset.id);
      else if(action==='summary')await summary(target.dataset.id);
      else if(action==='employee'){state.page='people';await refresh();showDetail('people',s.row.data.employee_id);}
      else form(action);
    }catch(error){notice(error.message,true);}finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    if(!event.target.id.startsWith('time-'))return;
    event.preventDefault();const form=event.target,submit=event.submitter,fd=new FormData(form);
    form._key ||= crypto.randomUUID();submit.disabled=true;
    try{const id=s.row?.id,body={key:form._key,version:s.row?.version};let result;
      if(s.check&&['time-decision','time-actual','time-actual-correction'].includes(form.id))body.policy_fingerprint=s.check.fingerprint;
      if(form.id==='time-new')result=await api(root,{key:form._key,code:fd.get('code'),employee_id:fd.get('employee_id'),category:fd.get('category'),starts_on:fd.get('starts_on'),ends_on:fd.get('ends_on')||fd.get('starts_on'),quantity:fd.get('quantity'),unit:fd.get('unit'),request_reference:fd.get('request_reference'),note:fd.get('note'),synthetic:realData?false:fd.has('synthetic')});
      else if(form.id==='time-decision')result=await api(root+'/'+id+'/decision',{...body,outcome:form.dataset.outcome,reference:fd.get('reference'),note:fd.get('note'),confirmed:fd.has('confirmed')});
      else if(form.id==='time-actual')result=await api(root+'/'+id+'/actual',{...body,actual_quantity:fd.get('actual_quantity'),occurred_on:fd.get('occurred_on'),reference:fd.get('reference'),note:fd.get('note'),confirmed:fd.has('confirmed')});
      else if(form.id==='time-actual-correction')result=await api(root+'/'+id+'/actual-correction',{...body,previous_actual_quantity:fd.get('previous_actual_quantity'),actual_quantity:fd.get('actual_quantity'),occurred_on:fd.get('occurred_on'),reference:fd.get('reference'),note:fd.get('note'),confirmed:fd.has('confirmed')});
      else if(form.id==='time-reopen')result=await api(root+'/'+id+'/reopen',{...body,reason:fd.get('reason'),confirmed:fd.has('confirmed')});
      else result=await api(root+'/'+id+'/cancel',{...body,reason:fd.get('reason'),confirmed:fd.has('confirmed')});
      await refresh();await open(result.id);notice('人事事项已保存，请继续核对后续办理。');
    }catch(error){notice(error.message,true);}finally{if(submit.isConnected)submit.disabled=false;}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="time-"]');if(form)delete form._key;});
  async function openFromReminder(id){state.page='people';await refresh();await open(id);}
  return {list,open,openFromReminder};
})();
