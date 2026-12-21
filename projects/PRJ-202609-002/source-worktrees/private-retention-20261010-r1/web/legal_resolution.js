'use strict';

// Owner-recorded facts only. Rechecking never signs, pays or terminates a contract.
const LegalResolutionUI=(()=>{
  const view={contractId:'',listing:null,generation:0};
  const kinds={termination:'解除决定',dispute:'争议处理',exception:'履约例外'};
  const decisions={terminate:'决定解除',continue:'继续履行',settle:'协商解决',escalate:'升级处理',waive:'放弃/豁免',hold:'暂缓决定'};
  const labels={open:'进行中',closed:'已关闭',superseded:'已被替代'};
  const base=id=>`/api/legal/records/${encodeURIComponent(id)}/resolutions`;
  const text=value=>String(value??'');
  const entries=items=>Object.entries(items);
  // React pages (frontend/src/pages/LegalResolution.tsx) lay the data out; this module keeps
  // every read, guard, text and write. A form's context lives here, keyed by form id, together
  // with the page element it was mounted into: a later dialog replaces that element.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['legal-resolutions','legal-resolution-detail','legal-resolution-form'];
  const contexts={};
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
  function context(increment=false){
    if(increment)view.generation++;
    return {contractId:view.contractId,generation:view.generation,domain:typeof state==='object'?state.current:null,
      dialogOpen:$('#detail')?.open,dialogContent:$('#dialog-body')?.firstElementChild??null};
  }
  function current(ctx,waiting=false){
    return ctx.contractId===view.contractId&&ctx.generation===view.generation
      &&(ctx.domain===null||typeof state!=='object'||ctx.domain===state.current)
      &&(!waiting||(ctx.dialogContent===($('#dialog-body')?.firstElementChild??null)&&(!ctx.dialogOpen||$('#detail')?.open)));
  }
  function form(title,id,props,values={}){
    show(title,'legal-resolution-form',{id,notes:[],fields:null,review:null,evidence:null,note:false,...props});
    contexts[id]=Object.freeze({...context(),...values});
  }
  function evidence(owner,originals,selected=[]){
    return {items:originals.filter(row=>!row.error).map(row=>({id:row.id,label:text(row.filename||row.id),size:Number(row.size||0).toLocaleString(),href:`/api/legal/records/${encodeURIComponent(owner)}/originals/${encodeURIComponent(row.id)}`,checked:selected.includes(row.id)}))};
  }
  function actions(item,target=view.listing?.recheck_contract){
    const none={buttons:[],blocked:false};
    if(item.status==='superseded')return item.replaced_by?{buttons:[{action:'replacement',label:'查看替代决定',id:item.replaced_by.resolution_id,contract:item.replaced_by.contract_id}],blocked:false}:none;
    if(item.stale)return target?{buttons:[{action:'recheck',label:'对照当前原件替代重核',id:item.id}],blocked:false}:{buttons:[],blocked:true};
    if(item.status==='closed')return {buttons:[{action:'reopen',label:'重新打开',id:item.id}],blocked:false};
    const required=item.external_review_required??item.external_review?.required;
    const status=item.external_review_status??item.external_review?.status;
    return {buttons:[...(required&&status!=='completed'?[{action:'review',label:'登记外部复核',id:item.id}]:[]),{action:'close',label:'核对并关闭',id:item.id}],blocked:false};
  }
  function render(data){
    show('解除 / 争议 / 例外记录','legal-resolutions',{notice:text(data.notice),contract:`合同版本 ${text(data.contract.version)} · ${text(data.contract.status)}`,
      items:(data.items||[]).map(item=>({id:item.id,title:`${text(kinds[item.kind])} · ${text(decisions[item.decision])}`,line:`${text(labels[item.status]||item.status)}${item.stale?' · 需重核':''} · 原件依据 ${item.evidence_count||0} 件`,actions:actions(item)})),
      canCreate:['active','completed'].includes(data.contract.status)});
  }
  async function open(contractId){
    view.contractId=contractId;
    const ctx=context(true);let listing;
    try{listing=await api(base(contractId));}
    catch(error){if(current(ctx,true))throw error;return false;}
    if(!current(ctx,true))return false;
    view.listing=listing;render(listing);return true;
  }
  async function load(id){
    const ctx=context(true);let row;
    try{row=await api(`${base(ctx.contractId)}/${encodeURIComponent(id)}`);}
    catch(error){if(current(ctx,true))throw error;return null;}
    return current(ctx,true)?row:null;
  }
  async function detail(id){
    const row=await load(id);if(!row)return;
    const d=row.data,review=d.external_review||{};
    show('决定详情','legal-resolution-detail',{stale:Boolean(row.stale),
      rows:[['类型',kinds[d.kind]],['决定',decisions[d.decision]],['状态',labels[d.status]],['发生日期',d.occurred_on],['跟进日期',d.follow_up_due||'未设置'],['责任方',d.responsible?.party||'未设置'],['责任期限',d.responsible?.due||'未设置'],['外部复核',review.required?(review.status==='completed'?'已登记':'待登记'):'未要求']].map(([k,v])=>[k,text(v)]),
      reason:text(d.reason),impact:text(d.impact),
      review:review.required?{line:`复核人：${text(review.reviewer||'未登记')} · 参考编号：${text(review.reference||'未登记')}`,outcome:text(review.outcome||'')}:null,
      evidence:(d.evidence||[]).map(ref=>({href:`/api/legal/records/${encodeURIComponent(view.contractId)}/originals/${encodeURIComponent(ref)}`,label:text(ref)})),
      history:(d.history||[]).map(event=>`${text(event.action)} · ${text(event.actor)} · ${text(event.at)}：${text(event.note)}`),
      actions:actions({...d,id:row.id,stale:row.stale},row.recheck_contract)});
  }
  function decisionFields(data={},recheck=false){
    return {recheckKind:recheck?text(data.kind):null,kinds:entries(kinds),kind:data.kind||'termination',decisions:entries(decisions),decision:data.decision||'terminate',
      today:today(),followUp:text(data.follow_up_due||''),party:text(data.responsible?.party||''),due:text(data.responsible?.due||''),reviewRequired:Boolean(data.external_review?.required),impact:text(data.impact||'')};
  }
  async function actionForm(action,id){
    const row=await load(id);if(!row)return;
    const d=row.data;
    if(action==='recheck'){
      const target=row.recheck_contract;
      if(!row.stale||!target||!['open','closed'].includes(d.status))throw Error('请刷新并查看当前可办理的决定。');
      form('对照当前原件替代重核','lr-recheck',{notes:[{text:'旧决定和原件全部保留。保存后停止旧提醒，新决定仍需核对关闭；不等于解除合同或法律意见。',block:true},{text:`目标合同 ${text(target.title||target.id)} · 版本 ${text(target.version)}`,block:false}],fields:decisionFields(d,true),evidence:evidence(target.id,target.originals||[])},{version:row.version,resolutionId:row.id,targetContractId:target.id,contractVersion:target.version,kind:d.kind,externalReviewRequired:d.external_review?.required===true});return;
    }
    if(d.status==='superseded'||(row.stale&&action!=='reopen'))throw Error('旧决定不能继续办理，请先替代重核。');
    if(action==='review'){
      form('登记外部专业复核','lr-review',{notes:[{text:'仅登记本人收到并核对的复核事实，不验证专业资质或生成法律意见。',block:true}],review:{today:today()},evidence:evidence(view.contractId,view.listing?.originals||[],d.evidence||[])},{version:row.version,resolutionId:row.id});return;
    }
    form(action==='close'?'核对并关闭决定':'重新打开决定','lr-action',{notes:[{text:'只记录本次内部核对，保留历史，不自动改变合同状态。',block:false}],evidence:action==='close'?evidence(view.contractId,view.listing?.originals||[],d.evidence||[]):null,note:true},{version:row.version,resolutionId:row.id,action});
  }
  async function openFromReminder(contractId,resolutionId){if(await open(contractId))if(resolutionId)await detail(resolutionId);}
  document.addEventListener('click',async event=>{
    const element=event.target.closest('[data-legal-resolution-action]');if(!element)return;
    if(!element.isConnected||!$('#detail')?.open)return;
    const action=element.dataset.legalResolutionAction,id=element.dataset.id;
    element.disabled=true;
    try{
      if(action==='new')form('登记解除 / 争议 / 例外决定','lr-create',{notes:[{text:'只记录本人已经作出的业务决定，不代替专业意见或外部行动。',block:true}],fields:decisionFields(),evidence:evidence(view.contractId,view.listing.originals||[])},{version:view.listing.contract.version});
      else if(action==='list')await open(view.contractId);
      else if(action==='detail')await detail(id);
      else if(action==='replacement')await openFromReminder(element.dataset.contract,id);
      else if(['recheck','review','close','reopen'].includes(action))await actionForm(action,id);
      else if(action==='back'){$('#detail').close();view.generation++;if(typeof showDetail==='function')showDetail('legal',view.contractId);}
    }catch(error){notice(error.message,true);}finally{if(element.isConnected)element.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const element=event.target;if(!element.id.startsWith('lr-'))return;event.preventDefault();
    const ctx=contexts[element.id];if(!element.isConnected||!ctx||!current(ctx,true)){notice('旧表单已失效，请重新打开原记录核对。',true);return;}
    const submitter=event.submitter;if(submitter)submitter.disabled=true;
    try{
      const data=new FormData(element);element._key||=crypto.randomUUID();
      let payload={version:ctx.version,key:element._key,confirmed:data.has('confirmed')},path=base(ctx.contractId);
      if(element.id==='lr-create'||element.id==='lr-recheck'){
        payload={...payload,kind:ctx.kind||data.get('kind'),decision:data.get('decision'),reason:data.get('reason'),impact:data.get('impact'),occurred_on:data.get('occurred_on'),follow_up_due:data.get('follow_up_due')||null,responsible_party:data.get('responsible_party')||null,responsible_due:data.get('responsible_due')||null,requires_external_review:ctx.externalReviewRequired===true||data.has('requires_external_review'),evidence:data.getAll('evidence')};
        if(element.id==='lr-recheck'){payload.target_contract_id=ctx.targetContractId;payload.contract_version=ctx.contractVersion;path+=`/${encodeURIComponent(ctx.resolutionId)}/recheck`;}
      }else if(element.id==='lr-review'){
        payload={...payload,reviewer:data.get('reviewer'),reference:data.get('reference'),outcome:data.get('outcome'),reviewed_on:data.get('reviewed_on'),evidence:data.getAll('evidence')};path+=`/${encodeURIComponent(ctx.resolutionId)}/review`;
      }else if(element.id==='lr-action'){
        payload={...payload,action:ctx.action,note:data.get('note'),evidence:data.getAll('evidence')};path+=`/${encodeURIComponent(ctx.resolutionId)}/action`;
      }else return;
      await api(path,payload);if(!element.isConnected||!current(ctx,true))return;
      if(await open(ctx.contractId))notice('记录已保存，合同状态未自动改变；请继续核对当前待办。');
    }catch(error){if(element.isConnected&&current(ctx,true))notice(error.message,true);}finally{if(submitter?.isConnected)submitter.disabled=false;}
  });
  return {open,openFromReminder};
})();
