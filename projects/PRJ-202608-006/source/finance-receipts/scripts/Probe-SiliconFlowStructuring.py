"""One bounded SiliconFlow structuring request over a saved visual OCR artifact.

The source artifact is read-only and content addressed.  The probe owns a new,
empty scratch DataRoot containing only a budget ledger and two redacted JSON
markers.  OCR text, structured values, raw responses, hidden reasoning, paths,
and credentials are never written or printed.  There is no retry, fallback,
image request, classification request, receipt runtime, or historical write.
"""

import argparse
import asyncio
import base64
from contextlib import ExitStack
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from time import monotonic
import uuid

from sqlalchemy.orm import Session

from finance_receipts.backup.sqlite_snapshot import (
    lock_path,
    read_bounded_stable_file,
)
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import ProviderUsage
from finance_receipts.providers import siliconflow_ocr as sf
from finance_receipts.providers.base import (
    MAX_PROVIDER_ARTIFACT_BYTES,
    OcrPage,
    ProviderAuthenticationError,
    ProviderPayloadError,
    ProviderRateLimitError,
    ProviderServiceError,
    ProviderTimeoutError,
)
from finance_receipts.providers.budget import BudgetService
from finance_receipts.review.validation import (
    CandidateValidationError,
    parse_ocr_envelope,
)
from finance_receipts.runtime.roots import root_digest, validate_root
from finance_receipts.security.credentials import WindowsCredentialManager


PROBE_SCHEMA = "siliconflow-structuring-probe/v1"
STRUCTURING_MAX_TOKENS = 1536
STRUCTURING_TEMPERATURE = 0
ONE_REQUEST_MAX_USD = sf.usd_cost(
    sf.MAX_BILLABLE_INPUT_TOKENS,
    STRUCTURING_MAX_TOKENS,
    sf.DEFAULT_MODEL,
)
if ONE_REQUEST_MAX_USD != Decimal("0.0264448"):
    raise RuntimeError("structuring probe maximum cost contract changed")
ONE_REQUEST_MAX_FEN = sf.budget_fen(ONE_REQUEST_MAX_USD)
_ARTIFACT_TOP_LEVEL_KEYS = {
    "schema_version",
    "provider",
    "model",
    "responses",
    "cost_estimate",
}
_ARTIFACT_RESPONSE_KEYS = {
    "page_number",
    "body_base64",
    "usage",
    "estimated_usd",
    "budget_fen",
}
_CRITICAL_FIELDS = (
    "currency",
    "document_kind",
    "issue_date",
    "total_fen",
)


def _new_report(*, artifact: bytes, pages: tuple[OcrPage, ...], root: Path) -> dict:
    artifact_digest = sha256(artifact).hexdigest()
    ocr_snapshot = sf._json_bytes(
        {
            "pages": [
                {"page_number": page.page_number, "text": page.text}
                for page in pages
            ]
        }
    )
    return {
        "schema_version": PROBE_SCHEMA,
        "booleans": {
            "automatic_retries": False,
            "fallback_dispatched": False,
            "image_dispatched": False,
            "classification_dispatched": False,
            "thinking_disabled_requested": False,
            "thinking_budget_absent": False,
            "structuring_output_cap_exact": False,
            "structuring_temperature_zero": False,
            "reservation_accepted": False,
            "reservation_active": False,
            "reservation_settled": False,
            "reservation_released": False,
            "provider_request_succeeded": False,
            "finish_reason_stop": False,
            "reasoning_text_returned": False,
            "provider_timeout": False,
            "provider_rate_limited": False,
            "provider_service_unavailable": False,
            "provider_authentication_failed": False,
            "provider_payload_invalid": False,
            "model_identity_valid": False,
            "usage_valid": False,
            "envelope_schema_valid": False,
            "page_numbers_match": False,
            "schema_valid": False,
            "critical_fields_present": False,
            "critical_confidence_at_least_0_90": False,
            "issuer_name_present": False,
            "money_arithmetic_consistent": False,
            "source_artifact_unchanged": False,
            "probe_passed": False,
        },
        "field_names": {
            "populated": [],
            "confidence": [],
            "confidence_at_least_0_90": [],
        },
        "counts": {
            "artifact_bytes": len(artifact),
            "page_count": len(pages),
            "ocr_characters": sum(len(page.text) for page in pages),
            "request_cap": 1,
            "dispatch_attempts": 0,
            "request_bytes": 0,
            "response_bytes": 0,
            "duration_milliseconds": 0,
            "http_status": None,
            "reasoning_tokens": None,
        },
        "hashes": {
            "artifact_sha256": artifact_digest,
            "ocr_text_sha256": sha256(ocr_snapshot).hexdigest(),
            "request_sha256": None,
            "response_sha256": None,
            "data_root_sha256": root_digest(root),
        },
        "usage": {},
        "request_contract": {
            "enable_thinking": False,
            "thinking_budget_present": False,
            "max_tokens": STRUCTURING_MAX_TOKENS,
            "temperature": STRUCTURING_TEMPERATURE,
        },
        "cost": {
            "pricing_checked_on": sf.PRICING_CHECKED_ON,
            "max_estimated_usd": format(ONE_REQUEST_MAX_USD, "f"),
            "reserved_fen": ONE_REQUEST_MAX_FEN,
            "known_actual_usd": None,
            "known_actual_fen": None,
        },
    }


