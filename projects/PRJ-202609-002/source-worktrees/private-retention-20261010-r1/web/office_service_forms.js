'use strict';
window.OfficeServiceForms=(()=>{
  let context=null,epoch=0;const ui=()=>OfficeBusinessUI;
  const val=(el,name)=>el.querySelector('[name="'+name+'"]')?.value??'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const select=(label,name,options,value='',required=true)=>'<label>'+esc(label)+'<select name="'+name+'" '+(required?'required':'')+'><option value="">请选择</option>'+options.map(x=>'<option value="'+esc(x.id)+'" '+(String(x.id)===String(value)?'selected':'')+'>'+esc(x.label)+'</option>').join('')+'</select></label>';
  const positive=s=>/^\d+(?:\.\d{1,2})?$/.test(String(s))&&/[1-9]/.test(String(s));
  function valid(){return context&&context.epoch===epoch&&context.valid()&&context.form?.isConnected;}
  function line(item={}){
    const c=context;
    let html=c.kind==='service_accrual'?select('原往来分期','term_key',(c.source?.terms||[]).map(x=>({id:x.key,label:x.title+' · 约定 '+ui().money(x.amount)+' 元 · 到期 '+x.due})),item.term_key||'')+input('本次实际履约内容','description',item.description||'','text','maxlength="200"')+input('本次未税金额（元）','net',item.net||'','number','min="0" step="0.01"')+input('本次核对税额（元）','tax',item.tax||'0.00','number','min="0" step="0.01"'):select('原履约明细','accrual_line_id',(c.source?.data.lines||[]).map(x=>({id:x.id,label:x.description+' · 原核准 '+ui().money(x.gross)+' 元'})),item.accrual_line_id||'')+input('本次含税抵减（元）','amount',item.amount||item.gross||'','number','min="0.01" step="0.01"')+input('抵减未税金额（按实际凭据，可留空）','net',item.net??'','number','min="0" step="0.01"',false)+input('抵减税额（与未税金额同时填写）','tax',item.tax??'','number','min="0" step="0.01"',false);
    return '<fieldset data-service-line="'+esc(item.id||key())+'"><legend>本次办理明细</legend><div class="business-form-grid">'+html+'</div><button type="button" data-service-form="remove">移除此明细</button></fieldset>';
  }
  function refs(value={}){return Object.entries({organization:'组织',supplier:'供应商（应付必选）',project:'项目',cost_center:'成本中心'}).map(([k,label])=>select(label,'ref_'+k,(k==='supplier'?context.profile.historical_masters[k]:context.profile.masters[k]).map(x=>({id:x.id,label:x.code+' · '+x.name+(x.status&&x.status!=='active'?'（历史资料）':'')})),value[k]?.id||'',false)).join('');}
  function sourceOptions(){return context.sources.filter(x=>context.kind!=='service_accrual'||x.can_select!==false).map(x=>({id:x.id,label:context.kind==='service_accrual'?x.code+' · '+x.party+' · '+x.title:x.data.code+' · '+x.data.party_name+' · '+x.data.title}));}
  async function loadSource(id){
    if(!id)throw Error('请选择原往来或原履约单。');const c=context;
    const path=c.kind==='service_accrual'?'/service-sources/':'/record/';
    const result=await api(ui().base+path+encodeURIComponent(id),undefined,{},c.valid);if(!valid()||context!==c||!result)return;
    c.source=c.kind==='service_accrual'?result:result.record;
    if(c.kind==='service_accrual'){const field=c.form.elements.customer_id;field.closest('label').hidden=result.direction==='payable';field.disabled=result.direction==='payable';}
    $('#service-lines').innerHTML='';(c.row?.data.lines||[{}]).forEach(x=>$('#service-lines').insertAdjacentHTML('beforeend',line(x)));
    $('#service-source-note').textContent=c.kind==='service_accrual'?result.code+' · '+(result.direction==='payable'?'应付':'应收')+' · '+result.party+' · 约定总额 '+ui().money(result.amount)+' 元。请填写本次已发生且有验收、交付或发票依据的金额。':c.source.data.code+' · 原履约核准 '+ui().money(c.source.data.total)+' 元。抵减按原明细比例分摊，保存时核对已办理和待审批余量。';
  }
  async function open(kind,row=null,seed={},outer=()=>true){
    const number=++epoch,profile=ui().profile();if(!profile)return;
    const path=kind==='service_accrual'?'/service-sources?limit=100':'/documents/service_accrual?status=posted&limit=100';
    const result=await api(ui().base+path,undefined,{},outer);if(!outer()||number!==epoch||!result)return;
    const c={kind,row,profile,epoch:number,sources:result.items,source:null};context=c;
    const d=row?.data||{},id=kind==='service_accrual'?d.native_obligation_id||seed.sourceId:d.accrual_id||seed.accrual?.id;
    let body=select(kind==='service_accrual'?'已审批原往来':'已入账原履约','source_id',sourceOptions(),id||'')+'<button type="button" data-service-form="load">读取并核对原单</button><p id="service-source-note"></p>';
    if(kind==='service_accrual')body+=input('本次履约名称','title',d.title||'','text','maxlength="120"')+input('实际履约日期','performance_on',d.performance_on||today(),'date')+input('记账日期','posting_date',d.posting_date||today(),'date')+input('发票或结算单号（尚未取得可留空）','invoice_number',d.invoice_number||'','text','maxlength="100"',false)+input('开具日期（有单号时填写）','invoice_date',d.invoice_date||'','date','',false)+select('客户（应收必选）','customer_id',[...profile.customers.map(x=>({id:x.id,label:x.data.code+' · '+x.data.name})),...(d.customer&&!profile.customers.some(x=>x.id===d.customer.id)?[{id:d.customer.id,label:d.customer.code+' · '+d.customer.name+'（历史资料）'}]:[])],d.customer?.id||'',false)+refs(d.references)+input('主体关系说明（主资料与原对方不同时填写）','party_relation',d.party_relation||'','text','maxlength="1000"',false)+'<p>合同约定不直接计为收入或费用。请按实际履约填写，税额须有对应票据和人工核对依据。</p>';
    else body+=input('抵减记账日期','posting_date',d.posting_date||today(),'date')+input('红字或抵减依据编号','credit_reference',d.credit_reference||'','text','maxlength="120"');
    body+='<div id="service-lines"></div><button type="button" data-service-form="add">增加本次明细</button>'+input('按原单编号、对方或事项查找','source_query','','text','maxlength="160"',false)+'<button type="button" data-service-form="find">查找并加入来源</button><p id="service-find-result" class="muted"></p><label>办理说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><p>保存草稿后补充本次履约、验收、交付或抵减原件，再提交另一账号审批。</p><button type="submit">保存本次草稿</button>';
    openDialog((row?'修改':'新建')+ui().labels[kind],'<form id="service-document" data-key="'+esc(key())+'"><div class="business-form-grid">'+body+'</div></form>','office-business');c.form=$('#service-document');c.valid=ui().scope(true);
    if(id){
      if(!c.sources.some(x=>x.id===id)){
        const source=await api(ui().base+(kind==='service_accrual'?'/service-sources/':'/record/')+encodeURIComponent(id),undefined,{},c.valid);if(!valid()||!source)return;
        c.sources.unshift(kind==='service_accrual'?source:source.record);c.form.elements.source_id.innerHTML='<option value="">请选择</option>'+sourceOptions().map(x=>'<option value="'+esc(x.id)+'" '+(x.id===id?'selected':'')+'>'+esc(x.label)+'</option>').join('');
      }
      await loadSource(id);
    }
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-service-form]');if(!b||!valid()||!b.closest('#service-document')||b.disabled)return;const c=context;
    (async()=>{const action=b.dataset.serviceForm;
      if(action==='load')await loadSource(val(c.form,'source_id'));
      else if(action==='add'){if(!c.source)throw Error('请先读取原单。');$('#service-lines').insertAdjacentHTML('beforeend',line());}
      else if(action==='remove')b.closest('[data-service-line]').remove();
      else if(action==='find'){
        const query=val(c.form,'source_query').trim();if(!query)throw Error('请先填写原单编号、对方或事项。');
        const path=c.kind==='service_accrual'?'/service-sources?'+new URLSearchParams({q:query,limit:'100'}):'/documents/service_accrual?'+new URLSearchParams({q:query,status:'posted',limit:'100'});
        const result=await api(ui().base+path,undefined,{},c.valid);if(!valid()||context!==c||!result)return;
        for(const x of result.items){const i=c.sources.findIndex(r=>r.id===x.id);if(i<0)c.sources.push(x);else c.sources[i]=x;}
        const old=c.form.elements.source_id.value;c.form.elements.source_id.innerHTML='<option value="">请选择</option>'+sourceOptions().map(x=>'<option value="'+esc(x.id)+'" '+(x.id===old?'selected':'')+'>'+esc(x.label)+'</option>').join('');
        $('#service-find-result').textContent='本次找到 '+result.items.length+' 项。'+(result.next?'还有更多记录，请用完整编号缩小范围。':'');
      }
    })().catch(error=>notice(error.message,true));
  });
  document.addEventListener('submit',event=>{
    const f=event.target;if(f.id!=='service-document'||!valid())return;event.preventDefault();if(f._saving)return;
    const c=context;f._saving=true;const buttons=[...f.querySelectorAll('button')];buttons.forEach(x=>x.disabled=true);
    (async()=>{
      if(!c.source||c.source.id!==val(f,'source_id'))throw Error('请先读取并核对当前所选原单。');
      let fields;
      if(c.kind==='service_accrual')fields={source_id:c.source.id,source_version:c.source.version,title:val(f,'title'),performance_on:val(f,'performance_on'),posting_date:val(f,'posting_date'),invoice_number:val(f,'invoice_number'),invoice_date:val(f,'invoice_date')||null,customer_id:c.source.direction==='payable'?null:val(f,'customer_id')||null,party_relation:val(f,'party_relation'),references:Object.fromEntries(['organization','supplier','project','cost_center'].map(k=>[k,val(f,'ref_'+k)||null])),
        lines:[...f.querySelectorAll('[data-service-line]')].map(el=>({id:el.dataset.serviceLine,term_key:val(el,'term_key'),description:val(el,'description'),net:val(el,'net'),tax:val(el,'tax')}))};
      else fields={accrual_id:c.source.id,posting_date:val(f,'posting_date'),credit_reference:val(f,'credit_reference'),lines:[...f.querySelectorAll('[data-service-line]')].map(el=>({id:el.dataset.serviceLine,accrual_line_id:val(el,'accrual_line_id'),amount:val(el,'amount'),...((val(el,'net')!==''||val(el,'tax')!=='')?{net:val(el,'net'),tax:val(el,'tax')}:{})})).filter(x=>positive(x.amount))};
      const path=c.row?'/record/'+c.kind+'/'+encodeURIComponent(c.row.id)+'/actions/edit':'/create/'+c.kind;
      const result=await api(ui().base+path,{key:f.dataset.key,version:c.row?.version||0,reason:val(f,'reason'),fields},{},c.valid);if(valid()&&context===c&&result)await ui().saved(result);
    })().catch(error=>notice(error.message,true)).finally(()=>{f._saving=false;buttons.forEach(x=>x.disabled=false);});
  });
  return {open};
})();
