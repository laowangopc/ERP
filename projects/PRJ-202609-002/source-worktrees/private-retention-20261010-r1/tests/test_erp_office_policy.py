"""Business authority requirements; definitions only until development freeze."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from core.erp_office_policy import OfficePolicy, actor_snapshot, purchase_basis
from core.erp_office import redact_other_claims
from core.store import Conflict


@pytest.fixture
def setup():
    auth=SimpleNamespace(identity_mode='platform',sessions={},provider=SimpleNamespace(tenant_id='synthetic'))
    def account(subject,roles):
        value={'_sid':subject,'username':'platform:'+subject,'tenant_id':'synthetic','display_name':'测试'+subject,'roles':roles}
        auth.sessions[subject]=value
        return value
    employee=account('employee',['BUSINESS_USER'])
    reviewer=account('reviewer',['REVIEWER'])
    operator=account('operator',['OPERATOR'])
    admin=account('admin',['ADMIN'])
    row={'id':'synthetic-application','kind':'reimbursement','version':1,'data':{'office_schema':1,
        'office_owner':actor_snapshot(employee),'created_by':employee['username'],'status':'submitted',
        'submission':{'actor':employee['username']},'approval':None}}
    return OfficePolicy(auth),employee,reviewer,operator,admin,row


def test_submitter_and_other_reviewer_have_distinct_authority(setup):
    p,employee,reviewer,_,_,row=setup
    p.authority('reimbursement',row,'submit',employee)
    p.authority('reimbursement',row,'approve',reviewer)
    for account,action in [(employee,'approve'),(reviewer,'edit')]:
        with pytest.raises(HTTPException) as error:p.authority('reimbursement',row,action,account)
        assert error.value.status_code==403


def test_combined_roles_never_allow_self_approval(setup):
    p,employee,_,_,_,row=setup
    employee['roles']=['BUSINESS_USER','REVIEWER','ADMIN']
    with pytest.raises(HTTPException) as error:p.authority('reimbursement',row,'approve',employee)
    assert error.value.status_code==403


def test_admin_is_not_an_implicit_employee_or_reviewer(setup):
    p,_,_,_,admin,row=setup
    for action in ('submit','approve'):
        with pytest.raises(HTTPException):p.authority('reimbursement',row,action,admin)
    p.authority('reimbursement',row,'close',admin)


def test_payment_and_correction_require_financial_registration_role(setup):
    p,employee,reviewer,operator,_,row=setup
    for action in ('settle','release','close','reopen'):
        p.authority('reimbursement',row,action,operator)
        for account in (employee,reviewer):
            with pytest.raises(HTTPException):p.authority('reimbursement',row,action,account)


def test_different_employee_cannot_read_someone_elses_draft(setup):
    p,employee,reviewer,_,_,row=setup
    row['data'].pop('submission')
    p.read(row,employee)
    with pytest.raises(HTTPException) as error:p.read(row,reviewer)
    assert error.value.status_code==404


def test_current_role_and_session_are_rechecked_on_cached_command_guards(setup):
    p,_,reviewer,_,_,row=setup
    calls=[]
    guard=p.guarded('reimbursement',row,'approve',reviewer,reviewer['username'],lambda:calls.append('checked'))
    guard()
    reviewer['roles']=['BUSINESS_USER']
    with pytest.raises(HTTPException):guard()
    assert len(calls)==2
    reviewer['roles']=['REVIEWER']
    p.auth.sessions.clear()
    with pytest.raises(HTTPException):guard()


def test_copied_browser_identity_dictionary_cannot_act_as_server_session(setup):
    p,employee,_,_,_,row=setup
    with pytest.raises(HTTPException):p.authority('reimbursement',row,'submit',deepcopy(employee))


def test_legacy_history_is_not_implicitly_adopted_by_an_account(setup):
    p,employee,reviewer,_,admin,row=setup
    row['data'].pop('office_schema')
    for account in (employee,reviewer,admin):
        with pytest.raises(HTTPException):p.authority('reimbursement',row,'approve',account)


def test_self_claims_are_bound_to_account_subject_instead_of_a_typed_name(setup):
    p,employee,_,_,_,row=setup
    facts=SimpleNamespace(claimant_kind='self',employee_id=None,claimant=employee['display_name'],lines=[])
    p.claimant(facts,employee,row)
    facts.claimant='另一个人'
    with pytest.raises(HTTPException):p.claimant(facts,employee,row)


def test_uploading_new_reimbursement_proof_requires_return_to_review(setup):
    p,_,_,_,_,row=setup
    for status in ('submitted','approved','closed'):
        row['data']['status']=status
        with pytest.raises(Conflict):p.upload_state(row)
    row['data']['status']='returned'
    p.upload_state(row)


def test_reopening_cannot_reuse_old_approval_or_unchecked_allocations(setup):
    p,employee,reviewer,_,_,row=setup
    row['data']['approval']={'actor':reviewer['username'],'actor_identity':actor_snapshot(reviewer)}
    p.payment_ready(row)
    row['data']['office_reopened_pending_allocations']=['old-allocation']
    with pytest.raises(Conflict):p.payment_ready(row)
    row['data'].pop('office_reopened_pending_allocations')
    row['data']['approval']['actor']=employee['username']
    with pytest.raises(Conflict):p.payment_ready(row)


def test_purchase_approval_binds_actual_facts_and_originals_not_workflow_status():
    data={'code':'TEST-PO','title':'测试采购','status':'requested','originals':['original-1'],
          'procurement':{'revision':1,'budget':'100.00','lines':[{'line_id':'a','quantity':'1'}],
                         'quotes':[{'id':'quote','total':'80.00'}],'selection':{'quote_id':'quote'}}}
    original=purchase_basis(data)
    data['status']='approved';data['procurement']['approval']={'actor':'reviewer'}
    assert purchase_basis(data)==original
    for field,replacement in [('budget','120.00'),('lines',[{'line_id':'a','quantity':'2'}]),('quotes',[{'id':'quote','total':'90.00'}])]:
        changed=deepcopy(data);changed['procurement'][field]=replacement
        assert purchase_basis(changed)!=original
    changed=deepcopy(data);changed['originals'].append('original-2')
    assert purchase_basis(changed)!=original


def test_owner_conflict_view_keeps_relationship_but_hides_other_employee_facts():
    raw={'candidates':[{'other_claim_id':'other-id','other_code':'private-code',
        'basis':{'other':{'claimant':'private-person'},'other_originals':[{'filename':'private-file'}]},
        'candidate_fingerprint':'0'*64}]}
    view=redact_other_claims(raw)
    assert view['candidates'][0]['other_claim_id']=='other-id'
    assert view['candidates'][0]['candidate_fingerprint']=='0'*64
    assert 'private-' not in str(view)
    assert raw['candidates'][0]['other_code']=='private-code'
