import json
from production.release import ReleaseInfo


def manifest(*, version="0.1.0-rc.1-lan", mode="EXPLICIT_REAL_OR_SYNTHETIC"):
    return {
        "schema": "function-lab-package/1",
        "version": version,
        "mode": mode,
        "build_revision": "monitoring-release.1",
        "files": {"projects/app.py": {"sha256": "a" * 64, "size": 12}},
    }


def test_release_manifest_is_summarized_without_paths_or_payloads(tmp_path):
    package = tmp_path / "release"
    package.mkdir()
    path = package / "integration-manifest.json"
    path.write_text(json.dumps(manifest(), ensure_ascii=False), encoding="utf-8")
    result = ReleaseInfo(tmp_path / "source", manifest_path=path).snapshot()
    assert result["status"] == "pass"
    assert result["version"] == "0.1.0-rc.1-lan"
    assert result["file_count"] == 1
    assert result["manifest_present"] is True
    assert str(path) not in json.dumps(result, ensure_ascii=False)
    assert "projects/app.py" not in json.dumps(result, ensure_ascii=False)


def test_missing_manifest_is_explicitly_not_a_verified_release(tmp_path):
    result = ReleaseInfo(tmp_path / "source", manifest_path=tmp_path / "missing.json").snapshot()
    assert result["status"] == "warning"
    assert result["manifest_present"] is False
    assert result["package_mode"] == "source-tree"
    assert "重新安装" not in result["message"]
    assert str(tmp_path) not in json.dumps(result, ensure_ascii=False)


def test_release_discovers_manifest_from_lan_package_layout(tmp_path):
    code_root = tmp_path / "release" / "projects" / "PRJ-202609-002" / "integration"
    code_root.mkdir(parents=True)
    (tmp_path / "release" / "integration-manifest.json").write_text(
        json.dumps(manifest(), ensure_ascii=False), encoding="utf-8"
    )
    result = ReleaseInfo(code_root).snapshot()
    assert result["status"] == "pass"
    assert result["manifest_present"] is True
    assert result["version"] == "0.1.0-rc.1-lan"


def test_malformed_manifest_fails_closed_without_echoing_content(tmp_path):
    path = tmp_path / "integration-manifest.json"
    path.write_text(json.dumps({"schema": "bad", "secret": "do-not-show"}), encoding="utf-8")
    result = ReleaseInfo(tmp_path / "source", manifest_path=path).snapshot()
    assert result["status"] == "warning"
    assert result["manifest_present"] is True
    assert "do-not-show" not in json.dumps(result, ensure_ascii=False)


def test_empty_manifest_file_list_is_not_verified(tmp_path):
    path = tmp_path / "integration-manifest.json"
    payload = manifest()
    payload["files"] = {}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    result = ReleaseInfo(tmp_path / "source", manifest_path=path).snapshot()
    assert result["status"] == "warning"
    assert result["manifest_present"] is True


def test_release_api_requires_login_and_returns_release_identity(client):
    result = client.get("/api/system/release")
    assert result.status_code == 200
    payload = result.json()
    assert payload["schema"] == "function-agents-release/1"
    assert payload["version"] == "0.1.0-rc.1-lan"
    assert "manifest_path" not in payload
    client.cookies.clear()
    assert client.get("/api/system/release").status_code == 401


def test_health_uses_the_same_release_version_without_manifest_details(client, setup, tmp_path, monkeypatch):
    # This branch tests missing release metadata, independent of the checkout or
    # packaged layout used to execute the complete suite. Keep warning strict.
    monkeypatch.setattr(setup[1].state.release, 'manifest_path', tmp_path / 'explicitly-missing-manifest.json')
    result = client.get("/health")
    assert result.status_code == 200
    payload = result.json()
    assert payload["version"] == "0.1.0-rc.1-lan"
    assert payload["release_status"] == "warning"
    assert "manifest_sha256" not in payload


def test_health_of_packaged_layout_agrees_with_authenticated_release_metadata(client, setup, tmp_path, monkeypatch):
    path=tmp_path/'explicit-package-manifest.json'
    path.write_text(json.dumps(manifest(version='0.1.0-rc.1-lan-fixture')),encoding='utf-8')
    monkeypatch.setattr(setup[1].state.release,'manifest_path',path)
    release=client.get('/api/system/release').json()
    health=client.get('/health').json()
    assert release['status']==health['release_status']=='pass'
    assert release['version']==health['version']=='0.1.0-rc.1-lan-fixture'
    assert 'manifest_sha256' not in health and 'files' not in health and 'manifest_path' not in health


def operation(*, operation="upgrade", status="success", number="1"):
    return {
        "schema": "function-agents-release-operation/1",
        "operation": operation,
        "from_version": "0.1.0-rc.1-lan",
        "to_version": "0.1.0-rc.1-lan-p09",
        "from_manifest_sha256": "a" * 64,
        "to_manifest_sha256": "b" * 64,
        "started_utc": "2026-10-02T03:00:00Z",
        "finished_utc": "2026-10-02T03:01:00Z",
        "status": status,
        "reason": "synthetic release operation " + number,
        "actor": "admin",
        "backup_id": "release-20261002-030000-aaaaaaaaaaaa",
        "operation_id": "0123456789abcdef" + number,
    }


def test_release_history_is_bounded_and_drops_paths_or_payloads(tmp_path):
    path = tmp_path / "release-operations.jsonl"
    valid = operation(number="1")
    invalid = {**operation(number="2"), "path": "D:/secret", "payload": "should not echo"}
    path.write_text(json.dumps(valid) + "\n" + json.dumps(invalid) + "\n", encoding="utf-8")
    info = ReleaseInfo(tmp_path / "source", manifest_path=tmp_path / "missing.json", operations_path=path)
    result = info.history()
    assert result["schema"] == "function-agents-release-operation/1"
    assert len(result["items"]) == 1
    assert result["items"][0]["operation_id"] == "0123456789abcdef1"
    assert "path" not in json.dumps(result, ensure_ascii=False)
    assert "should not echo" not in json.dumps(result, ensure_ascii=False)


def test_release_history_api_is_authenticated_and_read_only(client):
    result = client.get("/api/system/release/history")
    assert result.status_code == 200
    assert result.json() == {
        "schema": "function-agents-release-operation/1",
        "items": [],
        "source": "local-release-metadata",
    }
    client.cookies.clear()
    assert client.get("/api/system/release/history").status_code == 401
