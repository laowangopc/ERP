def test_agent_catalog_and_evidence_backed_question(client):
    catalog = client.get('/api/agents')
    assert catalog.status_code == 200
    assert {item['id'] for item in catalog.json()['agents']} == {'finance','legal','people','admin'}
    response = client.post('/api/agents/legal/ask', json={'question':'现在最需要处理什么？','synthetic':True})
    assert response.status_code == 200
    body = response.json()
    assert body['mode'] == 'deterministic-local' and body['mutated'] is False
    assert body['requires_human_confirmation'] is True

def test_agent_question_requires_synthetic_marker_and_never_mutates(client):
    before = client.get('/api/legal/records').json()
    assert client.post('/api/agents/legal/ask', json={'question':'请处理','synthetic':False}).status_code == 422
    assert client.post('/api/agents/legal/ask', json={'question':'请处理','synthetic':True,'record_id':'missing'}).status_code == 404
    assert client.get('/api/legal/records').json() == before
