'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const [file,kind,scenario]=process.argv.slice(2),source=fs.readFileSync(file,'utf8');
const pending=[],dialogs=[];
const state={page:'people',renderedPage:'people',csrf:'SYNTHETIC',navigationGeneration:4,dialogGeneration:7};
const detail={open:false};
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const context={console,state,esc:escape,statuses:{},confirmCheck:'',today:()=> '2026-09-14',summary:()=>'',
  document:{addEventListener(){},querySelector(){return null;}},
  $:selector=>selector==='#detail'?detail:selector==='#workspace'?{hidden:false}:null,
  openDialog(title,html){dialogs.push({title,html});state.dialogGeneration++;detail.open=true;},
  notice(){},refresh:async()=>{if(state.renderedPage!==state.page){state.renderedPage=state.page;state.navigationGeneration++;}},
  api:(url,body,extra,current)=>{assert.equal(body,undefined);return new Promise(resolve=>pending.push({url,current,resolve}));}};
vm.createContext(context);vm.runInContext(source,context);
const ui=vm.runInContext(kind==='employment'?'EmploymentUI':'LaborContractUI',context);
const result=id=>kind==='employment'?{employee:{id,version:1,data:{name:'合成 '+id,code:'SYNTH',role:'测试岗位',status:'active',probation_status:'pending',probation_end:'2026-09-30',employment_history:[]}},originals:[],assignment_corrections:[]}:
  {employee:{id,name:'合成 '+id,status:'active'},items:[],candidates:[],originals:[],notice:'合成核对提示'};
async function release(entry,id){entry.resolve(entry.current&&!entry.current()?null:result(id));}
(async()=>{
  const first=ui.open('A');assert.equal(pending.length,1);
  if(scenario==='reverse'){
    const second=ui.open('B');assert.equal(pending.length,2);
    await release(pending[1],'B');await second;
    await release(pending[0],'A');await first;
    assert.equal(dialogs.length,1);assert(dialogs[0].title.includes('合成 B'));
  }else{
    if(scenario==='page')state.page='finance';
    if(scenario==='navigation')state.navigationGeneration++;
    if(scenario==='csrf')state.csrf='NEW-SYNTHETIC';
    if(scenario==='dialog'){state.dialogGeneration++;detail.open=true;}
    if(scenario==='leave-back'){state.page='finance';state.navigationGeneration++;state.page='people';state.navigationGeneration++;}
    await release(pending[0],'A');await first;
    assert.equal(dialogs.length,scenario==='normal'?1:0,'Stale native data must not open or replace a dialog');
  }
  console.log(JSON.stringify({kind,scenario,result:'PASS',native_writes:0,not_a_browser:true,dialogs:dialogs.length}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
