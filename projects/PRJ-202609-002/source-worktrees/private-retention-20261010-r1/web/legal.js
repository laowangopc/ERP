'use strict';
const LegalUI=(()=>{
  const s={row:null,originals:[],generation:0,workflow:null,financial:{},renewal:{},parents:[],execution:null,proposal:null,renewalProposal:null,riskReview:null,revisionDiff:null,summary:null,relatedContracts:null,documentVersions:null};
  const kinds={delivery:'交付',milestone:'里程碑',payable:'应付',receivable:'应收',renewal:'续约安排',other:'其他义务'};
  const states={pending:'待办理',completed:'已完成',waived:'已登记解除'};
  const actions={plan:'建立履约清单',add:'新增履约事项',amend:'登记约定变更',complete:'登记本项完成',waive:'登记本项解除',not_renew:'登记不续约结果',reopen:'重开本项',reschedule:'调整本项提醒',upload:'上传履约依据',close:'核对并办结合同',archive:'确认归档',reopen_contract:'重开合同',back:'返回履约清单',financial_link:'确认关联财务分期',financial_unlink:'解除本项财务关联',execution_sign:'登记线下签署结果',execution_revoke:'撤回签署结果',renewal_link:'关联已签署的新合同',renewal_unlink:'解除续约关联'};
  const names={confirmed:'核对约定',added:'新增事项',amended:'约定变更',contract_reopened:'合同重开',...actions};
  // React pages (frontend/src/pages/Legal.tsx) lay the data out; this module keeps every read,
  // text, decision and write. Dialog pages are dropped when the dialog closes.
  const react=()=>typeof window==='undefined'?undefined:window.ErpReact;
  const pages=['legal-record','legal-source','legal-document-form','legal-command','legal-preview'];
  function mount(page,host,props){if(!host)return false;if(!react()?.has(page)){host.innerHTML='<p role="status">页面资源未能加载，请刷新后重试。</p>';return false;}react().mount(page,host,props);return true;}
  function show(heading,page,props){openDialog(heading,'');mount(page,$('#dialog-body'),props);}
  document.addEventListener('close',event=>{if(event.target?.id==='detail'&&!event.target.open)pages.forEach(page=>react()?.unmount(page));},true);
  const b=(action,id='')=>({label:actions[action],action,id});
  const base=()=>'/api/legal/records/'+s.row.id;
  const when=value=>new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'});
  const terms=t=>[['事项类型',kinds[t.kind]??''],['责任人',t.responsible],['约定日期',t.due],...(t.amount?[['约定金额',t.amount+' 元']]:[]),['条款或原文位置',t.source_reference]];
  const refs=ids=>(ids||[]).map(id=>{const o=s.originals.find(x=>x.id===id);return o&&!o.error?{label:o.filename,href:`${base()}/originals/${encodeURIComponent(id)}`}:{label:'依据需要核对'};});
  const history=entries=>(entries||[]).map(h=>({title:names[h.action]||'记录已更新',note:h.note||'',meta:`${h.actor} · ${when(h.at)}`,...(h.before?{before:terms(h.before),after:terms(h.after)}:{}),previous:h.previous_result||'',refs:refs(h.evidence)}));
  function currentBaseSnapshot(){
    const parent=s.relatedContracts?.base_contract,reference=parent?.current_snapshot;
    return parent&&parent.reviewable!==false&&reference&&reference.id===parent.id&&parent.id===s.row?.data.base_contract_id&&Number.isInteger(reference.version)&&reference.version>=1&&typeof reference.source_sha256==='string'&&/^[a-f0-9]{64}$/i.test(reference.source_sha256)?reference:null;
  }
  function relatedContractsCard(){
    const relations=s.relatedContracts;
    if(!relations||relations.unavailable)return {unavailable:true};
    const parent=relations.base_contract,children=Array.isArray(relations.supplements)?relations.supplements:[],rawHistory=Array.isArray(relations.history)?relations.history:[];
    const historyIssue=relations.history_valid===false||(relations.history!==undefined&&!Array.isArray(relations.history))||rawHistory.some(entry=>!entry||typeof entry!=='object'||Array.isArray(entry));
    const entries=historyIssue?[]:rawHistory;
    const canReview=parent&&['draft','active'].includes(s.row.data.status)&&currentBaseSnapshot();
    const canAdd=['active','completed','archived','superseded'].includes(s.row.data.status);
    return {
      parent:parent?{id:parent.id,title:parent.title||'原合同',current:Boolean(parent.current),review:canReview?s.row.id:null,reviewFields:s.row.data.status==='draft'?s.row.id:null}:null,
      children:children.map(child=>({id:child.id,title:child.title||'补充协议',status:statuses[child.status]||'待核对',current:Boolean(child.association_current)})),
      addFor:canAdd?s.row.id:null,historyIssue,
      entries:entries.map(entry=>({note:entry.note||'关联核对记录',meta:`${entry.by||'处理人待核对'} · ${when(entry.at)}`,before:entry.before?.fields?.title||'资料待核对',after:entry.after?.fields?.title||'资料待核对'})),
    };
  }
  function obligationSummaryCard(v){
    if(!v||v.available===false)return null;
    const d=v.due_buckets||{},st=v.status_counts||{},a=v.amounts||{};
    return [['事项总数',v.obligation_count??0],['待办理',st.pending??0],['已完成',st.completed??0],['已登记解除',st.waived??0],['逾期',d.overdue??0],['7日内到期',d.due_within_7_days??0],['30日内到期',d.due_within_30_days??0],['登记问题',v.problem_count??0],['应付约定金额',a.payable+' 元'],['应收约定金额',a.receivable+' 元']];
  }
  function financialCard(i){
    const c=s.financial[i.id];if(!c||i.status==='waived')return null;
    return {aria:i.terms.title+'的实际收付款',rows:c.amount?[['约定金额',i.terms.amount+' 元'],['净结算',c.net+' 元'],['未结金额',c.remaining+' 元']]:null,problems:c.problems||[],opens:[...new Set((i.financial_binding?.terms||[]).map(t=>t.obligation_id))]};
  }
  function renewalCard(i,editable){
    if(i.terms.kind!=='renewal')return null;
    const c=s.renewal[i.id]||{},bound=i.renewal_binding,stale=i.status==='completed'&&(!c.current||i.result?.renewal_check?.fingerprint!==c.fingerprint);
    return {aria:i.terms.title+'的续约结果',bound:bound?{label:`已关联：${c.title||'原关联新合同'} ${c.signed_on?'· 签署日期 '+c.signed_on:''}`,id:bound.successor_id}:null,problems:c.problems||[],stale,buttons:editable&&i.status==='pending'?[b(bound?'renewal_unlink':'renewal_link',i.id)]:[]};
  }
  const documentActions={finalize:'确认此稿定稿',confirm_signed:'核对已签文件',withdraw_final:'撤回当前定稿',source:'查看完整合同正文'};
  const documentButton=action=>({label:documentActions[action],docAction:action,record:s.row.id});
  function documentCard(){
    const value=s.documentVersions;
    if(!value||value.unavailable)return {unavailable:true};
    const final=value.finalization||{},signed=value.signed||{},proposal=value.proposal||{},entries=Array.isArray(value.history)?value.history:[];
    const labels={draft:'先核对合同信息',reviewed:'待本人定稿',finalized:'当前文稿已定稿',signed:'已核对当前签署文件',needs_review:'文稿或签署文件需重核'};
    const stages=[['核对内容与修订',s.row.data.status!=='draft','对照完整正文，处理每处变更'],['本人定稿',final.current,'明确保存当前认可的文稿'],['核对已签文件',signed.current,'对照双方实际签署的原件']];
    const next=stages.findIndex(stage=>!stage[1]);
    const problems=[...new Set([...(proposal.problems||[]),...(final.problems||[]),...(signed.problems||[])])];
    const historyNames={finalize:'本人确认定稿',confirm_signed:'核对签署文件',withdraw_final:'撤回定稿'};
    const displayTime=value=>{const date=new Date(value);return Number.isNaN(date.getTime())?'时间待核对':date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'});};
    return {
      status:s.row.data.status==='superseded'?'已被替代，仅保留历史':labels[value.stage]||'请核对文稿记录',
      stages:stages.map(([label,done,description],index)=>({label,done:Boolean(done),description,current:index===next})),
      problems,
      finalized:final.record?`最近定稿：${final.record.actor} · ${displayTime(final.record.at)}${final.current?'':'（当前不适用，历史保留）'}`:null,
      signed:signed.record?`最近签署文件核对：${signed.record.actor} · ${displayTime(signed.record.at)}${signed.current?'':'（需重新核对，原记录保留）'}`:null,
      buttons:[documentButton('source'),...(value.editable&&proposal.ready&&!final.current?[documentButton('finalize')]:[]),...(value.editable&&final.current&&value.execution?.current&&!signed.current?[documentButton('confirm_signed')]:[]),...(value.editable&&final.record?[documentButton('withdraw_final')]:[])],
      packageHref:value.package_available?`${base()}/document-versions/package`:null,
      nextHint:Boolean(value.editable&&final.current&&!value.execution?.current),
      history:entries.map(entry=>({title:historyNames[entry.action]||'文稿记录',note:entry.note||'',meta:`${entry.actor} · ${displayTime(entry.at)}`})),
    };
  }
  function documentForm(action){
    const value=s.documentVersions;
    if(action==='source'){
      show('完整合同正文','legal-source',{source:s.row.data.source||'',original:s.row.data.source_document?`/api/legal/documents/${encodeURIComponent(s.row.id)}/original`:null});
      return;
    }
    if(!value||value.unavailable||!value.editable){notice('这份文稿当前不能继续办理，请刷新并核对合同状态。',true);return;}
    if(action==='finalize'&&(!value.proposal?.ready||value.finalization?.current)){notice('请先核对完整文稿及修订意见，再确认定稿。',true);return;}
    if(action==='confirm_signed'&&(!value.finalization?.current||!value.execution?.current)){notice('请先确认当前定稿并登记实际签署结果。',true);return;}
    if(action==='withdraw_final'&&!value.finalization?.record){notice('当前没有可撤回的定稿。',true);return;}
    const candidates=Array.isArray(value.signed_candidates)?value.signed_candidates:[];
    show(documentActions[action],'legal-document-form',{action,label:documentActions[action],record:s.row.id,generation:s.generation,source:s.row.data.source||'',candidates:candidates.map(original=>({id:original.id,filename:original.filename,href:`${base()}/originals/${encodeURIComponent(original.id)}`}))});
  }
  function executionCard(editable){
    const check=s.execution||{},record=check.record,list=s.row.data.execution_history||[];
    return {
      label:record?(check.current?'线下签署事实已登记':'签署记录需要重新核对'):'尚未登记签署结果',
      record:record?{rows:[['签署日期',record.signed_on],['签署方式',record.method==='paper'?'纸质签署':'电子方式签署'],['我方签署人',record.our_signer],['对方签署人',record.counterparty_signer]],evidence:refs(record.evidence),seal:record.seal_id||null,problem:check.problems?.length?check.problems[0]+(editable?' 请对照原件核对；有误时先撤回，再重新登记。':''):null}:null,
      buttons:editable?[record?b('execution_revoke'):b('execution_sign')]:[],
      history:list.map(h=>({title:h.action==='sign'?'登记签署结果':'撤回签署结果',meta:`${h.actor} · ${when(h.at)}`,note:h.note||'',signed:h.action==='sign'?h.signed_on??'':null,refs:refs(h.evidence),seal:h.action==='sign'&&h.seal_id?h.seal_id:null})),
    };
  }
  function revisionCard(){
    const editable=['draft','active'].includes(s.row.data.status);
    const diff=s.revisionDiff;
    if(!diff)return null;
    if(!diff.available)return {available:false,reason:diff.reason||'暂时无法查看版本差异，请刷新页面重试。',previous:diff.previous?.id||null};
    const reviewed=diff.reviewed||{};
    const dispositionLabels={accepted:'已核对并接受当前版本',rejected:'已退回修改',deferred:'待专业复核'};
    const comparison=diff.clause_comparison;
    const kind={added:'新增',removed:'删除',changed:'修改'};
    const opinionLabels={accepted:'接受本项变更',rejected:'退回本项修改',deferred:'本项待复核'};
    const opinions=entries=>(entries||[]).map(v=>({title:opinionLabels[v.disposition]||'已记录',note:v.note||'',meta:`${v.by} · ${when(v.at)}`}));
    const location=value=>value?{lines:`原文第 ${value.line_start}—${value.line_end} 行`,excerpt:value.excerpt,truncated:Boolean(value.truncated)}:null;
    const lines=(list,omitted)=>list.length?list.join('\n')+(omitted?`\n…另有 ${omitted} 行未展开`:''):null;
    return {
      available:true,status:reviewed.disposition?dispositionLabels[reviewed.disposition]:'待本人逐项核对',
      stages:`上一版：${diff.previous.stage} · 当前版：${diff.current.stage}。`,previous:diff.previous.id,
      comparison:comparison?{
        progress:`${comparison.reviewed_count||0} / ${comparison.change_count} 处已记录明确意见`,notice:comparison.notice||'',stale:Boolean(comparison.stale),available:Boolean(comparison.available),
        reason:comparison.reason||'暂时无法逐项核对，请打开完整原件人工复核。',
        changes:comparison.available?comparison.changes.map(change=>{const v=change.reviewed||{};return {
          id:change.id,label:change.label,status:v.disposition?opinionLabels[v.disposition]:'本项待核对',
          kind:(kind[change.kind]||(change.kind==='moved'?'移位':'变更'))+(change.moved&&change.kind!=='moved'?' · 位置调整':''),
          previous:location(change.previous),current:location(change.current),
          form:editable?{record:s.row.id,fingerprint:comparison.comparison_fingerprint,value:v.disposition||'',note:v.note||''}:null,
          opinion:!editable&&v.disposition?v.note:null,history:opinions(change.history),
        };}):[],
        older:comparison.prior_reviews?.length?{count:comparison.prior_reviews.length,groups:comparison.prior_reviews.flatMap(old=>Object.values(old.decisions||{}).map(v=>({label:v.label||'原文变更',history:opinions(v.history)})))}:null,
      }:null,
      diff:{count:`显示 ${diff.change_count} 处文字差异${diff.truncated?'；部分内容未展示，请打开原件核对':''}。`,hunks:diff.hunks.map(h=>({kind:kind[h.kind]||'变更',place:`旧版第 ${h.old_start} 行 · 新版第 ${h.new_start} 行`,removed:lines(h.old_lines,h.old_omitted),added:lines(h.new_lines,h.new_omitted)}))},
      historical:Boolean(diff.historical_review),
      last:reviewed.disposition?`上次总体处理：${dispositionLabels[reviewed.disposition]||'已记录'} · ${reviewed.by||''} · ${reviewed.note||''}`:null,
      overall:editable?{record:s.row.id,fingerprint:diff.comparison_fingerprint,value:reviewed.disposition||'',note:reviewed.note||'',allAccepted:Boolean(comparison?.all_accepted)}:null,
    };
  }
  function riskCard(editable){
    const signedReview=Boolean(s.documentVersions?.signed?.record);
    editable=editable&&!signedReview;
    const review=s.riskReview;
    if(!review)return null;
    if(review.unavailable)return {unavailable:true};
    const decisions=Object.fromEntries((review.decisions||[]).map(item=>[item.check_id,item]));
    const decisionLabels={accepted:'已保留线索',rejected:'已驳回线索',deferred:'待专业复核'};
    const model=review.model_status,modelLabels={processing:'处理未完成',ready:'意见待核对',failed:'未取得可核对意见',outdated:'依据已变化',dismissed:'已转人工审阅',unavailable:'记录待核对'};
    return {
      status:review.stale?'审阅依据已更新，需重新核对':review.status==='reviewed'?'已逐项处理':'待本人逐项处理',
      boundary:review.data_boundary||'仅扫描本地正文并引用原文位置。',locked:signedReview,
      model:editable?{
        state:model?`本次状态：${modelLabels[model.state]||'待核对'} · ${model.model||''}`:null,failure:model?.failure||null,
        generate:s.row.data.status==='active'?{record:s.row.id,generation:s.generation,disabled:model?.state==='processing',label:model?'重新生成意见（新增调用）':'生成智能审阅意见'}:null,
        dismiss:model&&model.state!=='dismissed'?{record:s.row.id,generation:s.generation}:null,
      }:null,
      rows:(review.checks||[]).map(item=>{const decision=decisions[item.id],candidate=item.status==='candidate';return {
        id:item.id,label:item.label,status:candidate?(decision?decisionLabels[decision.disposition]||'已记录处理':'待核对'):'未命中',
        evidence:item.evidence?.length?item.evidence.map(e=>`第 ${e.line} 行“${e.quote}”`).join('；'):null,question:item.question,
        note:candidate&&decision&&!editable?decision.note:null,edit:candidate&&editable?{value:decision?.disposition||'',note:decision?.note||''}:null,
      };}),
      form:editable?{record:s.row.id,generation:s.generation,note:review.reviewed?.note||'',disabled:Boolean(model?model.blocked:review.stale)}:null,
    };
  }
  function signingStale(i){
    if(i.status==='pending'||!s.row.data.execution_history?.length)return false;
    const check=s.execution,record=i.result?.execution_check;
    return !check?.current||!record||record.fingerprint!==check.fingerprint||record.event!==(check.record?.event_id||check.record?.at);
  }
  function card(i,editable){
    const c=s.financial[i.id],financialStale=i.status==='completed'&&c&&(!c.settled_current||i.result?.financial_check?.fingerprint!==c.fingerprint),signatureStale=signingStale(i);
    return {
      id:i.id,title:i.terms.title,status:signatureStale||financialStale?'原办理结果需重新核对':i.terms.kind==='renewal'&&i.status==='waived'?'已登记不续约':states[i.status]||'待核对',
      terms:terms(i.terms),reminder:`提醒日期 ${i.reminder_due||i.terms.due}${i.reminder_due?'（约定日期不变）':' · 提前 '+i.terms.notice_days+' 天提醒'}`,signatureStale,
      financial:financialCard(i),renewal:renewalCard(i,editable),
      result:i.result?{line:`${i.result.occurred_on} · ${i.result.actor}：${i.result.note}`,refs:refs(i.result.evidence)}:null,
      buttons:editable?(i.status==='pending'?[...(c?[b(i.financial_binding?'financial_unlink':'financial_link',i.id)]:[]),b('complete',i.id),b(i.terms.kind==='renewal'?'not_renew':'waive',i.id),b('amend',i.id),b('reschedule',i.id)]:[b('reopen',i.id)]):[],
      history:history(i.history),
    };
  }
  async function open(id,workflow=null){
    const generation=++s.generation,[result,execution,parents,riskReview,revisionDiff,obligationSummary,relatedContracts,documentVersions]=await Promise.all([api('/api/legal/records/'+id+'/milestones'),api('/api/legal/records/'+id+'/execution'),api('/api/legal/records/'+id+'/renewal-parents'),api('/api/legal/records/'+id+'/risk-review').catch(()=>({unavailable:true})),api('/api/legal/records/'+id+'/revision-diff').catch(()=>({unavailable:true})),api('/api/legal/records/'+id+'/milestones/summary').catch(()=>({available:false})),api('/api/legal/records/'+id+'/related-contracts').catch(()=>({unavailable:true})),api('/api/legal/records/'+id+'/document-versions').catch(()=>({unavailable:true}))]);if(generation!==s.generation)return;
    s.row=result.record;s.originals=result.originals;s.workflow=workflow;s.financial=result.financial_checks||{};s.renewal=result.renewal_checks||{};s.parents=parents.items||[];s.execution=execution;s.riskReview=riskReview;s.revisionDiff=revisionDiff;s.summary=obligationSummary;s.relatedContracts=relatedContracts;s.documentVersions=documentVersions;s.proposal=null;s.renewalProposal=null;const d=s.row.data,editable=d.status==='active',items=d.obligations||[];
    const controls=editable?[...(items.length?[b('add'),b('close')]:[b('plan')]),b('upload')]:[];
    const ended=items.length&&['completed','archived'].includes(d.status);
    show(title(s.row)+' · 履约清单','legal-record',{
      eyebrow:`${statuses[d.status]??''} · ${d.fields?.party||'待核对'}`,
      heading:items.length?`${items.filter(i=>i.status!=='pending').length} / ${items.length} 项已登记结果`:'尚未拆分履约事项',
      summary:obligationSummaryCard(obligationSummary),
      actions:[...controls,...(d.status==='completed'&&!result.problems.length?[b('archive')]:[]),...(ended?[b('reopen_contract')]:[])],
      archive:ended?{problem:result.problems.length>0,href:`${base()}/archive-package`}:null,
      problems:result.problems,
      related:relatedContractsCard(),revision:revisionCard(),risk:riskCard(editable),
      parents:s.parents.map(p=>({id:p.id,label:`${p.title} · ${p.item_title}${p.current?'':' · 关联需要重新核对'}`})),
      document:documentCard(),execution:executionCard(editable),
      milestones:items.map(i=>card(i,editable)),
      source:d.source||'',obligationHistory:history(d.obligation_history),
      sourceDocument:d.source_document?{href:`/api/legal/documents/${encodeURIComponent(s.row.id)}/original`,filename:d.source_document.filename}:null,
      originals:s.originals.map(o=>o.error?{error:o.error}:{href:`${base()}/originals/${encodeURIComponent(o.id)}`,filename:o.filename,reason:o.reason}),
      workflowReturn:Boolean(s.workflow),
    });
  }
  const blank=()=>({title:'',kind:'delivery',responsible:'',due:'',notice_days:7,amount:'',source_reference:''});
  const editorTerms=t=>({...blank(),...t,notice_days:t.notice_days??7,amount:t.amount||'',title:t.title||'',responsible:t.responsible||'',due:t.due||'',source_reference:t.source_reference||''});
  function evidence(){return s.originals.filter(o=>!o.error).map((o,n)=>({id:o.id,label:`第 ${n+1} 件 · ${o.filename}`,meta:`${o.reason} · ${when(o.at)}`,href:`${base()}/originals/${encodeURIComponent(o.id)}`}));}
  const linking=content=>['renewal','financial'].includes(content.kind);
  const command=(action,item,content,label=actions[action])=>({action,item:item||'',label,noteLabel:action==='upload'?'上传说明':linking(content)?'关联说明':'办理说明或原因',noteMax:linking(content)||['close','archive','reopen_contract','renewal_unlink','financial_unlink'].includes(action)?500:1000,confirm:action!=='upload',content});
  async function financialForm(id){
    const reply=await api(base()+'/obligations/'+id+'/financial-options');
    s.options=reply.items;s.proposal=null;
    show('选择合同对应的财务分期','legal-preview',{kind:'financial',item:id,notice:reply.notice||null,canSubmit:reply.items.some(v=>!v.problems.length),options:reply.items.map((v,n)=>({value:String(n),label:`${v.title} · ${v.term.title}`,meta:`${v.code} · 到期 ${v.term.due} · 应结 ${v.term.amount} 元 · 净结算 ${v.term.net} 元`,problems:v.problems,disabled:v.problems.length>0}))});
  }
  async function renewalForm(id){
    const reply=await api(base()+'/obligations/'+id+'/renewal-options');
    s.renewalProposal=null;
    show('选择已签署的新合同','legal-preview',{kind:'renewal',item:id,notice:reply.notice||null,canSubmit:reply.items.some(v=>!v.problems.length),options:reply.items.map(v=>({value:v.id,label:v.title+(v.signed_on?' · 签署于 '+v.signed_on:''),meta:'',problems:v.problems,disabled:v.problems.length>0}))});
  }
  async function form(action,id){
    const item=(s.row.data.obligations||[]).find(i=>i.id===id);let content;
    if(action==='upload')content={kind:'upload'};
    else if(action==='execution_sign'){
      const options=await api('/api/admin/seals/options?contract_id='+encodeURIComponent(s.row.id));
      content={kind:'sign',today:today(),record:s.row.id,seals:options.items.map(o=>({id:o.id,label:`${o.title} · ${o.code}${o.current?' · 已核对':' · 需重新核对'}`,current:Boolean(o.current)})),evidence:evidence()};
    }
    else if(action==='execution_revoke')content={kind:'evidence',text:'撤回后，原签署记录和附件仍保留在历史中；需要重新登记才能显示新的已核对结果。',evidence:evidence()};
    else if(action==='renewal_unlink')content={kind:'evidence',text:'只解除本项与新合同的关联；新合同、签署原件和旧关联记录都不会删除。',evidence:evidence()};
    else if(['plan','add','amend'].includes(action))content={kind:'editors',plan:action==='plan',terms:editorTerms(item?.terms||{title:action==='plan'?s.row.data.fields.obligation:'',due:s.row.data.fields.due}),kinds:Object.entries(kinds),evidence:evidence()};
    else if(['complete','waive','not_renew'].includes(action))content={kind:'result',title:item.terms.title,note:action==='waive'?'只登记已取得核准和依据的解除结果，不由系统认定义务消灭。':action==='not_renew'?'请核对不续约决定及通知依据；只记录人工核准的结果。':item.terms.kind==='renewal'?'登记续约完成前，须关联已签署的新合同。':'仅登记已经发生的结果，计划付款不能记为实际完成。',today:today(),evidence:evidence()};
    else if(action==='financial_unlink')content={kind:'evidence',text:'只解除与本项履约的关联，不删除往来、实际资金或旧办理记录。重新关联后还须核对金额。',evidence:evidence()};
    else if(action==='reschedule')content={kind:'reschedule',due:item.reminder_due||item.terms.due};
    else content={kind:'plain',text:action==='reopen'||action==='reopen_contract'?'原结果和附件继续保留，重开后重新办理。':'请核对每项结果及原件；未办结事项会阻止保存。'};
    show(actions[action],'legal-command',command(action,id,content));
  }
  function readItem(el){const v=Object.fromEntries([...el.querySelectorAll('input,select,textarea')].map(e=>[e.name,e.value]));v.notice_days=Number(v.notice_days);v.amount=v.amount||null;if(['payable','receivable'].includes(v.kind)!==Boolean(v.amount))throw new Error('收付款事项请填写人民币金额，其他事项请留空金额。');return v;}
  document.addEventListener('click',async event=>{
    const btn=event.target.closest('[data-legal-action],[data-legal-open],[data-legal-finance-open],[data-legal-new-supplement],[data-legal-review-fields],[data-legal-doc-action]');if(!btn)return;btn.disabled=true;
    try{if(btn.hasAttribute('data-legal-doc-action')){if(btn.dataset.record!==s.row?.id)throw new Error('合同已切换，请重新打开对应文稿。');documentForm(btn.dataset.legalDocAction);}
      else if(btn.hasAttribute('data-legal-open'))await open(btn.dataset.legalOpen);
      else if(btn.hasAttribute('data-legal-new-supplement')){if(btn.dataset.legalNewSupplement!==s.row?.id||!['active','completed','archived','superseded'].includes(s.row.data.status))throw new Error('请重新打开已确认的原合同，再登记补充协议。');newForm('legal',s.row,'supplement');}
      else if(btn.hasAttribute('data-legal-review-fields')){if(btn.dataset.legalReviewFields!==s.row?.id||s.row.data.status!=='draft')throw new Error('请重新打开待核对的补充协议。');const id=s.row.id,generation=s.generation;await refresh();if(s.row?.id===id&&s.generation===generation)showDetail('legal',id);}
      else if(btn.dataset.legalAction==='return_workflow'){const origin=s.workflow;await WorkflowUI.openFromReminder(origin.domain,origin.id);}
      else if(btn.hasAttribute('data-legal-finance-open'))await ObligationUI.openFromReminder(btn.dataset.legalFinanceOpen,false,{id:s.row.id,workflow:s.workflow});
      else if(btn.dataset.legalAction==='financial_link')await financialForm(btn.dataset.id);
      else if(btn.dataset.legalAction==='renewal_link')await renewalForm(btn.dataset.id);
      else if(btn.dataset.legalAction==='back')await open(s.row.id,s.workflow);else await form(btn.dataset.legalAction,btn.dataset.id);
    }catch(error){notice(error.message,true);}finally{if(btn.isConnected)btn.disabled=false;}
  });
  document.addEventListener('submit',async event=>{
    if(['legal-semantic-review','legal-semantic-dismiss'].includes(event.target.id)){
      event.preventDefault();const f=event.target,btn=event.submitter;if(btn)btn.disabled=true;
      try{
        if(f.dataset.record!==s.row?.id||Number(f.dataset.generation)!==s.generation){notice('合同已切换，请重新打开当前版本核对。',true);return;}
        const generate=f.id==='legal-semantic-review',payload={version:s.row.version};
        if(generate){
          if(!f.querySelector('[name="allow_cloud"]')?.checked){notice('请明确允许本次合同文本发送至硅基流动。',true);return;}
          Object.assign(payload,{source_sha256:s.row.data.source_sha256,allow_cloud:true});
        }else{
          const note=f.elements.note.value.trim();
          if(!f.querySelector('[name="confirmed"]')?.checked||note.length<2||note.length>500){notice('请确认本次人工接管，并填写2至500字的原因。',true);return;}
          Object.assign(payload,{confirmed:true,note});
        }
        const id=s.row.id,generation=s.generation,workflow=s.workflow,signature=JSON.stringify(payload);
        if(f._payload!==signature){f._payload=signature;f._key=crypto.randomUUID();}
        const saved=await api('/api/legal/records/'+encodeURIComponent(id)+'/semantic-review'+(generate?'':'/dismiss'),{...payload,key:f._key});
        if(s.row?.id===id&&s.generation===generation){
          await refresh();
          if(s.row?.id===id&&s.generation===generation){
            await open(id,workflow);
            notice(generate?(saved.data?.semantic_review?.state==='ready'?'模型意见已保存为待核对资料，请逐项记录人工处理。':'本次请求记录已保存，请核对结果或转为人工审阅。'):'人工接管原因已保存，请继续逐项核对条款。');
          }
        }
      }catch(error){notice('审阅请求未能完成，请刷新后核对已保存的请求记录；不要直接重复发起新调用。',true);}finally{if(btn?.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.id==='legal-document-command'){
      event.preventDefault();const f=event.target,btn=event.submitter;if(btn)btn.disabled=true;
      try{
        const value=s.documentVersions,action=f.dataset.action;
        if(f.dataset.record!==s.row?.id||Number(f.dataset.generation)!==s.generation){notice('合同已切换或刷新，请重新打开当前文稿核对。',true);return;}
        if(!value?.editable||value.unavailable||!['finalize','confirm_signed','withdraw_final'].includes(action)){notice('此稿当前不能继续办理，请刷新后核对合同状态。',true);return;}
        if(!f.querySelector('[name="confirmed"]')?.checked){notice('请先确认已对照原件核对本次操作。',true);return;}
        const note=f.elements.note.value.trim();if(note.length<2||note.length>500){notice('请填写2至500字的核对说明。',true);return;}
        const payload={version:s.row.version,confirmed:true,note};
        if(action==='finalize'){
          if(!value.proposal?.ready||!f.querySelector('[name="full_document_checked"]')?.checked){notice('请先对照完整文稿和当前修订意见核对，再确认定稿。',true);return;}
          Object.assign(payload,{full_document_checked:true,source_sha256:value.proposal.source_sha256,review_fingerprint:value.proposal.review_fingerprint});
        }else if(action==='confirm_signed'){
          const refs=[...f.querySelectorAll('[name="signed_originals"]:checked')].map(input=>input.value),allowed=new Set((value.signed_candidates||[]).map(item=>item.id));
          if(!value.finalization?.current||!value.execution?.current||!refs.length||new Set(refs).size!==refs.length||refs.some(id=>!allowed.has(id))||!f.querySelector('[name="pages_checked"]')?.checked){notice('请先确认定稿和签署登记，选择本次签署原件，并逐页核对。',true);return;}
          Object.assign(payload,{pages_checked:true,finalization_id:value.finalization.record.id,signing_event_id:value.execution.record.event_id||value.execution.record.at,signed_originals:refs});
        }else if(!value.finalization?.record){notice('当前没有可撤回的定稿，请刷新核对。',true);return;}
        const id=s.row.id,generation=s.generation,workflow=s.workflow,signature=JSON.stringify(payload);
        if(f._payload!==signature){f._key=crypto.randomUUID();f._payload=signature;}
        await api('/api/legal/records/'+encodeURIComponent(id)+'/document-versions/'+({finalize:'finalize',confirm_signed:'confirm-signed',withdraw_final:'withdraw-final'}[action]),{...payload,key:f._key});
        if(s.row?.id===id&&s.generation===generation){await refresh();if(s.row?.id===id&&s.generation===generation){await open(id,workflow);notice(action==='finalize'?'当前文稿已定稿，实际签署仍需另行办理。':action==='confirm_signed'?'已签文件核对已保存，履约事项请继续逐项办理。':'当前定稿已撤回，签署事实和原件历史仍保留。');}}
      }catch(error){notice('文稿记录未能完成保存，请刷新后核对是否已保存，再继续处理。',true);}finally{if(btn?.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.id==='legal-base-review'){
      event.preventDefault();const f=event.target,btn=event.submitter;if(btn)btn.disabled=true;
      try{
        if(f.dataset.record!==s.row?.id){notice('合同已切换，请重新打开对应协议核对。',true);return;}
        if(!['draft','active'].includes(s.row.data.status)){notice('本协议当前只供查看，请按办理流程核对状态。',true);return;}
        if(!f.querySelector('[name="confirmed"]')?.checked){notice('请先确认已对照原合同与补充协议核对。',true);return;}
        const note=f.elements.note.value.trim(),reference=currentBaseSnapshot();
        if(note.length<2||note.length>500){notice('请填写2至500字的关联核对说明。',true);return;}
        if(!reference){notice('原合同资料需要补齐，请刷新并核对原合同后重试。',true);return;}
        const id=s.row.id,generation=s.generation,workflow=s.workflow;
        const payload={version:s.row.version,base_version:reference.version,base_source_sha256:reference.source_sha256,confirmed:true,note},signature=JSON.stringify(payload);
        if(f._payload!==signature){f._key=crypto.randomUUID();f._payload=signature;}
        await api('/api/legal/records/'+encodeURIComponent(id)+'/base-contract/review',{...payload,key:f._key});
        if(s.row?.id===id&&s.generation===generation){await refresh();if(s.row?.id===id&&s.generation===generation){await open(id,workflow);notice('关联核对已保存，原合同与补充协议各自的办理记录保持。');}}
      }catch(error){notice('关联核对未能完成保存，请刷新后核对是否已保存，再继续处理。',true);}finally{if(btn?.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.classList?.contains('legal-clause-review')||event.target.id==='legal-revision-review'){
      event.preventDefault();const f=event.target,btn=event.submitter,individual=f.classList?.contains('legal-clause-review');if(btn)btn.disabled=true;
      try{
        if(f.dataset.record!==s.row?.id){notice('合同已切换，请刷新后重新打开对应合同核对。',true);return;}
        if(!f.querySelector('[name="confirmed"]')?.checked){notice('请先确认已对照原文核对本次意见。',true);return;}
        const disposition=f.elements.disposition.value,note=f.elements.note.value.trim();
        if(!['accepted','rejected','deferred'].includes(disposition)){notice('请选择本次处理结果。',true);return;}
        if(note.length<2||note.length>500){notice('请填写2至500字的核对说明。',true);return;}
        if(!individual&&disposition==='accepted'&&!s.revisionDiff?.clause_comparison?.all_accepted){notice('请先逐项保存接受意见，再作出总体处理。',true);return;}
        const id=s.row.id,generation=s.generation,workflow=s.workflow;
        const payload={version:s.row.version,confirmed:true,comparison_fingerprint:f.dataset.fingerprint,disposition,note},signature=JSON.stringify(payload);
        if(f._payload!==signature){f._key=crypto.randomUUID();f._payload=signature;}
        const path='/api/legal/records/'+encodeURIComponent(id)+'/revision-diff/'+(individual?'clauses/'+encodeURIComponent(f.dataset.change)+'/review':'review');
        await api(path,{...payload,key:f._key});
        if(s.row?.id===id&&s.generation===generation)await open(id,workflow);
        notice(individual?'本项意见已保存。':'总体处理已保存；签署仍须按实际办理结果登记。');
      }catch(error){notice('意见未能完成保存，请刷新后核对是否已保存，再继续处理。',true);}finally{if(btn?.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.id==='legal-risk-review'){
      event.preventDefault();const f=event.target,btn=event.submitter;btn.disabled=true;
      try{
        if(f.dataset.record!==s.row?.id||Number(f.dataset.generation)!==s.generation)throw new Error('合同已切换或刷新，请重新打开当前版本核对。');
        if(s.riskReview?.unavailable||s.riskReview?.model_status?.blocked)throw new Error('模型意见尚未就绪或依据已变化，请先处理请求记录。');
        if(!f.querySelector('[name="confirmed"]')?.checked)throw new Error('请先确认已逐项核对审阅线索。');
        const riskSection=f.closest('section[aria-label="合同条款审阅"]');
        const selects=[...riskSection.querySelectorAll('select[data-risk-check]')];
        if(selects.length!==s.riskReview.candidate_count)throw new Error('审阅线索已变化，请刷新后重新核对。');
        const decisions=selects.map(select=>({check_id:select.dataset.riskCheck,disposition:select.value,note:riskSection.querySelector(`textarea[data-risk-note="${CSS.escape(select.dataset.riskCheck)}"]`)?.value.trim()||''}));
        if(decisions.some(item=>!item.disposition||item.note.length<2))throw new Error('请为每条待核对线索选择处理结果，并填写处理说明。');
        const id=s.row.id,generation=s.generation,workflow=s.workflow,payload={version:s.row.version,confirmed:true,note:f.elements.note.value,decisions},signature=JSON.stringify(payload);
        if(f._payload!==signature){f._payload=signature;f._key=crypto.randomUUID();}
        await api('/api/legal/records/'+encodeURIComponent(id)+'/risk-review',{...payload,key:f._key});
        if(s.row?.id===id&&s.generation===generation){await open(id,workflow);notice('条款审阅处理已保存；请继续按原件和专业意见核对。');}
      }catch(error){notice(error.message,true);}finally{if(btn.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.id==='legal-renewal-preview'){
      event.preventDefault();const f=event.target,btn=event.submitter;btn.disabled=true;
      try{
        const successor_id=new FormData(f).get('successor_id');
        if(!successor_id)throw new Error('请选择已核对签署结果的新合同。');
        const check=await api(base()+'/obligations/'+f.dataset.item+'/renewal-preview',{successor_id});
        if(check.problems.length)throw new Error(check.problems[0]);
        s.renewalProposal={item:f.dataset.item,successor_id,source_fingerprint:check.fingerprint};
        show('确认续约合同关联','legal-command',command('renewal_link',f.dataset.item,{kind:'renewal',rows:[['新合同',check.title],['对方主体',check.party],['实际签署日期',check.signed_on]],evidence:evidence()},'确认关联新合同'));
      }catch(error){notice(error.message,true);}finally{if(btn.isConnected)btn.disabled=false;}
      return;
    }
    if(event.target.id==='legal-financial-preview'){
      event.preventDefault();const f=event.target,btn=event.submitter;btn.disabled=true;
      try{
        const selected=new FormData(f).getAll('term').map(n=>s.options[Number(n)]),terms=selected.map(v=>({obligation_id:v.obligation_id,term_key:v.term_key}));
        if(!terms.length)throw new Error('请至少选择一个对应分期。');
        const check=await api(base()+'/obligations/'+f.dataset.item+'/financial-preview',{terms});
        if(check.problems.length)throw new Error(check.problems[0]);
        s.proposal={terms,source_fingerprint:check.fingerprint,item:f.dataset.item};
        show('确认合同与财务分期','legal-command',command('financial_link',f.dataset.item,{kind:'financial',rows:[['约定金额',check.amount+' 元'],['实际净结算',check.net+' 元'],['未结金额',check.remaining+' 元']],items:selected.map(v=>`${v.code} · ${v.term.title} · ${v.term.amount} 元 · ${v.term.due}`),evidence:evidence()}));
      }catch(error){notice(error.message,true);}finally{if(btn.isConnected)btn.disabled=false;}
      return;
    }
    const f=event.target;if(f.id!=='legal-command')return;event.preventDefault();const btn=event.submitter;btn.disabled=true;
    const data=new FormData(f),action=f.dataset.action,key=f._key||(f._key=crypto.randomUUID()),common={key,version:s.row.version},note=data.get('note');
    try{
      if(['add','amend','complete','waive','not_renew','financial_link','financial_unlink','renewal_link','renewal_unlink','execution_sign','execution_revoke'].includes(action)&&!data.getAll('evidence').length)throw new Error('请选择至少一件本次依据；没有原件时，请返回履约清单先上传。');
      if(action==='upload'){
        const file=data.get('original');if(!file?.size||file.size>8*1024*1024)throw new Error('请选择不超过 8 MB 的原件。');
        const response=await fetch(base()+'/originals',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,'X-Command-Key':key,'X-Record-Version':String(s.row.version),'X-File-Name':encodeURIComponent(file.name),'X-Change-Reason':encodeURIComponent(note)},body:file});
        const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'&&/[\u4e00-\u9fff]/.test(result.detail)?result.detail:'原件未保存，请核对文件后重试。');
      }else if(action==='plan')await api(base()+'/plan',{...common,confirmed:data.has('confirmed'),reason:note,items:[...f.querySelectorAll('.legal-edit')].map(readItem)});
      else if(['execution_sign','execution_revoke'].includes(action))await api(base()+'/execution/'+(action==='execution_sign'?'sign':'revoke'),{...common,confirmed:data.has('confirmed'),note,evidence:data.getAll('evidence'),...(action==='execution_sign'?{signed_on:data.get('signed_on'),method:data.get('method'),our_signer:data.get('our_signer'),counterparty_signer:data.get('counterparty_signer'),seal_id:data.get('seal_id')||null}:{})});
      else if(['financial_link','financial_unlink'].includes(action)){
        if(action==='financial_link'&&s.proposal?.item!==f.dataset.item)throw new Error('请重新选择并核对财务分期。');
        await api(base()+'/obligations/'+f.dataset.item+'/'+action.replace('_','-'),{...common,confirmed:data.has('confirmed'),note,evidence:data.getAll('evidence'),...(action==='financial_link'?{terms:s.proposal.terms,source_fingerprint:s.proposal.source_fingerprint}:{})});
      }
      else if(['renewal_link','renewal_unlink'].includes(action)){
        if(action==='renewal_link'&&s.renewalProposal?.item!==f.dataset.item)throw new Error('请重新选择并核对新合同。');
        await api(base()+'/obligations/'+f.dataset.item+'/'+action.replace('_','-'),{...common,confirmed:data.has('confirmed'),note,evidence:data.getAll('evidence'),...(action==='renewal_link'?{successor_id:s.renewalProposal.successor_id,source_fingerprint:s.renewalProposal.source_fingerprint}:{})});
      }
      else if(['amend','add'].includes(action))await api(base()+'/obligations'+(action==='amend'?'/'+f.dataset.item+'/amend':''),{...common,confirmed:data.has('confirmed'),reason:note,item:readItem(f.querySelector('.legal-edit')),evidence:data.getAll('evidence')});
      else if(['close','archive','reopen_contract'].includes(action))await api(base()+'/'+({close:'complete',archive:'archive',reopen_contract:'reopen'}[action]),{...common,confirmed:data.has('confirmed'),note});
      else await api(base()+'/obligations/'+f.dataset.item+'/action',{...common,confirmed:data.has('confirmed'),note,action,evidence:data.getAll('evidence'),occurred_on:data.get('occurred_on')||null,reminder_due:data.get('reminder_due')||null,financial_fingerprint:action==='complete'?(s.financial[f.dataset.item]?.fingerprint||null):null,renewal_fingerprint:action==='complete'?(s.renewal[f.dataset.item]?.fingerprint||null):null});
      const id=s.row.id;await refresh();await open(id,s.workflow);notice(action==='upload'?'履约依据已保存。':action==='execution_sign'?'签署结果已登记，请继续核对履约事项。':action==='execution_revoke'?'签署结果已撤回，原记录仍保留。':action==='renewal_link'?'续约合同已关联，请继续核对办理结果。':action==='renewal_unlink'?'续约关联已解除，旧记录仍保留。':'履约记录已保存。');
    }catch(error){notice(error.message,true);}finally{if(btn.isConnected)btn.disabled=false;}
  });
  document.addEventListener('input',event=>{
    const command=event.target.closest('#legal-command,#legal-revision-review');
    if(command)delete command._key;
    if(event.target.closest('section[aria-label="合同条款审阅"]')){
      const riskForm=document.querySelector('#legal-risk-review');if(riskForm)delete riskForm._key;
    }
  });
  async function openFromReminder(id,workflow=null){state.page='legal';await refresh();await open(id,workflow);}
  return {open,openFromReminder};
})();
