'use strict';
window.OfficeSalarySlipsUI=(()=>{
  const base='/api/erp/office/payroll/slips',key=()=>crypto.randomUUID(),ui=()=>OfficeBusinessUI;
  const states={draft:'待核对',pending:'待发布审批',returned:'已退回',published:'已发布',void_pending:'作废待审批',voided:'已作废',cancelled:'已取消'};
  const labels={edit:'修改并重新核对',submit:'提交发布审批',withdraw:'撤回发布审批',approve:'批准发布',return:'退回核对',cancel:'取消草稿',request_void:'申请作废',approve_void:'核准作废',reject_void:'保留原工资条',acknowledge:'本人已核对',question:'反馈核对问题',respond:'回复核对问题'};
  let epoch=0,profile=null,current=null,context=null,dialogMark=null,mounted=false,period='',q='',cursor='',reportCursor='',employeeFilter='';
  const td=(x,n=false)=>ui().td(x??'—',n),table=(h,r)=>ui().table(h,r),money=x=>ui().money(x);
  const btn=(a,t,extra='')=>'<button type="button" data-salary-slip="'+a+'" '+extra+'>'+esc(t)+'</button>';
  const input=(l,n,v='',t='text',extra='',required=true)=>'<label>'+esc(l)+'<input name="'+n+'" type="'+t+'" value="'+esc(v)+'" '+extra+' '+(required?'required':'')+'></label>';
  const text=(l,n,v='',max=1000)=>'<label>'+esc(l)+'<textarea name="'+n+'" minlength="4" maxlength="'+max+'" required>'+esc(v)+'</textarea></label>';
  const select=(l,n,rows,v='',required=true)=>'<label>'+esc(l)+'<select name="'+n+'" '+(required?'required':'')+'><option value="">首次编制，不关联原工资条</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===v?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const val=(f,n)=>f.querySelector('[name="'+n+'"]')?.value||'';
  function scope(dialog=false){const number=epoch,parent=OfficePeopleUI.scope(dialog);return ()=>mounted&&number===epoch&&parent();}
  const live=c=>c&&c===context&&c.valid()&&c.form?.isConnected;
  function dialog(title,html){openDialog(title,html,'office-people');dialogMark=state.dialogGeneration;}
  function form(type,title,html,data={}){
    const reason=['question','respond'].includes(type)?'<input type="hidden" name="reason" value="'+(type==='question'?'反馈本人工资条核对问题':'回复员工工资条核对问题')+'">':text(type==='acknowledge'?'本人核对说明':'办理说明','reason','',500);
    epoch++;context=null;dialog(title,'<form id="office-salary-slip-form" data-key="'+key()+'"><div class="business-form-grid">'+html+reason+'<label class="check-row"><input type="checkbox" required>已核对本次工资条和办理内容，保留原版本及历史</label><button type="submit">保存本次办理</button></div></form>');
    context={type,...data,form:$('#office-salary-slip-form'),csrf:state.csrf,valid:scope(true)};
  }
  const audience=p=>[p.staff,p.operator,p.reviewer,p.employee_id,p.binding_version].join('|');
  async function render(_parent,parent){
    mounted=true;epoch++;current=null;context=null;if(parent&&!parent())return;const valid=scope();
    $('#office-people-body').innerHTML='<p>正在读取当前账号可查看的工资条…</p>';
    profile=await api(base+'/profile',undefined,{},valid);if(!valid()||!profile)return;
    $('#page-actions').innerHTML=profile.operator?btn('payroll','从工资批次编制'):'';
    $('#office-people-body').innerHTML='<p>'+(profile.staff?'核对原工资批次后，提交给其他薪资审批人发布；作废和更正保留原记录。':'查看本人已发布工资条，核对收入、扣款与净额，反馈差异。')+'</p><form id="office-salary-slip-search" class="business-search">'+input('工资月份（可留空）','period',period,'month','',false)+input(profile.staff?'工资条编号、工号或姓名':'工资条编号','q',q,'search','maxlength="160"',false)+'<button type="submit">查询工资条</button></form><div id="salary-slip-list">正在读取…</div>';
    const data=await api(base+'?'+new URLSearchParams({q,...(period?{period}:{}),...(employeeFilter?{employee_id:employeeFilter}:{}),...(cursor?{before:cursor}:{})}),undefined,{},valid);if(!valid()||!data)return;
    $('#salary-slip-list').innerHTML=(data.items.length?table(['工资月份','工号与员工','工资条编号','收入（元）','扣款（元）','净额（元）','状态','办理'],data.items.map(x=>'<tr>'+td(x.period)+td(x.employee.code+' · '+x.employee.name)+td(x.code)+td(money(x.totals.gross),true)+td(money(x.totals.deductions),true)+td(money(x.totals.net),true)+td(states[x.status])+'<td>'+btn('open','查看与办理','data-id="'+x.id+'"')+'</td></tr>')):'<p>'+esc(profile.staff?'当前条件下暂无工资条。请从已归档工资批次选择员工编制。':'当前条件下暂无本人已发布工资条，请调整月份或联系薪资经办核对。')+'</p>')+(data.next?btn('next','下一页','data-id="'+data.next+'"'):'');
  }
  function moneyRows(s){return table(['项目','金额（元）'],[['收入',s.totals.gross],['员工扣款',s.totals.deductions],['净额',s.totals.net],['单位承担',s.employer],['本期个税预扣核对',s.individual_tax]].map(([name,value])=>'<tr>'+td(name)+td(value===null?'原批次未单列':money(value),value!==null)+'</tr>'));}
  async function reports(append=false){
    if(!current)return;const pinned=current,valid=scope(true),data=await api(base+'/'+pinned.id+'/reports'+(append&&reportCursor?'?'+new URLSearchParams({before:reportCursor}):''),undefined,{},valid);if(!valid()||!data||current!==pinned)return;
    const rows=data.items.map(x=>'<tr>'+td(x.at)+td(x.source_version,true)+td(x.audience==='self'?'员工版':'薪资办理版')+'<td>'+['xlsx','html'].map(format=>'<a href="'+base+'/'+pinned.id+'/reports/'+x.id+'/'+format+'">'+(format==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>');
    if(append)$('#salary-slip-report-rows').insertAdjacentHTML('beforeend',rows.join(''));
    else $('#salary-slip-reports').innerHTML='<h3>历史报告</h3>'+(data.items.length?'<div class="table-wrap"><table><thead><tr><th>保存时间</th><th>工资条版本</th><th>报告范围</th><th>下载</th></tr></thead><tbody id="salary-slip-report-rows">'+rows.join('')+'</tbody></table></div>':'<p>尚未生成报告，可先保存当前可见工资条的 Excel 与中文报告。</p>')+'<div id="salary-slip-report-more"></div>';
    reportCursor=data.next||'';$('#salary-slip-report-more').innerHTML=reportCursor?btn('more-reports','更早的报告'):'';
  }
  async function open(id){
    epoch++;context=null;reportCursor='';const valid=scope(),data=await api(base+'/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!data)return;current=data;
    const d=data.view,s=d.snapshot,m=data.management;
    let html='<p>'+esc(s.period+' · '+s.employee.code+' · '+s.employee.name+' · '+states[d.status]+' · 资料截止 '+s.cutoff_on)+'</p><div class="actions">'+data.actions.map(a=>btn('action',labels[a],'data-action="'+a+'"')).join(' ')+btn('report',data.mode==='self'?'保存本人工资条与报告':'保存薪资办理报告')+(data.mode==='payroll'&&d.published?btn('employee-report','保存员工版工资条'):'')+(profile.operator&&d.published?btn('revise','编制更正版本'):'')+(d.replaces_id?btn('open','查看原工资条','data-id="'+d.replaces_id+'"'):'')+(m?btn('batch','查看原工资批次','data-id="'+m.batch_id+'"'):'')+'</div><p>'+esc(d.employee_explanation)+'</p><p>'+esc(data.source_check.message)+'</p>'+moneyRows(s)+'<p>'+esc(s.payment_note)+'</p>';
    html+=table(['工资项目','类别','金额（元）'],s.lines.map(x=>'<tr>'+td(x.label)+td(x.category==='earning'?'收入':'员工扣款')+td(money(x.amount),true)+'</tr>'));
    if(d.void_explanation||d.void_requested_explanation)html+='<p>'+esc((d.void_explanation?'作废说明：':'待核准作废说明：')+(d.void_explanation||d.void_requested_explanation))+'</p>';
    if(data.successors.length)html+='<h3>后续版本</h3>'+data.successors.map(x=>btn('open',x.code+' · '+states[x.status],'data-id="'+x.id+'"')).join(' ');
    html+='<h3>本人核对记录</h3>'+(d.acknowledgements.length?table(['发布版本','核对日期'],d.acknowledgements.map(x=>'<tr>'+td(x.published_version,true)+td(x.at)+'</tr>')):'<p>尚未登记本人核对。</p>')+'<h3>核对反馈与回复</h3>'+(d.questions.length?d.questions.map(x=>'<section><p>'+esc(x.at+' · '+x.message)+'</p>'+(x.replies.length?x.replies.map(y=>'<p>薪资经办回复：'+esc(y.message)+' · '+esc(y.at)+'</p>').join(''):'<p>已提交，等待薪资经办核对。</p>')+(data.actions.includes('respond')?btn('reply','回复此问题','data-id="'+x.id+'"'):'')+'</section>').join(''):'<p>当前没有核对反馈。</p>');
    if(m)html+='<h3>修改、发布与作废记录</h3>'+table(['日期','办理','办理人','说明','原版本'],m.history.map((x,i)=>'<tr>'+td(x.at)+td(labels[x.action])+td(x.actor.display_name)+td(x.reason)+'<td>'+btn('history','查看第 '+x.previous_version+' 版原内容','data-index="'+i+'"')+'</td></tr>'));
    dialog('工资条 · '+d.code,html+'<section id="salary-slip-reports"><p>正在读取历史报告…</p></section>');await reports();
  }
  async function compose({batchId,employeeId,replacesId=null,row=null}){
    if(!profile?.operator)throw Error('请由已分配薪资经办岗位的账号编制工资条。');
    epoch++;context=null;const valid=scope(),source=await api(base+'/source?'+new URLSearchParams({batch_id:batchId,employee_id:employeeId}),undefined,{},valid);if(!valid()||!source)return;
    const options=await api(base+'/replacement-options?'+new URLSearchParams({employee_id:employeeId,period:source.snapshot.period}),undefined,{},valid);if(!valid()||!options)return;
    const selected=row?.view.replaces_id||replacesId||'';
    if(selected&&!options.items.some(x=>x.id===selected))throw Error('原工资条已有后续发布版本，请从当前版本继续更正。');
    if(row&&!selected&&options.items.length)throw Error('本月已有发布历史，请取消原草稿，并从当前原工资条编制更正版本。');
    const s=source.snapshot;
    form('draft',row?'修改工资条草稿':'编制工资条','<p>'+esc(s.period+' · '+s.employee.code+' · '+s.employee.name+' · '+s.batch_code)+'</p>'+moneyRows(s)+select('关联原工资条（有发布历史时必选）','replaces_id',options.items.map(x=>({id:x.id,label:x.code+' · '+states[x.status]})),selected,Boolean(options.items.length))+
      text('向员工展示的核对说明','employee_explanation',row?.view.employee_explanation||'本工资条依据已核对的原工资批次编制，请核对收入、扣款与净额。')+'<p>金额取自原工资批次。需要变更金额时，先按原工资批次和财务流程更正，再编制新版本。</p>',{source,row,employeeId});
    if(row)context.form.elements.replaces_id.disabled=true;
  }
  function actionForm(action){
    const row=current;if(action==='edit')return compose({batchId:row.management.batch_id,employeeId:row.view.snapshot.employee.id,row});
    if(action==='respond'){notice('请在对应核对问题下选择回复。');return;}
    const html=action==='request_void'?text('向员工说明作废原因','employee_explanation')+'<p>核准作废后，原工资条和报告继续保留；金额更正仍按原工资批次和财务流程办理。</p>':
      action==='question'?text('需要核对的问题','message'):'<p>'+esc('办理“'+labels[action]+'”，工资条原版本和历史继续保留。')+'</p>';
    form(action,labels[action],html,{row});
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-salary-slip]');if(!b||b.disabled||!mounted||state.page!=='office-people')return;event.preventDefault();
    (async()=>{
      const a=b.dataset.salarySlip;
      if(a==='open')await open(b.dataset.id);
      else if(a==='next'){cursor=b.dataset.id;await render();}
      else if(a==='payroll')await OfficeBusinessUI.openPayroll();
      else if(a==='batch')await OfficeBusinessUI.openPayroll(b.dataset.id);
      else if(a==='action')await actionForm(b.dataset.action);
      else if(a==='history'){
        const h=current.management?.history[Number(b.dataset.index)];if(!h)return;const d=h.previous,s=d.source.snapshot;
        dialog('修改前工资条 · 第 '+h.previous_version+' 版','<p>'+esc(d.code+' · '+states[d.status]+' · '+s.period+' · '+s.employee.name)+'</p><p>'+esc(d.employee_explanation)+'</p>'+moneyRows(s)+table(['原项目','类别','原金额（元）'],s.lines.map(x=>'<tr>'+td(x.label)+td(x.category==='earning'?'收入':'员工扣款')+td(money(x.amount),true)+'</tr>'))+btn('open','返回当前工资条','data-id="'+current.id+'"'));
      }

      else if(a==='revise')await compose({batchId:current.management.batch_id,employeeId:current.view.snapshot.employee.id,replacesId:current.id});
      else if(a==='employee-report')form('report','保存员工版工资条报告','<p>保存仅含本员工工资、核对说明与反馈的 Excel 和中文报告，内部办理说明及其他员工资料不进入员工版。</p>',{row:current,audience:'self'});
      else if(a==='report')form('report','保存工资条报告','<p>按当前可见范围保存新的 Excel 与中文报告，旧报告继续保留。</p>',{row:current});
      else if(a==='more-reports')await reports(true);
      else if(a==='reply')form('respond','回复工资条核对问题',text('向员工回复的处理说明','message'),{row:current,questionId:b.dataset.id});
    })().catch(e=>notice(e.message,true));
  });
  document.addEventListener('submit',event=>{
    const f=event.target;if(!mounted||state.page!=='office-people'||!['office-salary-slip-search','office-salary-slip-form'].includes(f.id))return;event.preventDefault();
    if(f.id==='office-salary-slip-search'){period=val(f,'period');q=val(f,'q').trim();cursor='';render().catch(e=>notice(e.message,true));return;}
    if(!live(context)||f._saving)return;const c=context,body={key:f.dataset.key,version:c.row?.version||0,reason:val(f,'reason'),fields:{}};let path='';
    if(c.type==='draft'){
      body.fields={batch_id:c.source.batch_id,batch_version:c.source.batch_version,employee_id:c.employeeId,employee_explanation:val(f,'employee_explanation'),replaces_id:c.row?c.row.view.replaces_id:val(f,'replaces_id')||null};
      path=c.row?'/'+c.row.id+'/actions/edit':'';
    }else if(c.type==='report'){path='/'+c.row.id+'/reports';if(c.audience)body.fields={audience:c.audience};}
    else{
      path='/'+c.row.id+'/actions/'+c.type;
      if(c.type==='request_void')body.fields={employee_explanation:val(f,'employee_explanation')};
      if(c.type==='question')body.fields={message:val(f,'message')};
      if(c.type==='respond')body.fields={question_id:c.questionId,message:val(f,'message')};
    }
    const frozen=[...f.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);f._saving=true;frozen.forEach(([x])=>x.disabled=true);
    api(base+path,body,{},c.valid).then(async result=>{if(!live(c)||!result)return;context=null;dialogMark=null;$('#detail').close();notice('工资条办理已保存，原版本和历史报告继续保留。');await open(c.type==='report'?c.row.id:result.id);}).catch(e=>notice(e.message,true)).finally(()=>{f._saving=false;frozen.forEach(([x,disabled])=>{if(x.isConnected)x.disabled=disabled;});});
  });
  function leave(){mounted=false;epoch++;profile=null;current=null;context=null;period='';q='';cursor='';reportCursor='';employeeFilter='';if(dialogMark===state.dialogGeneration){if($('#detail').open)$('#detail').close();$('#dialog-body').replaceChildren();}dialogMark=null;}
  let probing=false;
  async function probe(){
    if(probing||!mounted||!profile||state.page!=='office-people'||context?.form?._saving)return;const valid=scope(),old=profile,pinned=current;probing=true;
    try{
      const updated=await api(base+'/profile',undefined,{},valid);if(!valid()||!updated)return;
      let changed=audience(old)!==audience(updated);
      if(!changed&&pinned&&dialogMark===state.dialogGeneration&&$('#detail').open){const access=await api(base+'/'+pinned.id+'/access',undefined,{},valid);if(!valid()||!access)return;changed=access.mode!==pinned.mode||access.version!==pinned.version||pinned.actions.some(x=>!access.actions.includes(x));}
      if(changed){leave();$('#office-people-body').replaceChildren();$('#page-actions').replaceChildren();notice('工资条、薪资岗位或员工关联已有变化，请重新打开当前可见资料。',true);}
    }catch(e){if(valid()&&[401,403,404].includes(e.status)){leave();$('#office-people-body').replaceChildren();$('#page-actions').replaceChildren();notice('当前账号已不能查看原工资条，请重新打开本人可见资料。',true);}}finally{probing=false;}
  }
  setInterval(()=>{void probe();},15000);
  document.addEventListener('input',e=>{if(e.target.closest('#office-salary-slip-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('change',e=>{if(e.target.closest('#office-salary-slip-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('DOMContentLoaded',()=>$('#detail').addEventListener('close',()=>{if(dialogMark===state.dialogGeneration&&!$('#detail').open){epoch++;current=null;context=null;dialogMark=null;$('#dialog-body').replaceChildren();}}));
  window.addEventListener('pagehide',leave);
  return {render,open,compose,leave};
})();
