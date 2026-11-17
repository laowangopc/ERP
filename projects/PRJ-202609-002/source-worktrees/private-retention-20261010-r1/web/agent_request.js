'use strict';
// One existing request form. Durable recovery stores opaque references, never questions or grants.
window.AgentRequestUI=(()=>{
  const storageKey='function-agents.workflow-handoff.v1';
  const roles=['finance','legal','people','admin'];
  const uuid=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
  const isId=value=>typeof value==='string'&&uuid.test(value);
  let owner=null,epoch=0,scope='',working=false,refs=[],preparedCommand=null,created=null,seeded='';
  const q=s=>document.querySelector(s);
  const live=()=>owner&&state.page==='agents'&&state.csrf===owner.csrf&&state.navigationGeneration===owner.navigation&&
    owner.form.isConnected!==false&&q('#agent-form')===owner.form&&q('#agent-request-panel')===owner.host;
  const current=()=>window.HarnessUI.context();
  function checkedRef(value){
    if(!value||!roles.includes(value.domain)||Object.keys(value).some(k=>!['domain','request_key','proposal_id','template_id','subject_id'].includes(k)))return null;
    if(!isId(value.template_id)||!isId(value.request_key)&&!isId(value.proposal_id))return null;
    for(const key of ['request_key','proposal_id','template_id','subject_id'])if(value[key]!==undefined&&!isId(value[key]))return null;
    return {...value};
  }
  function checkedHandoff(value,expected){
    if(!value||value.read_only!==true||typeof value.found!=='boolean')throw new Error('建单核对未收到完整结果，请稍后重试原请求。');
    if(!value.found){if(value.proposal!==null||value.receipt!==null||value.case!==null)throw new Error('建单核对结果不一致，请保留原请求。');return value;}
    const p=value.proposal;
    if(!p||!isId(p.id)||p.domain!==expected.domain||p.intent!==p.domain+'.workflow.start'||
       !isId(p.payload?.template_id)||!['pending_approval','approved','executed','cancelled'].includes(p.status)||
       expected.proposal_id&&p.id!==expected.proposal_id||expected.template_id&&p.payload.template_id!==expected.template_id||
       (expected.subject_id||p.payload.subject_id)&&(expected.subject_id!==p.payload.subject_id))throw new Error('建议与当前事项不一致，请保留原请求并重新核对。');
    const r=value.receipt,c=value.case;
    if(p.status==='executed'){
      if(!r||r.proposal_id!==p.id||r.domain!==p.domain||r.intent!==p.intent||r.status!=='executed'||
         !isId(r.business_result?.case_id)||r.business_result.template_id!==p.payload.template_id||
         !c||c.id!==r.business_result.case_id||c.template_id!==p.payload.template_id||typeof c.title!=='string'||!Number.isInteger(c.version)||c.version<1)
        throw new Error('建单回执与事项尚未核对一致，请保留原建议。');
    }else if(r!==null||c!==null)throw new Error('未办建议不能作为已建单结果，请核对原建议。');
    return value;
  }
  function readRefs(){
    try{
      const value=JSON.parse(window.localStorage.getItem(storageKey)||'null');
      return value?.version===1&&Array.isArray(value.items)?value.items.map(checkedRef).filter(Boolean).slice(-20):[];
    }catch{return [];}
  }
  function storeRef(value){
    value=checkedRef(value);if(!value)return;
    refs=refs.filter(row=>!(value.request_key&&row.request_key===value.request_key||value.proposal_id&&row.proposal_id===value.proposal_id));
    refs.push(value);refs=refs.slice(-20);writeRefs();
  }
  function forgetRef(value){refs=refs.filter(row=>!(value.request_key&&row.request_key===value.request_key||value.proposal_id&&row.proposal_id===value.proposal_id));writeRefs();}
  function writeRefs(){
    try{window.localStorage.setItem(storageKey,JSON.stringify({version:1,items:refs}));}
    catch{if(live())notice('浏览器未能保存建单核对入口，请留在本页核对结果；也可到流程办理查找事项。',true);}
    renderRecovery();
  }
  function renderRecovery(){
    if(!live())return;
    const rows=refs.filter(row=>row.domain===current().domain),target=q('#agent-request-recovery');
    target.hidden=!rows.length;
    target.innerHTML=rows.length?`<p>还有准备或建单结果待核对。先核对原请求，再决定是否继续。</p><div class="actions">${rows.map(row=>`<button type="button" data-agent-request-recover="${esc(row.request_key||row.proposal_id)}" ${working?'disabled':''}>核对上次建单结果</button>`).join('')}</div>`:'';
  }
  function moveForm(primary){
    const host=primary?owner.host:owner.legacy;
    const nodes=[owner.form,q('#agent-conversation-tools'),q('#agent-attention'),owner.intent,owner.result].filter(Boolean);
    for(const node of nodes)if(node.parentNode!==host)host.insertBefore(node,primary&&owner.flow.parentNode===host?owner.flow:null);
    if(primary&&owner.flow.parentNode!==owner.host)owner.host.append(owner.flow);
    owner.legacyDetails.hidden=primary;
    owner.form.classList.toggle('agent-request-primary',primary);
    owner.form.domain.closest('label').hidden=true;
    owner.form.case_id.closest('label').hidden=primary;
    const focus=owner.form.querySelector('[name="focus"]');focus.closest('label').hidden=primary&&!current().case_id;
    const description=owner.form.case_id.closest('label').nextElementSibling;
    if(description?.tagName==='P')description.hidden=primary;
    const button=owner.form.querySelector('button.primary');
    button.textContent=primary?(current().case_id?'核对这件事':'发送需求'):'核对当前记录';
    const label=owner.form.question.closest('label');
    for(const node of label.childNodes)if(node.nodeType===3){node.textContent=primary?(current().case_id?'继续问什么？':'你想查询或办理什么？'):'你想了解什么？';break;}
    owner.form.question.placeholder=primary&&!current().case_id?'例如：需要发起办公采购，或查询本月报销进度':'例如：这件事还缺哪些材料？';
  }
  function onContext(value){
    if(!live())return;
    const key=value.domain+':'+value.case_id;
    if(scope!==key){scope=key;epoch++;preparedCommand=null;owner.flow.open=false;}
    const primary=!value.case_id||!value.configured;
    owner.host.hidden=!primary;
    q('#agent-request-title').textContent=value.case_id?'围绕这件事继续核对':'说说要查询或办理的事';
    q('#agent-request-explanation').textContent=value.case_id?'按这条事项已保存的步骤、材料和历史核对，不发送原件。':'先理解需求；需要办理时，再由你选择流程、核对对象并确认建单。';
    moveForm(primary);
    const panel=q('#harness-panel');panel.classList.toggle('agent-request-unbound',!value.case_id);panel.classList.toggle('agent-request-rules',!!value.case_id&&!value.configured);
    owner.flow.hidden=!!value.case_id;
    const receipt=q('#agent-request-receipt'),matches=created?.domain===value.domain&&created?.id===value.case_id;
    receipt.hidden=!matches;
    if(matches){
      receipt.innerHTML=`<strong>办理记录已建立</strong><p>${esc(created.title)}。先补齐材料，再继续核对下一步；尚未代你完成任何业务步骤。</p><p class="small muted">打开材料前会结束仍在进行的对话，历史保留；返回后需重新确认。</p><div class="actions"><button type="button" data-agent-request-materials>补齐这件事的材料</button><button type="button" data-agent-request-new>提出另一件事</button></div>`;
      if(seeded!==key){seeded=key;owner.form.question.value='这件事还缺哪些材料？';window.HarnessUI.setQuestionDraft(value.case_id,'这件事还缺哪些材料？');}
    }
    renderRecovery();
  }
  function mount(options){
    epoch++;scope='';working=false;preparedCommand=null;created=null;seeded='';
    const form=q('#agent-form'),workflow=q('#agent-workflow-form');if(!form||!workflow)return;
    const host=document.createElement('section');host.id='agent-request-panel';host.className='panel agent-request-panel';
    host.innerHTML='<div class="panel-heading"><h2 id="agent-request-title">说说要查询或办理的事</h2><span class="small muted">先整理，再确认</span></div><p id="agent-request-explanation" class="small muted"></p><div id="agent-request-recovery" class="note-block" hidden></div>';
    const receipt=document.createElement('section');receipt.id='agent-request-receipt';receipt.className='agent-request-receipt';receipt.setAttribute('role','status');receipt.hidden=true;
    const flow=document.createElement('details');flow.id='agent-request-flow';
    const summary=document.createElement('summary');summary.textContent='选择流程并准备办理';flow.append(summary);
    // Capture connected children before moving their panel into detached details.
    const matching=q('#agent-workflow-suggest-form');
    const matchStatus=q('#agent-workflow-suggest-status'),matchResult=q('#agent-workflow-suggest-result');
    const panel=workflow.closest('section.panel');panel.id='agent-request-workflow';flow.append(panel);
    panel.querySelector('h2').textContent='核对流程和办理对象';
    if(matching){
      const refine=document.createElement('details');refine.id='agent-request-refine';
      const label=document.createElement('summary');label.textContent='重新描述并匹配流程（可选）';refine.append(label);
      matching.before(refine);
      for(const node of [matching,matchStatus,matchResult].filter(Boolean))refine.append(node);
    }
    const preview=document.createElement('div');preview.id='agent-request-template-preview';preview.setAttribute('role','status');workflow.before(preview);
    options.main.prepend(host,receipt);
    owner={form,host,flow,legacy:options.legacyPanel,legacyDetails:options.legacyDetails,
      intent:q('#agent-intent-result'),result:q('#agent-result'),csrf:state.csrf,navigation:state.navigationGeneration};
    refs=readRefs();onContext(current());
  }
  function answer(result){if(live()&&!current().case_id&&result?.agent===current().domain){owner.flow.open=result.mode==='workflow-request-local';moveForm(true);}}
  function templateChosen(){
    if(!live()||current().case_id)return;
    owner.flow.open=true;preview();q('#agent-workflow-template').focus();
  }
  function preview(){
    if(!live())return;const row=agentFlow.templates.find(item=>item.id===q('#agent-workflow-template').value);
    q('#agent-request-template-preview').innerHTML=row?`<div class="note-block"><h3>${esc(row.data.definition.name)}</h3><p>${esc(row.data.definition.purpose)}</p><p>需要准备：${esc(row.data.definition.materials.filter(item=>item.required).map(item=>item.label).join('、')||'按实际情况补齐办理依据')}</p><p>首步：${esc(row.data.definition.steps[0]?.title||'请核对流程步骤')}</p><p class="small muted">这里仅核对流程说明。生成建议不建单，确认建单也不会自动完成步骤。</p></div>`:'';
  }
  function proposalsChanged(){if(live()){renderRecovery();preview();if(agentFlow.proposals.some(p=>p.domain===current().domain&&p.intent===p.domain+'.workflow.start'))owner.flow.open=true;}}
  function snapshot(){
    const c=current(),form=q('#agent-workflow-form'),template=agentFlow.templates.find(row=>row.id===q('#agent-workflow-template').value);
    if(!live()||c.case_id||c.loading||c.active||working||!template||template.data.status!=='active')return null;
    const selected=q('#agent-workflow-subject'),subject=selected.required?selected.value:'';
    if(selected.required&&(!isId(subject)||![...selected.options].some(option=>option.value===subject)))return null;
    const payload={template_id:template.id};if(subject)payload.subject_id=subject;
    return {domain:c.domain,template,payload,signature:JSON.stringify([c.domain,template.id,template.data.revision,subject]),form};
  }
  async function guarded(operation){
    if(!live()||working)return;
    const lock=window.HarnessUI.lockContext();if(!lock){notice('当前事项正在处理，请完成或结束后再准备建单。',true);return;}
    const ticket=epoch,d=current().domain,runOwner=owner,form=owner.form;working=true;
    const isCurrent=()=>live()&&epoch===ticket&&current().domain===d&&owner.form===form;
    q('#agent-request-workflow').inert=true;renderRecovery();
    let handoff=null;
    try{handoff=await operation(isCurrent);}
    catch(error){if(isCurrent())notice(error.status===409?'流程或办理对象已有变化，请刷新核对原建议；需要重来时先撤销原建议。':'结果尚未确认，请先点“核对上次建单结果”，不要重新生成相同建议。',true);}
    finally{window.HarnessUI.unlockContext(lock);if(owner===runOwner){working=false;if(live()){q('#agent-request-workflow').inert=false;renderRecovery();}}}
    if(handoff&&isCurrent()){
      try{await adopt(handoff);}catch{if(live())notice('建单回执已保存，事项尚未载入。请刷新后核对上次建单结果。',true);}
    }
  }
  async function readHandoff(ref,isCurrent){
    const params=ref.request_key?'request_key='+encodeURIComponent(ref.request_key):'proposal_id='+encodeURIComponent(ref.proposal_id);
    const result=await api('/api/agent-runs/workflow-handoff?'+params,undefined,{},isCurrent);
    return result&&isCurrent()?checkedHandoff(result,ref):null;
  }
  async function prepare(){
    const chosen=snapshot();if(!chosen){if(live())notice('请先选择当前流程及所需办理对象。',true);return;}
    const same=agentFlow.proposals.find(row=>row.domain===chosen.domain&&row.intent===chosen.domain+'.workflow.start'&&
      row.payload.template_id===chosen.payload.template_id&&(row.payload.subject_id||'')===(chosen.payload.subject_id||''));
    if(same){owner.flow.open=true;notice('已有相同流程和对象的建议待处理，请先核对原建议，不必重复准备。',true);return;}
    if(preparedCommand?.signature!==chosen.signature){
      const earlier=refs.find(row=>row.domain===chosen.domain&&row.template_id===chosen.payload.template_id&&
        (row.subject_id||'')===(chosen.payload.subject_id||'')&&row.request_key&&!row.proposal_id);
      preparedCommand={...chosen,request_key:earlier?.request_key||crypto.randomUUID()};
    }
    const job=preparedCommand,ref={domain:job.domain,request_key:job.request_key,...job.payload};
    storeRef(ref);
    await guarded(async isCurrent=>{
      const row=await api('/api/agent-runs/proposals',{domain:job.domain,intent:job.domain+'.workflow.start',payload:job.payload,request_key:job.request_key},{},isCurrent);
      if(!row||!isCurrent())return;
      const result=await readHandoff(ref,isCurrent);if(!result)return;
      if(!result.found||result.proposal.id!==row.id)throw new Error('Unverified saved proposal');
      storeRef({...ref,proposal_id:row.id});
      if(result.receipt)return result;
      await loadAgentWorkflow();if(!isCurrent())return;
      owner.flow.open=true;notice('建议已准备好，尚未建单。请核对流程和对象，再确认是否建立记录。');
    });
  }
  async function decide(button){
    const c=current(),row=agentFlow.proposals.find(item=>item.id===button.dataset.proposalId&&item.domain===c.domain&&item.intent===c.domain+'.workflow.start');
    if(!live()||c.case_id||!row)return;
    const ref={domain:row.domain,proposal_id:row.id,...row.payload},action=button.dataset.agentRun;
    if(!['cancel','confirm','execute'].includes(action))return;storeRef(ref);
    await guarded(async isCurrent=>{
      let found=await readHandoff(ref,isCurrent);if(!found||!found.found)return;
      if(found.found)storeRef({...ref,proposal_id:found.proposal.id,...found.proposal.payload});
      if(found.receipt)return found;
      if(action==='cancel'){
        await api('/api/agent-runs/proposals/'+row.id+'/cancel',{}, {},isCurrent);if(!isCurrent())return;
        const saved=await readHandoff(ref,isCurrent);if(!saved||saved.proposal.status!=='cancelled')throw new Error('Unverified cancellation');
        forgetRef(ref);preparedCommand=null;await loadAgentWorkflow();if(isCurrent())notice('建议已撤销，未通过这条建议建立新记录。');return;
      }
      if(!found.proposal.template_active)throw Object.assign(new Error('Stale template'),{status:409});
      if(action==='confirm'&&found.proposal.status==='pending_approval'){
        await api('/api/agent-runs/proposals/'+row.id+'/approve',{}, {},isCurrent);if(!isCurrent())return;
        found=await readHandoff(ref,isCurrent);if(!found)return;
      }
      if(found.receipt)return found;
      if(found.proposal.status!=='approved'||!found.proposal.template_active)throw Object.assign(new Error('Approval changed'),{status:409});
      await api('/api/agent-runs/proposals/'+row.id+'/execute',{}, {},isCurrent);if(!isCurrent())return;
      const saved=await readHandoff(ref,isCurrent);if(!saved?.receipt)throw new Error('Execution receipt missing');return saved;
    });
  }
  async function recover(key){
    const ref=refs.find(row=>row.domain===current().domain&&(row.request_key===key||row.proposal_id===key));if(!ref)return;
    await guarded(async isCurrent=>{
      const found=await readHandoff(ref,isCurrent);if(!found)return;
      if(found.found)storeRef({...ref,proposal_id:found.proposal.id,...found.proposal.payload});
      if(found.receipt)return found;
      if(!found.found){notice('未查到这次准备结果。请保留本页的原流程和对象，使用原请求重试；没有自动建单。',true);return;}
      if(found.proposal.status==='cancelled'){forgetRef(ref);notice('原建议已撤销，不会继续建单。');return;}
      await loadAgentWorkflow();if(isCurrent()){owner.flow.open=true;notice('已核对原建议。尚未建单，请核对它的当前状态后再决定是否继续。');}
    });
  }
  async function adopt(value){
    if(!live()||!value.receipt||current().domain!==value.proposal.domain)return;
    created={...value.case,domain:value.proposal.domain};
    const selected=await window.HarnessUI.adoptCase(value.case.id,'这件事还缺哪些材料？');
    if(!live())return;
    if(selected&&current().domain===created.domain&&current().case_id===created.id){
      forgetRef({domain:created.domain,proposal_id:value.proposal.id});onContext(current());
      notice('办理记录已建立，已切到这件事。请补齐材料，再继续核对。');
    }else notice('建单回执已保存；事项列表尚未载入，请刷新后核对上次建单结果。',true);
  }
  document.addEventListener('submit',event=>{
    if(!live()||event.target!==q('#agent-workflow-form')||!owner.host.contains(event.target))return;
    event.preventDefault();event.stopImmediatePropagation();void prepare();
  },true);
  document.addEventListener('click',event=>{
    if(!live())return;const button=event.target.closest('button');if(!button)return;
    if(button.dataset.agentRun&&q('#agent-request-workflow').contains(button)){
      event.preventDefault();event.stopImmediatePropagation();void decide(button);
    }else if(button.dataset.agentRequestRecover){event.preventDefault();event.stopImmediatePropagation();void recover(button.dataset.agentRequestRecover);}
    else if(Object.hasOwn(button.dataset,'agentRequestMaterials')&&created?.domain===current().domain&&created.id===current().case_id){
      event.preventDefault();event.stopImmediatePropagation();
      if(window.AgentContextUI?.openMaterials)void window.AgentContextUI.openMaterials(created.domain,created.id);
      else void WorkflowUI.openFromReminder(created.domain,created.id).catch(()=>notice('事项未能打开，请到流程办理页重新选择。',true));
    }else if(Object.hasOwn(button.dataset,'agentRequestNew')){event.preventDefault();event.stopImmediatePropagation();void window.HarnessUI.selectCase('');}
  },true);
  document.addEventListener('change',event=>{if(live()&&event.target.id==='agent-workflow-template'){preparedCommand=null;preview();}});
  return {mount,onContext,answer,templateChosen,proposalsChanged};
})();
