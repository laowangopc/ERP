import asyncio
from datetime import datetime
import hashlib
import re
import uuid

import httpx
import pytest
import respx
import finance_receipts.providers.profile as profile_module

from finance_receipts.providers.base import DocumentKind, RenderedDocument, RenderedPage
from finance_receipts.providers.deepseek_classifier import DeepSeekClassifier
from finance_receipts.providers.profile import (
    DEEPSEEK_PROFILE,
    QWEN_PROFILE,
    ProviderProfileDrift,
)
from finance_receipts.providers.qwen_ocr import QwenOcrProvider
from official_pages import (
    DEEPSEEK_OFFICIAL_PAGES,
    EXTRACTION_NOTE,
    EXTRACTION_VERSION,
    EXPECTED_DERIVED_FRAGMENTS,
    OFFICIAL_CAPTURE_METADATA,
    QWEN_OFFICIAL_PAGES,
    SANITIZED_OFFICIAL_CAPTURES,
    remove_row,
)
from test_deepseek_classifier import response_body as deepseek_response
from test_qwen_ocr import response_body as qwen_response


CORRELATION_ID = str(uuid.UUID(int=100))


class MemoryCredentials:
    def __init__(self) -> None:
        self.reads: list[str] = []

    def get_secret(self, account: str) -> str:
        self.reads.append(account)
        return "sk-synthetic-profile"


def _qwen_document() -> RenderedDocument:
    return RenderedDocument(
        sample_id="s01",
        pages=(RenderedPage(page_number=1, media_type="image/png", content=b"x"),),
    )


def _mutate(pages: tuple[str, ...], index: int, page: str) -> tuple[str, ...]:
    return pages[:index] + (page,) + pages[index + 1 :]


def _replace_once(page: str, current: str, replacement: str) -> str:
    assert page.count(current) == 1
    return page.replace(current, replacement, 1)


def test_official_fragments_have_verifiable_capture_and_integrity_provenance() -> None:
    extractor = getattr(profile_module, "extract_official_fragment", None)
    assert callable(extractor), "versioned offline extractor is missing"
    pages = SANITIZED_OFFICIAL_CAPTURES
    sources = QWEN_PROFILE.official_sources + DEEPSEEK_PROFILE.official_sources
    assert len(OFFICIAL_CAPTURE_METADATA) == len(pages) == 6
    for page, source, expected_fragment, metadata in zip(
        pages,
        sources,
        EXPECTED_DERIVED_FRAGMENTS,
        OFFICIAL_CAPTURE_METADATA,
        strict=True,
    ):
        captured_source, captured_at, raw_sha256, capture_sha256, fragment_sha256, note, version = metadata
        assert captured_source == source
        assert datetime.fromisoformat(captured_at.replace("Z", "+00:00")).tzinfo is not None
        assert re.fullmatch(r"[0-9a-f]{64}", raw_sha256)
        assert hashlib.sha256(page.encode("utf-8")).hexdigest() == capture_sha256
        fragment = extractor(source, page.encode("utf-8"))
        assert fragment == expected_fragment
        assert hashlib.sha256(fragment).hexdigest() == fragment_sha256
        assert note == EXTRACTION_NOTE
        assert version == EXTRACTION_VERSION


def test_official_capture_or_derived_fragment_tamper_breaks_provenance_chain() -> None:
    extractor = getattr(profile_module, "extract_official_fragment", None)
    assert callable(extractor), "versioned offline extractor is missing"
    source = QWEN_PROFILE.official_sources[0]
    capture = SANITIZED_OFFICIAL_CAPTURES[0]
    metadata = OFFICIAL_CAPTURE_METADATA[0]
    tampered_capture = capture.replace("49152", "49151", 1)
    assert hashlib.sha256(tampered_capture.encode()).hexdigest() != metadata[3]
    with pytest.raises(ProviderProfileDrift):
        extractor(source, tampered_capture.encode())
    tampered_fragment = EXPECTED_DERIVED_FRAGMENTS[0] + b"|tampered=true"
    assert hashlib.sha256(tampered_fragment).hexdigest() != metadata[4]


