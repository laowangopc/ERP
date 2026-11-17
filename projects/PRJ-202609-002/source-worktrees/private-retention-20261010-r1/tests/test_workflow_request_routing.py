"""An explicit filing request must not silently become an unrelated ledger read."""
import json
from pathlib import Path
import shutil
import subprocess

import httpx
import pytest

from agents.semantic_intent import route_deterministic
from tests.test_finance_account_agent import snapshot
from tests.test_local_workflow_model import active_template, workbench

REQUESTS = (
    ('people', '我要申请请假'),
    ('people', '帮我申请加班'),
    ('people', '我要请假'),
    ('people', '请准备本月工资资料'),
    ('people', '新建工资结算核对事项'),
    ('finance', '我要新建本月预算'),
    ('finance', '请帮我登记银行账户'),
    ('finance', '我要作废这张发票'),
    ('legal', '请新建合同义务'),
    ('legal', '我要发起合同审查'),
    ('admin', '帮我发起办公采购'),
    ('admin', '请安排设备维修'),
)
READS = (
    ('people', '我要查看请假情况', 'people.time_summary'),
    ('people', '帮我查询加班记录', 'people.time_summary'),
    ('people', '查看已提交的请假申请', 'people.time_summary'),
    ('people', '申请请假的办理进度', 'people.time_summary'),
    ('people', '不要申请请假，只查看请假记录', 'people.time_summary'),
    ('people', '我已经申请过请假，查看当前进度', 'people.time_summary'),
    ('people', '查看工资资料准备进度', 'people.payroll_summary'),
    ('finance', '我想看看预算和现金流情况', 'finance.spending_analysis'),
    ('finance', '查看银行账户登记情况', 'finance.account_summary'),
    ('finance', '我要看看作废发票', 'finance.receipt.adjustments'),
    ('legal', '查看合同义务汇总', 'legal.obligation_summary'),
)


@pytest.mark.parametrize('domain,question', REQUESTS)
def test_explicit_request_preserves_filing_intent_without_creating_anything(domain, question):
    result = route_deterministic(domain, question)
    assert result['intent'] == domain + '.workflow.start'
    assert result['request_kind'] == 'workflow'
    assert result['needs_clarification'] and result['requires_human_confirmation']
    assert result['mutated'] is False


@pytest.mark.parametrize('domain,question,intent', READS)
def test_query_past_or_negated_action_keeps_its_existing_read_intent(domain, question, intent):
    result = route_deterministic(domain, question)
    assert result['intent'] == intent
    assert result.get('request_kind') != 'workflow' and result['mutated'] is False


@pytest.mark.parametrize('domain,question', (
    ('people', '不要帮我申请请假'), ('finance', '暂时不要创建预算'),
    ('admin', '不需要帮我办理办公采购'),
))
def test_negated_action_alone_requires_clarification_not_a_ledger_read(domain, question):
    result = route_deterministic(domain, question)
    assert result['intent'] is None and result['request_kind'] == 'clarification'
    assert result['needs_clarification'] and result['mutated'] is False


@pytest.mark.parametrize('domain,question,read_intent', (
    ('people', '先查看请假情况，然后帮我申请请假', 'people.time_summary'),
    ('finance', '查看本月预算，然后新建下月预算', 'finance.spending_analysis'),
    ('legal', '查询合同义务汇总，再帮我新建合同义务', 'legal.obligation_summary'),
))
def test_mixed_query_and_request_requires_the_owner_to_choose(domain, question, read_intent):
    result = route_deterministic(domain, question)
    assert result['intent'] is None and result['request_kind'] == 'clarification'
    assert set(result['candidate_intents']) == {read_intent, domain + '.workflow.start'}
    assert result['needs_clarification'] and result['mutated'] is False


