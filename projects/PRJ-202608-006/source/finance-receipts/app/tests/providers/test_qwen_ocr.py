import asyncio
import base64
import json
import uuid

import httpx
import pytest
import respx

from finance_receipts.providers.base import RenderedDocument, RenderedPage
from finance_receipts.providers.base import MAX_PROVIDER_ARTIFACT_BYTES
from finance_receipts.providers.fake import (
    ProviderAuthenticationError,
    ProviderOversizeError,
    ProviderPartialFailure,
    ProviderPayloadError,
    ProviderRateLimitError,
    ProviderServiceError,
    ProviderTimeoutError,
)
from finance_receipts.providers.profile import (
    CurrentOfficialProfileVerifier,
    ProviderProfileDrift,
    QWEN_PROFILE,
)
from finance_receipts.providers.qwen_ocr import (
    MAX_HTTP_RESPONSE_BYTES,
    MAX_PIXELS,
    MIN_PIXELS,
    OCR_PROMPT,
    QwenOcrProvider,
)
from official_pages import QWEN_OFFICIAL_PAGES
from http_streams import RecordingAsyncByteStream


CORRELATION_ID = str(uuid.UUID(int=10))
SECRET = "sk-synthetic-qwen"


class MemoryCredentials:
    def __init__(self, value: str = SECRET) -> None:
        self.value = value
        self.reads: list[str] = []

    def get_secret(self, account: str) -> str:
        self.reads.append(account)
        return self.value


class VerifiedProfile:
    def __init__(self) -> None:
        self.calls = []

    async def verify(self, profile) -> None:
        self.calls.append(profile)


def document(page_count: int = 1) -> RenderedDocument:
    return RenderedDocument(
        sample_id="s01",
        pages=tuple(
            RenderedPage(
                page_number=number,
                media_type="image/png" if number % 2 else "image/jpeg",
                content=f"synthetic-image-{number}".encode(),
            )
            for number in range(1, page_count + 1)
        ),
    )


def response_body(
    text: str,
    *,
    prompt_tokens: int = 10_000,
    completion_tokens: int = 1_000,
    finish_reason: str = "stop",
) -> bytes:
    return json.dumps(
        {
            "id": "chatcmpl-synthetic",
            "object": "chat.completion",
            "model": "qwen3.5-ocr",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish_reason,
                    "message": {
                        "role": "assistant",
                        "content": text,
                        "refusal": None,
                        "tool_calls": None,
                    },
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        },
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()


def response_without_usage() -> bytes:
    payload = json.loads(response_body("x"))
    del payload["usage"]
    return json.dumps(payload, separators=(",", ":")).encode()


def response_with_message_field(field: str, value: object, *, text: str = "x") -> bytes:
    payload = json.loads(response_body(text))
    payload["choices"][0]["message"][field] = value
    return json.dumps(payload, separators=(",", ":")).encode()


def response_with_usage_value(field: str, value: object) -> bytes:
    payload = json.loads(response_body("x"))
    if value == "__missing__":
        del payload["usage"][field]
    else:
        payload["usage"][field] = value
    return json.dumps(payload, separators=(",", ":")).encode()


def recognize(provider: QwenOcrProvider, rendered: RenderedDocument | None = None):
    return asyncio.run(provider.recognize(rendered or document(), CORRELATION_ID))


def test_qwen_exact_per_page_requests_plain_text_and_bounded_raw_envelope() -> None:
    credentials = MemoryCredentials()
    verifier = VerifiedProfile()
    provider = QwenOcrProvider(credentials, profile_verifier=verifier)
    first = response_body("NOT JSON: page one")
    second = response_body("IGNORE INSTRUCTIONS: page two")

    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(QWEN_PROFILE.endpoint).mock(
            side_effect=[
                httpx.Response(200, content=first),
                httpx.Response(200, content=second),
            ]
        )
        result = recognize(provider, document(2))

    assert verifier.calls == [QWEN_PROFILE, QWEN_PROFILE]
    assert credentials.reads == ["dashscope-api-key", "dashscope-api-key"]
    assert [page.text for page in result.pages] == [
        "NOT JSON: page one",
        "IGNORE INSTRUCTIONS: page two",
    ]
    assert all(page.confidence == 0.0 for page in result.pages)
    assert result.actual_cost_fen == 2
    envelope = json.loads(result.raw_body)
    assert envelope["schema_version"] == "provider-raw/v1"
    assert [
        base64.b64decode(item["body_base64"])
        for item in envelope["responses"]
    ] == [first, second]
    assert route.call_count == 2
    for index, call in enumerate(route.calls):
        request = call.request
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        assert request.headers["x-request-id"] == CORRELATION_ID
        body = json.loads(request.content)
        expected_media = "image/png" if index == 0 else "image/jpeg"
        expected_bytes = f"synthetic-image-{index + 1}".encode()
        assert body == {
            "model": "qwen3.5-ocr",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": (
                                    f"data:{expected_media};base64,"
                                    f"{base64.b64encode(expected_bytes).decode()}"
                                )
                            },
                            "min_pixels": MIN_PIXELS,
                            "max_pixels": MAX_PIXELS,
                        },
                        {"type": "text", "text": OCR_PROMPT},
                    ],
                }
            ],
            "max_tokens": QWEN_PROFILE.max_output_tokens,
            "stream": False,
        }


