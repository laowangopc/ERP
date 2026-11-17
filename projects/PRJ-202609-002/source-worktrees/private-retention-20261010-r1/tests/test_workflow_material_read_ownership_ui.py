"""Public read/download continuations, using the unchanged actual-app host."""
import ast
import json
from pathlib import Path
import shutil
import subprocess

import pytest

_host_tree = ast.parse(Path(__file__).with_name('test_workflow_write_continuation_ui.py').read_text(encoding='utf-8'))
WRITE_HOST = next(ast.literal_eval(node.value) for node in _host_tree.body
                  if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'RUNNER' for target in node.targets))


HOST = WRITE_HOST.split('const templateOperation=')[0]
HOST = HOST.replace('const handlers={},requests=[],writes=[],authWrites=[],buttons=[],pending=new Map(),nodes=new Map();',
    'const handlers={},requests=[],writes=[],authWrites=[],buttons=[],pending=new Map(),nodes=new Map(),downloads=[],objectURLs=[];let bodyDeferred=null;')
HOST = HOST.replace('  focus(){}', "  click(){if(this.download)downloads.push({filename:this.download,url:this.href});}\n  append(){}\n  focus(){}")
HOST = HOST.replace('Blob,URL,structuredClone', "Blob,URL:{createObjectURL(raw){const url='synthetic-download-'+objectURLs.length;objectURLs.push({url,raw});return url;},revokeObjectURL(){}},structuredClone")
HOST = HOST.replace("data:{title:'合成办理 '+d+' '+id,status:'active',definition", "business_check:{closed_current:true,stale_steps:[],stages:{},subject:{id:'synthetic-subject',label:'合成业务对象',code:'SYNTHETIC',status:'active',kind:d==='finance'?'obligation':d==='legal'?'contract':d==='people'?'person':'asset',net:'0.00',remaining:'0.00'}},data:{binding:{id:'synthetic-subject',label:'合成业务对象',code:'SYNTHETIC',kind:d==='finance'?'obligation':d==='legal'?'contract':d==='people'?'person':'asset'},title:'合成办理 '+d+' '+id,status:operation==='case-archive'&&d==='people'?'completed':'active',definition")
HOST = HOST.replace("evidence:[],history:[]}}}};}", "evidence:[],history:[],result:{note:'合成依据',actor:'合成人员',at:'2026-10-09T00:00:00Z',business:{domain:d,status:'active',action:d==='admin'?'admin.loan':'people.documents'}}}}}};}")
HOST = HOST.replace("status:'open',category:'wording'", "status:operation==='feedback-reopen'?'dismissed':'open',category:'wording'")
HOST = HOST.replace("const reply=(data,status=200)=>({ok:status<400,status,json:async()=>data});", """
const reply=(data,status=200,url='')=>({ok:status<400,status,
  json:async()=>{if(bodyDeferred&&url===readPath()&&readMode()==='json'){bodyDeferred.seen++;return bodyDeferred.promise;}return data;},
  blob:async()=>{if(bodyDeferred&&url===readPath()&&readMode()==='blob'){bodyDeferred.seen++;return bodyDeferred.promise;}return new Blob(['SYNTHETIC '+url]);}});
""")
HOST = HOST.replace("  if(url==='/api/runtime')", "  if(url.match(/^\\/api\\/workflows\\/[^/]+\\/cases$/))return [caseRow('old',url.split('/')[3]),caseRow('fresh',url.split('/')[3])];\n  if(url.endsWith('/confirmed-history'))return history('people');if(url.endsWith('/confirmed-asset-history'))return history('admin');if(url.endsWith('/export'))return {domain,case_id:'old',synthetic:true};\n  if(url==='/api/runtime')")
HOST = HOST.replace('return reply(defaultData(url));', 'return reply(defaultData(url),200,url);')

