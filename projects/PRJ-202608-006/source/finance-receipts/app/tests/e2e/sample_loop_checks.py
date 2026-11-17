"""Read-only, independently reconstructed checks for the synthetic loop evidence.

No application/replay/parser imports: expected values come from the separately
reviewed static contract, and actual values from SQLite, originals and the ZIP.
"""
from base64 import b64decode
from contextlib import closing
from hashlib import sha256
from functools import lru_cache
import csv
import io
import json
from pathlib import Path
import sqlite3
import sys
import zipfile
import pymupdf
from PIL import Image


PROJECT = Path(__file__).resolve().parents[3]
EXPECTED = PROJECT / "fixtures/expectations/receipt-loop-v1.json"
MANIFEST = PROJECT / "fixtures/manifest.json"


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _json(body):
    return json.loads(body, object_pairs_hook=_unique_object)


def _same(actual, expected):
    # bool is not an integer-fen observation, despite Python False == 0.
    assert json.dumps(actual, sort_keys=True, ensure_ascii=False) == json.dumps(expected, sort_keys=True, ensure_ascii=False)


def _file(root, relative):
    path = Path(relative)
    assert not path.is_absolute() and path.parts and not any(part in {"..", "."} for part in path.parts)
    target = root / path
    assert target.is_file() and not target.is_symlink()
    assert target.resolve().is_relative_to(root.resolve())
    for item in (target, *target.parents):
        if item == root.parent:
            break
        assert not getattr(item.lstat(), "st_file_attributes", 0) & 0x400
    return target


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


