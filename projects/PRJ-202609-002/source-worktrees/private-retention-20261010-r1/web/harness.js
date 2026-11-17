'use strict';
// The browser selects an owner case, never credentials, SDK paths or tools.
window.HarnessUI=(()=>{
  let domain='admin',cases=[],history=[],conversation=null,configured=false,busy=false,epoch=0,turnKey='',questionAtKey='';
  let proposals=[],proposal=null,deciding=false,cloudMode=false,cloudDomains=[];
  const ownerDrafts=new Map();
  const questionDrafts=new Map(),domains=['finance','legal','people','admin'];
  let selectedId='',loading=false,contextChanged=null,contextTask=null,casesRevision=0;
  let caseLoad=null;
  const q=s=>document.querySelector('#harness-panel '+s);
  const base=()=>`/api/agents/${encodeURIComponent(domain)}/harness-conversations`;
  const stepBase=()=>`/api/agents/${encodeURIComponent(domain)}/harness-step-proposals`;
  const visible=()=>state.page==='agents'&&!!document.querySelector('#harness-panel');
  async function call(path,body,decision=''){
    const unconfirmed={
      prepare:'建议是否已准备尚未确认，请刷新查看本事项的建议，不要连续准备相同建议。',
      approve:'批准状态尚未确认，批准可能已保存。请刷新核对原建议的批准状态，不要重新准备相同建议。',
      execute:'办理结果尚未确认，结果可能已保存。请刷新核对原建议的办理回执，不要重新准备相同建议。',
      cancel:'撤销结果尚未确认，请刷新核对原建议的当前状态。'
    }[decision];
    let response;
    try{response=await fetch(path,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':state.csrf},
      body:body===undefined?undefined:JSON.stringify(body)});}catch{throw new Error(unconfirmed||'连接中断，请刷新对话，核对是否已保存后再试。');}
    if(!response.ok){
      if(response.status===401){reset();showLogin();}
      const messages={401:'请重新登录后继续。',403:'页面已过期，请刷新后重新操作。',404:'没有找到这条事项或对话，请重新选择。',
        409:decision?'事项、批准依据或建议状态已有变化，请刷新核对原建议后再决定下一步。':'对话或事项已更新，请刷新后重新确认。',
        422:decision==='approve'?'核对依据未能保存，请检查核对说明、实际依据和确认选项。':decision?'内容未能保存，请核对本事项的建议和确认选项。':'内容未能保存，请核对选项和问题长度后重试。',
        429:'已开启多条对话，请先结束不再使用的对话。',503:unconfirmed||'助手暂时无法答复。请刷新对话，重新确认后再试。'};
      throw new Error(messages[response.status]||unconfirmed||'操作未完成，请刷新对话后重试。');
    }
    try{return await response.json();}catch{throw new Error(unconfirmed||'未收到完整结果，请刷新对话核对后再试。');}
  }
  function tell(text,error=false){if(visible()){q('#harness-message').textContent=text;q('#harness-message').className=error?'harness-message error':'harness-message';}}
  function selectedCase(){return cases.find(row=>row.id===selectedId);}
  function context(){const row=selectedCase();return {domain,case_id:selectedId,case_title:row?.title||'',active:!!conversation?.active,busy:busy||!!contextTask,deciding,loading,configured,cases_revision:casesRevision};}
  async function changed(){if(visible()&&contextChanged)await contextChanged(context());}
  function rememberQuestion(){if(selectedId)questionDrafts.set(domain+':'+selectedId,q('#harness-question').value);}
  function clearConsent(){q('#harness-consent').checked=false;if(q('#harness-cloud-consent'))q('#harness-cloud-consent').checked=false;}
  function paint(){
    if(!visible())return;
    const row=selectedCase(),active=!!conversation?.active,locked=busy||!!contextTask;
    if(conversation){const index=history.findIndex(item=>item.id===conversation.id);if(index<0)history.unshift(conversation);else history[index]=conversation;}
    q('#harness-history').innerHTML='<option value="">开始新对话</option>'+history.map(item=>
      `<option value="${esc(item.id)}">${esc(item.turns[0]?.question.slice(0,50)||'尚未提问的对话')} · ${item.turns.length} 轮</option>`).join('');
    q('#harness-history').value=conversation?.id||'';
    q('#harness-history-choice').hidden=!history.length;
    q('#harness-turns').hidden=!(conversation?.turns?.length);
    q('#harness-domain').value=domain;q('#harness-case').value=selectedId;
    q('#harness-domain').disabled=active||locked||deciding||loading;q('#harness-case').disabled=active||locked||deciding||loading;
    q('#harness-history').disabled=active||locked||deciding;q('#harness-consent').disabled=active||locked;
    const cloudCheck=q('#harness-cloud-consent'),cloudChoice=q('#harness-cloud-choice');
    if(cloudChoice)cloudChoice.hidden=!cloudMode;
    if(cloudCheck){cloudCheck.required=cloudMode;cloudCheck.disabled=!cloudMode||active||locked;}
    q('#harness-start').disabled=!configured||!row||active||locked||loading||q('#harness-consent').checked!==true||!!conversation?.active_elsewhere||
      cloudMode&&(!cloudDomains.includes(domain)||cloudCheck?.checked!==true);
    q('#harness-start').textContent=conversation?'确认并继续对话':'确认并开始对话';
    q('#harness-send').disabled=!active||busy;q('#harness-question').disabled=!active;
    q('#harness-stop').disabled=!active||!busy;q('#harness-close').disabled=!active;
    q('#harness-refresh').disabled=locked||deciding;
    q('#harness-selected').textContent=row?`${{finance:'财务',legal:'法务',people:'人力',admin:'行政'}[domain]} · ${row.title}`:'先选择一条办理事项';
    q('#harness-activity').textContent=busy?'助手正在答复…':active?'对话已开启，可以继续提问。':conversation?.active_elsewhere?
      '这条对话在另一登录页面使用中，请先在原页面结束。':conversation?'历史记录已保留，继续提问前请重新确认。':'尚未开始对话。';
    q('#harness-turns').innerHTML=(conversation?.turns||[]).map((turn,index)=>{
      const suggestion=turn.step_suggestion;
      return `<article class="harness-turn"><h3>你的问题</h3><p>${esc(turn.question)}</p><h3>${suggestion?'AI 步骤建议 · 尚未办理':'助手答复'}</h3>
        <p>${turn.status==='cancelled'?'已停止本轮答复。':suggestion?`<strong>${esc(suggestion.title)}</strong><br>${esc(suggestion.reason)}`:esc(turn.answer)}</p>
        ${turn.needs_recheck?'<p class="harness-recheck">事项已有变化，这条旧答复请重新核对。</p>':''}
        ${suggestion?`<button type="button" data-harness="propose" data-turn="${index}" ${!suggestion.can_propose||busy||deciding?'disabled':''}>准备这一步的办理建议</button>`:''}</article>`;
    }).join('')||'<p class="muted">从下一步、缺少材料或受阻原因开始问。</p>';
    paintStepReview();
    if(typeof window!=='undefined')window.AgentContextUI?.materialControls?.(context());
  }
  function checkedProposal(value){
    const row=selectedCase();
    if(!value||value.domain!==domain||value.payload?.case_id!==row?.id||typeof value.id!=='string'||
      !Number.isInteger(value.version)||!['pending_approval','approved','executed','cancelled'].includes(value.status)||
      ['case_title','step_title','instructions','model_reason'].some(k=>typeof value[k]!=='string')||
      ['can_approve','can_execute','can_cancel','needs_recheck'].some(k=>typeof value[k]!=='boolean')||
      value.owner_facts&&(!Array.isArray(value.owner_facts.evidence)||typeof value.owner_facts.note!=='string'||value.owner_facts.evidence.some(e=>typeof e.description!=='string')))
      throw new Error('未收到完整办理建议，请刷新对话后核对。');
    return value;
  }
  function statusLabel(p){return {pending_approval:'待你核对与批准',approved:'已批准，尚未核对办理结果',executed:'这一步的结果已保存',cancelled:'建议已撤销'}[p.status];}
  function paintStepReview(){
    const target=q('#harness-step-review');if(!target)return;
    q('#harness-step-section').hidden=!proposal&&!proposals.length;
    q('#harness-step-choice').disabled=deciding||busy||!proposals.length;
    q('#harness-step-choice').innerHTML=proposals.length?proposals.map(p=>`<option value="${esc(p.id)}" ${p.id===proposal?.id?'selected':''}>${esc(p.step_title)} · ${statusLabel(p)}</option>`).join(''):'<option value="">还没有办理建议</option>';
    if(!proposal){target.innerHTML='<p class="small muted">助手提出明确步骤后，点击“准备这一步的办理建议”，再填写你实际核对的依据。批准和办理分别确认。</p>';return;}
    const p=proposal,d=ownerDrafts.get(p.id)||{note:'',evidence:'',confirmed:false},locked=busy||deciding;
    const changed=p.needs_recheck&&p.status!=='executed'&&p.status!=='cancelled'&&!p.can_execute;
    target.innerHTML=`<div class="harness-step-heading"><h3>${esc(p.step_title)}</h3><span class="harness-step-state">${statusLabel(p)}</span></div>
      <p class="small muted">办理事项：${esc(p.case_title)}</p><p>${esc(p.instructions)}</p>
      <div class="harness-step-reason"><strong>AI 提议理由，不是已办事实</strong><p>${esc(p.model_reason)}</p></div>
      ${changed?'<p class="harness-recheck">事项或关联依据已有变化，请重新提问后准备新建议。</p>':''}
      ${p.status==='pending_approval'?`<form id="harness-step-approve-form"><h4>本人已实际核对的结果</h4>
        <label>核对结果说明<textarea id="harness-owner-note" minlength="2" maxlength="1000" required ${locked?'disabled':''}>${esc(d.note)}</textarea></label>
        <label>实际核对依据<textarea id="harness-owner-evidence" minlength="2" maxlength="2000" required ${locked?'disabled':''}>${esc(d.evidence)}</textarea></label>
        <label class="check"><input id="harness-step-confirm" type="checkbox" required ${d.confirmed?'checked':''} ${locked?'disabled':''}>我已对照这件事的实际资料核对，同意只办理上面这一步。</label>
        <p class="small muted">批准只保存你的核对依据，不立即办理，也不代表付款、签署或线下交接已完成。</p>
        <div class="actions"><button class="primary" ${locked||!p.can_approve?'disabled':''}>保存依据并批准</button></div></form>`:''}
      ${p.owner_facts?`<div class="harness-owner-facts"><h4>本人已批准的核对依据</h4><p>${esc(p.owner_facts.note)}</p>${p.owner_facts.evidence.map(e=>`<p>${esc(e.description)}</p>`).join('')}</div>`:''}
      ${p.status==='approved'?`<p>${p.can_cancel?'批准已保存。确认办理后，会保存本步骤的结果及关联台账变更。':'办理结果可能已保存，请继续核对原建议，不要重复准备相同建议。'}</p><div class="actions"><button type="button" class="primary" data-harness="step-execute" ${locked||!p.can_execute?'disabled':''}>${p.can_cancel?'确认办理这一步':'继续核对办理结果'}</button></div>`:''}
      ${p.status==='executed'?'<p>原建议的办理回执已保留。当前事项的后续步骤请到流程办理页核对。</p>':''}
      ${p.status==='cancelled'?'<p>这条建议不再办理。撤销建议不会撤回其他地方已经登记或线下完成的业务。</p>':''}
      <div class="actions harness-step-links"><button type="button" data-harness="step-view">查看当前事项</button>${p.can_cancel?`<button type="button" data-harness="step-cancel" ${locked?'disabled':''}>撤销未办建议</button>`:''}</div>`;
  }
  async function loadProposals(ticket,preferred=''){
    const row=selectedCase(),d=domain;if(!row)return;
    const items=await call(stepBase()+'?case_id='+encodeURIComponent(row.id));
    if(!visible()||epoch!==ticket||domain!==d)return;
    if(!Array.isArray(items))throw new Error('未收到完整办理建议，请刷新对话后核对。');
    proposals=items.map(checkedProposal);proposal=proposals.find(p=>p.id===preferred)||proposals.find(p=>['pending_approval','approved'].includes(p.status))||proposals[0]||null;
    paintStepReview();
  }
  async function prepareStep(index){
    if(!conversation?.active||busy||deciding)return;
    const session=conversation,ticket=epoch;deciding=true;paint();tell('正在准备这一步的办理建议。');
    try{
      const result=await call(base()+'/'+session.id+'/step-proposals',{version:session.version,turn:index,confirmed:true,synthetic:!realData},'prepare');
      if(!visible()||epoch!==ticket)return;
      checkedProposal(result);await loadProposals(ticket,result.id);tell('建议已准备好，请填写你实际核对的结果与依据。');
    }catch(error){if(visible()&&epoch===ticket)tell(error.message,true);}
    finally{if(epoch===ticket){deciding=false;paint();q('#harness-owner-note')?.focus();}}
  }
  async function stepDecision(action){
    if(!proposal||deciding||busy)return;
    const selected=proposal,ticket=epoch,d=ownerDrafts.get(selected.id)||{};
    const body={version:selected.version,confirmed:true,synthetic:!realData};
    if(action==='approve'){
      if(!d.confirmed||d.note?.trim().length<2||d.evidence?.trim().length<2)return;
      body.note=d.note;body.evidence=[{kind:'manual',description:d.evidence}];
    }
    deciding=true;paint();tell(action==='execute'?'正在核对并保存这一步的结果。':'正在保存你的决定。');
    try{
      const result=await call(stepBase()+'/'+selected.id+'/'+action,body,action);
      if(!visible()||epoch!==ticket)return;
      proposal=checkedProposal(result);const index=proposals.findIndex(p=>p.id===proposal.id);if(index>=0)proposals[index]=proposal;
      tell(action==='approve'?'依据与批准已保存，尚未办理。请再次确认是否办理这一步。':action==='execute'?'这一步的结果已保存，请查看当前事项。':'建议已撤销，不会通过这条建议办理。');
    }catch(error){if(visible()&&epoch===ticket)tell(error.message,true);}
    finally{if(epoch===ticket){deciding=false;paint();}}
  }
  async function loadHistory(preferred=''){
    const row=selectedCase(),ticket=++epoch,d=domain;
    const preferredProposal=proposal?.id||'';
    conversation=null;history=[];proposals=[];proposal=null;turnKey='';questionAtKey='';q('#harness-consent').checked=false;
    if(q('#harness-cloud-consent'))q('#harness-cloud-consent').checked=false;
    if(!row){q('#harness-history').innerHTML='<option value="">开始新对话</option>';paint();return;}
    const items=await call(base()+'?case_id='+encodeURIComponent(row.id));
    if(!visible()||epoch!==ticket||domain!==d)return;
    history=items;q('#harness-history').innerHTML='<option value="">开始新对话</option>'+items.map(item=>
      `<option value="${esc(item.id)}">${esc(item.turns[0]?.question.slice(0,50)||'尚未提问的对话')} · ${item.turns.length} 轮</option>`).join('');
    conversation=items.find(item=>item.id===preferred)||null;q('#harness-history').value=conversation?.id||'';paint();
    await loadProposals(ticket,preferredProposal);
  }
  async function loadCases(){
    const ticket=++epoch,d=domain;
    loading=true;selectedId='';cases=[];conversation=null;history=[];proposals=[];proposal=null;turnKey='';questionAtKey='';clearConsent();
    q('#harness-question').value='';q('#harness-case').innerHTML='<option value="">正在加载事项…</option>';paint();
    let rows;
    try{rows=await call(`/api/agents/${encodeURIComponent(d)}/workflow-cases`);}
    catch(error){if(visible()&&epoch===ticket&&domain===d){loading=false;paint();tell(error.message,true);}throw error;}
    if(!visible()||epoch!==ticket||domain!==d)return false;
    if(!Array.isArray(rows)){loading=false;paint();throw new Error('事项列表未能载入，请刷新对话后重试。');}
    cases=rows;casesRevision++;q('#harness-case').innerHTML='<option value="">请选择办理事项</option>'+rows.map(row=>`<option value="${esc(row.id)}">${esc(row.title)}</option>`).join('');
    loading=false;conversation=null;history=[];proposals=[];proposal=null;q('#harness-history').innerHTML='<option value="">开始新对话</option>';paint();
    if(configured)tell(rows.length?'可以选择已有事项继续核对，也可以在上方提出另一件事。':'该职能还没有办理事项，可以在上方描述需求并准备办理。');
    await changed();return true;
  }
  async function selectDomain(next){
    if(!domains.includes(next))return false;
    if(next===domain){paint();return true;}
    if(contextTask){paint();tell('正在准备或核对办理记录，请稍后再切换。',true);return false;}
    if(conversation?.active||busy||deciding){paint();tell('请先结束当前对话，再切换职能或办理事项。',true);return false;}
    rememberQuestion();domain=next;caseLoad=loadCases();return caseLoad;
  }
  async function selectCase(id){
    if(id===selectedId&&conversation?.active){paint();return true;}
    if(contextTask){paint();tell('正在准备或核对办理记录，请稍后再切换。',true);return false;}
    if(conversation?.active||busy||deciding){paint();tell('请先结束当前对话，再切换职能或办理事项。',true);return false;}
    if(loading||id&&!cases.some(row=>row.id===id)){paint();tell('没有找到这条事项，请刷新对话后重新选择。',true);return false;}
    rememberQuestion();selectedId=id;q('#harness-case').value=id;
    q('#harness-question').value=questionDrafts.get(domain+':'+id)||'';
    const pending=loadHistory(),ticket=epoch;await pending;
    if(!visible()||epoch!==ticket||selectedId!==id)return false;
    tell(id?(configured?(cloudMode&&cloudDomains.includes(domain)?'已选中这件事。请分别确认读取和云端处理许可，再开始对话。':'已选中这件事。请确认读取许可，再开始对话。'):'已选中这件事；当前按本机规则核对，不会调用模型。'):'尚未选中事项，可以在上方描述新的需求。');
    await changed();return true;
  }
  function lockContext(){
    if(!visible()||contextTask||busy||deciding||loading||conversation?.active)return null;
    contextTask={id:crypto.randomUUID()};paint();return contextTask;
  }
  function unlockContext(token){if(token&&token===contextTask){contextTask=null;paint();}}
  function setQuestionDraft(id,text){
    if(!visible()||id!==selectedId||conversation?.active||typeof text!=='string'||text.length>2000)return false;
    questionDrafts.set(domain+':'+id,text);q('#harness-question').value=text;return true;
  }
  async function adoptCase(id,text=''){
    if(!visible()||contextTask||busy||deciding||loading||conversation?.active||typeof id!=='string')return false;
    const d=domain,pending=loadCases(),ticket=epoch;caseLoad=pending;
    if(!await pending||!visible()||domain!==d||epoch!==ticket)return false;
    if(!cases.some(row=>row.id===id)){tell('新事项尚未载入，请刷新后从事项列表重新选择。',true);return false;}
    const selected=await selectCase(id);
    if(selected&&text)setQuestionDraft(id,text);
    return selected;
  }
  async function prepareMaterials(){
    const row=selectedCase();
    if(!visible()||!row||loading||busy||deciding||contextTask||conversation?.active_elsewhere)return null;
    const d=domain,id=row.id,ticket=epoch,panel=document.querySelector('#harness-panel');
    const lock={id:crypto.randomUUID()};contextTask=lock;paint();
    const owned=()=>visible()&&epoch===ticket&&domain===d&&selectedId===id&&document.querySelector('#harness-panel')===panel;
    try{
      if(conversation&&(conversation.domain!==d||conversation.case?.id!==id))throw new Error('Conversation owner changed');
      if(conversation?.active){
        const previous=conversation,path=base()+'/'+previous.id;
        // A lost close response is resolved by reading, never by repeating a write.
        try{await call(path+'/close',{});}catch{}
        if(!owned())return null;
        const closed=await call(path);
        if(!owned())return null;
        if(!closed||closed.id!==previous.id||closed.domain!==d||closed.case?.id!==id||closed.read_only!==true||
           closed.active!==false||closed.busy!==false||closed.active_elsewhere!==false||!Number.isInteger(closed.version)||closed.version<previous.version)
          throw new Error('Close not verified');
        conversation=closed;turnKey='';questionAtKey='';clearConsent();
      }
      if(!owned())return null;
      return {reference:{domain:d,case_id:id,...(conversation?{conversation_id:conversation.id,conversation_kind:'harness'}:{})},
        draft:q('#harness-question').value};
    }catch{if(owned())tell('对话状态尚未确认，请先刷新并核对是否已结束，再打开材料。',true);return null;}
    finally{if(contextTask===lock){contextTask=null;if(visible()){clearConsent();paint();}}}
  }
  async function restoreMaterialCase(next,id,conversationId=''){
    if(!visible()||!domains.includes(next)||busy||deciding||contextTask||conversation?.active)return null;
    const panel=document.querySelector('#harness-panel');
    const owned=()=>visible()&&document.querySelector('#harness-panel')===panel&&domain===next;
    if(next!==domain){if(!await selectDomain(next))return null;}
    else if(loading&&caseLoad)await caseLoad;
    if(!owned()||loading||busy||deciding||contextTask||conversation?.active)return null;
    if(!await selectCase(id)||!owned()||selectedId!==id)return null;
    let restored=!conversationId;
    if(conversationId){
      const saved=history.find(item=>item.id===conversationId&&item.domain===next&&item.case?.id===id);
      if(saved&&saved.read_only===true&&saved.active===false&&saved.active_elsewhere===false&&Number.isInteger(saved.version)&&saved.version>=1){conversation=saved;restored=true;}
      else{conversation=null;tell('这件事已打开，但上次对话暂不能继续。请核对历史记录后重新选择。',true);}
    }
    clearConsent();turnKey='';questionAtKey='';paint();
    return {case_restored:true,conversation_restored:restored};
  }
  function render(options={}){
    leave();
    if(domains.includes(options.domain))domain=options.domain;
    contextChanged=typeof options.onContextChange==='function'?options.onContextChange:null;
    epoch++;busy=false;conversation=null;cases=[];history=[];
    const panel=document.createElement('section');panel.id='harness-panel';panel.className='panel harness-panel';
    panel.innerHTML=`<div class="panel-heading"><h2>围绕一件事，继续问</h2><span class="small muted">对话答复不代替业务确认</span></div>
      <p class="small muted">选中事项后，助手只核对这一件事的步骤和缺件，不读取原件、不自行办理。明确步骤建议须由你填写实际依据、批准，再单独确认办理。提问和答复按职能保存在中心主机。</p>
      <div class="field-grid"><label>职能<select id="harness-domain">${['finance','legal','people','admin'].map(d=>`<option value="${d}" ${domain===d?'selected':''}>${{finance:'财务',legal:'法务',people:'人力',admin:'行政'}[d]}</option>`).join('')}</select></label>
        <label class="span-all">办理事项<select id="harness-case"><option value="">正在加载事项…</option></select></label><label id="harness-history-choice" class="span-all" hidden>这件事的对话<select id="harness-history"><option value="">开始新对话</option></select></label></div>
      <form id="harness-start-form"><label class="check"><input id="harness-consent" type="checkbox" required>我确认让助手读取选中事项的核对信息；不填写密码或粘贴原件。</label>
        <label id="harness-cloud-choice" class="check" hidden><input id="harness-cloud-consent" type="checkbox" disabled>允许本条对话的问题和选中事项的核对摘要发送至硅基流动；不发送原件或其他事项。</label>
        <div class="actions"><button id="harness-start" class="primary" disabled>确认并开始对话</button><button type="button" id="harness-refresh" data-harness="refresh">刷新对话</button><button type="button" data-page="workflows">去流程办理</button></div></form>
      <p id="harness-message" class="harness-message" role="status" aria-live="polite">正在检查对话助手…</p>
      <div class="harness-bound-case"><strong id="harness-selected">先选择一条办理事项</strong><p id="harness-activity" class="small muted"></p></div>
      <div id="harness-turns" class="harness-turns" aria-label="对话记录"></div>
      <section id="harness-step-section" class="harness-step-section" aria-labelledby="harness-step-title" hidden><h3 id="harness-step-title">由本人核对后办理</h3>
        <label>这件事的办理建议<select id="harness-step-choice" disabled><option value="">还没有办理建议</option></select></label>
        <div id="harness-step-review"></div></section>
      <form id="harness-turn-form"><label>继续问什么？<textarea id="harness-question" name="question" minlength="2" maxlength="2000" placeholder="例如：这件事接下来要核对什么？" required disabled></textarea></label>
        <div class="actions"><button id="harness-send" class="primary" disabled>发送问题</button><button type="button" id="harness-stop" data-harness="stop" disabled>停止答复</button><button type="button" id="harness-close" data-harness="close" disabled>结束对话</button></div></form>
      <p class="small muted harness-boundary">读取许可持续五分钟。结束、退出登录或离开本页后停止读取，历史仍保留；事项变化后，旧答复会提示重新核对。</p>`;
    if(options.container)options.container.append(panel);else document.querySelector('#content').prepend(panel);
    if(options.boundDomain)q('#harness-domain').closest('label').classList.add('agent-bound-domain');
    call('/api/agents/harness/status').then(info=>{if(!visible()||document.querySelector('#harness-panel')!==panel)return;configured=info.configured;
      cloudMode=info.requires_cloud_consent===true;cloudDomains=Array.isArray(info.allowed_cloud_domains)?info.allowed_cloud_domains:[];
      tell(info.configured?(cloudMode?'已配置硅基流动。请选择事项，并确认本条对话可以使用云端助手。':'选择事项并确认后，就可以开始提问。'):'对话助手尚未配置。你仍可按已保存记录核对，或到流程页办理。');paint();if(window.AgentRequestUI)window.AgentRequestUI.onContext(context());}).catch(error=>{if(visible()&&document.querySelector('#harness-panel')===panel)tell(error.message,true);});
    caseLoad=loadCases();caseLoad.catch(error=>tell(error.message,true));paint();
  }
  async function start(){
    const row=selectedCase();if(!row||busy||contextTask||loading||conversation?.active||!q('#harness-consent').checked)return;
    if(cloudMode&&(!cloudDomains.includes(domain)||q('#harness-cloud-consent')?.checked!==true))return;
    busy=true;paint();const ticket=epoch;
    try{
      const current=await call(`/api/workflows/${domain}/cases/${row.id}`);
      const body={case_version:current.version,confirmed:true,synthetic:!realData,key:crypto.randomUUID()};
      if(cloudMode)body.allow_cloud=true;
      const result=conversation?await call(base()+'/'+conversation.id+'/resume',{...body,version:conversation.version}):
        await call(base(),{...body,case_id:row.id});
      if(visible()&&epoch===ticket){conversation=result;tell('对话已开启，请填写问题。');q('#harness-question').disabled=false;q('#harness-question').focus();}
      else{await call(`/api/agents/${result.domain}/harness-conversations/${result.id}/close`,{});}
    }catch(error){tell(error.message,true);}finally{if(epoch===ticket){busy=false;paint();}}
  }
  async function send(){
    if(!conversation?.active||busy||deciding)return;
    const text=q('#harness-question').value;if(text.trim().length<2)return;
    if(!turnKey||questionAtKey!==text){turnKey=crypto.randomUUID();questionAtKey=text;}
    const ticket=epoch,id=conversation.id,path=base()+'/'+id;busy=true;paint();tell('问题已送出，正在核对当前事项。');
    try{
      const result=await call(path+'/turns',{version:conversation.version,key:turnKey,question:text,synthetic:!realData});
      if(!visible()||ticket!==epoch)return;
      conversation=result;turnKey='';questionAtKey='';q('#harness-question').value='';questionDrafts.delete(domain+':'+selectedId);
      tell(result.turns.at(-1)?.status==='cancelled'?'本轮答复已停止，记录已保留。':'答复已保存，请按当前事项核对。');
    }catch(error){
      if(visible()&&ticket===epoch){
        tell(error.message,true);
        let current=null;try{current=await call(path);}catch{}
        if(visible()&&ticket===epoch){conversation=current;if(!current?.active)q('#harness-consent').checked=false;}
      }
    }finally{if(ticket===epoch){busy=false;paint();}}
  }
  async function control(action){
    if(!conversation?.active)return;
    const path=base()+'/'+conversation.id,ticket=epoch;
    q(action==='stop'?'#harness-stop':'#harness-close').disabled=true;
    try{
      await call(path+'/'+(action==='stop'?'cancel':'close'),{});
      if(!visible()||ticket!==epoch)return;
      if(action==='close'){epoch++;busy=false;conversation=await call(path);q('#harness-consent').checked=false;
        if(q('#harness-cloud-consent'))q('#harness-cloud-consent').checked=false;turnKey='';}
      tell(action==='stop'?'已请求停止，等待本轮结束。':'对话已结束，读取许可已撤销，历史仍保留。');paint();
    }catch(error){tell(error.message,true);paint();}
  }
  function reset(){epoch++;conversation=null;busy=false;turnKey='';questionAtKey='';configured=false;cloudMode=false;cloudDomains=[];proposals=[];proposal=null;deciding=false;ownerDrafts.clear();questionDrafts.clear();selectedId='';loading=false;contextChanged=null;contextTask=null;caseLoad=null;}
  function leave(){
    const old=conversation,d=domain;reset();
    if(old?.active&&state.csrf)call(`/api/agents/${d}/harness-conversations/${old.id}/close`,{}).catch(()=>{});
  }
  document.addEventListener('submit',event=>{
    if(!event.target.id.startsWith('harness-'))return;event.preventDefault();event.stopImmediatePropagation();
    if(event.target.id==='harness-start-form')void start();else if(event.target.id==='harness-turn-form')void send();
    else if(event.target.id==='harness-step-approve-form')void stepDecision('approve');
  },true);
  document.addEventListener('click',event=>{
    const button=event.target.closest('#harness-panel [data-harness]');if(!button)return;
    event.stopImmediatePropagation();
    if(button.dataset.harness==='refresh'){
      const previous=conversation?.id||'';const reload=selectedCase()?loadHistory(previous).then(changed):loadCases();
      reload.then(()=>tell('对话已刷新，请核对所选事项。')).catch(error=>tell(error.message,true));
    }else if(button.dataset.harness==='propose')void prepareStep(Number(button.dataset.turn));
    else if(button.dataset.harness==='step-execute')void stepDecision('execute');
    else if(button.dataset.harness==='step-cancel')void stepDecision('cancel');
    else if(button.dataset.harness==='step-view'){
      if(proposal)void WorkflowUI.openFromReminder(domain,proposal.payload.case_id).catch(()=>tell('未能打开事项，请到流程办理页重新选择。',true));
    }else void control(button.dataset.harness);
  },true);
  document.addEventListener('change',event=>{
    if(event.target.id==='harness-domain')selectDomain(event.target.value).catch(error=>tell(error.message,true));
    else if(event.target.id==='harness-case')selectCase(event.target.value).catch(error=>tell(error.message,true));
    else if(event.target.id==='harness-history'){conversation=history.find(item=>item.id===event.target.value)||null;q('#harness-consent').checked=false;
      if(q('#harness-cloud-consent'))q('#harness-cloud-consent').checked=false;turnKey='';paint();}
    else if(event.target.id==='harness-consent'||event.target.id==='harness-cloud-consent')paint();
    else if(event.target.id==='harness-step-choice'){proposal=proposals.find(p=>p.id===event.target.value)||null;paintStepReview();}
  });
  document.addEventListener('input',event=>{
    if(event.target.id==='harness-question'&&visible()&&q('#harness-question')===event.target)rememberQuestion();
    if(!proposal||!['harness-owner-note','harness-owner-evidence','harness-step-confirm'].includes(event.target.id))return;
    ownerDrafts.set(proposal.id,{note:q('#harness-owner-note').value,evidence:q('#harness-owner-evidence').value,confirmed:q('#harness-step-confirm').checked});
  });
  return {render,leave,reset,context,selectDomain,selectCase,lockContext,unlockContext,adoptCase,setQuestionDraft,prepareMaterials,restoreMaterialCase};
})();