def query(c, domain, endpoint, question, **selected):
    response = c.post(f'/api/agents/{domain}/{endpoint}', json={
        'question': question, 'synthetic': True, **selected})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('domain,question,name', (
    pytest.param('finance', '我要新建本月预算', '本月预算办理', id='finance-我要新建本月预算-预算办理'),
    ('legal', '请新建合同义务', '合同义务办理'),
    ('people', '我要申请请假', '请假办理'),
    ('admin', '帮我发起办公采购', '办公采购办理'),
))
def test_real_api_previews_templates_without_model_or_business_reads(tmp_path, monkeypatch, domain, question, name):
    calls = []
    def responder(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps({
            'intent': domain + '.review_checks', 'confidence': 'high', 'needs_clarification': False})}}]})
    c, app = workbench(tmp_path, responder)
    template = active_template(c, domain, name=name)
    before = snapshot(app)
    def forbidden(*args, **kwargs):
        pytest.fail('The owner requested a workflow, not a business-ledger read.')
    reads = app.state.agent_hub.read_tools
    for method in ('checks', 'attention', 'receipt_search', 'receipt_adjustments', 'spending_analysis',
                   'spending_metrics', 'time_summary', 'legal_obligation_summary', 'finance_account_summary',
                   'funds_forecast', 'recruitment_summary', 'payroll_summary', 'recurring_summary'):
        monkeypatch.setattr(reads, method, forbidden)
    preview = query(c, domain, 'intent', question)
    answer = query(c, domain, 'ask', question)
    assert preview['intent'] == answer['intent'] == domain + '.workflow.start'
    assert answer['mode'] == 'workflow-request-local' and answer['request_kind'] == 'workflow'
    assert answer['tool_call'] is None and answer['evidence'] == []
    assert answer['model'] is None and answer['model_used'] is False and calls == []
    assert answer['mutated'] is False and answer['requires_human_confirmation']
    advice = answer['workflow_suggestion']
    assert advice['match']['template_id'] == template['id']
    assert advice['match']['preview']['steps'] and advice['proposed'] is False
    assert snapshot(app) == before and c.get('/api/agent-runs/proposals').json() == []
    assert c.get(f'/api/workflows/{domain}/cases').json() == []
    monkeypatch.undo()  # Owner-approved execution may perform its normal business checks.
    proposal = c.post('/api/agent-runs/proposals', json={
        'domain': domain, 'intent': domain + '.workflow.start',
        'payload': {'template_id': advice['match']['template_id']},
        'request_key': 'explicit-owner-workflow-' + domain}).json()
    assert proposal['status'] == 'pending_approval' and snapshot(app) == before
    base = '/api/agent-runs/proposals/' + proposal['id']
    assert c.post(base + '/execute').status_code == 409
    assert c.post(base + '/approve', json={}).status_code == 200 and snapshot(app) == before
    executed = c.post(base + '/execute')
    assert executed.status_code == 200, executed.text
    assert len(c.get(f'/api/workflows/{domain}/cases').json()) == 1
    assert c.post(base + '/execute').status_code == 200
    assert len(c.get(f'/api/workflows/{domain}/cases').json()) == 1


def test_mixed_or_negated_api_request_does_not_consult_model_or_read_ledger(tmp_path, monkeypatch):
    calls = []
    c, app = workbench(tmp_path, lambda request: calls.append(request) or httpx.Response(503))
    before = snapshot(app)
    def forbidden(*args, **kwargs):
        pytest.fail('Clarify first; do not inspect an unselected ledger.')
    for method in ('checks', 'attention', 'time_summary'):
        monkeypatch.setattr(app.state.agent_hub.read_tools, method, forbidden)
    for question in ('不要申请请假', '查看请假情况，然后帮我申请请假'):
        for endpoint in ('intent', 'ask'):
            result = query(c, 'people', endpoint, question)
            assert result['intent'] is None and result['needs_clarification']
            if endpoint == 'ask':
                assert result['mode'] == 'clarification-local'
                assert result['tool_call'] is None and result['evidence'] == []
    assert calls == [] and snapshot(app) == before


def test_no_enabled_template_does_not_fabricate_match_or_proposal(client, setup):
    before = snapshot(setup[1])
    result = query(client, 'people', 'ask', '我要申请请假')
    assert result['mode'] == 'workflow-request-local'
    assert result['workflow_suggestion']['match'] is None
    assert result['workflow_suggestion']['candidates'] == []
    assert result['next_steps'] and result['mutated'] is False
    assert snapshot(setup[1]) == before and client.get('/api/agent-runs/proposals').json() == []