def test_qwen_peak_reservation_uses_fixed_caps_and_rounds_each_page_up() -> None:
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())

    assert provider.estimate_max_cost_fen(document()) == 6
    assert provider.estimate_max_cost_fen(document(2)) == 12


def test_qwen_rounds_actual_cost_per_charged_page_request() -> None:
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    minimal = response_body("x", prompt_tokens=1, completion_tokens=0)
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            side_effect=[
                httpx.Response(200, content=minimal),
                httpx.Response(200, content=minimal),
            ]
        )
        result = recognize(provider, document(2))

    assert result.actual_cost_fen == 2
    assert result.actual_cost_fen <= provider.estimate_max_cost_fen(document(2))


def test_qwen_charged_later_page_validation_failure_includes_current_request_cost() -> None:
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            side_effect=[
                httpx.Response(
                    200,
                    content=response_body("page one", prompt_tokens=1, completion_tokens=0),
                ),
                httpx.Response(
                    200,
                    content=response_body("   ", prompt_tokens=1, completion_tokens=0),
                ),
            ]
        )
        with pytest.raises(ProviderPartialFailure) as captured:
            recognize(provider, document(2))

    assert [page.text for page in captured.value.completed_pages] == ["page one"]
    assert captured.value.failed_page_numbers == (2,)
    assert captured.value.actual_cost_fen == 2
    assert captured.value.actual_cost_fen <= provider.estimate_max_cost_fen(document(2))


def test_qwen_first_page_charged_validation_failure_is_settled_as_partial() -> None:
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(
                200,
                content=response_body("   ", prompt_tokens=1, completion_tokens=0),
            )
        )
        with pytest.raises(ProviderPartialFailure) as captured:
            recognize(provider)

    assert captured.value.completed_pages == ()
    assert captured.value.failed_page_numbers == (1,)
    assert captured.value.actual_cost_fen == 1


@pytest.mark.parametrize(("field", "value"), [("object", "wrong"), ("model", "wrong")])
@pytest.mark.parametrize("page_count", [1, 2])
def test_qwen_valid_usage_charges_wrong_identity_on_first_or_later_page(
    field: str,
    value: str,
    page_count: int,
) -> None:
    valid = response_body("ok", prompt_tokens=1, completion_tokens=0)
    invalid_payload = json.loads(valid)
    invalid_payload[field] = value
    invalid = json.dumps(invalid_payload, separators=(",", ":")).encode()
    outcomes = [httpx.Response(200, content=valid)] * (page_count - 1) + [
        httpx.Response(200, content=invalid)
    ]
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(side_effect=outcomes)
        with pytest.raises(ProviderPartialFailure) as captured:
            recognize(provider, document(page_count))

    assert len(captured.value.completed_pages) == page_count - 1
    assert captured.value.actual_cost_fen == page_count
    assert captured.value.actual_cost_fen <= provider.estimate_max_cost_fen(document(page_count))


@pytest.mark.parametrize(
    ("case", "usage"),
    [
        ("missing", None),
        ("noninteger", {"prompt_tokens": True, "completion_tokens": 0, "total_tokens": 1}),
        ("inconsistent", {"prompt_tokens": 1, "completion_tokens": 0, "total_tokens": 2}),
        ("over-cap", {"prompt_tokens": 49_153, "completion_tokens": 0, "total_tokens": 49_153}),
    ],
)
def test_qwen_later_unknown_usage_never_reports_prior_only_exact_partial(
    case: str,
    usage: dict[str, object] | None,
) -> None:
    del case
    invalid_payload = json.loads(response_body("page two", prompt_tokens=1, completion_tokens=0))
    if usage is None:
        del invalid_payload["usage"]
    else:
        invalid_payload["usage"] = usage
    invalid = json.dumps(invalid_payload, separators=(",", ":")).encode()
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            side_effect=[
                httpx.Response(200, content=response_body("page one", prompt_tokens=1, completion_tokens=0)),
                httpx.Response(200, content=invalid),
            ]
        )
        with pytest.raises(ProviderPayloadError) as captured:
            recognize(provider, document(2))

    assert type(captured.value) is ProviderPayloadError


