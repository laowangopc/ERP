"""Explicit isolated SiliconFlow comparison or one-receipt runtime probe.

Only synthetic registered sources; no forced failures, retries or listener.
Fixed independent allocations: compare 330 + runtime 65 = 395 budget fen.
These are conservative internal units, not exchange rates or account billing.
"""
import argparse
import asyncio
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
import secrets
import sys
import time
import uuid

from argon2 import PasswordHasher
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finance_receipts.backup.sqlite_snapshot import lock_path, read_bounded_stable_file
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import FieldCandidate, Job, LedgerEntry, ProviderCheckpoint, ProviderUsage, Receipt, ReviewVersion
from finance_receipts.providers import siliconflow_ocr as sf
from finance_receipts.providers.glm_flash import (
    CLASSIFICATION_SYSTEM_PROMPT, MAX_CLASSIFIER_OUTPUT_TOKENS, _load_json,
)
from finance_receipts.providers.base import ProviderAuthenticationError, ProviderError, RenderedDocument, RenderedPage
from finance_receipts.providers.budget import BudgetService
from finance_receipts.runtime.roots import validate_root
from finance_receipts.runtime.service import RuntimeService
from finance_receipts.runtime.siliconflow_registry import SiliconFlowSyntheticRegistry
from finance_receipts.security.credentials import CredentialUnavailable, WindowsCredentialManager, SILICONFLOW_API_KEY_ACCOUNT


PROJECT = Path(__file__).absolute().parents[1]
MODELS = (sf.DEFAULT_MODEL, sf.COMPARISON_MODEL)
PRIMARY = sf.DEFAULT_MODEL
CAPS = {"compare": 330, "runtime": 65}
OCR_TRANSCRIBE = "OCR_TRANSCRIBE"
OCR_STRUCTURE = "OCR_STRUCTURE"
CLASSIFY = "CLASSIFY"
RUNTIME_CALL_ORDER = (OCR_TRANSCRIBE, OCR_STRUCTURE, CLASSIFY)
STRUCTURING_MAX_TOKENS = 1536
STRUCTURING_TEMPERATURE = 0
STRUCTURING_MAX_USD = sf.usd_cost(
    sf.MAX_BILLABLE_INPUT_TOKENS,
    STRUCTURING_MAX_TOKENS,
    sf.DEFAULT_MODEL,
)
if STRUCTURING_MAX_USD != Decimal("0.0264448"):
    raise RuntimeError("structuring probe maximum cost contract changed")


class ProbeCredentials:
    """Read only the selected SiliconFlow Vault entry; web auth is ephemeral."""
    def __init__(self):
        self._local = {
            "admin-password-hash": PasswordHasher().hash(secrets.token_urlsafe(32)),
            "session-signing-key": secrets.token_urlsafe(48),
            "harness-api-token": secrets.token_urlsafe(48),
        }

    def get_secret(self, account):
        if account == SILICONFLOW_API_KEY_ACCOUNT:
            return WindowsCredentialManager().get_secret(account)
        if account not in self._local:
            raise CredentialUnavailable("probe account is not allowed")
        return self._local[account]


def write_new(path, payload):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def usage_snapshot(engine):
    with Session(engine) as session:
        return [{"id": row.id, "provider": row.provider, "model": row.model,
                 "status": row.status, "reserved_fen": row.reserved_fen,
                 "actual_fen": row.actual_fen, "correlation_id": row.correlation_id}
                for row in session.scalars(select(ProviderUsage).order_by(ProviderUsage.id))]


def commitment(rows):
    return sum(row["actual_fen"] if row["status"] == "settled" else row["reserved_fen"]
               for row in rows if row["status"] in {"active", "settled"})


def snapshot(engine):
    with Session(engine) as session:
        classifications = []
        for row in session.scalars(select(FieldCandidate).order_by(FieldCandidate.id)):
            classification = json.loads(row.confidence_json).get("classification")
            if type(classification) is dict and classification.get("model") == PRIMARY:
                classifications.append({"model": classification["model"]})
        report = {
            "receipts": [{"id": row.id, "state": row.state, "sha256": row.sha256}
                         for row in session.scalars(select(Receipt).order_by(Receipt.id))],
            "jobs": [{"status": row.status, "attempt": row.attempt}
                     for row in session.scalars(select(Job).where(Job.operation == "OCR").order_by(Job.id))],
            "checkpoints": [{"stage": row.stage, "call_number": row.call_number,
                              "provider": row.provider, "model": row.model, "phase": row.phase,
                              "execution_kind": row.execution_kind, "usage_id": row.usage_id,
                              "correlation_id": row.correlation_id,
                              "failure_code": row.failure_code}
                             for row in session.scalars(select(ProviderCheckpoint).order_by(ProviderCheckpoint.stage, ProviderCheckpoint.call_number))],
            "classifications": classifications,
            "confirmed": session.scalar(select(func.count()).select_from(ReviewVersion)),
            "ledger_entries": session.scalar(select(func.count()).select_from(LedgerEntry)),
        }
    report["usage"] = usage_snapshot(engine)
    return report


