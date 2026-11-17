"""One explicit primary request using only a pinned saved synthetic OCR snapshot.

No runtime startup, OCR dispatch, fallback, ledger mutation or raw response log.
Final content is private diagnostic evidence, never printed. Reasoning is dropped.
"""
import argparse
import asyncio
from contextlib import ExitStack
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

from finance_receipts.backup.sqlite_snapshot import lock_path, read_bounded_stable_file
from finance_receipts.providers import glm_flash as glm
from finance_receipts.providers.base import DocumentKind, ProviderError
from finance_receipts.runtime.roots import validate_root
from finance_receipts.security.credentials import WindowsCredentialManager


PROJECT = Path(__file__).absolute().parents[1]
SOURCE_ROOT = PROJECT / ".runtime/receipt-cloud-20260901-01"
SOURCE_SHA256 = "4d09aeff63fee194e7770c5b2e13498ed040362085c97f96f3f946818581ac93"
DATABASE_SHA256 = "93b49089e2c188dd660ec7f04186ffdb0596c37390d18c94a09df06595a8c0da"
OCR_TEXT_SHA256 = "77fb64453b105bd743cb31539c4c1d93352b16da5b525b56ffd5e4b141defbf8"


def _saved_ocr_text():
    root = validate_root(SOURCE_ROOT)
    path = root / "finance_receipts.sqlite3"
    with ExitStack() as guards:
        for ancestor in (*reversed(path.parents),):
            guards.enter_context(lock_path(ancestor, label="pinned synthetic OCR directory", directory=True, allow_write_share=True))
        guards.enter_context(lock_path(path, label="pinned synthetic OCR database", directory=False, allow_write_share=False, read_content=True))
        body = read_bounded_stable_file(root, path, label="pinned synthetic OCR database", max_bytes=1024 * 1024)
        if sha256(body).hexdigest() != DATABASE_SHA256:
            raise ValueError("synthetic snapshot changed")
        # Exact pinned DB held non-writeable; immutable ro never creates WAL/SHM.
        connection = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            connection.execute("PRAGMA query_only=ON")
            receipts = connection.execute("SELECT sha256 FROM receipts").fetchall()
            rows = connection.execute("SELECT provider,model,phase,result_json FROM provider_checkpoints WHERE stage='OCR'").fetchall()
        finally:
            connection.close()
    if receipts != [(SOURCE_SHA256,)] or len(rows) != 1 or rows[0][:3] != ("siliconflow", "Qwen/Qwen3.5-9B", "APPLIED"):
        raise ValueError("synthetic OCR identity mismatch")
    result = glm._load_json(rows[0][3])
    text = "\n".join(page["text"] for page in result["pages"])
    if sha256(text.encode("utf-8")).hexdigest() != OCR_TEXT_SHA256:
        raise ValueError("synthetic OCR text changed")
    glm._classification_content(text, tuple(DocumentKind))
    return text


def _write_new(path, payload):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def inspect_final(raw):
    """Only allowlisted final fields; raw bytes and reasoning never escape."""
    report = {"parse_stage": "envelope_json", "parsed": False}
    final = {}
    try:
        payload = glm._load_json(raw)
        if type(payload) is not dict:
            return report, final
        final["model"] = payload.get("model") if payload.get("model") == glm.GLM_CLASSIFIER_MODEL else "unexpected"
        if "object" in payload:
            final["object"] = "chat.completion" if payload["object"] == "chat.completion" else "unexpected"
        usage = payload.get("usage")
        final["usage"] = {name: usage[name] for name in ("prompt_tokens", "completion_tokens", "total_tokens")
                          if type(usage) is dict and type(usage.get(name)) is int and 0 <= usage[name] <= 300000}
        choices = payload.get("choices")
        report["choices_type"] = type(choices).__name__
        report["choices_count"] = len(choices) if type(choices) is list else None
        choice = choices[0] if type(choices) is list and len(choices) == 1 else None
        if type(choice) is dict:
            message = choice.get("message")
            content = message.get("content") if type(message) is dict else None
            report["content_type"] = type(content).__name__
            report["content_characters"] = len(content) if type(content) is str else None
            safe_message = {"role": "assistant" if type(message) is dict and message.get("role") == "assistant" else "unexpected"}
            if type(content) is str and len(content) <= glm.MAX_CLASSIFICATION_CONTENT_CHARACTERS:
                safe_message["content"] = content
            for name in ("tool_calls", "function_call", "refusal"):
                if type(message) is dict and message.get(name) is not None:
                    safe_message[name] = []  # Preserve rejection, never persist tool/refusal text.
            finish = choice.get("finish_reason")
            final["choices"] = [{"index": 0 if type(choice.get("index")) is int and choice["index"] == 0 else None,
                                 "finish_reason": finish if finish in ("stop", "length", "tool_calls", "sensitive") else "unexpected",
                                 "message": safe_message}]
        report["parse_stage"] = "identity_usage"
        checked = glm._validated_response(raw, glm.GLM_CLASSIFIER_MODEL, glm.MAX_CLASSIFIER_OUTPUT_TOKENS)
        report["parse_stage"] = "message"
        content = glm._message_content(checked, glm.MAX_CLASSIFICATION_CONTENT_CHARACTERS)
        report["parse_stage"] = "final_json"
        answer = glm._load_json(content)
        report["answer_type"] = type(answer).__name__
        if type(answer) is dict:
            report["answer_keys"] = [name for name in ("document_kind", "confidence") if name in answer]
            report["unexpected_answer_key_count"] = len(set(answer) - {"document_kind", "confidence"})
        report["parse_stage"] = "classification_schema"
        glm._parse_classification_response(raw, glm.GLM_CLASSIFIER_MODEL, glm.MAX_CLASSIFIER_OUTPUT_TOKENS, tuple(DocumentKind))
        report.update(parse_stage="complete", parsed=True)
    except (ProviderError, TypeError, ValueError, OverflowError):
        pass
    return report, final


