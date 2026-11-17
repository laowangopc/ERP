'use strict';
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const stockSource=fs.readFileSync(process.argv[2],'utf8'),appSource=fs.readFileSync(process.argv[3],'utf8');
const id='11111111-1111-4111-8111-111111111111';
const response=()=>({item:{id,kind:'stock_item',data:{title:'虚构耗材',code:'TEST-NAV',specification:'虚构规格',unit:'件',minimum:'2',target:'10',location:'虚构位置',lots:[],history:[]}},quantity:'1',originals:[],purchases:[]});
async function run(mode){
  const dialogs=[],calls=[],state={page:'agents',renderedPage:'agents',navigationGeneration:0,csrf:'fictional-csrf'};
  const context=vm.createContext({state,console,document:{addEventListener(){}},esc:v=>String(v??''),statuses:{},
    openDialog:(...args)=>dialogs.push(args),heading(){},notice(){},
    refresh:async()=>{if(mode==='navigation-before-read'){state.page='people';state.navigationGeneration++;}},
    api:async path=>{calls.push(path);const result=response();
      if(mode==='navigation-during-read'){state.page='people';state.navigationGeneration++;}
      if(mode==='logout-during-read')state.csrf='';
      if(mode==='wrong-record')result.item.id='22222222-2222-4222-8222-222222222222';
      return result;}});
  vm.runInContext(stockSource,context,{filename:process.argv[2]});
  if(mode==='invalid-id'){
    await assert.rejects(vm.runInContext("StockUI.openFromReminder('../foreign')",context));
    assert.deepEqual(calls,[]);assert.deepEqual(dialogs,[]);return;
  }
  if(mode==='wrong-record'){
    await assert.rejects(vm.runInContext(`StockUI.openFromReminder('${id}')`,context));
    assert.deepEqual(dialogs,[]);return;
  }
  await vm.runInContext(`StockUI.openFromReminder('${id}')`,context);
  if(mode==='success'){
    assert.deepEqual(calls,['/api/admin/stock/'+id]);assert.equal(dialogs.length,1);
    assert.match(dialogs[0][0],/虚构耗材/);assert.equal(state.page,'stock');
  }else assert.deepEqual(dialogs,[]);
}
(async()=>{
  for(const mode of ['success','navigation-before-read','navigation-during-read','logout-during-read','wrong-record','invalid-id'])await run(mode);
  const start=appSource.indexOf('    if(button.dataset.agentSource){');
  const end=appSource.indexOf('    if(button.dataset.agentTemplate){',start);
  assert.ok(start>=0&&end>start);
  const opened=[];
  const click=vm.runInNewContext('(async function(button){'+appSource.slice(start,end)+'})',{
    StockUI:{openFromReminder:async ref=>opened.push(ref)}});
  await click({dataset:{agentSource:'stock',id}});assert.deepEqual(opened,[id]);
  await assert.rejects(click({dataset:{agentSource:'stock',id:'../foreign'}}));assert.deepEqual(opened,[id]);
  assert.match(appSource,/data\.domain==='admin'\?\['purchase','stock'\]/);
  assert.match(appSource,/stock:'打开耗材库存记录'/);
  assert.match(appSource,/data-page="stock">打开耗材库存逐项核对/);
  console.log(JSON.stringify({state:'NODE_NAVIGATION_CONTRACT_VERIFIED_NOT_BROWSER_QA',cases:8,actual_stock_module:process.argv[2],actual_app_consumer:process.argv[3]}));
})().catch(error=>{console.error(error);process.exitCode=1;});
