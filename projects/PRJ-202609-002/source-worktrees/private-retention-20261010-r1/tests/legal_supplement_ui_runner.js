'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const scenario=process.argv[2],app=fs.readFileSync(path.join(__dirname,'../web/app.js'),'utf8');
const escape=v=>String(v??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const parent={id:'synthetic-parent-contract',version:4,data:{source:'不可自动复制的原合同正文',fields:{title:'原合同<script>unsafe</script>'},status:'active'}};
const record={id:'synthetic-supplement',kind:'contract',version:3,data:{status:['readonly-card','readonly-forged-form'].includes(scenario)?'archived':scenario.startsWith('draft-')?'draft':'active',source:'独立补充协议测试正文',fields:{title:'测试补充协议',party:'测试公司甲'},candidates:{},base_contract_id:parent.id,obligations:[]}};
const linked={base_contract:{id:parent.id,title:parent.data.fields.title,current:false,
  current_snapshot:{id:parent.id,version:parent.version,source_sha256:'a'.repeat(64)},
  problems:['原合同记录已变化，请对照原件重新核对关联。']},supplements:[],history:[],boundary:'关联核对不代替专业判断或实际签署。'};
if(scenario==='parent-card'){
  record.id=parent.id;delete record.data.base_contract_id;linked.base_contract=null;
  linked.supplements=[{id:'synthetic-child',title:'独立协议<script>child</script>',status:'draft',association_current:false}];
}
if(scenario==='history-card')linked.history=[{by:'核对人<script>actor</script>',at:'2026-09-14T08:00:00Z',note:'对照原件<script>note</script>',before:{fields:{title:'旧约定'}},after:{fields:{title:'新约定'}}}];
if(scenario==='missing-snapshot')linked.base_contract.current_snapshot=null;
if(['blocked-reference','history-corrupt'].includes(scenario))linked.base_contract.reviewable=false;
if(scenario==='history-corrupt'){linked.history=[null];linked.history_valid=false;}
let html='',dialogTitle='',uuid=0,resolvePending=null;
const mutations=[],notices=[],handlers={},reads=[];
const legalView=require('./legal_view.js');
const context={window:{ErpReact:legalView.bridge(body=>{html=body;})},console,esc:escape,state:{selected:null,page:'legal',records:{legal:[record]}},realData:false,testCheck:'<input name="synthetic">',today:()=> '2026-09-14',input:()=>'',summary:()=>'',statuses:{draft:'待核对',active:'已确认',completed:'已办结',archived:'已归档',superseded:'历史版本'},title:()=> '测试补充协议',confirmCheck:'<input name="confirmed" type="checkbox">',crypto:{randomUUID:()=>`synthetic-ui-key-${++uuid}`},refresh:async()=>{},$:()=>({insertAdjacentHTML(){}}),openDialog:(title,body)=>{dialogTitle=title;html=body;},notice:(text,error)=>notices.push({text,error}),document:{addEventListener:(name,fn)=>(handlers[name]??=[]).push(fn)},mutate:async(url,body)=>mutations.push({url,body}),api:async(url,body)=>{
  if(body){
    mutations.push({url,body});
    if(scenario==='retry-key'&&mutations.length===1)throw new Error('internal diagnostic must not be displayed');
    if(scenario==='pending-navigation')return new Promise(resolve=>{resolvePending=resolve;});
    return record;
  }
  reads.push(url);
  if(url.endsWith('/milestones'))return{record,originals:[],financial_checks:{},renewal_checks:{},problems:[]};
  if(url.endsWith('/execution'))return{};
  if(url.endsWith('/renewal-parents'))return{items:[]};
  if(url.endsWith('/risk-review'))return{checks:[],decisions:[]};
  if(url.endsWith('/revision-diff'))return{available:false,reason:'补充协议不是替换原合同。'};
  if(url.endsWith('/milestones/summary'))return{available:false};
  if(url.endsWith('/related-contracts')){
    if(scenario==='unavailable-card')throw new Error('internal base_source_sha256 diagnostic');
    return linked;
  }
  throw new Error('unexpected mocked route '+url);
}};
vm.createContext(context);
(async()=>{
  if(['detail-entry','draft-detail'].includes(scenario)){
    const start=app.indexOf('function showDetail('),end=app.indexOf('function actionForm(',start);
    assert(start>=0&&end>start);
    vm.runInContext(app.slice(start,end)+'\nglobalThis.detail=showDetail;',context);
    context.detail('legal',record.id);
    if(scenario==='draft-detail')assert(html.includes(`data-legal-open="${record.id}"`),'Draft supplement must expose its parent review before confirmation');
    else assert(html.includes('id="new-supplement"'),'Confirmed contracts need an independent supplement entry');
    return console.log(JSON.stringify({scenario,actual_functions:true,actual_full_app_dom:false,real_network_calls:0}));
  }
  if(['new-entry','legacy-root'].includes(scenario)){
    const start=app.indexOf('function newForm('),end=app.indexOf('function showDetail(',start);
    assert(start>=0&&end>start);
    vm.runInContext(app.slice(start,end)+'\nglobalThis.intakeForm=newForm;',context);
    context.intakeForm('legal',scenario==='legacy-root'?null:parent,'supplement');
    if(scenario==='new-entry'){
      assert.equal(dialogTitle,'新增补充协议');
      assert(html.includes(`data-base="${parent.id}"`)&&html.includes('data-previous=""'));
      assert(!html.includes(parent.data.source),'Supplement entry must not copy the original contract into its new body');
      assert(html.includes('原合同')&&html.includes('保留'));
      assert(!html.includes('<script>unsafe</script>'));
    }else{
      assert.equal(dialogTitle,'新增合同');
      assert(!html.includes(`data-base="${parent.id}"`));
    }
  }else if(scenario.endsWith('-intake')){
    const start=app.indexOf("if(form.id==='intake-form'){"),end=app.indexOf("if(form.id==='employee-form')",start);
    assert(start>=0&&end>start);
    const replacement=scenario==='replacement-intake';
    context.form={id:'intake-form',dataset:{previous:replacement?parent.id:'',base:replacement?'':parent.id},_ocrPages:[],querySelectorAll:()=>[],_document:scenario==='document-intake'?{filename:'synthetic-supplement.txt',content_base64:'U3ludGhldGljLW9ubHk='}:null};
    context.data={text:'【测试资料】独立补充协议测试正文',synthetic:'on'};
    await vm.runInContext('(async()=>{'+app.slice(start,end)+'})()',context);
    assert.equal(mutations.length,1);
    const saved=mutations[0];
    assert.equal(saved.body.previous_id,replacement?parent.id:null);
    if(replacement)assert(!Object.hasOwn(saved.body,'base_contract_id'));
    else assert.equal(saved.body.base_contract_id,parent.id);
    assert.equal(saved.url,scenario==='document-intake'?'/api/legal/documents/intake':'/api/legal/intake');
    if(scenario==='document-intake')assert.equal(saved.body.content_base64,context.form._document.content_base64);
  }else{
    if(scenario==='main-form-owner'){
      const start=app.indexOf("document.addEventListener('submit',async event=>{"),end=app.indexOf('async function initialize(',start);
      assert(start>=0&&end>start);
      context.FormData=function(){throw new Error('Unrelated main form handler must not read this owned legal form');};
      vm.runInContext(app.slice(start,end),context);
    }
    if(scenario==='module-entry'){
      const start=app.indexOf('function newForm('),end=app.indexOf('function showDetail(',start);
      vm.runInContext(app.slice(start,end),context);
      context.state.selected={domain:'legal',id:'wrong-selected-contract'};
    }
    if(scenario==='draft-return'){
      const start=app.indexOf('function showDetail('),end=app.indexOf('function actionForm(',start);
      vm.runInContext(app.slice(start,end),context);
    }
    vm.runInContext(fs.readFileSync(path.join(__dirname,'../web/legal.js'),'utf8')+'\nglobalThis.ui=LegalUI;',context);
    await context.ui.openFromReminder(record.id);
    assert(html.includes('原合同与补充协议'));
    if(scenario==='unavailable-card'){
      assert(html.includes('暂时无法读取合同关联')&&html.includes('刷新'));
      assert(!html.includes('internal base_source_sha256 diagnostic'));
      assert(!html.includes('id="legal-base-review"'));
    }else if(scenario==='parent-card'){
      assert(html.includes('独立协议&lt;script&gt;child&lt;/script&gt;'));
      assert(html.includes('data-legal-open="synthetic-child"')&&html.includes('待核对'));
      assert(html.includes(`data-legal-new-supplement="${record.id}"`));
    }else{
      assert(html.includes('&lt;script&gt;unsafe&lt;/script&gt;')&&!html.includes('<script>unsafe</script>'));
      assert(html.includes(`data-legal-open="${parent.id}"`));
    }
    if(scenario==='draft-return'){
      assert(html.includes(`data-legal-review-fields="${record.id}"`));
      const button={disabled:false,isConnected:true,dataset:{legalReviewFields:record.id},hasAttribute:name=>name==='data-legal-review-fields'};
      for(const handler of handlers.click)await handler({target:{closest:()=>button}});
      assert(html.includes('id="contract-review"')&&html.includes(`data-legal-open="${record.id}"`));
      assert.equal(context.state.selected.id,record.id);
    }else if(scenario==='history-corrupt'){
      assert(html.includes('历史资料需要核对'));
      assert(!html.includes('id="legal-base-review"'));
    }else if(scenario==='module-entry'){
      assert(html.includes(`data-legal-new-supplement="${record.id}"`));
      const button={disabled:false,isConnected:true,dataset:{legalNewSupplement:record.id},hasAttribute:name=>name==='data-legal-new-supplement'};
      for(const handler of handlers.click)await handler({target:{closest:()=>button}});
      assert.equal(dialogTitle,'新增补充协议');
      assert(html.includes(`data-base="${record.id}"`)&&!html.includes(record.data.source));
      assert(!html.includes('data-base="wrong-selected-contract"'));
    }else if(scenario==='history-card'){
      assert(html.includes('核对人&lt;script&gt;actor&lt;/script&gt;'));
      assert(html.includes('对照原件&lt;script&gt;note&lt;/script&gt;'));
      assert(!html.includes('<script>'));
    }else if(scenario==='related-card'){
      assert(html.includes('id="legal-base-review"'));
      assert(!html.includes('a'.repeat(64)),'Source digest is technical metadata, not ordinary user copy');
    }else if(scenario==='readonly-card'){
      assert(!html.includes('id="legal-base-review"'));
    }else if(!['parent-card','unavailable-card'].includes(scenario)){
      const form={id:'legal-base-review',classList:{contains:()=>false},dataset:{record:record.id},elements:{note:{value:scenario==='short-note'?'字':'本人对照完整原件核对当前关联。'}},querySelector:()=>({checked:scenario!=='invalid-confirm'})};
      if(scenario==='navigation'){
        record.id='another-synthetic-contract';
        await context.ui.openFromReminder(record.id);
      }
      const button={disabled:false,isConnected:true};
      const submit=async()=>{for(const handler of handlers.submit)await handler({target:form,submitter:button,preventDefault(){}});};
      if(scenario==='pending-navigation'){
        const pending=submit();
        assert.equal(typeof resolvePending,'function');
        record.id='newly-opened-synthetic-contract';await context.ui.openFromReminder(record.id);
        const afterNavigation=html,count=reads.length;
        resolvePending({});await pending;
        assert.equal(html,afterNavigation);assert.equal(reads.length,count,'Late response must not reopen an older record');
        assert.equal(notices.length,0,'Late response must not claim a different open record was saved');
      }else await submit();
      if(['navigation','invalid-confirm','short-note','missing-snapshot','blocked-reference','readonly-forged-form'].includes(scenario))assert.equal(mutations.length,0,'Missing confirmation/context or stale forms must not write');
      else if(scenario==='retry-key'){
        assert.equal(mutations.length,1);assert(!notices.some(v=>v.text.includes('internal diagnostic')));
        await submit();assert.equal(mutations.length,2);
        assert.equal(mutations[0].body.key,mutations[1].body.key,'Retry of the same payload must keep its command key');
        form.elements.note.value='本人再次对照原件，补充新的核对说明。';await submit();
        assert.notEqual(mutations[1].body.key,mutations[2].body.key,'Changed opinions must not reuse a previous command');
      }
      else{
        assert.equal(mutations.length,1);
        assert.equal(mutations[0].url,'/api/legal/records/synthetic-supplement/base-contract/review');
        assert.equal(mutations[0].body.base_version,parent.version);
        assert.equal(mutations[0].body.base_source_sha256,'a'.repeat(64));
        assert(!Object.hasOwn(mutations[0].body,'base_contract_id'),'Recheck cannot reassign another parent');
      }
      assert.equal(button.disabled,false);
    }
  }
  console.log(JSON.stringify({scenario,actual_functions:true,actual_full_app_dom:false,real_network_calls:0}));
})().catch(error=>{console.error(error);process.exitCode=1;});
