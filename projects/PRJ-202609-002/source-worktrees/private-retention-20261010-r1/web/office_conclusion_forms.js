'use strict';
window.OfficeConclusionForms=(()=>{
  const ui=()=>OfficeBusinessUI;let context=null,epoch=0;
  const val=(el,name)=>el.querySelector('[name="'+name+'"]')?.value||'';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const options=(rows,value='')=>'<option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===value?'selected':'')+'>'+esc(x.label)+'</option>').join('');
  const select=(label,name,rows,value='')=>'<label>'+esc(label)+'<select name="'+name+'" required>'+options(rows,value)+'</select></label>';
  const button=(action,label)=>'<button type="button" data-conclusion="'+action+'">'+esc(label)+'</button>';
  const live=()=>context&&context.number===epoch&&context.valid()&&context.form.isConnected;
  function positionBody(p){
    return '<p>'+esc(p.basis)+'</p>'+ui().table(['分期','原约定','实际履约与待审批','原资金净额','未结款减免','退款减免','以前已取消','其他待取消','本次最多可取消'],p.terms.map(x=>'<tr>'+ui().td(x.title)+['original','performance_and_reserved','cash_net','non_cash','refund_waived','already_cancelled','pending_cancellation','cancellable'].map(k=>ui().td(ui().money(x[k]),true)).join('')+'</tr>'))+
      '<p>'+esc(p.financial_ready?'实际履约和资金已完整入账，当前无财务待结余额。':'最终结清前还需处理以下事项。')+'</p>'+(p.problems.length?'<ul>'+p.problems.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul>':'')+
      (p.document_ids.length?'<p>'+p.document_ids.map((id,i)=>'<button type="button" data-conclusion="document" data-id="'+esc(id)+'">查看 '+esc(p.document_codes[i])+'</button>').join(' ')+'</p>':'');
  }
  async function read(){
    const c=context,id=val(c.form,'source_id');if(!id)throw Error('请先选择原公司往来。');c.basis=null;const ticket=++c.request;
    $('#conclusion-position').textContent='正在核对原约定、履约、资金及其他待办…';
    const p=await api(ui().base+'/obligation-conclusion-basis/'+encodeURIComponent(id)+(c.row?'?'+new URLSearchParams({exclude:c.row.id}):''),undefined,{},c.valid);
    if(!live()||c!==context||ticket!==c.request||!p)return;c.basis=p;
    $('#conclusion-position').innerHTML=positionBody(p);
    const prior=c.row?.data.native_obligation_id===id?new Map(c.row.data.lines.map(x=>[x.term_key,x])):new Map();
    $('#conclusion-lines').innerHTML=p.terms.map(t=>{const old=prior.get(t.term_key);return '<fieldset data-conclusion-term="'+esc(t.term_key)+'" data-line-id="'+esc(old?.id||t.term_key)+'"><legend>'+esc(t.title)+'</legend>'+input('本次取消尚未履行金额（元）','amount',old?.amount||'0.00','number','min="0" step="0.01"')+input('本分期终结依据','description',old?.description||'按本次协议核对原分期的未履行余量','text','maxlength="300"')+'</fieldset>';}).join('');
  }
  async function open(row=null,seed={},outer=()=>true){
    const number=++epoch,d=row?.data||{};
    const result=await api(ui().base+'/service-sources?limit=100',undefined,{},outer);if(number!==epoch||!outer()||!result)return;
    const id=d.native_obligation_id||seed.sourceId||'',sources=result.items.filter(x=>x.can_select).map(x=>({id:x.id,label:x.code+' · '+x.party+' · '+x.title}));
    if(id&&!sources.some(x=>x.id===id))sources.unshift({id,label:d.native_obligation_code||'指定原往来，读取后核对'});
    const html='<p>按协议取消尚未履行余量，原合同、实际履约和收付款继续保留。选择最终结清时，审批通过后结束原往来；更正时先重开并申请撤销终结。</p><form id="obligation-conclusion-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+
      input('按编号或对方查找','query','','search','maxlength="160"',false)+button('find','查询原往来')+select('原公司往来','source_id',sources,id)+button('read','读取并核对原单')+
      select('办理类型','decision',[{id:'cancel_unperformed',label:'取消未履行余量'},{id:'final_settlement',label:'最终结清（审批后结束往来）'}],d.decision||seed.decision||'cancel_unperformed')+
      input('实际办理日期','posting_date',d.posting_date||today(),'date')+input('协议或确认编号','reference',d.reference||'','text','maxlength="120"')+'</div><section id="conclusion-position"><p>请先读取原往来。</p></section><div id="conclusion-lines"></div>'+button('fill','填入全部可取消余量')+
      '<label>本次办理原因<textarea name="reason" minlength="6" maxlength="1000" required>'+esc(d.reason||'')+'</textarea></label><p>保存草稿后补充本次终结协议或未履行确认原件，再提交其他审批人核对。尚未完成的实际结算，请先从原业务处理。</p><button type="submit">保存终结草稿</button></form>';
    openDialog('往来余量取消与最终结清',html,'office-business');context={number,row,form:$('#obligation-conclusion-form'),valid:ui().scope(true),basis:null,request:0};
    if(id)await read();
  }
  document.addEventListener('input',event=>{if(live()&&event.target.closest('#obligation-conclusion-form')&&!context.form._saving)context.form.dataset.key=key();});
  document.addEventListener('change',event=>{if(!live()||!event.target.closest('#obligation-conclusion-form'))return;
    if(event.target.name==='source_id'){context.basis=null;context.request++;$('#conclusion-position').textContent='原单已更换，请重新读取。';$('#conclusion-lines').innerHTML='';}
    context.form.dataset.key=key();
  });
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-conclusion]');if(!b||b.disabled)return;event.preventDefault();
    if(b.dataset.conclusion==='document'){ui().open(b.dataset.id).catch(e=>notice(e.message,true));return;}
    if(!live())return;const c=context;
    (async()=>{
      if(b.dataset.conclusion==='read')await read();
      else if(b.dataset.conclusion==='fill'){
        if(!c.basis)throw Error('请先读取当前原单。');const terms=new Map(c.basis.terms.map(x=>[x.term_key,x]));
        for(const el of c.form.querySelectorAll('[data-conclusion-term]'))el.querySelector('[name="amount"]').value=terms.get(el.dataset.conclusionTerm).cancellable;
      }else if(b.dataset.conclusion==='find'){
        const ticket=++c.request;const result=await api(ui().base+'/service-sources?'+new URLSearchParams({q:val(c.form,'query'),limit:'100'}),undefined,{},c.valid);
        if(!live()||c!==context||ticket!==c.request||!result)return;c.basis=null;
        c.form.elements.source_id.innerHTML=options(result.items.filter(x=>x.can_select).map(x=>({id:x.id,label:x.code+' · '+x.party+' · '+x.title})));
        $('#conclusion-position').textContent='选择原单后重新读取。'+(result.next?'还有更多结果，可用完整编号缩小范围。':'');$('#conclusion-lines').innerHTML='';
      }
      if(live()&&c===context)c.form.dataset.key=key();
    })().catch(error=>notice(error.message,true));
  });
  document.addEventListener('submit',event=>{
    const form=event.target;if(form.id!=='obligation-conclusion-form'||!live())return;event.preventDefault();if(form._saving)return;const c=context;
    (async()=>{
      if(!c.basis||c.basis.source_id!==val(form,'source_id'))throw Error('请先读取当前选择的原往来。');
      const fields={source_id:c.basis.source_id,source_version:c.basis.source_version,decision:val(form,'decision'),posting_date:val(form,'posting_date'),reference:val(form,'reference'),
        lines:[...form.querySelectorAll('[data-conclusion-term]')].map(el=>({id:el.dataset.lineId,term_key:el.dataset.conclusionTerm,amount:val(el,'amount'),description:val(el,'description')}))};
      c.request++;  // Pending source queries cannot replace a saving form.
      const body={key:form.dataset.key,version:c.row?.version||0,reason:val(form,'reason'),fields};
      const frozen=[...form.querySelectorAll('input,select,textarea,button')].map(x=>[x,x.disabled]);form._saving=true;frozen.forEach(([x])=>x.disabled=true);
      try{const result=await api(ui().base+(c.row?'/record/obligation_conclusion/'+c.row.id+'/actions/edit':'/create/obligation_conclusion'),body,{},c.valid);if(live()&&c===context&&result)await ui().saved(result);}
      finally{form._saving=false;frozen.forEach(([x,disabled])=>x.disabled=disabled);}
    })().catch(error=>notice(error.message,true));
  });
  function documentBody(row){const d=row.data;return '<p>'+esc(d.decision==='final_settlement'?'最终结清：批准后结束原往来，实际业务、资金和协议原件继续保留。':'取消尚未履行余量：原已履约和实际结算继续办理。')+'</p><p>终结依据 '+esc(d.reference)+'</p>'+positionBody(d.position)+ui().table(['原分期','本次取消金额','终结依据'],d.lines.map(x=>'<tr>'+ui().td(x.term_key)+ui().td(ui().money(x.amount),true)+ui().td(x.description)+'</tr>'));}
  return {open,documentBody};
})();
