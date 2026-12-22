'use strict';
const BankUI=(()=>{
  const base='/api/finance-operations/bank',s={batch:null,row:null,check:null,upload:null,headers:[],candidates:[],candidatePage:null,candidateRequest:0};
  labels.bank='银行流水核对';
  const states={pending:'待核对',partial:'部分匹配',matched:'已匹配',excluded:'已说明排除'},dirs={payment:'支出',receipt:'收入',refund_in:'收到退款',refund_out:'退还收款'};
  const text=value=>String(value??'');
  const button=(label,action,id='')=>({label,action,id:text(id)});
  const cashLink=(label,id)=>({label,action:'open',id:text(id),cash:true});
  const field=(label,name,value,attrs={})=>({label,name,value:text(value),...attrs});
  // React pages (frontend/src/pages/Bank.tsx) lay the data out; this module keeps every read, text,
  // decision and write. Dialog pages are dropped when the dialog closes.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['bank-batch','bank-row','bank-upload','bank-mapping','bank-preview','bank-action'];
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
  const accountCaption=f=>FinanceAccountsUI.caption(f,s.preview?.account_snapshot?.id&&s.preview.account_snapshot.id===f.account_id?s.preview.account_snapshot:s.batch?.data.account_snapshot);
  const facts=f=>({reference:text(f.reference),date:text(f.occurred_on),party:text(f.party),account:text(accountCaption(f)),amount:`${dirs[f.direction]} ${text(f.amount)} 元`,purpose:text(f.purpose||'原文件未提供')});
  const balance=r=>r.data.status==='excluded'?null:{matched:text(r.matching.matched),remaining:text(r.matching.remaining)};
  function history(h){
    const names={match:'确认匹配',unmatch:'解除匹配',exclude:'说明排除',restore:'恢复核对','create-entry':'生成待核对收付款'};
    const list=v=>!v?[]:v.allocations||[v],before=list(h.before?.match),after=list(h.after?.match);
    const changed=h.action==='match'?after.filter(m=>!before.some(b=>b.id===m.id&&b.entry_id===m.entry_id)):h.action==='unmatch'?before.filter(m=>!after.some(a=>a.id===m.id&&a.entry_id===m.entry_id)):[];
    return {title:`${names[h.action]||'办理记录'} · ${text(h.actor)} · ${text(h.note)}`,changes:changed.map(m=>`${h.action==='match'?'本次匹配':'本次解除'} ${text(m.amount||s.row.data.facts.amount)} 元${m.difference_reason?' · '+text(m.difference_reason):''}`)};
  }
  async function render(){
    ++s.candidateRequest;s.candidatePage=null;s.candidates=[];s.selection=null;s.candidate=null;
    heading('银行流水核对','保留原文件，逐笔核对收付款；不连接银行、不自动转账。','<button type="button" data-bank="new" data-id="">导入银行流水</button><button type="button" data-finance-account="list">财务账户</button><button type="button" data-cash="list">收付款记录</button>');
    $('#content').innerHTML='<section class="panel">正在读取导入批次…</section>';
    try{const batches=await api(base+'/imports');if(state.page!=='bank')return;
      mount('bank',$('#content'),{rows:batches.map(b=>({id:b.id,title:`${text(FinanceAccountsUI.caption({account:b.data.account,account_id:b.data.account_snapshot?.id},b.data.account_snapshot))} · ${text(b.data.filename)}`,meta:`${b.data.status==='closed'?'已登记结案，打开可复查':'待核对'} · ${b.data.row_ids.length} 笔 · ${b.data.duplicate_ids.length} 笔沿用此前记录`}))});
    }catch(error){notice(error.message,true);}
  }
  async function open(id,rowRequest=null){
    const request=rowRequest??++s.candidateRequest,check=await api(base+'/imports/'+id);
    if(request!==s.candidateRequest||state.page!=='bank')return false;
    s.check=check;s.batch=s.check.batch;s.candidatePage=null;s.candidates=[];s.selection=null;s.candidate=null;
    s.preview=null;
    const c=s.check,d=s.batch.data;
    const accountLabel=FinanceAccountsUI.caption({account:d.account,account_id:d.account_snapshot?.id},d.account_snapshot);
    const closed=d.status==='closed';
    show(d.filename+' · 流水核对','bank-batch',{
      eyebrow:`${text(accountLabel)} · ${closed?(c.closed_current?'本批核对已结案':'此前结案需复查'):'本批尚未结案'}`,
      totals:`收入 ${text(c.totals.income)} 元 / 支出 ${text(c.totals.expense)} 元。已匹配 ${text(c.totals.matched)} 元、已说明排除 ${text(c.totals.excluded)} 元、待核对 ${text(c.totals.pending)} 元。`,
      original:c.original.error?{error:text(c.original.error)}:{href:`${base}/imports/${id}/original`},problems:c.problems.map(text),
      action:button(closed?'重开本批核对':'确认本批核对结案',closed?'reopen':'close'),
      rows:c.rows.map(r=>({id:r.id,status:states[r.data.status],origin:d.duplicate_ids.includes(r.id)?'沿用此前导入的同一流水':'本次导入',facts:facts(r.data.facts),balance:balance(r),excluded:text(r.data.excluded_reason)})),
      history:d.history.map(h=>`${h.action==='close'?'核对结案':'重开核对'} · ${text(h.actor)} · ${text(h.note)}`),
      archive:c.closed_current?`${base}/imports/${encodeURIComponent(id)}/archive`:null});
    return true;
  }
  async function openRow(id,options={}){
    const batchId=s.batch.id,request=++s.candidateRequest;
    if(!await open(batchId,request))return;
    s.row=s.check.rows.find(r=>r.id===id);if(!s.row)throw new Error('流水已变化，请重新打开批次。');
    const d=s.row.data,m=s.row.matching,closed=s.batch.data.status==='closed',pending=['pending','partial'].includes(d.status)&&!closed;
    const query=options.query??'',offset=options.offset??0;
    const waiting=$('#dialog-body').firstElementChild; // the batch page just mounted
    const page=pending&&!m.problem?await api(base+'/rows/'+id+'/candidate-page?'+new URLSearchParams({query,offset,limit:50})):null;
    if(request!==s.candidateRequest||state.page!=='bank'||!$('#detail').open||$('#dialog-body').firstElementChild!==waiting||s.batch.id!==batchId||s.row.id!==id)return;
    s.candidatePage=page;s.candidates=page?.items||[];
    show(d.facts.reference+' · '+states[d.status],'bank-row',{
      facts:facts(d.facts),balance:balance(s.row),problem:text(m.problem),closed,
      actions:[button('返回本批流水','batch',s.batch.id),...(!closed&&d.status==='excluded'?[button('恢复核对','restore')]:[]),...(!closed&&d.status==='pending'?[button('说明排除依据','exclude')]:[]),...(pending?[button('按本笔登记收付款','create-entry')]:[])],
      matches:m.allocations.map(a=>({id:text(a.id),reference:text(a.entry_reference||'收付款依据待复查'),amount:text(a.amount),available:a.entry_available!==undefined?text(a.entry_available):null,reason:text(a.difference_reason),
        actions:[cashLink('查看已匹配收付款',a.entry_id),...(closed?[]:[button(m.allocations.length===1?'解除这笔匹配':'解除此项匹配','unmatch',a.id)])]})),
      drafts:m.draft_entry_ids.map((entry,index)=>cashLink(m.draft_entry_ids.length===1?'核对本笔生成的收付款':`查看第 ${index+1} 条登记收付款`,entry)),
      candidates:pending?{
        page:page?{query:text(page.query),total:page.total,range:page.items.length?` · 本页第 ${page.offset+1}–${page.offset+page.items.length} 条`:'',limit:page.limit,unavailable:page.unavailable_count||0,
          paging:[...(page.has_previous?[button('上一页','candidate-page',Math.max(0,page.offset-page.limit))]:[]),...(page.has_next?[button('下一页','candidate-page',page.offset+page.limit)]:[])]}:null,
        items:s.candidates.map(v=>({id:v.entry.id,facts:facts(v.entry.data.facts),available:text(v.available_amount),suggested:text(v.suggested_amount),differences:v.differences.map(text).join('、')}))}:null,
      history:d.history.map(history)});
  }
  function mappingForm(preview){
    s.headers=preview.headers;
    const names={occurred_on:'发生日期',reference:'流水号',party:'对方',amount:'金额',direction:'收支方向',income:'收入金额',expense:'支出金额',purpose:'摘要',currency:'币种'};
    const aliases={occurred_on:['日期','交易日期','发生日期'],reference:['流水号','交易流水号','凭证'],party:['对方','交易对方','对方名称'],amount:['金额','交易金额'],direction:['方向','收支方向'],income:['收入','收入金额','贷方'],expense:['支出','支出金额','借方'],purpose:['用途','摘要'],currency:['币种']};
    show('检查流水列对应关系','bank-mapping',{sample:preview.sample.map(v=>v.map(text).join(' / ')),headers:s.headers.map(text),
      columns:Object.entries(names).map(([name,label])=>({label,name,value:s.upload.mapping[name]||aliases[name].find(x=>s.headers.includes(x))||'',required:['occurred_on','reference','party'].includes(name)}))});
  }
  async function form(action,id){
    if(action==='new'){const accounts=await FinanceAccountsUI.choices(FinanceAccountsUI.scope());if(!accounts)return;s.upload=null;show('导入银行流水','bank-upload',{accounts,testCheck:testCheck!==''});return;}
    const p={action,submit:'',current:null,chosen:null,notes:[],fields:[],areas:[],after:'',entry:null};
    const money=max=>({type:'number',min:'0.01',step:'0.01',max:text(max)}),rowNow=()=>({facts:facts(s.row.data.facts),balance:balance(s.row)});
    if(action==='match'){
      const candidate=s.candidates.find(v=>v.entry.id===id);s.candidate=candidate;
      if(!candidate||!s.candidatePage||s.candidatePage.row_id!==s.row.id||s.candidatePage.row_version!==s.row.version)throw new Error('候选页已变化，请重新查询这笔流水。');
      s.selection={rowId:s.row.id,rowVersion:s.row.version,entryId:candidate.entry.id,entryVersion:candidate.entry.version,token:s.candidatePage.selection_token};
      p.submit='确认匹配这笔收付款';p.current=rowNow();p.chosen=facts(candidate.entry.data.facts);
      p.notes=[{block:true,text:`这条收付款还可匹配 ${text(candidate.available_amount)} 元，本次最多 ${text(candidate.suggested_amount)} 元。${candidate.differences.map(text).join('、')}`}];
      p.fields=[field('本次匹配金额（元）','amount',candidate.suggested_amount,money(candidate.suggested_amount))];
      p.areas=[{label:'差异核对依据',name:'difference_reason',required:candidate.differences.length>0,minLength:2,maxLength:1000}];
      p.after='拆分、合并或存在其他差异时，请填写对应关系和核对依据。';
    }else if(action==='create-entry'){
      const out=s.row.data.facts.direction==='payment',entries=await api('/api/finance-operations/entries');
      p.submit='按银行流水登记收付款';p.current=rowNow();
      p.notes=[{block:true,text:'仅建立待核对收付款，并带入本文件作为凭据。保存后须确认资金事实，再返回本批匹配。拆分登记请为每条收付款填写不同编号；银行原流水号保留不变。退款请指定原收付款。'}];
      p.fields=[field('本次登记金额（元）','amount',s.row.matching.remaining,money(s.row.matching.remaining)),field('收付款登记编号','reference',s.row.matching.draft_entry_ids.length?'':s.row.data.facts.reference,{minLength:2,maxLength:120})];
      p.entry={directions:out?[['payment','付款'],['refund_out','退还收款']]:[['receipt','收款'],['refund_in','收到退款']],purpose:text(s.row.data.facts.purpose),
        parents:entries.filter(r=>r.data.status==='confirmed'&&r.data.facts.direction===(out?'receipt':'payment')).map(r=>[r.id,`${text(r.data.facts.reference)} · ${text(r.data.facts.party)} · ${text(r.data.facts.amount)} 元`])};
    }else if(action==='unmatch'){
      const allocation=s.row.matching.allocations.find(a=>a.id===id);if(!allocation)throw new Error('这项匹配已变化，请重新打开流水。');
      s.matchId=id;p.submit='解除这笔匹配';
      p.notes=[{text:`将解除 ${text(allocation.entry_reference||'选中收付款')} 的 ${text(allocation.amount)} 元匹配。其余匹配项保留，这部分金额将重新待核对；不会删除收付款记录。`}];
    }else if(action==='exclude'){
      p.submit='说明排除依据';p.notes=[{text:'原文件和金额仍保留；排除不代表没有发生收付款。误排除可恢复。'}];
      p.areas=[{label:'排除依据',name:'reason',required:true,minLength:2,maxLength:1000}];
    }else{
      p.submit={restore:'恢复这笔核对',close:'确认本批核对结案',reopen:'重开本批核对'}[action];
      p.notes=[{text:'将保留此前办理历史。结案前所有流水必须匹配或写明排除依据；结案不是银行余额确认或会计记账。'}];
    }
    show(p.submit,'bank-action',p);
  }
  document.addEventListener('click',async e=>{const b=e.target.closest('[data-bank]');if(!b)return;b.disabled=true;
    try{const a=b.dataset.bank;if(a==='list'){if($('#detail').open)$('#detail').close();state.page='bank';await refresh();}
      else if(a==='batch')await open(b.dataset.id);else if(a==='row')await openRow(b.dataset.id);
      else if(a==='candidate-page')await openRow(s.row.id,{query:s.candidatePage?.query||'',offset:Number(b.dataset.id)});
      else if(a==='mapping')mappingForm({headers:s.headers,sample:s.preview.sample});else await form(a,b.dataset.id);
    }catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}});
  document.addEventListener('submit',async e=>{const f=e.target;if(!f.id.startsWith('bank-'))return;e.preventDefault();const fd=new FormData(f),submit=e.submitter;submit.disabled=true;f._key ||= crypto.randomUUID();
    try{
      if(f.id==='bank-candidate-search'){
        await openRow(s.row.id,{query:String(fd.get('query')||''),offset:0});
      }else if(f.id==='bank-upload'){
        const file=fd.get('file');if(!file?.size||file.size>256*1024)throw new Error('请选择不超过 256 KB 的 CSV 文件。');
        const bytes=new Uint8Array(await file.arrayBuffer());let binary='';for(const v of bytes)binary+=String.fromCharCode(v);
        s.upload={key:crypto.randomUUID(),...FinanceAccountsUI.values(f),filename:file.name,encoding:fd.get('encoding'),content_base64:btoa(binary),mapping:{},synthetic:!realData,confirmed:false};
        mappingForm(await api(base+'/preview',s.upload));
      }else if(f.id==='bank-mapping'){
        s.upload.mapping=Object.fromEntries([...fd].filter(([,v])=>v));s.upload.key=crypto.randomUUID();s.preview=await api(base+'/preview',s.upload);
        const p=s.preview;
        show('核对完整导入预览','bank-preview',{errors:p.errors.map(text),rows:p.rows.map(r=>({number:r.number,facts:facts(r.facts)}))});
      }else if(f.id==='bank-import'){
        const b=await api(base+'/imports',{...s.upload,confirmed:fd.has('confirmed')});s.upload=null;await render();await open(b.id);notice('银行流水已导入，请逐笔核对。');
      }else{
        const action=f.dataset.action,isBatch=['close','reopen'].includes(action),target=isBatch?s.batch:s.row;
        const body={key:f._key,version:target.version,note:fd.get('note'),confirmed:fd.has('confirmed')};
        if(action==='match'){
          const selection=s.selection; // cleared whenever another candidate page is read
          if(!selection||selection.rowId!==target.id||selection.rowVersion!==target.version||selection.token!==s.candidatePage?.selection_token||!s.candidates.some(v=>v.entry.id===selection.entryId&&v.entry.version===selection.entryVersion))throw new Error('候选页已切换或资料已变化，请重新查询并选择。');
          Object.assign(body,{entry_id:selection.entryId,entry_version:selection.entryVersion,amount:fd.get('amount'),difference_reason:fd.get('difference_reason')||'',selection_token:selection.token});
        }
        if(action==='unmatch')body.match_id=s.matchId;
        if(action==='exclude')body.reason=fd.get('reason');
        if(action==='create-entry')Object.assign(body,{direction:fd.get('direction'),purpose:fd.get('purpose'),parent_id:fd.get('parent_id')||null,amount:fd.get('amount'),reference:fd.get('reference')});
        if(action==='close')body.check_fingerprint=s.check.fingerprint;
        await api(base+(isBatch?'/imports/':'/rows/')+target.id+'/'+(action==='match'?'match-page':action),body);
        await render();if(isBatch)await open(s.batch.id);else await openRow(s.row.id);
        notice(action==='create-entry'?'已建立待核对收付款，请先确认资金事实，再返回匹配。':'流水核对记录已保存。');
      }
    }catch(error){notice(error.message,true);}finally{if(submit.isConnected)submit.disabled=false;}
  });
  document.addEventListener('input',e=>{const f=e.target.closest('form[id^="bank-"]');if(f)delete f._key;});
  return {render,open};
})();
