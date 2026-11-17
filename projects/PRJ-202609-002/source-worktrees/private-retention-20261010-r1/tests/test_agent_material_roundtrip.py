"""Material handoff: real production functions plus real native HTTP, not browser/SDK claims."""
import json
from pathlib import Path
from contextlib import closing
import shutil
import subprocess
from uuid import uuid4
import pytest
from tests.test_harness_sessions import controller,begin,ask
from tests.test_harness_case_tools import DOMAINS,selected,tool_client
from tests.test_workflows import post,command

ROOT=Path(__file__).resolve().parents[1]
CASE='11111111-1111-4111-8111-111111111111'
CONVERSATION='22222222-2222-4222-8222-222222222222'

def node(script,*arguments):
    executable=shutil.which('node');assert executable,'Reuse the pinned installed Node runtime.'
    result=subprocess.run([executable,'-e',script,str(ROOT/'web'),*arguments],capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    actual=json.loads(result.stdout);assert actual['state']=='PASS'
    assert actual['scope']=='production-functions-with-mocked-dependencies-not-browser-or-SDK'

REFERENCE_SCRIPT=r'''
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(path.join(process.argv[1],'agent_context.js'),'utf8'),scenario=process.argv[2];
const begin=source.indexOf('  function checkedJourney('),end=source.indexOf('  function readJourney(',begin);
const idBegin=source.indexOf('  const isId='),idEnd=source.indexOf('\n',idBegin);
assert.ok(begin>0&&end>begin&&idBegin>0&&idEnd>idBegin);
const ctx={names:{finance:'财务',legal:'法务',people:'人力',admin:'行政'}};vm.createContext(ctx);
vm.runInContext(source.slice(idBegin,idEnd)+'\n'+source.slice(begin,end),ctx);
const value={version:1,request_id:'33333333-3333-4333-8333-333333333333',domain:'finance',
 case_id:'11111111-1111-4111-8111-111111111111',case_version:2};
let valid=false;
if(scenario.startsWith('valid:')){
 const [,role,kind]=scenario.split(':');value.domain=role;valid=true;
 if(kind!=='none'){value.conversation_id='22222222-2222-4222-8222-222222222222';value.conversation_kind=kind;}
}else if(scenario.startsWith('extra:'))value[scenario.slice(6)]='SYNTHETIC-NEVER-STORE';
else if(scenario==='wrong-role')value.domain='admin/../legal';
else if(scenario==='array-role')value.domain=['finance'];
else if(scenario==='array-id')value.case_id=[value.case_id];
else if(scenario==='wrong-id')value.case_id='../../other';
else if(scenario==='missing-id')delete value.case_id;
else if(scenario==='zero-version')value.case_version=0;
else if(scenario==='string-version')value.case_version='2';
else if(scenario==='wrong-schema')value.version=2;
else if(scenario==='unknown-kind'){value.conversation_id='22222222-2222-4222-8222-222222222222';value.conversation_kind='automatic';}
else if(scenario==='kind-no-id')value.conversation_kind='harness';
else if(scenario==='id-no-kind')value.conversation_id='22222222-2222-4222-8222-222222222222';
else if(scenario==='bad-request-id')value.request_id='not-a-request';
else throw Error('unknown scenario');
const answer=ctx.checkedJourney(value);assert.equal(Boolean(answer),valid);
if(valid){assert.deepEqual(JSON.parse(JSON.stringify(answer)),value);assert.notEqual(answer,value);}
process.stdout.write(JSON.stringify({state:'PASS',scope:'production-functions-with-mocked-dependencies-not-browser-or-SDK'}));
'''

@pytest.mark.parametrize('scenario',[
    *(f'valid:{role}:{kind}' for role in DOMAINS for kind in ('none','harness','local')),
    *('extra:'+key for key in ('question','draft','token','csrf','allow_cloud','source_token')),
    'wrong-role','array-role','array-id','wrong-id','missing-id','zero-version','string-version','wrong-schema',
    'unknown-kind','kind-no-id','id-no-kind','bad-request-id'])
def test_actual_material_reference_never_persists_questions_credentials_or_grants(scenario):
    node(REFERENCE_SCRIPT,scenario)

HARNESS_SCRIPT=r'''
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(path.join(process.argv[1],'harness.js'),'utf8'),scenario=process.argv[2];
const start=source.indexOf('  async function prepareMaterials('),end=source.indexOf('  function render(',start);
assert.ok(start>0&&end>start);const id='11111111-1111-4111-8111-111111111111',cid='22222222-2222-4222-8222-222222222222';
const panel={},calls=[],messages=[];let visible=true,grants=true;
const saved={id:cid,domain:'finance',case:{id},version:2,read_only:true,active:false,busy:false,active_elsewhere:false};
const ctx={domain:'finance',selectedId:id,epoch:1,busy:false,deciding:false,loading:false,contextTask:null,turnKey:'old',questionAtKey:'old',caseLoad:null,
 conversation:{...saved,active:true},history:[saved],domains:['finance','legal','people','admin'],
 document:{querySelector:()=>panel},visible:()=>visible,selectedCase:()=>({id}),q:()=>({value:'SYN-UNSENT-DRAFT'}),
 base:()=>'/api/agents/'+ctx.domain+'/harness-conversations',
 crypto:{randomUUID:()=> '44444444-4444-4444-8444-444444444444'},paint:()=>{},tell:text=>messages.push(text),clearConsent:()=>grants=false,
 call:async(url,body)=>{calls.push({url,body});if(url.endsWith('/close')){
   if(scenario==='stale-view')visible=false;
   if(scenario==='changed-lock'){ctx.epoch++;ctx.contextTask={id:'new-owner'};}
   if(scenario==='close-response-lost')throw Error('synthetic after-commit response loss');return {closed:true};
 }return {...saved,active:scenario==='close-still-active',domain:scenario==='wrong-close-owner'?'legal':'finance'};},
 selectDomain:async next=>{ctx.domain=next;return true;},selectCase:async selected=>{calls.push({select:selected});ctx.selectedId=selected;return true;}
};
if(scenario==='no-conversation')ctx.conversation=null;
if(scenario==='inactive')ctx.conversation=saved;
if(scenario==='busy')ctx.busy=true;
if(scenario==='deciding')ctx.deciding=true;
if(scenario==='loading')ctx.loading=true;
if(scenario==='locked')ctx.contextTask={id:'existing-owner'};
if(scenario==='elsewhere')ctx.conversation={...saved,active:false,active_elsewhere:true};
vm.createContext(ctx);vm.runInContext(source.slice(start,end),ctx);
(async()=>{
 if(scenario.startsWith('restore-')){
  ctx.conversation=null;
  if(scenario==='restore-missing')ctx.history=[];
  if(scenario==='restore-foreign')ctx.history=[{...saved,case:{id:'another-case'}}];
  if(scenario==='restore-elsewhere')ctx.history=[{...saved,active_elsewhere:true}];
  if(scenario==='restore-loading'){
   ctx.loading=true;let release;ctx.caseLoad=new Promise(done=>release=done);
   const pending=ctx.restoreMaterialCase('finance',id,cid);await Promise.resolve();assert.equal(calls.length,0);
   ctx.loading=false;release();const result=await pending;assert.equal(result.conversation_restored,true);
  }else{
   const result=await ctx.restoreMaterialCase('finance',id,cid);
   assert.equal(result.case_restored,true);assert.equal(result.conversation_restored,scenario==='restore-current');
  }
  assert.equal(grants,false);assert.ok(calls.every(row=>!row.url),'restoring must not issue any request or resume grant');
  if(['restore-missing','restore-foreign','restore-elsewhere'].includes(scenario))assert.equal(ctx.conversation,null);
 }else{
  const result=await ctx.prepareMaterials();
  const blocked=['busy','deciding','loading','locked','elsewhere'].includes(scenario);
  if(blocked){assert.equal(result,null);assert.equal(calls.length,0);}
  else if(['stale-view','changed-lock','close-still-active','wrong-close-owner'].includes(scenario)){
   assert.equal(result,null);assert.equal(calls.filter(row=>row.url?.endsWith('/close')).length,1);
   if(scenario==='changed-lock')assert.equal(ctx.contextTask.id,'new-owner');
  }else{
   assert.equal(result.reference.domain,'finance');assert.equal(result.reference.case_id,id);assert.equal(result.draft,'SYN-UNSENT-DRAFT');
   assert.equal('draft' in result.reference,false);assert.equal(grants,false);
   const writes=calls.filter(row=>row.body!==undefined);assert.equal(writes.length,['no-conversation','inactive'].includes(scenario)?0:1);
   if(scenario!=='no-conversation'){assert.equal(result.reference.conversation_id,cid);assert.equal(ctx.conversation.active,false);}
   else assert.equal('conversation_id' in result.reference,false);
  }
 }
 process.stdout.write(JSON.stringify({state:'PASS',scope:'production-functions-with-mocked-dependencies-not-browser-or-SDK'}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''

@pytest.mark.parametrize('scenario',['active','inactive','no-conversation','close-response-lost','close-still-active',
    'wrong-close-owner','stale-view','changed-lock','busy','deciding','loading','locked','elsewhere',
    'restore-current','restore-missing','restore-foreign','restore-elsewhere','restore-loading'])
def test_actual_harness_material_handoff_revokes_and_restores_only_exact_history(scenario):
    node(HARNESS_SCRIPT,scenario)

STRICT_SCRIPT=r'''
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(path.join(process.argv[1],'app.js'),'utf8'),scenario=process.argv[2];
const start=source.indexOf("async function loadAgentConversation(preferredId=''){");
const end=source.indexOf('\nfunction renderAgentWorkflowProposals(',start);assert.ok(start>0&&end>start);
const choice={value:''},form={},target={},guide={conversation:null},calls=[];let current=true;
const owner={form,domain:'finance',caseId:'case-owner',choice,target,isCurrent:()=>current};
const ctx={agentGuide:guide,agentConversationContext:()=>owner,$:()=>({}),esc:value=>String(value),
 WorkflowUI:{recordDate:value=>value},renderAgentConversation:row=>{target.rendered=row?.id||null;},validAgentConversation:()=>true,notice:()=>{},
 api:async url=>{calls.push(url);if(url.includes('?case_id=')){
   if(scenario==='late')current=false;
   return [{id:'other-history',case_id:'case-owner',last_at:'2026-10-16',turn_count:1},
    ...(scenario==='present'?[{id:'original-history',case_id:'case-owner',last_at:'2026-10-01',turn_count:1}]:[])];
 }return {id:url.split('/').at(-1),case:{id:'case-owner'},data:{turns:[]}};}};
vm.createContext(ctx);vm.runInContext(source.slice(start,end),ctx);
ctx.loadAgentConversation('original-history',scenario!=='legacy-default').then(result=>{
 if(scenario==='present'){assert.equal(result,true);assert.equal(guide.conversation.id,'original-history');assert.equal(target.rendered,'original-history');}
 else if(scenario==='legacy-default'){assert.equal(result,true);assert.equal(guide.conversation.id,'other-history');}
 else{assert.equal(result,false);assert.equal(guide.conversation,null);assert.equal(calls.length,1);}
 process.stdout.write(JSON.stringify({state:'PASS',scope:'production-functions-with-mocked-dependencies-not-browser-or-SDK'}));
}).catch(error=>{console.error(error.stack);process.exitCode=1;});
'''

@pytest.mark.parametrize('scenario',['present','missing','late','legacy-default'])
def test_actual_local_history_strict_return_never_picks_another_conversation(scenario):
    node(STRICT_SCRIPT,scenario)

@pytest.mark.parametrize('scenario',['same-case','wrong-case','wrong-domain','wrong-session','closed','bad-version'])
def test_actual_material_return_control_is_removed_while_editing_and_owner_bound(scenario):
    executable=shutil.which('node');assert executable
    result=subprocess.run([executable,str(Path(__file__).with_name('agent_material_view_runner.js')),str(ROOT/'web'),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)=={'state':'PASS','scenario':scenario,'scope':'production-function-DOM-ports-not-real-browser'}

@pytest.mark.parametrize('domain',DOMAINS)
def test_native_material_update_preserves_same_history_and_requires_new_explicit_resume(controller,domain):
    c,app,root,workers=controller
    row=selected(c,domain);session=begin(c,row,domain);first=ask(c,session,domain)
    token=workers[-1].values['token']
    post(c,f'/api/agents/{domain}/harness-conversations/{session["id"]}/close',{})
    closed=c.get(f'/api/agents/{domain}/harness-conversations/{session["id"]}').json()
    assert closed['id']==first['id'] and not closed['active'] and not closed['busy']
    assert not app.state.harness_sessions.bindings
    with closing(tool_client(app,{'token':token})) as old:
        assert old.get(f'/api/harness-workflows/{domain}/context').status_code==401
    updated=post(c,f'/api/workflows/{domain}/cases/{row["id"]}/materials',command(row,materials={'amount':'129.50'},reason='合成材料补齐',confirmed=True))
    assert updated['id']==row['id'] and updated['version']>row['version']
    saved=c.get(f'/api/agents/{domain}/harness-conversations/{session["id"]}').json()
    assert saved['id']==session['id'] and saved['case']['id']==updated['id']
    assert len(saved['turns'])==1 and saved['turns'][0]['needs_recheck'] and not saved['active']
    assert not app.state.harness_sessions.bindings
    path=f'/api/agents/{domain}/harness-conversations/{session["id"]}/resume'
    body=dict(version=saved['version'],case_version=row['version'],confirmed=True,key=str(uuid4()),synthetic=True)
    post(c,path,body,409)
    resumed=post(c,path,{**body,'case_version':updated['version'],'key':str(uuid4())})
    assert resumed['id']==session['id'] and resumed['active']
    second=ask(c,resumed,domain,question='材料已补齐，现在下一步是什么？')
    assert len(second['turns'])==2 and second['turns'][0]['needs_recheck'] and not second['turns'][1]['needs_recheck']
    unchanged=c.get(f'/api/workflows/{domain}/cases/{row["id"]}').json()
    assert unchanged['version']==updated['version'] and unchanged['data']['steps']==updated['data']['steps']
    assert len(c.get(f'/api/agents/{domain}/harness-conversations?case_id={row["id"]}').json())==1
    post(c,f'/api/agents/{domain}/harness-conversations/{session["id"]}/close',{})
    assert not app.state.harness_sessions.bindings
