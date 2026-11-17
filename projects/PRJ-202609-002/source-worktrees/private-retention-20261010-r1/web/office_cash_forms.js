'use strict';
window.OfficeCashForms=(()=>{
  let context=null,epoch=0;const ui=()=>OfficeBusinessUI;
  const labels={native_cash_journal:'原资金分类入账',native_cash_link:'原资金关联已有入账'};
  const directions={payment:'付款',receipt:'收款',refund_in:'原付款收回',refund_out:'退回原收款'};
  const controls=['bank','inventory','grni','payable','receivable','advance','customer_advance','fixed_asset','depreciation','expense_payable','payroll_payable','payroll_deductions','payroll_other_deductions','employee_advance_receivable','profit_result','input_tax','output_tax','purchase_variance','cost_of_sales','payroll_expense','payroll_social_expense','opening_equity'];
  const val=(f,name)=>f.querySelector('[name="'+name+'"]')?.value||'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const options=(rows,value='')=>'<option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===value?'selected':'')+'>'+esc(x.label)+'</option>').join('');
  const select=(label,name,rows,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'>'+options(rows,value)+'</select></label>';
  const button=(action,label)=>'<button type="button" data-cash-form="'+action+'">'+esc(label)+'</button>';
  const live=()=>context&&context.epoch===epoch&&context.valid()&&context.form.isConnected;
  const refs=(values={})=>Object.entries({organization:'组织',supplier:'供应商',project:'项目',cost_center:'成本中心'}).map(([k,label])=>select(label,'ref_'+k,ui().profile().masters[k].map(x=>({id:x.id,label:x.code+' · '+x.name})),values[k]?.id||'',false)).join('');
  function line(raw={}){
    const c=context,refund=Boolean(c.source?.source.parent_id),parents=c.parent?.data.cash_slots||[];
    return '<fieldset data-cash-line="'+esc(raw.id||key())+'"><legend>分类明细</legend><div class="business-form-grid">'+(refund?
      select('退款对应原分类','parent_line_id',parents.map(x=>({id:x.id,label:x.summary+' · '+x.account+' · 原金额 '+x.amount+' 元'})),raw.parent_line_id||''):
      select('分类科目','account',ui().profile().accounts.filter(x=>c.advance||c.returning?x.data.purpose==='employee_advance_receivable':!controls.includes(x.data.purpose)).map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),raw.account||''))+
      input('本次金额（元）','amount',raw.amount||'','number','min="0.01" step="0.01"')+input('分类说明','summary',raw.summary||'','text','maxlength="200"')+'</div>'+button('remove','移除此明细')+'</fieldset>';
  }
  function renderLines(lines=[]){$('#cash-classification-lines').innerHTML=(lines.length?lines:[{}]).map(line).join('');if(context.advance||context.returning)$('#cash-classification-lines').querySelectorAll('[data-cash-form="remove"]').forEach(x=>x.remove());}
  async function readSource(){
    const c=context,id=val(c.form,'source_id');if(!id)throw Error('请先选择一笔已确认的原资金。');
    const request=c.request=(c.request||0)+1;c.source=null;c.parent=null;$('#cash-source-note').textContent='正在读取原资金与已有关联…';
    const result=await api(ui().base+'/cash-sources/'+encodeURIComponent(id),undefined,{},c.valid);if(!live()||c!==context||request!==c.request||!result)return;
    c.source=result;const f=result.source;
    $('#cash-source-note').textContent=f.reference+' · '+directions[f.direction]+' · '+f.party+' · 原金额 '+f.amount+' 元 · 未分配可用 '+result.available+' 元。';
    if(c.kind==='native_cash_link')c.form.elements.native_purchase_allocation_id.innerHTML=options(result.allocations.map(x=>({id:x.id,label:x.purchase_code+' · 尚未关联 '+x.unlinked+' 元'})),c.row?.data.native_purchase_allocation_id||'');
    const refund=Boolean(f.parent_id);c.form.elements.refund_of.closest('label').hidden=!refund;c.form.elements.refund_of.required=refund;
    if(refund){
      const parents=await api(ui().base+'/cash-parents/'+encodeURIComponent(f.parent_id),undefined,{},c.valid);if(!live()||c!==context||request!==c.request||!parents)return;
      c.parents=parents.items;c.form.elements.refund_of.innerHTML=options(c.parents.map(x=>({id:x.id,label:x.data.code+' · '+ui().labels[x.kind.replace('erp_business_','')]+' · '+x.data.total+' 元'})),c.row?.data.refund_of||'');
      c.parent=c.parents.find(x=>x.id===val(c.form,'refund_of'))||null;
    }else{c.parents=[];c.form.elements.refund_of.value='';}
    if(c.kind==='native_cash_journal'){
      $('#cash-classification-refs').hidden=refund;
      renderLines(c.row?.data.native_cash_id===id?c.row.data.cash_slots:[]);
    }
  }
  async function open(kind,row=null,seed={},outer=()=>true){
    const n=++epoch,p=ui().profile(),d=row?.data||{};
    let advance=seed.employeeAdvance||null,returning=seed.employeeAdvanceReturn||null;
    if(d.employee_advance_request_id){advance=await api('/api/erp/office/employee-advances/'+encodeURIComponent(d.employee_advance_request_id)+'/funding-options',undefined,{},outer);if(n!==epoch||!outer()||!advance)return;}
    const choices=await api(ui().base+'/cash-sources?limit=100',undefined,{},outer);if(n!==epoch||!outer()||!choices)return;
    const sourceID=d.native_cash_id||seed.sourceId||'';
    const rows=choices.items.filter(x=>returning?x.company_assigned&&['receipt','refund_in'].includes(x.direction):!advance||x.company_assigned&&x.direction==='payment').map(x=>({id:x.id,label:x.reference+' · '+directions[x.direction]+' · '+x.party+' · '+x.amount+' 元'}));
    if(sourceID&&!rows.some(x=>x.id===sourceID))rows.push({id:sourceID,label:d.native_cash_reference||'已选原资金，读取后核对'});
    const banks=p.accounts.filter(x=>x.data.purpose==='bank');
    let html='<p>'+(kind==='native_cash_link'?'选择已经入账的原单或凭证。本次只保存资金对应关系，保留原记账日期。':'沿已确认原资金逐项分类记账；报销、采购、薪资及公司往来请先从相应业务办理。')+'</p><form id="cash-accounting-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+
      input('查找原资金','source_query','','search','maxlength="160"',false)+button('find-source','查询原资金')+select('已确认原资金','source_id',rows,sourceID)+button('read-source','读取原资金')+'</div><p id="cash-source-note">请读取原资金后核对金额、对方和已有分配。</p>'+
      '<div class="business-form-grid">'+input('办理日期','posting_date',d.posting_date||today(),'date')+select('银行科目','bank_account',banks.map(x=>({id:x.data.code,label:x.data.code+' · '+x.data.name})),d.bank_account||'')+select('退款对应原分类或关联','refund_of',[],d.refund_of||'',false)+'</div>';
    if(kind==='native_cash_journal')html+='<div id="cash-classification-refs" class="business-form-grid">'+refs(d.references)+'</div><div id="cash-classification-lines"></div>'+button('add','添加分类明细');
    else html+='<div class="business-form-grid">'+select('已有入账类型','target_kind',Object.entries({payment:'采购付款与退款',purchase_advance:'采购预付与退回',sale_collection:'客户收款与退款',sale_advance:'客户预收与退款',payroll_settlement:'薪资付款与收回',asset_disposal:'资产处置回收款',manual_journal:'普通记账凭证'}).map(([id,label])=>({id,label})),d.target_kind||'payment')+
      input('查找原单编号','target_query','','search','maxlength="160"',false)+button('find-target','查询已有入账')+select('对应已入账原单','target_document_id',d.target_document_id?[{id:d.target_document_id,label:d.target_code}]:[],d.target_document_id||'')+
      select('原采购资金分配（如适用）','native_purchase_allocation_id',[],d.native_purchase_allocation_id||'',false)+'</div><p id="cash-target-note">不选择原采购分配时，使用原资金未分配金额。已有采购分配只关联对应凭证，不再占用一次资金。</p>';
    html+='<label>资金对方与业务对应依据<textarea name="party_relation" minlength="6" maxlength="1000" required>'+esc(d.party_relation||'')+'</textarea></label><label>本次办理原因<textarea name="reason" minlength="6" maxlength="1000" required>'+esc(d.reason||'')+'</textarea></label><p>沿用原资金已确认原件；保存后可补充分类依据，再提交其他审批人核对。</p><button type="submit">保存待审批草稿</button></form>';
    openDialog(labels[kind],html,'office-business');
    context={kind,row,advance,returning,epoch:n,form:$('#cash-accounting-form'),valid:ui().scope(true),source:null,parent:null,parents:[],request:0};
    if(advance){$('#cash-accounting-form').insertAdjacentHTML('afterbegin','<p>'+esc('批准申请 '+advance.code+' · 本申请尚可关联 '+advance.available+' 元。员工发放单列借款应收科目，原款及付款对方须与申请员工对应。')+'</p>');$('#cash-accounting-form').querySelector('[data-cash-form="add"]')?.remove();}
    if(returning){$('#cash-accounting-form').insertAdjacentHTML('afterbegin','<p>'+esc('借款归还 '+returning.code+' · 当前可归还 '+returning.available+' 元。请选择实际收回的人民币资金，原发放申请、员工应收和历史会计凭证将保留。')+'</p>');$('#cash-accounting-form').querySelector('[data-cash-form="add"]')?.remove();}
    if(sourceID)await readSource();else if(kind==='native_cash_journal')renderLines();
  }
  document.addEventListener('change',event=>{
    if(!live()||!event.target.closest('#cash-accounting-form'))return;const c=context;
    if(!c.form._saving)c.form.dataset.key=key();
    if(event.target.name==='source_id'){c.source=null;c.parent=null;c.request++;$('#cash-source-note').textContent='来源已更换，请重新读取。';}
    if(event.target.name==='refund_of'){c.parent=c.parents.find(x=>x.id===event.target.value)||null;if(c.kind==='native_cash_journal')renderLines();}
    if(event.target.name==='target_kind')c.form.elements.target_document_id.innerHTML=options([]);
  });
  document.addEventListener('input',event=>{if(live()&&event.target.closest('#cash-accounting-form')&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-cash-form]');if(!b||b.disabled||!live())return;event.preventDefault();const c=context;
    (async()=>{
      if(b.dataset.cashForm==='read-source')await readSource();
      else if(b.dataset.cashForm==='add')$('#cash-classification-lines').insertAdjacentHTML('beforeend',line());
      else if(b.dataset.cashForm==='remove')b.closest('[data-cash-line]').remove();
      else if(b.dataset.cashForm==='find-source'){
        const result=await api(ui().base+'/cash-sources?'+new URLSearchParams({q:val(c.form,'source_query'),limit:'100'}),undefined,{},c.valid);if(!live()||c!==context||!result)return;
        const found=result.items.filter(x=>!c.advance||x.company_assigned&&x.direction==='payment');c.source=null;c.request++;c.form.elements.source_id.innerHTML=options(found.map(x=>({id:x.id,label:x.reference+' · '+x.party+' · '+directions[x.direction]+' · '+x.amount+' 元'})));
        $('#cash-source-note').textContent='找到 '+found.length+' 笔可选原资金。'+(result.next?'还有更多，请用完整编号缩小范围。':'')+'选择后读取原资金。';
      }else if(b.dataset.cashForm==='find-target'){
        const kind=val(c.form,'target_kind');if(!kind)throw Error('请选择已有入账类型。');
        const result=await api(ui().base+'/documents/'+kind+'?'+new URLSearchParams({q:val(c.form,'target_query'),status:'posted',limit:'100'}),undefined,{},c.valid);if(!live()||c!==context||!result||kind!==val(c.form,'target_kind'))return;
        c.form.elements.target_document_id.innerHTML=options(result.items.map(x=>({id:x.id,label:x.data.code+' · '+x.data.posting_date+' · '+(x.data.bank_reference||x.data.title||'已入账原单')})));
        $('#cash-target-note').textContent='找到 '+result.items.length+' 项，保存时核对银行方向、完整金额和原单关系。'+(result.next?'还有更多，请用完整编号缩小范围。':'');
      }
      if(live()&&c===context)c.form.dataset.key=key();
    })().catch(error=>notice(error.message,true));
  });
  document.addEventListener('submit',event=>{
    const form=event.target;if(form.id!=='cash-accounting-form'||!live())return;event.preventDefault();if(form._saving)return;const c=context;
    (async()=>{
      if(!c.source||c.source.source.id!==val(form,'source_id'))throw Error('请先读取当前选择的原资金。');
      const fields={source_id:c.source.source.id,source_version:c.source.source.version,posting_date:val(form,'posting_date'),bank_account:val(form,'bank_account'),refund_of:val(form,'refund_of')||null,party_relation:val(form,'party_relation')};
      if(c.advance)Object.assign(fields,{employee_advance_request_id:c.advance.request_id,employee_advance_approved_version:c.advance.approved_version});
      if(c.returning)Object.assign(fields,{employee_advance_return_of:c.returning.funding_id,employee_advance_loan_basis:c.returning.loan_basis,employee_advance_return_request_id:c.returning.request_id});
      if(c.kind==='native_cash_journal'){
        fields.references=c.source.source.parent_id?{}:Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,val(form,'ref_'+k)||null]));
        fields.lines=[...form.querySelectorAll('[data-cash-line]')].map(el=>({id:el.dataset.cashLine,amount:val(el,'amount'),summary:val(el,'summary'),...(c.source.source.parent_id?{parent_line_id:val(el,'parent_line_id')}:{account:val(el,'account')})}));
      }else Object.assign(fields,{target_document_id:val(form,'target_document_id'),native_purchase_allocation_id:val(form,'native_purchase_allocation_id')||null});
      const body={key:form.dataset.key,version:c.row?.version||0,reason:val(form,'reason'),fields};
      const frozen=[...form.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);form._saving=true;frozen.forEach(([x])=>x.disabled=true);
      try{const result=await api(ui().base+(c.row?'/record/'+c.kind+'/'+c.row.id+'/actions/edit':'/create/'+c.kind),body,{},c.valid);if(live()&&c===context&&result)await ui().saved(result);}
      finally{form._saving=false;frozen.forEach(([x,disabled])=>x.disabled=disabled);}
    })().catch(error=>notice(error.message,true));
  });
  function documentBody(row){
    const d=row.data,k=row.kind.replace('erp_business_','');if(!labels[k])return '';
    return (d.employee_advance_request_id?'<p>'+esc('员工资金发放 · 原申请 '+d.employee_advance_request_code)+' <button type="button" data-biz="advance-request" data-id="'+esc(d.employee_advance_request_id)+'">查看原申请与借款记录</button></p>':'')+'<p>'+esc(directions[d.direction])+' · 原对方 '+esc(d.native_party)+' · 原资金日期 '+esc(d.native_occurred_on)+'</p><p>'+
      esc(k==='native_cash_link'?'关联已有入账，本单不再生成分录。原凭证日期 '+d.linked_posting_date:'按核准分类沿原资金记账。')+'</p><p>'+esc(d.party_relation)+'</p><p>'+esc(d.coverage==='purchase_allocation'?'使用原采购已分配金额，不再占用一次资金。':'使用原资金尚未分配金额。')+'</p>'+ui().table(['分类明细','科目','金额（元）','方向','原归属'],d.cash_slots.map(x=>'<tr>'+ui().td(x.summary)+ui().td(x.account)+ui().td(ui().money(x.amount),true)+ui().td(x.counter_debit?'借方':'贷方')+ui().td(Object.values(x.references).filter(Boolean).map(r=>r.name).join(' · '))+'</tr>'))+
      '<h3>沿用的资金依据</h3>'+((d.private_originals_policy==='payroll_admin'&&!ui().profile()?.roles.includes('ADMIN'))?'<p>薪资资金原件请由有权限的管理员核对。</p>':'<ul>'+d.native_originals.map(x=>'<li><a href="'+ui().base+'/cash-originals/'+encodeURIComponent(row.id)+'/'+encodeURIComponent(x.id)+'">'+esc(x.filename)+'</a> · '+esc(x.reason)+'</li>').join('')+'</ul>');
  }
  return {open,documentBody};
})();
