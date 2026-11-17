"""FC-OPS-008: strict config and no-side-effect backup construction."""
import json
from pathlib import Path

import pytest


def config_file(tmp_path, value):
    path = tmp_path / "backup.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def value(tmp_path):
    return {"schema": "finance-backup-config/v1", "A": str(tmp_path / "A"),
            "B": str(tmp_path / "B"), "staging": str(tmp_path / "staging")}


def test_ops008_load_and_factory_without_credentials_or_repository_writes(tmp_path):
    from finance_receipts.backup.config import load_config, make_backup_service

    class NeverCredentials:
        def get_secret(self, _account):
            raise AssertionError("factory must not read credentials")

    class NeverRunner:
        def run(self, *_args, **_kwargs):
            raise AssertionError("factory must not execute restic")

    for name in ("A", "B", "staging", "data"):
        (tmp_path / name).mkdir()
    config = load_config(config_file(tmp_path, value(tmp_path)))
    assert "staging" not in repr(config) and str(tmp_path) not in repr(config)
    before = sorted(str(item.relative_to(tmp_path)) for item in tmp_path.rglob("*"))
    service = make_backup_service(config, data_root=tmp_path / "data", credentials=NeverCredentials(), runner=NeverRunner())
    assert service.repository_kinds == {"A": "local", "B": "local"}
    assert sorted(str(item.relative_to(tmp_path)) for item in tmp_path.rglob("*")) == before
    service.engine.dispose()


@pytest.mark.parametrize("change", [
    {"schema": "bad"}, {"A": "relative"}, {"B": None}, {"staging": "relative"},
    {"A": "https://invalid.example/repo"}, {"A": "rest:https://user:SECRET@invalid.example/repo"},
    {"A": "E:/bad\npath"}, {"extra": "SECRET"}, {"staging": "x" * 2049},
])
def test_ops008_reject_malformed_config_safe(tmp_path, change):
    from finance_receipts.backup.config import load_config
    with pytest.raises(ValueError) as caught:
        load_config(config_file(tmp_path, {**value(tmp_path), **change}))
    assert "SECRET" not in str(caught.value)


@pytest.mark.parametrize("body", [b'{"schema":1,"schema":2}', b'{}', b'[]', b'null', b'\xff', b'x' * 16385],
                         ids=["duplicate", "missing", "array", "null", "utf8", "oversized"])
def test_ops008_reject_duplicate_missing_nonobject_invalid_utf8_or_large(tmp_path, body):
    from finance_receipts.backup.config import load_config
    path = tmp_path / "bad.json"
    path.write_bytes(body)
    with pytest.raises(ValueError):
        load_config(path)


def test_ops008_factory_rejects_overlapping_roots_without_writes(tmp_path):
    from finance_receipts.backup.config import load_config, make_backup_service
    for name in ("A", "B", "data"):
        (tmp_path / name).mkdir()
    config = load_config(config_file(tmp_path, {**value(tmp_path), "staging": str(tmp_path / "data")}))
    with pytest.raises(ValueError):
        make_backup_service(config, data_root=tmp_path / "data", credentials=object(), runner=object())
    assert list((tmp_path / "A").iterdir()) == list((tmp_path / "B").iterdir()) == []