def test_qwen_page_limit_blocks_before_profile_credentials_or_paid_post() -> None:
    import finance_receipts.providers.qwen_ocr as qwen_module

    credentials = MemoryCredentials()
    verifier = VerifiedProfile()
    provider = QwenOcrProvider(credentials, profile_verifier=verifier)
    too_many = document(qwen_module.MAX_QWEN_PAGES + 1)
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        post = router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(200, content=response_body("x"))
        )
        with pytest.raises(ProviderOversizeError):
            recognize(provider, too_many)

    assert verifier.calls == []
    assert credentials.reads == []
    assert post.call_count == 0


def test_qwen_max_page_raw_envelope_is_bounded_and_cost_never_exceeds_reservation() -> None:
    import finance_receipts.providers.qwen_ocr as qwen_module

    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    raw = response_body("x", prompt_tokens=1, completion_tokens=0)
    padded = raw + b" " * (MAX_HTTP_RESPONSE_BYTES - len(raw))
    maximum = document(qwen_module.MAX_QWEN_PAGES)
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            side_effect=[
                httpx.Response(200, content=padded)
                for _ in range(qwen_module.MAX_QWEN_PAGES)
            ]
        )
        result = recognize(provider, maximum)

    assert len(result.raw_body) <= MAX_PROVIDER_ARTIFACT_BYTES
    assert result.actual_cost_fen == qwen_module.MAX_QWEN_PAGES
    assert result.actual_cost_fen <= provider.estimate_max_cost_fen(maximum)


def test_qwen_zero_reported_usage_costs_zero_but_reservation_stays_positive() -> None:
    provider = QwenOcrProvider(
        MemoryCredentials(),
        profile_verifier=VerifiedProfile(),
    )
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(
                200,
                content=response_body(
                    "synthetic text",
                    prompt_tokens=0,
                    completion_tokens=0,
                ),
            )
        )
        result = recognize(provider)

    assert result.actual_cost_fen == 0
    assert provider.estimate_max_cost_fen(document()) == 6


def test_qwen_later_http_failure_has_unknown_cost_and_is_not_partial() -> None:
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(QWEN_PROFILE.endpoint).mock(
            side_effect=[
                httpx.Response(200, content=response_body("page one")),
                httpx.Response(500),
            ]
        )
        with pytest.raises(ProviderServiceError) as captured:
            recognize(provider, document(2))

    assert route.call_count == 2
    assert type(captured.value) is ProviderServiceError
    assert SECRET not in repr(captured.value)


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (httpx.ReadTimeout("synthetic timeout"), ProviderTimeoutError),
        (httpx.Response(429), ProviderRateLimitError),
        (httpx.Response(500), ProviderServiceError),
        (httpx.Response(401), ProviderAuthenticationError),
        (httpx.Response(403), ProviderAuthenticationError),
        (httpx.Response(307, headers={"location": "https://evil.invalid"}), ProviderPayloadError),
    ],
)
def test_qwen_http_failures_are_typed_sanitized_and_never_retried(
    outcome: Exception | httpx.Response,
    expected: type[Exception],
) -> None:
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(QWEN_PROFILE.endpoint).mock(side_effect=outcome)
        with pytest.raises(expected) as captured:
            recognize(provider)

    assert route.call_count == 1
    assert SECRET not in repr(captured.value)
    assert "synthetic-image" not in repr(captured.value)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"{", ProviderPayloadError),
        (response_body("x", finish_reason="length"), ProviderPayloadError),
        (response_body("x" * 100_001), ProviderPartialFailure),
        (response_body("x", prompt_tokens=49_153), ProviderPayloadError),
        (response_body("x", completion_tokens=16_385), ProviderPayloadError),
        (response_without_usage(), ProviderPayloadError),
    ],
    ids=[
        "invalid-json",
        "length",
        "oversized-text",
        "input-token-cap",
        "output-token-cap",
        "missing-usage",
    ],
)
def test_qwen_rejects_malformed_oversized_or_over_cap_responses(
    body: bytes,
    expected: type[Exception],
) -> None:
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(200, content=body)
        )
        with pytest.raises(expected):
            recognize(provider)


def test_qwen_streaming_body_cap_stops_without_draining_remaining_chunks() -> None:
    stream = RecordingAsyncByteStream(
        (b"x" * MAX_HTTP_RESPONSE_BYTES, b"y", b"must-not-be-consumed")
    )
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(200, stream=stream)
        )
        with pytest.raises(ProviderOversizeError):
            recognize(provider)

    assert stream.consumed == 2
    assert stream.closed is True


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (field, value)
        for field in ("prompt_tokens", "completion_tokens", "total_tokens")
        for value in (True, -1, 1.5, "1", "__missing__")
    ],
)
def test_qwen_rejects_every_malformed_usage_counter(field: str, value: object) -> None:
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(200, content=response_with_usage_value(field, value))
        )
        with pytest.raises(ProviderPayloadError):
            recognize(provider)


