'use strict';
const MeetingUI=(()=>{
  let row=null,originals=[],generation=0,pendingDraft=null,workflowOrigin=null;
  const base=()=>'/api/admin/meetings/'+encodeURIComponent(row.id);
  const evidenceMode=()=>row?.data.meeting_evidence_schema===1;
  const text=value=>String(value??'');
  const button=(action,label,id='',className='')=>({action,label,id,...(className?{className}:{})});
  const field=(label,name,value='',type='text',attrs={})=>({label,name,value:text(value),type,...attrs});
  const words=(maxLength,minLength=2)=>({minLength,maxLength});
  // React pages (frontend/src/pages/Meetings.tsx) lay the data out; this module keeps every read,
  // text, decision and write. Dialog pages are dropped when the dialog closes.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['meetings','meeting-detail','meeting-people','meeting-form'];
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
  const listed=()=>state.records.admin.filter(item=>item.kind==='meeting'&&item.data.meeting_schema===1);
  const phase={draft:'待确认纪要',confirmed:'决议跟进中',archived:'已归档'};
  const names={created:'建立会议','minutes-confirmed':'确认纪要','minutes-revised':'更正纪要','decision-added':'新增决议','progress-recorded':'登记进展','decision-accepted':'验收决议','decision-reopened':'重新打开决议','attendee-roster-recorded':'登记参会人','attendee-response-recorded':'登记参会人回复',archived:'归档会议'};
  const at=value=>new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'});
  const decision=id=>row.data.decisions.find(item=>item.id===id);
  const context=entry=>entry.evidence_round?'纪要第 '+entry.minutes_revision+' 版 / 第 '+entry.evidence_round+' 轮 · ':'';
  const currentProgress=item=>item.progress.filter(entry=>!evidenceMode()||entry.evidence_round===item.evidence_round&&entry.minutes_revision===row.data.minutes?.revision);
  const latestAttendeeResponse=(data,id)=>[...(data.attendee_responses||[])].reverse().find(item=>item.attendee_id===id);
  // One attendee's reply to the current minutes; an older version's reply no longer counts.
  function attendeeRow(data,person,full){
    const latest=latestAttendeeResponse(data,person.id),current=latest?.minutes_revision===data.minutes?.revision?latest:null;
    const status=current?.outcome==='acknowledged'?'已回复':current?.outcome==='correction_requested'?'提出更正':'待回复';
    return {title:text(person.name),status:status+(full&&current?' · 纪要第 '+current.minutes_revision+' 版 · '+at(current.at):''),attention:status!=='已回复',
      note:full?text(current?.note):'',button:button('attendee-response',current?'更新本版回复':'登记回复',person.id),done:status==='已回复'};
  }
  function attendeePanel(data){
    if(!evidenceMode()||data.status==='draft')return null;
    if(data.meeting_acknowledgement_schema!==1)return {count:'',people:null};
    const people=(data.attendees||[]).map(person=>attendeeRow(data,person,true));
    return {count:people.filter(item=>item.done).length+'/'+people.length+' 已回复',people};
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
    show('会议决议','meetings',{rows:listed().map(item=>({id:item.id,title:text(item.data.title),status:phase[item.data.status]||'待核对',
      tags:[text(item.data.code),text(item.data.held_on),item.data.decisions.length+' 项决议',...(item.data.meeting_evidence_schema!==1?['旧文本记录']:[])]}))});
  }
  function create(){
    pendingDraft=null;
    ++generation;
    show('记录会议','meeting-form',{form:'meet-create',confirm:false,testCheck:testCheck!=='',submit:'保存会议',back:null,parts:[
      {kind:'grid',fields:[field('会议编号','code','','text',realData?{placeholder:'M001',pattern:'[A-Za-z0-9](?:[A-Za-z0-9_]|-){0,39}'}:{placeholder:'TEST-M001',pattern:'TEST-(?:[A-Za-z0-9]|-){1,30}'}),field('会议名称','title','','text',words(120)),field('会议日期','held_on',today(),'date'),field('主持人','chair','','text',words(80))],areas:[{label:'会议议题',name:'agenda',maxLength:2000,span:true}]},
      say('保存后请上传本会议原件，再核对纪要。这里不替你作出决议，也不把系统记录当作参会人签收。','small muted')]});
  }
  const say=(value,className)=>({kind:'text',text:value,...(className?{className}:{})});
  const sourceLinks=snapshot=>(snapshot?.originals||[]).map(item=>({id:item.id,filename:text(item.filename)}));
  function history(entries){
    return entries.map(entry=>({title:names[entry.action]||'办理已更新',meta:context(entry)+text(entry.actor)+' · '+at(entry.at),
      note:entry.result?text(entry.result)+' · '+text(entry.evidence_reference):text(entry.reason||entry.note),sources:entry.result?sourceLinks(entry.evidence):[]}));
  }
  function decisions(){
    return row.data.decisions.map(item=>{
      const progress=currentProgress(item);
      return {id:item.id,title:text(item.title),meta:'负责人：'+text(item.owner)+' · 截止：'+text(item.due)+' · '+(item.status==='accepted'?'已验收':'待跟进')+(evidenceMode()?' · '+context(item).slice(0,-3):''),
        criteria:'验收标准：'+text(item.acceptance_criteria),attention:!progress.length,
        progress:progress.length?'本轮已登记 '+progress.length+' 次进展。':'先登记本轮实际进展，旧进展不能替代本轮办理。',
        updates:item.progress.map(entry=>({text:text(entry.text),meta:context(entry)+text(entry.actor)+' · '+at(entry.at)})),
        accepted:item.accepted?{result:text(item.accepted.result),reference:text(item.accepted.evidence_reference),actor:text(item.accepted.actor),sources:sourceLinks(item.accepted.evidence)}:null,
        history:history(item.history),
        actions:item.status==='open'?[button('progress','登记本轮进展',item.id),...(progress.length?[button('accept','核对并验收',item.id)]:[])]:[button('reopen','重新打开',item.id)]};
    });
  }
  async function open(id,origin=undefined){
    const current=++generation;
    try{
      const saved=await api('/api/admin/meetings/'+encodeURIComponent(id));
      const files=saved.data.meeting_evidence_schema===1?await api('/api/admin/meetings/'+encodeURIComponent(id)+'/originals'):[];
      if(current!==generation)return false;
      if(origin!==undefined)workflowOrigin=origin;else if(row?.id!==saved.id)workflowOrigin=null;
      row=saved;originals=files;const data=row.data,modern=evidenceMode();
      const attendeeControl=modern&&data.status==='confirmed'?[button('attendees',data.meeting_acknowledgement_schema===1?'查看参会签收':'登记参会人')]:[];
      const controls=data.status==='draft'?[button('minutes','核对并确认纪要','','primary')]:data.status==='confirmed'?[button('decision','新增决议'),...attendeeControl,...(data.decisions.length&&data.decisions.every(item=>item.status==='accepted')?[button('archive','确认归档','','primary')]:[])]:[];
      const version=modern&&data.minutes?' · 纪要第 '+data.minutes.revision+' 版':'',confirmed=item=>text(item.confirmed_by)+' · '+at(item.confirmed_at)+' · '+text(item.note);
      show(data.title,'meeting-detail',{
        eyebrow:(phase[data.status]||'待核对')+version,title:text(data.title),next:nextStep(data),legacy:!modern,
        rows:[['会议编号',data.code],['会议日期',data.held_on],['主持人',data.chair],['会议议题',data.agenda]].map(([label,value])=>[label,text(value)]),
        minutes:{heading:'会议纪要'+(modern&&data.minutes?' · 第 '+data.minutes.revision+' 版':''),revise:data.status==='confirmed'&&modern,text:text(data.minutes?.text||'尚未确认纪要。'),meta:data.minutes?confirmed(data.minutes):null,sources:sourceLinks(data.minutes?.evidence)},
        revisions:modern?(data.minutes_history||[]).map(item=>({title:'纪要第 '+item.revision+' 版',text:text(item.text),meta:confirmed(item),sources:sourceLinks(item.evidence)})):[],
        decisions:decisions(),attendees:attendeePanel(data),
        actions:[...controls,...(modern&&data.status!=='archived'?[button('upload','上传会议原件')]:[]),button('list','返回会议列表')],
        files:modern?originals.map(item=>({id:item.id,filename:text(item.filename||'原件待核对'),error:!!item.error,meta:item.error?'':text(item.reason)+' · '+at(item.at)})):null,
        archive:modern&&data.status==='archived',history:history(data.history),
        workflow:modern?[...(workflowOrigin?[button('workflow-return','返回流程并刷新','','primary')]:[]),button('workflow','查看相关会议流程')]:[]});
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
  function selection(action,item,refs=[]){
    const files=eligible(action,item);
    const help=action==='accept'?'纪要原件不能代替结果；重开后须补充本轮新结果。':action==='revise'?'须上传更正后的新文件，旧文件仍保留。':'文字与原件将一并保留为本版纪要。';
    return {kind:'pick',legend:action==='accept'?'本轮结果原件':'本版纪要原件',hint:'请选择已保存的实际文件，最多 16 件。'+help,upload:true,
      empty:'还没有可选的本轮原件。请先上传实际文件，再回这里核对确认。',items:files.map(file=>({id:file.id,filename:text(file.filename),checked:refs.includes(file.id)}))};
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
      show('登记参会人回复','meeting-form',{form:'meet-attendee-response',attendee:id,confirm:true,submit:'保存回复',back:row.id,parts:[
        say('请记录本人提供的实际回复和依据。这里不代表电子签名、身份认证或送达证明。'),
        {kind:'select',label:'回复结果',name:'outcome',options:[['acknowledged','已核对，无需更正'],['correction_requested','需要更正纪要']]},
        {kind:'fields',fields:[field('收到日期','received_on',today(),'date'),field('核对依据或记录编号','reference','','text',words(1000))]},
        area('回复说明','note',2000),
        {kind:'pick',legend:'实际回复凭据',hint:'请选择本版纪要确认后保存的实际回复文件，最多 16 件。',upload:false,empty:'还没有可选凭据。请先上传实际回复文件，再回来登记。',items:files.map(file=>({id:file.id,filename:text(file.filename),checked:false}))}]});
      return;
    }
    if(row.data.meeting_acknowledgement_schema===1){
      show('参会人签收','meeting-people',{lead:'当前纪要第 '+row.data.minutes.revision+' 版。请逐位记录回复；更正后需重新核对，记录不代表电子签名或送达证明。',
        people:(row.data.attendees||[]).map(person=>attendeeRow(row.data,person,false)),actions:[button('upload','上传回复凭据'),button('list','返回会议列表')],back:null});
      return;
    }
    show('登记参会人','meeting-form',{form:'meet-attendees',confirm:true,submit:'保存参会清单',back:row.id,parts:[
      say('每行填写一位实际参会人。姓名会固定在本次会议记录中，不能用后续登记覆盖。'),area('参会人名单','attendees',5000,{placeholder:'张三\n李四'}),area('登记说明','note',1000)]});
  }
  const area=(label,name,maxLength,extra={})=>({kind:'area',area:{label,name,maxLength,...extra}});
  // `draft`: what was typed before leaving to upload an original; it comes back as default values.
  function openForm(action,id='',draft=null){
    ++generation;const item=decision(id);let parts=[];
    if(action==='upload'){
      show('上传会议原件','meeting-form',{form:'meet-upload',confirm:false,submit:'保存会议原件',back:row.id,parts:[
        say('保存纪要、核对依据或本轮结果。每件不超过 8 MB；只保存在本会议，不发送云模型。'),{kind:'file',label:'选择原件',accept:'.txt,.pdf,.docx,.png,.jpg,.jpeg'},area('上传说明','note',1000)]});return;
    }
    if(action==='revise'&&row.data.decisions.some(entry=>entry.status==='accepted')){
      show('更正前先核对已验收决议','meeting-people',{lead:'更正纪要不会自动撤销已验收结果。请先明确重新打开以下决议，再上传更正后的纪要原件。',
        people:row.data.decisions.filter(entry=>entry.status==='accepted').map(entry=>({title:text(entry.title),button:button('reopen','重新打开',entry.id)})),actions:[],back:row.id});return;
    }
    const kept=Object.fromEntries(draft?.fields||[]),typed=(name,fallback='')=>text(kept[name]??fallback);
    const write=(label,name,maxLength,fallback)=>area(label,name,maxLength,{value:typed(name,fallback)});
    if(['minutes','revise'].includes(action))parts=[say(action==='revise'?'更正后保留旧纪要和原件；全部未结决议进入新轮，须重新登记进展和核对结果。':'请对照实际会议记录确认纪要，再据此拆分决议。'),write('确认后的会议纪要','minutes',20000,action==='revise'?row.data.minutes.text:''),write('核对说明','note',1000),evidenceMode()?selection(action,undefined,draft?.refs):say('旧文本口径：仅保存文字确认，不声称已核对原件。','note-block')];
    if(action==='decision')parts=[say('一项决议对应一位负责人、一个期限和可核对的验收标准。'),{kind:'grid',fields:[field('决议事项','title','','text',words(200)),field('负责人','owner','','text',words(80)),field('完成期限','due',today(),'date')],areas:[{label:'验收标准',name:'acceptance_criteria',maxLength:1000,span:true},{label:'拆分说明',name:'note',maxLength:1000,span:true}]}];
    if(action==='progress')parts=[say('记录本轮实际发生的进展；尚未完成也可说明当前情况。'+(evidenceMode()?'本次对应纪要第 '+row.data.minutes.revision+' 版 / 决议第 '+item.evidence_round+' 轮。':'')),write('本次进展','update',2000)];
    if(action==='accept')parts=[say('请对照验收标准核对实际结果。本轮进展已登记，仍须核对结果凭据。'),write('验收结果','result',2000),write('核对依据或记录编号','evidence_reference',1000),evidenceMode()?selection(action,item,draft?.refs):say('旧文本口径：仅保存你登记的依据，不声称已核对结果原件。','note-block'),say('保存人工核对记录，不验证线下事实真伪或批准权限。','small muted')];
    if(action==='reopen')parts=[say('重新打开会保留此前验收和归档历史。'+(evidenceMode()?'新一轮须重新登记进展、补充结果原件，不能直接沿用旧结果。':'本记录仍按原有文字口径办理，不自动补造原件或轮次。'),'note-block'),write('重新打开的原因','reason',1000)];
    if(action==='archive')parts=[say('请确认所有决议已逐项验收，并核对纪要和原件。归档不等于参会人已签收；发现问题时可明确重新打开，原记录保留。'),write('归档说明','note',500)];
    const titles={minutes:'确认会议纪要',revise:'更正会议纪要',decision:'新增决议',progress:'登记本轮进展',accept:'核对并验收决议',reopen:'重新打开决议',archive:'确认会议归档'};
    show(titles[action],'meeting-form',{form:'meet-command',action,decision:id,confirm:true,submit:'确认保存',back:row.id,parts});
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
        openForm(target.dataset.meetAction,target.dataset.decisionId||'');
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
          openForm(draft.action,draft.id,draft);
          clearError('原件已保存，刚填写的内容已保留。请选择原件并重新核对确认。');
        }else clearError(form.id==='meet-create'?'会议已保存，请上传纪要原件。':form.id==='meet-upload'?'原件已保存，请选择对应文件核对纪要或结果。':form.id==='meet-attendees'?'参会清单已保存，请逐位登记本版纪要回复。':form.id==='meet-attendee-response'?'参会人回复已保存，请继续核对其他人。':form.dataset.action==='revise'?'纪要新版本已保存，相关决议需登记本轮进展并重新核对。':form.dataset.action==='archive'?'会议已归档，纪要与历轮验收记录已保留。':'办理已保存，请继续核对下一项。');
      }
    }catch(error){fail(error);}finally{if(submit?.isConnected)submit.disabled=false;}
  });
  return {list,open};
})();
