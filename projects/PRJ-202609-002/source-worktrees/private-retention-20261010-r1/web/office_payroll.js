'use strict';
window.OfficePayrollUI=(()=>{
  const base='/api/erp/office/payroll',key=()=>crypto.randomUUID();let profile=null,batch=null,release=null,formContext=null,epoch=0,q=null,cursor='',legacy=false,headers=[],privateDialog=null;
  const ui=()=>OfficeBusinessUI;
  const names={draft:'待填写',prepared:'待核对结算表',reconciled:'已核对',archived:'已保存核对结果',cancelled:'已取消',pending:'待审批',approved:'已批准',returned:'已退回',revocation_pending:'撤销待审批',revoked:'已撤销'};
  const actions={'refresh-sources':'刷新人员与事项来源',prepare:'保存工资准备',reconcile:'确认独立结算表核对',archive:'保存核对结果',reopen:'重新打开更正',cancel:'取消',submit:'提交汇总审批',withdraw:'撤回审批',approve:'批准财务汇总',return:'退回修改',request_revoke:'申请撤销财务汇总',approve_revoke:'批准撤销',reject_revoke:'保留原汇总',edit:'修改汇总来源'};
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const select=(label,name,options,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+options.map(x=>'<option value="'+esc(x.id)+'" '+(String(x.id)===String(value)?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const val=(el,name)=>el.querySelector('[name="'+name+'"]')?.value??'';
  const btn=(action,label,extra='')=>'<button type="button" data-payroll="'+action+'" '+extra+'>'+esc(label)+'</button>';
  const td=(v,n=false)=>ui().td(v,n),table=(h,r)=>ui().table(h,r);
  const money=v=>ui().money(v);
  const reason=()=>'<label>办理说明<textarea name="reason" minlength="2" maxlength="500" required></textarea></label><label class="check-row"><input type="checkbox" required>我已核对本次来源、金额与办理内容</label>';
  const originals=()=>batch.originals.filter(x=>!x.error).map(x=>({id:x.id,label:x.filename}));
  const active=()=>state.page==='office-business'&&ui().profile()?.payroll_access;
  async function loadProfile(valid){try{const value=await api(base+'/profile',undefined,{},valid);if(!valid()||!value)return false;profile=value;Object.assign(ui().profile(),{roles:value.roles,payroll_access:true,payroll_operator:value.operator,payroll_reviewer:value.reviewer});return true;}catch(error){if([401,403].includes(error.status))leave();throw error;}}
  function current(c=formContext){return active()&&c&&c===formContext&&c.epoch===epoch&&c.valid()&&c.form?.isConnected;}
  function form(type,html,data={}){
    const number=++epoch;formContext={type,...data,epoch:number};
    openDialog(data.title||'工资资料办理','<form id="office-payroll-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+html+reason()+'<button type="submit">保存本次办理</button></div></form>','office-business');
    privateDialog=state.dialogGeneration;formContext.form=$('#office-payroll-form');formContext.valid=ui().scope(true);formContext.csrf=state.csrf;if(type==='employee'&&val(formContext.form,'included')==='no'){$('#salary-lines').hidden=true;$('#salary-lines').querySelectorAll('input,select').forEach(x=>x.disabled=true);formContext.form.querySelector('[data-payroll="add-line"]').disabled=true;}
  }
  async function render(valid){
    epoch++;batch=null;release=null;formContext=null;if(!active())throw Error('当前账号尚无薪资岗位，请联系管理员核对岗位分配。');if(q===null)q=today().slice(0,7);
    if(!await loadProfile(valid))return;if(legacy&&!profile.admin)legacy=false;
    $('#page-actions').innerHTML=(profile.operator?btn('create','新建工资准备批次'):'')+btn('compensation','薪资方案与测算')+(profile.admin?btn('legacy',legacy?'返回公司工资批次':'核对旧工资批次公司归属'):'');
    $('#business-body').innerHTML='<form id="office-payroll-search" class="business-search"><label>月份或编号<input name="q" maxlength="160" value="'+esc(q)+'"></label><button type="submit">查询工资资料</button></form><p>员工收入、扣款、结算表和原件保留在人事工资资料内。财务只接收另行审批通过的汇总。</p><div id="office-payroll-records">正在读取…</div>';
    const [batches,releases]=await Promise.all([api(base+'/native?'+new URLSearchParams({q,limit:'50',legacy:String(legacy),...(cursor?{before:cursor}:{})}),undefined,{},valid),api(base+'/releases?'+new URLSearchParams({q}),undefined,{},valid)]);if(!valid()||!batches||!releases)return;headers=batches.items;
    $('#office-payroll-records').innerHTML='<section class="panel"><h2>工资准备与结算核对</h2>'+table(['批次编号','工资月份','截止日期','状态','办理'],batches.items.map(x=>'<tr>'+td(x.code)+td(x.period)+td(x.cutoff_on)+td(names[x.status]||'待核对')+'<td>'+(legacy?btn('adopt','核对并归属本公司','data-id="'+esc(x.id)+'"'):btn('open-native','打开批次','data-id="'+esc(x.id)+'"'))+'</td></tr>'))+(batches.next?btn('next','下一页','data-id="'+esc(batches.next)+'"'):'')+'</section><section class="panel"><h2>财务汇总与审批</h2>'+table(['汇总编号','工资月份','收入总额','扣款','应付净额','单位承担部分','状态','办理'],releases.items.map(r=>{const d=r.data;return '<tr>'+td(d.code)+td(d.period)+td(money(d.totals.gross),true)+td(money(d.totals.deductions),true)+td(money(d.totals.net),true)+td(money(d.employer_contribution),true)+td(names[d.status]||'待核对')+'<td>'+btn('open-release','核对与审批','data-id="'+esc(r.id)+'"')+'</td></tr>';}))+'</section>';
  }
  async function openNative(id){
    const valid=ui().scope(),number=++epoch;if(!await loadProfile(valid)||number!==epoch)return;const result=await api(base+'/native/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||number!==epoch||!result)return;batch=result;release=null;
    const row=result.record,d=row.data,financialFrozen=result.releases.some(x=>['pending','approved','revocation_pending'].includes(x.data.status)),frozen=financialFrozen||result.salary_slip_lock;
    let buttons='';
    if(!frozen&&profile.operator){
      if(['draft','prepared'].includes(d.status))buttons+=btn('upload','上传工资或结算原件');
      const choices={draft:['refresh-sources',...(result.can_prepare?['prepare']:[]),'cancel'],prepared:[...(result.can_reconcile?['reconcile']:[]),'reopen','cancel'],reconciled:['archive','reopen'],archived:['release-form','reopen']}[d.status]||[];
      buttons+=choices.map(x=>btn(x==='release-form'?x:'native-action',x==='release-form'?'编制财务汇总':actions[x],'data-action="'+x+'"')).join(' ');
    }
    if(result.salary_slip_lock&&!financialFrozen&&profile.operator&&d.status==='archived')buttons+=btn('release-form','编制财务汇总');
    let html='<div class="actions">'+buttons+btn('report','保存Excel与中文报告')+'</div><p>'+esc(d.period)+' · '+esc(d.code)+' · '+esc(names[d.status])+'</p>'+(financialFrozen?'<p>本批已有待审批或已批准财务汇总。更正前先撤回或撤销汇总；如已入账，还须先处理相关资金和费用凭证。</p>':'')+(result.salary_slip_lock?'<p>本批已有待发布或有效工资条。修改原批次前，先撤回发布审批或核准作废；原工资条和报告继续保留。</p>':'')+'<p>收入总额 '+esc(money(result.totals.gross))+' 元 · 扣款 '+esc(money(result.totals.deductions))+' 元 · 净额 '+esc(money(result.totals.net))+' 元</p>';
    if(result.problems.length||result.differences.length)html+='<section><h3>待核对事项</h3><ul>'+[...result.problems,...result.differences.map(x=>(x.name?x.name+'：':'')+x.message)].map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul></section>';
    html+='<h3>本轮员工</h3>'+table(['员工编号','员工','纳入本轮','收入与扣款','结算表'],result.current_sources.employees.map(person=>{const item=d.employees[person.id],amount=result.amounts.find(x=>x.employee_id===person.id);return '<tr>'+td(person.data.code)+td(person.data.name)+td(item?(item.included?'纳入':'不纳入'):'未核对')+'<td>'+(amount?esc('收入 '+money(amount.gross)+' · 扣款 '+money(amount.deductions)+' · 净额 '+money(amount.net)):'')+(item?.compensation?btn('compensation-source','查看核准测算','data-id="'+esc(item.compensation.calculation_id)+'"'):'')+(!frozen&&profile.operator&&d.status==='draft'?(item?.compensation?btn('compensation-detach','解除采用','data-id="'+esc(person.id)+'"'):btn('employee','人工核对明细','data-id="'+esc(person.id)+'"')+(!item?.included?btn('compensation-adopt','采用核准测算','data-id="'+esc(person.id)+'"'):'')):'')+'</td><td>'+(!frozen&&profile.operator&&d.status==='prepared'&&item?.included?btn('statement','核对独立结算表','data-id="'+esc(person.id)+'"'):(d.statements[person.id]?'已填写':'—'))+'</td></tr>';}));
    const salaryStates={draft:'待核对',pending:'待发布审批',returned:'已退回',published:'已发布',void_pending:'作废待审批',voided:'已作废',cancelled:'已取消'};
    html+='<h3>工资条编制与发布</h3>'+(profile.operator&&d.status==='archived'?table(['工号','员工','编制'],result.current_sources.employees.filter(x=>d.employees[x.id]?.included).map(x=>'<tr>'+td(x.data.code)+td(x.data.name)+'<td>'+btn('slip-create','编制本员工工资条','data-employee="'+x.id+'"')+btn('income-receipt','登记个人发生与预扣','data-employee="'+x.id+'"')+'</td></tr>')):'')+table(['工资条编号','当前状态','查看'],(result.salary_slips||[]).map(x=>'<tr>'+td(x.code)+td(salaryStates[x.status])+'<td>'+btn('slip-open','打开工资条','data-id="'+x.id+'"')+'</td></tr>'));
    html+='<h3>人事事项参考</h3>'+table(['事项','可参考','本轮处理','办理'],result.current_sources.time_items.map(x=>'<tr>'+td(x.record.data.code)+td(x.usable?'可参考':'须先核对实际结果')+td(d.time_items[x.record.id]?(d.time_items[x.record.id].included?'纳入参考':'不纳入'):'未核对')+'<td>'+(!frozen&&profile.operator&&d.status==='draft'?btn('time','核对参考方式','data-id="'+esc(x.record.id)+'"'):'—')+'</td></tr>'));
    html+='<h3>已核准排班计划参考</h3><p>同日有单日调班时，按核准的单日安排核对；实际出勤仍需另行核对。</p>'+table(['计划编号','采用版本','参考日期','周排班','班次','原计划'],(result.current_sources.roster_items||[]).map(x=>'<tr>'+td(x.code)+td(x.version,true)+td(x.effective_starts_on+' 至 '+x.effective_ends_on)+td(x.schedule?.name||'单日调班')+td(x.shift?.name||'休息安排')+'<td>'+(profile.roster_access?btn('roster-source','查看原计划','data-id="'+esc(x.plan_id)+'" data-kind="'+x.kind+'"'):'按原计划核对')+'</td></tr>'));
    html+='<h3>日考勤核对参考</h3><p>逐项确认纳入或排除。工作分钟、短缺和候选加班作为核对事实，不自动换算工资；未登记日期不会推定出勤。</p>'+table(['员工与工作日','核准版本','工作分钟','当前依据','本轮处理','办理'],(result.current_sources.attendance_items||[]).map(x=>{const item=d.attendance_inputs?.[x.attendance_id];return '<tr>'+td(x.code)+td(x.approved_version??'尚未核准',true)+td(x.metrics?.worked_minutes??'不适用',true)+td(x.source_error||(x.usable?'已核准且当前依据一致':'尚未核准或依据待重核'))+td(item?(item.included?'纳入参考':'不纳入'):'未核对')+'<td>'+(!frozen&&profile.operator&&d.status==='draft'?btn('attendance','核对参考方式','data-id="'+x.attendance_id+'"'):'')+(profile.roster_access?btn('attendance-source','查看原日记录','data-id="'+x.attendance_id+'"'):'')+'</td></tr>';}));
    html+='<h3>工资与结算原件</h3><ul>'+result.originals.map(x=>x.error?'<li>'+esc(x.error)+'</li>':'<li><a href="'+base+'/native/'+encodeURIComponent(row.id)+'/originals/'+encodeURIComponent(x.id)+'">'+esc(x.filename)+'</a> · '+esc(x.reason)+'</li>').join('')+'</ul><h3>财务汇总记录</h3>'+table(['汇总单','状态','打开'],result.releases.map(r=>'<tr>'+td(r.data.code)+td(names[r.data.status])+'<td>'+btn('open-release','查看','data-id="'+esc(r.id)+'"')+'</td></tr>'));
    html+='<h3>办理历史</h3>'+table(['日期','办理事项','经办人','说明'],d.history.map(x=>'<tr>'+td(x.at||x.on)+td(({created:'创建批次','employee.compared':'核对收入扣款','time.compared':'核对人事参考','attendance.compared':'核对日考勤参考','compensation.adopt':'采用核准工资测算','compensation.detach':'解除核准测算采用','sources.refreshed':'刷新来源','statement.compared':'核对独立结算表',prepared:'保存准备资料',reconciled:'确认结算核对',archived:'保存核对结果',reopened:'重新打开',cancelled:'取消批次'})[x.action]||'资料办理')+td(x.actor_identity?.display_name||x.actor)+td(x.note)+'</tr>'));
    openDialog('工资资料 · '+d.code,html+'<section id="office-payroll-reports"><p>正在读取历史报告…</p></section>','office-business');privateDialog=state.dialogGeneration;
    const pin=ui().scope(true),reports=await api(base+'/native/'+encodeURIComponent(id)+'/reports',undefined,{},pin);if(pin()&&number===epoch&&reports)$('#office-payroll-reports').innerHTML='<h3>历史薪资报告</h3>'+table(['保存时间','原批次版本','下载'],reports.items.map(x=>'<tr>'+td(x.at)+td(x.source_version,true)+'<td>'+['xlsx','html'].map(format=>'<a href="'+base+'/native/'+encodeURIComponent(id)+'/reports/'+encodeURIComponent(x.id)+'/'+format+'">'+(format==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>'));
    return result;
  }
  function salaryLine(line={}){
    return '<fieldset data-salary-line><legend>收入或扣款明细</legend><div class="business-form-grid">'+input('项目名称','label',line.label||'','text','minlength="2" maxlength="100"')+select('类别','category',[{id:'earning',label:'收入'},{id:'deduction',label:'扣款'}],line.category||'earning')+input('金额（元）','amount',line.amount||'0.00','number','min="0" step="0.01"')+select('本项原件','original_id',originals(),line.original_id||'')+input('依据参考','reference',line.reference||'','text','minlength="2" maxlength="200"')+'</div>'+btn('remove-line','移除此项')+'</fieldset>';
  }
  async function releaseForm(row=null){
    if(row){const loaded=await openNative(row.data.batch_id);if(!loaded||loaded.record.id!==row.data.batch_id)return;}if(!batch||!active())return;
    const d=row?.data||{},b=batch.record;
    form('release-edit','<p>工资批次：'+esc(b.data.code)+' · '+esc(b.data.period)+' · 收入 '+esc(money(batch.totals.gross))+' 元 · 扣款 '+esc(money(batch.totals.deductions))+' 元 · 净额 '+esc(money(batch.totals.net))+' 元</p>'+input('代扣待缴金额（元）','withheld',d.withheld||'','number','min="0" step="0.01"')+input('减少费用的扣款（元）','expense_reduction',d.expense_reduction||'','number','min="0" step="0.01"')+input('其他扣款待结算（元）','other_deductions',d.other_deductions??'','number','min="0" step="0.01"')+select('其他扣款分类的原件依据','other_original_id',originals(),d.other_original_id||'',false)+input('单位承担部分（元）','employer_contribution',d.employer_contribution||'0.00','number','min="0" step="0.01"')+select('单位承担部分的原件依据','employer_original_id',originals(),d.employer_original_id||'',false)+'<p>三类扣款合计须等于原批次扣款。借款扣回等先保留为待结算，不直接减少工资费用，也不自动核销借款；财务端仅获得核准汇总。</p>',{row,batch:b,title:row?'修改财务汇总':'编制财务汇总'});
  }
  async function openRelease(id){
    const valid=ui().scope(),number=++epoch;if(!await loadProfile(valid)||number!==epoch)return;const result=await api(base+'/releases/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||number!==epoch||!result)return;release=result;batch=null;
    const r=result.record,d=r.data,actor=ui().profile().actor_username,own=d.created_by.username===actor;
    const participants=new Set([d.created_by.username,d.submitted_by?.username,d.revocation_requested_by?.username,...d.private_contributors]);
    const canReview=profile.reviewer&&!participants.has(actor);
    let available=[];
    if(['draft','returned'].includes(d.status)&&own&&profile.operator)available=['edit','submit','cancel'];else if(d.status==='pending')available=[...(own&&profile.operator?['withdraw']:[]),...(canReview?['approve','return']:[])];
    else if(d.status==='approved'&&profile.operator)available=['request_revoke'];else if(d.status==='revocation_pending'&&canReview)available=['approve_revoke','reject_revoke'];
    const html='<div class="actions">'+available.map(x=>btn('release-action',actions[x],'data-action="'+x+'"')).join(' ')+btn('open-native','查看原工资批次','data-id="'+esc(d.batch_id)+'"')+'</div><p>'+esc(d.code)+' · '+esc(d.period)+' · '+esc(names[d.status])+'</p>'+table(['项目','金额（元）'],[['收入总额',d.totals.gross],['原批次扣款',d.totals.deductions],['应付工资净额',d.totals.net],['代扣待缴',d.withheld],['减少费用扣款',d.expense_reduction],...('other_deductions' in d?[['其他扣款待结算',d.other_deductions]]:[]),['单位承担部分',d.employer_contribution]].map(([n,v])=>'<tr>'+td(n)+td(money(v),true)+'</tr>'))+(result.accounting?.data.active?'<p>本汇总已经入账：'+esc(result.accounting.data.document_code)+' '+btn('accounting','查看费用凭证','data-id="'+esc(result.accounting.data.document_id)+'"')+'</p>':'')+(d.other_original_id?'<p>其他扣款分类依据：<a href="'+base+'/native/'+encodeURIComponent(d.batch_id)+'/originals/'+encodeURIComponent(d.other_original_id)+'">下载本批核对原件</a></p>':'')+'<p>编制人：'+esc(d.created_by.display_name)+' · '+esc(d.reason)+'</p>'+(d.approval?'<p>审批人：'+esc(d.approval.display_name)+' · '+esc(d.approved_on)+'</p>':'')+'<h3>修改与审批历史</h3>'+table(['时间','事项','办理人','原因','修改前汇总'],d.history.map((h,i)=>'<tr>'+td(h.at)+td(actions[h.action]||'汇总变更')+td(h.actor.display_name)+td(h.reason)+'<td>'+btn('history','查看修改前内容','data-index="'+i+'"')+'</td></tr>'));
    openDialog('工资财务汇总 · '+d.code,html,'office-business');privateDialog=state.dialogGeneration;
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-payroll]');if(!b||!active()||b.disabled)return;
    event.preventDefault();
    (async()=>{
      const a=b.dataset.payroll;
      if(a==='compensation'){await OfficePeopleUI.openCompensation();}
      else if(a==='legacy'){legacy=!legacy;cursor='';q=legacy?'':today().slice(0,7);await render(ui().scope());}
      else if(a==='adopt'){const row=headers.find(x=>x.id===b.dataset.id);if(row)form('adopt','<p>'+esc(row.code+' · '+row.period)+'。请确认原批次属于本公司；历次人员和事项也须已核对公司归属。原工资版本、明细、审批和原件继续保留。</p>',{batch:row,title:'核对旧工资批次归属'});}
      else if(a==='report')form('report','<p>按当前工资准备和结算核对资料保存新报告，包含原单、计入依据、排除原因和历史；原报告继续保留。</p>',{batch:batch.record,title:'保存薪资核对报告'});
      else if(a==='create'){
        let [y,m]=today().slice(0,7).split('-').map(Number);if(--m===0){y--;m=12;}const period=y+'-'+String(m).padStart(2,'0'),end=period+'-'+String(new Date(y,m,0).getDate()).padStart(2,'0');
        form('create',input('工资批次编号','code',(profile.mode==='production'?'PAY-':'TEST-PAY-')+key().slice(0,8),'text','maxlength="40"')+input('工资月份','period',period,'month')+input('人员资料截止日期','cutoff_on',end,'date')+input('本批办理期限','due',today(),'date'),{title:'新建工资准备批次'});
      }else if(a==='open-native')await openNative(b.dataset.id);
      else if(a==='roster-source'){await OfficePeopleUI.openRoster(b.dataset.kind,b.dataset.id);}
      else if(a==='attendance-source'){await OfficePeopleUI.openAttendance(b.dataset.id);}
      else if(a==='income-receipt'){const employee=batch.current_sources.employees.find(x=>x.id===b.dataset.employee);if(employee)await OfficePeopleUI.openPayrollReceipts({batchId:batch.record.id,employee});}
      else if(a==='slip-create'){await OfficePeopleUI.openSalarySlips({batchId:batch.record.id,employeeId:b.dataset.employee});}
      else if(a==='slip-open'){await OfficePeopleUI.openSalarySlips({id:b.dataset.id});}
      else if(a==='compensation-source'){await OfficePeopleUI.openCompensation('calculation',b.dataset.id);}
      else if(a==='compensation-detach'){
        form('compensation-detach','<p>解除采用后，本员工本轮暂不计入。原测算、金额、采用依据与更正记录继续保留；重新采用须再次核对当前版本。</p>',{id:b.dataset.id,batch:batch.record,source:batch.current_sources.fingerprint,title:'解除工资测算采用'});
      }else if(a==='compensation-adopt'){
        const valid=ui().scope(true),number=epoch,record=batch.record,id=b.dataset.id;
        const result=await api(base+'/native/'+encodeURIComponent(record.id)+'/compensation-options?'+new URLSearchParams({employee_id:id}),undefined,{},valid);
        if(!valid()||number!==epoch||!result)return;
        if(result.batch_version!==record.version){await openNative(record.id);throw Error('本批资料已有变化，请按当前资料重新办理。');}
        if(!result.items.length){notice('本月暂无可采用的核准测算。请先在薪资方案与测算中完成独立核准，并检查同月其他工资批次。',true);return;}
        form('compensation-adopt',select('选择已核准的本月测算','calculation_id',result.items.map(x=>({id:x.id,label:x.code+' · '+x.name+' · 收入 '+money(x.totals.gross)+' · 扣款 '+money(x.totals.deductions)+' · 净额 '+money(x.totals.net)+' 元'})))+'<p>采用收入与员工扣款，并保留分段、个税、单位承担和绩效依据。独立结算表仍需另行核对。</p>',{id,batch:record,source:result.source_fingerprint,options:result.items,title:'采用核准工资测算'});
      }
      else if(a==='open-release')await openRelease(b.dataset.id);
      else if(a==='next'){cursor=b.dataset.id;await render(ui().scope());}
      else if(a==='native-action')form('native-action','<p>将保存“'+esc(actions[b.dataset.action])+'”的本轮结果，原明细和历史继续保留。</p>',{action:b.dataset.action,batch:batch.record,source:batch.current_sources.fingerprint,title:actions[b.dataset.action]});
      else if(a==='upload')form('upload',input('工资或独立结算原件','file','','file','accept=".pdf,.png,.jpg,.jpeg,.txt,.docx"'),{batch:batch.record,title:'保存工资原件'});
      else if(a==='employee'){
        const id=b.dataset.id,item=batch.record.data.employees[id],person=batch.current_sources.employees.find(x=>x.id===id);
        form('employee','<p>'+esc(person.data.name)+' · '+esc(person.data.code)+'</p>'+select('是否纳入本轮','included',[{id:'yes',label:'纳入，填写收入与扣款'},{id:'no',label:'本轮不纳入'}],item?.included===false?'no':'yes')+'<div id="salary-lines">'+(item?.lines||[{}]).map(salaryLine).join('')+'</div>'+btn('add-line','增加收入或扣款'),{id,batch:batch.record,source:batch.current_sources.fingerprint,title:'核对员工收入与扣款'});
      }else if(a==='statement'){
        const id=b.dataset.id,old=batch.record.data.statements[id]||{},inputRefs=new Set(Object.values(batch.record.data.employees).flatMap(x=>x.lines.map(y=>y.original_id)));
        form('statement',input('独立结算表收入（元）','gross',old.gross||'','number','min="0" step="0.01"')+input('独立结算表扣款（元）','deductions',old.deductions||'','number','min="0" step="0.01"')+input('独立结算表净额（元）','net',old.net||'','number','min="0" step="0.01"')+select('独立结算表原件','original_id',originals().filter(x=>!inputRefs.has(x.id)),old.original_id||'')+input('结算依据参考','reference',old.reference||'','text','minlength="2" maxlength="200"'),{id,batch:batch.record,source:batch.current_sources.fingerprint,title:'核对独立结算表'});
      }else if(a==='time')form('time',select('本轮参考方式','included',[{id:'yes',label:'纳入工资准备参考'},{id:'no',label:'本轮不纳入参考'}],batch.record.data.time_items[b.dataset.id]?.included?'yes':'no'),{id:b.dataset.id,batch:batch.record,source:batch.current_sources.fingerprint,title:'核对人事事项参考'});
      else if(a==='attendance')form('attendance',select('本轮参考方式','included',[{id:'yes',label:'纳入工资准备参考'},{id:'no',label:'本轮不纳入参考'}],batch.record.data.attendance_inputs?.[b.dataset.id]?.included?'yes':'no'),{id:b.dataset.id,batch:batch.record,source:batch.current_sources.fingerprint,title:'核对日考勤参考方式'});
      else if(a==='add-line'&&current())$('#salary-lines').insertAdjacentHTML('beforeend',salaryLine());
      else if(a==='remove-line'&&current())b.closest('[data-salary-line]').remove();
      else if(a==='release-form')await releaseForm();
      else if(a==='release-action'){
        if(b.dataset.action==='edit')await releaseForm(release.record);
        else form('release-action','<p>办理“'+esc(actions[b.dataset.action])+'”。经办人和工资准备人不能审批本汇总，原审批和历史继续保留。</p>',{action:b.dataset.action,row:release.record,title:actions[b.dataset.action]});
      }else if(a==='history'){
        const h=release.record.data.history[Number(b.dataset.index)],d=h.previous;
        openDialog('修改前财务汇总 · 第 '+h.previous_version+' 版','<p>'+esc(d.code)+' · '+esc(d.period)+' · '+esc(names[d.status])+'</p>'+table(['项目','金额（元）'],[['收入',d.totals.gross],['扣款',d.totals.deductions],['净额',d.totals.net],['代扣待缴',d.withheld],['减少费用',d.expense_reduction],...('other_deductions' in d?[['其他扣款待结算',d.other_deductions]]:[]),['单位承担',d.employer_contribution]].map(([n,v])=>'<tr>'+td(n)+td(money(v),true)+'</tr>')),'office-business');
      }else if(a==='accounting')await ui().open(b.dataset.id);
    })().catch(error=>notice(error.message,true));
  });
  document.addEventListener('change',event=>{
    if(!current()||formContext.type!=='employee'||event.target.name!=='included')return;
    const included=event.target.value==='yes';$('#salary-lines').hidden=!included;
    $('#salary-lines').querySelectorAll('input,select').forEach(x=>x.disabled=!included);
    formContext.form.querySelector('[data-payroll="add-line"]').disabled=!included;
  });
  document.addEventListener('submit',event=>{
    const f=event.target;if(!active()||!['office-payroll-search','office-payroll-form'].includes(f.id))return;event.preventDefault();
    if(f.id==='office-payroll-search'){q=val(f,'q').trim();cursor='';render(ui().scope()).catch(error=>notice(error.message,true));return;}
    if(!current()||f._saving)return;const c=formContext;f._saving=true;const frozen=[...f.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);frozen.forEach(([x])=>x.disabled=true);
    (async()=>{let fields={},path='',version=c.batch?.version||c.row?.version||0;
      if(c.type==='upload'){
        const file=f.elements.file.files[0];if(!file)throw Error('请选择原件。');
        const response=await fetch(base+'/native/'+encodeURIComponent(c.batch.id)+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':c.csrf,'X-Command-Key':f.dataset.key,'X-Record-Version':String(c.batch.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(val(f,'reason'))},body:file});
        const result=await response.json();if(!current(c))return;if(!response.ok)throw Error(typeof result.detail==='string'?result.detail:'原件未保存，请重试。');privateDialog=null;$('#detail').close();await openNative(c.batch.id);return;
      }
      if(c.type==='adopt')path='/native/'+encodeURIComponent(c.batch.id)+'/adopt';
      if(c.type==='report')path='/native/'+encodeURIComponent(c.batch.id)+'/reports';
      if(c.type==='create'){fields=Object.fromEntries(['code','period','cutoff_on','due'].map(k=>[k,val(f,k)]));path='/native';}
      if(c.type==='native-action'){fields=['prepare','reconcile','archive','refresh-sources'].includes(c.action)?{source_fingerprint:c.source}:{};path='/native/'+encodeURIComponent(c.batch.id)+'/actions/'+c.action;}
      if(c.type==='employee'){
        const included=val(f,'included')==='yes';fields={included,source_fingerprint:c.source,lines:included?[...f.querySelectorAll('[data-salary-line]')].map(el=>Object.fromEntries(['label','category','amount','original_id','reference'].map(k=>[k,val(el,k)]))):[]};path='/native/'+encodeURIComponent(c.batch.id)+'/employees/'+encodeURIComponent(c.id);
      }
      if(c.type==='compensation-adopt'){
        const selected=c.options.find(x=>x.id===val(f,'calculation_id'));if(!selected)throw Error('请选择本员工本月的核准测算。');
        fields={calculation_id:selected.id,approved_version:selected.approved_version,approved_sha256:selected.approved_sha256,source_fingerprint:c.source};
        path='/native/'+encodeURIComponent(c.batch.id)+'/employees/'+encodeURIComponent(c.id)+'/compensation/adopt';
      }
      if(c.type==='compensation-detach'){fields={source_fingerprint:c.source};path='/native/'+encodeURIComponent(c.batch.id)+'/employees/'+encodeURIComponent(c.id)+'/compensation/detach';}
      if(c.type==='time'){fields={included:val(f,'included')==='yes',source_fingerprint:c.source};path='/native/'+encodeURIComponent(c.batch.id)+'/time-items/'+encodeURIComponent(c.id);}
      if(c.type==='attendance'){fields={included:val(f,'included')==='yes',source_fingerprint:c.source};path='/native/'+encodeURIComponent(c.batch.id)+'/attendance-items/'+encodeURIComponent(c.id);}
      if(c.type==='statement'){fields={...Object.fromEntries(['gross','deductions','net','original_id','reference'].map(k=>[k,val(f,k)])),source_fingerprint:c.source};path='/native/'+encodeURIComponent(c.batch.id)+'/statements/'+encodeURIComponent(c.id);}
      if(c.type==='release-edit'){fields={batch_id:c.batch.id,batch_version:c.batch.version,...Object.fromEntries(['withheld','expense_reduction','other_deductions','employer_contribution'].map(k=>[k,val(f,k)])),employer_original_id:val(f,'employer_original_id')||null,other_original_id:val(f,'other_original_id')||null};version=c.row?.version||0;path=c.row?'/releases/'+encodeURIComponent(c.row.id)+'/actions/edit':'/releases';}
      if(c.type==='release-action')path='/releases/'+encodeURIComponent(c.row.id)+'/actions/'+c.action;
      const result=await api(base+path,{key:f.dataset.key,version,reason:val(f,'reason'),fields},{},c.valid);if(!current(c)||!result)return;
      privateDialog=null;$('#detail').close();notice('工资资料已保存，原明细和历史继续保留。');
      if(c.type==='adopt'){legacy=false;cursor='';await render(ui().scope());await openNative(c.batch.id);}
      else if(c.type==='report')await openNative(c.batch.id);
      else if(['release-edit','release-action'].includes(c.type))await openRelease(result.id);else await openNative(result.id);
    })().catch(error=>notice(error.message,true)).finally(()=>{f._saving=false;frozen.forEach(([x,disabled])=>{if(x.isConnected)x.disabled=disabled;});});
  });
  function leave(){epoch++;profile=null;batch=null;release=null;formContext=null;headers=[];if(privateDialog!==null&&state.dialogOwner==='office-business'&&privateDialog===state.dialogGeneration){if($('#detail').open)$('#detail').close();$('#dialog-body').replaceChildren();}privateDialog=null;}
  document.addEventListener('input',event=>{if(event.target.closest('#office-payroll-form')&&current()&&!formContext.form._saving)formContext.form.dataset.key=key();});
  document.addEventListener('change',event=>{if(event.target.closest('#office-payroll-form')&&current()&&!formContext.form._saving)formContext.form.dataset.key=key();});
  document.addEventListener('close',event=>{if(event.target===$('#detail')&&!$('#detail').open&&privateDialog===state.dialogGeneration)leave();},true);
  window.addEventListener('pagehide',leave);
  return {render,openNative,openRelease,leave};
})();
