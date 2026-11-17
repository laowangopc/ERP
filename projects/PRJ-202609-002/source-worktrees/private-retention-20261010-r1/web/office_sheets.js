'use strict';
window.OfficeSheetUI=(()=>{
  let epoch=0,detail=null,kind='',preview=null,sourceId='',mapping={},mode='append';
  const {input,textarea,table,cell,baseFields}=OfficeUI.controls;
  const fields={reimbursement:{category:'费用项目',expense_on:'发生日期',merchant:'商家',description:'费用说明',amount:'申请金额（元）',exception_reason:'其他依据说明',source_reference:'交易编号（可选）',source_amount:'整笔金额（有交易编号时填写）'},
    purchase:{description:'采购项目',specification:'规格',category:'类别',quantity:'数量',unit:'单位',estimated_unit_price:'预计单价（元）'}};
  const path=()=>'/api/erp/office/'+kind+'/'+encodeURIComponent(detail.summary.id)+'/spreadsheets';
  const column=n=>n<26?String.fromCharCode(65+n):'A'+String.fromCharCode(65+n-26);
  function scope(){const n=epoch,csrf=state.csrf,nav=state.navigationGeneration,gen=state.dialogGeneration;return ()=>n===epoch&&csrf===state.csrf&&nav===state.navigationGeneration&&gen===state.dialogGeneration&&state.page==='office'&&state.dialogOwner==='office-sheet'&&$('#detail').open;}
  function choices(){return detail.originals.filter(file=>!file.error&&file.filename.toLowerCase().endsWith('.xlsx'));}
  async function open(current){
    epoch++;detail=current;kind=current.summary.kind;sourceId='';preview=null;
    if(!choices().length)throw new Error('请先在本申请上传普通 .xlsx 原件，再从原表核对明细。');
    openDialog('从 Excel 核对'+(kind==='reimbursement'?'报销':'采购')+'明细',`<section class="panel"><form id="office-sheet-source"><label>本申请的 Excel 原件<select name="original_id">${choices().map(file=>`<option value="${esc(file.id)}">${esc(file.filename)}</option>`).join('')}</select></label><button type="submit">读取原表</button></form><div id="office-sheet-preview"></div></section>`,'office-sheet');
    await load(choices()[0].id);
  }
  async function load(id,sheet=''){
    epoch++;const valid=scope();let result;
    try{result=await api(path()+'/'+encodeURIComponent(id)+(sheet?'?sheet='+encodeURIComponent(sheet):''),undefined,{},valid);}
    catch(error){if(valid())notice(error.message,true);return;}
    if(!valid()||!result)return;sourceId=id;preview=result;
    $('#office-sheet-preview').innerHTML=`<form id="office-sheet-workbook"><label>工作表<select name="sheet">${result.table.sheets.map(item=>`<option value="${esc(item.name)}" ${item.name===result.table.sheet?'selected':''}>${esc(item.name+(item.state!=='visible'?'（隐藏工作表）':''))}</option>`).join('')}</select></label><button type="submit">切换工作表</button></form>
      <p>只读取原表值，公式不计算。请选择对应列，再逐行核对；未选工作表和未选行不会加入本申请。</p><p><a href="/api/erp/office/${kind}/${encodeURIComponent(detail.summary.id)}/originals/${encodeURIComponent(id)}">下载原表，对照核对</a></p>
      <details><summary>查看原表行号与单元格</summary>${table(['原表行号',...Array.from({length:result.table.columns},(_,n)=>column(n))],result.table.rows.map(row=>`<tr>${cell(String(row.row))}${row.cells.slice(0,result.table.columns).map(value=>cell(value.value==null?'':String(value.value)+(value.kind==='formula'?'（公式，需手动核对）':''))).join('')}</tr>`))}</details>
      <form id="office-sheet-map">${Object.entries(fields[kind]).map(([name,label])=>`<label>${esc(label)} 对应列<select name="map_${name}"><option value="">不读取此列，稍后手动填写</option>${Array.from({length:result.table.columns},(_,n)=>`<option value="${n}" ${result.mapping[name]===n?'selected':''}>${column(n)} · ${esc(String(result.table.rows[0]?.cells[n]?.value??'无标题').slice(0,80))}</option>`).join('')}</select></label>`).join('')}
      ${input('标题所在行（没有标题填 0）','header_row',result.table.rows[0]?.row||0,'number','min="0" max="200" step="1"')}
      <label>导入方式<select name="mode"><option value="append">追加到原明细后</option><option value="replace">替换当前明细，保留修改前历史</option></select></label><button type="submit">生成待核对明细</button></form>`;
  }
  function rowFields(item){
    const suggested=item.fields;
    return Object.entries(fields[kind]).map(([name,label])=>{
      if(name==='category'&&kind==='purchase')return `<label>类别<select name="category"><option value="">请选择</option>${[['asset','资产'],['consumable','耗材'],['service','服务']].map(([key,label])=>`<option value="${key}" ${suggested[name]===key?'selected':''}>${label}</option>`).join('')}</select></label>`;
      const money=['amount','source_amount','estimated_unit_price'].includes(name),optional=['source_reference','source_amount'].includes(name);
      return input(label,name,suggested[name]??'',name==='expense_on'?'date':money||name==='quantity'?'number':'text',money?'min="0" step="0.01"':name==='quantity'?'min="0.001" max="10000" step="0.001"':'maxlength="500"',!optional);
    }).join('');
  }
  function editor(suggestions){
    const p=detail.purchase?.data.procurement||{},f=detail.reimbursement?.data.facts||{};
    const lines=suggestions.rows.map(item=>`<fieldset data-sheet-row data-row="${item.row}"><legend>原表第 ${item.row} 行${item.possible_total?' · 可能为合计或小计行，请谨慎核对':''}</legend><label class="check-row"><input type="checkbox" data-sheet-include>已对照原表核对并选入本申请</label>${item.issues.map(issue=>`<p class="note-block">${esc(issue)}</p>`).join('')}<div data-sheet-edit>${rowFields(item)}</div></fieldset>`).join('');
    const common=kind==='reimbursement'?input('报销申请日期','submitted_on',f.submitted_on,'date')+input('计划报销日期','due',f.due,'date'):
      textarea('采购用途','purpose',p.purpose||'','minlength="2" maxlength="500"')+input('预算（元）','budget',p.budget||'0.00','number','min="0" step="0.01"');
    $('#office-sheet-preview').innerHTML=`<form id="office-sheet-apply"><p>${mode==='append'?'本次明细追加到原明细后。':'本次选择的行将替换当前明细，原明细保存在修改历史中。'}所有选入行仍须通过原有金额、票据和重复报销核对。</p>${common}${lines}${baseFields(detail)}<button type="submit">确认并保存${kind==='reimbursement'?'报销':'采购'}明细</button></form>`;
    document.querySelectorAll('[data-sheet-edit] input,[data-sheet-edit] select').forEach(el=>el.disabled=true);
    const evidence=[...$('#office-sheet-apply').querySelectorAll('[name="evidence_ids"]')];
    evidence.forEach(el=>el.checked=el.value===sourceId);
  }
  document.addEventListener('change',event=>{
    if(!event.target.matches('[data-sheet-include]'))return;
    event.target.closest('[data-sheet-row]').querySelectorAll('[data-sheet-edit] input,[data-sheet-edit] select').forEach(el=>el.disabled=!event.target.checked);
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!form.id.startsWith('office-sheet-'))return;event.preventDefault();
    const valid=scope();if(!valid())return;const data=new FormData(form),controls=[...form.elements].map(el=>[el,el.disabled]);
    controls.forEach(([el])=>el.disabled=true);form._key ||=crypto.randomUUID();
    try{
      if(form.id==='office-sheet-source'){await load(String(data.get('original_id')));return;}
      if(form.id==='office-sheet-workbook'){await load(sourceId,String(data.get('sheet')));return;}
      if(form.id==='office-sheet-map'){
        mapping=Object.fromEntries(Object.keys(fields[kind]).filter(name=>data.get('map_'+name)!=='').map(name=>[name,Number(data.get('map_'+name))]));mode=String(data.get('mode'));
        if(!Object.keys(mapping).length)throw new Error('请至少选择一项对应列，再生成待核对明细。');
        const result=await api(path()+'/'+encodeURIComponent(sourceId)+'/suggest',{sheet:preview.table.sheet,mapping,after_row:Number(data.get('header_row'))},{},valid);
        if(valid()&&result)editor(result);return;
      }
      if(form.id==='office-sheet-apply'){
        const chosen=[...form.querySelectorAll('[data-sheet-row]')].filter(row=>row.querySelector('[data-sheet-include]').checked);
        if(!chosen.length||chosen.length>(kind==='reimbursement'?60:50))throw new Error('请选入 1 至 '+(kind==='reimbursement'?'60':'50')+' 行明细。');
        const sheetIndex=preview.table.sheets.findIndex(sheet=>sheet.name===preview.table.sheet),rows=[];
        const imported=chosen.map(row=>{
          const values=Object.fromEntries([...row.querySelectorAll('[data-sheet-edit] input,[data-sheet-edit] select')].map(el=>[el.name,el.value]));
          const key='xl_'+preview.table.sha256.slice(0,10)+'_'+sheetIndex+'_'+row.dataset.row;
          rows.push({row:Number(row.dataset.row),line_key:key,reviewed:true});
          if(kind==='reimbursement')return {key,...values,receipt_id:null,merchant_exception:'',source_amount:values.source_amount||null};
          return {line_id:key,...values};
        });
        const old=kind==='reimbursement'?detail.reimbursement.data.facts.lines:detail.purchase.data.procurement?.lines||[];
        const lines=mode==='append'?[...old,...imported]:imported;
        if(lines.length>(kind==='reimbursement'?60:50))throw new Error('本单明细已超出上限，请减少所选行，或核对后选择替换当前明细。');
        const command={key:form._key,version:detail.summary.version,occurred_on:data.get('occurred_on'),note:data.get('note'),evidence_ids:data.getAll('evidence_ids'),confirmed:Boolean(data.get('confirmed'))};
        if(kind==='reimbursement')command.facts={...detail.reimbursement.data.facts,submitted_on:data.get('submitted_on'),due:data.get('due'),lines};
        else Object.assign(command,{purpose:data.get('purpose'),budget:data.get('budget'),currency:'CNY',lines});
        const result=await api(path()+'/apply',{command,source:{original_id:sourceId,sha256:preview.table.sha256,sheet:preview.table.sheet,mode,mapping,rows}},{},valid);
        if(!valid()||!result)return;delete form._key;
        await OfficeUI.openCase(kind,detail.summary.id);notice('明细已保存，原表、行号和修改记录已保留。');
      }
    }catch(error){if(valid())notice(error.message,true);}finally{controls.forEach(([el,disabled])=>{if(el.isConnected)el.disabled=disabled;});}
  });
  function historyHTML(current){
    const history=current.summary.kind==='reimbursement'?current.reimbursement.data.history:current.purchase.data.procurement?.history||[];
    const imports=history.filter(event=>event.sheet_import);
    return imports.length?`<details><summary>Excel 原表与行级核对历史（${imports.length} 次）</summary>${imports.map(event=>{
      const source=event.sheet_import;
      return `<h4>${esc(source.filename+' · '+source.sheet+' · '+(source.mode==='append'?'追加':'替换'))}</h4><p>${esc(event.actor_identity?.display_name||event.actor)} · ${esc(event.occurred_on)} · ${esc(event.note)}</p>${table(['原表行号','业务明细','人工修改字段','对应原值'],source.rows.map(row=>`<tr>${cell(String(row.row))}${cell(row.accepted.description||row.accepted.category)}${cell(row.changed_fields.map(name=>fields[current.summary.kind][name]||name).join('、')||'与建议一致')}${cell(row.source_cells.map(value=>(fields[current.summary.kind][value.field]||value.field)+'：'+String(value.value??'空')).join('；'))}</tr>`))}`;
    }).join('')}</details>`:'';
  }
  return {open,historyHTML};
})();
