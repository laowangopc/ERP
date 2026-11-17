"""Native financial originals must share the advertised 8 MiB limit."""
from urllib.parse import quote
import pytest
from tests import test_reimbursements as exp, test_obligations as ob
from tests.test_flows import key


@pytest.mark.parametrize('module',[exp,ob])
@pytest.mark.parametrize('size',[600*1024,8*1024*1024])
def test_financial_original_accepts_full_file_limit(client,module,size):
    row=module.draft(client)
    raw=b'Fictional evidence\n'+b'x'*(size-19)
    response=client.post(module.BASE+'/'+row['id']+'/originals',content=raw,headers={
        'content-type':'application/octet-stream','x-command-key':key(),
        'x-record-version':str(row['version']),'x-file-name':quote('测试大原件.txt'),
        'x-change-reason':quote('虚构上传限额测试')})
    assert response.status_code==200,response.text
    detail=module.detail(client,response.json())
    assert detail['originals'][0]['size']==len(raw)


@pytest.mark.parametrize('module',[exp,ob])
def test_financial_original_over_limit_preserves_record(client,module):
    row=module.draft(client)
    response=client.post(module.BASE+'/'+row['id']+'/originals',content=b'x'*(8*1024*1024+1),headers={
        'content-type':'application/octet-stream','x-command-key':key(),
        'x-record-version':str(row['version']),'x-file-name':'large.txt',
        'x-change-reason':'Fictional boundary test'})
    assert response.status_code==413
    assert module.detail(client,row)['originals']==[]


def test_original_allowlist_does_not_expand_other_requests(client):
    for path in ('/api/finance-operations/reimbursements','/api/finance-operations/unknown/x/originals'):
        assert client.post(path,content=b'x'*(600*1024)).status_code==413
