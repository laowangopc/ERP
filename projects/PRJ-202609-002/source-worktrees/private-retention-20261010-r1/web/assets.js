'use strict';
const AssetUI=(()=>{
  const base='/api/admin/assets/',s={row:null,originals:[],inventory:null,generation:0};
  function begin(){return {generation:++s.generation,page:state.page,csrf:state.csrf,navigation:state.navigationGeneration||0,dialog:state.dialogGeneration||0,dialogOwner:state.dialogOwner||'',opened:!!$('#detail')?.open};}
  function current(owner){return owner.generation===s.generation&&owner.page===state.page&&owner.csrf===state.csrf&&owner.navigation===(state.navigationGeneration||0)&&owner.dialog===(state.dialogGeneration||0)&&owner.dialogOwner===(state.dialogOwner||'')&&!$('#workspace')?.hidden&&(!owner.opened||$('#detail')?.open!==false);}
  const basis=row=>row?Object.freeze({id:row.id,version:row.version}):null;
  function mark(owner){owner.dialog=state.dialogGeneration||0;owner.dialogOwner=state.dialogOwner||'';owner.opened=true;const form=$('#dialog-body form[id^="asset-"]');if(form)form._assetContext=Object.freeze({owner:Object.freeze({...owner}),row:basis(s.row),batch:basis(s.inventory),formId:form.id,action:form.dataset.action||''});}
  function show(owner,title,html){if(!current(owner))return false;openDialog(title,html,'assets');mark(owner);return true;}
  const names={locate:'登记保管位置',transfer:'登记保管人交接',repair_start:'登记送修',repair_finish:'登记维修结果',resolve:'处理盘点差异',dispose_request:'申请报废',dispose_approve:'确认报废批准',dispose_complete:'登记处置完成',dispose_cancel:'撤销报废申请',fulfill:'验收入库',loan:'领用',return:'归还',archive:'归档','inventory.count':'实物盘点',supplier_return:'退回供应商',receipt_corrected:'更正验收登记',receipt_reentered:'更正后重新登记'};
  const conditions={working:'正常',damaged:'损坏待处理',lost:'已核准丢失',missing:'未找到'};
  const inventoryStates={open:'盘点中',closed:'已结束',cancelled:'已取消'};
  const day=()=>new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const b=(label,action,id='')=>`<button type="button" data-asset-action="${action}" data-id="${esc(id)}">${esc(label)}</button>`;
  const field=(label,name,value='',type='text',attrs='')=>`<label>${esc(label)}<input aria-label="${esc(label)}" name="${name}" value="${esc(value)}" type="${type}" ${attrs}></label>`;
  const person=id=>id?(state.records.people.find(r=>r.id===id)?.data.name||'原保管人（记录待核对）'):'行政保管';
  const custodian=value=>['disposed','archived','returned_to_supplier','receipt_corrected'].includes(value.status)?'无在用保管人':person(value.employee_id);
  const shortFacts=value=>`${value.status?(statuses[value.status]||'待核对')+' · ':''}${custodian(value)} · ${value.location||'位置未登记'} · ${conditions[value.condition||'working']}`;
  function people(label,selected='',includeDeparted=false){return `<label>${label}<select aria-label="${label}" name="employee_id"><option value="">行政保管</option>${state.records.people.filter(r=>includeDeparted||r.data.status==='active'||r.id===selected).map(r=>`<option value="${esc(r.id)}"${r.id===selected?' selected':''}>${esc(r.data.name)} · ${esc(r.data.code)}</option>`).join('')}</select></label>`;}
  function evidence(){return `<fieldset class="emp-evidence"><legend>选择本次依据原件（至少一件）</legend>${s.originals.filter(o=>!o.error).map(o=>`<label class="check"><input type="checkbox" name="evidence_ids" value="${esc(o.id)}">${esc(o.filename)}</label>`).join('')||'<p>请先返回资产办理页上传依据。</p>'}</fieldset>`;}
  function facts(value){return summary([['状态',statuses[value.status]||'待核对'],['保管人',person(value.employee_id)],['位置',value.location||'未登记'],['状况',conditions[value.condition||'working']]]);}
  function inventoryHistory(ref,item,resolution){
    const links=(refs,label)=>`<p class="small">${refs.map((id,index)=>`<a href="${base+encodeURIComponent(ref)}/originals/${encodeURIComponent(id)}">${label} ${index+1}</a>`).join('、')}</p>`;
    return `<details class="section-gap"><summary>盘点记录与依据</summary><p>开始时台账：${esc(shortFacts(item.initial))}</p><ol class="wf-timeline">${item.counts.map(count=>`<li><h3>实物核对 · ${esc(count.occurred_on)}</h3><p class="small muted">登记人：${esc(count.actor)}</p>${summary([['当时台账',shortFacts(count.expected)],['实物结果',shortFacts(count.observed)]])}<p>${esc(count.note)}</p>${links(count.evidence_ids,'盘点依据')}</li>`).join('')||'<li>尚未登记实物核对结果。</li>'}</ol>${resolution?`<h3>差异处理</h3><p>${resolution.status==='open'?'差异仍待处理':esc(resolution.note)}</p>${resolution.status==='resolved'?`${summary([['核准结果',shortFacts(resolution.resolved_facts)],['批准依据',resolution.approval_reference],['登记人',resolution.actor]])}${links(resolution.evidence_ids,'处理依据')}`:''}`:''}${item.final?`<p>结束时台账：${esc(shortFacts(item.final))}</p>`:''}</details>`;
  }
  async function load(id,owner){const result=await api(base+encodeURIComponent(id),undefined,{},()=>current(owner));if(!result||!current(owner))return null;s.row=result.asset;s.originals=result.originals;return result.asset;}
  async function open(id,owner=begin()){
    let row;try{row=await load(id,owner);}catch(error){if(!current(owner))return false;throw new Error('资产资料未打开，请刷新后重试。');}if(!row)return false;
    const d=row.data,issue=d.inventory_issue,disposal=d.disposal;
    let buttons=[];
    if(issue?.status==='open')buttons.push('resolve');
    else if(!d.inventory_id){
      if(['requested','approved'].includes(disposal?.status))buttons=disposal.status==='requested'?['dispose_approve','dispose_cancel']:['dispose_complete','dispose_cancel'];
      else{if(['available','loaned'].includes(d.status))buttons.push('locate','repair_start');if(d.status==='loaned')buttons.push('transfer');if(d.status==='repair')buttons.push('repair_finish');if(['available','lost'].includes(d.status))buttons.push('dispose_request');}
    }
    const fileLink=id=>{const o=s.originals.find(x=>x.id===id);return o&&!o.error?`<a href="${base+row.id}/originals/${encodeURIComponent(id)}">${esc(o.filename)}</a>`:'原件待核对';};
    if(!show(owner,d.title+' · 资产办理',`<section class="wf-case-intro"><p class="eyebrow">${esc(d.code)} · ${esc(statuses[d.status])}</p><h3>${esc(d.location||'保管位置待登记')}</h3><p>${esc(person(d.employee_id))} · ${conditions[d.condition||'working']}</p></section>${issue?.status==='open'?'<p class="note-block">盘点发现差异，当前记录不会自动改写。请核对去向和依据后登记处理结果。</p>':''}${d.inventory_id?`<p class="note-block">正在盘点，暂不办理领还、交接或报废。${b('返回盘点批次','inventory',d.inventory_id)}</p>`:''}<div class="actions">${buttons.map(a=>b(names[a],a)).join('')}${b('上传资产依据','upload')}</div><p class="small muted section-gap">这里只登记人工批准及线下办理结果，不会付款、处置实物或替代财务核销。送修与丢失不会自动免除原保管责任。</p><div class="wf-case-grid"><section><h3>办理历史</h3><ol class="wf-timeline">${[...(d.asset_history||[])].reverse().map(h=>`<li><h3>${esc(names[h.action]||'资产记录')}</h3><p class="small muted">${esc(h.occurred_on||new Date(h.at).toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'}))} · ${esc(h.actor||'本人核对')}</p>${summary([['此前',`${statuses[h.before.status]||'待核对'} · ${custodian(h.before)} · ${h.before.location||'位置未登记'}`],['之后',`${statuses[h.after.status]||'待核对'} · ${custodian(h.after)} · ${h.after.location||'位置未登记'}`]])}<p>${esc(h.note||'已登记办理结果')}</p>${h.details?.approval_reference?`<p class="small">批准依据：${esc(h.details.approval_reference)}</p>`:''}${h.details?.amount!==null&&h.details?.amount!==undefined?`<p class="small">登记金额：${esc(h.details.amount)} 元</p>`:''}${h.evidence_ids?.length?`<p class="small">本次依据：${h.evidence_ids.map(fileLink).join('、')}</p>`:''}</li>`).join('')||'<li>完成入库后在这里继续办理。</li>'}</ol></section><aside class="wf-materials"><h3>依据原件</h3>${s.originals.map(o=>`<div class="wf-material">${o.error?`<p>${esc(o.error)}</p>`:`<p>${esc(o.filename)}</p><p class="small muted">${esc(o.reason)}</p><a href="${base+row.id}/originals/${encodeURIComponent(o.id)}">下载资产原件</a>`}</div>`).join('')||'<p>先上传验收、盘点或批准依据，再办理资产变化。</p>'}${d.repair?`<h3 class="section-gap">最近维修</h3>${summary([['维修方',d.repair.vendor],['预计完成',d.repair.due],['进度',d.repair.status==='open'?'待办理结果':'已有结果']])}`:''}${issue?`<h3>最近盘点差异</h3><p>${issue.status==='open'?'待核对':'已记录处理结果'}</p><p class="small">实物核对：${conditions[issue.observed.condition]} · ${esc(issue.observed.location||'未找到位置')}</p>`:''}</aside></div>`))return false;
    if(d.status==='disposed'||(d.status==='archived'&&d.disposal?.status==='completed')){
      const intro=$('#dialog-body .wf-case-intro');intro.querySelector('h3').textContent='最后登记位置：'+(d.location||'未登记');
      intro.querySelector('p:last-child').textContent='已退出使用，无在用保管人 · 处置前状况：'+conditions[d.condition||'working'];
    }
    if(d.purchase_source){$('#dialog-body .actions').insertAdjacentHTML('beforeend',`<button type="button" data-purchase="open" data-id="${esc(d.purchase_source.purchase_id)}">查看采购与验收依据</button>`);}
    if(d.status==='receipt_corrected'){
      const intro=$('#dialog-body .wf-case-intro');intro.querySelector('p:last-child').textContent='原验收登记已更正，暂不能领用。请到采购办理页核对后重新登记；这不代表实际退货。';
    }
    if(d.status==='returned_to_supplier'){
      const intro=$('#dialog-body .wf-case-intro');intro.querySelector('h3').textContent='退回前位置：'+(d.location||'未登记');
      intro.querySelector('p:last-child').textContent='已退供应商，不再作为在库可领用资产。';
    }
  }
  function form(action,owner){
    const d=s.row.data;
    if(action==='upload'){show(owner,'上传资产依据',`<form id="asset-upload"><p>支持 TXT、普通 DOCX、PDF、PNG 和 JPEG，每件不超过 8 MB；仅保存在行政资料中。</p><label>选择资产原件<input aria-label="选择资产原件" name="original" type="file" accept=".txt,.docx,.pdf,.png,.jpg,.jpeg" required></label><label>上传说明<textarea aria-label="上传说明" name="reason" required minlength="2" maxlength="1000"></textarea></label><button class="primary">保存资产原件</button></form>`);return;}
    if(!s.originals.some(o=>!o.error)){notice('请先上传并核对资产依据原件。',true);return;}
    let extra='';
    if(['locate','transfer','resolve'].includes(action))extra+=field('核准保管位置','location',d.location||'','text',`${action==='resolve'?'':'required'} maxlength="160"`);
    if(['transfer','resolve'].includes(action))extra+=people('核准保管人',d.employee_id);
    if(action==='transfer')extra+='<p class="small muted">接收人须为在职员工；这里只记录已经完成的线下交接。</p>';
    if(action==='repair_start')extra+=field('维修服务方','vendor','','text','required minlength="2" maxlength="120"')+field('预计完成日期','due',day(),'date','required');
    if(['repair_start','resolve','dispose_approve'].includes(action))extra+=field('批准依据或记录编号','approval_reference','','text','required minlength="2" maxlength="300"');
    if(['repair_finish','resolve'].includes(action))extra+=`<label>核准处理结果<select aria-label="核准处理结果" name="outcome"><option value="working">正常可用 / 已找到并核对</option><option value="damaged">损坏待处理</option>${action==='resolve'?'<option value="lost">已核准丢失，保留原责任</option>':''}</select></label>`;
    if(['repair_finish','dispose_complete'].includes(action))extra+=field(action==='repair_finish'?'已核对维修金额（元）':'已核对处置回收金额（元）','amount','0','number','required min="0" step="0.01"');
    if(action==='resolve')extra+='<p class="note-block">核准丢失时保留原保管人；其他结果请明确登记行政收回或实际保管人。所有结论须有线下核对和批准依据。</p>';
    if(action.startsWith('dispose_'))extra+='<p class="note-block">报废申请、批准和实际处置分别留痕。批准不等于处置完成；处置结果也不代表财务已经核销。</p>';
    show(owner,names[action],`<form id="asset-action" data-action="${action}">${extra}${field('实际办理日期','occurred_on',day(),'date','required')}<label>办理说明<textarea name="note" aria-label="办理说明" required minlength="2" maxlength="1000"></textarea></label>${evidence()}${confirmCheck}<div class="form-footer"><button class="primary">核对并保存资产办理</button></div></form>`);
  }
  async function inventories(owner){
    const rows=await api(base+'inventories',undefined,{},()=>current(owner));if(!rows||!current(owner))return;
    openDialog('资产盘点批次',`<div class="actions">${b('新建盘点','inventory-new')}</div><p class="small muted">先选择盘点范围，再逐件核对实物和依据。未核对或差异未处理不能结束。</p>${rows.map(r=>`<article class="record"><div class="record-main"><p class="record-title">${esc(r.data.title)}</p><p>${inventoryStates[r.data.status]} · ${Object.keys(r.data.items).length} 件 · ${esc(r.data.due)}</p></div>${b('打开盘点','inventory',r.id)}</article>`).join('')||'<p>还没有盘点批次，可从新建盘点开始。</p>'}`);
    mark(owner);
  }
  function newInventory(owner){
    const rows=state.records.admin.filter(r=>r.kind==='asset'&&['available','loaned','repair','lost'].includes(r.data.status)&&!r.data.inventory_id&&r.data.inventory_issue?.status!=='open'&&!['requested','approved'].includes(r.data.disposal?.status));
    openDialog('新建盘点',`<form id="asset-inventory-new">${field('盘点名称','title','','text','required minlength="2" maxlength="100"')}${field('盘点完成期限','due',day(),'date','required')}<fieldset class="emp-evidence"><legend>选择本次盘点资产</legend>${rows.map(r=>`<label class="check"><input name="asset_ids" type="checkbox" value="${esc(r.id)}">${esc(r.data.code)} · ${esc(r.data.title)}</label>`).join('')||'<p>暂无可盘点资产，请先完成资产入库或处理已有盘点。</p>'}</fieldset><p class="small muted">开始后，所选资产暂不办理领还、交接和报废，结束或取消本批盘点后恢复。</p>${confirmCheck}<button class="primary">建立盘点批次</button></form>`);
    mark(owner);
  }
  async function inventory(id,owner){
    const row=await api(base+'inventories/'+encodeURIComponent(id),undefined,{},()=>current(owner));if(!row||!current(owner))return;s.inventory=row;const d=row.data;
    openDialog(d.title+' · 盘点',`<section class="wf-case-intro"><p class="eyebrow">${inventoryStates[d.status]} · ${esc(d.due)}</p><h3>${Object.keys(d.items).length} 件资产逐件核对</h3><p>保留开始时的台账快照；实物不符时先记差异，不自动改台账。</p></section>${Object.entries(d.items).map(([ref,item])=>{const row=state.records.admin.find(r=>r.id===ref),last=item.counts.at(-1),current=row?.data.inventory_issue,issue=d.status==='open'?(current?.inventory_id===id?current:null):item.resolution;return `<article class="record asset-inventory-record"><div class="record-main"><p class="record-title">${esc(item.title)} · ${esc(item.code)}</p><p>${!last?'尚未盘点':last.mismatch?(issue?.status==='open'?'发现差异，待处理':'差异已有处理记录'):'已核对一致'}</p>${last?`<p class="small muted">${esc(last.note)}</p>`:''}${inventoryHistory(ref,item,issue)}</div><div class="actions">${b('查看资产','open',ref)}${d.status==='open'?b(last?'再次盘点':'登记实物盘点','count',ref):''}</div></article>`;}).join('')}<div class="actions section-gap">${d.status==='open'?b('核对并结束盘点','inventory-close')+b('取消盘点批次','inventory-cancel'):''}${d.status==='closed'?'<a class="link-button" href="'+base+'inventories/'+encodeURIComponent(id)+'/archive">下载盘点记录与依据</a>':''}${b('返回批次列表','inventories')}</div>${d.result?`<p>结束说明：${esc(d.result)}</p>`:''}`);
    mark(owner);
  }
  async function countForm(id,owner){
    const row=await load(id,owner);if(!row)return;
    if(!s.originals.some(o=>!o.error)){notice('请先查看资产并上传盘点依据，再登记盘点。',true);return;}
    const d=s.row.data;
    openDialog(d.title+' · 实物核对',`<form id="asset-count"><p class="small muted">以下为当前台账，请按实物检查填写；存在差异时会保留待处理记录。</p>${facts(d)}<label>实物状况<select name="observed" aria-label="实物状况"><option value="working">正常</option><option value="damaged">损坏</option><option value="missing">未找到</option></select></label>${field('实际保管位置','location',d.location||'','text','maxlength="160"')}${people('实际保管人',d.employee_id,true)}${field('实际盘点日期','occurred_on',day(),'date','required')}<label>盘点说明<textarea name="note" aria-label="盘点说明" required minlength="2" maxlength="1000"></textarea></label>${evidence()}${confirmCheck}<button class="primary">保存实物盘点</button></form>`);
    mark(owner);
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-asset-action]');if(!button)return;button.disabled=true;const owner=begin();
    try{const action=button.dataset.assetAction,id=button.dataset.id;
      if(action==='open')await open(id,owner);else if(action==='inventories')await inventories(owner);else if(action==='inventory-new')newInventory(owner);else if(action==='inventory')await inventory(id,owner);else if(action==='count')await countForm(id,owner);
      else if(['inventory-close','inventory-cancel'].includes(action))show(owner,action==='inventory-close'?'核对并结束盘点':'取消盘点批次',`<form id="asset-inventory-finish" data-action="${action.split('-')[1]}"><p>${action==='inventory-close'?'所有资产须已核对，差异已有依据和处理结果。':'取消不会抹掉已有差异；差异仍需在资产页继续处理。'}</p><label>结束说明<textarea name="note" aria-label="结束说明" required minlength="2" maxlength="500"></textarea></label>${confirmCheck}<button class="primary">确认本次盘点结果</button></form>`);
      else form(action,owner);
      if(current(owner))mark(owner);
    }catch(error){if(current(owner))notice('资产资料未打开，请刷新后重试。',true);}finally{if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    if(!event.target.id.startsWith('asset-'))return;event.preventDefault();const form=event.target,context=form._assetContext;if(!context||!form.isConnected||!$('#detail')?.open||!current(context.owner)||context.formId!==form.id||context.action!==(form.dataset.action||'')||form._assetPending)return;
    const button=event.submitter,fd=new FormData(form),owner=begin(),row=context.row,batch=context.batch;form._assetContext=Object.freeze({...context,owner:Object.freeze({...owner})});const active=()=>current(owner)&&form.isConnected&&$('#detail')?.open;form._assetPending=true;button.disabled=true;form._key ||= crypto.randomUUID();
    try{
      if(form.id==='asset-upload'){
        const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的资产原件。');
        const response=await fetch(base+row.id+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':owner.csrf,'X-Command-Key':form._key,'X-Record-Version':String(row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason'))},body:file});
        if(!active())return;const value=await response.json();if(!active())return;if(!response.ok)throw new Error('资产原件未保存，请核对文件后重试。');
        await refresh();if(!active())return;await open(row.id,owner);
      }else if(form.id==='asset-action'){
        const values=Object.fromEntries(fd),action=form.dataset.action,payload={...values,key:form._key,version:row.version,action,evidence_ids:fd.getAll('evidence_ids'),confirmed:fd.has('confirmed')};
        if('employee_id' in payload)payload.employee_id=payload.employee_id||null;
        if(action==='resolve'&&payload.outcome==='lost'){delete payload.location;delete payload.employee_id;}
        if(!payload.evidence_ids.length)throw new Error('请至少选择一件已核对的依据原件。');
        await api(base+row.id+'/action',payload,{},active);if(!active())return;await refresh();if(!active())return;await open(row.id,owner);
      }else if(form.id==='asset-inventory-new'){
        const ids=fd.getAll('asset_ids');if(!ids.length)throw new Error('请至少选择一件资产。');
        const saved=await api(base+'inventories',{key:form._key,title:fd.get('title'),due:fd.get('due'),asset_ids:ids,confirmed:fd.has('confirmed')},{},active);if(!active())return;await refresh();if(!active())return;await inventory(saved.id,owner);
      }else if(form.id==='asset-count'){
        const values=Object.fromEntries(fd),payload={...values,key:form._key,version:batch.version,asset_id:row.id,asset_version:row.version,employee_id:values.employee_id||null,evidence_ids:fd.getAll('evidence_ids'),confirmed:fd.has('confirmed')};
        if(payload.observed==='missing'){payload.location='';payload.employee_id=null;}
        if(!payload.evidence_ids.length)throw new Error('请至少选择一件盘点依据。');
        await api(base+'inventories/'+batch.id+'/count',payload,{},active);if(!active())return;await refresh();if(!active())return;await inventory(batch.id,owner);
      }else if(form.id==='asset-inventory-finish'){
        await api(base+'inventories/'+batch.id+'/'+form.dataset.action,{key:form._key,version:batch.version,note:fd.get('note'),confirmed:fd.has('confirmed')},{},active);if(!active())return;await refresh();if(!active())return;await inventory(batch.id,owner);
      }
      if(current(owner))notice('资产办理记录已保存。');
    }catch(error){if(active())notice('资产办理未完成，请核对资料后重试。',true);}finally{form._assetPending=false;if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="asset-"]');if(form)delete form._key;});
  async function openFromReminder(id){const rendered=state.renderedPage||state.page,expectedNavigation=(state.navigationGeneration||0)+(rendered==='admin'?0:1);state.page='admin';const owner=begin();owner.navigation=expectedNavigation;try{await refresh();if(!current(owner))return;const rows=await api(base+'inventories',undefined,{},()=>current(owner));if(!rows||!current(owner))return;if(rows.some(r=>r.id===id))await inventory(id,owner);else await open(id,owner);}catch(error){if(current(owner))throw new Error('资产资料未打开，请刷新后重试。');}}
  return {open,openFromReminder};
})();
