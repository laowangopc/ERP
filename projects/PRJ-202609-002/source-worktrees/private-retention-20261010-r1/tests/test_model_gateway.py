import json

import httpx
import pytest

from production.model_gateway import (
    DataPolicyError,
    ModelGateway,
    ModelRequest,
    ProviderConfig,
    ProviderConfigError,
    ProviderDisabled,
    ProviderResponseError,
)
from production.usage_ledger import UsageBudget, UsageLedger, UsageLedgerError


def config(**kwargs):
    values = dict(provider="siliconflow", api_key="test-key")
    values.update(kwargs)
    return ProviderConfig(**values)


def response_transport(payload, status=200):
    def handler(request):
        return httpx.Response(status, json=payload, request=request)

    return httpx.MockTransport(handler)


def valid_payload(value=12.3):
    return {
        "choices": [{"message": {"content": json.dumps({
            "fields": {"金额": {"value": value, "confidence": 0.98, "evidence": [{"page": 1, "text": "价税合计 12.30"}]}},
            "warnings": [],
        })}}],
        "usage": {"total_tokens": 9},
    }


def vision_request(**kwargs):
    values = dict(kind="vision", domain="finance", prompt="识别票据", content=b"image", mime_type="image/png", allow_cloud=True)
    values.update(kwargs)
    return ModelRequest(**values)


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("FUNCTION_MODEL_PROVIDER", raising=False)
    monkeypatch.delenv("FUNCTION_SILICONFLOW_API_KEY", raising=False)
    gateway = ModelGateway(ProviderConfig.from_env())
    assert gateway.readiness()["enabled"] is False
    with pytest.raises(ProviderDisabled):
        gateway.complete(vision_request())


def test_from_env_requires_and_builds_audit_controls(tmp_path):
    env = {
        "FUNCTION_MODEL_PROVIDER": "siliconflow",
        "FUNCTION_SILICONFLOW_API_KEY": "test-key",
        "FUNCTION_MODEL_BUDGET_TOTAL_TOKENS": "5000",
        "FUNCTION_MODEL_BUDGET_RESERVE_TOKENS": "100",
    }
    with pytest.raises(ProviderConfigError, match="台账路径"):
        ModelGateway.from_env(environ=env)

    env["FUNCTION_MODEL_USAGE_LEDGER_PATH"] = str(tmp_path / "usage.jsonl")
    gateway = ModelGateway.from_env(environ=env, transport=response_transport(valid_payload()))
    result = gateway.complete(vision_request())
    assert result.model == "Qwen/Qwen3.5-9B"
    assert (tmp_path / "usage.jsonl").exists()


def test_from_env_disabled_does_not_require_ledger(tmp_path):
    gateway = ModelGateway.from_env(environ={"FUNCTION_MODEL_PROVIDER": "disabled"})
    assert gateway.readiness()["enabled"] is False


@pytest.mark.parametrize("url", ["http://api.siliconflow.cn/v1", "https://127.0.0.1/v1", "https://evil.example/v1", "https://api.siliconflow.cn/v2", "https://api.siliconflow.cn/v1?x=1"])
def test_rejects_non_allowlisted_provider_urls(monkeypatch, url):
    monkeypatch.setenv("FUNCTION_MODEL_PROVIDER", "siliconflow")
    monkeypatch.setenv("FUNCTION_SILICONFLOW_API_KEY", "test-key")
    monkeypatch.setenv("FUNCTION_SILICONFLOW_BASE_URL", url)
    with pytest.raises(ProviderConfigError):
        ProviderConfig.from_env()


def test_strict_output_and_evidence():
    payload = {"choices": [{"message": {"content": json.dumps({"fields": {"金额": {"value": 12.3, "confidence": 0.98, "evidence": [{"page": 1, "text": "价税合计 12.30"}]}}, "warnings": []})}}], "usage": {"total_tokens": 9}}
    gateway = ModelGateway(config(), transport=response_transport(payload))
    result = gateway.complete(vision_request())
    assert result.output.fields["金额"].confidence == 0.98
    assert result.output.fields["金额"].evidence[0].page == 1
    assert result.usage == {"total_tokens": 9}


