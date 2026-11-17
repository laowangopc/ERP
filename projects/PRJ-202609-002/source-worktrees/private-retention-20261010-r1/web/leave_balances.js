'use strict';
const LeaveBalanceUI=(()=>{
  const root='/api/people/leave-balances',s={row:null,check:null,employees:[],epoch:0};
  const names={draft:'待核对批准依据',approved:'在办额度',closed:'已关账'};
  const b=(label,action,id='')=>`<button type="button" data-leave-balance="${action}"${id?` data-id="${esc(id)}"`:''}>${esc(label)}</button>`;
  const field=(label,name,value='',type='text',extra='')=>`<label>${esc(label)}<input name="${name}" type="${type}" value="${esc(value)}" ${extra}></label>`;
  const footer=label=>`<div class="form-footer"><button class="primary">${esc(label)}</button>${b('返回账户','back')}</div>`;
  const current=(id,epoch)=>s.row?.id===id&&s.epoch===epoch;
  const dialog=(title,html)=>{openDialog(title,html,'leave-balance');document.querySelector('#detail').dataset.leaveBalance='true';};
  function leave(){s.row=null;s.check=null;s.epoch++;const detail=document.querySelector('#detail');if(detail?.dataset.leaveBalance==='true'){document.querySelector('#dialog-body').innerHTML='';detail.dataset.leaveBalance='false';}}
  async function list(){
    const epoch=++s.epoch;s.row=null;s.check=null;
    dialog('请假额度','<p>正在核对账户，请稍候。</p>');
    const [rows,employees]=await Promise.all([api(root),api('/api/people/records')]);
    if(epoch!==s.epoch)return;s.employees=employees;
    const people=Object.fromEntries(employees.map(row=>[row.id,row.data.name]));
    dialog('请假额度',`<p>按本人批准的假类和期间保管额度，逐笔核对请假归属。不会自动计算法定假额、工资或跨期结转。</p><div class="actions">${b('登记额度账户','new')}</div>${rows.map(row=>`<article class="record"><div class="record-main"><strong>${esc(people[row.data.employee_id]||'员工待核对')} · ${esc(row.data.label)}</strong><p class="small muted">${esc(row.data.starts_on)} 至 ${esc(row.data.ends_on)} · ${esc(names[row.data.status]||'待核对')}</p></div>${b('查看办理','open',row.id)}</article>`).join('')||'<p class="section-gap">尚无额度账户。请先确认员工和人工批准依据，再登记账户。</p>'}`);
  }
  const sourceData=item=>item?.source?.data||{};
  async function open(id){
    const epoch=++s.epoch;s.row={id};s.check=null;dialog('请假额度','<p>正在核对批准依据和逐笔归属，请稍候。</p>');
    const check=await api(root+'/'+encodeURIComponent(id)+'/inspection');if(!current(id,epoch))return;
    s.row=check.record;s.check=check;const d=s.row.data,balance=check.balance;
    const metric=(label,value)=>`<div><dt>${esc(label)}</dt><dd>${value==null?'待核对':esc(value)+' 天'}</dd></div>`;
    const controls=d.status==='draft'?b('核对并批准额度','approve'):d.status==='closed'?b('重新办理账户','reopen'):
      b('调整额度','adjust')+b('登记请假归属','allocations')+b('登记不计入原因','exclude')+
      (check.balance.verified?b('确认当前余额','reconcile'):'')+(check.reconciliation_current?b('核对并关账','close'):'');
    const problem=check.issues.length?`<section class="note-block"><h3>当前余额待核对</h3><ul>${check.issues.map(item=>`<li>${esc(item)}</li>`).join('')}</ul><p>请逐项核对原件和请假归属；已关账的账户需先重新办理。</p></section>`:'';
    const archive=balance.verified&&(d.status!=='closed'||check.close_review_current)?`<a href="${root}/${encodeURIComponent(id)}/archive-package" download>下载额度核对材料</a>`:'';
    const originalList=check.originals.map(item=>item.error?'<li>原件暂不可用，请保留旧记录并重新上传核对。</li>':`<li>${esc(item.filename)} · <a href="${root}/${encodeURIComponent(id)}/originals/${encodeURIComponent(item.id)}" download>下载依据原件</a></li>`).join('');
    const sourceList=check.sources.map(item=>`<article class="wf-material"><strong>${esc(sourceData(item).code||'原请假记录待核对')}</strong><p>${esc(item.disposition==='assigned'?'已登记归属':item.disposition==='excluded'?'已说明不计入原因':'尚未逐项核对')}</p>${(item.problems||[]).map(message=>`<p class="small">${esc(message)}</p>`).join('')}${b('查看原请假','request',item.request_id)}${d.status==='approved'&&item.disposition==='assigned'?b('解除这笔归属','release-allocation',item.request_id):''}${d.status==='approved'&&item.disposition==='excluded'?b('解除不计入登记','release-exclusion',item.request_id):''}</article>`).join('')||'<p>当前期间尚无需要归属的请假记录。</p>';
    dialog(d.label+' · 请假额度',`<p class="eyebrow">${esc(names[d.status]||'待核对')} · ${esc(d.starts_on)} 至 ${esc(d.ends_on)}</p>${problem}<dl class="leave-balance-summary">${metric('核准额度',balance.approved_days)}${metric('已用',balance.used_days)}${metric('占用',balance.reserved_days)}${metric('账面剩余',balance.ledger_remaining_days)}${metric('可用',balance.available_days)}</dl><p class="small muted">占用来自已批准的请假；实际结果改变后须重新核对，不会自动扣减或退回。</p><div class="actions">${controls}${d.status!=='closed'?b('上传账户依据','upload'):''}${archive}${b('返回额度列表','list')}</div><section class="section-gap"><h3>逐笔请假归属</h3>${sourceList}</section><section class="section-gap"><h3>批准与调整依据</h3>${d.credits.map(credit=>`<p>${esc(credit.kind==='opening'?'初始批准':'额度调整')}：${esc(credit.days)} 天 ${d.status==='approved'?b('重新核对这笔依据','credit-review',credit.id):''}</p>`).join('')}<ul>${originalList||'<li>尚无依据原件，请先上传本账户依据。</li>'}</ul></section><details class="section-gap"><summary>查看办理经过</summary>${d.history.map(item=>`<p>${esc(item.on||'')} · ${esc(item.actor||'本人')}<br>${esc(item.note||'办理记录已保留。')}</p>`).join('')}</details>`);
  }
  function evidence(){return `<fieldset><legend>选择本账户的依据原件</legend>${(s.check?.originals||[]).filter(item=>!item.error).map(item=>`<label class="check"><input type="checkbox" name="evidence_ids" value="${esc(item.id)}">${esc(item.filename)}</label>`).join('')||'<p>尚无可用原件，请返回账户上传并核对依据。</p>'}</fieldset>${field('本人核对依据或编号','reference','','text','required minlength="2" maxlength="200"')}<label>本次说明<textarea name="note" minlength="2" maxlength="500" required></textarea></label><label class="check"><input type="checkbox" name="confirmed" required>我已核对本人归属、原件和本次办理结果</label>`;}
  function form(action,id=''){
    if(action==='new'){
      const employees=s.employees.filter(row=>row.data.status==='active');if(!employees.length){notice('请先确认员工在职，再登记请假额度。',true);return;}
      dialog('登记额度账户',`<form id="leave-balance-new"><label>员工<select name="employee_id" required>${employees.map(row=>`<option value="${esc(row.id)}">${esc(row.data.name)}</option>`).join('')}</select></label>${field('账户编号','code','','text','required maxlength="40"')}${field('人工核定假类名称','label','','text','required minlength="2" maxlength="60"')}<div class="field-grid">${field('期间开始','starts_on',today(),'date','required')}${field('期间结束','ends_on',today(),'date','required')}${field('提议额度（天）','opening_days','','number','required min="0" step="0.01"')}</div>${field('提议依据或编号','reference','','text','required minlength="2" maxlength="200"')}<label>提议说明<textarea name="note" minlength="2" maxlength="500" required></textarea></label>${realData?'':testCheck}${footer('保存待批准账户')}</form>`);return;
    }
    if(!s.row||!s.check)return;
    if(action==='upload'){dialog('上传额度账户依据',`<form id="leave-balance-upload"><label>本账户依据原件<input type="file" name="original" accept=".txt,.pdf,.png,.jpg,.jpeg,.docx" required></label><label>上传说明<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label><p>请上传本账户的额度或归属依据，不在此保管证件、病情和薪酬资料。</p>${footer('保存账户依据')}</form>`);return;}
    const labels={approve:'核对并批准额度',adjust:'登记额度调整',allocations:'登记或重核请假归属',exclude:'说明这笔请假不计入本账户',reconcile:'确认当前余额',close:'核对期末结果并关账',reopen:'重新办理账户','credit-review':'重新核对额度依据','release-allocation':'明确解除这笔归属','release-exclusion':'明确解除不计入登记'};
    if(!labels[action])return;
    let fields='';
    if(action==='adjust')fields=field('增加或减少天数','days','','number','required step="0.01"');
    if(['allocations','exclude'].includes(action)){
      const sources=s.check.sources.filter(item=>item.source);
      if(!sources.length){notice('请先登记本员工的请假事项，再逐笔核对归属。',true);return;}
      const first=sourceData(sources[0]);
      fields=`<label>本员工的请假<select id="leave-balance-source" name="request_id" required>${sources.map(item=>`<option value="${esc(item.request_id)}">${esc(sourceData(item).code)} · ${esc(sourceData(item).starts_on)} 至 ${esc(sourceData(item).ends_on)}</option>`).join('')}</select></label>`;
      if(action==='allocations')fields+=`<div class="field-grid">${field('归属天数','days',first.actual_quantity??first.quantity,'number','required min="0.01" step="0.01"')}${field('片段开始','starts_on',first.starts_on,'date','required')}${field('片段结束','ends_on',first.ends_on,'date','required')}</div><p class="small muted">请明确片段和天数，不会按日历自动分配；合计不能超过当前请假数量。</p>`;
    }
    dialog(labels[action],`<form id="leave-balance-action" data-action="${action}"${action==='credit-review'?` data-credit-id="${esc(id)}"`:''}${action.startsWith('release-')?` data-request-id="${esc(id)}"`:''}>${fields}${['close','reopen'].includes(action)?'<p>保留原批准、关账依据和办理历史，不自动结转额度。</p>':''}${evidence()}${footer(labels[action])}</form>`);
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-leave-balance]');if(!button)return;button.disabled=true;
    try{const action=button.dataset.leaveBalance;
      if(action==='list')await list();else if(action==='open')await open(button.dataset.id);
      else if(action==='back'&&s.row)await open(s.row.id);
      else if(action==='request')await TimeRequestUI.open(button.dataset.id);
      else form(action,button.dataset.id);
    }catch(_){notice('账户未能打开，请重新选择账户后再试。',true);}finally{if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['leave-balance-new','leave-balance-action','leave-balance-upload'].includes(form.id))return;
    event.preventDefault();const button=event.submitter,fd=new FormData(form),epoch=s.epoch,row=s.row;
    form._key ||= crypto.randomUUID();button.disabled=true;
    try{let result;
      if(form.id==='leave-balance-new')result=await api(root,{key:form._key,code:fd.get('code'),employee_id:fd.get('employee_id'),label:fd.get('label'),starts_on:fd.get('starts_on'),ends_on:fd.get('ends_on'),opening_days:fd.get('opening_days'),reference:fd.get('reference'),note:fd.get('note'),synthetic:realData?false:fd.has('synthetic')});
      else if(!row)return;
      else if(form.id==='leave-balance-upload'){
        const file=form.elements.original.files[0];if(!file||file.size>8*1024*1024){notice('请选择不超过 8 MB 的本账户依据原件。',true);return;}
        const reason=fd.get('reason'),raw=await file.arrayBuffer();if(!current(row.id,epoch))return;
        const response=await fetch(root+'/'+encodeURIComponent(row.id)+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form._key,'X-Record-Version':String(row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(reason)},body:raw});
        if(!response.ok)throw new Error('not saved');result=await response.json();
      }else{
        const action=form.dataset.action,body={key:form._key,version:row.version,evidence_ids:fd.getAll('evidence_ids'),reference:fd.get('reference'),note:fd.get('note'),confirmed:fd.has('confirmed')};
        if(!body.evidence_ids.length){notice('请先选择本账户的依据原件，再保存办理结果。',true);return;}
        let suffix='/'+action;
        if(action==='adjust')body.days=fd.get('days');
        if(['allocations','exclude'].includes(action)){
          const source=s.check.sources.find(item=>item.request_id===fd.get('request_id'));
          if(!source?.source)throw new Error('source missing');body.request_id=source.request_id;body.request_version=source.source_version;
          if(action==='allocations')Object.assign(body,{days:fd.get('days'),starts_on:fd.get('starts_on'),ends_on:fd.get('ends_on')});
        }
        if(['reconcile','close'].includes(action))body.fingerprint=s.check.fingerprint;
        if(action==='credit-review')suffix='/credits/'+encodeURIComponent(form.dataset.creditId)+'/evidence-review';
        if(action.startsWith('release-'))suffix='/'+(action==='release-allocation'?'allocations':'exclusions')+'/'+encodeURIComponent(form.dataset.requestId)+'/release';
        result=await api(root+'/'+encodeURIComponent(row.id)+suffix,body);
      }
      if(epoch!==s.epoch)return;await open(result.id);notice('办理记录已保存，请继续核对当前余额。');
    }catch(_){notice('记录未保存，请重新打开账户核对后再试。',true);}finally{if(button.isConnected)button.disabled=false;}
  });
  document.addEventListener('input',event=>{const form=event.target.closest('form[id^="leave-balance-"]');if(form)delete form._key;});
  document.addEventListener('change',event=>{
    const form=event.target.closest('form[id^="leave-balance-"]');if(form)delete form._key;
    if(event.target.id==='leave-balance-source'){
      const source=s.check?.sources.find(item=>item.request_id===event.target.value),selected=sourceData(source),active=document.querySelector('#leave-balance-action');
      if(active?.elements.days){active.elements.days.value=selected.actual_quantity??selected.quantity??'';active.elements.starts_on.value=selected.starts_on||'';active.elements.ends_on.value=selected.ends_on||'';}
    }
  });
  document.querySelector('#detail')?.addEventListener('close',()=>{leave();});
  async function openFromReminder(id){state.page='people';await refresh();await open(id);}
  return {list,open,leave,openFromReminder};
})();
