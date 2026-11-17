"""Synthetic semantic-review API, adoption, billing replay and trusted facts."""
from copy import deepcopy
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from agents.cloud_workflow_model import CloudWorkflowModel
from core.legal_document_archive_verify import facts, risk_review_facts, semantic_findings
from core.legal_semantic_review import LegalSemanticReview, SemanticRequest
from core.legal_semantic_review import prompt
from core.store import Store
from production.model_gateway import ModelGateway, ProviderConfig
from production.usage_ledger import UsageBudget, UsageLedger
from tests.test_flows import TEXT, cmd, confirm, intake, post
from tests import test_legal_document_versions as docs

SECRET = 'synthetic-semantic-review-not-a-real-key'
CLAUSE = '乙方可随时自行调整服务内容，甲方继续使用即视为认可。'
FINDING = dict(category='liability', quote=CLAUSE, line=7,
    issue='服务范围可由一方随时调整，需要核对另一方的选择与通知安排。',
    suggestion='请本人或专业人员核对变更通知、确认方式和不同意变更时的处理。')


@pytest.fixture
def model(client, setup, tmp_path):
    seen, options = [], dict(answer={'findings':[FINDING]}, status=200, callback=None)
    def reply(request):
        seen.append(json.loads(request.content))
        if options['callback']:
            options['callback']()
        if options['status'] != 200:
            return httpx.Response(options['status'], json={'error':'synthetic provider failure'})
        content = options['raw'] if 'raw' in options else json.dumps(options['answer'], ensure_ascii=False)
        return httpx.Response(200, json={'choices':[{'finish_reason':'stop',
            'message':{'role':'assistant','content':content}}],
            'usage':{'prompt_tokens':100,'completion_tokens':100,'total_tokens':200}})
    ledger = UsageLedger(tmp_path/'usage.jsonl')
    gateway = ModelGateway(ProviderConfig(provider='siliconflow', api_key=SECRET,
        cloud_domains=('finance','legal','people','admin')), transport=httpx.MockTransport(reply),
        usage_ledger=ledger, usage_budget=UsageBudget(ledger, max_calls=8, max_total_tokens=1_000_000))
    app = setup[1]
    app.state.agent_hub.local_model = CloudWorkflowModel(gateway)
    return client, app, seen, options, gateway


def contract(client):
    return confirm(client, intake(client, TEXT+'\n'+CLAUSE))


def request(row, **extra):
    return dict(version=row['version'], key=str(uuid4()), source_sha256=row['data']['source_sha256'],
                allow_cloud=True, **extra)


def generate(client, row, payload=None, expected=200):
    return post(client, '/api/legal/records/'+row['id']+'/semantic-review', payload or request(row), expected)


def review(client, row, disposition='rejected'):
    preview = client.get('/api/legal/records/'+row['id']+'/risk-review').json()
    return post(client, '/api/legal/records/'+row['id']+'/risk-review', cmd(row, confirmed=True,
        note='本人对照完整合成合同逐项记录意见，不作真实专业结论。', decisions=[dict(check_id=item['id'],
        disposition=disposition, note='合成测试逐项核对记录。') for item in preview['checks'] if item['status']=='candidate']))


def test_source_anchored_semantic_finding_enters_owner_review_and_finalization(model):
    client, app, seen, options, gateway = model
    row = contract(client); before = deepcopy(row['data'])
    saved = generate(client, row)
    assert saved['version'] == row['version']+2
    assert all(saved['data'][key] == before[key] for key in ('source','source_sha256','fields','review','status'))
    semantic = saved['data']['semantic_review']
    assert semantic['state'] == 'ready' and semantic['findings'] == [FINDING]
    assert semantic['requested']['by'] == 'admin' and len(semantic['request_hash']) == 64
    assert len(seen) == 1 and seen[0]['model'] == gateway.config.reasoning_model
    assert CLAUSE in seen[0]['messages'][1]['content']
    preview = client.get('/api/legal/records/'+row['id']+'/risk-review').json()
    assert preview['candidate_count'] == 1 and not preview['model_status']['blocked']
    item = next(item for item in preview['checks'] if item['id'].startswith('model-'))
    assert item['evidence'] == [dict(quote=CLAUSE, line=7, start=len(TEXT)+1, end=len(TEXT)+1+len(CLAUSE))]
    assert not docs.view(client, saved)['proposal']['ready']
    saved = review(client, saved)
    assert docs.view(client, saved)['proposal']['ready']
    finalized = docs.finalize(client, saved)
    assert docs.view(client, finalized)['finalization']['current']
    assert not docs.view(client, finalized)['signed']['current']
    offline = facts(finalized, {finalized['id']:finalized}, {})
    assert offline == finalized['data']['document_versions']['finalization']['facts']
    assert SECRET not in json.dumps(saved['data'], ensure_ascii=False)


