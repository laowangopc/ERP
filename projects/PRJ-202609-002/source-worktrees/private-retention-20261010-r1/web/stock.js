'use strict';
const StockUI=(()=>{
  const base='/api/admin/stock',s={row:null,originals:[],generation:0};
  const names={opening:'登记期初库存',issue:'登记领用',return:'登记领用退还',count:'登记实物盘点','resolve-count':'核准盘点调整','cancel-count':'撤销本次盘点',configure:'调整库存设置',replenish:'建立补货采购',purchase_receive:'采购验收入库',supplier_return:'退回供应商',receipt_correction:'更正验收入库'};
  const day=()=>new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const codeAttrs='required maxlength="40" pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){0,39}"';
  const button=(label,action,id='')=>`<button type="button" data-stock="${action}" data-id="${esc(id)}">${esc(label)}</button>`;
  const field=(label,name,value='',type='text',attrs='required')=>`<label>${esc(label)}<input aria-label="${esc(label)}" name="${name}" value="${esc(value)}" type="${type}" ${attrs}></label>`;
  const area=(label,name)=>`<label>${esc(label)}<textarea aria-label="${esc(label)}" name="${name}" required minlength="2" maxlength="1000"></textarea></label>`;
  const number=(label,name,value='')=>field(label,name,value,'number','required min="0" max="10000" step="0.001"');
  const proofLinks=(owner,ids)=>ids.map((id,i)=>`<a href="/api/admin/${owner.type==='purchase'?'purchases':'stock'}/${encodeURIComponent(owner.id)}/originals/${encodeURIComponent(id)}">依据 ${i+1}</a>`).join('、');
  const purchaseButton=id=>`<button type="button" data-purchase="open" data-id="${esc(id)}">查看采购办理</button>`;
  async function render(){
    const generation=++s.generation;
    heading('耗材库存','按实物批次记录数量；采购验收、领用退还和盘点各自留痕。',button('新建耗材品目','new')+button('刷新库存','list'));
    try{
      const rows=await api(base);if(generation!==s.generation||state.page!=='stock')return;
      $('#content').innerHTML=`<section class="panel"><div class="panel-heading"><h2>可用数量与补货事项</h2><span class="small muted">${rows.length} 个品目</span></div>${rows.map(r=>{const d=r.data;return `<article class="record"><div class="record-main"><p class="record-title">${esc(d.title)} · <span class="data">${esc(r.quantity)} ${esc(d.unit)}</span></p><p>${esc(d.code)} · ${esc(d.specification)} · ${esc(d.location)}</p><p class="small muted">最低 ${esc(d.minimum)} · 补货目标 ${esc(d.target)} ${esc(d.unit)}</p>${d.replenishment?.status==='open'?'<span class="status attention">库存不足，待补货</span>':''}${d.count?.status==='pending'?'<span class="status attention">盘点待核准，暂不出入库</span>':''}</div>${button('库存办理与历史','open',r.id)}</article>`;}).join('')||'<div class="empty"><h3>先建立耗材品目</h3><p>统一名称、规格和计量单位，再从采购验收入库或核准期初库存。</p></div>'}</section>`;
    }catch(e){if(generation===s.generation&&state.page==='stock')notice(e.message,true);}
  }
  async function open(id,sourceContext=null){
    const result=await api(base+'/'+id);
    if(sourceContext&&(state.page!=='stock'||state.csrf!==sourceContext.csrf||state.navigationGeneration!==sourceContext.navigation))return;
    if(!result.item||result.item.id!==id||result.item.kind!=='stock_item')throw new Error('耗材资料暂不能核对，请重新打开原记录。');
    s.row=result.item;s.originals=result.originals;
    const d=s.row.data,pending=d.count?.status==='pending';
    const actions=pending?['resolve-count','cancel-count']:['configure',...(d.lots.length?['issue','return','count']:['opening']),...(d.replenishment?.status==='open'?['replenish']:[])];
    openDialog(d.title+' · 库存办理',`<section class="wf-case-intro"><p class="eyebrow">${esc(d.code)} · ${esc(d.specification)}</p><h3>当前可用 ${esc(result.quantity)} ${esc(d.unit)}</h3><p>${esc(d.location)} · 最低 ${esc(d.minimum)} · 补货目标 ${esc(d.target)}</p></section><div class="actions">${button('上传库存依据','upload')}${actions.map(a=>button(names[a],a)).join('')}</div>${pending?`<section class="note-block section-gap"><h3>盘点结果待核准</h3><p>原批数量 ${esc(d.count.expected)} · 实盘 ${esc(d.count.counted)} ${esc(d.unit)}。尚未调整库存，请核对依据后决定；期间暂不出入库。</p></section>`:''}${d.replenishment?.status==='open'?`<section class="note-block section-gap"><h3>库存不足，待补货</h3><p>按目标尚需 ${esc(d.replenishment.needed)} ${esc(d.unit)}。建立采购单不代表到货，实际库存恢复后才关闭本次补货提醒。</p>${result.purchases.map(p=>`<p>${esc(p.code)} · ${esc(statuses[p.status]||'待核对')} ${purchaseButton(p.id)}</p>`).join('')}</section>`:''}<section class="section-gap"><h3>入库批次</h3>${d.lots.map((l,i)=>`<article class="wf-material"><h3>批次 ${i+1} · ${esc(l.reference)}</h3><p>可用 ${esc(l.remaining)} ${esc(d.unit)} · 入库时 ${esc(l.initial)}</p><p>${proofLinks(l.source,l.evidence_ids)}</p>${l.source.type==='purchase'?purchaseButton(l.source.id):'<p class="small muted">经核准的期初库存</p>'}</article>`).join('')||'<p>暂无库存。旧采购验收请到原采购单明确补登记，不要再次填作期初库存。</p>'}</section><div class="wf-case-grid section-gap"><section><h3>库存变化</h3><ol class="wf-timeline">${[...d.history].reverse().map(h=>`<li><h3>${esc(names[h.action]||'库存办理')}</h3><p>${esc(h.occurred_on)} · ${esc(h.actor)}</p><p>此前 ${esc(h.before)} → 之后 ${esc(h.after)} ${esc(d.unit)}</p><p>${esc(h.note)}</p>${h.recipient?`<p>领用人或部门：${esc(h.recipient)}</p>`:''}${h.approval_reference?`<p>核准依据：${esc(h.approval_reference)}</p>`:''}${h.settings?`<p>最低库存 ${esc(h.previous_settings.minimum)} → ${esc(h.settings.minimum)}；补货目标 ${esc(h.previous_settings.target)} → ${esc(h.settings.target)}；位置 ${esc(h.previous_settings.location)} → ${esc(h.settings.location)}</p>`:''}<p>${proofLinks(h.evidence_owner,h.evidence_ids)}</p>${h.purchase_id?purchaseButton(h.purchase_id):''}</li>`).join('')||'<li>还没有库存变化记录。</li>'}</ol></section><aside class="wf-materials"><h3>库存依据原件</h3>${s.originals.map(o=>`<div class="wf-material">${o.error?`<p>${esc(o.error)}</p>`:`<p>${esc(o.filename)}</p><p class="small muted">${esc(o.reason)}</p><a href="${base+'/'+id}/originals/${encodeURIComponent(o.id)}">下载库存原件</a>`}</div>`).join('')||'<p>办理领用、退还或盘点前，请上传对应依据。</p>'}<p class="small section-gap">这里只记录实物数量，不替代财务存货计价。已建立的采购不会因库存恢复自动取消，请继续核对原单。</p></aside></div>`);
  }
  function evidence(){return `<fieldset class="emp-evidence"><legend>选择本次依据原件</legend>${s.originals.filter(o=>!o.error).map(o=>`<label class="check"><input name="evidence_ids" type="checkbox" value="${esc(o.id)}">${esc(o.filename)}</label>`).join('')}</fieldset>`;}
  function create(){openDialog('新建耗材品目',`<form id="stock-create"><div class="field-grid">${field('耗材编号','code','','text',codeAttrs)}${field('耗材名称','title','','text','required minlength="2" maxlength="120"')}${field('规格','specification','','text','required maxlength="300"')}${field('计量单位','unit','','text','required maxlength="20"')}${field('保管位置','location','','text','required maxlength="160"')}${number('最低库存（填 0 不提醒）','minimum','0')}${number('补货目标数量','target','0')}</div><p class="small muted">统一计量单位后再入库；采购与库存单位必须一致，不自动折算箱、包或件。${realData?'':'测试编号须以 TEST- 开头。'}</p>${testCheck}${confirmCheck}<button class="primary">保存耗材品目</button></form>`);}
  function form(action){
    const d=s.row.data;
    if(action==='upload'){openDialog('上传库存依据',`<form id="stock-upload"><p>支持 TXT、普通 DOCX、PDF、PNG 和 JPEG，每件不超过 8 MB；仅保存在行政资料中。</p><label>库存原件<input name="original" aria-label="库存原件" type="file" accept=".txt,.docx,.pdf,.png,.jpg,.jpeg" required></label>${area('上传说明','reason')}<button class="primary">保存库存原件</button></form>`);return;}
    if(!s.originals.some(o=>!o.error)){notice('请先上传并核对本次库存办理依据。',true);return;}
    let extra='';
    if(['opening','issue','return','count','replenish'].includes(action))extra+=field('本次凭据编号','reference','','text','required minlength="2" maxlength="100"');
    if(['opening','issue','return','replenish'].includes(action))extra+=number('本次数量（'+d.unit+'）','quantity',action==='replenish'?d.replenishment.needed:'');
    if(['issue','count'].includes(action))extra+=`<label>来源入库批次<select name="lot_id" aria-label="来源入库批次" required>${d.lots.map((l,i)=>`<option value="${esc(l.id)}">批次 ${i+1} · ${esc(l.reference)} · 可用 ${esc(l.remaining)} ${esc(d.unit)}</option>`).join('')}</select></label>`;
    if(action==='opening')extra+='<p class="note-block">只登记已核实的期初数量。旧采购验收应从原采购单补登记，不能在这里重复入库。</p>';
    if(action==='issue')extra+=field('实际领用人或部门','recipient','','text','required minlength="2" maxlength="160"')+`<label>关联在职员工（选填）<select name="employee_id" aria-label="关联在职员工（选填）"><option value="">不关联员工</option>${state.records.people.filter(r=>r.data.status==='active').map(r=>`<option value="${esc(r.id)}">${esc(r.data.name)} · ${esc(r.data.code)}</option>`).join('')}</select></label>`;
    if(action==='return'){
      const issues=d.history.filter(h=>h.action==='issue').map(h=>({...h,remaining:Number((Number(h.quantity)-d.history.filter(r=>r.action==='return'&&r.issue_id===h.id).reduce((n,r)=>n+Number(r.quantity),0)).toFixed(3))})).filter(h=>h.remaining>0);
      if(!issues.length){notice('没有可退还的领用数量，请先核对领用历史。',true);return;}
      extra+=`<label>原领用记录<select name="issue_id" aria-label="原领用记录" required>${issues.map(h=>`<option value="${esc(h.id)}">${esc(h.reference)} · ${esc(h.recipient)} · 尚可退还 ${esc(h.remaining)} ${esc(d.unit)}</option>`).join('')}</select></label>`;
    }
    if(action==='count')extra+=number('实盘数量','counted')+'<p class="note-block">先登记实物结果，不立即改数量。盘点待核准期间暂停出入库。</p>';
    if(['resolve-count','cancel-count'].includes(action))extra+=`<p class="note-block">原批数量 ${esc(d.count.expected)}，实盘 ${esc(d.count.counted)} ${esc(d.unit)}。${action==='resolve-count'?'核准后按实盘数量调整，原盘点和调整依据均保留。':'撤销后保留盘点记录，库存不变。'}</p>`;
    if(['opening','resolve-count','cancel-count','replenish'].includes(action))extra+=field('本人核准依据','approval_reference','','text','required minlength="2" maxlength="300"');
    if(action==='configure')extra+=field('保管位置','location',d.location,'text','required maxlength="160"')+number('最低库存（填 0 不提醒）','minimum',d.minimum)+number('补货目标数量','target',d.target);
    if(action==='replenish')extra+=field('新采购编号','code','','text',codeAttrs)+field('采购跟进日期','due',day(),'date')+field('预估含税单价（元）','estimated_unit_price','0','number','required min="0" step="0.01"')+'<p class="note-block">只建立待办理采购并复制所选依据；仍需比价、批准、线下下单和验收入库，不会自动向供应商下单。</p>';
    openDialog(names[action],`<form id="stock-action" data-action="${action}">${extra}${field('实际办理日期','occurred_on',day(),'date')}${area('办理说明','note')}${evidence()}${confirmCheck}<button class="primary">核对并保存库存办理</button></form>`);
  }
  document.addEventListener('click',async e=>{
    const b=e.target.closest('[data-stock]');if(!b)return;b.disabled=true;
    try{const action=b.dataset.stock;if(action==='list'){if($('#detail').open)$('#detail').close();state.page='stock';await refresh();}
      else if(action==='open')await open(b.dataset.id);else if(action==='new')create();else form(action);
    }catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  document.addEventListener('submit',async e=>{
    if(!e.target.id.startsWith('stock-'))return;e.preventDefault();const f=e.target,b=e.submitter,fd=new FormData(f);b.disabled=true;f._key ||= crypto.randomUUID();
    try{
      let id=s.row?.id;
      if(f.id==='stock-create'){
        const body=Object.fromEntries(fd);body.key=f._key;body.synthetic=!realData;body.confirmed=fd.has('confirmed');
        id=(await api(base,body)).id;
      }else if(f.id==='stock-upload'){
        const file=fd.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的库存原件。');
        const response=await fetch(base+'/'+id+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':f._key,'X-Record-Version':String(s.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(fd.get('reason'))},body:file});
        const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'库存原件未保存，请核对后重试。');
      }else{
        const body={...Object.fromEntries(fd),key:f._key,version:s.row.version,evidence_ids:fd.getAll('evidence_ids'),confirmed:fd.has('confirmed')};
        if(!body.evidence_ids.length)throw new Error('请至少选择一件本次办理依据。');if('employee_id' in body&&!body.employee_id)body.employee_id=null;
        await api(base+'/'+id+'/'+f.dataset.action,body);
      }
      await refresh();await open(id);notice('库存办理记录已保存。');
    }catch(error){notice(error.message,true);}finally{if(b.isConnected)b.disabled=false;}
  });
  ['input','change'].forEach(name=>document.addEventListener(name,e=>{const f=e.target.closest('form[id^="stock-"]');if(f)delete f._key;}));
  async function openFromReminder(id){
    if(!/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(id||''))throw new Error('耗材记录暂不可核对，请重新查询。');
    state.page='stock';state.renderedPage='stock';state.navigationGeneration++;
    const context={csrf:state.csrf,navigation:state.navigationGeneration};
    await refresh();
    if(state.page!=='stock'||state.csrf!==context.csrf||state.navigationGeneration!==context.navigation)return;
    await open(id,context);
  }
  return {render,open,openFromReminder};
})();
