'use strict';
window.OfficePeriodSources=(()=>{
  let position=null,context=null,epoch=0;
  const ui=()=>OfficeBusinessUI;
  const states={blocked:'需修正原单',pending:'待入账或处理',pending_review:'待履约核对',pending_cross_period:'待跨期审批',accounted:'已入账',cross_period:'已核准跨期',reviewed:'已核准履约核对',excluded:'未计入'};
  const pending=x=>['blocked','pending','pending_review','pending_cross_period'].includes(x.state);
  const operator=()=>ui().profile()?.roles.some(x=>['ADMIN','OPERATOR'].includes(x));
  const td=x=>'<td>'+esc(x??'—')+'</td>';
  const button=(action,label,extra='')=>'<button type="button" data-period="'+action+'" '+extra+'>'+esc(label)+'</button>';
  const table=(headers,rows)=>'<div class="business-table-wrap"><table class="business-table"><thead><tr>'+headers.map(x=>'<th>'+esc(x)+'</th>').join('')+'</tr></thead><tbody>'+(rows.length?rows.join(''):'<tr><td colspan="'+headers.length+'">暂无符合条件的来源。</td></tr>')+'</tbody></table></div>';
  function sourceButton(x){
    if(x.source_kind==='cash_entry'&&!operator())return '<span>请由财务经办核对原资金</span>';
    if(x.source_kind==='native_purchase_bridge')return '<span>回行政采购台账核对原记录</span>';
    if(x.cross_period_reviewable)return '<span>回采购来源/冲销/变更审计核对</span>';
    return button('source','查看原单','data-source-kind="'+esc(x.source_kind)+'" data-id="'+esc(x.source_id)+'" data-parent="'+esc(x.parent_id||'')+'"');
  }
  function proofs(rows){return table(['入账单','记账日期','原单金额','查看'],rows.map(x=>'<tr>'+td(x.code)+td(x.posting_date)+td(x.amount)+'<td>'+button('document','查看入账','data-id="'+esc(x.id)+'"')+(x.journal_id?button('document','查看凭证','data-id="'+esc(x.journal_id)+'"'):'')+'</td></tr>'));}
  function rowsMarkup(items){return table(['来源类型','原单号','来源日期','参考金额','当前有效关联的期末前入账','当前有效关联的后期入账','核对状态','处理依据','办理'],items.map(x=>{
    const sourceRoot=ui().base+'/period-sources/'+encodeURIComponent(position.month)+'/detail/'+encodeURIComponent(x.key),sourceLinks='<button type="button" class="button secondary" data-period="detail" data-source-key="'+esc(x.key)+'">查看详情</button> · '+['xlsx','html','md'].map(format=>'<a class="button secondary" download href="'+sourceRoot+'/download/'+format+'">'+({xlsx:'Excel',html:'中文报告',md:'Markdown'}[format])+'</a>').join(' · ');
    let actions=sourceButton(x)+sourceLinks+x.documents.map(p=>button('document',p.code,'data-id="'+esc(p.id)+'"')).join('');
    actions+=(x.prior_reviews||[]).map(r=>button('document',r.applicable?'查看核对 '+r.code:'查看旧核对 '+r.code,'data-id="'+esc(r.id)+'"')).join('');
    if(operator()&&['pending_review','pending_cross_period'].includes(x.state))actions+=button('review',x.state==='pending_review'?'登记履约核对':'申请跨期处理','data-source-key="'+esc(x.key)+'"');
    if(operator()&&x.state==='blocked'&&x.source_kind==='native_purchase_bridge')actions+=button('review','确认原生采购不纳入 ERP','data-source-key="'+esc(x.key)+'"');
    if(operator()&&x.state==='blocked'&&x.cross_period_reviewable)actions+=button('review','申请跨期间更正处理','data-source-key="'+esc(x.key)+'"');
    return '<tr>'+td(x.source_label)+td(x.source_code)+td(x.source_date)+td(x.amount)+td(x.accounted)+td(x.later_accounted)+td(states[x.state]||'待核对')+td(x.basis)+'<td>'+actions+'</td></tr>';
  }));}
  function updateRows(){
    if(!position||!$('#period-source-rows'))return;
    const q=($('#period-source-search')?.value||'').trim().toLowerCase(),only=$('#period-source-pending')?.checked;
    const items=position.items.filter(x=>(!only||pending(x))&&(!q||(x.source_code+' '+x.source_label+' '+x.source_date).toLowerCase().includes(q)));
    $('#period-source-rows').innerHTML=rowsMarkup(items.slice(0,100))+(items.length>100?'<p>符合条件 '+esc(items.length)+' 项，页面显示前100项。可缩小查找范围，或导出完整清单。</p>':'');
  }
  function render(data,host=$('#business-body')){
    position=data;if(!data)return;
    host.insertAdjacentHTML('beforeend','<section class="panel"><h2>期末业务来源核对 · '+esc(data.month)+'</h2><p>截至 '+esc(data.cutoff)+' · 待处理 '+esc(data.pending_count)+' 项 · '+esc(data.ready?'当前来源已完成核对，可按流程申请结转和结账。':'请先处理待办；账面平衡不能代替原业务入账核对。')+'</p><p>'+esc(data.basis)+'</p><p>本清单覆盖全公司，不随上方归属筛选缩小范围。各类来源分开核对，参考金额不相加作为本期费用。</p><div class="business-search"><label>查找来源<input id="period-source-search" maxlength="160" placeholder="编号、类型或日期"></label><label><input id="period-source-pending" type="checkbox" checked>只看待处理</label></div><div id="period-source-rows"></div></section>');
    updateRows();
  }
  function current(){return context&&context.number===epoch&&context.valid()&&context.form?.isConnected;}
  async function open(row=null,seed={},outer=()=>true){
    const number=++epoch,month=row?.data.month||seed.month||position?.month,sourceKey=row?.data.source_key||seed.sourceKey;
    if(!month||!sourceKey)throw Error('请从期末来源清单选择一项待核对事项。');
    const result=await api(ui().base+'/period-sources?'+new URLSearchParams({month}),undefined,{},outer);
    if(!outer()||number!==epoch||!result)return;
    const source=result.items.find(x=>x.key===sourceKey);
    const nativeExcluded=!!source&&source.state==='blocked'&&source.source_kind==='native_purchase_bridge';
    const crossPeriodBlocked=!!source&&source.state==='blocked'&&source.cross_period_reviewable;
    if(!source||(!['pending_review','pending_cross_period'].includes(source.state)&&!nativeExcluded&&!crossPeriodBlocked))throw Error('来源已处理或仍需修正，请刷新期末清单，先核对原单。');
    const decision=nativeExcluded?'native_purchase_excluded':crossPeriodBlocked?'cross_period':source.state==='pending_review'?'performance_checked':'cross_period';
    const explanation=decision==='performance_checked'?'核对截至本期的实际履约，不能直接采用合同或分期总额。先保存草稿，再补充本次履约或未履约依据原件，提交给其他审批人。':decision==='cross_period'?(crossPeriodBlocked?'确认采购冲销或订单变更跨越当前期间的独立处理依据，保留原业务、审批和凭证日期；保存草稿后提交其他审批人。':'确认关联后期入账的跨期依据，保留原业务和入账日期；本操作不补造本期费用或资金。保存草稿后提交其他审批人。'):'确认本期不把原生行政采购复制或计入 ERP；原生采购、付款、原件和历史继续留在原行政台账，需补充本次确认依据并交由其他审批人审批。';
    const html='<p>'+esc(month+' · '+source.source_label+' · '+source.source_code)+'</p><p>'+esc(source.basis)+'</p>'+proofs(source.documents)+'<form id="period-source-document" data-key="'+esc(key())+'"><label>处理原因<textarea name="reason" minlength="6" maxlength="1000" required>'+esc(row?.data.reason||'')+'</textarea></label><p>'+explanation+'</p><label><input type="checkbox" required>已核对所列原单和入账依据</label><button type="submit">保存核对草稿</button></form>';
    openDialog(decision==='performance_checked'?'期末履约核对':decision==='cross_period'?'期末跨期处理':'原生采购不纳入 ERP 确认',html,'office-business');
    context={row,source,month,decision,number,form:$('#period-source-document'),valid:ui().scope(true)};
  }
  function documentBody(row){
    const d=row.data;
    if(row.kind==='erp_business_period_source_review')return '<p>'+esc(d.month+' · '+d.source_code)+' · '+esc(d.decision==='performance_checked'?'履约核对':d.decision==='cross_period'?'跨期处理':'原生采购不纳入 ERP')+'</p><p>'+esc(d.basis)+'</p>'+proofs(d.source_snapshot.documents);
    if(row.kind==='erp_business_period_source_receipt')return '<p>核对月份 '+esc(d.month)+' · 截至 '+esc(d.cutoff)+' · 当时待处理 '+esc(d.pending_count)+' 项。原核对结果与来源保留，后续更正不会改写本记录。</p>'+rowsMarkup(d.items.slice(0,100))+(d.items.length>100?'<p>本记录共 '+esc(d.items.length)+' 项，页面显示前100项；完整清单保留在核对记录和导出中。</p>':'');
    return '';
  }
  document.addEventListener('input',event=>{if(event.target.id==='period-source-search')updateRows();});
  document.addEventListener('change',event=>{if(event.target.id==='period-source-pending')updateRows();});
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-period]');if(!b||state.page!=='office-business')return;
    (async()=>{
      if(b.dataset.period==='document')await ui().open(b.dataset.id);
      else if(b.dataset.period==='review')await open(null,{month:position?.month,sourceKey:b.dataset.sourceKey},ui().scope());
      else if(b.dataset.period==='detail'){
        const valid=ui().scope(),result=await api(ui().base+'/period-sources/'+encodeURIComponent(position.month)+'/detail/'+encodeURIComponent(b.dataset.sourceKey),undefined,{},valid);if(!valid()||!result)return;
        const item=result.item||{},root=ui().base+'/period-sources/'+encodeURIComponent(position.month)+'/detail/'+encodeURIComponent(b.dataset.sourceKey),links=['xlsx','html','md'].map(format=>'<a class="button secondary" download href="'+root+'/download/'+format+'">'+({xlsx:'Excel',html:'中文报告',md:'Markdown'}[format])+'</a>').join(' · ');
        openDialog('期末来源详情 · '+(item.source_code||b.dataset.sourceKey),'<section class="panel"><p>'+esc(result.basis||item.basis||'')+'</p><p>'+links+'</p><table class="business-table"><tbody>'+Object.entries(item).map(([k,v])=>'<tr><th>'+esc(k)+'</th><td>'+esc(typeof v==='object'?JSON.stringify(v):v??'—')+'</td></tr>').join('')+'</tbody></table></section>','office-business');
      }
      else if(b.dataset.period==='source'){
        const kind=b.dataset.sourceKind,id=b.dataset.id,parent=b.dataset.parent;
        if(['expense_claim','expense_cash'].includes(kind))await OfficeUI.openCase('reimbursement',kind==='expense_claim'?id:parent);
        else if(['obligation','obligation_cash'].includes(kind))await ui().openObligation(kind==='obligation'?id:parent);
        else if(kind==='erp_document')await ui().open(id);
        else if(kind==='cash_entry')await OfficeMoneyUI.openCase(id);
        else if(kind==='payroll_release'){
          const valid=ui().scope(),result=await api(ui().base+'/payroll-sources/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!result)return;
          openDialog('核准薪资汇总','<p>'+esc(result.period+' · '+result.code)+'</p>'+table(['项目','核准金额'],[['收入总额',result.totals.gross],['扣款',result.totals.deductions],['工资净额',result.totals.net],['单位承担',result.employer_contribution],['减少费用',result.expense_reduction]].map(([n,v])=>'<tr>'+td(n)+td(v)+'</tr>'))+'<p>这里只展示财务汇总；员工明细和原件保留在人事工资资料中。</p>','office-business');
        }
      }
    })().catch(error=>notice(error.message,true));
  });
  document.addEventListener('submit',event=>{
    const form=event.target;if(form.id!=='period-source-document'||!current())return;event.preventDefault();if(form._saving||!form.reportValidity())return;
    const c=context;form._saving=true;const buttons=[...form.querySelectorAll('button')];buttons.forEach(x=>x.disabled=true);
    (async()=>{
      const fields={month:c.month,source_key:c.source.key,state_digest:c.source.state_digest,decision:c.decision};
      const path=c.row?'/record/period_source_review/'+encodeURIComponent(c.row.id)+'/actions/edit':'/create/period_source_review';
      const result=await api(ui().base+path,{key:form.dataset.key,version:c.row?.version||0,reason:form.elements.reason.value,fields},{},c.valid);
      if(current()&&context===c&&result)await ui().saved(result);
    })().catch(error=>{if(c.valid())notice(error.message,true);}).finally(()=>{form._saving=false;buttons.forEach(x=>x.disabled=false);});
  });
  return {render,open,documentBody};
})();