def _write_new_json(path: Path, value: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, sort_keys=True)
        stream.write("\n")


def _read_stable_artifact(path: Path) -> bytes:
    candidate = Path(path)
    if not candidate.is_absolute() or candidate.name in {"", ".", ".."}:
        raise ValueError("provider artifact path must be absolute")
    parent = validate_root(candidate.parent)
    if candidate.parent != parent:
        raise ValueError("provider artifact parent identity changed")
    with ExitStack() as guards:
        for ancestor in (*reversed(parent.parents), parent):
            guards.enter_context(
                lock_path(
                    ancestor,
                    label="structuring probe source directory",
                    directory=True,
                    allow_write_share=True,
                )
            )
        guards.enter_context(
            lock_path(
                candidate,
                label="structuring probe source artifact",
                directory=False,
                allow_write_share=False,
                read_content=True,
            )
        )
        return read_bounded_stable_file(
            parent,
            candidate,
            label="structuring probe source artifact",
            max_bytes=MAX_PROVIDER_ARTIFACT_BYTES,
        )


def _require_content_addressed_path(path: Path, digest: str) -> None:
    if (
        not re.fullmatch(r"[0-9a-f]{64}", digest)
        or path.name != digest
        or path.parent.name != digest[2:4]
        or path.parent.parent.name != digest[:2]
        or path.parent.parent.parent.name != "sha256"
        or path.parent.parent.parent.parent.name != "provider-artifacts"
    ):
        raise ValueError("provider artifact content address is invalid")


def _extract_visual_pages(path: Path) -> tuple[bytes, tuple[OcrPage, ...]]:
    artifact_bytes = _read_stable_artifact(path)
    artifact_digest = sha256(artifact_bytes).hexdigest()
    _require_content_addressed_path(path, artifact_digest)
    artifact = sf._load_json(artifact_bytes)
    if (
        type(artifact) is not dict
        or set(artifact) != _ARTIFACT_TOP_LEVEL_KEYS
        or artifact.get("schema_version") != "provider-raw/v1"
        or artifact.get("provider") != "siliconflow"
        or artifact.get("model") != sf.DEFAULT_MODEL
        or type(artifact.get("cost_estimate")) is not dict
    ):
        raise ValueError("provider raw artifact identity is invalid")
    responses = artifact.get("responses")
    if (
        type(responses) is not list
        or not 1 <= len(responses) <= sf.MAX_PAGES
    ):
        raise ValueError("provider raw artifact page count is invalid")
    pages: list[OcrPage] = []
    for expected_page_number, item in enumerate(responses, start=1):
        if (
            type(item) is not dict
            or set(item) != _ARTIFACT_RESPONSE_KEYS
            or item.get("page_number") != expected_page_number
            or type(item.get("body_base64")) is not str
        ):
            raise ValueError("provider raw artifact response is invalid")
        try:
            raw_response = base64.b64decode(
                item["body_base64"].encode("ascii"), validate=True
            )
        except (UnicodeEncodeError, ValueError):
            raise ValueError("provider raw artifact response is invalid") from None
        response, usage = sf._validated_response(raw_response, sf.DEFAULT_MODEL)
        if item.get("usage") != usage:
            raise ValueError("provider raw artifact usage is inconsistent")
        text = sf._message_content(response, sf.MAX_OCR_TEXT_CHARACTERS)
        pages.append(
            OcrPage(
                page_number=expected_page_number,
                text=text,
                confidence=0.0,
            )
        )
    return artifact_bytes, tuple(pages)


