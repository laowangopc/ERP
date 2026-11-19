'use strict';
const OfficeWorkUI=(()=>{
  const base='/api/erp/office/work-items';
  const domains={shared:'跨职能',finance:'财务',admin:'行政采购',legal:'法务',people:'人事'};
  const states={pending:'待处理',in_progress:'跟进中',waiting_approval:'等待原单审批',completed:'跟进完成',blocked:'受阻',cancelled:'已取消'};
  const priorities={low:'低',normal:'普通',high:'高'};
  const kinds={reimbursement:'报销',purchase:'采购'};
  let generation=0,dialogs=0,query='',cursor='',selected=null;
  const cell=value=>OfficeUI.controls.cell(value);
  const table=(headers,rows)=>OfficeUI.controls.table(headers,rows);
  const field=(label,name,value='',type='text',extra='')=>OfficeUI.controls.input(label,name,value,type,extra,false);
  function current(n,csrf,nav){return ()=>n===generation&&csrf===state.csrf&&nav===state.navigationGeneration&&state.page==='office-work';}
  function businessHTML(links){
    const source=links?.business_source;
    if(!source)return '<p>尚未关联报销或采购原单。</p>';
    if(!source.available)return `<p class="note-block">${esc(source.message)}</p>`;
    return `<p>原单：${esc(kinds[source.kind]+' · '+source.current.code+' · '+source.current.title)}；${esc(source.current.amount)} 元</p><p class="${source.needs_recheck?'note-block':'small muted'}">${esc(source.message)}</p>`;
  }
  function workbenchIntro(result){
    const items=result.items||[],todayText=today();
    const pending=items.filter(x=>['pending','in_progress'].includes(x.data.status)).length;
    const approval=items.filter(x=>x.data.status==='waiting_approval').length;
    const blocked=items.filter(x=>x.data.status==='blocked').length;
    const overdue=items.filter(x=>x.data.due_date&&x.data.due_date<todayText&&!['completed','cancelled'].includes(x.data.status)).length;
    const done=items.filter(x=>x.data.status==='completed').length;
    const kpi=(value,label,hint,tone='')=>'<div class="wb-kpi'+(tone?' wb-kpi-'+tone:'')+'"><span>'+esc(label)+'</span><strong>'+value+'</strong><small>'+esc(hint)+'</small></div>';
    const lane=(page,extra,title,steps)=>'<button type="button" class="wb-lane" data-page="'+page+'" '+extra+'><strong>'+esc(title)+'</strong><span>'+steps.map(esc).join('<i aria-hidden="true">›</i>')+'</span></button>';
    return '<section class="wb-kpis" aria-label="工作项概况">'+kpi(pending,'待处理','需要你推进',pending?'focus':'')+kpi(approval,'等待审批','原单审批中')+kpi(blocked,'受阻','需协调解决',blocked?'danger':'')+kpi(overdue,'已逾期','超过截止日期',overdue?'warn':'')+kpi(done,'已完成','跟进完成','ok')+'</section>'
      +'<section class="wb-lanes" aria-label="业务主线"><div class="wb-lanes-head"><div><p class="ia-kicker">业务主线</p><h2>从这里进入对应链路</h2></div><p class="small muted">工作项负责发现与跟进；审批、收货、付款和登记回到原单页面办理，完成后在报表与审计中追溯。</p></div><div class="wb-lane-grid">'
      +lane('office-business','data-shell-biz-group="procurement"','采购到付款',['需求','订单','收货','应付','付款'])
      +lane('office-business','data-shell-biz-group="finance"','费用与总账',['报销','预算','资金','凭证','结账'])
      +lane('office-business','data-shell-biz-group="inventory"','库存与资产',['单据','余额','盘点','资产'])
      +lane('office-people','data-shell-people-group="employee"','人员到薪资',['假勤','绩效','薪资','入账'])
      +'</div></section>';
  }
  function formFields(data={}){
    return `${field('工作项名称','title',data.title||'','text','required minlength="2" maxlength="120"')}<label>优先级<select name="priority">${Object.entries(priorities).map(([key,label])=>`<option value="${key}" ${key===(data.priority||'normal')?'selected':''}>${label}</option>`).join('')}</select></label>${field('截止日期（可留空）','due_date',data.due_date||'','date')}${field('事项来源说明','source',data.source||'业务工作台','text','maxlength="200"')}`;
  }
  async function render(){
    const n=++generation,valid=current(n,state.csrf,state.navigationGeneration);selected=null;
    heading('我的工作项','集中跟进日常事务。工作项状态不改变原单审批、付款或办理结果。','<button data-ow="create" class="primary">新建工作项</button>');
    // Migrated page: the React bundle renders the list; detail and edits stay here.
    if(window.ErpReact?.has('office-work')){window.ErpReact.mount('office-work',$('#content'));return;}
    $('#content').innerHTML='<p>正在读取本人可查看的工作项…</p>';
    try{
      const result=await api(base+'?'+new URLSearchParams({q:query,...(cursor?{before:cursor}:{})}),undefined,{},valid);if(!valid())return;
      $('#content').innerHTML=workbenchIntro(result)+`<section class="panel wb-list"><div class="panel-heading"><h2>我的工作项</h2><span class="count">${result.items.length} 项${result.next?'，还有更多':''}</span></div><form id="office-work-query">${field('工作项名称','q',query,'search','maxlength="160" placeholder="按名称查找"')}<button>查询</button><button type="button" class="quiet" data-ow="reset">回到最新</button></form>${result.items.length?`<ul class="wb-items">${result.items.map(row=>{const d=row.data,late=d.due_date&&d.due_date<today()&&!['completed','cancelled'].includes(d.status);return `<li class="wb-item" data-status="${esc(d.status)}" data-priority="${esc(d.priority)}"><span class="wb-dot" aria-hidden="true"></span><div class="wb-item-main"><h3>${esc(d.title)}</h3><p class="wb-meta"><span class="wb-tag">${esc(domains[d.domain])}</span><span class="wb-state">${esc(states[d.status])}</span><span class="wb-priority">${esc(priorities[d.priority])}优先级</span><span class="wb-due${late?' is-late':''}">${late?'已逾期 · ':''}${esc(d.due_date||'未设截止日期')}</span><span>创建人：${esc(d.office_owner.display_name)}</span></p>${businessHTML(d.links)}</div><div class="wb-item-action"><button data-ow="open" data-id="${esc(row.id)}">查看与跟进</button></div></li>`;}).join('')}</ul>`:'<div class="wb-empty"><strong>还没有本人可查看的工作项</strong><p class="small muted">新建一条工作项，或从原单页面发起跟进。</p></div>'}${result.next?`<button data-ow="next" data-cursor="${esc(result.next)}">下一页</button>`:''}</section>`;
    }catch(error){if(valid())notice(error.message,true);}
  }
  function newForm(detail=null,preset=null){
    const source=detail?.summary;
    if(source&&!Object.hasOwn(kinds,source.kind))return;
    const data=source?{title:'跟进'+source.title,source:'原单办理页面'}:(preset||{});
    openDialog('新建我的工作项',`<form id="office-work-create">${formFields(data)}<label>所属职能<select name="domain">${Object.entries(domains).map(([key,label])=>`<option value="${key}" ${key===(source?(source.kind==='reimbursement'?'finance':'admin'):(preset?.domain||'shared'))?'selected':''}>${label}</option>`).join('')}</select></label>${source?`<p>同时关联原单：${esc(source.code+' · '+source.title)}</p><label>关联原因<textarea name="link_reason" required minlength="2" maxlength="500"></textarea></label>`:''}${testCheck}<button class="primary">保存工作项</button></form>`,'office-work');
    $('#office-work-create')._source=source;
  }
  async function open(id){
    const n=++dialogs,csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const valid=()=>n===dialogs&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;
    const row=await api(base+'/'+encodeURIComponent(id),undefined,{},valid);if(!valid())return;selected=row;
    const data=row.data,source=data.links.business_source,workflow=data.links.workflow;
    const actions=`<button data-ow="edit">修改工作项信息</button><button data-ow="status">登记跟进状态</button>${['shared','finance','admin'].includes(data.domain)?'<button data-ow="links">核对或修改原单关联</button>':''}${source?.available?'<button data-ow="source">原单办理与历史报告</button><button data-ow="attribution">归属与月份报告</button>':''}${row.workflow_available&&source?.available?'<button data-ow="workflow">流程、提醒与助手</button>':''}`;
    const history=data.history.slice().reverse().map(event=>`<article class="attribution-history"><p>${esc(event.at)} · ${esc(event.actor_identity?.display_name||'业务处理人')} · ${esc(event.action)}</p><p>调整前：${esc(states[event.before.status]||'待核对')}；${esc(event.before.title||'')}</p>${event.before.note?`<p>当时说明：${esc(event.before.note)}</p>`:''}${event.before.edit_reason?`<p>当时调整原因：${esc(event.before.edit_reason)}</p>`:''}${event.before.link_reason?`<p>当时关联原因：${esc(event.before.link_reason)}</p>`:''}${businessHTML(event.before.links)}</article>`).join('');
    openDialog(data.title,`<section class="panel"><p>${esc(domains[data.domain])} · ${esc(states[data.status])} · ${esc(priorities[data.priority])}优先级</p><p>截止日期：${esc(data.due_date||'未设置')}；事项来源：${esc(data.source)}</p>${data.note?`<p>当前跟进说明：${esc(data.note)}</p>`:''}${data.edit_reason?`<p>本次调整原因：${esc(data.edit_reason)}</p>`:''}${businessHTML(data.links)}${data.link_reason?`<p>关联原因：${esc(data.link_reason)}</p>`:''}${workflow?`<p>${workflow.available?'关联流程：'+esc(workflow.title):esc(workflow.message)}</p>`:''}<div class="actions">${actions}</div><p class="small muted">原单审批、付款和业务金额仍以原业务台账为准。工作项里的完成状态只记录跟进。</p><details><summary>修改与关联历史（${data.history.length} 次）</summary>${history||'<p>尚无修改记录。</p>'}</details></section>`,'office-work');
  }
  function editForm(){
    const row=selected;if(!row)return;
    openDialog('修改工作项信息',`<form id="office-work-edit">${formFields(row.data)}<label>调整原因<textarea name="reason" required minlength="2" maxlength="500"></textarea></label>${testCheck}<button class="primary">保存并保留原信息</button></form>`,'office-work');$('#office-work-edit')._row=row;
  }
  function statusForm(){
    const row=selected;if(!row)return;
    openDialog('登记工作项跟进状态',`<form id="office-work-status"><label>跟进状态<select name="status">${Object.entries(states).map(([key,label])=>`<option value="${key}" ${key===row.data.status?'selected':''}>${label}</option>`).join('')}</select></label><label>跟进说明<textarea name="note" required minlength="2" maxlength="300"></textarea></label><p>此处的完成、取消或等待审批不修改原单的业务状态。</p><button class="primary">保存跟进记录</button></form>`,'office-work');$('#office-work-status')._row=row;
  }
  async function sourceChoices(form,more=false){
    const csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration,n=(form._request||0)+1;form._request=n;
    const valid=()=>form.isConnected&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration&&n===form._request;
    const data=new FormData(form),kind=data.get('kind'),q=more?(form._query||''):data.get('q');
    if(!more)form._sources=new Map();
    const params={kind,q};if(more&&form._next)params.before=form._next;
    const result=await api(base+'/'+form._row.id+'/source-options?'+new URLSearchParams(params),undefined,{},valid);if(!valid())return;
    const select=form.elements.namedItem('source_id');
    if(!more)select.replaceChildren(new Option('请选择原单或明确解除关联',''),new Option('解除当前原单关联','_clear'));
    result.items.forEach(row=>{form._sources.set(row.id,row);if(![...select.options].some(option=>option.value===row.id))select.add(new Option(row.code+' · '+row.title+' · '+row.amount+' 元',row.id));});
    form._query=q;form._next=result.next;form.querySelector('[data-ow="more-sources"]').hidden=!result.next;
  }
  async function linksForm(){
    const row=selected;if(!row)return;
    const allowed=row.data.domain==='shared'?Object.keys(kinds):[row.data.domain==='finance'?'reimbursement':'purchase'];
    openDialog('核对工作项原单关联',`<form id="office-work-links"><label>原单类型<select name="kind">${allowed.map(kind=>`<option value="${kind}" ${kind===row.data.links.business_source?.kind?'selected':''}>${kinds[kind]}</option>`).join('')}</select></label>${field('原单编号或名称','q','','search','maxlength="160"')}<button type="button" data-ow="search-sources">查询当前可查看原单</button><label>原单选择<select name="source_id"><option value="">请查询并明确选择原单</option></select></label><button type="button" data-ow="more-sources" hidden>更多原单</button>${row.data.links.workflow?'<label class="check-row"><input type="checkbox" name="clear_workflow">同时解除原流程关联（旧关系保留）</label>':''}<label>关联、解除或重新核对原因<textarea name="reason" required minlength="2" maxlength="500"></textarea></label><p>更换原单须解除不一致的流程关联。只可选择当前有权查看的原单，关联不授予额外权限。</p><button class="primary">保存关联与修改记录</button></form>`,'office-work');
    const form=$('#office-work-links');form._row=row;form._sources=new Map();await sourceChoices(form);
  }
  async function attribution(){
    const source=selected?.data.links.business_source;if(!source?.available)return;
    const csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const valid=()=>csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;
    const result=await api('/api/erp/office/attribution/'+source.kind+'/'+source.id,undefined,{},valid);if(!valid())return;
    OfficeAttributionUI.navigate({kind:source.kind,q:'',date_from:'',date_to:'',month_from:'',month_to:'',...Object.fromEntries(['organization','supplier','project','cost_center'].map(type=>[type,result.references[type]?.id||'']))});
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-ow]');if(!button)return;event.preventDefault();
    const csrf=state.csrf,nav=state.navigationGeneration;
    try{
      const action=button.dataset.ow;
      if(action==='create')newForm();
      else if(action==='open')await open(button.dataset.id);
      else if(action==='edit')editForm();
      else if(action==='status')statusForm();
      else if(action==='links')await linksForm();
      else if(action==='search-sources'||action==='more-sources')await sourceChoices(button.closest('form'),action==='more-sources');
      else if(action==='source'&&selected?.data.links.business_source?.available){const source=selected.data.links.business_source;await OfficeUI.openCase(source.kind,source.id);}
      else if(action==='attribution')await attribution();
      else if(action==='workflow'&&window.OfficeWorkflowUI)await OfficeWorkflowUI.fromWorkItem(selected);
      else if(action==='reset'){cursor='';query='';await render();}
      else if(action==='next'){cursor=button.dataset.cursor;await render();}
    }catch(error){if(csrf===state.csrf&&nav===state.navigationGeneration)notice(error.message,true);}
  });
  document.addEventListener('change',event=>{
    const form=event.target.closest('#office-work-links');if(!form)return;
    if(event.target.name==='kind'){form._request=(form._request||0)+1;form._sources=new Map();form.elements.namedItem('source_id').replaceChildren(new Option('请重新查询原单',''));form.querySelector('[data-ow="more-sources"]').hidden=true;}
    if(event.target.name==='source_id'&&form._row.data.links.workflow){const check=form.querySelector('[name="clear_workflow"]');if(check&&(event.target.value!==form._row.data.links.business_source?.id))check.checked=true;}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['office-work-query','office-work-create','office-work-edit','office-work-status','office-work-links'].includes(form.id))return;event.preventDefault();if(form._busy)return;
    const data=new FormData(form),csrf=state.csrf,nav=state.navigationGeneration,dialog=state.dialogGeneration;
    const valid=()=>form.isConnected&&csrf===state.csrf&&nav===state.navigationGeneration&&dialog===state.dialogGeneration;
    const button=event.submitter;form._busy=true;if(button)button.disabled=true;
    try{
      if(form.id==='office-work-query'){query=data.get('q');cursor='';await render();return;}
      form._key ||= crypto.randomUUID();let url=base,body={key:form._key};
      if(form.id==='office-work-create'||form.id==='office-work-edit'){
        if(!realData&&!data.has('synthetic'))throw new Error('请确认只使用测试资料。');
        Object.assign(body,{title:data.get('title'),priority:data.get('priority'),due_date:data.get('due_date')||null,source:data.get('source'),synthetic:!realData});
        if(form.id==='office-work-create'){
          body.domain=data.get('domain');
          if(form._source){const source=form._source;body.business_source={kind:source.kind,id:source.id,version:source.version,source_fingerprint:source.source_fingerprint};body.link_reason=data.get('link_reason');}
        }else{url+='/'+form._row.id+'/edit';body.version=form._row.version;body.reason=data.get('reason');}
      }else{
        url+='/'+form._row.id;body.version=form._row.version;
        if(form.id==='office-work-status'){url+='/status';body.status=data.get('status');body.note=data.get('note');}
        else{
          url+='/links';body.reason=data.get('reason');const id=data.get('source_id');
          if(!id)throw new Error('请选择原单，或明确选择解除关联。');
          const source=id==='_clear'?null:form._sources.get(id);
          if(id!=='_clear'&&!source)throw new Error('原单选择已变化，请重新查询。');
          body.business_source=source?{kind:source.kind,id:source.id,version:source.version,source_fingerprint:source.source_fingerprint}:null;
          if(!source||data.has('clear_workflow'))body.workflow=null;
        }
      }
      const result=await api(url,body,{},valid);if(!valid()||!result)return;delete form._key;
      document.dispatchEvent(new CustomEvent('erp:changed',{detail:{page:'office-work'}}));
      await open(result.id);notice(result.superseded?'原操作已保存，工作项此后又有调整；现已打开最新记录。':'已保存工作项，原单与修改历史继续保留。');
    }catch(error){if(valid())notice(error.message,true);}finally{form._busy=false;if(button?.isConnected)button.disabled=false;}
  });
  function leave(){generation++;dialogs++;selected=null;window.ErpReact?.unmount('office-work');}
  return {render,leave,open,newForm};
})();
window.OfficeWorkUI=OfficeWorkUI;
