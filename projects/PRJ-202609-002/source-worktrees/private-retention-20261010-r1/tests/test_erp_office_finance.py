"""Current-account finance boundaries. Defined now; execute after source freeze."""
from types import SimpleNamespace
import pytest
from fastapi import HTTPException

from core.erp_office_policy import OfficePolicy, actor_snapshot
from core.store import Conflict


@pytest.fixture
def fixture():
    auth=SimpleNamespace(identity_mode='platform',sessions={},provider=SimpleNamespace(tenant_id='synthetic'))
    def user(subject,roles):
        entry={'_sid':subject,'username':'platform:'+subject,'display_name':'测试'+subject,
               'tenant_id':'synthetic','roles':roles}
        auth.sessions[subject]=entry
        return entry
    owner=user('employee',['BUSINESS_USER']);reviewer=user('reviewer',['REVIEWER'])
    operator=user('operator',['OPERATOR']);admin=user('admin',['ADMIN'])
    purchase={'kind':'purchase','data':{'office_schema':1,'office_owner':actor_snapshot(owner),
        'procurement':{'office_submission':{'actor':owner['username']},
            'approval':{'actor':reviewer['username'],'actor_identity':actor_snapshot(reviewer)}}}}
    return OfficePolicy(auth),owner,reviewer,operator,admin,purchase


def test_employees_and_reviewers_cannot_register_or_change_global_cashbook(fixture):
    policy,owner,reviewer,operator,admin,_=fixture
    for person in (owner,reviewer):
        with pytest.raises(HTTPException) as error:policy.finance(person)
        assert error.value.status_code==403
    policy.finance(operator);policy.finance(admin)


def test_account_maintenance_is_separate_from_finance_registration(fixture):
    policy,_,_,operator,admin,_=fixture
    with pytest.raises(HTTPException):policy.finance(operator,account_admin=True)
    policy.finance(admin,account_admin=True)


def test_old_finance_rows_remain_readable_without_reassigning_business_owner(fixture):
    policy,_,_,operator,_,_=fixture
    legacy={'kind':'cash_entry','data':{'created_by':'admin','status':'confirmed'}}
    policy.finance(operator,row=legacy)
    assert legacy['data']=={'created_by':'admin','status':'confirmed'}


def test_explicit_foreign_tenant_cash_and_account_rows_are_rejected(fixture):
    policy,_,_,operator,_,_=fixture
    for kind in ('cash_entry','finance_account'):
        with pytest.raises(HTTPException):policy.finance(operator,row={'kind':kind,'data':{'office_tenant_id':'other'}})


def test_cached_finance_command_still_requires_current_role_and_live_session(fixture):
    policy,_,_,operator,_,_=fixture
    checks=[]
    guard=policy.guarded_finance(operator,operator['username'],lambda:checks.append('checked'))
    guard()
    operator['roles']=['BUSINESS_USER']
    with pytest.raises(HTTPException):guard()
    operator['roles']=['OPERATOR'];policy.auth.sessions.pop(operator['_sid'])
    with pytest.raises(HTTPException):guard()
    assert len(checks)==3


def test_admin_finance_registration_does_not_grant_self_approval(fixture):
    policy,owner,_,_,_,purchase=fixture
    owner['roles']=['BUSINESS_USER','ADMIN','OPERATOR','REVIEWER']
    policy.finance(owner)
    with pytest.raises(HTTPException):policy.authority('purchase',purchase,'approve',owner)


def test_procurement_finance_rejects_self_approved_or_unbound_legacy_approval(fixture):
    policy,owner,_,operator,_,purchase=fixture
    policy.finance_purchase(purchase,operator,operator['username'])
    approval=purchase['data']['procurement']['approval']
    approval['actor']=owner['username']
    with pytest.raises(Conflict):policy.finance_purchase(purchase,operator,operator['username'])
    approval['actor']='admin';approval.pop('actor_identity')
    with pytest.raises(Conflict):policy.finance_purchase(purchase,operator,operator['username'])


def test_confirmed_cash_cannot_gain_new_proof_without_explicit_correction(fixture):
    policy,_,_,_,_,_=fixture
    cash={'kind':'cash_entry','data':{'status':'confirmed'}}
    with pytest.raises(Conflict):policy.cash_upload_state(cash)
    cash['data']['status']='void';policy.cash_upload_state(cash)
    cash['data']['status']='draft';policy.cash_upload_state(cash)


def test_settled_procurement_cannot_add_proof_without_reopening_finance(fixture):
    policy,_,_,_,_,purchase=fixture
    purchase['data'].update(status='received')
    purchase['data']['procurement']['financial_status']='settled'
    with pytest.raises(Conflict):policy.upload_state(purchase)
    purchase['data']['procurement']['financial_status']='pending';policy.upload_state(purchase)


def test_internal_finance_calls_without_request_guard_are_denied_in_platform_mode(fixture):
    policy,_,_,operator,_,_=fixture
    with pytest.raises(HTTPException):policy.guarded_finance(operator,operator['username'],None)


def test_directory_role_prototype_cannot_initialize_real_business_data(tmp_path):
    from app import create_app
    from core.platform_identity import PlatformIdentityConfig
    config=PlatformIdentityConfig(core_origin='http://127.0.0.1:18081',issuer='http://127.0.0.1:18082/realms/synthetic',
        client_id='synthetic-erp',tenant_id='synthetic',workbench_origin='http://127.0.0.1:18872')
    root=tmp_path/'real-data-must-not-be-created'
    with pytest.raises(ValueError,match='synthetic-only'):
        create_app(root,password='Synthetic-Finance-Test-2026!',mode='production',identity_config=config)
    assert not root.exists()
