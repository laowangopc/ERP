'use strict';
window.OfficeReceiptsUI=(()=>{
  let ticket=0,query='',cursor='',selected=null;
  const base='/api/erp/office/receipts',path=id=>base+'/'+encodeURIComponent(id);
  const money=fen=>fen==null?'':(BigInt(fen)/100n).toString()+'.'+(BigInt(fen)%100n).toString().padStart(2,'0');
  const labels={upload:'上传原件',extract:'本机识别',edit:'保存人工修改',confirm:'人工确认'};
  const states={REVIEW_REQUIRED:'待人工核对',CONFIRMED:'已人工确认'};
  const kinds={ordinary_invoice:'普通发票',special_invoice_candidate:'专用发票',transport:'交通票据或收据',hotel_dining:'住宿餐饮票据',retail_office_platform:'零售办公或平台票据',bank_payment:'银行付款凭据',other:'其他，需先核对具体类别'};
  const fieldLabels={issuer_name:'销售方名称',invoice_number:'发票号码',issue_date:'开票日期',subtotal_fen:'未税金额',tax_fen:'税额',total_fen:'价税合计'};
  function context(dialog=false){
    const n=ticket,csrf=state.csrf,nav=state.navigationGeneration,gen=state.dialogGeneration;
    return ()=>n===ticket&&csrf===state.csrf&&nav===state.navigationGeneration&&['office','office-receipts'].includes(state.page)&&
      (!dialog||(state.dialogOwner==='office-receipts'&&gen===state.dialogGeneration&&$('#detail').open));
  }
  async function render(){
    ticket++;selected=null;const valid=context();
    heading('票据收件箱','上传、识别、查重后关联报销申请；原件、修改和历史报告继续留存。','');
    $('#content').innerHTML='<p>正在读取本人票据…</p>';
    try{
      const list=await api(base+'?'+new URLSearchParams({q:query,...(cursor?{before:cursor}:{})}),undefined,{},valid);
      if(!valid()||!list)return;
      const {input,table,cell}=OfficeUI.controls;
      $('#content').innerHTML=`<section class="panel"><h3>上传票据原件</h3><form id="office-receipt-upload"><label>测试票据文件<input type="file" name="file" accept=".pdf,.png,.jpg,.jpeg" required></label><p>每件不超过 4 MB，PDF 不超过 12 页。文件名须以 TEST- 开头。</p><label class="check-row"><input type="checkbox" name="synthetic" required>我确认这是虚构测试资料</label><button type="submit">上传并保存原件</button></form></section>
        <section class="panel"><form id="office-receipt-search">${input('文件名、发票号码或销售方','q',query,'search','maxlength="160"',false)}<button type="submit">查询</button></form>
        ${table(['原件','发票号码','开票日期','价税合计（元）','状态','办理'],list.items.map(row=>`<tr>${cell(row.original.source_name)}${cell(row.fields.invoice_number||'待核对')}${cell(row.fields.issue_date||'待核对')}${cell(money(row.fields.total_fen))}${cell(states[row.state]||'待核对')}<td><button data-office-receipt="open" data-id="${esc(row.id)}">对照原件核对</button></td></tr>`))}
        ${list.next?`<button data-office-receipt="next" data-cursor="${esc(list.next)}">下一页</button>`:''}${cursor?'<button data-office-receipt="first">返回第一页</button>':''}</section>`;
    }catch(error){if(valid())notice(error.message,true);}
  }
  function fieldsHTML(fields){
    const {input}=OfficeUI.controls;
    return `<label>票据类型<select name="document_kind" required><option value="">请对照原件选择</option>${Object.entries(kinds).map(([value,label])=>`<option value="${value}" ${fields.document_kind===value?'selected':''}>${label}</option>`).join('')}</select></label><p class="muted">收据按实际用途选择类别，不要改成发票；“其他”须先核对具体类别，不能直接确认。</p>`+
      `<label>币种<select name="currency" required><option value="">请对照原件选择</option><option value="CNY" ${fields.currency==='CNY'?'selected':''}>人民币</option></select></label>`+
      Object.entries(fieldLabels).map(([key,label])=>input(label+(key.endsWith('_fen')?'（元）':''),key,key.endsWith('_fen')?money(fields[key]):fields[key]||'',key==='issue_date'?'date':key.endsWith('_fen')?'number':'text',key.endsWith('_fen')?'min="0" step="0.01" max="999999999999.99"':'maxlength="160"',key==='subtotal_fen'?false:['tax_fen','invoice_number'].includes(key)?['ordinary_invoice','special_invoice_candidate'].includes(fields.document_kind):true)).join('');
  }
  function activityHTML(items){
    const {table,cell}=OfficeUI.controls;
    return table(['处理过程','账号','时间','结果或原因'],items.filter(item=>item.action!=='command').map(item=>`<tr>${cell(labels[item.action]||'处理记录')}${cell(item.actor_identity?.display_name||'')}${cell(item.at)}${cell(item.error||item.reason||(item.action==='upload'?'原件和账号归属已保存':item.action==='extract'?'识别建议已保存，等待人工核对':''))}</tr>`));
  }
  function confirmedFields(fields){
    const {table,cell}=OfficeUI.controls;
    const rows=[['票据类型',kinds[fields.document_kind]||'待核对'],['币种',fields.currency==='CNY'?'人民币':'待核对'],
      ...Object.entries(fieldLabels).map(([key,label])=>[label+(key.endsWith('_fen')?'（元）':''),
        fields[key]==null?'待核对':key.endsWith('_fen')?money(fields[key]):fields[key]])];
    return '<h3>当前核对结果</h3>'+table(['核对项目','保存内容'],rows.map(([name,value])=>`<tr>${cell(name)}${cell(value)}</tr>`));
  }
  async function open(id){
    ticket++;const valid=context();const item=await api(path(id),undefined,{},valid);if(!valid()||!item)return;
    selected=item;const {input,textarea}=OfficeUI.controls;
    const extraction=item.history.items.find(row=>row.action==='extract'&&!row.error);
    const transcript=extraction?`<details><summary>查看识别文字与位置</summary>${extraction.pages.map(page=>`<h4>第 ${esc(page.page)} 页 · ${page.method==='local-ocr'?'本机文字识别':'PDF 文字'}</h4><pre class="office-transcript">${esc(page.text)}</pre>`).join('')}</details>`:'';
    const forms=item.can_edit?`<form id="office-receipt-extract">${input('识别说明','reason','重新读取原件，生成待核对建议','text','minlength="2" maxlength="1000"')}<button type="submit">在本机识别文字</button></form>
      <form id="office-receipt-review">${extraction?'<button type="button" data-office-receipt="apply-suggestion">使用最近一次识别建议</button><p class="muted">建议只填入识别到的内容，仍需逐项对照原件核对；未税金额和税额不会自动推算。</p>':''}
      ${fieldsHTML(item.fields)}${textarea('修改或确认原因','reason','','minlength="2" maxlength="1000"')}
      <fieldset><legend>逐页核对</legend>${Array.from({length:item.original.page_count},(_,i)=>`<label class="check-row"><input type="checkbox" name="reviewed_pages" value="${i+1}" required>已对照原件核对第 ${i+1} 页</label>`).join('')}</fieldset>
      <label class="check-row"><input type="checkbox" name="confirmed" required>我已核对票号、日期、销售方、未税金额、税额和合计</label>
      <button type="submit" value="edit" formnovalidate>保存修改，保持待核对</button>${item.state==='REVIEW_REQUIRED'?'<button type="submit" value="confirm" class="primary">确认票据，可用于报销</button>':'<p>已确认票据如需更正，请先保存修改，再重新确认。原确认版本仍保留。</p>'}</form>`:confirmedFields(item.fields)+'<p class="note-block">当前仅可查看。修改须由原上传人办理；已进入审批或付款流程的申请需先退回核对。</p>';
    openDialog(item.original.source_name,`<section class="panel"><p>状态：${esc(states[item.state]||'待核对')} · 当前版本：${esc(item.version)}</p><p><a href="${item.url}" target="_blank" rel="noopener">在新页打开原件</a></p>
      ${item.original.source_name.toLowerCase().endsWith('.pdf')?(item.preview_pages||[]).map(page=>`<figure><figcaption>原件第 ${page.page} 页</figcaption><img class="office-original-preview" src="${esc(page.url)}" alt="票据原件第 ${page.page} 页" loading="lazy" decoding="async"></figure>`).join(''):`<img class="office-original-preview" src="${item.url}" alt="上传的票据原件">`}
      ${transcript}${forms}<h3>识别、修改与确认过程</h3>${activityHTML(item.history.items)}${item.history.next?`<button data-office-receipt="history" data-before="${item.history.next}">查看更早处理记录</button>`:''}<div id="office-receipt-older"></div></section>`,'office-receipts');
  }
  function fen(value){
    if(!/^\d{1,12}(\.\d{1,2})?$/.test(value))throw new Error('请填写不超过两位小数的金额。');
    const [whole,decimal='']=value.split('.');return Number(BigInt(whole)*100n+BigInt(decimal.padEnd(2,'0')));
  }
  async function pickForLine(row){
    const csrf=state.csrf,nav=state.navigationGeneration,gen=state.dialogGeneration;
    row._queryNonce=(row._queryNonce||0)+1;const nonce=row._queryNonce;
    const valid=()=>nonce===row._queryNonce&&csrf===state.csrf&&nav===state.navigationGeneration&&gen===state.dialogGeneration&&state.page==='office'&&state.dialogOwner==='office'&&row.isConnected;
    const q=row.querySelector('[data-receipt-query]').value;
    const list=await api(base+'?'+new URLSearchParams({q,limit:100}),undefined,{},valid);if(!valid()||!list)return;
    const usable=list.items.filter(item=>item.state==='CONFIRMED'&&['ordinary_invoice','special_invoice_candidate'].includes(item.fields.document_kind));
    const current=row.querySelector('[name="receipt_id"]').value;
    row._receipts=usable;
    row.querySelector('[data-receipt-choices]').innerHTML=`<label>本人已确认发票<select data-receipt-choice>${current&&!usable.some(item=>item.id===current)?'<option disabled selected>保留原关联票据，本次查询未显示</option>':''}<option value="" ${current?'':'selected'}>不关联发票，填写其他依据</option>${usable.map(item=>`<option value="${esc(item.id)}" ${current===item.id?'selected':''}>${esc((item.fields.invoice_number||item.original.source_name)+' · '+money(item.fields.total_fen)+' 元')}</option>`).join('')}</select></label><p>${list.next?'仅显示本页结果，请输入更准确的文件名或票号缩小范围。':'未确认的票据请先到“我的票据”核对。'}</p>`;
  }
  function syncInvoiceRequired(form){
    const invoice=['ordinary_invoice','special_invoice_candidate'].includes(form.elements.document_kind.value);
    form.elements.tax_fen.required=invoice;form.elements.invoice_number.required=invoice;
  }
  document.addEventListener('change',event=>{
    if(event.target.matches('#office-receipt-review [name="document_kind"]')){
      syncInvoiceRequired(event.target.form);
      return;
    }
    if(!event.target.matches('[data-receipt-choice]'))return;
    const row=event.target.closest('[data-office-line]'),id=event.target.value,item=(row._receipts||[]).find(x=>x.id===id);
    row.querySelector('[name="receipt_id"]').value=item?.id||'';
    row.querySelector('[name="exception_reason"]').required=!item;
    row.querySelector('[data-receipt-label]').textContent=item?'已选择：'+item.fields.invoice_number+' · '+money(item.fields.total_fen)+' 元':'未关联发票';
    if(item){row.querySelector('[name="source_reference"]').value='';row.querySelector('[name="source_amount"]').value='';}
  });
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-office-receipt]');if(!button)return;event.preventDefault();
    try{
      const action=button.dataset.officeReceipt;
      if(action==='open')await open(button.dataset.id);
      else if(action==='next'){cursor=button.dataset.cursor;await render();}
      else if(action==='first'){cursor='';await render();}
      else if(action==='apply-suggestion'){
        const fields=selected.history.items.find(x=>x.action==='extract'&&!x.error)?.fields;
        if(fields){for(const [name,value] of Object.entries(fields)){
          const field=$('#office-receipt-review').elements.namedItem(name);if(field&&value!=null)field.value=name.endsWith('_fen')?money(value):value;
        }syncInvoiceRequired($('#office-receipt-review'));}
      }else if(action==='history'){
        const valid=context(true),result=await api(path(selected.id)+'/history?before='+button.dataset.before,undefined,{},valid);
        if(!valid()||!result)return;
        $('#office-receipt-older').insertAdjacentHTML('beforeend',activityHTML(result.items));
        if(result.next)button.dataset.before=String(result.next);else button.remove();
      }
    }catch(error){notice(error.message,true);}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!form.id.startsWith('office-receipt-'))return;event.preventDefault();
    const valid=context(form.id!=='office-receipt-upload'&&form.id!=='office-receipt-search');if(!valid())return;
    const data=new FormData(form),button=event.submitter,controls=[...form.elements].map(el=>[el,el.disabled]);
    controls.forEach(([el])=>el.disabled=true);form._key ||=crypto.randomUUID();
    try{
      let result;
      if(form.id==='office-receipt-search'){query=String(data.get('q')||'');cursor='';await render();return;}
      if(form.id==='office-receipt-upload'){
        const file=data.get('file');if(!(file instanceof File)||!file.name.startsWith('TEST-')||!file.size||file.size>4_000_000||!data.get('synthetic'))throw new Error('请选择 TEST- 开头、不超过 4 MB 的虚构测试票据。');
        const response=await fetch(base,{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form._key,'X-File-Name':encodeURIComponent(file.name),'X-Synthetic-Data':'true'},body:file});
        if(!valid())return;const body=await response.json();if(!response.ok){if(response.status===401)showLogin();throw new Error(typeof body.detail==='string'?body.detail:'上传未完成，请重新核对。');}result=body;
      }else{
        const body={key:form._key,version:selected.version,reason:data.get('reason')};let action='extract';
        if(form.id==='office-receipt-review'){
          action=button?.value==='confirm'?'confirm':'edit';
          body.fields={...selected.fields,document_kind:data.get('document_kind')||null,currency:data.get('currency')||null};
          for(const name of Object.keys(fieldLabels))body.fields[name]=data.get(name)?(name.endsWith('_fen')?fen(String(data.get(name))):data.get(name)):null;
          body.reviewed_pages=data.getAll('reviewed_pages').map(Number);body.confirmed=Boolean(data.get('confirmed'));
        }
        result=await api(path(selected.id)+'/'+action,body,{},valid);
      }
      if(!valid()||!result)return;delete form._key;await open(result.id);notice('已保存，原件和处理记录已保留。');
    }catch(error){if(valid())notice(error.message,true);}finally{controls.forEach(([el,disabled])=>{if(el.isConnected)el.disabled=disabled;});}
  });
  return {render,open,pickForLine,leave(){ticket++;selected=null;}};
})();
