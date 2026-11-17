"""Explicit offline recovery copy; never promote, migrate, init or clean outputs.

Run using app/.venv/Scripts/python.exe. The original verified BackupRun ledger
must still exist: this is not a lost-original-disk disaster recovery procedure.
The operator must stop the original runtime first; this command does not stop
services, checkpoint databases, remove sidecars or clear partial output.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
import ctypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import unicodedata

from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from finance_receipts.backup.config import MAX_CONFIG_BYTES, load_config, make_backup_service
from finance_receipts.backup.rehearsal import _periods, verify_restored_business, rebuild_restored_months
from finance_receipts.backup.restic import (
    _approved_repository_endpoint, _canonical_snapshot_id, _validate_repository_set,
    _validated_restore_target,
)
from finance_receipts.backup.sqlite_snapshot import (
    _validate_regular_file, lock_path, read_bounded_stable_file,
)
from finance_receipts.persistence.database import DATABASE_FILENAME
from finance_receipts.runtime.roots import validate_root
from finance_receipts.security.credentials import WindowsCredentialManager


INVALID = "恢复参数或离线目录条件不满足。请核对 --help；原系统须已停止，且无数据库日志文件。"
FAILED = "恢复或校验未完成。现有恢复文件和月包产物已保留，尚未验收；未替换原系统，请勿直接使用。"


class _Parser(argparse.ArgumentParser):
    def error(self, _message):
        # argparse's default error includes arbitrary input values and paths.
        raise ValueError("invalid command arguments")


class _Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            parser.error("duplicate command argument")
        setattr(namespace, self.dest, values)


def _parser():
    parser = _Parser(description="从已验证快照恢复独立副本并重建月包；不会替换原系统。",
        epilog="原系统必须已停止且无数据库日志文件。必须仍有原备份台账；不支持原盘全损恢复。"
               "所有目录须事先创建；目标和月包目录须为空且互相及与原资料独立。", allow_abbrev=False)
    for name, help_text in (
        ("config", "严格 JSON 备份配置文件的本地绝对路径"),
        ("data-root", "保留原备份台账的数据目录，本地绝对路径，只读"),
        ("repository", "明确选择 A 或 B，不接受任意仓库路径"),
        ("snapshot", "明确的 64 位小写十六进制快照编号，不接受 latest"),
        ("target", "已存在、独立且为空的本地恢复目录"),
        ("monthly-output", "已存在、独立且为空的本地月包输出目录"),
    ):
        parser.add_argument("--" + name, required=True, action=_Once, help=help_text)
    parser.add_argument("--period", required=True, action="append", help="YYYY-MM；可重复选择不同月份，最多 120 个月")
    return parser


def _drive_type(drive):
    function = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
    function.argtypes = [ctypes.c_wchar_p]
    function.restype = ctypes.c_uint
    return function(drive + "\\")


def _drive_target(drive):
    function = ctypes.WinDLL("kernel32", use_last_error=True).QueryDosDeviceW
    function.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
    function.restype = ctypes.c_uint
    buffer = ctypes.create_unicode_buffer(32768)
    if not function(drive, buffer, len(buffer)):
        raise ValueError("drive mapping is unavailable")
    return buffer.value


def _path_text(value):
    if (type(value) is not str or not 1 <= len(value) <= 2048 or value != value.strip()
            or any(unicodedata.category(char).startswith("C") for char in value)
            or not re.match(r"^[A-Za-z]:[\\/]", value)
            or ":" in value[2:]
            or any(part in {".", ".."} for part in re.split(r"[\\/]", value))):
        raise ValueError("a canonical local absolute path is required")
    drive = value[:2].upper()
    # Query the DOS device mapping before touching a user path. Reject mapped
    # network drives and SUBST/unknown mappings rather than following aliases.
    if (_drive_type(drive) not in {2, 3}
            or re.fullmatch(r"\\Device\\HarddiskVolume[0-9]+", _drive_target(drive), re.IGNORECASE) is None):
        raise ValueError("a directly mounted local fixed or removable volume is required")
    return value


@dataclass(frozen=True, repr=False)
class _Inputs:
    config: object
    data_root: Path
    database: Path
    target: Path
    monthly: Path
    repository: str
    snapshot: str
    periods: tuple[str, ...]


def _no_sidecars(database):
    if any(os.path.lexists(str(database) + suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("original database must be offline without sidecars")


@contextmanager
def _preflight(args):
    if os.name != "nt":
        raise ValueError("native Windows path locks are required")
    if args.repository not in {"A", "B"}:
        raise ValueError("repository must be A or B")
    snapshot = _canonical_snapshot_id(args.snapshot)
    periods = _periods(args.period)
    # Reject network/device/dot-segment paths before any filesystem access.
    raw = {key: _path_text(getattr(args, key))
           for key in ("config", "data_root", "target", "monthly_output")}
    config_path = Path(raw["config"])
    validate_root(config_path.parent)
    live = validate_root(raw["data_root"])
    target = validate_root(raw["target"])
    monthly = validate_root(raw["monthly_output"])
    with ExitStack() as stack:
        held = {}
        def hold_ancestry(path):
            for parent in (*reversed(path.parents), path):
                if parent not in held:
                    held[parent] = stack.enter_context(lock_path(parent,
                        label="restore command directory", directory=True,
                        allow_write_share=True, read_content=True))
            return held[path]
        hold_ancestry(config_path.parent)
        stack.enter_context(lock_path(config_path, label="restore command configuration",
            directory=False, allow_write_share=False, read_content=True))
        # This lexical precheck prevents UNC values in JSON causing SMB access
        # before the shared strict loader rejects anything else. The same file
        # stays locked against changes during both bounded reads.
        body = read_bounded_stable_file(config_path.parent, config_path,
            label="restore command configuration", max_bytes=MAX_CONFIG_BYTES)
        precheck = json.loads(body.decode("utf-8"))
        if type(precheck) is not dict:
            raise ValueError("invalid configuration")
        for key in ("A", "B", "staging"):
            value = precheck.get(key)
            if key in {"A", "B"} and type(value) is str and value.startswith("rest:https://"):
                continue
            validate_root(_path_text(value))
        config = load_config(config_path)
        staging = validate_root(config.staging)
        endpoints = {key: _approved_repository_endpoint(value)
                     for key, value in (("A", config.a), ("B", config.b))}
        for root in (live, staging, target, monthly, *(entry.path for entry in endpoints.values() if entry.path)):
            hold_ancestry(root)
        for endpoint in endpoints.values():
            if endpoint.path and (held[endpoint.path].identity != endpoint.identity
                    or held[endpoint.path].native_final_path != endpoint.native_final_path):
                raise ValueError("repository identity changed during preflight")
        _validate_repository_set(endpoints, live_root=live, staging_parent=staging,
            live_native=held[live].native_final_path, staging_native=held[staging].native_final_path)
        repository_paths = tuple(entry.path for entry in endpoints.values() if entry.path)
        protected_native = (held[live].native_final_path, held[staging].native_final_path,
                            *(entry.native_final_path for entry in endpoints.values() if entry.path))
        _validated_restore_target(target, live, staging, repository_paths,
                                  protected_native_paths=protected_native)
        _validated_restore_target(monthly, live, staging, (*repository_paths, target),
                                  protected_native_paths=(*protected_native, held[target].native_final_path))
        database = live / DATABASE_FILENAME
        _validate_regular_file(live, database, label="original backup ledger")
        _no_sidecars(database)
        database_lock = stack.enter_context(lock_path(database, label="offline original backup ledger",
            directory=False, allow_write_share=False, read_content=True))
        _no_sidecars(database)
        for lock in held.values():
            lock.recheck()
        yield _Inputs(config, live, database, target, monthly, args.repository, snapshot, periods)
        _no_sidecars(database)
        database_lock.recheck()
        for lock in held.values():
            lock.recheck()


@contextmanager
def readonly_engine(database):
    """Use only under the offline DB/no-write native lock held by _preflight."""
    def connect():
        connection = sqlite3.connect(Path(database).as_uri() + "?mode=ro&immutable=1", uri=True)
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection
    engine = create_engine("sqlite+pysqlite://", creator=connect, poolclass=NullPool)
    try:
        yield engine
    finally:
        engine.dispose()


def main(argv=None):
    started = False
    try:
        try:
            args = _parser().parse_args(argv)
        except SystemExit as exc:
            return int(exc.code)
        with _preflight(args) as selected:
            started = True
            service = make_backup_service(selected.config, data_root=selected.data_root,
                                          credentials=WindowsCredentialManager())
            # The default service engine is lazy. Replace only this new instance's
            # query engine so the verified-snapshot gate cannot set WAL or write.
            with readonly_engine(selected.database) as engine, ExitStack() as reports:
                service.engine = engine
                result = service.restore(selected.repository, selected.snapshot, selected.target)
                reports.callback(result.report.close)
                if not result.restic_ok or not result.report.ok:
                    raise RuntimeError("restore integrity did not pass")
                if not verify_restored_business(selected.target).ok:
                    raise RuntimeError("restored business did not pass")
                rebuilt = rebuild_restored_months(selected.target, selected.monthly, selected.periods)
                if not rebuilt.ok:
                    raise RuntimeError("restored monthly copies did not pass")
        print("恢复副本与所选月包均已校验，未替换原系统；月包仅为恢复副本，尚未发布。")
        return 0
    except Exception:
        print(FAILED if started else INVALID, file=sys.stderr)
        return 1 if started else 2


if __name__ == "__main__":
    raise SystemExit(main())
