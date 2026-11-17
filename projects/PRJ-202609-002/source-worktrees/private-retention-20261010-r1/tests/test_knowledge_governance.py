"""Company knowledge must remain explicitly registered, not merely hash-current."""
from hashlib import sha256
import json
import os
from pathlib import Path

import httpx
import pytest
from tests.test_agent_knowledge import SOURCE,item,workbench

INDEX='98-公司共享信息/INDEX.md'
CORPUS='00-CEO决策/项目/PRJ-202608-004/rag/config/corpus.json'
OLD='旧资料不应在撤销登记后继续作为回答。'

def root_of(file):return file.parents[2]

def register(file):
    root=root_of(file)
    index=root/INDEX
    index.write_text('---\n版本: v1.0\n状态: 生效\n---\n'
        '| 编号 | 主题 | 当前文件/目录 | 当前版本 | 状态 | 维护角色 |\n'
        '| --- | --- | --- | --- | --- | --- |\n'
        '| KB-001 | 公司知识库 | `知识库/README.md` | v1.0 | 当前有效 | 测试维护人 |\n',encoding='utf-8')
    corpus=root/CORPUS;corpus.parent.mkdir(parents=True,exist_ok=True)
    corpus.write_text(json.dumps(dict(version='1.0.0',sources=[dict(doc_id='kb-12-governance',
        path=SOURCE,status='D',access='internal')]),ensure_ascii=False),encoding='utf-8')
    return index,corpus

def model_response():
    return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(dict(
        answer=OLD,citation_indexes=[0],warnings=[],confidence='high'),ensure_ascii=False)}}]})

def setup_gateway(tmp_path,*,change=None):
    rows=[];retrievals=[];models=[]
    def retrieve(request):
        retrievals.append(json.loads(request.content))
        return httpx.Response(200,json=dict(query=retrievals[-1]['query'],max_access='internal',results=rows))
    def answer(request):
        models.append(json.loads(request.content))
        if change:change(index,corpus)
        return model_response()
    client,file,app=workbench(tmp_path,httpx.MockTransport(retrieve),model_responder=answer)
    index,corpus=register(file);rows.append(item(file))
    return dict(client=client,file=file,app=app,index=index,corpus=corpus,rows=rows,
        retrievals=retrievals,models=models)

def search(n):return n['client'].post('/api/agents/knowledge/search',json={'query':'知识更新'})

def rewrite(corpus,action):
    value=json.loads(corpus.read_text(encoding='utf-8'));action(value)
    corpus.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8')

def test_registered_source_has_governance_binding_but_model_does_not_receive_it(tmp_path):
    n=setup_gateway(tmp_path);response=search(n)
    assert response.status_code==200,response.text
    record=response.json()['results'][0]
    assert len(record['catalog_hash'])==64
    assert record['citation']==SOURCE+':7' and record['status']=='D'
    assert len(n['models'])==1
    assert 'catalog_hash' not in json.dumps(n['models'],ensure_ascii=False)

def test_unregistered_live_file_is_not_a_valid_knowledge_source(tmp_path):
    n=setup_gateway(tmp_path)
    other=n['file'].with_name('15-合成未登记制度.md');other.write_bytes(n['file'].read_bytes())
    path=SOURCE.rsplit('/',1)[0]+'/'+other.name
    n['rows'][:]=[item(other,source=path)]
    response=search(n)
    assert response.status_code==200,response.text
    assert response.json()['results']==[] and response.json()['skipped']==1
    assert n['models']==[] and '批准后更新索引' not in response.text

@pytest.mark.parametrize('access',['confidential','restricted'])
def test_registry_access_cannot_be_downgraded_by_retriever(tmp_path,access):
    n=setup_gateway(tmp_path)
    rewrite(n['corpus'],lambda value:value['sources'][0].update(access=access))
    n['rows'][0]['access']='public'
    response=search(n)
    assert response.status_code==200 and response.json()['results']==[]
    assert n['models']==[]

@pytest.mark.parametrize('field,value',[('doc_id','forged-doc-id'),('status','F'),('access','public')])
def test_result_identity_and_metadata_must_match_registration(tmp_path,field,value):
    n=setup_gateway(tmp_path);n['rows'][0][field]=value
    response=search(n)
    assert response.status_code==200 and response.json()['results']==[]
    assert n['models']==[]

