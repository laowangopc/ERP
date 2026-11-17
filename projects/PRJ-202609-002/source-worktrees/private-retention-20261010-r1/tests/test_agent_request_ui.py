"""Production reference/receipt validators; actual DOM journey is a browser gate."""
from pathlib import Path
import json
import shutil
import subprocess
import pytest

ROOT=Path(__file__).resolve().parents[1]
SCENARIOS=[*(kind+':'+role for kind in ('reference','pending','executed') for role in ('finance','legal','people','admin')),
    'ref-no-template','ref-question','ref-token','ref-domain','ref-array-id','ref-path','ref-no-selector','ref-subject',
    'not-read-only','wrong-domain','wrong-intent','wrong-id','array-id','wrong-template','wrong-subject','unknown-status',
    'pending-with-receipt','false-with-receipt','executed-no-receipt','receipt-case','receipt-template',
    'receipt-version','receipt-domain','receipt-array-id']

@pytest.mark.parametrize('scenario',SCENARIOS)
def test_actual_reference_and_case_receipt_validation(scenario):
    node=shutil.which('node');assert node,'Use the installed, pinned Node runtime.'
    result=subprocess.run([node,str(Path(__file__).with_name('agent_request_runner.js')),
        str(ROOT/'web/agent_request.js'),scenario],capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)=={'state':'PASS','scenario':scenario,
        'scope':'production-reference-and-receipt-validators-not-DOM'}

def test_new_main_request_reuses_one_form_and_keeps_permission_boundaries():
    app=(ROOT/'web/app.js').read_text(encoding='utf-8')
    module=(ROOT/'web/agent_request.js').read_text(encoding='utf-8')
    harness=(ROOT/'web/harness.js').read_text(encoding='utf-8')
    index=(ROOT/'web/index.html').read_text(encoding='utf-8')
    assert app.count('<form id="agent-form"')==1
    assert '/static/agent_request.js' in index
    assert "owner.form.domain.closest('label').hidden=true" in module
    assert 'readHandoff' in module and 'window.HarnessUI.adoptCase' in module
    assert 'window.HarnessUI.lockContext()' in module and 'window.HarnessUI.unlockContext(lock)' in module
    assert 'casesRevision++' in harness and 'setQuestionDraft' in harness
    assert "let selectedId='',loading=false,contextChanged=null,contextTask=null,casesRevision=0" in harness
    assert '没有自动建单' in module and '尚未代你完成任何业务步骤' in module
    assert 'window.localStorage.setItem(storageKey,JSON.stringify({version:1,items:refs}))' in module
    assert 'allow_cloud:true' not in module and '.checked=true' not in module

def test_request_owner_copy_does_not_render_raw_errors_or_internal_status():
    module=(ROOT/'web/agent_request.js').read_text(encoding='utf-8')
    assert 'notice(error.message' not in module
    for word in ('幂等键','服务端签发','固定意图白名单','请求令牌'):
        assert word not in module
    assert '先核对原请求，再决定是否继续' in module


