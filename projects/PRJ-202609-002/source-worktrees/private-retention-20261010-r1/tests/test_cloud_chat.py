"""Synthetic, network-isolated controls for audited multi-role chat."""
from concurrent.futures import ThreadPoolExecutor
import json

import httpx
import pytest

from production.model_gateway import (
    DataPolicyError, ModelGateway, ProviderConfig, ProviderDisabled, ProviderResponseError,
)
from production.usage_ledger import UsageBudget, UsageLedger


SECRET = 'synthetic-only-not-a-real-provider-key'
BODY = {'messages': [{'role': 'user', 'content': '【合成测试】核对这条事项'}],
        'temperature': 0, 'max_tokens': 120}


def envelope(content='{"answer":"请核对原文"}', **changes):
    return {'choices': [{'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': content}}],
            'usage': {'prompt_tokens': 30, 'completion_tokens': 10, 'total_tokens': 40}, **changes}


def gateway(tmp_path, responder=None, *, domains=('finance', 'legal', 'people', 'admin'), calls=10):
    seen = []
    def send(request):
        seen.append(request)
        return responder(request) if responder else httpx.Response(200, json=envelope())
    ledger = UsageLedger(tmp_path / 'usage.jsonl')
    budget = UsageBudget(ledger, max_calls=calls, max_total_tokens=1_000_000)
    service = ModelGateway(ProviderConfig(provider='siliconflow', api_key=SECRET, cloud_domains=domains),
                           transport=httpx.MockTransport(send), usage_ledger=ledger, usage_budget=budget)
    return service, ledger, seen


@pytest.mark.parametrize('domain', ['finance', 'legal', 'people', 'admin'])
def test_allowed_domain_chat_is_audited_and_body_cannot_change_model(tmp_path, domain):
    service, ledger, seen = gateway(tmp_path)
    result = service.chat(domain, BODY, allow_cloud=True)
    assert result.content == '{"answer":"请核对原文"}'
    assert result.usage == {'prompt_tokens': 30, 'completion_tokens': 10, 'total_tokens': 40}
    assert len(seen) == 1 and str(seen[0].url) == 'https://api.siliconflow.com/v1/chat/completions'
    payload = json.loads(seen[0].content)
    assert payload['model'] == service.config.reasoning_model and payload['stream'] is False
    assert seen[0].headers['authorization'] == 'Bearer ' + SECRET
    summary = ledger.usage_summary()
    assert summary['entries'] == 1 and summary['total_tokens'] == summary['budget_tokens'] == 40
    assert summary['unsettled_calls'] == 0
    raw = ledger.path.read_text(encoding='utf-8')
    assert domain in raw and SECRET not in raw and BODY['messages'][0]['content'] not in raw


@pytest.mark.parametrize('domain', ['finance', 'legal', 'people', 'admin'])
def test_request_consent_is_strict_and_precedes_any_attempt(tmp_path, domain):
    service, ledger, seen = gateway(tmp_path)
    for consent in (False, None, 1, 'true'):
        with pytest.raises(DataPolicyError):
            service.chat(domain, BODY, allow_cloud=consent)
    assert not seen and ledger.usage_summary()['entries'] == 0


@pytest.mark.parametrize('domain', ['legal', 'people', 'admin', 'hr', '*'])
def test_deployment_scope_cannot_be_widened_by_a_request(tmp_path, domain):
    service, ledger, seen = gateway(tmp_path, domains=('finance',))
    with pytest.raises(DataPolicyError):
        service.chat(domain, BODY, allow_cloud=True)
    assert not seen and ledger.usage_summary()['entries'] == 0


@pytest.mark.parametrize('changes', [
    {'model': 'unapproved/another-model'}, {'max_tokens': True}, {'max_tokens': 2049},
    {'messages': [{'role': 'tool', 'content': 'unscoped tool output'}]},
    {'messages': [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'https://example.com'}}]}]},
    {'tools': [{'type': 'function'}]}, {'stream': True}, {'temperature': 1},
])
def test_chat_rejects_unbounded_or_unapproved_payload_before_sending(tmp_path, changes):
    service, ledger, seen = gateway(tmp_path)
    with pytest.raises(ProviderResponseError):
        service.chat('legal', {**BODY, **changes}, allow_cloud=True)
    assert not seen and ledger.usage_summary()['entries'] == 0