def test_cached_claim_never_calls_again_after_configuration_or_component_restart(model):
    client, app, seen, options, gateway = model
    row = contract(client); body = request(row)
    first = generate(client, row, body)
    app.state.agent_hub.local_model = None
    assert generate(client, row, body) == first
    restarted = LegalSemanticReview(app.state.domains['legal'], SimpleNamespace(read=lambda:None, write=lambda:None), lambda:None)
    assert restarted.generate(row['id'], SemanticRequest(**body), 'admin') == first
    assert len(seen) == 1 and gateway.usage_status()['entries'] == 1
    wrong = {**body, 'source_sha256':'0'*64}
    generate(client, row, wrong, 409)
    assert len(seen) == 1


@pytest.mark.parametrize('change', [dict(allow_cloud=False), dict(allow_cloud=1), dict(actor='admin'),
                                  dict(version=True), dict(source_sha256='0'*64)])
def test_invalid_consent_actor_version_or_source_is_refused_without_claim(model, change):
    client, app, seen, options, gateway = model
    row = contract(client); store = app.state.domains['legal'].store; before = store.export()
    body = {**request(row), **change}
    response = client.post('/api/legal/records/'+row['id']+'/semantic-review', json=body)
    assert response.status_code in (409,422), response.text
    assert seen == [] and store.export() == before


def test_unauthorized_request_and_nonlegal_scope_do_not_send_or_write(model):
    client, app, seen, options, gateway = model
    row = contract(client); before = app.state.domains['legal'].store.export()
    token = client.headers.pop('x-csrf-token')
    generate(client, row, expected=403)
    client.headers['x-csrf-token'] = token
    app.state.agent_hub.local_model = CloudWorkflowModel(ModelGateway(
        ProviderConfig(provider='siliconflow', api_key=SECRET, cloud_domains=('finance',))))
    generate(client, row, expected=503)
    assert seen == [] and app.state.domains['legal'].store.export() == before


@pytest.mark.parametrize('answer', [
    {'findings':[{**FINDING,'quote':'原文不存在的内容'}]},
    {'findings':[{**FINDING,'line':True}]},
    {'findings':[{**FINDING,'line':6}]},
    {'findings':[{**FINDING,'category':'approve-contract'}]},
    {'findings':[{**FINDING,'approved':True}]},
    {'findings':[FINDING,FINDING]},
    {'findings':[], 'approved':True},
])
def test_ungrounded_or_action_injected_output_cannot_become_reviewed(model, answer):
    client, app, seen, options, gateway = model
    options['answer'] = answer
    row = generate(client, contract(client))
    assert row['data']['semantic_review']['state'] == 'failed'
    assert row['data']['semantic_review']['findings'] == []
    assert not docs.view(client, row)['proposal']['ready']
    assert len(seen) == 1 and gateway.usage_status()['entries'] == 1


def test_duplicate_json_keys_fail_closed_and_do_not_silently_choose_a_value(model):
    client, app, seen, options, gateway = model
    options['raw'] = '{"findings":[],"findings":[]}'
    row = generate(client, contract(client))
    assert row['data']['semantic_review']['state'] == 'failed' and len(seen) == 1


def test_provider_failure_is_durable_and_manual_takeover_still_requires_owner_review(model):
    client, app, seen, options, gateway = model
    options['status'] = 429
    row = contract(client); body = request(row)
    row = generate(client, row, body)
    assert row['data']['semantic_review']['state'] == 'failed'
    assert generate(client, row, body)['data']['semantic_review']['state'] == 'failed'
    assert len(seen) == 1 and not docs.view(client, row)['proposal']['ready']
    row = post(client, '/api/legal/records/'+row['id']+'/semantic-review/dismiss',
        cmd(row, confirmed=True, note='测试提供方失败，改由本人完整人工审阅。'))
    assert row['data']['semantic_review']['state'] == 'dismissed'
    assert not docs.view(client, row)['proposal']['ready']
    row = review(client, row)
    assert docs.view(client, row)['proposal']['ready'] and len(seen) == 1


def test_empty_model_result_does_not_implicitly_mean_the_contract_is_reviewed(model):
    client, app, seen, options, gateway = model
    options['answer'] = {'findings':[]}
    row = generate(client, contract(client))
    assert row['data']['semantic_review']['state'] == 'ready'
    assert not docs.view(client, row)['proposal']['ready']
    assert docs.view(client, review(client,row))['proposal']['ready']


def test_deferred_model_opinion_blocks_finalization(model):
    client, app, seen, options, gateway = model
    row = review(client, generate(client, contract(client)), disposition='deferred')
    assert row['data']['risk_review']['status'] == 'pending'
    assert not docs.view(client,row)['proposal']['ready']
    post(client, docs.path(row,'/finalize'), docs.final_body(client,row), 409)