QWEN_CONFLICTS = (
    _mutate(
        QWEN_OFFICIAL_PAGES,
        0,
        _replace_once(
            QWEN_OFFICIAL_PAGES[0],
            "<h1>qwen3.5-ocr</h1>",
            "<h1>qwen3.5-ocr</h1><h1>qwen-vl-ocr</h1>",
        ),
    ),
    _mutate(
        QWEN_OFFICIAL_PAGES,
        1,
        _replace_once(
            QWEN_OFFICIAL_PAGES[1],
            "从 https://dashscope.aliyuncs.com 迁移至",
            "从 https://second.invalid 迁移至",
        ),
    ),
    _mutate(
        QWEN_OFFICIAL_PAGES,
        1,
        _replace_once(
            QWEN_OFFICIAL_PAGES[1],
            "qwen3.5-ocr ：默认值与最大值为 32768",
            "qwen3.6-ocr ：默认值与最大值为 32768",
        ),
    ),
    _mutate(
        QWEN_OFFICIAL_PAGES,
        1,
        _replace_once(QWEN_OFFICIAL_PAGES[1], "默认值：8388608", "默认值：4194304"),
    ),
    _mutate(
        QWEN_OFFICIAL_PAGES,
        1,
        _replace_once(
            QWEN_OFFICIAL_PAGES[1],
            "object string 始终为 chat.completion",
            "object string 始终为 text.completion",
        ),
    ),
    _mutate(
        QWEN_OFFICIAL_PAGES,
        0,
        remove_row(QWEN_OFFICIAL_PAGES[0], "最大输入长度"),
    ),
)


DEEPSEEK_CONFLICTS = (
    _mutate(
        DEEPSEEK_OFFICIAL_PAGES,
        0,
        _replace_once(
            DEEPSEEK_OFFICIAL_PAGES[0],
            "deepseek-v4-flash-vision-exp</th>",
            "deepseek-v4-flash-vision-exp</th><th>deepseek-v3.2</th>",
        ),
    ),
    _mutate(
        DEEPSEEK_OFFICIAL_PAGES,
        1,
        _replace_once(
            DEEPSEEK_OFFICIAL_PAGES[1],
            "<pre>POST /chat/completions</pre>",
            "<pre>POST /chat/completions</pre><pre>POST /other</pre>",
        ),
    ),
    _mutate(
        DEEPSEEK_OFFICIAL_PAGES,
        1,
        _replace_once(
            DEEPSEEK_OFFICIAL_PAGES[1],
            "deepseek-v4-flash-vision-exp ]",
            "deepseek-v4-flash-vision-exp , deepseek-v3.2 ]",
        ),
    ),
    _mutate(
        DEEPSEEK_OFFICIAL_PAGES,
        1,
        _replace_once(
            DEEPSEEK_OFFICIAL_PAGES[1],
            "Possible values: [ text , json_object ]",
            "Possible values: [ text , json_object , xml ]",
        ),
    ),
    _mutate(
        DEEPSEEK_OFFICIAL_PAGES,
        2,
        _replace_once(
            DEEPSEEK_OFFICIAL_PAGES[2],
            '"type":"json_object"',
            '"type":"xml"',
        ),
    ),
    _mutate(
        DEEPSEEK_OFFICIAL_PAGES,
        0,
        remove_row(DEEPSEEK_OFFICIAL_PAGES[0], "输出长度"),
    ),
)


def _record_api():
    parser = getattr(profile_module, "parse_official_record", None)
    serializer = getattr(profile_module, "serialize_official_record", None)
    assert callable(parser), "typed official-record parser is missing"
    assert callable(serializer), "typed official-record serializer is missing"
    return parser, serializer


def test_qwen_selected_region_conflict_is_exposed_while_navigation_is_ignored() -> None:
    parser, serializer = _record_api()
    source = QWEN_PROFILE.official_sources[0]
    capture = _replace_once(
        QWEN_OFFICIAL_PAGES[0],
        '<section id="华北2-北京"><h4>华北<span> 2</span>（北京）</h4>',
        '<section id="华东2-上海"><h4>华东<span> 2</span>（上海）</h4>',
    )
    record = parser(source, capture.encode("utf-8"))
    fragment = serializer(record)

    assert record.region == "cn-shanghai"
    assert b'"region":"cn-shanghai"' in fragment
    assert b'"region":"cn-beijing"' not in fragment
    with pytest.raises(ProviderProfileDrift):
        profile_module.extract_official_fragment(source, capture.encode("utf-8"))


def test_qwen_selected_price_units_are_typed_and_canonically_serialized() -> None:
    parser, serializer = _record_api()
    source = QWEN_PROFILE.official_sources[0]

    record = parser(source, QWEN_OFFICIAL_PAGES[0].encode("utf-8"))
    fragment = serializer(record)

    assert getattr(record, "input_price_unit", None) == "CNY per 1,000,000 tokens"
    assert getattr(record, "output_price_unit", None) == "CNY per 1,000,000 tokens"
    assert fragment.count(b'"CNY per 1,000,000 tokens"') == 2


