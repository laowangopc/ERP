"""Pinned provider identities and source-derived official evidence."""

from dataclasses import asdict, dataclass
from decimal import Decimal
from html import unescape
from html.parser import HTMLParser
import json
import re
from typing import Protocol, TypeAlias
from urllib.parse import urlsplit

import httpx


@dataclass(frozen=True)
class ProviderProfile:
    provider: str
    model: str
    region: str
    endpoint: str
    max_input_tokens: int
    max_output_tokens: int
    input_price_cny_per_million: Decimal
    output_price_cny_per_million: Decimal
    cache_hit_input_price_cny_per_million: Decimal | None
    official_sources: tuple[str, ...]


class ProviderProfileDrift(RuntimeError):
    def __init__(self) -> None:
        super().__init__("official provider profile verification failed")


class ProfileVerifier(Protocol):
    async def verify(self, profile: ProviderProfile) -> None: ...


QWEN_PROFILE = ProviderProfile(
    provider="qwen",
    model="qwen3.5-ocr",
    region="cn-beijing",
    endpoint="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
    max_input_tokens=49_152,
    max_output_tokens=16_384,
    input_price_cny_per_million=Decimal("0.5"),
    output_price_cny_per_million=Decimal("2"),
    cache_hit_input_price_cny_per_million=None,
    official_sources=(
        "https://help.aliyun.com/zh/model-studio/qwen3-5-ocr",
        "https://help.aliyun.com/zh/model-studio/qwen-vl-ocr-api-reference",
    ),
)
DEEPSEEK_PROFILE = ProviderProfile(
    provider="deepseek",
    model="deepseek-v4-flash",
    region="global",
    endpoint="https://api.deepseek.com/chat/completions",
    max_input_tokens=65_536,
    max_output_tokens=512,
    input_price_cny_per_million=Decimal("3.0"),
    output_price_cny_per_million=Decimal("9.0"),
    cache_hit_input_price_cny_per_million=Decimal("0.10"),
    official_sources=(
        "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/",
        "https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/",
        "https://api-docs.deepseek.com/zh-cn/guides/json_mode/",
        "https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/",
    ),
)


MAX_OFFICIAL_PAGE_BYTES = 2 * 1024 * 1024
_ALLOWED_OFFICIAL_SOURCES = frozenset(
    QWEN_PROFILE.official_sources + DEEPSEEK_PROFILE.official_sources
)
OFFICIAL_EXTRACTION_VERSION = "official-record-v4"
OFFICIAL_EXTRACTION_NOTE = (
    "selected official heading, labeled request schema, region section, table and API-spec structures only"
)


@dataclass(frozen=True)
class QwenModelRecord:
    kind: str
    model: str
    region: str
    region_label: str
    context_length: int
    max_input_tokens: int
    max_output_tokens: int
    input_price_cny_per_million: str
    input_price_unit: str
    output_price_cny_per_million: str
    output_price_unit: str


@dataclass(frozen=True)
class QwenApiRecord:
    kind: str
    selected_model: str
    reviewed_models: tuple[str, ...]
    region: str
    endpoint: str
    legacy_endpoint_available: bool
    min_pixels: int
    max_pixels: int
    api_max_output_tokens: int
    response_object: str
    response_content_type: str
    refusal_null: bool
    tool_calls_null: bool
    usage_fields: tuple[str, ...]


@dataclass(frozen=True)
class DeepSeekPricingRecord:
    kind: str
    models: tuple[str, ...]
    selected_model: str
    base_url: str
    context_length: str
    max_output_length: str
    cache_hit_input_peak: str
    cache_hit_input_offpeak: str
    cache_miss_input_peak: str
    cache_miss_input_offpeak: str
    output_peak: str
    output_offpeak: str


@dataclass(frozen=True)
class DeepSeekApiRecord:
    kind: str
    models: tuple[str, ...]
    path: str
    thinking_modes: tuple[str, ...]
    thinking_default: str
    response_formats: tuple[str, ...]
    response_format_default: str
    usage_fields: tuple[str, ...]


@dataclass(frozen=True)
class DeepSeekJsonRecord:
    kind: str
    response_format: str
    output_protocol: str