@pytest.mark.parametrize('change',['unregister','private','version','index_retire','index_remove',
    'knowledge_retire','corpus_remove','corpus_invalid'])
def test_governance_changes_during_answer_refuse_even_unchanged_source(tmp_path,change):
    def alter(index,corpus):
        if change=='unregister':rewrite(corpus,lambda value:value.update(sources=[]))
        elif change=='private':rewrite(corpus,lambda value:value['sources'][0].update(access='restricted'))
        elif change=='version':rewrite(corpus,lambda value:value.update(version='2.0.0'))
        elif change=='index_retire':index.write_text(index.read_text(encoding='utf-8').replace('状态: 生效','状态: 已替代'),encoding='utf-8')
        elif change=='index_remove':index.unlink()
        elif change=='knowledge_retire':index.write_text(index.read_text(encoding='utf-8').replace('当前有效','已废止'),encoding='utf-8')
        elif change=='corpus_remove':corpus.unlink()
        elif change=='corpus_invalid':corpus.write_bytes(b'{bad-json')
        else:raise AssertionError(change)
    n=setup_gateway(tmp_path,change=alter);before=sha256(n['file'].read_bytes()).hexdigest()
    response=search(n)
    assert response.status_code==409,response.text
    assert '重新检索' in response.text and OLD not in response.text and '批准后更新索引' not in response.text
    assert sha256(n['file'].read_bytes()).hexdigest()==before
    assert len(n['models'])==1

def test_governance_freshness_is_not_only_a_model_guard(tmp_path,monkeypatch):
    n=setup_gateway(tmp_path);n['app'].state.agent_hub.local_model=None
    gateway=n['app'].state.agent_hub.knowledge;original=gateway.search
    def delayed(query):
        result=original(query)
        rewrite(n['corpus'],lambda value:value.update(sources=[]))
        return result
    monkeypatch.setattr(gateway,'search',delayed)
    response=search(n)
    assert response.status_code==409 and n['models']==[]

@pytest.mark.parametrize('fault',['index_missing','index_bad_utf8','index_retired','registry_missing',
    'duplicate_path','duplicate_id','duplicate_json_key','registry_hardlink','registry_no_version','kb_row_missing'])
def test_invalid_governance_refuses_before_retriever_or_model(tmp_path,fault):
    n=setup_gateway(tmp_path)
    if fault=='index_missing':n['index'].unlink()
    elif fault=='index_bad_utf8':n['index'].write_bytes(b'\xffinvalid')
    elif fault=='index_retired':n['index'].write_text(n['index'].read_text(encoding='utf-8').replace('状态: 生效','状态: 已废止'),encoding='utf-8')
    elif fault=='registry_missing':n['corpus'].unlink()
    elif fault=='duplicate_path':rewrite(n['corpus'],lambda value:value['sources'].append({**value['sources'][0],'doc_id':'other'}))
    elif fault=='duplicate_id':rewrite(n['corpus'],lambda value:value['sources'].append({**value['sources'][0],'path':'98-公司共享信息/知识库/15-其他.md'}))
    elif fault=='duplicate_json_key':n['corpus'].write_text('{"version":"1.0.0","sources":[],"sources":[]}',encoding='utf-8')
    elif fault=='registry_hardlink':os.link(n['corpus'],n['corpus'].with_suffix('.synthetic-backup'))
    elif fault=='registry_no_version':rewrite(n['corpus'],lambda value:value.pop('version'))
    elif fault=='kb_row_missing':n['index'].write_text(n['index'].read_text(encoding='utf-8').replace('KB-001','KB-OTHER'),encoding='utf-8')
    else:raise AssertionError(fault)
    response=search(n)
    assert response.status_code==503,response.text
    assert n['retrievals']==[] and n['models']==[]
    assert 'Traceback' not in response.text and str(n['corpus']) not in response.text

def test_no_governance_files_are_created_or_repaired_by_reading(tmp_path):
    n=setup_gateway(tmp_path);n['corpus'].unlink()
    before={path.relative_to(root_of(n['file'])) for path in root_of(n['file']).rglob('*')}
    assert search(n).status_code==503
    after={path.relative_to(root_of(n['file'])) for path in root_of(n['file']).rglob('*')}
    assert before==after and not n['corpus'].exists()
