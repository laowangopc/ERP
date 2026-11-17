"""Native materials guidance is deterministic, read-only and never sent to a model."""
from tests.test_employee_materials import raw_employee, requirement, decide, supplied
from tests.test_flows import material_plan
from tests.test_local_workflow_model import workbench
import pytest


@pytest.mark.parametrize('selected', [False, True])
def test_material_question_reads_current_missing_items_without_model_calls(tmp_path, selected):
    calls=[]
    def forbidden(request):
        calls.append(request)
        raise AssertionError('Employee materials must not be sent to a model')
    client, app = workbench(tmp_path, forbidden)
    row = material_plan(client, raw_employee(client), [requirement(label='核准办公安排')])
    row = decide(client, row, 'followup', responsible='虚构经办人', due='2026-09-24')
    store = app.state.domains['people_admin'].people
    before = store.export()
    body={'question':'员工材料还缺哪些，需要补收什么？','synthetic':True}
    if selected: body['record_id']=row['id']
    response=client.post('/api/agents/people/ask',json=body)
    assert response.status_code==200, response.text
    result=response.json()
    assert '核准办公安排' in result['answer']
    assert '虚构经办人' in result['answer'] and '2026-09-24' in result['answer']
    assert result['evidence'][0]['source']=='employee_materials'
    assert result['evidence'][0]['kind']=='review'
    assert result['mode']=='deterministic-local' and result['model'] is None
    assert result['mutated'] is False and result['model_summary'] is None
    assert '没有发送到云端' in result['data_boundary']
    assert not calls
    assert store.export()==before


def test_material_answer_does_not_confuse_ready_current_stage_with_all_stages(tmp_path):
    client, app = workbench(tmp_path)
    row = supplied(client, raw_employee(client))
    before=app.state.domains['people_admin'].people.export()
    response=client.post('/api/agents/people/ask',json={'question':'员工材料核对齐了吗？',
        'record_id':row['id'],'synthetic':True})
    assert response.status_code==200,response.text
    result=response.json()
    assert '当前办理阶段' in result['answer'] and '其他阶段' in result['answer']
    assert result['evidence']==[]
    assert app.state.domains['people_admin'].people.export()==before


def test_material_question_keeps_missing_catalog_explicit_and_scoped(client):
    row=raw_employee(client)
    response=client.post('/api/agents/people/ask',json={'question':'检查员工材料清单',
        'record_id':row['id'],'synthetic':True})
    assert response.status_code==200,response.text
    result=response.json()
    assert '先登记' in result['answer'] and result['evidence'][0]['id']==row['id']
    token=client.post('/api/tools/token/people').json()['token']
    headers={'Authorization':'Bearer '+token}
    raw=client.post('/api/people/tools/run',headers=headers,json={'name':'people.review_checks'})
    assert raw.status_code==200
    assert any(item.get('source')=='employee_materials' for item in raw.json()['items'])
    assert client.post('/api/admin/tools/run',headers=headers,json={'name':'people.review_checks'}).status_code==403
    assert client.post('/api/people/tools/run',headers=headers,json={'name':'people.review_checks','arguments':{'employee_id':row['id']}}).status_code==403
