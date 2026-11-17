"""Real app/workflows/policy public events; synthetic DOM/fetch, not browser QA."""
import ast
import json
from pathlib import Path
import shutil
import subprocess

import pytest

_tree = ast.parse(Path(__file__).with_name('test_workflow_write_continuation_ui.py').read_text(encoding='utf-8'))
_write_host = next(ast.literal_eval(node.value) for node in _tree.body
                   if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'RUNNER' for target in node.targets))
HOST = _write_host.split('const templateOperation=')[0]


def unique(text, old, new):
    assert text.count(old) == 1, old
    return text.replace(old, new)


HOST = unique(HOST, 'function query(selector){', 'function inheritedQuery(selector){')
HOST = unique(HOST, 'function eventTarget(button){', 'function inheritedEventTarget(button){')
HOST = unique(HOST, "data:{title:'合成办理 '+d+' '+id,status:'active',definition",
              "kind:'workflow_case',data:{policy_links:[],title:'合成办理 '+d+' '+id,status:'active',definition")
HOST = unique(HOST, "const reply=(data,status=200)=>({ok:status<400,status,json:async()=>data});", """
const reply=(data,status=200,url='')=>({ok:status<400,status,json:async()=>{
  if(bodyDeferred&&url===controlledPath()&&!bodyDeferred.bound){bodyDeferred.bound=true;bodyDeferred.seen++;return bodyDeferred.promise;}return data;}});
""")
HOST = unique(HOST, "  if(url==='/api/runtime')", """
  if(url==='/api/people/policies')return [policyRow('policy-a'),policyRow('policy-b')];
  if(url.match(/^\\/api\\/people\\/policies\\/[^/]+\\/sources$/))return {source_check:{ready:true,problems:[]},record:policyRow(url.split('/')[4])};
  if(url.match(/^\\/api\\/workflows\\/[^/]+\\/cases$/))return [caseRow('old',url.split('/')[3]),caseRow('fresh',url.split('/')[3])];
  if(url==='/api/runtime')""")
HOST = unique(HOST, 'return reply(defaultData(url));', 'return reply(defaultData(url),200,url);')
HOST = unique(HOST, "if(method==='POST')return reply(resultRow());", "if(method==='POST')return reply(resultRow(),200,url);")

