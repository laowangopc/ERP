'use strict';
// Calendar reminders are not business results. Each period requires fresh inputs.
// 周期安排 is drawn by React pages (frontend/src/pages/WorkflowRecurring.tsx): the list in
// #content and the schedule, period and form pages in #dialog-body. This module still reads,
// checks ownership, builds every text and sends every write; buttons keep data-rc/data-id and
// forms keep their ids and field names, so the listeners below still own them.
const WorkflowRecurringUI = (() => {
  const domains={finance:'财务',legal:'法务',people:'人力',admin:'行政'};
  const rules={draft:'待核对启用',active:'持续生成待办',paused:'已暂停',exhausted:'期次已生成，仍需办理',retired:'已停用'};
  const periods={waiting:'待核对本期',started:'已建立办理记录',skipped:'本期已说明不办理'};
  const units={daily:'天',weekly:'周',monthly:'月',yearly:'年'};
  const names={activate:'启用周期',pause:'暂停周期',resume:'恢复周期',retire:'停用周期',retarget:'重新核对流程版本'};
  const effects={activate:'启用后，到期事项会加入待办。每一期仍需重新核对对象和材料，不会自动办理。',
    pause:'暂停期间不生成新期次，已有办理记录继续保留。恢复后会补齐暂停期间的到期事项。',
    resume:'恢复后会补齐暂停期间的到期事项，每一期仍需单独核对。',
    retire:'停用后不再生成或开始新期次，已建立的办理记录仍可继续。要改变周期，请另建安排。',
    retarget:'仅更换尚未开始的期次及后续安排。已经建立的办理记录仍使用原版本，不会改写原材料或确认。'};
  const s={active:false,domain:'admin',view:0,detail:0,owner:null,rows:[],templates:[],record:null,period:null,spec:null};
  const base=domain=>'/api/workflows/'+domain;
  const button=(label,action,id='',primary=false)=>`<button type="button" data-rc="${action}" data-id="${esc(id)}"${primary?' class="primary"':''}>${esc(label)}</button>`;
  const dialogPages=['workflow-recurring-schedule','workflow-recurring-period','workflow-recurring-form'];
  const bridge=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const unmountDialogs=()=>dialogPages.forEach(page=>bridge()?.unmount(page));
  function mount(page,host,props){
    const react=bridge();
    if(!react?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}
    react.mount(page,host,props);return true;
  }
  const rc=(label,action,id='',primary=false)=>({label,rc:action,id:String(id??''),primary});
  const historyItem=(text,note,at,actor)=>({text:text+(note?'：'+note:''),meta:String(at??'')+' · '+String(actor??'')});
  const validRow=(row,kind,id=null)=>row&&row.kind===kind&&typeof row.id==='string'&&(!id||row.id===id)&&Number.isInteger(row.version)&&row.version>0&&row.data;
  const currentView=owner=>s.active&&owner.view===s.view&&owner.domain===s.domain&&state.page==='workflows'&&
    state.csrf===owner.csrf&&state.navigationGeneration===owner.navigation&&!$('#workspace')?.hidden;
  const current=owner=>currentView(owner)&&owner.detail===s.detail&&owner.dialog===state.dialogGeneration&&
    (!owner.opened||$('#detail')?.open)&&state.dialogOwner==='workflow-recurring';
  function invalidate(){
    s.active=false;++s.view;++s.detail;s.owner=null;bridge()?.unmount('workflow-recurring');
    if(state.dialogOwner==='workflow-recurring'&&$('#detail')?.open)$('#detail').close();
  }
  function viewOwner(){return {view:s.view,domain:s.domain,csrf:state.csrf,navigation:state.navigationGeneration};}
  function owner(){const value={...viewOwner(),detail:++s.detail,dialog:state.dialogGeneration,opened:false};s.owner=value;return value;}
  function show(value,title,html){
    if(!currentView(value)||value.detail!==s.detail)return false;
    if(value.opened&&!current(value))return false;
    unmountDialogs();openDialog(title,html,'workflow-recurring');value.dialog=state.dialogGeneration;value.opened=true;return true;
  }
  function showPage(value,title,page,props){return show(value,title,'')&&mount(page,$('#dialog-body'),props);}
  const read=(value,path)=>api(path,undefined,{},()=>current(value));
  const failRead=(value,action,id)=>show(value,'资料尚未读取',`<p role="status">请检查连接后重新读取，已有记录不会改变。</p>${button('重新读取',action,id)}`);
  function paintList(phase='ready'){
    const domain=s.domain;
    mount('workflow-recurring',$('#content'),{domain,state:phase,domains:Object.entries(domains).map(([value,label])=>({value,label})),title:domains[domain]+'周期安排',
      rows:phase!=='ready'?[]:s.rows.map(row=>{const d=row.data;return {id:row.id,name:String(d.name??''),status:rules[d.status]||'待核对',
        cadence:`每 ${d.interval} ${units[d.cadence]||'待核对'}一次`,responsible:String(d.responsible??''),stale:row.template_check?.valid===false,
        meta:`${d.template_name} · 第 ${d.template_revision} 版 · 已生成 ${d.generated_count} 期${row.next_due?' · 下一期 '+row.next_due:''}`};})});
  }
  async function render(domain=s.domain,refresh=false){
    if(!Object.hasOwn(domains,domain))return false;
    invalidate();s.active=true;s.domain=domain;const view=viewOwner();
    heading('按周期，提前安排下一次','到期只生成待办；每期材料和实际结果都需重新核对。',button('新增周期安排','new','',true));
    paintList('loading');
    try{
      if(refresh){await api('/api/reminders/'+domain+'/refresh',{}, {},()=>currentView(view));if(!currentView(view))return false;}
      const [rows,templates]=await Promise.all([api(base(domain)+'/schedules',undefined,{},()=>currentView(view)),
        api(base(domain)+'/templates',undefined,{},()=>currentView(view))]);
      if(!currentView(view))return false;
      if(!Array.isArray(rows)||!rows.every(row=>validRow(row,'workflow_schedule'))||!Array.isArray(templates))throw Error('Unreadable schedule response');
      s.rows=rows;s.templates=templates;
      paintList();return true;
    }catch(error){if(currentView(view))paintList('error');return false;}
  }
  function updateList(row){
    const existing=s.rows.findIndex(item=>item.id===row.id);
    if(existing<0)s.rows.unshift(row);else s.rows[existing]=row;
    paintList();
  }
  function settings(row=null){
    const d=row?.data||{},active=s.templates.filter(t=>validRow(t,'workflow_template')&&t.data.status==='active');
    if(!active.length){show(owner(),'尚无可用流程模板','<p>请先返回流程办理，核对并启用一个模板，再建立周期安排。</p>'+button('返回流程办理','back'));return;}
    s.record=row;
    const value=owner(),input=(label,name,value,type,limits={})=>({kind:'input',label,name,value:String(value??''),type,...limits});
    showPage(value,row?'修改周期草稿':'新增周期安排','workflow-recurring-form',{id:'rc-settings',data:{edit:row?'true':'false'},lead:null,note:false,confirm:false,
      testCheck:testCheck!=='',submit:'保存周期草稿',back:rc('返回安排','reload'),fields:[
        {kind:'select',name:'template_id',label:'适用流程模板',required:true,placeholder:'请选择已启用模板',selected:d.template_id||'',
          options:active.map(t=>({value:t.id,label:`${t.data.definition.name} · 第 ${t.data.revision} 版`}))},
        {kind:'grid',fields:[input('安排名称','name',d.name||'','text',{required:true,minLength:2,maxLength:160}),
          input('负责人','responsible',d.responsible||'','text',{required:true,minLength:2,maxLength:120}),
          {kind:'select',name:'cadence',label:'重复单位',selected:d.cadence||'monthly',options:Object.entries(units).map(([id,label])=>({value:id,label:'按'+label+'重复'}))},
          input('间隔几个单位','interval',d.interval||1,'number',{required:true,min:1,max:365,step:1}),
          input('第一期日期','start_on',d.start_on||today(),'date',{required:true}),
          input('最后一期日期（选填）','end_on',d.end_on||'','date'),
          input('最多生成多少期（选填）','max_runs',d.max_runs||'','number',{min:1,max:10000,step:1})]},
        {kind:'note',text:'月末及闰日按第一期日期计算：当月没有该日期时使用月末，后续仍以原日期为准。保存草稿不会生成待办，核对并启用后才开始。'}]});
  }
  async function schedule(id){
    const value=owner();show(value,'正在读取周期安排','<p role="status">正在读取安排与期次…</p>');
    try{
      const [row,items,templates]=await Promise.all([read(value,base(value.domain)+'/schedules/'+encodeURIComponent(id)),
        read(value,base(value.domain)+'/schedules/'+encodeURIComponent(id)+'/periods'),read(value,base(value.domain)+'/templates')]);
      if(!current(value))return;
      if(!validRow(row,'workflow_schedule',id)||!Array.isArray(items)||!items.every(p=>validRow(p,'workflow_period')&&p.data.schedule_id===id)||!Array.isArray(templates))throw Error('Unreadable schedule');
      s.record=row;s.templates=templates;updateList(row);const d=row.data;
      const actions=[...(d.status==='draft'?[rc('修改草稿','edit'),rc(names.activate,'action','activate',true)]:d.status==='active'?[rc(names.pause,'action','pause')]:d.status==='paused'?[rc(names.resume,'action','resume',true)]:[]),
        ...(d.status!=='retired'?[rc(names.retarget,'action','retarget'),rc(names.retire,'action','retire')]:[])];
      showPage(value,d.name,'workflow-recurring-schedule',{eyebrow:`${domains[value.domain]} · ${rules[d.status]||'待核对'}`,
        summary:[['周期',`每 ${d.interval} ${units[d.cadence]||'待核对'}一次`],['第一期',d.start_on],['负责人',d.responsible],['流程版本',`${d.template_name} · 第 ${d.template_revision} 版`],
          ['下一期',row.next_due||'没有后续期次'],['结束限制',`${d.end_on||'未设最后日期'} · ${d.max_runs?'最多 '+d.max_runs+' 期':'未设期数上限'}`]].map(([label,text])=>[label,String(text??'')]),
        stale:row.template_check?.valid===false,actions,
        periods:items.map(p=>({id:p.id,due:String(p.data.due??''),label:`第 ${p.data.index+1} 期`,status:periods[p.data.status]||'待核对'})),
        history:d.history.map(h=>historyItem(names[h.action]||({edit:'修改草稿',generated:'生成到期待办'}[h.action])||'安排已更新',h.note,h.at,h.actor==='system'?'工作台自动检查':h.actor))});
    }catch(error){if(current(value))failRead(value,'schedule',id);}
  }
  function actionForm(action){
    const row=s.record;if(!row||!Object.hasOwn(names,action))return;
    const active=s.templates.filter(t=>validRow(t,'workflow_template')&&t.data.status==='active'&&t.data.definition.code===row.data.template_code);
    showPage(owner(),names[action],'workflow-recurring-form',{id:'rc-action',data:{action},lead:String(row.data.name??''),note:true,confirm:true,testCheck:false,
      submit:names[action],back:rc('返回周期安排','schedule',row.id),fields:[{kind:'note',text:effects[action]},
        ...(action==='retarget'?[{kind:'select',name:'template_id',label:'重新核对后使用的流程版本',required:true,placeholder:'请选择同一流程的已启用版本',selected:'',
          options:active.map(t=>({value:t.id,label:`${t.data.definition.name} · 第 ${t.data.revision} 版`}))}]:[])]});
  }
  async function period(id){
    const value=owner();show(value,'正在读取本期','<p role="status">正在读取本期待办…</p>');
    try{
      const row=await read(value,base(value.domain)+'/periods/'+encodeURIComponent(id));if(!current(value))return;
      if(!validRow(row,'workflow_period',id))throw Error('Unreadable period');
      const parent=await read(value,base(value.domain)+'/schedules/'+encodeURIComponent(row.data.schedule_id));if(!current(value))return;
      if(!validRow(parent,'workflow_schedule',row.data.schedule_id))throw Error('Unreadable parent');
      s.period=row;s.record=parent;updateList(parent);const d=row.data;
      const ready=d.status==='waiting'&&['active','exhausted'].includes(parent.data.status)&&parent.template_check?.valid;
      showPage(value,parent.data.name+' · '+d.due,'workflow-recurring-period',{eyebrow:`第 ${d.index+1} 期 · ${periods[d.status]||'待核对'}`,
        info:`${d.template_name} · 第 ${d.template_revision} 版 · 负责人：${d.responsible}`,blocked:d.status==='waiting'&&!ready,skipped:d.status==='skipped',
        actions:[...(ready?[rc('核对并开始本期','start','',true),rc('本期不办理并说明','skip')]:[]),...(d.status==='started'&&d.case_id?[rc('打开本期办理记录','case',d.case_id,true)]:[]),rc('返回周期安排','schedule',d.schedule_id)],
        history:d.history.map(h=>historyItem({start:'已建立本期办理',skip:'本期不办理',retarget:'重新核对流程版本'}[h.action]||'本期记录已更新',h.note,h.at,h.actor))});
    }catch(error){if(current(value))failRead(value,'period',id);}
  }
  async function startForm(){
    const row=s.period;if(!row)return;const value=owner();show(value,'核对本期材料','<p role="status">正在读取流程模板与可选对象…</p>');
    try{
      const [template,subjects]=await Promise.all([read(value,base(value.domain)+'/templates/'+encodeURIComponent(row.data.template_id)),read(value,base(value.domain)+'/subjects')]);
      if(!current(value))return;
      if(!validRow(template,'workflow_template',row.data.template_id)||template.data.status!=='active'||template.data.revision!==row.data.template_revision||!Array.isArray(subjects))throw Error('Unreadable current template');
      s.spec=template.data.definition;
      if(value.domain==='people'&&['B-08-PROBATION','B-08-ASSIGNMENT','B-08-LABOR'].includes(s.spec.code)){
        const lifecycleSubjects=await read(value,base(value.domain)+'/lifecycle-subjects');
        if(!current(value))return;
        if(!Array.isArray(lifecycleSubjects))throw Error('Unreadable native people subjects');
        subjects.splice(0,subjects.length,...lifecycleSubjects);
      }
      showPage(value,'核对并开始本期','workflow-recurring-form',{id:'rc-start',data:{},lead:`${s.record.data.name} · ${row.data.due}`,note:true,confirm:true,
        testCheck:testCheck!=='',submit:'建立本期办理记录',back:rc('返回本期待办','period',row.id),fields:[
          {kind:'input',label:'本期事项名称',name:'title',value:s.record.data.name+' · '+row.data.due,type:'text',required:true,minLength:2,maxLength:160},
          {kind:'note',text:'请填写本期实际材料；尚未取得的材料可以留空，建立后仍需逐项补齐原件和核对。不会复制上期材料或确认。'},
          ...WorkflowUI.recurringFields(value.domain,s.spec,subjects)]});
    }catch(error){if(current(value))show(value,'本期材料尚未读取','<p>请检查连接、核对当前流程版本，再重新打开本期。已有记录不会改变。</p>'+button('返回本期待办','period',row.id));}
  }
  function skipForm(){const row=s.period;if(row)showPage(owner(),'本期不办理并说明','workflow-recurring-form',{id:'rc-skip',data:{},lead:`${s.record.data.name} · ${row.data.due}`,
    note:true,confirm:true,testCheck:false,submit:'保存本期不办理说明',back:rc('返回本期待办','period',row.id),
    fields:[{kind:'note',text:'只记录本期不办理的原因，不会把业务标成完成，也不影响后续期次。'}]});}
  function freeze(form,disabled){form.querySelectorAll('input,select,textarea,button[type="submit"],button:not([type])').forEach(control=>{control.disabled=disabled;});}
  function formError(message){$('#dialog-error').textContent=message;}
  async function write(form,operation){
    const value=operation.owner;if(!current(value)||!form.isConnected||operation.pending)return;
    operation.pending=true;freeze(form,true);formError('正在保存，请稍候。');
    try{
      const row=await api(operation.path,operation.body,{},()=>current(value)&&form.isConnected);
      if(!current(value)||!form.isConnected)return;
      if(!validRow(row,operation.kind,operation.id)||operation.version&&row.version<=operation.version)throw Error('Unverified save response');
      if(operation.kind==='workflow_period'&&(row.data.schedule_id!==operation.parent||operation.started&&(row.data.status!=='started'||!row.data.case_id)))throw Error('Unverified period link');
      form._operation=null;formError('');
      if(operation.kind==='workflow_period')await period(row.id);else await schedule(row.id);
    }catch(error){
      if(!current(value)||!form.isConnected)return;
      if([400,403,404,409,422].includes(error.status)){
        form._operation=null;freeze(form,false);
        formError(error.status===409?'记录已有变化。请返回原安排重新读取，再核对本次操作。':'本次内容未保存。请核对填写内容与当前工作区，再重试。');
      }else{
        // An uncertain acknowledgement must never silently become a new command.
        operation.uncertain=true;formError('尚不能确认保存结果。请检查连接后重试本次保存，或返回原记录核对。');
        if(!form.querySelector('[data-rc="retry"]'))(form.querySelector('[data-rc-retry]')||form).insertAdjacentHTML('beforeend','<div class="form-footer">'+button('重试本次保存','retry')+'</div>');
      }
    }finally{operation.pending=false;}
  }
  async function submit(form){
    const value=s.owner;if(!value||!current(value)||!form.isConnected)return;
    if(form._operation){if(!form._operation.uncertain)await write(form,form._operation);return;}
    const data=new FormData(form),path=base(value.domain),body={key:crypto.randomUUID()};let operation;
    if(form.id==='rc-settings'){
      Object.assign(body,{template_id:data.get('template_id'),name:data.get('name'),responsible:data.get('responsible'),cadence:data.get('cadence'),
        interval:Number(data.get('interval')),start_on:data.get('start_on'),end_on:data.get('end_on')||null,max_runs:data.get('max_runs')?Number(data.get('max_runs')):null,synthetic:!realData});
      if(form.dataset.edit==='true')body.version=s.record.version;
      operation={path:path+'/schedules'+(body.version?'/'+encodeURIComponent(s.record.id)+'/edit':''),kind:'workflow_schedule',id:body.version?s.record.id:null,version:body.version};
    }else{
      if(data.get('confirmed')!=='on'){formError('请本人核对本次操作后确认。');return;}
      Object.assign(body,{confirmed:true,note:data.get('note')});
      if(form.id==='rc-action'){
        Object.assign(body,{version:s.record.version,action:form.dataset.action});if(body.action==='retarget')body.template_id=data.get('template_id');
        operation={path:path+'/schedules/'+encodeURIComponent(s.record.id)+'/action',kind:'workflow_schedule',id:s.record.id,version:s.record.version};
      }else{
        body.version=s.period.version;
        if(form.id==='rc-start')Object.assign(body,{title:data.get('title'),synthetic:!realData,subject_id:data.get('subject_id')||null,
          materials:Object.fromEntries(s.spec.materials.filter(m=>m.kind!=='file').map(m=>[m.key,data.get('m-'+m.key)||'']))});
        operation={path:path+'/periods/'+encodeURIComponent(s.period.id)+(form.id==='rc-start'?'/start':'/skip'),kind:'workflow_period',id:s.period.id,version:s.period.version,parent:s.period.data.schedule_id,started:form.id==='rc-start'};
      }
    }
    if(['rc-settings','rc-start'].includes(form.id)&&!realData&&data.get('synthetic')!=='on'){formError('请确认这里只填写测试资料。');return;}
    operation={...operation,owner:value,body:JSON.parse(JSON.stringify(body)),pending:false,uncertain:false};form._operation=operation;await write(form,operation);
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-rc]');if(!target||!target.isConnected||!s.active||state.page!=='workflows'||$('#workspace')?.hidden)return;
    const action=target.dataset.rc,id=target.dataset.id;target.disabled=true;
    try{
      if(action==='back')await WorkflowUI.render();
      else if(action==='reload'||action==='refresh')await render(s.domain,action==='refresh');
      else if(action==='new')settings();else if(action==='schedule')await schedule(id);else if(action==='edit')settings(s.record);
      else if(action==='action')actionForm(id);else if(action==='period')await period(id);else if(action==='start')await startForm();else if(action==='skip')skipForm();
      else if(action==='case')await WorkflowUI.openFromReminder(s.domain,id);
      else if(action==='retry'){const form=target.closest('form');if(form?._operation?.uncertain)await write(form,form._operation);}
    }finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)unmountDialogs();},true);
  document.addEventListener('change',event=>{if(event.target.id==='rc-domain'&&s.active)void WorkflowUI.openRecurring(event.target.value);});
  document.addEventListener('submit',async event=>{if(!['rc-settings','rc-action','rc-start','rc-skip'].includes(event.target.id))return;event.preventDefault();await submit(event.target);});
  async function openFromReminder(domain,id){await WorkflowUI.openRecurring(domain);if(s.active&&s.domain===domain)await period(id);}
  return {render,invalidate,openFromReminder};
})();
