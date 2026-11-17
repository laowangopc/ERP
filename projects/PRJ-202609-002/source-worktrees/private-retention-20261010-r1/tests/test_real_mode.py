"""Fictional fixtures without TEST naming exercise the real-data contract."""
import base64
from datetime import date
from pathlib import Path
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from app import create_app
from core.mode import data_root
from core.store import Store
from deploy.recovery import backup, restore
from tests.test_flows import post, key, cmd, completion, tasks, material_plan

PASSWORD = "Real-Fixture-Password-2026!"
TEXT = "合同名称：办公维护服务\n对方：示例服务商\n金额：800.00\n履约日期：2026-10-01\n履约事项：交付设备维护报告"


def connect(root, password=PASSWORD):
    app = create_app(root, password=PASSWORD, mode="production", today=lambda: date(2026, 9, 15))
    client = TestClient(app, base_url="http://127.0.0.1")
    response = post(client, "/api/login", {"username": "admin", "password": password})
    client.headers["x-csrf-token"] = response["csrf"]
    return client, app


@pytest.fixture
def real(tmp_path):
    root = data_root(tmp_path / "real", "production", initialize=True)
    client, app = connect(root)
    return client, app, root


def test_real_contract_original_confirm_archive_restart(real):
    client, app, root = real
    raw = TEXT.encode("utf-8")
    body = {"filename": "维护服务.txt", "content_base64": base64.b64encode(raw).decode(), "synthetic": False}
    post(client, "/api/legal/documents/preview", body)
    row = post(client, "/api/legal/documents/intake", {**body, "key": key()})
    assert client.get(f"/api/legal/documents/{row['id']}/original").content == raw
    row = post(client, f"/api/legal/records/{row['id']}/confirm", cmd(row, title="办公维护服务", party="示例服务商",
        amount="800.00", due="2026-10-01", obligation="交付设备维护报告", confirmed=True))
    assert row["data"]["review"]["by"] == "admin"
    for action in ("complete", "archive"):
        row = post(client, f"/api/legal/records/{row['id']}/{action}", completion(row))
    again, _ = connect(root)
    assert again.get(f"/api/legal/records/{row['id']}").json() == row
    assert (root / "legal/records.sqlite3").is_file()
    assert not (root / "legal/test.sqlite3").exists()


def test_real_hr_asset_departure_closure(real):
    client, _, _ = real
    person = post(client, "/api/people/records", {"key": key(), "code": "P001", "name": "示例同事", "role": "运营专员",
        "start": "2026-09-01", "probation_end": "2026-10-01", "synthetic": False})
    person = material_plan(client, person)
    person = tasks(client, person)
    person = post(client, f"/api/people/records/{person['id']}/activate", completion(person))
    item = post(client, "/api/admin/records", {"key": key(), "code": "A001", "title": "办公电脑", "category": "asset",
        "due": "2026-09-15", "amount": "3500.00", "note": "示例资产", "synthetic": False})
    for action in ("approve", "fulfill"):
        item = post(client, f"/api/admin/records/{item['id']}/{action}", completion(item))
    item = post(client, f"/api/admin/records/{item['id']}/loan", cmd(item, employee_id=person["id"], confirmed=True))
    person = post(client, f"/api/people/records/{person['id']}/depart", cmd(person, end="2026-09-15", confirmed=True))
    person = tasks(client, person)
    # Fictional production-mode data still needs explicit, owned settlement evidence.
    from tests.test_offboarding_settlement import reviewed, check
    reviewed(client, person)
    assert check(client, person)['ready']
    post(client, f"/api/people/records/{person['id']}/finish", completion(person), 409)
    post(client, f"/api/admin/records/{item['id']}/return", completion(item))
    result = post(client, f"/api/people/records/{person['id']}/finish", completion(person))
    assert result["data"]["status"] == "departed"


@pytest.mark.parametrize("path,body", [
    ("/api/legal/intake", {"key": str(uuid4()), "text": TEXT}),
    ("/api/people/records", {"key": str(uuid4()), "code": "TEST-P01", "name": "测试同事", "role": "运营专员", "start": "2026-09-01", "probation_end": "2026-10-01"}),
    ("/api/admin/records", {"key": str(uuid4()), "code": "TEST-A01", "title": "办公电脑", "category": "asset", "due": "2026-09-15"}),
    ("/api/agents/legal/ask", {"question": "哪些事项要处理"}),
])
def test_real_rejects_test_payload_flag(real, path, body):
    post(real[0], path, {**body, "synthetic": True}, 422)


def test_mode_directory_and_export_isolation(real, tmp_path):
    _, app, root = real
    with pytest.raises(ValueError):
        create_app(root, password=PASSWORD)
    with pytest.raises(ValueError):
        data_root(root, "synthetic-only", initialize=True)
    bundle = app.state.domains["legal"].store.export()
    assert bundle["payload"]["format"] == "function-real-export/1"
    with pytest.raises(ValueError):
        Store(tmp_path / "test-legal", "legal").restore_empty(bundle)
    with pytest.raises(ValueError):
        Store(root / "legal", "legal")


def test_password_change_revokes_sessions_and_survives_restart(real):
    c, app, root = real
    second = TestClient(app, base_url="http://127.0.0.1")
    post(second, "/api/login", {"username": "admin", "password": PASSWORD})
    new_password = "Changed-Real-Password-2026!"
    post(c, "/api/account/password", {"old_password": "incorrect", "new_password": new_password}, 401)
    post(c, "/api/account/password", {"old_password": PASSWORD, "new_password": new_password})
    assert c.get("/api/session").status_code == 401
    assert second.get("/api/session").status_code == 401
    restarted, _ = connect(root, password=new_password)
    post(restarted, "/api/login", {"username": "admin", "password": PASSWORD}, 401)


def test_real_backup_restores_mode_identity_and_agent_audit(real, tmp_path):
    c, _, root = real
    row = post(c, "/api/legal/intake", {"key": key(), "text": TEXT, "synthetic": False})
    post(c, "/api/agent-runs/proposals", {"domain": "legal", "intent": "legal.contract.review", "payload": {"id": row["id"]}})
    zip_path = tmp_path / "backup.zip"
    backup(root, zip_path)
    target = Path("D:/CodexRuntime/function-agents-integration") / ("real-restore-" + uuid4().hex)
    restore(zip_path, target)
    restored, _ = connect(target)
    assert restored.get(f"/api/legal/records/{row['id']}").json() == row
    assert restored.get("/api/agent-runs/audit").json() == c.get("/api/agent-runs/audit").json()
    with pytest.raises(ValueError):
        create_app(target, password=PASSWORD)


def test_real_runtime_and_local_assistant(real):
    c, _, _ = real
    assert c.get("/health").json()["mode"] == "production"
    assert c.get("/api/runtime").json()["real_data"] is True
    result = post(c, "/api/agents/legal/ask", {"question": "现在要做什么", "synthetic": False})
    assert result["model"] is None and result["mutated"] is False


def test_missing_real_account_never_resets_to_install_password(real):
    _, _, root = real
    # Move only the test-owned fixture, preserving it for inspection.
    (root / "identity/account.json").rename(root / "identity/account.saved.json")
    with pytest.raises(ValueError, match="never reset"):
        connect(root)
    assert not (root / "identity/account.json").exists()
