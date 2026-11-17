"""Document SOP observes five native facts; it is not contract fulfillment."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
from core.store import encoded
from tests.test_workflows import key, command, template, case, post
from tests.test_flows import TEXT, intake, confirm, completion
from tests import test_legal_document_versions as docs
from tests.test_workflow_evidence import upload as upload_workflow_original
from tests.conftest import business_database_paths

BASE = "/api/workflows/legal"
CODE = "B-06-DOCUMENTS"
STEPS = ("review", "final", "sign", "match", "materials")
ACTIONS = ("legal.document_review", "legal.document_final", "legal.document_sign",
           "legal.document_match", "legal.document_materials")


def spec(c):
    response = c.get(BASE + "/linked-templates")
    assert response.status_code == 200
    values = [item for item in response.json() if item["definition"]["code"] == CODE]
    assert len(values) == 1, "Document SOP must be offered separately from fulfillment."
    assert values[0]["subject_kind"] == "contract_document"
    return values[0]["definition"]


def begin(c, native, definition=None):
    return case(c, template(c, BASE, definition or spec(c)), BASE,
                subject_id="document:" + native["id"])


def fresh(c, row):
    response = c.get(BASE + "/cases/" + row["id"])
    assert response.status_code == 200, response.text
    return response.json()


def action_body(row, action, step=None):
    return command(row, action=action, step=step, confirmed=True,
                   note="本人核对虚构文稿办理事实，不代替签署或履约。",
                   source_fingerprint=row["business_check"]["fingerprint"],
                   evidence=[{"description": "对照本合同原件及已保存的实际结果"}]
                   if action == "complete_step" else [])


def act(c, row, action="complete_step", step=None, status=200):
    return post(c, BASE + "/cases/" + row["id"] + "/action",
                action_body(row, action, step), status)


def prepared(c, text=TEXT):
    native = docs.finalize(c, confirm(c, intake(c, text)))
    native, original = docs.upload(c, native, "【测试资料】已签合同全文、测试双方签章及日期。")
    native = docs.sign(c, native, original)
    native = post(c, docs.path(native, "/confirm-signed"), docs.signed_body(c, native, [original]))
    return native, original


def closed(c, native):
    row = begin(c, native)
    for step in STEPS:
        row = act(c, row, step=step)
    return act(c, row, "close")


def snapshot(setup):
    root = setup[2]
    result = {}
    for path in business_database_paths(root):
        with sqlite3.connect(path) as db:
            schema = list(db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"))
            tables = sorted(item[1] for item in schema if item[0] == "table")
            result[path.relative_to(root).as_posix()] = {
                "schema": schema,
                "tables": {name: list(db.execute('SELECT * FROM "' + name.replace('"', '""') + '"')) for name in tables}}
    result["static"] = {path.relative_to(root).as_posix(): sha256(path.read_bytes()).hexdigest()
                        for path in root.rglob("*") if path.is_file()
                        and path.suffix != ".sqlite3" and not path.name.endswith(("-wal", "-shm", "-journal"))}
    return result


def reject(c, setup, row, action="complete_step", step=None, body=None, expected=409):
    before = snapshot(setup)
    post(c, BASE + "/cases/" + row["id"] + "/action", body or action_body(row, action, step), expected)
    assert snapshot(setup) == before, "Rejected document SOP changed a business/audit/command/identity table."


def archive(c, row):
    response = c.get(BASE + "/cases/" + row["id"] + "/archive")
    assert response.status_code == 200, response.text
    return response.content


def trusted(raw):
    from core.legal_document_workflow_verify import verify_bytes
    return verify_bytes(raw)


def rewrite(raw, mutate):
    with ZipFile(BytesIO(raw)) as packet:
        files = {name: packet.read(name) for name in packet.namelist()}
    manifest = json.loads(files["manifest.json"])
    mutate(files, manifest)
    for name, metadata in manifest["files"].items():
        metadata["size"] = len(files[name])
        metadata["sha256"] = sha256(files[name]).hexdigest()
    files["manifest.json"] = encoded(manifest).encode("utf-8")
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as packet:
        for name, value in files.items():
            packet.writestr(name, value)
    return output.getvalue()


def test_document_sop_is_five_mandatory_checks_not_fulfillment(client):
    definition = spec(client)
    assert [step["action"] for step in definition["steps"]] == list(ACTIONS)
    assert not any(step["optional"] or step["when"] for step in definition["steps"])
    old = next(item for item in client.get(BASE + "/linked-templates").json()
               if item["definition"]["code"] == "B-06-LINKED")
    assert len(old["definition"]["steps"]) == 4 and old["subject_kind"] == "contract"
    native = confirm(client, intake(client))
    subjects = client.get(BASE + "/subjects").json()
    assert any(item["id"] == native["id"] and item["kind"] == "contract" for item in subjects)
    assert any(item["id"] == "document:" + native["id"] and item["kind"] == "contract_document" for item in subjects)


def test_each_stage_requires_saved_native_fact_and_does_not_write_it(client, setup):
    native = confirm(client, intake(client)); row = begin(client, native)
    reject(client, setup, row, step="final")
    before = setup[1].state.domains["legal"].store.export()
    row = act(client, row, step="review")
    assert setup[1].state.domains["legal"].store.export() == before
    reject(client, setup, row, step="final")
    native = docs.finalize(client, native); row = act(client, fresh(client, row), step="final")
    reject(client, setup, row, step="sign")
    native, original = docs.upload(client, native, "【测试资料】文稿已签的完整文件，不是未签草稿。")
    native = docs.sign(client, native, original); row = act(client, fresh(client, row), step="sign")
    reject(client, setup, row, step="match")
    native = post(client, docs.path(native, "/confirm-signed"), docs.signed_body(client, native, [original]))
    before = setup[1].state.domains["legal"].store.export()
    row = act(client, fresh(client, row), step="match"); row = act(client, row, step="materials")
    row = act(client, row, "close")
    assert row["business_check"]["closed_current"] and row["data"]["status"] == "completed"
    assert setup[1].state.domains["legal"].store.export() == before
    assert native["data"]["status"] == "active" and not native["data"].get("obligations")
    assert all(value["result"]["business"]["observational"] for value in row["data"]["steps"].values())
    assert trusted(archive(client, row))["fulfillment_closed_verified"] is False


@pytest.mark.parametrize("mutation", ["omit", "duplicate", "optional", "order", "conditional", "mix"])
def test_template_cannot_bypass_document_checkpoints(client, setup, mutation):
    definition = deepcopy(spec(client))
    if mutation == "omit": definition["steps"].pop()
    elif mutation == "duplicate": definition["steps"][-1]["action"] = definition["steps"][0]["action"]
    elif mutation == "optional": definition["steps"][2]["optional"] = True
    elif mutation == "order": definition["steps"][2]["depends_on"] = []
    elif mutation == "conditional":
        definition["materials"] = [{"key": "choose", "label": "测试选择", "kind": "choice", "choices": ["办理", "不办理"]}]
        definition["steps"][2]["when"] = {"material": "choose", "equals": "办理"}
    else: definition["steps"][-1]["action"] = "legal.contract_archive"
    before = snapshot(setup)
    post(client, BASE + "/templates", {"key": key(), "definition": definition}, 422)
    assert snapshot(setup) == before


@pytest.mark.parametrize("which", ["plain", "old-template", "other-domain", "original", "missing"])
def test_document_binding_is_separate_and_owner_scoped(client, setup, which):
    native, original = prepared(client)
    definition = spec(client)
    selected = "document:" + native["id"]
    if which == "plain": selected = native["id"]
    elif which == "old-template":
        definition = next(item["definition"] for item in client.get(BASE + "/linked-templates").json()
                          if item["definition"]["code"] == "B-06-LINKED")
    elif which == "other-domain": selected = "people:" + native["id"]
    elif which == "original": selected = "document:" + original["id"]
    else: selected = "document:00000000-0000-0000-0000-000000000000"
    t = template(client, BASE, definition); before = snapshot(setup)
    response = client.post(BASE + "/cases", json={"key": key(), "template_id": t["id"],
                           "title": "测试错误办理对象", "synthetic": True, "subject_id": selected})
    assert response.status_code in {404, 409}, response.text
    assert snapshot(setup) == before


@pytest.mark.parametrize("change", ["withdraw-final", "revoke-sign", "new-sign", "review", "damage", "supersede"])
def test_closed_document_changes_reopen_followup_and_keep_history(client, setup, change):
    native, original = prepared(client); row = closed(client, native)
    store = setup[1].state.domains["legal"].store
    if change == "withdraw-final":
        post(client, docs.path(native, "/withdraw-final"), completion(native))
    elif change == "revoke-sign":
        post(client, f"/api/legal/records/{native['id']}/execution/revoke",
             completion(native, evidence=[original["id"]]))
    elif change == "new-sign":
        native = post(client, f"/api/legal/records/{native['id']}/execution/revoke",
                      completion(native, evidence=[original["id"]]))
        docs.sign(client, native, original)
    elif change == "supersede": confirm(client, intake(client, TEXT + "\n另一份变更后的测试文稿", previous_id=native["id"]))
    else:
        with store.connect() as db:
            record = store.get(original["id"] if change == "damage" else native["id"], db)
            if change == "damage": record["data"]["content_base64"] = "broken"
            else: record["data"]["review"]["reviewed_by"] = "另一个测试复核人"
            db.execute("UPDATE records SET data=? WHERE id=?", (encoded(record["data"]), record["id"]))
    current = fresh(client, row)
    assert current["business_check"]["stale_steps"] and not current["business_check"]["closed_current"]
    assert client.get(BASE + "/cases/" + row["id"] + "/archive").status_code == 409
    assert current["data"]["steps"] == row["data"]["steps"], "Observation must not silently rewrite old confirmations."
    reminders = post(client, "/api/reminders/legal/refresh", {})
    assert any(item["data"].get("case_id") == row["id"] and item["data"]["status"] == "open" for item in reminders)


def test_document_recheck_preserves_old_confirmations_and_native_signature(client):
    native, original = prepared(client); row = closed(client, native)
    native = post(client, docs.path(native, "/withdraw-final"), completion(native))
    native = docs.finalize(client, native)
    native = post(client, docs.path(native, "/confirm-signed"), docs.signed_body(client, native, [original]))
    current = fresh(client, row)
    assert "final" in current["business_check"]["stale_steps"]
    current = act(client, current, "reopen"); current = act(client, current, "reopen_step", "final")
    for step in STEPS[1:]: current = act(client, current, step=step)
    current = act(client, current, "close")
    assert current["business_check"]["closed_current"]
    assert current["data"]["steps"]["final"]["history"]
    assert docs.view(client, native)["execution"]["current"]


def test_idempotency_stale_requests_auth_and_csrf_are_atomic(client, setup):
    native, _ = prepared(client); row = begin(client, native)
    body = action_body(row, "complete_step", "review")
    first = post(client, BASE + "/cases/" + row["id"] + "/action", body)
    before = snapshot(setup)
    assert post(client, BASE + "/cases/" + row["id"] + "/action", body) == first
    assert snapshot(setup) == before
    reject(client, setup, first, body={**body, "key": key()})
    reject(client, setup, first, step="final",
           body={**action_body(first, "complete_step", "final"), "source_fingerprint": "0"*64})
    client.headers.pop("x-csrf-token")
    reject(client, setup, first, step="final", expected=403)
    client.cookies.clear()
    assert client.get(BASE + "/cases/" + row["id"] + "/archive").status_code == 401


def test_source_change_during_confirmation_rolls_back_every_table(client, setup, monkeypatch):
    native, _ = prepared(client); row = begin(client, native)
    business = setup[1].state.workflows["legal"].business; inspect = business.inspect_case; calls = 0
    def changed(data):
        nonlocal calls
        result = inspect(data); calls += 1
        if calls == 2: result["fingerprint"] = "0"*64
        return result
    monkeypatch.setattr(business, "inspect_case", changed)
    reject(client, setup, row, step="review")
    monkeypatch.setattr(business, "inspect_case", inspect)
    assert fresh(client, row) == row


def test_material_archive_keeps_rebound_unfinished_document_as_history(client):
    old = confirm(client, intake(client, TEXT + "\n旧测试文稿，仅核对正文，尚未定稿"))
    row = begin(client, old); row = act(client, row, step="review")
    native, _ = prepared(client)
    row = post(client, BASE + "/cases/" + row["id"] + "/binding",
               command(row, subject_id="document:"+native["id"], confirmed=True, reason="明确更正本次文稿办理对象"))
    for step in STEPS: row = act(client, row, step=step)
    row = act(client, row, "close")
    raw = archive(client, row); result = trusted(raw)
    assert result["contract_id"] == native["id"] and result["historical_bindings"] == 1
    with ZipFile(BytesIO(raw)) as packet:
        history = packet.read("documents/" + old["id"] + "/materials.zip")
        with ZipFile(BytesIO(history)) as inner:
            manifest = json.loads(inner.read("manifest.json"))
            assert manifest["document_current_at_export"] is False
            assert inner.read("contracts/"+old["id"]+"/source.txt") == old["data"]["source"].encode("utf-8")
    from core.legal_document_archive_verify import verify_bytes
    with pytest.raises(ValueError): verify_bytes(history)


@pytest.mark.parametrize("change", ["receipt", "binding", "kind", "current-claim"])
def test_rehashed_document_sop_relationship_forgery_is_rejected(client, change):
    native, _ = prepared(client); row = closed(client, native); raw = archive(client, row)
    def mutate(files, manifest):
        envelope = json.loads(files["workflow/record.json"]); workflow = envelope["payload"]["case"]
        if change == "receipt": workflow["data"]["steps"]["match"]["result"]["business"]["snapshot"]["finalization_id"] = key()
        elif change == "binding": workflow["data"]["binding"]["id"] = key()
        elif change == "kind": workflow["data"]["binding"]["kind"] = "contract"
        else: manifest["fulfillment_closed_verified"] = True
        envelope["sha256"] = sha256(encoded(envelope["payload"]).encode("utf-8")).hexdigest()
        files["workflow/record.json"] = encoded(envelope).encode("utf-8")
    with pytest.raises(ValueError): trusted(rewrite(raw, mutate))


def test_trusted_document_workflow_verifier_runs_isolated_stdlib(client, tmp_path):
    native, _ = prepared(client); row = closed(client, native)
    path = tmp_path / "document-sop.zip"; path.write_bytes(archive(client, row))
    tool = Path(__file__).resolve().parents[1] / "core/legal_document_workflow_verify.py"
    result = subprocess.run([sys.executable, "-I", "-S", str(tool), str(path)], capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.startswith(b"PASS:")


def test_signature_revoke_requires_evidence_without_weakening_native_guard(client, setup):
    native, original = prepared(client)
    endpoint = f"/api/legal/records/{native['id']}/execution/revoke"
    for body in (completion(native), completion(native, evidence=[])):
        before = snapshot(setup)
        post(client, endpoint, body, 422)
        assert snapshot(setup) == before
        assert docs.view(client, native)["execution"]["current"]
    revoked = post(client, endpoint, completion(native, evidence=[original["id"]]))
    assert not docs.view(client, revoked)["execution"]["current"]
    assert revoked["data"]["execution_history"][-1]["previous"]["evidence"] == [original["id"]]


ALIASES = [("binding.updated", "case.binding"), ("materials.updated", "case.materials"),
           ("attachment.uploaded", "case.attachment"), ("deadline.changed", "case.deadline")]


def cached_alias(history_action, audit_action):
    first = {"id": "00000000-0000-4000-8000-000000000013", "kind": "workflow_case",
             "version": 1, "data": {"history": []}}
    last = {**first, "version": 2, "data": {"history": [{"action": history_action}]}}
    commands = [{"key": "command-proof-"+str(value["version"]), "fingerprint": "0"*64, "result": value}
                for value in (first, last)]
    return {"workflow/commands.json": encoded(commands).encode("utf-8")}, last, [{"version": 2, "action": audit_action}]


@pytest.mark.parametrize("history_action,audit_action", ALIASES)
def test_native_command_history_aliases_match_exact_existing_audit(history_action, audit_action):
    from core.legal_document_workflow_verify import commands_for
    assert set(commands_for(*cached_alias(history_action, audit_action))) == {1, 2}


@pytest.mark.parametrize("history_action,audit_action", ALIASES)
def test_native_command_history_aliases_do_not_accept_unrelated_audit(history_action, audit_action):
    from core.legal_document_workflow_verify import commands_for
    with pytest.raises(ValueError, match="history and audit differ"):
        commands_for(*cached_alias(history_action, audit_action + ".unrelated"))


def test_document_materials_original_and_deadline_keep_complete_archive(client):
    native, _ = prepared(client)
    definition = deepcopy(spec(client))
    definition["materials"] = [{"key": "memo", "label": "交接说明", "kind": "text", "required": True},
                               {"key": "original", "label": "办理附件", "kind": "file", "required": True}]
    definition["steps"][0]["materials"] = ["memo", "original"]
    row = begin(client, native, definition)
    row = post(client, BASE + "/cases/" + row["id"] + "/materials",
               command(row, materials={"memo": "本人整理虚构合同交接说明"},
                       reason="补充本次交接材料", confirmed=True))
    row = upload_workflow_original(client, row, b"Synthetic document workflow attachment", base=BASE)
    reference = row["data"]["materials"]["original"]
    row = post(client, BASE + "/cases/" + row["id"] + "/deadline",
               command(row, step="review", due="2026-09-25", reason="本人调整核对安排", confirmed=True))
    for step in STEPS: row = act(client, row, step=step)
    row = act(client, row, "close")
    raw = archive(client, row)
    assert trusted(raw)["document_checkpoints"] == 5
    with ZipFile(BytesIO(raw)) as packet:
        assert packet.read("workflow/originals/" + reference + ".txt") == b"Synthetic document workflow attachment"
    assert {entry["action"] for entry in row["data"]["history"]} >= {"materials.updated", "attachment.uploaded", "deadline.changed"}
