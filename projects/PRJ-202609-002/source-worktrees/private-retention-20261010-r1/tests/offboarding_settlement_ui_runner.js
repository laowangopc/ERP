/* Execute the real UI module and workbench notice; browser integration is separate. */
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert');
const scenario=process.argv[2];assert(['empty-and-error','stale-and-readonly'].includes(scenario));
const web=path.resolve(__dirname,'../web'),main=fs.readFileSync(path.join(web,'app.js'),'utf8');
const start=main.indexOf('function notice(message, error=false){'),end=main.indexOf('\nasync function api(',start);
let html='',fail=false;
const listeners={},nodes={'#notice':{textContent:'',className:''},'#detail':{open:true,scrollTop:20},'#dialog-error':{textContent:''}};
const employee={id:'employee-owned',data:{code:'TEST-OWNED',name:'测试同名员工',status:'offboarding',end:'2026-09-14'}};
const check={plan_id:'owned-plan',source_fingerprint:'current-source',totals:{salary:'0.00',compensation:'200.00',loan:'0.00'},
  financial:[{id:'obligation-owned',category:'compensation',title:'测试本人补偿',code:'TEST-OB',status:'closed',ready:true,amount:'200.00',net:'200.00',remaining:'0.00'}],
  payroll:[],problems:[],ready:false,notice:'请核对未登记欠款'};
const plan={record:{id:'owned-plan',version:2,data:{items:[],review:null,history:[]}},originals:[{id:'owned-original',filename:'测试依据 <检查>.txt',reason:'测试人工确认'}]};
const context=vm.createContext({api:async endpoint=>{
  if(fail){const error=Error('private implementation');error.status=503;throw error;}
  if(endpoint.endsWith('/settlement-check'))return check;
  if(endpoint.startsWith('/api/people/employment/'))return {employee};
  if(endpoint==='/api/people/settlements/owned-plan')return plan;
  throw Error('Unexpected API call '+endpoint);
},esc:value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;'),
  summary:rows=>rows.map(row=>row.join(':')).join(';'),$:selector=>nodes[selector]||null,
  openDialog:(_,body)=>{html=body;nodes['#dialog-error'].textContent='';},
  document:{addEventListener:(type,callback)=>(listeners[type]||=[]).push(callback)},
  state:{},refresh:async()=>{},showDetail:()=>{},confirmCheck:'<input name="confirmed" type="checkbox" required>',
  Map,Number,Object,Error});
vm.runInContext(main.slice(start,end),context);
vm.runInContext(fs.readFileSync(path.join(web,'offboarding_settlement.js'),'utf8'),context);
const target={dataset:{settlementOpen:employee.id},disabled:false,isConnected:true};
const click=async()=>{for(const listener of listeners.click)await listener({target:{closest:()=>target}})};
(async()=>{
  await click();
  assert.equal((html.match(/name="amount"/g)||[]).length,3);
  assert.equal((html.match(/step="0.01" required value=""/g)||[]).length,3,'New amounts were silently initialized to zero');
  assert(html.includes('测试依据 &lt;检查&gt;.txt'));
  assert(html.includes('200.00 元')&&html.includes('打开原往来单'));
  assert(!html.includes('current-source'));
  fail=true;await click();assert(nodes['#notice'].textContent.includes('重试'));assert(!nodes['#notice'].textContent.includes('private'));
  assert(!target.disabled);
  fail=false;await click();assert.equal(nodes['#notice'].textContent,'');assert.equal(nodes['#dialog-error'].textContent,'');
  if(scenario==='stale-and-readonly'){
    vm.runInContext('OffboardingSettlementUI.reset()',context);
    plan.record.data.items=['salary','compensation','loan'].map(category=>({category,amount:category==='compensation'?'200.00':'0.00',original_id:'owned-original',reference:'测试依据',explanation:'测试明确人工核对',original:{filename:'测试原件.txt'}}));
    plan.record.data.review={source_fingerprint:'old-source',note:'测试原核对记录'};
    await click();assert(html.includes('清单有变化'));assert(html.includes('value="200.00"'));
    employee.data.status='departed';await click();assert(html.includes('查看')||html.includes('已保存的三项核对'));
    assert(!html.includes('id="settlement-review"')&&!html.includes('id="settlement-upload"')&&!html.includes('new-financial'));
    assert(html.includes('测试原核对记录')&&html.includes('200.00 元'));
  }
  console.log(JSON.stringify({state:'PASS',scenario,actual_module:true,actual_notice:true}));
})().catch(error=>{console.error(error.stack);process.exitCode=1});
