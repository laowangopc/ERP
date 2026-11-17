'use strict';
const RenewalUI=(()=>{
  let row=null, originals=[], generation=0, currentScope='all', workflowOrigin=null;
  const categories={certificate:'证照',lease:'租赁',service:'服务',subscription:'办公订阅'};
  const base=()=>'/api/admin/renewals/'+encodeURIComponent(row.id);
  const listed=()=>state.records.admin.filter(item=>item.kind==='renewal'&&item.data.renewal_schema===1);
  const button=(action,label,cls='',cycleId='')=>`<button type="button" data-renew-action="${action}" data-cycle-id="${esc(cycleId)}" class="${cls}">${label}</button>`;
  const accountButton=(id,action,label)=>`<button type="button" data-renew-action="${action}" data-account-id="${esc(id)}">${label}</button>`;
  const field=(label,name,value='',type='text',attrs='')=>`<label>${esc(label)}<input name="${name}" type="${type}" value="${esc(value)}" ${attrs} required></label>`;
  const pendingLabel={preparing:'待核对准备材料',ready:'待本人决定', 'awaiting-result':'待登记实际结果'};
  function phase(data){return data.status==='stopped'?'已停用':data.pending?pendingLabel[data.pending.status]||'办理中':data.valid_until<today()?'已到期，待核对':'当前期限有效';}
  function list(scope=currentScope){
    currentScope=scope;workflowOrigin=null;
    const subscriptions=scope==='subscription',rows=listed().filter(item=>(item.data.category==='subscription')===subscriptions);
    openDialog(subscriptions?'办公账号与订阅':'证照、租赁和服务续期',`<p>${subscriptions?'先登记订阅期限与费用，再记录每位员工账号的实际开通或停用；这里不保存密码。':'到期提醒后，先核对材料，再由你决定续办或停用；实际结果与新期限需有单独凭证。'}</p><div class="actions">${button('create',subscriptions?'建立办公订阅':'建立期限台账','primary')}</div><div class="section-gap">${rows.map(item=>`<div class="record"><div class="record-main"><p class="record-title">${esc(item.data.title)}</p><div class="record-meta"><span class="status">${esc(phase(item.data))}</span><span>${esc(categories[item.data.category]||'事项')}</span><span>${esc(item.data.valid_until)}</span></div></div><button data-renew-open="${esc(item.id)}">查看办理</button></div>`).join('')||`<p class="muted">${subscriptions?'还没有办公订阅台账。':'还没有专用期限台账。旧版证照申请仍在行政事项列表中。'}</p>`}</div>`);
  }
  function create(){
    const subscribed=currentScope==='subscription';
    openDialog('建立期限台账',`<form id="renew-create"><div class="field-grid"><label>事项类别<select name="category"><option value="certificate">证照</option><option value="lease">租赁</option><option value="service">服务</option><option value="subscription"${subscribed?' selected':''}>办公订阅</option></select></label>${field('事项编号','code','','text',realData?'placeholder="R001" pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){0,39}"':'placeholder="TEST-R001" pattern="TEST-(?:[A-Za-z0-9]|-){1,30}"')}${field('事项名称','title','','text','minlength="2" maxlength="120"')}${field('发证方、出租方或服务商','provider','','text','minlength="2" maxlength="120"')}${field('内部负责人','owner','','text','minlength="2" maxlength="80"')}${field('当前期限开始','valid_from','','date')}${field('当前期限结束','valid_until','','date')}${field('提前提醒天数','lead_days','30','number','min="1" max="365"')}${field('当前周期费用（元）','fee','0','number','min="0" step="0.01"')}<label data-subscription-field>订阅套餐<input name="plan" maxlength="80"></label><label data-subscription-field>可用账号数量<input name="seat_limit" type="number" min="1" max="1000"></label><label class="span-all">台账说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label></div><p class="small muted">${subscribed?'只记录账号标识与办理结果，不填密码或访问令牌。':'登记日期与费用后，还需上传准备材料、作出人工决定并核对实际结果。'}</p>${testCheck}<div class="form-footer"><button class="primary">保存台账</button>${button('list','返回列表')}</div></form>`);
    toggleSubscriptionFields();
  }
  function toggleSubscriptionFields(){
    const form=document.getElementById('renew-create');if(!form)return;
    const subscribed=form.elements.category.value==='subscription';
    form.querySelectorAll('[data-subscription-field]').forEach(label=>{label.hidden=!subscribed;label.querySelector('input').required=subscribed;});
  }
  function files(selected=null){
    return originals.filter(meta=>!selected||selected.includes(meta.id)).map(meta=>meta.error?`<p class="note-block">${esc(meta.error)}</p>`:
      `<div class="wf-material"><a href="${base()}/originals/${encodeURIComponent(meta.id)}">${esc(meta.filename)}</a><p>${esc(meta.reason)}</p></div>`).join('')||'<p class="muted">还没有上传材料或结果凭证。</p>';
  }
  function picks(exclude=[],after='',newResult=false){
    const priorIds=new Set(newResult?row.data.periods.flatMap(period=>period.renewal.result.evidence_ids):[]);
    const excludedHashes=new Set(originals.filter(meta=>exclude.includes(meta.id)||priorIds.has(meta.id)).map(meta=>meta.sha256));
    const seen=new Set();
    const available=originals.filter(meta=>{
      if(meta.error||exclude.includes(meta.id)||(after&&new Date(meta.at)<=new Date(after)))return false;
      if(newResult&&(excludedHashes.has(meta.sha256)||seen.has(meta.sha256)))return false;
      seen.add(meta.sha256);return true;
    });
    return `<fieldset class="emp-evidence"><legend>选择本次核对的原件</legend>${newResult?'<p class="small">准备材料、旧结果及其改名副本不能作为本轮新结果。同内容的副本只列一件，已上传原件仍全部保留。</p>':''}${available.map(meta=>`<label class="check"><input type="checkbox" name="evidence" value="${esc(meta.id)}"><span>${esc(meta.filename)}<small>${esc(meta.reason)}</small></span></label>`).join('')||'<p>没有可选原件，请返回记录先上传。</p>'}</fieldset>`;
  }
  function history(){
    const names={created:'建立期限台账',start:'开始本轮办理','materials-confirmed':'核对准备材料',decision:'本人作出决定',renewed:'登记续办结果',stopped:'登记停用结果','access-requested':'申请办公账号','access-activated':'核对账号已开通','access-disabled':'核对账号已停用','access-cancelled':'取消账号申请'};
    return `<details class="section-gap"><summary>查看办理历史（${row.data.history.length}）</summary><ol class="wf-history">${row.data.history.map(item=>`<li>${esc(names[item.action]||'记录已更新')}${item.value?' · '+esc(item.value==='renew'?'续办':'停用'):''}<small>${esc(item.actor)} · ${esc(new Date(item.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))}</small></li>`).join('')}</ol></details>`;
  }
  function accountSection(data,readOnly=false){
    if(data.category!=='subscription')return '';
    const names={requested:'待核对开通',active:'正在使用',disabled:'已核对停用',cancelled:'申请已取消'};
    const used=data.accounts.filter(item=>['requested','active'].includes(item.status)).length;
    const canRequest=!readOnly&&data.status==='active'&&data.valid_from<=today()&&data.valid_until>=today()&&used<data.seat_limit&&data.pending?.decision?.value!=='stop';
    const actions={"access-requested":"申请登记","access-activated":"已核对开通","access-disabled":"已核对停用","access-cancelled":"申请已取消"};
    const accounts=data.accounts.map(item=>{
      const person=state.records.people.find(employee=>employee.id===item.employee_id);
      const mayActivate=item.status==='requested'&&person?.data.status==='active'&&data.status==='active'&&data.valid_from<=today()&&data.valid_until>=today()&&data.pending?.decision?.value!=='stop';
      const action=readOnly?'':item.status==='requested'?`${mayActivate?accountButton(item.id,'account-activate','核对已开通'):''}${accountButton(item.id,'account-cancel','取消申请')}`:item.status==='active'?accountButton(item.id,'account-disable','核对已停用'):'';
      const audit=item.history.map(event=>`<li>${esc(actions[event.action]||'状态已更新')}${event.effective_on?' · '+esc(event.effective_on):''}${event.result_reference?' · 结果编号 '+esc(event.result_reference):''}<small>${esc(event.note||'未填写说明')} · ${esc(event.actor)} · ${esc(new Date(event.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))}</small></li>`).join('');
      return `<div class="record"><div class="record-main"><p class="record-title">${esc(person?.data.name||'员工记录待核对')} · ${esc(item.account_label)}</p><p class="small muted">${esc(item.permission)} · ${esc(names[item.status]||'待核对')}</p><details><summary>查看账号办理依据（${item.history.length}）</summary><ol class="wf-history">${audit}</ol></details></div><div class="actions">${action}</div></div>`;
    }).join('');
    return `<section class="section-gap"><h3>员工账号</h3><p class="small muted">${used} / ${data.seat_limit} 个账号待办理或正在使用。这里不保存密码；开通、停用须对照服务商实际结果由你确认。</p>${accounts||'<p class="muted">还没有员工账号记录。</p>'}<div class="actions">${canRequest?button('account-request','登记员工账号','primary'):''}</div></section>`;
  }
  function selectedCycle(){
    if(!workflowOrigin)return null;
    const d=row.data;
    return d.pending?.id===workflowOrigin.cycle_id?{number:d.period_no,valid_from:d.valid_from,valid_until:d.valid_until,fee:d.fee,renewal:d.pending}:d.periods.find(period=>period.renewal.id===workflowOrigin.cycle_id);
  }
  function cycleSummary(period){
    const p=period.renewal;
    return `<section class="note-block section-gap"><h3>第 ${esc(period.number)} 轮（本流程所选周期）</h3>${summary([['该轮原期限',period.valid_from+' 至 '+period.valid_until],['该轮原周期费用',period.fee+' 元'],['办理状态',p.status==='closed'?'该轮已办结':pendingLabel[p.status]||'待核对'],['本人决定',p.decision?.value==='renew'?'续办':p.decision?.value==='stop'?'停用':'尚未决定'],['决定原因',p.decision?.reason||'尚未登记'],['实际结果编号',p.result?.result_reference||'尚未登记'],...(p.result?.action==='renewed'?[['续办后期限',p.result.new_from+' 至 '+p.result.new_until],['续办后周期费用',p.result.fee+' 元']]:p.result?.action==='stopped'?[['实际停用日期',p.result.stopped_on]]:[])])}</section>`;
  }
  async function open(id,origin=undefined){
    const current=++generation;
    try{
      const data=await api('/api/admin/renewals/'+encodeURIComponent(id));if(current!==generation)return;
      if(origin!==undefined)workflowOrigin=origin;
      else if(row?.id!==id)workflowOrigin=null;
      row=data.record;originals=data.originals;const d=row.data,p=d.pending,selected=selectedCycle();
      if(workflowOrigin&&!selected)throw new Error('本流程所选周期不存在，请保留历史并检查原台账。');
      const readOnly=!!workflowOrigin&&p?.id!==workflowOrigin.cycle_id;
      currentScope=d.category==='subscription'?'subscription':'all';
      const action=readOnly||d.status==='stopped'?'':!p?button('start','开始本轮续办或停用','primary'):
        p.status==='preparing'?button('materials','核对准备材料','primary'):
        p.status==='ready'?button('decision','本人决定续办或停用','primary'):
        p.decision?.value==='renew'?button('renewed','登记实际续办结果','primary'):button('stopped','登记实际停用结果','primary');
      const selectedPhase=selected?'第 '+selected.number+' 轮 · '+(selected.renewal.status==='closed'?'该轮已办结':pendingLabel[selected.renewal.status]||'待核对'):phase(d);
      openDialog(d.title,`<section class="wf-case-intro"><p class="eyebrow">${esc(selectedPhase)}</p><h3>${esc(d.title)}</h3><p>准备材料、人工决定和实际结果分别留痕；仅登记决定不会关闭到期任务。</p></section>${selected?cycleSummary(selected):''}${readOnly?'<p class="note-block">你正在查看本流程所选的已结束周期。这里不会办理新一轮或修改当前账号；如需办理其他周期，请返回列表另行打开台账。</p>':''}${summary([['类别',categories[d.category]||'事项'],['事项编号',d.code],['服务方',d.provider],['内部负责人',d.owner],['台账当前期限',d.valid_from+' 至 '+d.valid_until],['提前提醒',d.lead_days+' 天'],['台账当前周期费用',d.fee+' 元'],...(d.category==='subscription'?[['订阅套餐',d.plan],['可用账号数量',String(d.seat_limit)]]:[]),['台账当前周期',String(d.period_no)],['台账说明',d.note]])}${p&&!readOnly?`<section class="section-gap"><h3>第 ${esc(d.period_no)} 轮办理</h3>${summary([['当前步骤',phase(d)],['准备材料',p.materials.length+' 件'],['本人决定',p.decision?.value==='renew'?'续办':p.decision?.value==='stop'?'停用':'尚未决定'],['决定原因',p.decision?.reason||'尚未登记']])}</section>`:''}<div class="actions section-gap">${action}${p&&!readOnly?button('upload','上传材料或结果凭证'):''}${workflowOrigin?button('workflow-return','返回流程并刷新'):p?button('workflow','查看本轮核对流程','',p.id):''}${button('list','返回列表')}</div>${accountSection(d,readOnly)}<section class="section-gap"><h3>${readOnly?'所选周期原件':'原件'}</h3><p class="small muted">每件不超过 8 MB，原件与登记记录一并保留；请核对文件内容，上传不代表真伪验证。</p>${files(readOnly?[...selected.renewal.materials,...selected.renewal.result.evidence_ids]:null)}</section><section class="section-gap"><h3>已结束的周期</h3>${d.periods.map(item=>`<section class="note-block"><p>第 ${esc(item.number)} 轮：${esc(item.valid_from)} 至 ${esc(item.valid_until)} · ${esc(item.fee)} 元 · ${item.renewal.decision.value==='renew'?'已续办':'已停用'} · ${esc(item.renewal.result.result_reference)}</p>${button('workflow','查看该轮核对流程','',item.renewal.id)}</section>`).join('')||'<p class="muted">还没有已结束周期。</p>'}</section>${history()}`);
      const changes=subscriptionChangesSection(d,readOnly);
      if(changes){
        document.querySelector('#dialog-body .actions.section-gap')?.insertAdjacentHTML('afterend',changes);
        if(d.pending_subscription_change)document.querySelector('#dialog-body [data-renew-action="start"]')?.remove();
      }
      await SubscriptionBillingUI.attach(row,readOnly,selected?.number||null);
    }catch(error){notice(error.message,true);}
  }
  function subscriptionChangesSection(data,readOnly){
    if(data.category!=='subscription'||readOnly)return '';
    const pending=data.pending_subscription_change,changes=data.subscription_changes||[];
    const terms=value=>summary([['套餐',value.plan],['可用账号',String(value.seat_limit)+' 个'],['本期总费用',value.fee+' 元']]);
    const compare=item=>'<div class="field-grid"><section class="note-block"><h4>变更前约定</h4>'+terms(item.before)+'</section><section class="note-block"><h4>'+ (item.status==='applied'?'已登记的新约定':'拟变更约定')+'</h4>'+terms(item.proposed)+'</section></div>';
    let current=pending?'<p class="status">'+(pending.status==='approved'?'已核准，等待服务商实际结果':'已提出，等待本人核准')+'</p>'+compare(pending)+'<p>拟生效日：'+esc(pending.proposed.effective_on)+'</p><div class="actions">'+button('upload','上传变更原件')+(pending.status==='proposed'?button('subscription-approve','核准这次变更','primary'):button('subscription-result','登记实际变更结果','primary'))+button('subscription-withdraw','撤回未生效变更')+'</div>':
      '<p class="small muted">当前没有在办变更。仅提出或核准不会修改套餐；需要对照服务商实际结果再登记。</p>'+(!data.pending&&data.status==='active'?button('subscription-propose','提出套餐或席位变更'):'');
    if(pending?.approval)current+='<p>本人核准依据：'+esc(pending.approval.approval_reference)+' · '+esc(pending.approval.note)+'</p>';
    const history=changes.map(item=>'<section class="note-block"><h4>'+(item.status==='applied'?'已登记实际生效':'已撤回，原约定保留')+'</h4>'+compare(item)+'<p>'+esc(item.result?.result_reference||item.withdrawal?.note||'请核对历史依据')+'</p><p class="small muted">'+esc((item.result||item.withdrawal).actor)+' · '+esc(new Date((item.result||item.withdrawal).at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))+'</p></section>').join('');
    return '<section class="section-gap" data-subscription-changes><h3>套餐与席位变更</h3><p class="small muted">只登记人工核准与服务商实际结果，不自动改套餐、扣费或退款；本期总费用不是本次追加付款。</p>'+current+'<details class="section-gap"><summary>查看历次套餐变更（'+changes.length+'）</summary>'+ (history||'<p class="muted">还没有已结束变更。</p>')+'</details><div class="actions section-gap">'+button('subscription-export','下载变更与直接凭据')+'</div></section>';
  }
  async function exportSubscriptionChanges(){
    const owner=row.id,value=await api('/api/admin/renewals/'+encodeURIComponent(owner)+'/subscription-changes/export');
    const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json;charset=utf-8'}));
    const anchor=document.createElement('a');anchor.href=url;anchor.download='subscription-changes-'+owner+'.json';anchor.click();URL.revokeObjectURL(url);
    notice('变更记录与直接引用的凭据已下载，请交给有权查看的人。');
  }
  function form(action,accountId=''){
    const d=row.data,p=d.pending;let content='';
    if(workflowOrigin&&p?.id!==workflowOrigin.cycle_id)throw new Error('本流程所选周期已结束，不能从旧周期操作当前新一轮。请返回列表另行办理。');
    if(action==='account-request'){
      const people=state.records.people.filter(person=>['onboarding','active'].includes(person.data.status));
      content=`<p>只登记员工账号标识和权限，不填密码、验证码或访问令牌。实际开通后，还要返回确认结果。</p><label>员工<select name="employee_id" required><option value="">请选择员工</option>${people.map(person=>`<option value="${esc(person.id)}">${esc(person.data.name)} · ${esc(person.data.code)} · ${person.data.status==='active'?'在职':'入职办理中'}</option>`).join('')}</select></label>${field('账号标识（非密码）','account_label','','text','minlength="2" maxlength="160"')}${field('使用权限','permission','','text','minlength="2" maxlength="80"')}<label>申请说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>`;
    }
    if(action==='account-activate'||action==='account-disable')content=`<p>${action==='account-activate'?'请先到服务商平台实际开通，核对员工和权限，再登记结果。':'请先在服务商平台实际停用，核对无法继续访问，再登记结果。'}这里不会自动操作外部平台。</p>${field(action==='account-activate'?'实际开通日期':'实际停用日期','effective_on',today(),'date',`max="${today()}"`)}${field('办理结果编号','result_reference','','text','minlength="2" maxlength="160"')}<label>结果核对说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>`;
    if(action==='account-cancel')content='<p>此账号尚未确认开通，只能取消申请；已开通的账号必须登记实际停用结果。</p><label>取消原因<textarea name="note" minlength="2" maxlength="500" required></textarea></label>';
    if(action==='start')content='<p>开始本轮到期核对后，请上传准备材料并确认。</p><label>开始办理说明<textarea name="note" minlength="2" maxlength="500" required></textarea></label>';
    if(action==='upload')content='<p>上传续期准备材料或实际续办、停用结果凭证。每件不超过 8 MB。</p><label>选择原件<input name="original" type="file" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg,.webp" required></label><label>原件用途<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label>';
    if(action==='materials')content=`<p>逐件对照本轮开始后上传的材料。仅填写说明不能代替原件。</p>${picks([],p.started_at)}<label>材料核对说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>`;
    if(action==='decision')content='<p>续办或停用由你决定。决定后还需上传并登记实际结果，才会关闭本轮任务。</p><label>办理决定<select name="decision"><option value="renew">续办</option><option value="stop">停用</option></select></label><label>决定原因<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label>';
    if(action==='renewed')content=`<p>上传本人决定后取得的新期限凭证，记录实际生效时间与费用。不能复用准备材料或旧周期凭证，即使改名重新上传也不可以。</p><div class="field-grid">${field('新期限开始','new_from','','date')}${field('新期限结束','new_until','','date')}${field('新周期费用（元）','fee',d.fee,'number','min="0" step="0.01"')}${field('结果凭证编号','result_reference','','text','minlength="2" maxlength="160"')}</div>${picks(p.materials,p.decision.at,true)}<label>实际续办结果说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>`;
    if(action==='stopped')content=`<p>确认服务已在线下停用，并上传本人决定后取得的独立结果凭证。办公订阅如有员工账号，请先逐个核对停用或取消；准备材料或旧结果的改名副本不能冒充新结果。</p><div class="field-grid">${field('实际停用日期','stopped_on',today(),'date',`max="${today()}"`)}${field('停用结果编号','result_reference','','text','minlength="2" maxlength="160"')}</div>${picks(p.materials,p.decision.at,true)}<label>实际停用结果说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>`;
    const names={start:'开始续期核对',upload:'上传续期原件',materials:'核对准备材料',decision:'确认续办或停用',renewed:'登记续办结果',stopped:'登记停用结果','account-request':'登记员工账号','account-activate':'核对账号已开通','account-disable':'核对账号已停用','account-cancel':'取消账号申请'};
    const changing=d.pending_subscription_change;
    if(action==='subscription-propose')content='<p>填写服务商报价中的新约定。本期总费用是变更后的整个当前周期费用，不是本次扣费或退款；期限仍保持不变。</p><div class="field-grid">'+field('变更后套餐','plan',d.plan,'text','minlength="2" maxlength="80"')+field('变更后可用账号','seat_limit',d.seat_limit,'number','min="1" max="1000"')+field('变更后本期总费用（元）','fee',d.fee,'number','min="0" step="0.01"')+field('拟实际生效日','effective_on',today(),'date','min="'+d.valid_from+'" max="'+d.valid_until+'"')+'</div><label>变更原因<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>';
    if(action==='subscription-approve')content='<p>对照本次变更开始后上传的报价或约定。核准只记录你的决定，不代表服务商已实际变更。</p>'+picks(changing.started.originals_before||[]) +field('本人核准依据','approval_reference','','text','minlength="2" maxlength="160"')+'<label>核对说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>';
    if(action==='subscription-result')content='<p>先到服务商平台核对实际套餐、席位与本期总费用，再选择核准后新取得的独立结果凭证。若与核准内容不同，请撤回后重新提出。</p>'+field('实际生效日','effective_on',changing.proposed.effective_on,'date','max="'+today()+'"')+field('服务商结果编号','result_reference','','text','minlength="2" maxlength="160"')+picks(changing.approval.originals_before||changing.approval.evidence_ids,'',true)+'<label>实际结果核对说明<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>';
    if(action==='subscription-withdraw')content='<p>仅撤回尚未登记实际生效的变更，当前套餐和账号保留，已提出和核准的历史不会删除。</p><label>撤回原因<textarea name="note" minlength="2" maxlength="1000" required></textarea></label>';
    if(action==='upload'&&changing){content='<p>选择本次套餐变更的报价或独立实际结果凭证；这里不会把上传当作核准或生效。</p><label>选择原件<input name="original" type="file" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg,.webp" required></label><label>原件用途<textarea name="reason" minlength="2" maxlength="1000" required></textarea></label>';names.upload='上传订阅变更原件';}
    Object.assign(names,{'subscription-propose':'提出套餐或席位变更','subscription-approve':'核准这次套餐变更','subscription-result':'登记服务商实际变更结果','subscription-withdraw':'撤回未生效变更'});
    openDialog(names[action],`<form id="renew-command" data-action="${action}" data-account-id="${esc(accountId)}">${content}${action==='upload'?'':confirmCheck}<div class="form-footer"><button class="primary">确认保存</button><button type="button" data-renew-open="${esc(row.id)}">返回记录</button></div></form>`);
    if(action.startsWith('subscription-')||(action==='upload'&&changing)){
      document.getElementById('renew-command')._subscriptionOwner={id:row.id,version:row.version,changeId:changing?.id||null};
    }
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-renew-list],[data-renew-open],[data-renew-action]');if(!target)return;
    target.disabled=true;
    try{
      if(target.hasAttribute('data-renew-list')){await refresh();list(target.dataset.renewList||'all');}
      else if(target.hasAttribute('data-renew-open'))await open(target.dataset.renewOpen);
      else if(target.dataset.renewAction==='list'){await refresh();list();}
      else if(target.dataset.renewAction==='create')create();
      else if(target.dataset.renewAction==='subscription-export')await exportSubscriptionChanges();
      else if(target.dataset.renewAction==='workflow-return'&&workflowOrigin)await WorkflowUI.openFromReminder(workflowOrigin.domain,workflowOrigin.id);
      else if(target.dataset.renewAction==='workflow')await WorkflowUI.openRenewal(row.id,target.dataset.cycleId);
      else form(target.dataset.renewAction,target.dataset.accountId||'');
    }catch(error){notice(error.message,true);}finally{if(target.isConnected)target.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!['renew-create','renew-command'].includes(form.id))return;
    event.preventDefault();const submit=event.submitter;if(submit)submit.disabled=true;
    const data=new FormData(form);form._key ||= crypto.randomUUID();
    try{
      let saved;
      if(form.id==='renew-create'){
        const subscribed=data.get('category')==='subscription';
        saved=await api('/api/admin/renewals',{...Object.fromEntries(data),lead_days:Number(data.get('lead_days')),plan:subscribed?data.get('plan'):'',seat_limit:subscribed?Number(data.get('seat_limit')):0,key:form._key,synthetic:realData?false:data.get('synthetic')==='on'});
      }
      else{
        const action=form.dataset.action;
        const owner=form._subscriptionOwner;
        if(owner&&(row?.id!==owner.id||row?.version!==owner.version))throw new Error('这张表单对应的订阅已改变，请返回原记录重新核对；填写内容已保留。');
        if(workflowOrigin&&row.data.pending?.id!==workflowOrigin.cycle_id)throw new Error('所选周期已结束，请返回核对流程或从列表另行办理新周期。');
        if(action.startsWith('subscription-')){
          if(!owner)throw new Error('请从原订阅重新打开这次变更。');
          const payload={...Object.fromEntries(data),key:form._key,version:owner.version,confirmed:data.get('confirmed')==='on'};
          if(action==='subscription-propose')payload.seat_limit=Number(data.get('seat_limit'));
          if(action==='subscription-approve'||action==='subscription-result'){
            payload.evidence_ids=data.getAll('evidence');delete payload.evidence;
            if(!payload.evidence_ids.length)throw new Error('请至少选择一件本步骤的原件；没有可选资料时，返回记录先上传。');
          }
          const suffix={'subscription-approve':'approve','subscription-result':'result','subscription-withdraw':'withdraw'}[action];
          const path='/api/admin/renewals/'+encodeURIComponent(owner.id)+'/subscription-changes'+(suffix?'/'+encodeURIComponent(owner.changeId)+'/'+suffix:'');
          saved=await api(path,payload);
        }else if(action==='upload'){
          const file=data.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的原件。');
          const response=await fetch(base()+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':form._key,'X-Record-Version':String(row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(data.get('reason'))},body:file});
          const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'?result.detail:'上传未完成，请刷新后重试。');saved=result;
        }else{
          const payload={...Object.fromEntries(data),key:form._key,version:row.version,confirmed:data.get('confirmed')==='on'};
          if(action.startsWith('account-')){
            const suffix={'account-request':'request','account-activate':'activate','account-disable':'disable','account-cancel':'cancel'}[action];
            const path=base()+'/accounts/'+(action==='account-request'?'request':encodeURIComponent(form.dataset.accountId)+'/'+suffix);
            saved=await api(path,payload);
          }else{
          if(['materials','renewed','stopped'].includes(action)){payload.evidence_ids=data.getAll('evidence');delete payload.evidence;}
          if(action==='materials'&&!payload.evidence_ids.length)throw new Error('请至少选择一件准备材料。');
          if(['renewed','stopped'].includes(action)&&!payload.evidence_ids.length)throw new Error('请至少选择一件新的结果凭证。');
          saved=await api(base()+'/'+action,payload);
          }
        }
      }
      await refresh();
      if(form._subscriptionOwner&&!form.isConnected){notice('变更记录已保存，请重新打开原订阅查看。');return;}
      await open(saved.id);
      notice(form.id==='renew-create'?'期限台账已保存，请核对到期提醒。':form.dataset.action==='renewed'?'新期限已登记，本轮旧任务已关闭。':form.dataset.action==='stopped'?'停用结果已登记，本轮任务已关闭。':form.dataset.action==='account-activate'?'账号开通结果已记录。':form.dataset.action==='account-disable'?'账号停用结果已记录，请继续核对离职交接。':'办理记录已保存，请继续核对下一步。');
    }catch(error){notice(error.message,true);}finally{if(submit?.isConnected)submit.disabled=false;}
  });
  document.addEventListener('change',event=>{if(event.target.matches('#renew-create select[name="category"]'))toggleSubscriptionFields();});
  return {list,open};
})();
