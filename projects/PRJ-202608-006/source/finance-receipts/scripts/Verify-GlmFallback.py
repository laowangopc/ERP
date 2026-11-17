"""One genuine synthetic receipt chain; no forced overload, <=3 model calls."""
import argparse
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import runpy
import sys

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finance_receipts.backup.sqlite_snapshot import lock_path, read_bounded_stable_file
from finance_receipts.persistence.models import FieldCandidate, Job, LedgerEntry, ProviderCheckpoint, ProviderUsage, Receipt, ReviewVersion
from finance_receipts.providers import glm_flash
from finance_receipts.runtime.glm_registry import GlmSyntheticRegistry
from finance_receipts.runtime.roots import validate_root
from finance_receipts.runtime.service import RuntimeService

MODELS = (glm_flash.GLM_OCR_MODEL, glm_flash.GLM_CLASSIFIER_MODEL, glm_flash.GLM_FALLBACK_CLASSIFIER_MODEL)


def write_new(path, payload):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def snapshot(engine):
    with Session(engine) as session:
        return {
            "receipts": [{"id": r.id, "state": r.state, "sha256": r.sha256} for r in session.scalars(select(Receipt))],
            "jobs": [{"status": r.status, "attempt": r.attempt} for r in session.scalars(select(Job).where(Job.operation == "OCR"))],
            "checkpoints": [{"stage": r.stage, "call_number": r.call_number, "model": r.model,
                             "phase": r.phase, "usage_id": r.usage_id, "failure_code": r.failure_code}
                            for r in session.scalars(select(ProviderCheckpoint).order_by(ProviderCheckpoint.stage, ProviderCheckpoint.call_number))],
            "usage": [{"model": r.model, "status": r.status, "reserved_fen": r.reserved_fen, "actual_fen": r.actual_fen}
                      for r in session.scalars(select(ProviderUsage).order_by(ProviderUsage.model))],
            "classifications": [json.loads(r.confidence_json).get("classification")
                                for r in session.scalars(select(FieldCandidate))],
            "confirmed": session.scalar(select(func.count()).select_from(ReviewVersion)),
            "ledger_entries": session.scalar(select(func.count()).select_from(LedgerEntry)),
        }


def run(root, *, credentials=None):
    root = validate_root(root)
    with ExitStack() as guards:
        for path in (*reversed(root.parents), root):
            guards.enter_context(lock_path(path, label="fallback probe directory", directory=True,
                allow_write_share=True, read_content=True))
        validate_root(root)
        if any(root.iterdir()):
            raise ValueError("probe requires a new empty directory")
        write_new(root / "fallback-probe-started.json", {"utc":datetime.now(timezone.utc).isoformat(),"model_call_cap":3})
        return _run_locked(root, credentials=credentials)


