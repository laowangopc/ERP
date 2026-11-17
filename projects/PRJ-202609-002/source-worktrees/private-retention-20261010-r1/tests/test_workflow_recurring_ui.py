"""Actual application public events with synthetic DOM/fetch; not browser QA."""
import ast
import json
from pathlib import Path
import shutil
import subprocess

import pytest


_tree = ast.parse(Path(__file__).with_name('test_workflow_write_continuation_ui.py').read_text(encoding='utf-8'))
_runner = next(ast.literal_eval(node.value) for node in _tree.body if isinstance(node, ast.Assign)
               and any(isinstance(target, ast.Name) and target.id == 'RUNNER' for target in node.targets))
HOST = _runner.split('const templateOperation=')[0]


def once(text, old, new):
    assert text.count(old) == 1
    return text.replace(old, new)


HOST = once(HOST, 'function query(selector){', 'function inheritedQuery(selector){')
HOST = once(HOST, 'function defaultData(url){', 'function inheritedData(url){')
HOST = once(HOST, 'function eventTarget(button){', 'function inheritedTarget(button){')

RUNNER = HOST + r'''
context.setInterval=()=>{};
Region.prototype.setAttribute=function(name,value){this[name]=value;};
function scheduleRow(id='rule',version=3){return{id,version,kind:'workflow_schedule',next_due:'2026-11-30',template_check:{valid:true},
  data:{name:'合成月末安排 <img onerror=synthetic()>',responsible:'合成人员',cadence:'monthly',interval:1,start_on:'2026-10-31',end_on:null,max_runs:null,
    status:'active',template_id:'old',template_revision:1,template_code:'PROBE-old',template_name:'合成模板',generated_count:1,history:[]}};}
function periodRow(id='period',version=5){return {id,version,kind:'workflow_period',data:{schedule_id:'rule',due:'2026-10-31',index:0,
  status:'waiting',case_id:null,template_id:'old',template_revision:1,template_name:'合成模板',responsible:'合成人员',history:[]}};}
function recurringTemplate(id='old'){const row=templateRow(id);row.kind='workflow_template';return row;}
function resultRow(){if(operation==='start'||operation==='skip'){const row=periodRow('period',6);row.data.status=operation==='start'?'started':'skipped';row.data.case_id=operation==='start'?'real-case':null;return row;}return scheduleRow('rule',4);}
function defaultData(url){
  if(url.match(/\/schedules$/))return outcome==='empty-list'?[]:[scheduleRow()];
  if(url.match(/\/schedules\/[^/]+\/periods$/))return [periodRow()];
  if(url.match(/\/schedules\/[^/]+$/))return scheduleRow(url.split('/').at(-1));
  if(url.match(/\/periods\/[^/]+$/)){const row=periodRow(url.split('/').at(-1));if(outcome==='started'){row.data.status='started';row.data.case_id='real-case';}return row;}
  if(url.match(/\/templates$/))return [recurringTemplate('old')];
  if(url.match(/\/templates\/[^/]+$/)){const row=recurringTemplate(url.split('/').at(-1));if(outcome==='bound')row.data.definition.steps[0].action='people.activate';return row;}
  if(url==='/api/reminders/'+domain)return [{id:'reminder',version:1,data:{source_type:'workflow_period',case_id:'period',title:'合成本期待办',
    case_title:'合成周期',due:'2026-10-31',status:'open',level:'due',unread:true,history:[]}}];
  if(url==='/api/reminders/status')return {running:true,failed_domains:[]};
  return inheritedData(url);
}
function query(selector){
  if(['#rem-domain','#rem-filter','#content .panel-heading h2','#content .panel > p.small'].includes(selector))return child(selector);
  if(/^#rc-[a-z-]+$/.test(selector)){
    const id=selector.slice(1),match=body.innerHTML.match(new RegExp('<form id="'+id+'"([^>]*)>'));if(!match)return null;
    const form=child(selector);form.id=id;
    for(const attr of match[1].matchAll(/data-([a-z]+)="([^"]*)"/g))form.dataset[attr[1]]=attr[2];
    if(!form.values){form.values={name:'合成周期',responsible:'合成人员',template_id:'old',cadence:'monthly',interval:'1',start_on:'2026-10-31',end_on:'',max_runs:'',
      confirmed:'on',synthetic:'on',title:'合成本期办理',note:'本人核对本期合成材料','m-note':'只属于本期的新材料',subject_id:'synthetic-subject'};
      form.controls=Object.keys(form.values).map(name=>new Region(name));
      form.querySelectorAll=()=>form.controls;
      form.querySelector=selector=>selector==='[data-rc="retry"]'?(form.innerHTML.includes('data-rc="retry"')?child('retry'):null):null;
    }
    return form;
  }
  return inheritedQuery(selector);
}
function eventTarget(button){return {closest:selector=>selector==='[data-rc]'&&button.dataset.rc||selector==='[data-rem]'&&button.dataset.rem?button:inheritedTarget(button).closest(selector)};}
vm.runInContext(fs.readFileSync(root+'/web/workflow_recurring.js','utf8'),context);
async function rc(action,id='',form=null){const button=new Region();button.dataset={rc:action,id};button.closest=sel=>sel==='form'?form:null;buttons.push(button);
  await Promise.all((handlers.click||[]).map(fn=>fn({target:eventTarget(button)})));await flush();}
const path='/api/workflows/'+domain;
const postPath=operation==='create'?path+'/schedules':operation==='start'||operation==='skip'?path+'/periods/period/'+operation:path+'/schedules/rule/action';
async function opening(){await flush();await click('workflows','','page');await flush();await changeDomain(domain);await click('recurring');await flush();
  assert(nodes.get('#content').innerHTML.includes(outcome==='empty-list'?'还没有周期安排':'data-rc="schedule"'),'Actual workflow entry must show calendar list');
  assert(!nodes.get('#content').innerHTML.includes('<img onerror'),'Untrusted calendar label must be escaped');}
async function openForm(){
  if(operation==='create')await rc('new');
  else if(operation==='start'||operation==='skip'){await rc('period','period');if(operation==='start')await rc('start');else await rc('skip');}
  else {await rc('schedule','rule');await rc('action',operation);}
  const form=query('#'+(operation==='create'?'rc-settings':operation==='start'?'rc-start':operation==='skip'?'rc-skip':'rc-action'));
  assert(form?.isConnected,'Actual public action must open a form');return form;
}
async function transitionNow(){
  if(transition==='close')await click('close-dialog','','id');
  else if(transition==='foreign-dialog')await click('change-password','','id');
  else if(transition==='domain-roundtrip'){await context.publicUI.openRecurring(domain==='people'?'admin':'people');await context.publicUI.openRecurring(domain);}
  else if(transition==='leave-return'){await click('overview','','page');await flush();await click('workflows','','page');await flush();}
  else if(transition==='session'){vm.runInContext("state.csrf='another-synthetic-session'",context);}
  else if(transition==='other-period')await rc('period','fresh-period');
  else throw Error('Unknown transition');
}
(async()=>{
  await opening();
  if(stage==='reminder'){
    vm.runInContext(fs.readFileSync(root+'/web/reminders.js','utf8'),context);
    await click('reminders','','page');await flush();
    const domainSelect=query('#rem-domain');domainSelect.id='rem-domain';domainSelect.value=domain;
    for(const fn of handlers.change||[])await fn({target:domainSelect});await flush();
    assert(!nodes.get('#notice').textContent,'The actual reminders page must finish rendering without a fixture error');
    const b=new Region();b.dataset={rem:'detail',id:'reminder'};await Promise.all((handlers.click||[]).map(fn=>fn({target:eventTarget(b)})));
    b.dataset={rem:'source'};await Promise.all((handlers.click||[]).map(fn=>fn({target:eventTarget(b)})));await flush();
    assert(body.innerHTML.includes('本期必须重新选择'),'Period reminder must open the period, not a workflow case');assert.equal(writes.length,0);
  }else if(stage==='read'){
    const pendingPath=path+'/periods/period',item=queue(pendingPath),wait=rc('period','period');await flush();assert.equal(item.seen,1);
    await transitionNow();const before=snap(),noticeBefore=nodes.get('#dialog-error').textContent;
    if(outcome==='error')item.reject(Error(rawFailure));else item.resolve(reply(outcome==='unauthorized'?{detail:rawFailure}:periodRow(),outcome==='unauthorized'?401:200));
    await wait;await flush();assert.deepEqual(snap(),before,'A stale read cannot alter a later view');assert.equal(nodes.get('#dialog-error').textContent,noticeBefore);assert.equal(writes.length,0);
  }else if(stage==='started'){
    await rc('period','period');assert(body.innerHTML.includes('data-rc="case"'));await rc('case','real-case');
    assert(requests.some(r=>r.url===path+'/cases/real-case'),'Started period must retain its native case link');assert.equal(writes.length,0);
  }else{
    const form=await openForm();
    if(stage==='unchecked'){form.values.confirmed='';await submit(form,null);await flush();assert.equal(writes.length,0);assert(nodes.get('#dialog-error').textContent.includes('本人核对'));}
    else{
      const item=queue(postPath,'POST'),wait=submit(form,null);await flush();assert.equal(item.seen,1);assert.equal(writes.length,1);
      const sent=JSON.parse(JSON.stringify(writes[0]));assert.equal(sent.headers['X-CSRF-Token'],'synthetic-session-1');
      if(operation==='create'){assert.equal(sent.body.synthetic,true);assert.equal(sent.body.interval,1);assert.equal(sent.body.end_on,null);}
      else{assert.equal(sent.body.confirmed,true);assert.equal(sent.body.version,operation==='start'||operation==='skip'?5:3);}
      if(operation==='start'){assert.deepEqual(sent.body.materials,{note:'只属于本期的新材料'});assert.equal(sent.body.subject_id,'synthetic-subject');assert(!('original' in sent.body.materials));}
      await submit(form,null);await flush();assert.equal(writes.length,1,'Pending Enter cannot create a second request');
      if(stage==='stale'){
        await transitionNow();const before=snap(),errorBefore=nodes.get('#dialog-error').textContent;
        item.resolve(reply(outcome==='unauthorized'?{detail:rawFailure}:resultRow(),outcome==='unauthorized'?401:200));await wait;await flush();
        assert.deepEqual(snap(),before,'Stale save continuation cannot reopen, navigate or log out later view');assert.equal(nodes.get('#dialog-error').textContent,errorBefore);
      }else if(stage==='uncertain'){
        item.reject(Error(rawFailure));await wait;await flush();assert.equal(writes.length,1);assert(form.controls.every(c=>c.disabled));assert(form.innerHTML.includes('data-rc="retry"'));
        assert(!JSON.stringify(snap()).includes(rawFailure));assert(!nodes.get('#notice').textContent,'Error must appear once, in the form');
        const frozen=JSON.parse(JSON.stringify(form._operation.body));form.values.note='changed after uncertainty';await submit(form,null);await flush();assert.equal(writes.length,1);
        const retry=queue(postPath,'POST'),waiting=rc('retry','',form);await flush();assert.equal(retry.seen,1);assert.equal(writes.length,2);
        assert.deepEqual(writes[1].body,frozen,'Explicit retry must preserve exact key, version and payload');
        retry.resolve(reply(resultRow()));await waiting;await flush();assert.equal(writes.length,2);
      }else if(stage==='rejected'){
        item.resolve(reply({detail:rawFailure},409));await wait;await flush();assert.equal(form._operation,null);assert(form.controls.every(c=>!c.disabled));
        assert(nodes.get('#dialog-error').textContent.includes('重新读取'));assert(!JSON.stringify(snap()).includes(rawFailure));assert.equal(writes.length,1);
      }else{
        item.resolve(reply(resultRow()));await wait;await flush();assert(!body.innerHTML.includes('id="rc-start"'));assert.equal(writes.length,1);
        if(operation==='start')assert(requests.some(r=>r.url===path+'/periods/period'),'Acknowledged save must reread the period');
        if(outcome==='empty-list')assert(nodes.get('#content').innerHTML.includes('data-rc="schedule"'),'The saved rule must appear underneath its dialog without an extra refresh');
      }
    }
  }
  assert.equal(realNetwork,0);console.log(JSON.stringify({ok:true,writes:writes.length,stage,transition,domain,actual_events:true,not_browser:true}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


CASES = (
    [(domain, operation, stage, 'normal', 'bound' if operation == 'start' else 'success')
     for domain in ['finance', 'legal', 'people', 'admin']
     for operation in ['create', 'pause', 'resume', 'retarget', 'retire', 'start', 'skip']
     for stage in ['save', 'uncertain', 'rejected']]
    + [('people', 'start', stage, transition, outcome)
       for stage in ['read', 'stale']
       for transition in ['close', 'foreign-dialog', 'domain-roundtrip', 'leave-return', 'session', 'other-period']
       for outcome in ['success', 'unauthorized']]
    + [(domain, 'start', 'reminder', 'normal', 'success') for domain in ['finance', 'legal', 'people', 'admin']]
    + [('people', 'start', 'unchecked', 'normal', 'success'), ('admin', 'start', 'started', 'normal', 'started')]
    + [('admin', 'create', 'save', 'normal', 'empty-list')]
)


@pytest.mark.parametrize('domain,operation,stage,transition,outcome', CASES)
def test_recurring_public_events(domain, operation, stage, transition, outcome):
    node = shutil.which('node')
    assert node, 'The existing Node runtime is required; never skip UI coverage'
    root = Path(__file__).parents[1]
    result = subprocess.run([node, '-e', RUNNER, str(root), operation, stage, transition, outcome, domain],
                            capture_output=True, text=True, encoding='utf-8', timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads(result.stdout.strip().splitlines()[-1])
    assert evidence['ok'] and evidence['actual_events'] and evidence['not_browser']
