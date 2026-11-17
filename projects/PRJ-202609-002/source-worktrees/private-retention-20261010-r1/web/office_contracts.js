'use strict';
window.OfficeContractUI=(()=>{
  const {input,textarea,table,cell}=OfficeUI.controls;
  let epoch=0,detail=null,grants=[],catalog=new Map(),query='',cursor='';
  const base=()=>'/api/erp/office/purchase/'+encodeURIComponent(detail.summary.id)+'/contracts/grants';
  const level=name=>name==='full_document'?'原文与原件':'业务摘要';
  function scope(){const n=epoch,csrf=state.csrf,nav=state.navigationGeneration,gen=state.dialogGeneration;return ()=>n===epoch&&csrf===state.csrf&&nav===state.navigationGeneration&&gen===state.dialogGeneration&&state.page==='office'&&state.dialogOwner==='office-contracts'&&$('#detail').open;}
  async function open(current){
    epoch++;detail=current;query='';cursor='';catalog=new Map();
    openDialog('合同授权与资料',`<section class="panel"><p>${esc(current.summary.code+' · '+current.summary.title)}</p><div id="office-contract-content">正在读取合同授权记录…</div></section>`,'office-contracts');
    await load();
  }
  async function load(){
    epoch++;const valid=scope();let result;
    try{result=await api(base(),undefined,{},valid);}catch(error){if(valid())notice(error.message,true);return;}
    if(!valid()||!result)return;grants=result.items;
    const rows=grants.map(grant=>`<tr>${cell(grant.source.label)}${cell(grant.source.party)}${cell(grant.source.total)}${cell(grant.status==='active'?'已提供':'已撤销')}${cell(level(grant.share_level))}<td>${result.can_manage&&grant.status==='active'?`<button data-office-contract="revoke" data-id="${esc(grant.id)}">填写原因并撤销</button>`:''}</td></tr>`);
    const history=grants.map(grant=>`<details><summary>${esc(grant.source.label)} · 提供与撤销记录</summary>${table(['操作','资料范围','经办人','时间','原因','该次资料'],grant.history.map(event=>`<tr>${cell(event.action==='publish'?'提供合同':'撤销提供')}${cell(level(event.share_level))}${cell(event.actor_identity.display_name)}${cell(event.at)}${cell(event.reason)}<td>${event.can_view?`<button data-office-contract="material" data-id="${esc(grant.id)}" data-release="${esc(event.release_id)}">查看该次原文与原件</button>`:'摘要记录保留，原文与原件以当前授权为准'}</td></tr>`))}</details>`).join('');
    $('#office-contract-content').innerHTML=`<p>合同提供给本采购，经办人可选择当前获授权的合同作为采购依据。撤销后业务人员不能新增关联或查阅授权原文与原件；管理员仍可查历史，已经保存的摘要、采购依据和原件继续保留。</p>
      ${table(['已提供合同','对方','合同金额（元）','当前状态','资料范围','管理'],rows)}${history}
      ${result.can_manage?`<h3>提供或重新提供合同</h3><p>这里提供已确认合同的资料，不改变原合同，也不代替采购审批。原合同约定变化后，需重新核对并提供。</p><form id="office-contract-query">${input('合同名称或对方','q',query,'search','maxlength="160"',false)}<button type="submit">查询已确认合同</button></form><div id="office-contract-catalog"></div>`:'<p>需要其他合同或原文时，请管理员在本采购提供相应资料。</p>'}`;
    if(result.can_manage)await loadCatalog();
  }
  async function loadCatalog(){
    epoch++;const valid=scope();let result;
    try{result=await api('/api/erp/office/contracts/catalog?'+new URLSearchParams({q:query,...(cursor?{before:cursor}:{})}),undefined,{},valid);}catch(error){if(valid())notice(error.message,true);return;}
    if(!valid()||!result)return;catalog=new Map(result.items.filter(item=>item.can_select).map(item=>[item.id,item]));
    $('#office-contract-catalog').innerHTML=`${table(['原合同','对方','金额（元）','可用情况'],result.items.map(item=>`<tr>${cell(item.label||'待核对合同')}${cell(item.party||'待核对')}${cell(item.total||'待核对')}${cell(item.can_select?'已确认，可选择提供':item.notice||'请先核对原合同')}</tr>`))}
      ${result.next?`<button data-office-contract="next" data-cursor="${esc(result.next)}">下一页</button>`:''}${cursor?'<button data-office-contract="first">返回第一页</button>':''}
      ${catalog.size?`<form id="office-contract-publish"><label>选择已确认合同<select name="contract_id" required><option value="">请选择</option>${[...catalog.values()].map(source=>`<option value="${esc(source.id)}">${esc(source.label+' · '+source.party+' · '+source.total+' 元')}</option>`).join('')}</select></label>
        <label>提供范围<select name="share_level"><option value="summary">业务摘要：名称、对方和金额</option><option value="full_document">原文与原件：合同文字及其原始文件</option></select></label>
        ${textarea('提供目的或重新核对原因','reason','','minlength="10" maxlength="1000"')}<label class="check-row"><input type="checkbox" name="confirmed" required>我已核对本采购与合同，可以向本采购提供所选资料；已保存的业务历史和原件不会因撤销而删除</label><button type="submit">确认并提供合同</button></form>`:'<p>暂未发现可选合同，可先上传本采购的合同原件并联系管理员核对。</p>'}`;
  }
  function revoke(id){
    const grant=grants.find(item=>item.id===id);if(!grant)throw new Error('授权记录已更新，请重新读取。');
    openDialog('撤销合同提供',`<form id="office-contract-revoke" data-id="${esc(id)}"><p>${esc(grant.source.label)}。撤销会停止新关联和业务人员查阅原文与原件，原提供记录、已登记采购依据、已保存原件和旧报告仍保留。</p>${textarea('撤销原因','reason','','minlength="10" maxlength="1000"')}<label class="check-row"><input type="checkbox" name="confirmed" required>已核对撤销范围，确认保留原业务历史</label><button type="submit">确认撤销</button></form>`,'office-contracts');
  }
  async function material(id,release){
    epoch++;const valid=scope();const result=await api(base()+'/'+encodeURIComponent(id)+'/releases/'+encodeURIComponent(release),undefined,{},valid);
    if(!valid()||!result)return;
    const doc=result.material.document;
    openDialog('该次提供的合同资料',`<section class="panel"><h3>${esc(result.source.label)}</h3><p>${esc(result.source.party+' · '+result.source.total+' 元')}</p><p>${esc(result.notice)}</p><p>提供人：${esc(result.actor_identity.display_name)} · ${esc(result.published_at)} · ${esc(result.reason)}</p>
      <p><a href="${base()+'/'+encodeURIComponent(id)+'/releases/'+encodeURIComponent(release)+'/original'}">${doc?'下载该次原件':'下载该次合同原文'}</a></p>
      <details open><summary>提供时的合同原文</summary><pre class="office-transcript">${esc(result.material.text)}</pre></details><button data-office-contract="back">返回授权记录</button></section>`,'office-contracts');
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-office-contract]');if(!button)return;event.preventDefault();
    try{
      const action=button.dataset.officeContract;
      if(action==='revoke')revoke(button.dataset.id);
      else if(action==='material')await material(button.dataset.id,button.dataset.release);
      else if(action==='back')await open(detail);
      else if(action==='next'){cursor=button.dataset.cursor;await loadCatalog();}
      else if(action==='first'){cursor='';await loadCatalog();}
    }catch(error){notice(error.message,true);}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!form.id.startsWith('office-contract-'))return;event.preventDefault();const valid=scope();if(!valid())return;
    const data=new FormData(form),controls=[...form.elements].map(el=>[el,el.disabled]);controls.forEach(([el])=>el.disabled=true);form._key ||=crypto.randomUUID();
    try{
      if(form.id==='office-contract-query'){query=String(data.get('q')||'');cursor='';await loadCatalog();return;}
      let result;
      if(form.id==='office-contract-publish'){
        const source=catalog.get(String(data.get('contract_id')));if(!source)throw new Error('请重新查询并选择已确认合同。');
        const existing=grants.find(grant=>grant.contract_id===source.id);
        result=await api(base(),{key:form._key,purchase_version:detail.summary.version,purchase_fingerprint:detail.summary.source_fingerprint,
          contract_id:source.id,source_fingerprint:source.fingerprint,grant_version:existing?.version||0,
          share_level:data.get('share_level'),reason:data.get('reason'),confirmed:Boolean(data.get('confirmed'))},{},valid);
      }else if(form.id==='office-contract-revoke'){
        const grant=grants.find(item=>item.id===form.dataset.id);if(!grant)throw new Error('授权已更新，请重新读取后撤销。');
        result=await api(base()+'/'+encodeURIComponent(grant.id)+'/revoke',{key:form._key,version:grant.version,reason:data.get('reason'),confirmed:Boolean(data.get('confirmed'))},{},valid);
      }
      if(!valid()||!result)return;delete form._key;await open(detail);notice('合同提供范围已保存，原合同与业务历史仍保留。');
    }catch(error){if(valid())notice(error.message,true);}finally{controls.forEach(([el,disabled])=>{if(el.isConnected)el.disabled=disabled;});}
  });
  return {open};
})();