def run(output_root, *, credentials=None):
    root = validate_root(output_root)
    if root.parent != PROJECT / ".runtime" or not re.fullmatch(r"glm-classification-diagnostic-[a-z0-9-]+", root.name):
        raise ValueError("diagnostic requires a new isolated project runtime root")
    with ExitStack() as guards:
        for ancestor in (*reversed(root.parents), root):
            guards.enter_context(lock_path(ancestor, label="classification diagnostic output", directory=True, allow_write_share=True, read_content=True))
        if any(root.iterdir()):
            raise ValueError("diagnostic output must be empty; no retries in an existing root")
        text = _saved_ocr_text()
        request_id = str(uuid.uuid4())
        report = {"synthetic_only": True, "request_cap": 1, "request_id": request_id,
                  "ocr_text_sha256": OCR_TEXT_SHA256, "reserved_fen": 1, "calls": 0,
                  "parse_stage": "not_dispatched", "parsed": False}
        _write_new(root / "diagnostic-started.json", report)
        original = glm._post

        async def measured(payload, *, request_id, secret):
            if report["calls"] or payload.get("model") != glm.GLM_CLASSIFIER_MODEL or any(name in payload for name in ("tools", "functions", "web_search")):
                raise ValueError("diagnostic request boundary violated")
            expected, _ = glm._classification_content(text, tuple(DocumentKind))
            if payload.get("messages") != [{"role": "system", "content": glm.CLASSIFICATION_SYSTEM_PROMPT}, {"role": "user", "content": expected}]:
                raise ValueError("diagnostic input changed")
            report["calls"] += 1
            report["parse_stage"] = "http"
            raw = await original(payload, request_id=request_id, secret=secret)
            report["http_status"] = 200
            metadata, final = inspect_final(raw)
            # Do not persist a credential even if a broken upstream echoed it.
            if secret in json.dumps(final, ensure_ascii=False):
                final = {}
                metadata = {"parse_stage": "credential_echo_rejected", "parsed": False}
            report.update(metadata)
            _write_new(root / "final-output.json", final)
            return raw

        started = time.monotonic()
        glm._post = measured
        try:
            asyncio.run(glm.GlmClassifier(credentials if credentials is not None else WindowsCredentialManager()).classify(text, tuple(DocumentKind), request_id))
        except Exception as error:
            report["parsed"] = False
            report["error"] = error.code if isinstance(error, ProviderError) else "diagnostic_failed_or_unknown"
            diagnostic = getattr(error, "glm_diagnostic", None)
            if type(diagnostic) is glm.GlmHttpDiagnostic:
                report.update(asdict(diagnostic))
        finally:
            glm._post = original
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        _write_new(root / "diagnostic-summary.json", report)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--execute", required=True, action="store_true")
    args = parser.parse_args()
    try:
        result = run(Path(args.output_root))
        print(json.dumps({name: result[name] for name in ("calls", "parse_stage", "parsed", "content_type", "answer_type", "answer_keys") if name in result}))
        raise SystemExit(0 if result["parsed"] else 1)
    except Exception:
        print('{"parsed":false,"parse_stage":"diagnostic_failed_or_unknown"}')
        raise SystemExit(2)
