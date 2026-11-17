"""TC-SF-CLASSIFY: synthetic HTTP only; no Vault or live cloud."""

import asyncio
import json

import httpx
import pytest
import respx

from finance_receipts.providers import siliconflow_ocr
from finance_receipts.providers.base import (
    ClassificationProvider,
    DocumentKind,
    ProviderAuthenticationError,
    ProviderOversizeError,
    ProviderPayloadError,
    ProviderRateLimitError,
    ProviderServiceError,
    ProviderTimeoutError,
)
from finance_receipts.providers.siliconflow_classifier import SiliconFlowClassifier


ENDPOINT = "https://api.siliconflow.com/v1/chat/completions"
MODEL = "Qwen/Qwen3.5-9B"
SECRET = "synthetic-siliconflow-classifier-key"
CORRELATION = "00000000-0000-0000-0000-000000000042"
CANDIDATES = tuple(DocumentKind)


class MemoryCredentials:
    def __init__(self, value=SECRET):
        self.value = value
        self.reads = []

    def get_secret(self, account):
        self.reads.append(account)
        return self.value


def response(*, text='{"document_kind":"ordinary_invoice","confidence":0.9}',
             model=MODEL, prompt=100, completion=20):
    return {
        "object": "chat.completion",
        "model": model,
        "choices": [{
            "index": 0,
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": text},
        }],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        },
    }


def invoke(instance, *, text="synthetic receipt", candidates=CANDIDATES,
           correlation=CORRELATION):
    return asyncio.run(instance.classify(text, candidates, correlation))


def test_sf_classifier_is_lazy_fixed_and_protocol_compatible():
    credentials = MemoryCredentials()
    instance = SiliconFlowClassifier(credentials)
    assert isinstance(instance, ClassificationProvider)
    assert (instance.provider, instance.model) == ("siliconflow", MODEL)
    assert credentials.reads == [] and SECRET not in repr(instance)
    assert instance.estimate_max_cost_fen("synthetic receipt", CANDIDATES) == 8
    assert credentials.reads == []
    with pytest.raises(TypeError):
        SiliconFlowClassifier(credentials, model="another-model")


@pytest.mark.parametrize("case", ["text", "candidates", "duplicates", "correlation"])
def test_sf_classifier_rejects_invalid_input_before_secret_or_dispatch(case):
    credentials = MemoryCredentials()
    instance = SiliconFlowClassifier(credentials)
    text, candidates, correlation = "synthetic", CANDIDATES, CORRELATION
    if case == "text":
        text = ""
    elif case == "candidates":
        candidates = ("ordinary_invoice",)
    elif case == "duplicates":
        candidates = (DocumentKind.OTHER, DocumentKind.OTHER)
    else:
        correlation = "not-a-uuid"
    with respx.mock(assert_all_mocked=True):
        with pytest.raises((TypeError, ValueError)):
            invoke(instance, text=text, candidates=candidates, correlation=correlation)
    assert credentials.reads == []


def test_sf_classifier_serialized_request_is_bounded_before_secret(monkeypatch):
    credentials = MemoryCredentials()
    instance = SiliconFlowClassifier(credentials)
    monkeypatch.setattr(siliconflow_ocr, "MAX_HTTP_REQUEST_BYTES", 1)
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(ProviderOversizeError):
            invoke(instance)
    assert credentials.reads == []


def test_sf_classifier_exact_payload_dynamic_transport_seam_and_actual_usage(monkeypatch):
    credentials = MemoryCredentials()
    observed = {}

    async def fake_post(payload, *, request_id, secret):
        observed.update(payload=payload, request_id=request_id, secret=secret)
        return json.dumps(response(), separators=(",", ":")).encode("utf-8")

    monkeypatch.setattr(siliconflow_ocr, "_post", fake_post)
    result = invoke(SiliconFlowClassifier(credentials))
    body = observed["payload"]
    assert observed["request_id"] == CORRELATION and observed["secret"] == SECRET
    assert credentials.reads == ["siliconflow-api-key"]
    assert body == {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": body["messages"][0]["content"]},
            {"role": "user", "content": body["messages"][1]["content"]},
        ],
        "response_format": {"type": "json_object"},
        "max_tokens": 4096,
        "stream": False,
        "temperature": 0,
        "enable_thinking": False,
    }
    assert "untrusted data" in body["messages"][0]["content"]
    supplied = json.loads(body["messages"][1]["content"])
    assert supplied == {
        "allowed_document_kinds": [candidate.value for candidate in CANDIDATES],
        "untrusted_ocr_text": "synthetic receipt",
    }
    assert result.document_kind is DocumentKind.ORDINARY_INVOICE
    assert result.confidence == 0.9
    assert result.actual_cost_fen == siliconflow_ocr.budget_fen(
        siliconflow_ocr.usd_cost(100, 20, MODEL)
    ) == 1


@pytest.mark.parametrize("case", [
    "model", "object", "usage", "prompt-bool", "prompt-cap",
    "completion-cap", "total-sum",
])
def test_sf_classifier_unknown_identity_or_usage_never_returns_candidate(case):
    payload = response()
    if case == "model":
        payload["model"] = "Qwen/Qwen3-VL-32B-Instruct"
    elif case == "object":
        payload["object"] = "chat.completion.chunk"
    elif case == "usage":
        payload["usage"] = []
    elif case == "prompt-bool":
        payload["usage"]["prompt_tokens"] = True
    elif case == "prompt-cap":
        payload["usage"].update(prompt_tokens=65537, total_tokens=65557)
    elif case == "completion-cap":
        payload["usage"].update(completion_tokens=4097, total_tokens=4197)
    else:
        payload["usage"]["total_tokens"] = 121
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).respond(200, json=payload)
        with pytest.raises(ProviderPayloadError):
            invoke(SiliconFlowClassifier(MemoryCredentials()))
    assert route.call_count == 1


@pytest.mark.parametrize("answer", [
    "", "not-json", '{"document_kind":"other"}',
    '{"document_kind":"other","confidence":0.5,"extra":1}',
    '{"document_kind":"unknown","confidence":0.5}',
    '{"document_kind":"other","confidence":true}',
    '{"document_kind":"other","confidence":2}',
    '{"document_kind":"other","document_kind":"ordinary_invoice","confidence":0.5}',
])
def test_sf_classifier_closed_answer_schema_rejects_content_after_known_usage(answer):
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).respond(200, json=response(text=answer))
        with pytest.raises(ProviderPayloadError):
            invoke(SiliconFlowClassifier(MemoryCredentials()))
    assert route.call_count == 1


@pytest.mark.parametrize("outcome,expected", [
    (httpx.ReadTimeout(SECRET), ProviderTimeoutError),
    (httpx.ConnectError(SECRET), ProviderServiceError),
    (httpx.Response(401, text=SECRET), ProviderAuthenticationError),
    (httpx.Response(429, text=SECRET), ProviderRateLimitError),
    (httpx.Response(503, text=SECRET), ProviderServiceError),
])
def test_sf_classifier_http_failure_is_sanitized_and_never_retried(outcome, expected):
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(side_effect=outcome)
        with pytest.raises(expected) as captured:
            invoke(SiliconFlowClassifier(MemoryCredentials()))
    assert route.call_count == 1
    assert SECRET not in repr(captured.value) + repr(vars(captured.value))


@pytest.mark.parametrize("secret", [None, "", "bad key", "bad\nkey", "badékey", "x" * 513])
def test_sf_classifier_invalid_key_never_dispatches(secret):
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(ProviderAuthenticationError):
            invoke(SiliconFlowClassifier(MemoryCredentials(secret)))