@pytest.mark.parametrize(
    "capture",
    [
        _replace_once(
            QWEN_OFFICIAL_PAGES[0],
            "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>",
            "<tr><td>输入</td><td>0.5</td><td>每千 tokens</td></tr>",
        ),
        _replace_once(
            QWEN_OFFICIAL_PAGES[0],
            "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>",
            "<tr><td>输入</td><td>0.5</td><td>每次请求</td></tr>",
        ),
        _replace_once(
            QWEN_OFFICIAL_PAGES[0],
            "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>",
            "<tr><td>输入</td><td>0.5</td><td></td></tr>",
        ),
        _replace_once(
            QWEN_OFFICIAL_PAGES[0],
            "<tr><td>输出</td><td>2</td><td>每百万 tokens</td></tr>",
            "<tr><td>输出</td><td>2</td><td>每千 tokens</td></tr>",
        ),
        _replace_once(
            QWEN_OFFICIAL_PAGES[0],
            "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>",
            "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>"
            "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>",
        ),
        _replace_once(
            QWEN_OFFICIAL_PAGES[0],
            "<tr><td>输出</td><td>2</td><td>每百万 tokens</td></tr>",
            "<tr><td>输出</td><td>2</td><td>每百万 tokens</td></tr>"
            "<tr><td>批量</td><td>0.1</td><td>每百万 tokens</td></tr>",
        ),
    ],
    ids=["per-thousand", "per-request", "blank", "mismatched", "duplicate", "extra-row"],
)
def test_qwen_selected_price_unit_or_cardinality_drift_is_rejected(capture: str) -> None:
    parser, _ = _record_api()
    with pytest.raises(ProviderProfileDrift):
        parser(QWEN_PROFILE.official_sources[0], capture.encode("utf-8"))


@pytest.mark.parametrize("unit", ["每千 tokens", "每次请求", ""])
def test_qwen_price_unit_drift_blocks_credentials_and_provider_post(unit: str) -> None:
    page = _replace_once(
        QWEN_OFFICIAL_PAGES[0],
        "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>",
        f"<tr><td>输入</td><td>0.5</td><td>{unit}</td></tr>",
    )
    pages = _mutate(QWEN_OFFICIAL_PAGES, 0, page)
    credentials = MemoryCredentials()
    provider = QwenOcrProvider(credentials)
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        for url, body in zip(QWEN_PROFILE.official_sources, pages, strict=True):
            router.get(url).mock(return_value=httpx.Response(200, text=body))
        post = router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(200, content=qwen_response("text"))
        )
        with pytest.raises(ProviderProfileDrift):
            asyncio.run(provider.recognize(_qwen_document(), CORRELATION_ID))

    assert credentials.reads == []
    assert post.call_count == 0


@pytest.mark.parametrize(
    ("page_index", "current", "replacement", "attribute", "expected"),
    [
        (0, "<td>0.5</td>", "<td>0.4</td>", "input_price_cny_per_million", "0.4"),
        (
            1,
            "从 https://dashscope.aliyuncs.com 迁移至",
            "从 https://dashscope-alt.aliyuncs.com 迁移至",
            "endpoint",
            "https://dashscope-alt.aliyuncs.com/compatible-mode/v1/chat/completions",
        ),
        (1, "默认值：8388608", "默认值：4194304", "max_pixels", 4_194_304),
        (
            1,
            "qwen3.5-ocr ：默认值与最大值为 32768",
            "qwen3.6-ocr ：默认值与最大值为 32768",
            "selected_model",
            "qwen3.6-ocr",
        ),
    ],
)
def test_qwen_typed_record_and_fragment_expose_altered_selected_fields(
    page_index: int,
    current: str,
    replacement: str,
    attribute: str,
    expected: object,
) -> None:
    parser, serializer = _record_api()
    source = QWEN_PROFILE.official_sources[page_index]
    capture = _replace_once(QWEN_OFFICIAL_PAGES[page_index], current, replacement)
    record = parser(source, capture.encode("utf-8"))

    assert getattr(record, attribute) == expected
    assert str(expected).encode() in serializer(record)
    with pytest.raises(ProviderProfileDrift):
        profile_module.extract_official_fragment(source, capture.encode("utf-8"))


