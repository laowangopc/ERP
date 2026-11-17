"""Review/source-scope acceptance definitions, pending the overall test freeze."""
from copy import deepcopy
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from core.erp_office import ErpOffice,redact_other_claims
from core.erp_office_policy import OfficePolicy,actor_snapshot
from core.erp_office_sources import project_occupations
from core.purchase_sources import require_same_receipt_basis,same_receipt_identity
from core.erp_office_reports import OfficeReports,disclosed_claims,duplicate_sheets,procurement_sheets
from core.store import Conflict,Missing,Store,encoded
from finance_operations import expense_sources
from finance_operations.reimbursements import Reimbursements
from people_domain.purchases import Purchases


def candidate(identifier='other-a',code='PRIVATE-A'):
    return {'line_key':'line_a','other_claim_id':identifier,'other_line_key':'line_b','other_code':code,
        'classification':'same_source_split','other_amount':'40.00','candidate_fingerprint':'f'*64,
        'basis':{'other_claim_id':identifier,'own':{'line':{'description':'本人的测试费用'}},
            'other':{'claimant':'PRIVATE-PERSON','line':{'description':'PRIVATE-DESCRIPTION'}},
            'other_originals':[{'id':'original','filename':'PRIVATE-FILE'}],'other_amount':'40.00'}}


def test_related_projection_is_per_object_not_per_directory_role_and_keeps_native_fingerprints():
    raw={'candidates':[candidate('visible','可查看申请'),candidate('hidden','PRIVATE-CODE')]};saved=deepcopy(raw)
    result=redact_other_claims(raw,lambda identifier:identifier=='visible')
    assert result['candidates'][0]['other_can_open'] is True
    hidden=result['candidates'][1]
    assert hidden['other_can_open'] is False and hidden['other_claim_id']=='hidden'
    assert hidden['candidate_fingerprint']=='f'*64 and 'PRIVATE-' not in str(hidden)
    assert raw==saved


def test_historical_nested_candidates_are_projected_without_changing_saved_review():
    raw={'data':{'history':[{'candidates':[candidate()],'previous_duplicate_review':{'candidates':[candidate()]}}]}}
    result=redact_other_claims(raw,lambda _:False)
    assert 'PRIVATE-' not in encoded(result) and 'PRIVATE-' in encoded(raw)
    assert result['data']['history'][0]['candidates'][0]['basis']['other']['notice']


@pytest.fixture
def accounts():
    auth=SimpleNamespace(identity_mode='platform',sessions={},provider=SimpleNamespace(tenant_id='synthetic'))
    def person(name,roles):
        value={'username':'platform:'+name,'display_name':'测试'+name,'_sid':name,'tenant_id':'synthetic','roles':roles}
        auth.sessions[name]=value;return value
    return OfficePolicy(auth),person('owner',['BUSINESS_USER']),person('reviewer',['REVIEWER']),person('admin',['ADMIN'])


def claim(identity,*,submitted=False):
    return {'id':'other-a','kind':'reimbursement','data':{'office_schema':1,'office_owner':actor_snapshot(identity),
        'created_by':identity['username'],'submission':{'actor':identity['username']} if submitted else None,'status':'draft'}}


def test_reviewer_role_does_not_reveal_a_private_draft_but_owner_and_admin_can_view(accounts):
    policy,owner,reviewer,admin=accounts;row=claim(owner)
    assert not policy.visible(row,reviewer) and policy.visible(row,owner) and policy.visible(row,admin)
    row['data']['submission']={'actor':owner['username']}
    assert policy.visible(row,reviewer)


def test_live_object_projection_uses_one_lookup_per_related_claim_and_fails_closed_on_missing(accounts):
    policy,owner,reviewer,_=accounts;calls=[];row=claim(owner)
    def get(identifier,db):
        calls.append(identifier)
        if identifier!='other-a':raise Missing('测试记录缺失')
        return row
    office=ErpOffice.__new__(ErpOffice);office.policy=policy;office.finance=SimpleNamespace(store=SimpleNamespace(get=get))
    result=office.project_related({'current':candidate(),'history':[candidate(),candidate('missing')]},reviewer,None)
    assert calls==['other-a','missing'] and 'PRIVATE-' not in encoded(result)


def test_purchase_invoice_scope_requires_provenance_and_contract_ids_never_grant_access(accounts):
    policy,owner,_,_=accounts
    with pytest.raises(HTTPException):policy.purchase_source('receipt','owned',owner)
    policy.receipt_scope=lambda identifier,identity,row:identifier=='owned'
    policy.purchase_source('receipt','owned',owner)
    with pytest.raises(HTTPException):policy.purchase_source('receipt','guessed',owner)
    with pytest.raises(HTTPException):policy.purchase_source('contract','owned',owner)
    policy.auth.sessions.clear()
    with pytest.raises(HTTPException):policy.purchase_source('receipt','owned',owner)


