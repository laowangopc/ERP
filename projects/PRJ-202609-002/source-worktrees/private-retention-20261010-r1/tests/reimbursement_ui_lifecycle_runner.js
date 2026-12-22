'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),crypto=require('node:crypto');
const view=require('./finance_view.js');
const [uiFile,appFile,scenario]=process.argv.slice(2),uiSource=fs.readFileSync(uiFile,'utf8'),appSource=fs.readFileSync(appFile,'utf8');
const hash=value=>crypto.createHash('sha256').update(value).digest('hex');
function span(start,end){const a=appSource.indexOf(start),b=appSource.indexOf(end,a);assert(a>=0&&b>a);assert.equal(appSource.indexOf(start,a+1),-1);return appSource.slice(a,b);}
const apiSource=span('async function api(','\nfunction showLogin('),dialogSource=span('function openDialog(','\n$(\'#detail\').addEventListener(\'keydown\'');
const closeSource=appSource.split(/\r?\n/).find(v=>v.startsWith("$('#detail').addEventListener('close',")),escSource=appSource.split(/\r?\n/).find(v=>v.startsWith('const esc = '));
assert(closeSource&&escSource);
const origins={ui:{path:uiFile,sha256:hash(uiSource)},app:{path:appFile,sha256:hash(appSource),actual_spans:[['api',apiSource],['openDialog',dialogSource],['close',closeSource],['esc',escSource]].map(([name,value])=>({name,sha256:hash(value)}))}};
const state={page:'reimbursements',csrf:'synthetic-owner-1',navigationGeneration:0,dialogGeneration:0,dialogOwner:''},handlers={},requests=[],notices=[],renders=[];
let loginCalls=0,refreshCalls=0;
const decode=s=>String(s||'').replaceAll('&quot;','"').replaceAll('&#39;',"'").replaceAll('&lt;','<').replaceAll('&gt;','>').replaceAll('&amp;','&');
class Element{
  constructor(id=''){Object.assign(this,{id,open:false,hidden:false,isConnected:true,disabled:false,dataset:{},listeners:{},textContent:'',_html:'',value:'',fields:{},lines:[],decisions:[],duplicates:[],values:[]});}
  addEventListener(name,fn){(this.listeners[name]||=[]).push(fn);}
  showModal(){this.open=true;}
  close(){this.open=false;for(const fn of this.listeners.close||[])fn({target:this});}
  focus(){} setAttribute(){} remove(){this.isConnected=false;}
  closest(selector){if(selector.startsWith('form'))return this.form||null;return null;}
  querySelector(selector){const name=selector.match(/\[name=["']?([^\]"']+)/)?.[1];return name?this.fields[name]||null:null;}
  querySelectorAll(selector){if(selector==='[data-line]')return this.lines;if(selector==='[data-decision]')return this.decisions;if(selector==='[data-duplicate]')return this.duplicates;if(selector==='[name=receipt_id]')return this.lines.map(line=>line.fields.receipt_id);return [];}
  insertAdjacentHTML(_,html){this._html+=html;}
  set innerHTML(html){this._html=html;if(this.id==='exp-candidate'){const options=[...html.matchAll(/<option value="([^"]*)"[^>]*>/g)];this.value=options.length?options[0][1]:'';}}
  get innerHTML(){return this._html;}
}
const elements=Object.fromEntries(['detail','dialog-title','dialog-body','dialog-error','close-dialog','workspace','notice','actions','content'].map(id=>[id,new Element(id)]));
function parseFields(container,html,form){
  for(const m of html.matchAll(/<(input|select|textarea)\b([^>]*)(?:>([\s\S]*?)<\/\1>|>)/g)){
    const attrs=m[2],name=attrs.match(/\bname="([^"]+)"/)?.[1];if(!name)continue;
    const id=attrs.match(/\bid="([^"]+)"/)?.[1]||'',field=new Element(id);field.form=form;
    field.value=decode(attrs.match(/\bvalue="([^"]*)"/)?.[1]||'');
    if(m[1]==='textarea')field.value=decode(m[3]);
    if(m[1]==='select'){const options=[...(m[3]||'').matchAll(/<option value="([^"]*)"([^>]*)>/g)];field.value=decode((options.find(o=>o[2].includes('selected'))||options[0])?.[1]||'');}
    container.fields[name]=field;if(id)elements[id]=field;
  }
}
function formFromHtml(html){const match=html.match(/<form id="([^"]+)"([^>]*)>/);if(!match)return null;
  const form=new Element(match[1]);form.dataset={action:match[2].match(/data-action="([^"]*)"/)?.[1]||'',new:match[2].match(/data-new="([^"]*)"/)?.[1]||''};
  parseFields(form,html,form);
  for(const m of html.matchAll(/<fieldset\b[^>]*data-(line|decision|duplicate)="([^"]+)"[^>]*>([\s\S]*?)<\/fieldset>/g)){
    const line=new Element();line.form=form;line.dataset[m[1]]=decode(m[2]);parseFields(line,m[3],form);form[{line:'lines',decision:'decisions',duplicate:'duplicates'}[m[1]]].push(line);
  }
  if(form.dataset.action==='settle'){for(const id of ['exp-candidate','exp-candidate-query','exp-candidate-info'])elements[id]||=(new Element(id));}
  return form;
}
Object.defineProperty(elements['dialog-body'],'innerHTML',{get(){return this._html;},set(html){
  if(elements.currentForm)elements.currentForm.isConnected=false;
  elements.currentForm=formFromHtml(html);this._html=html;renders.push({title:elements['dialog-title'].textContent,html});
}});
function select(selector){if(selector==='#intake-form')return null;if(selector==='#dialog-body .actions')return elements.actions;
  if(selector==='#dialog-body form[id^="exp-"]')return elements.currentForm;
  if(selector.startsWith('#exp-')&&selector.includes(' [name='))return elements.currentForm?.querySelector(selector)||null;
  if(['#exp-action','#exp-edit','#exp-upload'].includes(selector))return elements.currentForm?.id===selector.slice(1)?elements.currentForm:null;
  return elements[selector.replace(/^#/,'')]||null;
}
// Stands in for the React bridge: the page's markup, and the update functions an open form attaches.
const ErpReact={has:()=>true,unmount(){},mount(page,host,props){
  host.innerHTML=view.serialize(page,props);const form=elements.currentForm;
  props.attach?.({candidates(list){const amount=form.querySelector('[name=amount]');amount.max=list[0]?.max;amount.value=view.usable(list[0]);form.querySelector('[name=candidate]').value=list.length?'0':'';}});
}};
const context=vm.createContext({state,window:{ErpReact},FinanceAccountsUI:{caption:f=>f.account},$:select,Node:{TEXT_NODE:3},labels:{},document:{addEventListener(name,fn){(handlers[name]||=[]).push(fn);},querySelectorAll(selector){return selector==='#exp-lines [data-line]'?elements.currentForm.lines:[];}},
  console,Date,JSON,Error,URL,encodeURIComponent,setTimeout,clearTimeout,crypto:{randomUUID:()=>crypto.randomUUID()},realData:false,testCheck:'',confirmCheck:'<input name="confirmed" type="checkbox">',
  heading(){},summary:rows=>rows.map(([k,v])=>String(k)+':'+String(v)).join('|'),command:row=>({key:crypto.randomUUID(),version:row.version}),
  notice(message,error=false){notices.push({message,error});},safeFinanceUrl:()=>true,CashUI:{async open(){}},
  // This host isolates reimbursement lifecycle behavior. The actual index
  // loads the ERP attribution sibling, covered by its separate component suite.
  ErpAttributionUI:{async mount(kind,id,host,version,active){
    assert.equal(kind,'reimbursement');assert.equal(typeof id,'string');
    assert.equal(host,elements['dialog-body']);assert(Number.isInteger(version));
    assert.equal(typeof active,'function');
  }},
  showLogin(){loginCalls++;state.navigationGeneration++;state.csrf='';elements.workspace.hidden=true;if(elements.detail.open)elements.detail.close();},
  async refresh(){refreshCalls++;},fetch(path,options){let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});requests.push({path,options,resolve,reject});return promise;},
  FormData:class{constructor(form){this.items=form.values;}get(key){return this.items.find(([k])=>k===key)?.[1]??null;}getAll(key){return this.items.filter(([k])=>k===key).map(([,v])=>v);}has(key){return this.items.some(([k])=>k===key);}[Symbol.iterator](){return this.items[Symbol.iterator]();}}});
vm.runInContext(escSource+'\n'+apiSource+'\n'+dialogSource+'\n'+closeSource,context,{filename:appFile});
vm.runInContext(uiSource,context,{filename:uiFile});
const UI=vm.runInContext('ReimbursementUI',context),openDialog=vm.runInContext('openDialog',context),base='/api/finance-operations/reimbursements';
const tick=async()=>{for(let n=0;n<20;n++)await Promise.resolve();};
function row(id){return {id,version:id==='A'?4:9,data:{status:'approved',facts:{code:'CODE-'+id,title:'Expense '+id,claimant_kind:'self',claimant:'Owner '+id,submitted_on:'2026-10-14',due:'2026-10-20',purpose:'Synthetic '+id,lines:[{key:'line-'+id,category:'Travel',expense_on:'2026-10-14',merchant:'Merchant '+id,description:'Fictional expense '+id,amount:'80.00',receipt_id:'receipt-'+id,exception_reason:'',merchant_exception:''}]},sources:{['line-'+id]:{id:'receipt-'+id,label:'INVOICE-'+id,party:'Merchant '+id,total:'80.00'}},approval_history:[],history:[]}};}
function value(id){return {reimbursement:row(id),requested:'80.00',approved:'80.00',paid:'0.00',refunded:'0.00',net:'0.00',remaining:'80.00',problems:[],closed_current:false,fingerprint:'fingerprint-'+id,originals:[{id:'proof-'+id,filename:'Proof '+id+'.txt',reason:'Synthetic original'}],settlements:[]};}
function candidates(id){return [{entry:{id:'cash-'+id,version:id==='A'?7:13,data:{facts:{reference:'CASH-'+id,direction:'payment',party:'Owner '+id,occurred_on:'2026-10-14',account:'Account '+id}}},available:'80.00',party_difference:false}];}
function duplicateValue(structured=true,status='draft'){
  const c=value('A');c.reimbursement.data.status=status;
  if(structured){Object.assign(c.reimbursement.data.facts.lines[0],{receipt_id:null,source_reference:'TRIP-TEST-1',source_amount:'120.00',exception_reason:'Fictional no invoice'});c.reimbursement.data.sources={};}
  c.duplicate_check={format:'reimbursement-duplicate-check/1',fingerprint:'a'.repeat(64),candidates:[{line_key:'line-A',other_claim_id:'B',other_code:'CODE-B',other_line_key:'line-B',other_version:9,classification:structured?'same_source_split':'suspected',source_reference:structured?'TRIP-TEST-1':'',source_identity:'synthetic-source',source_amount:structured?'120.00':null,other_amount:'40.00',shared_proof_sha256:['b'.repeat(64)],basis:{synthetic:true},candidate_fingerprint:'c'.repeat(64)}],status:'pending',review_required:structured,current_review:null,warnings:['请本人对照完整原件核对。']};return c;
}
async function readDuplicate(structured=true,status='draft'){const data=duplicateValue(structured,status),p=UI.open('A');response(requests.at(-1),data);await p;return data;}
function response(request,payload,status=200){request.resolve({ok:status>=200&&status<300,status,json:async()=>payload});}
function click(action,id=''){const b=new Element('button');b.dataset={exp:action,id};b.form=elements.currentForm;return {button:b,promise:Promise.all((handlers.click||[]).map(fn=>fn({target:{closest:selector=>selector==='[data-exp]'?b:null}})))};}
function submit(form=elements.currentForm,values=common(),action=''){assert(form,'Actual rendered form required');if(action)assert.equal(form.dataset.action,action);form.values=values;const b=new Element('submit');return {form,button:b,promise:Promise.all((handlers.submit||[]).map(fn=>fn({target:form,submitter:b,preventDefault(){}})))};}
function input(form){for(const fn of handlers.input||[])fn({target:{closest:()=>form}});}
function common(id='A'){return [['occurred_on','2026-10-14'],['note','Checked synthetic '+id],['evidence_ids','proof-'+id],['confirmed','on']];}
function settleValues(id='A'){return [...common(id),['candidate','0'],['amount','40.00'],['party_exception','']];}
async function read(id){const p=UI.open(id);response(requests.at(-1),value(id));await p;assert.equal(elements['dialog-title'].textContent,'Expense '+id);}
async function action(name,id='A'){const p=click(name);if(name==='settle')response(requests.at(-1),candidates(id));if(name==='edit'||name==='new'){response(requests.at(-2),{items:[],notice:'Synthetic candidates'});response(requests.at(-1),[]);}await p.promise;return elements.currentForm;}
async function finishWrite(p,id='A'){const write=requests.at(-1);response(write,row(id));await tick();if(requests.at(-1).path===base+'/'+id){response(requests.at(-1),value(id));await tick();}if(requests.at(-1).path===base&&requests.at(-1)!==write)response(requests.at(-1),[value(id)]);await p.promise;}
function invalidate(kind){if(kind==='page'){state.navigationGeneration++;state.page='legal';}if(kind==='same-page')state.navigationGeneration++;if(kind==='close')elements.detail.close();if(kind==='other-dialog')openDialog('Different task','<p>Keep task</p>','different-owner');if(kind==='csrf')state.csrf='synthetic-owner-2';if(kind==='hidden')elements.workspace.hidden=true;}
async function run(){
  openDialog('Existing view','<p>Original view</p>','existing-owner');
  if(scenario==='stable'){await read('A');assert.match(elements['dialog-body'].innerHTML,/proof-A/);const form=await action('settle');const p=submit(form,settleValues(),'settle'),body=JSON.parse(requests.at(-1).options.body);assert.equal(requests.at(-1).path,base+'/A/settle');assert.equal(body.version,4);assert.equal(body.entry_id,'cash-A');assert.equal(body.entry_version,7);assert.deepEqual(body.evidence_ids,['proof-A']);assert.equal(body.amount,'40.00');await finishWrite(p);assert.equal(notices.length,1);}
  else if(scenario.startsWith('switch:')){const outcome=scenario.split(':')[1],a=click('open','A'),ra=requests.at(-1);let json;
    if(outcome==='json'){ra.resolve({ok:true,status:200,json:()=>new Promise(resolve=>json=resolve)});await tick();}
    const b=click('open','B');response(requests.at(-1),value('B'));await b.promise;
    if(outcome==='json')json(value('A'));else if(outcome==='network')ra.reject(new Error('Synthetic late network failure'));else response(ra,outcome==='ok'?value('A'):{detail:'迟到错误 PROBE-LATE'},outcome==='ok'?200:outcome==='auth'?401:500);await a.promise;
    assert.equal(elements['dialog-title'].textContent,'Expense B','Late A must not replace B');assert.equal(notices.length,0);assert.equal(loginCalls,0);
    await action('close','B');assert.match(elements['dialog-body'].innerHTML,/proof-B/);assert.doesNotMatch(elements['dialog-body'].innerHTML,/proof-A/);
  }else if(scenario.startsWith('late:')){const [,kind,outcome]=scenario.split(':'),p=click('open','A'),request=requests.at(-1);invalidate(kind);const count=renders.length,title=elements['dialog-title'].textContent,opened=elements.detail.open;
    response(request,outcome==='ok'?value('A'):{detail:'迟到错误 PROBE-LATE'},outcome==='ok'?200:outcome==='auth'?401:500);await p.promise;
    assert.equal(renders.length,count);assert.equal(elements['dialog-title'].textContent,title);assert.equal(elements.detail.open,opened);assert.equal(notices.length,0);assert.equal(loginCalls,0);
  }else if(scenario.startsWith('form-read:')){const [,name,outcome]=scenario.split(':'),awaited=name==='settle'?'settle':name;
    await read('A');const p=click(awaited),pending=requests.slice(name==='settle'?-1:-2);await read('B');const count=renders.length;
    for(const request of pending)response(request,outcome==='ok'?(request.path.endsWith('/employee-options')?[]:name==='settle'?candidates('A'):{items:[]}):{detail:'迟到表单错误'},outcome==='ok'?200:outcome==='auth'?401:500);await p.promise;
    assert.equal(renders.length,count);assert.equal(elements['dialog-title'].textContent,'Expense B');assert.equal(notices.length,0);assert.equal(loginCalls,0);
  }else if(scenario.startsWith('presubmit:')){const mode=scenario.split(':')[1],basis=value('A'),readPromise=UI.open('A');response(requests.at(-1),basis);await readPromise;let form=await action('close');
    if(mode==='detached')await read('B');if(mode==='closed')elements.detail.close();if(mode==='foreign'){openDialog('Foreign','<form id="exp-action" data-action="close"></form>','foreign');form=elements.currentForm;}
    if(['detached','closed','foreign'].includes(mode)){const n=requests.length,p=submit(form);assert.equal(requests.length,n,'Stale/closed/foreign form must issue no POST');await p.promise;}
    else if(mode==='basis'){basis.reimbursement.version=88;basis.fingerprint='changed';const p=submit(form),body=JSON.parse(requests.at(-1).options.body);assert.equal(body.version,4);assert.equal(body.check_fingerprint,'fingerprint-A');await finishWrite(p);}
    else if(mode==='double'){const p=submit(form),n=requests.length,second=submit(form);assert.equal(requests.length,n,'Pending form cannot double POST');await second.promise;await finishWrite(p);}
    else if(mode==='retry'||mode==='retry-edited'){const p=submit(form),first=requests.at(-1);first.reject(new Error('Synthetic unknown outcome'));await p.promise;const values=common();if(mode==='retry-edited'){values.find(v=>v[0]==='note')[1]='Changed after unknown outcome';input(form);}
      const retry=submit(form,values),second=requests.at(-1);assert.notEqual(second,first);assert.equal(second.options.body,first.options.body,'Unknown result retry must keep exact key and payload');assert.equal(second.options.headers['X-CSRF-Token'],first.options.headers['X-CSRF-Token']);await finishWrite(retry);}
    else throw Error('Unknown presubmit');
  }else if(scenario==='candidate-basis'){await read('A');const items=candidates('A'),p=click('settle');response(requests.at(-1),items);await p.promise;items[0].entry.id='cash-foreign';items[0].entry.version=99;
    const write=submit(elements.currentForm,settleValues()),body=JSON.parse(requests.at(-1).options.body);assert.equal(body.entry_id,'cash-A');assert.equal(body.entry_version,7);await finishWrite(write);
  }else if(scenario.startsWith('search:')){const [,kind,outcome]=scenario.split(':'),form=await (async()=>{await read('A');return action(kind==='candidate'?'settle':'edit');})();
    const p=click(kind==='candidate'?'candidate-search':'receipt-search'),request=requests.at(-1);await read('B');const n=renders.length;
    response(request,outcome==='ok'?(kind==='candidate'?candidates('A'):{items:[]}):{detail:'迟到搜索错误'},outcome==='ok'?200:outcome==='auth'?401:500);await p.promise;assert.equal(renders.length,n);assert.equal(notices.length,0);assert.equal(loginCalls,0);assert.equal(elements['dialog-title'].textContent,'Expense B');assert.equal(form.isConnected,false);
  }else if(scenario==='search-order'){await read('A');const form=await action('settle'),first=click('candidate-search'),r1=requests.at(-1),second=click('candidate-search'),r2=requests.at(-1);response(r2,candidates('B'));await second.promise;response(r1,candidates('A'));await first.promise;
    const p=submit(form,settleValues()),body=JSON.parse(requests.at(-1).options.body);assert.equal(body.entry_id,'cash-B','Last requested search owns selected candidates');assert.equal(body.entry_version,13);await finishWrite(p);
  }else if(scenario.startsWith('write-late:')){const outcome=scenario.split(':')[1];await read('A');const form=await action('close'),p=submit(form),write=requests.at(-1);await read('B');const n=requests.length,count=renders.length;
    response(write,outcome==='ok'?row('A'):{detail:'迟到提交错误'},outcome==='ok'?200:outcome==='auth'?401:500);await p.promise;assert.equal(requests.length,n);assert.equal(renders.length,count);assert.equal(notices.length,0);assert.equal(loginCalls,0);assert.equal(elements['dialog-title'].textContent,'Expense B');
  }else if(scenario==='upload-presend-close'){await read('A');const form=await action('upload');let release;const file={name:'Synthetic.txt',size:4,arrayBuffer:()=>new Promise(resolve=>release=resolve)},p=submit(form,[['original',file],['reason','Synthetic original']]);await tick();const n=requests.length;elements.detail.close();release(Buffer.from('fake'));await tick();assert.equal(requests.length,n,'Closed form while reading file cannot POST');await p.promise;assert.equal(notices.length,0);
  }else if(scenario==='receipt-late'){await read('A');const p=click('receipt','receipt-A'),request=requests.at(-1);await read('B');const count=renders.length;response(request,{running:false});await p.promise;assert.equal(renders.length,count);assert.equal(elements['dialog-title'].textContent,'Expense B');assert.equal(notices.length,0);
  }else if(scenario==='reminder-late'){const p=UI.openFromReminder('A',true),request=requests.at(-1);invalidate('page');const n=requests.length,count=renders.length;response(request,[]);await p;assert.equal(requests.length,n);assert.equal(renders.length,count);assert.equal(notices.length,0);
  }else if(scenario==='current-error'){const p=click('open','A');response(requests.at(-1),{detail:'内部细节 PROBE-RAW'},500);await p.promise;assert.equal(notices.length,1);assert.doesNotMatch(notices[0].message,/PROBE-RAW|内部细节/);assert.match(notices[0].message,/重试|刷新/);
  }else if(scenario.startsWith('action:')){const name=scenario.split(':')[1];await read('A');const form=await action(name);let values=common();if(name==='release')values.push(['allocation_id','allocation-A']);
    if(name==='approve'){form.decisions[0].fields.approved_amount.value='60.00';form.decisions[0].fields.reason.value='Synthetic reduction';}
    const p=submit(form,values,name),write=requests.at(-1),body=JSON.parse(write.options.body);assert.equal(write.path,base+'/A/'+name);assert.equal(body.version,4);assert.equal(body.confirmed,true);assert.deepEqual(body.evidence_ids,['proof-A']);
    if(['submit','approve','close'].includes(name))assert.equal(body.check_fingerprint,'fingerprint-A');else assert.equal('check_fingerprint' in body,false);
    if(name==='approve')assert.deepEqual(body.amounts,[{key:'line-A',amount:'60.00',reason:'Synthetic reduction'}]);if(name==='release')assert.equal(body.allocation_id,'allocation-A');await finishWrite(p);
  }else if(scenario==='edit-payload'||scenario==='new-payload'){await read('A');const isNew=scenario==='new-payload',form=await action(isNew?'new':'edit'),values=[['code','CODE-A'],['title','Checked expense'],['claimant_kind','self'],['claimant','Owner A'],['submitted_on','2026-10-14'],['due','2026-10-20'],['purpose','Checked purpose'],...common()];
    if(isNew){form.lines[0].fields.expense_on.value='2026-10-14';form.lines[0].fields.category.value='Travel';form.lines[0].fields.merchant.value='Merchant A';form.lines[0].fields.description.value='Fictional expense';form.lines[0].fields.amount.value='80.00';form.lines[0].fields.exception_reason.value='Fictional no invoice';}
    const p=submit(form,values),write=requests.at(-1),body=JSON.parse(write.options.body);assert.equal(write.path,isNew?base:base+'/A/edit');assert.equal(body.facts.title,'Checked expense');assert.equal(body.facts.lines[0].amount,'80.00');assert.equal(body.facts.currency,'CNY');
    if(isNew){assert.equal(body.synthetic,true);assert.equal('version' in body,false);}else {assert.equal(body.version,4);assert.equal(body.facts.lines[0].receipt_id,'receipt-A');assert.deepEqual(body.evidence_ids,['proof-A']);}await finishWrite(p);
  }else if(scenario==='candidate-search-stable'){await read('A');const form=await action('settle'),p=click('candidate-search');response(requests.at(-1),candidates('B'));await p.promise;const write=submit(form,settleValues()),body=JSON.parse(requests.at(-1).options.body);assert.equal(body.version,4);assert.equal(body.entry_id,'cash-B');assert.equal(body.entry_version,13);assert.equal(form.querySelector('[name=amount]').max,'80');await finishWrite(write);
  }else if(scenario==='upload-payload'||scenario==='upload-retry'){await read('A');const form=await action('upload'),file={name:'Synthetic 原件.txt',size:4,arrayBuffer:async()=>Buffer.from('fake')},p=submit(form,[['original',file],['reason','Synthetic original']]);await tick();const write=requests.at(-1);assert.equal(write.path,base+'/A/originals');assert.equal(write.options.headers['X-Record-Version'],'4');assert.equal(write.options.headers['X-CSRF-Token'],'synthetic-owner-1');assert.equal(write.options.headers['X-File-Name'],encodeURIComponent(file.name));assert.deepEqual([...new Uint8Array(write.options.body)],[102,97,107,101]);
    if(scenario==='upload-retry'){write.reject(new Error('Unknown upload outcome'));await p.promise;input(form);const retry=submit(form,[['original',{name:'Changed.txt',size:8,arrayBuffer:async()=>Buffer.from('different')}],['reason','Changed reason']]);await tick();const second=requests.at(-1);assert.deepEqual(second.options.headers,write.options.headers);assert.equal(second.options.body,write.options.body);await finishWrite(retry);}else await finishWrite(p);
  }else if(scenario==='write-json-late'){await read('A');const form=await action('close'),p=submit(form),write=requests.at(-1);let release;write.resolve({ok:true,status:200,json:()=>new Promise(resolve=>release=resolve)});await tick();await read('B');const n=requests.length,count=renders.length;release(row('A'));await p.promise;assert.equal(requests.length,n);assert.equal(renders.length,count);assert.equal(notices.length,0);
  }else if(scenario==='known-rejection-edit'){await read('A');const form=await action('close'),p=submit(form),first=requests.at(-1);response(first,{detail:'Synthetic rejection'},409);await p.promise;const values=common();values.find(v=>v[0]==='note')[1]='Corrected after explicit rejection';input(form);const retry=submit(form,values),second=requests.at(-1);assert.notEqual(JSON.parse(second.options.body).key,JSON.parse(first.options.body).key);assert.equal(JSON.parse(second.options.body).note,'Corrected after explicit rejection');await finishWrite(retry);
  }else if(scenario==='list-late'){const p=UI.render(),request=requests.at(-1);invalidate('page');const html=elements.content.innerHTML;response(request,[value('A')]);await p;assert.equal(elements.content.innerHTML,html);assert.equal(notices.length,0);
  }else if(scenario.startsWith('candidate-invalid:')){const mode=scenario.split(':')[1];await read('A');const form=await action('settle'),values=settleValues();if(mode==='missing')values.splice(values.findIndex(v=>v[0]==='candidate'),1);else values.find(v=>v[0]==='candidate')[1]=mode==='blank'?'':mode==='negative'?'-1':mode==='overflow'?'9':'0junk';const n=requests.length,p=submit(form,values);await p.promise;assert.equal(requests.length,n,'An explicit valid candidate selection is required');assert.equal(notices.length,1);
  }else if(scenario==='settle-unknown-retry'){await read('A');const form=await action('settle'),p=submit(form,settleValues()),first=requests.at(-1);response(first,{detail:'Synthetic ambiguous server failure'},500);await p.promise;const n=requests.length,search=click('candidate-search');await search.promise;assert.equal(requests.length,n,'Unknown command must not silently change matched candidates');const changed=settleValues();changed.find(v=>v[0]==='amount')[1]='70.00';input(form);const retry=submit(form,changed),second=requests.at(-1);assert.equal(second.options.body,first.options.body);await finishWrite(retry);
  }else if(scenario==='new-double'||scenario==='new-retry'){const form=await action('new'),values=[['code','NEW-TEST'],['title','New expense'],['claimant_kind','self'],['claimant','Owner A'],['submitted_on','2026-10-14'],['due','2026-10-20'],['purpose','New synthetic purpose']];form.lines[0].fields.amount.value='80.00';const p=submit(form,values),first=requests.at(-1),n=requests.length;
    if(scenario==='new-double'){const repeated=submit(form,values);assert.equal(requests.length,n);await repeated.promise;await finishWrite(p);}else {first.reject(new Error('Synthetic unknown create result'));await p.promise;values.find(v=>v[0]==='title')[1]='Changed after unknown create';input(form);const retry=submit(form,values),second=requests.at(-1);assert.equal(first.options.body,second.options.body);await finishWrite(retry);}
  }else if(scenario==='source-edit-retain'||scenario==='source-edit-clear'||scenario==='source-new'){const isNew=scenario==='source-new';if(!isNew)await readDuplicate();const form=await action(isNew?'new':'edit'),line=form.lines[0];
    assert(line.fields.source_reference&&line.fields.source_amount,'Actual edit/new form must render the declared source inputs');
    if(scenario==='source-edit-retain'){assert.equal(line.fields.source_reference.value,'TRIP-TEST-1');assert.equal(line.fields.source_amount.value,'120.00');}
    if(isNew){line.fields.source_reference.value='NEW-TRIP';line.fields.source_amount.value='100.00';line.fields.amount.value='80.00';}
    if(scenario==='source-edit-clear'){line.fields.source_reference.value='';line.fields.source_amount.value='';}
    const p=submit(form,[['code','CODE-A'],['title','Source expense'],['claimant_kind','self'],['claimant','Owner A'],['submitted_on','2026-10-14'],['due','2026-10-20'],['purpose','Checked source'],...common()]),body=JSON.parse(requests.at(-1).options.body),saved=body.facts.lines[0];
    assert.equal(saved.source_reference,isNew?'NEW-TRIP':scenario==='source-edit-clear'?'':'TRIP-TEST-1');assert.equal(saved.source_amount,isNew?'100.00':scenario==='source-edit-clear'?null:'120.00');await finishWrite(p);
  }else if(scenario.startsWith('duplicate:')){const mode=scenario.split(':')[1],legacy=mode==='legacy',basis=await readDuplicate(!legacy,legacy?'approved':'draft');
    assert.match(elements['dialog-body'].innerHTML,/CODE-B/);if(!legacy)assert.match(elements['dialog-body'].innerHTML,/TRIP-TEST-1/);
    const form=await action('review-duplicates'),decision=form.duplicates[0];assert.equal(decision.fields.conclusion.value,'','Human decision must not be preselected');assert.equal(decision.fields.reason.value,'','Human rationale must not be invented');
    if(['blank','incomplete','unconfirmed','waive','index'].includes(mode)){if(mode==='incomplete')form.duplicates=[];if(mode==='index')decision.dataset.duplicate='0junk';if(mode==='waive')decision.fields.conclusion.value='different_expense';if(mode==='unconfirmed')decision.fields.conclusion.value='same_source_split';if(['waive','unconfirmed','index'].includes(mode))decision.fields.reason.value='本人核对完整合成原件，但不允许伪造有效确认。';const n=requests.length,p=submit(form,mode==='unconfirmed'?common().filter(v=>v[0]!=='confirmed'):common());await p.promise;assert.equal(requests.length,n,'Unreviewed/incomplete candidates cannot POST');assert.equal(notices.length,1);}
    else if(mode==='detached'||mode==='closed'){if(mode==='detached')await read('B');else elements.detail.close();const n=requests.length,p=submit(form);await p.promise;assert.equal(requests.length,n);}
    else {
      decision.fields.conclusion.value=legacy?'different_expense':'same_source_split';decision.fields.reason.value='本人对照完整虚构原件核对，说明此项合成费用来源。';
      if(mode==='basis'){basis.fingerprint='changed';basis.duplicate_check.fingerprint='d'.repeat(64);basis.duplicate_check.candidates[0].candidate_fingerprint='e'.repeat(64);basis.reimbursement.version=88;}
      const p=submit(form),write=requests.at(-1),body=JSON.parse(write.options.body);assert.equal(write.path,base+'/A/review-duplicates');assert.equal(body.version,4);assert.equal(body.check_fingerprint,'fingerprint-A');assert.equal(body.duplicate_fingerprint,'a'.repeat(64));assert.deepEqual(body.evidence_ids,['proof-A']);assert.equal(body.confirmed,true);assert.deepEqual(body.decisions,[{line_key:'line-A',other_claim_id:'B',other_line_key:'line-B',candidate_fingerprint:'c'.repeat(64),conclusion:legacy?'different_expense':'same_source_split',reason:'本人对照完整虚构原件核对，说明此项合成费用来源。'}]);
      if(mode==='late'){await read('B');const n=requests.length,count=renders.length;response(write,row('A'));await p.promise;assert.equal(requests.length,n);assert.equal(renders.length,count);assert.equal(notices.length,0);}
      else if(mode==='retry'){write.reject(new Error('Unknown review outcome'));await p.promise;decision.fields.reason.value='用户修改输入，但原未知请求必须保持一致。';input(form);const retry=submit(form),second=requests.at(-1);assert.equal(second.options.body,write.options.body);await finishWrite(retry);}
      else await finishWrite(p);
    }
  }else if(scenario.startsWith('duplicate-proof:')){const kind=scenario.split(':')[1],c=duplicateValue(),candidate=c.duplicate_check.candidates[0];
    if(kind==='missing')delete candidate.shared_proof_sha256;
    else if(kind==='empty')candidate.shared_proof_sha256=[];
    else if(kind==='shared')candidate.shared_proof_sha256=['b'.repeat(64)];
    else if(kind==='wrong-type')candidate.shared_proof_sha256='b'.repeat(64);
    else if(kind==='bad-digest')candidate.shared_proof_sha256=['not-a-content-hash'];
    else throw Error('Unknown proof case');
    const p=UI.open('A');response(requests.at(-1),c);await p;
    assert.match(elements['dialog-body'].innerHTML,/同一笔来源的拆分/,'Declared source classification must remain visible without shared originals');
    assert.match(elements['dialog-body'].innerHTML,/CODE-B/);
    if(kind==='shared')assert.match(elements['dialog-body'].innerHTML,/原始依据内容相同/);
    else assert.doesNotMatch(elements['dialog-body'].innerHTML,/原始依据内容相同/,'Missing, empty or invalid proof list must not assert identical original contents');
    assert.equal(requests.length,1,'Display checks must not write or fetch unrelated records');
  }else if(scenario==='duplicate-structured-approved'){await readDuplicate(true,'approved');assert.doesNotMatch(elements['dialog-body'].innerHTML,/data-exp="review-duplicates"/);assert.match(elements['dialog-body'].innerHTML,/先退回修改/);const n=requests.length;await click('review-duplicates').promise;assert.equal(requests.length,n);
  }else if(scenario==='duplicate-history'){const c=duplicateValue(),review={action:'review-duplicates',actor:'Fictional owner',occurred_on:'2026-10-14',note:'Synthetic checked review',decisions:[{line_key:'line-A',other_claim_id:'B',other_line_key:'line-B',conclusion:'same_source_split',reason:'历史意见与当前核对均只来自合成本人输入。'}],candidates:c.duplicate_check.candidates};c.duplicate_check.current_review=review;c.duplicate_check.status='reviewed';c.reimbursement.data.history=[review];const p=UI.open('A');response(requests.at(-1),c);await p;assert.match(elements['dialog-body'].innerHTML,/Fictional owner/);assert.match(elements['dialog-body'].innerHTML,/历史意见与当前核对/);assert.match(elements['dialog-body'].innerHTML,/旧批准与办理历史/);
  }else throw Error('Unknown scenario '+scenario);
}
run().then(()=>console.log(JSON.stringify({scenario,result:'PASS',origins,requests:requests.map(({path,options})=>({path,method:options.method})),renders:renders.map(v=>v.title),notices,login_calls:loginCalls,refresh_calls:refreshCalls,actual_entire_reimbursement_ui:true,actual_app_api_and_openDialog:true,not_a_browser:true,real_network_calls:0}))).catch(error=>{console.log(JSON.stringify({scenario,result:'FAIL',error:error.message,origins,renders:renders.map(v=>v.title),notices,actual_entire_reimbursement_ui:true,actual_app_api_and_openDialog:true,not_a_browser:true,real_network_calls:0}));console.error(error.stack);process.exitCode=1;});