def _sources(registry, sample_ids):
    snapshots = {}
    for sample in sample_ids:
        extension = "pdf" if sample == "V201" else "png"
        source = PROJECT / f"fixtures/representative-v2/generated/{sample}/receipt-{sample}.{extension}"
        body = read_bounded_stable_file(PROJECT, source, label="SiliconFlow registered input", max_bytes=1024 * 1024)
        digest = sha256(body).hexdigest()
        registered = registry.lookup(digest)
        if registered is None or registered.sample_id != sample:
            raise ValueError("probe input is not the registered sample")
        snapshots[sample] = (body, digest)
    return snapshots


def _safe_failure(error):
    allowed = {"provider_error", "provider_timeout", "provider_rate_limited", "provider_service_unavailable",
               "provider_authentication_failed", "provider_payload_invalid", "provider_payload_oversized",
               "provider_partial_failure"}
    code = error.code if isinstance(error, ProviderError) else None
    return code if code in allowed else "probe_failed_or_unknown"


def _request_kind(payload):
    """Identify only the three exact request contracts used by this probe."""
    if type(payload) is not dict:
        raise RuntimeError("request payload is not an object")
    model = payload.get("model")
    messages = payload.get("messages")
    if (model not in MODELS or type(messages) is not list
            or payload.get("stream") is not False
            or type(payload.get("temperature")) not in (int, float)):
        raise RuntimeError("request payload contract mismatch")

    common = {"model", "messages", "max_tokens", "stream", "temperature"}
    if len(messages) == 1 and type(messages[0]) is dict:
        message = messages[0]
        content = message.get("content")
        expected_keys = common | ({"enable_thinking"} if model == sf.DEFAULT_MODEL else set())
        if (set(payload) != expected_keys or set(message) != {"role", "content"}
                or message.get("role") != "user" or type(content) is not list
                or len(content) != 2 or any(type(item) is not dict for item in content)
                or set(content[0]) != {"type", "image_url"}
                or content[0].get("type") != "image_url"
                or type(content[0].get("image_url")) is not dict
                or set(content[0]["image_url"]) != {"url", "detail"}
                or type(content[0]["image_url"].get("url")) is not str
                or not content[0]["image_url"]["url"].startswith("data:image/")
                or content[0]["image_url"].get("detail") != "high"
                or content[1] != {"type": "text", "text": sf.OCR_PROMPT}
                or payload.get("max_tokens") != sf.MAX_OCR_OUTPUT_TOKENS
                or payload.get("temperature") != 0
                or (model == sf.DEFAULT_MODEL and payload.get("enable_thinking") is not False)):
            raise RuntimeError("visual transcription request contract mismatch")
        return OCR_TRANSCRIBE

    if len(messages) == 2 and all(type(message) is dict for message in messages):
        system, user = messages
        expected_keys = common | {"response_format"}
        if model == sf.DEFAULT_MODEL:
            expected_keys.add("enable_thinking")
        if (set(payload) != expected_keys
                or set(system) != {"role", "content"}
                or set(user) != {"role", "content"}
                or system.get("role") != "system" or user.get("role") != "user"
                or type(user.get("content")) is not str or not user["content"]
                or payload.get("response_format") != {"type": "json_object"}):
            raise RuntimeError("text request contract mismatch")
        if system.get("content") == sf.STRUCTURING_SYSTEM_PROMPT:
            expected_output = (
                STRUCTURING_MAX_TOKENS
                if model == sf.DEFAULT_MODEL
                else sf.MAX_OCR_OUTPUT_TOKENS
            )
            expected_temperature = (
                STRUCTURING_TEMPERATURE
                if model == sf.DEFAULT_MODEL
                else 0
            )
            if (type(payload.get("max_tokens")) is not int
                    or payload.get("max_tokens") != expected_output
                    or type(payload.get("temperature")) is not int
                    or payload.get("temperature") != expected_temperature
                    or (model == sf.DEFAULT_MODEL
                        and payload.get("enable_thinking") is not False)):
                raise RuntimeError("OCR structuring request contract mismatch")
            return OCR_STRUCTURE
        if system.get("content") == CLASSIFICATION_SYSTEM_PROMPT:
            if (model != sf.DEFAULT_MODEL
                    or payload.get("max_tokens") != MAX_CLASSIFIER_OUTPUT_TOKENS
                    or payload.get("temperature") != 0
                    or payload.get("enable_thinking") is not False):
                raise RuntimeError("classification request contract mismatch")
            return CLASSIFY
    raise RuntimeError("request kind is not allowlisted")