@pytest.mark.parametrize(
    ("page_index", "current", "replacement", "attribute", "expected"),
    [
        (
            1,
            "deepseek-v4-flash-vision-exp ]",
            "deepseek-v4-flash-vision-exp , deepseek-v3.2 ]",
            "models",
            "deepseek-v3.2",
        ),
        (
            1,
            "Possible values: [ text , json_object ]",
            "Possible values: [ text , json_object , xml ]",
            "response_formats",
            "xml",
        ),
        (
            1,
            "Possible values: [ enabled , disabled ]",
            "Possible values: [ enabled , auto ]",
            "thinking_modes",
            "auto",
        ),
        (0, "最大 384K", "最大 512K", "max_output_length", "512K"),
    ],
)
def test_deepseek_selected_spec_conflict_is_exposed_not_hidden_by_prose(
    page_index: int,
    current: str,
    replacement: str,
    attribute: str,
    expected: str,
) -> None:
    parser, serializer = _record_api()
    source = DEEPSEEK_PROFILE.official_sources[page_index]
    capture = _replace_once(DEEPSEEK_OFFICIAL_PAGES[page_index], current, replacement)
    record = parser(source, capture.encode("utf-8"))

    assert expected in getattr(record, attribute)
    assert expected.encode() in serializer(record)
    with pytest.raises(ProviderProfileDrift):
        profile_module.extract_official_fragment(source, capture.encode("utf-8"))


def test_deepseek_thinking_default_is_extracted_before_profile_validation() -> None:
    parser, serializer = _record_api()
    source = DEEPSEEK_PROFILE.official_sources[3]
    capture = _replace_once(
        DEEPSEEK_OFFICIAL_PAGES[3],
        "思考模式默认打开",
        "思考模式默认关闭",
    )

    record = parser(source, capture.encode("utf-8"))

    assert record.default == "disabled"
    assert b'"default":"disabled"' in serializer(record)
    with pytest.raises(ProviderProfileDrift):
        profile_module.extract_official_fragment(source, capture.encode("utf-8"))


def test_deepseek_model_record_uses_request_schema_not_expected_unrelated_prose() -> None:
    parser, serializer = _record_api()
    source = DEEPSEEK_PROFILE.official_sources[1]
    expected = (
        "<p>Possible values: [ deepseek-v4-flash , deepseek-v4-pro , "
        "deepseek-v4-flash-vision-exp ]</p>"
    )
    changed = (
        "<p>Possible values: [ deepseek-v4-pro , deepseek-v4-flash-vision-exp ]</p>"
    )
    capture = _replace_once(DEEPSEEK_OFFICIAL_PAGES[1], expected, changed)
    capture = capture.replace("<h1>Chat Completions API</h1>", f"<h1>Chat Completions API</h1><aside>{expected}</aside>")

    record = parser(source, capture.encode("utf-8"))

    assert record.models == ("deepseek-v4-pro", "deepseek-v4-flash-vision-exp")
    assert b'"models":["deepseek-v4-pro","deepseek-v4-flash-vision-exp"]' in serializer(record)
    with pytest.raises(ProviderProfileDrift):
        profile_module.extract_official_fragment(source, capture.encode("utf-8"))


@pytest.mark.parametrize(
    "capture",
    [
        _replace_once(
            DEEPSEEK_OFFICIAL_PAGES[1],
            '<strong class="openapi-schema__property">model</strong>',
            '<strong class="openapi-schema__property">model</strong>'
            '<strong class="openapi-schema__property">model</strong>',
        ),
        _replace_once(
            DEEPSEEK_OFFICIAL_PAGES[1],
            '<section id="request-schema">',
            '<section id="request-schema"></section><section id="request-schema">',
        ),
        _replace_once(
            DEEPSEEK_OFFICIAL_PAGES[1],
            (
                '<section id="request-schema">\n'
                '        <strong class="openapi-schema__property">model</strong>'
                "<p>Possible values: [ deepseek-v4-flash , "
                "deepseek-v4-pro , deepseek-v4-flash-vision-exp ]</p>"
            ),
            (
                '<aside><strong class="openapi-schema__property">model</strong>'
                "<p>Possible values: [ deepseek-v4-flash , "
                "deepseek-v4-pro , deepseek-v4-flash-vision-exp ]</p></aside>"
                '\n      <section id="request-schema">'
            ),
        ),
    ],
    ids=["duplicate-model-label", "duplicate-request-schema", "displaced-model-field"],
)
def test_deepseek_model_field_requires_unique_request_schema_binding(capture: str) -> None:
    parser, _ = _record_api()
    with pytest.raises(ProviderProfileDrift):
        parser(DEEPSEEK_PROFILE.official_sources[1], capture.encode("utf-8"))


