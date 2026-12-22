'use strict';
const ObligationUI=(()=>{
  const base='/api/finance-operations/obligations',s={check:null,rows:[],filter:'active',direction:'all',query:'',options:[],candidates:[],proposal:null,generation:0};
  const names={draft:'待核对',active:'待结清',closed:'已结清',cancelled:'已取消'},directions={receivable:'应收',payable:'应付'};
  const actions={confirm:'确认往来与分期',amend:'核对并保存变更',settle:'登记本次结算',release:'解除本项结算',followup:'保存跟进结果',close:'确认结清',reopen:'重新办理往来',cancel:'取消错误登记'};
  const cashNames={payment:'付款',receipt:'收款',refund_in:'收到退款',refund_out:'退还收款'};
  const employeeCategories={salary:'工资',compensation:'补偿',loan:'员工借款归还'};
  const returns=()=>({settlement:s.settlementReturn||null,subscription:s.subscriptionReturn||null});
  labels.obligations='应收应付';
  const day=()=>new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const text=value=>String(value??'');
  const button=(label,action,id='')=>({label,action,id:text(id)});
  const headingButton=(label,action)=>`<button type="button" data-obli="${action}" data-id="">${label}</button>`;
  const field=(label,name,value='',type='text',attrs={})=>({label,name,value:text(value),type,...attrs});
  const words=(maxLength,minLength=2)=>({minLength,maxLength});
  const money={min:'0.01',step:'0.01',max:'999999999999.99'};
  const number=value=>text(value)+' 元';
  // React pages (frontend/src/pages/Obligations.tsx) lay the data out; this module keeps every read, text,
  // decision and write. Dialog pages are dropped when the dialog closes.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['obligation-detail','obligation-edit','obligation-action','obligation-upload'];
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
  const status=check=>check.obligation.data.status==='closed'&&!check.closed_current?'此前结清需复核':names[check.obligation.data.status];
  const noncash=items=>items.map(item=>{
    const v=item.data;return {title:`${text(v.document_code)} · ${text(v.total)} 元`,text:v.active?'有效':'已冲销',lines:[`原履约 ${text(v.accrual_code)} · 核对编号 ${text(v.reference)} · ${text(v.posting_date)}`,
      `${v.direction==='reduce_due'?'原未结款减免':'原退款余额减免（单列）'} · 审批人 ${text(v.approval.display_name||v.approval.username)}${v.reversed_on?` · 已于 ${text(v.reversed_on)} 冲销`:''}`]};
  });
  const terms=items=>items.map(t=>({title:text(t.title),due:text(t.due),rows:[['应结',number(t.amount)],['净结算',number(t.net)],['未结款减免',number(t.non_cash||'0.00')],['原退款余额减免',number(t.refund_waived||'0.00')],['取消未履行余量',number(t.unperformed_cancelled||'0.00')],['未结',number(t.remaining)]]}));
  async function render(){
    const generation=++s.generation;
    heading('应收应付与到期跟进','先核对依据和分期，再关联实际收付款。这里不会发起转账。',headingButton('返回收付款台账','cash')+headingButton('建立往来','new'));
    try{
      const rows=await api(base);if(generation!==s.generation||state.page!=='obligations')return;s.rows=rows;list();
    }catch(error){notice(error.message,true);}
  }
  function list(){
    const rows=s.rows.filter(c=>{const d=c.obligation.data,f=d.facts;return (s.filter==='all'||d.status===s.filter||(s.filter==='active'&&d.status==='closed'&&!c.closed_current))&&(s.direction==='all'||f.direction===s.direction)&&(f.code+' '+f.title+' '+f.party).toLowerCase().includes(s.query.toLowerCase());});
    mount('obligations',$('#content'),{directions:Object.entries(directions),direction:s.direction,states:Object.entries(names),filter:s.filter,query:s.query,rows:rows.map(c=>{
      const d=c.obligation.data,f=d.facts,follow=d.followups.at(-1),next=c.terms.filter(t=>Number(t.remaining)>0).sort((a,b)=>a.due.localeCompare(b.due))[0];
      return {id:c.obligation.id,title:`${text(f.party)} · ${directions[f.direction]}未结 ${number(c.remaining)}`,meta:`${text(f.title)} · ${text(f.code)} · ${status(c)}`,
        follow:(next?'最近到期 '+text(next.due):'各期无未结金额')+(follow?.next_followup?' · 下次跟进 '+text(follow.next_followup):'')+(c.problems.length?' · 有依据待复核':'')};
    })});
  }
  async function open(id){
    s.check=await api(base+'/'+id);const c=s.check,d=c.obligation.data,f=d.facts,live=d.status==='active';
    const when=(condition,...list)=>condition?list:[];
    show(f.title,'obligation-detail',{
      returns:returns(),legalReturn:!!s.legalReturn,workflowReturn:!!s.workflowReturn,
      eyebrow:`${directions[f.direction]} · ${status(c)}`,party:text(f.party),lead:`${text(f.code)} · ${text(f.purpose)}`,
      rows:[['往来总额',number(f.amount)],['已关联收付款',number(c.paid)],['已关联退款',number(c.refunded)],['实际资金净额',number(c.net)],['未结款减免',number(c.non_cash||'0.00')],['原退款余额减免',number(c.refund_waived||'0.00')+'（单列）'],['取消未履行余量',number(c.unperformed_cancelled||'0.00')],['未结金额',number(c.remaining)]],
      problems:c.problems.map(text),
      actions:[...when(d.status!=='cancelled',button('上传往来依据','upload')),...when(d.status==='draft',button(actions.confirm,'confirm')),...when(['draft','active'].includes(d.status),button('修改往来与分期','edit')),...when(live,button(actions.settle,'settle'),button('记录跟进结果','followup'),button(actions.close,'close')),...when(d.status==='closed',button(actions.reopen,'reopen')),...when(['draft','active'].includes(d.status),button(actions.cancel,'cancel'))],
      terms:terms(c.terms),
      basis:{text:`${text(c.basis.label)} · ${text(c.basis.party)}`,source:f.basis_kind==='manual'?null:'查看来源'+(f.basis_kind==='purchase'?'采购':'合同'),exception:f.party_exception?'主体关系：'+text(f.party_exception):''},
      originals:c.originals.map(o=>o.error?{error:text(o.error)}:{href:`${base}/${encodeURIComponent(id)}/originals/${encodeURIComponent(o.id)}`,filename:text(o.filename),reason:text(o.reason)}),
      settlements:c.settlements.map(a=>{const v=a.data;return {title:`${cashNames[v.direction]} ${number(v.amount)}`,text:`${text(f.terms.find(t=>t.key===v.term_key)?.title||'旧分期')} · ${v.status==='active'?'有效':'已解除'}`,meta:`${text(v.reference)} · ${text(v.occurred_on)} · ${text(v.note)}`,purchase:!!v.purchase_allocation_id,
        lines:[...when(v.party_exception,'主体关系：'+text(v.party_exception)),...when(v.release,'解除说明：'+text(v.release?.note))],actions:[button('查看实际收付款','entry',v.entry_id),...when(live&&v.status==='active',button(actions.release,'release',a.id))]};}),
      noncash:noncash(c.noncash_documents||[]),
      followups:[...d.followups].reverse().map(h=>({meta:`${text(h.occurred_on)} · ${text(h.contact)} · ${text(h.actor)}`,outcome:text(h.outcome),next:h.next_followup?'下次跟进 '+text(h.next_followup):'本次未约定后续日期'})),
      history:[...d.history].reverse().map(h=>({meta:`${text(h.occurred_on)} · ${text(h.actor)} · ${actions[h.action]||'更新记录'}`,note:text(h.note),before:h.before?h.before.facts.terms.map(t=>`${text(t.title)} · ${text(t.due)} · ${number(t.amount)}`):null}))});
  }
  async function edit(isNew,seed={}){
    const f=isNew?{code:'',title:'',direction:'payable',party:'',amount:'',booked_on:day(),basis_kind:'manual',basis_id:null,basis_reference:'',purpose:'',party_exception:'',terms:[{key:'first',title:'一次结算',due:day(),amount:''}],...seed}:s.check.obligation.data.facts;
    const dialog=state.dialogGeneration,rows=await api('/api/people/records');if(dialog!==state.dialogGeneration)return;
    const employees=rows.filter(row=>row.kind==='employee'&&(['active','offboarding'].includes(row.data.status)||row.id===f.employee_id));
    const basisKinds=[['manual','本地原件'],['contract','已有合同'],['purchase','已有采购']];
    show(isNew?'建立应收应付':'修改往来与分期','obligation-edit',{
      returns:returns(),isNew,day:day(),testCheck:isNew&&testCheck!=='',directions:Object.entries(directions),kinds:basisKinds,categories:Object.entries(employeeCategories),
      employees:employees.map(row=>({id:row.id,name:text(row.data.name),label:`${text(row.data.name)} · ${text(row.data.code)}`})),
      before:[field('往来编号','code',f.code,'text',{...words(80),pattern:'[A-Za-z0-9](?:[A-Za-z0-9_]|-){1,79}',readOnly:!isNew}),field('往来名称','title',f.title,'text',words(160))],
      after:[field('往来总金额（元）','amount',f.amount,'number',money),field('往来发生日期','booked_on',f.booked_on,'date')],
      facts:{direction:f.direction,party:text(f.party),basisKind:f.basis_kind,basisId:text(f.basis_id),basisReference:text(f.basis_reference),partyException:text(f.party_exception),purpose:text(f.purpose),employee:text(f.employee_id),category:text(f.employee_category),
        terms:f.terms.map(t=>({key:t.key,title:text(t.title),due:text(t.due),amount:text(t.amount)}))},
      findSources,warn:message=>notice(message,true)});
  }
  async function findSources(kind,query){
    try{
      const reply=await api(base+'/basis-options?kind='+encodeURIComponent(kind)+'&query='+encodeURIComponent(query));
      return {items:reply.items.map(o=>({id:o.id,label:`${text(o.label)} · ${text(o.total)} 元`,info:'来源对方：'+text(o.party)+'；人民币 '+text(o.total)+' 元。累计往来不能超过来源总额。'})),
        notice:text(reply.notice)||(reply.items.length?'选择后核对对方、币种和来源总额。':'未找到可用来源，请先确认合同或完成采购下单。')};
    }catch(error){notice(error.message,true);return null;}
  }
  function facts(form){
    const fd=new FormData(form),f=Object.fromEntries(['code','title','direction','party','amount','booked_on','basis_kind','purpose','party_exception'].map(k=>[k,form.elements[k].value]));
    f.employee_id=form.elements.employee_id.value||null;f.employee_category=form.elements.employee_category.value||null;
    f.currency='CNY';f.basis_id=fd.get('basis_id')||null;f.basis_reference=fd.get('basis_reference')||'';
    f.terms=[...form.querySelectorAll('[data-term]')].map(el=>({key:el.dataset.term,title:el.querySelector('[name=term_title]').value,due:el.querySelector('[name=term_due]').value,amount:el.querySelector('[name=term_amount]').value}));
    return f;
  }
  const usable=()=>s.check.originals.filter(o=>!o.error).map(o=>({id:o.id,filename:text(o.filename)}));
  const actionForm=(action,extra)=>({returns:returns(),action,submit:actions[action],day:day(),items:usable(),allocation:'',notes:[],terms:null,settle:null,parts:[],...extra});
  const candidateView=v=>{const f=v.entry.data.facts;return {label:`${text(f.reference)} · ${cashNames[f.direction]} · 可用 ${text(v.available)} 元`,available:text(v.available),refund:f.direction.startsWith('refund_'),exception:!!v.party_difference,
    info:text(f.party)+' · '+text(f.occurred_on)+' · '+text(FinanceAccountsUI.caption(f,v.entry.data.account_snapshot))+'。'+(v.purchase_allocation_id?'引用采购已登记的付款分配，不重复占款。':'归属到本往来后，会占用该收付款的可分配金额。')};};
  // The page shows candidates by position; s.candidates keeps the raw rows the submit reads.
  async function findCandidates(query){
    const dialog=state.dialogGeneration;
    try{
      const found=await api(base+'/'+s.check.obligation.id+'/candidates?query='+encodeURIComponent(query));
      if(dialog!==state.dialogGeneration)return null;
      s.candidates=found;return found.map(candidateView);
    }catch(error){notice(error.message,true);return null;}
  }
  async function form(action,id=''){
    const c=s.check,r=c.obligation,say=(value,block=false)=>({text:value,block});
    if(action==='upload'){show('上传往来依据','obligation-upload',{});return;}
    if(!c.originals.some(o=>!o.error)){notice('请先上传并核对本往来的依据原件。',true);return;}
    const extra={};
    if(action==='settle'){
      s.candidates=await api(base+'/'+r.id+'/candidates');
      if(!s.candidates.length){notice(r.data.facts.basis_kind==='purchase'?'没有可用的采购付款分配，请先到收付款台账分配到本采购。':'没有可用的收付款，请先登记并确认实际资金事实。',true);return;}
      extra.settle={candidates:s.candidates.map(candidateView),terms:c.terms.map(t=>({key:t.key,label:`${text(t.title)} · 未结 ${text(t.remaining)} 元`,remaining:text(t.remaining)})),find:findCandidates};
    }
    if(action==='release'){const a=c.settlements.find(v=>v.id===id);extra.allocation=id;extra.notes=[say(`仅解除 ${text(a.data.reference)} 在本期的 ${number(a.data.amount)} 归属，其余分配保留。不会退款或撤销银行交易。`,true)];}
    if(action==='followup')extra.parts=[{field:field('本次联系对象或渠道','contact','','text',words(160))},{area:{label:'沟通结果与下一步',name:'outcome',required:true,...words(1000)}},{field:field('下次跟进日期（可不填）','next_followup','','date',{required:false})}];
    if(action==='close'){extra.notes=[say(`本次未结金额 ${number(c.remaining)}。所有分期结清且原件及来源仍有效后，才可确认。`)];extra.terms=terms(c.terms);}
    if(action==='confirm'){extra.notes=[say('请对照原件核对对方、总金额及每期到期日。确认不会产生付款。')];extra.terms=terms(c.terms);}
    if(action==='reopen')extra.notes=[say('保留此前结清和结算记录，重新核对后可补充退款、解除错误分配或更正分期。',true)];
    if(action==='cancel')extra.notes=[say('用于取消错误登记。须先解除所有结算；原件和历史保留，不表示撤销合同或银行交易。',true)];
    show(actions[action],'obligation-action',actionForm(action,extra));
  }
  document.addEventListener('click',async event=>{
    const b=event.target.closest('[data-obli]');if(!b)return;b.disabled=true;
    try{
      const action=b.dataset.obli;
      if(action==='list'||action==='cash'){if($('#detail').open)$('#detail').close();state.page=action==='cash'?'cashbook':'obligations';await refresh();}
      else if(action==='open')await open(b.dataset.id);
      else if(action==='new'||action==='edit')await edit(action==='new');
      else if(action==='search'){s.query=$('#obli-query').value;list();}
      else if(action==='entry')await CashUI.open(b.dataset.id);
      else if(action==='source'){const f=s.check.obligation.data.facts;if(f.basis_kind==='purchase')await PurchaseUI.open(f.basis_id);else{await refresh();showDetail('legal',f.basis_id);}}
      else await form(action,b.dataset.id);
    }catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  document.addEventListener('change',event=>{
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
          const old=key=>s.check.terms.find(item=>item.key===key)?.net||'0.00';
          show('核对往来变更','obligation-action',actionForm('amend',{returns:{settlement:null,subscription:null},notes:[{text:`${text(source.label)} · ${text(source.party)} · 来源 ${number(source.total)}`},{text:`新总额 ${number(f.amount)}，请对照变更依据核对分期。`}],
            terms:terms(f.terms.map(t=>({...t,net:old(t.key),remaining:(Number(t.amount)-Number(old(t.key))).toFixed(2)})))}));return;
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
