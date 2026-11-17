'use strict';
const ErpAttributionUI=(()=>{
  const labels={organization:'组织',supplier:'供应商',project:'项目',cost_center:'成本中心'};
  const kinds={reimbursement:'报销',purchase:'采购'};
  const dateFields={date_from:'开始日期',date_to:'结束日期',month_from:'开始月份',month_to:'结束月份'};
  const statuses={draft:'待补齐',submitted:'待批准',returned:'已退回',approved:'已批准',closed:'已办结',cancelled:'已取消',requested:'待批准',ordered:'已下单',receiving:'分批验收中',received:'验收结束',archived:'已归档',rejected:'已驳回',completed:'已完成'};
  let request=0,view=0,summaryContext=null,filters={kind:'all',group_by:'organization',view_mode:'month_attribution',q:'',organization:'',supplier:'',project:'',cost_center:'',include_cancelled:false,date_from:'',date_to:'',month_from:'',month_to:''};
  const base=(kind,id)=>`/api/erp/business/${kind}/${encodeURIComponent(id)}/attribution`;
  const refsText=refs=>Object.entries(labels).map(([key,label])=>`<div><dt>${label}</dt><dd>${refs[key]?esc(refs[key].code)+' · '+esc(refs[key].name):'未分配'}</dd></div>`).join('');
  const validKind=kind=>Object.prototype.hasOwnProperty.call(kinds,kind);
  const sourceDate=source=>`${esc(source.date_basis||'业务日期')}：${esc(source.business_date||'待补齐')}${source.date_problem?'；'+esc(source.date_problem):''}`;
  function dateQueryText(query,scope){
    if(!Object.hasOwn(query,'date_from'))return '旧报告未设置日期或月份筛选。';
    return `日期：${query.date_from||'不限'} 至 ${query.date_to||'不限'}；月份：${query.month_from||'不限'} 至 ${query.month_to||'不限'}；实际期间：${scope?.from||'不限'} 至 ${scope?.to||'不限'}。`;
  }
  function validateDates(values){
    const days=month=>{const [year,m]=month.split('-').map(Number);return [31,year%4===0&&(year%100!==0||year%400===0)?29:28,31,30,31,30,31,31,30,31,30,31][m-1];};
    for(const key of Object.keys(dateFields)){
      const value=values[key];if(!value)continue;
      const month=key.startsWith('month_'),pattern=month?/^[0-9]{4}-(0[1-9]|1[0-2])$/:/^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$/;
      if(!pattern.test(value)||Number(value.slice(0,4))<1||(!month&&Number(value.slice(8))>days(value.slice(0,7))))throw new Error('请填写有效日期或月份后重新查询。');
    }
    if(values.date_from&&values.date_to&&values.date_from>values.date_to)throw new Error('开始日期不能晚于结束日期，请调整查询范围。');
    if(values.month_from&&values.month_to&&values.month_from>values.month_to)throw new Error('开始月份不能晚于结束月份，请调整查询范围。');
    const lower=[values.date_from,values.month_from?values.month_from+'-01':''].filter(Boolean).sort();
    const upper=[values.date_to,values.month_to?values.month_to+'-'+String(days(values.month_to)).padStart(2,'0'):''].filter(Boolean).sort();
    if(lower.length&&upper.length&&lower[lower.length-1]>upper[0])throw new Error('日期和月份条件没有交集，请调整查询范围。');
  }
  function summaryItem(r){
    return `<article class="record"><div class="record-main"><p class="record-title">${esc(kinds[r.source.kind])} · ${esc(r.source.code)} · ${esc(r.source.title)}</p><p>${sourceDate(r.source)}</p><p>${esc(statuses[r.source.status]||'待核对')} · ${esc(r.source.amount_basis)} ${esc(r.source.amount)} 元</p><dl class="attribution-refs">${refsText(r.references)}</dl>${r.excluded_reason?`<p class="note-block">未计入金额：${esc(r.excluded_reason)}</p>`:`<p class="small muted">计入依据：${esc(r.inclusion_basis)}</p>`}${r.monthly_context?`<p class="small">${r.monthly_context.month_included?'月度计入依据：'+esc(r.monthly_context.inclusion_basis):'未计入月份：'+esc(r.monthly_context.excluded_reason)}</p>`:''}<div class="actions"><button type="button" data-attribution-action="source" data-kind="${r.source.kind}" data-id="${esc(r.source.id)}">打开原记录</button><button type="button" data-attribution-action="edit" data-kind="${r.source.kind}" data-id="${esc(r.source.id)}">修改归属</button></div></div></article>`;
  }
  function queryForm(masters,result=null){
    const selects=Object.entries(labels).map(([type,label],i)=>`<label>${label}<select name="${type}"><option value="">全部</option>${masters[i].map(o=>`<option value="${esc(o.id)}" ${filters[type]===o.id?'selected':''}>${esc(o.data.code)} · ${esc(o.data.name)}${o.data.deleted?'（已移除）':o.data.status==='inactive'?'（停用）':''}</option>`).join('')}</select></label>`).join('');
    const dates=Object.entries(dateFields).map(([name,label])=>`<label>${label}<input type="${name.startsWith('month_')?'month':'date'}" name="${name}" value="${esc(filters[name])}" min="${name.startsWith('month_')?'0001-01':'0001-01-01'}" max="${name.startsWith('month_')?'9999-12':'9999-12-31'}"></label>`).join('');
    return `<section class="panel"><form id="erp-attribution-query"><div class="field-grid"><label>汇总方式<select name="view_mode"><option value="month_attribution" ${filters.view_mode==='month_attribution'?'selected':''}>月份与归属对比</option><option value="attribution" ${filters.view_mode==='attribution'?'selected':''}>归属汇总</option></select></label><label>业务类型<select name="kind"><option value="all">报销与采购分别统计</option>${Object.entries(kinds).map(([k,v])=>`<option value="${k}" ${filters.kind===k?'selected':''}>${v}</option>`).join('')}</select></label><label>分组依据<select name="group_by">${Object.entries(labels).map(([k,v])=>`<option value="${k}" ${filters.group_by===k?'selected':''}>${v}</option>`).join('')}</select></label>${dates}${selects}<label>名称或编号<input name="q" maxlength="160" value="${esc(filters.q)}"></label><label class="check"><input type="checkbox" name="include_cancelled" ${filters.include_cancelled?'checked':''}>显示已取消或驳回记录（不计入金额）</label></div><button class="primary">查询汇总</button><p class="small muted">${esc(result?.date_scope_note||'报销按原申请的报销日期，采购按首次需求登记日期；日期与月份同时填写时取交集。')}</p>${result?`<p class="small muted">${esc(dateQueryText(result.query,result.date_scope))}</p>`:''}<p class="small muted">跨月对比每次最多 60 个月；未填写的期间边界由匹配原单确定。</p></form></section>`;
  }
  function monthlyPanel(result){
    const monthly=result.monthly_comparison;if(!monthly)return '';
    const lookup=new Map(monthly.rows.map(row=>[row.id+'/'+row.month,row]));
    const tables=Object.entries(kinds).filter(([kind])=>result.query.kind==='all'||result.query.kind===kind).map(([kind,label])=>{
      const headers=monthly.periods.map(period=>`<th scope="col">${esc(period.month)}${period.whole_month?'':'<br>非完整月份'}<br><small>${esc(period.from)} 至 ${esc(period.to)}</small></th>`).join('');
      const rows=monthly.groups.map(group=>`<tr><th scope="row">${esc(group.code)} ${esc(group.name)}</th>${monthly.periods.map(period=>{
        const row=lookup.get(group.id+'/'+period.month),change=row.comparison[kind];
        return `<td><strong>${esc(row[kind].amount)} 元</strong><p class="small">计入 ${esc(row[kind].count)} 笔；未计入 ${esc(row.excluded_by_kind[kind])} 笔</p><p class="small">${change.amount_change!==null?'环比变动 '+esc(change.amount_change)+' 元':'未计算环比'}${change.rate_percent!==null?'（'+esc(change.rate_percent)+'%）':''}</p><p class="small muted">${esc(change.note)}</p>${row.source_refs.some(ref=>ref.kind===kind)?`<button type="button" data-attribution-action="monthly-sources" data-group="${esc(group.id)}" data-month="${esc(period.month)}" data-kind="${kind}">查看本月原单</button>`:'<p class="small muted">本次范围内无该类原单</p>'}</td>`;
      }).join('')}</tr>`).join('');
      return `<h3>${label}跨月对比</h3><div class="attribution-table attribution-monthly"><table><thead><tr><th scope="col">${esc(labels[result.group_by])}</th>${headers}</tr></thead><tbody>${rows||'<tr><td>暂无符合条件的归属记录。</td></tr>'}</tbody></table></div>`;
    }).join('');
    const totals=monthly.month_totals.map(row=>`<tr><td>${esc(row.month)}</td><td>${esc(row.reimbursement.count)}</td><td>${esc(row.reimbursement.amount)}</td><td>${esc(row.purchase.count)}</td><td>${esc(row.purchase.amount)}</td><td>${esc(row.excluded_count)}</td></tr>`).join('');
    const unknown=monthly.undated_rows.map(row=>`<article class="attribution-history"><p>${esc(row.code)} ${esc(row.name)}</p><p>未归月计入报销 ${esc(row.reimbursement.count)} 笔 / ${esc(row.reimbursement.amount)} 元；未归月计入采购 ${esc(row.purchase.count)} 笔 / ${esc(row.purchase.amount)} 元；原查询未计入 ${esc(row.excluded_count)} 笔。</p><button type="button" data-attribution-action="monthly-sources" data-group="${esc(row.id)}" data-month="undated">查看日期未定原单</button></article>`).join('');
    return `<section class="panel section-gap"><h2>月份与${esc(labels[result.group_by])}对比</h2><p>${esc(monthly.scope_note)}</p><p>已归月报销 ${esc(monthly.dated_totals.reimbursement.amount)} 元，未归月计入报销 ${esc(monthly.undated_totals.reimbursement.amount)} 元；已归月采购 ${esc(monthly.dated_totals.purchase.amount)} 元，未归月计入采购 ${esc(monthly.undated_totals.purchase.amount)} 元。</p>${monthly.periods.length?tables:'<p>暂无可归入月份的原单，请核对下方日期未定记录或选择期间。</p>'}<details class="section-gap"><summary>查看各月合计</summary><div class="attribution-table"><table><thead><tr><th>月份</th><th>报销笔数</th><th>报销金额（元）</th><th>采购笔数</th><th>采购金额（元）</th><th>未计入笔数</th></tr></thead><tbody>${totals||'<tr><td colspan="6">暂无月度记录。</td></tr>'}</tbody></table></div></details>${unknown?`<details class="section-gap"><summary>日期未定归属</summary><p>以下原单不能分配到具体月份。未限定日期时的计入金额与月度金额分开列示；限定日期时不计入金额。</p>${unknown}</details>`:''}</section>`;
  }
  function monthlySources(groupId,month,kind){
    const context=summaryContext;
    if(!context||!context.active()||context.dirty){notice('请先按当前条件重新查询，再查看月度原单。',true);return;}
    const monthly=context.result.monthly_comparison;
    const row=month==='undated'?monthly?.undated_rows.find(r=>r.id===groupId):monthly?.rows.find(r=>r.id===groupId&&r.month===month);
    if(!row){notice('没有找到本次月度记录，请重新查询后核对。',true);return;}
    const sources=new Map([...context.result.items,...context.result.hidden_exclusions,...context.result.date_exclusions].map(item=>[item.source.kind+'/'+item.source.id,item]));
    const selected=row.source_refs.filter(ref=>!validKind(kind)||ref.kind===kind).map(ref=>({...sources.get(ref.kind+'/'+ref.id),monthly_context:ref}));
    openDialog((month==='undated'?'日期未定':month)+'原单与计入依据',`<p>${esc(row.code)} ${esc(row.name)}；以下为本次查询时的原单摘要。</p>${selected.map(summaryItem).join('')||'<p>暂无对应原单。</p>'}`,'erp-attribution-monthly');
  }

  async function mount(kind,id,host,sourceVersion,active=()=>true){
    if(!host||!validKind(kind))return;
    const session=state.csrf;
    const panel=document.createElement('section');panel.className='section-gap attribution-panel';host.appendChild(panel);
    panel.innerHTML='<h3>业务归属</h3><p>正在读取归属…</p>';
    const current=()=>host.isConnected&&panel.isConnected&&$('#detail').open&&state.csrf===session&&active();
    try{
      const data=await api(base(kind,id));if(!current())return;
      if(data.source.version!==sourceVersion){panel.innerHTML='<h3>业务归属</h3><p>原记录已修改，请重新打开后核对归属。</p>';return;}
      panel.innerHTML=`<h3>业务归属</h3><p>${sourceDate(data.source)}</p><dl class="attribution-refs">${refsText(data.references)}</dl>${data.needs_recheck?'<p class="note-block">原单已修改，请重新核对归属；本单暂不计入归属金额汇总。</p>':''}${data.warnings.map(w=>`<p class="small muted">${esc(w)}</p>`).join('')}<div class="actions"><button type="button" data-attribution-action="edit" data-kind="${kind}" data-id="${esc(id)}">选择或修改归属</button><button type="button" data-attribution-action="summary">按归属查询汇总</button></div><p class="small muted">归属用于查询统计。原报销明细、采购报价、批准和付款对象仍在原办理页调整。</p>`;
    }catch(error){if(current())panel.innerHTML='<h3>业务归属</h3><p>归属暂不可读取，请重新打开本记录。原业务内容仍保留。</p>';}
  }
  async function edit(kind,id){
    if(!validKind(kind))return;
    const ticket=++request,session=state.csrf,navigation=state.navigationGeneration,dialog=state.dialogGeneration;
    const [data,...options]=await Promise.all([api(base(kind,id)),...Object.keys(labels).map(type=>api(`/api/erp/objects/${type}`))]);
    if(ticket!==request||session!==state.csrf||navigation!==state.navigationGeneration||dialog!==state.dialogGeneration)return;
    const refs=data.references;
    const selects=Object.entries(labels).map(([type,label],i)=>{
      const saved=refs[type];const choices=options[i].slice();
      if(saved&&!choices.some(o=>o.id===saved.id))choices.push({id:saved.id,data:{...saved,status:'inactive',deleted:true}});
      return `<label>${label}<select name="${type}" aria-label="归属${label}"><option value="">未分配</option>${choices.map(o=>`<option value="${o.id}" ${saved?.id===o.id?'selected':''} ${o.data.status!=='active'&&saved?.id!==o.id?'disabled':''}>${esc(o.data.code)} · ${esc(o.data.name)}${o.data.deleted?'（已移除，需重新选择）':o.data.status!=='active'?'（停用，仅保留原关联）':''}</option>`).join('')}</select></label>`;
    }).join('');
    openDialog('选择'+kinds[kind]+'业务归属',`<p>${esc(data.source.code)} · ${esc(data.source.title)}</p><p>${esc(data.source.amount_basis)}：${esc(data.source.amount)} 元</p><p>${sourceDate(data.source)}</p>${data.needs_recheck?'<p class="note-block">原单已有修改，请按当前内容重新确认归属。</p>':''}<form id="erp-attribution-form" data-kind="${kind}" data-id="${esc(id)}" data-version="${data.version}" data-source-version="${data.source.version}"><div class="field-grid">${selects}</div><p class="small muted">不自动替换原报价或付款对象。清空选择只解除当前归属，原记录与历史继续保留。</p><label>本次调整或核对原因<textarea name="reason" minlength="2" maxlength="500" required></textarea></label>${testCheck}<button class="primary">保存归属</button></form><details class="section-gap"><summary>查看归属修改记录</summary>${history(data)}</details>`,'erp-attribution');
    const form=$('#erp-attribution-form');form._projects=options[Object.keys(labels).indexOf('project')];
  }
  function history(data){
    const entries=data.history.map(h=>h.before).concat(data.changed_at?[{references:data.references,actor:data.actor,reason:data.reason,changed_at:data.changed_at,source_snapshot:data.source_snapshot}]:[]).reverse();
    return entries.map(h=>`<article class="attribution-history"><p>${esc(h.actor)} · ${esc(new Date(h.changed_at).toLocaleString('zh-CN'))}</p><p>原因：${esc(h.reason)}</p><dl class="attribution-refs">${refsText(h.references||{})}</dl>${h.source_snapshot?`<p class="small muted">当时原单：${esc(h.source_snapshot.code)} · ${esc(h.source_snapshot.amount_basis)} ${esc(h.source_snapshot.amount)} 元</p><p class="small muted">${Object.hasOwn(h.source_snapshot,'business_date')?sourceDate(h.source_snapshot):'旧记录未保存日期快照。'}</p>`:''}</article>`).join('')||'<p>尚无归属修改记录。</p>';
  }
  async function openSource(kind,id){
    if(kind==='reimbursement')await ReimbursementUI.openFromReminder(id);
    else if(kind==='purchase'){
      const session=state.csrf,ticket=++request;state.page='admin';await refresh();
      if(ticket===request&&session===state.csrf&&state.page==='admin')await PurchaseUI.open(id);
    }
  }
  async function summary(preset=null){
    if(preset)for(const key of Object.keys(filters))if(Object.hasOwn(preset,key))filters[key]=preset[key]??'';
    summaryContext=null;
    if($('#detail').open)$('#detail').close();
    state.page='erp';const ticket=++view,session=state.csrf;
    state.navigationGeneration=(state.navigationGeneration||0)+1;
    const nav=state.navigationGeneration;
    const active=()=>ticket===view&&session===state.csrf&&state.page==='erp'&&nav===state.navigationGeneration;
    document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='erp'));
    heading('报销与采购归属汇总','按原单逐笔查询，报销申请与采购金额分别列示。','<button type="button" data-attribution-action="reports">历史报告</button><button type="button" data-page="erp">返回公共资料</button>');
    $('#content').innerHTML='<section class="panel"><p>正在读取归属汇总…</p></section>';
    try{
      const params=new URLSearchParams(Object.entries(filters).filter(([k,v])=>v!==''&&v!==false).map(([k,v])=>[k,String(v)]));
      const [outcome,...masters]=await Promise.all([api('/api/erp/business/summary?'+params,undefined,{},active).then(result=>({result}),error=>({error})),...Object.keys(labels).map(type=>api(`/api/erp/objects/${type}?include_deleted=true`,undefined,{},active))]);
      if(!active())return;
      notice('');
      if(outcome.error){$('#content').innerHTML=queryForm(masters);notice(outcome.error.message,true);return;}
      const result=outcome.result;
      filters=Object.fromEntries(Object.entries(result.query).map(([k,v])=>[k,v??'']));
      const groupRows=result.groups.map(g=>`<tr><td>${esc(g.code)} ${esc(g.name)}</td><td>${g.reimbursement.count}</td><td>${esc(g.reimbursement.amount)}</td><td>${g.purchase.count}</td><td>${esc(g.purchase.amount)}</td><td>${g.excluded_count}</td></tr>`).join('');
      const details=result.items.map(summaryItem).join('');
      $('#content').innerHTML=`${queryForm(masters,result)}<section class="panel section-gap"><h2>归属汇总</h2><p>${esc(result.scope_note)}</p><p>计入报销 ${result.totals.reimbursement.count} 笔：${esc(result.totals.reimbursement.amount)} 元；计入采购 ${result.totals.purchase.count} 笔：${esc(result.totals.purchase.amount)} 元。</p><div class="attribution-table"><table><thead><tr><th>${labels[result.group_by]}</th><th>报销笔数</th><th>报销申请金额（元）</th><th>采购笔数</th><th>采购登记金额（元）</th><th>未计入笔数</th></tr></thead><tbody>${groupRows||'<tr><td colspan="6">暂无符合条件的记录</td></tr>'}</tbody></table></div><p class="small muted">读取时间：${esc(new Date(result.observed_at).toLocaleString('zh-CN'))}。此处金额为申请和台账登记口径，实际付款请核对收付款台账。</p></section><section class="panel section-gap"><h2>原单与归属明细</h2>${details||'<p>暂无符合条件的记录。</p>'}</section>`;
      $('#content').insertAdjacentHTML('beforeend',`<section class="panel section-gap"><h2>导出本次查询</h2><p>Excel 和中文报告使用本次汇总方式、月份及归属条件，包含对应汇总、原单关联、计入依据、排除原因和归属修改记录。已取消或驳回而默认隐藏的记录也会写入排除明细，共 ${result.hidden_exclusions.length} 笔。</p><form id="erp-attribution-export">${testCheck}<div class="actions"><button class="primary">生成 Excel 和中文报告</button><button type="button" data-attribution-action="reports">查看历史报告</button></div></form><p id="erp-attribution-export-state" class="small muted" role="status">每次生成保存为新报告，旧报告继续保留。修改查询条件后请先重新查询。</p><div id="erp-attribution-generated"></div></section>`);
      $('#erp-attribution-query').parentElement.insertAdjacentHTML('afterend',monthlyPanel(result));
      if(result.date_exclusions.length)$('#erp-attribution-generated').parentElement.insertAdjacentHTML('beforebegin',`<section class="panel section-gap"><h2>日期待核对的原单（${result.date_exclusions.length} 笔）</h2><p>以下原单符合归属和关键字条件，但日期无法核对，本次不计入金额；将随报告保存在排除明细中。</p>${result.date_exclusions.map(summaryItem).join('')}</section>`);
      summaryContext={result,active,dirty:false,form:$('#erp-attribution-export')};
    }catch(error){if(active())notice(error.message,true);}
  }
  function reportCard(report){
    const names={xlsx:'下载 Excel',html:'下载中文报告（网页）',md:'下载中文报告（文字）',json:'下载查询快照'};
    const query=report.query,selected=Object.entries(labels).map(([d,label])=>{
      const r=report.filter_labels[d];return label+'：'+(r?r.code+' · '+r.name:'全部');
    }).join('；');
    const downloads=Object.entries(names).filter(([fmt])=>report.files[fmt]).map(([fmt,name])=>{
      const file=report.files[fmt];return `<a class="attribution-download" href="/api/erp/business/reports/${encodeURIComponent(report.id)}/files/${fmt}" download="${esc(file.name)}" title="SHA-256：${esc(file.sha256)}">${name}</a>`;
    }).join('');
    return `<article class="attribution-report"><h3>${esc(report.number)}</h3><p>${esc(new Date(report.created_at).toLocaleString('zh-CN'))} · ${esc(report.created_by)}</p><p>${esc(selected)}</p><p>${query.view_mode==='month_attribution'?'月份与归属对比':'归属汇总'}${report.monthly_summary?' · '+esc(report.monthly_summary.month_count)+' 个月 · '+esc(report.monthly_summary.group_count)+' 项归属':''}</p><p>${esc(dateQueryText(query,report.date_scope))}</p>${report.date_scope_note?`<p>${esc(report.date_scope_note)}</p>`:''}<p>业务：${esc(kinds[query.kind]||'报销与采购分别统计')}；按${esc(labels[query.group_by])}分组；关键字：${esc(query.q||'全部')}；${query.include_cancelled?'显示':'隐藏'}已取消或驳回记录。</p><p>原查询报销 ${report.totals.reimbursement.count} 笔 / ${esc(report.totals.reimbursement.amount)} 元；采购 ${report.totals.purchase.count} 笔 / ${esc(report.totals.purchase.amount)} 元。</p>${report.monthly_summary?`<p>已归月报销 ${esc(report.monthly_summary.dated_totals.reimbursement.amount)} 元；未归月计入报销 ${esc(report.monthly_summary.undated_totals.reimbursement.amount)} 元。已归月采购 ${esc(report.monthly_summary.dated_totals.purchase.amount)} 元；未归月计入采购 ${esc(report.monthly_summary.undated_totals.purchase.amount)} 元。</p>`:''}<div class="actions">${downloads}</div><p class="small muted">生成时快照；原单后续修改不会改变此报告。原单链接需登录，打开的是当前记录。</p></article>`;
  }
  async function reports(before=''){
    const session=state.csrf,nav=state.navigationGeneration;
    if(!before)openDialog('归属汇总历史报告','<p>每次生成独立保存，旧报告继续保留。</p><div id="erp-attribution-reports"><p>正在读取历史报告…</p></div>','erp-attribution-reports');
    const dialog=state.dialogGeneration,host=$('#erp-attribution-reports');if(!host)return;
    const active=()=>host.isConnected&&$('#detail').open&&session===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;
    try{
      const data=await api('/api/erp/business/reports?limit=20'+(before?'&before='+encodeURIComponent(before):''),undefined,{},active);
      if(!active())return;
      if(!before)host.innerHTML='';else host.querySelector('[data-attribution-action="more-reports"]')?.remove();
      host.insertAdjacentHTML('beforeend',data.items.map(reportCard).join('')||(!before?'<p>尚未生成归属报告。</p>':''));
      if(data.next)host.insertAdjacentHTML('beforeend',`<button type="button" data-attribution-action="more-reports" data-before="${esc(data.next)}">读取更早的报告</button>`);
    }catch(error){if(active())notice(error.message,true);}
  }
  async function exportReport(form){
    const context=summaryContext;
    if(!context||context.form!==form||!context.active()||context.dirty){notice('请先按当前条件重新查询，再生成报告。',true);return;}
    if(form._saving)return;form._saving=true;
    const button=form.querySelector('button.primary');button.disabled=true;
    const active=()=>context===summaryContext&&context.active()&&form.isConnected;
    form._attempt||={query:context.result.query,expected_fingerprint:context.result.fingerprint,
      synthetic:realData?false:form.querySelector('[name="synthetic"]')?.checked===true,key:crypto.randomUUID()};
    $('#erp-attribution-export-state').textContent='正在生成并保存 Excel 和中文报告…';
    try{
      const saved=await api('/api/erp/business/reports',form._attempt,{},active);if(!active())return;
      delete form._attempt;
      $('#erp-attribution-generated').innerHTML=reportCard(saved);
      $('#erp-attribution-export-state').textContent='报告已保存。可下载本次文件，也可在历史报告中重新下载。';
      notice('Excel 和中文报告已保存为新报告，原记录和旧报告继续保留。');
    }catch(error){if(active()){
      if(error.status===409){context.dirty=true;$('#erp-attribution-export-state').textContent='原单或归属已有修改，请重新查询核对后再生成。';}
      else $('#erp-attribution-export-state').textContent='报告尚未确认保存，可重试本次生成；已有历史报告继续保留。';
      notice(error.message,true);
    }}finally{form._saving=false;if(button.isConnected)button.disabled=context.dirty;}
  }
  document.addEventListener('click',async e=>{
    const b=e.target.closest('[data-attribution-action]');if(!b)return;b.disabled=true;
    try{
      const action=b.dataset.attributionAction;
      if(action==='summary')await summary();
      else if(action==='edit')await edit(b.dataset.kind,b.dataset.id);
      else if(action==='source')await openSource(b.dataset.kind,b.dataset.id);
      else if(action==='reports')await reports();
      else if(action==='more-reports')await reports(b.dataset.before);
      else if(action==='monthly-sources')monthlySources(b.dataset.group,b.dataset.month,b.dataset.kind);
    }catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  function changed(e){
    if(e.target.closest('#erp-attribution-query')&&summaryContext?.active()){
      summaryContext.dirty=true;
      const b=$('#erp-attribution-export button.primary');if(b)b.disabled=true;
      const status=$('#erp-attribution-export-state');if(status)status.textContent='查询条件已修改，请先重新查询再生成报告。';
    }
    const form=e.target.closest('#erp-attribution-form');if(!form)return;delete form._attempt;delete form._key;
    if(e.target.name==='project'){
      const project=form._projects.find(r=>r.id===form.elements.project.value);
      if(project?.data.parent_id&&!form.elements.cost_center.value)form.elements.cost_center.value=project.data.parent_id;
    }
  }
  document.addEventListener('input',changed);document.addEventListener('change',changed);
  document.addEventListener('submit',async e=>{
    if(e.target.id==='erp-attribution-export'){e.preventDefault();await exportReport(e.target);return;}
    const form=e.target;if(!['erp-attribution-form','erp-attribution-query'].includes(form.id))return;e.preventDefault();
    if(form._saving)return;form._saving=true;const b=e.submitter;if(b)b.disabled=true;
    const session=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const active=()=>form.isConnected&&session===state.csrf&&nav===state.navigationGeneration&&(form.id==='erp-attribution-query'||($('#detail').open&&dialog===state.dialogGeneration));
    try{
      const data=Object.fromEntries(new FormData(form));
      if(form.id==='erp-attribution-query'){validateDates(data);filters={...filters,...data,include_cancelled:form.elements.include_cancelled.checked};await summary();return;}
      const kind=form.dataset.kind,id=form.dataset.id;
      form._attempt||={version:Number(form.dataset.version),source_version:Number(form.dataset.sourceVersion),
        references:Object.fromEntries(Object.keys(labels).map(k=>[k,data[k]||null])),reason:data.reason,
        synthetic:realData?false:form.querySelector('[name="synthetic"]')?.checked===true,key:form._key||(form._key=crypto.randomUUID())};
      const saved=await api(base(kind,id),form._attempt);if(!active())return;
      if(saved.superseded||saved.needs_recheck){notice('归属已保存，但记录后来已有修改，请重新打开核对。',true);return;}
      $('#detail').close();
      if(state.page==='erp')await summary();else await openSource(kind,id);
      if(session===state.csrf)notice('业务归属已保存，修改前的关联记录继续保留。');
    }catch(error){if(active())notice(error.message,true);}finally{form._saving=false;if(b?.isConnected)b.disabled=false;}
  });
  return {mount,summary,openSource};
})();
