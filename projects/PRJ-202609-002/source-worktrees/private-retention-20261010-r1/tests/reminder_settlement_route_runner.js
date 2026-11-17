'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const scenario=process.argv[2];
const employeeId='employee-distinct-from-same-name-record';
const cases={settlement:{source_type:'employee',step:'offboarding_settlement',expected:['settlement',employeeId]},material:{source_type:'employee',step:'material_handover',expected:['material',employeeId,'handover']},ordinary:{source_type:'employee',step:'assignment_test',expected:['employment',employeeId]},contract:{source_type:'contract',step:'delivery',expected:['legal',employeeId]}};
assert(cases[scenario],'Unknown route scenario');
const spec=cases[scenario],calls=[],handlers={};
const row={id:'reminder-unique',data:{source_type:spec.source_type,step:spec.step,case_id:employeeId,title:'核对测试资料',case_title:'同名员工 · TEST-ROUTE',status:'open',due:'2026-09-14',level:'due',unread:true,history:[]}};
const element={innerHTML:'',textContent:'',setAttribute(){},close(){}};
const context={console,state:{page:'reminders'},esc:v=>String(v??''),heading(){},notice(){},openDialog(){},$:()=>element,setInterval(){},document:{hidden:false,addEventListener:(type,handler)=>(handlers[type]??=[]).push(handler)},api:async url=>url==='/api/reminders/status'?{running:true,failed_domains:[]}:[row],OffboardingSettlementUI:{open:async id=>calls.push(['settlement',id])},EmploymentUI:{openFromReminder:async id=>calls.push(['employment',id])},EmployeeMaterialsUI:{openFromReminder:async(id,key)=>calls.push(['material',id,key])},LegalUI:{openFromReminder:async id=>calls.push(['legal',id])}};
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../web/reminders.js'),'utf8')+'\nglobalThis.ui=ReminderUI;',context);
(async()=>{
  await context.ui.render();
  async function click(action,id=''){
    const button={dataset:{rem:action,id},disabled:false,isConnected:true};
    await handlers.click[0]({target:{closest:()=>button}});
    assert.equal(button.disabled,false,'Source action must restore its button');
  }
  await click('detail',row.id);
  await click('source');
  assert.deepEqual(calls,[spec.expected],'Actual reminders.js selected the wrong source UI');
  console.log(JSON.stringify({actual_module:true,scenario,calls,api_business_mutations:0}));
})().catch(e=>{console.error(e.stack);process.exitCode=1;});
