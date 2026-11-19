'use strict';
window.OfficeInventoryUI=(()=>{
  const {input,textarea,table,cell,baseFields}=OfficeUI.controls;
  const base='/api/erp/office/inventory/items';
  let epoch=0,query='',cursor='',selected=null;
  const path=id=>base+'/'+encodeURIComponent(id);
  function scope(dialog=false){const c={epoch,csrf:state.csrf,nav:state.navigationGeneration,dialog:state.dialogGeneration};return ()=>epoch===c.epoch&&state.csrf===c.csrf&&state.navigationGeneration===c.nav&&state.page==='office-inventory'&&(!dialog||(state.dialogGeneration===c.dialog&&state.dialogOwner==='office-inventory'&&$('#detail').open));}
  async function render(){
    epoch++;selected=null;const valid=scope();heading('库存查询','按时点查看余额、批次和来源；库存变动回到原业务单据核对。','');$('#content').innerHTML='<p>正在读取库存目录…</p>';
    // Migrated page: React renders the list; detail, forms and uploads stay here.
    if(window.ErpReact?.has('office-inventory')){window.ErpReact.mount('office-inventory',$('#content'));return;}
    try{
      const result=await api(base+'?'+new URLSearchParams({q:query,...(cursor?{before:cursor}:{})}),undefined,{},valid);if(!valid()||!result)return;
      $('#page-actions').innerHTML=result.can_manage?'<button data-inventory="create">登记库存品目</button>':'';
      $('#content').innerHTML=`<section class="panel"><form id="office-inventory-search">${input('编号、名称或规格','q',query,'search','maxlength="160"',false)}<button type="submit">查询</button><button type="button" data-inventory="reset">回到最新</button></form>${table(['编号','名称与规格','当前库存','位置','核对'],result.items.map(row=>`<tr>${cell(row.fields.code)}${cell(row.fields.title+' · '+row.fields.specification)}${cell(row.quantity+' '+row.fields.unit)}${cell(row.fields.location)}<td>${row.count_pending?'盘点结果待处理；':''}${result.can_manage?`<button data-inventory="open" data-id="${esc(row.id)}">维护资料与历史</button>`:'在采购验收中选择同单位品目'}</td></tr>`))}${result.next?`<button data-inventory="next" data-id="${esc(result.next)}">下一页</button>`:''}</section>`;
    }catch(error){if(valid()){notice(error.message,true);$('#content').innerHTML='<p>库存目录暂不可读取，请刷新重试。</p>';}}
  }
  async function open(id){
    epoch++;const valid=scope(),result=await api(path(id),undefined,{},valid);if(!valid()||!result)return;selected=result;
    const row=result.item,d=row.data;
    openDialog(d.code+' · '+d.title,`<p>${esc(d.specification)} · 当前库存 ${esc(result.quantity)} ${esc(d.unit)} · ${esc(d.location)}</p><p>编号、规格和单位保留原定义。不同品目请另建目录，不能用更名混写原采购来源。</p><div class="actions"><button data-inventory="configure">调整位置与补货阈值</button><button data-inventory="upload">补充目录原件</button></div>
      <h3>原件</h3><ul>${result.originals.map(file=>file.error?`<li>${esc(file.error)}</li>`:`<li><a href="${path(id)+'/originals/'+encodeURIComponent(file.id)}">${esc(file.filename)}</a> · ${esc(file.reason)}</li>`).join('')||'<li>尚无目录原件。</li>'}</ul>
      <h3>入库批次</h3>${table(['来源编号','初始数量','剩余数量'],d.lots.map(lot=>`<tr>${cell(lot.reference)}${cell(lot.initial+' '+d.unit)}${cell(lot.remaining+' '+d.unit)}</tr>`))}
      <h3>库存办理历史</h3>${table(['事项','经办人','日期','说明'],d.history.map(event=>`<tr>${cell({purchase_receive:'采购入库',receipt_correction:'验收更正',supplier_return:'供应商退货',configure:'调整设置',issue:'领用',return:'归还',opening:'期初登记',count:'盘点',replenish:'补货办理'}[event.action]||'库存办理')}${cell(event.actor_identity?.display_name||event.actor)}${cell(event.occurred_on)}${cell(event.note)}</tr>`))}`,'office-inventory');
  }
  function form(action){
    const d=selected?.item.data||{};
    let fields='';
    if(action==='create')fields=input('库存品目编号','code',(!realData?'TEST-':'')+'STOCK-'+crypto.randomUUID().slice(0,8),'text','pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,39}" maxlength="40"')+input('品目名称','title','','text','minlength="2" maxlength="120"')+input('规格','specification','','text','maxlength="300"')+input('计量单位','unit','','text','maxlength="20"');
    if(action==='create'||action==='configure')fields+=input('存放位置','location',d.location||'','text','maxlength="160"')+input('最低库存数量','minimum',d.minimum||'0','number','min="0" step="0.001"')+input('补货目标数量','target',d.target||'0','number','min="0" step="0.001"');
    if(action==='upload')fields='<label>目录原件<input type="file" name="file" accept=".txt,.pdf,.png,.jpg,.jpeg,.docx" required></label>'+textarea('上传说明','reason','','minlength="2" maxlength="1000"');
    else if(action==='configure')fields+=baseFields(selected);
    else fields+='<label class="check-row"><input type="checkbox" name="confirmed" required>我已核对品目、单位、位置与补货阈值</label>';
    openDialog({create:'登记库存品目',configure:'调整库存目录设置',upload:'补充目录原件'}[action],`<form id="office-inventory-action" data-action="${action}">${fields}<button type="submit">核对并保存</button></form>`,'office-inventory');
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-inventory]');if(!button)return;event.preventDefault();
    try{
      const action=button.dataset.inventory;
      if(action==='next'){cursor=button.dataset.id;await render();}else if(action==='reset'){cursor='';await render();}
      else if(action==='open')await open(button.dataset.id);else form(action);
    }catch(error){notice(error.message,true);}
  });
  document.addEventListener('submit',async event=>{
    const formElement=event.target;if(!formElement.id.startsWith('office-inventory-'))return;event.preventDefault();if(formElement._pending)return;
    const data=new FormData(formElement),valid=scope(formElement.id!=='office-inventory-search'),submit=event.submitter;
    if(!valid())return;
    formElement._pending=true;if(submit)submit.disabled=true;
    const frozen=[...formElement.querySelectorAll('input,select,textarea,button')].map(element=>[element,element.disabled]);frozen.forEach(([element])=>element.disabled=true);
    try{
      if(formElement.id==='office-inventory-search'){query=String(data.get('q')||'');cursor='';await render();return;}
      formElement._key ||= crypto.randomUUID();const action=formElement.dataset.action;let saved;
      if(action==='upload'){
        const file=data.get('file');if(!(file instanceof File)||!file.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的目录原件。');
        const response=await fetch(path(selected.item.id)+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':formElement._key,'X-Record-Version':String(selected.item.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(String(data.get('reason')))},body:file});
        if(!valid())return;try{saved=await response.json();}catch{throw new Error('上传未完成，请检查连接后重试。');}
        if(!response.ok){if(response.status===401)showLogin();throw new Error(typeof saved.detail==='string'&&/[\u4e00-\u9fff]/.test(saved.detail)?saved.detail:'目录原件未保存，请重新核对。');}
      }else {
        const body={key:formElement._key,location:data.get('location'),minimum:data.get('minimum'),target:data.get('target'),confirmed:data.has('confirmed')};
        if(action==='create')Object.assign(body,{code:data.get('code'),title:data.get('title'),specification:data.get('specification'),unit:data.get('unit'),synthetic:!realData});
        else Object.assign(body,{version:selected.item.version,note:data.get('note'),occurred_on:data.get('occurred_on'),evidence_ids:data.getAll('evidence_ids')});
        saved=await api(action==='create'?base:path(selected.item.id)+'/configure',body,{},valid);
      }
      if(valid()&&saved){delete formElement._key;document.dispatchEvent(new CustomEvent('erp:changed',{detail:{page:'office-inventory'}}));await open(saved.id);}
    }catch(error){if(valid())notice(error.message,true);}finally{if(formElement.isConnected){formElement._pending=false;frozen.forEach(([element,disabled])=>{if(element.isConnected)element.disabled=disabled;});if(submit)submit.disabled=false;}}
  });
  document.addEventListener('input',event=>{const formElement=event.target.closest('form[id^="office-inventory-"]');if(formElement&&!formElement._pending)delete formElement._key;});
  function leave(){epoch++;window.ErpReact?.unmount('office-inventory');}
  return {render,leave};
})();
