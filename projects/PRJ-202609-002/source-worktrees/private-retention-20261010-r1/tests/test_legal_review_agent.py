"""Typed legal SOPs use opaque approval references without business-body audit."""
import json
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4

import pytest

from tests.test_flows import confirm, intake
from tests.test_workflows import key, post, template
from tests import test_legal_review_sop as review
from tests import test_legal_document_workflows as documents
from tests.test_harness_sessions import controller
from tests.test_harness_step_proposals import ready_turn, draft, approve, execute


def proposal(client, item, subject):
    return post(client, '/api/agent-runs/proposals', {
        'domain':'legal', 'intent':'legal.workflow.start',
        'payload':{'template_id':item['id'], 'subject_id':subject}, 'request_key':key()})


@pytest.mark.parametrize('kind', ['review','document'])
def test_approved_agent_starts_selected_typed_legal_case_once_without_native_write(client, setup, kind):
    native = confirm(client, intake(client))
    definition = review.spec(client) if kind == 'review' else documents.spec(client)
    item = template(client, review.BASE, definition)
    before = setup[1].state.domains['legal'].store.export()
    p = proposal(client, item, native['id'])
    assert p['status'] == 'pending_approval'
    assert client.get(review.BASE+'/cases').json() == []
    assert client.post('/api/agent-runs/proposals/'+p['id']+'/execute').status_code == 409
    assert client.post('/api/agent-runs/proposals/'+p['id']+'/approve',json={}).status_code == 200
    result = post(client, '/api/agent-runs/proposals/'+p['id']+'/execute', {})
    row = client.get(review.BASE+'/cases/'+result['business_result']['case_id']).json()
    assert row['data']['binding']['kind'] == 'contract_'+kind
    assert row['data']['binding']['id'] == native['id']
    assert all(step['status']=='pending' for step in row['data']['steps'].values())
    assert result['action_performed'] and result['mutated']
    assert post(client, '/api/agent-runs/proposals/'+p['id']+'/execute', {}) == result
    assert len(client.get(review.BASE+'/cases').json()) == 1
    assert setup[1].state.domains['legal'].store.export() == before
    audit = client.get('/api/agent-runs/audit').json()
    assert audit['verified']
    assert kind+':'+native['id'] not in json.dumps(audit,ensure_ascii=False)


@pytest.mark.parametrize('prefix', ['review:', 'document:'])
def test_typed_subject_text_is_still_refused_at_opaque_agent_boundary(client, setup, prefix):
    native = confirm(client, intake(client))
    item = template(client, review.BASE, review.spec(client))
    before = documents.snapshot(setup)
    audit = client.get('/api/agent-runs/audit').json()
    response = client.post('/api/agent-runs/proposals',json={
        'domain':'legal','intent':'legal.workflow.start',
        'payload':{'template_id':item['id'],'subject_id':prefix+native['id']}})
    assert response.status_code == 422
    assert documents.snapshot(setup) == before
    assert client.get('/api/agent-runs/audit').json() == audit


def test_unknown_subject_cannot_create_a_review_case_after_approval(client, setup):
    item = template(client, review.BASE, review.spec(client))
    p = proposal(client,item,str(uuid4()))
    assert client.post('/api/agent-runs/proposals/'+p['id']+'/approve',json={}).status_code==200
    before = documents.snapshot(setup)
    result = client.post('/api/agent-runs/proposals/'+p['id']+'/execute')
    assert result.status_code in (404,409,422)
    assert documents.snapshot(setup) == before
    assert client.get(review.BASE+'/cases').json() == []


def test_stopped_review_template_cannot_be_started_by_an_approved_agent(client, setup):
    native = confirm(client,intake(client))
    item = template(client, review.BASE, review.spec(client))
    p = proposal(client,item,native['id'])
    assert client.post('/api/agent-runs/proposals/'+p['id']+'/approve',json={}).status_code==200
    post(client, review.BASE+'/templates/'+item['id']+'/action', {
        'key':key(),'version':item['version'],'action':'retire','confirmed':True,'note':'合成测试停用'})
    before = documents.snapshot(setup)
    result = client.post('/api/agent-runs/proposals/'+p['id']+'/execute')
    assert result.status_code in (409,422)
    assert documents.snapshot(setup) == before
    assert client.get(review.BASE+'/cases').json() == []


