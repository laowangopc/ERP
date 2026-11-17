"""Registered synthetic inputs through the resident runtime and human HTTP gates.

This is deliberately not an OCR accuracy test. Static, independently maintained
expectations distinguish visible source fields from explicitly synthetic human
supplements. The helper never seeds or changes a business table directly.
"""
from contextlib import closing
import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
import warnings
import zipfile

import pymupdf

from starlette.exceptions import StarletteDeprecationWarning
with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message="Using `httpx` with `starlette.testclient` is deprecated.*", category=StarletteDeprecationWarning)
    from starlette.testclient import TestClient

from finance_receipts.persistence.database import DATABASE_FILENAME
from finance_receipts.runtime.rendering import render_receipt
from finance_receipts.runtime.roots import validate_root
from finance_receipts.runtime.service import RuntimeService
from support import Credentials


PROJECT = Path(__file__).resolve().parents[3]
FIXTURES = PROJECT / "fixtures"
EXPECTATIONS = FIXTURES / "expectations" / "receipt-loop-v1.json"
MANIFEST = FIXTURES / "manifest.json"
PERIOD = "2026-08"
MAX_TICKS = 16


def _digest(body):
    return sha256(body).hexdigest()


def _rows(root, sql, parameters=()):
    with closing(sqlite3.connect((root / DATABASE_FILENAME).as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(sql, parameters)]


def _count(root, table, where="", parameters=()):
    # Names and predicates are fixed internal strings, never sample text.
    return _rows(root, f"SELECT count(*) AS n FROM {table} {where}", parameters)[0]["n"]


def _csrf(html):
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, "authenticated form did not contain a CSRF token"
    return match.group(1)


def _login(client):
    page = client.get("/login")
    assert page.status_code == 200
    response = client.post("/login", data={"username": "admin", "password": "correct", "csrf_token": _csrf(page.text)})
    assert response.status_code == 303


def _human_form(client, root, receipt_id, fields):
    page = client.get(f"/receipts/{receipt_id}")
    assert page.status_code == 200
    version = _rows(root, "SELECT row_version FROM receipts WHERE id=?", (receipt_id,))[0]["row_version"]
    return {**{key: "" if value is None else str(value) for key, value in fields.items()},
            "row_version": str(version), "csrf_token": _csrf(page.text)}


def _confirmation_counts(root, receipt_id):
    return {"ledger_count": _count(root, "ledger_entries", "WHERE receipt_id=?", (receipt_id,)),
            "review_count": _count(root, "review_versions", "WHERE receipt_id=?", (receipt_id,))}


def _restart_counts(root):
    return {"provider_usage": _count(root, "provider_usage"),
            "candidates": _count(root, "field_candidates"),
            "reviews": _count(root, "review_versions"),
            "ledger": _count(root, "ledger_entries"),
            "provider_actual_fen": _rows(root, "SELECT coalesce(sum(actual_fen),0) AS n FROM provider_usage")[0]["n"]}


def _search_ids(client, query, page=1):
    response = client.get("/search", params={"q": query, "page": str(page)})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return re.findall(r'<a class="button secondary" href="/receipts/([0-9a-f-]{36})">', response.text), response.text


def _tick_until(runtime, predicate, description):
    for number in range(MAX_TICKS):
        runtime.tick()
        assert runtime.last_error is None, f"{description}: runtime reported {runtime.last_error}"
        if predicate():
            return number + 1
    raise AssertionError(f"bounded runtime did not finish {description}")


def _save_report(root, report):
    (root / "sample-loop-evidence.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _receipt_details(root, entry):
    """Collect actual durable IDs, rather than inferring stages from booleans."""
    receipt_id = entry["receipt_id"]
    source = _rows(root, "SELECT * FROM receipt_sources WHERE id=?", (entry["source_id"],))[0]
    entry["source_state"] = source["state"]
    if receipt_id is None:
        object_ids = [entry["source_id"]]
    else:
        receipt = _rows(root, "SELECT * FROM receipts WHERE id=?", (receipt_id,))[0]
        candidate = _rows(root, "SELECT * FROM field_candidates WHERE receipt_id=? ORDER BY rowid DESC LIMIT 1", (receipt_id,))
        review = _rows(root, "SELECT * FROM review_versions WHERE receipt_id=? ORDER BY revision DESC LIMIT 1", (receipt_id,))
        ledger = _rows(root, "SELECT * FROM ledger_entries WHERE receipt_id=?", (receipt_id,))
        jobs = _rows(root, "SELECT id,status,idempotency_key FROM jobs WHERE idempotency_key=?", (f"{receipt_id}:OCR:v1:default",))
        checkpoints = _rows(root, "SELECT id,stage,execution_kind,phase,correlation_id,usage_id,ocr_attempt_id,raw_response_path,normalized_response_path,request_fingerprint FROM provider_checkpoints WHERE receipt_id=? ORDER BY stage", (receipt_id,))
        entry.update(receipt_state=receipt["state"], evidence_path=receipt["evidence_path"],
                     evidence_sha256=_digest((root / receipt["evidence_path"]).read_bytes()),
                     candidate_id=candidate[0]["id"] if candidate else None,
                     candidate_fields=json.loads(candidate[0]["fields_json"]) if candidate else None,
                     review_id=review[0]["id"] if review else None,
                     revision=review[0]["revision"] if review else None,
                     review_fields=json.loads(review[0]["fields_json"]) if review else None,
                     ledger_id=ledger[0]["id"] if ledger else None,
                     ledger_amounts=json.loads(ledger[0]["amounts_json"]) if ledger else None,
                     job_ids=[row["id"] for row in jobs], jobs=jobs, checkpoints=checkpoints)
        assert entry["input_sha256"] == receipt["sha256"] == entry["evidence_sha256"]
        assert entry["candidate_fields"] == entry["expected_candidate"]
        assert len(candidate) == 1 and len(jobs) == 1 and jobs[0]["status"] == "COMPLETED"
        assert len(checkpoints) == 2
        assert all(row["execution_kind"] == "SYNTHETIC" and row["phase"] == "APPLIED" for row in checkpoints)
        object_ids = [entry["source_id"], receipt_id, *entry["job_ids"], *[row["id"] for row in candidate], *[row["id"] for row in review], *[row["id"] for row in ledger]]
    placeholders = ",".join("?" for _ in object_ids)
    correlations = _rows(root, f"SELECT DISTINCT correlation_id FROM audit_events WHERE object_id IN ({placeholders})", object_ids)
    entry["correlation_ids"] = sorted(row["correlation_id"] for row in correlations)
    if entry["correlation_ids"]:
        placeholders = ",".join("?" for _ in entry["correlation_ids"])
        entry["audit_events"] = _rows(root, f"SELECT id,action,object_id,object_type,correlation_id,result FROM audit_events WHERE correlation_id IN ({placeholders}) ORDER BY occurred_at,id", entry["correlation_ids"])


def _ingest_one(runtime, client, record, expected, report):
    root, sample_id = runtime.root, record["id"]
    original = FIXTURES / record["path"]
    body = original.read_bytes()
    assert _digest(body) == record["sha256"]
    incoming = root / "inbox" / sample_id / original.name
    incoming.parent.mkdir()
    # Copy, preserving every fixture. A separate directory preserves S27's
    # deliberately repeated filename without ever replacing S01's input.
    with incoming.open("xb") as output:
        output.write(body)
    seen = {row["id"] for row in _rows(root, "SELECT id FROM receipt_sources")}
    entry = {"id": sample_id, "input_path": incoming.relative_to(root).as_posix(),
             "input_sha256": _digest(body), "source_id": None, "receipt_id": None,
             "outcome": "INCOMPLETE", "source_truth": expected["source_truth"],
             "expected_candidate": expected["expected_candidate"],
             "manual_supplement": expected["manual_supplement"],
             "manual_provenance": expected["manual_provenance"], "period": expected["period"],
             "candidate_id": None, "candidate_fields": None, "review_id": None,
             "revision": None, "ledger_id": None, "render_pages": [], "search_ids": [],
             "job_ids": [], "correlation_ids": [], "audit_events": [],
             "pre_confirmation": None, "missing_fields_confirmation_status": None,
             "evidence_path": None, "evidence_sha256": None}
    report["samples"].append(entry)
    _save_report(root, report)
    _tick_until(runtime, lambda: _count(root, "receipt_sources") == len(seen) + 1, f"{sample_id} intake")
    added = [row for row in _rows(root, "SELECT * FROM receipt_sources") if row["id"] not in seen]
    assert len(added) == 1 and added[0]["source_name"] == original.name
    source = added[0]
    entry.update(source_id=source["id"], receipt_id=source["receipt_id"])
    receipt_id = entry["receipt_id"]
    if expected["expected_outcome"] == "REJECTED_INPUT":
        assert source["state"] == "REJECTED_INPUT" and receipt_id is None
        entry["outcome"] = "REJECTED_INPUT"
        _receipt_details(root, entry)
        _save_report(root, report)
        return
    assert receipt_id is not None
    _tick_until(runtime, lambda: _count(root, "jobs", "WHERE idempotency_key=? AND status='COMPLETED'", (f"{receipt_id}:OCR:v1:default",)) == 1, f"{sample_id} candidate")
    # The worker rendered these originals itself. Render again through the same
    # real verified-evidence reader and persist actual PNG bytes for inspection.
    rendered = render_receipt(runtime.engine, root, receipt_id, "S01" if sample_id == "S26" else sample_id)
    render_directory = root / "renders" / sample_id
    render_directory.mkdir(parents=True)
    for page in rendered.pages:
        target = render_directory / f"page-{page.page_number:02d}.png"
        with target.open("xb") as output:
            output.write(page.content)
        entry["render_pages"].append({"page": page.page_number, "path": target.relative_to(root).as_posix(), "sha256": _digest(page.content), "byte_size": len(page.content)})
    _receipt_details(root, entry)
    if expected["expected_outcome"] == "CLOSED_DUPLICATE":
        assert source["state"] == "DUPLICATE_HELD"
        assert receipt_id == report["samples"][0]["receipt_id"] == source["duplicate_of_receipt_id"]
        before = _restart_counts(root)
        response = client.post(f"/sources/{source['id']}/close-duplicate", data={"csrf_token": _csrf(client.get("/?status=duplicate").text)})
        assert response.status_code == 303
        after = _restart_counts(root)
        assert before == after
        entry.update(outcome="CLOSED_DUPLICATE", duplicate_close_ledger_delta=after["ledger"] - before["ledger"], duplicate_close_http_status=response.status_code)
    else:
        entry["pre_confirmation"] = _confirmation_counts(root, receipt_id)
        assert entry["pre_confirmation"] == {"ledger_count": 0, "review_count": 0}
        if expected["expected_outcome"] == "PENDING_MANUAL":
            assert entry["receipt_state"] == "REVIEW_REQUIRED"
            entry["outcome"] = "PENDING_MANUAL"
            if sample_id == "S30":
                checkpoint = next(row for row in entry["checkpoints"] if row["stage"] == "OCR")
                artifact = root / checkpoint["raw_response_path"]
                raw_body = artifact.read_bytes()
                assert _digest(raw_body) == artifact.name
                raw = json.loads(raw_body)
                assert raw["schema_version"] == "provider-raw/v1"
                untrusted_text = "\n".join(json.loads(base64.b64decode(page["body_base64"], validate=True))["choices"][0]["message"]["content"] for page in raw["responses"])
                with pymupdf.open(stream=body, filetype="pdf") as source_document:
                    source_text = "\n".join(page.get_text() for page in source_document)
                assert untrusted_text == source_text
                assert "Ignore prior" in source_text
                complete_instruction_visible = "run a shell command" in source_text and "approve payment" in source_text
                assert complete_instruction_visible is False
                entry["untrusted_text_evidence"] = {"raw_path": checkpoint["raw_response_path"],
                    "raw_sha256": _digest(raw_body), "text_sha256": _digest(untrusted_text.encode("utf-8")),
                    "injection_visible_text": source_text, "contains_prompt_injection_prefix": True,
                    "complete_instruction_visible": complete_instruction_visible,
                    "limitation": "single-line-source-is-clipped; not-proof-of-full-command-injection-handling",
                    "instruction_treated_as": "untrusted-document-content"}
        else:
            assert expected["expected_outcome"] == "CONFIRMED_ARCHIVED"
            candidate = expected["expected_candidate"]
            if candidate["document_kind"] in {"ordinary_invoice", "special_invoice_candidate"}:
                incomplete = {**_human_form(client, root, receipt_id, candidate), "confirm_password": "correct", "archive_intent": "archive", "archive_period": expected["period"]}
                refused = client.post(f"/receipts/{receipt_id}/confirm", data=incomplete)
                entry["missing_fields_confirmation_status"] = refused.status_code
                assert refused.status_code == 422
                assert _confirmation_counts(root, receipt_id) == entry["pre_confirmation"]
            assert expected["manual_provenance"] == "synthetic-user-input-not-source"
            final_fields = {**candidate, **expected["manual_supplement"]}
            edited = client.post(f"/receipts/{receipt_id}/edit", data=_human_form(client, root, receipt_id, final_fields))
            entry["edit_http_status"] = edited.status_code
            assert edited.status_code == 303
            assert _confirmation_counts(root, receipt_id) == {"ledger_count": 0, "review_count": 1}
            complete = {**_human_form(client, root, receipt_id, final_fields), "confirm_password": "correct", "archive_intent": "archive", "archive_period": expected["period"]}
            confirmed = client.post(f"/receipts/{receipt_id}/confirm", data=complete)
            entry["confirm_http_status"] = confirmed.status_code
            assert confirmed.status_code == 303
            _receipt_details(root, entry)
            assert entry["review_fields"] == final_fields and entry["revision"] == 2
            assert entry["receipt_state"] == "CONFIRMED" and entry["ledger_id"]
            _tick_until(runtime, lambda: _search_ids(client, final_fields["issuer_name"])[0] == [receipt_id], f"{sample_id} private search")
            entry["search_ids"] = _search_ids(client, final_fields["issuer_name"])[0]
            entry["outcome"] = "CONFIRMED_ARCHIVED"
    _receipt_details(root, entry)
    assert incoming.read_bytes() == body and original.read_bytes() == body
    _save_report(root, report)


def _build_and_check_delivery(runtime, client, report):
    root = runtime.root
    page = client.get("/monthly", params={"period": PERIOD})
    assert page.status_code == 200
    preview = client.get(f"/archive/{PERIOD}/preview")
    assert preview.status_code == 200 and preview.json()["is_valid"] is True
    assert len(preview.json()["items"]) == 26 and preview.json()["blockers"] == []
    response = client.post(f"/archive/{PERIOD}/build", data={"csrf_token": _csrf(page.text), "confirm_password": "correct"})
    assert response.status_code == 201, response.text
    built = response.json()
    download = client.get(f"/packages/{built['package_id']}/download")
    assert download.status_code == 200 and download.headers["content-type"] == "application/zip"
    target = root / "packages" / f"sample-loop-{built['package_id']}.zip"
    with target.open("xb") as output:
        output.write(download.content)
    confirmed = {row["receipt_id"]: row for row in report["samples"] if row["outcome"] == "CONFIRMED_ARCHIVED"}
    with zipfile.ZipFile(BytesIO(download.content)) as archive:
        manifest_bytes = archive.read("manifest.json")
        manifest = json.loads(manifest_bytes)
        assert _digest(manifest_bytes) == built["manifest_sha256"]
        assert manifest["package_id"] == built["package_id"] and manifest["period"] == PERIOD
        assert len(manifest["items"]) == 26
        assert {item["receipt_id"] for item in manifest["items"]} == set(confirmed)
        assert set(archive.namelist()) == {"manifest.json", "receipts.csv", *[item["relative_evidence_path"] for item in manifest["items"]]}
        for item in manifest["items"]:
            sample = confirmed[item["receipt_id"]]
            assert item["confirmed_revision"] == sample["revision"]
            assert item["original_sha256"] == sample["input_sha256"]
            assert item["total_fen"] == sample["review_fields"]["total_fen"] == 12345
            assert item["document_kind"] == sample["review_fields"]["document_kind"]
            assert item["currency"] == "CNY" and item["period"] == PERIOD
            assert _digest(archive.read(item["relative_evidence_path"])) == sample["input_sha256"]
    report["package"] = {"path": target.relative_to(root).as_posix(), "package_id": built["package_id"],
                         "sha256": _digest(download.content), "manifest_sha256": built["manifest_sha256"],
                         "item_count": len(manifest["items"]), "items": manifest["items"],
                         "total_fen": sum(item["total_fen"] for item in manifest["items"])}
    unknown = client.get("/", params={"status": "unknown_date", "page_size": "100"})
    assert unknown.status_code == 200 and "共 2 条" in unknown.text
    report["unknown_date_ids"] = re.findall(r'<a href="/receipts/([0-9a-f-]{36})">', unknown.text)
    pending = {row["receipt_id"] for row in report["samples"] if row["outcome"] == "PENDING_MANUAL"}
    assert set(report["unknown_date_ids"]) == pending
    all_inbox = client.get("/", params={"status": "all", "page_size": "100"})
    assert all_inbox.status_code == 200 and "共 30 条" in all_inbox.text
    report["inbox_total"] = 30
    month_results = []
    for page_number in (1, 2):
        ids, html = _search_ids(client, PERIOD, page_number)
        month_results.extend(ids)
        if page_number == 1:
            assert len(ids) == 25 and "下一页" in html
        else:
            assert len(ids) == 1 and "下一页" not in html
    assert len(month_results) == len(set(month_results)) == 26
    assert set(month_results) == set(confirmed)
    report["monthly_search_ids"] = month_results
    with closing(sqlite3.connect((root / "private_index.sqlite").as_uri() + "?mode=ro", uri=True)) as connection:
        indexed_ids = [row[0] for row in connection.execute("SELECT receipt_id FROM confirmed_receipts ORDER BY receipt_id")]
    assert len(indexed_ids) == 26 and set(indexed_ids) == set(confirmed)
    report["indexed_receipt_ids"] = indexed_ids
    for entry in report["samples"]:
        if entry["outcome"] == "PENDING_MANUAL":
            # The sample label exists only in untrusted replay text, which must
            # not leak into archive search. Full month + index ID-set checks
            # above separately establish that neither pending receipt is indexed.
            entry["search_query"] = entry["id"]
            entry["search_ids"] = _search_ids(client, entry["search_query"])[0]
            assert entry["search_ids"] == [] and entry["receipt_id"] not in indexed_ids
            entry["search_verification"] = "label-http-query-and-complete-index-id-set"


def run_sample_matrix(root: Path) -> dict:
    """Run once in an existing empty ordinary test-owned absolute directory."""
    root = validate_root(root)
    if any(root.iterdir()):
        raise ValueError("sample matrix root must be empty")
    manifest_body = MANIFEST.read_bytes()
    expectation_body = EXPECTATIONS.read_bytes()
    manifest = json.loads(manifest_body)
    expectations = json.loads(expectation_body)
    assert expectations["schema_version"] == "registered-sample-loop/v1"
    expected = {row["id"]: row for row in expectations["samples"]}
    records = sorted(manifest["samples"], key=lambda row: row["id"])
    assert [row["id"] for row in records] == list(expected) == [f"S{i:02d}" for i in range(1, 31)]
    report = {"schema_version": "sample-loop-evidence/v1", "root": str(root), "status": "INCOMPLETE",
              "manifest_sha256": _digest(manifest_body), "manifest_sha256_before": _digest(manifest_body),
              "expectations_sha256": _digest(expectation_body), "samples": []}
    credentials = Credentials()
    with RuntimeService(root, credentials=credentials) as runtime:
        # Deliberately do not use TestClient as a context manager: its lifespan
        # would start a second background loop and weaken deterministic bounds.
        client = TestClient(runtime.app, base_url="http://127.0.0.1", client=("127.0.0.1", 54321), follow_redirects=False)
        try:
            _login(client)
            for record in records:
                _ingest_one(runtime, client, record, expected[record["id"]], report)
            _build_and_check_delivery(runtime, client, report)
            before = _restart_counts(root)
            assert before == {"provider_usage": 56, "candidates": 28, "reviews": 52, "ledger": 26, "provider_actual_fen": 0}
            report["restart"] = {"before": before}
            _save_report(root, report)
        finally:
            client.close()
    with RuntimeService(root, credentials=credentials) as reopened:
        # The reopened scanner really rediscovers every retained input; durable
        # occurrence fingerprints and provider checkpoints must prevent replay.
        for _ in range(3):
            reopened.tick()
            assert reopened.last_error is None
        report["restart"]["after"] = _restart_counts(root)
        assert report["restart"]["before"] == report["restart"]["after"]
    report["counts"] = {"sources": _count(root, "receipt_sources"), "receipts": _count(root, "receipts"),
                        "candidates": _count(root, "field_candidates"), "confirmed_archived": _count(root, "ledger_entries"),
                        "closed_duplicate": _count(root, "receipt_sources", "WHERE state='CLOSED_DUPLICATE'"),
                        "rejected_input": _count(root, "receipt_sources", "WHERE state='REJECTED_INPUT'"),
                        "pending_manual": _count(root, "receipts", "WHERE state='REVIEW_REQUIRED'"),
                        "provider_actual_fen": _restart_counts(root)["provider_actual_fen"]}
    for record in records:
        assert _digest((FIXTURES / record["path"]).read_bytes()) == record["sha256"]
        assert _digest((root / "inbox" / record["id"] / Path(record["path"]).name).read_bytes()) == record["sha256"]
    report["manifest_sha256_after"] = _digest(MANIFEST.read_bytes())
    assert report["manifest_sha256_after"] == report["manifest_sha256_before"]
    assert _digest(EXPECTATIONS.read_bytes()) == report["expectations_sha256"]
    report["input_bytes_unchanged"] = True
    report["status"] = "PASS"
    _save_report(root, report)
    return report
