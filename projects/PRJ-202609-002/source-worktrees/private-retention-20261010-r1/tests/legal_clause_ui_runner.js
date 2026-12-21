'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const scenario=process.argv[2],handlers={},mutations=[],notices=[];
let html='',uuid=0,attempt=0;
const escape=v=>String(v??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const record={id:'current-contract',version:3,data:{status:scenario==='readonly'?'archived':scenario==='draft'?'draft':'active',source:'原测试合同内容',fields:{title:'测试合同',party:'测试公司'},obligations:[]}};
const source={line_start:7,line_end:8,excerpt:'<img src=x onerror=evil()>原文测试',truncated:true};
const comparison={available:true,mode:'numbered_clauses',comparison_fingerprint:'c'.repeat(64),change_count:2,reviewed_count:0,all_accepted:false,notice:'按原文编号核对，不代表含义相同。',changes:[{id:'a'.repeat(64),label:'第1条 <img src=x>',kind:'changed',previous:source,current:source,reviewed:null,history:[]},{id:'b'.repeat(64),label:'第2条',kind:'removed',previous:source,current:null,reviewed:null,history:[]}],prior_reviews:[]};
const diff={available:true,comparison_fingerprint:'d'.repeat(64),previous:{id:'previous-contract',stage:'已被替代'},current:{stage:'已确认'},hunks:[{kind:'changed',old_start:7,new_start:7,old_lines:[source.excerpt],new_lines:[source.excerpt]}],change_count:1,clause_comparison:comparison};
const legalView=require('./legal_view.js');
const context={window:{ErpReact:legalView.bridge(body=>{html=body;})},console,state:{page:'legal'},refresh:async()=>{},esc:escape,summary:()=>'',title:()=> '测试合同',statuses:{active:'已确认',draft:'草稿',archived:'已归档'},confirmCheck:'<input name="confirmed" type="checkbox">',crypto:{randomUUID:()=>`synthetic-ui-key-${++uuid}`},$:()=>({insertAdjacentHTML(){}}),document:{addEventListener:(name,fn)=>(handlers[name]??=[]).push(fn)},openDialog:(_,body)=>{html=body;},notice:(text,error)=>notices.push({text,error}),api:async(url,body)=>{
  if(body){mutations.push({url,body});attempt++;if(scenario==='error'||(scenario==='retry'&&attempt===1))throw new Error('SECRET_INTERNAL_STACK provider_token=never-display');return record;}
  if(url.endsWith('/milestones'))return{record,originals:[],financial_checks:{},renewal_checks:{},problems:[]};
  if(url.endsWith('/execution'))return{};
  if(url.endsWith('/renewal-parents'))return{items:[]};
  if(url.endsWith('/risk-review'))return{checks:[],decisions:[]};
  if(url.endsWith('/revision-diff'))return diff;
  if(url.endsWith('/milestones/summary'))return{available:false};
  throw new Error('Unexpected API '+url);
}};
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../web/legal.js'),'utf8')+'\nglobalThis.ui=LegalUI;',context);
function form(id='clause'){
  return{id:id==='overall'?'legal-revision-review':'',classList:{contains:value=>id==='clause'&&value==='legal-clause-review'},dataset:{record:record.id,change:comparison.changes[0].id,fingerprint:id==='overall'?diff.comparison_fingerprint:comparison.comparison_fingerprint},elements:{disposition:{value:'accepted'},note:{value:'已人工核对这处测试变更。'}},querySelector:()=>({checked:true})};
}
async function submit(f){const button={disabled:false,isConnected:true};await handlers.submit[0]({target:f,submitter:button,preventDefault(){}});assert.equal(button.disabled,false);}
(async()=>{
  await context.ui.openFromReminder(record.id);
  assert(html.includes('&lt;img src=x'), 'Actual module must escape source text and headings');
  assert(!html.includes('<img src=x'), 'Source may not become markup');
  assert(html.includes('0 / 2 处已记录明确意见'));
  assert(html.includes('不代表已签署合同'));
  assert(html.includes('这里只显示节选'));
  if(scenario==='active'||scenario==='draft'){
    assert.equal((html.match(/class="legal-clause-review /g)||[]).length,2);
    assert(html.includes('<option value="accepted" disabled'));
  }else if(scenario==='readonly'){
    assert(!html.includes('class="legal-clause-review '));
    assert(!html.includes('id="legal-revision-review"'));
  }else if(scenario==='submit'){
    await submit(form());assert.equal(mutations.length,1);
    const saved=mutations[0];assert.equal(saved.url,`/api/legal/records/${record.id}/revision-diff/clauses/${comparison.changes[0].id}/review`);
    assert.equal(saved.body.comparison_fingerprint,comparison.comparison_fingerprint);
    assert.equal(saved.body.version,3);assert.equal(saved.body.disposition,'accepted');
  }else if(scenario==='guard'){
    await submit(form('overall'));assert.equal(mutations.length,0);
    assert(notices.some(n=>n.text.includes('逐项')));
    const unconfirmed=form();unconfirmed.querySelector=()=>({checked:false});await submit(unconfirmed);assert.equal(mutations.length,0);
  }else if(scenario==='retry'){
    const f=form();await submit(f);await submit(f);
    assert.equal(mutations.length,2);assert.equal(mutations[0].body.key,mutations[1].body.key);
    f.elements.note.value='重新核对后修改了测试说明。';await submit(f);
    assert.notEqual(mutations[2].body.key,mutations[1].body.key);
  }else if(scenario==='error'){
    await submit(form());assert.equal(mutations.length,1);
    assert(notices.some(n=>n.error&&n.text.includes('刷新')));
    assert(!notices.some(n=>/SECRET_INTERNAL|provider_token/.test(n.text)));
  }else if(scenario==='navigation'){
    const f=form();f.dataset.record='another-contract';await submit(f);assert.equal(mutations.length,0);
  }else throw new Error('Unknown scenario');
  console.log(JSON.stringify({actual_module:true,scenario,real_network_calls:0,mocked_writes:mutations.length,browser_dom_or_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