@dataclass(frozen=True)
class DeepSeekThinkingRecord:
    kind: str
    modes: tuple[str, ...]
    default: str


OfficialRecord: TypeAlias = (
    QwenModelRecord
    | QwenApiRecord
    | DeepSeekPricingRecord
    | DeepSeekApiRecord
    | DeepSeekJsonRecord
    | DeepSeekThinkingRecord
)


class CurrentOfficialProfileVerifier:
    async def verify(self, profile: ProviderProfile) -> None:
        if profile not in {QWEN_PROFILE, DEEPSEEK_PROFILE}:
            raise ProviderProfileDrift()
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0),
                follow_redirects=False,
                trust_env=False,
                headers={"Accept": "text/html"},
            ) as client:
                for source in profile.official_sources:
                    _require_allowlisted_source(source)
                    async with client.stream("GET", source) as response:
                        if response.status_code != 200:
                            raise ProviderProfileDrift()
                        raw = await _read_bounded(response, MAX_OFFICIAL_PAGE_BYTES)
                    extract_official_fragment(source, raw)
        except ProviderProfileDrift:
            raise
        except (httpx.HTTPError, UnicodeError, ValueError, TypeError):
            raise ProviderProfileDrift() from None


def _require_allowlisted_source(source: str) -> None:
    if source not in _ALLOWED_OFFICIAL_SOURCES:
        raise ProviderProfileDrift()
    parsed = urlsplit(source)
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is not None
        or parsed.query
        or parsed.fragment
        or parsed.hostname not in {"help.aliyun.com", "api-docs.deepseek.com"}
    ):
        raise ProviderProfileDrift()


async def _read_bounded(response: httpx.Response, limit: int) -> bytes:
    declared = response.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > limit:
                raise ProviderProfileDrift()
        except ValueError:
            raise ProviderProfileDrift() from None
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise ProviderProfileDrift()
        chunks.append(chunk)
    return b"".join(chunks)


@dataclass(frozen=True)
class _Block:
    tag: str
    value: str
    section_id: str | None


@dataclass(frozen=True)
class _Table:
    rows: tuple[tuple[str, ...], ...]
    section_id: str | None
    section_heading: str | None


@dataclass(frozen=True)
class _StructuredPage:
    blocks: tuple[_Block, ...]
    tables: tuple[_Table, ...]
    section_ids: tuple[str, ...]


@dataclass
class _SectionState:
    section_id: str | None
    heading: str | None = None


