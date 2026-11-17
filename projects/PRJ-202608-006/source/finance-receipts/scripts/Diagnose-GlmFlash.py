"""One explicit classifier diagnostic; no receipt runtime or automatic retry."""

import argparse
import asyncio
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys
import uuid

from finance_receipts.backup.sqlite_snapshot import lock_path
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.providers import glm_flash
from finance_receipts.providers.base import DocumentKind, ProviderError
from finance_receipts.providers.budget import BudgetService
from finance_receipts.runtime.roots import validate_root
from finance_receipts.security.credentials import WindowsCredentialManager


SYNTHETIC_TEXT = "合成诊断样本，不是真实票据。火车票：合成站甲至合成站乙，票价10元。"
CANDIDATES = (DocumentKind.TRANSPORT, DocumentKind.OTHER)


def write_new_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def run(root, *, credentials=None, fallback_only=False):
    if type(fallback_only) is not bool:
        raise TypeError("diagnostic model selection must be a fixed flag")
    root = validate_root(root)
    # On the target Windows host, hold no-delete handles throughout the empty
    # check, DB migration, network request and summary write. A root/ancestor
    # rename or junction replacement must not redirect this isolated probe.
    with ExitStack() as stack:
        for ancestor in (*reversed(root.parents), root):
            stack.enter_context(lock_path(
                ancestor, label="diagnostic directory", directory=True,
                allow_write_share=True, read_content=True,
            ))
        validate_root(root)
        return _run_locked(root, credentials=credentials, fallback_only=fallback_only)


def _run_locked(root, *, credentials=None, fallback_only=False):
    if any(root.iterdir()):
        raise ValueError("diagnostic requires a new empty directory")
    request_id = str(uuid.uuid4())
    chosen_model = glm_flash.GLM_FALLBACK_CLASSIFIER_MODEL if fallback_only else glm_flash.GLM_CLASSIFIER_MODEL
    summary = {
        "schema_version": "glm-classifier-diagnostic/v1",
        "utc": datetime.now(timezone.utc).isoformat(),
        "model": chosen_model,
        "model_role": "standalone_fallback_diagnostic" if fallback_only else "primary_diagnostic",
        "request_id": request_id,
        "input_sha256": sha256(SYNTHETIC_TEXT.encode("utf-8")).hexdigest(),
        "synthetic_text_only": True,
        "request_cap": 1,
        "dispatch_attempts": 0,
        "automatic_retries": False,
        "http_listener_started": False,
        "receipt_runtime_opened": False,
        "budget_scope": "separate_one_request_diagnostic_not_global_account_budget",
        "outcome": "started",
        "http_status": None,
        "diagnostic": None,
        "known_actual_fen": None,
    }
    # Exclusive marker makes interrupted runs non-resumable: never redispatch.
    write_new_json(root / "diagnostic-started.json", summary)
    upgrade_database(root)
    engine = create_engine_for_root(root)
    original_post = glm_flash._post
    reservation = None

    async def one_post(payload, *, request_id, secret):
        if (summary["dispatch_attempts"] != 0
                or payload.get("model") != chosen_model):
            raise RuntimeError("diagnostic request limit or model mismatch")
        summary["dispatch_attempts"] = 1
        raw = await original_post(payload, request_id=request_id, secret=secret)
        summary["http_status"] = 200
        try:
            body = glm_flash._load_json(raw)
            summary["returned_model"] = chosen_model if body.get("model") == chosen_model else "unexpected"
            usage = body.get("usage")
            summary["usage"] = {k:usage[k] for k in ("prompt_tokens","completion_tokens","total_tokens")
                                if type(usage) is dict and type(usage.get(k)) is int and 0 <= usage[k] <= 100000}
            final = glm_flash._message_content(body,4096)
            summary["final_format"] = "fenced" if final.lstrip().startswith("```") else "non_json"
            parsed = glm_flash._load_json(final)
            if type(parsed) is dict and set(parsed) == {"document_kind","confidence"}:
                summary["final_format"] = "classification_json"
        except Exception:
            summary.setdefault("final_format","invalid_envelope")
        return raw

    try:
        classifier_type = glm_flash.Glm41ThinkingClassifier if fallback_only else glm_flash.GlmClassifier
        classifier = classifier_type(
            credentials if credentials is not None else WindowsCredentialManager()
        )
        budget = BudgetService(engine)
        reservation = budget.reserve(
            max_estimated_fen=classifier.estimate_max_cost_fen(SYNTHETIC_TEXT, CANDIDATES),
            provider="zhipu", model=chosen_model,
            correlation_id=request_id,
        )
        if not reservation.accepted:
            raise RuntimeError("diagnostic budget rejected")
        glm_flash._post = one_post
        result = asyncio.run(classifier.classify(SYNTHETIC_TEXT, CANDIDATES, request_id))
        # Only the unmodified classifier's exact-model/usage/schema validation
        # permits zero-cost settlement. Error/unknown responses stay reserved.
        reservation = budget.settle(reservation.reservation_id, actual_fen=result.actual_cost_fen)
        summary["known_actual_fen"] = result.actual_cost_fen
        summary["document_kind"] = result.document_kind.value
        summary["outcome"] = "classification_succeeded"
    except Exception as error:
        summary["outcome"] = "failed_or_unknown"
        summary["error_code"] = error.code if isinstance(error, ProviderError) else "diagnostic_error"
        diagnostic = getattr(error, "glm_diagnostic", None)
        if type(diagnostic) is glm_flash.GlmHttpDiagnostic:
            summary["diagnostic"] = asdict(diagnostic)
            summary["http_status"] = diagnostic.http_status
        # No raw error strings/tracebacks/locals or vendor messages are written.
    finally:
        glm_flash._post = original_post
        engine.dispose()
    if reservation is not None:
        summary["reservation"] = asdict(reservation)
    write_new_json(root / "diagnostic-summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", required=True)
    parser.add_argument("--data-root", required=True)
    parser.add_argument("--fallback-only", action="store_true", help="One independent backup-model probe; does not resume receipt jobs")
    arguments = parser.parse_args()
    try:
        report = run(Path(arguments.data_root), fallback_only=arguments.fallback_only)
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
        sys.exit(0 if report["outcome"] == "classification_succeeded" else 1)
    except Exception:
        print('{"outcome":"diagnostic_setup_failed"}')
        sys.exit(2)
