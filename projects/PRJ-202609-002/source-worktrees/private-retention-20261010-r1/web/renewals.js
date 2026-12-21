'use strict';
const RenewalUI=(()=>{
  let row=null, originals=[], generation=0, currentScope='all', workflowOrigin=null;
  const categories={certificate:'证照',lease:'租赁',service:'服务',subscription:'办公订阅'};
  const base=()=>'/api/admin/renewals/'+encodeURIComponent(row.id);
  const listed=()=>state.records.admin.filter(item=>item.kind==='renewal'&&item.data.renewal_schema===1);
  const text=value=>String(value??'');
  const time=value=>new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'});
  const button=(action,label,className='',cycle='')=>({action,label,...(className?{className}:{}),...(cycle?{cycle}:{})});
  const accountButton=(account,action,label)=>({action,label,account});
  const field=(label,name,value='',type='text',attrs={})=>({label,name,value:text(value),type,...attrs});
  const words=(max,min=2)=>({minLength:min,maxLength:max});
  const rows=list=>list.map(([label,value])=>[label,text(value)]);
  // React pages (frontend/src/pages/Renewals.tsx) lay the data out; this module keeps every read,
  // text, decision and write. A form's owner is kept by form id, since React renders the form later.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['renewals','renewal-create','renewal-detail','renewal-command'],contexts={};
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
  const pendingLabel={preparing:'待核对准备材料',ready:'待本人决定', 'awaiting-result':'待登记实际结果'};
  function phase(data){return data.status==='stopped'?'已停用':data.pending?pendingLabel[data.pending.status]||'办理中':data.valid_until<today()?'已到期，待核对':'当前期限有效';}
  function list(scope=currentScope){
    currentScope=scope;workflowOrigin=null;
    const subscriptions=scope==='subscription',items=listed().filter(item=>(item.data.category==='subscription')===subscriptions);
    show(subscriptions?'办公账号与订阅':'证照、租赁和服务续期','renewals',{
      lead:subscriptions?'先登记订阅期限与费用，再记录每位员工账号的实际开通或停用；这里不保存密码。':'到期提醒后，先核对材料，再由你决定续办或停用；实际结果与新期限需有单独凭证。',
      create:subscriptions?'建立办公订阅':'建立期限台账',
      empty:subscriptions?'还没有办公订阅台账。':'还没有专用期限台账。旧版证照申请仍在行政事项列表中。',
      rows:items.map(item=>({id:item.id,title:text(item.data.title),status:phase(item.data),category:categories[item.data.category]||'事项',until:text(item.data.valid_until)}))});
  }
  function create(){
    const subscribed=currentScope==='subscription';
    show('建立期限台账','renewal-create',{
      categories:Object.entries(categories),category:subscribed?'subscription':'certificate',
      fields:[field('事项编号','code','','text',realData?{placeholder:'R001',pattern:'[A-Za-z0-9](?:[A-Za-z0-9_]|-){0,39}'}:{placeholder:'TEST-R001',pattern:'TEST-(?:[A-Za-z0-9]|-){1,30}'}),field('事项名称','title','','text',words(120)),field('发证方、出租方或服务商','provider','','text',words(120)),field('内部负责人','owner','','text',words(80)),field('当前期限开始','valid_from','','date'),field('当前期限结束','valid_until','','date'),field('提前提醒天数','lead_days','30','number',{min:'1',max:'365'}),field('当前周期费用（元）','fee','0','number',{min:'0',step:'0.01'})],
      hint:subscribed?'只记录账号标识与办理结果，不填密码或访问令牌。':'登记日期与费用后，还需上传准备材料、作出人工决定并核对实际结果。',
      testCheck:testCheck!==''});
  }
  function files(selected=null){
    return originals.filter(meta=>!selected||selected.includes(meta.id)).map(meta=>meta.error?{error:text(meta.error)}:{href:`${base()}/originals/${encodeURIComponent(meta.id)}`,filename:text(meta.filename),reason:text(meta.reason)});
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
    return {kind:'pick',hint:newResult?'准备材料、旧结果及其改名副本不能作为本轮新结果。同内容的副本只列一件，已上传原件仍全部保留。':null,
      items:available.map(meta=>({id:meta.id,filename:text(meta.filename),reason:text(meta.reason)}))};
  }
  function history(){
    const names={created:'建立期限台账',start:'开始本轮办理','materials-confirmed':'核对准备材料',decision:'本人作出决定',renewed:'登记续办结果',stopped:'登记停用结果','access-requested':'申请办公账号','access-activated':'核对账号已开通','access-disabled':'核对账号已停用','access-cancelled':'取消账号申请'};
    return row.data.history.map(item=>({title:(names[item.action]||'记录已更新')+(item.value?' · '+(item.value==='renew'?'续办':'停用'):''),meta:text(item.actor)+' · '+time(item.at)}));
  }
  function accountSection(data,readOnly=false){
    if(data.category!=='subscription')return null;
    const names={requested:'待核对开通',active:'正在使用',disabled:'已核对停用',cancelled:'申请已取消'};
    const used=data.accounts.filter(item=>['requested','active'].includes(item.status)).length;
    const canRequest=!readOnly&&data.status==='active'&&data.valid_from<=today()&&data.valid_until>=today()&&used<data.seat_limit&&data.pending?.decision?.value!=='stop';
    const actions={"access-requested":"申请登记","access-activated":"已核对开通","access-disabled":"已核对停用","access-cancelled":"申请已取消"};
    const items=data.accounts.map(item=>{
      const person=state.records.people.find(employee=>employee.id===item.employee_id);
      const mayActivate=item.status==='requested'&&person?.data.status==='active'&&data.status==='active'&&data.valid_from<=today()&&data.valid_until>=today()&&data.pending?.decision?.value!=='stop';
      const choices=readOnly?[]:item.status==='requested'?[...(mayActivate?[accountButton(item.id,'account-activate','核对已开通')]:[]),accountButton(item.id,'account-cancel','取消申请')]:item.status==='active'?[accountButton(item.id,'account-disable','核对已停用')]:[];
      return {id:item.id,title:`${person?.data.name||'员工记录待核对'} · ${text(item.account_label)}`,meta:`${text(item.permission)} · ${names[item.status]||'待核对'}`,actions:choices,
        history:item.history.map(event=>({title:(actions[event.action]||'状态已更新')+(event.effective_on?' · '+event.effective_on:'')+(event.result_reference?' · 结果编号 '+event.result_reference:''),meta:`${event.note||'未填写说明'} · ${text(event.actor)} · ${time(event.at)}`}))};
    });
    return {lead:`${used} / ${data.seat_limit} 个账号待办理或正在使用。这里不保存密码；开通、停用须对照服务商实际结果由你确认。`,canRequest,items};
  }
  function selectedCycle(){
    if(!workflowOrigin)return null;
    const d=row.data;
    return d.pending?.id===workflowOrigin.cycle_id?{number:d.period_no,valid_from:d.valid_from,valid_until:d.valid_until,fee:d.fee,renewal:d.pending}:d.periods.find(period=>period.renewal.id===workflowOrigin.cycle_id);
  }
  function cycleSummary(period){
    const p=period.renewal;
    return {title:`第 ${text(period.number)} 轮（本流程所选周期）`,rows:rows([['该轮原期限',period.valid_from+' 至 '+period.valid_until],['该轮原周期费用',period.fee+' 元'],['办理状态',p.status==='closed'?'该轮已办结':pendingLabel[p.status]||'待核对'],['本人决定',p.decision?.value==='renew'?'续办':p.decision?.value==='stop'?'停用':'尚未决定'],['决定原因',p.decision?.reason||'尚未登记'],['实际结果编号',p.result?.result_reference||'尚未登记'],...(p.result?.action==='renewed'?[['续办后期限',p.result.new_from+' 至 '+p.result.new_until],['续办后周期费用',p.result.fee+' 元']]:p.result?.action==='stopped'?[['实际停用日期',p.result.stopped_on]]:[])])};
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
      const action=readOnly||d.status==='stopped'?null:!p?(d.pending_subscription_change&&d.category==='subscription'?null:button('start','开始本轮续办或停用','primary')):
        p.status==='preparing'?button('materials','核对准备材料','primary'):
        p.status==='ready'?button('decision','本人决定续办或停用','primary'):
        p.decision?.value==='renew'?button('renewed','登记实际续办结果','primary'):button('stopped','登记实际停用结果','primary');
      const selectedPhase=selected?'第 '+selected.number+' 轮 · '+(selected.renewal.status==='closed'?'该轮已办结':pendingLabel[selected.renewal.status]||'待核对'):phase(d);
      // The billing card fills in after the record is on screen; the page waits on this promise.
      let settle;const load=new Promise(resolve=>{settle=resolve;});
      show(d.title,'renewal-detail',{
        phase:selectedPhase,title:text(d.title),cycle:selected?cycleSummary(selected):null,readOnly,
        rows:rows([['类别',categories[d.category]||'事项'],['事项编号',d.code],['服务方',d.provider],['内部负责人',d.owner],['台账当前期限',d.valid_from+' 至 '+d.valid_until],['提前提醒',d.lead_days+' 天'],['台账当前周期费用',d.fee+' 元'],...(d.category==='subscription'?[['订阅套餐',d.plan],['可用账号数量',d.seat_limit]]:[]),['台账当前周期',d.period_no],['台账说明',d.note]]),
        current:p&&!readOnly?{title:`第 ${text(d.period_no)} 轮办理`,rows:rows([['当前步骤',phase(d)],['准备材料',p.materials.length+' 件'],['本人决定',p.decision?.value==='renew'?'续办':p.decision?.value==='stop'?'停用':'尚未决定'],['决定原因',p.decision?.reason||'尚未登记']])}:null,
        actions:[...(action?[action]:[]),...(p&&!readOnly?[button('upload','上传材料或结果凭证')]:[]),...(workflowOrigin?[button('workflow-return','返回流程并刷新')]:p?[button('workflow','查看本轮核对流程','',p.id)]:[]),button('list','返回列表')],
        changes:subscriptionChangesSection(d,readOnly),
        billing:d.category==='subscription'?{owner:row.id,load}:null,
        accounts:accountSection(d,readOnly),
        originals:files(readOnly?[...selected.renewal.materials,...selected.renewal.result.evidence_ids]:null),
        periods:d.periods.map(item=>({id:item.renewal.id,text:`第 ${text(item.number)} 轮：${text(item.valid_from)} 至 ${text(item.valid_until)} · ${text(item.fee)} 元 · ${item.renewal.decision.value==='renew'?'已续办':'已停用'} · ${text(item.renewal.result.result_reference)}`})),
        history:history()});
      const billing=SubscriptionBillingUI.attach(row,readOnly,selected?.number||null);
      settle(billing);await billing;
    }catch(error){notice(error.message,true);}
  }
  function subscriptionChangesSection(data,readOnly){
    if(data.category!=='subscription'||readOnly)return null;
    const pending=data.pending_subscription_change,changes=data.subscription_changes||[];
    const terms=(title,value)=>({title,rows:rows([['套餐',value.plan],['可用账号',value.seat_limit+' 个'],['本期总费用',value.fee+' 元']])});
    const compare=item=>({before:terms('变更前约定',item.before),after:terms(item.status==='applied'?'已登记的新约定':'拟变更约定',item.proposed)});
    return {
      lead:'只登记人工核准与服务商实际结果，不自动改套餐、扣费或退款；本期总费用不是本次追加付款。',
      idle:'当前没有在办变更。仅提出或核准不会修改套餐；需要对照服务商实际结果再登记。',
      pending:pending?{status:pending.status==='approved'?'已核准，等待服务商实际结果':'已提出，等待本人核准',...compare(pending),effective:'拟生效日：'+text(pending.proposed.effective_on),
        approval:pending.approval?'本人核准依据：'+text(pending.approval.approval_reference)+' · '+text(pending.approval.note):null}:null,
      actions:pending?[button('upload','上传变更原件'),pending.status==='proposed'?button('subscription-approve','核准这次变更','primary'):button('subscription-result','登记实际变更结果','primary'),button('subscription-withdraw','撤回未生效变更')]:
        !data.pending&&data.status==='active'?[button('subscription-propose','提出套餐或席位变更')]:[],
      history:changes.map(item=>({title:item.status==='applied'?'已登记实际生效':'已撤回，原约定保留',...compare(item),result:text(item.result?.result_reference||item.withdrawal?.note||'请核对历史依据'),meta:text((item.result||item.withdrawal).actor)+' · '+time((item.result||item.withdrawal).at)})),
    };
  }
  async function exportSubscriptionChanges(){
    const owner=row.id,value=await api('/api/admin/renewals/'+encodeURIComponent(owner)+'/subscription-changes/export');
    const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json;charset=utf-8'}));
    const anchor=document.createElement('a');anchor.href=url;anchor.download='subscription-changes-'+owner+'.json';anchor.click();URL.revokeObjectURL(url);
    notice('变更记录与直接引用的凭据已下载，请交给有权查看的人。');
  }
  function form(action,accountId=''){
    const d=row.data,p=d.pending;let parts=[];
    if(workflowOrigin&&p?.id!==workflowOrigin.cycle_id)throw new Error('本流程所选周期已结束，不能从旧周期操作当前新一轮。请返回列表另行办理。');
    const say=value=>({kind:'text',text:value}),fields=(...list)=>({kind:'fields',fields:list}),words1000=(label,name='note')=>({kind:'note',label,name,maxLength:1000}),words500=label=>({kind:'note',label,name:'note',maxLength:500});
    const money={min:'0',step:'0.01'};
    if(action==='account-request'){
      const people=state.records.people.filter(person=>['onboarding','active'].includes(person.data.status));
      parts=[say('只登记员工账号标识和权限，不填密码、验证码或访问令牌。实际开通后，还要返回确认结果。'),{kind:'select',label:'员工',name:'employee_id',required:true,options:[['','请选择员工'],...people.map(person=>[person.id,`${text(person.data.name)} · ${text(person.data.code)} · ${person.data.status==='active'?'在职':'入职办理中'}`])]},fields(field('账号标识（非密码）','account_label','','text',words(160))),fields(field('使用权限','permission','','text',words(80))),words1000('申请说明')];
    }
    if(action==='account-activate'||action==='account-disable')parts=[say((action==='account-activate'?'请先到服务商平台实际开通，核对员工和权限，再登记结果。':'请先在服务商平台实际停用，核对无法继续访问，再登记结果。')+'这里不会自动操作外部平台。'),fields(field(action==='account-activate'?'实际开通日期':'实际停用日期','effective_on',today(),'date',{max:today()})),fields(field('办理结果编号','result_reference','','text',words(160))),words1000('结果核对说明')];
    if(action==='account-cancel')parts=[say('此账号尚未确认开通，只能取消申请；已开通的账号必须登记实际停用结果。'),words500('取消原因')];
    if(action==='start')parts=[say('开始本轮到期核对后，请上传准备材料并确认。'),words500('开始办理说明')];
    if(action==='upload')parts=[say('上传续期准备材料或实际续办、停用结果凭证。每件不超过 8 MB。'),{kind:'file'},words1000('原件用途','reason')];
    if(action==='materials')parts=[say('逐件对照本轮开始后上传的材料。仅填写说明不能代替原件。'),picks([],p.started_at),words1000('材料核对说明')];
    if(action==='decision')parts=[say('续办或停用由你决定。决定后还需上传并登记实际结果，才会关闭本轮任务。'),{kind:'select',label:'办理决定',name:'decision',options:[['renew','续办'],['stop','停用']]},words1000('决定原因','reason')];
    if(action==='renewed')parts=[say('上传本人决定后取得的新期限凭证，记录实际生效时间与费用。不能复用准备材料或旧周期凭证，即使改名重新上传也不可以。'),fields(field('新期限开始','new_from','','date'),field('新期限结束','new_until','','date'),field('新周期费用（元）','fee',d.fee,'number',money),field('结果凭证编号','result_reference','','text',words(160))),picks(p.materials,p.decision.at,true),words1000('实际续办结果说明')];
    if(action==='stopped')parts=[say('确认服务已在线下停用，并上传本人决定后取得的独立结果凭证。办公订阅如有员工账号，请先逐个核对停用或取消；准备材料或旧结果的改名副本不能冒充新结果。'),fields(field('实际停用日期','stopped_on',today(),'date',{max:today()}),field('停用结果编号','result_reference','','text',words(160))),picks(p.materials,p.decision.at,true),words1000('实际停用结果说明')];
    const names={start:'开始续期核对',upload:'上传续期原件',materials:'核对准备材料',decision:'确认续办或停用',renewed:'登记续办结果',stopped:'登记停用结果','account-request':'登记员工账号','account-activate':'核对账号已开通','account-disable':'核对账号已停用','account-cancel':'取消账号申请'};
    const changing=d.pending_subscription_change;
    if(action==='subscription-propose')parts=[say('填写服务商报价中的新约定。本期总费用是变更后的整个当前周期费用，不是本次扣费或退款；期限仍保持不变。'),fields(field('变更后套餐','plan',d.plan,'text',words(80)),field('变更后可用账号','seat_limit',d.seat_limit,'number',{min:'1',max:'1000'}),field('变更后本期总费用（元）','fee',d.fee,'number',money),field('拟实际生效日','effective_on',today(),'date',{min:d.valid_from,max:d.valid_until})),words1000('变更原因')];
    if(action==='subscription-approve')parts=[say('对照本次变更开始后上传的报价或约定。核准只记录你的决定，不代表服务商已实际变更。'),picks(changing.started.originals_before||[]),fields(field('本人核准依据','approval_reference','','text',words(160))),words1000('核对说明')];
    if(action==='subscription-result')parts=[say('先到服务商平台核对实际套餐、席位与本期总费用，再选择核准后新取得的独立结果凭证。若与核准内容不同，请撤回后重新提出。'),fields(field('实际生效日','effective_on',changing.proposed.effective_on,'date',{max:today()})),fields(field('服务商结果编号','result_reference','','text',words(160))),picks(changing.approval.originals_before||changing.approval.evidence_ids,'',true),words1000('实际结果核对说明')];
    if(action==='subscription-withdraw')parts=[say('仅撤回尚未登记实际生效的变更，当前套餐和账号保留，已提出和核准的历史不会删除。'),words1000('撤回原因')];
    if(action==='upload'&&changing){parts=[say('选择本次套餐变更的报价或独立实际结果凭证；这里不会把上传当作核准或生效。'),{kind:'file'},words1000('原件用途','reason')];names.upload='上传订阅变更原件';}
    Object.assign(names,{'subscription-propose':'提出套餐或席位变更','subscription-approve':'核准这次套餐变更','subscription-result':'登记服务商实际变更结果','subscription-withdraw':'撤回未生效变更'});
    contexts['renew-command']=action.startsWith('subscription-')||(action==='upload'&&changing)?{id:row.id,version:row.version,changeId:changing?.id||null}:null;
    show(names[action],'renewal-command',{action,account:accountId,record:row.id,parts});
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
    if(form.id==='renew-command')form._subscriptionOwner ||= contexts[form.id];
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
  return {list,open};
})();