def _durable_stage(call_kind):
    if call_kind in {OCR_TRANSCRIBE, OCR_STRUCTURE}:
        return "OCR"
    if call_kind == CLASSIFY:
        return "CLASSIFY"
    raise RuntimeError("call kind has no durable stage")


def _thinking_mode(payload):
    if "enable_thinking" not in payload:
        return "unspecified"
    return "enabled" if payload["enable_thinking"] is True else "disabled"


async def _measured(original, payload, *, request_id, secret, item, provider):
    """Collect only allowlisted response metadata; never retain content/reasoning."""
    started = time.monotonic()
    if provider == "siliconflow":
        item["thinking_disabled_requested"] = payload.get("enable_thinking") is False
        item["thinking_mode_requested"] = _thinking_mode(payload)
        item["thinking_budget_absent"] = "thinking_budget" not in payload
        item["max_tokens_requested"] = payload.get("max_tokens")
        item["temperature_requested"] = payload.get("temperature")
    try:
        raw = await original(payload, request_id=request_id, secret=secret)
        item["http_status"] = 200
        try:
            body = _load_json(raw)
            actual = body.get("model") if type(body) is dict else None
            item["returned_model"] = actual if actual == item["model"] else "unexpected"
            usage = body.get("usage") if type(body) is dict else None
            reported_usage = {name: usage[name] for name in ("prompt_tokens", "completion_tokens", "total_tokens")
                              if type(usage) is dict and type(usage.get(name)) is int and 0 <= usage[name] <= 300000}
            if reported_usage:
                item["reported_usage"] = reported_usage
            if provider == "siliconflow":
                choices = body.get("choices") if type(body) is dict else None
                choice = choices[0] if type(choices) is list and choices else None
                message = choice.get("message") if type(choice) is dict else None
                reasoning = message.get("reasoning_content") if type(message) is dict else None
                item["reasoning_text_returned"] = type(reasoning) is str and bool(reasoning.strip())
                details = usage.get("completion_tokens_details") if type(usage) is dict else None
                reasoning_tokens = details.get("reasoning_tokens") if type(details) is dict else None
                reasoning_limit = (
                    STRUCTURING_MAX_TOKENS
                    if (item.get("call_kind") == OCR_STRUCTURE
                        and item["model"] == sf.DEFAULT_MODEL)
                    else sf.MAX_OCR_OUTPUT_TOKENS
                )
                if type(reasoning_tokens) is int and 0 <= reasoning_tokens <= reasoning_limit:
                    item["reasoning_tokens"] = reasoning_tokens
                completion_limit = (
                    (STRUCTURING_MAX_TOKENS
                     if item["model"] == sf.DEFAULT_MODEL
                     else sf.MAX_OCR_OUTPUT_TOKENS)
                    if item.get("call_kind") == OCR_STRUCTURE
                    else sf.MAX_OCR_OUTPUT_TOKENS
                )
                _, validated = sf._validated_response(
                    raw,
                    item["model"],
                    max_completion_tokens=completion_limit,
                )
                item["usage"] = validated
                estimated_usd = sf.usd_cost(
                    validated["prompt_tokens"],
                    validated["completion_tokens"],
                    item["model"],
                )
                if (item.get("call_kind") == OCR_STRUCTURE
                        and item["model"] == sf.DEFAULT_MODEL
                        and estimated_usd > STRUCTURING_MAX_USD):
                    raise RuntimeError("structuring request exceeded fixed cost cap")
                item["estimated_usd"] = format(estimated_usd, "f")
                item["known_budget_fen"] = sf.budget_fen(Decimal(item["estimated_usd"]))
                if item.get("call_kind") == OCR_STRUCTURE:
                    try:
                        sf._structured_body(body, (1,))
                    except ProviderError:
                        item["structured_envelope_valid"] = False
                    else:
                        item["structured_envelope_valid"] = True
        except Exception:
            item["response_metadata"] = "unvalidated"
        return raw
    except Exception as error:
        item["error"] = _safe_failure(error)
        diagnostic = getattr(error, "siliconflow_diagnostic", None)
        if type(diagnostic) is sf.SiliconFlowHttpDiagnostic:
            item.update(asdict(diagnostic))
        raise
    finally:
        item["elapsed_seconds"] = round(time.monotonic() - started, 4)


