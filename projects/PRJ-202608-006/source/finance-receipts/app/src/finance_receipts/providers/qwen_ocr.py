"""Fail-closed, text-only Qwen 3.5 OCR adapter."""

import base64
from decimal import Decimal, ROUND_CEILING
import json

import httpx

from finance_receipts.providers.base import (
    MAX_PROVIDER_ARTIFACT_BYTES,
    OcrPage,
    ProviderAuthenticationError,
    ProviderOversizeError,
    ProviderPartialFailure,
    ProviderPayloadError,
    ProviderRateLimitError,
    ProviderResult,
    ProviderServiceError,
    ProviderTimeoutError,
    RenderedDocument,
    RenderedPage,
    canonical_uuid,
    validate_provider_api_key,
)
from finance_receipts.providers.profile import (
    CurrentOfficialProfileVerifier,
    ProfileVerifier,
    QWEN_PROFILE,
)
from finance_receipts.providers.normalization import normalized_draft_body
from finance_receipts.security.credentials import (
    DASHSCOPE_API_KEY_ACCOUNT,
    CredentialReader,
)


MIN_PIXELS = 32 * 32 * 3
MAX_PIXELS = 32 * 32 * 8192
MAX_HTTP_RESPONSE_BYTES = 1024 * 1024
# Sixteen worst-case 1 MiB responses plus base64/JSON overhead remain below
# the shared 25 MiB provider-artifact ceiling; larger documents fail pre-call.
MAX_QWEN_PAGES = 16
MAX_OCR_TEXT_CHARACTERS = 100_000
OCR_PROMPT = (
    "Please output only the text content from the image without any "
    "additional descriptions or formatting."
)
_MAX_BASE64_RESPONSE_BYTES = 4 * ((MAX_HTTP_RESPONSE_BYTES + 2) // 3)
_MAX_RAW_ENVELOPE_BYTES = 1024 + MAX_QWEN_PAGES * (
    _MAX_BASE64_RESPONSE_BYTES + 128
)
if _MAX_RAW_ENVELOPE_BYTES > MAX_PROVIDER_ARTIFACT_BYTES:
    raise RuntimeError("Qwen raw artifact limits exceed provider artifact capacity")


class _ChargedResponseFailure(ProviderPayloadError):
    def __init__(self, actual_cost_fen: int) -> None:
        super().__init__()
        self.actual_cost_fen = actual_cost_fen


class QwenOcrProvider:
    provider = QWEN_PROFILE.provider
    model = QWEN_PROFILE.model

    def __init__(
        self,
        credentials: CredentialReader,
        *,
        profile_verifier: ProfileVerifier | None = None,
    ) -> None:
        if not callable(getattr(credentials, "get_secret", None)):
            raise TypeError("credentials must satisfy CredentialReader")
        verifier = profile_verifier or CurrentOfficialProfileVerifier()
        if not callable(getattr(verifier, "verify", None)):
            raise TypeError("profile_verifier must satisfy ProfileVerifier")
        self._credentials = credentials
        self._profile_verifier = verifier

    def __repr__(self) -> str:
        return "QwenOcrProvider(provider='qwen', model='qwen3.5-ocr')"

    def estimate_max_cost_fen(self, document: RenderedDocument) -> int:
        checked = _snapshot_document(document)
        per_page = _cost_fen(
            input_tokens=QWEN_PROFILE.max_input_tokens,
            output_tokens=QWEN_PROFILE.max_output_tokens,
        )
        return max(1, per_page) * len(checked.pages)

    async def recognize(
        self,
        document: RenderedDocument,
        correlation_id: str,
    ) -> ProviderResult:
        checked = _snapshot_document(document)
        request_id = canonical_uuid(correlation_id, "correlation_id")
        completed: list[OcrPage] = []
        raw_responses: list[tuple[int, bytes]] = []
        actual_cost_fen = 0

        for page in checked.pages:
            try:
                await self._profile_verifier.verify(QWEN_PROFILE)
                secret = _read_secret(self._credentials)
                raw = await _post_page(page, request_id=request_id, secret=secret)
                text, page_cost_fen = _parse_response(raw)
            except _ChargedResponseFailure as exc:
                raise ProviderPartialFailure(
                    completed_pages=tuple(completed),
                    failed_page_numbers=tuple(
                        item.page_number
                        for item in checked.pages
                        if item.page_number >= page.page_number
                    ),
                    actual_cost_fen=actual_cost_fen + exc.actual_cost_fen,
                ) from None
            except Exception:
                # Without valid usage for the current response, the current
                # request cost is unknown. Never report a prior-only amount as
                # the exact cost of a partial provider failure.
                raise
            completed.append(
                OcrPage(
                    page_number=page.page_number,
                    text=text,
                    confidence=0.0,
                )
            )
            raw_responses.append((page.page_number, raw))
            actual_cost_fen += page_cost_fen

        raw_envelope = _raw_envelope(raw_responses)
        return ProviderResult(
            provider=self.provider,
            model=self.model,
            pages=tuple(completed),
            raw_body=raw_envelope,
            normalized_body=normalized_draft_body(tuple(completed)),
            actual_cost_fen=actual_cost_fen,
        )


def _snapshot_document(value: object) -> RenderedDocument:
    if type(value) is not RenderedDocument:
        raise TypeError("document must be a RenderedDocument")
    if type(value.pages) is not tuple:
        raise TypeError("rendered document pages must be a tuple")
    pages = tuple(
        RenderedPage(
            page_number=page.page_number,
            media_type=page.media_type,
            content=page.content,
        )
        for page in value.pages
        if type(page) is RenderedPage
    )
    if len(pages) != len(value.pages):
        raise TypeError("rendered document contains an invalid page")
    if len(pages) > MAX_QWEN_PAGES:
        raise ProviderOversizeError()
    return RenderedDocument(sample_id=value.sample_id, pages=pages)


def _read_secret(credentials: CredentialReader) -> str:
    try:
        secret = credentials.get_secret(DASHSCOPE_API_KEY_ACCOUNT)
    except Exception:
        raise ProviderAuthenticationError() from None
    return validate_provider_api_key(secret)


async def _post_page(
    page: RenderedPage,
    *,
    request_id: str,
    secret: str,
) -> bytes:
    encoded = base64.b64encode(page.content).decode("ascii")
    payload = {
        "model": QWEN_PROFILE.model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{page.media_type};base64,{encoded}",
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
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(60.0),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            async with client.stream(
                "POST",
                QWEN_PROFILE.endpoint,
                headers={
                    "Authorization": f"Bearer {secret}",
                    "Content-Type": "application/json",
                    "X-Request-ID": request_id,
                },
                json=payload,
            ) as response:
                _raise_for_status(response.status_code)
                return await _read_bounded(response)
    except ProviderPayloadError:
        raise
    except ProviderAuthenticationError:
        raise
    except ProviderRateLimitError:
        raise
    except ProviderServiceError:
        raise
    except httpx.TimeoutException:
        raise ProviderTimeoutError() from None
    except httpx.RequestError:
        raise ProviderServiceError() from None


def _raise_for_status(status: int) -> None:
    if status == 200:
        return
    if status == 429:
        raise ProviderRateLimitError()
    if status in {401, 403}:
        raise ProviderAuthenticationError()
    if 500 <= status <= 599:
        raise ProviderServiceError()
    raise ProviderPayloadError()


async def _read_bounded(response: httpx.Response) -> bytes:
    declared = response.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > MAX_HTTP_RESPONSE_BYTES:
                raise ProviderOversizeError()
        except ValueError:
            raise ProviderPayloadError() from None
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_HTTP_RESPONSE_BYTES:
            raise ProviderOversizeError()
        chunks.append(chunk)
    return b"".join(chunks)


def _load_json(raw: bytes) -> object:
    def pairs(values: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in values:
            if key in result:
                raise ProviderPayloadError()
            result[key] = value
        return result

    def constant(_value: str) -> None:
        raise ProviderPayloadError()

    try:
        return json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=pairs,
            parse_constant=constant,
        )
    except ProviderPayloadError:
        raise
    except (UnicodeError, json.JSONDecodeError):
        raise ProviderPayloadError() from None


def _parse_response(raw: bytes) -> tuple[str, int]:
    payload = _load_json(raw)
    if type(payload) is not dict:
        raise ProviderPayloadError()
    usage = payload.get("usage")
    if type(usage) is not dict:
        raise ProviderPayloadError()
    prompt = _usage_integer(usage.get("prompt_tokens"))
    completion = _usage_integer(usage.get("completion_tokens"))
    total = _usage_integer(usage.get("total_tokens"))
    if (
        prompt > QWEN_PROFILE.max_input_tokens
        or completion > QWEN_PROFILE.max_output_tokens
        or total != prompt + completion
    ):
        raise ProviderPayloadError()
    page_cost_fen = _cost_fen(input_tokens=prompt, output_tokens=completion)

    try:
        if (
            payload.get("object") != "chat.completion"
            or payload.get("model") != QWEN_PROFILE.model
        ):
            raise ProviderPayloadError()
        text = _parse_text(payload)
    except ProviderPayloadError:
        raise _ChargedResponseFailure(page_cost_fen) from None
    return text, page_cost_fen


def _parse_text(payload: dict[str, object]) -> str:
    choices = payload.get("choices")
    if type(choices) is not list or len(choices) != 1:
        raise ProviderPayloadError()
    choice = choices[0]
    if (
        type(choice) is not dict
        or choice.get("index") != 0
        or choice.get("finish_reason") != "stop"
    ):
        raise ProviderPayloadError()
    message = choice.get("message")
    if (
        type(message) is not dict
        or message.get("role") != "assistant"
        or ("refusal" in message and message["refusal"] is not None)
        or ("tool_calls" in message and message["tool_calls"] is not None)
    ):
        raise ProviderPayloadError()
    text = message.get("content")
    if type(text) is not str or not text.strip() or "\x00" in text:
        raise ProviderPayloadError()
    if len(text) > MAX_OCR_TEXT_CHARACTERS:
        raise ProviderOversizeError()
    return text


def _usage_integer(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ProviderPayloadError()
    return value


def _cost_fen(*, input_tokens: int, output_tokens: int) -> int:
    value = (
        Decimal(input_tokens) * QWEN_PROFILE.input_price_cny_per_million
        + Decimal(output_tokens) * QWEN_PROFILE.output_price_cny_per_million
    ) * Decimal(100) / Decimal(1_000_000)
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def _raw_envelope(responses: list[tuple[int, bytes]]) -> bytes:
    envelope = json.dumps(
        {
            "schema_version": "provider-raw/v1",
            "responses": [
                {
                    "page_number": page_number,
                    "body_base64": base64.b64encode(raw).decode("ascii"),
                }
                for page_number, raw in responses
            ],
        },
        ensure_ascii=True,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(envelope) > MAX_PROVIDER_ARTIFACT_BYTES:
        raise ProviderOversizeError()
    return envelope