def test_request_keeps_existing_session_and_csrf_guards(client):
    csrf = client.headers.pop('x-csrf-token')
    for endpoint in ('intent', 'ask'):
        assert client.post('/api/agents/people/' + endpoint, json={
            'question': '我要申请请假', 'synthetic': True}).status_code == 403
    client.headers['x-csrf-token'] = csrf
    assert client.post('/api/logout').status_code == 200
    for endpoint in ('intent', 'ask'):
        assert client.post('/api/agents/people/' + endpoint, json={
            'question': '我要申请请假', 'synthetic': True}).status_code == 401


UI_SCRIPT = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8').replace(/\r\n/g,'\n'),scenario=process.argv[2],target={},notices=[];
const match={template_id:'11111111-1111-4111-8111-111111111111',revision:1,name:'请假办理',preview:{steps:[]}};
const result={intent:'people.workflow.start',request_kind:'workflow',intent_label:'发起办理',confidence:'medium',
 needs_clarification:true,requires_human_confirmation:true,mutated:false,model:null,model_used:false,
 message:'请先选择适用流程，再核对材料和办理对象。',answer:'请先选择适用流程，再核对材料和办理对象。',
 mode:'workflow-request-local',evidence:[],tool_call:null,next_steps:['选择适用流程，核对材料和办理对象'],
 workflow_suggestion:{match,candidates:[match],mutated:false,proposed:false},
 data_boundary:'没有读取业务原件或建立办理记录。'};
const form={question:{value:'我要申请请假'},domain:{value:'people'},case_id:{value:''},synthetic:{checked:true}};
const ctx={button:{disabled:false,dataset:{agentIntent:'true'}},realData:false,form,data:{domain:'people'},payload:{},
 $:s=>s==='#agent-form'?form:target,esc:v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
 labels:{people:'人力智能体'},attentionTriggers:{},notice:text=>notices.push(text),api:async()=>result,
 RecruitmentAgentUI:{ask:async()=>result,render:()=>''},PayrollAgentUI:{render:()=>''}};
let begin,end;
if(scenario==='ask'){
 begin=source.indexOf('        const result=await RecruitmentAgentUI.ask(');end=source.indexOf('\n      }\n    }',begin);
}else{begin=source.indexOf('    if(button.dataset.agentIntent){');end=source.indexOf('    if(button.dataset.agentCaseOpen)',begin);}
assert.ok(begin>0&&end>begin);vm.createContext(ctx);
const cloudHelper=source.match(/^function allowsCloud\(form\)\{[^\n]*\}$/m);
assert.ok(cloudHelper,'Load the real consent helper used by the extracted preview');
vm.runInContext(cloudHelper[0],ctx);
assert.equal(vm.runInContext('allowsCloud(form)',ctx),false);

vm.runInContext('(async()=>{'+source.slice(begin,end)+'})()',ctx).then(()=>{
 const html=target.innerHTML;assert.ok(html.includes('发起办理')||html.includes('选择办理流程'));
 assert.ok(!html.includes('people.workflow.start')&&!html.includes('medium')&&!html.includes('将按已登记记录查询'));
 assert.ok(!notices.at(-1).includes('已按现有记录'));
 if(scenario==='ask'){
  assert.equal((html.match(/data-agent-template=/g)||[]).length,1);
  assert.ok(html.includes(match.template_id)&&html.includes('请假办理'));
 }
 process.stdout.write(JSON.stringify({state:'PASS',scenario}));
}).catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


@pytest.mark.parametrize('scenario', ['preview', 'ask'])
def test_actual_ui_displays_workflow_choice_instead_of_claiming_a_ledger_query(scenario):
    node = shutil.which('node')
    assert node, 'Reuse the installed Node runtime.'
    result = subprocess.run([node, '-e', UI_SCRIPT, str(Path(__file__).resolve().parents[1] / 'web/app.js'), scenario],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'state': 'PASS', 'scenario': scenario}

