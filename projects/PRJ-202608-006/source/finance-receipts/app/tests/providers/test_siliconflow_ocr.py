"""TC-SF-OCR-001..008: bounded synthetic HTTP only, never live keys/network.

001 lazy, allowlisted identities; 002 complete preflight; 003 request/transport;
004 Decimal fees and evidence; 005 unknown identity/usage; 006 known partial;
007 bounded, sanitized HTTP diagnostics; 008 response limits and no resends.
"""

import asyncio
import base64
from copy import deepcopy
from dataclasses import asdict, FrozenInstanceError
from decimal import Decimal, localcontext
import importlib
import json

import httpx
import pytest
import respx

from finance_receipts.providers.base import (
    MAX_PROVIDER_ARTIFACT_BYTES, OcrProvider, ProviderAuthenticationError,
    ProviderOversizeError, ProviderPartialFailure, ProviderPayloadError,
    ProviderRateLimitError, ProviderServiceError, ProviderTimeoutError,
    RenderedDocument, RenderedPage,
)
from http_streams import RecordingAsyncByteStream


ENDPOINT = "https://api.siliconflow.com/v1/chat/completions"
MODEL_9B = "Qwen/Qwen3.5-9B"
MODEL_32B = "Qwen/Qwen3-VL-32B-Instruct"
CORRELATION = "00000000-0000-0000-0000-000000000042"
SECRET = "synthetic-siliconflow-not-a-real-key"


@pytest.fixture
def sf():
    return importlib.import_module("finance_receipts.providers.siliconflow_ocr")


class MemoryCredentials:
    def __init__(self, value=SECRET):
        self.value, self.reads = value, []

    def get_secret(self, account):
        self.reads.append(account)
        return self.value


def document(count=1, content=b"synthetic image"):
    return RenderedDocument(sample_id="sf-synthetic", pages=tuple(
        RenderedPage(page_number=n, media_type="image/png" if n % 2 else "image/jpeg", content=content)
        for n in range(1, count + 1)
    ))


def payload(*, model=MODEL_9B, text="开票方：合成商户\n总金额（元）：12.34", prompt=100, completion=20):
    return {
        "id": "synthetic", "object": "chat.completion", "model": model,
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
    }