def test_rejects_extra_output_fields_without_leaking_content():
    payload = {"choices": [{"message": {"content": json.dumps({"fields": {}, "unexpected": "secret"})}}]}
    gateway = ModelGateway(config(), transport=response_transport(payload))
    with pytest.raises(ProviderResponseError) as exc:
        gateway.complete(vision_request())
    assert "secret" not in str(exc.value)


def test_legal_and_hr_are_local_only():
    gateway = ModelGateway(config(), transport=response_transport({}))
    with pytest.raises(DataPolicyError):
        gateway.complete(vision_request(domain="legal"))
    with pytest.raises(DataPolicyError):
        gateway.complete(vision_request(domain="people"))


def test_finance_requires_request_level_consent():
    gateway = ModelGateway(config(), transport=response_transport({}))
    with pytest.raises(DataPolicyError):
        gateway.complete(vision_request(allow_cloud=False))


def test_timeout_and_response_limits_are_bounded(monkeypatch):
    monkeypatch.setenv("FUNCTION_MODEL_PROVIDER", "siliconflow")
    monkeypatch.setenv("FUNCTION_SILICONFLOW_API_KEY", "test-key")
    monkeypatch.setenv("FUNCTION_MODEL_TIMEOUT_SECONDS", "4")
    with pytest.raises(ProviderConfigError):
        ProviderConfig.from_env()
    monkeypatch.setenv("FUNCTION_MODEL_TIMEOUT_SECONDS", "30")
    monkeypatch.setenv("FUNCTION_MODEL_MAX_RESPONSE_BYTES", "16384")
    gateway = ModelGateway(ProviderConfig.from_env(), transport=response_transport({"x": "y" * 20000}))
    with pytest.raises(ProviderResponseError):
        gateway.complete(vision_request())


def test_direct_config_cannot_bypass_endpoint_allowlist():
    with pytest.raises(ProviderConfigError):
        config(base_url='https://evil.example/v1')


def test_admin_data_cannot_bypass_consent_by_changing_domain():
    gateway = ModelGateway(config(), transport=response_transport({}))
    with pytest.raises(DataPolicyError):
        gateway.complete(vision_request(domain='admin', allow_cloud=False))


def test_request_uses_existing_finance_endpoint_and_no_redirects():
    def handler(request):
        assert str(request.url) == 'https://api.siliconflow.com/v1/chat/completions'
        body = json.loads(request.content)
        assert body['model'] == 'Qwen/Qwen3.5-9B'
        return httpx.Response(302, headers={'Location': 'https://evil.example'}, request=request)
    with pytest.raises(ProviderResponseError):
        ModelGateway(config(), transport=httpx.MockTransport(handler)).complete(vision_request())


def test_every_extracted_value_requires_evidence():
    payload = {'choices': [{'message': {'content': json.dumps({'fields': {'total': {'value': 2, 'confidence': .99}}, 'warnings': []})}}]}
    with pytest.raises(ProviderResponseError):
        ModelGateway(config(), transport=response_transport(payload)).complete(vision_request())


def test_fallback_is_explicit_single_downgrade_and_auditable():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content)["model"])
        if len(calls) == 1:
            return httpx.Response(503, json={"error": "temporary"}, request=request)
        return httpx.Response(200, json=valid_payload(), request=request)

    gateway = ModelGateway(config(fallback_model="fallback/vision"), transport=httpx.MockTransport(handler))
    result = gateway.complete(vision_request(allow_fallback=True))
    assert calls == ["Qwen/Qwen3.5-9B", "fallback/vision"]
    assert result.model == "fallback/vision"
    assert result.fallback_used is True
    assert result.attempted_models == ("Qwen/Qwen3.5-9B", "fallback/vision")


def test_fallback_disabled_does_not_retry():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(503, json={"error": "temporary"}, request=request)

    gateway = ModelGateway(config(fallback_model="fallback/vision"), transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderResponseError):
        gateway.complete(vision_request(allow_fallback=False))
    assert calls == ["Qwen/Qwen3.5-9B"]


