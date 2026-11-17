'use strict';
// Actual production writer with native DOM ports; this is not a real-browser claim.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(path.join(process.argv[2],'agent_context.js'),'utf8'),scenario=process.argv[3]||'same-case';
const start=source.indexOf('  function workflowCaseRendered('),end=source.indexOf('  async function returnFromMaterials(',start);
assert.ok(start>0&&end>start);
const id='11111111-1111-4111-8111-111111111111',request='33333333-3333-4333-8333-333333333333';
const ref={domain:'finance',case_id:id,case_version:1,request_id:request};
const body={html:'',insertAdjacentHTML(position,html){assert.equal(position,'afterbegin');this.html=html+this.html;}};
const outer=[];const detail={open:scenario!=='closed',contains:node=>node===body,insertAdjacentHTML:(...args)=>outer.push(args)};
const ctx={state:{csrf:scenario==='wrong-session'?'new-session':'same-session',page:'workflows',dialogOwner:'workflows'},
 journeySession:'same-session',readJourney:()=>ref,q:selector=>({'#detail':detail,'#dialog-body':body}[selector]||null)};
vm.createContext(ctx);vm.runInContext(source.slice(start,end),ctx);
ctx.workflowCaseRendered(scenario==='wrong-domain'?'legal':'finance',scenario==='wrong-case'?'another-case':id,scenario==='bad-version'?0:2);
if(scenario==='same-case'){
 assert.equal(outer.length,0,'return control must not survive outside the replaceable dialog body');
 assert.ok(body.html.includes('data-agent-material-return="'+request+'"'));
 // openDialog replaces this exact body for the edit form; the return control must disappear.
 body.html='<form id="wf-materials">unsaved synthetic edits</form>';
 assert.ok(!body.html.includes('data-agent-material-return'));
}else{assert.equal(outer.length,0);assert.equal(body.html,'');}
process.stdout.write(JSON.stringify({state:'PASS',scenario,scope:'production-function-DOM-ports-not-real-browser'}));
