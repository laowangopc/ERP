'use strict';
const MeetingUI=(()=>{
  let row=null,originals=[],generation=0,pendingDraft=null,workflowOrigin=null;
  const base=()=>'/api/admin/meetings/'+encodeURIComponent(row.id);
  const evidenceMode=()=>row?.data.meeting_evidence_schema===1;
  const button=(action,label,id='',cls='')=>'<button type="button" data-meet-action="'+esc(action)+'" data-decision-id="'+esc(id)+'" class="'+esc(cls)+'">'+esc(label)+'</button>';
  const field=(label,name,value='',type='text',attrs='')=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+attrs+' required></label>';
  const listed=()=>state.records.admin.filter(item=>item.kind==='meeting'&&item.data.meeting_schema===1);
  const phase={draft:'待确认纪要',confirmed:'决议跟进中',archived:'已归档'};
  const names={created:'建立会议','minutes-confirmed':'确认纪要','minutes-revised':'更正纪要','decision-added':'新增决议','progress-recorded':'登记进展','decision-accepted':'验收决议','decision-reopened':'重新打开决议','attendee-roster-recorded':'登记参会人','attendee-response-recorded':'登记参会人回复',archived:'归档会议'};
  const at=value=>esc(new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}));
  const decision=id=>row.data.decisions.find(item=>item.id===id);
  const context=entry=>entry.evidence_round?'纪要第 '+entry.minutes_revision+' 版 / 第 '+entry.evidence_round+' 轮 · ':'';
  const currentProgress=item=>item.progress.filter(entry=>!evidenceMode()||entry.evidence_round===item.evidence_round&&entry.minutes_revision===row.data.minutes?.revision);
  const latestAttendeeResponse=(data,id)=>[...(data.attendee_responses||[])].reverse().find(item=>item.attendee_id===id);
  function attendeePanel(data){
    if(!evidenceMode()||data.status==='draft')return '';
    if(data.meeting_acknowledgement_schema!==1)return '<section class="note-block section-gap"><h3>参会人核对</h3><p>可登记参会人并逐位记录对本版纪要的回复。这里不代表电子签名、身份认证或送达证明。</p><div class="actions">'+button('attendees','登记参会人')+'</div></section>';
    const revision=data.minutes?.revision,items=(data.attendees||[]).map(person=>{
      const latest=latestAttendeeResponse(data,person.id),current=latest?.minutes_revision===revision?latest:null;
      const status=current?.outcome==='acknowledged'?'已回复':current?.outcome==='correction_requested'?'提出更正':'待回复';
      return '<div class="record meeting-record"><div class="record-main"><p class="record-title">'+esc(person.name)+'</p><p class="small '+(status==='已回复'?'muted':'meeting-attention')+'">'+status+(current?' · 纪要第 '+current.minutes_revision+' 版 · '+at(current.at):'')+'</p>'+(current?.note?'<p class="small">'+esc(current.note)+'</p>':'')+'</div>'+button('attendee-response',current?'更新本版回复':'登记回复',person.id)+'</div>';
    }).join('');
    const acknowledged=(data.attendees||[]).filter(person=>latestAttendeeResponse(data,person.id)?.minutes_revision===revision&&latestAttendeeResponse(data,person.id)?.outcome==='acknowledged').length;
    return '<section class="section-gap"><div class="panel-heading"><h3>参会人核对</h3><span class="small muted">'+acknowledged+'/'+(data.attendees||[]).length+' 已回复</span></div><p class="small muted">逐位记录本人提供的实际回复和依据。纪要更正后，所有人都要重新核对；这里不代表电子签名、身份认证或送达证明。</p>'+items+'</section>';
  }
  function fail(error){notice(error.message,true);if($('#detail').open)$('#detail').scrollTop=0;else if(!$('#login').hidden)$('#login-error').textContent=error.message;}
  function clearError(message){$('#dialog-error').textContent='';notice(message);}
  function nextStep(data){
    if(data.status==='draft')return evidenceMode()?'先保存纪要原件，再对照原件确认纪要。':'这是旧文本会议，请按原有口径核对纪要。';
    if(data.status==='archived')return '会议已归档。发现问题时请明确重新打开相关决议，旧纪要和验收记录仍会保留。';
    if(!data.decisions.length)return '纪要已确认，请拆分负责人、期限和验收标准明确的逐项决议。';
    if(data.decisions.every(item=>item.status==='accepted'))return data.meeting_acknowledgement_schema===1?'决议均已验收，请完成参会人对本版纪要的回复后再确认归档。':'决议均已逐项验收，请核对记录后确认归档。';
    return evidenceMode()?'逐项登记本轮实际进展，再对照结果原件验收；上一轮进展不算本轮完成。':'按原有文字流程逐项跟进并核对结果；本记录不声称已核对原件。';
  }
  function list(){
    pendingDraft=null;
    workflowOrigin=null;
    ++generation;
    const records=listed().map(item=>'<div class="record meeting-record"><div class="record-main"><p class="record-title">'+esc(item.data.title)+'</p><div class="record-meta"><span class="status">'+esc(phase[item.data.status]||'待核对')+'</span><span>'+esc(item.data.code)+'</span><span>'+esc(item.data.held_on)+'</span><span>'+item.data.decisions.length+' 项决议</span>'+(item.data.meeting_evidence_schema!==1?'<span>旧文本记录</span>':'')+'</div></div><button data-meet-open="'+esc(item.id)+'">查看办理</button></div>').join('');
    openDialog('会议决议','<p>纪要确认后逐项跟进，结果核对后才归档。更正和重开不会抹去旧记录。</p><div class="actions">'+button('create','记录会议','','primary')+'</div><div class="section-gap">'+(records||'<p class="muted">还没有会议记录。记录会议后，先核对纪要原件。</p>')+'</div><p class="small muted">旧版会议申请仍在行政事项台账；旧文本会议不会自动补造附件、版次或签收。</p>');
  }
  function create(){
    pendingDraft=null;
    ++generation;
    openDialog('记录会议','<form id="meet-create"><div class="field-grid">'+field('会议编号','code','','text',realData?'placeholder="M001" pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){0,39}"':'placeholder="TEST-M001" pattern="TEST-(?:[A-Za-z0-9]|-){1,30}"')+field('会议名称','title','','text','minlength="2" maxlength="120"')+field('会议日期','held_on',today(),'date')+field('主持人','chair','','text','minlength="2" maxlength="80"')+'<label class="span-all">会议议题<textarea name="agenda" minlength="2" maxlength="2000" required></textarea></label></div><p class="small muted">保存后请上传本会议原件，再核对纪要。这里不替你作出决议，也不把系统记录当作参会人签收。</p>'+testCheck+'<div class="form-footer"><button class="primary">保存会议</button>'+button('list','返回列表')+'</div></form>');
  }
  function sourceLinks(snapshot){
    return (snapshot?.originals||[]).map(item=>'<div class="meeting-source"><span>'+esc(item.filename)+'</span>'+button('original','下载核对原件',item.id)+'</div>').join('');
  }
  function history(entries){
    return '<ol class="wf-history">'+entries.map(entry=>'<li>'+esc(names[entry.action]||'办理已更新')+'<small>'+esc(context(entry))+esc(entry.actor)+' · '+at(entry.at)+'</small>'+(entry.result?'<p>'+esc(entry.result)+' · '+esc(entry.evidence_reference)+'</p>'+sourceLinks(entry.evidence):entry.reason?'<p>'+esc(entry.reason)+'</p>':entry.note?'<p>'+esc(entry.note)+'</p>':'')+'</li>').join('')+'</ol>';
  }
  function decisions(){
    return row.data.decisions.map(item=>{
      const progress=currentProgress(item);
      const updates=item.progress.length?'<details><summary>查看全部进展（'+item.progress.length+'）</summary><ol class="wf-history">'+item.progress.map(entry=>'<li>'+esc(entry.text)+'<small>'+esc(context(entry))+esc(entry.actor)+' · '+at(entry.at)+'</small></li>').join('')+'</ol></details>':'';
      const receipt=item.accepted?'<div class="note-block section-gap"><p>验收结果：'+esc(item.accepted.result)+'</p><p>核对依据：'+esc(item.accepted.evidence_reference)+'</p><p class="small">确认人：'+esc(item.accepted.actor)+'</p>'+sourceLinks(item.accepted.evidence)+'</div>':'';
      const controls=item.status==='open'?button('progress','登记本轮进展',item.id)+(progress.length?button('accept','核对并验收',item.id):''):button('reopen','重新打开',item.id);
      return '<article class="record meeting-record"><div class="record-main"><p class="record-title">'+esc(item.title)+'</p><p class="small muted">负责人：'+esc(item.owner)+' · 截止：'+esc(item.due)+' · '+(item.status==='accepted'?'已验收':'待跟进')+(evidenceMode()?' · '+esc(context(item).slice(0,-3)):'')+'</p><p>验收标准：'+esc(item.acceptance_criteria)+'</p><p class="small '+(progress.length?'muted':'meeting-attention')+'">'+(progress.length?'本轮已登记 '+progress.length+' 次进展。':'先登记本轮实际进展，旧进展不能替代本轮办理。')+'</p>'+updates+receipt+'<details class="section-gap"><summary>查看决议办理历史（'+item.history.length+'）</summary>'+history(item.history)+'</details></div><div class="actions">'+controls+'</div></article>';
    }).join('')||'<p class="muted">还没有拆分决议。请把需要落实的事逐项列出。</p>';
  }
  async function open(id,origin=undefined){
    const current=++generation;
    try{
      const saved=await api('/api/admin/meetings/'+encodeURIComponent(id));
      const files=saved.data.meeting_evidence_schema===1?await api('/api/admin/meetings/'+encodeURIComponent(id)+'/originals'):[];
      if(current!==generation)return false;
      if(origin!==undefined)workflowOrigin=origin;else if(row?.id!==saved.id)workflowOrigin=null;
      row=saved;originals=files;const data=row.data,modern=evidenceMode();
      const attendeeControl=modern&&data.status==='confirmed'?button('attendees',data.meeting_acknowledgement_schema===1?'查看参会签收':'登记参会人'):'';
      const controls=data.status==='draft'?button('minutes','核对并确认纪要','','primary'):data.status==='confirmed'?button('decision','新增决议')+attendeeControl+(data.decisions.length&&data.decisions.every(item=>item.status==='accepted')?button('archive','确认归档','','primary'):''):'';
      const revisions=modern&&(data.minutes_history||[]).length?'<details class="section-gap"><summary>查看纪要全部版本（'+data.minutes_history.length+'）</summary>'+data.minutes_history.map(item=>'<section class="meeting-revision"><h4>纪要第 '+item.revision+' 版</h4><p class="meeting-text">'+esc(item.text)+'</p><p class="small muted">'+esc(item.confirmed_by)+' · '+at(item.confirmed_at)+' · '+esc(item.note)+'</p>'+sourceLinks(item.evidence)+'</section>').join('')+'</details>':'';
      const fileList=modern?'<section class="section-gap"><h3>本会议原件</h3><p class="small muted">纪要与结果凭据分别保存，不上传云模型。下载不核验文件真伪、批准权限或线下结果。</p>'+ (originals.map(item=>'<div class="record meeting-record"><div class="record-main"><p class="record-title">'+esc(item.filename||'原件待核对')+'</p>'+(item.error?'<p class="meeting-attention">该原件暂不能核对，请保留记录并检查实际文件。</p>':'<p class="small muted">'+esc(item.reason)+' · '+at(item.at)+'</p>')+'</div>'+(!item.error?button('original','下载原件',item.id):'')+'</div>').join('')||'<p class="muted">尚未保存原件，请先上传本会议实际资料。</p>')+'</section>':'';
      const archive=modern&&data.status==='archived'?'<section class="meeting-package section-gap"><h3>会议材料包</h3><p>包含本会议当前与历史纪要、逐轮进展和验收、原件、已有站内提醒及直接相关记录；不是公司完整审计档案。</p><p class="small muted">提醒是已有的站内快照，不代表送达、签收或业务完成。下载后如会议更正，请重新核对并下载。</p>'+button('package','下载会议材料 ZIP','','primary')+'</section>':'';
      openDialog(data.title,'<section class="wf-case-intro"><p class="eyebrow">'+esc(phase[data.status]||'待核对')+(modern&&data.minutes?' · 纪要第 '+data.minutes.revision+' 版':'')+'</p><h3>'+esc(data.title)+'</h3><p>'+nextStep(data)+'</p></section>'+(!modern?'<p class="note-block">旧文本会议：保留原办理口径。本记录没有原件核对历史，不能下载新版材料包或自动补造附件。</p>':'')+summary([['会议编号',data.code],['会议日期',data.held_on],['主持人',data.chair],['会议议题',data.agenda]])+'<section class="section-gap"><div class="panel-heading"><h3>会议纪要'+(modern&&data.minutes?' · 第 '+data.minutes.revision+' 版':'')+'</h3>'+(data.status==='confirmed'&&modern?button('revise','更正纪要'):'')+'</div><p class="meeting-text">'+esc(data.minutes?.text||'尚未确认纪要。')+'</p>'+(data.minutes?'<p class="small muted">'+esc(data.minutes.confirmed_by)+' · '+at(data.minutes.confirmed_at)+' · '+esc(data.minutes.note)+'</p>'+sourceLinks(data.minutes.evidence):'')+revisions+'</section><section class="section-gap"><div class="panel-heading"><h3>逐项决议</h3><span class="small muted">'+data.decisions.length+' 项</span></div>'+decisions()+'</section>'+attendeePanel(data)+'<div class="actions section-gap">'+controls+(modern&&data.status!=='archived'?button('upload','上传会议原件'):'')+button('list','返回会议列表')+'</div>'+fileList+archive+'<details class="section-gap"><summary>查看会议办理历史（'+data.history.length+'）</summary>'+history(data.history)+'</details>');
      if(modern)$('#dialog-body').insertAdjacentHTML('beforeend','<section class="note-block section-gap"><h3>会议全过程核对</h3><p>核对流程使用这里的实际记录和原件。这里办理后，请返回流程刷新核对；更正或重开会保留旧记录。</p><div class="actions">'+(workflowOrigin?button('workflow-return','返回流程并刷新','','primary'):'')+button('workflow','查看相关会议流程')+'</div></section>');
      return true;
    }catch(error){if(current===generation)fail(error);return false;}
  }
  function eligible(action,item){
    const files=originals.filter(file=>!file.error);if(action==='minutes')return files;
    const hashes=new Set((row.data.minutes_history||[]).flatMap(version=>version.evidence.originals.map(file=>file.sha256)));
    if(action==='revise'){
      const resultHashes=new Set(row.data.decisions.flatMap(entry=>entry.history.filter(event=>event.action==='decision-accepted').flatMap(event=>event.evidence.originals.map(file=>file.sha256))));
      return files.filter(file=>!hashes.has(file.sha256)&&!resultHashes.has(file.sha256)&&file.at>=row.data.minutes.confirmed_at);
    }
    if(action==='accept'){
      const outcomes=new Set(item.history.filter(event=>event.action==='decision-accepted').flatMap(event=>event.evidence.originals.map(file=>file.sha256)));
      const boundary=[...item.history].reverse().find(event=>['decision-reopened','minutes-revised'].includes(event.action));
      return files.filter(file=>!hashes.has(file.sha256)&&(item.evidence_round===1||!outcomes.has(file.sha256)&&boundary&&file.at>=boundary.at));
    }
    return [];
  }
  function selection(action,item){
    const files=eligible(action,item);
    const help=action==='accept'?'纪要原件不能代替结果；重开后须补充本轮新结果。':action==='revise'?'须上传更正后的新文件，旧文件仍保留。':'文字与原件将一并保留为本版纪要。';
    return '<fieldset class="emp-evidence"><legend>'+(action==='accept'?'本轮结果原件':'本版纪要原件')+'</legend><p class="small muted">请选择已保存的实际文件，最多 16 件。'+help+'</p>'+(files.map(file=>'<label class="check"><input type="checkbox" name="originals" value="'+esc(file.id)+'">'+esc(file.filename)+'</label>').join('')||'<p class="meeting-attention">还没有可选的本轮原件。请先上传实际文件，再回这里核对确认。</p>')+'<div class="actions">'+button('upload','上传会议原件')+'</div></fieldset>';
  }
  function attendeeEligible(){
    const blocked=new Set((row.data.minutes_history||[]).flatMap(version=>version.evidence.originals.map(item=>item.sha256)));
    row.data.decisions.flatMap(item=>item.history).filter(event=>event.action==='decision-accepted')
      .flatMap(event=>event.evidence.originals).forEach(item=>blocked.add(item.sha256));
    (row.data.attendee_responses||[]).flatMap(item=>item.evidence?.originals||[]).forEach(item=>blocked.add(item.sha256));
    return originals.filter(item=>!item.error&&!blocked.has(item.sha256)&&item.at>=row.data.minutes.confirmed_at);
  }
  function attendees(action='attendees',id=''){
    if(action==='attendee-response'){
      const person=(row.data.attendees||[]).find(item=>item.id===id),files=attendeeEligible();
      if(!person){fail(new Error('参会人不存在，请返回会议刷新清单。'));return;}
      openDialog('登记参会人回复','<form id="meet-attendee-response" data-attendee-id="'+esc(id)+'"><p>请记录本人提供的实际回复和依据。这里不代表电子签名、身份认证或送达证明。</p><label>回复结果<select name="outcome"><option value="acknowledged">已核对，无需更正</option><option value="correction_requested">需要更正纪要</option></select></label>'+field('收到日期','received_on',today(),'date')+field('核对依据或记录编号','reference','','text','minlength="2" maxlength="1000"')+'<label>回复说明<textarea name="note" minlength="2" maxlength="2000" required></textarea></label><fieldset class="emp-evidence"><legend>实际回复凭据</legend><p class="small muted">请选择本版纪要确认后保存的实际回复文件，最多 16 件。</p>'+(files.map(file=>'<label class="check"><input type="checkbox" name="originals" value="'+esc(file.id)+'">'+esc(file.filename)+'</label>').join('')||'<p class="meeting-attention">还没有可选凭据。请先上传实际回复文件，再回来登记。</p>')+'</fieldset>'+confirmCheck+'<div class="form-footer"><button class="primary">保存回复</button><button type="button" data-meet-open="'+esc(row.id)+'">返回会议</button></div></form>');
      return;
    }
    if(row.data.meeting_acknowledgement_schema===1){
      const revision=row.data.minutes.revision,items=(row.data.attendees||[]).map(person=>{
        const latest=latestAttendeeResponse(row.data,person.id),current=latest?.minutes_revision===revision?latest:null;
        return '<div class="record meeting-record"><div class="record-main"><p class="record-title">'+esc(person.name)+'</p><p class="small '+(current?.outcome==='acknowledged'?'muted':'meeting-attention')+'">'+(current?.outcome==='acknowledged'?'已回复':current?.outcome==='correction_requested'?'提出更正':'待回复')+'</p></div>'+button('attendee-response',current?'更新本版回复':'登记回复',person.id)+'</div>';
      }).join('');
      openDialog('参会人签收','<p>当前纪要第 '+revision+' 版。请逐位记录回复；更正后需重新核对，记录不代表电子签名或送达证明。</p>'+items+'<div class="form-footer">'+button('upload','上传回复凭据')+button('list','返回会议列表')+'</div>');
      return;
    }
    openDialog('登记参会人','<form id="meet-attendees"><p>每行填写一位实际参会人。姓名会固定在本次会议记录中，不能用后续登记覆盖。</p><label>参会人名单<textarea name="attendees" minlength="2" maxlength="5000" placeholder="张三\n李四" required></textarea></label><label>登记说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>'+confirmCheck+'<div class="form-footer"><button class="primary">保存参会清单</button><button type="button" data-meet-open="'+esc(row.id)+'">返回会议</button></div></form>');
  }
  function form(action,id=''){
    ++generation;const item=decision(id);let content='';
    if(action==='upload'){
      openDialog('上传会议原件','<form id="meet-upload"><p>保存纪要、核对依据或本轮结果。每件不超过 8 MB；只保存在本会议，不发送云模型。</p><label>选择原件<input type="file" name="original" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg" required></label><label>上传说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label><div class="form-footer"><button class="primary">保存会议原件</button><button type="button" data-meet-open="'+esc(row.id)+'">返回会议</button></div></form>');return;
    }
    if(action==='revise'&&row.data.decisions.some(entry=>entry.status==='accepted')){
      openDialog('更正前先核对已验收决议','<p>更正纪要不会自动撤销已验收结果。请先明确重新打开以下决议，再上传更正后的纪要原件。</p>'+row.data.decisions.filter(entry=>entry.status==='accepted').map(entry=>'<div class="record meeting-record"><span class="record-main">'+esc(entry.title)+'</span>'+button('reopen','重新打开',entry.id)+'</div>').join('')+'<button type="button" data-meet-open="'+esc(row.id)+'">返回会议</button>');return;
    }
    if(['minutes','revise'].includes(action))content='<p>'+(action==='revise'?'更正后保留旧纪要和原件；全部未结决议进入新轮，须重新登记进展和核对结果。':'请对照实际会议记录确认纪要，再据此拆分决议。')+'</p><label>确认后的会议纪要<textarea name="minutes" minlength="2" maxlength="20000" required></textarea></label><label>核对说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>'+(evidenceMode()?selection(action):'<p class="note-block">旧文本口径：仅保存文字确认，不声称已核对原件。</p>');
    if(action==='decision')content='<p>一项决议对应一位负责人、一个期限和可核对的验收标准。</p><div class="field-grid">'+field('决议事项','title','','text','minlength="2" maxlength="200"')+field('负责人','owner','','text','minlength="2" maxlength="80"')+field('完成期限','due',today(),'date')+'<label class="span-all">验收标准<textarea name="acceptance_criteria" minlength="2" maxlength="1000" required></textarea></label><label class="span-all">拆分说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label></div>';
    if(action==='progress')content='<p>记录本轮实际发生的进展；尚未完成也可说明当前情况。'+(evidenceMode()?'本次对应纪要第 '+row.data.minutes.revision+' 版 / 决议第 '+item.evidence_round+' 轮。':'')+'</p><label>本次进展<textarea name="update" minlength="2" maxlength="2000" required></textarea></label>';
    if(action==='accept')content='<p>请对照验收标准核对实际结果。本轮进展已登记，仍须核对结果凭据。</p><label>验收结果<textarea name="result" minlength="2" maxlength="2000" required></textarea></label><label>核对依据或记录编号<textarea name="evidence_reference" minlength="2" maxlength="1000" required></textarea></label>'+(evidenceMode()?selection(action,item):'<p class="note-block">旧文本口径：仅保存你登记的依据，不声称已核对结果原件。</p>')+'<p class="small muted">保存人工核对记录，不验证线下事实真伪或批准权限。</p>';
    if(action==='reopen')content='<p class="note-block">重新打开会保留此前验收和归档历史。'+(evidenceMode()?'新一轮须重新登记进展、补充结果原件，不能直接沿用旧结果。':'本记录仍按原有文字口径办理，不自动补造原件或轮次。')+'</p><label>重新打开的原因<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label>';
    if(action==='archive')content='<p>请确认所有决议已逐项验收，并核对纪要和原件。归档不等于参会人已签收；发现问题时可明确重新打开，原记录保留。</p><label>归档说明<textarea name="note" minlength="2" maxlength="500" required></textarea></label>';
    const titles={minutes:'确认会议纪要',revise:'更正会议纪要',decision:'新增决议',progress:'登记本轮进展',accept:'核对并验收决议',reopen:'重新打开决议',archive:'确认会议归档'};
    openDialog(titles[action],'<form id="meet-command" data-action="'+esc(action)+'" data-decision-id="'+esc(id)+'">'+content+confirmCheck+'<div class="form-footer"><button class="primary">确认保存</button><button type="button" data-meet-open="'+esc(row.id)+'">返回会议</button></div></form>');
    if(action==='revise')$('#meet-command [name="minutes"]').value=row.data.minutes.text;
  }
  async function download(action,id){
    const source=originals.find(item=>item.id===id);
    const response=await fetch(base()+(action==='package'?'/archive.zip':'/originals/'+encodeURIComponent(id)),{cache:'no-store'});
    if(response.status===401){showLogin();throw new Error('登录已过期，请重新登录后下载会议材料。');}
    if(!response.ok)throw new Error(action==='package'?'会议材料包暂不能下载。请重新打开会议，核对归档状态、历史纪要和原件后再试。':'原件暂不能下载，请返回会议核对实际文件后再试。');
    const blob=await response.blob(),link=document.createElement('a'),url=URL.createObjectURL(blob);
    link.href=url;link.download=action==='package'?'meeting-'+row.id+'.zip':source?.filename||'meeting-original';
    link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
    clearError(action==='package'?'会议材料包已生成，请保存下载文件并核对范围。':'原件已下载，请对照文件核对。');
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-meet-list],[data-meet-open],[data-meet-action]');if(!target)return;
    target.disabled=true;
    try{
      if(target.hasAttribute('data-meet-list')||target.dataset.meetAction==='list'){await refresh();list();}
      else if(target.hasAttribute('data-meet-open')){pendingDraft=null;await open(target.dataset.meetOpen);}
      else if(target.dataset.meetAction==='create')create();
      else if(target.dataset.meetAction==='workflow-return'&&workflowOrigin){await WorkflowUI.openFromReminder(workflowOrigin.domain,workflowOrigin.id);}
      else if(target.dataset.meetAction==='workflow'){await WorkflowUI.openMeeting(row.id);}
      else if(['original','package'].includes(target.dataset.meetAction))await download(target.dataset.meetAction,target.dataset.decisionId);
      else if(target.dataset.meetAction==='attendees')attendees();
      else if(target.dataset.meetAction==='attendee-response')attendees('attendee-response',target.dataset.decisionId);
      else{
        const current=target.closest('#meet-command');
        if(target.dataset.meetAction==='upload'&&current){
          const fd=new FormData(current);
          pendingDraft={owner:row.id,action:current.dataset.action,id:current.dataset.decisionId,
            fields:[...fd.entries()].filter(([name])=>!['originals','confirmed'].includes(name)),refs:fd.getAll('originals')};
        }else if(target.dataset.meetAction!=='upload')pendingDraft=null;
        form(target.dataset.meetAction,target.dataset.decisionId||'');
      }
    }catch(error){fail(error);}finally{if(target.isConnected)target.disabled=false;}
  });
  for(const type of ['input','change'])document.addEventListener(type,event=>{const form=event.target.closest('form[id^="meet-"]');if(form)delete form._key;});
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['meet-create','meet-command','meet-upload','meet-attendees','meet-attendee-response'].includes(form.id))return;
    event.preventDefault();const submit=event.submitter;if(submit)submit.disabled=true;
    const fd=new FormData(form),fields=Object.fromEntries(fd);form._key ||= crypto.randomUUID();
    try{
      let saved;
      if(form.id==='meet-create')saved=await api('/api/admin/meetings',{...fields,key:form._key,synthetic:realData?false:fd.has('synthetic')});
      else if(form.id==='meet-upload'){
        const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的有效原件。');
        const response=await fetch(base()+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form._key,'X-Record-Version':String(row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('note'))},body:file});
        if(response.status===401){showLogin();throw new Error('登录已过期，请重新登录后保存会议原件。');}
        if(!response.ok)throw new Error('原件尚未保存。请核对文件、容量和会议状态；页面过期时返回会议重新打开后再试。');
        saved=await response.json();
      }else if(form.id==='meet-attendees'){
        const attendees=String(fd.get('attendees')||'').split(/\r?\n/).map(item=>item.trim()).filter(Boolean);
        if(!attendees.length)throw new Error('请至少填写一位实际参会人。');
        saved=await api(base()+'/attendees',{attendees,note:fd.get('note'),key:form._key,version:row.version,confirmed:true});
      }else if(form.id==='meet-attendee-response'){
        const refs=fd.getAll('originals');if(!refs.length||refs.length>16)throw new Error('请至少选择一件实际回复凭据，最多 16 件。');
        saved=await api(base()+'/attendees/'+encodeURIComponent(form.dataset.attendeeId)+'/responses',{
          outcome:fd.get('outcome'),received_on:fd.get('received_on'),reference:fd.get('reference'),note:fd.get('note'),
          minutes_revision:row.data.minutes.revision,originals:refs,key:form._key,version:row.version,confirmed:true,
        });
      }else{
        const action=form.dataset.action,id=form.dataset.decisionId;
        const path=['progress','accept','reopen'].includes(action)?base()+'/decisions/'+encodeURIComponent(id)+'/'+action:action==='decision'?base()+'/decisions':base()+'/'+({minutes:'minutes',revise:'minutes/revise',archive:'archive'})[action];
        const body={...fields,key:form._key,version:row.version,confirmed:fd.has('confirmed')};
        if(evidenceMode()&&['minutes','revise','accept'].includes(action)){
          const refs=fd.getAll('originals');if(!refs.length||refs.length>16)throw new Error('请至少选择一件本轮实际原件，最多 16 件。');
          body.originals=refs;
        }
        saved=await api(path,body);
      }
      await refresh();
      if(await open(saved.id)){
        const draft=pendingDraft;pendingDraft=null;
        if(form.id==='meet-upload'&&draft?.owner===saved.id){
          restoreDraft(draft.action,draft);
          clearError('原件已保存，刚填写的内容已保留。请选择原件并重新核对确认。');
        }else clearError(form.id==='meet-create'?'会议已保存，请上传纪要原件。':form.id==='meet-upload'?'原件已保存，请选择对应文件核对纪要或结果。':form.id==='meet-attendees'?'参会清单已保存，请逐位登记本版纪要回复。':form.id==='meet-attendee-response'?'参会人回复已保存，请继续核对其他人。':form.dataset.action==='revise'?'纪要新版本已保存，相关决议需登记本轮进展并重新核对。':form.dataset.action==='archive'?'会议已归档，纪要与历轮验收记录已保留。':'办理已保存，请继续核对下一项。');
      }
    }catch(error){fail(error);}finally{if(submit?.isConnected)submit.disabled=false;}
  });
  function restoreDraft(action,draft){
    form(action,draft.id);
    const restored=$('#meet-command');if(!restored)return;
    for(const [name,value] of draft.fields){const input=restored.elements.namedItem(name);if(input)input.value=value;}
    for(const input of restored.querySelectorAll('[name="originals"]'))input.checked=draft.refs.includes(input.value);
  }
  return {list,open};
})();
