'use strict';
window.OfficeProcurementUI=(()=>{
  const {input,textarea,table,cell,baseFields}=OfficeUI.controls;
  const actions=new Set(['receive','return','correct-receipt','post-stock','waive','propose-order-change','approve-order-change','record-order-change','withdraw-order-change']);
  const names={receive:'登记采购验收',return:'登记退货','correct-receipt':'审核并更正验收','post-stock':'补登记耗材入库',waive:'审核取消未交余量','propose-order-change':'提出订单变更','approve-order-change':'审核订单变更','record-order-change':'登记供应商变更结果','withdraw-order-change':'撤回待办变更'};
  const assetStates={available:'可用',loaned:'已领用',repair:'维修中',lost:'待核对',receipt_corrected:'原验收已更正',returned_to_supplier:'已退还供应商',disposed:'已处置'};
  let epoch=0,detail=null,receipt=null,stockRows=new Map(),reusable=new Map(),resourceAssets=new Map();
  const path=id=>'/api/erp/office/purchase/'+encodeURIComponent(id);
  const milli=value=>Math.round(Number(value||0)*1000);
  const quantity=value=>String(value/1000);
  function scope(){const s={epoch,csrf:state.csrf,nav:state.navigationGeneration,dialog:state.dialogGeneration};return ()=>epoch===s.epoch&&state.csrf===s.csrf&&state.navigationGeneration===s.nav&&state.dialogGeneration===s.dialog&&state.page==='office'&&$('#detail').open;}
  function form(action,extra,source=detail){
    openDialog(names[action],`<form id="office-proc-action" data-action="${action}">${extra}${baseFields(source)}<button type="submit">核对并保存</button></form>`,'office-procurement');
  }
  function stockOptions(unit,chosen=''){
    return '<option value="">请选择同单位的库存品目</option>'+[...stockRows.values()].filter(row=>row.fields.unit===unit).map(row=>`<option value="${esc(row.id)}" ${chosen===row.id?'selected':''} ${row.count_pending||row.fields.status!=='active'?'disabled':''}>${esc(row.fields.code+' · '+row.fields.title+' · 库存 '+row.quantity+' '+row.fields.unit+(row.count_pending?' · 盘点待处理':''))}</option>`).join('');
  }
  function assetBox(lineId){
    const code=(!realData?'TEST-':'')+'ASSET-'+crypto.randomUUID().slice(0,8);
    return `<fieldset data-proc-asset><legend>逐件资产</legend><label>新增或重登记<select name="reuse_asset"><option value="">新增资产</option>${[...reusable.values()].filter(row=>row.fields.status==='receipt_corrected'&&row.purchase_source.line_id===lineId).map(row=>`<option value="${esc(row.id)}">重新登记 ${esc(row.fields.code)}</option>`).join('')}</select></label>${input('资产编号','asset_code',code,'text','pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,39}" maxlength="40"')}${input('位置','asset_location','','text','maxlength="160"')}${input('序列号（可选）','asset_serial','','text','maxlength="100"',false)}</fieldset>`;
  }
  function receivedRows(){
    const p=detail.purchase.data.procurement;
    return p.lines.map(line=>{
      const remaining=detail.totals.lines[line.line_id].remaining;
      return `<fieldset data-proc-receive data-id="${esc(line.line_id)}" data-category="${line.category}" data-unit="${esc(line.unit)}"><legend>${esc(line.description+' · 未交 '+remaining+' '+line.unit)}</legend>${input('本次实收数量','accepted','0','number',`min="0" max="${esc(remaining)}" step="${line.category==='asset'?'1':'0.001'}"`)}${input('本次拒收数量','rejected','0','number',`min="0" max="${esc(remaining)}" step="${line.category==='asset'?'1':'0.001'}"`)}${textarea('拒收原因（有拒收时填写）','rejection_reason','','maxlength="500"',false)}
        ${line.category==='consumable'?`<label>入库品目<select name="stock_id" data-unit="${esc(line.unit)}">${stockOptions(line.unit)}</select></label>`:''}${line.category==='asset'?'<div data-proc-assets></div>':''}</fieldset>`;
    }).join('');
  }
  function receiptPicker(action){
    const receipts=detail.purchase.data.procurement.receipts;
    if(!receipts.length)throw new Error('本申请尚无验收批次，请先登记验收。');
    openDialog(names[action],`<form id="office-proc-pick-receipt" data-action="${action}"><label>原验收批次<select name="receipt_id" required>${receipts.map(item=>`<option value="${esc(item.id)}">${esc(item.reference+' · '+item.occurred_on)}</option>`).join('')}</select></label><button type="submit">继续核对本批次</button></form>`,'office-procurement');
  }
  function reverseRows(){
    const p=detail.purchase.data.procurement;
    return receipt.lines.map(original=>{
      const line=p.lines.find(item=>item.line_id===original.line_id);
      const reversed=[...p.returns,...(p.receipt_corrections||[])].filter(item=>item.receipt_id===receipt.id).flatMap(item=>item.lines).filter(item=>item.line_id===line.line_id).reduce((sum,item)=>sum+milli(item.quantity),0);
      const remaining=milli(original.accepted)-reversed;
      if(remaining<=0)return '';
      return `<fieldset data-proc-reverse data-id="${esc(line.line_id)}" data-category="${line.category}"><legend>${esc(line.description+' · 本批可办理 '+quantity(remaining)+' '+line.unit)}</legend>
        ${input('本次数量','quantity','0','number',`min="0" max="${quantity(remaining)}" step="${line.category==='asset'?'1':'0.001'}" ${line.category==='asset'?'readonly':''}`)}
        ${line.category==='asset'?(original.asset_ids||[]).map(id=>{
          const asset=resourceAssets.get(id);if(!asset)return '<p>原资产暂不可读取，请刷新后核对。</p>';
          const usable=asset.fields.status==='available'&&asset.purchase_source.receipt_id===receipt.id;
          return `<label class="check-row"><input type="checkbox" name="asset_ids" value="${esc(id)}" ${usable?'':'disabled'}>${esc(asset.fields.code+' · '+(assetStates[asset.fields.status]||'待核对')+' · '+(asset.fields.location||'未登记位置'))}</label>`;
        }).join(''):''}</fieldset>`;
    }).join('');
  }
  function orderOptions(statuses){return detail.purchase.data.procurement.order_changes?.filter(item=>statuses.includes(item.status))||[];}
  function changesHTML(source,changes){
    const p=source.purchase.data.procurement,namesById=new Map(p.lines.map(line=>[line.line_id,line.description]));
    const who=fact=>fact?.actor_identity?.display_name||fact?.actor||'尚未登记';
    const states={proposed:'待审批',approved:'已批准待供应商确认',recorded:'已登记实际结果',withdrawn:'已撤回'};
    return changes.map(change=>`<section><h4>${esc(change.reference+' · '+(states[change.status]||'待核对'))}</h4>
      <p>提出人：${esc(who(change.proposal))} · 审批人：${esc(who(change.approval))} · 预计净验收：${esc(change.anticipated_net_value)} 元</p>
      ${table(['采购项目','变更前总量','变更前后续单价（元）','拟调整总量','拟调整后续单价（元）','拟调整交期'],Object.entries(change.proposed_terms.lines).map(([id,line])=>{const before=change.before_terms?.lines?.[id]||{};return `<tr>${cell(namesById.get(id)||id)}${cell(before.ordered_quantity??'待核对')}${cell(before.future_unit_price??'待核对')}${cell(line.ordered_quantity)}${cell(line.future_unit_price)}${cell(change.proposed_terms.due)}</tr>`;}))}
      <p>批准依据：${esc(change.approval?.reference||'尚未批准')} · 追加预算依据：${esc(change.approval?.budget_exception||'未登记')} · 供应商结果：${esc(change.result?.reference||'尚未登记')}</p>
      <p>${change.status==='recorded'?'仅影响后续验收，旧批次金额保留。':'尚未生效，不计入已发生金额。'}</p></section>`).join('');
  }
  function detailsHTML(source){
    const p=source.purchase.data.procurement,current=source.current_order;
    if(!p?.order||!current)return '';
    const rows=p.lines.map(line=>{const terms=current.lines[line.line_id],totals=source.totals.lines[line.line_id];return `<tr>${cell(line.description)}${cell(terms.ordered_quantity+' '+line.unit)}${cell(terms.future_unit_price)}${cell(totals.net+' '+line.unit)}${cell(totals.remaining+' '+line.unit)}</tr>`;});
    const receipts=(p.receipts||[]).flatMap(receipt=>receipt.lines.map(line=>`<tr>${cell(receipt.reference)}${cell(receipt.occurred_on)}${cell(p.lines.find(item=>item.line_id===line.line_id)?.description||line.line_id)}${cell(line.accepted)}${cell(line.unit_price??p.order.prices[line.line_id])}${cell(line.accepted_value)}${cell(line.order_change_id?'本批次已批准变更单价':'原订单单价')}</tr>`));
    return `<h3>当前订单与交付</h3><p>当前交期：${esc(current.due)}。总订购量和后续单价见下表；原申请明细和已登记验收金额各自保留。</p>
      ${table(['采购项目','当前总订购量','后续验收单价（元）','净实收数量','未交数量'],rows)}
      ${(p.order_changes||[]).length?`<details><summary>订单变更及计入依据（${p.order_changes.length} 条）</summary>${changesHTML(source,p.order_changes)}</details>`:''}
      ${receipts.length?`<details><summary>逐批验收与原单价（${p.receipts.length} 批）</summary>${table(['验收编号','日期','采购项目','本批实收数量','批次单价（元）','本批实收金额（元）','计入依据'],receipts)}<p>此处保留每批原始验收；退货与更正另记，净额以当前财务核对为准。</p></details>`:''}`;
  }
  async function showResources(source,query='',before=''){
    epoch++;detail=source;const valid=scope();
    const result=await api(path(source.summary.id)+'/resources?'+new URLSearchParams({q:query,limit:'100',...(before?{before}:{})}),undefined,{},valid);
    if(!valid()||!result)return;
    openDialog('本申请的资产与库存轨迹',`<form id="office-proc-resource-search">${input('查找资产编号或名称','q',query,'search','maxlength="160"',false)}<button type="submit">查询资产</button></form>${resourcesHTML(result)}${result.next?`<button data-proc="resource-next" data-id="${esc(result.next)}" data-q="${esc(query)}">下一页资产</button>`:''}`,'office-procurement');
  }
  async function openAction(source,action){
    if(!source?.purchase||!actions.has(action))throw new Error('请重新打开采购申请后选择办理事项。');
    epoch++;detail=source;receipt=null;const valid=scope(),p=detail.purchase.data.procurement;
    if(action==='receive'){
      const [stocks,assets]=await Promise.all([api('/api/erp/office/inventory/items?limit=100',undefined,{},valid),api(path(detail.summary.id)+'/resources?limit=100',undefined,{},valid)]);
      if(!valid()||!stocks||!assets)return;stockRows=new Map(stocks.items.map(row=>[row.id,row]));reusable=new Map(assets.assets.map(row=>[row.id,row]));
      form(action,input('到货或服务验收编号','reference','','text','minlength="2" maxlength="100"')+
        '<p>按本次实际结果填写；资产逐件编号，耗材选择同单位品目。旧验收批次不会按后续变更单价重算。</p>'+
        input('查找库存品目','stock_query','','search','maxlength="160"',false)+'<button type="button" data-proc="find-stock">查询库存品目</button>'+
        input('查找本采购更正过的资产编号','asset_query','','search','maxlength="160"',false)+'<button type="button" data-proc="find-reuse">查询可重登记资产</button>'+
        ((stocks.next||assets.next)?'<p>结果较多，可按编号或名称查询后选择。</p>':'')+receivedRows());return;
    }
    if(['return','correct-receipt','post-stock'].includes(action)){receiptPicker(action);return;}
    if(action==='waive'){
      form(action,input('取消未交余量的批准依据','approval_reference','','text','minlength="2" maxlength="300"')+
        p.lines.map(line=>`<fieldset data-proc-waive data-id="${esc(line.line_id)}"><legend>${esc(line.description+' · 未交 '+detail.totals.lines[line.line_id].remaining+' '+line.unit)}</legend>${input('本次取消数量','quantity','0','number',`min="0" max="${esc(detail.totals.lines[line.line_id].remaining)}" step="${line.category==='asset'?'1':'0.001'}"`)}</fieldset>`).join(''));return;
    }
    if(action==='propose-order-change'){
      const current=detail.current_order;
      form(action,input('变更编号','reference','','text','minlength="2" maxlength="100"')+input('拟调整交期','due',current.due,'date')+
        '<p>调整的是总订购量和后续验收单价，已登记的验收、退货及旧金额保留。提交后由其他审批人审核。</p>'+
        p.lines.map(line=>`<fieldset data-proc-order-line data-id="${esc(line.line_id)}"><legend>${esc(line.description)}</legend>${input('调整后的总订购量','ordered_quantity',current.lines[line.line_id].ordered_quantity,'number',`min="0" step="${line.category==='asset'?'1':'0.001'}"`)}${input('后续验收单价（元）','future_unit_price',current.lines[line.line_id].future_unit_price,'number','min="0" step="0.01"')}</fieldset>`).join(''));return;
    }
    const pending=orderOptions(action==='approve-order-change'?['proposed']:action==='record-order-change'?['approved']:['proposed','approved']);
    if(!pending.length)throw new Error('当前没有符合条件的待办订单变更。');
    let extra=`<h3>本次待办变更</h3>${changesHTML(detail,pending)}<label>本申请的待办变更<select name="change_id" required>${pending.map(item=>`<option value="${esc(item.id)}">${esc(item.reference+' · 预计净验收 '+item.anticipated_net_value+' 元')}</option>`).join('')}</select></label>`;
    let evidence=detail;
    if(action==='approve-order-change')extra+=input('审批依据或编号','approval_reference','','text','minlength="2" maxlength="300"')+textarea('超预算追加依据（如有）','budget_exception','','maxlength="1000"',false);
    if(action==='record-order-change'){
      const preparedIds=[...pending[0].proposal.evidence_ids,...pending[0].approval.evidence_ids,...(p.order_changes||[]).filter(item=>item.status==='recorded').flatMap(item=>item.result.evidence_ids)];
      const preparedHashes=new Set(detail.originals.filter(item=>preparedIds.includes(item.id)).map(item=>item.sha256));
      evidence={...detail,originals:detail.originals.filter(item=>!preparedHashes.has(item.sha256))};
      extra+=input('供应商实际确认编号','supplier_reference','','text','minlength="2" maxlength="300"')+'<label class="check-row"><input type="checkbox" name="supplier_confirmed" required>供应商已实际确认本次变更</label><p>请选择本轮独立的供应商结果原件；准备、审批和既往结果的相同文件不能重复充当新结果。</p>';
    }
    form(action,extra,evidence);
  }
  async function pickReceipt(data,action,valid){
    receipt=detail.purchase.data.procurement.receipts.find(item=>item.id===data.get('receipt_id'));
    if(!receipt)throw new Error('请选择本申请的验收批次。');
    if(action==='post-stock'){
      const result=await api('/api/erp/office/inventory/items?limit=100',undefined,{},valid);if(!valid()||!result)return;stockRows=new Map(result.items.map(item=>[item.id,item]));
      const p=detail.purchase.data.procurement;
      const lines=receipt.lines.filter(item=>p.lines.find(line=>line.line_id===item.line_id)?.category==='consumable'&&
        !(p.stock_postings||[]).some(post=>post.receipt_id===receipt.id&&post.line_id===item.line_id));
      if(!lines.length)throw new Error('本批次没有需要补登记库存的耗材。');
      form(action,`<label>原耗材明细<select name="line_id" required>${lines.map(item=>{const line=p.lines.find(line=>line.line_id===item.line_id);return `<option value="${esc(line.line_id)}" data-unit="${esc(line.unit)}">${esc(line.description+' · '+line.unit)}</option>`;}).join('')}</select></label>`+
        input('查找库存品目','stock_query','','search','maxlength="160"',false)+'<button type="button" data-proc="find-stock">查询库存品目</button><label>入库品目<select name="stock_id" required>'+stockOptions(p.lines.find(line=>line.line_id===lines[0].line_id).unit)+'</select></label>');return;
    }
    let before='',assets=[];
    for(let page=0;page<2;page++){
      const result=await api(path(detail.summary.id)+'/resources?'+new URLSearchParams({receipt_id:receipt.id,limit:'100',...(before?{before}:{})}),undefined,{},valid);
      if(!valid()||!result)return;assets.push(...result.assets);before=result.next||'';if(!before)break;
    }
    if(before)throw new Error('该验收批次资产数量超出单批范围，请联系维护人员核对。');
    resourceAssets=new Map(assets.map(asset=>[asset.id,asset]));
    form(action,input('退货或更正凭据编号','reference','','text','minlength="2" maxlength="100"')+
      (action==='correct-receipt'?input('更正批准依据','approval_reference','','text','minlength="2" maxlength="300"'):'')+
      '<p>仅处理所选验收批次中尚可退回或更正的数量；已领用、借出或发生后续处理的资产不能直接退回。</p>'+reverseRows());
  }
  document.addEventListener('input',event=>{
    const row=event.target.closest('[data-proc-receive]');
    if(row?.dataset.category==='asset'&&event.target.name==='accepted'){
      const count=Number(event.target.value),target=row.querySelector('[data-proc-assets]');
      if(!Number.isInteger(count)||count<0||count>200)return;
      while(target.children.length>count)target.lastElementChild.remove();
      while(target.children.length<count)target.insertAdjacentHTML('beforeend',assetBox(row.dataset.id));
    }
    const formElement=event.target.closest('form[id^="office-proc-"]');if(formElement&&!formElement._pending)delete formElement._key;
  });
  document.addEventListener('change',event=>{
    const target=event.target;
    if(target.name==='reuse_asset'){
      const box=target.closest('[data-proc-asset]'),asset=reusable.get(target.value),code=box.querySelector('[name="asset_code"]');
      code.readOnly=Boolean(asset);
      if(asset){code.value=asset.fields.code;box.querySelector('[name="asset_location"]').value=asset.fields.location||'';box.querySelector('[name="asset_serial"]').value=asset.fields.serial||'';}
      else code.value=(!realData?'TEST-':'')+'ASSET-'+crypto.randomUUID().slice(0,8);
    }
    if(target.name==='asset_ids'){
      const row=target.closest('[data-proc-reverse]');
      if(!row)return;
      row.querySelector('[name="quantity"]').value=String(row.querySelectorAll('[name="asset_ids"]:checked').length);
    }
    if(target.name==='line_id'&&target.closest('#office-proc-action')?.dataset.action==='post-stock'){
      const line=detail.purchase.data.procurement.lines.find(item=>item.line_id===target.value);
      target.form.elements.stock_id.innerHTML=stockOptions(line.unit);
    }
  });
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-proc]');if(!target)return;event.preventDefault();
    const valid=scope(),formElement=target.closest('form');
    try{
      if(target.dataset.proc==='resource-next'){await showResources(detail,target.dataset.q,target.dataset.id);}
      else if(target.dataset.proc==='find-stock'){
        const result=await api('/api/erp/office/inventory/items?'+new URLSearchParams({limit:'100',q:formElement.elements.stock_query.value}),undefined,{},valid);
        if(!valid()||!result)return;for(const row of result.items)stockRows.set(row.id,row);
        for(const select of formElement.querySelectorAll('[name="stock_id"]')){
          const old=select.value,unit=select.dataset.unit||detail.purchase.data.procurement.lines.find(line=>line.line_id===formElement.elements.line_id.value).unit;
          select.innerHTML=stockOptions(unit,old);
        }
        delete formElement._key;if(result.next)notice('结果较多，请完善品目编号或名称后查询。');
      }else if(target.dataset.proc==='find-reuse'){
        const result=await api(path(detail.summary.id)+'/resources?'+new URLSearchParams({limit:'100',q:formElement.elements.asset_query.value}),undefined,{},valid);
        if(!valid()||!result)return;for(const row of result.assets)reusable.set(row.id,row);
        for(const select of formElement.querySelectorAll('[name="reuse_asset"]')){
          const old=select.value,lineId=select.closest('[data-proc-receive]').dataset.id;
          select.innerHTML='<option value="">新增资产</option>'+[...reusable.values()].filter(row=>row.fields.status==='receipt_corrected'&&row.purchase_source.line_id===lineId).map(row=>`<option value="${esc(row.id)}" ${row.id===old?'selected':''}>重新登记 ${esc(row.fields.code)}</option>`).join('');
        }
        delete formElement._key;if(result.next)notice('结果较多，请完善原资产编号后查询。');
      }
    }catch(error){if(valid())notice(error.message,true);}
  });
  document.addEventListener('submit',async event=>{
    const formElement=event.target;if(!formElement.id.startsWith('office-proc-'))return;event.preventDefault();if(formElement._pending)return;
    const valid=scope(),data=new FormData(formElement),action=formElement.dataset.action,submit=event.submitter;
    if(!valid())return;
    formElement._pending=true;if(submit)submit.disabled=true;
    const frozen=[...formElement.querySelectorAll('input,select,textarea,button')].map(element=>[element,element.disabled]);frozen.forEach(([element])=>element.disabled=true);
    try{
      if(formElement.id==='office-proc-resource-search'){await showResources(detail,String(data.get('q')||''));return;}
      if(formElement.id==='office-proc-pick-receipt'){
        // FormData must include the enabled controls before freezing the form.
        await pickReceipt(data,action,valid);return;
      }
      formElement._key ||= crypto.randomUUID();
      const body={version:detail.summary.version,key:formElement._key,occurred_on:data.get('occurred_on'),note:data.get('note'),evidence_ids:data.getAll('evidence_ids'),confirmed:data.has('confirmed')};
      if(action==='receive'){
        body.reference=data.get('reference');body.lines=[];let assetCount=0;
        for(const row of formElement.querySelectorAll('[data-proc-receive]')){
          const accepted=row.querySelector('[name="accepted"]').value,rejected=row.querySelector('[name="rejected"]').value;
          if(!milli(accepted)&&!milli(rejected))continue;
          const line={line_id:row.dataset.id,accepted,rejected,rejection_reason:row.querySelector('[name="rejection_reason"]').value,assets:[]};
          if(row.dataset.category==='asset')for(const box of row.querySelectorAll('[data-proc-asset]')){
            const reused=reusable.get(box.querySelector('[name="reuse_asset"]').value);
            line.assets.push({code:box.querySelector('[name="asset_code"]').value,location:box.querySelector('[name="asset_location"]').value,serial:box.querySelector('[name="asset_serial"]').value,...(reused?{reuse_id:reused.id,reuse_version:reused.version}:{})});
          }
          assetCount+=line.assets.length;
          if(row.dataset.category==='consumable'&&milli(accepted)>0){
            const item=stockRows.get(row.querySelector('[name="stock_id"]').value);if(!item)throw new Error('请选择同单位库存品目后保存。');line.stock_id=item.id;line.stock_version=item.version;
          }
          body.lines.push(line);
        }
        if(!body.lines.length)throw new Error('请至少填写一项本次实收或拒收数量。');if(assetCount>200)throw new Error('一次最多登记 200 件资产，请分批验收。');
      }else if(['return','correct-receipt'].includes(action)){
        body.receipt_id=receipt.id;body.reference=data.get('reference');body.lines=[];
        if(action==='correct-receipt')body.approval_reference=data.get('approval_reference');
        for(const row of formElement.querySelectorAll('[data-proc-reverse]')){
          const amount=row.querySelector('[name="quantity"]').value;if(!milli(amount))continue;
          const assets=[...row.querySelectorAll('[name="asset_ids"]:checked')].map(box=>({id:box.value,version:resourceAssets.get(box.value).version}));
          body.lines.push({line_id:row.dataset.id,quantity:amount,assets});
        }
        if(!body.lines.length)throw new Error('请选择需要处理的资产或填写本次数量。');
      }else if(action==='post-stock'){
        const item=stockRows.get(data.get('stock_id'));if(!item)throw new Error('请选择同单位库存品目后保存。');
        Object.assign(body,{receipt_id:receipt.id,line_id:data.get('line_id'),stock_id:item.id,stock_version:item.version});
      }else if(action==='waive'){
        body.approval_reference=data.get('approval_reference');body.lines=[...formElement.querySelectorAll('[data-proc-waive]')].map(row=>({line_id:row.dataset.id,quantity:row.querySelector('[name="quantity"]').value})).filter(item=>milli(item.quantity)>0);
        if(!body.lines.length)throw new Error('请填写本次核准取消的未交数量。');
      }else if(action==='propose-order-change')Object.assign(body,{reference:data.get('reference'),due:data.get('due'),price_scope:'future_receipts',lines:[...formElement.querySelectorAll('[data-proc-order-line]')].map(row=>({line_id:row.dataset.id,ordered_quantity:row.querySelector('[name="ordered_quantity"]').value,future_unit_price:row.querySelector('[name="future_unit_price"]').value}))});
      else {
        body.change_id=data.get('change_id');
        if(action==='approve-order-change')Object.assign(body,{approval_reference:data.get('approval_reference'),budget_exception:data.get('budget_exception')});
        if(action==='record-order-change')Object.assign(body,{supplier_reference:data.get('supplier_reference'),supplier_confirmed:data.has('supplier_confirmed')});
      }
      const saved=await api(path(detail.summary.id)+'/'+action,body,{},valid);
      if(valid()&&saved){delete formElement._key;await OfficeUI.openCase('purchase',detail.summary.id);}
    }catch(error){if(valid())notice(error.message,true);}finally{if(formElement.isConnected){formElement._pending=false;frozen.forEach(([element,disabled])=>{if(element.isConnected)element.disabled=disabled;});if(submit)submit.disabled=false;}}
  });
  function resourcesHTML(resources){
    return `<h3>本申请关联的资产</h3>${table(['资产编号','名称','状态','位置'],resources.assets.map(row=>`<tr>${cell(row.fields.code)}${cell(row.fields.title)}${cell(assetStates[row.fields.status]||'待核对')}${cell(row.fields.location||'未登记')}</tr>`))}${resources.next?'<p>资产较多，请在验收批次中核对，或按资产编号查询。</p>':''}
      ${resources.assets.map(row=>`<details><summary>${esc(row.fields.code)} · 查看本申请的资产处理记录</summary>${table(['事项','经办人','日期','说明'],row.history.map(event=>`<tr>${cell({fulfill:'验收登记',receipt_reentered:'更正后重新登记',receipt_corrected:'验收更正',supplier_return:'供应商退货'}[event.action]||'资产办理')}${cell(event.actor_identity?.display_name||event.actor)}${cell(event.occurred_on||event.at)}${cell(event.note)}</tr>`))}</details>`).join('')}
      <h3>本申请的耗材入库</h3>${resources.stocks.map(row=>`<section><h4>${esc(row.fields.code+' · '+row.fields.title)}</h4>${table(['来源验收','本批初始数量','本批剩余数量'],row.case_lots.map(lot=>`<tr>${cell(lot.reference)}${cell(lot.initial+' '+row.fields.unit)}${cell(lot.remaining+' '+row.fields.unit)}</tr>`))}${table(['处理事项','经办人','日期','说明'],row.case_history.map(event=>`<tr>${cell({purchase_receive:'采购入库',supplier_return:'供应商退货',receipt_correction:'验收更正'}[event.action]||'库存办理')}${cell(event.actor_identity?.display_name||event.actor)}${cell(event.occurred_on)}${cell(event.note)}</tr>`))}</section>`).join('')||'<p>尚无本申请的耗材入库。</p>'}`;
  }
  return {handles:action=>actions.has(action),openAction,resourcesHTML,showResources,detailsHTML};
})();
