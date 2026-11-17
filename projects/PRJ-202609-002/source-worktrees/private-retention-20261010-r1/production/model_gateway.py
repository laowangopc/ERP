"""Fail-closed SiliconFlow/OpenAI-compatible model gateway.

This module is deliberately independent from the synthetic integration app.
It provides the production boundary that callers can opt into after local
data policy and backup gates have been satisfied.  No request content is
logged or included in errors, and cloud access is disabled by default.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import math
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from core.strict_json import loads as strict_json_loads

from .usage_ledger import UsageBudget, UsageBudgetExceeded, UsageLedger, UsageLedgerError


class ModelGatewayError(RuntimeError):
    """Base class for safe, user-facing provider failures."""


class ProviderConfigError(ModelGatewayError):
    pass


class ProviderDisabled(ModelGatewayError):
    pass


class DataPolicyError(ModelGatewayError):
    pass


class ProviderResponseError(ModelGatewayError):
    pass


class _AccountingFailure(ProviderResponseError):
    """Local accounting failure must never authorize another provider attempt."""


ALLOWED_HOSTS = frozenset({"api.siliconflow.com", "api.siliconflow.cn"})
# Match the existing finance rc.2 provider pins, not an unverified model catalog.
DEFAULT_BASE_URL = "https://api.siliconflow.com/v1"
DEFAULT_VISION_MODEL = "Qwen/Qwen3.5-9B"
DEFAULT_REASONING_MODEL = "Qwen/Qwen3.5-9B"
DEFAULT_FALLBACK_MODEL = "Qwen/Qwen3-VL-32B-Instruct"
_DOMAIN_BLOCKED = frozenset({"legal", "people", "hr", "human_resources"})
_CLOUD_DOMAINS = frozenset({"finance", "legal", "people", "admin"})


def _cloud_domain_scope(value: object) -> tuple[str, ...]:
    """A deployment opt-in cannot be inferred from a request or mutable list."""
    if (
        type(value) is not tuple
        or not value
        or len(value) > len(_CLOUD_DOMAINS)
        or any(not isinstance(domain, str) or domain not in _CLOUD_DOMAINS for domain in value)
        or len(set(value)) != len(value)
    ):
        raise ProviderConfigError("云端职能范围必须是明确、非重复的标准职能列表。")
    return value


def _bounded_int(name: str, default: int, low: int, high: int,
                 environ: Mapping[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    raw = env.get(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        raise ProviderConfigError(f"{name} 配置无效。") from None
    if not low <= value <= high:
        raise ProviderConfigError(f"{name} 超出允许范围。")
    return value


def _safe_base_url(value: str) -> str:
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port
    except (ValueError, AttributeError):
        raise ProviderConfigError("模型服务地址格式无效。") from None
    if (
        parsed.scheme != "https"
        or parsed.hostname is None
        or parsed.hostname.lower() not in ALLOWED_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or (port not in (None, 443))
    ):
        raise ProviderConfigError("模型服务地址不在允许的 SiliconFlow 地址白名单内。")
    path = parsed.path.rstrip("/") or "/v1"
    if path != "/v1":
        raise ProviderConfigError("模型服务地址必须使用 /v1 API 路径。")
    return urlunsplit(("https", parsed.hostname.lower(), "/v1", "", ""))


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    """Runtime-only provider settings.  ``api_key`` is excluded from repr."""

    provider: Literal["disabled", "siliconflow"] = "disabled"
    base_url: str = DEFAULT_BASE_URL
    api_key: str | None = field(default=None, repr=False)
    vision_model: str = DEFAULT_VISION_MODEL
    reasoning_model: str = DEFAULT_REASONING_MODEL
    fallback_model: str = DEFAULT_FALLBACK_MODEL
    timeout_seconds: int = 30
    max_response_bytes: int = 2 * 1024 * 1024
    cloud_domains: tuple[str, ...] = ("finance",)

    def __post_init__(self):
        if self.provider not in {"disabled", "siliconflow"}:
            raise ProviderConfigError("模型提供方无效。")
        _cloud_domain_scope(self.cloud_domains)
        object.__setattr__(self, "base_url", _safe_base_url(self.base_url))
        if self.provider == "siliconflow" and (not isinstance(self.api_key, str) or not self.api_key.strip()):
            raise ProviderConfigError("未配置模型服务凭据。")
        if not 5 <= self.timeout_seconds <= 60 or not 16 * 1024 <= self.max_response_bytes <= 16 * 1024 * 1024:
            raise ProviderConfigError("模型请求限制无效。")
        for model in (self.vision_model, self.reasoning_model, self.fallback_model):
            if not isinstance(model, str) or not model.strip() or len(model) > 200 or any(ord(c) < 32 for c in model):
                raise ProviderConfigError("模型名称无效。")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "ProviderConfig":
        env = os.environ if environ is None else environ
        provider = env.get("FUNCTION_MODEL_PROVIDER", "disabled").strip().lower()
        if provider not in {"disabled", "siliconflow"}:
            raise ProviderConfigError("FUNCTION_MODEL_PROVIDER 仅支持 disabled 或 siliconflow。")
        base_url = _safe_base_url(env.get("FUNCTION_SILICONFLOW_BASE_URL", DEFAULT_BASE_URL))
        key = env.get("FUNCTION_SILICONFLOW_API_KEY")
        if key is not None:
            key = key.strip() or None
        if provider == "siliconflow" and not key:
            raise ProviderConfigError("已启用 SiliconFlow，但未配置 API 密钥。")
        domain_text = env.get("FUNCTION_MODEL_CLOUD_DOMAINS", "finance")
        if not isinstance(domain_text, str):
            raise ProviderConfigError("云端职能范围配置无效。")
        cloud_domains = _cloud_domain_scope(tuple(value.strip() for value in domain_text.split(",")))
        return cls(
            provider=provider,  # type: ignore[arg-type]
            base_url=base_url,
            api_key=key,
            vision_model=env.get("FUNCTION_VISION_MODEL", DEFAULT_VISION_MODEL).strip() or DEFAULT_VISION_MODEL,
            reasoning_model=env.get("FUNCTION_REASONING_MODEL", DEFAULT_REASONING_MODEL).strip() or DEFAULT_REASONING_MODEL,
            fallback_model=env.get("FUNCTION_FALLBACK_MODEL", DEFAULT_FALLBACK_MODEL).strip() or DEFAULT_FALLBACK_MODEL,
            timeout_seconds=_bounded_int("FUNCTION_MODEL_TIMEOUT_SECONDS", 30, 5, 60, env),
            max_response_bytes=_bounded_int("FUNCTION_MODEL_MAX_RESPONSE_BYTES", 2 * 1024 * 1024, 16 * 1024, 16 * 1024 * 1024, env),
            cloud_domains=cloud_domains,
        )


class ModelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["vision", "text"]
    domain: Literal["finance", "legal", "people", "admin"]
    prompt: str = Field(min_length=1, max_length=20_000)
    content: str | bytes = Field(min_length=1)
    mime_type: str = Field(default="application/octet-stream", max_length=100)
    allow_cloud: bool = False
    allow_fallback: bool = False

class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int = Field(ge=1, le=10_000)
    text: str = Field(min_length=1, max_length=4_000)
    bbox: tuple[float, float, float, float] | None = None

    @field_validator("bbox")
    @classmethod
    def valid_bbox(cls, value):
        if value is not None and any(not math.isfinite(number) or number < 0 or number > 1 for number in value):
            raise ValueError("bbox must use normalized coordinates")
        if value is not None and (value[2] < value[0] or value[3] < value[1]):
            raise ValueError("bbox coordinates must be ordered")
        return value


class ExtractedField(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    value: str | float | int | bool | None = None
    confidence: float = Field(ge=0, le=1)
    evidence: list[Evidence] = Field(min_length=1, max_length=50)


class ExtractionOutput(BaseModel):
    """Strict, evidence-bearing extraction response accepted from a model."""

    model_config = ConfigDict(extra="forbid")

    fields: dict[str, ExtractedField] = Field(default_factory=dict, max_length=200)
    warnings: list[str] = Field(default_factory=list, max_length=50)


@dataclass(frozen=True, slots=True)
class GatewayResponse:
    output: ExtractionOutput
    model: str
    request_hash: str
    usage: dict[str, int]
    attempted_models: tuple[str, ...] = ()
    fallback_used: bool = False


@dataclass(frozen=True, slots=True)
class ChatResponse:
    content: str
    model: str
    request_hash: str
    usage: dict[str, int]


@dataclass(frozen=True, slots=True)
class ToolChatResponse:
    message: dict
    finish_reason: str
    model: str
    request_hash: str
    usage: dict[str, int]


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _request_hash(request: ModelRequest) -> str:
    value = request.content if isinstance(request.content, bytes) else request.content.encode("utf-8")
    digest = hashlib.sha256()
    for item in (request.kind.encode(), request.domain.encode(), request.prompt.encode("utf-8"), request.mime_type.encode(), value):
        digest.update(len(item).to_bytes(8, "big"))
        digest.update(item)
    return digest.hexdigest()


class ModelGateway:
    """Synchronous OpenAI-compatible gateway with explicit policy checks."""

    @classmethod
    def from_env(
        cls,
        *,
        environ: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> "ModelGateway":
        """Build a deployable gateway with mandatory audit controls when enabled."""
        env = os.environ if environ is None else environ
        config = ProviderConfig.from_env(env)
        if config.provider == "disabled":
            return cls(config, transport=transport)
        ledger_path = env.get("FUNCTION_MODEL_USAGE_LEDGER_PATH", "").strip()
        if not ledger_path:
            raise ProviderConfigError("已启用模型服务，但未配置调用台账路径。")
        try:
            ledger = UsageLedger(ledger_path)
            budget = UsageBudget.from_env(ledger, env)
        except UsageLedgerError as error:
            raise ProviderConfigError("模型调用台账或预算配置无效。") from error
        return cls(config, transport=transport, usage_ledger=ledger, usage_budget=budget)

    def __init__(
        self,
        config: ProviderConfig | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        usage_ledger: UsageLedger | None = None,
        usage_budget: UsageBudget | None = None,
    ):
        self.config = config or ProviderConfig.from_env()
        self._transport = transport
        self._usage_ledger = usage_ledger
        self._usage_budget = usage_budget

    def readiness(self) -> dict[str, Any]:
        """Return non-secret readiness information for health checks."""
        return {
            "provider": self.config.provider,
            "enabled": self.config.provider != "disabled",
            "base_url": self.config.base_url if self.config.provider != "disabled" else None,
            "vision_model": self.config.vision_model,
            "reasoning_model": self.config.reasoning_model,
            "fallback_model": self.config.fallback_model,
            "cloud_data_policy": (
                "finance-explicit-consent-only; legal-and-people-local-only"
                if self.config.cloud_domains == ("finance",)
                else "explicit-domain-and-request-consent-only"
            ),
            "allowed_cloud_domains": list(self.config.cloud_domains),
        }

    def usage_status(self) -> dict[str, Any]:
        """Return redacted usage and budget state for local monitoring.

        The monitor must be able to warn before a request is refused, but it
        must never learn the ledger path, API key, prompt, source material or
        provider response.  A damaged ledger is reported as not ready rather
        than being treated as zero usage.
        """
        if self.config.provider == "disabled":
            return {"enabled": False, "controls_ready": True, "status": "not_applicable"}
        if self._usage_ledger is None or self._usage_budget is None:
            return {"enabled": True, "controls_ready": False, "status": "blocked"}
        try:
            summary = self._usage_ledger.usage_summary()
        except UsageLedgerError:
            return {"enabled": True, "controls_ready": False, "status": "blocked"}
        max_calls = self._usage_budget.max_calls
        max_total_tokens = self._usage_budget.max_total_tokens
        entries = int(summary["entries"])
        total_tokens = int(summary["total_tokens"])
        budget_tokens = int(summary.get('budget_tokens', total_tokens))
        unsettled_calls = int(summary.get('unsettled_calls', 0))
        percentages = []
        if max_calls is not None:
            percentages.append(entries / max_calls)
        if max_total_tokens is not None:
            percentages.append(budget_tokens / max_total_tokens)
        usage_ratio = max(percentages, default=0.0)
        status = "critical" if usage_ratio >= 1 else "warning" if usage_ratio >= 0.8 else "pass"
        if unsettled_calls and status == 'pass':
            status = 'warning'
        return {
            "enabled": True,
            "controls_ready": True,
            "status": status,
            "entries": entries,
            "total_tokens": total_tokens,
            "budget_tokens": budget_tokens,
            "unsettled_calls": unsettled_calls,
            "max_calls": max_calls,
            "max_total_tokens": max_total_tokens,
            "remaining_calls": max(0, max_calls - entries) if max_calls is not None else None,
            "remaining_tokens": max(0, max_total_tokens - budget_tokens) if max_total_tokens is not None else None,
            "usage_percent": round(usage_ratio * 100, 1),
            "reserve_tokens": self._usage_budget.reserve_tokens,
        }

    def complete(self, request: ModelRequest) -> GatewayResponse:
        if isinstance(self._usage_ledger, UsageLedger):
            try:
                with self._usage_ledger.call_guard():
                    return self._complete(request)
            except UsageLedgerError:
                raise ProviderResponseError('模型调用台账或预算不可用。') from None
        return self._complete(request)

    def _complete(self, request: ModelRequest) -> GatewayResponse:
        if self.config.provider == "disabled":
            raise ProviderDisabled("模型服务当前未启用。")
        if request.domain not in self.config.cloud_domains:
            if self.config.cloud_domains == ("finance",):
                if request.domain in _DOMAIN_BLOCKED:
                    raise DataPolicyError("合同和人力资料必须保留在本机，当前策略禁止发送云端。")
                raise DataPolicyError("当前仅允许已授权的财务资料使用云模型。")
            raise DataPolicyError("当前职能未包含在已配置的云端授权范围内。")
        if not request.allow_cloud:
            raise DataPolicyError(
                "财务资料发送云端需要请求级明确授权。" if request.domain == "finance"
                else "当前职能资料发送云端需要请求级明确授权。"
            )
        if request.kind == "vision" and not isinstance(request.content, bytes):
            raise ProviderResponseError("视觉请求内容格式无效。")
        if request.kind == "text" and isinstance(request.content, bytes):
            raise ProviderResponseError("文本请求内容格式无效。")
        if len(request.content) > 10 * 1024 * 1024:
            raise ProviderResponseError("请求文件超过大小限制。")
        if request.kind == "vision" and request.mime_type not in {"image/png", "image/jpeg", "image/webp"}:
            raise ProviderResponseError("请先将原件转换为支持的图片格式。")

        model = self.config.vision_model if request.kind == "vision" else self.config.reasoning_model
        if self._usage_budget is not None:
            self._extraction_controls()
            attempts = 2 if request.allow_fallback and self.config.fallback_model != model else 1
            reserve = self._extraction_reserve(self._build_body(request, model))
            if attempts == 2:
                reserve = max(reserve, self._extraction_reserve(self._build_body(request, self.config.fallback_model)))
            try:
                self._usage_budget.check(attempts=attempts, reserve_tokens=reserve)
            except UsageBudgetExceeded:
                raise ProviderResponseError("模型调用预算已用尽。") from None
        try:
            return self._complete_with_model(request, model, attempted_models=(model,))
        except ProviderResponseError as primary_error:
            if isinstance(primary_error, _AccountingFailure):
                raise
            fallback = self.config.fallback_model
            if not request.allow_fallback or fallback == model:
                raise primary_error
            try:
                return self._complete_with_model(
                    request,
                    fallback,
                    attempted_models=(model, fallback),
                    fallback_used=True,
                )
            except ProviderResponseError:
                raise

    def chat(self, domain: str, payload: dict, *, allow_cloud: bool = False,
             max_response_bytes: int = 64 * 1024) -> ChatResponse:
        """One explicitly consented, bounded chat attempt; never retries.

        A failed response can still follow a billable request. A durable
        reservation counts that attempt before transport; absent valid usage
        it stays conservatively reserved, including across process restarts.
        """
        if self.config.provider == 'disabled':
            raise ProviderDisabled('模型服务当前未启用。')
        if domain not in self.config.cloud_domains or allow_cloud is not True:
            raise DataPolicyError('当前职能与本次请求必须同时明确允许云端处理。')
        if (self._usage_ledger is None or self._usage_budget is None
                or self._usage_budget.ledger is not self._usage_ledger):
            raise ProviderResponseError('云端问答必须配置同一调用台账和预算。')
        allowed = {'messages', 'temperature', 'max_tokens', 'response_format', 'model', 'stream'}
        if (type(payload) is not dict or not set(payload).issubset(allowed)
                or type(payload.get('max_tokens')) is not int or not 1 <= payload['max_tokens'] <= 2048
                or payload.get('temperature', 0) != 0 or payload.get('stream', False) is not False
                or payload.get('model', self.config.reasoning_model) != self.config.reasoning_model
                or payload.get('response_format', {'type': 'json_object'}) != {'type': 'json_object'}
                or type(max_response_bytes) is not int or not 1024 <= max_response_bytes <= 64*1024):
            raise ProviderResponseError('云端问答参数超出允许范围。')
        messages = payload.get('messages')
        if (type(messages) is not list or not 1 <= len(messages) <= 32
                or any(type(item) is not dict or set(item) != {'role', 'content'}
                       or item['role'] not in {'system', 'user', 'assistant'}
                       or not isinstance(item['content'], str) or not item['content']
                       for item in messages)):
            raise ProviderResponseError('云端问答消息格式无效。')
        body = {**payload, 'model': self.config.reasoning_model, 'stream': False,
                'temperature': 0, 'messages': [dict(item) for item in messages]}
        result,usage,request_hash = self._audited_chat_exchange(domain,body,max_response_bytes,256*1024)
        try:
            choices = result['choices']
            if type(choices) is not list or len(choices) != 1:
                raise ValueError()
            choice = choices[0]; message = choice['message']
            content = message['content']
            if (choice.get('finish_reason') != 'stop' or message.get('role') != 'assistant'
                    or message.get('tool_calls') or message.get('function_call')
                    or not isinstance(content, str) or not content.strip()
                    or len(content.encode('utf-8')) > max_response_bytes
                    or self.config.api_key in content):
                raise ValueError()
        except (ValueError, KeyError, TypeError, AttributeError, UnicodeError):
            raise ProviderResponseError('模型问答结果未通过结构核对。') from None
        return ChatResponse(content, self.config.reasoning_model, request_hash, usage)

    def chat_tools(self, domain, messages, *, max_tokens=1024, allow_cloud=False):
        """Three selected-case read schemas only, through the same audit controls."""
        if self.config.provider == 'disabled':
            raise ProviderDisabled('模型服务当前未启用。')
        if domain not in self.config.cloud_domains or allow_cloud is not True:
            raise DataPolicyError('当前职能与本次对话必须同时明确允许云端处理。')
        from .harness_chat import payload as build, response as parse
        try:
            body=build(domain,messages,max_tokens,self.config.reasoning_model)
        except (ValueError,TypeError,KeyError):
            raise ProviderResponseError('对话内容未通过核对，请重新开始对话。') from None
        result,usage,digest=self._audited_chat_exchange(domain,body,64*1024,512*1024)
        try:
            message,finish=parse(domain,result,self.config.api_key)
        except (ValueError,TypeError,KeyError,AttributeError,IndexError):
            raise ProviderResponseError('助手未给出可核对的答复，请稍后重试。') from None
        return ToolChatResponse(message,finish,self.config.reasoning_model,digest,usage)

    def _audited_chat_exchange(self,domain,body,max_response_bytes,max_request_bytes):
        if (self._usage_ledger is None or self._usage_budget is None
                or self._usage_budget.ledger is not self._usage_ledger):
            raise ProviderResponseError('模型调用记录或预算尚未配置，请联系管理员。')
        try:
            encoded_body = json.dumps(body, ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')
        except (ValueError, TypeError):
            raise ProviderResponseError('云端问答消息无法验证。') from None
        if len(encoded_body) > max_request_bytes:
            raise ProviderResponseError('云端问答请求超过大小限制。')
        request_hash = hashlib.sha256(domain.encode()+b'\0'+encoded_body).hexdigest()
        reserve = max(self._usage_budget.reserve_tokens, len(encoded_body)+body['max_tokens']+1024)
        try:
            with self._usage_ledger.call_guard():
                self._usage_budget.check(reserve_tokens=reserve)
                attempt = self._usage_ledger.reserve_attempt(request_hash=request_hash, domain=domain,
                    provider=self.config.provider, model=self.config.reasoning_model, reserved_tokens=reserve)
                result = self._chat_exchange(body, min(max_response_bytes, self.config.max_response_bytes))
                usage = self._usage_ledger._settlement_usage(result.get('usage'))
                self._usage_ledger.settle_attempt(attempt, usage)
        except UsageLedgerError:
            raise ProviderResponseError('模型调用台账、预算或实际用量未通过核对。') from None
        return result,usage,request_hash

    def _chat_exchange(self, body, limit):
        deadline = time.monotonic() + self.config.timeout_seconds + 5
        try:
            with httpx.Client(base_url=self.config.base_url, transport=self._transport,
                    headers={'Authorization': f'Bearer {self.config.api_key}'}, trust_env=False,
                    follow_redirects=False, timeout=self.config.timeout_seconds) as client:
                with client.stream('POST', '/chat/completions', json=body) as response:
                    if response.status_code != 200 or response.headers.get('content-type', '').split(';')[0] != 'application/json':
                        raise ProviderResponseError('模型问答服务未返回可验证结果。')
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        if time.monotonic() > deadline or len(raw)+len(chunk) > limit:
                            raise ProviderResponseError('模型问答响应超时或超过大小限制。')
                        raw.extend(chunk)
            result = strict_json_loads(raw)
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except (httpx.HTTPError, ValueError, UnicodeError):
            raise ProviderResponseError('模型问答服务请求或响应未通过核对。') from None

    def _extraction_controls(self):
        # Production from_env always supplies both. Keep the explicit,
        # ledger-only low-level adapter contract; it has no configured budget.
        if self._usage_budget is None:
            return False
        if (not isinstance(self._usage_ledger, UsageLedger)
                or not isinstance(self._usage_budget, UsageBudget)
                or self._usage_budget.ledger is not self._usage_ledger):
            raise _AccountingFailure('模型用量记录未就绪，请联系管理员后重试。')
        return True

    def _extraction_reserve(self, body):
        try:
            # Image URLs contain Base64 transport bytes, not text tokens. Keep
            # the configured image/attempt reservation; include only the text
            # and protocol envelope in the text-size floor. Actual provider
            # usage, when complete and consistent, remains authoritative.
            accounting_body = body
            content = body['messages'][0]['content']
            if isinstance(content, list):
                accounting_body = {**body, 'messages': [{'role': 'user', 'content': [
                    {'type': 'image_url'} if part.get('type') == 'image_url' else part for part in content]}]}
            encoded = json.dumps(accounting_body, ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')
        except (ValueError, TypeError, UnicodeError):
            raise _AccountingFailure('资料暂时无法处理，请检查内容后重试。') from None
        reserve = max(self._usage_budget.reserve_tokens, len(encoded) + body['max_tokens'] + 1024)
        if reserve > 1_000_000:
            raise _AccountingFailure('资料超过本次可处理的范围，请缩小文件后重试。')
        return reserve

    def _complete_with_model(
        self,
        request: ModelRequest,
        model: str,
        *,
        attempted_models: tuple[str, ...],
        fallback_used: bool = False,
    ) -> GatewayResponse:
        body = self._build_body(request, model)
        audited = self._extraction_controls()
        attempt = None
        if audited:
            try:
                reserve = self._extraction_reserve(body)
                # A primary response can report more usage than its reservation;
                # recheck immediately before each explicitly allowed fallback.
                self._usage_budget.check(reserve_tokens=reserve)
                attempt = self._usage_ledger.reserve_attempt(request_hash=_request_hash(request),
                    domain=request.domain, kind=request.kind, provider=self.config.provider,
                    model=model, reserved_tokens=reserve)
            except UsageBudgetExceeded:
                raise _AccountingFailure('模型调用预算已用尽。') from None
            except UsageLedgerError:
                raise _AccountingFailure('模型用量暂时无法核对，请联系管理员后重试。') from None
        headers = {"Authorization": f"Bearer {self.config.api_key}", "Content-Type": "application/json"}
        try:
            kwargs = dict(timeout=self.config.timeout_seconds, trust_env=False, follow_redirects=False)
            if self._transport is not None:
                kwargs["transport"] = self._transport
            with httpx.Client(base_url=self.config.base_url, headers=headers, **kwargs) as client:
                with client.stream("POST", "/chat/completions", json=body) as response:
                    if not 200 <= response.status_code < 300:
                        raise ProviderResponseError(f"模型服务返回错误（HTTP {response.status_code}）。")
                    chunks, size = [], 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > self.config.max_response_bytes:
                            raise ProviderResponseError("模型服务响应超过大小限制。")
                        chunks.append(chunk)
                    raw = b"".join(chunks)
        except httpx.TimeoutException:
            raise ProviderResponseError("模型服务请求超时。") from None
        except httpx.HTTPError:
            raise ProviderResponseError("模型服务网络请求失败。") from None
        try:
            envelope = strict_json_loads(raw)
            if type(envelope) is not dict:
                raise ValueError('invalid envelope')
        except (ValueError, TypeError):
            raise ProviderResponseError("模型服务返回了无法验证的结构。") from None
        try:
            raw_usage = envelope.get("usage")
            if raw_usage is None:
                raw_usage = {}
            if type(raw_usage) is not dict:
                raise ValueError('invalid usage object')
            usage = {name: raw_usage[name] for name in ("prompt_tokens", "completion_tokens", "total_tokens") if name in raw_usage}
            if any(type(count) is not int or not 0 <= count <= 100_000_000 for count in usage.values()):
                raise ValueError("invalid usage")
            complete_usage = {'prompt_tokens', 'completion_tokens', 'total_tokens'} <= usage.keys()
            if complete_usage and usage['total_tokens'] != usage['prompt_tokens'] + usage['completion_tokens']:
                raise ValueError('inconsistent usage')
        except (ValueError, TypeError, KeyError):
            if audited:
                raise _AccountingFailure('模型用量暂时无法核对，请联系管理员后重试。') from None
            raise ProviderResponseError("模型服务返回了无法验证的结构。") from None
        if attempt is not None and complete_usage:
            try:
                # Settle a credible usage even if the extraction content is
                # rejected below. Missing counters keep the durable reservation;
                # never invent prompt/completion values to make it settle.
                self._usage_ledger.settle_attempt(attempt, usage)
            except UsageLedgerError:
                raise _AccountingFailure('模型用量暂时无法核对，请联系管理员后重试。') from None
        try:
            content = envelope["choices"][0]["message"]["content"]
            if isinstance(content, str):
                content = strict_json_loads(content)
            output = ExtractionOutput.model_validate(content)
        except (ValueError, KeyError, TypeError, IndexError, ValidationError):
            raise ProviderResponseError("模型服务返回了无法验证的结构。") from None
        result = GatewayResponse(
            output=output,
            model=model,
            request_hash=_request_hash(request),
            usage=usage,
            attempted_models=attempted_models,
            fallback_used=fallback_used,
        )
        if self._usage_ledger is not None and attempt is None:
            try:
                self._usage_ledger.record(
                    request_hash=result.request_hash,
                    domain=request.domain,
                    kind=request.kind,
                    provider=self.config.provider,
                    model=result.model,
                    attempted_models=result.attempted_models,
                    fallback_used=result.fallback_used,
                    usage=result.usage,
                )
            except UsageLedgerError:
                # Do not return an apparently successful model response that
                # cannot be accounted for.  Never expose path or payload data.
                raise _AccountingFailure("模型调用台账写入失败。") from None
        return result

    @staticmethod
    def _build_body(request: ModelRequest, model: str) -> dict[str, Any]:
        instruction = (
            "仅返回 JSON 对象，不要 Markdown。格式必须为 "
            '{"fields":{"字段名":{"value":...,"confidence":0到1,"evidence":[{"page":1,"text":"原文"}]}'
            '},"warnings":[]}。每个识别字段都必须给出证据原文。'
        )
        if request.kind == "vision":
            encoded = base64.b64encode(request.content).decode("ascii")
            user_content: Any = [
                {"type": "text", "text": f"{instruction}\n{request.prompt}"},
                {"type": "image_url", "image_url": {"url": f"data:{request.mime_type};base64,{encoded}"}},
            ]
        else:
            user_content = f"{instruction}\n{request.prompt}\n待分析文本：\n{request.content}"
        return {
            "model": model,
            "messages": [{"role": "user", "content": user_content}],
            "temperature": 0,
            "max_tokens": 2048,
            "response_format": {"type": "json_object"},
        }


__all__ = [
    "DataPolicyError",
    "Evidence",
    "ExtractedField",
    "ExtractionOutput",
    "GatewayResponse",
    "ModelGateway",
    "ModelGatewayError",
    "ModelRequest",
    "ProviderConfig",
    "ProviderConfigError",
    "ProviderDisabled",
    "ProviderResponseError",
]
