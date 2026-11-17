"""Execute the payroll-progress renderer and current-owner navigation guard."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const events={},scenario=process.argv[2];let paints=0,domain={value:'people'},target={};
let question={value:'工资资料'},selected={value:''};
const form={elements:{namedItem:n=>({domain,question,case_id:selected}[n])}};
const state={page:'agents',csrf:'fictional-session',navigationGeneration:1};
const ctx={state,console,Number,esc:v=>String(v??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';'),
 document:{querySelector:s=>({'#agent-domain':domain,'#agent-result':target,'#agent-form':form}[s]),
 addEventListener:(name,fn)=>(events[name]||=[]).push(fn)},
 PayrollUI:{list:async current=>{assert.equal(typeof current,'function');if(scenario==='late-generation')state.navigationGeneration++;
   if(scenario==='late-session')state.csrf='new-session';if(scenario==='late-question')question.value='其他问题';
   if(scenario==='late-case')selected.value='selected-case';if(scenario==='late-domain')domain.value='finance';
   if(scenario==='late-input-return')events.input[0]({target:{closest:()=>form}});
   if(scenario==='late-target')target={};if(current())paints++;}},notice:()=>assert.fail('unexpected notice')};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
const ui=vm.runInContext('PayrollAgentUI',ctx);
const tool={tool:'people.payroll_summary',available:true,as_of:'2026-09-14',summary:{
 registered_batches:5,checked_batches:5,unreadable_batches:0,omitted_batches:0,pending_batches:3,
 stages:{draft:1,prepared:1,reconciled:1,archived:1,cancelled:1},ready:{prepare:0,reconcile:0,archive:1},
 source_changed_batches:0,problem_batches:1,difference_batches:1,needs_recheck_batches:0,coverage_complete:true}};
const reply={agent:'people',tool_call:{name:tool.tool},payroll_summary:tool};
(async()=>{
 if(scenario==='counts'){const html=ui.render(reply);assert.ok(html.includes('已核对 5 / 5'));
   assert.ok(html.includes('待准备资料：1 批'));assert.ok(html.includes('打开工资资料'));assert.ok(!html.includes('prepared'));}
 else if(scenario==='incomplete'){tool.summary.registered_batches=7;tool.summary.unreadable_batches=1;
   tool.summary.omitted_batches=1;tool.summary.coverage_complete=false;const html=ui.render(reply);
   assert.ok(html.includes('1 批暂不可读取'));assert.ok(html.includes('1 批本次未核对'));}
 else if(scenario==='unavailable'){tool.available=false;tool.summary=null;
   assert.ok(ui.render(reply).includes('暂不可完整展示'));assert.ok(!ui.render(reply).includes('0 批'));}
 else if(scenario==='other-domain'){reply.agent='finance';assert.equal(ui.render(reply),'');}
 else if(scenario==='malformed'){tool.summary.stages.draft='<script>private()</script>';
   const html=ui.render(reply);assert.ok(html.includes('暂不可完整展示'));assert.ok(!html.includes('private'));}
 else if(scenario==='inconsistent'){tool.summary.checked_batches=99;assert.ok(ui.render(reply).includes('暂不可完整展示'));}
 else{
   let connected=true,disabled=false;
   const button={get disabled(){return disabled},set disabled(v){disabled=v},get isConnected(){return connected},closest:()=>target};
   if(scenario==='wrong-entry')domain.value='admin';if(scenario==='disconnected')connected=false;
   await events.click[0]({target:{closest:()=>button}});
   assert.equal(paints,scenario==='entry'?1:0);assert.equal(disabled,false);
 }
 process.stdout.write(JSON.stringify({state:'PASS',scenario}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


@pytest.mark.parametrize('scenario', ['counts', 'incomplete', 'unavailable', 'other-domain', 'malformed',
    'inconsistent', 'entry', 'wrong-entry', 'disconnected', 'late-generation', 'late-session',
    'late-question', 'late-case', 'late-domain', 'late-target', 'late-input-return'])
def test_payroll_progress_and_navigation_stay_in_the_current_owner_view(scenario):
    node = shutil.which('node')
    assert node, 'Existing Node.js is required for UI regression.'
    result = subprocess.run([node, '-e', SCRIPT, str(ROOT / 'web/payroll_agent.js'), scenario],
        capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['state'] == 'PASS'


def test_workbench_loads_and_renders_summary_and_guarded_payroll_list():
    index = (ROOT / 'web/index.html').read_text(encoding='utf-8')
    app = (ROOT / 'web/app.js').read_text(encoding='utf-8')
    payroll = (ROOT / 'web/payroll.js').read_text(encoding='utf-8')
    assert '/static/payroll_agent.js' in index and 'PayrollAgentUI.render(result)' in app
    assert 'async function list(current=' in payroll and 'if(!current())return;' in payroll


def test_summary_user_copy_does_not_render_engineering_terms():
    raw = (ROOT / 'web/payroll_agent.js').read_text(encoding='utf-8')
    for term in ('固定意图白名单', '幂等', 'SQLite', '哈希', 'source_fingerprint'):
        assert term not in raw


def test_no_selection_query_button_matches_the_owner_intent_instruction():
    app = (ROOT / 'web/app.js').read_text(encoding='utf-8')
    assert '>核对当前记录</button>' in app
    assert '>核对所选记录</button>' not in app
