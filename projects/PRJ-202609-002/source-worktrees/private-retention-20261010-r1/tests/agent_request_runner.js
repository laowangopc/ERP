'use strict';
// Execute production validators, not a second implementation of their decisions.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[2],'utf8'),scenario=process.argv[3];
const anchor='return {mount,onContext,answer,templateChosen,proposalsChanged};';
assert.equal(source.split(anchor).length,2,'one real module export');
const context={window:{},document:{addEventListener(){}},console};vm.createContext(context);
vm.runInContext(source.replace(anchor,'return {checkedRef,checkedHandoff};'),context);
const {checkedRef,checkedHandoff}=context.window.AgentRequestUI;
const id=n=>`${String(n).padStart(8,'0')}-1234-4234-8234-123456789abc`;
const domain=scenario.split(':')[1]||'admin';
const ref={domain,request_key:id(1),proposal_id:id(2),template_id:id(3),subject_id:id(4)};
const pending={found:true,read_only:true,proposal:{id:id(2),domain,intent:domain+'.workflow.start',
 payload:{template_id:id(3),subject_id:id(4)},status:'pending_approval'},receipt:null,case:null};
const value=JSON.parse(JSON.stringify(pending));
if(scenario.startsWith('reference:'))assert.deepEqual(JSON.parse(JSON.stringify(checkedRef(ref))),ref);
else if(scenario.startsWith('pending:'))assert.equal(checkedHandoff(value,ref),value);
else if(scenario.startsWith('executed:')){
 value.proposal.status='executed';value.receipt={proposal_id:id(2),domain,intent:domain+'.workflow.start',status:'executed',business_result:{case_id:id(5),template_id:id(3)}};
 value.case={id:id(5),template_id:id(3),title:'合成已建事项',version:1};assert.equal(checkedHandoff(value,ref),value);
}else if(scenario.startsWith('ref-')){
 if(scenario==='ref-no-template')delete ref.template_id;
 else if(scenario==='ref-question')ref.question='SYN-PRIVATE-QUESTION';
 else if(scenario==='ref-token')ref.csrf='SYN-PRIVATE-CREDENTIAL';
 else if(scenario==='ref-domain')ref.domain='ceo';
 else if(scenario==='ref-array-id')ref.request_key=[id(1)];
 else if(scenario==='ref-path')ref.proposal_id='../outside';
 else if(scenario==='ref-no-selector'){delete ref.proposal_id;delete ref.request_key;}
 else if(scenario==='ref-subject')ref.subject_id='outside';
 else throw new Error('unknown ref scenario');
 assert.equal(checkedRef(ref),null);
}else{
 if(scenario==='not-read-only')value.read_only=false;
 else if(scenario==='wrong-domain')value.proposal.domain='people';
 else if(scenario==='wrong-intent')value.proposal.intent='admin.workflow.complete_step';
 else if(scenario==='wrong-id')value.proposal.id=id(9);
 else if(scenario==='array-id')value.proposal.id=[id(2)];
 else if(scenario==='wrong-template')value.proposal.payload.template_id=id(9);
 else if(scenario==='wrong-subject')value.proposal.payload.subject_id=id(9);
 else if(scenario==='unknown-status')value.proposal.status='maybe';
 else if(scenario==='pending-with-receipt')value.receipt={case_id:id(5)};
 else if(scenario==='false-with-receipt'){value.found=false;value.proposal=null;value.receipt={case_id:id(5)};}
 else if(scenario==='executed-no-receipt')value.proposal.status='executed';
 else if(scenario.startsWith('receipt-')){
  value.proposal.status='executed';value.receipt={proposal_id:id(2),domain,intent:domain+'.workflow.start',status:'executed',business_result:{case_id:id(5),template_id:id(3)}};
  value.case={id:id(5),template_id:id(3),title:'合成事项',version:1};
  if(scenario==='receipt-case')value.case.id=id(9);
  else if(scenario==='receipt-template')value.case.template_id=id(9);
  else if(scenario==='receipt-version')value.case.version='1';
  else if(scenario==='receipt-domain')value.receipt.domain='people';
  else if(scenario==='receipt-array-id')value.receipt.business_result.case_id=[id(5)];
  else throw new Error('unknown receipt scenario');
 }else throw new Error('unknown scenario');
 assert.throws(()=>checkedHandoff(value,ref));
}
process.stdout.write(JSON.stringify({state:'PASS',scenario,scope:'production-reference-and-receipt-validators-not-DOM'}));
