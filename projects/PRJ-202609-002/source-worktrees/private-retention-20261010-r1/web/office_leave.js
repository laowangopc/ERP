'use strict';
window.OfficeLeaveUI=(()=>{
  const base='/api/erp/office/people/leave-balances',key=()=>crypto.randomUUID(),ui=()=>OfficeBusinessUI;
  let epoch=0,profile=null,current=null,context=null,q='',year=String(new Date().getFullYear());
  const states={draft:'待核准额度',approved:'办理中',closed:'已关账'};
  const actions={create:'登记假额账户',edit:'更正待核准额度',upload:'上传额度依据',approve:'核准额度',adjust:'调整额度','credit-review':'重新核对额度依据',allocate:'核对请假归属',exclude:'登记未计入依据','release-allocation':'解除归属','release-exclusion':'解除排除',reconcile:'确认余额核对',close:'确认关账',reopen:'重开更正',report:'保存 Excel 与中文报告'};
  const events={draft:'登记待核准额度',edited:'更正待核准额度',approved:'核准额度',adjusted:'调整额度','credit.evidence-reviewed':'重新核对额度依据','allocation.reviewed':'核对请假归属','source.excluded':'登记未计入依据','allocation.released':'解除归属','exclusion.released':'解除排除',reconciled:'确认余额核对',closed:'确认关账',reopened:'重开更正','original.uploaded':'上传额度依据'};
  const val=(f,n)=>f.querySelector('[name="'+n+'"]')?.value??'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" value="'+esc(value)+'" type="'+type+'" '+extra+' '+(required?'required':'')+'></label>';
  const select=(label,name,rows,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(String(value)===String(x.id)?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const btn=(action,label,extra='')=>'<button type="button" data-office-leave="'+action+'" '+extra+'>'+esc(label)+'</button>';
  const td=(x,n=false)=>ui().td(x,n),table=(h,r)=>ui().table(h,r);
  function scope(dialog=false){const n=epoch,parent=OfficePeopleUI.scope(dialog);return ()=>epoch===n&&parent();}
  const live=c=>c&&c===context&&c.valid()&&c.form?.isConnected;
  const can=a=>current?.actions.includes(a);
  const disposition=x=>({assigned:'已归属',excluded:'未计入',unclassified:'待明确归属'}[x]||'待核对');
  function form(action,html,data={}){
    epoch++;openDialog(actions[action],'<form id="office-leave-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+html+'<label>办理说明<textarea name="reason" minlength="2" maxlength="500" required></textarea></label><label class="check-row"><input type="checkbox" required>我已核对本次员工、天数、来源和依据</label><button type="submit">保存本次办理</button></div></form>','office-people');
    context={action,result:action==='create'?null:current,row:action==='create'?null:current?.record,...data,form:$('#office-leave-form'),valid:scope(true),csrf:state.csrf};
  }
  async function render(value,parent){
    epoch++;profile=value;context=null;current=null;const valid=scope();if(parent&&!parent())return;
    $('#page-actions').innerHTML=profile.operator?btn('create',actions.create):'';
    $('#office-people-body').innerHTML='<p>按公司已核准假额登记；申请、批准占用和实际使用分别核对。</p><form id="office-leave-search">'+input('账户编号或假类','q',q,'search','maxlength="160"',false)+input('额度期间涉及年份','year',year,'number','min="1900" max="2200" step="1"',false)+'<button type="submit">查询</button></form><div id="office-leave-list"><p>正在读取可查看的假额…</p></div>';
    const params=new URLSearchParams({q});if(year)params.set('year',year);
    const data=await api(base+'?'+params,undefined,{},valid);if(!valid()||!data)return;
    $('#office-leave-list').innerHTML=table(['员工','账户与假类','期间','状态','核准天数','已用','占用','可用','办理'],data.items.map(x=>{const r=x.record,d=r.data,b=x.balance;return '<tr>'+td(x.employee.data.name)+td(d.code+' · '+d.label)+td(d.starts_on+' 至 '+d.ends_on)+td(states[d.status])+td(b.approved_days,true)+td(b.used_days,true)+td(b.reserved_days,true)+td(d.status==='closed'?'已关账':x.allocation_open?b.available_days:'待核对',true)+'<td>'+btn('open','查看与办理','data-id="'+esc(r.id)+'"')+'</td></tr>';}));
  }
  async function open(id){
    epoch++;context=null;const valid=scope(),result=await api(base+'/'+encodeURIComponent(id),undefined,{},valid);if(!valid()||!result)return;current=result;
    const r=result.record,d=r.data,b=result.balance;
    let html='<div class="actions">'+result.actions.filter(a=>['edit','upload','approve','adjust','reconcile','close','reopen'].includes(a)).map(a=>btn('action',actions[a],'data-action="'+a+'"')).join(' ')+btn('action',actions.report,'data-action="report"')+'</div><p>'+esc(result.employee.data.name+' · '+d.code+' · '+d.label)+' · '+esc(states[d.status])+'</p><p>'+esc(d.starts_on+' 至 '+d.ends_on)+'</p>'+table(['核准天数','实际已用','批准占用',d.status==='closed'?'关账未用余量':'当前可用'],['<tr>'+td(b.approved_days,true)+td(b.used_days,true)+td(b.reserved_days,true)+td(d.status==='closed'?(b.verified?b.ledger_remaining_days:'待重核'):result.allocation_open?b.available_days:'待核对，不确认可用',true)+'</tr>'])+'<ul>'+result.issues.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul>';
    html+='<h3>原请假与跨账户核对</h3>'+table(['原请假','期间及数量','本账户处理','各账户已登记归属','需核对事项','办理'],result.sources.map(x=>{
      const source=x.source?.data,a=d.allocations?.[x.request_id],e=d.exclusions?.[x.request_id];
      return '<tr><td>'+(source?btn('time',source.code,'data-id="'+esc(x.request_id)+'"'):'来源待核对')+'</td>'+td(source?source.starts_on+' 至 '+source.ends_on+' · '+x.quantity+' 天':'请核对原申请')+td(disposition(x.disposition)+(x.account_days?' · '+x.account_days+' 天':'')+(x.basis_note?' · '+x.basis_note:''))+'<td>'+x.peers.map(p=>btn('open',p.code+'：'+p.days+' 天（'+(p.stage==='used'?'已用':'占用')+'）','data-id="'+esc(p.account_id)+'"')).join(' ')+'</td>'+td(x.problems.join('；')||'已核对')+'<td>'+
        (can('allocate')&&source&&['approved','recorded'].includes(source.status)?btn('source-action','核对归属','data-action="allocate" data-id="'+esc(x.request_id)+'"'):'')+
        (can('exclude')&&source?btn('source-action','未计入本账户','data-action="exclude" data-id="'+esc(x.request_id)+'"'):'')+
        (can('release-allocation')&&a?.state==='active'?btn('source-action','解除归属','data-action="release-allocation" data-id="'+esc(x.request_id)+'"'):'')+
        (can('release-exclusion')&&e?.state==='active'?btn('source-action','解除排除','data-action="release-exclusion" data-id="'+esc(x.request_id)+'"'):'')+'</td></tr>';
    }));
    if(result.staff)html+='<h3>额度批准与调整</h3>'+table(['日期','事项','天数','批准依据','办理'],d.credits.map(x=>'<tr>'+td(x.on)+td(x.kind==='opening'?'初始核准':'额度调整')+td(x.days,true)+td(x.reference)+'<td>'+(can('credit-review')?btn('credit','重新核对依据','data-id="'+esc(x.id)+'"'):'')+'</td></tr>'));
    html+='<h3>本账户依据原件</h3><ul>'+result.originals.map(x=>x.error?'<li>'+esc(x.error)+'</li>':'<li><a href="'+base+'/'+encodeURIComponent(r.id)+'/originals/'+encodeURIComponent(x.id)+'">'+esc(x.filename)+'</a> · '+esc(x.reason)+(result.staff?' · '+(x.office_employee_visible?'本人可见':'仅人事办理可见'):'')+'</li>').join('')+'</ul><h3>修改与审批轨迹</h3>'+table(['日期','办理','办理人','说明'],d.history.map(x=>'<tr>'+td(x.on)+td(events[x.action]||'额度办理')+td(x.actor_identity?.display_name||x.actor||'原记录未分列')+td(x.note||'本人进度未列内部意见')+'</tr>'))+'<section id="office-leave-reports"><p>正在读取历史报告…</p></section>';
    openDialog('假额与请假归属 · '+d.label,html,'office-people');const pin=scope(true),reports=await api(base+'/'+encodeURIComponent(id)+'/reports',undefined,{},pin);
    if(pin()&&reports)$('#office-leave-reports').innerHTML='<h3>历史报告</h3>'+table(['保存日期','范围','下载'],reports.items.map(x=>'<tr>'+td(x.at)+td(x.audience==='self'?'本人进度':'人事办理')+'<td>'+['xlsx','html'].map(f=>'<a href="'+base+'/'+encodeURIComponent(id)+'/reports/'+encodeURIComponent(x.id)+'/'+f+'">'+(f==='xlsx'?'Excel':'中文报告')+'</a>').join(' · ')+'</td></tr>'));
  }
  function evidence(){return '<fieldset><legend>本账户的实际依据原件</legend>'+current.originals.filter(x=>!x.error).map(x=>'<label><input type="checkbox" name="evidence_ids" value="'+esc(x.id)+'">'+esc(x.filename)+'</label>').join('')+'</fieldset>'+input('批准或核对依据编号','reference','','text','maxlength="200"');}
  async function accountForm(action){
    const edit=action==='edit',d=edit?current.record.data:{};let html='';
    if(!edit){
      const valid=scope(),data=await api('/api/erp/office/people/employees',undefined,{},valid);if(!valid()||!data)return;
      html=select('员工','employee_id',data.items.map(x=>({id:x.id,label:x.data.code+' · '+x.data.name})),profile.employee?.id||'')+input('账户编号','code',(profile.mode==='production'?'LB-':'TEST-LB-')+key().replaceAll('-','').slice(0,12),'text','maxlength="39"');
    }
    const y=String(new Date().getFullYear());
    form(action,html+input('公司核准假类','label',d.label||'','text','maxlength="60"')+input('额度开始日期','starts_on',d.starts_on||y+'-01-01','date')+input('额度结束日期','ends_on',d.ends_on||y+'-12-31','date')+input('待核准天数','opening_days',d.opening_days??'','number','min="0" step="0.01"')+input('额度制度或批准依据编号','reference',d.reference||'','text','maxlength="200"')+'<p>同一员工、同一假类及重叠期间使用原账户。核准前的天数不作为可用额度。</p>');
  }
  function actionForm(action,source=null,credit_id=null){
    if(['create','edit'].includes(action))return accountForm(action);
    if(action==='upload')return form(action,input('本账户依据','file','','file','accept=".pdf,.png,.jpg,.jpeg,.docx,.txt"')+(current.staff?'<label><input type="checkbox" name="employee_visible">向员工本人提供此依据</label>':'<p>本人上传的依据可由本人及已授权的人事经办核对。</p>'));
    if(action==='report')return form(action,'<p>保存本次额度、原请假、归属核对及处理轨迹的新报告，保留旧报告。</p>');
    let html='';
    if(action==='adjust')html=input('调整天数','days','','number','step="0.01"')+'<p>增加填正数、减少填负数；已用及占用仍按原依据保留。</p>';
    if(action==='allocate'){
      const d=current.record.data,s=source.source.data,starts=d.starts_on>s.starts_on?d.starts_on:s.starts_on,ends=d.ends_on<s.ends_on?d.ends_on:s.ends_on;
      html='<p>'+esc(s.code)+' · 请假 '+esc(source.quantity)+' 天</p>'+input('归属开始日期','starts_on',starts,'date')+input('归属结束日期','ends_on',ends,'date')+input('本账户归属天数','days',d.allocations?.[source.request_id]?.days??(starts===s.starts_on&&ends===s.ends_on?source.quantity:''),'number','min="0.01" step="0.01"')+'<p>跨期间请明确本账户实际天数；各账户合计不能超过原请假，不按自然日自动拆分。</p>';
    }
    if(action==='exclude')html='<p>说明 '+esc(source.source.data.code)+' 未计入本账户的原因，并选择实际依据。原申请和其他账户归属继续保留。</p>';
    if(action.startsWith('release-'))html='<p>解除本账户的该项登记，保留原归属或排除依据及处理记录。</p>';
    if(action==='reconcile')html='<p>请逐项核对本账户当前额度、请假归属及排除原因后保存。</p>';
    if(action==='close')html='<p>请在额度期间结束且占用已处理后，依据当前余额核对结果确认关账。关账后保留余量记录，后续更正需重开。</p>';
    if(action==='reopen')html='<p>保留原关账记录和报告，填写原因后重新办理，并重新核对后续更正。</p>';
    form(action,html+evidence(),{source,credit_id});
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-office-leave]');if(!b||b.disabled||state.page!=='office-people')return;event.preventDefault();
    (async()=>{
      const action=b.dataset.officeLeave;
      if(action==='open')await open(b.dataset.id);
      else if(action==='create')await accountForm('create');
      else if(action==='action')await actionForm(b.dataset.action);
      else if(action==='time')await OfficePeopleUI.open(b.dataset.id);
      else if(action==='source-action'){const source=current.sources.find(x=>x.request_id===b.dataset.id);if(source)await actionForm(b.dataset.action,source);}
      else if(action==='credit')await actionForm('credit-review',null,b.dataset.id);
    })().catch(error=>notice(error.message,true));
  });
  document.addEventListener('input',event=>{if(event.target.closest('#office-leave-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('change',event=>{if(event.target.closest('#office-leave-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('submit',event=>{
    const f=event.target;if(state.page!=='office-people'||!['office-leave-search','office-leave-form'].includes(f.id))return;event.preventDefault();
    if(f.id==='office-leave-search'){q=val(f,'q').trim();year=val(f,'year');render(profile).catch(error=>notice(error.message,true));return;}
    const c=context;if(!live(c)||f._saving)return;
    (async()=>{
      let fields={},path='/'+(c.row?.id||'')+'/actions/'+c.action;
      if(['create','edit'].includes(c.action)){
        fields=Object.fromEntries(['label','starts_on','ends_on','opening_days','reference'].map(n=>[n,val(f,n)]));
        if(c.action==='create'){Object.assign(fields,{employee_id:val(f,'employee_id'),code:val(f,'code')});path='';}
      }else if(!['upload','report'].includes(c.action)){
        const evidence_ids=[...f.querySelectorAll('[name="evidence_ids"]:checked')].map(x=>x.value);if(!evidence_ids.length)throw Error('请由人事经办先上传本账户实际依据，再选择本次核对的原件。');
        fields={evidence_ids,reference:val(f,'reference')};
        if(['adjust','allocate'].includes(c.action))fields.days=val(f,'days');
        if(['allocate','exclude'].includes(c.action))Object.assign(fields,{request_id:c.source.request_id,request_version:c.source.source_version});
        if(c.action==='allocate')Object.assign(fields,{starts_on:val(f,'starts_on'),ends_on:val(f,'ends_on')});
        if(c.action.startsWith('release-'))fields.request_id=c.source.request_id;
        if(c.action==='credit-review')fields.credit_id=c.credit_id;
        if(['reconcile','close'].includes(c.action))fields.fingerprint=c.result.fingerprint;
      }
      if(c.action==='report')path='/'+c.row.id+'/reports';
      const body={key:f.dataset.key,version:c.row?.version||0,reason:val(f,'reason'),fields};
      const frozen=[...f.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);f._saving=true;frozen.forEach(([x])=>x.disabled=true);
      try{
        let result;
        if(c.action==='upload'){
          const file=f.elements.file.files[0];if(!file)throw Error('请选择本账户的依据文件。');
          const response=await fetch(base+'/'+c.row.id+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':c.csrf,'X-Command-Key':f.dataset.key,'X-Record-Version':String(c.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(body.reason),'X-Employee-Visible':String(Boolean(f.elements.employee_visible?.checked))},body:file});
          if(!live(c))return;result=await response.json();if(!live(c))return;if(!response.ok){if(response.status===401)showLogin();throw Error(typeof result.detail==='string'?result.detail:'依据未保存，请刷新后核对。');}
        }else result=await api(base+path,body,{},c.valid);
        if(!live(c)||!result)return;const id=c.row?.id||result.id;$('#detail').close();notice('额度办理已保存，原账户、修改及审批记录继续保留。');await OfficePeopleUI.render();await open(id);
      }finally{f._saving=false;frozen.forEach(([x,disabled])=>x.disabled=disabled);}
    })().catch(error=>notice(error.message,true));
  });
  return {render,open,leave(){epoch++;current=null;context=null;profile=null;}};
})();