def _score(root, results):
    # This is intentionally the only expectation read and happens after every
    # dispatched request has finished. No expected values enter a provider call.
    expected_path = PROJECT / "fixtures/representative-v2/expectations.json"
    body = read_bounded_stable_file(PROJECT, expected_path, label="post-request offline scoring", max_bytes=128 * 1024)
    expectations = json.loads(body)
    by_id = {row["id"]: row["source_fields"] for row in expectations["samples"]}
    scores = []
    for sample, model, result in results:
        text = "\n".join(page.text for page in result.pages)
        normalized = json.loads(result.normalized_body)["fields"]
        expected = by_id[sample]
        fields = {}
        for name in ("issuer_name", "issue_date", "total_fen", "invoice_number", "subtotal_fen", "tax_fen"):
            value = expected.get(name)
            if value is None:
                continue
            if name.endswith("_fen"):
                visible = format(Decimal(value) / 100, ".2f")
                present = re.search(r"(?<![0-9.])" + re.escape(visible) + r"(?![0-9.])", text) is not None
            else:
                present = re.sub(r"\s+", "", str(value)) in re.sub(r"\s+", "", text)
            fields[name] = {"raw_present": present, "normalized_match": normalized.get(name) == value}
        count = len(fields)
        scores.append({"sample_id": sample, "model": model, "field_count": count, "fields": fields,
                       "raw_presence_rate": sum(row["raw_present"] for row in fields.values()) / count,
                       "normalized_match_rate": sum(row["normalized_match"] for row in fields.values()) / count})
        write_new(root / f"compare-ocr-{sample}-{MODELS.index(model) + 1}.json",
                  {"sample_id": sample, "model": model, "synthetic_ocr_text": text, "normalized_fields": normalized})
    return scores


def _call_metadata_matches(call):
    if type(call) is not dict:
        return False
    model = call.get("model")
    call_kind = call.get("call_kind")
    known = call.get("known_budget_fen")
    usage = call.get("usage")
    expected_output = (
        STRUCTURING_MAX_TOKENS
        if call_kind == OCR_STRUCTURE and model == sf.DEFAULT_MODEL
        else sf.MAX_OCR_OUTPUT_TOKENS
    )
    expected_thinking_mode = (
        "disabled" if model == sf.DEFAULT_MODEL else "unspecified"
    )
    expected_thinking_disabled = model == sf.DEFAULT_MODEL
    if (model not in MODELS or call.get("returned_model") != model
            or type(known) is not int or known < 0
            or type(usage) is not dict
            or set(usage) != {"prompt_tokens", "completion_tokens", "total_tokens"}
            or call.get("reported_usage") != usage
            or call.get("thinking_mode_requested") != expected_thinking_mode
            or call.get("thinking_disabled_requested") is not expected_thinking_disabled
            or (model == sf.DEFAULT_MODEL
                and call.get("reasoning_text_returned") is not False)
            or (model == sf.DEFAULT_MODEL
                and call.get("reasoning_tokens") not in (None, 0))
            or call.get("thinking_budget_absent") is not True
            or type(call.get("max_tokens_requested")) is not int
            or call.get("max_tokens_requested") != expected_output
            or type(call.get("temperature_requested")) is not int
            or call.get("temperature_requested") != 0):
        return False
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    total = usage.get("total_tokens")
    completion_limit = (
        (STRUCTURING_MAX_TOKENS if model == sf.DEFAULT_MODEL
         else sf.MAX_OCR_OUTPUT_TOKENS)
        if call_kind == OCR_STRUCTURE
        else sf.MAX_OCR_OUTPUT_TOKENS
    )
    if (type(prompt) is not int or type(completion) is not int or type(total) is not int
            or not 0 <= prompt <= sf.MAX_INPUT_TOKENS
            or not 0 <= completion <= completion_limit
            or total != prompt + completion):
        return False
    try:
        return sf.budget_fen(sf.usd_cost(prompt, completion, model)) == known
    except Exception:
        return False


