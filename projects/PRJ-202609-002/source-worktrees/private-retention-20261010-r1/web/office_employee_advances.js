'use strict';
window.OfficeEmployeeAdvancesUI=(()=>{
  const base='/api/erp/office/employee-advances',ui=()=>OfficeBusinessUI,key=()=>crypto.randomUUID();
  const states={draft:'待完善',returned:'退回核对',pending:'待审批',approved:'已批准',cancelled:'已取消',revocation_pending:'撤销待审批',revoked:'已撤销'};
  const actions={edit:'修改申请',upload:'补充原件',submit:'提交审批',withdraw:'撤回审批',approve:'批准申请',return:'退回核对',cancel:'取消申请',revise:'创建更正版本',request_revoke:'申请撤销',approve_revoke:'批准撤销',reject_revoke:'保留原批准'};
  const categories={employee_loan:'员工借款',expense_advance:'业务备用金'};
  const showError=e=>notice(typeof e.message==='string'&&/^[\u4e00-\u9fff]/.test(e.message)?e.message:'暂时未能完成本次办理，请刷新核对申请结果后重试。',true);
  let epoch=0,mounted=false,profile=null,current=null,context=null,dialogMark=null,q='',status='',cursor='',reportCursor='';
  const val=(f,n)=>f.querySelector('[name="'+n+'"]')?.value||'',td=(x,n=false)=>ui().td(x??'—',n),table=(h,r)=>ui().table(h,r);
  const input=(l,n,v='',type='text',extra='',required=true)=>'<label>'+esc(l)+'<input name="'+n+'" type="'+type+'" value="'+esc(v)+'" '+extra+' '+(required?'required':'')+'></label>';
  const select=(l,n,rows,v='',required=true)=>'<label>'+esc(l)+'<select name="'+n+'" '+(required?'required':'')+'><option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===v?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const text=(l,n,v='',max=1000)=>'<label>'+esc(l)+'<textarea name="'+n+'" minlength="4" maxlength="'+max+'" required>'+esc(v)+'</textarea></label>';
  const btn=(a,l,extra='')=>'<button type="button" data-employee-advance="'+a+'" '+extra+'>'+esc(l)+'</button>';
  const today=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date());
  function scope(dialog=false){const pin=epoch,parent=OfficePeopleUI.scope(dialog);return ()=>mounted&&epoch===pin&&parent();}
  const live=c=>c&&c===context&&c.valid()&&c.form?.isConnected;
  function dialog(title,html){openDialog(title,html,'office-people');dialogMark=state.dialogGeneration;}
  function form(type,title,html,data={}){epoch++;context=null;dialog(title,'<form id="employee-advance-form" data-key="'+key()+'"><div class="business-form-grid">'+html+text('办理说明','reason')+'<label class="check-row"><input type="checkbox" required>已核对员工、金额、用途和日期，保留原申请及历史报告</label><button type="submit">保存本次办理</button></div></form>');context={type,...data,form:$('#employee-advance-form'),csrf:state.csrf,valid:scope(true)};}
  async function render(parent,parentScope){
    mounted=true;epoch++;current=null;context=null;if(parentScope&&!parentScope())return;const valid=scope();profile=await api(base+'/profile',undefined,{},valid);if(!valid()||!profile)return;
    $('#page-actions').innerHTML=profile.operator||profile.employee?btn('new','申请借款或备用金'):'';
    $('#office-people-body').innerHTML='<form id="employee-advance-search">'+input('申请编号或名称','q',q,'search','maxlength="160"',false)+select('申请状态','status',Object.entries(states).map(([id,label])=>({id,label})),status,false)+'<button type="submit">查询申请</button></form><p>先核对申请用途与安排，再审批。批准的申请金额与实际发放分别记录。</p><div id="employee-advance-list"></div>';
    const data=await api(base+'?'+new URLSearchParams({q,status,...(cursor?{before:cursor}:{})}),undefined,{},valid);if(!valid()||!data)return;
    const sourceIssues=(data.source_issues||[]).map(x=>'<tr>'+td(x.code)+td(x.employee||'待核对')+td(x.status||'待核对')+td(x.problem)+'</tr>').join('');
    $('#employee-advance-list').innerHTML=(data.items.length?table(['编号','员工','类别','申请金额（元）','预计付款','预计归还','状态','查看'],data.items.map(r=>'<tr>'+td(r.fields.code)+td(r.employee.code+' · '+r.employee.name)+td(categories[r.fields.category])+td(r.fields.amount,true)+td(r.fields.expected_payment_on)+td(r.fields.return_by)+td((r.status_label||states[r.status])+(r.superseded?'（已有后续核准更正）':''))+'<td>'+btn('open','查看与办理','data-id="'+r.id+'"')+'</td></tr>')):'<p>当前条件下暂无可查看的申请。请调整条件，或由管理员核对员工关联及员工资金岗位。</p>')+(sourceIssues?'<h3>历史来源待核对</h3>'+table(['编号','员工','状态','问题'],sourceIssues):'');
    if(data.next)$('#employee-advance-list').insertAdjacentHTML('beforeend',btn('next','下一页','data-id="'+data.next+'"'));
  }
  async function editor(row=null,revise=false){
    const f=row?.data.fields||{},employee=row?.data.employee||profile.employee;
    const html=input('申请编号','code',revise?'':f.code||((profile.data_mode==='production'?'':'TEST-')+'EA-'+key().slice(0,8)),'text','maxlength="40" '+(row&&!revise?'readonly':''))+input('申请名称','name',f.name||'','text','maxlength="120"')+
      (profile.operator&&!row?input('工号或姓名','employee_search','','search','maxlength="160"',false)+btn('employees','查询员工'):'')+select('申请员工','employee_id',employee?[{id:employee.id,label:employee.code+' · '+employee.name}]:[],f.employee_id||employee?.id||'')+
      select('类别','category',Object.entries(categories).map(([id,label])=>({id,label})),f.category||'expense_advance')+input('申请金额（元）','amount',f.amount||'','number','min="0.01" max="999999999999.99" step="0.01"')+input('申请日期','requested_on',f.requested_on||today(),'date')+input('预计付款日期','expected_payment_on',f.expected_payment_on||today(),'date')+input('预计归还日期','return_by',f.return_by||'','date')+text('用途与归还安排','purpose',f.purpose||'',2000);
    form('record',revise?'创建更正申请':row?'修改申请':'员工借款与备用金申请',html,{row,revise});if(row||!profile.operator)context.form.elements.employee_id.disabled=true;
  }
  async function open(id){
    epoch++;context=null;reportCursor='';const valid=scope(),view=await api(base+'/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!view)return;current=view;const d=view.data,f=d.fields;
    const html='<p>'+esc(d.employee.code+' · '+d.employee.name+' · '+(view.status_label||states[d.status])+(view.superseded?' · 原版本保留历史':''))+'</p><div class="actions">'+view.actions.map(a=>btn('action',actions[a],'data-action="'+a+'"')).join(' ')+btn('report','保存Excel与中文报告')+(profile.operator&&d.status==='approved'&&!view.superseded?btn('fund','关联实际付款并入账'):'')+(d.replaces_id?btn('open','查看更正前申请','data-id="'+d.replaces_id+'"'):'')+'</div><p>'+esc(view.financial_stage)+'</p>'+table(['项目','申请内容'],[['编号',f.code],['类别',categories[f.category]],['申请金额（元）',f.amount],['申请日期',f.requested_on],['预计付款日期',f.expected_payment_on],['预计归还日期',f.return_by],['用途',f.purpose]].map(([k,v])=>'<tr>'+td(k)+td(v)+'</tr>'))+
      fundingView(view)+'<h3>本次可见原件</h3><ul>'+view.originals.map(x=>'<li>'+(x.error?esc(x.error):'<a href="'+base+'/'+view.id+'/originals/'+x.id+'">'+esc(x.filename)+'</a>')+'</li>').join('')+'</ul><h3>修改、审批与撤销记录</h3>'+table(['日期','办理','原版本','原金额','原用途'],d.history.map(x=>{const f=x.previous?.fields||x.previous_fields;return '<tr>'+td(x.at)+td(actions[x.action]||'申请办理')+td(x.previous_version,true)+td(f.amount,true)+td(f.purpose)+'</tr>';}))+'<section id="employee-advance-reports"></section>';
    dialog('借款申请 · '+f.name,html);await reports();
  }
  function fundingView(view){const x=view.funding;if(!x)return '';return '<h3>已关联实际发放</h3><p>'+esc('待审批占用 '+x.reserved+' 元 · 已关联发放未冲销 '+x.funded+' 元 · 当前已关联员工应收 '+(x.current_linked_outstanding===null?'待核对':x.current_linked_outstanding+' 元'))+'</p><p>'+esc(x.scope)+'</p>'+x.problems.map(p=>'<p role="status">'+esc(p)+'</p>').join('')+table(['发放原单','实际日期','记账日期','金额（元）','当前余额（元）','计入状态','原凭证'],x.items.map(r=>'<tr>'+td(r.code)+td(r.actual_on)+td(r.posting_date)+td(r.amount,true)+td(r.active?(r.remaining??'待核对'):'不计入',true)+td(r.active?'计入本申请':'已冲销，保留历史')+'<td>'+(r.document_id?(btn('fund-document','查看原单','data-id="'+r.document_id+'"')+(r.active&&r.remaining&&r.remaining!=='0.00'&&profile?.operator?btn('return','办理归还','data-id="'+r.document_id+'"')+btn('clearance','报销核销','data-id="'+r.document_id+'"')+btn('payroll-offset','工资抵扣','data-id="'+r.document_id+'"'):'') ):'本人申请范围')+'</td></tr>'));}
  async function reports(){const owner=current,valid=scope(true),result=await api(base+'/'+owner.id+'/reports'+(reportCursor?'?'+new URLSearchParams({before:reportCursor}):''),undefined,{},valid);if(!valid()||!result||current!==owner)return;$('#employee-advance-reports').innerHTML='<h3>历史报告</h3>'+table(['保存日期','原申请版本','可见范围','下载'],result.items.map(x=>'<tr>'+td(x.at)+td(x.source_version,true)+td(x.audience==='self'?'本人申请':'员工资金办理')+'<td>'+['xlsx','html'].map(k=>'<a href="'+base+'/'+owner.id+'/reports/'+x.id+'/'+k+'">'+(k==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>'))+(result.next?btn('reports-next','更早的报告','data-id="'+result.next+'"'):'')+(reportCursor?btn('reports-first','最新报告'):'');}
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-employee-advance]');if(!b||b.disabled||!mounted||state.page!=='office-people')return;event.preventDefault();
    (async()=>{const action=b.dataset.employeeAdvance;
      if(action==='new')await editor();else if(action==='open')await open(b.dataset.id);else if(action==='next'){cursor=b.dataset.id;await render();}
      else if(action==='fund'){const owner=current,valid=scope(true),request=await api(base+'/'+owner.id+'/funding-options',undefined,{},valid);if(!valid()||!request)return;await OfficeBusinessUI.openEmployeeAdvanceFunding(request);}
      else if(action==='fund-document')await OfficeBusinessUI.openDocument(b.dataset.id);
      else if(action==='clearance')await OfficeBusinessUI.openEmployeeAdvanceSource('employee_advance_expense_clearance',{fundingId:b.dataset.id});
      else if(action==='payroll-offset')await OfficeBusinessUI.openEmployeeAdvanceSource('employee_advance_payroll_offset',{fundingId:b.dataset.id});
      else if(action==='return'){const owner=current,valid=scope(true),options=await api('/api/erp/office/business-core/employee-advance-return-options/'+encodeURIComponent(b.dataset.id),undefined,{},valid);if(!valid()||!options)return;await OfficeBusinessUI.openEmployeeAdvanceReturn(options);}
      else if(action==='action'){
        const a=b.dataset.action;if(a==='edit'||a==='revise')await editor(current,a==='revise');
        else if(a==='upload')form('upload','补充本申请原件',input('核对原件','file','','file','accept=".pdf,.png,.jpg,.jpeg,.txt,.docx"')+(current.mode==='finance'?'<label class="check-row"><input name="employee_visible" type="checkbox">向申请员工提供这份原件</label>':''),{row:current});
        else form('action',actions[a],'<p>'+esc(current.data.fields.name+' · '+actions[a])+'</p>',{row:current,action:a});
      }else if(action==='report')form('report','保存本次申请报告','<p>按当前可见范围保存新报告，原申请及旧报告继续保留。</p>',{row:current});
      else if(action==='reports-next'||action==='reports-first'){reportCursor=action==='reports-next'?b.dataset.id:'';await reports();}
      else if(action==='employees'&&live(context)&&!context.form._saving){const c=context,query=val(c.form,'employee_search'),result=await api(base+'/employees?'+new URLSearchParams({q:query}),undefined,{},c.valid);if(!live(c)||c.form._saving||!result||query!==val(c.form,'employee_search'))return;c.form.elements.employee_id.innerHTML='<option value="">请选择</option>'+result.items.map(x=>'<option value="'+x.id+'">'+esc(x.code+' · '+x.name)+'</option>').join('');c.form.dataset.key=key();}
    })().catch(showError);
  });
  for(const type of ['input','change'])document.addEventListener(type,event=>{if(event.target.closest('#employee-advance-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('submit',event=>{
    const f=event.target;if(!mounted||state.page!=='office-people'||!['employee-advance-search','employee-advance-form'].includes(f.id))return;event.preventDefault();
    if(f.id==='employee-advance-search'){q=val(f,'q');status=val(f,'status');cursor='';void render().catch(showError);return;}
    const c=context;if(!live(c)||f._saving)return;
    (async()=>{
      let fields={},path='',version=c.row?.version||0;
      if(c.type==='record'){fields={...Object.fromEntries(['code','name','employee_id','category','amount','requested_on','expected_payment_on','return_by','purpose'].map(k=>[k,val(f,k)])),currency:'CNY'};path=c.row?'/'+c.row.id+'/actions/'+(c.revise?'revise':'edit'):'';}
      else path='/'+c.row.id+(c.type==='report'?'/reports':'/actions/'+c.action);
      const reason=val(f,'reason'),file=c.type==='upload'?f.elements.file.files[0]:null,visible=Boolean(f.elements.employee_visible?.checked);if(c.type==='upload'&&(!file||file.size>8*1024*1024))throw Error('请选择不超过八兆的本申请核对原件。');
      const frozen=[...f.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);f._saving=true;frozen.forEach(([x])=>x.disabled=true);
      try{
        let result;if(c.type==='upload'){const response=await fetch(base+'/'+c.row.id+'/originals',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':c.csrf,'X-Command-Key':f.dataset.key,'X-Record-Version':String(version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(reason),'X-Employee-Visible':String(visible)},body:file});if(!live(c))return;try{result=await response.json();}catch{throw Error('暂时未能读取上传结果，请刷新核对原件是否已保存。');}if(!live(c))return;if(!response.ok)throw Error(typeof result.detail==='string'?result.detail:'原件未保存，请重新核对。');}
        else result=await api(base+path,{key:f.dataset.key,version,fields,reason},{},c.valid);
        if(!live(c)||!result)return;const owner=c.type==='report'||c.type==='upload'?c.row.id:result.id;context=null;dialogMark=null;$('#detail').close();notice('本次申请办理已保存，原记录和历史报告继续保留。');await open(owner);
      }finally{f._saving=false;frozen.forEach(([x,disabled])=>{if(x.isConnected)x.disabled=disabled;});}
    })().catch(showError);
  });
  function leave(){const wasMounted=mounted;mounted=false;epoch++;context=null;current=null;profile=null;cursor='';reportCursor='';q='';status='';if(dialogMark===state.dialogGeneration){if($('#detail').open)$('#detail').close();$('#dialog-body').replaceChildren();$('#dialog-title').textContent='事项详情';}dialogMark=null;if(wasMounted&&state.page==='office-people'){$('#office-people-body')?.replaceChildren();$('#page-actions')?.replaceChildren();}}
  let probing=false;
  async function probe(){if(probing||!mounted||state.page!=='office-people'||context?.form?._saving)return;probing=true;const valid=scope(),pinned=current;
    try{const next=await api(base+'/profile',undefined,{},valid);if(!valid()||context?.form?._saving||!next)return;const signature=p=>JSON.stringify([p.operator,p.reviewer,p.employee?.id||null]);if(signature(next)!==signature(profile)){leave();notice('员工关联或员工资金岗位已有变化，请重新打开申请页。',true);return;}if(pinned&&$('#detail').open){const access=await api(base+'/'+pinned.id+'/access',undefined,{},valid);if(!valid()||context?.form?._saving||!access)return;const requested=context?.type==='record'?(context.revise?'revise':'edit'):context?.type==='action'?context.action:context?.type;if(access.mode===pinned.mode&&!context&&(access.version!==pinned.version||pinned.actions.some(x=>!access.actions.includes(x)))){await open(pinned.id);return;}if(access.mode!==pinned.mode||access.version!==pinned.version||requested&&requested!=='report'&&!access.actions.includes(requested)){leave();notice('申请或办理权限已有变化，请重新打开当前可见申请。',true);return;}if(!context){const funding=await api(base+'/'+pinned.id+'/funding',undefined,{},valid);if(valid()&&current===pinned&&!context&&funding&&funding.sha256!==pinned.funding?.sha256)await open(pinned.id);}}}
    catch(e){if(valid()&&[401,403,404,409].includes(e.status)){leave();notice('当前账号不能继续查看原申请，请重新打开本人可见资料。',true);}}finally{probing=false;}}
  setInterval(()=>void probe(),15000);window.addEventListener('pagehide',leave);
  document.addEventListener('DOMContentLoaded',()=>$('#detail').addEventListener('close',()=>{if(dialogMark===state.dialogGeneration&&!$('#detail').open){epoch++;current=null;context=null;dialogMark=null;$('#dialog-body').replaceChildren();}}));
  return {render,open,leave};
})();