def test_source_change_during_model_call_does_not_overwrite_new_contract_facts(model):
    client, app, seen, options, gateway = model
    row = contract(client); store = app.state.domains['legal'].store
    def change_source():
        current = store.get(row['id'])
        def update(saved, db):
            data = deepcopy(saved['data']); data['fields']['party'] = '更新后的合成公司'
            return data
        store.change(current['id'], current['version'], 'synthetic.concurrent_field_change', str(uuid4()), {}, update)
    options['callback'] = change_source
    saved = generate(client,row)
    assert saved['data']['fields']['party'] == '更新后的合成公司'
    assert saved['data']['semantic_review']['state'] == 'outdated'
    assert saved['data']['semantic_review']['findings'] == [] and len(seen) == 1


def test_failed_result_commit_keeps_pending_claim_without_automatic_rebilling(model, monkeypatch):
    client, app, seen, options, gateway = model
    row = contract(client); body = request(row); handler = app.state.legal_semantic_review
    original = handler.write
    def fail_result(db, current, data, action):
        if action == 'legal.semantic_review_completed':
            raise OSError('synthetic interrupted result commit')
        return original(db,current,data,action)
    monkeypatch.setattr(handler,'write',fail_result)
    with pytest.raises(OSError,match='synthetic interrupted'):
        generate(client,row,body)
    pending = app.state.domains['legal'].store.get(row['id'])
    assert pending['data']['semantic_review']['state'] == 'processing'
    assert generate(client,row,body) == pending and len(seen) == 1
    row = post(client,'/api/legal/records/'+row['id']+'/semantic-review/dismiss',
        cmd(pending,confirmed=True,note='测试确认上次结果未保存，保留调用记录并改人工。'))
    assert row['data']['semantic_review']['state'] == 'dismissed' and len(seen) == 1


def test_new_result_requires_new_owner_handling_and_retains_old_analysis_and_decisions(model):
    client, app, seen, options, gateway = model
    row = review(client, generate(client,contract(client)))
    previous = deepcopy(row['data']['risk_review']); first = deepcopy(row['data']['semantic_review'])
    row = generate(client,row)
    assert row['data']['semantic_review_history'] == [first]
    assert not docs.view(client,row)['proposal']['ready']
    row = review(client,row)
    assert row['data']['semantic_risk_review_history'][-1] == previous
    assert docs.view(client,row)['proposal']['ready'] and len(seen) == 2


def test_trusted_facts_reject_model_evidence_tampering_and_keep_export_restorable(model, tmp_path):
    client, app, seen, options, gateway = model
    row = review(client, generate(client,contract(client)))
    expected = risk_review_facts(row['data']['source'],row['data']['source_sha256'],
        row['data']['risk_review'],present=True,context=row)
    changed = deepcopy(row); changed['data']['semantic_review']['findings'][0]['quote'] = '不在合同中的原文'
    with pytest.raises(ValueError):
        risk_review_facts(changed['data']['source'],changed['data']['source_sha256'],
            changed['data']['risk_review'],present=True,context=changed)
    restored = Store(tmp_path/'restored-legal','legal')
    restored.restore_empty(app.state.domains['legal'].store.export())
    loaded = restored.get(row['id'])
    assert risk_review_facts(loaded['data']['source'],loaded['data']['source_sha256'],
        loaded['data']['risk_review'],present=True,context=loaded) == expected


def test_semantic_evidence_validator_refuses_ambiguous_line_excerpt():
    with pytest.raises(ValueError,match='ambiguous'):
        semantic_findings(CLAUSE+CLAUSE, {'findings':[{**FINDING,'line':1}]})