def _comparison_settlement_matches(usages, calls):
    if type(usages) is not list or type(calls) is not list or len(usages) != 4 or len(calls) != 8:
        return False
    usage_by_id = {}
    for usage in usages:
        if (type(usage) is not dict or type(usage.get("id")) is not str
                or usage["id"] in usage_by_id):
            return False
        usage_by_id[usage["id"]] = usage
    consumed = 0
    for usage_id, usage in usage_by_id.items():
        grouped = [call for call in calls if type(call) is dict and call.get("usage_id") == usage_id]
        if ([call.get("call_kind") for call in grouped] != [OCR_TRANSCRIBE, OCR_STRUCTURE]
                or not all(_call_metadata_matches(call) for call in grouped)
                or grouped[1].get("structured_envelope_valid") is not True):
            return False
        first = grouped[0]
        if any((call.get("sample_id"), call.get("model"), call.get("request_id"), call.get("reserved_fen")) !=
               (first.get("sample_id"), first.get("model"), first.get("request_id"), first.get("reserved_fen"))
               for call in grouped):
            return False
        known = sum(call["known_budget_fen"] for call in grouped)
        if ((usage.get("provider"), usage.get("model"), usage.get("status"),
                usage.get("correlation_id"), usage.get("reserved_fen"), usage.get("actual_fen")) !=
                ("siliconflow", first.get("model"), "settled", first.get("request_id"),
                 first.get("reserved_fen"), known)
                or type(usage.get("reserved_fen")) is not int
                or not 0 <= known <= usage["reserved_fen"]):
            return False
        consumed += len(grouped)
    return consumed == len(calls)


def _compare(root, credentials, registry, sources):
    upgrade_database(root)
    engine = create_engine_for_root(root)
    budget = BudgetService(engine)
    calls, results = [], []
    original = sf._post
    seen = set()
    selected = None
    estimates = {}
    documents = {sample: RenderedDocument(sample_id=sample, pages=(RenderedPage(page_number=1, media_type="image/png", content=body),))
                 for sample, (body, _) in sources.items()}
    for sample, document in documents.items():
        for model in MODELS:
            estimates[(sample, model)] = sf.SiliconFlowOcrProvider(credentials, model=model).estimate_max_cost_fen(document)
    if sum(estimates.values()) > CAPS["compare"]:
        engine.dispose()
        raise ValueError("planned compare calls exceed fixed allocation")

    async def measured(payload, *, request_id, secret):
        pair = selected
        call_kind = _request_kind(payload)
        prior = [call["call_kind"] for call in calls
                 if (call["sample_id"], call["model"]) == pair] if pair is not None else []
        expected = OCR_TRANSCRIBE if not prior else OCR_STRUCTURE if prior == [OCR_TRANSCRIBE] else None
        identity = (*pair, call_kind) if pair is not None else None
        if (pair is None or expected is None or call_kind != expected or identity in seen
                or len(calls) >= 8 or payload.get("model") != pair[1]):
            raise RuntimeError("compare call cap or model mismatch")
        rows = usage_snapshot(engine)
        active = [row for row in rows if row["correlation_id"] == request_id and row["model"] == pair[1] and row["status"] == "active"]
        if len(active) != 1 or commitment(rows) > CAPS["compare"]:
            raise RuntimeError("compare has no committed bounded reservation")
        seen.add(identity)
        item = {"sample_id": pair[0], "call_kind": call_kind,
                "model": pair[1], "request_id": request_id,
                "usage_id": active[0]["id"], "reserved_fen": active[0]["reserved_fen"],
                "source_sha256": sources[pair[0]][1], "http_status": None}
        calls.append(item)
        return await _measured(original, payload, request_id=request_id, secret=secret, item=item, provider="siliconflow")

    stop = False
    failure = None
    sf._post = measured
    try:
        for sample, document in documents.items():
            for model in MODELS:
                selected = (sample, model)
                correlation = str(uuid.uuid4())
                if commitment(usage_snapshot(engine)) + estimates[selected] > CAPS["compare"]:
                    failure, stop = "mode_budget_exhausted", True
                    break
                try:
                    reservation = budget.reserve(max_estimated_fen=estimates[selected], provider="siliconflow", model=model, correlation_id=correlation)
                    if not reservation.accepted:
                        raise RuntimeError("compare reservation rejected")
                    provider = sf.SiliconFlowOcrProvider(credentials, model=model)
                    result = asyncio.run(provider.recognize(document, correlation))
                    budget.settle(reservation.reservation_id, actual_fen=result.actual_cost_fen)
                    results.append((sample, model, result))
                except Exception as error:
                    failure = _safe_failure(error)
                    if isinstance(error, ProviderAuthenticationError):
                        stop = True
                        break
            if stop:
                break
    finally:
        sf._post = original
    try:
        try:
            scores = _score(root, results)
        except Exception:
            # Requests and settlements have already happened. Retain their
            # safe record even if local scoring/its private artifact fails;
            # never turn a post-dispatch failure into a retryable setup error.
            scores = []
            failure = "offline_scoring_failed"
        usage = usage_snapshot(engine)
        settled = _comparison_settlement_matches(usage, calls)
        return {"calls": calls, "comparisons": scores, "usage": usage,
                "scoring_scope": "two fixed synthetic PNGs only; raw value presence and normalized field equality are not population accuracy",
                "request_cap": 8, "fees_settled": settled, "probe_passed": len(results) == 4 and settled and failure is None,
                "error": failure, "auth_stopped": stop and failure == "provider_authentication_failed"}
    finally:
        engine.dispose()


