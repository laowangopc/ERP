'use strict';
// Manual, case-scoped mappings. No step or HR record is completed here.
// The dialog is the React page 'workflow-policy-links' and, once a policy's original has been
// read, 'workflow-policy-fields' inside #hr-links-fields (frontend/src/pages/WorkflowPolicyLinks.tsx).
// This module still reads, guards, adds/removes the pending links and sends the save.
const PeoplePolicyWorkflowUI=(()=>{
  let editor=null;
  const current=ctx=>editor===ctx&&ctx.bridge.isCurrent();
  const button=(label,action,value='')=>`<button type="button" data-hrlinks="${action}" data-value="${esc(value)}">${esc(label)}</button>`;
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  function mount(page,host,props){
    if(!host)return false;
    if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}
    react().mount(page,host,props);return true;
  }
  const inputLink=link=>({policy_id:link.policy_id,policy_version:link.policy_version,clause:link.clause,step:link.step,material_map:link.material_map});

  async function open(row,bridge){
    if(!bridge?.isCurrent()||!row)return;
    const copy=structuredClone(row);
    const ctx={row:copy,bridge,rows:[],selected:null,links:(copy.data.policy_links||[]).map(link=>({...inputLink(link),citation:link.citation})),read:0,selection:0,status:'idle',command:null};
    editor=ctx;await readPolicies(ctx);
  }
  async function readPolicies(ctx){
    if(!current(ctx)||ctx.status!=='idle')return;
    const generation=++ctx.read,reading=()=>current(ctx)&&generation===ctx.read;
    ctx.bridge.openDialog('正在读取本事项的制度关联','<p role="status">正在读取当前制度，请稍候。</p>');
    try{
      const rows=await api('/api/people/policies',undefined,{},reading);
      if(!reading())return;
      ctx.rows=rows.filter(item=>item.data.status==='active'&&item.data.effective_on<=today()&&(!item.data.expires_on||item.data.expires_on>=today()));
      paint(ctx);
    }catch(error){
      if(reading())ctx.bridge.openDialog('制度关联未读取',`<p role="status">请检查连接后重新读取，或返回原事项核对。尚未保存任何关联。</p>${button('重新读取','retry-read')}${button('返回办理记录','back')}`);
    }
  }
  function paint(s){
    if(!current(s)||s.status!=='idle')return;
    s.selection++;s.selected=null;
    const steps=s.row.data.definition.steps,fields=s.row.data.definition.materials;
    if(!s.bridge.openDialog('核对本事项的制度与材料',''))return;
    mount('workflow-policy-links',$('#dialog-body'),{
      policies:s.rows.map(row=>({value:row.id,label:row.data.title+' · 第 '+row.data.revision+' 版'})),
      links:s.links.map(link=>({title:`${link.citation?.title||'制度'} · 第 ${link.citation?.revision||'待核对'} 版 · 第 ${link.clause} 条 → ${steps.find(item=>item.key===link.step)?.title||'待核对步骤'}`,
        materials:Object.entries(link.material_map).map(([name,key])=>name+' → '+(fields.find(item=>item.key===key)?.label||'待核对材料')).join('；')||'此条未列材料。'}))});
  }
  function paintFields(s){
    const row=s.selected;if(!row)return;
    const definition=s.row.data.definition;
    mount('workflow-policy-fields',$('#hr-links-fields'),{
      clauses:row.data.clauses.map((clause,index)=>({value:String(index+1),label:'第 '+(index+1)+' 条 · '+clause.heading,text:clause.text,materials:clause.materials})),
      steps:definition.steps.map(step=>({value:step.key,label:step.title,fields:definition.materials.filter(field=>step.materials.includes(field.key)).map(field=>({value:field.key,label:field.label}))}))});
  }
  document.addEventListener('change',async event=>{
    const s=editor,form=event.target.closest('#hr-links-add');
    if(s&&current(s)&&s.status==='idle'&&form?.isConnected&&form===$('#hr-links-add')){
      try{
        if(event.target.name==='policy_id'){
          const generation=++s.selection,id=event.target.value;s.selected=null;react()?.unmount('workflow-policy-fields');if(!id)return;
          const selected=()=>current(s)&&s.status==='idle'&&generation===s.selection&&form.isConnected&&form===$('#hr-links-add')&&form.elements.policy_id.value===id;
          try{
            const result=await api('/api/people/policies/'+encodeURIComponent(id)+'/sources',undefined,{},selected);
            if(!selected())return;
            if(!result.source_check?.ready||result.record?.id!==id)throw new Error('original unavailable');
            s.selected=result.record;paintFields(s);
          }catch(error){if(selected()){notice('制度原件未读取或尚未核对完整，请重新选择制度读取原文；不要据此添加关联。',true);}}
        }
      }catch(error){if(current(s))notice('制度材料选项未读取，请重新选择并核对原文。',true);}
    }
  });
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-hrlinks]'),s=editor;if(!target||!s||!current(s)||s.status==='pending')return;target.disabled=true;
    try{
      if(target.dataset.hrlinks==='remove'&&s.status==='idle'){
        const index=Number(target.dataset.value);if(!Number.isInteger(index)||index<0||index>=s.links.length)return;
        s.links.splice(index,1);paint(s);
      }else if(target.dataset.hrlinks==='retry-read')await readPolicies(s);
      else if(target.dataset.hrlinks==='retry-save')await save(s,$('#hr-links-save'),true);
      else if(target.dataset.hrlinks==='back')await WorkflowUI.openFromReminder('people',s.row.id);
    }catch(error){if(current(s))notice('办理记录未读取，请检查连接后重新打开原事项核对。',true);}finally{if(current(s)&&target.isConnected)target.disabled=false;}
  });
  function lock(s,disabled){
    if(!current(s))return;
    for(const id of ['#hr-links-add','#hr-links-save'])for(const control of $(id)?.querySelectorAll('input,select,textarea,button')||[])control.disabled=disabled;
    for(const control of $('#dialog-body').querySelectorAll('[data-hrlinks="remove"]'))control.disabled=disabled;
  }
  function uncertain(s){
    if(!current(s))return;
    s.status='unknown';lock(s,true);
    const message='保存结果尚未确认。请先返回原事项核对；如决定重试，只会重发本次原内容和提交编号，不会发送修改后的内容。';
    $('#hr-links-recovery').innerHTML=`<p class="note-block">${message}</p>${button('重试本次原内容','retry-save')}${button('返回原事项核对','back')}`;
    notice(message,true);
  }
  async function save(s,form,retry=false){
    if(!current(s)||!form?.isConnected||form!==$('#hr-links-save')||s.status==='pending')return;
    if(retry? s.status!=='unknown'||!s.command : s.status!=='idle')return;
    if(!retry){
      const fd=new FormData(form);
      s.command=Object.freeze({path:'/api/workflows/people/cases/'+encodeURIComponent(s.row.id)+'/policies',csrf:state.csrf,
        body:JSON.stringify({key:crypto.randomUUID(),version:s.row.version,links:s.links.map(inputLink),reason:fd.get('reason'),confirmed:fd.has('confirmed')})});
    }
    const command=s.command;s.status='pending';lock(s,true);
    $('#hr-links-recovery').innerHTML='<p role="status">正在保存本次制度关联，请稍候。切换或关闭后，请重新打开原事项核对结果。</p>';
    let response,row;
    try{
      response=await fetch(command.path,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':command.csrf},body:command.body});
      if(!current(s))return;
      if(response.status===401){showLogin();return;}
      if(response.status===400||response.status===422){
        s.status='idle';s.command=null;lock(s,false);$('#hr-links-recovery').innerHTML='';
        notice('本次提交未通过核对，请检查材料、确认项和原业务结果后再试。',true);return;
      }
      if(response.status===409){
        s.status='conflict';s.command=null;
        $('#hr-links-recovery').innerHTML=`<p class="note-block">原事项或版本已变化，请返回原记录核对保存结果，再决定是否调整关联。</p>${button('返回原事项核对','back')}`;
        notice('原事项或版本已变化，请返回原记录重新核对；本页不会重复提交。',true);return;
      }
      if(!response.ok){uncertain(s);return;}
      row=await response.json();if(!current(s))return;
      if(row?.id!==s.row.id||!Number.isInteger(row.version)||row.version<=s.row.version||row.kind!=='workflow_case'||!Array.isArray(row.data?.policy_links)){uncertain(s);return;}
    }catch(error){if(current(s))uncertain(s);return;}
    s.status='saved';s.command=null;
    // This continuation only reads. A failed refresh cannot repeat the acknowledged POST.
    await s.bridge.saved(row);
  }
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['hr-links-add','hr-links-save'].includes(form.id))return;
    event.preventDefault();const s=editor;
    if(!s||!current(s)||s.status!=='idle'||!form.isConnected||form!==$('#'+form.id))return;
    if(form.id==='hr-links-save'){await save(s,form);return;}
    const submit=event.submitter;if(submit)submit.disabled=true;
    try{
      const fd=new FormData(form);
      if(form.id==='hr-links-add'){
        if(!s.selected||!fd.get('clause')||!fd.get('step'))throw new Error('请先选择当前制度、原文条目和适用步骤。');
        const index=Number(fd.get('clause')),clause=s.selected.data.clauses[index-1];
        const material_map=Object.fromEntries(clause.materials.map((name,i)=>[name,fd.get('map-'+i)]));
        if(Object.values(material_map).some(value=>!value)||new Set(Object.values(material_map)).size!==clause.materials.length)throw new Error('请为每项制度材料选择不同的流程材料。');
        if(s.links.some(link=>link.policy_id===s.selected.id&&link.clause===index&&link.step===fd.get('step')))throw new Error('本步骤已选择这条制度内容，不用重复添加。');
        if(s.links.length>=20)throw new Error('本事项最多关联 20 条制度内容，请核对后再添加。');
        s.links.push({policy_id:s.selected.id,policy_version:s.selected.version,clause:index,step:fd.get('step'),material_map,citation:{title:s.selected.data.title,revision:s.selected.data.revision}});
        paint(s);notice('已加入待保存关联；请核对后确认保存。');
      }
    }catch(error){if(current(s))notice(error.message,true);}finally{if(current(s)&&submit?.isConnected)submit.disabled=false;}
  });
  document.addEventListener('input',event=>{const s=editor,form=event.target.closest('#hr-links-save');if(s&&current(s)&&s.status==='idle'&&form?.isConnected&&form===$('#hr-links-save'))s.command=null;});
  return {open};
})();
