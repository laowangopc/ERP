'use strict';
const FinanceForecastUI=(()=>{
  const base='/api/finance-operations/forecast';
  const s={slot:null,period:'',months:6,report:null,generation:0,owner:null};
  const amount=value=>value===null||value===undefined?'待补齐':`${esc(value)} 元`;
  const button=(label,action,value='')=>`<button type="button" data-forecast="${action}" data-value="${esc(value)}">${esc(label)}</button>`;
  function owned(owner){return s.owner===owner&&s.slot?.isConnected&&state.page==='planning'&&state.csrf===owner.csrf&&state.navigationGeneration===owner.navigation;}
  function valid(token){return token.generation===s.generation&&owned(token.owner);}
  function context(){return {generation:s.generation,owner:s.owner};}
  function historyDay(value){return WorkflowUI.recordDate(value);}
  function openingSummary(detail){
    const row=detail.opening,facts=row?.data.facts;
    return `<div class="wf-review-grid"><div><span>${esc(s.period)} 月初资金</span><strong>${detail.current?amount(facts.balance):'待核对'}</strong><small>${detail.current?'已由本人核对并确认':'原件与本人确认缺一不可'}</small></div><div><span>预测依据</span><strong>当前已批准计划</strong><small>过去月份仅看已登记实际收支</small></div></div>${detail.problem?`<p class="note-block">${esc(detail.problem)}</p>`:''}<div class="actions">${button(row?'修改月初资金':'登记月初资金','edit')}${row&&row.data.status==='draft'?button('上传月初资金依据','upload')+button('核对并确认月初资金','confirm'):''}${row&&row.data.status==='confirmed'?button('重新打开月初资金','reopen'):''}</div>${row?`<details class="section-gap"><summary>查看月初资金依据和核对历史</summary><p>${esc(facts.as_of)}，本人登记 ${amount(facts.balance)}。依据：${esc(facts.basis_reference)}。</p><p class="small muted">${esc(facts.note)}</p>${detail.originals.map(original=>original.error?`<p class="danger">${esc(original.error)}</p>`:`<p><a href="${base}/openings/${encodeURIComponent(row.id)}/originals/${encodeURIComponent(original.id)}">${esc(original.filename)}</a></p>`).join('')||'<p>尚未上传依据原件。</p>'}${row.data.history.map(item=>`<p class="small muted">${esc(historyDay(item.at))} · ${esc(item.actor)}：${esc(item.note)}（原月初 ${amount(item.facts.balance)}）</p>`).join('')}</details>`:''}`;
  }
  function monthly(row){
    const issue=row.issues.map(item=>`<p class="small danger">${esc(item.message)}${item.entry_id?' '+button('核对收付款原件','cash',item.entry_id):''}</p>`).join('');
    const gap=row.funding_gap!==null&&Number(row.funding_gap)>0;
    const status=row.status==='actual_only'?'已结束月份，仅用已登记实际':row.status==='blocked'?'本月依据待补齐':'使用已批准计划推算';
    return `<article class="record fp-record"><div class="record-main"><p class="record-title">${esc(row.period)} · ${esc(status)}</p><p>预计月末资金 <strong class="${gap?'danger':''}">${amount(row.ending_balance)}</strong>${gap?` · 资金缺口 ${amount(row.funding_gap)}`:''}</p><p class="small muted">承接月初 ${amount(row.opening_balance)} · 预计净流入 ${amount(row.projected.net_inflow)} · 预计净流出 ${amount(row.projected.net_outflow)}</p><p class="small muted">已发生净流入 ${amount(row.actual.net_inflow)}、净流出 ${amount(row.actual.net_outflow)}；剩余净流入目标 ${amount(row.remaining.net_inflow)}、净流出目标 ${amount(row.remaining.net_outflow)}。</p>${row.ending_balance===null&&!row.issues.length?'<p class="small danger">此前月份或月初资金尚未核对，不能接续计算本月余额。</p>':''}${issue}${row.entries.length?`<details><summary>查看已发生收付款来源（${row.entries.length} 笔）</summary>${row.entries.map(entry=>`<p>${esc(entry.reference)} · ${amount(entry.amount)}${entry.current?'':' · 原件待核对'} ${button('打开收付款原件','cash',entry.id)}</p>`).join('')}</details>`:''}</div><div class="actions">${button('查看或修正本月计划','plan',row.period)}</div></article>`;
  }
  async function load(){
    const token=context();s.report=null;
    if(!valid(token))return;
    s.slot.innerHTML='<h2>滚动资金计划</h2><p role="status">正在核对月初资金和各月计划…</p>';
    try{
      const report=await api(`${base}/projection?start_period=${encodeURIComponent(s.period)}&months=${s.months}`,undefined,{},()=>valid(token));
      if(!valid(token)||!report)return;
      s.report=report;
      s.slot.innerHTML=`<div class="panel-heading"><h2>滚动资金计划</h2><label>查看月份<select id="forecast-months" aria-label="滚动资金计划查看月份">${Array.from({length:12},(_,index)=>index+1).map(months=>`<option value="${months}"${months===s.months?' selected':''}>${months} 个月</option>`).join('')}</select></label></div>${openingSummary(report.opening)}<p class="small muted section-gap">${esc(report.data_boundary)}</p><p class="note-block">${report.complete?'各月余额已有可核对的推算依据；预计到账仍需跟进。':'还有资金或计划依据待补齐；无法推算的余额会显示“待补齐”。'}</p><div class="fp-entries">${report.rows.map(monthly).join('')}</div>`;
    }catch(error){if(valid(token))s.slot.innerHTML=`<h2>滚动资金计划</h2><p role="alert">${esc(error.message)}</p>${button('重新读取资金计划','refresh')}`;}
  }
  async function renderInto(first,period){
    s.generation++;s.period=period;s.report=null;
    s.owner={csrf:state.csrf,navigation:state.navigationGeneration};
    const slot=document.createElement('section');slot.className='panel section-gap';slot.id='finance-forecast';
    first.insertAdjacentElement('afterend',slot);s.slot=slot;
    const index=Number(period.slice(0,4))*12+Number(period.slice(5,7))-1;
    if(index+s.months-1>2099*12+11)s.months=1;
    await load();
  }
  function form(action){
    if(!s.report||!valid(context()))throw new Error('资金计划已经变化，请刷新后重新核对。');
    const detail=s.report.opening,row=detail.opening,facts=row?.data.facts;
    let html,title;
    if(action==='edit'){
      title=row?'修改月初资金':'登记月初资金';
      html=`<form id="forecast-edit"><p class="note-block">登记 ${esc(s.period)} 月 1 日开始收支前的人民币可用资金合计。请覆盖工作台全部已登记收付款账户；保存后必须上传依据并确认，不会连接银行。修改会让此前确认失效。</p><label>月初资金（元）<input name="balance" aria-label="月初资金（元）" type="number" min="0" max="999999999999.99" step="0.01" required value="${esc(facts?.balance??'')}"></label><label>余额依据或编号<input name="basis_reference" minlength="2" maxlength="300" required value="${esc(facts?.basis_reference||'')}"></label><label>账户范围与核对说明<textarea name="note" minlength="8" maxlength="1000" required>${esc(facts?.note||'')}</textarea></label><label class="check"><input name="coverage" type="checkbox" required>已覆盖工作台全部已登记人民币收付款账户，不含重复、受限或不能使用的资金。</label>${confirmCheck}<button class="primary">保存月初资金待核对记录</button></form>`;
    }else{
      if(!row)throw new Error('请先登记本月月初资金。');
      if(action==='upload'){
        if(row.data.status!=='draft')throw new Error('请先重新打开月初资金核对。');
        title='上传月初资金依据';
        html='<form id="forecast-upload"><label>月初资金依据原件<input name="original" type="file" accept=".txt,.docx,.pdf,.png,.jpg,.jpeg" required></label><label>依据说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><button class="primary">保存月初资金依据</button></form>';
      }else{
        const confirming=action==='confirm';
        if(confirming&&row.data.status!=='draft'||!confirming&&row.data.status!=='confirmed')throw new Error('月初资金状态已变化，请重新读取。');
        if(confirming&&!detail.originals.some(original=>!original.error))throw new Error('请先上传并核对月初资金依据原件。');
        title=confirming?'核对并确认月初资金':'重新打开月初资金';
        const refs=confirming?`<fieldset><legend>选择已核对的月初资金依据</legend>${detail.originals.filter(original=>!original.error).map(original=>`<label class="check"><input type="checkbox" name="evidence_ids" value="${esc(original.id)}">${esc(original.filename)}</label>`).join('')}</fieldset>`:'';
        html=`<form id="forecast-${action}"><p class="note-block">${confirming?`请核对 ${esc(facts.as_of)} 的 ${amount(facts.balance)} 和全部账户范围。未来月初资金不能提前确认为实际余额。`:'重新打开后停止使用这份月初资金计算余额；旧事实、原件和确认历史保留。'}</p>${refs}<label>${confirming?'核对说明':'重新打开原因'}<textarea name="note" minlength="8" maxlength="1000" required></textarea></label>${confirmCheck}<button class="primary">${confirming?'确认月初资金':'重新打开月初资金'}</button></form>`;
      }
    }
    const token=context();openDialog(title,html,'finance-forecast');
    const el=$('#dialog-body').querySelector('form');
    el._forecast={token,row,period:s.period,dialog:state.dialogGeneration};
  }
  document.addEventListener('change',async event=>{
    if(event.target.id!=='forecast-months'||!owned(s.owner))return;
    const months=Number(event.target.value);if(!Number.isInteger(months)||months<1||months>12)return;
    s.months=months;s.generation++;await load();
  });
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-forecast]');if(!target||!valid(context()))return;
    const action=target.dataset.forecast;target.disabled=true;
    try{
      if(action==='refresh'){s.generation++;await load();}
      else if(action==='plan')await FinancePlanningUI.openPeriod(target.dataset.value);
      else if(action==='cash')await CashUI.open(target.dataset.value);
      else if(['edit','upload','confirm','reopen'].includes(action))form(action);
    }catch(error){if(owned(s.owner))notice(error.message,true);}finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('input',event=>{const el=event.target.closest('form[id^="forecast-"]');if(el)delete el._key;});
  document.addEventListener('submit',async event=>{
    const el=event.target;if(!['forecast-edit','forecast-upload','forecast-confirm','forecast-reopen'].includes(el.id))return;
    event.preventDefault();const scope=el._forecast;
    const current=()=>scope&&valid(scope.token)&&el.isConnected&&$('#detail').open&&state.dialogOwner==='finance-forecast'&&scope.dialog===state.dialogGeneration;
    if(!current())return;
    const submit=event.submitter;if(submit.disabled)return;submit.disabled=true;el._key ||= crypto.randomUUID();
    try{
      const fd=new FormData(el),row=scope.row;
      if(el.id==='forecast-upload'){
        const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的月初资金依据文件。');
        const response=await fetch(`${base}/openings/${encodeURIComponent(row.id)}/originals`,{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':scope.token.owner.csrf,'X-Command-Key':el._key,'X-Record-Version':String(row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason'))},body:file});
        if(!current())return;
        const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'月初资金依据未保存，请核对文件后重试。');
      }else{
        const body={key:el._key,version:row?.version||0,confirmed:fd.has('confirmed'),synthetic:!realData};
        let path;
        if(el.id==='forecast-edit'){
          if(!fd.has('coverage'))throw new Error('请先核对全部已登记人民币资金账户范围。');
          Object.assign(body,{balance:fd.get('balance'),currency:'CNY',coverage:'all_recorded_cash_accounts',basis_reference:fd.get('basis_reference'),note:fd.get('note')});path='/opening/'+encodeURIComponent(scope.period);
        }else{
          body.note=fd.get('note');
          if(el.id==='forecast-confirm'){
            body.evidence_ids=fd.getAll('evidence_ids');if(!body.evidence_ids.length)throw new Error('请至少选择一件已核对的月初资金依据。');
          }
          path='/openings/'+encodeURIComponent(row.id)+(el.id==='forecast-confirm'?'/confirm':'/reopen');
        }
        await api(base+path,body,{},current);if(!current())return;
      }
      const messages={'forecast-edit':'月初资金已保存为待核对，请上传依据并确认。','forecast-upload':'月初资金依据已保存，请对照原件确认。','forecast-confirm':'月初资金已确认，滚动计划已重新计算。','forecast-reopen':'月初资金已重新打开，旧事实与原件保留。'};
      notice(messages[el.id]);$('#detail').close();s.generation++;await load();
    }catch(error){if(current())notice(error.message,true);}finally{if(submit.isConnected)submit.disabled=false;}
  });
  function setMonths(months){
    if(!Number.isInteger(months)||months<1||months>12)throw new Error('请选择 1 至 12 个月的资金计划。');
    s.months=months;
  }
  return {renderInto,setMonths};
})();