def _runtime_dispatch_binding(engine, *, stage, model, request_id):
    """Bind one pending HTTP dispatch to its exact durable checkpoint usage."""
    state = snapshot(engine)
    checkpoints = [row for row in state["checkpoints"]
                   if row["stage"] == stage and row["call_number"] == 1]
    if len(checkpoints) != 1:
        raise RuntimeError("runtime dispatch has no unique checkpoint")
    checkpoint = checkpoints[0]
    if (checkpoint["provider"], checkpoint["model"], checkpoint["phase"],
            checkpoint["execution_kind"], checkpoint["correlation_id"]) != (
            "siliconflow", model, "DISPATCHED", "PAID", request_id):
        raise RuntimeError("runtime dispatch checkpoint identity mismatch")
    usage_id = checkpoint["usage_id"]
    usages = [row for row in state["usage"] if row["id"] == usage_id]
    if len(usages) != 1:
        raise RuntimeError("runtime dispatch has no unique checkpoint usage")
    usage = usages[0]
    if ((usage["provider"], usage["model"], usage["status"], usage["correlation_id"])
            != ("siliconflow", model, "active", request_id)
            or type(usage["reserved_fen"]) is not int or usage["reserved_fen"] <= 0
            or usage["actual_fen"] != 0):
        raise RuntimeError("runtime dispatch usage identity mismatch")
    reserved = [row.get("reserved_fen") for row in state["usage"]]
    if any(type(value) is not int or value < 0 for value in reserved) or sum(reserved) > CAPS["runtime"]:
        raise RuntimeError("runtime dispatch exceeds its fixed allocation")
    return usage_id, usage["reserved_fen"]


