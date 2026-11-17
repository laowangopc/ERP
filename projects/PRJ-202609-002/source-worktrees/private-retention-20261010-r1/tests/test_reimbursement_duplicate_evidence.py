"""Actual ordinary routes; all documents and payment facts are fictional."""
from copy import deepcopy
from urllib.parse import quote
from tests.test_flows import key, cmd, post
from tests.test_reimbursements import BASE, facts, detail, act, approve, paid, close, draft

def original(c,r,raw=b'FICTIONAL merchant TX-LEAF-701, single journey 2026-09-14, cost CNY100'):
    response=c.post(BASE+'/'+r['id']+'/originals',content=raw,headers={
        'content-type':'application/octet-stream','x-command-key':key(),'x-record-version':str(r['version']),
        'x-file-name':quote('虚构TX-LEAF-701原始费用依据.txt'),'x-change-reason':quote('测试逐项核对费用来源')})
    assert response.status_code==200,response.text
    return response.json()

def submitted(c,**kw):
    row=original(c,draft(c,**kw))
    return act(c,row,'submit',check_fingerprint=detail(c,row)['fingerprint'])

def test_legacy_same_cost_is_flagged_after_actual_separate_payments(client):
    """Baseline really closes two claims, not an unknown-input preparation failure."""
    line=deepcopy(facts()['lines'][0]);line['description']='虚构TX-LEAF-701同一车程原始费用'
    first=close(client,paid(client,approve(client,submitted(client,lines=[line]))))
    second=close(client,paid(client,approve(client,submitted(client,lines=[line]))))
    assert first['id']!=second['id'] and first['data']['facts']['code']!=second['data']['facts']['code']
    a,b=detail(client,first),detail(client,second)
    assert a['closed_current'] and b['closed_current'] and a['net']==b['net']=='100.00'
    check=b.get('duplicate_check',{})
    candidates=check.get('candidates',[])
    assert any(x['other_claim_id']==first['id'] and x['classification']=='suspected' for x in candidates), \
        'Real repeat had two approved/paid/closed claims but no cross-claim suspected-expense result'
    assert check['review_required'] is False, 'Legacy plain text cannot prove source identity or rewrite historical approval'

def test_common_attachment_and_equal_amount_date_do_not_determine_duplicate(client):
    a=close(client,paid(client,approve(client,submitted(client))))
    line=deepcopy(facts()['lines'][0]);line.update(merchant='测试另一商家',description='虚构另外一次不同业务费用')
    b=close(client,paid(client,approve(client,submitted(client,lines=[line]))))
    assert detail(client,a)['closed_current'] and detail(client,b)['closed_current']
    assert not any(x.get('classification')=='certain' for x in detail(client,b).get('duplicate_check',{}).get('candidates',[]))
