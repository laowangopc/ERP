'use strict';
const RecruitmentUI=(()=>{
  const root='/api/people/recruitment';
  const s={row:null,originals:[],basis:null};
  const filters={q:'',stage:'all',due:'all',page:1};
  const dueNames={overdue:'已过跟进日期',today:'今天跟进',upcoming:'后续跟进',none:'无需继续跟进'};
  let opening=0;
  const view=()=>({page:state.page,body:document.querySelector('#dialog-body').firstElementChild,
    dialog:document.querySelector('#detail'),wasOpen:document.querySelector('#detail').open});
  const owns=v=>state.page===v.page&&document.querySelector('#dialog-body').firstElementChild===v.body&&(!v.wasOpen||v.dialog.open);
  document.querySelector('#detail').addEventListener('close',()=>opening++);
  const paint=(title,html)=>{opening++;openDialog(title,html);};
  const names={applied:'申请待核对',interviewing:'面试待登记结果',offer_pending:'录用结果待登记',accepted:'待建立入职清单',handed_off:'已交给入职办理',closed:'已结束'};
  const actions={interview_scheduled:'已安排面试',interview_passed:'面试通过',interview_rejected:'面试未通过',offer_accepted:'已登记接受录用',offer_declined:'未接受录用',onboarding_handoff:'已建立入职清单',closed:'已结束招聘',evidence_reconfirmed:'已重新核对办理原件'};
  const purposes={interview_result:'面试结果依据',offer_approval:'录用批准依据',offer_response:'候选人答复依据'};
  const input=(label,name,value='',type='text',extra='')=>`<label>${esc(label)}<input name="${name}" aria-label="${esc(label)}" type="${type}" value="${esc(value)}" ${extra}></label>`;
  const button=(label,action)=>`<button type="button" data-recruitment="${action}">${esc(label)}</button>`;
  const footer=label=>`<div class="form-footer"><button class="primary">${esc(label)}</button></div>`;
  const base=()=>root+'/'+encodeURIComponent(s.row.id);
  const required=()=>s.row?.data.evidence_mode==='originals_required';
  const selection=(purpose,name,force=false)=>`<fieldset><legend>${esc(purposes[purpose])}${force||required()?'（至少选择一件）':'（可选；不选只登记线下事实）'}</legend>${s.originals.filter(o=>!o.error&&o.purpose===purpose).map(o=>`<label class="check"><input type="checkbox" name="${name}" value="${esc(o.id)}">${esc(o.filename)} · ${esc(o.reason)}</label>`).join('')||'<p class="muted">还没有对应原件，请先返回办理页上传。</p>'}</fieldset>`;
  function formDialog(title,html){
    const binding=s.row?` data-candidate="${esc(s.row.id)}" data-version="${s.row.version}"`:'';
    paint(title,html.replace('<form ','<form'+binding+' '));
  }
  async function list(){
    const ticket=++opening,origin=view();
    const requested={...filters};
    const result=await api('/api/people/recruitment-worklist?'+new URLSearchParams({...requested,page_size:15}));
    if(ticket!==opening||!owns(origin))return false;
    if(result.schema!=='recruitment-worklist/1'||!Array.isArray(result.items))throw new Error('候选人列表未能加载，请重新打开后再试。');
    filters.page=result.page;
    s.row=null;s.originals=[];s.basis=null;
    const options=(values,current,counts={})=>Object.entries(values).map(([value,label])=>`<option value="${value}"${current===value?' selected':''}>${esc(label)}${value!=='all'&&counts[value]!==undefined?' · '+counts[value]:''}</option>`).join('');
    const empty=result.total_candidates===0?'还没有候选人记录。先新增候选人，再登记面试安排。':'没有符合条件的候选人。请调整查找内容，或清除筛选。';
    const rows=result.items.map(row=>`<div class="record"><div class="record-main"><p class="record-title">${esc(row.name)} · ${esc(row.role)}</p><p class="small muted">${esc(row.code)} · ${esc(names[row.status]||'待核对')}</p><p class="small${row.due_state==='overdue'?' warning':''}">${row.due_on?`${esc(row.due_on)} · ${esc(dueNames[row.due_state])} · ${esc(row.next_action)}`:'招聘记录只供查阅，后续事项请从原记录继续查看。'}</p></div><button type="button" data-recruitment="open" data-id="${esc(row.id)}">查看办理</button></div>`).join('')||`<p class="muted">${empty}</p>`;
    paint('招聘与入职交接',`<p>查找候选人，核对需要跟进的面试、录用和入职交接。系统不会联系候选人或替你决定录用。</p><div class="actions">${button('新增候选人','new')}</div><form id="recruit-filter" class="section-gap"><div class="field-grid">${input('查找姓名、编号、岗位或来源','q',requested.q,'search','maxlength="80"')}<label>办理阶段<select name="stage" aria-label="办理阶段">${options({all:'全部阶段',...names},requested.stage,result.stage_counts)}</select></label><label>跟进日期<select name="due" aria-label="跟进日期">${options({all:'全部日期',...dueNames},requested.due,result.due_counts)}</select></label></div><div class="actions"><button class="primary">查找候选人</button>${button('清除筛选','reset-filters')}${button('只看已过跟进日期','overdue')}${button('只看今天跟进','due-today')}</div></form><p class="small muted section-gap" aria-live="polite">按 ${esc(result.as_of)} 的办理信息显示 · 当前匹配 ${result.matching_total} 条${result.total_candidates?' · 此搜索和阶段内，逾期 '+result.due_counts.overdue+' 条、今天 '+result.due_counts.today+' 条':''}</p><div class="section-gap">${rows}</div><div class="actions section-gap"><button type="button" data-recruitment="previous-page"${result.page<=1?' disabled':''}>上一页</button><span>第 ${result.page} / ${result.page_count} 页</span><button type="button" data-recruitment="next-page"${result.page>=result.page_count?' disabled':''}>下一页</button></div><p class="small muted section-gap">这里不收取简历、身份证件、薪酬、健康或联系方式；普通办理原件请从候选人原记录上传。跟进日期不代表通知已送达。</p>`);
    return true;
  }
  async function open(id,stillOwned=()=>true){
    const ticket=++opening,origin=view(),result=await api(root+'/'+encodeURIComponent(id)+'/evidence');
    if(ticket!==opening||!owns(origin)||!stillOwned())return false;
    s.row=result.candidate;s.originals=result.originals;s.basis=result.basis;const d=s.row.data;
    const stage=names[d.status]||'待核对';
    const controls=d.status==='applied'?button('安排面试','schedule'):
      d.status==='interviewing'?button('登记面试通过','interview-passed')+button('登记面试未通过','interview-rejected'):
      d.status==='offer_pending'?button('登记接受录用','offer-accepted')+button('登记未接受录用','offer-declined'):
      d.status==='accepted'?(s.basis.ready?button('建立入职清单','handoff'):'')+button('重新核对办理原件','reconfirm'):'';
    const editable=!['closed','handed_off'].includes(d.status);
    const mode=!editable?(d.employee_id?'本条招聘记录只供查阅。后续人事事项请在员工入职清单中继续办理。':'本条招聘记录已经结束，只供查阅。可查看此前办理经过和原件。'):d.evidence_mode==='originals_required'?'按原件核对；保存结果前需选择对应办理依据。':'仅登记线下事实；未要求核对原件，不代表已完成材料交接。';
    const archiveReady=result.archive?.ready??(!s.originals.some(o=>o.error)&&(!['accepted','handed_off'].includes(d.status)||s.basis.ready));
    const archiveLink=archiveReady?`<a href="${base()}/archive-package">下载招聘办理资料包</a>`:`<p class="note-block">资料包暂时无法下载。${esc(result.archive?.message||'请保留原记录，核对完整资料后再下载。')}</p>`;
    const basisMessage=d.status==='accepted'?`<p class="${s.basis.ready?'':'note-block'}">${s.basis.ready?'本次交接依据可核对。建立清单时会再次核对原件。':esc(s.basis.message)+' 请上传正确原件，再重新核对办理依据。'}</p>`:'';
    const originalsHtml=s.originals.map(o=>o.error?`<p class="note-block">${editable?esc(o.error):'这件原件无法完整核对。请保留旧记录并联系维护人员。'}</p>`:`<article class="wf-material"><p>${esc(o.filename)} · ${esc(purposes[o.purpose]||'请核对用途')}</p><p class="small muted">${esc(o.reason)} · 经办 ${esc(o.actor)}</p><a href="${base()}/originals/${encodeURIComponent(o.id)}">下载核对原件</a></article>`).join('')||'<p class="muted">还没有招聘办理原件。</p>';
    paint(d.name+' · 招聘办理',`<section class="wf-case-intro"><p class="eyebrow">${esc(d.code)} · ${esc(stage)}</p><h3>${esc(d.role)}</h3><p>申请登记 ${esc(d.applied_on)}${d.source_reference?' · 来源参考 '+esc(d.source_reference):''}</p><p class="note-block">${mode}</p>${basisMessage}</section><div class="actions">${controls}${editable?button('上传招聘办理原件','upload')+button('结束这条招聘记录','close'):''}${d.employee_id?button('查看入职清单','employee'):''}${archiveLink}${button('查看候选人私密资料','private')}${button('返回候选人列表','list')}</div><p class="small muted section-gap">${editable?'本页只登记你已核对的事实。':'本页保留当时的办理经过和原件。'}系统不会联系候选人、发送录用通知、签劳动合同或自动使员工在职。原件只保存在人力资料中，不发送云端；普通办理原件请勿包含简历、身份证件、薪酬、健康或联系方式。简历等资料请先核对保管权限，再从独立的私密资料入口打开。</p><section class="wf-materials section-gap"><h3>招聘办理原件</h3>${originalsHtml}</section><section class="section-gap"><h3>办理经过</h3><ol class="wf-timeline">${d.history.map(event=>`<li><strong>${esc(actions[event.action]||'已办理')}</strong><p class="small muted">${esc(event.on)} · ${esc(event.actor)}</p><p>${esc(event.note)}</p>${event.approval_reference?`<p class="small">录用批准依据：${esc(event.approval_reference)}</p>`:''}${event.acceptance_reference?`<p class="small">接受依据：${esc(event.acceptance_reference)}</p>`:''}${Object.values(event.proofs&& !Array.isArray(event.proofs)?event.proofs:{interview:event.proofs||[],approval:event.approval_proofs||[],response:event.acceptance_proofs||[]}).flat().map(o=>`<p class="small">当时核对：${esc(o.filename)} · ${esc(purposes[o.purpose]||'办理依据')}</p>`).join('')}</li>`).join('')||'<li>尚未安排面试。</li>'}</ol></section>`);
    return true;
  }
  function form(action){
    if(action==='new'){
      s.row=null;s.originals=[];s.basis=null;
      formDialog('新增候选人',`<form id="recruit-new"><p>登记最少的招聘信息。简历和身份证件请勿上传到这里。</p><div class="field-grid">${input('姓名','name','','text',realData?'required maxlength="80"':'required placeholder="测试候选人甲" pattern="测试.{1,40}"')}${input('候选人编号','code','','text',realData?'required maxlength="40"':'required placeholder="TEST-C001" pattern="TEST-(?:[A-Za-z0-9]|-){1,30}"')}${input('拟招聘岗位','role','','text','required minlength="2" maxlength="60"')}${input('登记日期','applied_on',today(),'date','required')}${input('初次核对日期','review_due',today(),'date','required')}${input('来源参考','source_reference','','text','maxlength="120"')}</div><label>办理依据核对方式<select name="evidence_mode" aria-label="办理依据核对方式"><option value="originals_required">按原件核对（保存结果前需选取原件）</option><option value="reference_only">仅登记线下事实（不表示原件核对完成）</option></select></label><p class="small muted">保存后不能改为更宽松的核对方式。旧记录保留当时登记方式，不补造原件。</p>${realData?'':testCheck}${footer('保存候选人')}</form>`);return;
    }
    if(!s.row)return;
    if(action==='upload'){
      formDialog('上传招聘办理原件',`<form id="recruit-upload"><p>只上传普通招聘办理依据；每件不超过 8 MB。用途声明由你核对，不能自动识别资料是否敏感。</p><label>原件用途<select name="purpose" aria-label="原件用途">${Object.entries(purposes).map(([value,label])=>`<option value="${value}">${label}</option>`).join('')}</select></label><label>选择办理原件<input name="original" aria-label="选择办理原件" type="file" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg" required></label><label>上传说明<textarea name="reason" aria-label="上传说明" minlength="2" maxlength="1000" required></textarea></label><label class="check"><input type="checkbox" name="ordinary" required>我已核对文件只含普通办理依据，不含简历、身份证件、薪酬、健康或联系方式。</label>${footer('保存招聘原件')}</form>`);return;
    }
    if(action==='reconfirm'){
      formDialog('重新核对办理原件',`<form id="recruit-reconfirm" data-basis="${esc(s.basis.source_event_sha256||'')}"><p class="note-block">保留原面试和录用决定，只追加本次重新核对说明。损坏旧原件仍保留，资料包无法完整核对时不会导出。</p>${selection('interview_result','interview_evidence_ids',true)}${selection('offer_approval','approval_evidence_ids',true)}${selection('offer_response','acceptance_evidence_ids',true)}<label>重新核对说明<textarea name="note" aria-label="重新核对说明" minlength="2" maxlength="1000" required></textarea></label>${confirmCheck}${footer('保存重新核对结果')}</form>`);return;
    }
    if(action==='schedule'){
      formDialog('安排面试',`<form id="recruit-schedule">${input('面试日期','interview_on',today(),'date','required')}<label>安排说明<textarea name="note" aria-label="安排说明" minlength="2" maxlength="500" required></textarea></label>${footer('登记面试安排')}</form>`);return;
    }
    if(action.startsWith('interview-')){
      const passed=action==='interview-passed';
      formDialog(passed?'登记面试通过':'登记面试未通过',`<form id="recruit-interview-result" data-result="${passed?'passed':'rejected'}">${input('结果日期','decided_on',today(),'date','required')}${passed?input('录用结果跟进日期','offer_due',today(),'date','required'):''}${selection('interview_result','evidence_ids')}<label>核对说明<textarea name="note" aria-label="核对说明" minlength="2" maxlength="1000" required></textarea></label>${confirmCheck}${footer('保存面试结果')}</form>`);return;
    }
    if(action.startsWith('offer-')){
      const accepted=action==='offer-accepted';
      formDialog(accepted?'登记接受录用':'登记未接受录用',`<form id="recruit-offer-result" data-result="${accepted?'accepted':'declined'}"><p>只登记已经发生并经过你核对的结果；本操作不会发送通知。</p>${input('结果日期','decided_on',today(),'date','required')}${accepted?`${input('录用批准依据或编号','approval_reference','','text','required minlength="2" maxlength="300"')}${input('候选人接受依据或编号','acceptance_reference','','text','required minlength="2" maxlength="300"')}${input('入职交接日期','handoff_due',today(),'date','required')}${selection('offer_approval','approval_evidence_ids')}`:''}${selection('offer_response','acceptance_evidence_ids')}<label>核对说明<textarea name="note" aria-label="核对说明" minlength="2" maxlength="1000" required></textarea></label>${confirmCheck}${footer('保存录用结果')}</form>`);return;
    }
    if(action==='handoff'){
      formDialog('建立入职清单',`<form id="recruit-handoff"><p>根据已登记的接受结果新建员工入职待办。会保存交接当时核对的办理依据，不把候选人文件当作员工档案；不会自动签合同、开通账号或确认在职。</p><div class="field-grid">${input('员工编号','employee_code','','text',realData?'required maxlength="40"':'required placeholder="TEST-P001" pattern="TEST-(?:[A-Za-z0-9]|-){1,30}"')}${input('入职日期','start',s.row.data.handoff_due||today(),'date','required')}${input('试用期结束','probation_end','','date','required')}</div><label>交接说明<textarea name="note" aria-label="交接说明" minlength="2" maxlength="500" required></textarea></label>${confirmCheck}${footer('建立入职清单')}</form>`);return;
    }
    if(action==='close')formDialog('结束招聘记录',`<form id="recruit-close"><p>结束后不能继续登记面试或交接；已保存的办理经过仍可查看。</p><label>结束原因<textarea name="reason" aria-label="结束原因" minlength="2" maxlength="500" required></textarea></label>${confirmCheck}${footer('确认结束')}</form>`);
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-recruitment]');if(!target)return;
    target.disabled=true;
    try{
      const action=target.dataset.recruitment;
      if(action==='list')await list();
      else if(['reset-filters','overdue','due-today','previous-page','next-page'].includes(action)){
        if(action==='reset-filters')Object.assign(filters,{q:'',stage:'all',due:'all',page:1});
        else if(action==='overdue'||action==='due-today')Object.assign(filters,{due:action==='overdue'?'overdue':'today',page:1});
        else filters.page=Math.max(1,filters.page+(action==='next-page'?1:-1));
        await list();
      }
      else if(action==='open')await open(target.dataset.id);
      else if(action==='private'){const row=s.row;if(row)await PrivateCandidatesUI.open(row,()=>open(row.id));}
      else if(action==='employee'){state.page='people';await refresh();showDetail('people',s.row.data.employee_id);}
      else form(action);
    }catch(error){notice(error.message,true);}finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    if(!event.target.id.startsWith('recruit-'))return;
    event.preventDefault();const form=event.target,submit=event.submitter,fd=new FormData(form),id=form.dataset.candidate,page=state.page;
    if(form.id==='recruit-filter'){
      submit.disabled=true;
      try{Object.assign(filters,{q:String(fd.get('q')||'').trim(),stage:fd.get('stage')||'all',due:fd.get('due')||'all',page:1});await list();}
      catch(error){notice(error.message,true);}finally{if(submit.isConnected)submit.disabled=false;}
      return;
    }
    const stillOwned=()=>form.isConnected&&!!form.closest('dialog')?.open&&state.page===page;
    form._key ||= crypto.randomUUID();submit.disabled=true;
    try{
      const body={key:form._key,version:Number(form.dataset.version)};let result;
      const selected=(name,needed=required())=>{const ids=fd.getAll(name);if(needed&&!ids.length)throw new Error('请返回办理页上传对应原件，并至少选择一件已核对的依据。');if(ids.length>10)throw new Error('每类办理依据最多选择十件，请核对后重试。');return ids;};
      if(form.id==='recruit-upload'){
        const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的办理原件。');
        if(!fd.has('ordinary'))throw new Error('请先确认文件不含敏感人事资料。');
        const response=await fetch(root+'/'+encodeURIComponent(id)+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':body.key,'X-Record-Version':String(body.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason')),'X-Evidence-Purpose':fd.get('purpose'),'X-Confirm-Ordinary-Evidence':'true'},body:file});
        try{result=await response.json();}catch{throw new Error('原件未保存，请检查连接后重试。');}
        if(!response.ok)throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'原件未保存，请核对文件后重试。');
      }
      else if(form.id==='recruit-new')result=await api(root,{key:form._key,code:fd.get('code'),name:fd.get('name'),role:fd.get('role'),applied_on:fd.get('applied_on'),review_due:fd.get('review_due'),source_reference:fd.get('source_reference'),evidence_mode:fd.get('evidence_mode'),synthetic:realData?false:fd.has('synthetic')});
      else if(form.id==='recruit-schedule')result=await api(root+'/'+id+'/interview',{...body,interview_on:fd.get('interview_on'),note:fd.get('note')});
      else if(form.id==='recruit-interview-result')result=await api(root+'/'+id+'/interview-result',{...body,result:form.dataset.result,decided_on:fd.get('decided_on'),offer_due:fd.get('offer_due')||null,note:fd.get('note'),evidence_ids:selected('evidence_ids')});
      else if(form.id==='recruit-offer-result')result=await api(root+'/'+id+'/offer-result',{...body,result:form.dataset.result,decided_on:fd.get('decided_on'),approval_reference:fd.get('approval_reference')||'',acceptance_reference:fd.get('acceptance_reference')||'',handoff_due:fd.get('handoff_due')||null,note:fd.get('note'),approval_evidence_ids:form.dataset.result==='accepted'?selected('approval_evidence_ids'):[],acceptance_evidence_ids:selected('acceptance_evidence_ids')});
      else if(form.id==='recruit-reconfirm')result=await api(root+'/'+id+'/evidence/reconfirm',{...body,expected_basis_sha256:form.dataset.basis,interview_evidence_ids:selected('interview_evidence_ids',true),approval_evidence_ids:selected('approval_evidence_ids',true),acceptance_evidence_ids:selected('acceptance_evidence_ids',true),note:fd.get('note'),confirmed:fd.has('confirmed')});
      else if(form.id==='recruit-handoff')result=await api(root+'/'+id+'/handoff',{...body,employee_code:fd.get('employee_code'),start:fd.get('start'),probation_end:fd.get('probation_end'),note:fd.get('note'),confirmed:fd.has('confirmed')});
      else result=await api(root+'/'+id+'/close',{...body,reason:fd.get('reason'),confirmed:fd.has('confirmed')});
      const reopen=stillOwned();await refresh();if(reopen&&stillOwned())await open(result.id,stillOwned);notice(form.id==='recruit-handoff'?'入职清单已建立，请继续核对员工办理事项。':'招聘记录已保存。');
    }catch(error){if(stillOwned())notice(error.message,true);else notice('招聘操作未完成，请重新打开原记录后核对。');}finally{if(submit.isConnected)submit.disabled=false;}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="recruit-"]');if(form)delete form._key;});
  document.addEventListener('change',event=>{const form=event.target.closest('form[id^="recruit-"]');if(form)delete form._key;});
  async function openFromReminder(id){state.page='people';await refresh();await open(id);}
  return {open,openFromReminder,list};
})();
