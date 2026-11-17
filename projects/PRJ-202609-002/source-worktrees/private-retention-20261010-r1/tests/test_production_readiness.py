from pathlib import Path
import json
from types import SimpleNamespace

import pytest

from production.policy import ProductionReadiness, PRODUCTION_MARKER, CONFIG_SCHEMA


def configured_runtime(tmp_path, *, provider="disabled", data_override=None, backup_override=None):
    root = tmp_path / "run"
    backup = tmp_path / "backup"
    root.mkdir()
    backup.mkdir()
    (root / "PRODUCTION_READY").write_text(PRODUCTION_MARKER, encoding="utf-8")
    (root / "production-config.json").write_text(json.dumps({
        "schema": CONFIG_SCHEMA, "data_root": str(data_override or root),
        "backup_root": str(backup_override or backup), "model_provider": provider,
    }), encoding="utf-8")
    return root, backup


def report(root, **env):
    return ProductionReadiness(root, {"FUNCTION_AGENTS_MODE": "production", **env}).snapshot()


def gate(snapshot, name):
    return next(item for item in snapshot["gates"] if item["id"] == name)


def test_synthetic_runtime_is_never_reported_ready(tmp_path):
    (tmp_path / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    snapshot = ProductionReadiness(tmp_path, {"FUNCTION_AGENTS_MODE": "synthetic"}).snapshot()
    assert snapshot["mode"] == "synthetic"
    assert snapshot["ready"] is False
    assert snapshot["source"] == "local-read-only"
    assert all("path" not in gate for gate in snapshot["gates"])


def test_configuration_does_not_certify_production_runtime(tmp_path):
    root, _ = configured_runtime(tmp_path)
    snapshot = report(root)
    assert snapshot["configuration_ready"] is True
    assert snapshot["ready"] is False
    assert snapshot["cloud_model_enabled"] is False
    assert gate(snapshot, "production_runtime")["status"] == "blocked"


def test_cloud_provider_requires_runtime_key_but_never_returns_it(tmp_path):
    root, _ = configured_runtime(tmp_path, provider="siliconflow")
    missing = report(root)
    assert missing["configuration_ready"] is False
    assert missing["ready"] is False
    assert missing["cloud_model_enabled"] is False
    # The production policy intentionally requires the runtime provider and
    # credential to agree with the persisted configuration.  Supplying only
    # the key must remain fail-closed; the valid case declares both values.
    present = report(
        root,
        FUNCTION_MODEL_PROVIDER="siliconflow",
        FUNCTION_SILICONFLOW_API_KEY="secret-not-returned",
        FUNCTION_MODEL_USAGE_LEDGER_PATH=str(root / "model-usage.jsonl"),
        FUNCTION_MODEL_BUDGET_TOTAL_TOKENS="200000",
    )
    assert present["configuration_ready"] is True
    assert present["ready"] is False
    assert present["cloud_model_configured"] is True
    assert present["cloud_model_enabled"] is False
    assert "secret-not-returned" not in str(present)


def test_relative_data_root_fails_closed(tmp_path):
    root, _ = configured_runtime(tmp_path, data_override="relative-data")
    snapshot = report(root)
    assert snapshot["configuration_ready"] is False
    assert gate(snapshot, "data_root")["ok"] is False


def test_configured_data_root_must_match_current_runtime(tmp_path):
    other = tmp_path / "other-data"
    other.mkdir()
    root, _ = configured_runtime(tmp_path, data_override=other)
    snapshot = report(root)
    assert gate(snapshot, "data_root")["ok"] is True
    assert gate(snapshot, "data_root_identity")["ok"] is False
    assert snapshot["configuration_ready"] is False


@pytest.mark.parametrize("relationship", ["same", "backup_inside_data", "data_inside_backup"])
def test_backup_and_data_must_not_overlap(tmp_path, relationship):
    root, _ = configured_runtime(tmp_path)
    backup = root if relationship == "same" else (root / "nested" if relationship == "backup_inside_data" else tmp_path)
    if relationship == "backup_inside_data":
        backup.mkdir()
    config = root / "production-config.json"
    value = json.loads(config.read_text(encoding="utf-8"))
    value["backup_root"] = str(backup)
    config.write_text(json.dumps(value), encoding="utf-8")
    snapshot = report(root)
    assert gate(snapshot, "backup_isolation")["ok"] is False
    assert snapshot["configuration_ready"] is False


def test_ancestor_reparse_point_is_rejected(tmp_path, monkeypatch):
    root, backup = configured_runtime(tmp_path)
    nested = backup / "nested"
    nested.mkdir()
    config = root / "production-config.json"
    value = json.loads(config.read_text(encoding="utf-8"))
    value["backup_root"] = str(nested)
    config.write_text(json.dumps(value), encoding="utf-8")
    original = Path.lstat

    def with_reparse(path):
        result = original(path)
        if path == backup:
            return SimpleNamespace(st_mode=result.st_mode, st_file_attributes=0x400)
        return result

    monkeypatch.setattr(Path, "lstat", with_reparse)
    snapshot = report(root)
    assert gate(snapshot, "backup_root")["ok"] is False
    assert snapshot["configuration_ready"] is False


@pytest.mark.parametrize("content", [b"\xff", b"unexpected", b"x" * 256])
def test_malformed_marker_fails_closed(tmp_path, content):
    root, _ = configured_runtime(tmp_path)
    (root / "PRODUCTION_READY").write_bytes(content)
    snapshot = report(root)
    assert gate(snapshot, "production_marker")["ok"] is False
    assert snapshot["configuration_ready"] is False


def test_unreadable_marker_fails_closed(tmp_path, monkeypatch):
    root, _ = configured_runtime(tmp_path)
    original = Path.open

    def deny_marker(path, *args, **kwargs):
        if path == root / "PRODUCTION_READY":
            raise PermissionError("unreadable test marker")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny_marker)
    snapshot = report(root)
    assert gate(snapshot, "production_marker")["ok"] is False
    assert snapshot["configuration_ready"] is False


def test_conflicting_test_marker_prevents_production_configuration(tmp_path):
    root, _ = configured_runtime(tmp_path)
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    snapshot = report(root)
    assert gate(snapshot, "production_marker")["ok"] is False
    assert snapshot["configuration_ready"] is False


def test_malformed_provider_value_fails_closed(tmp_path):
    root, _ = configured_runtime(tmp_path, provider=["siliconflow"])
    snapshot = report(root)
    assert gate(snapshot, "model_policy")["ok"] is False
    assert snapshot["configuration_ready"] is False