def test_semantic_review_survives_signed_document_package_and_trusted_stdlib_verifier(model, tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    from tests import test_legal_document_package as package
    import core.legal_document_archive_verify as verifier
    client, app, seen, options, gateway = model
    row = docs.finalize(client, review(client, generate(client,contract(client))))
    row, original = docs.upload(client,row,'【测试资料】包含语义审阅意见的虚构签署原件。')
    row = docs.sign(client,row,original)
    row = post(client,docs.path(row,'/confirm-signed'),docs.signed_body(client,row,[original]))
    raw = package.download(client,row)
    assert verifier.verify_bytes(raw)['contract_id'] == row['id']
    exported = json.loads(package.members(raw)[f"contracts/{row['id']}/record.json"])
    assert exported['data']['semantic_review'] == row['data']['semantic_review']
    assert exported['data']['risk_review']['semantic_review']['findings'] == [FINDING]
    destination = tmp_path/'semantic-documents.zip'
    destination.write_bytes(raw)
    result = subprocess.run([sys.executable,'-I','-S',str(Path(verifier.__file__)),str(destination)],
                            capture_output=True,timeout=30)
    assert result.returncode == 0 and b'PASS' in result.stdout, result.stderr
    before = app.state.domains['legal'].store.export()
    generate(client,row,expected=409)
    assert len(seen) == 1 and app.state.domains['legal'].store.export() == before


def test_inflight_request_refuses_manual_takeover_and_another_generation(model):
    client, app, seen, options, gateway = model
    row = contract(client); store = app.state.domains['legal'].store
    def while_processing():
        pending = store.get(row['id']); before = store.export()
        generate(client,pending,expected=409)
        post(client,'/api/legal/records/'+row['id']+'/semantic-review/dismiss',
             cmd(pending,confirmed=True,note='测试不允许接管仍在运行的请求。'),409)
        assert store.export() == before
    options['callback'] = while_processing
    assert generate(client,row)['data']['semantic_review']['state'] == 'ready'
    assert len(seen) == 1


@pytest.mark.parametrize('value', ['合'*53_334, '\n'.join(['合']*4001)], ids=['byte-limit','line-limit'])
def test_oversized_complete_source_is_refused_without_truncation(value):
    from core.store import Conflict
    with pytest.raises(Conflict,match='不会截断'):
        prompt(value)


def test_absent_provider_and_draft_contract_cannot_create_a_billable_claim(model):
    client, app, seen, options, gateway = model
    draft = intake(client,TEXT+'\n'+CLAUSE)
    before = app.state.domains['legal'].store.export()
    generate(client,draft,expected=409)
    assert app.state.domains['legal'].store.export() == before
    row = confirm(client,draft); before = app.state.domains['legal'].store.export()
    app.state.agent_hub.local_model = None
    generate(client,row,expected=503)
    assert app.state.domains['legal'].store.export() == before and seen == []


def test_semantic_opinion_is_a_required_native_sop_check_and_new_analysis_invalidates_old_close(model, setup):
    from tests import test_legal_review_sop as sop
    from tests import test_legal_document_workflows as documents
    client, app, seen, options, gateway = model
    native = generate(client,contract(client))
    flow = sop.act(client,sop.begin(client,native),step='intake')
    before = documents.snapshot(setup)
    sop.act(client,flow,step='opinions',expected=409)
    assert documents.snapshot(setup) == before
    native = review(client,native)
    flow = sop.act(client,sop.fresh(client,flow),step='opinions')
    flow = sop.act(client,flow,step='revisions')
    native = docs.finalize(client,native)
    flow = sop.act(client,sop.fresh(client,flow),step='final')
    flow = sop.act(client,flow,'close')
    assert flow['business_check']['closed_current']
    old_result = deepcopy(flow['data']['steps']['opinions']['result'])
    native = generate(client,native)
    current = sop.fresh(client,flow)
    assert not current['business_check']['closed_current']
    assert 'opinions' in current['business_check']['stale_steps']
    assert current['data']['steps']['opinions']['result'] == old_result
    assert client.get(sop.BASE+'/cases/'+flow['id']+'/archive').status_code == 409
    assert len(seen) == 2 and not docs.view(client,native)['finalization']['current']


@pytest.mark.parametrize('operation', ['manual-takeover','human-review'])
def test_signed_model_review_cannot_be_mutated_without_a_new_contract_version(model, operation):
    client, app, seen, options, gateway = model
    row = docs.finalize(client,review(client,generate(client,contract(client))))
    row,original = docs.upload(client,row,'【测试资料】已核对签署文件的审阅不可变边界。')
    row = docs.sign(client,row,original)
    row = post(client,docs.path(row,'/confirm-signed'),docs.signed_body(client,row,[original]))
    assert docs.view(client,row)['signed']['current']
    store=app.state.domains['legal'].store;before=store.export()
    if operation=='manual-takeover':
        response=client.post('/api/legal/records/'+row['id']+'/semantic-review/dismiss',
            json=cmd(row,confirmed=True,note='测试不能绕过已签文件的新版本边界。'))
    else:
        checks=client.get('/api/legal/records/'+row['id']+'/risk-review').json()['checks']
        response=client.post('/api/legal/records/'+row['id']+'/risk-review',json=cmd(row,confirmed=True,
            note='测试不能通过重写人工意见改变已签依据。',decisions=[dict(check_id=c['id'],
                disposition='accepted',note='测试准备更改原处理意见。') for c in checks if c['status']=='candidate']))
    assert response.status_code==409,response.text
    assert store.export()==before and docs.view(client,row)['signed']['current']
    assert len(seen)==1,'Refused review changes cannot invoke the provider again.'


def test_signed_semantic_controls_are_read_only_in_the_actual_page_module():
    from pathlib import Path
    import shutil
    import subprocess
    node=shutil.which('node');assert node
    result=subprocess.run([node,str(Path(__file__).with_name('legal_document_ui_runner.js')),
                           'semantic_signed_locked'],capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stdout+'\n'+result.stderr
    assert '"actual_module":true' in result.stdout
