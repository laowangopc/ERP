"""Governed synthetic source plus a mocked retriever; no company service touched."""
import json
import httpx
import pytest

from tests.test_agent_knowledge import workbench,item

QUERY='更新流程'
MARKER='PRIVATE-SYNTHETIC-RETRIEVER-MARKER'


@pytest.mark.parametrize('case',['query','escaped-query','results','nested','nan','overflow','surrogate','depth','oversized','mime','deadline','registry-nan'])
def test_bad_retrieval_response_never_becomes_a_verified_source(tmp_path,monkeypatch,case):
    import agents.knowledge as module
    supplied=[];seen=[]
    def respond(request):
        seen.append(request)
        value=dict(query=QUERY,max_access='internal',results=supplied)
        raw=json.dumps(value,ensure_ascii=True)
        if case=='query':raw='{"query":"WRONG",'+raw[1:]
        elif case=='escaped-query':raw='{"\\u0071uery":"WRONG",'+raw[1:]
        elif case=='results':raw='{"results":[], '+raw[1:]
        else:
            extra={'nested':',"metadata":{"x":"'+MARKER+'","x":"ignored"}',
                'nan':',"metadata":NaN','overflow':',"metadata":1e999',
                'surrogate':',"metadata":"\\ud800"','depth':',"metadata":'+'['*80+'0'+']'*80,
                'oversized':',"metadata":"'+'X'*600000+'"'}.get(case,'')
            raw=raw[:-1]+extra+'}'
        headers={'content-type':'text/html' if case=='mime' else 'application/json'}
        if case=='deadline':
            class Chunks(httpx.SyncByteStream):
                def __iter__(self):yield raw.encode('utf-8')
            return httpx.Response(200,headers=headers,stream=Chunks())
        return httpx.Response(200,content=raw.encode('utf-8'),headers=headers)
    client,file,_=workbench(tmp_path,httpx.MockTransport(respond));supplied.append(item(file))
    if case=='deadline':
        times=iter((0.0,100.0));monkeypatch.setattr(module,'monotonic',lambda:next(times,100.0),raising=False)
    if case=='registry-nan':
        registry=file.parents[2]/'00-CEO决策/项目/PRJ-202608-004/rag/config/corpus.json'
        raw=registry.read_text(encoding='utf-8');registry.write_text(raw[:-1]+',"metadata":NaN}',encoding='utf-8')
    response=client.post('/api/agents/knowledge/search',json={'query':QUERY})
    assert response.status_code==503,response.text
    assert MARKER not in response.text and '批准后更新索引' not in response.text
    assert len(seen)==(0 if case=='registry-nan' else 1)
    client.close()


def test_valid_bounded_response_retains_original_hash_lines_and_access_filter(tmp_path):
    supplied=[];seen=[]
    def respond(request):
        body=json.loads(request.content);seen.append(body)
        return httpx.Response(200,json=dict(query=QUERY,max_access='internal',results=supplied))
    client,file,_=workbench(tmp_path,httpx.MockTransport(respond));supplied.append(item(file))
    value=client.post('/api/agents/knowledge/search',json={'query':QUERY})
    assert value.status_code==200 and value.json()['results'][0]['source_hash']==item(file)['source_hash']
    assert value.json()['results'][0]['citation']==item(file)['citation']
    assert seen==[dict(query=QUERY,top_k=10,max_access='internal',use_dense=False)]
    client.close()
