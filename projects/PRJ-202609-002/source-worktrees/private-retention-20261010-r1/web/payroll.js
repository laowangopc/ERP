'use strict';
const PayrollUI = (() => {
  const root='/api/people/payroll',s={context:null,generation:0};
  const states={draft:'资料准备中',prepared:'待核对结算表',reconciled:'结算表已核对，待留档',archived:'核对资料已留档',cancelled:'本批已取消'};
  const categories={leave:'请假',overtime:'加班',attendance_correction:'考勤更正'};
  const timeStates={requested:'待审核',approved:'待记录实际结果',recorded:'已记录实际结果',rejected:'已驳回',cancelled:'已取消'};
  const actions={created:'建立资料批次','original.upload':'保存原件','sources.refreshed':'重新核对人事来源','employee.compared':'核对员工明细','time.compared':'核对人事参考事项',prepared:'确认准备资料','statement.compared':'核对独立结算表',reconciled:'完成结算表核对',archived:'保存核对资料',reopened:'重新打开更正',cancelled:'取消本批'};
  const button=(label,action,id='')=>`<button type="button" data-payroll="${action}" data-id="${esc(id)}">${esc(label)}</button>`;
  const field=(label,name,value='',type='text',extra='')=>`<label>${esc(label)}<input name="${name}" type="${type}" value="${esc(value)}" ${extra}></label>`;
  const note=()=>'<label>核对依据与说明<textarea name="note" minlength="2" maxlength="500" required></textarea></label>';
  const footer=label=>`<div class="form-footer"><button class="primary">${esc(label)}</button></div>`;
  const originals=selected=>'<option value="">请选择本批已保存的原件</option>'+s.context.originals.filter(row=>!row.error).map(row=>`<option value="${esc(row.id)}"${selected===row.id?' selected':''}>${esc(row.filename)}</option>`).join('');
  async function list(current=()=>true){
    if(!current())return;
    const rows=await api(root,undefined,{},current);
    if(!current())return;
    openDialog('工资资料与结算核对',`<p>按月准备员工收入、扣款和已有考勤事项，再对照独立结算表。金额和采用规则由你依据实际资料填写。</p><p class="small muted">这里不决定应付工资，不计算个税、社保或加班费，也不执行发薪。</p><div class="actions">${button('建立月度资料批次','new')}</div><section class="section-gap">${rows.map(row=>`<article class="record"><div class="record-main"><p class="record-title">${esc(row.data.period)} · ${esc(row.data.code)}</p><p class="small muted">${esc(states[row.data.status]||'待核对')} · 资料截至 ${esc(row.data.cutoff_on)}</p></div>${button('查看资料','open',row.id)}</article>`).join('')||'<p class="muted">尚无工资资料批次。请先登记员工，再依据已有薪资资料建立本月清单。</p>'}</section>`);
  }
  async function open(id,current=()=>true){
    if(!current())return;
    const generation=++s.generation,context=await api(root+'/'+id+'/review',undefined,{},current);
    if(generation!==s.generation||!current())return;s.context=context;
    const d=context.record.data,draft=d.status==='draft',prepared=d.status==='prepared';
    const people=context.current_sources.employees,amounts=Object.fromEntries(context.amounts.map(item=>[item.employee_id,item]));
    const sealed=['prepared','reconciled','archived'].includes(d.status),summary=sealed?context.prepared_totals:context.totals;
    const archiveReady=d.status==='archived'&&!context.needs_recheck&&!context.source_stale&&!context.problems.length&&!context.differences.length;
    const summaryTitle=sealed?(context.needs_recheck?'已确认的准备金额（待重核）':'已确认的准备金额'):'已填写的明细金额（待核对）';
    openDialog(d.period+' · 工资资料核对',`<section class="wf-case-intro"><p class="eyebrow">${esc(d.code)} · ${esc(states[d.status])}</p><h3>资料截至 ${esc(d.cutoff_on)}</h3><p>办理期限 ${esc(d.due)} · 币种 人民币</p></section><div class="actions">${draft&&context.source_stale?button('更新人事来源','refresh-sources'):''}${['draft','prepared'].includes(d.status)?button('上传本批原件','upload'):''}${context.can_prepare?button('确认准备资料','prepare'):''}${context.can_reconcile?button('确认结算表核对','reconcile'):''}${context.can_archive?button('保存核对资料','archive'):''}${['prepared','reconciled','archived'].includes(d.status)?button('重新打开更正','reopen'):''}${['draft','prepared'].includes(d.status)?button('取消本批','cancel'):''}${archiveReady?button('下载完整归档包 ZIP','archive-package'):''}${button('导出本批资料','export')}${button('下载金额明细 CSV','csv')}${button('返回批次列表','list')}</div><p class="small muted section-gap">本页只保存输入及人工核对。结算表相符不等于工资已发，也不核验工资规则或审批权限。</p>${context.problems.length?`<section class="note-block"><h3>还需核对</h3><ul>${context.problems.map(item=>`<li>${esc(item)}</li>`).join('')}</ul>${context.needs_recheck?'<p>原确认结果保留；请先重新打开更正，再更新人事来源和相关明细。</p>':''}</section>`:''}<section class="section-gap"><h3>${esc(summaryTitle)}</h3><p>收入 ${esc(summary.gross)} 元 · 扣款 ${esc(summary.deductions)} 元 · 净额 ${esc(summary.net)} 元</p>${sealed&&context.needs_recheck?'<p class="small muted">以上为保留的准备金额，不代表当前来源已核准；重新打开后须逐项重核。</p>':''}</section><section class="section-gap"><h3>逐员工准备</h3><p class="small muted">名单来自当前人事登记，不自动认定历史薪资资格。每位员工都需说明是否纳入本轮；未完成入职确认的人员不能纳入。</p>${people.map(row=>{const item=d.employees[row.id],amount=amounts[row.id];return `<article class="record"><div class="record-main"><p class="record-title">${esc(row.data.name)} · ${esc(row.data.code)}</p><p class="small muted">${!item?'尚未核对':item.source_fingerprint!==context.current_sources.fingerprint?'上次填写，待重核':item.included?'纳入准备资料':'本轮不纳入'}${amount?' · 收入 '+esc(amount.gross)+' / 扣款 '+esc(amount.deductions)+' / 净额 '+esc(amount.net)+' 元':''}</p>${item?`<p>${esc(item.note)}</p>`:''}</div><div class="actions">${draft&&!context.source_stale?button('核对员工明细','employee',row.id):''}${prepared&&!context.source_stale&&item?.included?button('登记结算表','statement',row.id):''}</div></article>`;}).join('')||'<p>截止日期内没有员工来源，请核对日期和人事登记。</p>'}</section><section class="section-gap"><h3>本月人事参考事项</h3><p class="small muted">申请数量不是工资依据；系统不折算请假或加班金额，不分摊跨月数量。逐项核对是否参考及其依据。</p>${context.current_sources.time_items.map(item=>{const row=item.record,review=d.time_items[row.id];return `<article class="record"><div class="record-main"><p class="record-title">${esc(row.data.code)} · ${esc(categories[row.data.category])}</p><p class="small muted">${esc(timeStates[row.data.status]||'待核对')} · ${esc(row.data.starts_on)} — ${esc(row.data.ends_on)}${item.crosses_period?' · 跨出本轮日期范围，需人工核对':''}</p><p>${review?(review.included?'本轮作为参考：':'本轮不参考：')+esc(review.note):'尚未核对参考方式。'}</p></div><div class="actions">${draft&&!context.source_stale?button('核对参考方式','time',row.id):''}${button('查看原人事事项','open-time',row.id)}</div></article>`;}).join('')||'<p class="muted">本轮没有相关已登记事项；这不证明员工没有缺勤或加班。</p>'}</section>${prepared||d.status==='reconciled'||d.status==='archived'?`<section class="section-gap"><h3>结算表核对</h3>${context.differences.length?`<ul>${context.differences.map(item=>`<li>${esc(item.name||'本批')}：${esc(item.message)}${item.expected?' 准备 '+esc(item.expected)+' / 结算 '+esc(item.actual)+' 元':''}</li>`).join('')}</ul>`:'<p>已填写的独立结算表与准备明细金额相符；来源或材料待重核时仍不能继续确认。</p>'}</section>`:''}<section class="section-gap"><h3>本批原件</h3>${context.originals.map(row=>`<article class="record"><div class="record-main"><p>${esc(row.filename||'原件待核对')}</p>${row.error?`<p>${esc(row.error)}</p>`:''}</div>${!row.error?button('下载原件','original',row.id):''}</article>`).join('')||'<p>尚未保存本批依据。</p>'}</section><section class="section-gap"><h3>办理经过</h3><p class="small muted">保留 ${d.cycles.length} 轮已确认资料；重新打开不会抹去旧金额和核对结果。</p><ol class="wf-timeline">${d.history.map(item=>`<li><strong>${esc(actions[item.action]||'资料已更新')}</strong><p class="small muted">${esc(item.on||'')} · ${esc(item.actor||'本人')}</p><p>${esc(item.note||'原件和记录已保存。')}</p></li>`).join('')}</ol></section>`);
    if(s.settlementReturn)$('#dialog-body').insertAdjacentHTML('afterbegin',OffboardingSettlementUI.returnButton(s.settlementReturn));
    const origin=s.workflowReturn;
    if(origin&&state.page==='workflows'&&state.csrf===origin.csrf&&(state.navigationGeneration||0)===origin.navigation)
      $('#dialog-body').insertAdjacentHTML('afterbegin',`<div class="actions">${button('返回工资流程','workflow-return')}</div>`);
  }
  function salaryLine(line={}){
    return `<section class="pay-salary-line section-gap"><div class="field-grid">${field('项目名称','label',line.label||'','text','required minlength="2" maxlength="100"')}<label>收入或扣款<select name="category"><option value="earning"${line.category==='earning'?' selected':''}>收入</option><option value="deduction"${line.category==='deduction'?' selected':''}>扣款</option></select></label>${field('金额（元）','amount',line.amount||'','number','required min="0" step="0.01" max="999999999999.99"')}<label>本批依据原件<select name="original_id" required>${originals(line.original_id)}</select></label></div>${field('采用依据或明细编号','reference',line.reference||'','text','required minlength="2" maxlength="200"')}<button type="button" data-payroll="remove-line">移除此项明细</button></section>`;
  }
  function enableLines(){const form=$('#payroll-employee');if(!form)return;const included=form.elements.included.checked;form.querySelectorAll('.pay-salary-line input,.pay-salary-line select,.pay-salary-line button,[data-payroll="add-line"]').forEach(el=>el.disabled=!included);}
  function form(action,id){
    if(action==='new'){openDialog('建立月度工资资料',`<form id="payroll-new"><p>请按已有资料选择截止日期；不会自动产生工资或执行发薪。</p><div class="field-grid">${field('批次编号','code','','text',realData?'required maxlength="40"':'required placeholder="TEST-PAY-01" pattern="TEST-(?:[A-Za-z0-9]|-){1,30}"')}${field('资料月份','period',today().slice(0,7),'month','required')}${field('资料截止日期','cutoff_on',today(),'date','required')}${field('办理期限','due',today(),'date','required')}</div>${note()}${realData?'':testCheck}${footer('建立资料批次')}</form>`);return;}
    const c=s.context,d=c.record.data;
    if(action==='upload'){openDialog('上传工资资料原件',`<form id="payroll-upload"><p>仅上传本批需要的输入依据或独立结算表。每件不超过 8 MB，保存在人力资料中，不发送云模型。</p><label>选择原件<input type="file" name="original" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg" required></label>${note()}${footer('保存本批原件')}</form>`);return;}
    if(action==='employee'){
      const person=c.current_sources.employees.find(row=>row.id===id),item=d.employees[id];
      openDialog('核对员工明细：'+person.data.name,`<form id="payroll-employee" data-subject="${esc(id)}"><p>请依据已核准资料说明本月是否纳入。收入与扣款逐项填写，不自动计算工资或扣税。</p><label class="check"><input type="checkbox" name="included"${item?.included?' checked':''}>纳入本轮工资准备资料</label><div id="payroll-lines">${(item?.lines.length?item.lines:[{}]).map(salaryLine).join('')}</div><div id="payroll-travel-reference"></div><div class="actions">${button('增加收入或扣款项','add-line')}</div>${note()}${confirmCheck}${footer('保存员工资料核对')}</form>`);if(item)$('#payroll-employee textarea[name="note"]').value=item.note;if(window.ErpReact?.has('office-travel-reference'))window.ErpReact.mount('office-travel-reference',$('#payroll-travel-reference'),{employeeId:id,month:d.period});enableLines();return;
    }
    if(action==='time'){
      const item=c.current_sources.time_items.find(row=>row.record.id===id),review=d.time_items[id];
      openDialog('核对人事参考事项',`<form id="payroll-time" data-subject="${esc(id)}"><p>${esc(item.record.data.code)}。这里只记录采用方式，不将申请数量换算为工资。</p>${!item.usable?'<p class="note-block">尚无可使用的实际结果或制度依据待重核。请回原事项办理，或说明本轮不参考的原因。</p>':''}<label>本轮采用方式<select name="included"><option value="false">本轮不作为输入参考</option>${item.usable?'<option value="true">作为本轮输入参考</option>':''}</select></label>${note()}${confirmCheck}${footer('保存参考方式')}</form>`);if(review){$('#payroll-time [name="included"]').value=String(review.included);$('#payroll-time textarea').value=review.note;}return;
    }
    if(action==='statement'){
      const person=c.current_sources.employees.find(row=>row.id===id),item=d.statements[id]||{};
      openDialog('核对独立结算表：'+person.data.name,`<form id="payroll-statement" data-subject="${esc(id)}"><p>请依据独立结算表填写，不复制准备资料的原件冒充结算依据。差异会列出，金额相符后才可确认；这不证明工资已发。</p><div class="field-grid">${field('结算表收入（元）','gross',item.gross||'','number','required min="0" step="0.01"')}${field('结算表扣款（元）','deductions',item.deductions||'','number','required min="0" step="0.01"')}${field('结算表净额（元）','net',item.net||'','number','required min="0" step="0.01"')}<label>独立结算表原件<select name="original_id" required>${originals(item.original_id)}</select></label></div>${field('结算表依据编号','reference',item.reference||'','text','required minlength="2" maxlength="200"')}${note()}${confirmCheck}${footer('保存结算表核对')}</form>`);if(item.note)$('#payroll-statement textarea').value=item.note;return;
    }
    const titles={'refresh-sources':'更新人事来源',prepare:'确认工资准备资料',reconcile:'确认结算表核对',archive:'保存本批核对资料',reopen:'重新打开更正',cancel:'取消本批'};
    const messages={'refresh-sources':'旧来源和旧明细留在历史；不再属于本轮来源的项目将退出当前清单。刷新后仍须逐员工和事项重新核对。',prepare:'确认后本轮输入留存，后续另行核对独立结算表。不会执行发薪。',reconcile:'仅确认两份已填写金额相符；不证明规则、审批或付款真实。',archive:'保存本轮核对结果，不代表专业档案签收或工资已发。',reopen:'原确认金额和结算结果保留在上一轮；本批回到资料准备，需重新确认并核对结算表。',cancel:'取消本批准备办理，原件与历史保留；不会撤销任何实际付款。'};
    if(titles[action])openDialog(titles[action],`<form id="payroll-action" data-action="${action}"><p>${esc(messages[action])}</p>${note()}${confirmCheck}${footer(titles[action])}</form>`);
  }
  async function download(action,id){
    const row=s.context.record,original=s.context.originals.find(item=>item.id===id);
    const url=root+'/'+row.id+(action==='original'?'/originals/'+id:action==='csv'?'/inputs.csv':action==='archive-package'?'/archive-package':'/export');
    const response=await fetch(url,{cache:'no-store'});if(!response.ok)throw new Error(action==='archive-package'?'完整归档包暂未生成。请重新打开本批，先处理待重核资料或原件问题。':'资料暂未能下载，请重新打开本批核对原件后再试。');
    const blob=await response.blob(),link=document.createElement('a'),objectURL=URL.createObjectURL(blob);
    link.href=objectURL;link.download=action==='original'?original.filename:'payroll-'+row.id+(action==='csv'?'.csv':action==='archive-package'?'.zip':'.json');link.click();setTimeout(()=>URL.revokeObjectURL(objectURL),1000);
    if(action==='archive-package'){$('#dialog-error').textContent='';notice('完整归档包已生成。请保存下载文件。');}
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-payroll]');if(!target)return;const action=target.dataset.payroll,id=target.dataset.id;
    if(action==='remove-line'){delete target.closest('form')._key;target.closest('.pay-salary-line').remove();return;}
    if(action==='add-line'){if(document.querySelectorAll('.pay-salary-line').length>=40){notice('单人最多保存 40 项明细，请先核对拆分方案。',true);return;}delete target.closest('form')._key;$('#payroll-lines').insertAdjacentHTML('beforeend',salaryLine());enableLines();return;}
    target.disabled=true;try{
      if(action==='workflow-return'){
        const origin=s.workflowReturn;
        if(!origin||state.page!=='workflows'||state.csrf!==origin.csrf||(state.navigationGeneration||0)!==origin.navigation)return;
        s.workflowReturn=null;await WorkflowUI.openFromReminder('people',origin.id);
      }else if(action==='list')await list();else if(action==='open')await open(id);else if(action==='open-time')await TimeRequestUI.openFromReminder(id);else if(['export','csv','original','archive-package'].includes(action))await download(action,id);else form(action,id);
    }catch(error){notice(error.message,true);}finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('change',event=>{if(event.target.matches('#payroll-employee [name="included"]'))enableLines();});
  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="payroll-"]');if(form)delete form._key;});
  document.addEventListener('submit',async event=>{
    if(!event.target.id.startsWith('payroll-'))return;event.preventDefault();const form=event.target,submit=event.submitter,fd=new FormData(form);form._key ||= crypto.randomUUID();submit.disabled=true;
    try{
      const row=s.context?.record,base=root+'/'+row?.id,body={key:form._key,version:row?.version,note:fd.get('note'),confirmed:fd.has('confirmed'),source_fingerprint:s.context?.current_sources.fingerprint};let result;
      if(form.id==='payroll-new')result=await api(root,{key:form._key,code:fd.get('code'),period:fd.get('period'),cutoff_on:fd.get('cutoff_on'),due:fd.get('due'),note:fd.get('note'),synthetic:realData?false:fd.has('synthetic')});
      else if(form.id==='payroll-upload'){
        const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的有效原件。');
        const response=await fetch(base+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form._key,'X-Record-Version':String(row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('note'))},body:file});
        if(!response.ok)throw new Error('原件暂未保存，请重新打开本批核对状态、文件和容量后再试。');result=await response.json();
      }else if(form.id==='payroll-employee'){
        const included=fd.has('included'),lines=included?[...form.querySelectorAll('.pay-salary-line')].map(section=>Object.fromEntries(['label','category','amount','original_id','reference'].map(name=>[name,section.querySelector('[name="'+name+'"]').value]))):[];
        result=await api(base+'/employees/'+form.dataset.subject,{...body,included,lines});
      }else if(form.id==='payroll-time')result=await api(base+'/time-items/'+form.dataset.subject,{...body,included:fd.get('included')==='true'});
      else if(form.id==='payroll-statement')result=await api(base+'/statements/'+form.dataset.subject,{...body,...Object.fromEntries(['gross','deductions','net','original_id','reference'].map(name=>[name,fd.get(name)]))});
      else{const action=form.dataset.action,values=['reopen','cancel'].includes(action)?{key:body.key,version:body.version,note:body.note,confirmed:body.confirmed}:body;result=await api(base+'/'+action,values);}
      await open(result.id);notice('工资资料已保存，请继续核对本批清单。');
    }catch(error){notice(error.message,true);}finally{if(submit.isConnected)submit.disabled=false;}
  });
  async function openFromReminder(id,employeeReturn=null,current=null,workflowId=null){
    if(current&&!current())return;
    s.workflowReturn=null;s.settlementReturn=employeeReturn;
    if(current){
      if(!/^[a-f0-9-]{36}$/.test(workflowId||''))return;
      s.workflowReturn={id:workflowId,csrf:state.csrf,navigation:state.navigationGeneration||0};
      await open(id,current);return;
    }
    state.page='people';await refresh();await open(id);
  }
  return {list,open,openFromReminder};
})();
