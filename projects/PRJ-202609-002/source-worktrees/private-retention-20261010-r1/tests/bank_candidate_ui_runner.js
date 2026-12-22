'use strict';
// Controller-level DOM adapter: executes the real bank.js, not a replacement UI.
// No HTTP listener, browser service, account login, cloud, or automatic approval.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');
const view=require('./finance_view.js');
const input=JSON.parse(fs.readFileSync(0,'utf8')),calls=[],notices=[],handlers={};
let html='',dialogTitle='',currentForm=null,hold=false,deferred=null;
const elements={
 '#content':{innerHTML:''},
 '#detail':{open:false,close(){this.open=false;}},
 '#dialog-body':{firstElementChild:null},
};
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function fill(value){
 html=value;elements['#dialog-body'].firstElementChild={};
 const match=value.match(/<form id="bank-action" data-action="([^"]+)"/);
 currentForm=match?{id:'bank-action',dataset:{action:match[1]},values:{},isConnected:true}:null;
}
// Stands in for the React bridge: shows the markup of the page the controller mounts.
const ErpReact={has:()=>true,unmount(){},mount(page,host,props){
 const value=view.serialize(page,props);if(host===elements['#dialog-body'])fill(value);else host.innerHTML=value;
}};
const context=vm.createContext({
 window:{ErpReact},
 console,URLSearchParams,crypto:{randomUUID},labels:{},state:{page:'bank'},realData:false,
 esc:escape,confirmCheck:'<label>本人确认<input type="checkbox" name="confirmed" required></label>',testCheck:'',
 FinanceAccountsUI:{caption:f=>f.account||'测试经营账户'},
 heading(){},notice:(value,error)=>notices.push({value,error}),
 $:selector=>selector==='#bank-action'?currentForm:elements[selector],
 document:{addEventListener(type,callback){handlers[type]=callback;}},
 openDialog(title,value){
   dialogTitle=title;elements['#detail'].open=true;fill(value);
 },
 FormData:class{constructor(form){this.values=form.values;}get(name){return this.values[name]??null;}
   has(name){return Object.hasOwn(this.values,name);}*[Symbol.iterator](){yield*Object.entries(this.values);}},
 api:async(url,body)=>{
   calls.push({url,body:body??null});
   if(body){
     assert.ok(url.endsWith('/match-page'),'UI must use protected displayed-page match path');
     return {};
   }
   if(url.endsWith('/imports'))return [input.batch];
   if(url.endsWith('/imports/'+input.batch.id))return structuredClone(input.check);
   if(url.includes('/candidate-page?')){
     const q=new URL(url,'http://127.0.0.1').searchParams;
     if(hold){hold=false;return new Promise(resolve=>{deferred=()=>resolve(structuredClone(input.first));});}
     if(q.get('query')===input.targetReference)return structuredClone(input.search);
     if(Number(q.get('offset'))===50)return structuredClone(input.second);
     return structuredClone(input.first);
   }
   throw new Error('Unexpected controller API path: '+url);
 },
});
vm.runInContext(fs.readFileSync(input.web,'utf8'),context,{filename:input.web});
const ui=vm.runInContext('BankUI',context);
async function click(action,id=''){
 const button={dataset:{bank:action,id:String(id)},disabled:false,isConnected:true};
 await handlers.click({target:{closest:()=>button}});
}
async function submit(form,values){
 form.values=values;
 await handlers.submit({target:form,preventDefault(){},submitter:{disabled:false,isConnected:true}});
}
(async()=>{
 await ui.open(input.batch.id);await click('row',input.row.id);
 assert.ok(html.includes('共 <strong>51</strong> 条')&&html.includes('下一页'),'accurate count and next page are visible');
 assert.ok(!html.includes(input.targetReference),'candidate51 is not falsely shown on page1');
 assert.equal(calls.filter(c=>c.body).length,0,'listing cannot auto-approve');
 await click('candidate-page',50);
 assert.ok(html.includes(input.targetReference)&&html.includes('上一页')&&!html.includes('下一页'),'page2 renders genuine51 and previous only');
 const page2Html=html;
 if(input.scenario){
   hold=true;const pending=click('candidate-page',0);
   while(!deferred)await new Promise(resolve=>setImmediate(resolve));
   if(input.scenario==='navigation'){context.state.page='legal';html='OTHER-WORKSPACE';}
   else if(input.scenario==='other-dialog'){context.openDialog('收付款原件','OTHER-DETAIL-DIALOG');}
   else {elements['#detail'].close();}
   const before=html;deferred();await pending;
   assert.equal(html,before,'late bank candidate response must not overwrite the current workspace/dialog');
   if(input.scenario==='dialog-close')assert.equal(elements['#detail'].open,false,'late response must not reopen a user-closed dialog');
   assert.equal(calls.filter(c=>c.body).length,0);
   process.stdout.write(JSON.stringify({ok:true,scenario:input.scenario,no_auto_write:true,late_lifecycle_preserved:true}));
   return;
 }
 // A delayed earlier query must not replace a newer page or its selection.
 hold=true;const oldRequest=click('candidate-page',0);
 while(!deferred)await new Promise(resolve=>setImmediate(resolve));
 await click('candidate-page',50);const newer=html;deferred();await oldRequest;
 assert.equal(html,newer,'late page response must not overwrite the newer page');
 assert.ok(html.includes(input.targetReference));
 await click('match',input.targetId);const stale=currentForm;
 assert.ok(stale&&stale.dataset.action==='match','real match form is shown for the selected candidate');
 await click('candidate-page',0);
 await submit(stale,{note:'虚构旧页意见不能用于新页',confirmed:'on',amount:'200.00',difference_reason:'虚构不同编号'});
 assert.equal(calls.filter(c=>c.body).length,0,'page switch clears old selection and cannot post stale form');
 assert.ok(notices.some(n=>n.error&&n.value.includes('候选页已切换')));
 // Query by native reference, choose its genuine displayed record, explicitly approve.
 const searchForm={id:'bank-candidate-search',values:{},isConnected:true};
 await submit(searchForm,{query:input.targetReference});
 assert.ok(html.includes('共 <strong>1</strong> 条')&&html.includes(input.targetReference));
 await click('match',input.targetId);
 assert.ok(html.includes('name="confirmed" required')&&html.includes('本次匹配金额'));
 const form=currentForm;
 await submit(form,{note:'虚构本人通过查询分页核对51及原件',confirmed:'on',amount:'200.00',
   difference_reason:'虚构银行编号与内部收付款编号已核对'});
 const posts=calls.filter(c=>c.body);
 assert.equal(posts.length,1,'only the explicit approved submission writes once');
 assert.equal(posts[0].body.entry_id,input.targetId);
 assert.equal(posts[0].body.selection_token,input.search.selection_token);
 assert.equal(posts[0].body.version,input.row.version);
 assert.equal(posts[0].body.confirmed,true);
 process.stdout.write(JSON.stringify({ok:true,exact_controller:input.web,case:'query-page51-selection-race-owner-confirm',
  posted:posts[0],reads:calls.filter(c=>!c.body).map(c=>c.url),no_auto_write:true,
  stale_selection_refused:true,late_page_cannot_overwrite:true,visual_browser_test:false}));
})().catch(error=>{process.stderr.write(error.stack);process.exitCode=1;});
