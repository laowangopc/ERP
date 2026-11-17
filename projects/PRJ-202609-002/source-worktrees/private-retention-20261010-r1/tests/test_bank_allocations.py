"""Fictional many-to-many statement matching; never transfers money."""
from copy import deepcopy
import pytest
from tests.test_flows import cmd,post
from tests.test_bank_import import BANK,CSV,imported,detail,row,change,close
from tests.test_cashbook import confirmed,action,CASH
from tests.test_real_mode import real


def matched(c,r,cash,amount,**kw):
    return change(c,r,'match',entry_id=cash['id'],entry_version=cash['version'],amount=amount,
        difference_reason='虚构拆分合并关系已经核对',**kw)


def test_one_statement_multiple_cash_facts_and_partial_total(client):
    b=imported(client);r=row(client,b);first=confirmed(client,reference='PART-A',amount='120.10');second=confirmed(client,reference='PART-B',amount='79.90')
    r=matched(client,r,first,'120.10');d=detail(client,b)
    assert r['data']['status']=='partial'
    assert d['totals']['matched']=='120.10' and d['totals']['pending']=='79.90'
    assert d['rows'][0]['matching']['remaining']=='79.90'
    close(client,b,409);change(client,r,'exclude',409,reason='不能排除尚有有效匹配的差额')
    r=matched(client,r,second,'79.90');d=detail(client,b)
    assert len(d['rows'][0]['matching']['allocations'])==2 and d['totals']['matched']=='200.00'
    b=close(client,b);assert detail(client,b)['closed_current']
    action(client,first,'void',409);action(client,second,'void',409)


def test_one_cash_multiple_statements_global_available_and_release(client):
    cash=confirmed(client,reference='ONE-CASH',amount='300');a=imported(client);b=imported(client,CSV.replace('BANK-001','BANK-002').replace('200.00','100.00'))
    ar=matched(client,row(client,a),cash,'200');candidate=client.get(BANK+'/rows/'+row(client,b)['id']+'/candidates').json()[0]
    assert candidate['available_amount']=='100.00' and candidate['suggested_amount']=='100.00'
    br=matched(client,row(client,b),cash,'100');a=close(client,a);close(client,b)
    third=imported(client,CSV.replace('BANK-001','BANK-003').replace('200.00','0.01'))
    matched(client,row(client,third),cash,'0.01',status=409)
    a=post(client,BANK+'/imports/'+a['id']+'/reopen',cmd(a,note='虚构重新核对第一批',confirmed=True))
    ar=change(client,ar,'unmatch');available=client.get(BANK+'/rows/'+row(client,third)['id']+'/candidates').json()[0]
    assert available['available_amount']=='200.00'
    assert detail(client,b)['closed_current']


def test_selected_unmatch_keeps_other_allocations_and_history(client):
    b=imported(client);r=row(client,b);a=confirmed(client,reference='A-CASH',amount='120');other=confirmed(client,reference='B-CASH',amount='80')
    r=matched(client,matched(client,r,a,'120'),other,'80');d=detail(client,b);alloc=d['rows'][0]['matching']['allocations']
    change(client,r,'unmatch',409)
    r=change(client,r,'unmatch',match_id=alloc[0]['id'])
    assert r['data']['status']=='partial' and detail(client,b)['totals']['matched']=='80.00'
    assert r['data']['history'][-1]['before']['match']['allocations'][0]['entry_id']==a['id']
    action(client,a,'void');action(client,other,'void',409)
    change(client,r,'unmatch',409,match_id=alloc[0]['id'])


@pytest.mark.parametrize('amount',['0','-1','1.001','200.01','NaN'])
def test_allocation_amount_bounds(client,amount):
    b=imported(client);cash=confirmed(client,reference='BANK-001',amount='300')
    response=client.post(BANK+'/rows/'+row(client,b)['id']+'/match',json=cmd(row(client,b),note='虚构数量边界',confirmed=True,
        entry_id=cash['id'],entry_version=cash['version'],amount=amount,difference_reason='拆分依据不能豁免超额'))
    assert response.status_code in (409,422)
    assert detail(client,b)['totals']['matched']=='0.00'


