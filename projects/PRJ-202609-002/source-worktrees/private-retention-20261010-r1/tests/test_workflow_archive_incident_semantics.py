"""A checksum-valid closed generic package still needs resolved incident evidence."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
import core.archive_verify as archive_verify
from tests.test_workflows import action, case, command, complete, post, template

DOMAINS = ("finance", "legal", "admin")
BAD = ("open", "retry_pending", "human_takeover", "unknown-status", "confirmation-missing",
       "confirmation-false", "confirmation-string", "confirmation-integer", "resolution-missing",
       "resolution-null", "resolution-list", "evidence-missing", "evidence-empty", "evidence-string",
       "evidence-wrong-item", "evidence-missing-description", "evidence-empty-description",
       "evidence-whitespace-description", "evidence-numeric-description", "evidence-partially-blank")

@pytest.fixture(params=DOMAINS)
def package_data(request, client, setup):
    base = "/api/workflows/" + request.param
    engine = setup[1].state.workflows[request.param]
    definition = {"code": "SYN-ARCHIVE-" + uuid4().hex[:12], "name": "虚构异常归档核验",
        "purpose": "本机合成包，不代表专业审核或真实业务", "materials": [],
        "steps": [{"key": "review", "title": "核对虚构资料", "instructions": "仅用于合成测试"}]}
    row = case(client, template(client, base, spec=definition), base)
    row = complete(client, row, "review", base)
    incident = post(client, base + f'/cases/{row["id"]}/incidents', command(row,
        kind="blocked", step="review", note="SYN-虚构待核对事项", confirmed=True))
    incident = post(client, base + f'/cases/{row["id"]}/incidents/{incident["id"]}/action',
        command(incident, action="resolve", case_version=row["version"], confirmed=True,
            note="SYN-本人已核对虚构异常", evidence=[{"description": "SYN-处理依据"}]))
    row = action(client, row, "close", base)
    before = engine.store.export()
    response = client.get(base + f'/cases/{row["id"]}/archive')
    assert response.status_code == 200
    assert engine.store.export() == before
    with ZipFile(BytesIO(response.content)) as package:
        members = {name: package.read(name) for name in package.namelist()}
    assert json.loads(members["manifest.json"])["scope"] == "workflow-record-and-direct-evidence"
    return members, engine, before

def rewrite(members, tmp_path, change=None):
    files = dict(members)
    envelope = json.loads(files["workflow/record.json"])
    if change:
        change(envelope["payload"])
    envelope["sha256"] = sha256(json.dumps(envelope["payload"], ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode("utf-8")).hexdigest()
    files["workflow/record.json"] = json.dumps(envelope, ensure_ascii=False, indent=2).encode("utf-8")
    manifest = json.loads(files["manifest.json"])
    manifest["files"]["workflow/record.json"].update(size=len(files["workflow/record.json"]),
        sha256=sha256(files["workflow/record.json"]).hexdigest())
    files["manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    path = tmp_path / "synthetic-workflow.zip"
    with ZipFile(path, "x", compression=ZIP_DEFLATED) as package:
        for name, raw in files.items():
            package.writestr(name, raw)
    return path

def damage(payload, variant):
    data = payload["incidents"][0]["data"]
    if variant in {"open", "retry_pending", "human_takeover", "unknown-status"}:
        data["status"] = variant
    elif variant.startswith("confirmation-"):
        value = variant.removeprefix("confirmation-")
        if value == "missing":
            data.pop("resolution_confirmed")
        else:
            data["resolution_confirmed"] = {"false": False, "string": "true", "integer": 1}[value]
    elif variant.startswith("resolution-"):
        value = variant.removeprefix("resolution-")
        if value == "missing":
            data.pop("resolution")
        else:
            data["resolution"] = None if value == "null" else []
    else:
        value = variant.removeprefix("evidence-")
        if value == "missing":
            data["resolution"].pop("evidence")
        else:
            data["resolution"]["evidence"] = {"empty": [], "string": "SYN-依据",
                "wrong-item": ["SYN-依据"], "missing-description": [{}],
                "empty-description": [{"description": ""}], "whitespace-description": [{"description": "  \t"}],
                "numeric-description": [{"description": 243}],
                "partially-blank": [{"description": "SYN-依据"}, {"description": " "}]}[value]

@pytest.mark.parametrize("variant", BAD)
def test_checksum_valid_package_with_unresolved_or_invalid_incident_is_rejected(package_data, tmp_path, variant):
    members, engine, before = package_data
    path = rewrite(members, tmp_path, lambda payload: damage(payload, variant))
    with pytest.raises(ValueError, match="incident|Incident|exception|Exception"):
        archive_verify.verify(path)
    assert engine.store.export() == before

def test_resolved_incident_with_confirmed_nonempty_evidence_remains_verifiable(package_data, tmp_path):
    members, engine, before = package_data
    result = archive_verify.verify(rewrite(members, tmp_path))
    assert result["result"] == "PASS"
    assert "not professional approval" in result["warning"]
    assert engine.store.export() == before

def test_legacy_generic_package_without_incidents_remains_verifiable(package_data, tmp_path):
    members, engine, before = package_data
    def remove(payload):
        payload.pop("incidents")
        payload.pop("incident_events")
    assert archive_verify.verify(rewrite(members, tmp_path, remove))["result"] == "PASS"
    assert engine.store.export() == before

def test_trusted_embedded_standalone_verifier_matches_API_rule(package_data, tmp_path):
    members, engine, before = package_data
    trusted = Path(archive_verify.__file__).read_bytes()
    assert members["Verify-Archive.py"] == trusted
    program = tmp_path / "Trusted-Verify.py"
    program.write_bytes(trusted)
    path = rewrite(members, tmp_path, lambda payload: damage(payload, "open"))
    job = subprocess.run([sys.executable, "-X", "utf8", "-B", str(program), str(path)],
        capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    assert job.returncode == 1
    assert json.loads(job.stdout)["result"] == "FAIL"
    assert engine.store.export() == before
