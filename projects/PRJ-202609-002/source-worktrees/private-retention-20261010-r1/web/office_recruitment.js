'use strict';
window.OfficeRecruitmentUI=(()=>{
  const base='/api/erp/office/people/recruitment',key=()=>crypto.randomUUID(),ui=()=>OfficeBusinessUI;
  let epoch=0,profile=null,records=[],current=null,context=null,q='',status='',legacy=false;
  const stages={applied:'待安排面试',interviewing:'待面试结果',offer_pending:'待录用与答复',accepted:'待入职交接',handed_off:'已转入职清单',closed:'已结束'};
  const actions={create:'登记候选人',edit:'更正候选人资料',interview:'安排面试','interview-result':'审核面试结果','offer-result':'审核录用及答复',handoff:'转入员工入职清单',close:'结束本次招聘',reconfirm:'重新核对录用依据',upload:'补充普通办理原件',report:'保存 Excel 与中文报告',adopt:'分配旧候选人记录',account:'核对候选人账号'};
  const events={registered:'登记候选人',application_corrected:'更正候选人资料',interview_scheduled:'安排面试',interview_passed:'审核面试通过',interview_rejected:'审核面试未通过',offer_accepted:'审核录用及接受答复',offer_declined:'登记未接受录用',evidence_reconfirmed:'重新核对录用依据',onboarding_handoff:'转入员工入职清单',closed:'结束招聘办理',original_uploaded:'补充普通办理依据'};
  const purposes={interview_result:'面试结果',offer_approval:'录用批准',offer_response:'候选人答复'};
  const val=(f,n)=>f.querySelector('[name="'+n+'"]')?.value??'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" value="'+esc(value)+'" type="'+type+'" '+extra+' '+(required?'required':'')+'></label>';
  const select=(label,name,rows,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(String(x.id)===String(value)?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const btn=(action,label,extra='')=>'<button type="button" data-office-recruitment="'+action+'" '+extra+'>'+esc(label)+'</button>';
  const td=(x,n=false)=>ui().td(x,n),table=(h,r)=>ui().table(h,r);
  function scope(dialog=false){const n=epoch,parent=OfficePeopleUI.scope(dialog);return ()=>n===epoch&&parent();}
  const live=c=>c&&c===context&&c.valid()&&c.form?.isConnected;
  function form(action,html,data={}){
    epoch++;openDialog(actions[action],'<form id="office-recruitment-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+html+'<label>办理说明<textarea name="reason" minlength="2" maxlength="500" required></textarea></label><label class="check-row"><input type="checkbox" required>我已核对本次候选人、办理决定和依据</label><button type="submit">保存本次办理</button></div></form>','office-people');
    context={action,result:action==='create'?null:current,row:action==='create'?null:current?.record,...data,form:$('#office-recruitment-form'),valid:scope(true),csrf:state.csrf};
  }
  async function render(value,parent){
    epoch++;profile=value;current=null;context=null;if(parent&&!parent())return;const valid=scope();if(!profile.admin)legacy=false;
    $('#page-actions').innerHTML=(profile.operator?btn('create',actions.create):'')+(profile.admin?btn('legacy',legacy?'返回已分配记录':'分配旧候选人记录'):'');
    $('#office-people-body').innerHTML='<p>此处办理面试、录用与入职交接。简历、证件、薪酬和健康材料使用受保护的人事资料入口。</p><form id="office-recruitment-search">'+input('编号、姓名或岗位','q',q,'search','maxlength="160"',false)+select('办理阶段','status',Object.entries(stages).map(([id,label])=>({id,label})),status,false)+'<button type="submit">查询</button></form><div id="office-recruitment-list"><p>正在读取可办理的招聘记录…</p></div>';
    const result=await api(base+'?'+new URLSearchParams({q,status,legacy:String(legacy)}),undefined,{},valid);if(!valid()||!result)return;records=result.items;
    $('#office-recruitment-list').innerHTML=table(['编号','候选人','岗位','当前阶段','办理'],records.map(x=>{const r=x.record,d=r.data;return '<tr>'+td(d.code)+td(d.name)+td(d.role)+td(stages[d.status])+'<td>'+btn(legacy?'adopt':'open',legacy?'核对并分配':'查看与办理','data-id="'+esc(r.id)+'"')+'</td></tr>';}));
  }
  async function open(id){
    epoch++;context=null;const valid=scope();
    const fresh=await api('/api/erp/office/people/profile',undefined,{},valid);if(!valid()||!fresh)return;profile=fresh;
    state.identity.roles=fresh.roles;applyOfficeNavigation();
    const result=await api(base+'/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!result)return;current=result;
    const r=result.record,d=r.data;let html='<div class="actions">'+result.actions.map(a=>btn('action',actions[a],'data-action="'+a+'"')).join(' ')+btn('action',actions.report,'data-action="report"')+(profile?.admin&&d.status!=='handed_off'?btn('account',actions.account):'')+'</div><p>'+esc(d.code+' · '+d.name+' · '+d.role)+' · '+esc(stages[d.status])+'</p>'+table(['登记日期','初次核对','面试日期','录用跟进','入职交接跟进'],['<tr>'+td(d.applied_on)+td(d.review_due)+td(d.interview_on)+td(d.offer_due)+td(d.handoff_due)+'</tr>']);
    if(result.account_needs_recheck)html+='<p>候选人姓名资料已更正，请管理员重新核对账号对应关系后继续办理。</p>';
    if(result.binding){const b=result.binding.data;html+='<p>'+(d.status==='handed_off'?'转入职时的账号依据：':'已核对账号：')+esc(b.display_name)+' · '+(b.active?'已关联':'已解除')+(b.active&&b.link_on_handoff?' · 已选择转员工后保留关联':'')+'</p>'+table(['日期','核对人','处理','原因'],b.history.map(x=>'<tr>'+td(x.at)+td(x.actor.display_name)+td(x.active?(x.link_on_handoff?'关联并在转员工时继承':'仅关联候选人'):'解除关联')+td(x.reason)+'</tr>'));}
    html+='<h3>录用和交接依据</h3><p>'+esc(result.basis.ready?(result.basis.all_originals?'三类普通办理原件已核对。':'原记录只有部分或编号依据，请补齐三类原件并由其他审批人重新核对后建立入职清单。'):result.basis.message)+'</p>';
    if(result.basis.handoff_message)html+='<p>'+esc(result.basis.handoff_message)+'</p>';
    if(result.employee)html+='<p>已建立员工 '+btn('employee',result.employee.data.code+' · '+result.employee.data.name,'data-id="'+esc(result.employee.id)+'"')+'，继续完成实际入职清单。</p>';
    else if(result.employee_link_pending)html+='<p>原员工关系待核对，请管理员检查员工档案的公司分配；原招聘记录继续保留。</p>';
    html+='<h3>本候选人的普通办理原件</h3><ul>'+result.originals.map(x=>x.error?'<li>'+esc(x.error)+'</li>':'<li>'+esc(purposes[x.purpose])+' · <a href="'+base+'/'+encodeURIComponent(id)+'/originals/'+encodeURIComponent(x.id)+'">'+esc(x.filename)+'</a> · '+esc(x.reason)+'</li>').join('')+'</ul><h3>面试、录用和交接轨迹</h3>'+table(['日期','办理','办理人','说明'],d.history.map(x=>'<tr>'+td(x.on)+td(events[x.action]||'招聘办理')+td(x.actor_identity?.display_name||x.actor||'原记录未分列')+td(x.note)+'</tr>'))+'<section id="office-recruitment-reports"><p>正在读取历史报告…</p></section>';
    html+='<p><button type="button" data-office-private-open data-domain="candidate" data-id="'+esc(id)+ '">核对私密资料</button></p>';
    openDialog('招聘与录用 · '+d.name,html,'office-people');const pin=scope(true),reports=await api(base+'/'+encodeURIComponent(id)+'/reports',undefined,{},pin);
    if(pin()&&reports)$('#office-recruitment-reports').innerHTML='<h3>历史报告</h3>'+table(['保存日期','下载'],reports.items.map(x=>'<tr>'+td(x.at)+'<td>'+['xlsx','html'].map(f=>'<a href="'+base+'/'+encodeURIComponent(id)+'/reports/'+encodeURIComponent(x.id)+'/'+f+'">'+(f==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>'));
  }
  function evidence(purpose,name){return '<fieldset><legend>'+esc(purposes[purpose])+'原件</legend>'+current.originals.filter(x=>!x.error&&x.purpose===purpose).map(x=>'<label><input name="'+name+'" type="checkbox" value="'+esc(x.id)+'">'+esc(x.filename)+'</label>').join('')+'</fieldset>';}
  function candidateForm(action){
    const d=action==='edit'?current.record.data:{};
    form(action,(action==='create'?input('候选人编号','code',(profile.mode==='production'?'REC-':'TEST-REC-')+key().replaceAll('-','').slice(0,12),'text','maxlength="39"'):'')+
      input('候选人姓名','name',d.name||'','text','maxlength="80"')+input('应聘岗位','role',d.role||'','text','maxlength="60"')+input('登记日期','applied_on',d.applied_on||today(),'date')+input('初次核对日期','review_due',d.review_due||today(),'date')+input('人才来源或人才库编号','source_reference',d.source_reference||'','text','maxlength="120"',false)+(profile.mode==='production'?'':'<p>当前为演示工作区，姓名请以“测试”开头。</p>'));
  }
  function actionForm(action){
    const d=current.record.data;
    if(action==='edit')return candidateForm(action);
    if(action==='upload')return form(action,select('普通原件用途','purpose',Object.entries(purposes).map(([id,label])=>({id,label})))+input('普通办理文件','file','','file','accept=".pdf,.png,.jpg,.jpeg,.docx,.txt"')+'<label><input type="checkbox" name="ordinary" required>文件为普通面试、录用批准或答复依据，不包含简历、证件、薪酬或健康资料</label>');
    if(action==='report')return form(action,'<p>保存本候选人面试、录用、交接与普通原件依据的新报告，旧报告继续保留。</p>');
    if(action==='close')return form(action,'<p>结束本次招聘办理并保留原决定、原件和全部经过；已转入员工的记录从员工档案继续办理。</p>');
    if(action==='interview')return form(action,input('面试日期','interview_on',today(),'date','min="'+esc(d.applied_on)+'"'));
    if(action==='interview-result')return form(action,select('审核后的面试结果','result',[{id:'passed',label:'通过'},{id:'rejected',label:'未通过'}],'passed')+input('结果日期','decided_on',today(),'date','min="'+esc(d.interview_on)+'" max="'+today()+'"')+'<div data-interview-passed>'+input('录用结果跟进日期','offer_due',today(),'date')+'</div>'+evidence('interview_result','evidence_ids'));
    if(action==='offer-result')return form(action,select('已核对的录用及答复','result',[{id:'accepted',label:'录用获批且候选人接受'},{id:'declined',label:'候选人未接受'}],'accepted')+input('答复日期','decided_on',today(),'date','max="'+today()+'"')+
      '<div data-offer-accepted>'+input('录用批准编号','approval_reference','','text','maxlength="300"')+input('候选人接受依据编号','acceptance_reference','','text','maxlength="300"')+input('入职交接跟进日期','handoff_due',today(),'date')+evidence('offer_approval','approval_evidence_ids')+'</div>'+evidence('offer_response','acceptance_evidence_ids'));
    if(action==='handoff')return form(action,input('新员工工号','employee_code',(profile.mode==='production'?'EMP-':'TEST-EMP-')+key().replaceAll('-','').slice(0,12),'text','maxlength="39"')+input('计划入职日期','start',today(),'date','min="'+esc(d.accepted_on)+'"')+input('试用期结束日期','probation_end',today(),'date')+'<p>建立待办入职清单，保留本次录用与接受依据；实际入职仍由其他审批人核对。</p>');
    if(action==='reconfirm')return form(action,'<p>对照原录用决定重新核对三类普通原件，保留原决定及上次核对依据。</p>'+evidence('interview_result','interview_evidence_ids')+evidence('offer_approval','approval_evidence_ids')+evidence('offer_response','acceptance_evidence_ids'));
  }
  async function accountForm(){
    const valid=scope(true),data=await api('/api/erp/office/people/directory',undefined,{},valid);if(!valid()||!data)return;
    const b=current.binding?.data;
    form('account','<p>仅对已有统一账号的候选人明确维护对应关系；请核对实际身份，不按姓名猜测。已转员工后从员工档案更正。</p>'+select('已登录过工作台的账号','actor',data.items.map(x=>({id:x.actor,label:x.display_name+' · '+x.actor.slice(-8)})),b?.actor||'')+
      select('本次处理','active',[{id:'yes',label:'关联或重新核对'},{id:'no',label:'解除当前关联'}],'yes')+'<label><input name="link_on_handoff" type="checkbox" '+(b?.link_on_handoff?'checked':'')+'>管理员确认：转入员工时，在本次交接中继承此账号关联</label>');
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-office-recruitment]');if(!b||b.disabled||state.page!=='office-people')return;event.preventDefault();
    (async()=>{
      const action=b.dataset.officeRecruitment;
      if(action==='create')candidateForm('create');
      else if(action==='legacy'){legacy=!legacy;q='';status='';await render(profile);}
      else if(action==='open')await open(b.dataset.id);
      else if(action==='action')actionForm(b.dataset.action);
      else if(action==='employee')await OfficeEmploymentUI.open(b.dataset.id);
      else if(action==='account')await accountForm();
      else if(action==='adopt'){const candidate=records.find(x=>x.record.id===b.dataset.id)?.record;if(candidate)form('adopt','<p>'+esc(candidate.data.code+' · '+candidate.data.name+' · '+candidate.data.role)+'。请确认原记录属于当前公司；分配不修改原候选人资料和历史。</p>',{row:candidate});}
    })().catch(error=>notice(error.message,true));
  });
  document.addEventListener('input',event=>{if(event.target.closest('#office-recruitment-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('change',event=>{
    const c=context;if(!event.target.closest('#office-recruitment-form')||!live(c)||c.form._saving)return;c.form.dataset.key=key();
    if(event.target.name==='result'){
      const node=c.form.querySelector(c.action==='interview-result'?'[data-interview-passed]':'[data-offer-accepted]');
      if(node){const enabled=val(c.form,'result')===(c.action==='interview-result'?'passed':'accepted');node.hidden=!enabled;node.querySelectorAll('input,select').forEach(x=>x.disabled=!enabled);}
    }
    if(c.action==='account'&&event.target.name==='active'){const node=c.form.elements.link_on_handoff;node.disabled=val(c.form,'active')==='no';if(node.disabled)node.checked=false;}
  });
  document.addEventListener('submit',event=>{
    const f=event.target;if(state.page!=='office-people'||!['office-recruitment-form','office-recruitment-search'].includes(f.id))return;event.preventDefault();
    if(f.id==='office-recruitment-search'){q=val(f,'q').trim();status=val(f,'status');render(profile).catch(error=>notice(error.message,true));return;}
    const c=context;if(!live(c)||f._saving)return;
    (async()=>{
      let fields={},version=c.row?.version||0,path=c.action==='create'?'':'/'+c.row.id+'/actions/'+c.action;
      const selected=name=>[...f.querySelectorAll('[name="'+name+'"]:checked')].map(x=>x.value);
      const requireProof=(name,label)=>{const ids=selected(name);if(!ids.length)throw Error('请由人事经办补齐并选择'+label+'普通原件。');return ids;};
      if(['create','edit'].includes(c.action)){fields=Object.fromEntries(['name','role','applied_on','review_due','source_reference'].map(n=>[n,val(f,n)]));if(c.action==='create')fields.code=val(f,'code');}
      if(c.action==='interview')fields={interview_on:val(f,'interview_on')};
      if(c.action==='interview-result')fields={result:val(f,'result'),decided_on:val(f,'decided_on'),offer_due:val(f,'result')==='passed'?val(f,'offer_due'):null,evidence_ids:requireProof('evidence_ids','面试结果')};
      if(c.action==='offer-result'){
        const accepted=val(f,'result')==='accepted';fields={result:val(f,'result'),decided_on:val(f,'decided_on'),approval_reference:accepted?val(f,'approval_reference'):'',acceptance_reference:accepted?val(f,'acceptance_reference'):'',handoff_due:accepted?val(f,'handoff_due'):null,
          approval_evidence_ids:accepted?requireProof('approval_evidence_ids','录用批准'):[],acceptance_evidence_ids:requireProof('acceptance_evidence_ids','候选人答复')};
      }
      if(c.action==='handoff')fields=Object.fromEntries(['employee_code','start','probation_end'].map(n=>[n,val(f,n)]));
      if(c.action==='reconfirm'){
        if(!c.result.basis.source_event_sha256)throw Error('原录用依据暂不可核对，请保留记录并联系人事负责人处理。');
        fields={expected_basis_sha256:c.result.basis.source_event_sha256,interview_evidence_ids:requireProof('interview_evidence_ids','面试结果'),approval_evidence_ids:requireProof('approval_evidence_ids','录用批准'),acceptance_evidence_ids:requireProof('acceptance_evidence_ids','候选人答复')};
      }
      if(c.action==='adopt')path='/'+c.row.id+'/adopt';
      if(c.action==='account'){path='/'+c.row.id+'/account';version=c.result.binding?.version||0;fields={actor:val(f,'actor'),active:val(f,'active')==='yes',link_on_handoff:Boolean(f.elements.link_on_handoff.checked),candidate_version:c.row.version};}
      if(c.action==='report')path='/'+c.row.id+'/reports';
      const body={key:f.dataset.key,version,reason:val(f,'reason'),fields};
      const frozen=[...f.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);f._saving=true;frozen.forEach(([x])=>x.disabled=true);
      try{
        let result;
        if(c.action==='upload'){
          const file=f.elements.file.files[0];if(!file)throw Error('请选择对应用途的普通办理原件。');
          const response=await fetch(base+'/'+c.row.id+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':c.csrf,'X-Command-Key':f.dataset.key,'X-Record-Version':String(c.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(body.reason),'X-Evidence-Purpose':val(f,'purpose'),'X-Confirm-Ordinary-Evidence':String(f.elements.ordinary.checked)},body:file});
          if(!live(c))return;result=await response.json();if(!live(c))return;if(!response.ok){if(response.status===401)showLogin();throw Error(typeof result.detail==='string'?result.detail:'招聘依据未保存，请刷新后核对。');}
        }else result=await api(base+path,body,{},c.valid);
        if(!live(c)||!result)return;const id=c.action==='create'?result.id:c.row.id;legacy=false;$('#detail').close();notice('招聘办理已保存，原决定、原件和处理经过继续保留。');await OfficePeopleUI.render();await open(id);
      }finally{f._saving=false;frozen.forEach(([x,disabled])=>x.disabled=disabled);}
    })().catch(error=>notice(error.message,true));
  });
  return {render,open,leave(){epoch++;current=null;context=null;profile=null;legacy=false;}};
})();
