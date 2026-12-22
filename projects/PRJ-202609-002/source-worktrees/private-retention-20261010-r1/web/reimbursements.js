'use strict';
const ReimbursementUI=(()=>{
  const base='/api/finance-operations/reimbursements',s={check:null,rows:[],filter:'pending',query:'',receipts:[],employees:[],candidates:[],generation:0,listGeneration:0,owner:null,form:null,view:null};
  const freeze=value=>{if(value&&typeof value==='object'){Object.values(value).forEach(freeze);Object.freeze(value);}return value;};
  const snapshot=value=>freeze(JSON.parse(JSON.stringify(value)));
  const capture=()=>({generation:s.generation,page:state.page,csrf:state.csrf,navigation:state.navigationGeneration||0,dialog:state.dialogGeneration||0,dialogOwner:state.dialogOwner||'',opened:!!$('#detail').open,workflowReturn:!!s.workflowReturn});
  function begin(){s.generation++;return capture();}
  function current(owner){return !!owner&&owner.generation===s.generation&&owner.page===state.page&&owner.csrf===state.csrf&&owner.navigation===(state.navigationGeneration||0)&&owner.dialog===(state.dialogGeneration||0)&&owner.dialogOwner===(state.dialogOwner||'')&&!$('#workspace').hidden&&(!owner.opened||$('#detail').open);}
  // React pages (frontend/src/pages/Reimbursements.tsx) lay the data out; this module keeps every read,
  // text, decision and write. Dialog pages are dropped when the dialog closes.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['reimbursement-detail','reimbursement-edit','reimbursement-action','reimbursement-upload','reimbursement-receipt'];
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
  const dialogForm=()=>$('#dialog-body form[id^="exp-"]');
  // The form appears after mount returns, so its context waits in s.form until the form is first used.
  function contextOf(form){if(form&&!form._expContext&&s.form&&form.id===s.form.formId&&form===dialogForm())form._expContext=s.form;return form?._expContext;}
  function validForm(form,context=contextOf(form)){return !!context&&form.isConnected&&$('#detail').open&&current(context.owner)&&context.formId===form.id&&context.action===(form.dataset.action||'')&&context.isNew===(form.dataset.new==='true')&&dialogForm()===form;}
  const attach=view=>{s.view=view;return ()=>{if(s.view===view)s.view=null;};};
  function show(owner,title,page,props={},form=null){
    if(!current(owner))return null;
    openDialog(title,'','reimbursements');owner.dialog=state.dialogGeneration;owner.dialogOwner=state.dialogOwner;owner.opened=true;s.owner=Object.freeze({...owner});
    s.form=form&&Object.freeze({owner:s.owner,formId:form.id,action:form.action||'',isNew:!!form.isNew,row:s.check?Object.freeze({id:s.check.reimbursement.id,version:s.check.reimbursement.version}):null,check:s.check,candidates:s.candidates});
    mount(page,$('#dialog-body'),{...props,...(form?{attach}:{})});
    return s.owner;
  }
  const failure=()=>notice('报销办理未完成，请核对当前资料后重试。',true);
  const names={draft:'待补齐',submitted:'待批准',returned:'已退回，待修改',approved:'待结清',closed:'已办结',cancelled:'已取消'};
  const actions={submit:'提交费用核对',approve:'确认逐项批准',return:'退回修改',cancel:'取消错误申请',settle:'关联实际付款或退款',release:'解除本项付款归属',close:'确认报销办结',reopen:'重新办理报销',edit:'保存报销修改','review-duplicates':'核对费用来源'};
  labels.reimbursements='费用报销';
  const day=()=>new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const text=value=>String(value??'');
  const button=(label,action,id='')=>({label,action,id:text(id)});
  const field=(label,name,value='',type='text',attrs={})=>({label,name,value:text(value),type,...attrs});
  const yuan=value=>value===null?'尚未核准':text(value)+' 元';
  const status=c=>c.reimbursement.data.status==='closed'&&!c.closed_current?'此前办结需复核':names[c.reimbursement.data.status];
  const common=()=>({day:day(),items:s.check?s.check.originals.filter(o=>!o.error).map(o=>({id:o.id,filename:text(o.filename)})):[]});
  async function render(owner=capture()){
    const generation=++s.listGeneration,active=()=>current(owner)&&generation===s.listGeneration;
    heading('费用报销','逐项核对费用和票据，批准后关联实际付款。这里不会发起转账。','<button type="button" data-exp="new" data-id="">新增报销</button><button data-cash="list">收付款台账</button>');
    try{const rows=await api(base,undefined,{},active);if(!active())return false;s.rows=rows;list();return true;}catch(e){if(active())failure();return false;}
  }
  function list(){
    const rows=s.rows.filter(c=>{const f=c.reimbursement.data.facts,d=c.reimbursement.data;return (s.filter==='all'||(s.filter==='pending'?!['closed','cancelled'].includes(d.status)||(d.status==='closed'&&!c.closed_current):d.status===s.filter))&&(f.code+' '+f.title+' '+f.claimant).toLowerCase().includes(s.query.toLowerCase());});
    mount('reimbursements',$('#content'),{filters:[['pending','未办完'],['all','全部'],...Object.entries(names)],filter:s.filter,query:s.query,
      rows:rows.map(c=>{const f=c.reimbursement.data.facts;return {id:c.reimbursement.id,title:`${text(f.claimant)} · ${text(f.title)}`,meta:`${text(f.code)} · ${status(c)}`,
        money:`申请 ${yuan(c.requested)} · 核准 ${yuan(c.approved)} · ${c.remaining===null?'批准后登记付款':Number(c.remaining)<0?'需退回 '+yuan(String(-Number(c.remaining))):'未付 '+yuan(c.remaining)}`};})});
  }
  function lineDetails(c){
    const d=c.reimbursement.data,amounts=Object.fromEntries((d.approval?.amounts||[]).map(x=>[x.key,x]));
    return d.facts.lines.map((line,i)=>{const source=d.sources[line.key],decision=amounts[line.key];return {
      title:`费用 ${i+1} · ${text(line.category)}`,meta:`${text(line.expense_on)} · ${text(line.merchant)}`,description:text(line.description),
      source:line.source_reference?`交易／行程编号：${text(line.source_reference)} · 整笔金额 ${yuan(line.source_amount)}`:'',
      invoice:source?`发票 ${text(source.label)} · ${text(source.party)}`:'未关联发票：'+text(line.exception_reason),relation:text(line.merchant_exception),receipt:text(source?.id),
      requested:yuan(line.amount),approved:decision?yuan(decision.amount):'尚未核准',reason:text(decision?.reason)};});
  }
  function reviewDetails(review){
    if(!review)return null;
    return {rows:[['核对人',text(review.actor)],['实际核对日期',text(review.occurred_on)],['核对说明',text(review.note)]],
      decisions:(review.decisions||[]).map(decision=>{
        const candidate=review.candidates?.find(v=>v.line_key===decision.line_key&&v.other_claim_id===decision.other_claim_id&&v.other_line_key===decision.other_line_key);
        return {title:text(candidate?.other_code||'对照报销')+' · '+(decision.conclusion==='same_source_split'?'同一笔费用拆分报销':'对照原件后认定为不同费用'),reason:text(decision.reason)};
      })};
  }
  function duplicateDetails(c){
    const dc=c.duplicate_check;if(!dc)return null;
    const labels={clear:'当前未列出待核对的相同或疑似来源',pending:'有费用来源需要本人核对',reviewed:'已记录当前费用来源核对意见'};
    return {status:labels[dc.status]||'请对照原件核对费用来源',warnings:(dc.warnings||[]).map(text),
      current:reviewDetails(dc.current_review),approved:reviewDetails(c.reimbursement.data.approval?.duplicate_review),
      candidates:(dc.candidates||[]).map(v=>({title:text(v.other_code)+' · '+(v.classification==='same_source_split'?'同一笔来源的拆分':'需要对照原件的疑似费用'),
        money:'其他申请 '+yuan(v.other_amount)+(v.source_amount?' · 整笔金额 '+yuan(v.source_amount):''),reference:text(v.source_reference),
        shared:Array.isArray(v.shared_proof_sha256)&&v.shared_proof_sha256.some(hash=>typeof hash==='string'&&/^[0-9a-f]{64}$/.test(hash)),id:text(v.other_claim_id)})),
      blocked:!!dc.candidates?.length&&c.reimbursement.data.facts.lines.some(line=>line.source_reference)&&!['draft','returned','submitted'].includes(c.reimbursement.data.status)};
  }
  function canReview(c){return c.duplicate_check?.candidates?.length&&c.reimbursement.data.status!=='cancelled'&&(!c.reimbursement.data.facts.lines.some(line=>line.source_reference)||['draft','returned','submitted'].includes(c.reimbursement.data.status));}
  async function open(id,owner=begin()){
    const result=await api(base+'/'+encodeURIComponent(id),undefined,{},()=>current(owner));if(!current(owner))return null;
    s.check=snapshot(result);s.candidates=[];const c=s.check,d=c.reimbursement.data,f=d.facts,active=!['closed','cancelled'].includes(d.status);
    const shown=show(owner,f.title,'reimbursement-detail',{
      status:status(c),code:text(f.code),claimant:text(f.claimant),purpose:text(f.purpose),dates:`报销日期 ${text(f.submitted_on)} · 计划付款 ${text(f.due)}`,
      rows:[['申请金额',yuan(c.requested)],['本人核准',yuan(c.approved)],['实际付款',yuan(c.paid)],['已退回',yuan(c.refunded)],['净付款',yuan(c.net)],[Number(c.remaining)<0?'需退回金额':'核准未付',c.remaining===null?'尚未核准':yuan(Number(c.remaining)<0?(-Number(c.remaining)).toFixed(2):c.remaining)]],
      problems:c.problems.map(text),workflow:owner.workflowReturn,archive:c.closed_current?`${base}/${encodeURIComponent(id)}/archive`:null,
      actions:[...(d.status!=='cancelled'?[button('上传报销依据','upload')]:[]),
        ...(['draft','returned'].includes(d.status)?['edit','submit']:[]).concat(d.status==='submitted'?['approve']:[],['submitted','approved'].includes(d.status)?['return']:[],d.status==='approved'||(active&&c.settlements.length)?['settle']:[],d.status==='approved'?['close']:[],d.status==='closed'?['reopen']:[],active?['cancel']:[],canReview(c)?['review-duplicates']:[]).map(name=>button(actions[name],name))],
      lines:lineDetails(c),duplicates:duplicateDetails(c),
      originals:c.originals.map(o=>o.error?{error:text(o.error)}:{href:`${base}/${encodeURIComponent(id)}/originals/${encodeURIComponent(o.id)}`,filename:text(o.filename),reason:text(o.reason)}),
      settlements:c.settlements.map(a=>{const v=a.data;return {text:`${v.direction==='payment'?'付款':'退款'} ${yuan(v.amount)} · ${v.status==='active'?'有效':'已解除'}`,meta:`${text(v.reference)} · ${text(v.occurred_on)} · ${text(v.note)}`,exception:text(v.party_exception),release:text(v.release?.note),
        actions:[button('查看收付款依据','cash',v.entry_id),...(active&&v.status==='active'?[button(actions.release,'release',a.id)]:[])]};}),
      approvals:d.approval_history.map(a=>({title:`此前批准 · ${text(a.actor)} · ${text(a.occurred_on)}`,note:text(a.note),review:reviewDetails(a.duplicate_review),
        amounts:a.amounts.map(v=>`${text(a.facts.lines.find(l=>l.key===v.key)?.description||'原费用')}：${yuan(v.amount)} · ${text(v.reason)}`)})),
      history:[...d.history].reverse().map(h=>({text:`${text(h.occurred_on)} · ${text(h.actor)} · ${actions[h.action]||'办理记录'}：${text(h.note)}`,review:h.action==='review-duplicates'?reviewDetails(h):null,
        before:h.before_facts?`修改前用途：${text(h.before_facts.purpose)}；明细 ${h.before_facts.lines.map(l=>text(l.description)+' '+yuan(l.amount)).join(' / ')}`:''}))});
    if(shown)void ErpAttributionUI.mount('reimbursement',id,$('#dialog-body'),c.reimbursement.version,()=>current(shown));
    return shown;
  }
  function receiptChoices(){
    const sources=[...s.receipts];for(const v of Object.values(s.check?.reimbursement.data.sources||{}))if(!sources.some(o=>o.id===v.id))sources.push(v);
    return sources.map(v=>[text(v.id),`${text(v.label)} · ${text(v.party)} · ${v.unallocated!==undefined?'可用 '+text(v.unallocated):'原已关联'} 元`]);
  }
  const lineValues=line=>({key:line.key,expense_on:text(line.expense_on||day()),category:text(line.category),merchant:text(line.merchant),amount:text(line.amount),source_reference:text(line.source_reference),source_amount:text(line.source_amount),description:text(line.description),receipt_id:text(line.receipt_id),exception_reason:text(line.exception_reason),merchant_exception:text(line.merchant_exception)});
  const newLine=()=>({key:'line_'+crypto.randomUUID().replaceAll('-','')});
  async function edit(isNew,owner){
    const c=isNew?null:s.check,active=()=>current(owner);
    const [receipts,employees]=await Promise.all([api(base+'/receipt-options',undefined,{},active),api(base+'/employee-options',undefined,{},active)]);if(!active())return;
    s.check=c;s.receipts=snapshot(receipts.items);s.employees=snapshot(employees);
    const f=isNew?{claimant_kind:'self',submitted_on:day(),due:day(),lines:[newLine()]}:s.check.reimbursement.data.facts;
    const claimed=s.employees.find(v=>v.id===f.employee_id);
    show(owner,isNew?'新增费用报销':'修改退回的报销','reimbursement-edit',{isNew,
      heads:[field('报销编号','code',f.code,'text',{pattern:'[A-Za-z0-9](?:[A-Za-z0-9_]|-){1,79}',maxLength:80,readOnly:!isNew}),field('报销名称','title',f.title,'text',{minLength:2,maxLength:160})],
      dates:[field('报销日期','submitted_on',f.submitted_on,'date'),field('计划付款日期','due',f.due,'date')],purpose:text(f.purpose),
      kind:f.claimant_kind==='employee'?'employee':'self',employee:text(claimed?.id),claimant:f.claimant_kind==='employee'?text(claimed?.name):text(f.claimant),
      employees:s.employees.map(v=>({id:v.id,name:text(v.name),label:`${text(v.name)} · ${text(v.code)}`})),receipts:receiptChoices(),
      notice:text(receipts.notice||'仅列出已确认的人民币发票，原票变更后需要重新核对。'),lines:f.lines.map(lineValues),
      ...common(),testCheck:isNew&&!realData&&testCheck!=='',submit:isNew?'保存报销草稿':actions.edit},{id:'exp-edit',isNew});
  }
  function readFacts(el){
    const fd=new FormData(el);return {code:fd.get('code'),title:fd.get('title'),claimant_kind:fd.get('claimant_kind'),claimant:fd.get('claimant'),employee_id:fd.get('claimant_kind')==='employee'?fd.get('employee_id'):null,submitted_on:fd.get('submitted_on'),due:fd.get('due'),purpose:fd.get('purpose'),currency:'CNY',lines:[...el.querySelectorAll('[data-line]')].map(line=>{const get=n=>line.querySelector(`[name=${n}]`).value,original=el._expContext?.check?.reimbursement.data.facts.lines.find(v=>v.key===line.dataset.line)||{},reference=get('source_reference').trim(),sourceAmount=get('source_amount');return {...original,...(reference||sourceAmount||Object.hasOwn(original,'source_reference')||Object.hasOwn(original,'source_amount')?{source_reference:reference,source_amount:sourceAmount||null}:{}),key:line.dataset.line,expense_on:get('expense_on'),category:get('category'),merchant:get('merchant'),description:get('description'),amount:get('amount'),receipt_id:get('receipt_id')||null,exception_reason:get('exception_reason'),merchant_exception:get('merchant_exception')};})};
  }
  async function form(action,id,owner){
    const c=s.check,d=c.reimbursement.data,p={action,submit:actions[action],notes:[],allocation:'',duplicates:[],decisions:[],settle:null},note=(value,block=true)=>p.notes.push({text:value,block});
    if(action==='upload'){show(owner,'上传报销依据','reimbursement-upload',{},{id:'exp-upload'});return;}
    if(action==='review-duplicates'){
      if(!canReview(c))throw new Error('请刷新后核对当前费用来源。');
      note('请对照两份费用和完整原件逐项填写。这里记录你的核对结论，不会自动认定无重复或替你批准费用。');
      p.duplicates=c.duplicate_check.candidates.map(v=>({legend:text(v.other_code)+' · '+text(d.facts.lines.find(line=>line.key===v.line_key)?.description||'原费用'),
        money:'对照申请 '+yuan(v.other_amount)+(v.source_amount?' · 整笔金额 '+yuan(v.source_amount):''),reference:text(v.source_reference),
        conclusion:v.classification==='same_source_split'?['same_source_split','同一笔费用，按整笔额度拆分报销']:['different_expense','已对照原件，属于不同费用']}));
    }
    if(action==='approve'){
      note('逐项填写核准金额；核减或不予报销请说明原因。这里不会付款。',false);
      p.decisions=d.facts.lines.map(line=>({key:line.key,legend:`${text(line.description)} · 申请 ${yuan(line.amount)}`,amount:text(line.amount)}));
    }
    if(action==='settle'){
      const candidates=await api(base+'/'+encodeURIComponent(c.reimbursement.id)+'/candidates',undefined,{},()=>current(owner));if(!current(owner))return;s.candidates=snapshot(candidates);
      p.settle=cashChoices(s.candidates,c);
    }
    if(action==='release'){p.allocation=text(id);note('仅解除此项归属，保留原资金和历史；这不是银行撤销。',false);}
    if(action==='return')note('退回后需重新提交和批准。旧批准及已发生付款保留，不会撤销实际转账。');
    if(action==='cancel')note('取消错误申请前必须解除所有付款归属；原件和历史保留。');
    if(action==='close')note(`确认费用、核准结果及实际收付款一致。当前核准未付 ${yuan(c.remaining)}。`,false);
    show(owner,actions[action],'reimbursement-action',{...p,...common()},{id:'exp-action',action});
  }
  const cashChoices=(candidates,check)=>candidates.map(v=>{const f=v.entry.data.facts;return {
    label:`${text(f.reference)} · ${f.direction==='payment'?'付款':'退款'} · 可用 ${yuan(v.available)}`,info:text(f.party)+' · '+text(f.occurred_on)+' · '+FinanceAccountsUI.caption(f,v.entry.data.account_snapshot),
    max:String(f.direction==='payment'?Math.min(Number(v.available),Number(check.remaining)):Number(v.available)),exception:!!v.party_difference};});
  document.addEventListener('click',async event=>{
    const b=event.target.closest('[data-exp]');if(!b||!b.isConnected)return;
    const action=b.dataset.exp;let owner=capture(),active=()=>current(owner);b.disabled=true;
    try{
      if(action==='list'){begin();if($('#detail').open)$('#detail').close();state.page='reimbursements';await refresh();}
      else if(action==='open'){s.workflowReturn=false;owner=begin();await open(b.dataset.id,owner);}
      else if(action==='new'){owner=begin();await edit(true,owner);}
      else if(action==='search'){s.query=$('#exp-query').value;list();}
      else if(action==='cash'){begin();await CashUI.open(b.dataset.id);}
      else if(['receipt-search','candidate-search','add-line','remove-line'].includes(action)){
        const editor=b.closest('form[id^="exp-"]')||dialogForm(),context=contextOf(editor);
        if(!validForm(editor,context)||editor._expPending||editor._expAttempt)return;
        active=()=>validForm(editor,context);
        if(action==='add-line'){const count=document.querySelectorAll('#exp-lines [data-line]').length;if(count>=60)throw new Error('最多登记 60 项费用，请先核对本次报销范围。');s.view?.addLine(lineValues(newLine()));delete editor._key;}
        else if(action==='remove-line'){if(document.querySelectorAll('#exp-lines [data-line]').length===1)throw new Error('请至少保留一项费用。');s.view?.removeLine(b.closest('[data-line]').dataset.line);delete editor._key;}
        else{
          const search=editor._expSearch=(editor._expSearch||0)+1;
          active=()=>validForm(editor,context)&&search===editor._expSearch&&!editor._expPending&&!editor._expAttempt;
          if(action==='receipt-search'){
            const query=$('#exp-receipt-query').value,selectedIds=[...editor.querySelectorAll('[name=receipt_id]')].map(el=>el.value),selectedSources=s.receipts.filter(v=>selectedIds.includes(v.id));
            const result=await api(base+'/receipt-options?query='+encodeURIComponent(query),undefined,{},active);if(!active())return;
            s.receipts=snapshot([...result.items,...selectedSources.filter(v=>!result.items.some(o=>o.id===v.id))]);
            s.view?.receipts(receiptChoices(),text(result.notice||'已更新发票候选，原先已选发票保留。'));
          }else{
            const candidates=await api(base+'/'+encodeURIComponent(context.row.id)+'/candidates?query='+encodeURIComponent($('#exp-candidate-query').value),undefined,{},active);if(!active())return;
            s.candidates=snapshot(candidates);editor._expContext=Object.freeze({...context,candidates:s.candidates});s.view?.candidates(cashChoices(s.candidates,context.check));delete editor._key;
          }
        }
      }else{
        if(!current(s.owner)||!s.check)return;owner=begin();
        if(action==='edit')await edit(false,owner);
        else if(action==='receipt'){
          const source=Object.values(s.check.reimbursement.data.sources).find(v=>v.id===b.dataset.id);
          const info=await api('/api/finance/status',undefined,{},active);if(!active())return;
          show(owner,'来源发票','reimbursement-receipt',{rows:[['发票号',text(source.label)],['开票方',text(source.party)],['原票金额',text(source.total)+' 元']],href:info.running&&safeFinanceUrl(info.url)?new URL('/receipts/'+encodeURIComponent(source.id),info.url).href:null});
        }else await form(action,b.dataset.id,owner);
      }
    }catch(e){if(active())failure();}finally{if(b.isConnected)b.disabled=false;}
  });
  document.addEventListener('change',e=>{if(e.target.id==='exp-filter'){s.filter=e.target.value;list();}});
  document.addEventListener('input',e=>{const f=e.target.closest('form[id^="exp-"]');if(validForm(f)&&!f._expPending&&!f._expAttempt)delete f._key;});
  document.addEventListener('submit',async e=>{
    if(!e.target.id.startsWith('exp-'))return;e.preventDefault();
    const el=e.target,context=contextOf(el);if(!validForm(el,context)||el._expPending)return;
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
      notice('报销办理记录已保存。');if(state.page==='reimbursements')await render(shown);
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
    try{await open(id,owner);}catch(error){if(current(owner))failure();}
  }
  return {render,open,openFromReminder};
})();