RUNNER = HOST + r'''
const isDownload=operation==='case-export'||operation==='case-archive'||operation.endsWith('-original')||operation.endsWith('-archive');
function history(d){
  const data={action:d==='people'?'people.documents':'admin.loan',at:'2026-10-09T00:00:00Z',actor:'合成人员',note:'当时已核对合成原件',
    before:{data:{name:'合成员工',title:'合成资产',code:'SYNTHETIC',status:'active'}},after:{data:{name:'合成员工',title:'合成资产',code:'SYNTHETIC',status:'active'}},
    receipt:{observational:true},material_definitions:[],workflow_materials:{},workflow_originals:[]};
  data[d==='people'?'originals':'asset_originals']=[{id:'synthetic-original',filename:'synthetic-original.txt'}];
  return {historical_only:true,case_status:'active',confirmations:[{id:'synthetic-snapshot',location:'current'}],
    [d==='people'?'employee_snapshots':'asset_snapshots']:[{id:'synthetic-snapshot',data}]};
}
function readMode(){return isDownload&&operation!=='case-export'?'blob':'json';}
function readPath(){
  const base='/api/workflows/'+domain;
  if(operation==='binding')return base+'/subjects';
  if(operation.startsWith('feedback-'))return base+'/feedback/feedback-old';
  if(operation==='case-export')return base+'/cases/old/export';
  if(operation==='case-archive')return base+'/cases/old/archive';
  const baseHistory=base+'/cases/old/'+(domain==='people'?'confirmed-history':'confirmed-asset-history');
  return baseHistory+(operation.endsWith('-original')?'/originals/synthetic-original':operation.endsWith('-archive')?'/archive':'');
}
function expectedFilename(){
  if(operation.endsWith('-original'))return 'synthetic-original.txt';
  if(operation==='case-export')return '办理记录-'+domain+'-old.json';
  if(operation==='case-archive')return ({finance:'财务',legal:'法务',people:'人力',admin:'行政'})[domain]+'流程归档-old.zip';
  return domain==='people'?'人力当时确认-old.zip':'资产当时办理-old.zip';
}
function deferred(){let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return {resolve,reject,promise,seen:0};}
function publicRead(){
  assert(rendered().includes('data-wf="'+operation+'"'),'The requested action must actually be rendered: '+operation+' '+rendered());
  const button=new Region();button.dataset={wf:operation,value:operation==='binding'||operation.startsWith('case-')?'':operation.startsWith('feedback-')?'feedback-old':operation.endsWith('-original')?'synthetic-original':'old',case:'old',filename:'synthetic-original.txt'};
  button.closest=selector=>selector==='#wf-feedback'?query('#wf-feedback'):null;buttons.push(button);
  return Promise.all((handlers.click||[]).map(fn=>fn({target:eventTarget(button)})));
}
async function prepareRead(){
  const filter=new Region('wf-filter');filter.value='all';for(const fn of handlers.change||[])await fn({target:filter});await flush();
  assert(nodes.get('#content').innerHTML.includes('data-value="old"'),'The old case must be present in the actual list');
  await click('case','old');await flush();
  if(operation.endsWith('-original')||operation==='people-history-archive'||operation==='asset-history-archive'){
    assert(rendered().includes('data-wf="'+(domain==='people'?'people-history':'asset-history')+'"'),'The history entry must actually be present');
    await click(domain==='people'?'people-history':'asset-history','old');await flush();
  }
}
async function applyTransition(){
  if(transition==='other-id'){await click('case','fresh');await flush();}
  else if(transition==='domain-roundtrip'){await changeDomain(domain==='people'?'admin':'people');await changeDomain(domain);}
  else if(transition==='close'){await click('close-dialog','','id');}
  else if(transition==='leave-return'){await click('overview','','page');await flush();await click('workflows','','page');await flush();}
  else if(transition==='foreign-dialog'){await click('change-password','','id');}
  else if(transition==='logout-login'){await click('logout','','id');await flush();const form=new Region('login-form');form.values={username:'synthetic-user',password:'synthetic-only'};form.password={value:'synthetic-only'};await submit(form,null);await flush();await click('workflows','','page');await flush();}
  else assert(['normal','current-error'].includes(transition));
}
(async()=>{
  await flush();await click('workflows','','page');await flush();await changeDomain(domain);await prepareRead();
  const primary=stage==='primary'?queue(readPath()):null;
  if(stage==='body')bodyDeferred=deferred();
  const reading=publicRead();await flush();const controlled=primary||bodyDeferred;
  assert.equal(controlled.seen,1,'Must delay an actual public fetch or json/blob continuation');
  await applyTransition();const before=snap(),requestCount=requests.length,downloadCount=downloads.length,urlCount=objectURLs.length;
  if(outcome==='error')controlled.reject(Error(rawFailure));
  else if(outcome==='unauthorized')controlled.resolve(reply({detail:rawFailure},401,readPath()));
  else controlled.resolve(stage==='primary'?reply(defaultData(readPath()),200,readPath()):readMode()==='blob'?new Blob(['SYNTHETIC '+readPath()]):defaultData(readPath()));
  await flush();await reading;bodyDeferred=null;
  if(transition==='normal'){
    assert.equal(nodes.get('#workspace').hidden,false);assert(detail.open);
    if(isDownload){assert.equal(downloads.length,1);assert.equal(downloads[0].filename,expectedFilename());
      const payload=await objectURLs[0].raw.text();assert(payload.includes(operation==='case-export'?'old':readPath()));}
    else{assert.equal(downloads.length,0);assert(rendered().includes(operation==='binding'?'wf-binding':operation==='feedback-reopen'?'wf-feedback-action':operation==='feedback-manage'?'不采纳并说明':domain==='people'?'合成员工':'合成资产'));}
  }else if(transition==='current-error'){
    assert.equal(downloads.length,0);assert.equal(objectURLs.length,0);assert(!JSON.stringify(snap()).includes(rawFailure),'Never show raw supplier/internal failure');
    if(outcome==='unauthorized'){assert.equal(nodes.get('#workspace').hidden,true);}
    else{assert(/重新|核对|读取|连接|重试/.test(rendered()+nodes.get('#notice').textContent));
      await publicRead();await flush();assert.equal(downloads.length,isDownload?1:0,'Explicit retry reads, never writes');}
  }else{
    assert.deepEqual(snap(),before,'A superseded read must not reopen, clear, logout or report into the new view');
    assert.equal(requests.length,requestCount,'No stale continuation requests');assert.equal(downloads.length,downloadCount);assert.equal(objectURLs.length,urlCount,'Do not even allocate a stale download URL');
  }
  assert.equal(writes.length,0,'Read/download must not invoke a business write');assert.equal(realNetwork,0);
  assert(!JSON.stringify(snap()).includes(rawFailure));for(const button of buttons)if(button.isConnected)assert.equal(button.disabled,false);
  assert([...pending.values()].every(items=>items.length===0));
  console.log(JSON.stringify({actual_app_and_workflow:true,operation,stage,transition,outcome,domain,downloads:downloads.length,business_writes:0,real_network_calls:0,browser_or_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''

COMBINATIONS = [(op, domain) for op in ('binding','feedback-manage','feedback-reopen','case-export','case-archive')
                for domain in ('finance','legal','people','admin')]
COMBINATIONS += [(op, domain) for domain, prefix in (('people','people'),('admin','asset'))
                 for op in (prefix+'-history',prefix+'-history-original',prefix+'-history-archive')]
CASES = []
for operation, domain in COMBINATIONS:
    CASES.extend([(operation,'primary','normal','success',domain),
                  (operation,'primary','current-error','error',domain),
                  (operation,'primary','current-error','unauthorized',domain),
                  (operation,'primary','logout-login','unauthorized',domain)])
    for transition in ('other-id','domain-roundtrip','close','leave-return','foreign-dialog','logout-login'):
        for outcome in ('success','error'):
            CASES.append((operation,'primary',transition,outcome,domain))
    CASES.extend([(operation,'body','normal','success',domain),(operation,'body','current-error','error',domain)])
    for transition in ('other-id','close','foreign-dialog','logout-login'):
        for outcome in ('success','error'):
            CASES.append((operation,'body',transition,outcome,domain))


@pytest.mark.parametrize('operation,stage,transition,outcome,domain', CASES)
def test_public_material_read_remains_owned(operation, stage, transition, outcome, domain):
    node = shutil.which('node')
    assert node, 'Existing Node required; no install or skipping'
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([node,'-e',RUNNER,str(root),operation,stage,transition,outcome,domain],
                            capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode == 0, result.stdout+'\n'+result.stderr
    observed = json.loads(result.stdout)
    assert observed['actual_app_and_workflow'] is True
    assert (observed['operation'],observed['stage'],observed['transition'],observed['outcome'],observed['domain']) == (operation,stage,transition,outcome,domain)
    assert observed['business_writes'] == observed['real_network_calls'] == 0
    assert observed['browser_or_visual_acceptance'] is False