def test_existing_harness_owner_proposal_executes_review_check_without_native_write(controller):
    client, app, _, _ = controller
    native = confirm(client, intake(client))
    row = review.begin(client,native)
    before = app.state.domains['legal'].store.export()
    row, session = ready_turn(controller,'legal',row=row,step='intake')
    p = draft(client,session,'legal')
    assert p['status']=='pending_approval'
    assert review.fresh(client,row)['data']['steps']['intake']['status']=='pending'
    p = approve(client,p)
    approved = p
    p = execute(client,p)
    assert p['status']=='executed' and execute(client,approved)==p
    saved = review.fresh(client,row)
    step = saved['data']['steps']['intake']
    assert step['status']=='done' and step['result']['actor']=='admin'
    assert step['result']['business']['observational'] is True
    assert app.state.domains['legal'].store.export() == before


@pytest.mark.parametrize('scenario', ['review','document','fulfillment','review-empty','escaped-review','payroll-control'])
def test_actual_agent_subject_dropdown_selects_kind_and_only_opaque_uuid(scenario):
    node = shutil.which('node')
    assert node, 'Existing Node required; no skip or installation'
    source = Path(__file__).absolute().parents[1]/'web/app.js'
    code = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8'),scenario=process.argv[2];
const start=source.indexOf('function updateAgentWorkflowSubject(){');
const end=source.indexOf('\nfunction renderAgentAttention(',start);assert(start>=0&&end>start);
const id='11111111-1111-4111-8111-111111111111';
const action=scenario==='document'?'legal.document_review':scenario==='fulfillment'?'legal.contract_review':scenario==='payroll-control'?'people.payroll_prepare':'legal.review_intake';
const template={id:'template',data:{definition:{code:scenario==='payroll-control'?'H10-PAYROLL':'CUSTOM',steps:[{action}]}}};
const subjects=[{id,kind:'contract',label:'履约对象',code:'PLAIN'},
 {id:'review:'+id,kind:'contract_review',label:scenario==='escaped-review'?'<img src=x onerror=evil()>':'审查对象',code:'REVIEW'},
 {id:'document:'+id,kind:'contract_document',label:'文稿对象',code:'DOCUMENT'},
 {id,kind:'people_payroll',label:'工资对象',code:'PAYROLL'}].filter(r=>scenario!=='review-empty'||r.kind!=='contract_review');
const selected={value:'template'},wrap={},select={},button={},hint={};
const elements={'#agent-workflow-template':selected,'#agent-workflow-subject-wrap':wrap,'#agent-workflow-subject':select,'#agent-workflow-form button.primary':button,'#agent-workflow-hint':hint};
const escape=x=>String(x).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const context={agentFlow:{domain:scenario==='payroll-control'?'people':'legal',templates:[template],subjects},$:s=>elements[s],esc:escape};
vm.createContext(context);vm.runInContext(source.slice(start,end)+'\nupdateAgentWorkflowSubject();',context);
assert.equal(wrap.hidden,false);assert.equal(select.required,true);
if(scenario==='review-empty'){assert.equal(button.disabled,true);assert.equal(hint.hidden,false);assert(!select.innerHTML.includes('履约对象'));}
else{assert.equal(button.disabled,false);assert(select.innerHTML.includes('value="'+id+'"'));assert(!select.innerHTML.includes('value="review:'));assert(!select.innerHTML.includes('value="document:'));
 const label=scenario==='document'?'文稿对象':scenario==='fulfillment'?'履约对象':scenario==='payroll-control'?'工资对象':scenario==='escaped-review'?'&lt;img':'审查对象';assert(select.innerHTML.includes(label));
 for(const foreign of ['文稿对象','履约对象','审查对象','工资对象'])if(foreign!==label)assert(!select.innerHTML.includes(foreign));assert(!select.innerHTML.includes('<img'));}
console.log(JSON.stringify({actual_function:true,real_network_calls:0,browser_acceptance:false,scenario}));
'''
    result = subprocess.run([node,'-e',code,str(source),scenario],capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode == 0, result.stdout+'\n'+result.stderr
    assert '"actual_function":true' in result.stdout and '"real_network_calls":0' in result.stdout
