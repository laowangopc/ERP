"""Explicit one-receipt live probe; no listener, real provider, isolated state."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import secrets
import shutil
import sys

from argon2 import PasswordHasher
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finance_receipts.persistence.models import (
    FieldCandidate, Job, LedgerEntry, ProviderCheckpoint, ProviderUsage,
    Receipt, ReviewVersion,
)
from finance_receipts.providers import glm_flash
from finance_receipts.runtime.glm_registry import GlmSyntheticRegistry
from finance_receipts.runtime.roots import validate_root
from finance_receipts.runtime.service import RuntimeService
from finance_receipts.security.credentials import (
    CredentialUnavailable, WindowsCredentialManager, ZHIPU_API_KEY_ACCOUNT,
)


class ProbeCredentials:
    """Only the GLM key is read from Vault; unused web auth stays in memory."""
    def __init__(self):
        self._local = {
            "admin-password-hash": PasswordHasher().hash(secrets.token_urlsafe(32)),
            "session-signing-key": secrets.token_urlsafe(48),
            "harness-api-token": secrets.token_urlsafe(48),
        }

    def get_secret(self, account):
        if account == ZHIPU_API_KEY_ACCOUNT:
            return WindowsCredentialManager().get_secret(account)
        if account not in self._local:
            raise CredentialUnavailable("probe account is not allowed")
        return self._local[account]


def snapshot(engine):
    with Session(engine) as session:
        return {
            "receipts": [{"id": row.id, "sha256": row.sha256, "state": row.state}
                         for row in session.scalars(select(Receipt))],
            "jobs": [{"operation": row.operation, "status": row.status, "attempt": row.attempt}
                     for row in session.scalars(select(Job).where(Job.operation == "OCR"))],
            "checkpoints": [{"stage": row.stage, "provider": row.provider, "model": row.model,
                             "execution_kind": row.execution_kind, "phase": row.phase,
                             "failure_code": row.failure_code, "correlation_id": row.correlation_id}
                            for row in session.scalars(select(ProviderCheckpoint).order_by(ProviderCheckpoint.stage))],
            "usage": [{"provider": row.provider, "model": row.model, "status": row.status,
                       "reserved_fen": row.reserved_fen, "actual_fen": row.actual_fen}
                      for row in session.scalars(select(ProviderUsage).order_by(ProviderUsage.model))],
            "candidates": [json.loads(row.fields_json) for row in session.scalars(select(FieldCandidate))],
            "review_count": session.scalar(select(func.count()).select_from(ReviewVersion)),
            "ledger_count": session.scalar(select(func.count()).select_from(LedgerEntry)),
        }


def run(root):
    root = validate_root(root)
    if any(root.iterdir()):
        raise ValueError("probe requires a new empty data root")
    source = Path(__file__).resolve().parents[1] / "fixtures/representative-v2/generated/V201/receipt-V201.pdf"
    credentials = ProbeCredentials()
    registry = GlmSyntheticRegistry(credentials)
    digest = sha256(source.read_bytes()).hexdigest()
    if registry.lookup(digest) is None or registry.lookup(digest).sample_id != "V201":
        raise ValueError("probe source is not the registered V201")

    calls = []
    original_post = glm_flash._post

    async def measured_post(payload, *, request_id, secret):
        if len(calls) >= 2:
            raise RuntimeError("probe request limit reached")
        item = {"requested_model": payload["model"], "request_id": request_id,
                "result": "started"}
        calls.append(item)
        try:
            raw = await original_post(payload, request_id=request_id, secret=secret)
            # Observe metadata only. The original adapter still validates and
            # persists the unchanged response; this is not a response mock.
            item["result"] = "http_200"
            try:
                body = json.loads(raw)
            except (ValueError, UnicodeError):
                body = {}
            body = body if type(body) is dict else {}
            model = body.get("model")
            item["returned_model"] = model if model in {glm_flash.GLM_OCR_MODEL, glm_flash.GLM_CLASSIFIER_MODEL} else "unexpected"
            usage = body.get("usage")
            item["usage"] = {name: usage[name] for name in ("prompt_tokens", "completion_tokens", "total_tokens")
                             if type(usage) is dict and type(usage.get(name)) is int}
            return raw
        except Exception as error:
            item["result"] = "error"
            item["error_type"] = type(error).__name__
            raise

    glm_flash._post = measured_post
    try:
        with RuntimeService(root, credentials=credentials, registry=registry, execution_kind="PAID") as runtime:
            shutil.copyfile(source, root / "inbox/receipt-V201.pdf")
            runtime.tick()
            first = snapshot(runtime.engine)
            first_error = runtime.last_error
        calls_before = len(calls)
        with RuntimeService(root, credentials=credentials, registry=registry, execution_kind="PAID") as runtime:
            runtime.tick()
            reopened = snapshot(runtime.engine)
    finally:
        glm_flash._post = original_post

    passed = (
        len(calls) == 2 and all(item["result"] == "http_200" for item in calls)
        and {item["returned_model"] for item in calls} == {glm_flash.GLM_OCR_MODEL, glm_flash.GLM_CLASSIFIER_MODEL}
        and len(first["checkpoints"]) == 2
        and all(row["execution_kind"] == "PAID" and row["phase"] == "APPLIED" for row in first["checkpoints"])
        and len(first["candidates"]) == 1 and first["review_count"] == first["ledger_count"] == 0
        and len(first["receipts"]) == 1 and first["receipts"][0]["state"] == "REVIEW_REQUIRED"
        and len(first["usage"]) == 2 and all(row["status"] == "settled" and row["actual_fen"] == 0 for row in first["usage"])
        and first == reopened and len(calls) == calls_before
    )
    report = {"schema_version": "glm-live-probe/v1", "utc": datetime.now(timezone.utc).isoformat(),
              "sample": "V201", "source_sha256": digest, "actual_network": True,
              "http_listener_started": False, "calls": calls, "first": first, "reopened": reopened,
              "first_runtime_error": first_error, "no_redispatch": len(calls) == calls_before,
              "probe_passed": passed}
    report_path = root / "probe-summary.json"
    with report_path.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({"probe_passed": passed, "calls": calls, "summary_path": str(report_path),
                      "states": [item["state"] for item in first["receipts"]],
                      "no_redispatch": report["no_redispatch"]}, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", required=True)
    parser.add_argument("--data-root", required=True)
    arguments = parser.parse_args()
    print(json.dumps({"probe_passed": False, "error_type": "LegacyProviderDisabled"}))
    sys.exit(2)