@pytest.mark.parametrize('response', [
    httpx.Response(429, json={'error': 'secret provider detail'}),
    httpx.Response(302, headers={'location': 'https://example.com/private'}),
    httpx.Response(200, content=b'not-json', headers={'content-type': 'application/json'}),
    httpx.Response(200, json=envelope(usage={})),
    httpx.Response(200, json=envelope(usage={'prompt_tokens': True, 'completion_tokens': 10, 'total_tokens': 11})),
    httpx.Response(200, json=envelope(usage={'prompt_tokens': 30, 'completion_tokens': 10, 'total_tokens': 39})),
])
def test_failed_or_unknown_usage_attempt_persists_and_cannot_be_retried_past_budget(tmp_path, response):
    service, ledger, seen = gateway(tmp_path, lambda _: response, calls=1)
    with pytest.raises(ProviderResponseError) as failure:
        service.chat('legal', BODY, allow_cloud=True)
    assert 'secret provider detail' not in str(failure.value) and 'example.com' not in str(failure.value)
    assert len(seen) == 1
    summary = ledger.usage_summary()
    assert summary['entries'] == 1 and summary['total_tokens'] == 0
    assert summary['budget_tokens'] >= 4096 and summary['unsettled_calls'] == 1
    # Reconstructing the process/ledger must not forget an unsuccessful attempt.
    service._usage_ledger = UsageLedger(ledger.path)
    service._usage_budget = UsageBudget(service._usage_ledger, max_calls=1)
    with pytest.raises(ProviderResponseError):
        service.chat('legal', BODY, allow_cloud=True)
    assert len(seen) == 1


@pytest.mark.parametrize('response', [
    envelope(choices=[]), envelope(choices=[{'finish_reason': 'length', 'message': {'role': 'assistant', 'content': '{}'}}]),
    envelope(choices=[{'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': '{}', 'tool_calls': [{}]}}]),
    envelope(content=''),
])
def test_valid_usage_is_accounted_even_when_answer_is_invalid(tmp_path, response):
    service, ledger, seen = gateway(tmp_path, lambda _: httpx.Response(200, json=response))
    with pytest.raises(ProviderResponseError):
        service.chat('people', BODY, allow_cloud=True)
    assert len(seen) == 1
    summary = ledger.usage_summary()
    assert summary['entries'] == 1 and summary['total_tokens'] == 40 and summary['unsettled_calls'] == 0


def test_timeout_retains_reservation_without_logging_exception_details(tmp_path):
    def timeout(request):
        raise httpx.ReadTimeout('private request and provider secret', request=request)
    service, ledger, seen = gateway(tmp_path, timeout)
    with pytest.raises(ProviderResponseError) as failure:
        service.chat('admin', BODY, allow_cloud=True)
    assert 'private' not in str(failure.value)
    assert len(seen) == 1 and ledger.usage_summary()['unsettled_calls'] == 1


def test_parallel_roles_share_one_call_budget_without_racing(tmp_path):
    service, ledger, seen = gateway(tmp_path, calls=1)
    def invoke(domain):
        try:
            service.chat(domain, BODY, allow_cloud=True)
            return True
        except ProviderResponseError:
            return False
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(invoke, ('finance', 'legal', 'people', 'admin'))) == 1
    assert len(seen) == 1 and ledger.usage_summary()['entries'] == 1


def test_chat_requires_controls_and_disabled_provider_never_sends():
    disabled = ModelGateway(ProviderConfig())
    with pytest.raises(ProviderDisabled):
        disabled.chat('legal', BODY, allow_cloud=True)
    enabled = ModelGateway(ProviderConfig(provider='siliconflow', api_key=SECRET, cloud_domains=('legal',)))
    with pytest.raises(ProviderResponseError):
        enabled.chat('legal', BODY, allow_cloud=True)


def test_cloud_workflow_reuses_original_semantic_validation_and_explicit_transport(tmp_path):
    from agents.cloud_workflow_model import CloudWorkflowModel
    service, ledger, seen = gateway(tmp_path, lambda _: httpx.Response(200, json=envelope(
        json.dumps({'answer': '先核对已有依据。', 'next_steps': ['查看原文'], 'warnings': [],
                    'confidence': 'high', 'evidence_indexes': [0]}, ensure_ascii=False))))
    advisor = CloudWorkflowModel(service)
    with pytest.raises(Exception) as refused:
        advisor.answer_read_tool('legal', '下一步怎么核对', context={'evidence': ['合成证据']}, evidence_count=1)
    assert refused.type.__name__ == 'AdvisorUnavailable' and not seen
    reply = advisor.answer_read_tool('legal', '下一步怎么核对', context={'evidence': ['合成证据']},
                                     evidence_count=1, allow_cloud=True)
    assert reply['evidence_indexes'] == [0] and ledger.usage_summary()['entries'] == 1
    assert advisor.cloud is True and advisor.model_id == service.config.reasoning_model
