"""Document materials are downloadable before fulfillment, but never self-authenticating."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from core.store import encoded
from tests.test_flows import cmd, confirm, intake, post
from tests.test_legal_document_versions import (
    accept_revision, finalize, path, ready_signed, sign, signed_body, upload, view,
)
from tests.test_legal_clause_review import pair


def ready(client):
    row, original = ready_signed(client)
    row = post(client, path(row, "/confirm-signed"), signed_body(client, row, [original]))
    return row, original


def download(client, row):
    response = client.get(path(row, "/package"))
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/zip")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    return response.content


def members(raw):
    with ZipFile(BytesIO(raw)) as package:
        return {name: package.read(name) for name in package.namelist()}


def rebuild(values):
    manifest = json.loads(values["manifest.json"])
    for name, item in manifest["files"].items():
        item.update(size=len(values[name]), sha256=sha256(values[name]).hexdigest())
    values["manifest.json"] = encoded(manifest).encode("utf-8")
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as package:
        for name, raw in values.items():
            package.writestr(name, raw)
    return output.getvalue()


def verifier():
    from core.legal_document_archive_verify import verify_bytes
    return verify_bytes


def test_current_signed_documents_download_before_fulfillment(client, setup):
    row, original = ready(client)
    assert row["data"]["status"] == "active" and not row["data"].get("obligations")
    before = setup[1].state.domains["legal"].store.export()
    raw = download(client, row)
    assert setup[1].state.domains["legal"].store.export() == before
    files = members(raw)
    manifest = json.loads(files["manifest.json"])
    assert manifest["format"] == "function-legal-document-archive/1"
    assert manifest["contract"]["id"] == row["id"]
    assert manifest["document_current_at_export"] is True
    assert manifest["fulfillment_closed_verified"] is False
    assert manifest["source_authenticity_verified"] is False
    assert verifier()(raw)["contract_id"] == row["id"]
    assert view(client, row)["package_available"] is True
    assert files[f"contracts/{row['id']}/source.txt"].decode("utf-8") == row["data"]["source"]
    raw_original = next(value for name, value in files.items() if f"/originals/{original['id']}" in name)
    assert sha256(raw_original).hexdigest() == original["sha256"]


@pytest.mark.parametrize("stage", ["draft", "reviewed", "finalized", "signing-fact-only", "withdrawn"])
def test_missing_current_document_confirmation_blocks_package_atomically(client, setup, stage):
    if stage == "withdrawn":
        row, _ = ready(client)
        row = post(client, path(row, "/withdraw-final"), cmd(row, confirmed=True, note="测试撤回定稿，保留历史。"))
    else:
        row = intake(client)
        if stage != "draft":
            row = confirm(client, row)
        if stage == "finalized":
            row = finalize(client, row)
        if stage == "signing-fact-only":
            row, original = upload(client, row, "【测试资料】仅登记线下签署，尚未确认定稿。")
            row = sign(client, row, original)
            assert view(client, row)["execution"]["current"] is True
            assert view(client, row)["finalization"]["current"] is False
    store = setup[1].state.domains["legal"].store
    before = store.export()
    response = client.get(path(row, "/package"))
    assert response.status_code == 409, response.text
    assert store.export() == before
    assert view(client, row)["package_available"] is False


def test_archive_contains_only_explicit_contract_chain_and_referenced_originals(client):
    row, original = ready(client)
    unrelated = confirm(client, intake(client, text="【测试资料】其他合同，不得被文稿下载枚举。"))
    row, extra = upload(client, row, "【测试资料】未用于签署的其他履约资料，不应进入本包。")
    raw = download(client, row)
    files = members(raw)
    assert unrelated["id"] not in encoded(json.loads(files["manifest.json"]))
    assert not any(unrelated["id"] in name or extra["id"] in name for name in files)
    assert any(original["id"] in name for name in files)
    assert verifier()(raw)["contract_id"] == row["id"]


def test_refinalization_preserves_old_signed_match_and_both_human_operations(client):
    row, original = ready(client)
    old = deepcopy(row["data"]["document_versions"])
    row = post(client, path(row, "/withdraw-final"), cmd(row, confirmed=True, note="测试保留旧定稿。"))
    row = finalize(client, row)
    row = post(client, path(row, "/confirm-signed"), signed_body(client, row, [original]))
    raw = download(client, row)
    record = json.loads(members(raw)[f"contracts/{row['id']}/record.json"])
    assert record["data"]["document_versions"]["history"][:2] == old["history"]
    assert len(record["data"]["document_versions"]["history"]) == 5
    assert verifier()(raw)["document_operations"] == 5


def test_revised_contract_exports_complete_previous_source_and_accepted_opinions(client):
    previous, row = pair(client)
    row = finalize(client, accept_revision(client, row))
    row, original = upload(client, row, "【测试资料】修订后实际已签原件。")
    row = sign(client, row, original)
    row = post(client, path(row, "/confirm-signed"), signed_body(client, row, [original]))
    raw = download(client, row)
    assert members(raw)[f"contracts/{previous['id']}/source.txt"].decode("utf-8") == previous["data"]["source"]
    assert verifier()(raw)["contract_id"] == row["id"]


@pytest.mark.parametrize("attack", ["wrong-owner", "wrong-final-pointer", "reordered-history", "missing-audit", "forged-signing-link", "bad-original-bytes", "unlisted-member"])
def test_recomputed_zip_hashes_do_not_validate_forged_document_relationships(client, attack):
    row, original = ready(client)
    files = members(download(client, row))
    record_name = f"contracts/{row['id']}/record.json"
    record = json.loads(files[record_name])
    if attack == "wrong-owner":
        name = f"contracts/{row['id']}/originals.json"
        data = json.loads(files[name])
        data["originals"][0]["metadata"]["owner_id"] = "00000000-0000-4000-8000-000000000001"
        files[name] = encoded(data).encode("utf-8")
    elif attack == "missing-audit":
        name = f"contracts/{row['id']}/proof.json"
        data = json.loads(files[name])
        data["events"] = [event for event in data["events"] if event["action"] != "legal.document_signed_confirmed"]
        files[name] = encoded(data).encode("utf-8")
    elif attack == "bad-original-bytes":
        name = next(name for name in files if f"/originals/{original['id']}" in name)
        files[name] = b"forged different signed bytes"
    elif attack == "unlisted-member":
        files["untrusted-program.py"] = b"raise RuntimeError('Do not execute package programs')"
    else:
        ledger = record["data"]["document_versions"]
        if attack == "wrong-final-pointer":
            ledger["finalization"]["id"] = "00000000-0000-4000-8000-000000000002"
        elif attack == "reordered-history":
            ledger["history"] = list(reversed(ledger["history"]))
        elif attack == "forged-signing-link":
            ledger["signed"]["binding"]["signing_event_id"] = "unrelated-signed-event"
        files[record_name] = encoded(record).encode("utf-8")
    with pytest.raises(ValueError):
        verifier()(rebuild(files))


def test_trusted_standalone_verifier_works_with_python_isolated_stdlib_only(client, tmp_path):
    row, _ = ready(client)
    raw = download(client, row)
    from pathlib import Path
    import core.legal_document_archive_verify as module
    script = Path(module.__file__)
    destination = tmp_path / "contract-documents.zip"
    destination.write_bytes(raw)
    result = subprocess.run([sys.executable, "-I", "-S", str(script), str(destination)], capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert b"PASS" in result.stdout


def test_package_requires_authentication(client, setup):
    row, _ = ready(client)
    from fastapi.testclient import TestClient
    outsider = TestClient(setup[1], base_url="http://127.0.0.1")
    assert outsider.get(path(row, "/package")).status_code == 401
