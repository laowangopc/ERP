'use strict';
const ObligationUI=(()=>{
  const base='/api/finance-operations/obligations',s={check:null,rows:[],filter:'active',direction:'all',query:'',options:[],candidates:[],proposal:null,generation:0};
  const names={draft:'待核对',active:'待结清',closed:'已结清',cancelled:'已取消'},directions={receivable:'应收',payable:'应付'};
  const actions={confirm:'确认往来与分期',amend:'核对并保存变更',settle:'登记本次结算',release:'解除本项结算',followup:'保存跟进结果',close:'确认结清',reopen:'重新办理往来',cancel:'取消错误登记'};
  const cashNames={payment:'付款',receipt:'收款',refund_in:'收到退款',refund_out:'退还收款'};
  const employeeCategories={salary:'工资',compensation:'补偿',loan:'员工借款归还'};
  const settlementReturn=()=>(s.settlementReturn?OffboardingSettlementUI.returnButton(s.settlementReturn):'')+(s.subscriptionReturn?'<div class="actions"><button type="button" data-sub-bill="return" data-owner-id="'+esc(s.subscriptionReturn)+'">返回订阅并刷新</button></div>':'');
  labels.obligations='应收应付';
  const day=()=>new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const button=(text,action,id='')=>`<button type="button" data-obli="${action}" data-id="${esc(id)}">${esc(text)}</button>`;
  const field=(label,name,value='',type='text',attrs='')=>`<label>${esc(label)}<input aria-label="${esc(label)}" name="${name}" value="${esc(value)}" type="${type}" ${attrs}></label>`;
  const area=(label,name,value='',attrs='')=>`<label>${esc(label)}<textarea aria-label="${esc(label)}" name="${name}" ${attrs}>${esc(value)}</textarea></label>`;
  const evidence=()=>`<fieldset class="emp-evidence"><legend>选择本次办理依据</legend>${s.check.originals.filter(o=>!o.error).map(o=>`<label class="check"><input type="checkbox" name="evidence_ids" value="${esc(o.id)}">${esc(o.filename)}</label>`).join('')}</fieldset>`;
  const common=()=>field('实际办理日期','occurred_on',day(),'date','required')+area('办理说明','note','','required minlength="2" maxlength="1000"')+evidence()+confirmCheck;
  const number=value=>esc(value)+' 元';
  const status=check=>check.obligation.data.status==='closed'&&!check.closed_current?'此前结清需复核':names[check.obligation.data.status];
  function noncash(items){
    return '<section class="section-gap"><h3>非现金结算依据</h3><p>有效未结款减免抵扣原约定待收付金额；原退款余额减免单列，原约定和现金不改写。原差额及审批可在采购、库存与财务页面查看。</p>'+items.map(item=>{
      const v=item.data;return '<article class="wf-material"><p><strong>'+esc(v.document_code)+' · '+esc(v.total)+' 元</strong> · '+(v.active?'有效':'已冲销')+'</p><p>原履约 '+esc(v.accrual_code)+' · 核对编号 '+esc(v.reference)+' · '+esc(v.posting_date)+'</p><p>'+(v.direction==='reduce_due'?'原未结款减免':'原退款余额减免（单列）')+' · 审批人 '+esc(v.approval.display_name||v.approval.username)+(v.reversed_on?' · 已于 '+esc(v.reversed_on)+' 冲销':'')+'</p></article>';
    }).join('')+'</section>';
  }
  const terms=items=>`<div class="obli-terms">${items.map(t=>`<article class="obli-term"><div><strong>${esc(t.title)}</strong><p>到期 ${esc(t.due)}</p></div><dl><div><dt>应结</dt><dd>${number(t.amount)}</dd></div><div><dt>净结算</dt><dd>${number(t.net)}</dd></div><div><dt>未结款减免</dt><dd>${number(t.non_cash||"0.00")}</dd></div><div><dt>原退款余额减免</dt><dd>${number(t.refund_waived||"0.00")}</dd></div><div><dt>取消未履行余量</dt><dd>${number(t.unperformed_cancelled||"0.00")}</dd></div><div><dt>未结</dt><dd>${number(t.remaining)}</dd></div></dl></article>`).join('')}</div>`;
  async function render(){
    const generation=++s.generation;
    heading('应收应付与到期跟进','先核对依据和分期，再关联实际收付款。这里不会发起转账。',button('返回收付款台账','cash')+button('建立往来','new'));
    try{
      const rows=await api(base);if(generation!==s.generation||state.page!=='obligations')return;s.rows=rows;list();
    }catch(error){notice(error.message,true);}
  }
  function list(){
    const rows=s.rows.filter(c=>{const d=c.obligation.data,f=d.facts;return (s.filter==='all'||d.status===s.filter||(s.filter==='active'&&d.status==='closed'&&!c.closed_current))&&(s.direction==='all'||f.direction===s.direction)&&(f.code+' '+f.title+' '+f.party).toLowerCase().includes(s.query.toLowerCase());});
    $('#content').innerHTML=`<section class="wf-controls"><label>往来方向<select aria-label="往来方向" id="obli-filter-direction"><option value="all">全部</option>${Object.entries(directions).map(([k,v])=>`<option value="${k}"${k===s.direction?' selected':''}>${v}</option>`).join('')}</select></label><label>往来状态<select aria-label="往来状态" id="obli-filter-state"><option value="all"${s.filter==='all'?' selected':''}>全部</option>${Object.entries(names).map(([k,v])=>`<option value="${k}"${k===s.filter?' selected':''}>${v}</option>`).join('')}</select></label><label>搜索对方、名称或编号<input aria-label="搜索往来" id="obli-query" maxlength="160" value="${esc(s.query)}"></label>${button('查找','search')}</section><section class="panel"><div class="panel-heading"><h2>往来与未结金额</h2><span>${rows.length} 项</span></div>${rows.map(c=>{const d=c.obligation.data,f=d.facts,follow=d.followups.at(-1),next=c.terms.filter(t=>Number(t.remaining)>0).sort((a,b)=>a.due.localeCompare(b.due))[0];return `<article class="record"><div class="record-main"><p class="record-title">${esc(f.party)} · ${directions[f.direction]}未结 ${number(c.remaining)}</p><p>${esc(f.title)} · ${esc(f.code)} · ${status(c)}</p><p class="small muted">${next?'最近到期 '+esc(next.due):'各期无未结金额'}${follow?.next_followup?' · 下次跟进 '+esc(follow.next_followup):''}${c.problems.length?' · 有依据待复核':''}</p></div>${button('核对往来','open',c.obligation.id)}</article>`;}).join('')||'<div class="empty"><h3>当前没有这类往来</h3><p>可切换“全部”查看草稿及历史，或建立一笔有依据的应收应付。</p></div>'}</section>`;
  }
  async function open(id){await openBase(id);if(s.workflowReturn)$('#dialog-body .actions').insertAdjacentHTML('afterbegin','<button type="button" data-wf="return-finance">返回财务流程</button>');if(s.legalReturn)$('#dialog-body .actions').insertAdjacentHTML('afterbegin','<button type="button" data-obli-legal-return>返回合同并刷新</button>');if(s.settlementReturn||s.subscriptionReturn)$('#dialog-body').insertAdjacentHTML('afterbegin',settlementReturn());}
  async function openBase(id){
    s.check=await api(base+'/'+id);const c=s.check,d=c.obligation.data,f=d.facts,live=d.status==='active';
    openDialog(f.title,`<section class="wf-case-intro"><p class="eyebrow">${directions[f.direction]} · ${status(c)}</p><h3>${esc(f.party)}</h3><p>${esc(f.code)} · ${esc(f.purpose)}</p></section>${summary([['往来总额',f.amount+' 元'],['已关联收付款',c.paid+' 元'],['已关联退款',c.refunded+' 元'],['实际资金净额',c.net+' 元'],['未结款减免',(c.non_cash||'0.00')+' 元'],['原退款余额减免',(c.refund_waived||'0.00')+' 元（单列）'],['取消未履行余量',(c.unperformed_cancelled||'0.00')+' 元'],['未结金额',c.remaining+' 元']])}${c.problems.length?`<div class="note-block"><h3>请先核对</h3><ul>${c.problems.map(p=>`<li>${esc(p)}</li>`).join('')}</ul></div>`:''}<div class="actions">${d.status!=='cancelled'?button('上传往来依据','upload'):''}${d.status==='draft'?button(actions.confirm,'confirm'):''}${['draft','active'].includes(d.status)?button('修改往来与分期','edit'):''}${live?button(actions.settle,'settle')+button('记录跟进结果','followup')+button(actions.close,'close'):''}${d.status==='closed'?button(actions.reopen,'reopen'):''}${['draft','active'].includes(d.status)?button(actions.cancel,'cancel'):''}</div><section class="section-gap"><h3>分期与余额</h3>${terms(c.terms)}</section><section class="section-gap"><h3>往来依据</h3><p>${esc(c.basis.label)} · ${esc(c.basis.party)}</p>${f.basis_kind==='manual'?'<p class="small muted">依据本地原件登记，请同时核对下方附件。</p>':button('查看来源'+(f.basis_kind==='purchase'?'采购':'合同'),'source')}${f.party_exception?`<p>主体关系：${esc(f.party_exception)}</p>`:''}${c.originals.map(o=>o.error?`<p class="danger">${esc(o.error)}</p>`:`<p><a href="${base}/${encodeURIComponent(id)}/originals/${encodeURIComponent(o.id)}">${esc(o.filename)}</a> · ${esc(o.reason)}</p>`).join('')||'<p>尚无原件。请上传往来及分期依据，再确认。</p>'}</section><section class="section-gap"><h3>结算归属与解除历史</h3>${c.settlements.map(a=>{const v=a.data;return `<article class="wf-material"><p><strong>${cashNames[v.direction]} ${number(v.amount)}</strong> · ${esc(f.terms.find(t=>t.key===v.term_key)?.title||'旧分期')} · ${v.status==='active'?'有效':'已解除'}</p><p>${esc(v.reference)} · ${esc(v.occurred_on)} · ${esc(v.note)}</p>${v.purchase_allocation_id?'<p class="small muted">引用采购已有付款分配，没有重复占款。</p>':''}${v.party_exception?`<p>主体关系：${esc(v.party_exception)}</p>`:''}${v.release?`<p>解除说明：${esc(v.release.note)}</p>`:''}<div class="actions">${button('查看实际收付款','entry',v.entry_id)}${live&&v.status==='active'?button(actions.release,'release',a.id):''}</div></article>`;}).join('')||'<p>尚未关联实际收付款。</p>'}</section>${noncash(c.noncash_documents||[])}<section class="section-gap"><h3>跟进结果</h3>${[...d.followups].reverse().map(h=>`<article class="wf-material"><p>${esc(h.occurred_on)} · ${esc(h.contact)} · ${esc(h.actor)}</p><p>${esc(h.outcome)}</p><p>${h.next_followup?'下次跟进 '+esc(h.next_followup):'本次未约定后续日期'}</p></article>`).join('')||'<p>尚无跟进结果。</p>'}</section><details class="section-gap"><summary>办理与变更历史</summary>${[...d.history].reverse().map(h=>`<article class="wf-material"><p>${esc(h.occurred_on)} · ${esc(h.actor)} · ${esc(actions[h.action]||'更新记录')}</p><p>${esc(h.note)}</p>${h.before?`<details><summary>变更前的分期</summary>${h.before.facts.terms.map(t=>`<p>${esc(t.title)} · ${esc(t.due)} · ${number(t.amount)}</p>`).join('')}</details>`:''}</article>`).join('')}</details>`);
  }
  function termRow(t,i){return `<fieldset class="obli-edit-term" data-term="${esc(t.key)}"><legend>分期 ${i+1}</legend><div class="field-grid">${field('分期名称 '+(i+1),'term_title',t.title,'text','required minlength="2" maxlength="100"')}${field('到期日期 '+(i+1),'term_due',t.due,'date','required')}${field('分期金额 '+(i+1),'term_amount',t.amount,'number','required min="0.01" step="0.01" max="999999999999.99"')}</div>${button('移除此期','remove-term')}</fieldset>`;}
  async function edit(isNew,seed={}){
    const f=isNew?{code:'',title:'',direction:'payable',party:'',amount:'',booked_on:day(),basis_kind:'manual',basis_id:null,basis_reference:'',purpose:'',party_exception:'',terms:[{key:'first',title:'一次结算',due:day(),amount:''}],...seed}:s.check.obligation.data.facts;
    openDialog(isNew?'建立应收应付':'修改往来与分期',`<form id="obli-edit" data-new="${isNew}"><div class="field-grid">${field('往来编号','code',f.code,'text',`required minlength="2" maxlength="80" pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){1,79}" ${isNew?'':'readonly'}`)}${field('往来名称','title',f.title,'text','required minlength="2" maxlength="160"')}<label>收付方向<select aria-label="收付方向" name="direction">${Object.entries(directions).map(([k,v])=>`<option value="${k}"${f.direction===k?' selected':''}>${v}</option>`).join('')}</select></label>${field('往来对方','party',f.party,'text','required minlength="2" maxlength="160"')}${field('往来总金额（元）','amount',f.amount,'number','required min="0.01" step="0.01" max="999999999999.99"')}${field('往来发生日期','booked_on',f.booked_on,'date','required')}</div><label>依据类型<select aria-label="依据类型" name="basis_kind" id="obli-basis-kind">${[['manual','本地原件'],['contract','已有合同'],['purchase','已有采购']].map(([k,v])=>`<option value="${k}"${f.basis_kind===k?' selected':''}>${v}</option>`).join('')}</select></label><div id="obli-manual">${field('原件依据编号','basis_reference',f.basis_reference,'text','minlength="2" maxlength="200"')}</div><div id="obli-source-controls"><label>按来源名称或对方查找<input aria-label="查找往来依据" id="obli-source-query" maxlength="160"></label>${button('查找来源','source-search')}<label>选择来源<select aria-label="选择往来来源" name="basis_id" id="obli-source-id"></select></label><p id="obli-source-info" class="note-block"></p></div>${area('主体不一致时的关系依据','party_exception',f.party_exception,'maxlength="1000"')}${area('业务用途','purpose',f.purpose,'required minlength="2" maxlength="1000"')}<h3>分期计划</h3><p class="small muted">各期合计须等于总金额。已有结算的分期不能直接删除或减到已结金额以下。</p><div id="obli-edit-terms">${f.terms.map(termRow).join('')}</div>${button('增加一期','add-term')}${isNew?testCheck:''}<div class="form-footer"><button class="primary">${isNew?'保存往来草稿':'预览变更依据'}</button></div></form>`);
    const rows=await api('/api/people/records');
    s.employees=rows.filter(row=>row.kind==='employee'&&(['active','offboarding'].includes(row.data.status)||row.id===f.employee_id));
    $('#obli-edit').insertAdjacentHTML('afterbegin',`<fieldset class="settlement-card"><legend>员工结算归属（普通业务往来可不选）</legend><div class="field-grid"><label>归属员工<select aria-label="往来归属员工" name="employee_id"${isNew?'':' disabled'}><option value="">非员工结算往来</option>${s.employees.map(row=>`<option value="${esc(row.id)}"${row.id===f.employee_id?' selected':''}>${esc(row.data.name)} · ${esc(row.data.code)}</option>`).join('')}</select></label><label>结算类别<select aria-label="员工往来结算类别" name="employee_category"${isNew?'':' disabled'}><option value="">请选择结算类别</option>${Object.entries(employeeCategories).map(([key,label])=>`<option value="${key}"${key===f.employee_category?' selected':''}>${esc(label)}</option>`).join('')}</select></label></div><p class="small muted">工资和补偿登记应付，员工借款归还登记应收。员工归属按本人编号保留，建立后不能转给另一位同名员工；错误归属须先取消错误登记。</p></fieldset>`);
    if(s.settlementReturn||s.subscriptionReturn)$('#dialog-body').insertAdjacentHTML('afterbegin',settlementReturn());
    employeeBinding();await sourceOptions(f.basis_id);
  }
  function employeeBinding(){
    const form=$('#obli-edit');if(!form)return;
    const employee=form.elements.employee_id.value,category=form.elements.employee_category;
    category.required=!!employee;category.disabled=!employee||form.dataset.new!=='true';
    if(!employee)category.value='';
    const bound=!!employee;
    for(const name of ['direction','party','basis_kind'])form.elements[name].disabled=bound;
    if(bound){
      form.elements.basis_kind.value='manual';
      if(category.value)form.elements.direction.value=category.value==='loan'?'receivable':'payable';
      const person=s.employees.find(row=>row.id===employee);
      if(person&&form.dataset.new==='true')form.elements.party.value=person.data.name;
    }
  }
  async function sourceOptions(selected=null){
    const kind=$('#obli-basis-kind').value,manual=kind==='manual';$('#obli-manual').hidden=!manual;$('#obli-source-controls').hidden=manual;
    const ref=$('#obli-manual input'),select=$('#obli-source-id');ref.required=manual;ref.disabled=!manual;select.required=!manual;select.disabled=manual;
    if(manual){s.options=[];return;}
    const query=$('#obli-source-query').value,reply=await api(base+'/basis-options?kind='+kind+'&query='+encodeURIComponent(query));
    if(!$('#obli-basis-kind')||$('#obli-basis-kind').value!==kind)return;s.options=reply.items;
    select.innerHTML='<option value="">请选择已核对的来源</option>'+s.options.map(o=>`<option value="${esc(o.id)}"${o.id===selected?' selected':''}>${esc(o.label)} · ${esc(o.total)} 元</option>`).join('');
    $('#obli-source-info').textContent=reply.notice||(s.options.length?'选择后核对对方、币种和来源总额。':'未找到可用来源，请先确认合同或完成采购下单。');sourceInfo();
  }
  function sourceInfo(){const item=s.options.find(o=>o.id===$('#obli-source-id')?.value);if(item)$('#obli-source-info').textContent='来源对方：'+item.party+'；人民币 '+item.total+' 元。累计往来不能超过来源总额。';}
  function facts(form){
    const fd=new FormData(form),f=Object.fromEntries(['code','title','direction','party','amount','booked_on','basis_kind','purpose','party_exception'].map(k=>[k,form.elements[k].value]));
    f.employee_id=form.elements.employee_id.value||null;f.employee_category=form.elements.employee_category.value||null;
    f.currency='CNY';f.basis_id=fd.get('basis_id')||null;f.basis_reference=fd.get('basis_reference')||'';
    f.terms=[...form.querySelectorAll('[data-term]')].map(el=>({key:el.dataset.term,title:el.querySelector('[name=term_title]').value,due:el.querySelector('[name=term_due]').value,amount:el.querySelector('[name=term_amount]').value}));
    return f;
  }
  async function form(action,id=''){
    const c=s.check,r=c.obligation;
    if(action==='upload'){openDialog('上传往来依据',`<form id="obli-upload"><label>合同、分期约定或跟进依据<input aria-label="往来依据文件" name="original" type="file" required></label>${area('原件说明','reason','','required minlength="2" maxlength="500"')}<p class="small muted">单件不超过 8 MB。原件会保留；补充依据后请重新核对结清结果。</p><button class="primary">保存往来依据</button></form>`);return;}
    if(!c.originals.some(o=>!o.error)){notice('请先上传并核对本往来的依据原件。',true);return;}
    let extra='';
    if(action==='settle'){
      s.candidates=await api(base+'/'+r.id+'/candidates');
      if(!s.candidates.length){notice(r.data.facts.basis_kind==='purchase'?'没有可用的采购付款分配，请先到收付款台账分配到本采购。':'没有可用的收付款，请先登记并确认实际资金事实。',true);return;}
      extra=`<label>实际收付款<select aria-label="实际收付款" name="candidate" id="obli-candidate">${s.candidates.map((v,i)=>`<option value="${i}">${esc(v.entry.data.facts.reference)} · ${cashNames[v.entry.data.facts.direction]} · 可用 ${esc(v.available)} 元</option>`).join('')}</select></label><p id="obli-candidate-info" class="note-block"></p><label>结算归属分期<select aria-label="结算归属分期" name="term_key" id="obli-term">${c.terms.map(t=>`<option value="${esc(t.key)}">${esc(t.title)} · 未结 ${esc(t.remaining)} 元</option>`).join('')}</select></label>${field('本次结算金额（元）','amount','','number','required min="0.01" step="0.01"')}${area('对方不一致时的关系依据','party_exception','','maxlength="1000"')}`;
    }
    if(action==='release'){const a=c.settlements.find(v=>v.id===id);extra=`<input type="hidden" name="allocation_id" value="${esc(id)}"><p class="note-block">仅解除 ${esc(a.data.reference)} 在本期的 ${number(a.data.amount)} 归属，其余分配保留。不会退款或撤销银行交易。</p>`;}
    if(action==='followup')extra=field('本次联系对象或渠道','contact','','text','required minlength="2" maxlength="160"')+area('沟通结果与下一步','outcome','','required minlength="2" maxlength="1000"')+field('下次跟进日期（可不填）','next_followup','','date');
    if(action==='close')extra=`<p>本次未结金额 ${number(c.remaining)}。所有分期结清且原件及来源仍有效后，才可确认。</p>${terms(c.terms)}`;
    if(action==='confirm')extra=`<p>请对照原件核对对方、总金额及每期到期日。确认不会产生付款。</p>${terms(c.terms)}`;
    if(action==='reopen')extra='<p class="note-block">保留此前结清和结算记录，重新核对后可补充退款、解除错误分配或更正分期。</p>';
    if(action==='cancel')extra='<p class="note-block">用于取消错误登记。须先解除所有结算；原件和历史保留，不表示撤销合同或银行交易。</p>';
    openDialog(actions[action],`${settlementReturn()}<form id="obli-action" data-action="${action}">${extra}${common()}<button class="primary">${actions[action]}</button></form>`);
    if(action==='settle'){
      $('#obli-action').insertAdjacentHTML('afterbegin',field('查找流水编号、对方或账户','candidate_query','','text','id="obli-candidate-query" maxlength="160"')+button('查找可结算资金','candidate-search')+'<p class="small muted">最多显示 100 项可用资金，可输入关键词缩小范围。</p>');
      $('#obli-candidate').required=true;candidateInfo();
    }
  }
  function candidateInfo(){
    const v=s.candidates[Number($('#obli-candidate').value)];
    if(!v){$('#obli-candidate-info').textContent='未找到可用资金，请换一个关键词查找。';$('#obli-action [name=amount]').value='';return;}
    const f=v.entry.data.facts,t=s.check.terms.find(t=>t.key===$('#obli-term').value),refund=f.direction.startsWith('refund_');
    $('#obli-candidate-info').textContent=f.party+' · '+f.occurred_on+' · '+f.account+'。'+(v.purchase_allocation_id?'引用采购已登记的付款分配，不重复占款。':'归属到本往来后，会占用该收付款的可分配金额。');
    const amount=$('#obli-action [name=amount]');amount.max=String(refund?Number(v.available):Math.min(Number(v.available),Number(t.remaining)));amount.value=Number(amount.max)>0?amount.max:'';
    $('#obli-action [name=party_exception]').required=v.party_difference;
  }
  document.addEventListener('click',async event=>{
    const b=event.target.closest('[data-obli]');if(!b)return;b.disabled=true;
    try{
      const action=b.dataset.obli;
      if(action==='list'||action==='cash'){if($('#detail').open)$('#detail').close();state.page=action==='cash'?'cashbook':'obligations';await refresh();}
      else if(action==='open')await open(b.dataset.id);
      else if(action==='new'||action==='edit')await edit(action==='new');
      else if(action==='source-search')await sourceOptions();
      else if(action==='candidate-search'){
        const query=$('#obli-candidate-query').value;
        s.candidates=await api(base+'/'+s.check.obligation.id+'/candidates?query='+encodeURIComponent(query));
        $('#obli-candidate').innerHTML=s.candidates.length?s.candidates.map((v,i)=>`<option value="${i}">${esc(v.entry.data.facts.reference)} · ${cashNames[v.entry.data.facts.direction]} · 可用 ${esc(v.available)} 元</option>`).join(''):'<option value="">没有匹配的可用资金</option>';
        candidateInfo();delete $('#obli-action')._key;
      }
      else if(action==='search'){s.query=$('#obli-query').value;list();}
      else if(action==='add-term'){
        const count=$$('#obli-edit-terms [data-term]').length;if(count>=36)throw new Error('最多登记 36 期，请核对分期安排。');
        $('#obli-edit-terms').insertAdjacentHTML('beforeend',termRow({key:'t_'+crypto.randomUUID().replaceAll('-',''),title:'',due:day(),amount:''},count));delete $('#obli-edit')._key;
      }else if(action==='remove-term'){
        if($$('#obli-edit-terms [data-term]').length===1)throw new Error('至少保留一期结算计划。');b.closest('[data-term]').remove();delete $('#obli-edit')._key;
      }else if(action==='entry')await CashUI.open(b.dataset.id);
      else if(action==='source'){const f=s.check.obligation.data.facts;if(f.basis_kind==='purchase')await PurchaseUI.open(f.basis_id);else{await refresh();showDetail('legal',f.basis_id);}}
      else await form(action,b.dataset.id);
    }catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  const $$=selector=>document.querySelectorAll(selector);
  document.addEventListener('change',event=>{
    if(event.target.closest('#obli-edit')&&['employee_id','employee_category'].includes(event.target.name)){employeeBinding();sourceOptions().catch(()=>notice('依据暂未打开，请重新核对往来后重试。',true));}
    if(event.target.id==='obli-basis-kind')sourceOptions().catch(e=>notice(e.message,true));
    if(event.target.id==='obli-source-id')sourceInfo();
    if(['obli-candidate','obli-term'].includes(event.target.id))candidateInfo();
    if(event.target.id==='obli-filter-direction'){s.direction=event.target.value;list();}
    if(event.target.id==='obli-filter-state'){s.filter=event.target.value;list();}
  });
  document.addEventListener('submit',async event=>{
    if(!event.target.id.startsWith('obli-'))return;event.preventDefault();const el=event.target,fd=new FormData(el),b=event.submitter;b.disabled=true;el._key ||= crypto.randomUUID();
    try{
      if(el.id==='obli-edit'){
        const f=facts(el);
        if(el.dataset.new==='true'){const r=await api(base,{key:el._key,facts:f,synthetic:!realData});await open(r.id);}
        else{
          const source=await api(base+'/basis-preview',f);s.proposal={facts:f,basis:source};
          openDialog('核对往来变更',`<form id="obli-action" data-action="amend"><p>${esc(source.label)} · ${esc(source.party)} · 来源 ${number(source.total)}</p><p>新总额 ${number(f.amount)}，请对照变更依据核对分期。</p>${terms(f.terms.map(t=>({...t,net:s.check.terms.find(old=>old.key===t.key)?.net||'0.00',remaining:(Number(t.amount)-Number(s.check.terms.find(old=>old.key===t.key)?.net||0)).toFixed(2)})))}${common()}<button class="primary">${actions.amend}</button></form>`);return;
        }
      }else if(el.id==='obli-upload'){
        const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的往来依据。');
        const response=await fetch(base+'/'+s.check.obligation.id+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':el._key,'X-Record-Version':String(s.check.obligation.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason'))},body:file});
        const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'原件未保存，请检查文件后重试。');await open(s.check.obligation.id);
      }else{
        const action=el.dataset.action,r=s.check.obligation,body={key:el._key,version:r.version,occurred_on:fd.get('occurred_on'),note:fd.get('note'),evidence_ids:fd.getAll('evidence_ids'),confirmed:fd.has('confirmed')};
        if(!body.evidence_ids.length)throw new Error('请至少选择一件办理依据。');
        if(action==='confirm')body.source_fingerprint=s.check.basis.fingerprint;
        if(action==='amend')Object.assign(body,{facts:s.proposal.facts,source_fingerprint:s.proposal.basis.fingerprint});
        if(action==='close')body.check_fingerprint=s.check.fingerprint;
        if(action==='release')body.allocation_id=fd.get('allocation_id');
        if(action==='followup')Object.assign(body,{contact:fd.get('contact'),outcome:fd.get('outcome'),next_followup:fd.get('next_followup')||null});
        if(action==='settle'){const v=s.candidates[Number(fd.get('candidate'))];if(!v)throw new Error('请先查找并选择可用收付款。');Object.assign(body,{entry_id:v.entry.id,entry_version:v.entry.version,amount:fd.get('amount'),term_key:fd.get('term_key'),purchase_allocation_id:v.purchase_allocation_id,party_exception:fd.get('party_exception')});}
        await api(base+'/'+r.id+'/'+action,body);await open(r.id);
      }
      notice('往来办理记录已保存。');if(state.page==='obligations')await render();
    }catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  document.addEventListener('input',event=>{const f=event.target.closest('form[id^="obli-"]');if(f)delete f._key;});
  document.addEventListener('click',async event=>{const btn=event.target.closest('[data-obli-legal-return]');if(!btn)return;btn.disabled=true;try{const origin=s.legalReturn;s.legalReturn=null;await LegalUI.openFromReminder(origin.id,origin.workflow);}catch(error){notice(error.message,true);}finally{if(btn.isConnected)btn.disabled=false;}});
  async function openFromReminder(id,workflowReturn=false,legalReturn=null,employeeReturn=null,subscriptionReturn=null){s.workflowReturn=workflowReturn;s.legalReturn=legalReturn;s.settlementReturn=employeeReturn;s.subscriptionReturn=subscriptionReturn;state.page='obligations';document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='finance'));await render();await open(id);}
  async function newForEmployee(id,category){
    if(!Object.hasOwn(employeeCategories,category))throw new Error('请重新选择员工结算类别。');
    const person=(await api('/api/people/employment/'+encodeURIComponent(id))).employee;
    if(!['active','offboarding'].includes(person.data.status))throw new Error('这位员工已不在可登记阶段，请核对后续办理方案。');
    s.workflowReturn=false;s.legalReturn=null;s.subscriptionReturn=null;s.settlementReturn=id;state.page='obligations';
    document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='finance'));
    await render();await edit(true,{employee_id:id,employee_category:category,party:person.data.name,direction:category==='loan'?'receivable':'payable',basis_kind:'manual'});
  }
  const openFromSubscription=(id,owner)=>openFromReminder(id,false,null,null,owner);
  const clearSubscriptionReturn=()=>{s.subscriptionReturn=null;};
  return {render,open,openFromReminder,newForEmployee,openFromSubscription,clearSubscriptionReturn};
})();
