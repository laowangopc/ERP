'use strict';
window.OfficeMoneyUI=(()=>{
  const {input,textarea,table,cell,baseFields}=OfficeUI.controls;
  const directions={payment:'付款',receipt:'收款',refund_in:'收到退款',refund_out:'退还收款'};
  const states={draft:'待核对',confirmed:'已确认',void:'更正作废'};
  const endpoint='/api/erp/office/finance';
  let collection='entries',query='',cursor='',epoch=0,entry=null,account=null,caseInfo=null,choices=[],accounts=[];
  const key=()=>crypto.randomUUID();
  function context(dialog=false){
    const c={epoch,csrf:state.csrf,nav:state.navigationGeneration,page:state.page,dialog:state.dialogGeneration};
    return ()=>epoch===c.epoch&&state.csrf===c.csrf&&state.navigationGeneration===c.nav&&state.page===c.page&&
      (!dialog||(state.dialogGeneration===c.dialog&&$('#detail').open&&state.dialogOwner==='office-money'));
  }
  const url=(kind,id='',action='')=>endpoint+'/'+kind+(id?'/'+encodeURIComponent(id):'')+(action?'/'+action:'');
  const accountName=row=>row.data.code+' · '+row.data.name+(row.data.tail?' · 尾号 '+row.data.tail:'');
  const button=(label,action,id='')=>`<button type="button" data-money="${action}" data-id="${esc(id)}">${esc(label)}</button>`;
  const agree='<label class="check-row"><input type="checkbox" name="confirmed" required>我已核对实际发生的资金事实、依据和本次操作</label>';
  async function render(){
    epoch++;entry=null;account=null;const valid=context();
    heading('财务登记','登记线下已发生的资金事实；更正或解除归属不会撤销银行交易。','');
    $('#content').innerHTML='<p>正在读取财务记录…</p>';
    try{
      const who=await api('/api/erp/office/profile',undefined,{},valid);
      if(!valid()||!who)return;state.identity.roles=who.roles;applyOfficeNavigation();
      const result=await api(url(collection)+'?'+new URLSearchParams({q:query,...(cursor?{before:cursor}:{})}),undefined,{},valid);
      if(!valid()||!result)return;
      $('#page-actions').innerHTML=collection==='entries'?button('登记实际收付款','new-entry'):(result.can_manage_accounts?button('登记财务账户','new-account'):'');
      const rows=result.items.map(row=>collection==='entries'?`<tr>${cell(row.data.facts.reference)}${cell(row.data.facts.party)}${cell(directions[row.data.facts.direction])}${cell(row.data.facts.amount)}${cell(states[row.data.status])}<td>${button('查看与核对','entry',row.id)}</td></tr>`:
        `<tr>${cell(row.data.code)}${cell(row.data.name)}${cell(row.data.tail?'尾号 '+row.data.tail:'未填尾号')}${cell(row.data.status==='active'?'正在使用':'已暂停')}<td>${button('查看资料','account',row.id)}</td></tr>`);
      $('#content').innerHTML=`<section class="panel"><div class="actions">${button('收付款台账','entries')}${button('财务账户','accounts')}</div><form id="office-money-search">${input('流水编号、对方或账户名称','q',query,'search','maxlength="160"',false)}<button type="submit">查询</button>${button('回到最新','reset')}</form>${table(collection==='entries'?['流水编号','对方','方向','金额（元）','状态','办理']:['账户编号','名称','尾号','状态','办理'],rows)}${result.next?button('下一页','next',result.next):''}</section>`;
    }catch(error){if(valid()){notice(error.message,true);$('#content').innerHTML='<p>暂时无法打开财务登记，请重试或联系管理员核对权限。</p>';}}
  }
  async function openEntry(id){
    epoch++;const valid=context(),result=await api(url('entries',id),undefined,{},valid);
    if(!valid()||!result)return;entry=result;account=null;
    const row=result.entry,d=row.data,f=d.facts,snapshot=d.account_snapshot;
    let accounting=null,accountingError='';
    if(d.status==='confirmed')try{accounting=await api('/api/erp/office/business-core/cash-sources/'+encodeURIComponent(id),undefined,{},valid);}catch(error){accountingError=error.message;}
    if(!valid())return;
    const accountCaption=snapshot?snapshot.name+(snapshot.tail?' · 尾号 '+snapshot.tail:''):f.account;
    const allocations=[...result.purchase_allocations.map(a=>({...a,kind:'purchase',target:a.data.purchase_id})),...result.reimbursement_allocations.map(a=>({...a,kind:'reimbursement',target:a.data.claim_id}))];
    openDialog(directions[f.direction]+' · '+f.reference,`<p>${esc(f.party)} · ${esc(f.amount)} 元 · ${esc(states[d.status])}</p><p>${esc(accountCaption)} · ${esc(f.occurred_on)} · ${esc(f.purpose)}</p>
      <div class="actions">${d.status==='confirmed'&&accounting?button('分类入账','classify')+button('关联已有入账','link-accounting'):''}${result.can_upload?button('补充资金原件','upload'):''}${d.status==='draft'?button('确认资金事实','confirm'):''}${d.status!=='void'?button('更正作废登记','void'):button('更正并重新登记','correct')}</div>
      <p class="note-block">实际退款应另建退款记录，选择原收付款。登记错误须先解除业务归属，再更正作废。</p>
      <h3>原件</h3><ul>${result.originals.map(file=>file.error?`<li>${esc(file.error)}</li>`:`<li><a href="${url('entries',id)+'/originals/'+encodeURIComponent(file.id)}">${esc(file.filename)}</a> · ${esc(file.reason)}</li>`).join('')||'<li>尚未上传资金原件。</li>'}</ul>
      <h3>资金归属与历史</h3>${table(['业务类型','金额（元）','状态','办理'],allocations.map(a=>`<tr>${cell(a.kind==='purchase'?'采购':'报销')}${cell(a.data.amount)}${cell(a.data.status==='active'?'有效':'已解除，历史保留')}<td><button data-money="case" data-id="${esc(a.target)}" data-kind="${a.kind}">查看申请</button></td></tr>`))}
      <h3>会计分类与关联</h3>${accountingError?'<p>'+esc(accountingError)+'</p>':''}${table(['办理单','金额（元）','处理状态','查看'],(accounting?.accounting||[]).map(a=>`<tr>${cell(a.code)}${cell(a.amount)}${cell(!a.active?'已撤销，历史保留':a.state==='reserved'?'待审批':a.kind==='native_cash_link'?'已关联原凭证':'已分类入账')}<td><button type="button" data-money="accounting-record" data-id="${esc(a.id)}">查看原单与历史</button></td></tr>`))}
      <h3>办理记录</h3>${table(['事项','经办人','日期','意见或原因'],d.history.map(event=>`<tr>${cell({confirm:'确认资金事实',void:'更正作废',correct:'更正并重新核对',allocate:'分配到采购',release:'解除采购归属'}[event.action]||'办理记录')}${cell(event.actor_identity?.display_name||event.actor)}${cell(event.occurred_on)}${cell(event.note)}</tr>`))}`,'office-money');
  }
  async function openAccount(id){
    epoch++;const valid=context(),row=await api(url('accounts',id),undefined,{},valid);if(!valid()||!row)return;account=row;
    const d=row.data,manage=row.can_manage_accounts;
    openDialog('财务账户 · '+d.code,`<p>${esc(accountName(row))} · ${esc(d.bank||'未填银行')} · ${d.status==='active'?'正在使用':'已暂停新登记'}</p><p>更名或暂停保留原流水的账户资料，不会关闭银行账户。</p>
      <div class="actions">${manage?button('更改名称','rename')+button(d.status==='active'?'暂停新登记':'恢复使用',d.status==='active'?'pause':'resume'):''}</div>
      ${table(['事项','经办人','记录时间','说明'],d.history.map(event=>`<tr>${cell({create:'登记账户',rename:'更改名称',pause:'暂停新登记',resume:'恢复使用'}[event.action]||'账户办理')}${cell(event.actor_identity?.display_name||event.actor)}${cell(event.at)}${cell(event.note)}</tr>`))}`,'office-money');
  }
  function accountForm(action){
    const row=account,d=row?.data||{};
    let fields=action==='new-account'?input('账户编号','code','','text','pattern="[A-Za-z][A-Za-z0-9_-]{1,31}" maxlength="32"')+input('账户名称','name','','text','minlength="2" maxlength="80"')+input('银行名称（可选）','bank','','text','maxlength="80"',false)+input('尾号（可选，仅四位）','tail','','text','pattern="[0-9]{4}" maxlength="4"',false):action==='rename'?input('新名称','name',d.name,'text','minlength="2" maxlength="80"'):'<p>操作只影响今后的账户选择，原流水和历史保持不变。</p>';
    openDialog(action==='new-account'?'登记财务账户':'维护财务账户',`<form id="office-money-account" data-action="${action}">${fields}${textarea('核对说明','note','','minlength="2" maxlength="500"')}${agree}<button type="submit">核对并保存</button></form>`,'office-money');
  }
  function accountOptions(items,chosen=''){
    return '<option value="">请选择已登记账户</option>'+items.filter(row=>row.data.status==='active').map(row=>`<option value="${esc(row.id)}" ${row.id===chosen?'selected':''}>${esc(accountName(row))}</option>`).join('');
  }
  async function entryForm(correct=false){
    const valid=context(),list=await api(url('accounts')+'?limit=100',undefined,{},valid);if(!valid()||!list)return;accounts=list.items;
    const f=correct?entry.entry.data.facts:{};
    const fields=`<p>新登记和更正请选择已登记账户，不填写完整账号、密码或验证码。</p>${input('查找账户','account_query','','search','maxlength="160"',false)}${button('查询账户','find-account')}<label>财务账户<select name="ledger_account" required>${accountOptions(accounts,f.account_id)}</select></label>${list.next?'<p>结果较多，可填写账户编号或名称后查询。</p>':''}
      <label>资金方向<select name="direction">${Object.entries(directions).map(([k,v])=>`<option value="${k}" ${f.direction===k?'selected':''}>${v}</option>`).join('')}</select></label>
      ${input('原收付款流水编号（退款时查询）','parent_query','','search','maxlength="160"',false)}${button('查找退款对应的原收付款','find-parent')}<label>退款对应原收付款<select name="parent_id"><option value="">非退款不选择；退款请先查询</option></select></label>
      ${input('流水编号','reference',f.reference||'','text','minlength="2" maxlength="120"')}${input('收付款对方','party',f.party||'','text','minlength="2" maxlength="160"')}${input('实际发生日期',correct?'fact_occurred_on':'occurred_on',f.occurred_on||today(),'date')}${input('实际金额（元）','amount',f.amount||'','number','min="0.01" step="0.01"')}${textarea('业务用途','purpose',f.purpose||'','minlength="2" maxlength="500"')}`;
    openDialog(correct?'更正并重新登记':'登记实际收付款',`<form id="office-money-entry" data-correct="${correct?'yes':'no'}">${fields}${correct?baseFields(entry):''}<button type="submit">${correct?'保存更正并重新核对':'保存待核对资金记录'}</button></form>`,'office-money');
  }
  function entryAction(action){
    const message=action==='void'?'请先解除报销与采购等业务归属。更正作废保留原事实，不撤销银行交易。':'请对照资金原件核对实际收付款，确认后方可分配到业务申请。';
    openDialog(action==='void'?'更正作废登记':'确认资金事实',`<form id="office-money-action" data-action="${action}"><p>${message}</p>${baseFields(entry)}<button type="submit">核对并保存</button></form>`,'office-money');
  }
  function uploadForm(){openDialog('补充资金原件',`<form id="office-money-upload"><label>资金原件<input type="file" name="file" accept=".txt,.pdf,.png,.jpg,.jpeg,.docx" required></label>${textarea('上传说明','reason','','minlength="2" maxlength="1000"')}<button type="submit">保存资金原件</button></form>`,'office-money');}
  async function settleExpense(detail){
    epoch++;caseInfo=detail;const valid=context(),result=await api('/api/erp/office/reimbursement/'+detail.summary.id+'/payment-options',undefined,{},valid);
    if(!valid()||!result)return;choices=result;
    if(!choices.length)throw new Error('没有已确认且可用的资金，请先在收付款台账登记并确认。');
    openDialog('登记付款或退款归属',`<form id="office-money-settle"><label>已确认资金<select name="entry_id" required>${choices.map(item=>`<option value="${esc(item.entry.id)}">${esc(item.entry.data.facts.reference+' · '+directions[item.entry.data.facts.direction]+' · 可用 '+item.available+' 元')}</option>`).join('')}</select></label>${input('本次归属金额（元）','amount','','number','min="0.01" step="0.01"')}${textarea('对方不一致时的关系依据','party_exception','','maxlength="1000"',false)}${baseFields(detail)}<button type="submit">核对并保存归属</button></form>`,'office-money');
  }
  function releaseExpense(detail){
    epoch++;caseInfo=detail;const active=detail.settlements.filter(row=>row.data.status==='active');
    if(!active.length)throw new Error('当前没有有效资金归属，无需解除。');
    openDialog('解除付款或退款归属',`<form id="office-money-release"><label>本申请的有效资金归属<select name="allocation_id" required>${active.map(row=>`<option value="${esc(row.id)}">${esc(row.data.reference+' · '+directions[row.data.direction]+' · '+row.data.amount+' 元')}</option>`).join('')}</select></label><p>解除后资金可重新核对分配，原登记仍保留；不会撤销银行交易。</p>${baseFields(detail)}<button type="submit">确认解除本次归属</button></form>`,'office-money');
  }
  async function purchaseAction(detail,action){
    epoch++;caseInfo=detail;const valid=context();
    if(action==='allocate'){
      const result=await api('/api/erp/office/purchase/'+detail.summary.id+'/payment-options',undefined,{},valid);
      if(!valid()||!result)return;choices=result;
      if(!choices.length)throw new Error('没有已确认且可用的资金，请先在收付款台账登记并确认。');
      openDialog('选择采购资金',`<form id="office-money-purchase-choose"><label>已确认资金<select name="entry_id" required>${choices.map(item=>`<option value="${esc(item.entry.id)}">${esc(item.entry.data.facts.reference+' · '+directions[item.entry.data.facts.direction]+' · 可用 '+item.available+' 元')}</option>`).join('')}</select></label><button type="submit">继续核对本次归属</button></form>`,'office-money');return;
    }
    if(action==='release'){
      choices=detail.finance.allocations;
      if(!choices.length)throw new Error('当前没有有效采购资金归属，无需解除。');
      openDialog('解除采购资金归属',`<form id="office-money-purchase-release-choose"><label>本采购的有效资金归属<select name="allocation_id" required>${choices.map(item=>`<option value="${esc(item.allocation_id)}">${esc(item.reference+' · '+directions[item.direction]+' · '+item.amount+' 元')}</option>`).join('')}</select></label><button type="submit">继续核对解除依据</button></form>`,'office-money');return;
    }
    let extra='';
    if(action==='reconcile')extra=`<p>净验收 ${esc(detail.finance.expected)} 元，净付款 ${esc(detail.finance.net_paid)} 元，差额 ${esc(detail.finance.difference)} 元。请核对真实票据及合同；例外说明不替代税务或会计处理。</p>`+
      textarea('发票差额或无票例外依据','invoice_exception','','minlength="2" maxlength="1000"',detail.finance.needs_invoice_exception)+
      textarea('无需合同或合同不足的依据','contract_exception','','minlength="2" maxlength="1000"',detail.finance.needs_contract_exception);
    if(action==='reopen')extra='<p>重开后采购恢复财务待核对，原核对和归档结果保留为历史，不撤销银行交易。</p>';
    if(action==='reopen-delivery')extra='<p>原验收结束、财务核对和归档结果保留。更正或退货后，需要重新结束验收并核对财务。</p>'+input('重新办理的批准依据','approval_reference','','text','minlength="2" maxlength="300"');
    openDialog({reconcile:'确认采购财务核对',reopen:'重开财务核对','reopen-delivery':'重新办理验收或退货'}[action],`<form id="office-money-purchase-action" data-action="${action}">${extra}${baseFields(detail)}<button type="submit">核对并保存</button></form>`,'office-money');
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-money]');if(!target)return;event.preventDefault();const action=target.dataset.money;
    try{
      if(['entries','accounts'].includes(action)){collection=action;cursor='';query='';await render();}
      else if(action==='reset'){cursor='';await render();}
      else if(action==='next'){cursor=target.dataset.id;await render();}
      else if(action==='entry')await openEntry(target.dataset.id);
      else if(['classify','link-accounting'].includes(action))await OfficeBusinessUI.openCashSource(action==='classify'?'native_cash_journal':'native_cash_link',entry.entry.id);
      else if(action==='accounting-record')await OfficeBusinessUI.openDocument(target.dataset.id);
      else if(action==='account')await openAccount(target.dataset.id);
      else if(['new-account','rename','pause','resume'].includes(action))accountForm(action);
      else if(action==='new-entry'||action==='correct')await entryForm(action==='correct');
      else if(['confirm','void'].includes(action))entryAction(action);
      else if(action==='upload')uploadForm();
      else if(action==='case')await OfficeUI.openCase(target.dataset.kind,target.dataset.id);
      else if(['find-account','find-parent'].includes(action)){
        const form=target.closest('form'),valid=context(true),fd=new FormData(form);
        const result=await api(url(action==='find-account'?'accounts':'entries')+'?'+new URLSearchParams({limit:'100',q:String(fd.get(action==='find-account'?'account_query':'parent_query')||'')}),undefined,{},valid);
        if(!valid()||!result)return;
        if(action==='find-account'){accounts=result.items;form.elements.ledger_account.innerHTML=accountOptions(accounts);}
        else {const expected=fd.get('direction')==='refund_in'?'payment':'receipt';form.elements.parent_id.innerHTML='<option value="">请选择退款对应的原收付款</option>'+result.items.filter(row=>row.data.status==='confirmed'&&row.data.facts.direction===expected).map(row=>`<option value="${esc(row.id)}">${esc(row.data.facts.reference+' · '+row.data.facts.party+' · '+row.data.facts.amount+' 元')}</option>`).join('');}
        delete form._key;if(result.next)notice('结果较多，请完善编号或名称后查询。');
      }
    }catch(error){notice(error.message,true);}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!form.id.startsWith('office-money-'))return;event.preventDefault();
    if(form._pending)return;const valid=context(form.id!=='office-money-search'),data=new FormData(form),submit=event.submitter;
    if(!valid())return;
    form._pending=true;if(submit)submit.disabled=true;form._key ||= key();
    const frozen=[...form.querySelectorAll('input,select,textarea,button')].map(element=>[element,element.disabled]);
    frozen.forEach(([element])=>element.disabled=true);
    const common=()=>({key:form._key,occurred_on:data.get('occurred_on'),note:data.get('note'),evidence_ids:data.getAll('evidence_ids'),confirmed:data.has('confirmed')});
    try{
      if(form.id==='office-money-search'){query=String(data.get('q')||'');cursor='';await render();return;}
      let result;
      if(form.id==='office-money-account'){
        const action=form.dataset.action,body={key:form._key,note:data.get('note'),confirmed:data.has('confirmed')};
        if(action==='new-account')Object.assign(body,{code:data.get('code'),name:data.get('name'),bank:data.get('bank'),tail:data.get('tail'),currency:'CNY',synthetic:!realData});
        else{body.version=account.version;if(action==='rename')body.name=data.get('name');}
        result=await api(url('accounts',action==='new-account'?'':account.id,action==='new-account'?'':action),body,{},valid);
        if(valid()&&result)await openAccount(result.id);
      }else if(form.id==='office-money-entry'){
        const chosen=accounts.find(row=>row.id===data.get('ledger_account'));
        if(!chosen)throw new Error('请查询并选择已登记账户后保存。');
        const correct=form.dataset.correct==='yes';
        const facts={direction:data.get('direction'),account:chosen.data.match_key,account_id:chosen.id,account_version:chosen.version,reference:data.get('reference'),party:data.get('party'),occurred_on:data.get(correct?'fact_occurred_on':'occurred_on'),amount:data.get('amount'),currency:'CNY',purpose:data.get('purpose'),parent_id:data.get('parent_id')||null};
        result=await api(url('entries',correct?entry.entry.id:'',correct?'correct':''),correct?{...common(),version:entry.entry.version,facts}:{key:form._key,synthetic:!realData,...facts},{},valid);
        if(valid()&&result)await openEntry(result.id);
      }else if(form.id==='office-money-action'){
        result=await api(url('entries',entry.entry.id,form.dataset.action),{...common(),version:entry.entry.version},{},valid);
        if(valid()&&result)await openEntry(result.id);
      }else if(form.id==='office-money-upload'){
        const file=data.get('file');if(!(file instanceof File)||!file.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的资金原件。');
        const response=await fetch(url('entries',entry.entry.id)+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form._key,'X-Record-Version':String(entry.entry.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(String(data.get('reason')))},body:file});
        if(!valid())return;try{result=await response.json();}catch{throw new Error('上传未完成，请检查连接后重试。');}
        if(!response.ok){if(response.status===401)showLogin();throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'原件未保存，请重新核对。');}
        if(valid())await openEntry(result.id);
      }else if(['office-money-purchase-choose','office-money-purchase-release-choose'].includes(form.id)){
        const release=form.id==='office-money-purchase-release-choose';
        const chosen=choices.find(item=>release?item.allocation_id===data.get('allocation_id'):item.entry.id===data.get('entry_id'));
        if(!chosen)throw new Error('请选择本采购的资金后继续。');
        const id=release?chosen.entry_id:chosen.entry.id;
        const cash=await api(url('entries',id),undefined,{},valid);if(!valid()||!cash)return;entry=cash;
        const extra=release?`<input type="hidden" name="allocation_id" value="${esc(chosen.allocation_id)}"><p>解除只释放登记归属，不改变银行交易，原分配仍保留。</p>`:
          input('本次归属金额（元）','amount','','number','min="0.01" step="0.01"')+textarea('对方不一致时的关系依据','party_exception','','maxlength="1000"',false);
        openDialog(release?'解除采购资金归属':'登记采购付款或退款归属',`<form id="office-money-purchase-allocation" data-action="${release?'release':'allocate'}"><p>${esc(cash.entry.data.facts.reference)} · ${esc(cash.entry.data.facts.party)} · 可用 ${esc(cash.available)} 元</p>${extra}${baseFields(cash)}<button type="submit">核对并保存资金归属</button></form>`,'office-money');return;
      }else if(form.id==='office-money-purchase-allocation'){
        const action=form.dataset.action,body={...common(),version:entry.entry.version};
        if(action==='allocate')Object.assign(body,{purchase_id:caseInfo.summary.id,purchase_version:caseInfo.summary.version,amount:data.get('amount'),party_exception:data.get('party_exception')});
        else body.allocation_id=data.get('allocation_id');
        result=await api(url('entries',entry.entry.id,action),body,{},valid);
        if(valid()&&result)await OfficeUI.openCase('purchase',caseInfo.summary.id);
      }else if(form.id==='office-money-purchase-action'){
        const action=form.dataset.action,body={...common(),version:caseInfo.summary.version};
        if(action==='reconcile')Object.assign(body,{check_fingerprint:caseInfo.finance.fingerprint,invoice_exception:data.get('invoice_exception'),contract_exception:data.get('contract_exception')});
        if(action==='reopen-delivery')body.approval_reference=data.get('approval_reference');
        result=await api('/api/erp/office/purchase/'+caseInfo.summary.id+'/finance/'+action,body,{},valid);
        if(valid()&&result)await OfficeUI.openCase('purchase',caseInfo.summary.id);
      }else if(form.id==='office-money-settle'||form.id==='office-money-release'){
        const body={...common(),version:caseInfo.summary.version},action=form.id==='office-money-settle'?'settle':'release';
        if(action==='settle'){
          const selected=choices.find(item=>item.entry.id===data.get('entry_id'));if(!selected)throw new Error('请选择已确认的资金后保存。');
          Object.assign(body,{entry_id:selected.entry.id,entry_version:selected.entry.version,amount:data.get('amount'),party_exception:data.get('party_exception')});
        }else body.allocation_id=data.get('allocation_id');
        result=await api('/api/erp/office/reimbursement/'+caseInfo.summary.id+'/'+action,body,{},valid);
        if(valid()&&result)await OfficeUI.openCase('reimbursement',caseInfo.summary.id);
      }
      if(result){delete form._key;if(valid())notice('已保存，原记录和办理历史仍保留。');}
    }catch(error){if(valid())notice(error.message,true);}finally{if(form.isConnected){form._pending=false;frozen.forEach(([element,disabled])=>{if(element.isConnected)element.disabled=disabled;});if(submit)submit.disabled=false;}}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="office-money-"]');if(form&&!form._pending)delete form._key;});
  function leave(){epoch++;}
  return {render,leave,settleExpense,releaseExpense,purchaseAction,
    async openCase(id){
      if($('#detail').open)$('#detail').close();
      collection='entries';query='';cursor='';state.page='office-money';state.renderedPage='office-money';state.navigationGeneration++;
      document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-money'));
      await render();await openEntry(id);
    }};
})();
