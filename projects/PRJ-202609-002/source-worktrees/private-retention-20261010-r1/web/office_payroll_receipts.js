'use strict';
window.OfficePayrollReceiptsUI=(()=>{
  const base='/api/erp/office/payroll/receipts',key=()=>crypto.randomUUID(),ui=()=>OfficeBusinessUI;
  const names={opening:'年度期初',income:'个人实际发生与已预扣',coverage:'发生区间核对',snapshot:'前期累计查询'};
  const settlementNames={bank:'银行到账',zero_net:'零净额核对'};
  const states={draft:'待核对',pending:'待核准',approved:'已核准',returned:'已退回',void_pending:'作废待核准',voided:'已作废',cancelled:'已取消'};
  const actions={edit:'修改',submit:'提交核准',withdraw:'撤回',approve:'核准',return:'退回核对',cancel:'取消草稿',revise:'创建更正版本',request_void:'申请作废',approve_void:'核准作废',reject_void:'保留原记录',upload:'补充原始依据'};
  const td=(x,n=false)=>ui().td(x??'—',n),table=(h,r)=>ui().table(h,r),money=x=>ui().money(x);
  const btn=(a,t,extra='')=>'<button type="button" data-payroll-receipt="'+a+'" '+extra+'>'+esc(t)+'</button>';
  const input=(l,n,v='',t='text',extra='',required=true)=>'<label>'+esc(l)+'<input name="'+n+'" type="'+t+'" value="'+esc(v)+'" '+extra+' '+(required?'required':'')+'></label>';
  const text=(l,n,v='',required=true)=>'<label>'+esc(l)+'<textarea name="'+n+'" minlength="4" maxlength="1000" '+(required?'required':'')+'>'+esc(v)+'</textarea></label>';
  const select=(l,n,rows,v='',required=true)=>'<label>'+esc(l)+'<select name="'+n+'" '+(required?'required':'')+'><option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===v?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const val=(f,n)=>f.querySelector('[name="'+n+'"]')?.value||'';
  const today=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date());
  let epoch=0,mounted=false,profile=null,kind='opening',current=null,context=null,dialogMark=null,q='',year='',cursor='',reportCursor='',snapshotData=null,snapshotRequest=0;
  function scope(dialog=false){const n=epoch,parent=OfficePeopleUI.scope(dialog);return ()=>mounted&&n===epoch&&parent();}
  const live=c=>c&&c===context&&c.valid()&&c.form?.isConnected;
  function dialog(title,html){openDialog(title,html,'office-people');dialogMark=state.dialogGeneration;}
  function form(type,title,html,data={}){
    epoch++;context=null;dialog(title,'<form id="payroll-receipt-form" data-key="'+key()+'"><div class="business-form-grid">'+html+text('办理说明','reason')+'<label class="check-row"><input type="checkbox" required>已对照个人实际发生、原单与核对依据，保留原记录和历史报告</label><button type="submit">保存本次办理</button></div></form>');
    context={type,...data,form:$('#payroll-receipt-form'),csrf:state.csrf,valid:scope(true)};
  }
  const staff=()=>profile?.operator||profile?.reviewer;
  async function render(parent,parentScope){
    mounted=true;epoch++;context=null;current=null;snapshotData=null;if(parentScope&&!parentScope())return;const valid=scope();
    const previousMode=profile?.mode;profile=await api(base+'/profile',undefined,{},valid);if(!valid()||!profile)return;profile.mode=parent?.mode||previousMode;
    if(!staff()&&kind==='snapshot')kind='opening';if(!year)year=today().slice(0,4);
    $('#page-actions').innerHTML=profile.operator?(kind==='opening'?btn('new-opening','登记年度期初'):kind==='income'?btn('native','从原工资批次登记个人发生'):kind==='coverage'?btn('coverage-hint','从期初核对发生区间'):''):'';
    $('#office-people-body').innerHTML='<nav class="business-tabs" aria-label="工资累计来源">'+Object.keys(names).filter(x=>staff()||x!=='snapshot').map(x=>btn('tab',names[x],'data-kind="'+x+'" aria-pressed="'+(kind===x)+'"')).join('')+'</nav><p>个人实际发生关联原归档工资及核对依据；银行到账核对原付款，零净额核对原入账与完整扣款。工资条发布不能代替实际发生。</p>'+(kind==='snapshot'?'<div id="receipt-snapshot-body"></div>':'<form id="payroll-receipt-search" class="business-search">'+input('年度','year',year,'number','min="2000" max="2099"',false)+input('编号或名称','q',q,'search','maxlength="160"',false)+'<button type="submit">查询</button></form><div id="payroll-receipt-list">正在读取…</div>');
    if(kind==='snapshot'){renderSnapshot();return;}
    const data=await api(base+'/'+kind+'?'+new URLSearchParams({q,...(year?{tax_year:year}:{}),...(cursor?{before:cursor}:{})}),undefined,{},valid);if(!valid()||!data)return;
    const sourceIssues=(data.source_issues||[]).map(x=>'<tr>'+td(x.code)+td(x.name||'待核对')+td(x.status||'待核对')+td(x.problem)+'</tr>').join('');
    $('#payroll-receipt-list').innerHTML=(data.items.length?table(['编号','员工','年度','日期或区间','记录名称','状态','办理'],data.items.map(r=>{const f=r.data.fields;return '<tr>'+td(f.code)+td(r.employee.data.code+' · '+r.employee.data.name)+td(f.tax_year,true)+td(f.paid_on||(f.managed_from?'从 '+f.managed_from:f.starts_on+' 至 '+f.ends_on))+td(f.name)+td(states[r.data.status]+(r.superseded?'（已有后续核准更正）':''))+'<td>'+btn('open','查看与办理','data-kind="'+kind+'" data-id="'+r.id+'"')+'</td></tr>';})):'<p>当前条件下暂无可查看的累计记录，请调整年度或联系薪资经办核对。</p>')+(sourceIssues?'<h3>历史来源待核对</h3>'+table(['编号','名称','状态','问题'],sourceIssues):'')+(data.next?btn('next','下一页','data-id="'+data.next+'"'):'');
  }
  const amounts=(prefix,value={})=>[['income','收入'],['exempt','免税收入'],['withheld','已预扣税额']].map(([n,l])=>input(l+'（元）',prefix+n,value[n]??'','number','min="0" max="999999999999.99" step="0.01"')).join('');
  function common(f={},employee=null,revise=false){return input('记录编号','code',revise?'':f.code||((profile.mode==='production'?'':'TEST-')+'YTD-'+key().slice(0,8)),'text','maxlength="40" '+(f.code&&!revise?'readonly':''))+input('记录名称','name',f.name||'','text','maxlength="100"')+input('工号或姓名','employee_search','','search','maxlength="160"',false)+btn('employees','查询员工')+select('员工','employee_id',employee?[{id:employee.id,label:employee.data.code+' · '+employee.data.name}]:[],f.employee_id||employee?.id||'')+input('年度','tax_year',f.tax_year||today().slice(0,4),'number','min="2000" max="2099" '+(f.tax_year?'readonly':''));}
  async function editor(type,row=null,revise=false,seed={}){
    if(!profile?.operator)throw Error('请由薪资经办登记或更正累计记录。');
    const f=row?.data.fields||(seed.taxYear?{tax_year:seed.taxYear}:{}),valid=scope(),employee=row?.employee||seed.employee;
    let html=common(f,employee,revise),payments=[],zeroAccruals=[],batchVersion=f.batch_version;
    if(type==='opening')html+=input('从哪天接续个人发生','managed_from',f.managed_from||today().slice(0,4)+'-01-01','date')+amounts('opening_',f.opening)+text('本单位本年前期金额及原件定位','basis_reference',f.basis_reference||'');
    else{
      const batchId=f.batch_id||seed.batchId;
      if(type==='income'){
        if(!batchId)throw Error('请从原已归档工资批次选择对应员工登记实际发生。');
        const loaded=await api(base+'/options/payments?'+new URLSearchParams({batch_id:batchId}),undefined,{},valid);if(!valid()||!loaded)return;
        payments=loaded.items;zeroAccruals=loaded.zero_accruals||[];batchVersion=loaded.batch_version;
        html+='<p>银行到账选择原实际付款；原工资净额为零时，选择零净额核对并提供完整扣款结算依据。工资条发布不能代替实际发生。</p>'+select('本次发生方式','settlement_mode',Object.entries(settlementNames).map(([id,label])=>({id,label})),f.settlement_mode||'bank')+input('个人实际日期（按本次原件填写）','paid_on',f.paid_on||'','date')+input('同日发生顺序','sequence',f.sequence||1,'number','min="1" max="999"')+amounts('amounts_',f.amounts)+input('本次员工扣款（元）','deductions',f.deductions??'','number','min="0" step="0.01"')+input('本次个人到账净额（元）','net_paid',f.net_paid??'','number','min="0" step="0.01"')+text('本次已预扣核对依据定位','withholding_reference',f.withholding_reference||'');
        const originals=(row?.originals||[]).filter(x=>!x.error).map(x=>({id:x.id,label:x.filename}));
        html+='<div id="receipt-bank-source">'+select('已登记实际结果的工资付款','payment_id',payments.map(x=>({id:x.id,label:x.code+' · 账务日期 '+x.posting_date+' · 整笔付款 '+money(x.total)+' 元'})),f.payment_id||'')+text('个人银行回单行号或凭据定位','bank_line_reference',f.bank_line_reference||'')+select('本记录个人银行原件','bank_original_id',originals,f.bank_original_id||'',false)+'</div><div id="receipt-zero-source">'+select('原已入账工资费用','zero_accrual_id',zeroAccruals.map(x=>({id:x.id,label:x.code+' · 账务日期 '+x.posting_date})),f.zero_accrual_id||'')+text('收入与完整扣款结清的原件定位','settlement_reference',f.settlement_reference||'')+select('本记录零净额结算原件','settlement_original_id',originals,f.settlement_original_id||'',false)+'<p>只用于原员工工资净额为零的完整结算，不登记银行到账。另有待付净额或实物抵付时，须办理相应原业务。</p></div>'+select('本记录已预扣核对原件','withholding_original_id',originals,f.withholding_original_id||'',false)+'<p>可先保存草稿并上传原件，再选择原件提交核准；零净额和零税额也须明确核对。</p>';
      }else html+=input('区间开始日期','starts_on',f.starts_on||seed.managedFrom||today().slice(0,4)+'-01-01','date')+input('区间结束日期','ends_on',f.ends_on||today(),'date')+btn('coverage-options','读取完整个人发生清单')+'<div id="receipt-coverage-items"></div>'+text('区间核对原件及定位','basis_reference',f.basis_reference||'')+text('无发生原因（清单为空时填写）','zero_reason',f.zero_reason||'',false);
      html+=btn('openings','读取本员工本年度期初')+select('本单位核准年度期初','opening_id',[],f.opening_id||seed.openingId||'');
      form('record',(revise?'创建更正':'填写')+names[type],html,{kind:type,row,revise,payments,zeroAccruals,batchId,batchVersion,openings:[],coverageItems:[],coverageLoaded:null});
      lockIdentity(context);incomeVisibility(context);if(f.opening_id||seed.openingId)await loadOpenings(context,f.opening_id||seed.openingId);return;
    }
    form('record',(revise?'创建更正':'填写')+names[type],html,{kind:type,row,revise,openings:[],coverageItems:[]});lockIdentity(context);
  }
  function lockIdentity(c){if(!c.row)return;c.form.elements.employee_id.disabled=true;c.form.elements.employee_search.disabled=true;c.form.querySelector('[data-payroll-receipt="employees"]').disabled=true;}
  function incomeVisibility(c){if(!live(c)||c.type!=='record'||c.kind!=='income')return;const f=c.form,zero=val(f,'settlement_mode')==='zero_net';for(const [id,hidden] of [['receipt-bank-source',zero],['receipt-zero-source',!zero]]){const area=document.getElementById(id);area.hidden=hidden;area.querySelectorAll('input,select,textarea,button').forEach(x=>x.disabled=hidden);}f.elements.net_paid.readOnly=zero;f.elements.net_paid.min=zero?'0':'0.01';if(zero&&c.lastSettlementMode!=='zero_net'){c.bankNet=f.elements.net_paid.value;f.elements.net_paid.value='0.00';}else if(!zero&&c.lastSettlementMode==='zero_net')f.elements.net_paid.value=c.bankNet||'';c.lastSettlementMode=zero?'zero_net':'bank';}
  async function loadOpenings(c,selected=''){
    const f=c.form,employeeId=val(f,'employee_id'),taxYear=val(f,'tax_year'),result=await api(base+'/options/openings?'+new URLSearchParams({employee_id:employeeId,tax_year:taxYear}),undefined,{},c.valid);if(!live(c)||!result||val(f,'employee_id')!==employeeId||val(f,'tax_year')!==taxYear)return;c.openings=result.items;
    f.querySelector('[name="opening_id"]').closest('label').outerHTML=select('本单位核准年度期初','opening_id',result.items.map(x=>({id:x.id,label:x.fields.code+' · 从 '+x.fields.managed_from+' 接续'})),selected);
  }
  async function open(type,id){
    epoch++;context=null;reportCursor='';const valid=scope(),data=await api(base+'/'+type+'/'+id,undefined,{},valid);if(!valid()||!data)return;current=data;const d=data.data,f=d.fields;
    const pairs=type==='opening'?[['接续日期',f.managed_from],...Object.entries(f.opening).map(([k,v])=>[{income:'期初收入',exempt:'期初免税收入',withheld:'期初已预扣税额'}[k],money(v)+' 元'])]:type==='income'?[['实际日期',f.paid_on],['同日顺序',f.sequence],...Object.entries(f.amounts).map(([k,v])=>[{income:'实际收入',exempt:'实际免税收入',withheld:'实际已预扣税额'}[k],money(v)+' 元']),['员工扣款',money(f.deductions)+' 元'],['个人到账净额',money(f.net_paid)+' 元']]:[['核对开始',f.starts_on],['核对结束',f.ends_on],['无发生原因',f.zero_reason||'有已核准发生，按清单核对']];
    if(type==='income')pairs.unshift(['本次发生方式',settlementNames[f.settlement_mode||'bank']]);
    let html='<p>'+esc(data.employee.data.code+' · '+data.employee.data.name+' · '+f.tax_year+' · '+states[d.status])+'</p><div class="actions">'+data.actions.map(x=>btn('action',actions[x],'data-action="'+x+'"')).join(' ')+btn('report','保存Excel与中文报告')+(type==='opening'&&profile.operator&&d.approved?btn('new-coverage','核对接续发生区间'):'')+(d.replaces_id?btn('open','查看原版本','data-kind="'+type+'" data-id="'+d.replaces_id+'"'):'')+'</div><p>'+esc(data.mode==='self'?'查看本人原核准记录，实际适用口径请联系薪资经办核对。':data.check.message||data.check.error||(data.check.needs_recheck?'当前记录尚未核准或原依据待重核。':'当前原单与核准记录一致。'))+'</p>'+table(['项目','核对内容'],pairs.map(([a,b])=>'<tr>'+td(a)+td(b)+'</tr>'));
    if(data.mode==='payroll'&&type==='income'&&d.source?.basis.payment){const p=d.source.basis.payment;html+='<p>原实际付款：'+esc(p.payment_code)+' · 原工资批次：'+esc(d.source.basis.batch.code)+'</p>';}
    if(data.mode==='payroll'&&type==='income'&&d.source?.basis.zero_net){const z=d.source.basis.zero_net;html+='<p>零净额核对关联原工资费用：'+esc(z.accrual_code)+' · 不登记本次银行到账。</p>';}
    if(data.successors?.length)html+='<h3>后续更正记录</h3>'+data.successors.map(x=>btn('open',x.code+' · '+states[x.status],'data-kind="'+type+'" data-id="'+x.id+'"')).join(' ');
    html+='<h3>本记录原始依据</h3><ul>'+data.originals.map(x=>'<li>'+(x.error?esc(x.error):'<a href="'+base+'/'+type+'/'+id+'/originals/'+x.id+'">'+esc(x.filename)+'</a>')+'</li>').join('')+'</ul>';
    if(data.mode==='payroll')html+='<h3>修改、核准与作废记录</h3>'+table(['日期','办理','办理人','原因','原内容'],d.history.map((x,i)=>'<tr>'+td(x.at)+td(actions[x.action]||'补充原件')+td(x.actor.display_name)+td(x.reason)+'<td>'+btn('history','查看第 '+x.previous_version+' 版','data-index="'+i+'"')+'</td></tr>'));
    dialog(names[type]+' · '+f.name,html+'<section id="receipt-reports"><p>正在读取历史报告…</p></section>');await reports();
  }
  async function reports(append=false){
    const owner=current,valid=scope(true),result=await api(base+'/'+owner.kind+'/'+owner.id+'/reports'+(append&&reportCursor?'?'+new URLSearchParams({before:reportCursor}):''),undefined,{},valid);if(!valid()||!result||current!==owner)return;
    const rows=result.items.map(x=>'<tr>'+td(x.at)+td(x.source_version,true)+td(x.report_type==='cumulative'?'前期累计':'原记录核对')+'<td>'+['xlsx','html'].map(format=>'<a href="'+base+'/'+owner.kind+'/'+owner.id+'/reports/'+x.id+'/'+format+'">'+(format==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>').join('');
    if(append)$('#receipt-report-rows').insertAdjacentHTML('beforeend',rows);else $('#receipt-reports').innerHTML='<h3>历史报告</h3><div class="table-wrap"><table><thead><tr><th>保存时间</th><th>原版本</th><th>范围</th><th>下载</th></tr></thead><tbody id="receipt-report-rows">'+rows+'</tbody></table></div><div id="receipt-report-more"></div>';
    reportCursor=result.next||'';$('#receipt-report-more').innerHTML=reportCursor?btn('more-reports','更早的报告'):'';
  }
  function renderSnapshot(){
    $('#receipt-snapshot-body').innerHTML='<form id="payroll-receipt-snapshot-form" data-key="'+key()+'"><div class="business-form-grid">'+input('工号或姓名','employee_search','','search','maxlength="160"',false)+btn('snapshot-employees','查询员工')+select('员工','employee_id',[])+input('年度','tax_year',year,'number','min="2000" max="2099"')+btn('snapshot-openings','读取本年度期初')+select('核准年度期初','opening_id',[])+input('本次预计实际发生日期','income_on',today(),'date')+input('本次同日发生顺序','sequence',1,'number','min="1" max="999"')+'<button type="submit">核对本次之前累计来源</button></div></form><div id="receipt-snapshot-result"></div>';
    snapshotData=null;
  }
  async function employeeChoices(f,valid){const data=await api(base+'/employees?'+new URLSearchParams({q:val(f,'employee_search')}),undefined,{},valid);if(!valid()||!data)return;f.querySelector('[name="employee_id"]').closest('label').outerHTML=select('员工','employee_id',data.items.map(x=>({id:x.id,label:x.data.code+' · '+x.data.name})));}
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-payroll-receipt]');if(!b||b.disabled||!mounted||state.page!=='office-people')return;event.preventDefault();
    (async()=>{
      const a=b.dataset.payrollReceipt;
      if(a==='tab'){kind=b.dataset.kind;cursor='';await render();}
      else if(a==='next'){cursor=b.dataset.id;await render();}
      else if(a==='open')await open(b.dataset.kind,b.dataset.id);
      else if(a==='new-opening')await editor('opening');
      else if(a==='native')await OfficeBusinessUI.openPayroll();
      else if(a==='coverage-hint')notice('请先打开对应年度期初，再选择“核对接续发生区间”。');
      else if(a==='employees'&&live(context))await employeeChoices(context.form,context.valid);
      else if(a==='openings'&&live(context))await loadOpenings(context);
      else if(a==='coverage-options'&&live(context)){
        const c=context,f=c.form,signature=[val(f,'employee_id'),val(f,'tax_year'),val(f,'starts_on'),val(f,'ends_on')].join('|');
        const data=await api(base+'/options/coverage?'+new URLSearchParams({employee_id:val(f,'employee_id'),tax_year:val(f,'tax_year'),starts_on:val(f,'starts_on'),ends_on:val(f,'ends_on')}),undefined,{},c.valid);if(!live(c)||!data)return;if(signature!==[val(f,'employee_id'),val(f,'tax_year'),val(f,'starts_on'),val(f,'ends_on')].join('|'))return;c.coverageItems=data.items;c.coverageLoaded=signature;
        $('#receipt-coverage-items').innerHTML=data.items.length?table(['编号','实际日期','顺序','收入（元）','免税（元）','已预扣（元）'],data.items.map(x=>'<tr>'+td(x.code)+td(x.paid_on)+td(x.sequence,true)+td(money(x.amounts.income),true)+td(money(x.amounts.exempt),true)+td(money(x.amounts.withheld),true)+'</tr>')):'<p>该区间暂无已核准发生。请对照完整记录填写无发生原因并上传依据，不能按空清单直接确认无发生。</p>';
      }else if(a==='action'){
        const action=b.dataset.action;if(action==='edit'||action==='revise')await editor(current.kind,current,action==='revise');
        else if(action==='upload')form('upload','补充累计记录原始依据',input('本记录原件','file','','file','accept=".pdf,.jpg,.jpeg,.png,.txt,.docx"')+'<label class="check-row"><input name="employee_visible" type="checkbox">向本人提供这份原件</label>',{row:current});
        else form('action',actions[action],'<p>'+esc('办理“'+actions[action]+'”，原金额、核对记录及报告继续保留。')+'</p>',{row:current,action});
      }else if(a==='new-coverage')await editor('coverage',null,false,{employee:current.employee,openingId:current.id,managedFrom:current.data.fields.managed_from,taxYear:current.data.fields.tax_year});
      else if(a==='report')form('report','保存累计来源报告','<p>按当前可见内容保存新 Excel 与中文报告，旧报告继续保留。</p>',{row:current});
      else if(a==='more-reports')await reports(true);
      else if(a==='history'){
        const h=current.data.history[Number(b.dataset.index)],f=h.previous.fields;dialog('修改前累计记录 · 第 '+h.previous_version+' 版','<p>'+esc(f.code+' · '+f.name+' · '+states[h.previous.status])+'</p>'+table(['原项目','原值'],Object.entries(f).filter(([k,v])=>['managed_from','paid_on','sequence','deductions','net_paid','starts_on','ends_on','basis_reference','bank_line_reference','withholding_reference'].includes(k)).map(([k,v])=>'<tr>'+td({managed_from:'接续日期',paid_on:'实际日期',sequence:'同日顺序',deductions:'员工扣款',net_paid:'个人到账净额',starts_on:'核对开始',ends_on:'核对结束',basis_reference:'核对依据',bank_line_reference:'个人回单定位',withholding_reference:'已预扣依据'}[k])+td(v)+'</tr>'))+table(['原金额项目','金额（元）'],Object.entries(f.opening||f.amounts||{}).map(([k,v])=>'<tr>'+td({income:'收入',exempt:'免税收入',withheld:'已预扣税额'}[k])+td(money(v),true)+'</tr>'))+btn('open','返回当前记录','data-kind="'+current.kind+'" data-id="'+current.id+'"'));
      }else if(a==='snapshot-employees'){const f=$('#payroll-receipt-snapshot-form');await employeeChoices(f,scope());}
      else if(a==='snapshot-openings'){
        const f=$('#payroll-receipt-snapshot-form'),valid=scope(),data=await api(base+'/options/openings?'+new URLSearchParams({employee_id:val(f,'employee_id'),tax_year:val(f,'tax_year')}),undefined,{},valid);if(!valid()||!data)return;
        f._openings=data.items;f.querySelector('[name="opening_id"]').closest('label').outerHTML=select('核准年度期初','opening_id',data.items.map(x=>({id:x.id,label:x.fields.code+' · 从 '+x.fields.managed_from+' 接续'})));
      }else if(a==='snapshot-report'){
        if(!snapshotData)throw Error('请先查询并核对本次累计来源。');
        form('cumulative-report','保存前期累计来源报告','<p>保存当前累计金额、计入发生、排除原因及区间核对依据，历史报告继续保留。</p>',{snapshot:snapshotData});
      }
    })().catch(e=>notice(e.message,true));
  });
  document.addEventListener('change',event=>{
    const f=event.target.closest('#payroll-receipt-form');if(!f||!live(context)||context.kind!=='income'||event.target.name!=='payment_id')return;
    const p=context.payments.find(x=>x.id===event.target.value);if(!p)return;
    f.elements.opening_id.value='';context.openings=[];
  });
  document.addEventListener('change',event=>{
    const f=event.target.closest('#payroll-receipt-form');if(!f||!live(context)||f._saving)return;
    if(event.target.name==='settlement_mode')incomeVisibility(context);
    if(context.type==='record'&&context.kind==='income'&&event.target.name==='paid_on'&&!context.row&&val(f,'paid_on'))f.elements.tax_year.value=val(f,'paid_on').slice(0,4);
    if(['employee_id','tax_year','paid_on'].includes(event.target.name)&&context.openings){context.openings=[];if(f.elements.opening_id)f.elements.opening_id.value='';context.coverageLoaded=null;}
  });
  document.addEventListener('submit',event=>{
    const f=event.target;if(!mounted||state.page!=='office-people'||!['payroll-receipt-form','payroll-receipt-search','payroll-receipt-snapshot-form'].includes(f.id))return;event.preventDefault();
    if(f.id==='payroll-receipt-search'){year=val(f,'year');q=val(f,'q').trim();cursor='';render().catch(e=>notice(e.message,true));return;}
    if(f.id==='payroll-receipt-snapshot-form'){
      const valid=scope(),opening=f._openings?.find(x=>x.id===val(f,'opening_id'));if(!opening||opening.fields.employee_id!==val(f,'employee_id')||opening.fields.tax_year!==Number(val(f,'tax_year'))){notice('请先读取并选择当前员工年度期初。',true);return;}
      const incomeOn=val(f,'income_on'),sequence=Number(val(f,'sequence')),number=++snapshotRequest;api(base+'/snapshot?'+new URLSearchParams({opening_id:opening.id,income_on:incomeOn,sequence:String(sequence)}),undefined,{},valid).then(data=>{if(!valid()||!data||number!==snapshotRequest)return;snapshotData={data,opening,incomeOn,sequence};$('#receipt-snapshot-result').innerHTML=table(['来源','收入（元）','免税收入（元）','已预扣税额（元）'],[['opening','本单位期初'],['managed','接续后已核准发生'],['this_employer','本单位前期累计']].map(([k,label])=>'<tr>'+td(label)+td(money(data.totals[k].income),true)+td(money(data.totals[k].exempt),true)+td(money(data.totals[k].withheld),true)+'</tr>'))+'<p>'+esc(incomeOn+' 第 '+sequence+' 笔之前的本单位前期来源；扣除资格与具体税额仍须按原依据另行核对。')+'</p><h3>计入的个人发生</h3>'+table(['发生编号','发生方式','实际日期','顺序','收入（元）','免税（元）','已预扣（元）','原记录'],data.included.map(x=>'<tr>'+td(x.code)+td(settlementNames[x.settlement_mode||'bank'])+td(x.paid_on)+td(x.sequence,true)+td(money(x.amounts.income),true)+td(money(x.amounts.exempt),true)+td(money(x.amounts.withheld),true)+'<td>'+btn('open','查看原发生','data-kind="income" data-id="'+x.id+'"')+'</td></tr>'))+'<h3>未计入及原版本</h3>'+table(['发生编号','排除原因','原记录'],data.excluded.map(x=>'<tr>'+td(x.code)+td(x.reason)+'<td>'+btn('open','查看原记录','data-kind="income" data-id="'+x.id+'"')+'</td></tr>'))+'<h3>完整区间核对</h3>'+table(['区间编号','核对日期','原记录'],data.coverage.map(x=>'<tr>'+td(x.code)+td(x.starts_on+' 至 '+x.ends_on)+'<td>'+btn('open','查看原区间','data-kind="coverage" data-id="'+x.id+'"')+'</td></tr>'))+btn('snapshot-report','保存累计Excel与中文报告');}).catch(e=>notice(e.message,true));return;
    }
    if(!live(context)||f._saving)return;const c=context;const frozen=[...f.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);f._saving=true;frozen.forEach(([x])=>x.disabled=true);
    (async()=>{
      let path='',fields={},version=c.row?.version||0,type=c.row?.kind||c.kind;
      if(c.type==='upload'){
        const file=f.elements.file.files[0];if(!file)throw Error('请选择本记录原件。');const response=await fetch(base+'/'+c.row.kind+'/'+c.row.id+'/originals',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':c.csrf,'X-Command-Key':f.dataset.key,'X-Record-Version':String(c.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(val(f,'reason')),'X-Employee-Visible':String(Boolean(f.elements.employee_visible.checked))},body:file});const result=await response.json();if(!live(c))return;if(!response.ok)throw Error(typeof result.detail==='string'?result.detail:'原件未保存，请重新核对。');context=null;dialogMark=null;$('#detail').close();await open(c.row.kind,c.row.id);return;
      }
      if(c.type==='record'){
        fields={...Object.fromEntries(['code','name','employee_id'].map(k=>[k,val(f,k)])),tax_year:Number(val(f,'tax_year')),currency:'CNY'};
        const readAmounts=prefix=>Object.fromEntries(['income','exempt','withheld'].map(k=>[k,val(f,prefix+k)]));
        if(c.kind==='opening')Object.assign(fields,{managed_from:val(f,'managed_from'),opening:readAmounts('opening_'),basis_reference:val(f,'basis_reference')});
        else{
          if(!c.openings.some(x=>x.id===val(f,'opening_id')&&x.fields.employee_id===fields.employee_id&&x.fields.tax_year===fields.tax_year))throw Error('请重新读取并选择当前员工年度期初。');
          fields.opening_id=val(f,'opening_id');
          if(c.kind==='income'){
            const zero=val(f,'settlement_mode')==='zero_net',payment=c.payments.find(x=>x.id===val(f,'payment_id')),accrual=c.zeroAccruals.find(x=>x.id===val(f,'zero_accrual_id'));if(!zero&&!payment)throw Error('请选择原批次已登记的工资实际付款。');if(zero&&!accrual)throw Error('请选择原批次已入账的工资费用。');
            Object.assign(fields,{batch_id:c.batchId,batch_version:c.batchVersion,settlement_mode:zero?'zero_net':'bank',payment_id:zero?null:payment.id,payment_version:zero?null:payment.version,zero_accrual_id:zero?accrual.id:null,zero_accrual_version:zero?accrual.version:null,settlement_reference:zero?val(f,'settlement_reference'):null,settlement_original_id:zero?(val(f,'settlement_original_id')||null):null,paid_on:val(f,'paid_on'),sequence:Number(val(f,'sequence')),amounts:readAmounts('amounts_'),...Object.fromEntries(['deductions','net_paid','withholding_reference'].map(k=>[k,val(f,k)])),bank_line_reference:zero?null:val(f,'bank_line_reference'),bank_original_id:zero?null:(val(f,'bank_original_id')||null),withholding_original_id:val(f,'withholding_original_id')||null});
          }else{
            const signature=[fields.employee_id,String(fields.tax_year),val(f,'starts_on'),val(f,'ends_on')].join('|');if(c.coverageLoaded!==signature)throw Error('请按当前员工、年度和日期重新读取完整发生清单。');
            Object.assign(fields,{starts_on:val(f,'starts_on'),ends_on:val(f,'ends_on'),receipts:c.coverageItems.map(x=>({id:x.id,approved_version:x.approved_version,sha256:x.sha256})),basis_reference:val(f,'basis_reference'),zero_reason:val(f,'zero_reason')||null});
          }
        }
        path=c.row?'/'+c.kind+'/'+c.row.id+'/actions/'+(c.revise?'revise':'edit'):'/'+c.kind;version=c.revise?c.row.version:c.row?.version||0;
      }else if(c.type==='action')path='/'+type+'/'+c.row.id+'/actions/'+c.action;
      else if(c.type==='report')path='/'+type+'/'+c.row.id+'/reports';
      else if(c.type==='cumulative-report'){type='opening';version=c.snapshot.opening.version;fields={income_on:c.snapshot.incomeOn,sequence:c.snapshot.sequence,snapshot_sha256:c.snapshot.data.view_sha256};path='/opening/'+c.snapshot.opening.id+'/reports';}
      const data=await api(base+path,{key:f.dataset.key,version,reason:val(f,'reason'),fields},{},c.valid);if(!live(c)||!data)return;
      context=null;dialogMark=null;snapshotData=null;$('#receipt-snapshot-result')?.replaceChildren();$('#detail').close();notice('累计来源办理已保存，原记录和历史报告继续保留。');await open(type,c.type==='cumulative-report'?c.snapshot.opening.id:c.type==='report'?c.row.id:data.id);
    })().catch(e=>notice(e.message,true)).finally(()=>{f._saving=false;frozen.forEach(([x,disabled])=>{if(x.isConnected)x.disabled=disabled;});});
  });
  function leave(){mounted=false;epoch++;snapshotRequest++;profile=null;current=null;context=null;snapshotData=null;kind='opening';q='';year='';cursor='';reportCursor='';if(dialogMark===state.dialogGeneration){if($('#detail').open)$('#detail').close();$('#dialog-body').replaceChildren();}dialogMark=null;}
  let probing=false;
  async function probe(){if(probing||!mounted||!profile||state.page!=='office-people'||context?.form?._saving)return;const valid=scope(),old=profile,pinned=current;probing=true;try{const data=await api(base+'/profile',undefined,{},valid);if(!valid()||!data)return;let changed=[old.operator,old.reviewer,old.employee?.id,old.binding_version].join('|')!==[data.operator,data.reviewer,data.employee?.id,data.binding_version].join('|');if(!changed&&pinned&&dialogMark===state.dialogGeneration&&$('#detail').open){const access=await api(base+'/'+pinned.kind+'/'+pinned.id+'/access',undefined,{},valid);if(!valid()||!access)return;changed=access.mode!==pinned.mode||access.version!==pinned.version||pinned.actions.some(x=>!access.actions.includes(x));}if(changed){leave();$('#office-people-body').replaceChildren();$('#page-actions').replaceChildren();notice('薪资岗位或本人关联已有变化，请重新打开当前可见累计记录。',true);}}catch(e){if(valid()&&[401,403,404].includes(e.status)){leave();$('#office-people-body').replaceChildren();$('#page-actions').replaceChildren();notice('当前账号已不能查看原累计资料，请重新打开本人可见记录。',true);}}finally{probing=false;}}
  setInterval(()=>{void probe();},15000);
  for(const event of ['input','change'])document.addEventListener(event,e=>{if(e.target.closest('#payroll-receipt-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();if(e.target.closest('#payroll-receipt-snapshot-form')){const f=e.target.closest('form');if(['employee_id','tax_year'].includes(e.target.name)){f._openings=[];f.elements.opening_id.value='';}snapshotRequest++;snapshotData=null;$('#receipt-snapshot-result')?.replaceChildren();}});
  document.addEventListener('DOMContentLoaded',()=>$('#detail').addEventListener('close',()=>{if(dialogMark===state.dialogGeneration&&!$('#detail').open){epoch++;current=null;context=null;dialogMark=null;$('#dialog-body').replaceChildren();}}));
  window.addEventListener('pagehide',leave);
  return {render,open,leave,async fromBatch(batchId,employee){await editor('income',null,false,{batchId,employee});}};
})();