class _OfficialHtmlParser(HTMLParser):
    _BLOCK_TAGS = frozenset({"h1", "h2", "h4", "p", "pre", "li"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[_Block] = []
        self.tables: list[_Table] = []
        self.section_ids: list[str] = []
        self._block_stack: list[tuple[str, str, str | None, list[str]]] = []
        self._sections: list[_SectionState] = []
        self._document_section_id: str | None = None
        self._table_rows: list[tuple[str, ...]] | None = None
        self._table_section_id: str | None = None
        self._table_section_heading: str | None = None
        self._row: list[str] | None = None
        self._cell_parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:
        attributes = dict(attrs)
        if tag == "h2":
            heading_id = attributes.get("id")
            if heading_id == "request":
                self._document_section_id = "request-schema"
                self.section_ids.append("request-schema")
            elif heading_id is not None:
                self._document_section_id = heading_id
        if tag == "section":
            section_id = attributes.get("id")
            self._sections.append(_SectionState(section_id))
            if section_id is not None:
                self.section_ids.append(section_id)
        block_tag = tag if tag in self._BLOCK_TAGS else None
        if tag == "strong" and "openapi-schema__property" in attributes.get("class", "").split():
            block_tag = "field"
        if block_tag is not None:
            explicit_section = self._sections[-1].section_id if self._sections else None
            section_id = explicit_section or self._document_section_id
            self._block_stack.append((tag, block_tag, section_id, []))
        if tag == "table":
            if self._table_rows is not None:
                raise ProviderProfileDrift()
            self._table_rows = []
            section = self._sections[-1] if self._sections else None
            self._table_section_id = section.section_id if section else None
            self._table_section_heading = section.heading if section else None
        elif tag == "tr":
            if self._table_rows is None or self._row is not None:
                raise ProviderProfileDrift()
            self._row = []
        elif tag in {"th", "td"}:
            if self._row is None or self._cell_parts is not None:
                raise ProviderProfileDrift()
            self._cell_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag in {"th", "td"}:
            if self._row is None or self._cell_parts is None:
                raise ProviderProfileDrift()
            self._row.append(_normalize(" ".join(self._cell_parts)))
            self._cell_parts = None
        elif tag == "tr":
            if self._table_rows is None or self._row is None or self._cell_parts is not None:
                raise ProviderProfileDrift()
            self._table_rows.append(tuple(self._row))
            self._row = None
        elif tag == "table":
            if self._table_rows is None or self._row is not None or self._cell_parts is not None:
                raise ProviderProfileDrift()
            self.tables.append(
                _Table(
                    rows=tuple(self._table_rows),
                    section_id=self._table_section_id,
                    section_heading=self._table_section_heading,
                )
            )
            self._table_rows = None
            self._table_section_id = None
            self._table_section_heading = None
        if tag in self._BLOCK_TAGS:
            if not self._block_stack or self._block_stack[-1][0] != tag:
                raise ProviderProfileDrift()
            _, block_tag, section_id, parts = self._block_stack.pop()
            value = _normalize(" ".join(parts))
            self.blocks.append(_Block(block_tag, value, section_id))
            if block_tag == "h4" and self._sections:
                self._sections[-1].heading = value
        elif tag == "strong" and self._block_stack and self._block_stack[-1][0] == tag:
            _, block_tag, section_id, parts = self._block_stack.pop()
            self.blocks.append(_Block(block_tag, _normalize(" ".join(parts)), section_id))
        if tag == "section":
            if not self._sections:
                raise ProviderProfileDrift()
            self._sections.pop()

    def handle_data(self, data: str) -> None:
        value = unescape(data)
        for _, _, _, parts in self._block_stack:
            parts.append(value)
        if self._cell_parts is not None:
            self._cell_parts.append(value)

    def close(self) -> None:
        super().close()
        if (
            self._block_stack
            or self._sections
            or self._table_rows is not None
            or self._row is not None
            or self._cell_parts is not None
        ):
            raise ProviderProfileDrift()


def _normalize(value: str) -> str:
    return " ".join(value.replace("\x00", " ").split())


def _parse_official_page(raw: bytes) -> _StructuredPage:
    parser = _OfficialHtmlParser()
    parser.feed(raw.decode("utf-8", errors="strict"))
    parser.close()
    return _StructuredPage(
        blocks=tuple(parser.blocks),
        tables=tuple(parser.tables),
        section_ids=tuple(parser.section_ids),
    )


def _only(values):
    selected = tuple(values)
    if len(selected) != 1:
        raise ProviderProfileDrift()
    return selected[0]


def _blocks(page: _StructuredPage, tag: str) -> tuple[str, ...]:
    return tuple(block.value for block in page.blocks if block.tag == tag)


def _section_blocks(page: _StructuredPage, section_id: str) -> tuple[_Block, ...]:
    if page.section_ids.count(section_id) != 1:
        raise ProviderProfileDrift()
    return tuple(block for block in page.blocks if block.section_id == section_id)


def _table_with_header(page: _StructuredPage, header: tuple[str, ...]) -> _Table:
    return _only(table for table in page.tables if table.rows and table.rows[0] == header)


def _row_by_first(table: _Table, name: str) -> tuple[str, ...]:
    return _only(row for row in table.rows if row and row[0] == name)


_REGION_LABELS = {
    "华北 2（北京）": "cn-beijing",
    "华东 2（上海）": "cn-shanghai",
}


def _region_from_label(label: str) -> str:
    try:
        return _REGION_LABELS[label]
    except KeyError:
        match = re.fullmatch(r"([a-z]{2}-[a-z0-9-]+)(?:\s+.*)?", label)
        return match.group(1) if match else f"unmapped:{label}"


def _decimal_text(value: str) -> str:
    normalized = value.removesuffix("元").strip()
    try:
        Decimal(normalized)
    except Exception as exc:
        raise ProviderProfileDrift() from exc
    return normalized


_PRICE_UNIT_NORMALIZATION = {
    "每百万 tokens": "CNY per 1,000,000 tokens",
}


def _price_unit(value: str) -> str:
    try:
        return _PRICE_UNIT_NORMALIZATION[value]
    except KeyError:
        raise ProviderProfileDrift() from None


def _parse_qwen_model(page: _StructuredPage) -> QwenModelRecord:
    model = _only(value for value in _blocks(page, "h1") if re.fullmatch(r"qwen[^ ]*-ocr", value))
    caps_table = _table_with_header(page, ("参数", "值", "参数", "值"))
    cap_row = _row_by_first(caps_table, "最大输入长度")
    if len(cap_row) != 4 or cap_row[2] != "最大输出长度":
        raise ProviderProfileDrift()
    context_row = _row_by_first(caps_table, "上下文长度")
    if len(context_row) != 4 or context_row[2:] != ("", ""):
        raise ProviderProfileDrift()
    price_table = _table_with_header(page, ("计费项", "价格（元）", "单位"))
    input_row = _row_by_first(price_table, "输入")
    output_row = _row_by_first(price_table, "输出")
    if len(input_row) != 3 or len(output_row) != 3:
        raise ProviderProfileDrift()
    if price_table.rows != (
        ("计费项", "价格（元）", "单位"),
        input_row,
        output_row,
    ):
        raise ProviderProfileDrift()
    region_label = price_table.section_heading
    if region_label is None:
        raise ProviderProfileDrift()
    region_label = region_label.replace(" （", "（").replace(" ）", "）")
    return QwenModelRecord(
        kind="qwen_model",
        model=model,
        region=_region_from_label(region_label),
        region_label=region_label,
        context_length=int(context_row[1]),
        max_input_tokens=int(cap_row[1]),
        max_output_tokens=int(cap_row[3]),
        input_price_cny_per_million=_decimal_text(input_row[1]),
        input_price_unit=_price_unit(input_row[2]),
        output_price_cny_per_million=_decimal_text(output_row[1]),
        output_price_unit=_price_unit(output_row[2]),
    )


_QWEN_MODEL_PATTERN = re.compile(
    r"qwen(?:\d+(?:\.\d+)?|-vl)-ocr(?:-(?:latest|\d{4}-\d{2}-\d{2}))?"
)


def _parse_qwen_api(page: _StructuredPage) -> QwenApiRecord:
    if _blocks(page, "h1") != ("Qwen-OCR API参考",):
        raise ProviderProfileDrift()
    workspace_endpoint = _only(
        match
        for value in _blocks(page, "p")
        if (
            match := re.fullmatch(
                r"HTTP 调用配置的 endpoint ： POST https://\{WorkspaceId\}\."
                r"(?P<region>cn-[a-z0-9-]+)\.maas\.aliyuncs\.com"
                r"(?P<path>/compatible-mode/v1/chat/completions)",
                value,
            )
        )
    )
    migration = _only(
        match
        for value in _blocks(page, "li")
        if (
            match := re.fullmatch(
                r".+地域：从 (?P<legacy>https://[^ ]+) 迁移至 "
                r"https://\{WorkspaceId\}\.(?P<region>cn-[a-z0-9-]+)\.maas\.aliyuncs\.com",
                value,
            )
        )
    )
    status = _only(
        match
        for value in _blocks(page, "p")
        if (
            match := re.fullmatch(
                r"其中 \{WorkspaceId\} 为您的业务空间 ID，可在阿里云百炼控制台的\s*"
                r"业务空间详情\s*页面查看。(?P<availability>现有域名仍可正常使用|现有域名不再可用)。",
                value,
            )
        )
    )
    if workspace_endpoint.group("region") != migration.group("region"):
        raise ProviderProfileDrift()
    request = _only(
        row[0]
        for table in page.tables
        for row in table.rows
        if row
        and row[0].startswith("请求体 model string")
        and "通过 HTTP 调用时，请将 messages 放入 input 对象中" not in row[0]
    )
    response = _only(
        row[0]
        for table in page.tables
        for row in table.rows
        if row and row[0].startswith("chat 响应对象（非流式输出）")
    )
    reviewed_models = tuple(dict.fromkeys(_QWEN_MODEL_PATTERN.findall(request)))
    selected_cap = _only(
        re.finditer(
            rf"(?P<model>{_QWEN_MODEL_PATTERN.pattern}) ：默认值与最大值为 (?P<value>\d+)",
            request,
        )
    )
    min_pixels = _only(
        re.finditer(
            r"min_pixels 取值范围 .+?：默认值和最小值均为 (?P<value>\d+)",
            request,
        )
    )
    max_pixels = _only(
        re.finditer(
            r"max_pixels 取值范围 .+? 默认值：(?P<value>\d+)",
            request,
        )
    )
    response_object = _only(
        match.group("value")
        for match in re.finditer(
            r"object string 始终为 (?P<value>[a-z.]+)",
            response,
        )
    )
    content_type = _only(
        match.group("value")
        for match in re.finditer(r"属性 content (?P<value>[a-z]+)", response)
    )
    refusal = _only(
        match.group("value")
        for match in re.finditer(
            r"refusal string 该参数当前固定为 (?P<value>[a-z]+)", response
        )
    )
    tool_calls = _only(
        match.group("value")
        for match in re.finditer(
            r"tool_calls array 该参数当前固定为 (?P<value>[a-z]+)", response
        )
    )
    usage_segment = _only(
        match.group("value")
        for match in re.finditer(
            r"usage object(?: 本次请求的 Token 消耗信息。)? 属性 "
            r"(?P<value>.*?)(?: completion_tokens_details object|$)",
            response,
        )
    )
    usage_fields = tuple(
        re.findall(r"\b(?:completion_tokens|prompt_tokens|total_tokens)\b", usage_segment)
    )
    return QwenApiRecord(
        kind="qwen_api",
        selected_model=selected_cap.group("model"),
        reviewed_models=reviewed_models,
        region=workspace_endpoint.group("region"),
        endpoint=migration.group("legacy") + workspace_endpoint.group("path"),
        legacy_endpoint_available=status.group("availability") == "现有域名仍可正常使用",
        min_pixels=int(min_pixels.group("value")),
        max_pixels=int(max_pixels.group("value")),
        api_max_output_tokens=int(selected_cap.group("value")),
        response_object=response_object,
        response_content_type=content_type,
        refusal_null=refusal == "null",
        tool_calls_null=tool_calls == "null",
        usage_fields=usage_fields,
    )


def _parse_deepseek_pricing(page: _StructuredPage) -> DeepSeekPricingRecord:
    if _blocks(page, "h1") != ("模型 & 价格",):
        raise ProviderProfileDrift()
    table = _only(table for table in page.tables if table.rows and table.rows[0][0] == "模型")
    model_row = _row_by_first(table, "模型")
    models = tuple(model_row[1:])
    base_url = _only(row[1] for row in table.rows if row and row[0] == "BASE URL (OpenAI 格式)" and len(row) == 2)
    context_length = _only(row[1] for row in table.rows if row and row[0] == "上下文长度" and len(row) == 2)
    max_output = _only(
        match.group("value")
        for row in table.rows
        if row and row[0] == "输出长度" and len(row) == 2
        if (match := re.fullmatch(r"最大 (?P<value>[0-9]+[KM])", row[1]))
    )

    def row_index(name: str) -> int:
        return _only(index for index, row in enumerate(table.rows) if row and row[0] == name)

    hit_index = row_index("价格 (1)(2)")
    miss_index = row_index("百万tokens输入 （缓存未命中）")
    output_index = row_index("百万tokens输出")
    hit_offpeak = table.rows[hit_index]
    hit_peak = table.rows[hit_index + 1]
    miss_offpeak = table.rows[miss_index]
    miss_peak = table.rows[miss_index + 1]
    output_offpeak = table.rows[output_index]
    output_peak = table.rows[output_index + 1]
    if (
        hit_offpeak[:3] != ("价格 (1)(2)", "百万tokens输入 （缓存命中）", "空闲时段")
        or hit_peak[0] != "高峰时段"
        or miss_offpeak[:2] != ("百万tokens输入 （缓存未命中）", "空闲时段")
        or miss_peak[0] != "高峰时段"
        or output_offpeak[:2] != ("百万tokens输出", "空闲时段")
        or output_peak[0] != "高峰时段"
    ):
        raise ProviderProfileDrift()
    return DeepSeekPricingRecord(
        kind="deepseek_pricing",
        models=models,
        selected_model=models[0],
        base_url=base_url,
        context_length=context_length,
        max_output_length=max_output,
        cache_hit_input_peak=_decimal_text(hit_peak[1]),
        cache_hit_input_offpeak=_decimal_text(hit_offpeak[3]),
        cache_miss_input_peak=_decimal_text(miss_peak[1]),
        cache_miss_input_offpeak=_decimal_text(miss_offpeak[2]),
        output_peak=_decimal_text(output_peak[1]),
        output_offpeak=_decimal_text(output_offpeak[2]),
    )


def _following_value(page: _StructuredPage, label: str, prefix: str) -> str:
    positions = [
        index
        for index, block in enumerate(page.blocks)
        if block.tag == "p" and block.value == label
    ]
    index = _only(positions)
    candidates: list[str] = []
    field_labels = {"model", "thinking", "max_tokens", "response_format"}
    following = page.blocks[index + 1 :]
    for offset, block in enumerate(following):
        if block.tag == "p" and block.value in field_labels:
            break
        if block.tag == "p" and block.value.startswith(prefix):
            if prefix == "Possible values:":
                next_offset = offset + 1
                if next_offset >= len(following):
                    continue
                next_block = following[next_offset]
                if not (
                    next_block.tag == "p"
                    and next_block.value.startswith("Default value:")
                ):
                    continue
            candidates.append(block.value)
            break
    return _only(candidates)


def _possible_values(value: str) -> tuple[str, ...]:
    match = re.fullmatch(r"Possible values: \[ (?P<values>[^]]+) \]", value)
    if match is None:
        raise ProviderProfileDrift()
    values = tuple(part.strip() for part in match.group("values").split(","))
    if not values or any(not item for item in values) or len(set(values)) != len(values):
        raise ProviderProfileDrift()
    return values


def _strict_json_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ProviderProfileDrift()
        value[key] = item
    return value


def _parse_deepseek_api(page: _StructuredPage) -> DeepSeekApiRecord:
    if _blocks(page, "h1") != ("Chat Completions API",):
        raise ProviderProfileDrift()
    path = _only(
        match.group("path")
        for value in _blocks(page, "pre")
        if (match := re.fullmatch(r"POST (?P<path>/[a-z/]+)", value))
    )
    request_blocks = _section_blocks(page, "request-schema")
    model_index = _only(
        index
        for index, block in enumerate(request_blocks)
        if block.tag == "field" and block.value == "model"
    )
    if model_index + 1 >= len(request_blocks):
        raise ProviderProfileDrift()
    model_block = request_blocks[model_index + 1]
    if model_block.tag != "p":
        raise ProviderProfileDrift()
    model_values = _only(
        match.group(0)
        for match in re.finditer(
            r"Possible values: \[ deepseek-[a-z0-9.-]+"
            r"(?: , deepseek-[a-z0-9.-]+)* \]",
            model_block.value,
        )
    )
    thinking_modes = _possible_values(_following_value(page, "thinking", "Possible values:"))
    thinking_default = _following_value(page, "thinking", "Default value:").removeprefix("Default value: ")
    response_formats = _possible_values(
        _following_value(page, "response_format", "Possible values:")
    )
    response_default = _following_value(
        page, "response_format", "Default value:"
    ).removeprefix("Default value: ")
    schemas: list[dict[str, object]] = []
    for value in _blocks(page, "pre"):
        try:
            candidate = json.loads(value, object_pairs_hook=_strict_json_object)
        except (json.JSONDecodeError, ProviderProfileDrift):
            continue
        if (
            type(candidate) is dict
            and candidate.get("id") == "string"
            and type(candidate.get("usage")) is dict
        ):
            schemas.append(candidate)
    schema_value = _only(schemas)
    usage = schema_value["usage"]
    if type(usage) is not dict:
        raise ProviderProfileDrift()
    reviewed = (
        "completion_tokens",
        "prompt_tokens",
        "prompt_cache_hit_tokens",
        "prompt_cache_miss_tokens",
        "total_tokens",
    )
    usage_fields = tuple(field for field in reviewed if field in usage)
    return DeepSeekApiRecord(
        kind="deepseek_api",
        models=_possible_values(model_values),
        path=path,
        thinking_modes=thinking_modes,
        thinking_default=thinking_default,
        response_formats=response_formats,
        response_format_default=response_default,
        usage_fields=usage_fields,
    )


def _parse_deepseek_json(page: _StructuredPage) -> DeepSeekJsonRecord:
    heading = _only(
        match
        for value in _blocks(page, "h1")
        if (match := re.fullmatch(r"(?P<protocol>[A-Z]+) Output", value))
    )
    samples: list[re.Match[str]] = []
    for value in _blocks(page, "pre"):
        response_formats = tuple(
            re.finditer(
                r"response_format\s*=\s*\{[ '\"]*type[ '\"]*:[ '\"]*"
                r"(?P<value>[a-z_]+)[ '\"]*\}",
                value,
            )
        )
        loads = tuple(re.finditer(r"json\s*\.\s*loads\s*\(", value))
        if len(response_formats) == 1 and len(loads) == 1:
            samples.append(response_formats[0])
    response_format = _only(samples).group("value")
    return DeepSeekJsonRecord(
        kind="deepseek_json",
        response_format=response_format,
        output_protocol=heading.group("protocol"),
    )


def _parse_deepseek_thinking(page: _StructuredPage) -> DeepSeekThinkingRecord:
    if _blocks(page, "h1") != ("思考模式",):
        raise ProviderProfileDrift()
    row = _only(
        row
        for table in page.tables
        for row in table.rows
        if row and row[0] == "思考模式开关 (1)"
    )
    try:
        openai_control = json.loads(row[1], object_pairs_hook=_strict_json_object)
        raw_modes = openai_control["thinking"]["type"]
    except (json.JSONDecodeError, KeyError, TypeError):
        raise ProviderProfileDrift() from None
    if type(raw_modes) is not str:
        raise ProviderProfileDrift()
    default = _only(
        match.group("state")
        for value in _blocks(page, "p")
        if (
            match := re.fullmatch(
                r"\(1\) 思考模式默认(?P<state>打开|关闭)，且 effort 默认为 "
                r"(?P<effort>none|low|high|max)(?: \(2\) .*)?",
                value,
            )
        )
    )
    return DeepSeekThinkingRecord(
        kind="deepseek_thinking",
        modes=tuple(raw_modes.split("/")),
        default={"打开": "enabled", "关闭": "disabled"}[default],
    )


def parse_official_record(source: str, raw: bytes) -> OfficialRecord:
    """Parse only the reviewed source structure into a typed evidence record."""
    _require_allowlisted_source(source)
    page = _parse_official_page(raw)
    try:
        if source == QWEN_PROFILE.official_sources[0]:
            return _parse_qwen_model(page)
        if source == QWEN_PROFILE.official_sources[1]:
            return _parse_qwen_api(page)
        if source == DEEPSEEK_PROFILE.official_sources[0]:
            return _parse_deepseek_pricing(page)
        if source == DEEPSEEK_PROFILE.official_sources[1]:
            return _parse_deepseek_api(page)
        if source == DEEPSEEK_PROFILE.official_sources[2]:
            return _parse_deepseek_json(page)
        if source == DEEPSEEK_PROFILE.official_sources[3]:
            return _parse_deepseek_thinking(page)
    except ProviderProfileDrift:
        raise
    except (IndexError, KeyError, TypeError, ValueError, ArithmeticError):
        raise ProviderProfileDrift() from None
    raise ProviderProfileDrift()


def serialize_official_record(record: OfficialRecord) -> bytes:
    """Canonical serialization of the extracted record itself."""
    if not isinstance(
        record,
        (
            QwenModelRecord,
            QwenApiRecord,
            DeepSeekPricingRecord,
            DeepSeekApiRecord,
            DeepSeekJsonRecord,
            DeepSeekThinkingRecord,
        ),
    ):
        raise ProviderProfileDrift()
    return json.dumps(
        asdict(record),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


_EXPECTED_QWEN_MODELS = (
    "qwen3.5-ocr",
    "qwen-vl-ocr",
    "qwen-vl-ocr-2024-10-28",
    "qwen-vl-ocr-2025-04-13",
    "qwen-vl-ocr-2025-08-28",
    "qwen-vl-ocr-2025-11-20",
    "qwen-vl-ocr-latest",
)
_EXPECTED_DEEPSEEK_MODELS = (
    "deepseek-v4-flash",
    "deepseek-v4-pro",
    "deepseek-v4-flash-vision-exp",
)
_EXPECTED_USAGE_FIELDS = (
    "completion_tokens",
    "prompt_tokens",
    "prompt_cache_hit_tokens",
    "prompt_cache_miss_tokens",
    "total_tokens",
)


def _validate_record(record: OfficialRecord) -> None:
    valid = False
    if isinstance(record, QwenModelRecord):
        valid = (
            record.model == QWEN_PROFILE.model
            and record.region == QWEN_PROFILE.region
            and record.region_label == "华北 2（北京）"
            and record.context_length == 65_536
            and record.max_input_tokens == QWEN_PROFILE.max_input_tokens
            and record.max_output_tokens == QWEN_PROFILE.max_output_tokens
            and Decimal(record.input_price_cny_per_million)
            == QWEN_PROFILE.input_price_cny_per_million
            and record.input_price_unit == "CNY per 1,000,000 tokens"
            and Decimal(record.output_price_cny_per_million)
            == QWEN_PROFILE.output_price_cny_per_million
            and record.output_price_unit == "CNY per 1,000,000 tokens"
        )
    elif isinstance(record, QwenApiRecord):
        valid = (
            record.selected_model == QWEN_PROFILE.model
            and len(record.reviewed_models) == len(_EXPECTED_QWEN_MODELS)
            and set(record.reviewed_models) == set(_EXPECTED_QWEN_MODELS)
            and record.region == QWEN_PROFILE.region
            and record.endpoint == QWEN_PROFILE.endpoint
            and record.legacy_endpoint_available is True
            and record.min_pixels == 3_072
            and record.max_pixels == 8_388_608
            and record.api_max_output_tokens == 32_768
            and QWEN_PROFILE.max_output_tokens <= record.api_max_output_tokens
            and record.response_object == "chat.completion"
            and record.response_content_type == "string"
            and record.refusal_null is True
            and record.tool_calls_null is True
            and record.usage_fields
            == ("completion_tokens", "prompt_tokens", "total_tokens")
        )
    elif isinstance(record, DeepSeekPricingRecord):
        valid = (
            record.models == _EXPECTED_DEEPSEEK_MODELS
            and record.selected_model == DEEPSEEK_PROFILE.model
            and record.base_url == "https://api.deepseek.com"
            and record.context_length == "1M"
            and record.max_output_length == "384K"
            and Decimal(record.cache_hit_input_peak)
            == DEEPSEEK_PROFILE.cache_hit_input_price_cny_per_million
            and Decimal(record.cache_miss_input_peak)
            == DEEPSEEK_PROFILE.input_price_cny_per_million
            and Decimal(record.output_peak)
            == DEEPSEEK_PROFILE.output_price_cny_per_million
            and Decimal(record.cache_hit_input_offpeak) == Decimal("0.05")
            and Decimal(record.cache_miss_input_offpeak) == Decimal("1.5")
            and Decimal(record.output_offpeak) == Decimal("4.5")
        )
    elif isinstance(record, DeepSeekApiRecord):
        valid = (
            record.models == _EXPECTED_DEEPSEEK_MODELS
            and record.path == "/chat/completions"
            and "https://api.deepseek.com" + record.path == DEEPSEEK_PROFILE.endpoint
            and record.thinking_modes == ("enabled", "disabled")
            and record.thinking_default == "enabled"
            and record.response_formats == ("text", "json_object")
            and record.response_format_default == "text"
            and record.usage_fields == _EXPECTED_USAGE_FIELDS
        )
    elif isinstance(record, DeepSeekJsonRecord):
        valid = record.response_format == "json_object" and record.output_protocol == "JSON"
    elif isinstance(record, DeepSeekThinkingRecord):
        valid = record.modes == ("enabled", "disabled") and record.default == "enabled"
    if not valid:
        raise ProviderProfileDrift()


def extract_official_fragment(source: str, raw: bytes) -> bytes:
    """Validate a typed source record and serialize that exact record."""
    record = parse_official_record(source, raw)
    _validate_record(record)
    return serialize_official_record(record)