def test_policy_failure_never_reaches_fallback():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=valid_payload(), request=request)

    gateway = ModelGateway(config(fallback_model="fallback/vision"), transport=httpx.MockTransport(handler))
    with pytest.raises(DataPolicyError):
        gateway.complete(vision_request(domain="legal", allow_fallback=True))
    assert calls == []


def test_same_primary_and_fallback_model_is_not_retried():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503, json={"error": "temporary"}, request=request)

    gateway = ModelGateway(config(fallback_model="Qwen/Qwen3.5-9B"), transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderResponseError):
        gateway.complete(vision_request(allow_fallback=True))
    assert len(calls) == 1


def test_successful_gateway_call_records_redacted_usage(tmp_path):
    ledger_path = tmp_path / "usage.jsonl"
    ledger = UsageLedger(ledger_path)
    gateway = ModelGateway(config(), transport=response_transport(valid_payload()), usage_ledger=ledger)
    result = gateway.complete(vision_request(prompt="内部票据原文：不应进入台账"))
    raw = ledger_path.read_text(encoding="utf-8")
    assert result.request_hash in raw
    assert "内部票据原文" not in raw
    assert "test-key" not in raw
    assert ledger.verify()["entries"] == 1


def test_fallback_success_records_one_auditable_entry(tmp_path):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content)["model"])
        if len(calls) == 1:
            return httpx.Response(503, json={"error": "temporary"}, request=request)
        return httpx.Response(200, json=valid_payload(), request=request)

    ledger = UsageLedger(tmp_path / "usage.jsonl")
    gateway = ModelGateway(
        config(fallback_model="fallback/vision"),
        transport=httpx.MockTransport(handler),
        usage_ledger=ledger,
    )
    result = gateway.complete(vision_request(allow_fallback=True))
    assert result.fallback_used is True
    lines = (tmp_path / "usage.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    item = json.loads(lines[0])
    assert item["attempted_models"] == ["Qwen/Qwen3.5-9B", "fallback/vision"]
    assert item["fallback_used"] is True


def test_gateway_fails_closed_when_ledger_write_fails():
    class BrokenLedger:
        def record(self, **kwargs):
            raise UsageLedgerError("simulated")

    gateway = ModelGateway(config(), transport=response_transport(valid_payload()), usage_ledger=BrokenLedger())
    with pytest.raises(ProviderResponseError, match="模型调用台账写入失败"):
        gateway.complete(vision_request())


def test_gateway_budget_blocks_before_provider_request(tmp_path):
    ledger = UsageLedger(tmp_path / "usage.jsonl")
    ledger.record(
        request_hash="a" * 64,
        domain="finance",
        kind="vision",
        provider="siliconflow",
        model="Qwen/Qwen3.5-9B",
        attempted_models=("Qwen/Qwen3.5-9B",),
        fallback_used=False,
        usage={"total_tokens": 9},
    )

    def must_not_call(request):
        raise AssertionError("provider must not be called after budget exhaustion")

    budget = UsageBudget(ledger, max_total_tokens=10, reserve_tokens=2)
    gateway = ModelGateway(
        config(),
        transport=httpx.MockTransport(must_not_call),
        usage_ledger=ledger,
        usage_budget=budget,
    )
    with pytest.raises(ProviderResponseError, match="模型调用预算已用尽"):
        gateway.complete(vision_request())


def test_budget_reserves_two_attempts_for_explicit_fallback(tmp_path):
    ledger = UsageLedger(tmp_path / "usage.jsonl")
    budget = UsageBudget(ledger, max_total_tokens=4095, reserve_tokens=2048)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=valid_payload(), request=request)

    gateway = ModelGateway(
        config(fallback_model="fallback/vision"),
        transport=httpx.MockTransport(handler),
        usage_ledger=ledger,
        usage_budget=budget,
    )
    with pytest.raises(ProviderResponseError, match="模型调用预算已用尽"):
        gateway.complete(vision_request(allow_fallback=True))
    assert calls == []
