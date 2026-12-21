'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const scenario=process.argv[2],handlers={},writes=[],notices=[];
let html='',uuid=0,attempt=0;
const escape=value=>String(value??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const signed=['signed','wrong_original','readonly'].includes(scenario);
const record={id:'current-contract',version:8,data:{status:scenario==='draft'?'draft':scenario==='readonly'?'archived':'active',source:'【测试资料】完整正文 <img src=x onerror=evil()>',source_sha256:'a'.repeat(64),fields:{title:'测试合同',party:'测试对方'},obligations:[],semantic_review:{state:'ready'}}};
const semantic=scenario.startsWith('semantic_'), modelState=scenario==='semantic_processing'?'processing':scenario==='semantic_failed'?'failed':'ready';
const risk={checks:semantic?[{id:'model-synthetic',label:'模型线索 <img src=x>',status:'candidate',evidence:[{line:1,quote:'<img src=x onerror=evil()>'}],question:'请核对 <script>evil()</script>'}]:[],candidate_count:semantic?1:0,stale:scenario==='semantic_ready_stale',status:'pending',data_boundary:'读取已保存意见，不会再次调用。',model_status:semantic?{state:modelState,model:'synthetic/model',blocked:modelState!=='ready',failure:scenario==='semantic_failed'?'本次失败 <img src=x>':null}:null};
const original={id:'signed-original',filename:'实际已签 <img src=x>.txt',owner_id:record.id};
const signing={current:true,record:{event_id:'exact-signing-event',signed_on:'2026-09-14',method:'paper',our_signer:'测试本人',counterparty_signer:'测试对方',evidence:[original.id]}};
const documents={stage:signed?'finalized':scenario==='draft'?'draft':'reviewed',editable:!['draft','readonly'].includes(scenario),proposal:{ready:scenario!=='draft',source_sha256:'a'.repeat(64),review_fingerprint:'b'.repeat(64),problems:[]},finalization:{current:signed,record:signed?{id:'exact-finalization',actor:'测试本人',at:'2026-09-14T01:00:00Z'}:null,problems:[]},signed:{current:scenario==='readonly',record:null,problems:[]},execution:signing,signed_candidates:[original],history:[],package_available:scenario==='readonly'};
if(scenario==='semantic_signed_locked')Object.assign(documents.signed,{current:true,record:{id:'synthetic-signed-match'}});
const legalView=require('./legal_view.js');
const context={window:{ErpReact:legalView.bridge(body=>{html=body;})},console,state:{page:'legal'},refresh:async()=>{},esc:escape,summary:()=>'',title:()=> '测试合同',statuses:{active:'已确认',draft:'草稿',archived:'已归档'},confirmCheck:'<input name="confirmed" type="checkbox">',crypto:{randomUUID:()=>`document-ui-key-${++uuid}`},$:()=>({insertAdjacentHTML(){}}),document:{addEventListener:(name,fn)=>(handlers[name]??=[]).push(fn)},openDialog:(_,body)=>{html=body;},notice:(text,error)=>notices.push({text,error}),api:async(url,body)=>{
  if(body){writes.push({url,body});attempt++;if(scenario==='error'||scenario==='semantic_error'||(['retry','semantic_retry','semantic_risk_retry'].includes(scenario)&&attempt<=2))throw new Error('SECRET_INTERNAL_STACK provider_token=never-display');if(scenario==='semantic_late_response')await context.ui.openFromReminder('other-contract');return record;}
  if(url.endsWith('/milestones'))return{record:{...record,id:url.match(/records\/([^/]+)/)[1]},originals:[original,{id:'unrelated-original',filename:'其他履约依据.txt'}],problems:[]};
  if(url.endsWith('/execution'))return signing;
  if(url.endsWith('/renewal-parents'))return{items:[]};
  if(url.endsWith('/risk-review'))return risk;
  if(url.endsWith('/revision-diff'))return{available:false};
  if(url.endsWith('/milestones/summary'))return{available:false};
  if(url.endsWith('/related-contracts'))return{supplements:[]};
  if(url.endsWith('/document-versions')){if(scenario==='unavailable')throw new Error('read failed');return documents;}
  throw new Error('Unexpected API '+url);
}};
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../web/legal.js'),'utf8')+'\nglobalThis.ui=LegalUI;',context);
function form(action='finalize'){
  return{id:'legal-document-command',dataset:{action,record:record.id,generation:'1'},elements:{note:{value:'本人对照完整测试原件核对。'}},querySelector:()=>({checked:true}),querySelectorAll:()=>[{value:original.id}]};
}
async function submit(f){const button={disabled:false,isConnected:true};for(const handler of handlers.submit)await handler({target:f,submitter:button,preventDefault(){}});assert.equal(button.disabled,false);}
async function click(action){const button={dataset:{legalDocAction:action,record:record.id},disabled:false,isConnected:true,hasAttribute:name=>name==='data-legal-doc-action'};for(const handler of handlers.click)await handler({target:{closest:()=>button}});assert.equal(button.disabled,false);}
function semanticForm(dismiss=false){return{id:dismiss?'legal-semantic-dismiss':'legal-semantic-review',dataset:{record:record.id,generation:'1'},elements:{note:{value:'本人核对本次合成接管原因。'}},querySelector:()=>({checked:true})};}
function riskForm(){const f=semanticForm();f.id='legal-risk-review';f.closest=()=>({querySelectorAll:()=>[{dataset:{riskCheck:'model-synthetic'},value:'rejected'}],querySelector:()=>({value:'本人核对该模型线索。'})});return f;}
context.CSS={escape:value=>value};
(async()=>{
  await context.ui.openFromReminder(record.id);
  assert(html.includes('文稿与签署文件'));
  assert(!html.includes('b'.repeat(64))&&!html.includes('a'.repeat(64)), 'Technical fingerprints are not visible UI');
  if(scenario==='semantic_signed_locked'){
    assert(!html.includes('id="legal-semantic-review"')&&!html.includes('id="legal-semantic-dismiss"'),'Signed semantic review must not show mutation controls');
    assert(!html.includes('id="legal-risk-review"'),'Signed opinions must not show a human-overwrite form');
    assert(html.includes('新版本'),'The owner must be told where to continue');
    assert(html.includes('模型线索')||html.includes('模型意见')||html.includes('模型线索 &lt;img'));
  }else if(semantic){
    assert(html.includes('智能审阅')&&html.includes('完整提取文本发送至硅基流动'));
    assert(html.includes('&lt;img src=x')&&!html.includes('<script>evil()'));
    const save=html.match(/<button class="primary"[^>]*>保存人工处理/)[0];
    if(['semantic_processing','semantic_failed'].includes(scenario)){assert(save.includes('disabled'));assert(html.includes('记录人工接管'));}
    else assert(!save.includes('disabled'),'A ready new result must allow fresh human handling even when old review is stale');
    if(scenario==='semantic_render'||scenario==='semantic_processing'||scenario==='semantic_failed'||scenario==='semantic_ready_stale')assert.equal(writes.length,0);
    else if(scenario==='semantic_dismiss'){await submit(semanticForm(true));assert.equal(writes.length,1);assert(writes[0].url.endsWith('/semantic-review/dismiss'));assert.equal(writes[0].body.confirmed,true);}
    else if(scenario==='semantic_consent'){const f=semanticForm();f.querySelector=()=>({checked:false});await submit(f);assert.equal(writes.length,0);assert(notices.some(n=>n.text.includes('明确允许')));}
    else if(scenario==='semantic_generate'){await submit(semanticForm());assert.equal(writes.length,1);assert.equal(writes[0].body.source_sha256,record.data.source_sha256);assert.equal(writes[0].body.allow_cloud,true);assert.equal(writes[0].body.version,8);}
    else if(scenario==='semantic_error'){await submit(semanticForm());assert.equal(writes.length,1);assert(notices.some(n=>n.error&&n.text.includes('请求记录')));assert(!notices.some(n=>/SECRET_INTERNAL|provider_token/.test(n.text)));}
    else if(scenario==='semantic_retry'){const f=semanticForm(true);await submit(f);await submit(f);assert.equal(writes[0].body.key,writes[1].body.key);f.elements.note.value='修改了接管说明。';await submit(f);assert.notEqual(writes[1].body.key,writes[2].body.key);}
    else if(scenario==='semantic_foreign'){const f=semanticForm();f.dataset.record='other-contract';await submit(f);assert.equal(writes.length,0);}
    else if(scenario==='semantic_navigation'||scenario==='semantic_risk_navigation'){const f=scenario==='semantic_navigation'?semanticForm():riskForm();await context.ui.openFromReminder('other-contract');await submit(f);assert.equal(writes.length,0);}
    else if(scenario==='semantic_late_response'){await submit(semanticForm());assert.equal(writes.length,1);assert(html.includes('data-record="other-contract"'));assert(!notices.some(n=>n.text.includes('模型意见已保存')));}
    else if(scenario==='semantic_risk_retry'){const f=riskForm();await submit(f);await submit(f);assert.equal(writes[0].body.key,writes[1].body.key);f.elements.note.value='修改了条款意见说明。';await submit(f);assert.notEqual(writes[1].body.key,writes[2].body.key);}
    else throw new Error('Unknown semantic scenario');
  }else if(scenario==='unavailable'){
    assert(html.includes('暂时无法读取文稿记录'));assert(!html.includes('data-legal-doc-action="finalize"'));
  }else{
    assert(html.includes('定稿、实际签署、已签文件核对分别保存'));
    assert(html.includes('线下签署事实已登记'));
    assert(html.includes('aria-label="文稿办理阶段"'));
    if(scenario==='render')assert(!html.includes('已核对当前签署文件'));
    else if(scenario==='draft'||scenario==='readonly'){
      assert(!html.includes('data-legal-doc-action="finalize"'));assert(!html.includes('data-legal-doc-action="confirm_signed"'));
      if(scenario==='readonly'){assert(html.includes('下载文稿版本材料'));assert(html.includes('不表示履约已经办结'));}
    }else if(scenario==='finalize'){
      await click('finalize');assert(html.includes('name="full_document_checked"'));assert(html.includes('&lt;img src=x'));
      await submit(form());assert.equal(writes.length,1);assert.equal(writes[0].url,`/api/legal/records/${record.id}/document-versions/finalize`);
      assert.equal(writes[0].body.review_fingerprint,documents.proposal.review_fingerprint);assert.equal(writes[0].body.full_document_checked,true);
    }else if(scenario==='signed'){
      await click('confirm_signed');assert(html.includes('name="pages_checked"'));assert(!html.includes('unrelated-original'));
      assert(html.includes('&lt;img src=x&gt;'));await submit(form('confirm_signed'));
      assert.equal(writes.length,1);assert.equal(writes[0].body.finalization_id,'exact-finalization');
      assert.equal(writes[0].body.signing_event_id,'exact-signing-event');assert.equal(writes[0].body.signed_originals.join(','),original.id);
    }else if(scenario==='guard'){
      const f=form();f.querySelector=selector=>({checked:!selector.includes('full_document_checked')});await submit(f);
      assert.equal(writes.length,0);assert(notices.some(item=>item.text.includes('完整文稿')));
    }else if(scenario==='foreign'){
      const f=form();f.dataset.record='foreign-contract';await submit(f);assert.equal(writes.length,0);
    }else if(scenario==='wrong_original'){
      const f=form('confirm_signed');f.querySelectorAll=()=>[{value:'unrelated-original'}];await submit(f);assert.equal(writes.length,0);
    }else if(scenario==='retry'){
      const f=form();await submit(f);await submit(f);assert.equal(writes[0].body.key,writes[1].body.key);
      f.elements.note.value='重新核对后改变了本人说明。';await submit(f);assert.notEqual(writes[1].body.key,writes[2].body.key);
    }else if(scenario==='error'){
      await submit(form());assert.equal(writes.length,1);assert(notices.some(item=>item.error&&item.text.includes('刷新')));
      assert(!notices.some(item=>/SECRET_INTERNAL|provider_token/.test(item.text)));
    }else if(scenario==='navigation'){
      const f=form();await context.ui.openFromReminder('other-contract');await submit(f);assert.equal(writes.length,0);
    }else throw new Error('Unknown scenario');
  }
  console.log(JSON.stringify({actual_module:true,scenario,real_network_calls:0,mocked_writes:writes.length,browser_dom_or_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