def _require_structuring_request(payload: dict, pages: tuple[OcrPage, ...]) -> bytes:
    if (
        type(payload) is not dict
        or set(payload)
        != {
            "model",
            "messages",
            "response_format",
            "max_tokens",
            "stream",
            "temperature",
            "enable_thinking",
        }
        or payload.get("model") != sf.DEFAULT_MODEL
        or payload.get("response_format") != {"type": "json_object"}
        or type(payload.get("max_tokens")) is not int
        or payload.get("max_tokens") != STRUCTURING_MAX_TOKENS
        or payload.get("stream") is not False
        or type(payload.get("temperature")) is not int
        or payload.get("temperature") != STRUCTURING_TEMPERATURE
        or payload.get("enable_thinking") is not False
    ):
        raise ValueError("structuring probe request boundary is invalid")
    messages = payload.get("messages")
    if (
        type(messages) is not list
        or len(messages) != 2
        or messages[0]
        != {"role": "system", "content": sf.STRUCTURING_SYSTEM_PROMPT}
        or type(messages[1]) is not dict
        or set(messages[1]) != {"role", "content"}
        or messages[1].get("role") != "user"
        or type(messages[1].get("content")) is not str
    ):
        raise ValueError("structuring probe messages are invalid")
    supplied = sf._load_json(messages[1]["content"])
    expected = {
        "untrusted_ocr_pages": [
            {"page_number": page.page_number, "text": page.text}
            for page in pages
        ]
    }
    if supplied != expected:
        raise ValueError("structuring probe input snapshot changed")
    return sf._request_bytes(payload)


def _project_envelope(report: dict, response: dict, page_numbers: tuple[int, ...]) -> None:
    try:
        content = sf._message_content(
            response, sf.MAX_STRUCTURED_CONTENT_CHARACTERS
        )
        envelope = parse_ocr_envelope(content.encode("utf-8", errors="strict"))
        report["booleans"]["envelope_schema_valid"] = True
        report["booleans"]["page_numbers_match"] = (
            envelope.page_numbers == page_numbers
        )
        fields = envelope.fields.model_dump(mode="python")
        populated = sorted(
            name
            for name, value in fields.items()
            if name != "schema_version" and value is not None
        )
        confidence = sorted(envelope.confidence)
        high_confidence = sorted(
            name
            for name, value in envelope.confidence.items()
            if value >= 0.90
        )
        report["field_names"].update(
            populated=populated,
            confidence=confidence,
            confidence_at_least_0_90=high_confidence,
        )
        report["booleans"]["critical_fields_present"] = all(
            fields[name] is not None for name in _CRITICAL_FIELDS
        )
        report["booleans"]["critical_confidence_at_least_0_90"] = all(
            envelope.confidence.get(name, 0.0) >= 0.90
            for name in _CRITICAL_FIELDS
        )
        report["booleans"]["issuer_name_present"] = (
            fields["issuer_name"] is not None
        )
        money = (
            fields["subtotal_fen"],
            fields["tax_fen"],
            fields["total_fen"],
        )
        report["booleans"]["money_arithmetic_consistent"] = (
            all(value is not None for value in money)
            and money[0] + money[1] == money[2]
        )
        sf._structured_body(response, page_numbers)
        report["booleans"]["schema_valid"] = True
    except (CandidateValidationError, UnicodeError, ValueError):
        # Values and raw validation details are intentionally discarded.
        pass


def _refresh_reservation_projection(report: dict, engine, reservation_id: str) -> None:
    with Session(engine) as session:
        usage = session.get(ProviderUsage, reservation_id)
    if usage is None:
        return
    report["booleans"]["reservation_active"] = usage.status == "active"
    report["booleans"]["reservation_settled"] = usage.status == "settled"
    report["booleans"]["reservation_released"] = usage.status == "released"


