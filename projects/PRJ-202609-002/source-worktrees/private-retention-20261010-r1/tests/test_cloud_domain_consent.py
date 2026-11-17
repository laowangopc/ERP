"""Explicit role consent extends the provider; default and per-request denials stay."""
from dataclasses import FrozenInstanceError
import json

import httpx
import pytest

from production.model_gateway import (
    DataPolicyError, ModelGateway, ModelRequest, ProviderConfig, ProviderConfigError, ProviderResponseError,
)

FAKE_KEY = 'synthetic-only-not-a-real-provider-credential'
ROLES = ('legal', 'people', 'admin')


def gateway(*, domains=None):
    calls = []

    def reply(request):
        assert request.url.host == 'api.siliconflow.com' and request.url.scheme == 'https'
        assert request.headers['authorization'] == 'Bearer '+FAKE_KEY
        payload = json.loads(request.content)
        assert payload['model'] == 'Qwen/Qwen3.5-9B'
        calls.append(payload)
        content = dict(fields=dict(label=dict(value='合成资料甲', confidence=.99,
            evidence=[dict(page=1, text='合成资料甲')])), warnings=[])
        return httpx.Response(200, json=dict(choices=[dict(message=dict(content=json.dumps(content)))],
            usage=dict(prompt_tokens=5, completion_tokens=5, total_tokens=10)))

    extra = {} if domains is None else dict(cloud_domains=domains)
    config = ProviderConfig(provider='siliconflow', api_key=FAKE_KEY, **extra)
    return ModelGateway(config, transport=httpx.MockTransport(reply)), calls


def request(domain, *, consent=True):
    return ModelRequest(kind='text', domain=domain, prompt='只提取合成资料标题',
                        content='合成资料甲', allow_cloud=consent)


@pytest.mark.parametrize('domain', ROLES)
def test_default_still_denies_nonfinance_before_any_provider_request(domain):
    model, calls = gateway()
    with pytest.raises(DataPolicyError): model.complete(request(domain))
    assert calls == []


@pytest.mark.parametrize('domain', ROLES)
def test_explicit_role_scope_and_request_consent_allow_synthetic_call(domain):
    model, calls = gateway(domains=(domain,))
    result = model.complete(request(domain))
    assert result.output.fields['label'].value == '合成资料甲'
    assert len(calls) == 1 and result.usage['total_tokens'] == 10
    assert result.model == 'Qwen/Qwen3.5-9B'


@pytest.mark.parametrize('domain', ROLES)
def test_role_scope_is_not_a_substitute_for_request_consent(domain):
    model, calls = gateway(domains=(domain,))
    with pytest.raises(DataPolicyError): model.complete(request(domain, consent=False))
    assert calls == []


def test_one_role_opt_in_does_not_enable_another_role():
    model, calls = gateway(domains=('legal',))
    with pytest.raises(DataPolicyError): model.complete(request('people'))
    assert calls == []


@pytest.mark.parametrize('domains', [(), ('hr',), ('finance','hr'), ('legal','legal'),
                                    ('*',), ('Legal',), ['legal'], 'legal'],
                         ids=['empty','alias','mixed-unknown','duplicate','wildcard','case','mutable-list','string'])
def test_ambiguous_unknown_or_mutable_scope_is_refused(domains):
    with pytest.raises(ProviderConfigError):
        ProviderConfig(provider='siliconflow', api_key=FAKE_KEY, cloud_domains=domains)


def test_environment_requires_an_explicit_canonical_domain_list():
    config = ProviderConfig.from_env(dict(FUNCTION_MODEL_PROVIDER='siliconflow',
        FUNCTION_SILICONFLOW_API_KEY=FAKE_KEY,
        FUNCTION_MODEL_CLOUD_DOMAINS='finance, legal, people, admin'))
    assert config.cloud_domains == ('finance','legal','people','admin')


@pytest.mark.parametrize('value', ['*','legal,legal','legal,hr','Legal'])
def test_invalid_environment_scope_is_not_silently_ignored(value):
    with pytest.raises(ProviderConfigError):
        ProviderConfig.from_env(dict(FUNCTION_MODEL_PROVIDER='siliconflow',
            FUNCTION_SILICONFLOW_API_KEY=FAKE_KEY, FUNCTION_MODEL_CLOUD_DOMAINS=value))


def test_readiness_reports_role_scope_without_a_credential():
    model, calls = gateway(domains=('finance','legal','people','admin'))
    readiness = model.readiness()
    assert readiness['allowed_cloud_domains'] == ['finance','legal','people','admin']
    assert FAKE_KEY not in json.dumps(readiness) and FAKE_KEY not in repr(model.config)
    assert calls == []


def test_scope_is_immutable_after_configuration():
    config = ProviderConfig(provider='siliconflow', api_key=FAKE_KEY, cloud_domains=('legal',))
    with pytest.raises(FrozenInstanceError): config.cloud_domains += ('people',)


def test_existing_default_finance_route_and_evidence_still_work():
    model, calls = gateway()
    result = model.complete(request('finance'))
    assert len(calls) == 1 and result.output.fields['label'].evidence[0].text == '合成资料甲'


@pytest.mark.parametrize('domain', ROLES)
def test_production_factory_keeps_domain_audit_and_call_budget(tmp_path, domain):
    fake, calls = gateway(domains=('finance','legal','people','admin'))
    ledger = tmp_path/'usage.jsonl'
    env = dict(FUNCTION_MODEL_PROVIDER='siliconflow', FUNCTION_SILICONFLOW_API_KEY=FAKE_KEY,
        FUNCTION_MODEL_CLOUD_DOMAINS='finance,legal,people,admin',
        FUNCTION_MODEL_USAGE_LEDGER_PATH=str(ledger), FUNCTION_MODEL_BUDGET_MAX_CALLS='1',
        FUNCTION_MODEL_BUDGET_TOTAL_TOKENS='10000', FUNCTION_MODEL_BUDGET_RESERVE_TOKENS='100')
    model = ModelGateway.from_env(environ=env, transport=fake._transport)
    model.complete(request(domain))
    assert model.usage_status()['remaining_calls'] == 0
    with pytest.raises(ProviderResponseError, match='预算'): model.complete(request(domain))
    assert len(calls) == 1
    text = ledger.read_text(encoding='utf-8')
    rows = [json.loads(line) for line in text.splitlines()]
    assert len(rows) == 2
    assert rows[0]['event_type'] == 'attempt-reserved' and rows[0]['domain'] == domain
    assert rows[1]['event_type'] == 'attempt-settled' and rows[1]['attempt_hash'] == rows[0]['event_hash']
    assert rows[1]['usage']['total_tokens'] == 10
    assert model.usage_status()['entries'] == 1 and model.usage_status()['total_tokens'] == 10
    assert FAKE_KEY not in text and '合成资料甲' not in text
