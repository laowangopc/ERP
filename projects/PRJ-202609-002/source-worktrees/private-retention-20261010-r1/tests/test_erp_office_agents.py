"""Queued source-freeze checks: private domain entry, reference-only advice.

These injected component identities do not replace real IdP/application policy
or native financial/business integration acceptance.
"""
import pytest

from core.erp_office_agents import OfficeAgents
from tests.test_erp_authority import guarded_erp, all_exports
from tests.test_erp_office_attribution import scoped_attribution, headers
from tests.test_erp_office_work_items import private_work, create


@pytest.fixture
def domain_entry(private_work):
    c=private_work
    c.agents=OfficeAgents(c.work)
    c.client.app.include_router(c.agents.router)
    return c


def test_four_domains_show_only_own_marked_items_even_for_admin(domain_entry):
    c=domain_entry
    own=create(c,domain='finance');create(c,person='other',domain='finance');create(c,domain='shared')
    response=c.client.get('/api/erp/office/agents')
    assert response.status_code==200
    result=response.json()
    assert {row['domain'] for row in result['items']}=={'finance','legal','people','admin'}
    assert result['external_runtime_enabled'] is False
    assert sum(result['items'][0]['work_items'].values())==2
    value=c.client.get('/api/erp/office/agents/finance').json()
    assert own['id'] in {row['id'] for row in value['items']}
    admin=c.client.get('/api/erp/office/agents/finance',headers=headers('admin')).json()
    assert admin['items']==[] and admin['counts']=={}


def test_reference_material_answer_has_no_business_effect_or_completeness_claim(domain_entry):
    c=domain_entry;before=all_exports(c.base)
    response=c.client.post('/api/erp/office/agents/finance/ask',json={'question':'先准备哪些材料','guide_code':'B-03'})
    assert response.status_code==200,response.text
    value=response.json()
    assert value['model_used'] is False and value['business_changed'] is False
    assert '尚未读取或判断' in value['answer']
    assert value['evidence'][0]['kind']=='reference_guide'
    assert all_exports(c.base)==before


def test_domain_workitem_question_cannot_borrow_another_users_private_item(domain_entry):
    c=domain_entry;row=create(c,domain='finance')
    for person in ('other','reviewer','admin'):
        result=c.client.post('/api/erp/office/agents/finance/ask',headers=headers(person),
            json={'question':'进度到哪里了','work_item_id':row['id']})
        assert result.status_code==404,result.text
    assert c.client.post('/api/erp/office/agents/legal/ask',json={'question':'进度到哪里了','work_item_id':row['id']}).status_code==404
    result=c.client.post('/api/erp/office/agents/finance/ask',json={'question':'进度到哪里了','work_item_id':row['id']})
    assert result.status_code==200 and '工作项状态不证明原单审批' in result.json()['answer']


def test_guide_is_domain_scoped_and_browser_cannot_supply_identity_or_facts(domain_entry):
    c=domain_entry
    assert c.client.post('/api/erp/office/agents/legal/ask',json={'question':'准备哪些材料','guide_code':'B-03'}).status_code==404
    assert c.client.post('/api/erp/office/agents/people/ask',json={'question':'进度如何','owner':'platform:other','facts':{}}).status_code==422
    assert c.client.get('/api/erp/office/agents/unknown').status_code==422


def test_professional_guides_do_not_imply_professional_approval(domain_entry):
    c=domain_entry
    for domain in ('people','legal'):
        result=c.client.get('/api/erp/office/agents/'+domain)
        assert result.status_code==200 and result.json()['guides']
        assert '将在后续接入' in result.json()['professional_boundary']
        assert result.json()['native_entry'] is None
