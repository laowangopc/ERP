'use strict';
const OfficeAttributionUI=(()=>{
  const base='/api/erp/office/attribution';
  const labels={organization:'组织',supplier:'供应商',project:'项目',cost_center:'成本中心'};
  const kinds={reimbursement:'报销',purchase:'采购'};
  const dates={date_from:'开始日期',date_to:'结束日期',month_from:'开始月份',month_to:'结束月份'};
  let generation=0,editor=0,context=null;
  let filters={kind:'all',group_by:'organization',view_mode:'month_attribution',q:'',organization:'',supplier:'',project:'',cost_center:'',date_from:'',date_to:'',month_from:'',month_to:'',include_cancelled:false};
  const controls=()=>OfficeUI.controls;
  const rows=(names,values)=>controls().table(names,values);
  const cell=value=>controls().cell(value);
  const refsText=refs=>Object.entries(labels).map(([type,label])=>`<p>${label}：${esc(refs[type]?refs[type].code+' · '+refs[type].name:'未分配')}</p>`).join('');
  const validKind=kind=>Object.hasOwn(kinds,kind);
  function current(n,csrf,nav){return ()=>n===generation&&state.csrf===csrf&&state.navigationGeneration===nav&&state.page==='office-attribution';}
  function picker(type,selected,page,empty){
    const options=[...page.items];
    if(selected&&!options.some(row=>row.id===selected.id))options.unshift(selected);
    return `<fieldset data-oa-picker="${type}"><legend>${labels[type]}</legend><label>${labels[type]}选择<select name="${type}"><option value="">${empty}</option>${options.map(row=>`<option value="${esc(row.id)}" ${selected?.id===row.id?'selected':''}>${esc(row.code+' · '+row.name)}</option>`).join('')}</select></label><label>查找${labels[type]}<input type="search" data-oa-search maxlength="160"></label><button type="button" data-oa="choices" data-type="${type}">查询资料</button><button type="button" data-oa="more-choices" data-type="${type}" data-cursor="${esc(page.next||'')}" ${page.next?'':'hidden'}>更多资料</button></fieldset>`;
  }
  async function pages(valid){
    return Promise.all(Object.keys(labels).map(type=>api(base+'/master-options?'+new URLSearchParams({object_type:type,limit:'100'}),undefined,{},valid)));
  }
  function queryForm(result,options){
    return `<section class="panel"><form id="office-attribution-query"><div class="field-grid"><label>汇总方式<select name="view_mode"><option value="month_attribution" ${filters.view_mode==='month_attribution'?'selected':''}>月份与归属对比</option><option value="attribution" ${filters.view_mode==='attribution'?'selected':''}>归属汇总</option></select></label><label>业务类型<select name="kind"><option value="all">报销与采购分别统计</option>${Object.entries(kinds).map(([key,label])=>`<option value="${key}" ${filters.kind===key?'selected':''}>${label}</option>`).join('')}</select></label><label>分组依据<select name="group_by">${Object.entries(labels).map(([key,label])=>`<option value="${key}" ${filters.group_by===key?'selected':''}>${label}</option>`).join('')}</select></label>${Object.entries(dates).map(([name,label])=>`<label>${label}<input name="${name}" type="${name.startsWith('month')?'month':'date'}" value="${esc(filters[name]||'')}"></label>`).join('')}${Object.keys(labels).map((type,i)=>picker(type,result?.filter_labels[type],options[i],'全部')).join('')}<label>名称或编号<input type="search" name="q" maxlength="160" value="${esc(filters.q)}"></label><label class="check-row"><input type="checkbox" name="include_cancelled" ${filters.include_cancelled?'checked':''}>显示已取消或驳回记录（不计入金额）</label></div><button type="submit" class="primary">查询汇总</button><p class="small muted">报销按申请日期、采购按首次需求登记日期。日期与月份同时填写时取交集。</p></form></section>`;
  }
  function sourceRows(items){
    return rows(['原单与业务日期','原单金额（元）','业务归属','计入依据或排除原因','查看'],items.map(item=>`<tr>${cell(kinds[item.source.kind]+' · '+item.source.code+' · '+item.source.title+'；'+(item.source.business_date||'日期待核对'))}${cell(item.source.amount)}<td>${refsText(item.references)}</td>${cell(item.included?item.inclusion_basis:item.excluded_reason)}<td><button data-oa="source" data-kind="${item.source.kind}" data-id="${esc(item.source.id)}">原单办理</button><button data-oa="detail" data-kind="${item.source.kind}" data-id="${esc(item.source.id)}">核对归属</button></td></tr>`));
  }
  function monthlyPanel(result){
    const monthly=result.monthly_comparison;if(!monthly)return '';
    const lookup=new Map(monthly.rows.map(row=>[row.id+'/'+row.month,row]));
    const comparison=Object.entries(kinds).filter(([kind])=>result.query.kind==='all'||result.query.kind===kind).map(([kind,label])=>`<h3>${label}跨月对比</h3><div class="attribution-table"><table><thead><tr><th>${labels[result.group_by]}</th>${monthly.periods.map(period=>`<th>${esc(period.month)}${period.whole_month?'':'（非整月）'}</th>`).join('')}</tr></thead><tbody>${monthly.groups.map(group=>`<tr><th>${esc(group.code+' '+group.name)}</th>${monthly.periods.map(period=>{
      const row=lookup.get(group.id+'/'+period.month),change=row.comparison[kind];
      return `<td><strong>${esc(row[kind].amount)} 元</strong><p>计入 ${esc(row[kind].count)} 笔；未计入 ${esc(row.excluded_by_kind[kind])} 笔</p><p>${change.amount_change===null?'未计算环比':'环比变动 '+esc(change.amount_change)+' 元'}${change.rate_percent===null?'':'（'+esc(change.rate_percent)+'%）'}</p><p class="small muted">${esc(change.note)}</p><button data-oa="month-sources" data-group="${esc(group.id)}" data-month="${esc(period.month)}" data-kind="${kind}">查看本月原单</button></td>`;
    }).join('')}</tr>`).join('')}</tbody></table></div>`).join('');
    return `<section class="panel section-gap"><h2>月份与归属对比</h2><p>${esc(monthly.scope_note)}</p><p>已归月报销 ${esc(monthly.dated_totals.reimbursement.amount)} 元；日期未定报销 ${esc(monthly.undated_totals.reimbursement.amount)} 元。已归月采购 ${esc(monthly.dated_totals.purchase.amount)} 元；日期未定采购 ${esc(monthly.undated_totals.purchase.amount)} 元。</p>${monthly.periods.length?comparison:'<p>暂无可归月的原单。</p>'}</section>`;
  }
  function reportCard(report){
    if(!report.can_download)return `<article><p>${esc(report.created_at)} · ${esc(report.message)}</p></article>`;
    return `<article class="attribution-history"><p>${esc(report.created_at)} · ${esc(report.created_by_display||'业务人员')}</p><p>报销 ${esc(report.totals.reimbursement.amount)} 元；采购 ${esc(report.totals.purchase.amount)} 元。${report.monthly_summary?'已保存月度分组与对比。':''}</p><div class="actions">${[['xlsx','下载 Excel'],['html','下载中文报告'],['md','下载文字报告']].map(([format,label])=>`<a href="${esc(report.files[format].url)}">${label}</a>`).join('')}</div><details><summary>其他格式</summary><a href="${esc(report.files.json.url)}">下载归档数据</a></details></article>`;
  }
  async function render(){
    const n=++generation,valid=current(n,state.csrf,state.navigationGeneration);context=null;
    heading('报表与审计','按期间和归属汇总，保留原单关联、计入依据、排除原因与历史报告。','<button data-oa="reports">历史汇总报告</button>');
    $('#content').innerHTML='<p>正在查询当前可查看的申请…</p>';
    try{
      const params=new URLSearchParams(Object.entries(filters).filter(([,value])=>value!==''&&value!==false).map(([key,value])=>[key,String(value)]));
      const [outcome,options]=await Promise.all([api(base+'/summary?'+params,undefined,{},valid).then(result=>({result}),error=>({error})),pages(valid)]);
      if(!valid())return;
      const result=outcome.result;
      $('#content').innerHTML=queryForm(result,options);
      if(outcome.error){notice(outcome.error.message,true);return;}
      filters=Object.fromEntries(Object.entries(result.query).map(([key,value])=>[key,value??'']));
      const groupRows=result.groups.map(group=>`<tr>${cell(group.code+' '+group.name)}${cell(group.reimbursement.count)}${cell(group.reimbursement.amount)}${cell(group.purchase.count)}${cell(group.purchase.amount)}${cell(group.excluded_count)}</tr>`);
      $('#content').insertAdjacentHTML('beforeend',`<section class="panel section-gap"><h2>归属汇总</h2><p>${esc(result.scope_note)}</p><p>报销 ${esc(result.totals.reimbursement.count)} 笔 / ${esc(result.totals.reimbursement.amount)} 元；采购 ${esc(result.totals.purchase.count)} 笔 / ${esc(result.totals.purchase.amount)} 元。</p>${rows([labels[result.group_by],'报销笔数','报销金额（元）','采购笔数','采购金额（元）','未计入笔数'],groupRows)}</section>${monthlyPanel(result)}<section class="panel section-gap"><h2>原单与计入依据</h2>${sourceRows([...result.items,...result.hidden_exclusions,...result.date_exclusions])}</section><section class="panel section-gap"><h2>导出本次查询</h2><form id="office-attribution-export">${testCheck}<button type="submit" class="primary">生成 Excel 和中文报告</button><button type="button" data-oa="reports">历史汇总报告</button></form><p id="office-attribution-export-state">每次保存新报告；修改查询条件后请重新查询。</p><div id="office-attribution-generated"></div></section>`);
      context={result,valid,dirty:false};notice('');
    }catch(error){if(valid())notice(error.message,true);}
  }
  async function show(kind,id){
    if(!validKind(kind))return;
    const n=++editor,csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const valid=()=>n===editor&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;
    const [detail,options]=await Promise.all([api(base+'/'+kind+'/'+encodeURIComponent(id),undefined,{},valid),pages(valid)]);
    if(!valid())return;
    const history=detail.history.map(event=>event.before).concat(detail.changed_at?[detail]:[]).reverse();
    openDialog('核对'+kinds[kind]+'业务归属',`<p>${esc(detail.source.code+' · '+detail.source.title)} · ${esc(detail.source.amount)} 元</p><p>${esc(detail.source.date_basis)}：${esc(detail.source.business_date||'待核对')}</p>${detail.needs_recheck?'<p class="note-block">原单已有修改，请重新核对归属；本单暂不计入归属金额汇总。</p>':''}${detail.warnings.map(message=>`<p>${esc(message)}</p>`).join('')}${detail.can_edit?`<form id="office-attribution-edit"><div class="field-grid">${Object.keys(labels).map((type,i)=>picker(type,detail.references[type],options[i],'未分配')).join('')}</div><label>调整或重新核对原因<textarea name="reason" minlength="2" maxlength="500" required></textarea></label>${testCheck}<button class="primary">保存归属</button></form>`:`${refsText(detail.references)}<p>本申请的经办人或管理员可调整归属。</p>`}<button data-oa="summary">查看归属与月份汇总</button><details><summary>归属修改记录</summary>${history.map(item=>`<article><p>${esc(item.changed_at)} · ${esc(item.reason)}</p>${refsText(item.references||{})}${item.source_snapshot?`<p>当时原单：${esc(item.source_snapshot.code)} · ${esc(item.source_snapshot.amount)} 元</p>`:''}</article>`).join('')||'<p>尚无修改记录。</p>'}</details>`,'office-attribution');
    const form=$('#office-attribution-edit');if(form){form._detail=detail;form._kind=kind;}
  }
  async function reportHistory(cursor=''){
    const n=++editor,csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const valid=()=>n===editor&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;
    const result=await api(base+'/reports?'+new URLSearchParams(cursor?{before:cursor}:{}),undefined,{},valid);
    if(!valid())return;
    openDialog('历史归属与月份报告',`${result.items.map(reportCard).join('')||'<p>尚无当前账号可查看的汇总报告。</p>'}${result.next?`<button data-oa="next-reports" data-cursor="${esc(result.next)}">下一页</button>`:''}<button data-oa="reports">回到最新</button>`,'office-attribution');
  }
  async function choices(button,more){
    const field=button.closest('[data-oa-picker]'),type=field.dataset.oaPicker,form=field.closest('form');
    const csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const ticket=(field._request||0)+1;field._request=ticket;
    const valid=()=>form.isConnected&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration&&field._request===ticket;
    const query=more?(field._query||''):field.querySelector('[data-oa-search]').value;
    const params={object_type:type,q:query,limit:'100'};if(more&&button.dataset.cursor)params.before=button.dataset.cursor;
    const result=await api(base+'/master-options?'+new URLSearchParams(params),undefined,{},valid);if(!valid())return;
    const select=field.querySelector('select');
    if(!more){const selected=select.selectedOptions[0];select.replaceChildren(new Option(select.options[0].text,''));if(selected.value)select.add(new Option(selected.text,selected.value,true,true));}
    result.items.forEach(row=>{if(![...select.options].some(option=>option.value===row.id))select.add(new Option(row.code+' · '+row.name,row.id));});
    field._query=query;const next=field.querySelector('[data-oa="more-choices"]');next.dataset.cursor=result.next||'';next.hidden=!result.next;
  }
  function navigate(preset=null){
    if(preset)for(const key of Object.keys(filters))if(Object.hasOwn(preset,key))filters[key]=preset[key]??'';
    editor++;if($('#detail').open)$('#detail').close();state.page='office-attribution';state.renderedPage='office-attribution';state.navigationGeneration++;
    document.querySelectorAll('[data-page]').forEach(button=>button.classList.toggle('active',button.dataset.page==='office-attribution'));void render();
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-oa]');if(!button)return;event.preventDefault();
    const csrf=state.csrf,nav=state.navigationGeneration;
    try{
      const action=button.dataset.oa;
      if(action==='detail')await show(button.dataset.kind,button.dataset.id);
      else if(action==='source'&&validKind(button.dataset.kind))await OfficeUI.openCase(button.dataset.kind,button.dataset.id);
      else if(action==='summary')navigate();
      else if(action==='reports'||action==='next-reports')await reportHistory(action==='next-reports'?button.dataset.cursor:'');
      else if(action==='choices'||action==='more-choices')await choices(button,action==='more-choices');
      else if(action==='month-sources'){
        if(!context?.valid()||context.dirty)throw new Error('请按当前条件重新查询后查看。');
        const row=context.result.monthly_comparison.rows.find(item=>item.id===button.dataset.group&&item.month===button.dataset.month);
        if(!row)return;
        const selected=new Set(row.source_refs.filter(ref=>ref.kind===button.dataset.kind).map(ref=>ref.kind+'/'+ref.id));
        const sources=[...context.result.items,...context.result.hidden_exclusions,...context.result.date_exclusions].filter(item=>selected.has(item.source.kind+'/'+item.source.id));
        openDialog(button.dataset.month+' 原单与计入依据',sourceRows(sources),'office-attribution');
      }
    }catch(error){if(csrf===state.csrf&&nav===state.navigationGeneration)notice(error.message,true);}
  });
  document.addEventListener('input',event=>{
    if(event.target.closest('#office-attribution-query')&&context){context.dirty=true;const button=$('#office-attribution-export button[type="submit"]');if(button)button.disabled=true;$('#office-attribution-export-state').textContent='条件已修改，请重新查询后再生成报告。';}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['office-attribution-query','office-attribution-edit','office-attribution-export'].includes(form.id))return;event.preventDefault();
    if(form._busy)return;
    const csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const valid=()=>form.isConnected&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;
    const data=new FormData(form),button=event.submitter;form._busy=true;if(button)button.disabled=true;
    try{
      if(form.id==='office-attribution-query'){
        filters=Object.fromEntries([...Object.keys(filters)].map(key=>[key,key==='include_cancelled'?data.has(key):data.get(key)||'']));await render();
      }else{
        if(!realData&&!data.has('synthetic'))throw new Error('请确认本次仅处理测试资料。');
        form._key ||= crypto.randomUUID();
        if(form.id==='office-attribution-edit'){
          const detail=form._detail;
          const result=await api(base+'/'+form._kind+'/'+encodeURIComponent(detail.source.id),{version:detail.version,source_version:detail.source.version,references:Object.fromEntries(Object.keys(labels).map(type=>[type,data.get(type)||null])),reason:data.get('reason'),synthetic:!realData,key:form._key},{},valid);
          if(!valid()||!result)return;delete form._key;context=null;
          const exportButton=$('#office-attribution-export button[type="submit"]');if(exportButton)exportButton.disabled=true;
          const status=$('#office-attribution-export-state');if(status)status.textContent='归属已修改，请重新查询后生成新报告。';
          await show(form._kind,detail.source.id);notice('归属已保存，原记录与修改历史继续保留。重新查询可查看更新金额。');
        }else{
          if(!context?.valid()||context.dirty)throw new Error('查询条件已变化，请先重新查询。');
          const exportContext=context;
          const report=await api(base+'/reports',{query:exportContext.result.query,expected_fingerprint:exportContext.result.fingerprint,synthetic:!realData,key:form._key},{},()=>valid()&&context===exportContext&&!exportContext.dirty);
          if(!valid()||!report)return;delete form._key;$('#office-attribution-generated').innerHTML=reportCard(report);notice('已保存本次汇总报告，历史报告继续保留。');
        }
      }
    }catch(error){if(valid())notice(error.message,true);}finally{form._busy=false;if(button?.isConnected)button.disabled=form.id==='office-attribution-export'&&context?.dirty===true;}
  });
  function leave(){generation++;editor++;context=null;}
  return {render,leave,show,navigate};
})();
window.OfficeAttributionUI=OfficeAttributionUI;
