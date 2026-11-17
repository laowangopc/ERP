"""Explicit startup-only backup configuration; no discovery or initialization."""
from dataclasses import dataclass
import json
from pathlib import Path
import unicodedata

from finance_receipts.backup.restic import (
    BackupService, SubprocessResticRunner, _approved_repository_endpoint,
)
from finance_receipts.backup.disaster import (
    DisasterRestoreService,
    strict_local_absolute_path,
)
from finance_receipts.backup.sqlite_snapshot import lock_path, read_bounded_stable_file


SCHEMA = "finance-backup-config/v1"
MAX_CONFIG_BYTES = 16 * 1024


@dataclass(frozen=True, repr=False)
class BackupConfig:
    a: str
    b: str
    staging: Path

    def __repr__(self):
        return "BackupConfig(configured=A+B)"


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate configuration key")
        result[key] = value
    return result


def _string(value):
    if (type(value) is not str or not 1 <= len(value) <= 2048
            or value != value.strip()
            or any(unicodedata.category(char).startswith("C") for char in value)):
        raise ValueError("invalid configuration value")
    return value


def load_config(path: Path) -> BackupConfig:
    """Read exactly schema/A/B/staging from one bounded, stable local JSON file.

    A/B retain the existing BackupService endpoint/physical-directory rules.
    No directories, repositories or credentials are created or initialized.
    """
    try:
        path = Path(path).absolute()
        with lock_path(path, label="backup configuration", directory=False,
                       allow_write_share=False, read_content=True) as held:
            body = read_bounded_stable_file(path.parent, path,
                label="backup configuration", max_bytes=MAX_CONFIG_BYTES)
            held.recheck()
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_object,
                             parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
        if type(payload) is not dict or set(payload) != {"schema", "A", "B", "staging"}:
            raise ValueError("invalid configuration shape")
        if payload["schema"] != SCHEMA:
            raise ValueError("invalid configuration schema")
        a, b = _string(payload["A"]), _string(payload["B"])
        _approved_repository_endpoint(a)
        _approved_repository_endpoint(b)
        staging = Path(_string(payload["staging"]))
        if not staging.is_absolute():
            raise ValueError("staging must be absolute")
        return BackupConfig(a=a, b=b, staging=staging)
    except (ValueError, OSError, RuntimeError, UnicodeError):
        raise ValueError("backup configuration is invalid or unavailable") from None


def load_disaster_config(path: Path) -> BackupConfig:
    """Read the strict schema without touching either configured repository.

    The selected endpoint is physically validated later by
    ``DisasterRestoreService``.  This lets repository B remain recoverable when
    repository A is absent, and vice versa.
    """
    try:
        path = Path(path).absolute()
        with lock_path(path, label="disaster backup configuration", directory=False,
                       allow_write_share=False, read_content=True) as held:
            body = read_bounded_stable_file(path.parent, path,
                label="disaster backup configuration", max_bytes=MAX_CONFIG_BYTES)
            held.recheck()
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_object,
                             parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
        if type(payload) is not dict or set(payload) != {"schema", "A", "B", "staging"}:
            raise ValueError("invalid configuration shape")
        if payload["schema"] != SCHEMA:
            raise ValueError("invalid configuration schema")
        a, b = _string(payload["A"]), _string(payload["B"])
        for endpoint in (a, b):
            if endpoint.startswith("rest:https://"):
                # Remote validation is lexical and performs no network I/O.
                if _approved_repository_endpoint(endpoint).path is not None:
                    raise ValueError("invalid disaster repository endpoint")
            else:
                strict_local_absolute_path(endpoint)
        staging = strict_local_absolute_path(_string(payload["staging"]))
        return BackupConfig(a=a, b=b, staging=staging)
    except (ValueError, OSError, RuntimeError, UnicodeError):
        raise ValueError("backup configuration is invalid or unavailable") from None


def make_backup_service(config: BackupConfig, *, data_root: Path, credentials,
                        runner=None) -> BackupService:
    """Construct the existing service without init/backup or credential reads."""
    if not isinstance(config, BackupConfig):
        raise ValueError("backup configuration is invalid")
    try:
        return BackupService(data_root=Path(data_root),
            repositories={"A": config.a, "B": config.b}, credentials=credentials,
            staging_parent=config.staging,
            runner=runner if runner is not None else SubprocessResticRunner())
    except (ValueError, OSError, RuntimeError):
        raise ValueError("backup configuration is invalid or unavailable") from None


def make_disaster_restore_service(
    config: BackupConfig, *, credentials, runner=None
) -> DisasterRestoreService:
    """Construct a no-live-root recovery service without reading credentials."""
    if not isinstance(config, BackupConfig):
        raise ValueError("backup configuration is invalid")
    return DisasterRestoreService(
        repositories={"A": config.a, "B": config.b},
        credentials=credentials,
        runner=runner if runner is not None else SubprocessResticRunner(),
    )
