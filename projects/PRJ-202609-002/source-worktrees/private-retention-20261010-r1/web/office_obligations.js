'use strict';
window.OfficeObligationsUI=(()=>{
  const base='/api/erp/office/obligations';let profile=null,current=null,context=null,epoch=0,q='',status='',cursor='';
  const ui=()=>OfficeBusinessUI;
  const stateNames={draft:'待核对',active:'办理中',closed:'已结清',cancelled:'已取消'};
  const actionNames={confirm:'审批确认',amend:'核对或更正约定',settle:'关联实际收付款',release:'解除原资金归属',followup:'记录跟进',close:'确认结清',reopen:'审批重开',cancel:'取消错误登记'};
  const val=(el,name)=>el.querySelector('[name="'+name+'"]')?.value??'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const select=(label,name,options,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+options.map(x=>'<option value="'+esc(x.id)+'" '+(String(x.id)===String(value)?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const btn=(action,label,extra='')=>'<button type="button" data-obligation="'+action+'" '+extra+'>'+esc(label)+'</button>';
  const td=(value,n=false)=>ui().td(value,n),table=(head,rows)=>ui().table(head,rows),money=x=>ui().money(x);
  const operator=()=>profile?.roles.some(x=>['ADMIN','OPERATOR'].includes(x));
  const admin=()=>profile?.roles.includes('ADMIN');
  const active=()=>state.page==='office-business'&&ui().profile()?.roles.some(x=>['ADMIN','OPERATOR','REVIEWER'].includes(x));
  function valid(c=context){return active()&&c&&c===context&&c.epoch===epoch&&c.valid()&&c.form?.isConnected;}
  function form(type,body,data={}){
    const number=++epoch;context={type,...data,epoch:number};
    openDialog(data.title||'公司往来办理','<form id="obligation-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+body+'<label>办理说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><label class="check-row"><input type="checkbox" name="confirmed" required>我已核对本次原单、金额与办理内容</label><button type="submit">保存本次办理</button></div></form>','office-business');
    context.form=$('#obligation-form');context.valid=ui().scope(true);
  }
  async function render(guard){
    profile=await api(base+'/profile',undefined,{},guard);if(!guard()||!profile)return;
    $('#page-actions').innerHTML=(operator()?btn('create','登记公司往来'):'')+(admin()?btn('legacy','分配旧往来'):'');
    $('#business-body').innerHTML='<form id="obligation-search" class="business-search"><label>编号、对方或事项<input name="q" maxlength="160" value="'+esc(q)+'"></label><label>状态<select name="status"><option value="">全部</option>'+Object.entries(stateNames).map(([k,v])=>'<option value="'+k+'" '+(status===k?'selected':'')+'>'+esc(v)+'</option>').join('')+'</select></label><button type="submit">查询</button></form><p>这里核对合同或本地依据的约定分期、实际收付款和跟进。收入、费用及相应应收应付须在实际履约后另行核准入账。</p><div id="obligation-list">正在读取…</div>';
    const result=await api(base+'?'+new URLSearchParams({q,status,limit:'50',...(cursor?{before:cursor}:{})}),undefined,{},guard);if(!guard()||!result)return;
    $('#obligation-list').innerHTML=table(['编号','事项','对方','方向','约定总额','状态','经办人','办理'],result.items.map(x=>'<tr>'+td(x.code)+td(x.title)+td(x.party)+td(x.direction==='payable'?'应付':'应收')+td(money(x.amount),true)+td(stateNames[x.status])+td(x.owner.display_name)+'<td>'+btn('open','查看与办理','data-id="'+esc(x.id)+'"')+'</td></tr>'))+(result.next?btn('next','下一页','data-id="'+esc(result.next)+'"'):'');
  }
  async function open(id){
    const guard=ui().scope(),number=++epoch;const result=await api(base+'/'+encodeURIComponent(id),undefined,{},guard);if(!guard()||number!==epoch||!result)return;
    if(!profile)profile=await api(base+'/profile',undefined,{},guard);if(!guard()||number!==epoch||!profile)return;current=result;
    const r=result.obligation,d=r.data,f=d.facts,own=result.owner.actor===profile.username,review=profile.roles.includes('REVIEWER')&&!own;let actions='';
    if(operator()&&d.status!=='cancelled')actions+=btn('upload','补充原件');
    if(d.status==='draft'&&operator()&&own)actions+=btn('amend','修改约定')+btn('action','取消错误登记','data-action="cancel"');
    if(d.status==='draft'&&review)actions+=btn('action','审批确认','data-action="confirm"');
    if(d.status==='active'){
      if(review&&!result.accounting_locked)actions+=btn('amend','重新核对或更正约定')+btn('action','取消错误登记','data-action="cancel"');
      if(operator())actions+=(result.final_conclusion_id?['followup','close']:f.basis_kind==='purchase'?['settle','followup','close']:['settle','followup']).map(x=>btn('action',actionNames[x],'data-action="'+x+'"')).join('');
      if(operator()&&f.basis_kind!=='purchase'&&!result.final_conclusion_id)actions+=btn('performance','登记本次实际履约')+btn('conclusion','取消未履行余量或最终结清');
    }
    if(d.status==='closed'&&review)actions+=btn('action','审批重开','data-action="reopen"');
    actions+=btn('report','保存Excel与中文报告');
    let html='<div class="actions">'+actions+'</div><h3>'+esc(f.code+' · '+f.title)+'</h3><p>'+esc(f.party)+' · '+(f.direction==='payable'?'应付':'应收')+' · '+esc(stateNames[d.status])+'</p><p>约定总额 '+esc(money(f.amount))+' 元 · 实际收付净额 '+esc(money(result.net))+' 元 · 约定尚未结清 '+esc(money(result.remaining))+' 元</p><p>依据：'+esc(result.basis.label)+' · '+esc(f.purpose)+'</p>';
    html+='<p>已核准未结款减免 '+esc(money(result.non_cash))+' 元 · 原退款余额减免 '+esc(money(result.refund_waived))+' 元（单列） · 原约定与实际资金差额 '+esc(money(result.cash_remaining))+' 元。</p><p>尚未结清金额已扣除未结款减免。退款余额减免只核销对应履约退款，原约定总额和现金流水继续保留。</p>';
    html+='<p>已批准取消未履行余量 '+esc(money(result.unperformed_cancelled||'0.00'))+' 元。最终结清按实际财务核对及独立终结审批办理，原约定继续保留。</p>';
    if(d.status==='active'&&result.final_conclusion_id)html+='<p>原最终结清仍有效。调整业务前，请在下方原终结单申请撤销；保留原办理结果再次结清时，可选择确认结清。</p>';
    if(d.status==='closed'&&!result.closed_current)html+='<p>上次结清依据已有变化，请审批重开后重新核对；此前结清记录继续保留。</p>';
    if(result.accounting_locked)html+='<p>本往来已有会计入账。更正原约定前，须先处理相关非现金差额、资金及履约凭证；已结清往来先审批重开，原单和历史继续保留。</p>';
    if(result.problems.length)html+='<h3>待核对事项</h3><ul>'+result.problems.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul>';
    html+='<h3>约定分期</h3>'+table(['分期','名称','到期日','约定金额','实际收付净额','未结款减免','原退款余额减免','尚未结清'],result.terms.map(x=>'<tr>'+td(x.key)+td(x.title)+td(x.due)+td(money(x.amount),true)+td(money(x.net),true)+td(money(x.non_cash),true)+td(money(x.refund_waived),true)+td(money(x.remaining),true)+'</tr>'));
    if(operator()&&['active','closed'].includes(d.status))html+='<p>'+btn('cash-accounting','登记本往来资金凭证')+'</p>';
    html+='<h3>实际资金归属</h3>'+table(['资金凭据','方向','分期','金额','状态','办理'],result.settlements.map(x=>'<tr>'+td(x.data.reference)+td(({payment:'付款',receipt:'收款',refund_in:'付款收回',refund_out:'退回收款'})[x.data.direction])+td(x.data.term_key)+td(money(x.data.amount),true)+td(x.data.status==='active'?'有效':'已解除')+'<td>'+(x.data.status==='active'&&d.status==='active'&&operator()?btn('release',actionNames.release,'data-id="'+esc(x.id)+'"'):'—')+'</td></tr>'));
    html+='<h3>会计入账关联</h3>'+table(['单据','类型','状态','记账日期','冲销日期','查看'],(result.accounting_documents||[]).map(x=>'<tr>'+td(x.document_code)+td(({erp_service_accrual:'履约',erp_obligation_posting:'资金',erp_obligation_noncash:'非现金差额'})[x.kind]||'会计单据')+td(x.active?'有效':'已冲销')+td(x.posting_date)+td(x.reversed_on||'—')+'<td>'+btn('accounting-document','查看入账与历史','data-id="'+esc(x.document_id)+'"')+'</td></tr>'));
    const differences=result.noncash_documents||[];
    html+='<h3>非现金结算依据</h3><p>有效未结款减免按原分期计入一次；已冲销差额仅保留原依据。</p>'+table(['差额单','原履约','核对编号','办理方向','原核准金额','状态','记账日期','冲销日期','审批人','查看'],differences.map(r=>{const v=r.data;return '<tr>'+td(v.document_code)+td(v.accrual_code)+td(v.reference)+td(v.direction==='reduce_due'?(v.domain==='payable'?'对方减免应付款':'本方减免应收款'):(v.domain==='payable'?'本方放弃待收退款':'对方减免待退客户款'))+td(money(v.total),true)+td(v.active?'有效':'已冲销')+td(v.posting_date)+td(v.reversed_on||'—')+td(v.approval.display_name||v.approval.username)+'<td>'+btn('accounting-document','查看差额、原件与审批','data-id="'+esc(v.document_id)+'"')+'</td></tr>';}));
    html+='<h3>非现金处理记录</h3>'+table(['差额单','日期','事项','办理人','说明'],differences.flatMap(r=>r.data.history.map(h=>'<tr>'+td(r.data.document_code)+td(h.posting_date)+td(({ 'erp.service.noncash':'差额入账','erp.service.noncash.reverse':'差额冲销'})[h.action]||'差额办理')+td(h.actor.display_name||h.actor.username)+td(h.reason)+'</tr>')));
    html+='<h3>余量取消与最终结清</h3>'+table(['终结单','类型','日期','取消余量','状态','查看'],(result.conclusion_documents||[]).map(x=>'<tr>'+td(x.data.document_code)+td(x.data.decision==='final_settlement'?'最终结清':'取消未履行余量')+td(x.data.posting_date)+td(money(x.data.total),true)+td(x.data.active?'有效':'已撤销，历史保留')+'<td>'+btn('accounting-document','查看原协议、审批与轨迹','data-id="'+esc(x.data.document_id)+'"')+'</td></tr>'));
    html+='<h3>结清与重开记录</h3>'+table(['事项','办理日期','原结清日期','当时实际资金净额','当时未结款减免','办理人','说明'],d.history.filter(h=>['close','reopen'].includes(h.action)).map(h=>{const previous=h.action==='close'?h.settlement_summary||{}:h.previous_closing||{};return '<tr>'+td(h.action==='close'?'确认结清':'重开时保留的上次结清')+td(h.occurred_on)+td(h.action==='close'?h.occurred_on:previous.occurred_on||'—')+td(previous.net===undefined?'原记录未分列':money(previous.net),true)+td(previous.non_cash===undefined?'原记录未分列':money(previous.non_cash),true)+td(h.actor_identity?.display_name||h.actor)+td(h.note)+'</tr>';}));
    html+='<h3>本单原件</h3><ul>'+result.originals.map(x=>x.error?'<li>'+esc(x.error)+'</li>':'<li><a href="'+base+'/'+encodeURIComponent(r.id)+'/originals/'+encodeURIComponent(x.id)+'">'+esc(x.filename)+'</a> · '+esc(x.reason)+'</li>').join('')+'</ul>';
    html+='<h3>修改、审批与处理历史</h3>'+table(['日期','事项','办理人','说明'],d.history.map(x=>'<tr>'+td(x.occurred_on)+td(actionNames[x.action]||'往来办理')+td(x.actor_identity?.display_name||x.actor)+td(x.note)+'</tr>'))+'<section id="obligation-reports"><h3>历史报告</h3><p>正在读取…</p></section>';
    openDialog('公司往来 · '+f.code,html,'office-business');const pin=ui().scope(true);
    const reports=await api(base+'/'+encodeURIComponent(r.id)+'/reports',undefined,{},pin);if(pin()&&reports)$('#obligation-reports').innerHTML='<h3>历史报告</h3>'+table(['保存时间','原单版本','下载'],reports.items.map(x=>'<tr>'+td(x.at)+td(x.source_version)+'<td>'+['xlsx','html'].map(format=>'<a href="'+base+'/'+encodeURIComponent(r.id)+'/reports/'+encodeURIComponent(x.id)+'/'+format+'">'+(format==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>'));
    return result;
  }
  function term(row={}){return '<fieldset data-obligation-term="'+esc(row.key||'t_'+key().replaceAll('-','').slice(0,12))+'"><legend>约定分期</legend><div class="business-form-grid">'+input('分期名称','title',row.title||'','text','minlength="2" maxlength="100"')+input('到期日','due',row.due||today(),'date')+input('本期金额（元）','amount',row.amount||'','number','min="0.01" step="0.01"')+'</div>'+btn('remove-term','移除此分期')+'</fieldset>';}
  async function edit(){
    const row=current?.obligation,f=row?.data.facts||{},guard=ui().scope(),number=++epoch;let contracts=[];
    if(admin()){const result=await api('/api/erp/office/contracts/catalog?limit=100',undefined,{},guard);if(!guard()||number!==epoch||!result)return;contracts=result.items.filter(x=>x.can_select);}
    if(row&&f.basis_kind==='contract'&&!contracts.some(x=>x.id===f.basis_id))contracts.unshift(current.admin_current_basis||current.basis);
    let html=input('往来编号','code',f.code||'OBL-'+key().slice(0,8),'text','maxlength="79"')+input('事项名称','title',f.title||'','text','minlength="2" maxlength="160"')+select('方向','direction',[{id:'payable',label:'应付往来'},{id:'receivable',label:'应收往来'}],f.direction||'payable')+input('往来对方','party',f.party||'','text','minlength="2" maxlength="160"')+input('约定总额（元）','amount',f.amount||'','number','min="0.01" step="0.01"')+input('往来发生日期','booked_on',f.booked_on||today(),'date')+select('原依据类型','basis_kind',[{id:'manual',label:'本地原件依据'},...(admin()||f.basis_kind==='contract'?[{id:'contract',label:'已核准合同摘要'}]:[]),...(f.basis_kind==='purchase'?[{id:'purchase',label:'原采购订单（保留原关联）'}]:[])],f.basis_kind||'manual')+input('本地依据编号','basis_reference',f.basis_reference||'','text','maxlength="200"',false)+select('本单合同摘要','basis_id',contracts.map(x=>({id:x.id,label:x.label+' · '+x.party+' · '+money(x.total)+' 元'})),f.basis_kind==='contract'?f.basis_id:'',false)+input('主体关系说明（不一致时填写）','party_exception',f.party_exception||'','text','maxlength="1000"',false)+input('业务用途','purpose',f.purpose||'','text','minlength="2" maxlength="1000"')+'<div id="obligation-terms">'+(f.terms||[{}]).map(term).join('')+'</div>'+btn('add-term','增加约定分期');
    if(admin())html+='<label class="check-row"><input type="checkbox" name="share_contract_summary">我已核对原合同，向本单财务办理人员提供所选合同的必要摘要</label>';
    if(admin())html+=input('按合同名称或对方查找','contract_query','','text','maxlength="160"',false)+btn('find-contract','查找并加入合同摘要');
    if(row)html+=commonEvidence()+input('更正实际日期','occurred_on',today(),'date');
    form(row?'amend':'create',html,{row,contracts,title:row?'核对或更正公司往来':'登记公司往来'});
    if(row)context.form.elements.code.readOnly=true;
  }
  function commonEvidence(){return '<fieldset><legend>本次办理原件</legend>'+current.originals.filter(x=>!x.error).map(x=>'<label class="check-row"><input type="checkbox" name="evidence" value="'+esc(x.id)+'">'+esc(x.filename)+'</label>').join('')+'</fieldset>';}
  async function actionForm(action,allocationId=null){
    const row=current.obligation,guard=ui().scope(),number=++epoch;let cash=[];
    if(action==='settle'){const result=await api(base+'/'+encodeURIComponent(row.id)+'/cash-options',undefined,{},guard);if(!guard()||number!==epoch||!result)return;cash=result.items;}
    let html=input('实际办理日期','occurred_on',today(),'date')+commonEvidence();
    if(action==='settle')html+=select('已确认的实际收付款','cash_choice',cash.map((x,i)=>({id:String(i),label:x.entry.data.facts.reference+' · '+x.entry.data.facts.party+' · 可用 '+money(x.available)+' 元'})))+select('关联分期','term_key',current.terms.map(x=>({id:x.key,label:x.title+' · 未结 '+money(x.remaining)+' 元'})))+input('本次关联金额（元）','amount','','number','min="0.01" step="0.01"')+input('资金主体关系说明（不一致时填写）','party_exception','','text','maxlength="1000"',false);
    if(action==='settle')html+=input('按实际资金凭据或对方查找','cash_query','','text','maxlength="160"',false)+btn('find-cash','查找并加入实际资金');
    if(action==='followup')html+=input('联系人','contact','','text','minlength="2" maxlength="160"')+input('跟进结果','outcome','','text','minlength="2" maxlength="1000"')+input('下次跟进日期（可选）','next_followup','','date','',false);
    if(admin()&&['confirm','amend'].includes(action))html+='<label class="check-row"><input type="checkbox" name="share_contract_summary">我已重新核对原合同，明确提供当前必要财务摘要</label>';
    form('action',html,{row,action,cash,allocationId,title:actionNames[action]});
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-obligation]');if(!b||!active()||b.disabled)return;
    (async()=>{const a=b.dataset.obligation;
      if(a==='open')await open(b.dataset.id);
      else if(a==='create'){current=null;await edit();}
      else if(a==='amend')await edit();
      else if(a==='action')await actionForm(b.dataset.action);
      else if(a==='release')await actionForm('release',b.dataset.id);
      else if(a==='next'){cursor=b.dataset.id;await render(ui().scope());}
      else if(a==='add-term'&&valid())$('#obligation-terms').insertAdjacentHTML('beforeend',term());
      else if(a==='remove-term'&&valid())b.closest('[data-obligation-term]').remove();
      else if(a==='find-contract'&&valid()){
        const c=context,query=val(c.form,'contract_query').trim();if(!query)throw Error('请先填写合同名称或对方。');
        const result=await api('/api/erp/office/contracts/catalog?'+new URLSearchParams({q:query,limit:'100'}),undefined,{},c.valid);if(!valid(c)||!result)return;
        for(const row of result.items.filter(x=>x.can_select)){const i=c.contracts.findIndex(x=>x.id===row.id);if(i<0)c.contracts.push(row);else c.contracts[i]=row;}
        const old=c.form.elements.basis_id.value;c.form.elements.basis_id.innerHTML='<option value="">请选择</option>'+c.contracts.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===old?'selected':'')+'>'+esc(x.label+' · '+x.party+' · '+money(x.total)+' 元')+'</option>').join('');
      }else if(a==='find-cash'&&valid()){
        const c=context,query=val(c.form,'cash_query').trim();if(!query)throw Error('请先填写资金凭据或对方。');
        const result=await api(base+'/'+encodeURIComponent(c.row.id)+'/cash-options?'+new URLSearchParams({q:query}),undefined,{},c.valid);if(!valid(c)||!result)return;
        for(const row of result.items){const i=c.cash.findIndex(x=>x.entry.id===row.entry.id&&x.purchase_allocation_id===row.purchase_allocation_id);if(i<0)c.cash.push(row);else c.cash[i]=row;}
        const old=c.form.elements.cash_choice.value;c.form.elements.cash_choice.innerHTML='<option value="">请选择</option>'+c.cash.map((x,i)=>'<option value="'+i+'" '+(String(i)===old?'selected':'')+'>'+esc(x.entry.data.facts.reference+' · '+x.entry.data.facts.party+' · 可用 '+money(x.available)+' 元')+'</option>').join('');
      }
      else if(a==='upload')form('upload',input('本单原件','file','','file','accept=".pdf,.png,.jpg,.jpeg,.xlsx,.docx"'),{row:current.obligation,title:'保存往来原件'});
      else if(a==='conclusion')await OfficeBusinessForms.open('obligation_conclusion',null,{sourceId:current.obligation.id});
      else if(a==='performance')await OfficeBusinessForms.open('service_accrual',null,{sourceId:current.obligation.id});
      else if(a==='accounting-document')await ui().open(b.dataset.id);
      else if(a==='cash-accounting')await OfficeBusinessForms.open('obligation_cash',null,{sourceId:current.obligation.id,allocationId:b.dataset.id});
      else if(a==='report')form('report','<p>保存当前约定分期、资金归属、原单版本和历史处理记录，保留旧报告。</p>',{row:current.obligation,title:'保存公司往来报告'});
      else if(a==='legacy'){
        const guard=ui().scope(),result=await api(base+'/legacy?'+new URLSearchParams({q}),undefined,{},guard);if(!guard()||!result)return;
        form('adopt',select('核对后分配给当前公司办理的旧记录','legacy_id',result.items.map(x=>({id:x.id,label:x.code+' · '+x.party+' · '+money(x.amount)+' 元'})))+'<label class="check-row"><input type="checkbox" name="share_contract_summary">涉及合同时，我已核对原合同，向本单财务办理人员提供必要摘要</label>',{legacy:result.items,title:'分配旧公司往来'});
      }
    })().catch(error=>notice(error.message,true));
  });
  document.addEventListener('submit',event=>{
    const f=event.target;if(!active()||!['obligation-search','obligation-form'].includes(f.id))return;event.preventDefault();
    if(f.id==='obligation-search'){q=val(f,'q').trim();status=val(f,'status');cursor='';render(ui().scope()).catch(error=>notice(error.message,true));return;}
    if(!valid()||f._saving)return;const c=context;f._saving=true;const buttons=[...f.querySelectorAll('button')];buttons.forEach(x=>x.disabled=true);
    (async()=>{let fields={},path='',version=c.row?.version||0;
      if(c.type==='upload'){
        const file=f.elements.file.files[0];if(!file)throw Error('请选择原件。');
        const response=await fetch(base+'/'+encodeURIComponent(c.row.id)+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':f.dataset.key,'X-Record-Version':String(version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(val(f,'reason'))},body:file});const result=await response.json();if(!valid(c))return;if(!response.ok)throw Error(typeof result.detail==='string'?result.detail:'原件未保存，请重试。');$('#detail').close();await open(c.row.id);return;
      }
      const common=()=>({occurred_on:val(f,'occurred_on'),evidence_ids:[...f.querySelectorAll('[name="evidence"]:checked')].map(x=>x.value),confirmed:true});
      if(['create','amend'].includes(c.type)){
        const facts=Object.fromEntries(['code','title','direction','party','amount','booked_on','basis_kind','basis_reference','party_exception','purpose'].map(k=>[k,val(f,k)]));
        facts.currency='CNY';facts.basis_id=facts.basis_kind==='manual'?null:facts.basis_kind==='purchase'?c.row.data.facts.basis_id:val(f,'basis_id')||c.row?.data.facts.basis_id||null;
        facts.terms=[...f.querySelectorAll('[data-obligation-term]')].map(el=>({key:el.dataset.obligationTerm,title:val(el,'title'),due:val(el,'due'),amount:val(el,'amount')}));
        fields={facts,share_contract_summary:Boolean(f.elements.share_contract_summary?.checked)};path='';
        if(c.type==='amend'){const selected=fields.share_contract_summary?c.contracts.find(x=>x.id===facts.basis_id):null;Object.assign(fields,common(),{source_fingerprint:selected?.fingerprint||current.admin_current_basis?.fingerprint||current.basis.fingerprint});path='/'+encodeURIComponent(c.row.id)+'/actions/amend';}
      }
      if(c.type==='action'){
        fields=common();path='/'+encodeURIComponent(c.row.id)+'/actions/'+c.action;
        if(c.action==='confirm')Object.assign(fields,{source_fingerprint:current.admin_current_basis?.fingerprint||current.basis.fingerprint,share_contract_summary:Boolean(f.elements.share_contract_summary?.checked)});
        if(c.action==='settle'){const cash=c.cash[Number(val(f,'cash_choice'))];if(!cash||val(f,'cash_choice')==='')throw Error('请选择已确认的实际收付款。');Object.assign(fields,{entry_id:cash.entry.id,entry_version:cash.entry.version,amount:val(f,'amount'),term_key:val(f,'term_key'),purchase_allocation_id:cash.purchase_allocation_id,party_exception:val(f,'party_exception')});}
        if(c.action==='release')fields.allocation_id=c.allocationId;
        if(c.action==='close')fields.check_fingerprint=current.fingerprint;
        if(c.action==='followup')Object.assign(fields,{contact:val(f,'contact'),outcome:val(f,'outcome'),next_followup:val(f,'next_followup')||null});
      }
      if(c.type==='adopt'){const row=c.legacy.find(x=>x.id===val(f,'legacy_id'));if(!row)throw Error('请选择已核对的旧记录。');version=row.version;path='/'+encodeURIComponent(row.id)+'/adopt';fields={share_contract_summary:Boolean(f.elements.share_contract_summary?.checked)};}
      if(c.type==='report')path='/'+encodeURIComponent(c.row.id)+'/reports';
      const result=await api(base+path,{key:f.dataset.key,version,reason:val(f,'reason'),fields},{},c.valid);if(!valid(c)||!result)return;
      $('#detail').close();notice('本次往来办理已保存，原单与历史继续保留。');await open(c.type==='report'?c.row.id:result.id);
    })().catch(error=>notice(error.message,true)).finally(()=>{f._saving=false;buttons.forEach(x=>x.disabled=false);});
  });
  return {render,open};
})();