def test_partial_difference_reason_duplicate_request_and_pair(client):
    b=imported(client);r=row(client,b);cash=confirmed(client,reference='BANK-001',amount='300')
    change(client,r,'match',409,entry_id=cash['id'],entry_version=cash['version'],amount='100')
    request=cmd(r,note='虚构拆分',confirmed=True,entry_id=cash['id'],entry_version=cash['version'],amount='100',difference_reason='分两期流水入账，保留未匹配余额')
    r=post(client,BANK+'/rows/'+r['id']+'/match',request)
    assert post(client,BANK+'/rows/'+r['id']+'/match',request)==r
    matched(client,r,cash,'100',status=409)
    assert detail(client,b)['totals']['matched']=='100.00'


def test_create_remaining_facts_in_two_parts_without_duplicate_money(client):
    b=imported(client);r=row(client,b)
    r=change(client,r,'create-entry',direction='payment',purpose='虚构第一项支出',amount='120',reference='FIRST-REGISTER')
    cash=client.get(CASH+'/'+r['data']['draft_entry_id']).json()['entry'];cash=action(client,cash,'confirm')
    assert cash['data']['facts']['amount']=='120.00'
    r=matched(client,r,cash,'120')
    r=change(client,r,'create-entry',direction='payment',purpose='虚构剩余第二项支出',reference='SECOND-REGISTER')
    second=client.get(CASH+'/'+r['data']['draft_entry_id']).json()['entry'];assert second['data']['facts']['amount']=='80.00'
    second=action(client,second,'confirm');r=matched(client,r,second,'80');close(client,b)
    assert len(r['data']['draft_entry_ids'])==2


def test_legacy_closed_full_match_survives_without_mutation(client,setup):
    from finance_operations.service import digest
    from core.store import encoded
    b=imported(client);cash=confirmed(client,reference='BANK-001');r=matched(client,row(client,b),cash,'200');b=close(client,b)
    store=setup[1].state.cashbook.store
    with store.connect() as db:
        old=deepcopy(r['data']);old['match'].pop('id',None);old['match'].pop('amount',None)
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(old),r['id']))
        bd=deepcopy(b['data']);bd['closing']['fingerprint']=digest([bd['originals'],[(r['id'],r['version'],old['status'],old['match'])]])
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(bd),b['id']))
    before=store.export();d=detail(client,b);assert d['closed_current'] and d['rows'][0]['matching']['matched']=='200.00'
    assert before==store.export(), 'Reading old records must not migrate or change audit facts'
    action(client,cash,'void',409)
    b=post(client,BANK+'/imports/'+b['id']+'/reopen',cmd(b,note='虚构旧批次重开',confirmed=True))
    change(client,r,'unmatch',match_id=d['rows'][0]['matching']['allocations'][0]['id'])
    action(client,cash,'void')


def test_split_merge_cold_restore_and_continue(real,tmp_path):
    from deploy.recovery import backup,restore
    from tests.test_real_mode import connect
    c,app,root=real;b=imported(c,CSV.replace('测试供应商甲','示例供应商甲'),synthetic=False)
    a=confirmed(c,reference='REAL-PART-A',amount='120',party='示例供应商甲',synthetic=False)
    r=matched(c,row(c,b),a,'120')
    archive=tmp_path/'split.zip';backup(root,archive);target=tmp_path/'restored';restore(archive,target)
    again,_=connect(target);d=detail(again,b);assert d['totals']['pending']=='80.00'
    second=confirmed(again,reference='REAL-PART-B',amount='80',party='示例供应商甲',synthetic=False)
    matched(again,d['rows'][0],second,'80');close(again,b)
    assert detail(again,b)['closed_current']