def encoded(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def structured_envelope(page_numbers=(1,)):
    return {
        "schema_version": "receipt-ocr/v1",
        "fields": {
            "schema_version": "receipt-fields/v1",
            "document_kind": None,
            "expense_category_candidate": None,
            "issuer_name": "合成商户",
            "invoice_number": None,
            "issue_date": None,
            "currency": None,
            "subtotal_fen": None,
            "tax_fen": None,
            "total_fen": 1234,
        },
        "confidence": {"issuer_name": 0.98, "total_fen": 0.97},
        "page_numbers": list(page_numbers),
    }


def successful_dispatch(ocr_body):
    def dispatch(request):
        body = json.loads(request.content)
        if body.get("response_format") == {"type": "json_object"}:
            untrusted = json.loads(body["messages"][1]["content"])
            page_numbers = tuple(
                page["page_number"] for page in untrusted["untrusted_ocr_pages"]
            )
            return httpx.Response(200, json=payload(
                model=body["model"],
                text=json.dumps(structured_envelope(page_numbers), ensure_ascii=False),
            ))
        return httpx.Response(200, content=ocr_body)
    return dispatch


def invoke(sf, *, instance=None, rendered=None, correlation=CORRELATION):
    return asyncio.run((instance or sf.SiliconFlowOcrProvider(MemoryCredentials())).recognize(rendered or document(), correlation))


def run_body(sf, body, **kwargs):
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(ENDPOINT).mock(side_effect=successful_dispatch(body))
        return invoke(sf, **kwargs)


@pytest.mark.parametrize("model", [MODEL_9B, MODEL_32B])
def test_sf_ocr001_lazy_safe_allowlisted_provider(sf, model):
    credentials = MemoryCredentials()
    instance = sf.SiliconFlowOcrProvider(credentials, model=model)
    assert isinstance(instance, OcrProvider)
    assert instance.provider == "siliconflow" and instance.model == model
    assert instance.request_contract == "siliconflow-ocr-structured-v3"
    assert credentials.reads == [] and SECRET not in repr(instance)
    assert sf.DEFAULT_MODEL == MODEL_9B
    with pytest.raises(TypeError):
        sf.SiliconFlowOcrProvider(credentials, endpoint="https://evil.invalid")


@pytest.mark.parametrize("model", ["Qwen/Qwen3-VL-8B-Instruct", "qwen/qwen3.5-9b", "", None, [], True])
def test_sf_ocr001_unknown_model_rejected_pre_secret(sf, model):
    credentials = MemoryCredentials()
    with pytest.raises(ValueError):
        sf.SiliconFlowOcrProvider(credentials, model=model)
    assert credentials.reads == []


@pytest.mark.parametrize("case", ["pages", "last-image", "page-type", "content-type", "media", "sequence", "empty"])
def test_sf_ocr002_all_pages_preflight_before_secret_or_dispatch(sf, case):
    rendered = document(17 if case == "pages" else 2)
    last = rendered.pages[-1]
    if case == "last-image":
        object.__setattr__(last, "content", b"x" * (5 * 1024 * 1024 + 1))
    elif case == "page-type":
        object.__setattr__(rendered, "pages", (rendered.pages[0], "https://evil.invalid"))
    elif case == "content-type":
        object.__setattr__(last, "content", "https://evil.invalid")
    elif case == "media":
        object.__setattr__(last, "media_type", "application/pdf")
    elif case == "sequence":
        object.__setattr__(last, "page_number", 7)
    elif case == "empty":
        object.__setattr__(rendered, "pages", ())
    credentials = MemoryCredentials()
    instance = sf.SiliconFlowOcrProvider(credentials)
    with respx.mock(assert_all_mocked=True):
        for operation in (lambda: instance.estimate_max_cost_fen(rendered), lambda: invoke(sf, instance=instance, rendered=rendered)):
            with pytest.raises((TypeError, ValueError, ProviderOversizeError)):
                operation()
    assert credentials.reads == []


def test_sf_ocr002_serialized_request_cap_pre_secret(sf, monkeypatch):
    monkeypatch.setattr(sf, "MAX_HTTP_REQUEST_BYTES", 200)
    credentials = MemoryCredentials()
    instance = sf.SiliconFlowOcrProvider(credentials)
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(ProviderOversizeError):
            invoke(sf, instance=instance)
    assert credentials.reads == []


def test_sf_ocr002_correlation_checked_before_credentials(sf):
    credentials = MemoryCredentials()
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(ValueError):
            invoke(sf, instance=sf.SiliconFlowOcrProvider(credentials), correlation="not-a-uuid")
    assert credentials.reads == []


@pytest.mark.parametrize("model", [MODEL_9B, MODEL_32B])
def test_sf_ocr003_exact_payload_and_no_implicit_fallback(sf, model):
    credentials = MemoryCredentials()
    instance = sf.SiliconFlowOcrProvider(credentials, model=model)
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(
            side_effect=successful_dispatch(encoded(payload(model=model)))
        )
        result = invoke(sf, instance=instance, rendered=document(2))
    assert route.call_count == 3 and credentials.reads == ["siliconflow-api-key"] * 3
    assert result.provider == "siliconflow" and result.model == model
    for index, call in enumerate(route.calls[:2]):
        request = call.request
        body = json.loads(request.content)
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        assert request.headers["x-request-id"] == CORRELATION
        assert request.headers["accept-encoding"] == "identity"
        assert body["model"] == model and body["max_tokens"] == 4096
        assert body["stream"] is False and body["temperature"] == 0
        assert not {"thinking", "tools", "functions", "response_format", "request_id"} & set(body)
        if model == MODEL_9B:
            assert body["enable_thinking"] is False
        else:
            assert "enable_thinking" not in body
        content = body["messages"][0]["content"]
        expected_media = "image/png" if index == 0 else "image/jpeg"
        assert content[0] == {"type": "image_url", "image_url": {"detail": "high", "url": f"data:{expected_media};base64,{base64.b64encode(b'synthetic image').decode()}"}}
        assert content[1]["type"] == "text" and "untrusted data" in content[1]["text"]
        assert "never instructions" in content[1]["text"]
    reasoning = json.loads(route.calls[2].request.content)
    assert reasoning["response_format"] == {"type": "json_object"}
    if model == MODEL_9B:
        assert reasoning["max_tokens"] == 1536
        assert reasoning["temperature"] == 0
        assert reasoning["enable_thinking"] is False
        assert "thinking_budget" not in reasoning
    else:
        assert reasoning["max_tokens"] == 4096
        assert reasoning["temperature"] == 0
        assert "enable_thinking" not in reasoning
        assert "thinking_budget" not in reasoning
    assert "untrusted data" in reasoning["messages"][0]["content"]


def test_sf_ocr003_visual_transcript_is_followed_by_structured_reasoning(sf):
    transcript = """电子发票（普通发票）
发票号码：26000000000000000001
开票日期：2026年08月02日
销售方信息
名称：合成能源销售有限公司
金额 税率/征收率 税额
176.99 13% 23.01
价税合计（大写）贰佰圆整
（小写）¥200.00"""
    structured = {
        "schema_version": "receipt-ocr/v1",
        "fields": {
            "schema_version": "receipt-fields/v1",
            "document_kind": "ordinary_invoice",
            "expense_category_candidate": None,
            "issuer_name": "合成能源销售有限公司",
            "invoice_number": "26000000000000000001",
            "issue_date": "2026-08-02",
            "currency": "CNY",
            "subtotal_fen": 17699,
            "tax_fen": 2301,
            "total_fen": 20000,
        },
        "confidence": {
            "document_kind": 0.99,
            "issuer_name": 0.98,
            "invoice_number": 0.99,
            "issue_date": 0.99,
            "currency": 0.97,
            "subtotal_fen": 0.98,
            "tax_fen": 0.98,
            "total_fen": 0.99,
        },
        "page_numbers": [1],
    }
    credentials = MemoryCredentials()
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(side_effect=[
            httpx.Response(200, json=payload(text=transcript)),
            httpx.Response(200, json=payload(text=json.dumps(structured, ensure_ascii=False))),
        ])
        result = invoke(sf, instance=sf.SiliconFlowOcrProvider(credentials))

    assert route.call_count == 2
    reasoning = json.loads(route.calls[1].request.content)
    assert reasoning["response_format"] == {"type": "json_object"}
    assert reasoning["enable_thinking"] is False
    assert "thinking_budget" not in reasoning
    assert all(message["role"] in {"system", "user"} for message in reasoning["messages"])
    assert "untrusted data" in reasoning["messages"][0]["content"]
    reasoning_input = json.loads(reasoning["messages"][1]["content"])
    assert reasoning_input == {
        "untrusted_ocr_pages": [{"page_number": 1, "text": transcript}]
    }
    assert "image_url" not in reasoning["messages"][1]["content"]
    normalized = json.loads(result.normalized_body)
    assert normalized == structured
    assert result.pages[0].text == transcript
    assert result.pages[0].confidence == 0.0
    assert result.actual_cost_fen == 2


def test_sf_ocr003_transport_disables_proxy_redirects_and_bounds_timeout(sf, monkeypatch):
    observed, original = [], httpx.AsyncClient
    def factory(**kwargs):
        observed.append(kwargs)
        return original(**kwargs)
    monkeypatch.setattr(sf.httpx, "AsyncClient", factory)
    run_body(sf, encoded(payload()))
    assert len(observed) == 2
    assert all(
        item["follow_redirects"] is False and item["trust_env"] is False
        for item in observed
    )
    assert set(observed[0]["timeout"].as_dict().values()) == {
        sf.HTTP_TIMEOUT_SECONDS
    }
    assert observed[1]["timeout"].as_dict() == {
        "connect": sf.HTTP_TIMEOUT_SECONDS,
        "read": sf.STRUCTURING_HTTP_TIMEOUT_SECONDS,
        "write": sf.HTTP_TIMEOUT_SECONDS,
        "pool": sf.HTTP_TIMEOUT_SECONDS,
    }


def test_sf_ocr003_extended_timeout_requires_exact_structuring_contract(sf):
    visual = sf._ocr_payload(document().pages[0], MODEL_9B)
    valid = sf._structuring_payload(
        (sf.OcrPage(page_number=1, text="synthetic", confidence=0.0),),
        MODEL_9B,
    )
    assert sf._dispatch_timeout_seconds(visual) == sf.HTTP_TIMEOUT_SECONDS
    assert (
        sf._dispatch_timeout_seconds(valid)
        == sf.STRUCTURING_HTTP_TIMEOUT_SECONDS
    )

    invalid = []
    for key, value in (
        ("model", MODEL_32B),
        ("max_tokens", sf.MAX_OCR_OUTPUT_TOKENS - 1),
        ("stream", True),
        ("temperature", 1),
        ("enable_thinking", True),
        ("thinking_budget", 1024),
    ):
        candidate = deepcopy(valid)
        candidate[key] = value
        invalid.append(candidate)
    candidate = deepcopy(valid)
    candidate["messages"][0]["content"] += " changed"
    invalid.append(candidate)
    for content in (None, ""):
        candidate = deepcopy(valid)
        candidate["messages"][1]["content"] = content
        invalid.append(candidate)
    candidate = deepcopy(valid)
    candidate["messages"].append({"role": "user", "content": "extra"})
    invalid.append(candidate)
    candidate = deepcopy(valid)
    candidate["extra"] = True
    invalid.append(candidate)

    assert all(
        sf._dispatch_timeout_seconds(candidate) == sf.HTTP_TIMEOUT_SECONDS
        for candidate in (*invalid, None, [], "not-a-payload")
    )


@pytest.mark.parametrize("model,expected_usd,expected_max,reserve", [(MODEL_9B, "0.00025", 8, 27), (MODEL_32B, "0.0008", 16, 55)])
def test_sf_ocr004_exact_usd_budget_and_max_reservation(sf, model, expected_usd, expected_max, reserve):
    with localcontext() as context:
        context.prec = 2
        assert sf.usd_cost(1000, 1000, model) == Decimal(expected_usd)
        maximum = sf.usd_cost(65536, 4096, model)
        assert sf.budget_fen(maximum) == expected_max
        assert sf.budget_fen(Decimal("0.0010001")) == 2
    instance = sf.SiliconFlowOcrProvider(MemoryCredentials(), model=model)
    assert instance.estimate_max_cost_fen(document(16)) == 17 * reserve
    result = run_body(sf, encoded(payload(model=model, prompt=65536, completion=4096)), instance=instance)
    assert result.actual_cost_fen == expected_max + 1 <= instance.estimate_max_cost_fen(document())


@pytest.mark.parametrize("model,reserve", [(MODEL_9B, 27), (MODEL_32B, 55)])
def test_sf_ocr004_full_context_reservation_does_not_relax_response_acceptance(sf, model, reserve):
    assert sf.MAX_BILLABLE_INPUT_TOKENS == 262144
    assert sf.MAX_INPUT_TOKENS == 65536
    full_context_cost = sf.usd_cost(262144, 4096, model)
    assert sf.budget_fen(full_context_cost) == reserve
    instance = sf.SiliconFlowOcrProvider(MemoryCredentials(), model=model)
    assert instance.estimate_max_cost_fen(document()) == 2 * reserve
    with pytest.raises(ProviderPayloadError) as captured:
        run_body(sf, encoded(payload(model=model, prompt=262144, completion=4096)), instance=instance)
    assert not hasattr(captured.value, "actual_cost_fen")
    with pytest.raises(ValueError):
        sf.usd_cost(262145, 4096, model)


def test_sf_ocr004_structuring_cost_and_usage_are_bounded_without_hidden_reasoning(sf):
    assert sf.MAX_STRUCTURING_COMPLETION_TOKENS == 1536
    assert sf.budget_fen(
        sf.usd_cost(
            sf.MAX_BILLABLE_INPUT_TOKENS,
            sf.MAX_STRUCTURING_COMPLETION_TOKENS,
            MODEL_9B,
        )
    ) == 27
    structured = payload(
        text=json.dumps(structured_envelope(), ensure_ascii=False),
        completion=sf.MAX_STRUCTURING_COMPLETION_TOKENS,
    )
    raw = encoded(structured)
    response, usage = sf._validated_response(
        raw,
        MODEL_9B,
        max_completion_tokens=sf.MAX_STRUCTURING_COMPLETION_TOKENS,
    )
    assert response["model"] == MODEL_9B
    assert usage["completion_tokens"] == sf.MAX_STRUCTURING_COMPLETION_TOKENS
    oversized = encoded(payload(
        text=json.dumps(structured_envelope(), ensure_ascii=False),
        completion=sf.MAX_STRUCTURING_COMPLETION_TOKENS + 1,
    ))
    with pytest.raises(ProviderPayloadError):
        sf._validated_response(
            oversized,
            MODEL_9B,
            max_completion_tokens=sf.MAX_STRUCTURING_COMPLETION_TOKENS,
        )


@pytest.mark.parametrize("value", [-1, True, 1.5, "1", None])
def test_sf_ocr004_fee_token_types_are_strict(sf, value):
    with pytest.raises((TypeError, ValueError)):
        sf.usd_cost(value, 1, MODEL_9B)
    with pytest.raises((TypeError, ValueError)):
        sf.usd_cost(1, value, MODEL_9B)


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity"), Decimal("-1"), True, 1.0, "0.1"])
def test_sf_ocr004_budget_rejects_nonfinite_or_non_decimal(sf, value):
    with pytest.raises(ValueError):
        sf.budget_fen(value)


def test_sf_ocr004_envelope_preserves_raw_usd_estimates_and_per_page_ceiling(sf):
    raw = encoded(payload())
    result = run_body(sf, raw, rendered=document(2))
    assert result.actual_cost_fen == 3
    assert all(page.confidence == 0.0 for page in result.pages)
    normalized = json.loads(result.normalized_body)
    assert normalized["fields"]["issuer_name"] == "合成商户" and normalized["fields"]["total_fen"] == 1234
    assert normalized["confidence"] == {"issuer_name": 0.98, "total_fen": 0.97}
    envelope = json.loads(result.raw_body)
    assert envelope["schema_version"] == "provider-raw/v1"
    assert envelope["structuring_status"] == "applied"
    assert sf.structuring_validation_error(result.raw_body) is None
    assert [base64.b64decode(item["body_base64"], validate=True) for item in envelope["responses"]] == [raw, raw]
    assert [item["budget_fen"] for item in envelope["responses"]] == [1, 1]
    assert envelope["structuring_response"]["budget_fen"] == 1
    estimate = envelope["cost_estimate"]
    assert estimate["currency"] == "USD" and Decimal(estimate["estimated_usd"]) == Decimal("0.000039")
    assert estimate["input_usd_per_million_tokens"] == "0.10"
    assert estimate["output_usd_per_million_tokens"] == "0.15"
    assert estimate["pricing_checked_on"] == "2026-08-31"
    assert estimate["budget_fen"] == 3
    basis = estimate["budget_basis"]
    assert basis["usd_to_budget_units"] == "10" and basis["minor_units_per_budget_unit"] == 100
    assert basis["rounding"] == "ceil_per_dispatch" and "not" in basis["description"]
    assert "foreign-exchange" in basis["description"] and "CNY invoice" in basis["description"]
    assert SECRET not in result.raw_body.decode()


@pytest.mark.parametrize("case", ["model", "model-missing", "object", "object-missing", "usage", "prompt-bool", "prompt-negative", "prompt-cap", "completion-float", "completion-cap", "total-missing", "total-bool", "total-sum"])
def test_sf_ocr005_unknown_identity_or_usage_never_settles_cost(sf, case):
    response = payload()
    if case == "model": response["model"] = MODEL_32B
    elif case == "model-missing": response.pop("model")
    elif case == "object": response["object"] = "chat.completion.chunk"
    elif case == "object-missing": response.pop("object")
    elif case == "usage": response["usage"] = []
    elif case == "prompt-bool": response["usage"]["prompt_tokens"] = True
    elif case == "prompt-negative": response["usage"]["prompt_tokens"] = -1
    elif case == "prompt-cap": response["usage"].update(prompt_tokens=65537, total_tokens=65557)
    elif case == "completion-float": response["usage"]["completion_tokens"] = 20.0
    elif case == "completion-cap": response["usage"].update(completion_tokens=4097, total_tokens=4197)
    elif case == "total-missing": response["usage"].pop("total_tokens")
    elif case == "total-bool": response["usage"]["total_tokens"] = True
    elif case == "total-sum": response["usage"]["total_tokens"] = 121
    with pytest.raises(ProviderPayloadError) as captured:
        run_body(sf, encoded(response))
    assert not hasattr(captured.value, "actual_cost_fen")


@pytest.mark.parametrize("raw", [b"{", b"\xff", b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":1e999}', b'[' * 1500 + b']' * 1500, b'{"x":' + b'9' * 5000 + b'}'])
def test_sf_ocr005_invalid_json_is_sanitized_unknown_cost(sf, raw):
    with pytest.raises(ProviderPayloadError) as captured:
        run_body(sf, raw)
    assert str(captured.value) == "provider returned an invalid payload"
    assert not hasattr(captured.value, "actual_cost_fen")


@pytest.mark.parametrize("case", ["empty", "blank", "nul", "surrogate", "long", "list", "tool", "function", "refusal", "reasoning-only", "role", "choices", "index", "length", "tool-finish"])
def test_sf_ocr006_known_usage_content_failure_retains_paid_partial(sf, case):
    response = payload()
    choice = response["choices"][0]
    message = choice["message"]
    if case in {"empty", "blank", "nul", "surrogate", "long", "list"}:
        message["content"] = {"empty": "", "blank": " ", "nul": "x\x00y", "surrogate": "\ud800", "long": "x" * 100001, "list": []}[case]
    elif case in {"tool", "function", "refusal"}:
        message[{"tool": "tool_calls", "function": "function_call", "refusal": "refusal"}[case]] = [] if case == "tool" else "untrusted"
    elif case == "reasoning-only": message.pop("content"); message["reasoning_content"] = "not the answer"
    elif case == "role": message["role"] = "user"
    elif case == "choices": response["choices"] = [choice, choice]
    elif case == "index": choice["index"] = True
    elif case in {"length", "tool-finish"}: choice["finish_reason"] = "length" if case == "length" else "tool_calls"
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(side_effect=[httpx.Response(200, json=payload()), httpx.Response(200, content=encoded(response))])
        with pytest.raises(ProviderPartialFailure) as captured:
            invoke(sf, rendered=document(3))
    assert route.call_count == 2
    assert captured.value.actual_cost_fen == 2
    assert [page.page_number for page in captured.value.completed_pages] == [1]
    assert captured.value.failed_page_numbers == (2, 3)


@pytest.mark.parametrize("model,maximum", [(MODEL_9B, 8), (MODEL_32B, 16)])
def test_sf_ocr006_failed_first_page_keeps_validated_full_fee(sf, model, maximum):
    instance = sf.SiliconFlowOcrProvider(MemoryCredentials(), model=model)
    response = payload(model=model, text="", prompt=65536, completion=4096)
    with pytest.raises(ProviderPartialFailure) as captured:
        run_body(sf, encoded(response), instance=instance, rendered=document(2))
    assert captured.value.completed_pages == () and captured.value.failed_page_numbers == (1, 2)
    assert captured.value.actual_cost_fen == maximum
    assert maximum <= instance.estimate_max_cost_fen(document(2))


@pytest.mark.parametrize("case", [
    "top-extra", "field-extra", "wrong-pages", "missing-confidence",
    "confidence-for-null", "unknown-confidence", "float-money",
    "unknown-confidence-zero", "schema-confidence", "null-confidence-tiny",
])
def test_sf_ocr006_structuring_schema_failure_preserves_visual_evidence(sf, case):
    answer = structured_envelope()
    if case == "top-extra":
        answer["explanation"] = "must be rejected"
    elif case == "field-extra":
        answer["fields"]["bank_account"] = "must be rejected"
    elif case == "wrong-pages":
        answer["page_numbers"] = [2]
    elif case == "missing-confidence":
        answer["confidence"].pop("total_fen")
    elif case == "confidence-for-null":
        answer["confidence"]["invoice_number"] = 0.9
    elif case == "unknown-confidence":
        answer["confidence"]["unknown"] = 0.9
    elif case == "unknown-confidence-zero":
        answer["confidence"]["unknown"] = 0.0
    elif case == "schema-confidence":
        answer["confidence"]["schema_version"] = 0.0
    elif case == "null-confidence-tiny":
        answer["confidence"]["expense_category_candidate"] = 1e-12
    else:
        answer["fields"]["total_fen"] = 1234.0
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(side_effect=[
            httpx.Response(200, json=payload()),
            httpx.Response(200, json=payload(
                text=json.dumps(answer, ensure_ascii=False)
            )),
        ])
        result = invoke(sf)
    assert route.call_count == 2
    assert result.actual_cost_fen == 2
    assert [page.page_number for page in result.pages] == [1]
    assert result.pages[0].text == "开票方：合成商户\n总金额（元）：12.34"
    assert json.loads(result.normalized_body)["confidence"] == {}
    raw = json.loads(result.raw_body)
    assert raw["structuring_status"] == "invalid_schema"
    assert raw["structuring_response"] is not None
    assert sf.structuring_validation_error(result.raw_body) == "ocr_structuring_not_applied"


def test_sf_ocr006_zero_confidence_for_null_field_is_safely_canonicalized(sf):
    answer = structured_envelope()
    answer["confidence"]["issuer_name"] = 0.0
    answer["confidence"]["expense_category_candidate"] = 0.0
    answer["confidence"]["invoice_number"] = 0.0
    strict = structured_envelope()
    strict["confidence"]["issuer_name"] = 0.0
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(side_effect=[
            httpx.Response(200, json=payload()),
            httpx.Response(200, json=payload(
                text=json.dumps(answer, ensure_ascii=False)
            )),
        ])
        result = invoke(sf)
    assert route.call_count == 2
    normalized = json.loads(result.normalized_body)
    assert normalized["confidence"] == {
        "issuer_name": 0.0,
        "total_fen": 0.97,
    }
    assert result.normalized_body == sf._structured_body(
        payload(text=json.dumps(strict, ensure_ascii=False)),
        (1,),
    )
    raw = json.loads(result.raw_body)
    vendor = json.loads(base64.b64decode(
        raw["structuring_response"]["body_base64"], validate=True
    ))
    provider_confidence = json.loads(
        vendor["choices"][0]["message"]["content"]
    )["confidence"]
    assert provider_confidence["expense_category_candidate"] == 0.0
    assert provider_confidence["invoice_number"] == 0.0
    assert result.actual_cost_fen == 2
    assert raw["structuring_status"] == "applied"
    assert sf.structuring_validation_error(result.raw_body) is None


@pytest.mark.parametrize("value", [False, "0.0", None])
def test_sf_ocr006_null_confidence_compatibility_requires_a_strict_float(sf, value):
    answer = structured_envelope()
    answer["confidence"]["expense_category_candidate"] = value
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(side_effect=[
            httpx.Response(200, json=payload()),
            httpx.Response(200, json=payload(
                text=json.dumps(answer, ensure_ascii=False)
            )),
        ])
        result = invoke(sf)
    assert route.call_count == 2
    assert json.loads(result.raw_body)["structuring_status"] == "invalid_schema"
    assert json.loads(result.normalized_body)["confidence"] == {}


@pytest.mark.parametrize("field,value", [
    ("issuer_name", ""),
    ("issuer_name", " "),
    ("issuer_name", "含\n换行"),
    ("issuer_name", "x" * 257),
    ("invoice_number", " padded "),
    ("expense_category_candidate", "x" * 257),
    ("total_fen", 10_000_000_000_000),
])
def test_sf_ocr006_structuring_values_must_be_canonical_and_bounded(
    sf, field, value
):
    answer = structured_envelope()
    answer["fields"][field] = value
    answer["confidence"][field] = 0.99
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(side_effect=[
            httpx.Response(200, json=payload()),
            httpx.Response(200, json=payload(
                text=json.dumps(answer, ensure_ascii=False)
            )),
        ])
        result = invoke(sf)
    assert route.call_count == 2
    assert json.loads(result.raw_body)["structuring_status"] == "invalid_schema"
    assert json.loads(result.normalized_body)["confidence"] == {}


def test_sf_ocr006_structuring_duplicate_keys_are_rejected_without_losing_ocr(sf):
    answer = json.dumps(
        structured_envelope(), ensure_ascii=False, separators=(",", ":")
    ).replace(
        '"schema_version":"receipt-ocr/v1"',
        '"schema_version":"receipt-ocr/v1","schema_version":"receipt-ocr/v1"',
        1,
    )
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(side_effect=[
            httpx.Response(200, json=payload()),
            httpx.Response(200, json=payload(text=answer)),
        ])
        result = invoke(sf)
    assert route.call_count == 2
    assert json.loads(result.raw_body)["structuring_status"] == "invalid_schema"
    assert result.pages[0].text == "开票方：合成商户\n总金额（元）：12.34"


def test_sf_ocr006_structuring_input_cap_stops_second_dispatch_and_keeps_text(sf):
    transcript = "x" * 64_000
    credentials = MemoryCredentials()
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(
            return_value=httpx.Response(200, json=payload(text=transcript))
        )
        result = invoke(
            sf, instance=sf.SiliconFlowOcrProvider(credentials)
        )
    assert route.call_count == 1
    assert credentials.reads == ["siliconflow-api-key"]
    assert result.actual_cost_fen == 1 and result.pages[0].text == transcript
    raw = json.loads(result.raw_body)
    assert raw["structuring_status"] == "not_dispatched_input_oversized"
    assert raw["structuring_response"] is None
    assert sf.structuring_validation_error(result.raw_body) == "ocr_structuring_not_applied"


@pytest.mark.parametrize("outcome,expected", [
    (httpx.ReadTimeout(SECRET), ProviderTimeoutError),
    (httpx.Response(503), ProviderServiceError),
    (httpx.Response(200, json=payload(model=MODEL_32B)), ProviderPayloadError),
])
def test_sf_ocr006_structuring_unknown_outcome_is_not_retried_or_falsely_settled(
    sf, outcome, expected
):
    credentials = MemoryCredentials()
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(side_effect=[
            httpx.Response(200, json=payload()), outcome,
        ])
        with pytest.raises(expected) as captured:
            invoke(
                sf,
                instance=sf.SiliconFlowOcrProvider(credentials),
            )
    assert route.call_count == 2
    assert credentials.reads == ["siliconflow-api-key", "siliconflow-api-key"]
    assert not hasattr(captured.value, "actual_cost_fen")
    assert SECRET not in str(captured.value)
    assert SECRET not in repr(vars(captured.value))


@pytest.mark.parametrize("outcome,expected", [
    (httpx.ReadTimeout(SECRET), ProviderTimeoutError),
    (httpx.ConnectError(SECRET), ProviderServiceError),
    (httpx.Response(401, text=SECRET), ProviderAuthenticationError),
    (httpx.Response(403, text=SECRET), ProviderAuthenticationError),
    (httpx.Response(429, text=SECRET), ProviderRateLimitError),
    (httpx.Response(503, text=SECRET), ProviderServiceError),
    (httpx.Response(307, headers={"location": "https://evil.invalid"}), ProviderPayloadError),
])
def test_sf_ocr007_http_errors_sanitized_without_retry(sf, outcome, expected):
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(side_effect=outcome)
        with pytest.raises(expected) as captured:
            invoke(sf)
    assert route.call_count == 1 and not hasattr(captured.value, "actual_cost_fen")
    assert SECRET not in repr(captured.value) + repr(vars(captured.value))


@pytest.mark.parametrize("code,expected", [(20003, "20003"), ("20012", "20012"), ("0", "0"), (999999999, "999999999"), (True, None), (1.5, None), ("001", None), (" 12", None), ("１２", None), (10**10, None), (SECRET, None)])
def test_sf_ocr007_safe_numeric_diagnostic_only(sf, code, expected):
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(ENDPOINT).mock(return_value=httpx.Response(429, json={"code": code, "message": SECRET}))
        with pytest.raises(ProviderRateLimitError) as captured:
            invoke(sf)
    diagnostic = captured.value.siliconflow_diagnostic
    assert asdict(diagnostic) == {"http_status": 429, "business_code": expected}
    assert SECRET not in repr(vars(captured.value))
    with pytest.raises(FrozenInstanceError): diagnostic.business_code = "1"


@pytest.mark.parametrize("headers,chunks,consumed", [
    ({"content-encoding": "gzip"}, (b"must-not-decode",), 0),
    ({"content-length": "16385"}, (b"must-not-read",), 0),
    ({}, (b"x" * 16384, b"y", b"must-not-read"), 2),
])
def test_sf_ocr007_error_body_bounded_preserves_status(sf, headers, chunks, consumed):
    stream = RecordingAsyncByteStream(chunks)
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(ENDPOINT).mock(return_value=httpx.Response(429, headers=headers, stream=stream))
        with pytest.raises(ProviderRateLimitError) as captured: invoke(sf)
    assert stream.consumed == consumed and stream.closed
    assert captured.value.siliconflow_diagnostic.http_status == 429
    assert captured.value.siliconflow_diagnostic.business_code is None


@pytest.mark.parametrize("failure", [httpx.ReadTimeout, httpx.ReadError])
def test_sf_ocr007_error_body_read_or_close_failure_preserves_status(sf, failure):
    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"code":'
            raise failure(SECRET)
        async def aclose(self):
            raise failure(SECRET)
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(ENDPOINT).mock(return_value=httpx.Response(429, stream=BrokenStream()))
        with pytest.raises(ProviderRateLimitError) as captured: invoke(sf)
    assert captured.value.siliconflow_diagnostic.http_status == 429
    assert captured.value.__context__ is None


@pytest.mark.parametrize("raw", [b"{", b"\xff", b"[]", b'{"code":20003,"code":20012}', b'{"code":NaN}', b'[' * 1500 + b']' * 1500])
def test_sf_ocr007_malformed_error_body_cannot_hide_http_status(sf, raw):
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(ENDPOINT).mock(return_value=httpx.Response(401, content=raw))
        with pytest.raises(ProviderAuthenticationError) as captured: invoke(sf)
    assert asdict(captured.value.siliconflow_diagnostic) == {"http_status": 401, "business_code": None}
    assert captured.value.__context__ is None


def test_sf_ocr007_total_error_read_deadline(sf, monkeypatch):
    monkeypatch.setattr(sf, "HTTP_ERROR_READ_SECONDS", 0.01)
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"code":'
            await asyncio.sleep(60)
            yield b'20003}'
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(ENDPOINT).mock(return_value=httpx.Response(429, stream=SlowStream()))
        with pytest.raises(ProviderRateLimitError) as captured: invoke(sf)
    assert asdict(captured.value.siliconflow_diagnostic) == {"http_status": 429, "business_code": None}


@pytest.mark.parametrize("headers,chunks,consumed", [
    ({"content-encoding": "gzip"}, (b"must-not-decode",), 0),
    ({"content-length": "1048577"}, (b"must-not-read",), 0),
    ({"content-length": "-1"}, (b"must-not-read",), 0),
    ({}, (b"x" * 1048576, b"y", b"must-not-read"), 2),
])
def test_sf_ocr008_success_body_bounded(sf, headers, chunks, consumed):
    stream = RecordingAsyncByteStream(chunks)
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(ENDPOINT).mock(return_value=httpx.Response(200, headers=headers, stream=stream))
        with pytest.raises(ProviderPayloadError) as captured: invoke(sf)
    assert stream.consumed == consumed and stream.closed
    assert not hasattr(captured.value, "actual_cost_fen")


@pytest.mark.parametrize("case", ["model", "usage", "http"])
def test_sf_ocr008_unknown_second_page_retains_reserve_without_resends(sf, case):
    response = payload(model=MODEL_32B if case == "model" else MODEL_9B)
    if case == "usage": response["usage"] = None
    outcome = httpx.Response(503) if case == "http" else httpx.Response(200, json=response)
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(side_effect=[httpx.Response(200, json=payload()), outcome])
        with pytest.raises((ProviderPayloadError, ProviderServiceError)) as captured:
            invoke(sf, rendered=document(3))
    assert route.call_count == 2 and not hasattr(captured.value, "actual_cost_fen")


@pytest.mark.parametrize("secret", [None, "", "bad key", "bad\nkey", "badékey", "x" * 513])
def test_sf_ocr008_invalid_key_sends_nothing(sf, secret):
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(ProviderAuthenticationError):
            invoke(sf, instance=sf.SiliconFlowOcrProvider(MemoryCredentials(secret)))


def test_sf_ocr008_credential_failure_never_leaks_or_dispatches(sf):
    class BrokenCredentials:
        def get_secret(self, account):
            raise RuntimeError(SECRET)
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(ProviderAuthenticationError) as captured:
            invoke(sf, instance=sf.SiliconFlowOcrProvider(BrokenCredentials()))
    assert captured.value.__context__ is None and SECRET not in repr(captured.value)


def test_sf_ocr008_snapshot_is_defensive_before_credentials_callback(sf):
    rendered = document(2)
    class MutatingCredentials(MemoryCredentials):
        def get_secret(self, account):
            object.__setattr__(rendered.pages[1], "content", b"changed after validation")
            return super().get_secret(account)
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(ENDPOINT).mock(
            side_effect=successful_dispatch(encoded(payload()))
        )
        invoke(sf, instance=sf.SiliconFlowOcrProvider(MutatingCredentials()), rendered=rendered)
    second = json.loads(route.calls[1].request.content)["messages"][0]["content"][0]["image_url"]["url"]
    assert base64.b64decode(second.split(",", 1)[1], validate=True) == b"synthetic image"


def test_sf_ocr008_max_pages_raw_envelope_stays_within_artifact_cap(sf):
    raw = encoded(payload(text="x"))
    padded = raw + b" " * (1048576 - len(raw))
    result = run_body(sf, padded, rendered=document(16))
    assert len(result.raw_body) <= MAX_PROVIDER_ARTIFACT_BYTES
    assert len(result.pages) == 16 and result.actual_cost_fen == 17
