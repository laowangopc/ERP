'use strict';
// Owner-side read rendering; no candidate identifier or private metadata is accepted.
const RecruitmentAgentUI=(()=>{
  let serial=0;
  const fields=form=>({domain:form.elements.namedItem('domain')?.value||'',
    question:form.elements.namedItem('question')?.value||'', case_id:form.elements.namedItem('case_id')?.value||''});
  async function ask(domain,payload,form){
    const request=++serial, owner={page:state.page,csrf:state.csrf,generation:state.navigationGeneration,
      target:document.querySelector('#agent-result'),fields:fields(form)};
    const current=()=>request===serial&&form.isConnected&&state.page==='agents'&&state.page===owner.page&&
      state.csrf===owner.csrf&&state.navigationGeneration===owner.generation&&
      document.querySelector('#agent-form')===form&&document.querySelector('#agent-result')===owner.target&&
      fields(form).domain===domain&&fields(form).question===owner.fields.question&&
      fields(form).case_id===owner.fields.case_id;
    if(!current())return null;
    try{
      const result=await api(`/api/agents/${encodeURIComponent(domain)}/ask`,payload,{},current);
      return current()?result:null;
    }catch(error){if(current())throw error;return null;}
  }
  const stages={applied:'待核对申请',interviewing:'待登记面试结果',offer_pending:'待登记录用结果',
    accepted:'待建立入职清单',handed_off:'已建立入职清单',closed:'已结束招聘'};
  const due={overdue:'已逾期',today:'今天跟进',upcoming:'后续日期跟进'};
  const count=value=>Number.isSafeInteger(value)&&value>=0;
  function valid(tool){
    const s=tool?.summary;
    return tool.available===true&&/^\d{4}-\d{2}-\d{2}$/.test(tool.as_of||'')&&s&&
      ['registered_candidates','checked_candidates','unreadable_candidates','omitted_candidates',
       'pending_candidates','no_pending_candidates'].every(key=>count(s[key]))&&
      Object.keys(stages).every(key=>count(s.stages?.[key]))&&Object.keys(due).every(key=>count(s.due?.[key]))&&
      typeof s.coverage_complete==='boolean'&&
      s.checked_candidates+s.unreadable_candidates+s.omitted_candidates===s.registered_candidates&&
      Object.keys(stages).reduce((n,key)=>n+s.stages[key],0)===s.checked_candidates&&
      Object.keys(due).reduce((n,key)=>n+s.due[key],0)===s.pending_candidates&&
      s.pending_candidates+s.no_pending_candidates===s.checked_candidates&&
      s.coverage_complete===(s.unreadable_candidates===0&&s.omitted_candidates===0);
  }
  function render(result){
    const tool=result?.recruitment_summary;
    if(result?.agent!=='people'||result?.tool_call?.name!=='people.recruitment_summary'||
       tool?.tool!=='people.recruitment_summary')return '';
    const body=valid(tool)?(()=>{
      const s=tool.summary;
      return `<p class="small muted">按 ${esc(tool.as_of)} 的登记记录核对；已核对 ${s.checked_candidates} / ${s.registered_candidates} 位候选人。</p>`+
        `<ul>${Object.entries(stages).map(([key,label])=>`<li>${label}：${s.stages[key]} 位</li>`).join('')}</ul>`+
        `<p>${Object.entries(due).map(([key,label])=>`${label} ${s.due[key]} 位`).join('；')}。</p>`+
        (!s.coverage_complete?`<p class="error">仍有 ${s.unreadable_candidates} 条暂不可读取、${s.omitted_candidates} 条本次未核对，请打开工作台逐项核对。</p>`:'');
    })():'<p>招聘摘要暂不可完整展示，请打开招聘工作台核对当前记录。</p>';
    return `<section class="note-block"><h3>招聘进度</h3>${body}<button type="button" data-agent-recruitment-open="true">打开招聘工作台</button></section>`;
  }
  for(const name of ['input','change'])document.addEventListener(name,event=>{
    if(event.target.closest?.('form')===document.querySelector('#agent-form'))serial++;
  });
  document.addEventListener('click',async event=>{
    const target=event.target.closest?.('button[data-agent-recruitment-open]');
    if(!target||target.disabled||!target.isConnected||state.page!=='agents'||
       document.querySelector('#agent-domain')?.value!=='people'||
       target.closest('#agent-result')!==document.querySelector('#agent-result'))return;
    const csrf=state.csrf,generation=state.navigationGeneration;target.disabled=true;
    try{await RecruitmentUI.list();}
    catch(error){if(state.page==='agents'&&state.csrf===csrf&&state.navigationGeneration===generation)notice(error.message,true);}
    finally{if(target.isConnected)target.disabled=false;}
  });
  return {ask,render};
})();
