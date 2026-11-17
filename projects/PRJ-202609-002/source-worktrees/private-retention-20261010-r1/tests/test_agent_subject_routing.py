"""Start real typed SOPs through the existing UUID-only owner approval path."""
from pathlib import Path
import shutil
import subprocess

import pytest

from tests.test_workflows import key, post, template
from tests.test_flows import confirm, intake
from tests import test_payroll_preparation as payroll
from tests import test_payroll_workflow as payroll_sop
from tests import test_people_lifecycle_sop as lifecycle
from tests import test_renewals as renewals
from tests import test_renewal_linked_workflow as renewal_sop
from tests import test_finance_workflows as finance_sop
from tests import test_handover_workflows as handover
from tests import test_legal_review_sop as legal_sop


def native_snapshot(app):
    people = app.state.domains['people_admin']
    return {name:store.export() for name,store in {
        'legal':app.state.domains['legal'].store, 'people':people.people,
        'admin':people.admin, 'cashbook':app.state.cashbook.store}.items()}


def start_approved(client, item, domain, identifier):
    path = '/api/agent-runs/proposals'
    p = post(client,path,{'domain':domain,'intent':domain+'.workflow.start',
        'payload':{'template_id':item['id'],'subject_id':identifier},'request_key':key()})
    assert p['status']=='pending_approval'
    assert client.post(path+'/'+p['id']+'/execute').status_code==409
    assert client.post(path+'/'+p['id']+'/approve',json={}).status_code==200
    result = post(client,path+'/'+p['id']+'/execute',{})
    assert result['action_performed'] and result['mutated']
    assert post(client,path+'/'+p['id']+'/execute',{}) == result
    row = client.get('/api/workflows/'+domain+'/cases/'+result['business_result']['case_id']).json()
    assert row['data']['created_by']=='admin' and row['data']['status']=='active'
    assert all(step['status']=='pending' for step in row['data']['steps'].values())
    return row


def test_agent_can_start_native_payroll_batch_without_preparing_or_paying(client, setup):
    native = payroll.batch(client)
    item = template(client,payroll_sop.BASE,payroll_sop.definition(client))
    before = native_snapshot(setup[1])
    row = start_approved(client,item,'people',native['id'])
    assert row['data']['binding']['kind']=='people_payroll'
    assert row['data']['binding']['id']==native['id']
    assert native_snapshot(setup[1])==before
    assert client.get(payroll.BASE+'/'+native['id']).json()['data']['status']=='draft'


@pytest.mark.parametrize('kind', lifecycle.KINDS)
def test_agent_can_start_exact_lifecycle_subject_without_changing_employee(client, setup, kind):
    _, selection = lifecycle.native(client,kind,pending=True)
    definitions = client.get(lifecycle.BASE+'/linked-templates').json()
    definition = next(row['definition'] for row in definitions if row['definition']['code']=='B-08-'+kind.upper())
    item = template(client,lifecycle.BASE,definition)
    before = native_snapshot(setup[1])
    row = start_approved(client,item,'people',selection.split(':')[1])
    assert row['data']['binding']['kind']=='people_lifecycle'
    assert row['data']['binding']['subtype']==kind
    assert row['data']['binding']['selection']==selection
    assert native_snapshot(setup[1])==before


def test_agent_can_start_exact_renewal_cycle_without_renewing_or_deciding(client, setup):
    native,_ = renewals.ready(client,renewals.create(client))
    item = renewal_sop.template(client)
    before = native_snapshot(setup[1])
    row = start_approved(client,item,'admin',renewal_sop.cycle(native))
    binding = row['data']['binding']
    assert binding['kind']=='renewal' and binding['id']==native['id']
    assert binding['cycle_id']==renewal_sop.cycle(native) and binding['period_no']==1
    assert native_snapshot(setup[1])==before


def test_agent_old_renewal_cycle_does_not_silently_select_the_latest_cycle(client, setup):
    native = renewal_sop.close_native(client)
    old_cycle = renewal_sop.cycle(native)
    native,_ = renewals.ready(client,native)
    new_cycle = renewal_sop.cycle(native)
    assert old_cycle!=new_cycle
    item = renewal_sop.template(client)
    before = native_snapshot(setup[1])
    old = start_approved(client,item,'admin',old_cycle)
    new = start_approved(client,item,'admin',new_cycle)
    assert old['data']['binding']['id']==new['data']['binding']['id']==native['id']
    assert old['data']['binding']['cycle_id']==old_cycle and old['data']['binding']['period_no']==1
    assert new['data']['binding']['cycle_id']==new_cycle and new['data']['binding']['period_no']==2
    assert native_snapshot(setup[1])==before


def test_agent_month_handover_observes_native_package_without_delivering_it(client, setup):
    service,native,_,original = handover.native(setup[2])
    item = template(client,finance_sop.BASE,finance_sop.linked(client,'B-02-LINKED'))
    before = native_snapshot(setup[1])
    native_before = service.detail(native['id'])
    original_before = original.read_bytes()
    row = start_approved(client,item,'finance',native['id'])
    assert row['data']['binding']['kind']=='handover'
    assert row['data']['binding']['id']=='handover:'+native['id']
    assert native_snapshot(setup[1])==before
    assert service.detail(native['id'])==native_before and original.read_bytes()==original_before


@pytest.mark.parametrize('prefix', ['payroll:', 'probation:', 'assignment:', 'labor:', 'renew:'])
def test_raw_typed_text_remains_refused_at_approval_boundary(client, setup, prefix):
    native = confirm(client,intake(client))
    item = template(client,legal_sop.BASE,legal_sop.spec(client))
    before = native_snapshot(setup[1])
    audit = client.get('/api/agent-runs/audit').json()
    result = client.post('/api/agent-runs/proposals',json={
        'domain':'legal','intent':'legal.workflow.start',
        'payload':{'template_id':item['id'],'subject_id':prefix+native['id']}})
    assert result.status_code==422
    assert native_snapshot(setup[1])==before and client.get('/api/agent-runs/audit').json()==audit


