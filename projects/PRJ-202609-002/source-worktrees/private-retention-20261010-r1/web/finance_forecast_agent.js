'use strict';
// Display only locally computed finance aggregates; navigation always rereads native records.
const FinanceForecastAgentUI=(()=>{
  const period=value=>typeof value==='string'&&/^20\d\d-(0[1-9]|1[0-2])$/.test(value);
  const months=value=>Number.isInteger(value)&&value>=1&&value<=12;
  const money=value=>value===null?'待补齐':typeof value==='string'&&/^-?\d{1,20}\.\d{2}$/.test(value)?esc(value)+' 元':'待核对';
  const button=(label,start,count)=>`<button type="button" data-agent-forecast-period="${esc(start)}" data-agent-forecast-months="${count}">${esc(label)}</button>`;
  function render(result){
    const tool=result?.funds_forecast;
    if(result?.agent!=='finance'||result?.tool_call?.name!=='finance.funds_forecast'||tool?.tool!=='finance.funds_forecast')return '';
    if(!period(tool.start_period)||!months(tool.months))return '<section class="note-block"><h3>滚动资金计划</h3><p>月份范围需要重新核对，请在财务工作台查看。</p></section>';
    if(tool.available!==true||!Array.isArray(tool.items)||tool.items.length!==tool.months||tool.items.some(row=>!period(row.period))){
      return `<section class="note-block"><h3>滚动资金计划</h3><p>资金计划暂不可完整展示，不代表没有缺口。</p>${button('打开资金计划核对',tool.start_period,tool.months)}</section>`;
    }
    const labels={current:'月初资金已核对',missing:'尚未登记月初资金',draft:'月初资金待确认',needs_review:'月初依据需重核'};
    return `<section class="note-block"><h3>滚动资金计划 · ${esc(tool.start_period)} 起 ${tool.months} 个月</h3><p>${labels[tool.opening_state]||'月初资金待核对'}，月初资金 ${money(tool.initial_balance)}。</p><p class="small muted">按 ${esc(tool.as_of||'当前')} 已登记资料核对；打开原计划时会重新读取最新结果。</p><div class="fp-entries">${tool.items.map(row=>`<article class="record fp-record"><div class="record-main"><p class="record-title">${esc(row.period)} · 预计月末 ${money(row.ending_balance)}</p>${row.funding_gap!==null&&row.funding_gap!=='0.00'?`<p class="danger">资金缺口 ${money(row.funding_gap)}</p>`:''}${row.unapproved_plan?'<p class="small">本月计划尚未批准，请补齐后再判断。</p>':''}${row.cash_evidence_needs_review?'<p class="small danger">收付款依据需要重新核对，不能当作资金为零。</p>':''}${row.ending_balance===null&&!row.unapproved_plan&&!row.cash_evidence_needs_review?'<p class="small">月初资金或此前月份尚未核对，不能接续计算。</p>':''}</div>${button('核对本月原计划',row.period,1)}</article>`).join('')}</div><div class="actions">${button('查看完整资金计划与原件',tool.start_period,tool.months)}</div></section>`;
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest?.('button[data-agent-forecast-period]');
    if(!target||target.disabled||!target.isConnected||!state.csrf||state.page!=='agents'||document.querySelector('#agent-domain')?.value!=='finance'||
       target.closest('#agent-result')!==document.querySelector('#agent-result'))return;
    const start=target.dataset.agentForecastPeriod,count=Number(target.dataset.agentForecastMonths);
    if(!period(start)||!months(count))return;
    const csrf=state.csrf;target.disabled=true;
    try{
      state.navigationGeneration++;state.page='planning';
      await FinancePlanningUI.openPeriod(start,count);
    }catch(error){if(state.page==='planning'&&state.csrf===csrf)notice(error.message,true);}
    finally{if(target.isConnected)target.disabled=false;}
  });
  return {render};
})();
