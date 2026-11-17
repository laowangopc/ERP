"""No SOP route may bypass the same native expense guard or frozen confirmation."""
from copy import deepcopy
from pathlib import Path
import pytest

from tests.conftest import setup, client
from tests.test_flows import active
from tests.test_workflows import action, case, complete, template
from tests.test_workflow_evidence import put_file
from tests.test_offboarding_expenses import claim, unchanged, explicit_settlement_for_expense_case
from tests import test_reimbursements as exp
from tests.test_cashbook import confirmed
from tests.test_purchase_references import receipt_fixture
from core.employee_confirmation import validate_employee_confirmation, confirmation_digest


def offboard_flow(c):
    person=active(c)
    base='/api/workflows/people'
    starter=next(v['definition'] for v in c.get(base+'/linked-templates').json()
                 if v['definition']['code']=='B-09-LINKED')
    flow=case(c,template(c,base,starter),base,subject_id=person['id'],materials={'end':'2026-09-14'})
    for field in ('handover','accounts','archive'):
        flow=put_file(c,flow,field,base)
    for step in ('depart','handover','accounts','archive','labor_review'):
        flow=complete(c,flow,step,base)
    return person,flow,base


def test_linked_sop_cannot_finish_unpaid_claim_and_cannot_leave_snapshot(client,setup):
    person,flow,base=offboard_flow(client)
    explicit_settlement_for_expense_case(client, person)
    expense=claim(client,person,'approved')
    before=unchanged(setup[1])
    complete(client,flow,'finish',base,status=409)
    assert unchanged(setup[1])==before
    cash=confirmed(client,amount='100',party=person['data']['name'])
    expense=exp.close(client,exp.paid(client,expense,'100',cash))
    flow=complete(client,flow,'finish',base)
    receipt=flow['data']['steps']['finish']['result']['business']
    store=setup[1].state.domains['people_admin'].people
    employee=store.get(person['id'])
    assert employee['data']['status']=='departed'
    assert employee['data']['offboarding_settlement_review']['assessment']['ready']
    review=employee['data']['offboarding_expense_review']
    assert review['via']=='linked-sop' and review['assessment']['ready']
    assert review['assessment']['items'][0]['id']==expense['id']
    snapshot=store.get(receipt['employee_snapshot']['id'])
    assert snapshot['data']['after']['data']['offboarding_expense_review']==review
    validate_employee_confirmation(snapshot,receipt['employee_snapshot'],receipt,flow['id'],'finish',
                                   flow['data']['steps']['finish']['result']['note'])
    bad=deepcopy(snapshot)
    bad['data']['after']['data']['offboarding_expense_review']['assessment']['employee_id']=str(__import__('uuid').uuid4())
    assessment=bad['data']['after']['data']['offboarding_expense_review']['assessment']
    assessment['fingerprint']=confirmation_digest({k:v for k,v in assessment.items() if k!='fingerprint'})
    reference={**receipt['employee_snapshot'],'sha256':confirmation_digest(bad['data'])}
    forged={**receipt,'employee_snapshot':reference}
    with pytest.raises(ValueError):
        validate_employee_confirmation(bad,reference,forged,flow['id'],'finish',
                                       flow['data']['steps']['finish']['result']['note'])


def test_read_facade_rejects_writes_and_does_not_leak_people_tables(setup,client):
    from core.offboarding_expenses import FinanceReads,SCHEMA
    people=setup[1].state.domains['people_admin']
    person=active(client)
    with people.people.connect() as db:
        people.offboarding_expenses.assessment(people.people.get(person['id'],db),db)
        reads=FinanceReads(db)
        assert reads.execute("SELECT COUNT(*) FROM records WHERE kind='employee'").fetchone()[0]==0
        with pytest.raises(ValueError):reads.execute('DELETE FROM records')
        with pytest.raises(ValueError):reads.execute("UPDATE identity SET domain='wrong'")
        with pytest.raises(ValueError):reads.execute('SELECT * FROM main.records')
        with pytest.raises(ValueError):FinanceReads(db, 'main')
        with pytest.raises(ValueError):FinanceReads(db, 'business_people')
        admin = FinanceReads(db, 'business_admin')
        assert admin.execute("SELECT COUNT(*) FROM records WHERE kind='employee'").fetchone()[0] == 0
        with pytest.raises(ValueError):admin.execute('SELECT * FROM employee_expenses.records')
        with pytest.raises(ValueError):admin.execute('DELETE FROM records')


def test_linked_sop_with_native_receipt_reuses_admin_occupancy_transaction(client,setup):
    person,flow,base=offboard_flow(client)
    explicit_settlement_for_expense_case(client, person)
    engine,identifier,_,_=receipt_fixture(setup[2])
    try:
        row=exp.submitted(client,claimant_kind='employee',employee_id=person['id'],
            claimant=person['data']['name'],lines=[dict(key='travel',category='交通',
                expense_on='2026-09-14',merchant='测试供应商甲',description='测试有票费用',
                amount='100',receipt_id=identifier,exception_reason='')])
        row=exp.approve(client,row)
        cash=confirmed(client,amount='100',party=person['data']['name'])
        row=exp.close(client,exp.paid(client,row,'100',cash))
        flow=complete(client,flow,'finish',base)
        employee=setup[1].state.domains['people_admin'].people.get(person['id'])
        check=employee['data']['offboarding_expense_review']['assessment']
        assert check['ready'] and check['items'][0]['id']==row['id']
        assert flow['data']['steps']['finish']['result']['business']['employee_snapshot']['id']
    finally:
        engine.dispose()


def test_employee_expense_ui_entry_return_and_no_technical_copy():
    root=Path(__file__).resolve().parents[2]/'integration/web'
    script=(root/'offboarding_expenses.js').read_text(encoding='utf-8')
    assert 'offboarding_expenses.js' in (root/'index.html').read_text(encoding='utf-8')
    assert 'data-expense-check=' in (root/'app.js').read_text(encoding='utf-8')
    assert '打开原报销单' in script and '返回员工报销核对' in script
    for word in ('fingerprint','idempotence','SQLite','manifest','CSRF'):
        assert word not in script


@pytest.mark.parametrize('scenario', ['formatter-and-error', 'error-then-success'])
def test_employee_expense_actual_javascript_execution(scenario):
    import shutil
    import subprocess
    node = shutil.which('node')
    assert node, 'The existing Node toolchain is required for the actual JavaScript regression.'
    result = subprocess.run([node, str(Path(__file__).with_name('offboarding_expense_ui_runner.js')), scenario],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"state":"PASS"' in result.stdout and '"actual_notice_function":true' in result.stdout
