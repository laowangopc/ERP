'use strict';
// Only fixed counts are rendered; native payroll details stay in their own page.
const PayrollAgentUI=(()=>{
  let selectionGeneration=0;
  for(const name of ['input','change'])document.addEventListener(name,event=>{
    if(event.target.closest?.('form')===document.querySelector('#agent-form'))selectionGeneration++;
  });
  const stages={draft:'待准备资料',prepared:'待核对独立结算表',reconciled:'待归档',
    archived:'已归档资料',cancelled:'已取消'};
  const count=value=>Number.isSafeInteger(value)&&value>=0;
  function valid(tool){
    const s=tool?.summary;
    return tool.available===true&&/^\d{4}-\d{2}-\d{2}$/.test(tool.as_of||'')&&s&&
      ['registered_batches','checked_batches','unreadable_batches','omitted_batches','pending_batches',
       'source_changed_batches','problem_batches','difference_batches','needs_recheck_batches'].every(key=>count(s[key]))&&
      Object.keys(stages).every(key=>count(s.stages?.[key]))&&
      ['prepare','reconcile','archive'].every(key=>count(s.ready?.[key]))&&
      typeof s.coverage_complete==='boolean'&&
      s.checked_batches+s.unreadable_batches+s.omitted_batches===s.registered_batches&&
      Object.keys(stages).reduce((n,key)=>n+s.stages[key],0)===s.checked_batches&&
      s.pending_batches<=s.checked_batches&&s.needs_recheck_batches<=s.checked_batches&&
      s.source_changed_batches<=s.checked_batches&&s.problem_batches<=s.checked_batches&&
      s.difference_batches<=s.checked_batches&&
      s.ready.prepare<=s.stages.draft&&s.ready.reconcile<=s.stages.prepared&&s.ready.archive<=s.stages.reconciled&&
      s.coverage_complete===(s.unreadable_batches===0&&s.omitted_batches===0);
  }
  function render(result){
    const tool=result?.payroll_summary;
    if(result?.agent!=='people'||result?.tool_call?.name!=='people.payroll_summary'||
       tool?.tool!=='people.payroll_summary')return '';
    const body=valid(tool)?(()=>{
      const s=tool.summary;
      return `<p class="small muted">按 ${esc(tool.as_of)} 的登记记录核对；已核对 ${s.checked_batches} / ${s.registered_batches} 批。</p>`+
        `<ul>${Object.entries(stages).map(([key,label])=>`<li>${label}：${s.stages[key]} 批</li>`).join('')}</ul>`+
        (s.needs_recheck_batches?`<p>${s.needs_recheck_batches} 批原资料需要重新核对。</p>`:'')+
        (s.difference_batches?`<p>${s.difference_batches} 批的独立结算表待补齐或有差异。</p>`:'')+
        (!s.coverage_complete?`<p class="error">仍有 ${s.unreadable_batches} 批暂不可读取、${s.omitted_batches} 批本次未核对，请打开工资资料逐批核对。</p>`:'');
    })():'<p>工资资料摘要暂不可完整展示，请打开工资资料核对当前记录。</p>';
    return `<section class="note-block"><h3>工资资料进度</h3>${body}<button type="button" data-agent-payroll-open="true">打开工资资料</button></section>`;
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest?.('button[data-agent-payroll-open]');
    if(!button||button.disabled||!button.isConnected||state.page!=='agents'||
       document.querySelector('#agent-domain')?.value!=='people'||
       button.closest('#agent-result')!==document.querySelector('#agent-result'))return;
    const owner={csrf:state.csrf,generation:state.navigationGeneration,target:document.querySelector('#agent-result'),selection:selectionGeneration};
    const form=document.querySelector('#agent-form');
    const fields=()=>['domain','question','case_id'].map(name=>form?.elements.namedItem(name)?.value||'');
    const selected=fields();
    const current=()=>button.isConnected&&selectionGeneration===owner.selection&&state.page==='agents'&&state.csrf===owner.csrf&&
      state.navigationGeneration===owner.generation&&document.querySelector('#agent-result')===owner.target&&
      document.querySelector('#agent-form')===form&&document.querySelector('#agent-domain')?.value==='people'&&
      fields().every((value,index)=>value===selected[index]);
    button.disabled=true;
    try{await PayrollUI.list(current);}
    catch(error){if(current())notice('工资资料暂未打开，请重新查询后再试。',true);}
    finally{if(button.isConnected)button.disabled=false;}
  });
  return {render};
})();