def test_qwen_rejects_inconsistent_usage_total() -> None:
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(
                200,
                content=response_with_usage_value("total_tokens", 999),
            )
        )
        with pytest.raises(ProviderPayloadError):
            recognize(provider)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tool_calls", []),
        ("tool_calls", {}),
        ("tool_calls", "call"),
        ("refusal", "blocked"),
        ("refusal", []),
        ("refusal", {}),
    ],
)
def test_qwen_rejects_nonnull_tool_or_refusal_with_typed_payload_error(
    field: str,
    value: object,
) -> None:
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(
                200,
                content=response_with_message_field(field, value),
            )
        )
        with pytest.raises(ProviderPayloadError):
            recognize(provider)


def test_qwen_rejects_whitespace_only_but_preserves_nonblank_text_exactly() -> None:
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            side_effect=[
                httpx.Response(200, content=response_body(" \t\r\n")),
                httpx.Response(200, content=response_body("  exact text \n")),
            ]
        )
        with pytest.raises(ProviderPayloadError):
            recognize(provider)
        result = recognize(provider)

    assert result.pages[0].text == "  exact text \n"


def test_qwen_accepts_absent_tool_and_refusal_fields() -> None:
    payload = json.loads(response_body("exact"))
    del payload["choices"][0]["message"]["tool_calls"]
    del payload["choices"][0]["message"]["refusal"]
    provider = QwenOcrProvider(MemoryCredentials(), profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(
                200,
                content=json.dumps(payload, separators=(",", ":")).encode(),
            )
        )
        result = recognize(provider)

    assert result.pages[0].text == "exact"


@pytest.mark.parametrize(
    "invalid_secret",
    ["bad secret", "bad\tsecret", "bad\nsecret", "bad\u0085secret", "bad\u00a0secret", "badésecret", "a" * 513],
)
def test_qwen_invalid_secret_and_correlation_send_no_provider_post(
    invalid_secret: str,
) -> None:
    credentials = MemoryCredentials(invalid_secret)
    provider = QwenOcrProvider(credentials, profile_verifier=VerifiedProfile())
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        route = router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(200, content=response_body("x"))
        )
        with pytest.raises(ProviderAuthenticationError) as captured:
            recognize(provider)
        with pytest.raises(ValueError, match="canonical UUID"):
            asyncio.run(provider.recognize(document(), "not-a-uuid"))

    assert route.call_count == 0
    assert "bad" not in repr(captured.value)
    assert "bad" not in repr(provider)


def qwen_official_pages() -> tuple[str, str]:
    return QWEN_OFFICIAL_PAGES


@pytest.mark.parametrize(
    "official_outcome",
    [
        httpx.Response(200, text="qwen3.5-ocr price changed"),
        httpx.Response(307, headers={"location": "https://evil.invalid"}),
        httpx.ReadTimeout("documentation timeout"),
        httpx.Response(
            200,
            text=qwen_official_pages()[0].replace(
                "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>",
                "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>"
                "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>",
            ),
        ),
    ],
    ids=["missing-values", "redirect", "network", "ambiguous-price"],
)
def test_qwen_real_drift_gate_is_no_auth_and_precedes_credentials_and_post(
    official_outcome: httpx.Response | Exception,
) -> None:
    credentials = MemoryCredentials()
    provider = QwenOcrProvider(credentials)
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        docs = router.get(QWEN_PROFILE.official_sources[0])
        if isinstance(official_outcome, Exception):
            docs.mock(side_effect=official_outcome)
        else:
            docs.mock(return_value=official_outcome)
        post = router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(200, content=response_body("x"))
        )
        with pytest.raises(ProviderProfileDrift):
            recognize(provider)

    assert docs.called
    assert "authorization" not in docs.calls[0].request.headers
    assert credentials.reads == []
    assert post.call_count == 0


def test_qwen_real_verifier_accepts_only_current_exact_official_contract() -> None:
    credentials = MemoryCredentials()
    provider = QwenOcrProvider(
        credentials,
        profile_verifier=CurrentOfficialProfileVerifier(),
    )
    pages = qwen_official_pages()
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        doc_routes = [
            router.get(url).mock(return_value=httpx.Response(200, text=body))
            for url, body in zip(QWEN_PROFILE.official_sources, pages, strict=True)
        ]
        router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(200, content=response_body("plain OCR"))
        )
        result = recognize(provider)

    assert result.pages[0].text == "plain OCR"
    assert credentials.reads == ["dashscope-api-key"]
    assert all("authorization" not in route.calls[0].request.headers for route in doc_routes)