def test_owner_cannot_self_approve_after_invoice_link_is_enabled(accounts):
    policy,owner,_,_=accounts;owner['roles']=['BUSINESS_USER','REVIEWER']
    row={'kind':'purchase','data':{'office_schema':1,'office_owner':actor_snapshot(owner),'procurement':{}}}
    policy.authority('purchase',row,'link',owner)
    with pytest.raises(HTTPException):policy.authority('purchase',row,'approve',owner)


def test_duplicate_review_cannot_reclassify_one_source_or_omit_a_hidden_candidate():
    first=candidate();second=candidate('other-b');check={'candidates':[first,second]}
    def decision(item,conclusion='same_source_split'):
        return {key:item[key] for key in ('line_key','other_claim_id','other_line_key','candidate_fingerprint')}|{
            'conclusion':conclusion,'reason':'测试已逐项核对真实费用来源及合法拆分金额'}
    with pytest.raises(Conflict):expense_sources.decisions(check,[decision(first)])
    with pytest.raises(Conflict):expense_sources.decisions(check,[decision(first,'different_expense'),decision(second)])
    assert len(expense_sources.decisions(check,[decision(first),decision(second)]))==2


def test_old_and_new_report_snapshots_identify_actual_disclosure_not_only_opaque_relations():
    assert disclosed_claims({'candidates':[candidate()]})==['other-a']
    assert disclosed_claims(redact_other_claims({'candidates':[candidate()]}))==[]
    assert disclosed_claims({'decisions':[{'other_claim_id':'other-a'}]})==[]


def report_fixture(policy,other):
    @contextmanager
    def connect():yield object()
    def get(identifier,db):
        if identifier!=other['id']:raise Missing('测试记录缺失')
        return other
    reports=OfficeReports.__new__(OfficeReports)
    reports.office=SimpleNamespace(policy=policy,finance=SimpleNamespace(store=SimpleNamespace(connect=connect,get=get)))
    row={'id':'report','data':{'meta':{'actor':{'roles':['BUSINESS_USER'],'display_name':'测试原生成人'}},
        'snapshot':{'candidates':[candidate()]},'files':{'xlsx':{'name':'TEST.xlsx','size':5,'sha256':'a'*64}}}}
    return reports,row


def test_employee_report_with_a_private_related_claim_is_not_exposed_to_a_reviewer(accounts):
    policy,owner,reviewer,_=accounts;reports,row=report_fixture(policy,claim(owner));original=deepcopy(row)
    reports.require_scope(row,owner)
    with pytest.raises(HTTPException):reports.require_scope(row,reviewer)
    assert not reports.scoped_present(row,reviewer)['can_download'] and row==original


def test_report_access_can_follow_current_submission_without_rewriting_old_bytes(accounts):
    policy,owner,reviewer,_=accounts;other=claim(owner);reports,row=report_fixture(policy,other)
    original=deepcopy(row)
    assert not reports.scoped_present(row,reviewer)['can_download']
    other['data']['submission']={'actor':owner['username']}
    assert reports.scoped_present(row,reviewer)['can_download']
    assert row==original and row['data']['files']['xlsx']['sha256']=='a'*64


def test_report_missing_scope_snapshot_is_kept_but_cannot_be_downloaded(accounts):
    policy,owner,_,_=accounts;reports,row=report_fixture(policy,claim(owner))
    del row['data']['snapshot'];saved=deepcopy(row)
    with pytest.raises(HTTPException):reports.require_scope(row,owner)
    assert row==saved


def test_duplicate_export_keeps_relationship_and_reason_without_private_other_facts():
    item=candidate();decision={key:item[key] for key in ('line_key','other_claim_id','other_line_key','candidate_fingerprint')}
    decision.update(conclusion='same_source_split',reason='测试同一费用来源合法拆分，合计金额不超原费用')
    event={'action':'review-duplicates','actor':'platform:owner','occurred_on':'2026-10-01','decisions':[decision],'candidates':[item]}
    raw={'reimbursement':{'data':{'facts':{'lines':[{'key':'line_a','description':'测试文具'}]},'history':[event]}},
        'duplicate_check':{'candidates':[item],'current_review':event}}
    sheets=dict(duplicate_sheets(redact_other_claims(raw)))
    assert 'PRIVATE-' not in str(sheets)
    assert sheets['跨单重复关系与当前依据'][1][3]=='请由审批人核对'
    assert '不增加来源额度' in sheets['跨单重复关系与当前依据'][1][-1]
    assert sheets['跨单具名核对历史'][1][5]==decision['reason']


def test_reference_export_distinguishes_removed_links_and_retained_but_stale_occupation():
    source={'kind':'receipt','id':'receipt','label':'TEST-001','party':'测试商家','total':'100.00'}
    active={'id':'active','source':source,'status':'active','allocated_amount':'40.00','actor':'owner','occurred_on':'2026-10-01'}
    removed={**active,'id':'removed','status':'removed','removal':{'actor':'owner','occurred_on':'2026-10-02','note':'测试解除错误归属'}}
    detail={'purchase':{'data':{'procurement':{'references':[active,removed]}}},
        'reference_checks':[{'id':'active','current':False,'reason':'来源已更正，需重新核对'}]}
    rows=dict(procurement_sheets(detail))['采购来源关联与排除']
    assert rows[1][3]==Decimal('40.00') and '原占用仍保留' in rows[1][6]
    assert '不计入当前分配' in rows[2][6] and '测试解除错误归属' in rows[2][9]


