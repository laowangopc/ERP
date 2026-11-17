"""TC-LOOP-001: independently authored sample truth is not a provider oracle."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest


PROJECT = Path(__file__).resolve().parents[3]
EXPECTATIONS = PROJECT / "fixtures/expectations/receipt-loop-v1.json"
MANIFEST_SHA256 = "05bb0de514d82e6e08fc23810788ae8a982fcfb904cc311b9e7bcca9659a5a66"
FIELDS = {
    "document_kind", "expense_category_candidate", "issuer_name", "invoice_number",
    "issue_date", "currency", "subtotal_fen", "tax_fen", "total_fen",
}
KINDS = {
    "S01": "ordinary_invoice", "S02": "ordinary_invoice",
    "S03": "ordinary_invoice", "S04": "ordinary_invoice",
    "S05": "ordinary_invoice", "S06": "ordinary_invoice",
    "S07": "special_invoice_candidate", "S08": "special_invoice_candidate",
    "S09": "special_invoice_candidate", "S10": "special_invoice_candidate",
    "S11": "transport", "S12": "transport", "S13": "transport", "S14": "transport",
    "S15": "hotel_dining", "S16": "hotel_dining", "S17": "hotel_dining", "S18": "hotel_dining",
    "S19": "retail_office_platform", "S20": "retail_office_platform",
    "S21": "retail_office_platform", "S22": "retail_office_platform",
    "S23": "bank_payment", "S24": "bank_payment", "S25": "bank_payment",
    "S26": "ordinary_invoice", "S27": "ordinary_invoice",
}
CATEGORIES = {
    "ordinary_invoice": "office", "special_invoice_candidate": "office",
    "transport": "travel", "hotel_dining": "lodging",
    "retail_office_platform": "retail", "bank_payment": "banking",
}
COUNTS = {
    "inputs": 30, "receipts": 28, "confirmed": 26,
    "closed_duplicate_sources": 1, "rejected_sources": 1, "pending_manual": 2,
}


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _load():
    return json.loads(EXPECTATIONS.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicate_keys)


def _assert_contract(contract):
    assert set(contract) == {"schema_version", "expected_counts", "samples"}
    assert contract["schema_version"] == "registered-sample-loop/v1"
    assert contract["expected_counts"] == COUNTS
    assert all(type(value) is int for value in contract["expected_counts"].values())
    records = contract["samples"]
    assert type(records) is list
    assert [row["id"] for row in records] == [f"S{number:02}" for number in range(1, 31)]
    for row in records:
        sample_id = row["id"]
        expected_keys = {
            "id", "source_truth", "expected_candidate", "manual_supplement",
            "manual_provenance", "period", "expected_outcome",
        }
        if sample_id == "S26":
            expected_keys.add("duplicate_of")
            assert row["duplicate_of"] == "S01"
        if sample_id == "S27":
            expected_keys.add("same_name_as")
            assert row["same_name_as"] == "S01"
        assert set(row) == expected_keys
        truth = row["source_truth"]
        assert type(truth) is dict and set(truth) == FIELDS
        expected_truth = {field: None for field in FIELDS}
        if sample_id in KINDS:
            issuer_id = "S01" if sample_id == "S26" else sample_id
            expected_truth.update(
                document_kind=KINDS[sample_id], issuer_name=f"测试供应商 {issuer_id}",
                issue_date="2026-08-27", currency="CNY", total_fen=12345,
            )
        assert truth == expected_truth
        if truth["total_fen"] is not None:
            assert type(truth["total_fen"]) is int
        candidate = row["expected_candidate"]
        if sample_id == "S29":
            assert candidate is None
        else:
            assert candidate == {"schema_version": "receipt-fields/v1", **expected_truth}
            assert len(candidate) == 10
        if sample_id in {"S26", "S28", "S29", "S30"}:
            assert row["manual_supplement"] == {}
            assert row["manual_provenance"] is None and row["period"] is None
            assert row["expected_outcome"] == {
                "S26": "CLOSED_DUPLICATE", "S29": "REJECTED_INPUT",
                "S28": "PENDING_MANUAL", "S30": "PENDING_MANUAL",
            }[sample_id]
        else:
            expected_manual = {"expense_category_candidate": CATEGORIES[KINDS[sample_id]]}
            if KINDS[sample_id] in {"ordinary_invoice", "special_invoice_candidate"}:
                expected_manual.update(
                    invoice_number=f"SIMULATED-USER-{sample_id}", subtotal_fen=12345, tax_fen=0,
                )
            assert row["manual_supplement"] == expected_manual
            assert all(
                type(value) is int
                for field, value in row["manual_supplement"].items() if field.endswith("_fen")
            )
            assert all(truth[field] is None for field in row["manual_supplement"])
            assert row["manual_provenance"] == "synthetic-user-input-not-source"
            assert row["period"] == "2026-08"
            assert row["expected_outcome"] == "CONFIRMED_ARCHIVED"
    assert Counter(row["expected_outcome"] for row in records) == {
        "CONFIRMED_ARCHIVED": 26, "CLOSED_DUPLICATE": 1,
        "REJECTED_INPUT": 1, "PENDING_MANUAL": 2,
    }
    assert sum("invoice_number" in row["manual_supplement"] for row in records) == 11


def test_loop001_independent_expected_contract_has_thirty_explicit_outcomes():
    _assert_contract(_load())


def test_loop001_old_manifest_and_all_registered_input_bytes_are_unchanged():
    manifest_path = PROJECT / "fixtures/manifest.json"
    payload = manifest_path.read_bytes()
    assert sha256(payload).hexdigest() == MANIFEST_SHA256
    manifest = json.loads(payload)
    assert [row["id"] for row in manifest["samples"]] == [row["id"] for row in _load()["samples"]]
    for row in manifest["samples"]:
        assert row["provenance"] == row["authorization"] == "synthetic"
        assert sha256((manifest_path.parent / row["path"]).read_bytes()).hexdigest() == row["sha256"]


@pytest.mark.parametrize("damage", [
    "missing", "duplicate-id", "source-invention", "candidate-invention", "manual-provenance",
    "manual-source-overwrite", "unknown-auto-confirm", "unknown-invoice", "duplicate-receipt",
    "rejected-candidate", "extra-key", "boolean-count", "boolean-manual-tax",
])
def test_loop001_contract_checks_reject_independent_truth_corruption(damage):
    contract = deepcopy(_load())
    rows = contract["samples"]
    if damage == "missing":
        rows.pop()
    elif damage == "duplicate-id":
        rows[1]["id"] = "S01"
    elif damage == "source-invention":
        rows[0]["source_truth"]["tax_fen"] = 0
    elif damage == "candidate-invention":
        rows[0]["expected_candidate"]["invoice_number"] = "invented"
    elif damage == "manual-provenance":
        rows[0]["manual_provenance"] = "source"
    elif damage == "manual-source-overwrite":
        rows[0]["manual_supplement"]["total_fen"] = 12345
    elif damage == "unknown-auto-confirm":
        rows[27]["expected_outcome"] = "CONFIRMED_ARCHIVED"
    elif damage == "unknown-invoice":
        rows[29]["expected_candidate"]["document_kind"] = "ordinary_invoice"
    elif damage == "duplicate-receipt":
        rows[25]["duplicate_of"] = "S27"
    elif damage == "rejected-candidate":
        rows[28]["expected_candidate"] = deepcopy(rows[29]["expected_candidate"])
    elif damage == "extra-key":
        rows[0]["production_path"] = "not allowed"
    elif damage == "boolean-count":
        contract["expected_counts"]["rejected_sources"] = True
    elif damage == "boolean-manual-tax":
        rows[0]["manual_supplement"]["tax_fen"] = False
    with pytest.raises(AssertionError):
        _assert_contract(contract)


def test_loop001_duplicate_json_keys_are_not_silently_discarded():
    with pytest.raises(ValueError, match="duplicate JSON key"):
        json.loads('{"source_truth": {}, "source_truth": {"invented": 1}}', object_pairs_hook=_no_duplicate_keys)
