"""Declared source capacity, actual owner reviews and ordinary claim lifecycle."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import io,json,sqlite3,zipfile
import pytest
from tests.test_flows import key,cmd,post
from tests.test_reimbursements import BASE,facts,draft,detail,act,approve,paid,close
from tests.test_reimbursement_duplicate_evidence import original
from tests.conftest import business_database_paths

def line(amount='100',source='TX-LEAF-701',total='100',**kw):
    f=deepcopy(facts()['lines'][0]);f.update(amount=amount,source_reference=source,source_amount=total);f.update(kw);return f
def create(c,l=None,**kw):return draft(c,lines=[l or line()],**kw)
def ready(c,l=None,**kw):
    r=original(c,create(c,l,**kw));return act(c,r,'submit',check_fingerprint=detail(c,r)['fingerprint'])
def body(c,r,**kw):
    d=detail(c,r);dc=d['duplicate_check']
    decisions=[dict(line_key=v['line_key'],other_claim_id=v['other_claim_id'],other_line_key=v['other_line_key'],
        candidate_fingerprint=v['candidate_fingerprint'],conclusion='same_source_split' if v['classification']=='same_source_split' else 'different_expense',
        reason='本人对照具名费用及原件逐项核对，声明的合法分拆或不同费用依据') for v in dc['candidates']]
    return cmd(d['reimbursement'],occurred_on='2026-09-14',note='本人具名逐项核对费用来源及跨单候选',evidence_ids=r['data']['originals'],confirmed=True,
        check_fingerprint=d['fingerprint'],duplicate_fingerprint=dc['fingerprint'],decisions=decisions,**kw)
def review(c,r,status=200,**kw):return post(c,BASE+'/'+r['id']+'/review-duplicates',body(c,r,**kw),status)
def unchanged(root):
    result={}
    for path in business_database_paths(root):
        with sqlite3.connect('file:'+path.as_posix()+'?mode=ro',uri=True) as db:
            result[path.relative_to(root).as_posix()]=list(db.iterdump())
    return result

def test_explicit_source_prevents_double_registration_and_preserves_eight_db(client,setup):
    a=ready(client);a=approve(client,a);before=unchanged(setup[2])
    response=client.post(BASE,json=dict(key=key(),facts=facts(lines=[line()]),synthetic=True))
    assert response.status_code==409 and '同一来源' in response.text
    assert unchanged(setup[2])==before
    assert detail(client,a)['approved']=='100.00'

def test_same_claim_split_cannot_exceed_source_total(client,setup):
    a=line('60');b=line('50',key='other')
    before=unchanged(setup[2])
    response=client.post(BASE,json=dict(key=key(),facts=facts(lines=[a,b]),synthetic=True))
    assert response.status_code==409 and unchanged(setup[2])==before

@pytest.mark.parametrize('replacement',[dict(source_amount='101'),dict(expense_on='2026-09-13')])
def test_same_namespace_conflicting_basis_is_not_a_second_source(client,setup,replacement):
    a=create(client,line('30'));before=unchanged(setup[2])
    l=line('30',**replacement)
    response=client.post(BASE,json=dict(key=key(),facts=facts(lines=[l]),synthetic=True))
    assert response.status_code==409 and unchanged(setup[2])==before

def test_reference_namespace_distinguishes_merchants_not_a_changed_claimant(client):
    a=ready(client)
    b=ready(client,line(merchant='测试另一商家'))
    post(client,BASE,dict(key=key(),facts=facts(lines=[line()],claimant='测试另外本人'),synthetic=True),409)
    assert all(detail(client,r)['duplicate_check']['candidates']==[] for r in (a,b))

def test_legal_split_review_approval_payment_close_and_original_package(client):
    a=original(client,create(client,line('60')));b=original(client,create(client,line('40')))
    assert detail(client,a)['duplicate_check']['review_required']
    act(client,a,'submit',409,check_fingerprint=detail(client,a)['fingerprint'])
    a=review(client,a);b=review(client,b)
    a=act(client,a,'submit',check_fingerprint=detail(client,a)['fingerprint']);b=act(client,b,'submit',check_fingerprint=detail(client,b)['fingerprint'])
    a=approve(client,a,'60');b=approve(client,b,'40')
    a=close(client,paid(client,a,'60'));b=close(client,paid(client,b,'40'))
    assert detail(client,a)['closed_current'] and detail(client,b)['closed_current']
    assert a['data']['approval']['duplicate_review']['decisions'][0]['conclusion']=='same_source_split'
    response=client.get(BASE+'/'+b['id']+'/archive');assert response.status_code==200,response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
        d=json.loads(z.read('claim.json'));assert d['duplicate_check']['current_review']
        for name,meta in json.loads(z.read('manifest.json'))['files'].items():
            raw=z.read(name);assert sha256(raw).hexdigest()==meta['sha256'] and len(raw)==meta['size']

def test_same_proof_conflicting_declared_references_requires_bound_owner_review(client):
    a=approve(client,ready(client))
    b=original(client,create(client,line(source='TX-DISTINCT-802')))
    dc=detail(client,b)['duplicate_check'];assert dc['review_required'] and dc['candidates'][0]['classification']=='suspected'
    act(client,b,'submit',409,check_fingerprint=detail(client,b)['fingerprint'])
    b=review(client,b);b=act(client,b,'submit',check_fingerprint=detail(client,b)['fingerprint']);b=approve(client,b)
    assert b['data']['approval']['duplicate_review']['decisions'][0]['conclusion']=='different_expense'

def test_legacy_review_records_actor_and_keeps_existing_closed_history(client):
    a=close(client,paid(client,approve(client,ready(client,line(source='',total=None)))))
    b=close(client,paid(client,approve(client,ready(client,line(source='',total=None)))))
    before=deepcopy(b['data']['approval']);oldclosing=deepcopy(b['data']['closing'])
    b=review(client,b)
    assert b['data']['approval']==before and b['data']['closing']==oldclosing and detail(client,b)['closed_current']
    assert b['data']['duplicate_review']['actor']=='admin' and b['data']['history'][-1]['action']=='review-duplicates'

def test_other_proof_change_invalidates_current_review_and_requires_new_opinion(client):
    a=original(client,create(client,line('60')));b=original(client,create(client,line('40')))
    b=review(client,b);old=deepcopy(b['data']['duplicate_review'])
    a=original(client,a,b'FICTIONAL additional evidence of the same source, explicit changed version')
    dc=detail(client,b)['duplicate_check'];assert dc['current_review'] is None and dc['review_required']
    act(client,b,'submit',409,check_fingerprint=detail(client,b)['fingerprint'])
    b=review(client,b)
    assert b['data']['history'][-1]['previous_duplicate_review']==old
    assert b['data']['duplicate_review']['duplicate_fingerprint']!=old['duplicate_fingerprint']

@pytest.mark.parametrize('bad',['fingerprint','candidate','other','omitted','duplicate','waive','confirmed','csrf','evidence'])
def test_owner_review_rejects_changed_unbound_or_unauthorized_decision(client,setup,bad):
    a=original(client,create(client,line('60')));b=original(client,create(client,line('40')));p=body(client,b)
    expected=409
    if bad=='fingerprint':p['duplicate_fingerprint']='0'*64
    if bad=='candidate':p['decisions'][0]['candidate_fingerprint']='0'*64
    if bad=='other':p['decisions'][0]['other_claim_id']=key()
    if bad=='omitted':p['decisions']=[];expected=422
    if bad=='duplicate':p['decisions']*=2
    if bad=='waive':p['decisions'][0]['conclusion']='different_expense'
    if bad=='confirmed':p['confirmed']=False;expected=422
    if bad=='csrf':client.headers['x-csrf-token']='wrong';expected=403
    if bad=='evidence':p['evidence_ids']=a['data']['originals'];expected=404
    before=unchanged(setup[2]);response=client.post(BASE+'/'+b['id']+'/review-duplicates',json=p)
    assert response.status_code==expected,response.text
    assert unchanged(setup[2])==before

def test_same_review_uuid_body_returns_exact_receipt_and_changed_request_is_rejected(client,setup):
    a=original(client,create(client,line('60')));b=original(client,create(client,line('40')));p=body(client,b)
    first=post(client,BASE+'/'+b['id']+'/review-duplicates',p);before=unchanged(setup[2])
    assert post(client,BASE+'/'+b['id']+'/review-duplicates',p)==first and unchanged(setup[2])==before
    p['decisions'][0]['reason']='本人改了新的意见必须不能覆盖同一请求'
    post(client,BASE+'/'+b['id']+'/review-duplicates',p,409)
    assert unchanged(setup[2])==before

def test_cancel_frees_source_but_return_retains_approved_occupation(client):
    a=approve(client,ready(client));a=act(client,a,'return')
    post(client,BASE,dict(key=key(),facts=facts(lines=[line('1')]),synthetic=True),409)
    a=act(client,a,'cancel');b=ready(client);assert detail(client,b)['requested']=='100.00'

def test_refund_does_not_turn_same_expense_into_new_claim_capacity(client):
    from tests.test_cashbook import confirmed
    a=approve(client,ready(client));cash=confirmed(client,party='测试本人',amount='100');a=paid(client,a,cash=cash)
    refund=confirmed(client,party='测试本人',direction='refund_in',parent_id=cash['id'],amount='100');a=paid(client,a,'100',refund)
    assert detail(client,a)['net']=='0.00'
    post(client,BASE,dict(key=key(),facts=facts(lines=[line()]),synthetic=True),409)
    a=act(client,a,'return')
    allocations=detail(client,a)['settlements']
    returned=next(v for v in allocations if v['data']['direction']=='refund_in')
    payment=next(v for v in allocations if v['data']['direction']=='payment')
    a=act(client,a,'release',allocation_id=returned['id']);a=act(client,a,'release',allocation_id=payment['id'])
    a=act(client,a,'cancel');b=create(client);assert detail(client,b)['requested']=='100.00'

def test_concurrent_declared_expense_cannot_overbook(client,setup):
    bodies=[dict(key=key(),facts=facts(lines=[line()]),synthetic=True) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses=list(pool.map(lambda p:client.post(BASE,json=p),bodies))
    assert sorted(r.status_code for r in responses)==[200,409]
    assert len([r for r in setup[1].state.cashbook.store.list('reimbursement')])==1

@pytest.mark.parametrize('changes',[dict(source_amount=None),dict(source_reference=''),dict(source_reference='x'),dict(source_amount='99'),dict(receipt_id='00000000-0000-0000-0000-000000000001')])
def test_minimal_source_schema_cannot_use_half_binding_or_invoice_alias(client,setup,changes):
    l=line();l.update(changes);before=unchanged(setup[2])
    response=client.post(BASE,json=dict(key=key(),facts=facts(lines=[l]),synthetic=True))
    assert response.status_code==422 and unchanged(setup[2])==before
