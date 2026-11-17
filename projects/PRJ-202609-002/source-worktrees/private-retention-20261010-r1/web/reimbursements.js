'use strict';
const ReimbursementUI=(()=>{
  const base='/api/finance-operations/reimbursements',s={check:null,rows:[],filter:'pending',query:'',receipts:[],employees:[],candidates:[],generation:0,listGeneration:0,owner:null};
  const freeze=value=>{if(value&&typeof value==='object'){Object.values(value).forEach(freeze);Object.freeze(value);}return value;};
  const snapshot=value=>freeze(JSON.parse(JSON.stringify(value)));
  const capture=()=>({generation:s.generation,page:state.page,csrf:state.csrf,navigation:state.navigationGeneration||0,dialog:state.dialogGeneration||0,dialogOwner:state.dialogOwner||'',opened:!!$('#detail').open,workflowReturn:!!s.workflowReturn});
  function begin(){s.generation++;return capture();}
  function current(owner){return !!owner&&owner.generation===s.generation&&owner.page===state.page&&owner.csrf===state.csrf&&owner.navigation===(state.navigationGeneration||0)&&owner.dialog===(state.dialogGeneration||0)&&owner.dialogOwner===(state.dialogOwner||'')&&!$('#workspace').hidden&&(!owner.opened||$('#detail').open);}
  function validForm(form,context=form?._expContext){return !!context&&form.isConnected&&$('#detail').open&&current(context.owner)&&context.formId===form.id&&context.action===(form.dataset.action||'')&&context.isNew===(form.dataset.new==='true')&&$('#dialog-body form[id^="exp-"]')===form;}
  function show(owner,title,html){
    if(!current(owner))return null;
    openDialog(title,html,'reimbursements');owner.dialog=state.dialogGeneration;owner.dialogOwner=state.dialogOwner;owner.opened=true;s.owner=Object.freeze({...owner});
    const form=$('#dialog-body form[id^="exp-"]');
    if(form)form._expContext=Object.freeze({owner:s.owner,formId:form.id,action:form.dataset.action||'',isNew:form.dataset.new==='true',row:s.check?Object.freeze({id:s.check.reimbursement.id,version:s.check.reimbursement.version}):null,check:s.check,candidates:s.candidates});
    return s.owner;
  }
  const failure=()=>notice('报销办理未完成，请核对当前资料后重试。',true);
  const names={draft:'待补齐',submitted:'待批准',returned:'已退回，待修改',approved:'待结清',closed:'已办结',cancelled:'已取消'};
  const actions={submit:'提交费用核对',approve:'确认逐项批准',return:'退回修改',cancel:'取消错误申请',settle:'关联实际付款或退款',release:'解除本项付款归属',close:'确认报销办结',reopen:'重新办理报销',edit:'保存报销修改','review-duplicates':'核对费用来源'};
  labels.reimbursements='费用报销';
  const day=()=>new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const button=(text,action,id='')=>`<button type="button" data-exp="${action}" data-id="${esc(id)}">${esc(text)}</button>`;
  const field=(label,name,value='',type='text',attrs='')=>`<label>${esc(label)}<input aria-label="${esc(label)}" name="${name}" value="${esc(value)}" type="${type}" ${attrs}></label>`;
  const area=(label,name,value='',attrs='')=>`<label>${esc(label)}<textarea aria-label="${esc(label)}" name="${name}" ${attrs}>${esc(value)}</textarea></label>`;
  const yuan=value=>value===null?'尚未核准':esc(value)+' 元';
  const status=c=>c.reimbursement.data.status==='closed'&&!c.closed_current?'此前办结需复核':names[c.reimbursement.data.status];
  const common=()=>field('实际办理日期','occurred_on',day(),'date','required')+area('办理说明','note','','required minlength="2" maxlength="1000"')+`<fieldset class="emp-evidence"><legend>选择本次办理依据</legend>${s.check.originals.filter(o=>!o.error).map(o=>`<label class="check"><input type="checkbox" name="evidence_ids" value="${esc(o.id)}">${esc(o.filename)}</label>`).join('')}</fieldset>`+confirmCheck;
  async function render(owner=capture()){
    const generation=++s.listGeneration,active=()=>current(owner)&&generation===s.listGeneration;
    heading('费用报销','逐项核对费用和票据，批准后关联实际付款。这里不会发起转账。',button('新增报销','new')+'<button data-cash="list">收付款台账</button>');
    try{const rows=await api(base,undefined,{},active);if(!active())return false;s.rows=rows;list();return true;}catch(e){if(active())failure();return false;}
  }
  function list(){
    const rows=s.rows.filter(c=>{const f=c.reimbursement.data.facts,d=c.reimbursement.data;return (s.filter==='all'||(s.filter==='pending'?!['closed','cancelled'].includes(d.status)||(d.status==='closed'&&!c.closed_current):d.status===s.filter))&&(f.code+' '+f.title+' '+f.claimant).toLowerCase().includes(s.query.toLowerCase());});
    $('#content').innerHTML=`<section class="wf-controls"><label>报销状态<select id="exp-filter" aria-label="报销状态"><option value="pending"${s.filter==='pending'?' selected':''}>未办完</option><option value="all"${s.filter==='all'?' selected':''}>全部</option>${Object.entries(names).map(([k,v])=>`<option value="${k}"${s.filter===k?' selected':''}>${v}</option>`).join('')}</select></label>${field('搜索报销人、名称或编号','query',s.query,'text','id="exp-query" maxlength="160"')}${button('查找报销','search')}</section><section class="panel"><div class="panel-heading"><h2>费用申请与办理结果</h2><span>${rows.length} 项</span></div>${rows.map(c=>{const f=c.reimbursement.data.facts;return `<article class="record"><div class="record-main"><p class="record-title">${esc(f.claimant)} · ${esc(f.title)}</p><p>${esc(f.code)} · ${status(c)}</p><p>申请 ${yuan(c.requested)} · 核准 ${yuan(c.approved)} · ${c.remaining===null?'批准后登记付款':Number(c.remaining)<0?'需退回 '+yuan(String(-Number(c.remaining))):'未付 '+yuan(c.remaining)}</p></div>${button('核对报销','open',c.reimbursement.id)}</article>`;}).join('')||'<div class="empty"><h3>当前没有这类报销</h3><p>可新增自己或员工的费用申请，也可切换状态查看历史。</p></div>'}</section>`;
  }
  function lineDetails(c){
    const d=c.reimbursement.data,amounts=Object.fromEntries((d.approval?.amounts||[]).map(x=>[x.key,x]));
    return d.facts.lines.map((line,i)=>{const source=d.sources[line.key],decision=amounts[line.key];return `<article class="exp-line"><div><h4>费用 ${i+1} · ${esc(line.category)}</h4><p>${esc(line.expense_on)} · ${esc(line.merchant)}</p><p>${esc(line.description)}</p>${line.source_reference?`<p>交易／行程编号：${esc(line.source_reference)} · 整笔金额 ${yuan(line.source_amount)}</p>`:''}<p>${source?'发票 '+esc(source.label)+' · '+esc(source.party):'未关联发票：'+esc(line.exception_reason)}</p>${line.merchant_exception?`<p>商家关系：${esc(line.merchant_exception)}</p>`:''}${source?button('查看来源发票','receipt',source.id):''}</div><dl><div><dt>申请</dt><dd>${yuan(line.amount)}</dd></div><div><dt>核准</dt><dd>${decision?yuan(decision.amount):'尚未核准'}</dd></div></dl>${decision?.reason?`<p>核准说明：${esc(decision.reason)}</p>`:''}</article>`;}).join('');
  }
  function reviewDetails(review){
    if(!review)return '';
    return summary([['核对人',review.actor],['实际核对日期',review.occurred_on],['核对说明',review.note]])+
      (review.decisions||[]).map(decision=>{
        const candidate=review.candidates?.find(v=>v.line_key===decision.line_key&&v.other_claim_id===decision.other_claim_id&&v.other_line_key===decision.other_line_key);
        return '<article class="wf-material"><h4>'+esc(candidate?.other_code||'对照报销')+' · '+(decision.conclusion==='same_source_split'?'同一笔费用拆分报销':'对照原件后认定为不同费用')+'</h4><p>'+esc(decision.reason)+'</p></article>';
      }).join('');
  }
  function duplicateDetails(c){
    const dc=c.duplicate_check;if(!dc)return '';
    const labels={clear:'当前未列出待核对的相同或疑似来源',pending:'有费用来源需要本人核对',reviewed:'已记录当前费用来源核对意见'};
    return '<section class="section-gap"><h3>费用来源与重复核对</h3><p>'+esc(labels[dc.status]||'请对照原件核对费用来源')+'</p>'+
      (dc.warnings||[]).map(text=>'<p class="note-block">'+esc(text)+'</p>').join('')+
      reviewDetails(dc.current_review)+(c.reimbursement.data.approval?.duplicate_review?'<details><summary>此前批准时采用的核对意见（仅历史）</summary>'+reviewDetails(c.reimbursement.data.approval.duplicate_review)+'</details>':'')+(dc.candidates||[]).map(v=>'<article class="wf-material"><h4>'+esc(v.other_code)+' · '+(v.classification==='same_source_split'?'同一笔来源的拆分':'需要对照原件的疑似费用')+'</h4><p>其他申请 '+yuan(v.other_amount)+(v.source_amount?' · 整笔金额 '+yuan(v.source_amount):'')+'</p>'+(v.source_reference?'<p>交易／行程编号：'+esc(v.source_reference)+'</p>':'')+(Array.isArray(v.shared_proof_sha256)&&v.shared_proof_sha256.some(hash=>typeof hash==='string'&&/^[0-9a-f]{64}$/.test(hash))?'<p>两项费用的原始依据内容相同，请核对是否为同一笔费用。</p>':'')+button('查看对照报销','open',v.other_claim_id)+'</article>').join('')+
      (dc.candidates?.length&&c.reimbursement.data.facts.lines.some(line=>line.source_reference)&&!['draft','returned','submitted'].includes(c.reimbursement.data.status)?'<p>如需更新来源核对，请先退回修改；已发生付款和旧批准仍会保留。</p>':'')+'</section>';
  }
  function canReview(c){return c.duplicate_check?.candidates?.length&&c.reimbursement.data.status!=='cancelled'&&(!c.reimbursement.data.facts.lines.some(line=>line.source_reference)||['draft','returned','submitted'].includes(c.reimbursement.data.status));}
  async function open(id,owner=begin()){
    const result=await api(base+'/'+encodeURIComponent(id),undefined,{},()=>current(owner));if(!current(owner))return null;
    s.check=snapshot(result);s.candidates=[];const c=s.check,d=c.reimbursement.data,f=d.facts,active=!['closed','cancelled'].includes(d.status);
    const shown=show(owner,f.title,`<section class="wf-case-intro"><p class="eyebrow">${status(c)} · ${esc(f.code)}</p><h3>${esc(f.claimant)}</h3><p>${esc(f.purpose)}</p><p>报销日期 ${esc(f.submitted_on)} · 计划付款 ${esc(f.due)}</p></section>${summary([['申请金额',yuan(c.requested)],['本人核准',yuan(c.approved)],['实际付款',yuan(c.paid)],['已退回',yuan(c.refunded)],['净付款',yuan(c.net)],[Number(c.remaining)<0?'需退回金额':'核准未付',c.remaining===null?'尚未核准':yuan(Number(c.remaining)<0?(-Number(c.remaining)).toFixed(2):c.remaining)]])}${c.problems.length?`<div class="note-block"><h3>需要重新核对</h3><ul>${c.problems.map(p=>`<li>${esc(p)}</li>`).join('')}</ul></div>`:''}<div class="actions">${d.status!=='cancelled'?button('上传报销依据','upload'):''}${['draft','returned'].includes(d.status)?button(actions.edit,'edit')+button(actions.submit,'submit'):''}${d.status==='submitted'?button(actions.approve,'approve'):''}${['submitted','approved'].includes(d.status)?button(actions.return,'return'):''}${d.status==='approved'||(active&&c.settlements.length)?button(actions.settle,'settle'):''}${d.status==='approved'?button(actions.close,'close'):''}${d.status==='closed'?button(actions.reopen,'reopen'):''}${active?button(actions.cancel,'cancel'):''}${canReview(c)?button(actions['review-duplicates'],'review-duplicates'):''}</div><section class="section-gap"><h3>费用明细与核准结果</h3>${lineDetails(c)}</section>${duplicateDetails(c)}<section class="section-gap"><h3>原始依据</h3>${c.originals.map(o=>o.error?`<p class="danger">${esc(o.error)}</p>`:`<p><a href="${base}/${encodeURIComponent(id)}/originals/${encodeURIComponent(o.id)}">${esc(o.filename)}</a> · ${esc(o.reason)}</p>`).join('')||'<p>请上传费用说明及原始凭据，再提交核对。</p>'}</section><section class="section-gap"><h3>实际付款与退款归属</h3>${c.settlements.map(a=>{const v=a.data;return `<article class="wf-material"><p>${v.direction==='payment'?'付款':'退款'} ${yuan(v.amount)} · ${v.status==='active'?'有效':'已解除'}</p><p>${esc(v.reference)} · ${esc(v.occurred_on)} · ${esc(v.note)}</p>${v.party_exception?`<p>代收付关系：${esc(v.party_exception)}</p>`:''}${v.release?`<p>解除原因：${esc(v.release.note)}</p>`:''}<div class="actions">${button('查看收付款依据','cash',v.entry_id)}${active&&v.status==='active'?button(actions.release,'release',a.id):''}</div></article>`;}).join('')||'<p>尚未关联实际付款。</p>'}</section><details class="section-gap"><summary>旧批准与办理历史</summary>${d.approval_history.map(a=>`<section><h4>此前批准 · ${esc(a.actor)} · ${esc(a.occurred_on)}</h4><p>${esc(a.note)}</p>${reviewDetails(a.duplicate_review)}${a.amounts.map(v=>`<p>${esc(a.facts.lines.find(l=>l.key===v.key)?.description||'原费用')}：${yuan(v.amount)} · ${esc(v.reason)}</p>`).join('')}</section>`).join('')}${[...d.history].reverse().map(h=>`<article><p>${esc(h.occurred_on)} · ${esc(h.actor)} · ${esc(actions[h.action]||'办理记录')}：${esc(h.note)}</p>${h.action==='review-duplicates'?reviewDetails(h):''}${h.before_facts?`<p>修改前用途：${esc(h.before_facts.purpose)}；明细 ${h.before_facts.lines.map(l=>esc(l.description)+' '+yuan(l.amount)).join(' / ')}</p>`:''}</article>`).join('')}</details>`);
    if(shown)void ErpAttributionUI.mount('reimbursement',id,$('#dialog-body'),c.reimbursement.version,()=>current(shown));
    return shown;
  }
  function archiveLink(owner=s.owner){
    if(!current(owner)||state.dialogOwner!=='reimbursements')return;
    if(owner.workflowReturn)$('#dialog-body .actions').insertAdjacentHTML('afterbegin','<button type="button" data-wf="return-finance">返回财务流程</button>');
    if(s.check?.closed_current)$('#dialog-body .actions').insertAdjacentHTML('beforeend',`<a class="link-button" href="${base}/${encodeURIComponent(s.check.reimbursement.id)}/archive">下载报销结案包</a>`);
  }
  function receiptOptions(selected){
    const sources=[...s.receipts];for(const v of Object.values(s.check?.reimbursement.data.sources||{}))if(!sources.some(o=>o.id===v.id))sources.push(v);
    return '<option value="">无发票或稍后补充</option>'+sources.map(v=>`<option value="${esc(v.id)}"${selected===v.id?' selected':''}>${esc(v.label)} · ${esc(v.party)} · ${v.unallocated!==undefined?'可用 '+esc(v.unallocated):'原已关联'} 元</option>`).join('');
  }
  function lineForm(line,index){
    return `<fieldset class="exp-edit-line" data-line="${esc(line.key)}"><legend>费用 ${index+1}</legend><div class="field-grid">${field('费用日期','expense_on',line.expense_on||day(),'date','required')}${field('费用类别','category',line.category||'','text','required minlength="2" maxlength="80"')}${field('费用商家','merchant',line.merchant||'','text','required minlength="2" maxlength="160"')}${field('申请金额（元）','amount',line.amount||'','number','required min="0.01" max="999999999999.99" step="0.01"')}${field('商家交易／行程编号（无发票费用）','source_reference',line.source_reference||'','text','minlength="2" maxlength="160"')}${field('整笔实际金额（元）','source_amount',line.source_amount??'','number','min="0.01" max="999999999999.99" step="0.01"')}<p class="small muted">这两项请同时填写；有发票时不要兼填。整笔金额用于核对拆分报销额度，不会发起付款。</p>${area('费用说明','description',line.description||'','required minlength="2" maxlength="500"')}<label>关联发票<select name="receipt_id" aria-label="关联发票">${receiptOptions(line.receipt_id)}</select></label>${area('未关联发票的原因','exception_reason',line.exception_reason||'','maxlength="1000"')}${area('商家与开票方不同时的依据','merchant_exception',line.merchant_exception||'','maxlength="1000"')}</div>${button('移除此项费用','remove-line')}</fieldset>`;
  }
  async function edit(isNew,owner){
    const c=isNew?null:s.check,active=()=>current(owner);
    const [receipts,employees]=await Promise.all([api(base+'/receipt-options',undefined,{},active),api(base+'/employee-options',undefined,{},active)]);if(!active())return;
    s.check=c;s.receipts=snapshot(receipts.items);s.employees=snapshot(employees);
    const f=isNew?{claimant_kind:'self',submitted_on:day(),due:day(),lines:[{key:'line_'+crypto.randomUUID().replaceAll('-','')}]}:s.check.reimbursement.data.facts;
    show(owner,isNew?'新增费用报销':'修改退回的报销',`<form id="exp-edit" data-new="${isNew}"><div class="field-grid">${field('报销编号','code',f.code||'','text','required pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){1,79}" maxlength="80"')}${field('报销名称','title',f.title||'','text','required minlength="2" maxlength="160"')}<label>报销人类型<select name="claimant_kind" id="exp-kind" aria-label="报销人类型"><option value="self">本人</option><option value="employee"${f.claimant_kind==='employee'?' selected':''}>员工</option></select></label><label>选择员工<select name="employee_id" id="exp-employee" aria-label="选择员工"><option value="">请选择员工</option>${s.employees.map(v=>`<option value="${esc(v.id)}"${f.employee_id===v.id?' selected':''}>${esc(v.name)} · ${esc(v.code)}</option>`).join('')}</select></label>${field('报销人姓名','claimant',f.claimant||'','text','required minlength="2" maxlength="160"')}${field('报销日期','submitted_on',f.submitted_on,'date','required')}${field('计划付款日期','due',f.due,'date','required')}${area('业务用途','purpose',f.purpose||'','required minlength="2" maxlength="1000"')}</div><section class="section-gap">${field('按发票号或开票方查找','receipt_query','','text','id="exp-receipt-query" maxlength="80"')}${button('查找可用发票','receipt-search')}<p id="exp-receipt-notice" class="small muted">${esc(receipts.notice||'仅列出已确认的人民币发票，原票变更后需要重新核对。')}</p></section><div id="exp-lines">${f.lines.map(lineForm).join('')}</div>${button('添加费用明细','add-line')}${isNew?(realData?'':testCheck):common()}<div class="form-footer"><button class="primary">${isNew?'保存报销草稿':actions.edit}</button></div></form>`);
    claimantControls();if(!isNew)$('#exp-edit [name=code]').readOnly=true;
  }
  function claimantControls(){const employee=$('#exp-kind').value==='employee',select=$('#exp-employee'),name=$('#exp-edit [name=claimant]');select.disabled=!employee;select.required=employee;name.readOnly=employee;if(employee)name.value=s.employees.find(v=>v.id===select.value)?.name||'';}
  function readFacts(el){
    const fd=new FormData(el);return {code:fd.get('code'),title:fd.get('title'),claimant_kind:fd.get('claimant_kind'),claimant:fd.get('claimant'),employee_id:fd.get('claimant_kind')==='employee'?fd.get('employee_id'):null,submitted_on:fd.get('submitted_on'),due:fd.get('due'),purpose:fd.get('purpose'),currency:'CNY',lines:[...el.querySelectorAll('[data-line]')].map(line=>{const get=n=>line.querySelector(`[name=${n}]`).value,original=el._expContext?.check?.reimbursement.data.facts.lines.find(v=>v.key===line.dataset.line)||{},reference=get('source_reference').trim(),sourceAmount=get('source_amount');return {...original,...(reference||sourceAmount||Object.hasOwn(original,'source_reference')||Object.hasOwn(original,'source_amount')?{source_reference:reference,source_amount:sourceAmount||null}:{}),key:line.dataset.line,expense_on:get('expense_on'),category:get('category'),merchant:get('merchant'),description:get('description'),amount:get('amount'),receipt_id:get('receipt_id')||null,exception_reason:get('exception_reason'),merchant_exception:get('merchant_exception')};})};
  }
  async function form(action,id,owner){
    const c=s.check,d=c.reimbursement.data;let extra='';
    if(action==='upload'){show(owner,'上传报销依据',`<form id="exp-upload"><label>报销原件<input aria-label="报销原件" type="file" name="original" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg" required></label>${area('原件说明','reason','','required minlength="2" maxlength="1000"')}<button class="primary">保存报销原件</button></form>`);return;}
    if(action==='review-duplicates'){
      if(!canReview(c))throw new Error('请刷新后核对当前费用来源。');
      extra='<p class="note-block">请对照两份费用和完整原件逐项填写。这里记录你的核对结论，不会自动认定无重复或替你批准费用。</p>'+c.duplicate_check.candidates.map((v,i)=>'<fieldset data-duplicate="'+i+'"><legend>'+esc(v.other_code)+' · '+esc(d.facts.lines.find(line=>line.key===v.line_key)?.description||'原费用')+'</legend><p>对照申请 '+yuan(v.other_amount)+(v.source_amount?' · 整笔金额 '+yuan(v.source_amount):'')+'</p>'+(v.source_reference?'<p>交易／行程编号：'+esc(v.source_reference)+'</p>':'')+'<label>本人核对结论<select name="conclusion" aria-label="本人核对结论" required><option value="">请对照原件后选择</option>'+(v.classification==='same_source_split'?'<option value="same_source_split">同一笔费用，按整笔额度拆分报销</option>':'<option value="different_expense">已对照原件，属于不同费用</option>')+'</select></label>'+area('核对依据与原因（至少10个字）','reason','','required minlength="10" maxlength="1000"')+'</fieldset>').join('');
    }
    if(action==='approve')extra=`<p>逐项填写核准金额；核减或不予报销请说明原因。这里不会付款。</p>${d.facts.lines.map(line=>`<fieldset data-decision="${esc(line.key)}"><legend>${esc(line.description)} · 申请 ${yuan(line.amount)}</legend>${field('核准金额（元）','approved_amount',line.amount,'number',`required min="0" max="${esc(line.amount)}" step="0.01"`)}${area('核准或核减说明','reason','','maxlength="1000"')}</fieldset>`).join('')}`;
    if(action==='settle'){
      const candidates=await api(base+'/'+encodeURIComponent(c.reimbursement.id)+'/candidates',undefined,{},()=>current(owner));if(!current(owner))return;s.candidates=snapshot(candidates);
      extra=field('查找流水编号、对方或账户','query','','text','id="exp-candidate-query" maxlength="160"')+button('查找可用收付款','candidate-search')+`<label>实际收付款<select id="exp-candidate" name="candidate" aria-label="实际收付款" required></select></label><p id="exp-candidate-info"></p>`+field('本次归属金额（元）','amount','','number','required min="0.01" step="0.01"')+area('代收付关系及依据','party_exception','','maxlength="1000"');
    }
    if(action==='release')extra=`<input type="hidden" name="allocation_id" value="${esc(id)}"><p>仅解除此项归属，保留原资金和历史；这不是银行撤销。</p>`;
    if(action==='return')extra='<p class="note-block">退回后需重新提交和批准。旧批准及已发生付款保留，不会撤销实际转账。</p>';
    if(action==='cancel')extra='<p class="note-block">取消错误申请前必须解除所有付款归属；原件和历史保留。</p>';
    if(action==='close')extra=`<p>确认费用、核准结果及实际收付款一致。当前核准未付 ${yuan(c.remaining)}。</p>`;
    show(owner,actions[action],`<form id="exp-action" data-action="${action}">${extra}${common()}<button class="primary">${actions[action]}</button></form>`);
    if(action==='settle')candidateOptions();
  }
  function candidateOptions(){
    const form=$('#exp-action');if(!validForm(form))return;const candidates=form._expContext.candidates;
    $('#exp-candidate').innerHTML=candidates.length?candidates.map((v,i)=>`<option value="${i}">${esc(v.entry.data.facts.reference)} · ${v.entry.data.facts.direction==='payment'?'付款':'退款'} · 可用 ${yuan(v.available)}</option>`).join(''):'<option value="">没有匹配的可用收付款</option>';candidateInfo();
  }
  function candidateInfo(){
    const el=$('#exp-action');if(!validForm(el))return;const context=el._expContext,v=context.candidates[Number($('#exp-candidate').value)],amount=el.querySelector('[name=amount]');
    if(!v){$('#exp-candidate-info').textContent='请先登记并确认实际收付款，或换个关键词查找。';amount.value='';return;}
    const f=v.entry.data.facts;$('#exp-candidate-info').textContent=f.party+' · '+f.occurred_on+' · '+f.account;
    amount.max=String(f.direction==='payment'?Math.min(Number(v.available),Number(context.check.remaining)):Number(v.available));amount.value=Number(amount.max)>0?amount.max:'';
    el.querySelector('[name=party_exception]').required=v.party_difference;
  }
  document.addEventListener('click',async event=>{
    const b=event.target.closest('[data-exp]');if(!b||!b.isConnected)return;
    const action=b.dataset.exp;let owner=capture(),active=()=>current(owner);b.disabled=true;
    try{
      if(action==='list'){begin();if($('#detail').open)$('#detail').close();state.page='reimbursements';await refresh();}
      else if(action==='open'){s.workflowReturn=false;owner=begin();const shown=await open(b.dataset.id,owner);if(shown)archiveLink(shown);}
      else if(action==='new'){owner=begin();await edit(true,owner);}
      else if(action==='search'){s.query=$('#exp-query').value;list();}
      else if(action==='cash'){begin();await CashUI.open(b.dataset.id);}
      else if(['receipt-search','candidate-search','add-line','remove-line'].includes(action)){
        const editor=b.closest('form[id^="exp-"]')||$('#dialog-body form[id^="exp-"]'),context=editor?._expContext;
        if(!validForm(editor,context)||editor._expPending||editor._expAttempt)return;
        active=()=>validForm(editor,context);
        if(action==='add-line'){const count=document.querySelectorAll('#exp-lines [data-line]').length;if(count>=60)throw new Error('最多登记 60 项费用，请先核对本次报销范围。');$('#exp-lines').insertAdjacentHTML('beforeend',lineForm({key:'line_'+crypto.randomUUID().replaceAll('-','')},count));delete editor._key;}
        else if(action==='remove-line'){if(document.querySelectorAll('#exp-lines [data-line]').length===1)throw new Error('请至少保留一项费用。');b.closest('[data-line]').remove();delete editor._key;}
        else{
          const search=editor._expSearch=(editor._expSearch||0)+1;
          active=()=>validForm(editor,context)&&search===editor._expSearch&&!editor._expPending&&!editor._expAttempt;
          if(action==='receipt-search'){
            const query=$('#exp-receipt-query').value,selectedIds=[...editor.querySelectorAll('[name=receipt_id]')].map(el=>el.value),selectedSources=s.receipts.filter(v=>selectedIds.includes(v.id));
            const result=await api(base+'/receipt-options?query='+encodeURIComponent(query),undefined,{},active);if(!active())return;
            s.receipts=snapshot([...result.items,...selectedSources.filter(v=>!result.items.some(o=>o.id===v.id))]);
            editor.querySelectorAll('[name=receipt_id]').forEach(select=>{const selected=select.value;select.innerHTML=receiptOptions(selected);});$('#exp-receipt-notice').textContent=result.notice||'已更新发票候选，原先已选发票保留。';
          }else{
            const candidates=await api(base+'/'+encodeURIComponent(context.row.id)+'/candidates?query='+encodeURIComponent($('#exp-candidate-query').value),undefined,{},active);if(!active())return;
            s.candidates=snapshot(candidates);editor._expContext=Object.freeze({...context,candidates:s.candidates});candidateOptions();delete editor._key;
          }
        }
      }else{
        if(!current(s.owner)||!s.check)return;owner=begin();
        if(action==='edit')await edit(false,owner);
        else if(action==='receipt'){
          const source=Object.values(s.check.reimbursement.data.sources).find(v=>v.id===b.dataset.id);
          const info=await api('/api/finance/status',undefined,{},active);if(!active())return;
          show(owner,'来源发票',summary([['发票号',source.label],['开票方',source.party],['原票金额',source.total+' 元']])+(info.running&&safeFinanceUrl(info.url)?'<a class="link-button" target="_blank" rel="noopener noreferrer" href="'+esc(new URL('/receipts/'+encodeURIComponent(source.id),info.url).href)+'">打开财务发票 ↗</a><p>财务工作台需单独登录。</p>':'<p>请启动财务工作台后，按发票号核对原件。</p>'));
        }else await form(action,b.dataset.id,owner);
      }
    }catch(e){if(active())failure();}finally{if(b.isConnected)b.disabled=false;}
  });
  document.addEventListener('change',e=>{if(e.target.id==='exp-filter'){s.filter=e.target.value;list();}if(['exp-kind','exp-employee'].includes(e.target.id))claimantControls();if(e.target.id==='exp-candidate')candidateInfo();});
  document.addEventListener('input',e=>{const f=e.target.closest('form[id^="exp-"]');if(validForm(f)&&!f._expPending&&!f._expAttempt)delete f._key;});
  document.addEventListener('submit',async e=>{
    if(!e.target.id.startsWith('exp-'))return;e.preventDefault();
    const el=e.target,context=el._expContext;if(!validForm(el,context)||el._expPending)return;
    const active=()=>validForm(el,context),fd=new FormData(el),b=e.submitter,row=context.row;
    el._expPending=true;if(b)b.disabled=true;el._key ||= crypto.randomUUID();
    try{
      let attempt=el._expAttempt,result;
      if(!attempt){
        if(el.id==='exp-edit'&&context.isNew)attempt={path:base,body:snapshot({key:el._key,facts:readFacts(el),synthetic:!realData})};
        else if(el.id==='exp-upload'){
          const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的原件。');
          const bytes=await file.arrayBuffer();if(!active())return;
          attempt={path:base+'/'+encodeURIComponent(row.id)+'/originals',upload:true,body:new Uint8Array(bytes).slice().buffer,headers:Object.freeze({'Content-Type':'application/octet-stream','X-CSRF-Token':context.owner.csrf,'X-Command-Key':el._key,'X-Record-Version':String(row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason'))})};
        }else{
          const action=el.id==='exp-edit'?'edit':context.action,body={key:el._key,version:row.version,occurred_on:fd.get('occurred_on'),note:fd.get('note'),evidence_ids:fd.getAll('evidence_ids'),confirmed:fd.get('confirmed')==='on'};
          if(!body.evidence_ids.length)throw new Error('请至少选择一件本次办理依据。');
          if(['submit','approve','close','review-duplicates'].includes(action))body.check_fingerprint=context.check.fingerprint;
          if(action==='edit')body.facts=readFacts(el);
          if(action==='approve')body.amounts=[...el.querySelectorAll('[data-decision]')].map(v=>({key:v.dataset.decision,amount:v.querySelector('[name=approved_amount]').value,reason:v.querySelector('[name=reason]').value}));
          if(action==='review-duplicates'){
            const dc=context.check.duplicate_check,fields=[...el.querySelectorAll('[data-duplicate]')];
            const indexes=fields.map(field=>/^(0|[1-9][0-9]*)$/.test(field.dataset.duplicate)?Number(field.dataset.duplicate):NaN);
            if(!body.confirmed)throw new Error('请本人核对后勾选确认。');
            if(!dc||fields.length!==dc.candidates.length||indexes.some(index=>!Number.isSafeInteger(index)||index<0||index>=dc.candidates.length)||new Set(indexes).size!==fields.length)throw new Error('请重新打开并核对全部费用来源。');
            body.duplicate_fingerprint=dc.fingerprint;
            body.decisions=fields.map((field,index)=>{
              const candidate=dc.candidates[indexes[index]],conclusion=field.querySelector('[name=conclusion]').value,reason=field.querySelector('[name=reason]').value.trim();
              if(!candidate||conclusion!==(candidate.classification==='same_source_split'?'same_source_split':'different_expense')||[...reason].length<10||[...reason].length>1000)throw new Error('请逐项选择本人结论并填写完整核对依据。');
              return {line_key:candidate.line_key,other_claim_id:candidate.other_claim_id,other_line_key:candidate.other_line_key,candidate_fingerprint:candidate.candidate_fingerprint,conclusion,reason};
            });
          }
          if(action==='release')body.allocation_id=fd.get('allocation_id');
          if(action==='settle'){const selected=fd.get('candidate'),candidate=typeof selected==='string'&&/^(0|[1-9][0-9]*)$/.test(selected)?context.candidates[Number(selected)]:null;if(!candidate)throw new Error('请先查找并选择实际收付款。');Object.assign(body,{entry_id:candidate.entry.id,entry_version:candidate.entry.version,amount:fd.get('amount'),party_exception:fd.get('party_exception')});}
          attempt={path:base+'/'+encodeURIComponent(row.id)+'/'+action,body:snapshot(body)};
        }
        if(!active())return;el._expAttempt=attempt=Object.freeze(attempt);
      }
      if(!active())return;
      if(attempt.upload){
        const response=await fetch(attempt.path,{method:'POST',headers:attempt.headers,body:attempt.body});if(!active())return;
        if(!response.ok){const error=new Error('原件未保存，请核对当前资料后重试。');error.status=response.status;throw error;}
        result=await response.json();if(!active())return;
      }else result=await api(attempt.path,attempt.body,{},active);
      if(!active())return;delete el._expAttempt;
      const shown=await open(result.id);if(!shown||!current(shown))return;
      archiveLink(shown);notice('报销办理记录已保存。');if(state.page==='reimbursements')await render(shown);
    }catch(error){
      if(active()){
        if(error.status>=400&&error.status<500){delete el._expAttempt;delete el._key;}
        if(el._expAttempt)notice('尚未确认保存结果。再次保存只会重试刚才的内容；如需修改，请先刷新并核对报销记录。',true);
        else failure();
      }
    }finally{el._expPending=false;if(b?.isConnected)b.disabled=false;}
  });
  async function openFromReminder(id,workflowReturn=false){
    s.workflowReturn=workflowReturn;state.page='reimbursements';const owner=begin();
    document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='finance'));
    if(!await render(owner)||!current(owner))return;
    try{const shown=await open(id,owner);if(shown)archiveLink(shown);}catch(error){if(current(owner))failure();}
  }
  return {render,open,openFromReminder};
})();
