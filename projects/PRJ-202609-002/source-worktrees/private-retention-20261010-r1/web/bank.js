'use strict';
const BankUI=(()=>{
  const base='/api/finance-operations/bank',s={batch:null,row:null,check:null,upload:null,headers:[],candidates:[],candidatePage:null,candidateRequest:0};
  labels.bank='银行流水核对';
  const states={pending:'待核对',partial:'部分匹配',matched:'已匹配',excluded:'已说明排除'},dirs={payment:'支出',receipt:'收入',refund_in:'收到退款',refund_out:'退还收款'};
  const button=(label,action,id='')=>`<button type="button" data-bank="${action}" data-id="${esc(id)}">${esc(label)}</button>`;
  const text=(label,name,value='',attrs='')=>`<label>${esc(label)}<input aria-label="${esc(label)}" name="${name}" value="${esc(value)}" ${attrs}></label>`;
  const note=()=>'<label>办理说明<textarea aria-label="办理说明" name="note" required minlength="2" maxlength="1000"></textarea></label>'+confirmCheck;
  const accountCaption=f=>FinanceAccountsUI.caption(f,s.preview?.account_snapshot?.id&&s.preview.account_snapshot.id===f.account_id?s.preview.account_snapshot:s.batch?.data.account_snapshot);
  const facts=f=>`<div class="field-grid"><p>流水号：<strong class="data">${esc(f.reference)}</strong><br>发生日期：${esc(f.occurred_on)}<br>对方：${esc(f.party)}</p><p>账户：${esc(accountCaption(f))}<br><strong>${dirs[f.direction]} ${esc(f.amount)} 元</strong><br>摘要：${esc(f.purpose||'原文件未提供')}</p></div>`;
  const balance=r=>r.data.status==='excluded'?'<p>本笔已说明排除，不计入已匹配金额。</p>':`<p class="note-block">已匹配 <strong class="data">${esc(r.matching.matched)}</strong> 元 · 剩余待核对 <strong class="data">${esc(r.matching.remaining)}</strong> 元</p>`;
  const cashLink=(label,id)=>`<button type="button" data-cash="open" data-id="${esc(id)}">${esc(label)}</button>`;
  function history(h){
    const names={match:'确认匹配',unmatch:'解除匹配',exclude:'说明排除',restore:'恢复核对','create-entry':'生成待核对收付款'};
    const list=v=>!v?[]:v.allocations||[v],before=list(h.before?.match),after=list(h.after?.match);
    const changed=h.action==='match'?after.filter(m=>!before.some(b=>b.id===m.id&&b.entry_id===m.entry_id)):h.action==='unmatch'?before.filter(m=>!after.some(a=>a.id===m.id&&a.entry_id===m.entry_id)):[];
    return `<p>${esc(names[h.action]||'办理记录')} · ${esc(h.actor)} · ${esc(h.note)}${changed.map(m=>`<br>${h.action==='match'?'本次匹配':'本次解除'} ${esc(m.amount||s.row.data.facts.amount)} 元${m.difference_reason?' · '+esc(m.difference_reason):''}`).join('')}</p>`;
  }
  async function render(){
    ++s.candidateRequest;s.candidatePage=null;s.candidates=[];s.selection=null;s.candidate=null;
    heading('银行流水核对','保留原文件，逐笔核对收付款；不连接银行、不自动转账。',button('导入银行流水','new')+'<button type="button" data-finance-account="list">财务账户</button><button type="button" data-cash="list">收付款记录</button>');
    $('#content').innerHTML='<section class="panel">正在读取导入批次…</section>';
    try{const batches=await api(base+'/imports');if(state.page!=='bank')return;
      $('#content').innerHTML=`<section class="panel"><h2>已导入的银行文件</h2><p class="note-block">支持人民币 CSV 流水，可指定列对应关系。每次最多 500 笔、256 KB；导入时选择已登记的财务账户。旧别名保留原样，不会自动合并。</p>${batches.map(b=>`<article class="record"><div class="record-main"><p class="record-title">${esc(FinanceAccountsUI.caption({account:b.data.account,account_id:b.data.account_snapshot?.id},b.data.account_snapshot))} · ${esc(b.data.filename)}</p><p>${b.data.status==='closed'?'已登记结案，打开可复查':'待核对'} · ${b.data.row_ids.length} 笔 · ${b.data.duplicate_ids.length} 笔沿用此前记录</p></div>${button('核对本批流水','batch',b.id)}</article>`).join('')||'<p>尚未导入流水。选择银行导出的文件后，先检查列和预览，再确认导入。</p>'}</section>`;
    }catch(error){notice(error.message,true);}
  }
  async function open(id,rowRequest=null){
    const request=rowRequest??++s.candidateRequest,check=await api(base+'/imports/'+id);
    if(request!==s.candidateRequest||state.page!=='bank')return false;
    s.check=check;s.batch=s.check.batch;s.candidatePage=null;s.candidates=[];s.selection=null;s.candidate=null;
    s.preview=null;
    const c=s.check,d=s.batch.data;
    const accountLabel=FinanceAccountsUI.caption({account:d.account,account_id:d.account_snapshot?.id},d.account_snapshot);
    const archiveLink=c.closed_current?`<p><a href="${base}/imports/${esc(id)}/archive">下载本批结案资料包</a></p><p class="note-block">资料包保留银行原文件、匹配或排除依据、关联收付款原件和办理历史。金额仅属本批登记事实；离线校验不证明原件真实性或当前仍已结案。</p>`:'';
    openDialog(d.filename+' · 流水核对',`<p class="eyebrow">${esc(accountLabel)} · ${d.status==='closed'?(c.closed_current?'本批核对已结案':'此前结案需复查'):'本批尚未结案'}</p><p>收入 ${esc(c.totals.income)} 元 / 支出 ${esc(c.totals.expense)} 元。已匹配 ${esc(c.totals.matched)} 元、已说明排除 ${esc(c.totals.excluded)} 元、待核对 ${esc(c.totals.pending)} 元。</p><p class="note-block">以上是本文件的收支和处理金额，不是银行账户余额，也不是应收应付余额。</p>${c.original.error?`<p class="danger">${esc(c.original.error)}</p>`:`<p><a href="${base}/imports/${id}/original">下载银行原文件</a></p>`}${c.problems.length?`<details><summary>还有 ${c.problems.length} 项需要处理</summary><ul>${c.problems.map(v=>`<li>${esc(v)}</li>`).join('')}</ul></details>`:''}<div class="actions">${button(d.status==='closed'?'重开本批核对':'确认本批核对结案',d.status==='closed'?'reopen':'close')}</div><section class="section-gap"><h3>原始流水</h3>${c.rows.map(r=>`<article class="wf-material"><p><strong>${states[r.data.status]}</strong> · ${d.duplicate_ids.includes(r.id)?'沿用此前导入的同一流水':'本次导入'}</p>${facts(r.data.facts)}${balance(r)}${r.data.excluded_reason?`<p>排除依据：${esc(r.data.excluded_reason)}</p>`:''}${button('核对这笔流水','row',r.id)}</article>`).join('')}</section><details><summary>批次办理历史</summary>${d.history.map(h=>`<p>${h.action==='close'?'核对结案':'重开核对'} · ${esc(h.actor)} · ${esc(h.note)}</p>`).join('')||'<p>尚无结案记录。</p>'}</details>`);
    if(archiveLink)$('#dialog-body').insertAdjacentHTML('beforeend',archiveLink);
    return true;
  }
  async function openRow(id,options={}){
    const batchId=s.batch.id,request=++s.candidateRequest;
    if(!await open(batchId,request))return;
    s.row=s.check.rows.find(r=>r.id===id);if(!s.row)throw new Error('流水已变化，请重新打开批次。');
    const d=s.row.data,m=s.row.matching,closed=s.batch.data.status==='closed',pending=['pending','partial'].includes(d.status)&&!closed;
    const query=options.query??'',offset=options.offset??0;
    const waitingBody=$('#dialog-body').innerHTML;
    const page=pending&&!m.problem?await api(base+'/rows/'+id+'/candidate-page?'+new URLSearchParams({query,offset,limit:50})):null;
    if(request!==s.candidateRequest||state.page!=='bank'||!$('#detail').open||$('#dialog-body').innerHTML!==waitingBody||s.batch.id!==batchId||s.row.id!==id)return;
    s.candidatePage=page;s.candidates=page?.items||[];
    openDialog(d.facts.reference+' · '+states[d.status],facts(d.facts)+balance(s.row)+`${m.problem?`<p class="danger">${esc(m.problem)}</p>`:''}${closed?'<p class="note-block">本批已结案。需要更改匹配时，请返回本批流水并重开核对。</p>':''}<div class="actions">${button('返回本批流水','batch',s.batch.id)}${!closed&&d.status==='excluded'?button('恢复核对','restore'):''}${!closed&&d.status==='pending'?button('说明排除依据','exclude'):''}${pending?button('按本笔登记收付款','create-entry'):''}</div>
      ${m.allocations.length?`<section class="section-gap"><h3>已经匹配的收付款</h3>${m.allocations.map(a=>`<article class="wf-material"><p><strong>${esc(a.entry_reference||'收付款依据待复查')}</strong> · 本项匹配 <strong class="data">${esc(a.amount)}</strong> 元</p>${a.entry_available!==undefined?`<p>这条收付款还可匹配 ${esc(a.entry_available)} 元。</p>`:''}${a.difference_reason?`<p>差异核对依据：${esc(a.difference_reason)}</p>`:''}<div class="actions">${cashLink('查看已匹配收付款',a.entry_id)}${closed?'':button(m.allocations.length===1?'解除这笔匹配':'解除此项匹配','unmatch',a.id)}</div></article>`).join('')}</section>`:''}
      ${m.draft_entry_ids.length?`<section class="section-gap"><h3>本笔生成的收付款</h3><p>已登记记录会一直保留；尚未确认的记录，请先核对资金事实。</p><div class="actions">${m.draft_entry_ids.map((entry,index)=>cashLink(m.draft_entry_ids.length===1?'核对本笔生成的收付款':`查看第 ${index+1} 条登记收付款`,entry)).join('')}</div></section>`:''}
      ${pending?`<section class="section-gap"><h3>可能对应的已确认收付款</h3><p>账户、币种和收支方向必须相同；本人仍需核对对方、日期、编号和拆分金额。未确认、已用完或本笔已选择的记录不列出；不会自动匹配。</p>${page?`<form id="bank-candidate-search">${text('查询编号、对方、用途、金额或日期','query',page.query,'maxlength="200"')}<button type="submit">查询候选</button></form><p role="status">符合查询的有效候选共 <strong>${esc(page.total)}</strong> 条${page.items.length?` · 本页第 ${esc(page.offset+1)}–${esc(page.offset+page.items.length)} 条`:''} · 每页最多 ${esc(page.limit)} 条。</p>${page.unavailable_count?`<p class="danger">还有 ${esc(page.unavailable_count)} 条对应资料暂不可核验，未列为可确认候选；不代表没有发生收付款，请先查看已有登记和原件。</p>`:''}<div class="actions">${page.has_previous?button('上一页','candidate-page',Math.max(0,page.offset-page.limit)):''}${page.has_next?button('下一页','candidate-page',page.offset+page.limit):''}</div><p class="note-block">候选页确认有效期5分钟；确认时重新检查当前页和原件依据。过期或资料改变，请重新查询后核对。</p>`:''}${s.candidates.map(v=>`<article class="wf-material">${facts(v.entry.data.facts)}<p><strong>还可匹配 ${esc(v.available_amount)} 元</strong> · 本次最多 ${esc(v.suggested_amount)} 元</p><p>${v.differences.length?esc(v.differences.join('、')):'流水号、日期及对方一致'}</p>${button('选择这条收付款','match',v.entry.id)}</article>`).join('')||'<p>本页没有可用候选。可调整查询或返回上一页；未列出不代表公司没有收付款。</p>'}</section>`:''}<details class="section-gap"><summary>本笔办理历史</summary>${d.history.map(history).join('')||'<p>尚未办理。</p>'}</details>`);
  }
  function mappingForm(preview){
    s.headers=preview.headers;
    const names={occurred_on:'发生日期',reference:'流水号',party:'对方',amount:'金额',direction:'收支方向',income:'收入金额',expense:'支出金额',purpose:'摘要',currency:'币种'};
    const aliases={occurred_on:['日期','交易日期','发生日期'],reference:['流水号','交易流水号','凭证'],party:['对方','交易对方','对方名称'],amount:['金额','交易金额'],direction:['方向','收支方向'],income:['收入','收入金额','贷方'],expense:['支出','支出金额','借方'],purpose:['用途','摘要'],currency:['币种']};
    openDialog('检查流水列对应关系',`<form id="bank-mapping"><p>前三条原始记录：</p><div class="note-block">${preview.sample.map(v=>`<p>${v.map(esc).join(' / ')}</p>`).join('')}</div><p>日期、流水号、对方必选。金额选择“金额＋收支方向”或“收入金额＋支出金额”，另一组留空；未提供币种时按人民币处理。</p><div class="field-grid">${Object.entries(names).map(([key,label])=>{const selected=s.upload.mapping[key]||aliases[key].find(x=>s.headers.includes(x));return `<label>${label}<select aria-label="${label}" name="${key}" ${['occurred_on','reference','party'].includes(key)?'required':''}><option value="">不使用此列</option>${s.headers.map(h=>`<option value="${esc(h)}"${h===selected?' selected':''}>${esc(h)}</option>`).join('')}</select></label>`;}).join('')}</div><button class="primary">预览完整导入结果</button></form>`);
  }
  async function form(action,id){
    if(action==='new'){const accountScope=FinanceAccountsUI.scope(),accountPicker=await FinanceAccountsUI.picker(accountScope);if(accountPicker===null)return;s.upload=null;openDialog('导入银行流水',`<form id="bank-upload">${accountPicker}<label>银行流水文件<input aria-label="银行流水文件" name="file" type="file" accept=".csv" required></label><label>文件编码<select aria-label="文件编码" name="encoding"><option value="utf-8-sig">UTF-8（通用）</option><option value="gb18030">GB18030（常见中文银行导出）</option></select></label>${testCheck}<button class="primary">读取文件并选择列</button></form>`);return;}
    let extra='',label='';
    if(action==='match'){
      const candidate=s.candidates.find(v=>v.entry.id===id);s.candidate=candidate;
      if(!candidate||!s.candidatePage||s.candidatePage.row_id!==s.row.id||s.candidatePage.row_version!==s.row.version)throw new Error('候选页已变化，请重新查询这笔流水。');
      s.selection={rowId:s.row.id,rowVersion:s.row.version,entryId:candidate.entry.id,entryVersion:candidate.entry.version,token:s.candidatePage.selection_token};
      label='确认匹配这笔收付款';extra=facts(s.row.data.facts)+balance(s.row)+'<h3>选中的收付款</h3>'+facts(candidate.entry.data.facts);
      extra+=`<p class="note-block">这条收付款还可匹配 ${esc(candidate.available_amount)} 元，本次最多 ${esc(candidate.suggested_amount)} 元。${esc(candidate.differences.join('、'))}</p>${text('本次匹配金额（元）','amount',candidate.suggested_amount,`type="number" required min="0.01" step="0.01" max="${esc(candidate.suggested_amount)}"`)}<label>差异核对依据<textarea aria-label="差异核对依据" name="difference_reason" ${candidate.differences.length?'required':''} minlength="2" maxlength="1000"></textarea></label><p>拆分、合并或存在其他差异时，请填写对应关系和核对依据。</p>`;
    }else if(action==='create-entry'){
      label='按银行流水登记收付款';const out=s.row.data.facts.direction==='payment',entries=await api('/api/finance-operations/entries');
      extra=facts(s.row.data.facts)+balance(s.row)+`<p class="note-block">仅建立待核对收付款，并带入本文件作为凭据。保存后须确认资金事实，再返回本批匹配。拆分登记请为每条收付款填写不同编号；银行原流水号保留不变。退款请指定原收付款。</p>${text('本次登记金额（元）','amount',s.row.matching.remaining,`type="number" required min="0.01" step="0.01" max="${esc(s.row.matching.remaining)}"`)}${text('收付款登记编号','reference',s.row.matching.draft_entry_ids.length?'':s.row.data.facts.reference,'required minlength="2" maxlength="120"')}<label>资金类型<select aria-label="资金类型" name="direction">${(out?[['payment','付款'],['refund_out','退还收款']]:[['receipt','收款'],['refund_in','收到退款']]).map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}</select></label><label>退款对应原收付款<select aria-label="退款对应原收付款" name="parent_id"><option value="">不是退款，不选择</option>${entries.filter(r=>r.data.status==='confirmed'&&r.data.facts.direction===(out?'receipt':'payment')).map(r=>`<option value="${r.id}">${esc(r.data.facts.reference)} · ${esc(r.data.facts.party)} · ${esc(r.data.facts.amount)} 元</option>`).join('')}</select></label>${text('业务用途','purpose',s.row.data.facts.purpose,'required minlength="2" maxlength="500"')}`;
    }else if(action==='unmatch'){
      const allocation=s.row.matching.allocations.find(a=>a.id===id);if(!allocation)throw new Error('这项匹配已变化，请重新打开流水。');
      s.matchId=id;label='解除这笔匹配';extra=`<p>将解除 ${esc(allocation.entry_reference||'选中收付款')} 的 <strong>${esc(allocation.amount)} 元</strong> 匹配。其余匹配项保留，这部分金额将重新待核对；不会删除收付款记录。</p>`;
    }else if(action==='exclude'){label='说明排除依据';extra='<p>原文件和金额仍保留；排除不代表没有发生收付款。误排除可恢复。</p><label>排除依据<textarea aria-label="排除依据" name="reason" required minlength="2" maxlength="1000"></textarea></label>';}
    else{label={unmatch:'解除这笔匹配',restore:'恢复这笔核对',close:'确认本批核对结案',reopen:'重开本批核对'}[action];extra='<p>将保留此前办理历史。结案前所有流水必须匹配或写明排除依据；结案不是银行余额确认或会计记账。</p>';}
    openDialog(label,`<form id="bank-action" data-action="${action}">${extra}${note()}<button class="primary">${label}</button></form>`);
    if(action==='match')$('#bank-action')._selection={...s.selection};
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
        openDialog('核对完整导入预览',`<p>${p.rows.length} 笔可读取，${p.errors.length} 项问题。存在问题时整份文件不会导入，不会跳过坏行。</p>${p.errors.length?`<ul>${p.errors.map(v=>`<li>${esc(v)}</li>`).join('')}</ul>`:''}${button('返回调整列','mapping')}<section>${p.rows.map(r=>`<article class="wf-material"><p>原文件第 ${r.number} 条记录</p>${facts(r.facts)}</article>`).join('')}</section>${!p.errors.length?`<form id="bank-import">${confirmCheck}<button class="primary">确认导入这份银行流水</button></form>`:''}`);
      }else if(f.id==='bank-import'){
        const b=await api(base+'/imports',{...s.upload,confirmed:fd.has('confirmed')});s.upload=null;await render();await open(b.id);notice('银行流水已导入，请逐笔核对。');
      }else{
        const action=f.dataset.action,isBatch=['close','reopen'].includes(action),target=isBatch?s.batch:s.row;
        const body={key:f._key,version:target.version,note:fd.get('note'),confirmed:fd.has('confirmed')};
        if(action==='match'){
          const selection=f._selection;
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
