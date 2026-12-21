'use strict';

// Employment-contract facts are linked to signed legal records. The UI never
// signs, decides legal validity, or changes the employee's active status.
const LaborContractUI=(()=>{
  const s={employeeId:'',listing:null,current:null};
  let readGeneration=0;
  function readOwner(){return {generation:++readGeneration,page:state.page,csrf:state.csrf,
    navigation:state.navigationGeneration||0,dialog:state.dialogGeneration||0,opened:!!$('#detail')?.open};}
  function readIsCurrent(owner){
    const dialog=state.dialogGeneration||0,opened=!!$('#detail')?.open;
    return owner.generation===readGeneration&&state.page===owner.page&&state.csrf===owner.csrf
      &&(state.navigationGeneration||0)===owner.navigation&&!$('#workspace')?.hidden
      &&opened===owner.opened&&(dialog===owner.dialog||!opened&&!owner.opened&&dialog===owner.dialog+1);
  }
  const base=()=>`/api/people/employment/${encodeURIComponent(s.employeeId)}/labor-contracts`;
  const detailBase=id=>`/api/people/labor-contracts/${encodeURIComponent(id)}`;
  const text=value=>String(value??'');
  const status={current:'当前合同',renewed:'已续签',ended:'已登记终止'};
  // React pages (frontend/src/pages/LaborContracts.tsx) lay the data out; this module keeps
  // every read, guard, text and write. Dialog pages are dropped when the dialog closes.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['labor-contracts','labor-contract-link','labor-contract-end'];
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
  const current=()=>s.listing.items.find(item=>item.status==='current');
  const options=(exclude='')=>s.listing.candidates.filter(item=>item.id!==exclude).map(item=>({value:item.id,label:`${text(item.title)} · ${text(item.signed_on)} · ${text(item.id.slice(0,8))}`}));

  function render(focus=''){
    const data=s.listing,employee=data.employee,active=current();
    const eligible=['onboarding','active'].includes(employee.status);
    const review=data.readiness;
    show(`${text(employee.name)} · 劳动合同`,'labor-contracts',{
      notice:text(data.notice),
      review:review?`${review.stage==='onboarding'?'入职':'离职'}办理核对：${text(review.message)}${review.exception?' 请在办理说明中写明缺件情况，后续补收。':''}`:null,
      actions:[...(!active&&eligible?[{action:'create',label:'关联已签劳动合同',primary:true}]:[]),{action:'employment',label:'查看员工原件'},{action:'refresh',label:'刷新核对'}],
      missing:!active&&eligible&&!data.candidates.length,
      rows:data.items.map(item=>{
        const check=item.source_check||{},legal=item.legal||{};
        return {id:item.id,focus:item.id===focus,title:`${text(legal.title)} · ${text(status[item.status]||item.status)}`,period:`${text(item.start_on)} 至 ${text(item.end_on)}`,
          checked:Boolean(check.current),attention:!check.current&&item.status==='current',legal:text(legal.id),
          originals:(legal.originals||[]).map(file=>({href:`/api/legal/records/${encodeURIComponent(legal.id)}/originals/${encodeURIComponent(file.id)}`,label:text(file.filename)})),
          problem:!check.current?`${text(check.problem)}${item.status!=='current'?'（历史记录不自动更改）':''}`:null,
          end:item.end_result?`终止结果：${item.end_result.type==='early'?'提前终止':'到期终止'} · ${text(item.end_result.effective_on)} · ${text(item.end_result.reason)}`:null,
          actions:[...(item.status==='current'?[{action:'renew',label:'登记续签',id:item.id},{action:'end',label:'登记终止结果',id:item.id}]:[]),{action:'legal',label:'查看法务合同',id:legal.id}]};
      }),
    });
  }

  async function open(employeeId,focus=''){
    const owner=readOwner(),current=()=>readIsCurrent(owner);let listing;
    try{listing=await api('/api/people/employment/'+encodeURIComponent(employeeId)+'/labor-contracts',undefined,{},current);}
    catch(error){if(current())throw error;return false;}
    if(!current())return false;
    if(!listing?.employee||listing.employee.id!==employeeId||!Array.isArray(listing.items))throw new Error('劳动合同资料未读取完整，请重新打开记录。');
    s.employeeId=employeeId;s.listing=listing;
    s.current=null;
    render(focus);
    return true;
  }

  function linkForm(previous){
    const old=previous? s.listing.items.find(item=>item.id===previous):null;
    if(previous&&!old)throw new Error('原劳动合同记录已变化，请刷新后重试。');
    const choices=options(old?.legal.id||'');
    if(!choices.length){notice('没有可关联的新签署合同，请先在法务事项核对续签原件。',true);return;}
    s.current=old;
    show(old?'登记劳动合同续签':'关联已签劳动合同','labor-contract-link',{previous:previous||'',renew:Boolean(old),start:text(old?old.end_on:today()),choices});
  }

  async function endForm(id){
    const row=s.listing.items.find(item=>item.id===id);
    if(!row||row.status!=='current')throw new Error('当前合同记录已变化，请刷新后重试。');
    s.current=row;
    const decisions=await api(`/api/legal/records/${encodeURIComponent(row.legal.id)}/resolutions`);
    const allowed=(decisions.items||[]).filter(item=>item.kind==='termination'&&item.decision==='terminate'&&item.status==='closed'&&!item.stale&&item.evidence_count>0);
    show('登记劳动合同终止结果','labor-contract-end',{today:today(),endOn:text(row.end_on),
      decisions:allowed.map(item=>({value:item.id,label:`${text(item.occurred_on)} · ${text(item.id.slice(0,8))}`})),
      originals:s.listing.originals.filter(item=>!item.error).map(item=>({id:item.id,label:`${text(item.filename)} · ${Number(item.size||0).toLocaleString()} 字节`}))});
  }

  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-labor-contract],[data-lc]');
    if(!target)return;
    target.disabled=true;
    try{
      if(target.dataset.laborContract)await open(target.dataset.laborContract);
      else if(target.dataset.lc==='create')linkForm('');
      else if(target.dataset.lc==='renew')linkForm(target.dataset.id);
      else if(target.dataset.lc==='end')await endForm(target.dataset.id);
      else if(target.dataset.lc==='refresh')await open(s.employeeId);
      else if(target.dataset.lc==='employment')await EmploymentUI.open(s.employeeId);
      else if(target.dataset.lc==='legal'){state.page='legal';await refresh();showDetail('legal',target.dataset.id);}
    }catch(error){notice(error.message,true);}
    finally{if(target.isConnected)target.disabled=false;}
  });

  document.addEventListener('submit',async event=>{
    const form=event.target;
    if(!form.id.startsWith('lc-'))return;
    event.preventDefault();
    const button=event.submitter,data=new FormData(form);
    form._key ||= crypto.randomUUID();
    if(button)button.disabled=true;
    try{
      if(form.id==='lc-link'){
        const previous=form.dataset.previous;
        const row=s.listing.items.find(item=>item.id===previous);
        const payload={key:form._key,version:previous?row.version:s.listing.employee.version,
          legal_contract_id:data.get('legal_contract_id'),start_on:data.get('start_on'),end_on:data.get('end_on'),
          note:data.get('note'),confirmed:data.has('confirmed')};
        await api(previous?detailBase(previous)+'/renew':base(),payload);
      }else if(form.id==='lc-end'){
        const row=s.current,refs=data.getAll('evidence_ids'),early=data.get('result')==='early';
        if(!refs.length)throw new Error('请先选择至少一件已核对的员工原件。');
        if(early&&!data.get('legal_resolution_id'))throw new Error('提前终止须先选择已关闭的法务解除决定。');
        await api(detailBase(row.id)+'/end',{key:form._key,version:row.version,result:data.get('result'),
          effective_on:data.get('effective_on'),reason:data.get('reason'),evidence_ids:refs,
          legal_resolution_id:early?data.get('legal_resolution_id'):null,confirmed:data.has('confirmed')});
      }
      await refresh();await open(s.employeeId);notice('劳动合同办理记录已保存；员工在职状态未自动改变。');
    }catch(error){notice(error.message,true);}
    finally{if(button?.isConnected)button.disabled=false;}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="lc-"]');if(form)delete form._key;});

  async function openFromReminder(recordId){
    const owner=readOwner(),current=()=>readIsCurrent(owner);let result;
    try{result=await api(detailBase(recordId),undefined,{},current);}
    catch(error){if(current())throw error;return false;}
    if(!current())return false;
    const navigation=state.navigationGeneration||0,rendered=state.renderedPage||state.page;
    const expected=navigation+(rendered!=='people'?1:0);
    state.page='people';await refresh();
    if(owner.generation!==readGeneration||state.page!=='people'||state.csrf!==owner.csrf
        ||(state.navigationGeneration||0)!==expected||$('#workspace')?.hidden)return false;
    return open(result.employee.id,recordId);
  }
  return {open,openFromReminder};
})();
