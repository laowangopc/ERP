"""Small isolated smoke for the workflow exception recovery API."""
from datetime import date
from pathlib import Path
import sys
import tempfile

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import create_app  # noqa: E402


def main():
    root = Path(tempfile.mkdtemp(prefix="s08-incident-"))
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    app = create_app(root, password="Synthetic-Test-2026!", today=lambda: date(2026, 9, 14))
    client = TestClient(app, base_url="http://127.0.0.1")
    login = client.post("/api/login", json={"username": "admin", "password": "Synthetic-Test-2026!"})
    assert login.status_code == 200, login.text
    client.headers["x-csrf-token"] = login.json()["csrf"]
    base = "/api/workflows/admin"
    spec = {
        "code": "S08TEST", "name": "异常测试流程", "purpose": "验证恢复",
        "materials": [],
        "steps": [{"key": "review", "title": "核对", "instructions": "核对", "materials": []}],
    }
    response = client.post(base + "/templates", json={"key": "s08-template-001", "definition": spec})
    assert response.status_code == 200, response.text
    template = response.json()
    response = client.post(base + "/templates/" + template["id"] + "/action", json={
        "version": template["version"], "key": "s08-publish-001", "action": "publish",
        "confirmed": True, "note": "已核对",
    })
    assert response.status_code == 200, response.text
    template = response.json()
    response = client.post(base + "/cases", json={
        "key": "s08-case-0001", "template_id": template["id"], "title": "异常流程", "synthetic": True,
    })
    assert response.status_code == 200, response.text
    case = response.json()
    path = base + "/cases/" + case["id"] + "/incidents"
    response = client.post(path, json={
        "version": case["version"], "key": "s08-incident-001", "kind": "failure", "step": "review",
        "note": "识别失败", "confirmed": True,
    })
    assert response.status_code == 200, response.text
    incident = response.json()
    response = client.post(path + "/" + incident["id"] + "/action", json={
        "version": incident["version"], "key": "s08-retry-0001", "action": "retry",
        "note": "人工确认重试", "confirmed": True,
    })
    assert response.status_code == 200, response.text
    incident = response.json()
    response = client.post(path + "/" + incident["id"] + "/action", json={
        "version": incident["version"], "key": "s08-resolve-01", "action": "resolve",
        "note": "人工已核对", "evidence": [{"description": "核对原件"}], "confirmed": True,
    })
    assert response.status_code == 200, response.text
    incident = response.json()
    assert incident["data"]["status"] == "resolved"
    exported = client.get(base + "/cases/" + case["id"] + "/export")
    assert exported.status_code == 200
    payload = exported.json()["payload"]
    assert len(payload["incidents"]) == 1
    print("S08_ADHOC_PASS", incident["version"], len(payload["incident_events"]))


if __name__ == "__main__":
    main()