def run(
    artifact_path: Path,
    data_root: Path,
    *,
    credentials=None,
) -> dict:
    root = validate_root(data_root)
    source = Path(artifact_path)
    if source == root or root in source.parents:
        raise ValueError("source artifact must be outside the scratch DataRoot")
    with ExitStack() as guards:
        for ancestor in (*reversed(root.parents), root):
            guards.enter_context(
                lock_path(
                    ancestor,
                    label="structuring probe scratch directory",
                    directory=True,
                    allow_write_share=True,
                    read_content=True,
                )
            )
        validate_root(root)
        if any(root.iterdir()):
            raise ValueError("structuring probe requires a brand-new empty DataRoot")

        artifact_bytes, pages = _extract_visual_pages(source)
        payload = sf._structuring_payload(pages, sf.DEFAULT_MODEL)
        request_bytes = _require_structuring_request(payload, pages)
        report = _new_report(artifact=artifact_bytes, pages=pages, root=root)
        report["booleans"].update(
            thinking_disabled_requested=payload["enable_thinking"] is False,
            thinking_budget_absent="thinking_budget" not in payload,
            structuring_output_cap_exact=(
                type(payload["max_tokens"]) is int
                and payload["max_tokens"] == STRUCTURING_MAX_TOKENS
            ),
            structuring_temperature_zero=(
                type(payload["temperature"]) is int
                and payload["temperature"] == STRUCTURING_TEMPERATURE
            ),
        )
        report["counts"]["request_bytes"] = len(request_bytes)
        report["hashes"]["request_sha256"] = sha256(request_bytes).hexdigest()
        _write_new_json(root / "structuring-probe-started.json", report)

        engine = None
        reservation_id = None
        try:
            upgrade_database(root)
            engine = create_engine_for_root(root)
            budget = BudgetService(engine)
            request_id = str(uuid.uuid4())
            reservation = budget.reserve(
                max_estimated_fen=ONE_REQUEST_MAX_FEN,
                provider="siliconflow",
                model=sf.DEFAULT_MODEL,
                correlation_id=request_id,
            )
            reservation_id = reservation.reservation_id
            report["booleans"]["reservation_accepted"] = reservation.accepted
            if reservation.accepted:
                try:
                    reader = (
                        credentials
                        if credentials is not None
                        else WindowsCredentialManager()
                    )
                    secret = sf._read_secret(reader)
                except Exception:
                    budget.release(
                        reservation.reservation_id,
                        reason="never_dispatched",
                    )
                else:
                    async def one_dispatch() -> bytes:
                        if report["counts"]["dispatch_attempts"] != 0:
                            raise RuntimeError("structuring probe request cap exceeded")
                        report["counts"]["dispatch_attempts"] = 1
                        return await sf._post(
                            payload,
                            request_id=request_id,
                            secret=secret,
                        )

                    dispatch_started = monotonic()
                    try:
                        raw_response = asyncio.run(one_dispatch())
                        report["booleans"]["provider_request_succeeded"] = True
                        if type(raw_response) is bytes:
                            report["counts"]["response_bytes"] = len(raw_response)
                            report["hashes"]["response_sha256"] = sha256(
                                raw_response
                            ).hexdigest()
                        response, usage = sf._validated_response(
                            raw_response,
                            sf.DEFAULT_MODEL,
                            max_completion_tokens=STRUCTURING_MAX_TOKENS,
                        )
                        report["booleans"]["model_identity_valid"] = True
                        report["booleans"]["usage_valid"] = True
                        report["usage"] = dict(usage)
                        choices = response.get("choices")
                        if (
                            type(choices) is list
                            and len(choices) == 1
                            and type(choices[0]) is dict
                        ):
                            report["booleans"]["finish_reason_stop"] = (
                                choices[0].get("finish_reason") == "stop"
                            )
                            message = choices[0].get("message")
                            reasoning = (
                                message.get("reasoning_content")
                                if type(message) is dict
                                else None
                            )
                            report["booleans"]["reasoning_text_returned"] = (
                                type(reasoning) is str and bool(reasoning.strip())
                            )
                        vendor_usage = response.get("usage")
                        details = (
                            vendor_usage.get("completion_tokens_details")
                            if type(vendor_usage) is dict
                            else None
                        )
                        reasoning_tokens = (
                            details.get("reasoning_tokens")
                            if type(details) is dict
                            else None
                        )
                        if (
                            type(reasoning_tokens) is int
                            and 0 <= reasoning_tokens <= STRUCTURING_MAX_TOKENS
                        ):
                            report["counts"]["reasoning_tokens"] = reasoning_tokens
                        actual_usd = sf.usd_cost(
                            usage["prompt_tokens"],
                            usage["completion_tokens"],
                            sf.DEFAULT_MODEL,
                        )
                        actual_fen = sf.budget_fen(actual_usd)
                        if (
                            actual_usd > ONE_REQUEST_MAX_USD
                            or actual_fen > ONE_REQUEST_MAX_FEN
                        ):
                            raise ProviderPayloadError()
                        report["cost"]["known_actual_usd"] = format(
                            actual_usd, "f"
                        )
                        report["cost"]["known_actual_fen"] = actual_fen
                        # Cost identity is already known.  Settle before field
                        # parsing so a schema-invalid paid answer is not left
                        # active or falsely recorded as zero.
                        budget.settle(
                            reservation.reservation_id,
                            actual_fen=actual_fen,
                        )
                        _project_envelope(
                            report,
                            response,
                            tuple(page.page_number for page in pages),
                        )
                    except Exception as error:
                        # No retry. Unknown identity/usage retains the active
                        # reservation; known validated usage was settled above.
                        if isinstance(error, ProviderTimeoutError):
                            report["booleans"]["provider_timeout"] = True
                        elif isinstance(error, ProviderRateLimitError):
                            report["booleans"]["provider_rate_limited"] = True
                        elif isinstance(error, ProviderServiceError):
                            report["booleans"]["provider_service_unavailable"] = True
                        elif isinstance(error, ProviderAuthenticationError):
                            report["booleans"]["provider_authentication_failed"] = True
                        elif isinstance(error, ProviderPayloadError):
                            report["booleans"]["provider_payload_invalid"] = True
                        diagnostic = getattr(error, "siliconflow_diagnostic", None)
                        if type(diagnostic) is sf.SiliconFlowHttpDiagnostic:
                            report["counts"]["http_status"] = diagnostic.http_status
                    finally:
                        report["counts"]["duration_milliseconds"] = max(
                            0, int((monotonic() - dispatch_started) * 1000)
                        )
            if reservation_id is not None:
                _refresh_reservation_projection(report, engine, reservation_id)
        except Exception:
            if engine is not None and reservation_id is not None:
                try:
                    _refresh_reservation_projection(
                        report, engine, reservation_id
                    )
                except Exception:
                    pass
        finally:
            if engine is not None:
                engine.dispose()

        try:
            after = _read_stable_artifact(source)
            report["booleans"]["source_artifact_unchanged"] = (
                sha256(after).hexdigest()
                == report["hashes"]["artifact_sha256"]
                and len(after) == report["counts"]["artifact_bytes"]
            )
        except Exception:
            report["booleans"]["source_artifact_unchanged"] = False

        report["booleans"]["probe_passed"] = all(
            report["booleans"][name]
            for name in (
                "reservation_accepted",
                "reservation_settled",
                "thinking_disabled_requested",
                "thinking_budget_absent",
                "structuring_output_cap_exact",
                "structuring_temperature_zero",
                "provider_request_succeeded",
                "finish_reason_stop",
                "model_identity_valid",
                "usage_valid",
                "schema_valid",
                "page_numbers_match",
                "critical_fields_present",
                "critical_confidence_at_least_0_90",
                "issuer_name_present",
                "money_arithmetic_consistent",
                "source_artifact_unchanged",
            )
        ) and not report["booleans"]["reasoning_text_returned"] and report[
            "counts"
        ]["reasoning_tokens"] in (None, 0)
        _write_new_json(root / "structuring-probe-summary.json", report)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--data-root", required=True)
    parser.add_argument("--execute", action="store_true", required=True)
    arguments = parser.parse_args()
    try:
        result = run(Path(arguments.artifact), Path(arguments.data_root))
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True))
        raise SystemExit(0 if result["booleans"]["probe_passed"] else 1)
    except Exception:
        print(
            json.dumps(
                {
                    "schema_version": PROBE_SCHEMA,
                    "booleans": {"probe_passed": False},
                    "field_names": {},
                    "counts": {},
                    "hashes": {},
                    "usage": {},
                    "cost": {},
                },
                sort_keys=True,
            )
        )
        raise SystemExit(2)