CHOICE_SCRIPT=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8'),scenario=process.argv[2];
const escStart=source.indexOf('const esc = '),escEnd=source.indexOf('\nfunction safeFinanceUrl',escStart);
const start=source.indexOf('        const requestChoices='),end=source.indexOf('\n        const forecastBlock=',start);
assert.ok(escStart>0&&escEnd>escStart&&start>0&&end>start,'extract the production escaping and choice renderer');
const result={request_kind:scenario==='mixed'?'clarification':'query',clarification_options:[{question:'招聘进度'},{question:'查询请假情况'}]};
if(scenario==='mixed')result.clarification_options=[{question:'查询招聘进度'},{question:'发起员工入职'}];
if(scenario==='escape')result.clarification_options=[{question:'<img src=x onerror="bad()">'},{question:''},{question:42}];
const ctx={result,data:{domain:'people'},clarification:scenario!=='not-clarification'};
vm.createContext(ctx);vm.runInContext(source.slice(escStart,escEnd),ctx);
const html=vm.runInContext(source.slice(start,end)+'\nrequestChoices;',ctx);
if(scenario==='not-clarification')assert.equal(html,'');
else if(scenario==='escape'){
 assert.equal((html.match(/<button /g)||[]).length,1);assert.ok(!html.includes('<img'));
 assert.ok(html.includes('&lt;img')&&html.includes('&quot;'));
}else{
 assert.equal((html.match(/data-agent-request-choice=/g)||[]).length,2);
 assert.ok(html.includes('data-agent-request-domain="people"'));
 assert.ok(html.includes('data-agent-request-choice="查询招聘进度"'));
 assert.ok(html.includes(scenario==='mixed'?'data-agent-request-choice="发起员工入职"':'data-agent-request-choice="查询请假情况"'));
 assert.ok(!html.includes('查询查询'));
}
process.stdout.write(JSON.stringify({state:'PASS',scenario}));
'''


@pytest.mark.parametrize('scenario',['query','mixed','escape','not-clarification'])
def test_actual_clarification_choice_rendering(scenario):
    node=shutil.which('node');assert node
    result=subprocess.run([node,'-e',CHOICE_SCRIPT,str(ROOT/'web/app.js'),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)=={'state':'PASS','scenario':scenario}


CHOICE_CLICK_SCRIPT=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8'),scenario=process.argv[2];
const start=source.indexOf('    if(button.dataset.agentRequestChoice){');
const end=source.indexOf('    if(button.dataset.agentSource){',start);assert.ok(start>0&&end>start);
const consent={checked:true},target={},events=[];
const form={case_id:{value:scenario==='bound'?'some-existing-case':''},domain:{value:scenario==='wrong-domain'?'admin':'people'},
 question:{value:'old question',dispatchEvent(event){assert.equal(consent.checked,false);events.push(event.type);}},
 querySelector(selector){assert.equal(selector,'[data-cloud-consent]');return consent;},
 requestSubmit(){assert.equal(consent.checked,false);events.push('submit');}};
const button={dataset:{agentRequestChoice:'查询招聘进度',agentRequestDomain:'people'},
 isConnected:scenario!=='detached',closest(selector){assert.equal(selector,'#agent-result');return scenario==='stale-target'?{}:target;}};
const ctx={button,$:selector=>selector==='#agent-form'?form:target,Event:function(type){this.type=type;}};
vm.createContext(ctx);vm.runInContext('(async()=>{'+source.slice(start,end)+'})()',ctx).then(()=>{
 if(scenario==='current'){
  assert.equal(form.question.value,'查询招聘进度');assert.equal(consent.checked,false);assert.deepEqual(events,['input','submit']);
 }else{assert.equal(form.question.value,'old question');assert.equal(consent.checked,true);assert.deepEqual(events,[]);}
 process.stdout.write(JSON.stringify({state:'PASS',scenario}));
}).catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


@pytest.mark.parametrize('scenario',['current','wrong-domain','bound','detached','stale-target'])
def test_actual_choice_action_resets_cloud_consent_and_checks_owner(scenario):
    node=shutil.which('node');assert node
    result=subprocess.run([node,'-e',CHOICE_CLICK_SCRIPT,str(ROOT/'web/app.js'),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)=={'state':'PASS','scenario':scenario}


def test_scoped_layout_fix_contracts_require_a_fresh_browser_gate():
    module=(ROOT/'web/agent_request.js').read_text(encoding='utf-8')
    css=(ROOT/'web/style.css').read_text(encoding='utf-8')
    harness=(ROOT/'web/harness.js').read_text(encoding='utf-8')
    assert '.agent-request-panel [hidden]{display:none!important}' in css
    assert "host.insertBefore(node,primary&&owner.flow.parentNode===host?owner.flow:null)" in module
    assert "refine.id='agent-request-refine'" in module
    assert '重新描述并匹配流程（可选）' in module
    assert '请先到流程办理页建立一条记录' not in harness
    assert "renderRecovery();preview();" in module
