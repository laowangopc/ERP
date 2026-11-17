'use strict';
window.OfficeSettlementForms=(()=>{
  let context=null,epoch=0;
  const ui=()=>OfficeBusinessUI;
  const types={bill:'采购应付发票',service_accrual:'实际服务履约',sale_delivery:'销售交付应收'};
  const reasons={rounding:'结算抹零',agreement:'结算协议减免',uncollectible:'经核准不再追收'};
  const val=(root,name)=>root.querySelector('[name="'+name+'"]')?.value??'';
  const options=(rows,value='')=>'<option value="">请选择</option>'+rows.map(x=>'<option value="'+esc(x.id)+'" '+(x.id===value?'selected':'')+'>'+esc(x.label)+'</option>').join('');
  const select=(label,name,rows,value='')=>'<label>'+esc(label)+'<select name="'+name+'" required>'+options(rows,value)+'</select></label>';
  const input=(label,name,value='',type='text',extra='',required=true)=>'<label>'+esc(label)+'<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+extra+' '+(required?'required':'')+'></label>';
  const cents=value=>/^\d+(?:\.\d{1,2})?$/.test(value)?BigInt(value.split('.')[0])*100n+BigInt((value.split('.')[1]||'').padEnd(2,'0')):null;
  const money=n=>(n/100n).toString()+'.'+String(n%100n).padStart(2,'0');
  const catalog=rows=>rows.map(r=>({id:r.id,label:r.data.code+' · '+(r.data.title||r.data.invoice_number||r.data.delivery_reference||'原结算单')}));
  function valid(){return context&&context.number===epoch&&context.valid()&&context.form?.isConnected;}
  function clearSource(){
    const c=context;c.readNumber++;c.basis=null;c.form.elements.confirmed_non_cash.checked=false;
    c.form.querySelector('#settlement-lines').innerHTML='';
    c.form.querySelector('#settlement-account-note').textContent='';c.form.querySelector('#settlement-direction-note').textContent='';
    c.form.querySelector('#settlement-source-note').textContent='选择原单后读取当前余额，再填写有依据的非现金差额。';total();
  }
  function directionNote(){
    const c=context,direction=val(c.form,'direction');if(!c.basis)return;
    const payable=val(c.form,'target_kind')==='bill'||val(c.form,'target_kind')==='service_accrual'&&c.basis.record.data.direction==='payable';
    const gain=payable===(direction==='reduce_due'),purpose=gain?'settlement_gain':'settlement_loss',code=c.profile.book[0]?.data.accounts[purpose];
    const account=c.profile.accounts.find(x=>x.data.code===code&&x.data.purpose===purpose);
    c.form.querySelector('#settlement-account-note').textContent=account?'本次差额计入 '+account.data.code+' · '+account.data.name+'。':'请先由管理员按公司口径设置'+(gain?'结算差额收入':'结算差额费用')+'科目，再办理本次差额。';
    for(const element of c.form.querySelectorAll('[data-settlement-line]')){
      const line=c.basis.lines.find(x=>x.id===element.dataset.settlementLine);
      element.querySelector('[data-room]').textContent=ui().money(direction==='reduce_due'?line.available_due:line.available_refund)+' 元';
    }
    c.form.querySelector('#settlement-direction-note').textContent=(direction==='reduce_due'?(payable?'对方有依据地减免本方应付款。':'本方经核准减免应收款。'):(payable?'本方经核准放弃向对方收取原待退回款项。':'客户有依据地减免本方原应退客户款。'))+'本次不登记银行资金；实际收付款请走原收付款入口。';
  }
  function total(){
    if(!valid())return;const values=[...context.form.querySelectorAll('[data-settlement-line] input[name="amount"]')].map(x=>cents(x.value||'0'));
    context.form.querySelector('#settlement-total').textContent=values.some(x=>x===null)?'金额最多填写两位小数。':'本次非现金差额合计 '+money(values.reduce((a,x)=>a+x,0n))+' 元。';
  }
  async function find(){
    const c=context,type=val(c.form,'target_kind'),ticket=++c.searchNumber;
    const result=await api(ui().base+'/documents/'+type+'?'+new URLSearchParams({status:'posted',q:val(c.form,'query').trim(),limit:'100'}),undefined,{},c.valid);
    if(!valid()||context!==c||ticket!==c.searchNumber||val(c.form,'target_kind')!==type||!result)return;
    for(const row of result.items){const i=c.sources.findIndex(x=>x.id===row.id);if(i<0)c.sources.push(row);else c.sources[i]=row;}
    const el=c.form.elements.target_id;el.innerHTML=options(catalog(c.sources),el.value);
    c.form.querySelector('#settlement-find-note').textContent='找到 '+result.items.length+' 份原单。'+(result.next?'还有更多，请输入完整编号缩小范围。':'');
  }
  async function read(){
    const c=context,type=val(c.form,'target_kind'),id=val(c.form,'target_id');clearSource();if(!id)throw Error('请先选择原结算单。');
    const ticket=c.readNumber;c.form.querySelector('#settlement-source-note').textContent='正在读取原单、结算明细和待办占用…';
    const basis=await api(ui().base+'/settlement-basis/'+type+'/'+encodeURIComponent(id),undefined,{},c.valid);
    if(!valid()||context!==c||ticket!==c.readNumber||type!==val(c.form,'target_kind')||id!==val(c.form,'target_id')||!basis)return;
    c.basis=basis;if(!c.sources.some(x=>x.id===id))c.sources.push(basis.record);const d=basis.record.data;
    c.form.querySelector('#settlement-source-note').textContent=d.code+' · '+(d.references?.supplier?.name||d.party_name||d.customer?.name||'')+' · 以下可用金额已扣除其他待审批或待登记占用。';
    c.form.querySelector('#settlement-lines').innerHTML=basis.lines.map(line=>{
      const old=c.row?.data.target_id===id?c.row.data.lines.find(x=>x.source_line_id===line.id):null;
      return '<fieldset data-settlement-line="'+esc(line.id)+'" data-line-id="'+esc(old?.id||key())+'"><legend>'+esc(line.description)+'</legend><p>未结净额 '+esc(ui().money(line.balance))+' 元 · 本方向当前可核销 <span data-room></span></p>'+input('本次非现金差额（元；不处理可留空）','amount',old?.amount||'','number','min="0" step="0.01"',false)+'</fieldset>';
    }).join('');directionNote();total();
  }
  async function open(row=null,seed={},outer=()=>true){
    const number=++epoch,profile=ui().profile();if(!profile||!outer())return;
    const d=row?.data||{},target=row?{id:d.target_id,kind:d.target_kind}:seed.target?{id:seed.target.id,kind:seed.target.kind.replace('erp_business_','')}:null;
    const type=target?.kind||'bill',c={number,profile,row,sources:[],basis:null,readNumber:0,searchNumber:0};context=c;
    const body=select('原结算单类型','target_kind',Object.entries(types).map(([id,label])=>({id,label})),type)
      +input('按原单编号或名称查找','query','','text','maxlength="160"',false)+'<button type="button" data-settlement="find">查找原单</button><p id="settlement-find-note"></p>'
      +select('原结算单','target_id',target?[{id:target.id,label:d.target_code||seed.target?.data.code||'指定原单'}]:[],target?.id||'')
      +'<button type="button" data-settlement="read">读取原单与可用余额</button><p id="settlement-source-note"></p>'
      +select('差额方向','direction',[{id:'reduce_due',label:'核销原未结款'},{id:'waive_refund',label:'核销原退款余额'}],d.direction||'reduce_due')
      +'<p id="settlement-direction-note"></p>'+select('差额依据','reason_kind',Object.entries(reasons).map(([id,label])=>({id,label})),d.reason_kind||'agreement')
      +input('结算协议或差额核对编号','reference',d.reference||'','text','maxlength="120"')+input('差额记账日期','posting_date',d.posting_date||today(),'date')
      +'<p id="settlement-account-note"></p><div id="settlement-lines"></div><p id="settlement-total" aria-live="polite"></p>'
      +'<p>原价、税额、实物和银行资金均沿用原记录。需要改价或改税时，请按退货或红字抵减办理。</p><label><input type="checkbox" name="confirmed_non_cash" required>我已核对结算依据，确认本次为非现金差额</label>'
      +'<label>办理说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><p>保存后补充结算依据原件，再提交另一账号审批；旧记录和历史报告继续保留。</p><button type="submit">保存差额草稿</button>';
    openDialog((row?'修改':'新建')+'非现金结算差额','<form id="settlement-form" data-key="'+esc(key())+'"><div class="business-form-grid">'+body+'</div></form>','office-business');
    c.form=$('#settlement-form');c.valid=ui().scope(true);
    if(target){await read();if(!valid()||context!==c)return;}
    else clearSource();
    await find();
  }
  document.addEventListener('change',event=>{
    if(!valid()||!event.target.closest('#settlement-form'))return;
    if(event.target.name==='target_kind'){clearSource();context.searchNumber++;context.sources=[];context.form.elements.target_id.innerHTML=options([]);context.form.querySelector('#settlement-account-note').textContent='';find().catch(e=>notice(e.message,true));}
    else if(event.target.name==='target_id')clearSource();
    else if(event.target.name==='direction'){context.form.elements.confirmed_non_cash.checked=false;directionNote();}
  });
  document.addEventListener('input',event=>{if(valid()&&event.target.closest('#settlement-form'))total();});
  document.addEventListener('click',event=>{
    const button=event.target.closest('[data-settlement]');if(!valid()||!button||button.disabled||!button.closest('#settlement-form'))return;
    (button.dataset.settlement==='read'?read():find()).catch(e=>notice(e.message,true));
  });
  document.addEventListener('submit',event=>{
    const f=event.target;if(f.id!=='settlement-form'||!valid())return;event.preventDefault();if(f._saving)return;
    const c=context;f._saving=true;const controls=[...f.querySelectorAll('input,select,textarea,button')];controls.forEach(x=>x.disabled=true);
    (async()=>{
      if(!c.basis||c.basis.record.id!==val(f,'target_id')||c.basis.record.kind!=='erp_business_'+val(f,'target_kind'))throw Error('请先读取当前原单并核对可用余额。');
      const lines=[];for(const el of f.querySelectorAll('[data-settlement-line]')){
        const raw=val(el,'amount')||'0',value=cents(raw);if(value===null)throw Error('金额须为非负数，最多两位小数。');
        if(value>0n)lines.push({id:el.dataset.lineId,source_line_id:el.dataset.settlementLine,amount:money(value)});
      }
      if(!lines.length)throw Error('请填写至少一项有依据的差额金额。');
      const fields={target_kind:val(f,'target_kind'),target_id:c.basis.record.id,source_version:c.basis.record.version,
        direction:val(f,'direction'),reason_kind:val(f,'reason_kind'),reference:val(f,'reference'),posting_date:val(f,'posting_date'),
        confirmed_non_cash:f.elements.confirmed_non_cash.checked,lines};
      const path=c.row?'/record/settlement_adjustment/'+encodeURIComponent(c.row.id)+'/actions/edit':'/create/settlement_adjustment';
      const result=await api(ui().base+path,{key:f.dataset.key,version:c.row?.version||0,reason:val(f,'reason'),fields},{},c.valid);
      if(valid()&&context===c&&result)await ui().saved(result);
    })().catch(e=>notice(e.message,true)).finally(()=>{f._saving=false;controls.forEach(x=>x.disabled=false);});
  });
  return {open};
})();
