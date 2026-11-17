'use strict';
const OfficeAgentUI=(()=>{
  const base='/api/erp/office/agents',names={finance:'财务',legal:'法务',people:'人事',admin:'行政'};
  let generation=0,dialogRequests=0,currentDomain=null,currentGuide=null;
  async function render(){
    const n=++generation,csrf=state.csrf,nav=state.navigationGeneration;
    const valid=()=>n===generation&&csrf===state.csrf&&nav===state.navigationGeneration&&state.page==='office-agents';
    heading('智能助手','带着当前业务对象提问，助手解释依据，业务人员确认动作。','');
    $('#content').innerHTML='<p>正在读取本人职能工作项…</p>';
    try{
      const result=await api(base,undefined,{},valid);if(!valid())return;
      $('#content').innerHTML=`<div class="domain-strip">${result.items.map(row=>`<article class="panel"><h2>${esc(row.name)}</h2><p>${esc(row.purpose)}</p><p>当前域跟进（含跨职能） ${Object.values(row.work_items).reduce((total,n)=>total+n,0)} 项</p><button data-og="domain" data-domain="${row.domain}">进入${esc(names[row.domain])} Agent</button></article>`).join('')}</div><section class="panel section-gap"><p>本地指引复用已有参考流程，不把准备清单当作生效制度或专业结论。原单中的审批、付款和状态按当前账号权限办理。</p></section>`;
    }catch(error){if(valid())notice(error.message,true);}
  }
  async function open(domain){
    if(!Object.hasOwn(names,domain))return;
    const n=++dialogRequests,csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const valid=()=>n===dialogRequests&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;
    const optional=path=>api(path,undefined,{},valid).catch(()=>null);
    const [value,profile,attention]=await Promise.all([api(base+'/'+domain,undefined,{},valid),optional(base+'/profile'),optional(base+'/'+domain+'/attention')]);
    if(!valid())return;currentDomain=value;currentGuide=null;
    const assigned=profile?.assignments?.[domain]||{};
    const assignmentText=`岗位状态：经办 ${assigned.operator?'已分配':'未分配'} · 审批 ${assigned.reviewer?'已分配':'未分配'}`;
    const attentionItems=(attention?.items||[]).slice(0,5).map(item=>`<li>${esc(item.title||item.case_title||'待办')} · ${esc(item.level||item.status||'待核对')} · ${esc(item.next_action||'回原业务工作台核对')}</li>`).join('');
    const attentionBlock=attention?`<section class="note-block"><p>${esc(assignmentText)}</p><p>当前提醒 ${attention.count||0} 项${attention.available===false?'（提醒服务暂不可读）':''}</p>${attentionItems?`<ul>${attentionItems}</ul>`:'<p class="small muted">暂无可显示提醒；具体原单仍需回业务工作台核对。</p>'}</section>`:`<section class="note-block"><p>${esc(assignmentText)}</p><p class="small muted">提醒摘要暂不可读，请回业务工作台核对。</p></section>`;
    openDialog(value.name,`${attentionBlock}<p>${esc(value.professional_boundary)}</p>${domain==='finance'?'<button data-og="native" data-kind="reimbursement">报销、票据与业务报告</button>':domain==='admin'?'<button data-og="native" data-kind="purchase">采购办理与业务报告</button>':''}<h3>参考流程与本人事项指引</h3><form id="office-agent-question"><label>参考流程<select name="guide_code"><option value="">请选择，或按问题中的流程名称判断</option>${value.guides.map(row=>`<option value="${esc(row.code)}">${esc(row.name)}</option>`).join('')}</select></label><label>本人工作项（可留空）<select name="work_item_id"><option value="">只看准备指引</option>${value.items.map(row=>`<option value="${esc(row.id)}">${esc(row.data.title)}</option>`).join('')}</select></label><label>问题<textarea name="question" minlength="2" maxlength="500" required placeholder="这项流程先准备哪些材料？"></textarea></label><button class="primary">核对参考流程与本人事项</button></form><div id="office-agent-answer" role="status"></div><h3>本人工作项</h3>${value.items.map(row=>`<p>${esc(row.data.title)} <button data-og="work" data-id="${esc(row.id)}">打开跟进与历史</button></p>`).join('')||'<p>尚无本人工作项。</p>'}${value.more_in_work_items?'<p>这里只展示最近 25 项，更多请在“我的工作项”分页查询。</p>':''}<button data-og="create">新建${esc(names[domain])}工作项</button><details><summary>查看参考流程的准备清单</summary>${value.guides.map(row=>`<article><h4>${esc(row.name)}</h4><p>${esc(row.purpose)}</p><ul>${row.materials.map(field=>`<li>${esc(field.label)}${field.required?'（参考必备）':''}</li>`).join('')}</ul><ol>${row.steps.map(step=>`<li>${esc(step.title)}：${esc(step.instructions)}</li>`).join('')}</ol></article>`).join('')}</details>`,'office-agent');
    $('#office-agent-question')._domain=domain;
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-og]');if(!button)return;event.preventDefault();const csrf=state.csrf,nav=state.navigationGeneration;
    try{
      if(button.dataset.og==='domain')await open(button.dataset.domain);
      else if(button.dataset.og==='native')await OfficeUI.openList(button.dataset.kind);
      else if(button.dataset.og==='work')await OfficeWorkUI.open(button.dataset.id);
      else if(button.dataset.og==='create'&&currentDomain){
        const title=currentGuide?currentGuide.name+'准备与跟进':names[currentDomain.domain]+'事项准备与跟进';
        OfficeWorkUI.newForm(null,{domain:currentDomain.domain,title,source:currentGuide?'参考流程：'+currentGuide.name:'业务 Agent 工作台'});
      }
    }catch(error){if(csrf===state.csrf&&nav===state.navigationGeneration)notice(error.message,true);}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(form.id!=='office-agent-question')return;event.preventDefault();if(form._busy)return;
    const data=new FormData(form),csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const valid=()=>form.isConnected&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;
    form._busy=true;const button=event.submitter;if(button)button.disabled=true;
    try{
      const value=await api(base+'/'+form._domain+'/ask',{question:data.get('question'),guide_code:data.get('guide_code')||null,work_item_id:data.get('work_item_id')||null},{},valid);if(!valid()||!value)return;
      currentGuide=currentDomain.guides.find(row=>row.code===value.evidence[0]?.code)||null;
      $('#office-agent-answer').innerHTML=`<section class="note-block"><p>${esc(value.answer)}</p>${value.evidence.map(item=>`<p>参考来源：${esc(item.name)}（未作为生效制度或专业结论）</p>`).join('')}<p class="small muted">本次未发送模型或云端，未修改业务记录。</p></section>`;
    }catch(error){if(valid())notice(error.message,true);}finally{form._busy=false;if(button?.isConnected)button.disabled=false;}
  });
  function leave(){generation++;dialogRequests++;currentDomain=null;currentGuide=null;}
  return {render,leave,open};
})();
window.OfficeAgentUI=OfficeAgentUI;
