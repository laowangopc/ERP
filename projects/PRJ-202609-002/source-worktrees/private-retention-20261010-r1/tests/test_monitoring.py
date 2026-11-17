from datetime import datetime, timezone
import json
import pytest

from production.monitoring import RuntimeMonitoring
from production.monitoring_state import MonitoringAlertState
from production.model_gateway import ModelGateway, ProviderConfig
from production.usage_ledger import UsageBudget, UsageLedger
from app import create_app
from fastapi.testclient import TestClient
from tests.conftest import PASSWORD


class FakeService:
    def __init__(self, rows=None):
        self.rows = rows or []

    def list(self):
        return self.rows


class FakeReminders:
    def __init__(self, *, running=True, failed=None, last_scan="2026-09-30T02:00:00+00:00", rows=None):
        self.domains = {"admin": FakeService(rows if rows is not None else [{"data": {"status": "open"}}])}
        self._status = {"running": running, "failed_domains": failed or [],
                        "last_scan": last_scan, "interval_seconds": 30}

    def status(self):
        return self._status


def test_synthetic_snapshot_is_safe_and_reports_reminder_state(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    current = datetime(2026, 9, 30, 2, 1, tzinfo=timezone.utc)
    result = RuntimeMonitoring(root, "synthetic-only", reminders=FakeReminders(), now=current).snapshot()
    assert result["schema"] == "function-agents-monitoring/1"
    assert result["healthy"] is True
    assert result["checks"]
    assert {item["id"] for item in result["checks"]} >= {"disk", "backups", "certificate", "reminders"}
    assert next(item for item in result["checks"] if item["id"] == "business_stagnation")["status"] == "pass"
    assert next(item for item in result["checks"] if item["id"] == "backups")["status"] == "not_applicable"
    assert "run" not in json.dumps(result, ensure_ascii=False)


def test_production_backup_failure_is_critical_without_path_or_body(tmp_path):
    install = tmp_path / "install"
    root = install / "data"
    backup = install / "backups"
    root.mkdir(parents=True)
    backup.mkdir()
    event = backup / "cycle-20260930-020000.json"
    event.write_text(json.dumps({"started_utc": "2026-09-30T02:00:00+00:00",
                                "backup": "failed", "restart": "not-started",
                                "private_note": "DO_NOT_EXPOSE"}), encoding="utf-8")
    current = datetime(2026, 9, 30, 2, 1, tzinfo=timezone.utc)
    result = RuntimeMonitoring(root, "production", reminders=FakeReminders(), now=current).snapshot()
    check = next(item for item in result["checks"] if item["id"] == "backups")
    assert check["status"] == "critical"
    assert "DO_NOT_EXPOSE" not in json.dumps(result, ensure_ascii=False)
    assert str(install) not in json.dumps(result, ensure_ascii=False)


def test_production_missing_backup_and_stale_reminders_are_actionable(tmp_path):
    install = tmp_path / "install"
    root = install / "data"
    root.mkdir(parents=True)
    current = datetime(2026, 9, 30, 4, 0, tzinfo=timezone.utc)
    reminders = FakeReminders(running=True, last_scan="2026-09-29T00:00:00+00:00")
    result = RuntimeMonitoring(root, "production", reminders=reminders, now=current).snapshot()
    backup = next(item for item in result["checks"] if item["id"] == "backups")
    reminder = next(item for item in result["checks"] if item["id"] == "reminders")
    assert backup["status"] == "warning"
    assert reminder["status"] == "warning"
    assert backup["next_step"] and reminder["next_step"]


def _gateway_with_usage(tmp_path, *, entries=0, total_tokens=0, max_calls=10, max_total_tokens=1000):
    ledger = UsageLedger(tmp_path / "usage.jsonl")
    for index in range(entries):
        ledger.record(request_hash=f"{index + 1:064x}", domain="finance", kind="text",
                      provider="siliconflow", model="reasoning", attempted_models=("reasoning",),
                      fallback_used=False, usage={"total_tokens": total_tokens // entries if entries else 0})
    budget = UsageBudget(ledger, max_calls=max_calls, max_total_tokens=max_total_tokens,
                         reserve_tokens=1)
    return ModelGateway(ProviderConfig(provider="siliconflow", api_key="redacted"),
                        usage_ledger=ledger, usage_budget=budget)


def test_model_usage_monitoring_reports_redacted_budget_warning(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    gateway = _gateway_with_usage(tmp_path, entries=8, total_tokens=800)
    result = RuntimeMonitoring(root, "production", reminders=FakeReminders(),
                               model_gateway=gateway,
                               now=datetime(2026, 9, 30, 2, 1, tzinfo=timezone.utc)).snapshot()
    check = next(item for item in result["checks"] if item["id"] == "model_usage")
    assert check["status"] == "warning"
    assert check["entries"] == 8 and check["total_tokens"] == 800
    assert check["remaining_calls"] == 2 and check["remaining_tokens"] == 200
    assert "usage.jsonl" not in json.dumps(result, ensure_ascii=False)
    assert "redacted" not in json.dumps(result, ensure_ascii=False)


def test_model_usage_monitoring_blocks_tampered_ledger(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    gateway = _gateway_with_usage(tmp_path, entries=1, total_tokens=10)
    (tmp_path / "usage.jsonl").write_text("tampered\n", encoding="utf-8")
    result = RuntimeMonitoring(root, "production", reminders=FakeReminders(),
                               model_gateway=gateway).snapshot()
    check = next(item for item in result["checks"] if item["id"] == "model_usage")
    assert check["status"] == "blocked"


def test_model_usage_monitoring_marks_disabled_provider_not_applicable(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    gateway = ModelGateway(ProviderConfig())
    result = RuntimeMonitoring(root, "synthetic-only", reminders=FakeReminders(),
                               model_gateway=gateway).snapshot()
    check = next(item for item in result["checks"] if item["id"] == "model_usage")
    assert check["status"] == "not_applicable"


def test_business_stagnation_reports_escalated_and_source_missing_without_source_details(tmp_path):
    install = tmp_path / "install"
    root = install / "data"
    root.mkdir(parents=True)
    rows = [
        {"id": "r-overdue", "data": {"status": "open", "level": "escalated", "due": "2026-09-20",
                                        "case_title": "不要返回的标题", "case_id": "secret-id"}},
        {"id": "r-missing", "data": {"status": "source_missing", "level": "overdue", "due": "2026-09-19",
                                        "case_title": "不要返回的标题", "case_id": "secret-id-2"}},
    ]
    current = datetime(2026, 9, 30, 4, 0, tzinfo=timezone.utc)
    result = RuntimeMonitoring(root, "production", reminders=FakeReminders(rows=rows), now=current).snapshot()
    check = next(item for item in result["checks"] if item["id"] == "business_stagnation")
    assert check["status"] == "blocked"
    assert check["open_count"] == 2 and check["source_missing_count"] == 1
    assert check["escalated_count"] == 1 and check["oldest_due"] == "2026-09-19"
    payload = json.dumps(result, ensure_ascii=False)
    assert "不要返回的标题" not in payload and "secret-id" not in payload


def test_monitoring_api_is_authenticated_and_does_not_expose_private_paths(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    app = create_app(root, password=PASSWORD)
    outsider = TestClient(app, base_url="http://127.0.0.1")
    assert outsider.get("/api/system/monitoring").status_code == 401
    client = TestClient(app, base_url="http://127.0.0.1")
    login = client.post("/api/login", json={"username": "admin", "password": PASSWORD})
    assert login.status_code == 200
    client.headers["x-csrf-token"] = login.json()["csrf"]
    response = client.get("/api/system/monitoring")
    assert response.status_code == 200
    result = response.json()
    assert result["schema"] == "function-agents-monitoring/1"
    assert result["data_boundary"]
    assert str(root) not in response.text


def _monitoring_snapshot(*checks):
    return {
        "schema": "function-agents-monitoring/1", "mode": "production", "status": "warning",
        "healthy": False, "generated_at": "2026-09-30T04:00:00+00:00",
        "checks": list(checks), "alerts": list(checks), "alert_count": len(checks),
        "data_boundary": "只读取运行状态，不读取业务原件。",
    }


def test_monitoring_alert_acknowledgement_reopens_after_resolution(tmp_path):
    current = [datetime(2026, 9, 30, 4, 0, tzinfo=timezone.utc)]
    state = MonitoringAlertState(tmp_path / "run", now=lambda: current[0])
    alert = {"id": "backups", "title": "备份任务", "status": "critical",
             "detail": "最近一次备份没有成功完成。", "next_step": "请人工复核。"}
    first = state.observe(_monitoring_snapshot(alert))
    key = first["alerts"][0]["alert_key"]
    assert first["alerts"][0]["alert_state"] == "new"
    assert first["unacknowledged_alert_count"] == 1

    acknowledged = state.acknowledge(first, "backups", key, "admin")
    assert acknowledged["alerts"][0]["alert_state"] == "acknowledged"
    assert acknowledged["unacknowledged_alert_count"] == 0

    current[0] = datetime(2026, 9, 30, 5, 0, tzinfo=timezone.utc)
    state.observe(_monitoring_snapshot())
    current[0] = datetime(2026, 9, 30, 6, 0, tzinfo=timezone.utc)
    reopened = state.observe(_monitoring_snapshot(alert))
    assert reopened["alerts"][0]["alert_state"] == "reopened"
    assert reopened["unacknowledged_alert_count"] == 1
    saved = json.loads((tmp_path / "run" / "state" / "monitoring-alerts.json").read_text(encoding="utf-8"))
    history = saved["records"][key]["history"]
    assert [event["action"] for event in history] == ["opened", "acknowledged", "resolved", "reopened"]


def test_monitoring_acknowledgement_requires_current_alert_key(tmp_path):
    state = MonitoringAlertState(tmp_path / "run")
    alert = {"id": "disk", "title": "可用空间", "status": "warning", "detail": "空间偏低。"}
    snapshot = state.observe(_monitoring_snapshot(alert))
    with pytest.raises(ValueError):
        state.acknowledge(snapshot, "disk", "0" * 64, "admin")


def test_monitoring_api_acknowledges_only_the_current_alert(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    app = create_app(root, password=PASSWORD)
    alert = {"id": "backups", "title": "备份任务", "status": "critical",
             "detail": "最近一次备份没有成功完成。", "next_step": "请人工复核。"}
    app.state.monitoring.snapshot = lambda: _monitoring_snapshot(alert)
    client = TestClient(app, base_url="http://127.0.0.1")
    login = client.post("/api/login", json={"username": "admin", "password": PASSWORD})
    client.headers["x-csrf-token"] = login.json()["csrf"]
    shown = client.get("/api/system/monitoring")
    assert shown.status_code == 200
    key = shown.json()["alerts"][0]["alert_key"]
    done = client.post("/api/system/monitoring/alerts/backups/acknowledge",
                       json={"alert_key": key, "confirmed": True})
    assert done.status_code == 200
    assert done.json()["alerts"][0]["alert_state"] == "acknowledged"
    assert client.post("/api/system/monitoring/alerts/backups/acknowledge",
                       json={"alert_key": "0" * 64, "confirmed": True}).status_code == 409


def test_monitoring_notification_inbox_tracks_lifecycle_and_read_state(tmp_path):
    current = [datetime(2026, 9, 30, 4, 0, tzinfo=timezone.utc)]
    state = MonitoringAlertState(tmp_path / "run", now=lambda: current[0])
    alert = {"id": "backups", "title": "备份任务", "status": "critical",
             "detail": "最近一次备份没有成功完成。", "next_step": "请人工复核。"}
    first = state.observe(_monitoring_snapshot(alert))
    assert first["unread_notification_count"] == 1
    assert first["notifications"][0]["action"] == "opened"
    notification_id = first["notifications"][0]["id"]
    assert state.read_notification(notification_id, "admin")["unread_count"] == 0

    current[0] = datetime(2026, 9, 30, 5, 0, tzinfo=timezone.utc)
    state.observe(_monitoring_snapshot())
    current[0] = datetime(2026, 9, 30, 6, 0, tzinfo=timezone.utc)
    reopened = state.observe(_monitoring_snapshot(alert))
    assert [item["action"] for item in reopened["notifications"]] == ["opened", "resolved", "reopened"]
    assert reopened["unread_notification_count"] == 2
    assert state.notifications(unread_only=True)["unread_count"] == 2
    saved = json.loads((tmp_path / "run" / "state" / "monitoring-alerts.json").read_text(encoding="utf-8"))
    assert len(saved["notifications"]) == 3
    assert all("detail" not in item and "next_step" not in item for item in saved["notifications"])


def test_monitoring_notification_api_is_authenticated_and_does_not_ack_alert(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    app = create_app(root, password=PASSWORD)
    alert = {"id": "disk", "title": "可用空间", "status": "warning", "detail": "空间偏低。"}
    app.state.monitoring.snapshot = lambda: _monitoring_snapshot(alert)
    outsider = TestClient(app, base_url="http://127.0.0.1")
    assert outsider.get("/api/system/notifications").status_code == 401
    client = TestClient(app, base_url="http://127.0.0.1")
    login = client.post("/api/login", json={"username": "admin", "password": PASSWORD})
    client.headers["x-csrf-token"] = login.json()["csrf"]
    shown = client.get("/api/system/monitoring").json()
    item = shown["notifications"][0]
    listed = client.get("/api/system/notifications", params={"unread_only": True})
    assert listed.status_code == 200 and listed.json()["unread_count"] == 1
    read = client.post(f"/api/system/notifications/{item['id']}/read", json={"confirmed": True})
    assert read.status_code == 200 and read.json()["unread_count"] == 0
    assert client.get("/api/system/monitoring").json()["alerts"][0]["alert_state"] == "new"
