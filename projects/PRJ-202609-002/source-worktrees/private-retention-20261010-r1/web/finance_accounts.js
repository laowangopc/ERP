'use strict';
const FinanceAccountsUI=(()=>{
  const base='/api/finance-operations/accounts',rows=new Map();
  const btn=(label,action,id='')=>`<button type="button" data-finance-account="${action}" data-id="${esc(id)}">${esc(label)}</button>`;
  const field=(label,name,value='',attrs='')=>`<label>${esc(label)}<input name="${name}" aria-label="${esc(label)}" value="${esc(value)}" ${attrs}></label>`;
  const note='<label>核对说明<textarea name="note" aria-label="核对说明" required minlength="2" maxlength="500"></textarea></label>';
  const confirm='<label class="check"><input name="confirmed" type="checkbox" required>我已核对账户资料和本次操作</label>';
  const scope=()=>({page:state.page,csrf:state.csrf,nav:state.navigationGeneration,dialog:state.dialogGeneration});
  const current=c=>c.page===state.page&&c.csrf===state.csrf&&c.nav===state.navigationGeneration&&c.dialog===state.dialogGeneration;
  const request=(path,body,c)=>api(path,body,{},()=>current(c));
  const remember=list=>{for(const row of list)rows.set(row.id,row);};
  const display=d=>`${d.code} · ${d.name}${d.tail?' · 尾号 '+d.tail:''}`;
  function caption(f,snapshot=null){
    if(!f.account_id)return f.account;
    const d=snapshot?.id===f.account_id?snapshot:rows.get(f.account_id)?.data;
    return d&&d.match_key===f.account?display(d):'已登记财务账户（请查看登记时资料）';
  }
  async function picker(c,selected=null){
    const list=await request(base,undefined,c);if(!current(c)||!list)return null;remember(list);
    const active=list.filter(row=>row.data.status==='active'),chosen=selected&&active.find(row=>row.id===selected.id);
    return `<fieldset class="section-gap"><legend>选择资金账户</legend><label>财务账户<select name="account_choice" aria-label="财务账户"><option value="">按原有账户别名登记</option>${active.map(row=>`<option value="${esc(row.id)}" data-match-key="${esc(row.data.match_key)}" data-version="${row.version}"${chosen?.id===row.id?' selected':''}>${esc(display(row.data))}</option>`).join('')}</select></label><label data-legacy-account${chosen?' hidden':''}>账户别名<input name="account" aria-label="账户别名" value="${chosen?'':esc(selected?.alias||'')}" minlength="2" maxlength="80" ${chosen?'disabled':'required'}></label><p class="small muted">新账户请先登记后选择。旧别名保留原样，不会自动合并；暂停的账户不用于新登记。</p></fieldset>`;
  }
  function values(form){
    const select=form.elements.account_choice;
    if(!select)return {};
    const option=select.selectedOptions[0];
    if(!select.value)return {account:form.elements.account.value};
    if(!option?.dataset.matchKey||!option.dataset.version)throw new Error('账户选择不完整，请重新打开后选择。');
    return {account:option.dataset.matchKey,account_id:select.value,account_version:Number(option.dataset.version)};
  }
  async function listing(){
    const c=scope(),list=await request(base,undefined,c);if(!current(c)||!list)return;remember(list);
    openDialog('财务账户',`<p class="note-block">把常用账户登记一次，收付款和银行流水都从这里选择。这里只记识别资料，不连接银行；不要填写完整账号、密码或验证码。</p><div class="actions">${btn('登记财务账户','new')}</div>${list.map(row=>`<article class="record"><div class="record-main"><p class="record-title">${esc(display(row.data))}</p><p>${row.data.status==='active'?'正在使用':'已暂停新登记'} · ${esc(row.data.bank||'未填写银行')} · 人民币</p></div>${btn('查看账户资料','open',row.id)}</article>`).join('')||'<p>尚未登记账户。先登记常用账户，再在收付款和银行导入时选择。</p>'}`,'finance-accounts');
  }
  async function open(id){
    const c=scope(),row=await request(base+'/'+encodeURIComponent(id),undefined,c);if(!current(c)||!row)return;rows.set(row.id,row);
    const d=row.data,names={create:'登记账户',rename:'更改名称',pause:'暂停新登记',resume:'恢复使用'};
    openDialog('账户资料 · '+d.code,summary([['账户名称',d.name],['银行',d.bank||'未填写'],['尾号',d.tail||'未填写'],['币种','人民币'],['当前状态',d.status==='active'?'正在使用':'已暂停新登记']])+`<p class="small muted">账户编号、银行和尾号保留登记时资料。账户实际变更时请另建账户；更改名称或暂停不会改写旧流水，也不代表银行关户。</p><div class="actions">${btn('更改名称','rename',row.id)}${btn(d.status==='active'?'暂停新登记':'恢复使用',d.status==='active'?'pause':'resume',row.id)}${btn('返回账户列表','list')}</div><details class="section-gap"><summary>查看账户办理记录</summary>${d.history.map(h=>`<article class="wf-material"><p>${esc(names[h.action]||'账户办理')} · ${esc(h.actor)} · ${esc(h.at.slice(0,16).replace('T',' '))}</p><p>${esc(h.note)}</p>${h.action==='rename'?`<p>名称：${esc(h.before.name)} → ${esc(h.after.name)}</p>`:''}</article>`).join('')}</details>`,'finance-accounts');
  }
  function form(action,id=''){
    const row=rows.get(id),labels={new:'登记财务账户',rename:'更改名称',pause:'暂停新登记',resume:'恢复使用'};
    if(action!=='new'&&!row)throw new Error('账户资料尚未读取，请重新打开账户。');
    let fields='';
    if(action==='new')fields=`<div class="field-grid">${field('账户编号','code','','required pattern="[A-Za-z](?:[A-Za-z0-9_]|-){1,31}" maxlength="32" placeholder="例如 OPERATING-01"')}${field('账户名称','name','','required minlength="2" maxlength="80"')}${field('银行名称（可选）','bank','','maxlength="80"')}${field('账户尾号（可选，仅四位）','tail','','inputmode="numeric" pattern="[0-9]{4}" maxlength="4"')}</div><p class="small muted">目前仅登记人民币账户。同名账户仍分别管理；账户编号登记后不改。</p>${testCheck}`;
    else if(action==='rename')fields=field('账户名称','name',row.data.name,'required minlength="2" maxlength="80"');
    else fields=`<p>${action==='pause'?'暂停后不再用于新登记，已保存的收付款和银行核对历史不受影响；这不会关闭银行账户。':'恢复后可以再次选择该账户登记新收付款和银行流水。'}</p>`;
    openDialog(labels[action],`<form id="finance-account-form" data-action="${action}" data-id="${esc(id)}" data-version="${row?.version||''}">${fields}${note}${confirm}<div class="form-footer"><button class="primary">${labels[action]}</button>${btn('返回账户列表','list')}</div></form>`,'finance-accounts');
  }
  document.addEventListener('change',event=>{
    if(event.target.name!=='account_choice')return;
    const form=event.target.form,label=form.querySelector('[data-legacy-account]'),input=form.elements.account;
    const selected=Boolean(event.target.value);label.hidden=selected;input.disabled=selected;input.required=!selected;
    delete form._key;
  });
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-finance-account]');if(!button)return;button.disabled=true;const c=scope();
    try{const action=button.dataset.financeAccount;
      if(action==='list')await listing();else if(action==='open')await open(button.dataset.id);else form(action,button.dataset.id);
    }catch(error){if(current(c))notice(error.message,true);}finally{if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(form.id!=='finance-account-form')return;event.preventDefault();if(form._pending)return;
    const c=scope(),currentForm=()=>current(c)&&form.isConnected&&$('#detail').open;
    const fd=new FormData(form),button=event.submitter;form._pending=true;button.disabled=true;form._key ||= crypto.randomUUID();
    try{
      const action=form.dataset.action,body={key:form._key,note:fd.get('note'),confirmed:fd.has('confirmed')};
      if(action==='new')Object.assign(body,{code:fd.get('code'),name:fd.get('name'),bank:fd.get('bank'),tail:fd.get('tail'),currency:'CNY',synthetic:!realData});
      else {body.version=Number(form.dataset.version);if(action==='rename')body.name=fd.get('name');}
      const row=await api(base+(action==='new'?'':'/'+encodeURIComponent(form.dataset.id)+'/'+action),body,{},currentForm);
      if(!currentForm()||!row)return;rows.set(row.id,row);await open(row.id);
      if(state.csrf===c.csrf&&state.page===c.page)notice({new:'账户已登记，登记收付款或导入银行流水时可选择。',rename:'账户名称已更改，旧流水保留登记时资料。',pause:'账户已暂停新登记，旧流水保持不变。',resume:'账户已恢复使用。'}[action]);
    }catch(error){if(currentForm())notice(error.message,true);}finally{if(form.isConnected){form._pending=false;button.disabled=false;}}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('#finance-account-form');if(form&&!form._pending)delete form._key;});
  return {scope,current,picker,values,caption,listing};
})();