def _run_locked(root, *, credentials):
    project = Path(__file__).resolve().parents[1]
    source = project / "fixtures/representative-v2/generated/V201/receipt-V201.pdf"
    if credentials is None:
        # Existing helper reads only the explicitly selected Zhipu Vault entry;
        # unused web/Harness credentials are random in-memory test values.
        credentials = runpy.run_path(str(project / "scripts/Verify-GlmSynthetic.py"))["ProbeCredentials"]()
    registry = GlmSyntheticRegistry(credentials)
    source_bytes = read_bounded_stable_file(project, source, label="fallback probe input", max_bytes=1024*1024)
    digest = sha256(source_bytes).hexdigest()
    if registry.lookup(digest) is None or registry.lookup(digest).sample_id != "V201":
        raise ValueError("probe source is not registered V201")
    calls = []
    original_post = glm_flash._post

    async def measured_post(payload, *, request_id, secret):
        model = payload.get("model")
        if model not in MODELS or len(calls) >= 3 or any(c["model"] == model for c in calls):
            raise RuntimeError("probe model call limit reached")
        if model == MODELS[2] and not any(c["model"] == MODELS[1] and c.get("business_code") == "1305" for c in calls):
            raise RuntimeError("probe fallback has no real overload evidence")
        item = {"model": model, "request_id": request_id, "http_status": None}
        calls.append(item)
        try:
            raw = await original_post(payload, request_id=request_id, secret=secret)
            item["http_status"] = 200
            try:
                response = glm_flash._load_json(raw)
                actual = response.get("model") if type(response) is dict else None
                item["returned_model"] = actual if actual in MODELS else "unexpected"
                usage = response.get("usage") if type(response) is dict else None
                item["usage"] = {k:usage[k] for k in ("prompt_tokens","completion_tokens","total_tokens")
                                 if type(usage) is dict and type(usage.get(k)) is int and 0 <= usage[k] <= 100000}
                if model != MODELS[0]:
                    # Shape-only compatibility diagnostics for the older SKU;
                    # never save final text or hidden reasoning in the report.
                    try:
                        final = glm_flash._message_content(response, 4096)
                        item["final_format"] = "fenced" if final.lstrip().startswith("```") else "non_json"
                        parsed = glm_flash._load_json(final)
                        if type(parsed) is dict and set(parsed) == {"document_kind","confidence"}:
                            item["final_format"] = "classification_json"
                    except Exception:
                        item.setdefault("final_format", "invalid_envelope")
            except Exception:
                item["metadata"] = "unavailable"
            return raw
        except Exception as error:
            diagnostic = getattr(error, "glm_diagnostic", None)
            if type(diagnostic) is glm_flash.GlmHttpDiagnostic:
                item.update(asdict(diagnostic))
            else:
                item["error"] = "request_failed_or_unknown"
            raise

    glm_flash._post = measured_post
    first = reopened = None
    no_redispatch = False
    failure = None
    runtime_errors = []
    try:
        with RuntimeService(root, credentials=credentials, registry=registry, execution_kind="PAID") as runtime:
            with lock_path(root / "inbox", label="probe inbox", directory=True,
                           allow_write_share=True, read_content=True):
                with (root / "inbox/receipt-V201.pdf").open("xb") as destination:
                    destination.write(source_bytes)
            runtime.tick()
            runtime_errors.append(runtime.last_error)
            first = snapshot(runtime.engine)
        count = len(calls)
        with RuntimeService(root, credentials=credentials, registry=registry, execution_kind="PAID") as runtime:
            runtime.tick()
            runtime_errors.append(runtime.last_error)
            reopened = snapshot(runtime.engine)
        no_redispatch = len(calls) == count
    except Exception:
        failure = "runtime_probe_failed_or_unknown"
    finally:
        glm_flash._post = original_post
    fallback_succeeded = (first is not None and len(calls) == 3 and calls[0].get("returned_model") == MODELS[0]
        and calls[1].get("business_code") == "1305" and calls[2].get("returned_model") == MODELS[2]
        and len(first["classifications"]) == 1 and first["classifications"][0] is not None
        and first["classifications"][0]["model"] == MODELS[2]
        and len(first['receipts']) == 1 and first['receipts'][0]['sha256'] == digest
        and first['receipts'][0]['state'] == 'REVIEW_REQUIRED'
        and len(first['jobs']) == 1 and first['jobs'][0]['status'] == 'PAUSED_RECONCILE'
        and [(r['model'],r['phase']) for r in first['checkpoints'] if r['stage']=='OCR'] == [(MODELS[0],'APPLIED')]
        and runtime_errors == [None,None]
        and [(r['call_number'],r['model'],r['phase']) for r in first['checkpoints'] if r['stage']=='CLASSIFY'] ==
            [(1,MODELS[1],'PAUSED_RECONCILE'),(2,MODELS[2],'APPLIED')]
        and sorted((r['model'],r['status'],r['reserved_fen'],r['actual_fen']) for r in first['usage']) ==
            sorted([(MODELS[0],'settled',1,0),(MODELS[1],'active',1,0),(MODELS[2],'settled',1,0)])
        and first["confirmed"] == first["ledger_entries"] == 0
        and first == reopened and no_redispatch)
    report = {"schema_version":"glm-fallback-live/v1", "utc":datetime.now(timezone.utc).isoformat(),
        "source_sha256":digest, "actual_network":True, "forced_overload":False,
        "http_listener_started":False, "calls":calls, "first":first, "reopened":reopened,
        "no_redispatch":no_redispatch, "fallback_succeeded":fallback_succeeded,
        "runtime_errors":runtime_errors, "error":failure}
    write_new(root / "fallback-probe-summary.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", required=True)
    parser.add_argument("--data-root", required=True)
    arguments = parser.parse_args()
    print('{"fallback_succeeded":false,"error":"legacy_provider_disabled"}')
    sys.exit(2)
