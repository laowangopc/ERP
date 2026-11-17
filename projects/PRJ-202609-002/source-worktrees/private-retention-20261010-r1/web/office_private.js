'use strict';
window.OfficePrivateUI=(()=>{
  const base='/api/erp/office/people/private',key=()=>crypto.randomUUID();
  const td=(x,n=false)=>OfficeBusinessUI.td(x,n),table=(h,r)=>OfficeBusinessUI.table(h,r);
  const purposes={review:'查看与核对',upload:'上传与保管',export:'导出私密原件'};
  const states={active:'可使用',expired:'保管期限已到',stopped:'已停止使用',review_required:'待核对保管依据'};
  const categories={employee:{identity:'身份材料',payroll:'薪资材料',health:'健康材料',contact:'联系方式',other:'其他材料'},candidate:{resume:'简历',interview:'面试材料',offer:'录用材料',contact:'联系方式'}};
  const events={reauth_confirmed:'本人身份验证完成',upload:'上传原件',download:'下载原件',package:'导出原件包',retention:'调整保管依据',stop_use:'停止使用',visibility:'调整本人可见范围',lock:'锁定资料',unlock:'打开资料'};
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const options=(items,value)=>items.map(([id,label])=>'<option value="'+esc(id)+'" '+(String(id)===String(value)?'selected':'')+'>'+esc(label)+'</option>').join('');
  const select=(label,name,items,value)=>'<label>'+esc(label)+'<select name="'+name+'" required>'+options(items,value)+'</select></label>';
  const btn=(action,label,extra='')=>'<button type="button" data-office-private="'+action+'" '+extra+'>'+esc(label)+'</button>';
  const val=(f,name)=>f.querySelector('[name="'+name+'"]')?.value||'';
  let epoch=0,domain='employee',q='',current=null,context=null,timer=null,watch=null,privateDialog=null;
  const scope=(dialog=false)=>{const outer=OfficePeopleUI.scope(dialog),pin=epoch;return ()=>pin===epoch&&outer();};
  const path=c=>base+'/'+c.domain+'/'+encodeURIComponent(c.id);
  function stop(){clearTimeout(timer);clearInterval(watch);timer=null;watch=null;}
  function clear(){
    stop();epoch++;context=null;current=null;
    if(privateDialog!==null&&state.dialogOwner==='office-people'&&state.dialogGeneration===privateDialog){
      if($('#detail').open)$('#detail').close();
      $('#dialog-body').replaceChildren();
    }
    privateDialog=null;
  }
  function locked(c){
    stop();current={...c,originals:[],audit:[]};context=null;
    const choices=Object.entries(purposes).filter(([id])=>id==='review'||id==='upload'&&c.can_upload||id==='export'&&c.can_export);
    openDialog('私密资料 · '+c.subject.name,'<p>'+esc(c.subject.code)+' · 当前可核对 '+esc(c.count)+' 份原件。资料已锁定，请先验证本人身份。</p>'+
      '<form id="office-private-open">'+select('本次用途','purpose',choices,choices.some(([id])=>id===c.purpose)?c.purpose:'review')+
      '<label class="check-row"><input type="checkbox" required>我确认本次资料用途</label><button type="submit">验证身份并打开资料</button></form>','office-people');
    context={type:'unlock',current,form:$('#office-private-open'),valid:scope(true),csrf:state.csrf};
    privateDialog=state.dialogGeneration;
  }
  async function render(profile,valid){
    clear();
    const own=scope();
    const p=await api(base+'/profile',undefined,{},()=>valid()&&own());if(!valid()||!own()||!p)return;
    $('#page-actions').innerHTML='';
    $('#office-people-body').innerHTML='<p>资料按当前岗位和本人账号关联提供。上传后保留原件和历次更换记录。</p>'+
      '<form id="office-private-search" class="business-form-grid">'+select('人员类别','domain',[['employee','员工'],['candidate','候选人']],domain)+input('工号、编号或姓名','q',q,'search','maxlength="160"',false)+'<button type="submit">查询私密资料</button></form><div id="office-private-subjects"><p>正在读取可查看的人员…</p></div>';
    await list(own);
  }
  async function list(valid){
    const result=await api(base+'/subjects?'+new URLSearchParams({domain,q}),undefined,{},valid);if(!valid()||!result)return;
    $('#office-private-subjects').innerHTML=result.items.length?table(['工号或编号','姓名','资料'],result.items.map(r=>'<tr>'+td(r.code)+td(r.name)+'<td>'+btn('open','核对私密资料','data-id="'+esc(r.id)+'" data-domain="'+domain+'"')+'</td></tr>')):
      '<p>未找到当前账号可查看的人员。请核对查询条件，或请管理员核对人员与账号关联、私密资料岗位。</p>';
  }
  async function open(which,id,purpose='review'){
    clear();const valid=scope(),c={domain:which,id,purpose};
    const status=await api(path(c)+'/status?'+new URLSearchParams({purpose}),undefined,{},valid);if(!valid()||!status)return;
    Object.assign(c,status,{deadline:Date.now()+status.expires_in*1000});current=c;
    if(!status.unlocked){locked(c);return;}
    const result=await api(path(c)+'?'+new URLSearchParams({purpose}),undefined,{},valid);if(!valid()||!result)return;
    Object.assign(c,result);current=c;
    let html='<p>'+esc(c.subject.code+' · '+c.subject.name)+' · '+esc(purposes[purpose])+' · <span id="office-private-time"></span></p><div class="actions">'+btn('lock','锁定资料')+
      (purpose==='upload'&&c.can_upload?btn('upload','上传新原件'):'')+(purpose==='export'&&c.can_export?btn('package','下载私密原件包'):'')+
      (c.can_upload&&purpose!=='upload'?btn('purpose','切换至上传与保管','data-purpose="upload"'):'')+
      (c.can_export&&purpose!=='export'?btn('purpose','切换至导出','data-purpose="export"'):'')+
      (purpose!=='review'?btn('purpose','切换至查看与核对','data-purpose="review"'):'')+'</div>'+
      table(['原件','分类','版本','使用情况','可见范围','办理'],result.originals.map(r=>'<tr>'+td(r.filename)+td(categories[which][r.category]||'原分类')+td(r.version,true)+td(states[r.retention_state]||'待核对')+td(c.staff?(r.office_employee_visible?'本人及私密岗位可见':'仅私密岗位可见'):'本人可见')+
        '<td>'+(r.retention_state==='active'?btn('download','下载原件','data-original="'+esc(r.id)+'"'):'')+
        (purpose==='upload'&&r.status==='retained'&&(c.staff||r.office_personal_submission)?btn('replace','更换并保留原件','data-original="'+esc(r.id)+'"'):'')+
        (purpose==='upload'&&c.staff?btn('retention','核对保管依据','data-original="'+esc(r.id)+'"')+btn('visibility','调整本人可见范围','data-original="'+esc(r.id)+'"')+btn('stop','停止使用','data-original="'+esc(r.id)+'"'):'')+'</td></tr>'))+
      '<h3>资料处理记录</h3>'+table(['时间','处理事项',...(c.staff?['办理人']:[])],result.audit.map(r=>'<tr>'+td(r.at)+td(events[r.action]||'原处理记录')+(c.staff?td(r.actor_identity?.display_name||'原记录账号'):'')+'</tr>'));
    openDialog('私密资料 · '+c.subject.name,html,'office-people');
    privateDialog=state.dialogGeneration;
    monitor(c);
  }
  function monitor(c){
    const pin=scope(true),deadline=c.deadline;
    const tick=()=>{if(pin()&&$('#office-private-time'))$('#office-private-time').textContent='约 '+Math.max(0,Math.ceil((deadline-Date.now())/1000))+' 秒后锁定';};
    tick();timer=setTimeout(()=>{if(pin()){epoch++;locked(c);}},Math.max(0,deadline-Date.now()));
    watch=setInterval(async()=>{
      if(!pin()){stop();return;}
      tick();
      try{const status=await api(path(c)+'/status?'+new URLSearchParams({purpose:c.purpose}),undefined,{},pin);if(pin()&&status&&!status.unlocked){epoch++;locked(c);}}
      catch{if(pin()){epoch++;locked(c);}}
    },15000);
  }
  const retentionFields=(value={},personal=false)=>input('资料使用用途','purpose',value.purpose||'','text','minlength="2" maxlength="500"')+
    select('保管依据','basis',personal?[['consent','本人同意']]:[['consent','已核对本人同意'],['verified_other','已核对的其他依据']],value.basis||'consent')+
    input('同意材料或其他依据编号','basis_reference',value.basis_reference||'','text','minlength="2" maxlength="1000"')+
    input('保管至','retain_until',value.retain_until||'','date')+'<label class="check-row"><input name="consent_confirmed" type="checkbox" '+(value.consent_confirmed?'checked':'')+'>已核对资料本人的同意范围</label>';
  function form(type,original=null){
    const c=current;stop();epoch++;let html='';
    if(type==='upload'||type==='replace'){
      html=input('私密原件','file','','file','accept=".pdf,.png,.jpg,.jpeg,.docx,.txt"')+
        select('材料分类','category',Object.entries(categories[c.domain]),original?.category||Object.keys(categories[c.domain])[0])+
        (c.staff?'<label class="check-row"><input name="employee_visible" type="checkbox">向资料本人提供此原件</label>':'<p>本人提交的资料可由本人和获授权的私密资料岗位核对。</p>')+
        (original?'<p>本次更换保留原件“'+esc(original.filename)+'”及原版本。</p>':'')+retentionFields({},!c.staff);
    }else if(type==='retention')html=retentionFields(original.retention||{});
    else if(type==='visibility')html='<p>'+esc(original.filename)+'。调整只影响本人能否查看，原件、保管依据和历史继续保留。</p>'+select('本人可见范围','visible',[['yes','向资料本人提供'],['no','仅私密资料岗位可见']],original.office_employee_visible?'yes':'no');
    else html='<p>停止使用后原件继续保留，暂不能下载。恢复使用需重新核对保管依据与期限。</p>';
    openDialog(type==='stop'?'停止使用私密原件':type==='retention'?'核对私密原件保管依据':type==='visibility'?'调整原件本人可见范围':'提交私密原件',
      '<form id="office-private-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+html+
      '<label>办理说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><label class="check-row"><input type="checkbox" required>我已核对人员、资料和本次保管信息</label><button type="submit">保存本次办理</button></div></form>','office-people');
    context={type,original,current:c,form:$('#office-private-form'),csrf:state.csrf,valid:scope(true)};
    privateDialog=state.dialogGeneration;
    monitor(c);
  }
  async function download(c,suffix,filename,valid,csrf){
    const response=await fetch(path(c)+suffix,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify({key:key()})});
    if(!valid())return;
    if(!response.ok){const value=await response.json();throw Error(typeof value.detail==='string'?value.detail:'下载未完成，请重新打开资料。');}
    const blob=await response.blob();if(!valid())return;
    const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=filename;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  document.addEventListener('click',event=>{
    const external=event.target.closest('[data-office-private-open]');
    if(external&&state.page==='office-people'){event.preventDefault();OfficePeopleUI.openPrivate(external.dataset.domain,external.dataset.id).catch(e=>notice(e.message,true));return;}
    const b=event.target.closest('[data-office-private]');if(!b||b.disabled||state.page!=='office-people')return;event.preventDefault();
    (async()=>{
      const action=b.dataset.officePrivate;
      if(action==='open')return open(b.dataset.domain,b.dataset.id);
      if(!current)return;
      const c=current;
      if(action==='purpose')return open(c.domain,c.id,b.dataset.purpose);
      if(action==='lock'){const valid=scope(true);await api(path(c)+'/lock',{}, {},valid);if(valid()){epoch++;locked(c);}return;}
      if(action==='upload'){form('upload');return;}
      const original=c.originals.find(x=>x.id===b.dataset.original);
      if(['replace','retention','stop','visibility'].includes(action)&&original){form(action,original);return;}
      const valid=scope(true),csrf=state.csrf;b.disabled=true;
      try{
        if(action==='download'&&original)await download(c,'/originals/'+original.id+'/download?'+new URLSearchParams({purpose:c.purpose}),original.filename,valid,csrf);
        if(action==='package')await download(c,'/package','私密资料-'+c.subject.code+'.zip',valid,csrf);
        if(valid())await open(c.domain,c.id,c.purpose);
      }finally{if(b.isConnected)b.disabled=false;}
    })().catch(e=>notice(e.message,true));
  });
  const live=c=>c===context&&c?.valid()&&c.form.isConnected;
  document.addEventListener('input',event=>{if(event.target.closest('#office-private-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('change',event=>{if(event.target.closest('#office-private-form')&&live(context)&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('submit',event=>{
    const f=event.target;
    if(state.page!=='office-people'||!['office-private-search','office-private-open','office-private-form'].includes(f.id))return;
    event.preventDefault();
    (async()=>{
      if(f.id==='office-private-search'){domain=val(f,'domain');q=val(f,'q').trim();epoch++;await list(scope());return;}
      const c=context;if(!live(c)||f._saving)return;
      const frozen=[...f.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);
      f._saving=true;frozen.forEach(([x])=>x.disabled=true);
      try{
        if(c.type==='unlock'){
          const result=await api(path(c.current)+'/unlock',{purpose:val(f,'purpose'),confirmed:true},{},c.valid);
          if(live(c)&&result?.redirect==='/api/identity/fresh')location.assign(result.redirect);
          return;
        }
        let result;
        const reason=val(f,'reason'),retention={purpose:val(f,'purpose'),basis:val(f,'basis'),basis_reference:val(f,'basis_reference'),retain_until:val(f,'retain_until'),consent_confirmed:Boolean(f.elements.consent_confirmed?.checked),confirmed:true};
        if(c.type==='upload'||c.type==='replace'){
          const file=f.elements.file.files[0];if(!file)throw Error('请选择本次私密原件。');
          const body={key:f.dataset.key,version:c.current.subject.version,filename:file.name,reason,category:val(f,'category'),confirmed:true,retention,
            employee_visible:Boolean(f.elements.employee_visible?.checked),replace_id:c.original?.id||null,replace_version:c.original?.version||null};
          const response=await fetch(path(c.current)+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':c.csrf,'X-Private-Metadata':encodeURIComponent(JSON.stringify(body))},body:file});
          if(!live(c))return;result=await response.json();if(!response.ok)throw Error(typeof result.detail==='string'?result.detail:'资料未保存，请重新打开后核对。');
        }else if(c.type==='visibility'){
          result=await api(path(c.current)+'/originals/'+c.original.id+'/visibility',
            {key:f.dataset.key,version:c.original.version,reason,visible:val(f,'visible')==='yes',confirmed:true},{},c.valid);
        }else{
          const body={key:f.dataset.key,version:c.original.version,reason,...(c.type==='stop'?{confirmed:true}:{retention})};
          result=await api(path(c.current)+'/originals/'+c.original.id+'/retention'+(c.type==='stop'?'/stop':''),body,{},c.valid);
        }
        if(live(c)&&result){notice('本次办理已保存，原件和修改记录继续保留。');await open(c.current.domain,c.current.id,c.current.purpose);}
      }finally{f._saving=false;frozen.forEach(([x,disabled])=>{if(x.isConnected)x.disabled=disabled;});}
    })().catch(e=>notice(e.message,true));
  });
  async function resume(){
    const p=new URLSearchParams(location.hash.slice(1)),which=p.get('office_private'),id=p.get('subject'),purpose=p.get('purpose');
    if(!['employee','candidate'].includes(which)||!(/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i).test(id||'')||!Object.keys(purposes).includes(purpose))return false;
    history.replaceState(null,'',location.pathname+location.search);
    state.navigationGeneration++;state.page='office-people';
    await OfficePeopleUI.openPrivate(which,id,purpose);return true;
  }
  document.addEventListener('close',event=>{
    if(event.target===$('#detail')&&!$('#detail').open&&privateDialog===state.dialogGeneration)clear();
  },true);
  window.addEventListener('pagehide',clear);
  return {render,open,resume,leave:clear};
})();
