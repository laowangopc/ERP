'use strict';
const FinanceAccountsUI=(()=>{
  const base='/api/finance-operations/accounts',rows=new Map();
  const text=value=>String(value??'');
  const btn=(label,action,id='')=>({label,action,id});
  const field=(label,name,value='',attrs={})=>({label,name,value:text(value),...attrs});
  // React pages (frontend/src/pages/FinanceAccounts.tsx) lay the data out; this module keeps every read, text,
  // decision and write. Dialog pages are dropped when the dialog closes.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['finance-accounts','finance-account-detail','finance-account-form'];
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'','finance-accounts');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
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
  // The accounts a form can choose from, for the AccountPicker page part.
  async function choices(c,selected=null){
    const list=await request(base,undefined,c);if(!current(c)||!list)return null;remember(list);
    const active=list.filter(row=>row.data.status==='active'),chosen=selected&&active.find(row=>row.id===selected.id);
    return {options:active.map(row=>({id:row.id,key:text(row.data.match_key),version:row.version,label:display(row.data)})),chosen:chosen?.id||'',alias:chosen?'':text(selected?.alias)};
  }
  // The same picker as markup, for the bank import form until that module moves to React.
  async function picker(c,selected=null){
    const {options,chosen,alias}=await choices(c,selected)||{};if(!options)return null;
    return `<fieldset class="section-gap"><legend>选择资金账户</legend><label>财务账户<select name="account_choice" aria-label="财务账户"><option value="">按原有账户别名登记</option>${options.map(row=>`<option value="${esc(row.id)}" data-match-key="${esc(row.key)}" data-version="${row.version}"${chosen===row.id?' selected':''}>${esc(row.label)}</option>`).join('')}</select></label><label data-legacy-account${chosen?' hidden':''}>账户别名<input name="account" aria-label="账户别名" value="${esc(alias)}" minlength="2" maxlength="80" ${chosen?'disabled':'required'}></label><p class="small muted">新账户请先登记后选择。旧别名保留原样，不会自动合并；暂停的账户不用于新登记。</p></fieldset>`;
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
    show('财务账户','finance-accounts',{rows:list.map(row=>({id:row.id,title:display(row.data),meta:`${row.data.status==='active'?'正在使用':'已暂停新登记'} · ${text(row.data.bank||'未填写银行')} · 人民币`}))});
  }
  async function open(id){
    const c=scope(),row=await request(base+'/'+encodeURIComponent(id),undefined,c);if(!current(c)||!row)return;rows.set(row.id,row);
    const d=row.data,names={create:'登记账户',rename:'更改名称',pause:'暂停新登记',resume:'恢复使用'};
    show('账户资料 · '+d.code,'finance-account-detail',{
      rows:[['账户名称',text(d.name)],['银行',text(d.bank||'未填写')],['尾号',text(d.tail||'未填写')],['币种','人民币'],['当前状态',d.status==='active'?'正在使用':'已暂停新登记']],
      actions:[btn('更改名称','rename',row.id),btn(d.status==='active'?'暂停新登记':'恢复使用',d.status==='active'?'pause':'resume',row.id),btn('返回账户列表','list')],
      history:d.history.map(h=>({title:`${names[h.action]||'账户办理'} · ${text(h.actor)} · ${h.at.slice(0,16).replace('T',' ')}`,note:text(h.note),change:h.action==='rename'?`名称：${text(h.before.name)} → ${text(h.after.name)}`:''}))});
  }
  function form(action,id=''){
    const row=rows.get(id),labels={new:'登记财务账户',rename:'更改名称',pause:'暂停新登记',resume:'恢复使用'};
    if(action!=='new'&&!row)throw new Error('账户资料尚未读取，请重新打开账户。');
    const name=value=>field('账户名称','name',value,{minLength:2,maxLength:80});
    const fields=action==='new'?[field('账户编号','code','',{pattern:'[A-Za-z](?:[A-Za-z0-9_]|-){1,31}',maxLength:32,placeholder:'例如 OPERATING-01'}),name(''),field('银行名称（可选）','bank','',{maxLength:80,required:false}),field('账户尾号（可选，仅四位）','tail','',{inputMode:'numeric',pattern:'[0-9]{4}',maxLength:4,required:false})]:action==='rename'?[name(row.data.name)]:[];
    const hint=action==='new'?'目前仅登记人民币账户。同名账户仍分别管理；账户编号登记后不改。':action==='pause'?'暂停后不再用于新登记，已保存的收付款和银行核对历史不受影响；这不会关闭银行账户。':action==='resume'?'恢复后可以再次选择该账户登记新收付款和银行流水。':'';
    show(labels[action],'finance-account-form',{action,id,version:text(row?.version),fields,hint,testCheck:action==='new'&&testCheck!=='',submit:labels[action]});
  }
  document.addEventListener('change',event=>{
    if(event.target.name!=='account_choice')return;
    const form=event.target.form,label=form.querySelector('[data-legacy-account]'),input=form.elements.account;
    delete form._key;
    if(form.closest('.react-page'))return; // AccountPicker shows and hides the alias itself
    const selected=Boolean(event.target.value);label.hidden=selected;input.disabled=selected;input.required=!selected;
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
  return {scope,current,choices,picker,values,caption,listing};
})();
