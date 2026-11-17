"""FC-OPS-001..007 pre-registered: auth, safe status/history, confirmed backup.

001: authenticate before reads; 002: safe mode/config and disabled defaults;
003: at most 25 recent metadata rows, no raw paths/status; 004: CSRF/password;
005: strict bounded form, no path/URL input; 006: one runtime-mediated call;
007: safe errors, no external service, credentials, or automatic backup.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from finance_receipts.persistence.models import BackupRun
from support import csrf


def configured(wb, *, failure=None, statuses=("VERIFIED", "VERIFIED")):
    backup = SimpleNamespace(repository_kinds={"A": "local", "B": "remote"},
                             secret_path="E:/private-secret-backup")
    calls = []

    def run(service):
        calls.append(service)
        if failure:
            raise failure
        if statuses is None:
            return None
        return {"A": SimpleNamespace(verification_status=statuses[0]),
                "B": SimpleNamespace(verification_status=statuses[1])}

    wb.app.state.backup_service = backup
    wb.app.state.runtime_service = SimpleNamespace(backup=run)
    return backup, calls


def post(wb, fields=None, **kwargs):
    base = {"csrf_token": csrf(wb.client.get("/operations").text), "confirm_password": "correct"}
    return wb.client.post("/operations/backup", data={**base, **(fields or {})}, **kwargs)


@pytest.mark.parametrize("method,path", [("get", "/operations"), ("post", "/operations/backup")])
def test_ops001_auth_before_configuration_history_or_backup(wb, method, path):
    _, calls = configured(wb)
    wb.app.state.engine = object()  # Reading history before auth cannot succeed.
    response = getattr(wb.client, method)(path)
    assert response.status_code == 401
    assert calls == []


def test_ops002_unconfigured_safe_status_and_disabled_button(wb):
    wb.login()
    response = wb.client.get("/operations")
    assert response.status_code == 200
    assert 'aria-current="page">运行与备份' in response.text
    assert "离线试用" in response.text
    assert response.text.count("未配置") >= 2
    assert "尚未配置备份位置" in response.text
    assert 'type="submit" disabled' in response.text
    assert "尚无备份记录" in response.text
    assert "离线试用" in response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"


@pytest.mark.parametrize("profile,enabled,label", [
    ("offline-registered-replay", False, "离线试用"),
    ("glm-flash-synthetic", False, "模型试用"),
    ("siliconflow-synthetic", False, "模型试用"),
    ("siliconflow-receipts", True, "云端识别"),
    ("SECRET_INTERNAL_PATH", False, "当前模式待确认"),
])
def test_ops002_modes_configured_without_paths(wb, profile, enabled, label):
    wb.login()
    _, calls = configured(wb)
    wb.app.state.processing_profile = profile
    wb.app.state.cloud_receipts_enabled = enabled
    response = wb.client.get("/operations")
    assert response.status_code == 200 and label in response.text
    assert 'type="submit" disabled' not in response.text
    assert "private-secret-backup" not in response.text
    assert "SECRET_INTERNAL_PATH" not in response.text
    assert calls == []


def test_ops003_recent_history_bounded_and_safe(wb):
    wb.login()
    now = datetime(2026, 9, 1, tzinfo=timezone.utc)
    with Session(wb.engine) as session:
        for index in range(28):
            session.add(BackupRun(id=str(uuid4()), repository_id="A" if index != 27 else "E:/SECRET",
                started_at=now + timedelta(minutes=index), finished_at=now + timedelta(minutes=index + 1),
                snapshot_id="E:/SNAPSHOT_SECRET", verification_status="VERIFIED" if index != 27 else "INTERNAL_SECRET"))
        session.commit()
    response = wb.client.get("/operations")
    assert response.status_code == 200
    assert response.text.count('data-backup-run') == 25
    assert "已完成并校验" in response.text and "结果待核对" in response.text
    assert "SECRET" not in response.text and "VERIFIED" not in response.text


@pytest.mark.parametrize("fields,status", [
    ({"csrf_token": "wrong"}, 403), ({"confirm_password": "wrong"}, 403),
    ({"confirm_password": ""}, 422), ({"confirm_password": "x" * 1025}, 422),
    ({"repository": "E:/private"}, 422), ({"url": "https://invalid.example"}, 422),
])
def test_ops004_005_reject_without_backup(wb, fields, status):
    wb.login()
    _, calls = configured(wb)
    response = post(wb, fields)
    assert response.status_code == status
    assert calls == []
    assert "invalid.example" not in response.text and "E:/private" not in response.text


def test_ops005_reject_duplicate_fields_extra_query_and_large_body(wb):
    wb.login()
    _, calls = configured(wb)
    token = csrf(wb.client.get("/operations").text)
    body = urlencode([("csrf_token", token), ("confirm_password", "correct"), ("confirm_password", "correct")])
    headers = {"content-type": "application/x-www-form-urlencoded"}
    assert wb.client.post("/operations/backup", content=body, headers=headers).status_code == 422
    assert wb.client.post("/operations/backup", content="x" * 8193, headers=headers).status_code == 413
    assert wb.client.post("/operations/backup?repository=A", content=body, headers=headers).status_code == 422
    assert wb.client.get("/operations?path=E:/private").status_code == 422
    assert calls == []


def test_ops006_calls_runtime_once_after_reconfirmation(wb):
    wb.login()
    backup, calls = configured(wb)
    response = post(wb)
    assert response.status_code == 303 and response.headers["location"] == "/operations"
    assert response.headers["cache-control"] == "no-store"
    assert calls == [backup]
    assert "correct" not in response.text


def test_ops007_unconfigured_and_error_safe(wb):
    wb.login()
    assert post(wb).status_code == 409
    _, calls = configured(wb, failure=RuntimeError("E:/SECRET bearer SECRET"))
    response = post(wb)
    assert response.status_code == 503
    assert "SECRET" not in response.text and "稍后" in response.text
    assert len(calls) == 1


@pytest.mark.parametrize("statuses", [("BACKUP_FAILED", "VERIFIED"),
    ("STATE_FAILED", "VERIFIED"), ("STATE_UNKNOWN", "VERIFIED"), None])
def test_ops007_nonthrowing_failure_without_history_is_not_silent(wb, statuses):
    wb.login()
    _, calls = configured(wb, statuses=statuses)
    response = post(wb)
    assert response.status_code == 503
    assert "本次备份尚未确认完成" in response.text
    assert "STATE_" not in response.text
    assert len(calls) == 1