def _runtime_settlement_matches(state, calls):
    """Fail closed unless every stage settles its own exact checkpoint usage."""
    if (type(state) is not dict or type(calls) is not list or len(calls) != 3
            or any(type(call) is not dict for call in calls)
            or [call.get("call_kind") for call in calls] != list(RUNTIME_CALL_ORDER)):
        return False
    checkpoints = state.get("checkpoints")
    usages = state.get("usage")
    if type(checkpoints) is not list or type(usages) is not list or len(checkpoints) != 2 or len(usages) != 2:
        return False
    usage_by_id = {}
    for usage in usages:
        if type(usage) is not dict or type(usage.get("id")) is not str or usage["id"] in usage_by_id:
            return False
        usage_by_id[usage["id"]] = usage
    checkpoint_by_stage = {}
    for checkpoint in checkpoints:
        if (type(checkpoint) is not dict or checkpoint.get("stage") not in {"OCR", "CLASSIFY"}
                or checkpoint["stage"] in checkpoint_by_stage or checkpoint.get("call_number") != 1):
            return False
        checkpoint_by_stage[checkpoint["stage"]] = checkpoint
    for stage, expected_count in (("OCR", 2), ("CLASSIFY", 1)):
        grouped = [call for call in calls if type(call) is dict and call.get("stage") == stage]
        if len(grouped) != expected_count or not all(_call_metadata_matches(call) for call in grouped):
            return False
        if stage == "OCR" and grouped[1].get("structured_envelope_valid") is not True:
            return False
        first = grouped[0]
        usage_id = first.get("usage_id")
        model = first.get("model")
        request_id = first.get("request_id")
        reserved = first.get("reserved_fen")
        if (model != sf.DEFAULT_MODEL or type(usage_id) is not str
                or type(request_id) is not str or type(reserved) is not int or reserved <= 0
                or any((call.get("usage_id"), call.get("model"), call.get("request_id"), call.get("reserved_fen")) !=
                       (usage_id, model, request_id, reserved) for call in grouped)):
            return False
        known = sum(call["known_budget_fen"] for call in grouped)
        checkpoint = checkpoint_by_stage[stage]
        if ((checkpoint.get("usage_id"), checkpoint.get("provider"), checkpoint.get("model"),
                checkpoint.get("phase"), checkpoint.get("execution_kind"),
                checkpoint.get("correlation_id"), checkpoint.get("failure_code")) !=
                (usage_id, "siliconflow", model, "APPLIED", "PAID", request_id, None)):
            return False
        usage = usage_by_id.get(usage_id)
        if (usage is None
                or (usage.get("provider"), usage.get("model"), usage.get("status"),
                    usage.get("correlation_id"), usage.get("actual_fen")) !=
                   ("siliconflow", model, "settled", request_id, known)
                or type(usage.get("reserved_fen")) is not int
                or usage["reserved_fen"] != reserved
                or not 0 <= known <= reserved):
            return False
    return set(usage_by_id) == {row["usage_id"] for row in calls}


def _runtime(root, credentials, registry, sources):
    body, digest = sources["V201"]
    calls, runtime_errors = [], []
    original_sf = sf._post
    first = reopened = None
    runtime = None
    no_redispatch = False
    dispatch_attempts = 0
    failure = None

    def guard(payload, request_id):
        nonlocal dispatch_attempts
        dispatch_attempts += 1
        model = payload.get("model")
        call_kind = _request_kind(payload)
        expected = RUNTIME_CALL_ORDER[len(calls)] if len(calls) < len(RUNTIME_CALL_ORDER) else None
        stage = _durable_stage(call_kind)
        if model != sf.DEFAULT_MODEL or call_kind != expected:
            raise RuntimeError("runtime call cap or model mismatch")
        usage_id, reserved_fen = _runtime_dispatch_binding(
            runtime.engine, stage=stage, model=model, request_id=request_id)
        item = {"sample_id": "V201", "stage": stage, "call_kind": call_kind,
                "model": model, "request_id": request_id,
                "usage_id": usage_id, "reserved_fen": reserved_fen,
                "source_sha256": digest, "http_status": None}
        calls.append(item)
        return item

    async def measured_sf(payload, *, request_id, secret):
        item = guard(payload, request_id)
        return await _measured(original_sf, payload, request_id=request_id, secret=secret, item=item, provider="siliconflow")

    sf._post = measured_sf
    try:
        with RuntimeService(root, credentials=credentials, registry=registry, execution_kind="PAID") as runtime:
            with lock_path(root / "inbox", label="SiliconFlow probe inbox", directory=True, allow_write_share=True, read_content=True):
                with (root / "inbox/receipt-V201.pdf").open("xb") as destination:
                    destination.write(body)
            runtime.tick()
            runtime_errors.append(runtime.last_error)
            first = snapshot(runtime.engine)
        count = dispatch_attempts
        with RuntimeService(root, credentials=credentials, registry=registry, execution_kind="PAID") as runtime:
            runtime.tick()
            runtime_errors.append(runtime.last_error)
            reopened = snapshot(runtime.engine)
        no_redispatch = dispatch_attempts == count
    except Exception:
        failure = "runtime_probe_failed_or_unknown"
    finally:
        sf._post = original_sf
    try:
        stable = (first is not None and first == reopened and no_redispatch and failure is None
                  and runtime_errors == [None, None] and first["confirmed"] == first["ledger_entries"] == 0
                  and len(first["receipts"]) == len(first["jobs"]) == 1 and first["receipts"][0]["sha256"] == digest
                  and all(row["execution_kind"] == "PAID" for row in first["checkpoints"]))
        phases = [(row["stage"], row["call_number"], row["model"], row["phase"])
                  for row in first["checkpoints"]] if first else []
        ocr_calls = [row for row in calls if row.get("stage") == "OCR"]
        ocr = (("OCR", 1, sf.DEFAULT_MODEL, "APPLIED") in phases
               and [row.get("call_kind") for row in ocr_calls] == [OCR_TRANSCRIBE, OCR_STRUCTURE]
               and all(row.get("returned_model") == sf.DEFAULT_MODEL
                       and type(row.get("known_budget_fen")) is int for row in ocr_calls)
               and ocr_calls[1].get("structured_envelope_valid") is True)
        candidate = bool(stable and ocr and first["receipts"][0]["state"] == "REVIEW_REQUIRED"
                         and first["jobs"][0]["status"] == "COMPLETED"
                         and [row for row in phases if row[0] == "CLASSIFY"] == [("CLASSIFY", 1, PRIMARY, "APPLIED")]
                         and first["classifications"] == [{"model": PRIMARY}])
        settled = _runtime_settlement_matches(first, calls)
    except Exception:
        stable = ocr = candidate = settled = False
        failure = failure or "runtime_evidence_failed_or_unknown"
    if not candidate or not settled:
        failure = failure or "runtime_probe_incomplete"
    return {"calls": calls, "source_sha256": digest, "request_cap": 3,
            "first": first, "reopened": reopened, "runtime_errors": runtime_errors,
            "no_redispatch": no_redispatch, "dispatch_attempts": dispatch_attempts, "ocr_succeeded": bool(ocr),
            "classification_candidate_available": candidate, "fees_settled": settled,
            "probe_passed": bool(candidate and settled), "error": failure,
            "forced_overload": False, "fallback_used": False}