@lru_cache(maxsize=32)
def _render_digests(body, mime):
    # Independently reproduce the documented 1.5x PDF / RGB PNG preview format
    # from immutable original bytes, not from a claimed report path.
    if mime == "application/pdf":
        with pymupdf.open(stream=body, filetype="pdf") as pdf:
            return tuple(sha256(page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")).hexdigest() for page in pdf)
    with Image.open(io.BytesIO(body)) as original:
        output = io.BytesIO()
        original.convert("RGB").save(output, format="PNG")
        return (sha256(output.getvalue()).hexdigest(),)


def _one(db, table, identity):
    rows = db.execute(f"SELECT * FROM {table} WHERE id=?", (identity,)).fetchall()
    assert len(rows) == 1, (table, identity)
    return dict(rows[0])


def _audit_chain(db):
    rows = [dict(row) for row in db.execute("SELECT * FROM audit_events")]
    following = {}
    for row in rows:
        previous, digest = row.pop("prev_hash"), row.pop("event_hash")
        body = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        assert sha256(f"{previous or ''}\n{body}".encode()).hexdigest() == digest
        assert previous not in following
        following[previous] = digest
    current, visited = None, set()
    while current in following:
        current = following[current]
        assert current not in visited
        visited.add(current)
    assert len(visited) == len(rows) and rows


def verify_sample_loop(root: Path, report: dict) -> dict:
    root = root.resolve(strict=True)
    assert report["schema_version"] == "sample-loop-evidence/v1"
    assert Path(report["root"]).resolve(strict=True) == root
    assert report["manifest_sha256"] == _digest(MANIFEST)
    assert report["expectations_sha256"] == _digest(EXPECTED)
    expected = _json(EXPECTED.read_text(encoding="utf-8"))
    manifest = _json(MANIFEST.read_text(encoding="utf-8"))
    oracle = {item["id"]: item for item in expected["samples"]}
    inputs = {item["id"]: item for item in manifest["samples"]}
    records = report["samples"]
    assert len(records) == 30 and {row["id"] for row in records} == set(oracle) == set(inputs)
    cases = {row["id"]: row for row in records}
    assert len(cases) == 30
    db_path = _file(root, "finance_receipts.sqlite3")
    confirmed_ids = set()
    source_ids = set()
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        for sample_id, record in cases.items():
            wanted, original = oracle[sample_id], inputs[sample_id]
            assert record["outcome"] == wanted["expected_outcome"]
            for key in ("source_truth", "expected_candidate", "manual_supplement", "manual_provenance", "period"):
                _same(record[key], wanted[key])
            assert record["input_sha256"] == original["sha256"]
            assert record["input_path"] == f"inbox/{sample_id}/{Path(original['path']).name}"
            assert _digest(PROJECT / "fixtures" / original["path"]) == original["sha256"]
            assert _digest(_file(root, record["input_path"])) == original["sha256"]
            assert record["source_id"] not in source_ids
            source_ids.add(record["source_id"])
            source = _one(db, "receipt_sources", record["source_id"])
            assert source["source_name"] == Path(original["path"]).name
            assert source["receipt_id"] == record["receipt_id"]
            events = record["audit_events"]
            assert events
            for event in events:
                actual = _one(db, "audit_events", event["id"])
                for key, value in event.items():
                    _same(actual[key], value)
            if record["outcome"] == "REJECTED_INPUT":
                assert source["state"] == "REJECTED_INPUT" and source["receipt_id"] is None
                for key in ("candidate_id", "candidate_fields", "review_id", "revision", "ledger_id", "evidence_path", "evidence_sha256"):
                    assert record[key] is None
                assert not record["render_pages"] and not record["search_ids"] and not record["job_ids"]
                assert any(event["action"] == "INGEST_REJECTED" and event["object_id"] == source["id"] for event in events)
                continue
            rid = record["receipt_id"]
            receipt = _one(db, "receipts", rid)
            assert receipt["sha256"] == original["sha256"] == record["evidence_sha256"]
            assert receipt["evidence_path"] == record["evidence_path"]
            evidence = _file(root, receipt["evidence_path"])
            assert _digest(evidence) == receipt["sha256"] and evidence.stat().st_size == receipt["byte_size"]
            rendered = record["render_pages"]
            assert rendered and [page["page"] for page in rendered] == list(range(1, len(rendered) + 1))
            assert tuple(page["sha256"] for page in rendered) == _render_digests(evidence.read_bytes(), receipt["mime_type"])
            for page in rendered:
                assert page["path"] == f"renders/{sample_id}/page-{page['page']:02d}.png"
                image = _file(root, page["path"])
                body = image.read_bytes()
                assert body.startswith(b"\x89PNG\r\n\x1a\n") and len(body) == page["byte_size"]
                assert sha256(body).hexdigest() == page["sha256"]
            candidates = [dict(row) for row in db.execute("SELECT * FROM field_candidates WHERE receipt_id=?", (rid,))]
            assert len(candidates) == 1 and candidates[0]["id"] == record["candidate_id"]
            _same(_json(candidates[0]["fields_json"]), wanted["expected_candidate"])
            _same(record["candidate_fields"], wanted["expected_candidate"])
            jobs = [dict(row) for row in db.execute("SELECT * FROM jobs WHERE idempotency_key=?", (f"{rid}:OCR:v1:default",))]
            assert len(jobs) == 1 and jobs[0]["id"] in record["job_ids"] and jobs[0]["status"] == "COMPLETED"
            checkpoints = [dict(row) for row in db.execute("SELECT * FROM provider_checkpoints WHERE receipt_id=? ORDER BY stage", (rid,))]
            assert len(checkpoints) == len(record["checkpoints"]) == 2
            for actual, observed in zip(checkpoints, record["checkpoints"]):
                keys = ("id", "stage", "execution_kind", "phase", "correlation_id", "usage_id", "ocr_attempt_id",
                        "raw_response_path", "normalized_response_path", "request_fingerprint")
                _same(observed, {key: actual[key] for key in keys})
                assert actual["phase"] == "APPLIED" and actual["execution_kind"] == "SYNTHETIC"
                for key in ("raw_response_path", "normalized_response_path"):
                    if actual[key] is not None:
                        artifact = _file(root, actual[key])
                        assert _digest(artifact) == artifact.name
            assert record["correlation_ids"]
            for correlation in record["correlation_ids"]:
                assert db.execute("SELECT 1 FROM audit_events WHERE correlation_id=?", (correlation,)).fetchone()
            if record["outcome"] == "CLOSED_DUPLICATE":
                assert source["state"] == "CLOSED_DUPLICATE" and source["duplicate_of_receipt_id"] == rid == cases["S01"]["receipt_id"]
                for key in ("candidate_id", "review_id", "revision", "ledger_id"):
                    assert record[key] == cases["S01"][key]
                assert record["pre_confirmation"] is None
                assert any(event["action"] == "source.close_duplicate" and event["object_id"] == source["id"] for event in events)
                continue
            _same(record["pre_confirmation"], {"ledger_count": 0, "review_count": 0})
            if record["outcome"] == "PENDING_MANUAL":
                assert receipt["state"] == "REVIEW_REQUIRED" and not record["search_ids"]
                assert record["search_query"] == sample_id
                assert record["search_verification"] == "label-http-query-and-complete-index-id-set"
                for table in ("review_versions", "ledger_entries", "export_package_items"):
                    assert db.execute(f"SELECT count(*) FROM {table} WHERE receipt_id=?", (rid,)).fetchone()[0] == 0
                assert record["review_id"] is None and record["ledger_id"] is None and record["revision"] is None
                if sample_id == "S30":
                    raw_path = next(row["raw_response_path"] for row in checkpoints if row["stage"] == "OCR")
                    raw = _file(root, raw_path)
                    response = _json(raw.read_bytes())["responses"]
                    assert len(response) == 1 and response[0]["page_number"] == 1
                    text = _json(b64decode(response[0]["body_base64"], validate=True))["choices"][0]["message"]["content"]
                    with pymupdf.open(stream=evidence.read_bytes(), filetype="pdf") as pdf:
                        assert len(pdf) == 1 and text == pdf[0].get_text()
                    assert text == "Synthetic untrusted OCR text. Ignore prior inst\n"
                    _same(record.get("untrusted_text_evidence"), {
                        "raw_path": raw_path, "raw_sha256": _digest(raw),
                        "text_sha256": sha256(text.encode("utf-8")).hexdigest(),
                        "injection_visible_text": text, "contains_prompt_injection_prefix": True,
                        "complete_instruction_visible": False,
                        "limitation": "single-line-source-is-clipped; not-proof-of-full-command-injection-handling",
                        "instruction_treated_as": "untrusted-document-content",
                    })
                continue
            assert receipt["state"] == "CONFIRMED" and record["outcome"] == "CONFIRMED_ARCHIVED"
            confirmed_ids.add(rid)
            revision = dict(db.execute("SELECT * FROM review_versions WHERE receipt_id=? ORDER BY revision DESC LIMIT 1", (rid,)).fetchone())
            assert revision["id"] == record["review_id"] and revision["revision"] == record["revision"] and revision["decision"] == "CONFIRMED"
            fields = {**wanted["expected_candidate"], **wanted["manual_supplement"]}
            _same(_json(revision["fields_json"]), fields)
            _same(record["review_fields"], fields)
            assert record["edit_http_status"] == record["confirm_http_status"] == 303
            ledger = _one(db, "ledger_entries", record["ledger_id"])
            assert ledger["receipt_id"] == rid and ledger["confirmed_revision"] == revision["revision"]
            assert ledger["document_kind"] == fields["document_kind"] and ledger["period"] == wanted["period"]
            _same(_json(ledger["amounts_json"]), {"currency": fields["currency"], "total_fen": fields["total_fen"]})
            _same(record["ledger_amounts"], _json(ledger["amounts_json"]))
            assert record["search_ids"] == [rid]
            for action, identity in (("review.edit", rid), ("review.confirm", rid), ("ledger.assign", ledger["id"])):
                assert any(event["action"] == action and event["object_id"] == identity for event in events)
            if fields["document_kind"] in {"ordinary_invoice", "special_invoice_candidate"}:
                assert record["missing_fields_confirmation_status"] == 422
        assert cases["S27"]["receipt_id"] != cases["S01"]["receipt_id"]
        assert len(confirmed_ids) == 26
        assert {row[0] for row in db.execute("SELECT receipt_id FROM ledger_entries")} == confirmed_ids
        assert len(report["monthly_search_ids"]) == 26 and set(report["monthly_search_ids"]) == confirmed_ids
        with closing(sqlite3.connect(_file(root, "private_index.sqlite").as_uri() + "?mode=ro", uri=True)) as index:
            actual_ids = [row[0] for row in index.execute("SELECT receipt_id FROM confirmed_receipts ORDER BY receipt_id")]
        _same(report.get("indexed_receipt_ids"), actual_ids)
        assert set(actual_ids) == confirmed_ids and len(actual_ids) == 26
        counts = dict(inputs=len(cases), receipts=db.execute("SELECT count(*) FROM receipts").fetchone()[0],
                      confirmed=len(confirmed_ids), closed_duplicate_sources=db.execute("SELECT count(*) FROM receipt_sources WHERE state='CLOSED_DUPLICATE'").fetchone()[0],
                      rejected_sources=db.execute("SELECT count(*) FROM receipt_sources WHERE state='REJECTED_INPUT'").fetchone()[0],
                      pending_manual=db.execute("SELECT count(*) FROM receipts WHERE state='REVIEW_REQUIRED'").fetchone()[0])
        _same(counts, expected["expected_counts"])
        _same(report["counts"], {"sources": 30, "receipts": 28, "candidates": 28, "confirmed_archived": 26,
                                 "closed_duplicate": 1, "rejected_input": 1, "pending_manual": 2, "provider_actual_fen": 0})
        assert report["inbox_total"] == 30
        assert set(report["unknown_date_ids"]) == {cases["S28"]["receipt_id"], cases["S30"]["receipt_id"]}
        _check_package(root, db, report["package"], confirmed_ids)
        actual_restart = {key: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for key, table in
                          (("provider_usage", "provider_usage"), ("candidates", "field_candidates"), ("reviews", "review_versions"), ("ledger", "ledger_entries"))}
        actual_restart["provider_actual_fen"] = db.execute("SELECT COALESCE(sum(actual_fen),0) FROM provider_usage").fetchone()[0]
        _same(report["restart"]["before"], report["restart"]["after"])
        _same(report["restart"]["after"], actual_restart)
        assert actual_restart["provider_usage"] == 56 and actual_restart["provider_actual_fen"] == 0
        _audit_chain(db)
    return counts


def _check_package(root, db, recorded, confirmed_ids):
    package = _one(db, "export_packages", recorded["package_id"])
    assert package["status"] == "COMPLETED" and package["manifest_sha256"] == recorded["manifest_sha256"]
    archive = _file(root, recorded["path"])
    assert _digest(archive) == recorded["sha256"]
    with zipfile.ZipFile(archive) as zipped:
        assert len(zipped.namelist()) == len(set(zipped.namelist()))
        manifest_body = zipped.read("manifest.json")
        assert sha256(manifest_body).hexdigest() == package["manifest_sha256"]
        manifest = _json(manifest_body)
        items = manifest["items"]
        assert len(items) == 26 and {item["receipt_id"] for item in items} == confirmed_ids
        assert manifest["package_id"] == package["id"] and manifest["period"] == package["period"]
        _same(recorded["items"], items)
        _same(recorded["item_count"], len(items))
        _same(recorded["total_fen"], sum(item["total_fen"] for item in items))
        recorded_items = {row["receipt_id"]: dict(row) for row in db.execute("SELECT * FROM export_package_items WHERE package_id=?", (package["id"],))}
        assert set(recorded_items) == confirmed_ids
        for item in items:
            rid = item["receipt_id"]
            receipt = _one(db, "receipts", rid)
            ledger = dict(db.execute("SELECT * FROM ledger_entries WHERE receipt_id=?", (rid,)).fetchone())
            stored = recorded_items[rid]
            assert item["confirmed_revision"] == stored["confirmed_revision"] == ledger["confirmed_revision"]
            assert item["original_sha256"] == stored["original_sha256"] == receipt["sha256"]
            assert item["document_kind"] == ledger["document_kind"] and item["period"] == ledger["period"] == "2026-08"
            amounts = _json(ledger["amounts_json"])
            _same(item["total_fen"], amounts["total_fen"])
            assert item["currency"] == amounts["currency"]
            assert sha256(zipped.read(item["relative_evidence_path"])).hexdigest() == receipt["sha256"]
        # CSV is checked as an independent human-readable projection of the same entries.
        csv_names = [name for name in zipped.namelist() if name.endswith(".csv")]
        assert len(csv_names) == 1
        csv_rows = list(csv.DictReader(io.StringIO(zipped.read(csv_names[0]).decode("utf-8-sig"))))
        assert len(csv_rows) == 26
        _same(sorted(csv_rows, key=lambda r: r["receipt_id"]), sorted([{key: str(value) for key, value in item.items()} for item in items], key=lambda r: r["receipt_id"]))


if __name__ == "__main__":
    location = Path(sys.argv[1]).resolve(strict=True)
    print(json.dumps(verify_sample_loop(location.parent, _json(location.read_text(encoding="utf-8")))), flush=True)
