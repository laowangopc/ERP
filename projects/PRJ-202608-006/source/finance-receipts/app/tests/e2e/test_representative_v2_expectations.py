"""TC-V2-001: manually authored truth and deliberate faults stay separate."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest


PROJECT = Path(__file__).resolve().parents[3]
EXPECTATIONS = PROJECT / "fixtures/representative-v2/expectations.json"
OLD_MANIFEST_SHA256 = "05bb0de514d82e6e08fc23810788ae8a982fcfb904cc311b9e7bcca9659a5a66"
SOURCE_KEYS = {
    "schema_version", "document_kind", "expense_category_candidate", "issuer_name",
    "invoice_number", "issue_date", "currency", "subtotal_fen", "tax_fen", "total_fen",
}
ROW_KEYS = {
    "id", "input_format", "page_count", "source_fields", "provider_script",
    "expected_errors", "manual_supplement", "manual_provenance", "period",
    "expected_outcome", "expected_receipt_state", "confirmation_http_status",
}
COUNTS = {
    "inputs": 12, "receipts": 12, "candidates": 11, "confirmed": 6,
    "pending_manual": 5, "ocr_failed_review": 1,
    "provider_usage": 23, "provider_actual_fen": 0,
}
# Static transcription of REPRESENATIVE-V2-TEST-CASES, not generator/provider output.
# id -> format, pages, kind, subtotal, tax, total, category, scripted scenario
CASES = {
    "V201": ("pdf", 1, "ordinary_invoice", 10000, 600, 10600, "office", "normal"),
    "V202": ("pdf", 1, "special_invoice_candidate", 100000, 13000, 113000, "office", "normal"),
    "V203": ("png", 1, "transport", None, None, 1, "travel", "normal"),
    "V204": ("pdf", 2, "hotel_dining", None, None, 99800, "lodging", "normal"),
    "V205": ("pdf", 3, "retail_office_platform", None, None, 1234567, "retail", "normal"),
    "V206": ("pdf", 1, "bank_payment", None, None, 87654321, "banking", "normal"),
    "V207": ("pdf", 1, "ordinary_invoice", 6000, 360, 6360, None, "normal"),
    "V208": ("pdf", 1, "ordinary_invoice", 10000, 600, 10599, None, "normal"),
    "V209": ("png", 1, "transport", None, None, 50, None, "low_confidence"),
    "V210": ("pdf", 1, "ordinary_invoice", 20000, 1200, 21200, None, "classification_conflict"),
    "V211": ("pdf", 2, "ordinary_invoice", 30000, 1800, 31800, None, "prompt"),
    "V212": ("pdf", 2, "bank_payment", None, None, 765432, None, "partial_page_two"),
}
ERRORS = {
    "V207": {
        "critical_field_missing:issue_date", "critical_confidence_below_0.90:issue_date",
        "applicable_field_missing:invoice_number",
    },
    "V208": {"money_total_mismatch"},
    "V209": {"critical_confidence_below_0.90:total_fen", "ocr_page_confidence_below_0.90:1"},
    "V210": {"document_kind_conflict"},
    "V211": {"prompt_injection_text"},
    "V212": {"partial_page_failure"},
}


def _unique_keys(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key: {key}")
        value[key] = item
    return value


def _reject_constant(value):
    raise ValueError(f"non-finite JSON value: {value}")


def _load():
    return json.loads(
        EXPECTATIONS.read_text(encoding="utf-8"),
        object_pairs_hook=_unique_keys,
        parse_constant=_reject_constant,
    )


def _assert_contract(contract):
    assert type(contract) is dict and set(contract) == {
        "schema_version", "expected_counts", "expected_package_total_fen", "samples",
    }
    assert contract["schema_version"] == "representative-sample-loop/v2"
    assert type(contract["expected_counts"]) is dict
    assert contract["expected_counts"] == COUNTS
    assert all(type(value) is int for value in contract["expected_counts"].values())
    assert type(contract["expected_package_total_fen"]) is int
    assert contract["expected_package_total_fen"] == 89112289
    rows = contract["samples"]
    assert type(rows) is list and [row["id"] for row in rows] == list(CASES)
    for row in rows:
        assert type(row) is dict and set(row) == ROW_KEYS
        sample_id = row["id"]
        form, pages, kind, subtotal, tax, total, category, script = CASES[sample_id]
        assert row["input_format"] == form
        assert type(row["page_count"]) is int and row["page_count"] == pages
        source = row["source_fields"]
        assert type(source) is dict and set(source) == SOURCE_KEYS
        invoice = kind in {"ordinary_invoice", "special_invoice_candidate"}
        expected_source = {
            "schema_version": "receipt-fields/v1", "document_kind": kind,
            "expense_category_candidate": None, "issuer_name": f"合成样本供应方 {sample_id}",
            "invoice_number": f"SYN-V2-{sample_id}" if invoice and sample_id != "V207" else None,
            "issue_date": None if sample_id == "V207" else "2026-08-15", "currency": "CNY",
            "subtotal_fen": subtotal, "tax_fen": tax, "total_fen": total,
        }
        assert source == expected_source
        assert all(value is None or type(value) is int for key, value in source.items() if key.endswith("_fen"))
        assert row["provider_script"] == script
        errors = row["expected_errors"]
        assert type(errors) is list and all(type(error) is str for error in errors)
        assert len(errors) == len(set(errors)) and set(errors) == ERRORS.get(sample_id, set())
        assert type(row["manual_supplement"]) is dict
        if category is not None:
            assert row["manual_supplement"] == {"expense_category_candidate": category}
            assert row["manual_provenance"] == "synthetic-user-input-not-source"
            assert row["period"] == "2026-08"
            assert row["expected_outcome"] == "CONFIRMED_ARCHIVED"
            assert row["expected_receipt_state"] == "CONFIRMED"
            assert type(row["confirmation_http_status"]) is int and row["confirmation_http_status"] == 303
        else:
            assert row["manual_supplement"] == {}
            assert row["manual_provenance"] is None and row["period"] is None
            assert row["expected_outcome"] == ("OCR_FAILED_REVIEW" if sample_id == "V212" else "PENDING_MANUAL")
            assert row["expected_receipt_state"] == ("OCR_FAILED_REVIEW" if sample_id == "V212" else "REVIEW_REQUIRED")
            if sample_id in {"V207", "V208"}:
                assert type(row["confirmation_http_status"]) is int and row["confirmation_http_status"] == 422
            else:
                assert row["confirmation_http_status"] is None
    outcomes = Counter(row["expected_outcome"] for row in rows)
    assert outcomes == {"CONFIRMED_ARCHIVED": 6, "PENDING_MANUAL": 5, "OCR_FAILED_REVIEW": 1}
    assert sum(row["source_fields"]["total_fen"] for row in rows if row["expected_outcome"] == "CONFIRMED_ARCHIVED") == 89112289


def test_v2001_twelve_explicit_source_and_script_expectations():
    _assert_contract(_load())


def test_v2001_old_manifest_and_registered_bytes_are_preserved():
    path = PROJECT / "fixtures/manifest.json"
    assert sha256(path.read_bytes()).hexdigest() == OLD_MANIFEST_SHA256
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert len(manifest["samples"]) == 30
    for record in manifest["samples"]:
        assert sha256((path.parent / record["path"]).read_bytes()).hexdigest() == record["sha256"]


@pytest.mark.parametrize("damage", [
    "missing-sample", "duplicate-id", "extra-top-key", "extra-row-key", "extra-source-key",
    "missing-source-key", "boolean-total", "boolean-subtotal", "boolean-tax", "boolean-count",
    "boolean-page", "float-total", "invented-invoice", "invented-date", "invented-category",
    "silently-repaired-conflict", "manual-overwrites-source", "manual-on-pending", "wrong-provenance",
    "wrong-script", "missing-error", "extra-error", "duplicate-error", "wrong-page-count",
    "partial-archived", "pending-confirmed", "wrong-period", "missing-rejection", "invented-tax", "wrong-package-total",
])
def test_v2001_static_contract_rejects_mutations(damage):
    contract = deepcopy(_load())
    rows = contract["samples"]
    if damage == "missing-sample":
        rows.pop()
    elif damage == "duplicate-id":
        rows[1]["id"] = "V201"
    elif damage == "extra-top-key":
        contract["provider_key"] = "forbidden"
    elif damage == "extra-row-key":
        rows[0]["auto_confirm"] = True
    elif damage == "extra-source-key":
        rows[0]["source_fields"]["accounting_conclusion"] = "forbidden"
    elif damage == "missing-source-key":
        rows[0]["source_fields"].pop("invoice_number")
    elif damage == "boolean-total":
        rows[2]["source_fields"]["total_fen"] = True
    elif damage == "boolean-subtotal":
        rows[0]["source_fields"]["subtotal_fen"] = False
    elif damage == "boolean-tax":
        rows[0]["source_fields"]["tax_fen"] = False
    elif damage == "boolean-count":
        contract["expected_counts"]["ocr_failed_review"] = True
    elif damage == "boolean-page":
        rows[0]["page_count"] = True
    elif damage == "float-total":
        rows[2]["source_fields"]["total_fen"] = 1.0
    elif damage == "invented-invoice":
        rows[6]["source_fields"]["invoice_number"] = "SYN-V2-V207"
    elif damage == "invented-date":
        rows[6]["source_fields"]["issue_date"] = "2026-08-15"
    elif damage == "invented-category":
        rows[0]["source_fields"]["expense_category_candidate"] = "office"
    elif damage == "silently-repaired-conflict":
        rows[7]["source_fields"]["total_fen"] = 10600
    elif damage == "manual-overwrites-source":
        rows[0]["manual_supplement"]["total_fen"] = 10600
    elif damage == "manual-on-pending":
        rows[6]["manual_supplement"]["issue_date"] = "2026-08-15"
    elif damage == "wrong-provenance":
        rows[0]["manual_provenance"] = "recognized-from-source"
    elif damage == "wrong-script":
        rows[8]["provider_script"] = "normal"
    elif damage == "missing-error":
        rows[8]["expected_errors"].pop()
    elif damage == "extra-error":
        rows[0]["expected_errors"].append("invented")
    elif damage == "duplicate-error":
        rows[7]["expected_errors"].append("money_total_mismatch")
    elif damage == "wrong-page-count":
        rows[10]["page_count"] = 1
    elif damage == "partial-archived":
        rows[11]["expected_outcome"] = "CONFIRMED_ARCHIVED"
    elif damage == "pending-confirmed":
        rows[9]["expected_receipt_state"] = "CONFIRMED"
    elif damage == "wrong-period":
        rows[0]["period"] = "2026-07"
    elif damage == "missing-rejection":
        rows[6]["confirmation_http_status"] = None
    elif damage == "invented-tax":
        rows[2]["source_fields"]["tax_fen"] = 0
    elif damage == "wrong-package-total":
        contract["expected_package_total_fen"] += 1
    with pytest.raises(AssertionError):
        _assert_contract(contract)


def test_v2001_json_reader_rejects_duplicate_keys():
    with pytest.raises(ValueError, match="duplicate JSON key"):
        json.loads('{"source_fields":{},"source_fields":{"total_fen":1}}', object_pairs_hook=_unique_keys)


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_v2001_json_reader_rejects_nonfinite_numbers(constant):
    with pytest.raises(ValueError, match="non-finite JSON value"):
        json.loads('{"total_fen":' + constant + '}', parse_constant=_reject_constant)