def run(root, *, mode, credentials=None):
    if type(mode) is not str or mode not in CAPS:
        raise ValueError("probe mode must be compare or runtime")
    root = validate_root(root)
    with ExitStack() as guards:
        for path in (*reversed(root.parents), root):
            guards.enter_context(lock_path(path, label="SiliconFlow probe directory", directory=True, allow_write_share=True, read_content=True))
        validate_root(root)
        if any(root.iterdir()):
            raise ValueError("probe requires a new empty directory")
        write_new(root / "siliconflow-probe-started.json", {"mode": mode, "utc": datetime.now(timezone.utc).isoformat(), "budget_cap_fen": CAPS[mode]})
        selected_credentials = credentials if credentials is not None else ProbeCredentials()
        registry = SiliconFlowSyntheticRegistry(selected_credentials)
        sources = _sources(registry, ("V203", "V209") if mode == "compare" else ("V201",))
        result = (_compare if mode == "compare" else _runtime)(root, selected_credentials, registry, sources)
        report = {"schema_version": "siliconflow-probe/v1", "utc": datetime.now(timezone.utc).isoformat(),
                  "mode": mode, "synthetic_only": True, "automatic_retries": False, "http_listener_started": False,
                  "budget_cap_fen": CAPS[mode], "combined_allocations_fen": sum(CAPS.values()),
                  "pricing_checked_on": sf.PRICING_CHECKED_ON,
                  "default_model_structuring_contract": {
                      "enable_thinking": False,
                      "thinking_budget_present": False,
                      "max_tokens": STRUCTURING_MAX_TOKENS,
                      "temperature": STRUCTURING_TEMPERATURE,
                      "max_estimated_usd": format(STRUCTURING_MAX_USD, "f"),
                  },
                  "budget_scope": "fixed independent allocation; not global account budget control",
                  "cost_basis": "USD token estimate times 10 times 100, ceil; internal budget only, not an FX quote or CNY invoice",
                  **result}
        write_new(root / "siliconflow-probe-summary.json", report)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=tuple(CAPS), required=True)
    parser.add_argument("--execute", action="store_true", required=True)
    parser.add_argument("--data-root", required=True)
    arguments = parser.parse_args()
    try:
        report = run(Path(arguments.data_root), mode=arguments.mode)
        # The summary contains allowlisted metadata only; private OCR artifacts
        # are deliberately omitted from both this projection and all logs.
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
        sys.exit(0 if report["probe_passed"] else 1)
    except Exception:
        print('{"probe_passed":false,"error":"probe_setup_failed_or_unknown"}')
        sys.exit(2)