def test_occupation_projection_hides_private_records_but_does_not_change_the_global_amount():
    office=SimpleNamespace(policy=SimpleNamespace(visible=lambda row,identity:row['id']=='visible'))
    shown={'id':'visible','kind':'purchase','version':2,'data':{'code':'TEST-PO'}}
    hidden={'id':'hidden','kind':'reimbursement','version':1,'data':{'facts':{'code':'PRIVATE-CODE'}}}
    items=[{'record':shown,'amount':Decimal('10.00')},{'record':shown,'amount':Decimal('20.00')},
        {'record':hidden,'amount':Decimal('40.00')}]
    projected,has_hidden=project_occupations(office,items,{})
    assert len(projected)==1 and projected[0]['amount']=='30.00' and has_hidden
    assert 'PRIVATE-' not in str(projected) and sum(item['amount'] for item in items)==Decimal('70.00')


def test_purchase_occupation_uses_same_invoice_identity_and_excludes_removed_or_other_kinds(tmp_path):
    store=Store(tmp_path/'purchases','admin')
    source={'id':'receipt-a','label':'TEST123','party':'测试 商家','total':'100.00','currency':'CNY'}
    references=[{'id':'a','source':{**source,'kind':'receipt'},'status':'active','allocated_amount':'20.00'},
        {'id':'b','source':{**source,'id':'receipt-b','kind':'receipt','label':'test123','party':'测试商家'},'status':'active','allocated_amount':'30.00'},
        {'id':'c','source':{**source,'kind':'receipt'},'status':'removed','allocated_amount':'90.00'},
        {'id':'d','source':{**source,'kind':'contract'},'status':'active','allocated_amount':'80.00'}]
    with store.connect() as db:
        db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',('purchase','purchase',1,encoded({'procurement':{'references':references}})))
        items=list(Purchases.source_occupations(db,'receipt','receipt-a',source))
        assert [item['link_id'] for item in items]==['a','b']
        assert Purchases.allocated(db,'receipt','receipt-a',source)==Decimal('50.00')


def test_reimbursement_occupation_keeps_approved_reserved_and_cancelled_amount_rules(tmp_path):
    service=Reimbursements.__new__(Reimbursements);service.store=Store(tmp_path/'expenses','admin')
    source={'id':'receipt','label':'TEST123','party':'测试商家','total':'100.00','currency':'CNY'}
    def record(status,*,approval=None,reserved=None):
        return {'status':status,'facts':{'lines':[{'key':'fee','amount':'100.00'}]},'sources':{'fee':source},
            'approval':approval,'reserved_amounts':reserved or {}}
    records=[('reserved',record('draft',reserved={'fee':'25.00'})),
             ('approved',record('approved',approval={'amounts':[{'key':'fee','amount':'10.00'}]},reserved={'fee':'99.00'})),
             ('cancelled',record('cancelled'))]
    with service.store.connect() as db:
        for identifier,data in records:db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(identifier,'reimbursement',1,encoded(data)))
        assert service.receipt_usage(source,db=db)==Decimal('35.00')
        assert service.receipt_usage(source,db=db,exclude='reserved')==Decimal('10.00')


def test_oversize_global_source_context_is_rejected_without_partial_occupation():
    class Oversize:
        def execute(self,*args):return SimpleNamespace(fetchone=lambda:{'count':5001,'bytes':0})
    with pytest.raises(Conflict):list(Purchases.source_occupations(Oversize(),'receipt','id'))
    service=Reimbursements.__new__(Reimbursements)
    with pytest.raises(Conflict):list(service.receipt_occupations({'id':'receipt'},Oversize()))


def test_same_invoice_conflicting_totals_or_currency_cannot_expand_financial_capacity():
    source={'currency':'CNY','total':'100.00'}
    require_same_receipt_basis(source,{**source,'total':'100'})
    for other in [{'currency':'CNY','total':'200.00'},{'currency':'USD','total':'100.00'},
                  {'currency':'CNY','total':'NaN'},{'currency':'CNY'}]:
        with pytest.raises(Conflict):require_same_receipt_basis(source,other)


def test_invoice_identity_compares_fullwidth_digits_whitespace_and_common_compatibility_forms():
    first={'id':'first','label':'１２３４５６７８','party':'ＡＢＣ（中国） 商店'}
    second={'id':'second','label':'1234 5678','party':'abc(中国)商店'}
    assert same_receipt_identity(first,second)
    assert not same_receipt_identity(first,{**second,'label':'12345679'})
    assert not same_receipt_identity(first,{**second,'party':'其他商店'})