@pytest.mark.parametrize('scenario', [
    'legal-review','legal-document','legal-fulfillment',
    'finance-expense','finance-obligation','finance-handover',
    'people-payroll','people-probation','people-assignment','people-labor','people-employee',
    'admin-renewal','admin-document','admin-meeting','admin-purchase','admin-inventory',
    'admin-repair','admin-loan','admin-return','people-payroll-empty',
])
def test_actual_agent_dropdown_filters_business_kind_and_emits_uuid_only(scenario):
    node = shutil.which('node')
    assert node, 'Existing Node required; no skip, downloads or new environment'
    source = Path(__file__).absolute().parents[1]/'web/app.js'
    code = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8'),scenario=process.argv[2];
const start=source.indexOf('function updateAgentWorkflowSubject(){');
const end=source.indexOf('\nfunction renderAgentAttention(',start);assert(start>=0&&end>start);
const id=n=>'00000000-0000-4000-8000-'+String(n).padStart(12,'0');
const specs={
 'legal-review':['legal.review_intake','CUSTOM',1],
 'legal-document':['legal.document_review','CUSTOM',2],
 'legal-fulfillment':['legal.contract_review','CUSTOM',3],
 'finance-expense':['finance.expense_review','CUSTOM',4],
 'finance-obligation':['finance.obligation_review','CUSTOM',5],
 'finance-handover':['finance.handover_review','CUSTOM',6],
 'people-payroll':['people.payroll_prepare','H10-PAYROLL',7],
 'people-probation':['people.lifecycle_prepare','B-08-PROBATION',8],
 'people-assignment':['people.lifecycle_prepare','B-08-ASSIGNMENT',9],
 'people-labor':['people.lifecycle_prepare','B-08-LABOR',10],
 'people-employee':['people.documents','B-07-LINKED',11],
 'admin-renewal':['admin.renewal_record','B-12-LINKED',12],
 'admin-document':['admin.document_review','B-14-LINKED',13],
 'admin-meeting':['admin.meeting_record','B-13-LINKED',14],
 'admin-purchase':['admin.purchase_record','B-10-LINKED',15],
 'admin-inventory':['admin.asset_inventory_scope','B-11-INVENTORY',16],
 'admin-repair':['admin.asset_repair_start','B-11-REPAIR',17],
 'admin-loan':['admin.loan','B-11-LOAN',17],
 'admin-return':['admin.return','B-11-RETURN',17],
 'people-payroll-empty':['people.payroll_prepare','H10-PAYROLL',7],
};
const [action,templateCode,wanted]=specs[scenario];
const types=['contract_review','contract_document','contract','reimbursement','obligation','handover',
 'people_payroll','people_lifecycle','people_lifecycle','people_lifecycle','employee',
 'renewal','document_archive','meeting','purchase','asset_inventory','asset'];
const rows=types.map((kind,i)=>({id:id(i+1),kind,label:'对象'+(i+1)+'<img src=x>',code:'TEST',
 status:kind==='asset'?'available':kind==='asset_inventory'?'open':'active',
 ...(['purchase','meeting','asset_inventory'].includes(kind)?{evidence_backed:true}:{})}));
for(const [n,prefix] of [[1,'review'],[2,'document'],[6,'handover'],[7,'payroll'],[8,'probation'],[9,'assignment'],[10,'labor']])rows[n-1].id=prefix+':'+id(n);
for(const [n,kind] of [[8,'probation'],[9,'assignment'],[10,'labor']])rows[n-1].lifecycle_kind=kind;
rows[11].record_id=id(90);rows[11].cycle_id=id(12);rows[11].id='renew:'+id(90)+':'+id(12);
const subjects=rows.filter(row=>scenario!=='people-payroll-empty'||row.kind!=='people_payroll');
const template={id:'template',data:{definition:{code:templateCode,steps:[{action}]}}};
const elements={'#agent-workflow-template':{value:'template'},'#agent-workflow-subject-wrap':{},
 '#agent-workflow-subject':{},'#agent-workflow-form button.primary':{},'#agent-workflow-hint':{}};
const escape=x=>String(x).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const context={agentFlow:{domain:scenario.split('-')[0],templates:[template],subjects},$:s=>elements[s],esc:escape};
vm.createContext(context);vm.runInContext(source.slice(start,end)+'\nupdateAgentWorkflowSubject();',context);
const html=elements['#agent-workflow-subject'].innerHTML;
if(scenario==='people-payroll-empty')assert.equal(elements['#agent-workflow-form button.primary'].disabled,true);
else{assert.equal(elements['#agent-workflow-form button.primary'].disabled,false);
 assert(html.includes('value="'+id(wanted)+'"'));assert(html.includes('对象'+wanted+'&lt;img'));
 for(let n=1;n<=17;n++)if(n!==wanted)assert(!html.includes('对象'+n+'&lt;img'));
 assert(!html.includes('<img'));assert(!/value="(?:review|document|handover|payroll|probation|assignment|labor|renew):/.test(html));}
console.log(JSON.stringify({actual_function:true,scenario,real_network_calls:0,browser_acceptance:false}));
'''
    result = subprocess.run([node,'-e',code,str(source),scenario],capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stdout+'\n'+result.stderr
    assert '"actual_function":true' in result.stdout and '"real_network_calls":0' in result.stdout