RUNNER = HOST + r'''
let bodyDeferred=null;
const mode=transition.replace(/^body-/, '');
function policyRow(id){return {id,version:3,data:{title:'合成制度 '+id,revision:1,status:'active',effective_on:'2020-01-01',expires_on:'2030-12-31',
  clauses:[{heading:'合成申请依据',text:'请核对本人确认的合成申请说明。',materials:['申请说明']} ]}};}
function resultRow(){const row=caseRow('old','people',12);row.data.policy_links=writes[0]?.body.links||[];return row;}
function controlledPath(){return stage==='list'?'/api/people/policies':stage==='source'?'/api/people/policies/policy-a/sources':
  stage==='saved-list'?'/api/workflows/people/cases':stage==='saved-detail'?'/api/workflows/people/cases/old':'/api/workflows/people/cases/old/policies';}
function eventTarget(button){return {closest:selector=>{
  if(selector==='button')return button;
  if(selector==='button[data-wf]'&&button.dataset.wf)return button;
  if(selector==='[data-wf="policies"]'&&button.dataset.wf==='policies')return button;
  if(selector==='[data-hrlinks]'&&button.dataset.hrlinks)return button;
  return null;
}};}
function query(selector){
  if(/^#hr-links-[a-z-]+$/.test(selector)){
    const id=selector.slice(1),match=body.innerHTML.match(new RegExp('<(?:form|div) id="'+id+'"([^>]*)>'));
    if(!match)return null;
    const item=child(selector);item.id=id;
    if(id==='hr-links-add'||id==='hr-links-save'){
      item.values??=id==='hr-links-add'?{policy_id:'',clause:'',step:'','map-0':''}:{reason:'本人核对合成关联原因',confirmed:'on'};
      item.controls??=Object.fromEntries(Object.keys(item.values).map(name=>{const control=new Region(name);control.name=name;
        control.closest=sel=>sel===('#'+id)?item:null;return [name,control];}));
      for(const [name,control] of Object.entries(item.controls))Object.defineProperty(control,'value',{configurable:true,get(){return item.values[name];},set(v){item.values[name]=v;}});
      item.elements={...item.controls,namedItem:name=>item.controls[name]||null};
    }
    return item;
  }
  return inheritedQuery(selector);
}
Region.prototype.querySelectorAll=function(){return Object.values(this.controls||{});};
vm.runInContext(fs.readFileSync(root+'/web/people_policy_workflow.js','utf8')+'\nglobalThis.realPolicyUI=PeoplePolicyWorkflowUI;',context);
function policyClick(action,value=''){const button=new Region();button.dataset={hrlinks:action,value};buttons.push(button);
  return Promise.all((handlers.click||[]).map(fn=>fn({target:eventTarget(button)})));}
async function selection(id){const form=query('#hr-links-add');assert(form?.isConnected,'Actual policy form required');
  form.values.policy_id=id;for(const fn of handlers.change||[])await fn({target:form.elements.policy_id});await flush();}
async function addMapping(enter=false){const form=query('#hr-links-add');assert(form?.isConnected);
  form.values.clause='1';form.values.step='check';form.values['map-0']='note';
  const button=new Region();buttons.push(button);await submit(form,enter?null:button);await flush();}
async function openPolicy(){assert(rendered().includes('data-wf="policies"'),'Real workflow detail must offer policy action');await click('policies');await flush();
  assert(query('#hr-links-add')?.isConnected&&query('#hr-links-save')?.isConnected,'Public action must open both actual forms');}
async function opening(){await flush();await click('workflows','','page');await flush();await changeDomain('people');await click('case','old');await flush();}
async function changeView(){
  if(mode==='other-id'){await click('case','fresh');await flush();}
  else if(mode==='domain-roundtrip'){await changeDomain('admin');await changeDomain('people');}
  else if(mode==='close'){await click('close-dialog','','id');}
  else if(mode==='leave-return'){await click('overview','','page');await flush();await click('workflows','','page');await flush();}
  else if(mode==='foreign-dialog'){await click('change-password','','id');}
  else if(mode==='logout-login'){await click('logout','','id');await flush();const form=new Region('login-form');
    form.values={username:'synthetic-user',password:'synthetic-only'};form.password={value:'synthetic-only'};await submit(form,null);await flush();await click('workflows','','page');await flush();}
  else throw Error('Unknown view transition '+transition);
}
function finish(item,data){
  assert.equal(item.seen,1,'Deferred real fetch/json path must be reached');
  if(outcome==='error')item.reject(Error(rawFailure));
  else if(outcome==='bad-json')item.resolve({ok:true,status:200,json:async()=>{throw Error(rawFailure);}});
  else if(outcome==='unauthorized')item.resolve(reply({detail:rawFailure},401));
  else if(['badrequest','invalid','conflict','server-error'].includes(outcome))item.resolve(reply({detail:rawFailure},{badrequest:400,invalid:422,conflict:409,'server-error':500}[outcome]));
  else if(outcome==='wrong-id'){const row=resultRow();row.id='foreign-case';item.resolve(reply(row));}
  else if(outcome==='wrong-version'){const row=resultRow();row.version=11;item.resolve(reply(row));}
  else if(transition.startsWith('body-')&&item===bodyDeferred)item.resolve(data);
  else item.resolve(reply(data));
}
(async()=>{
  await opening();let waiting,item,form;
  const stale=['other-id','domain-roundtrip','close','leave-return','foreign-dialog','logout-login'].includes(mode);
  if(stage==='list'){item=queue(controlledPath());waiting=click('policies');await flush();assert.equal(item.seen,1);}
  else{
    await openPolicy();
    if(stage==='source'){item=queue(controlledPath());waiting=selection('policy-a');await flush();assert.equal(item.seen,1);}
    else{
      await selection('policy-a');
      if(stage==='add'&&mode==='unreadable'){
        const unavailable=queue('/api/people/policies/policy-a/sources'),selected=selection('policy-a');await flush();
        unavailable.resolve(reply({source_check:{ready:false,problems:[rawFailure]},record:policyRow('policy-a')}));await selected;await flush();
        assert(!JSON.stringify(snap()).includes(rawFailure),'Unreadable original cannot show raw internal evidence');assert.equal(writes.length,0);
      }else if(stage==='add'){
        if(mode==='missing-map'){const add=query('#hr-links-add');add.values['map-0']='';add.values.clause='1';add.values.step='check';const button=new Region();await submit(add,button);await flush();
          assert.equal(writes.length,0);assert(/选择|材料|核对/.test(nodes.get('#notice').textContent));}
        else{await addMapping(mode==='enter');assert.equal(writes.length,0);assert(/尚未保存|待保存/.test(rendered()+nodes.get('#notice').textContent));
          if(mode==='duplicates'){await selection('policy-a');await addMapping();assert.equal(writes.length,0);assert(/重复|已选择/.test(nodes.get('#notice').textContent));}}
      }else{
        await addMapping();form=query('#hr-links-save');assert(form?.isConnected);
        const post=queue('/api/workflows/people/cases/old/policies','POST'),button=new Region();buttons.push(button);
        if(stage.startsWith('saved-'))item=queue(controlledPath());else item=post;
        waiting=submit(form,mode==='enter'?null:button);await flush();assert.equal(post.seen,1);assert.equal(writes.length,1);
        assert.equal(writes[0].url,'/api/workflows/people/cases/old/policies');assert.equal(writes[0].headers['X-CSRF-Token'],'synthetic-session-1');
        assert.equal(writes[0].body.version,11);assert.equal(writes[0].body.confirmed,true);assert.equal(writes[0].body.links.length,1);
        assert.equal(writes[0].body.links[0].policy_id,'policy-a');assert.equal(writes[0].body.links[0].policy_version,3);
        assert.equal(writes[0].body.links[0].material_map['申请说明'],'note');assert(writes[0].body.key);
        if(mode==='duplicate'){await submit(form,null);await flush();assert.equal(writes.length,1,'Pending Enter cannot send another command');}
        if(stage.startsWith('saved-')){post.resolve(reply(resultRow()));await flush();assert.equal(item.seen,1,'Acknowledged save must continue through actual list/detail');}
      }
    }
  }
  if(stage!=='add'){
    if(transition.startsWith('body-')){
      let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});bodyDeferred={promise,resolve,reject,seen:0};
      item.resolve(reply(stage==='list'||stage==='source'||stage.startsWith('saved-')?defaultData(controlledPath()):resultRow(),200,controlledPath()));
      await flush();assert.equal(bodyDeferred.seen,1,'Actual response body must be delayed');item=bodyDeferred;
    }
    if(stale)await changeView();
    else if(mode==='select-roundtrip'){await selection('policy-b');await selection('policy-a');}
    const before=snap(),count=requests.length;finish(item,stage==='list'?defaultData(controlledPath()):stage==='source'?defaultData(controlledPath()):stage.startsWith('saved-')?defaultData(controlledPath()):resultRow());
    await flush();await waiting;bodyDeferred=null;
    if(stale||mode==='select-roundtrip'){
      assert.deepEqual(snap(),before,'Old continuation cannot paint, announce, reopen or log out another view');
      assert.equal(requests.length,count,'No old continuation follow-up reads/writes');
    }else if(mode==='current-unauthorized'){assert.equal(nodes.get('#workspace').hidden,true);}
    else if(mode==='current-error'){
      assert(!JSON.stringify(snap()).includes(rawFailure));assert(/核对|重读|读取|重新|连接|保存/.test(rendered()+nodes.get('#notice').textContent));
      if(stage==='list'){await policyClick('retry-read');await flush();assert(query('#hr-links-save')?.isConnected);assert.equal(writes.length,0);}
      else if(stage==='source'){await selection('policy-a');await flush();assert(rendered().includes('合成申请依据'));assert.equal(writes.length,0);}
      else if(stage.startsWith('saved-')){await click(stage==='saved-list'?'reload':'case',stage==='saved-list'?'':'old');await flush();assert.equal(writes.length,1,'Acknowledged save must not be resubmitted');}
      else{const first=structuredClone(writes[0]);await policyClick('retry-save');await flush();assert.equal(writes.length,2);assert.deepEqual(writes[1],first,'Unknown-result retry uses same original command and payload');}
    }else if(mode==='unknown-edit'||mode==='invalid-result'){
      assert(!JSON.stringify(snap()).includes(rawFailure));const first=structuredClone(writes[0]);
      form.values.reason='不同的合成关联原因';for(const fn of handlers.input||[])fn({target:form.elements.reason});
      await submit(form,new Region());await flush();assert.equal(writes.length,1,'Unknown save cannot submit changed content with a new identity');
      await policyClick('retry-save');await flush();assert.equal(writes.length,2);assert.deepEqual(writes[1],first);
    }else if(mode==='rejected'){
      assert(!JSON.stringify(snap()).includes(rawFailure));
      if(outcome==='conflict'){await policyClick('back');await flush();assert.equal(writes.length,1);assert(nodes.get('#dialog-title').textContent.includes('old'));}
      else{const first=structuredClone(writes[0]);form.values.reason='核对后修改的合成依据';for(const fn of handlers.input||[])fn({target:form.elements.reason});await submit(form,null);await flush();
        assert.equal(writes.length,2);assert.notEqual(writes[1].body.key,first.body.key);assert.equal(writes[1].body.reason,'核对后修改的合成依据');}
    }else{
      assert.equal(nodes.get('#workspace').hidden,false);assert(detail.open);
      if(stage==='list')assert(query('#hr-links-save')?.isConnected);
      else if(stage==='source')assert(rendered().includes('合成申请依据'));
      else{assert(!form.isConnected,'Acknowledged save removes its own form');assert(nodes.get('#notice').textContent.includes('制度关联已保存'));assert(nodes.get('#dialog-title').textContent.includes('old'));}
    }
  }
  assert.equal(realNetwork,0);assert(!JSON.stringify(snap()).includes(rawFailure));assert([...pending.values()].every(items=>items.length===0));
  console.log(JSON.stringify({actual_modules:true,stage,transition,outcome,commands:writes.length,real_network_calls:0,browser_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''

CASES = []
for stage in ('list', 'source', 'save', 'saved-list', 'saved-detail'):
    CASES.extend([(stage, 'primary-normal', 'success'), (stage, 'current-error', 'error'),
                  (stage, 'current-unauthorized', 'unauthorized')])
    for transition in ('other-id', 'domain-roundtrip', 'close', 'leave-return', 'foreign-dialog', 'logout-login'):
        for outcome in ('success', 'error', 'unauthorized'):
            CASES.append((stage, transition, outcome))
for stage in ('list', 'source', 'save', 'saved-list', 'saved-detail'):
    CASES.extend([(stage, 'body-normal', 'success'), (stage, 'body-current-error', 'error')])
    for transition in ('other-id', 'domain-roundtrip', 'close', 'leave-return', 'foreign-dialog', 'logout-login'):
        for outcome in ('success', 'error'):
            CASES.append((stage, 'body-' + transition, outcome))
CASES.extend([('save', 'enter', 'success'), ('add', 'enter', 'success'), ('save', 'duplicate', 'success')])
CASES.extend(('source', 'select-roundtrip', outcome) for outcome in ('success', 'error', 'unauthorized'))
CASES.extend(('save', 'unknown-edit', outcome) for outcome in ('error', 'bad-json', 'server-error'))
CASES.extend(('save', 'rejected', outcome) for outcome in ('badrequest', 'invalid', 'conflict'))
CASES.extend(('save', 'invalid-result', outcome) for outcome in ('wrong-id', 'wrong-version'))
CASES.extend([('add', 'duplicates', 'success'), ('add', 'missing-map', 'success'), ('add', 'unreadable', 'success')])


@pytest.mark.parametrize('stage,transition,outcome', CASES, ids=['-'.join(case) for case in CASES])
def test_policy_source_mapping_and_save_belong_to_original_case(stage, transition, outcome):
    node = shutil.which('node')
    assert node, 'Use installed Node; no install or skipped coverage'
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([node, '-e', RUNNER, str(root), 'policy', stage, transition, outcome, 'people'],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    observed = json.loads(result.stdout)
    assert observed['actual_modules'] and observed['real_network_calls'] == 0
    assert observed['stage'] == stage and observed['transition'] == transition and observed['outcome'] == outcome
    assert not observed['browser_acceptance']