def test_concurrent_rows_cannot_overallocate_shared_cash(client):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    cash=confirmed(client,reference='CONCURRENT-CASH',amount='300')
    a=imported(client);b=imported(client,CSV.replace('BANK-001','CONCURRENT-BANK'))
    rows=[row(client,a),row(client,b)];barrier=Barrier(2)
    def allocate(r):
        payload=cmd(r,note='虚构并发匹配',confirmed=True,entry_id=cash['id'],entry_version=cash['version'],
            amount='200',difference_reason='虚构两笔银行流水共享收付款')
        barrier.wait(timeout=10)
        return client.post(BANK+'/rows/'+r['id']+'/match',json=payload).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(allocate,rows))
    assert sorted(results)==[200,409]
    totals=[detail(client,batch)['totals']['matched'] for batch in [a,b]]
    assert sorted(totals)==['0.00','200.00']


def test_many_to_many_allocation_matrix_and_stale_candidate(client):
    a=confirmed(client,reference='MATRIX-A',amount='250.01');b=confirmed(client,reference='MATRIX-B',amount='149.99')
    first=imported(client);second=imported(client,CSV.replace('BANK-001','MATRIX-SECOND'))
    r=matched(client,row(client,first),a,'150.01');matched(client,r,b,'49.99')
    r=matched(client,row(client,second),a,'100');matched(client,r,b,'100');close(client,first);close(client,second)
    for batch in [first,second]:
        d=detail(client,batch);assert d['closed_current'] and d['totals']['pending']=='0.00'
        assert {v['entry_available'] for v in d['rows'][0]['matching']['allocations']}=={'0.00'}
    assert client.get(BANK+'/rows/'+r['id']+'/candidates').json()==[]


def test_partial_generated_cash_must_be_accounted_for_before_new_draft(client):
    b=imported(client);r=change(client,row(client,b),'create-entry',direction='payment',purpose='虚构拆分资金',amount='120',reference='OWN-FIRST')
    own=client.get(CASH+'/'+r['data']['draft_entry_id']).json()['entry'];own=action(client,own,'confirm')
    r=matched(client,r,own,'80')
    change(client,r,'create-entry',409,direction='payment',purpose='不能遗留四十元重复资金',amount='120',reference='OWN-SECOND')
    assert len(client.get(CASH).json())==1
    other=confirmed(client,reference='OTHER-KNOWN',amount='120')
    matched(client,r,other,'120',status=409)
    assert detail(client,b)['totals']['pending']=='120.00'


def test_changed_cash_evidence_invalidates_both_batches_without_freeing_usage(client,setup):
    from core.store import encoded
    cash=confirmed(client,reference='SHARED-EVIDENCE',amount='300')
    a=imported(client);b=imported(client,CSV.replace('BANK-001','SHARED-SECOND').replace('200.00','100.00'))
    matched(client,row(client,a),cash,'200');matched(client,row(client,b),cash,'100');a=close(client,a);b=close(client,b)
    store=setup[1].state.cashbook.store
    with store.connect() as db:
        original=store.get(cash['data']['originals'][0],db);data=deepcopy(original['data']);data['sha256']='0'*64
        db.execute('UPDATE records SET data=? WHERE id=?',(encoded(data),original['id']))
    for batch in [a,b]:
        d=detail(client,batch);assert not d['closed_current'] and d['problems']
    with store.connect() as db:assert str(setup[1].state.cashbook.bank.usage(db)[cash['id']])=='300.00'


def test_generated_cash_can_be_fully_accounted_across_rows_before_next_part(client):
    first=imported(client);r=change(client,row(client,first),'create-entry',direction='payment',purpose='虚构拆分合并收付款',amount='120',reference='GENERATED-SHARED')
    cash=client.get(CASH+'/'+r['data']['draft_entry_id']).json()['entry'];cash=action(client,cash,'confirm')
    r=matched(client,r,cash,'80')
    second=imported(client,CSV.replace('BANK-001','GENERATED-SECOND').replace('200.00','40.00'))
    matched(client,row(client,second),cash,'40');close(client,second)
    r=change(client,r,'create-entry',direction='payment',purpose='虚构新部分，前项已核对完整',reference='GENERATED-REMAINING')
    new=client.get(CASH+'/'+r['data']['draft_entry_id']).json()['entry'];assert new['data']['facts']['amount']=='120.00'
    new=action(client,new,'confirm');matched(client,r,new,'120');close(client,first)
    assert detail(client,first)['closed_current'] and detail(client,second)['closed_current']
