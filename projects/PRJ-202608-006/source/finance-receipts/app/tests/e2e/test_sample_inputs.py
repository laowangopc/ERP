"""Input format and deterministic bytes must work with the real intake."""
import json
from hashlib import sha256
from support import PROJECT, Workbench, sample


def test_numbered_samples_are_real_supported_intake_inputs(tmp_path):
    wb = Workbench(tmp_path)
    for number in range(1, 31):
        if number == 29:
            continue
        path = sample(f"S{number:02d}")
        result = wb.accept(path.read_bytes(), f"S{number:02d}/{path.name}")
        assert result.receipt is not None, f"S{number:02d} must be a supported receipt format"
        assert result.source.state == ("DUPLICATE_HELD" if number == 26 else "HASHED")
        assert result.receipt.sha256 == sha256(path.read_bytes()).hexdigest()


def test_manifest_declares_only_domain_document_kinds():
    manifest = json.loads((PROJECT / "fixtures/manifest.json").read_text(encoding="utf-8"))
    assert {item["expected_type"] for item in manifest["samples"][:25]} == {"ordinary_invoice", "special_invoice_candidate", "transport", "hotel_dining", "retail_office_platform", "bank_payment"}