def test_deepseek_request_aside_cannot_impersonate_drifted_formal_property_before_credentials_or_post() -> None:
    expected_field = (
        '<strong class="openapi-schema__property">model</strong>'
        "<p>Possible values: [ deepseek-v4-flash , deepseek-v4-pro , "
        "deepseek-v4-flash-vision-exp ]</p>"
    )
    drifted_field = (
        '<strong class="openapi-schema__property">engine</strong>'
        "<p>Possible values: [ deepseek-v5-preview ]</p>"
    )
    unrelated_aside = (
        "<aside><p>model</p>"
        "<p>Possible values: [ deepseek-v4-flash , deepseek-v4-pro , "
        "deepseek-v4-flash-vision-exp ]</p></aside>"
    )
    page = _replace_once(
        DEEPSEEK_OFFICIAL_PAGES[1],
        expected_field,
        drifted_field + unrelated_aside,
    )
    pages = _mutate(DEEPSEEK_OFFICIAL_PAGES, 1, page)
    credentials = MemoryCredentials()
    provider = DeepSeekClassifier(credentials)
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        for url, body in zip(DEEPSEEK_PROFILE.official_sources, pages, strict=True):
            router.get(url).mock(return_value=httpx.Response(200, text=body))
        post = router.post(DEEPSEEK_PROFILE.endpoint).mock(
            return_value=httpx.Response(
                200,
                content=deepseek_response('{"document_kind":"other","confidence":0.5}'),
            )
        )
        with pytest.raises(ProviderProfileDrift):
            asyncio.run(provider.classify("text", (DocumentKind.OTHER,), CORRELATION_ID))

    assert credentials.reads == []
    assert post.call_count == 0


@pytest.mark.parametrize(
    ("source", "capture"),
    [
        (
            QWEN_PROFILE.official_sources[0],
            QWEN_OFFICIAL_PAGES[0].replace(
                "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>",
                "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>"
                "<tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>",
            ),
        ),
        (
            DEEPSEEK_PROFILE.official_sources[1],
            DEEPSEEK_OFFICIAL_PAGES[1].replace(
                "<p>response_format</p>",
                "<p>response_format</p><p>response_format</p>",
            ),
        ),
    ],
)
def test_duplicate_selected_structures_fail_typed_record_cardinality(
    source: str,
    capture: str,
) -> None:
    parser, _ = _record_api()
    with pytest.raises(ProviderProfileDrift):
        parser(source, capture.encode("utf-8"))


@pytest.mark.parametrize("pages", QWEN_CONFLICTS)
def test_qwen_structured_profile_ambiguity_blocks_credentials_and_provider_post(
    pages: tuple[str, ...],
) -> None:
    credentials = MemoryCredentials()
    provider = QwenOcrProvider(credentials)
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        for url, body in zip(QWEN_PROFILE.official_sources, pages, strict=True):
            router.get(url).mock(return_value=httpx.Response(200, text=body))
        post = router.post(QWEN_PROFILE.endpoint).mock(
            return_value=httpx.Response(200, content=qwen_response("text"))
        )
        with pytest.raises(ProviderProfileDrift):
            asyncio.run(provider.recognize(_qwen_document(), CORRELATION_ID))

    assert credentials.reads == []
    assert post.call_count == 0


@pytest.mark.parametrize("pages", DEEPSEEK_CONFLICTS)
def test_deepseek_structured_profile_ambiguity_blocks_credentials_and_provider_post(
    pages: tuple[str, ...],
) -> None:
    credentials = MemoryCredentials()
    provider = DeepSeekClassifier(credentials)
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        for url, body in zip(DEEPSEEK_PROFILE.official_sources, pages, strict=True):
            router.get(url).mock(return_value=httpx.Response(200, text=body))
        post = router.post(DEEPSEEK_PROFILE.endpoint).mock(
            return_value=httpx.Response(
                200,
                content=deepseek_response('{"document_kind":"other","confidence":0.5}'),
            )
        )
        with pytest.raises(ProviderProfileDrift):
            asyncio.run(
                provider.classify(
                    "text",
                    (DocumentKind.OTHER,),
                    CORRELATION_ID,
                )
            )

    assert credentials.reads == []
    assert post.call_count == 0


@pytest.mark.parametrize(
    ("profile", "pages"),
    [(QWEN_PROFILE, QWEN_OFFICIAL_PAGES), (DEEPSEEK_PROFILE, DEEPSEEK_OFFICIAL_PAGES)],
)
def test_structured_profile_allows_repeated_navigation_text_only(
    profile,
    pages: tuple[str, ...],
) -> None:
    from finance_receipts.providers.profile import CurrentOfficialProfileVerifier

    pages = tuple(
        page.replace("<body>", "<body><nav>model API pricing model API pricing</nav>", 1)
        for page in pages
    )
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        for url, body in zip(profile.official_sources, pages, strict=True):
            router.get(url).mock(return_value=httpx.Response(200, text=body))
        asyncio.run(CurrentOfficialProfileVerifier().verify(profile))
