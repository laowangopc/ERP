"""Restore an exact snapshot after loss of the original data root.

This command creates and verifies an independent copy only.  It never opens the
former live database, initializes a repository, selects ``latest``, promotes a
data root, deletes files or starts/stops the receipt runtime.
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
import sys

from finance_receipts.backup.config import (
    MAX_CONFIG_BYTES,
    load_disaster_config,
    make_disaster_restore_service,
)
from finance_receipts.backup.disaster import (
    strict_local_absolute_path,
    validate_disaster_restore_target,
)
from finance_receipts.backup.rehearsal import (
    _periods,
    rebuild_restored_months,
    verify_restored_business,
)
from finance_receipts.backup.restic import (
    _approved_repository_endpoint,
    _canonical_snapshot_id,
    _overlaps,
)
from finance_receipts.backup.sqlite_snapshot import (
    lock_path,
    read_bounded_stable_file,
)
from finance_receipts.runtime.roots import validate_root
from finance_receipts.security.credentials import WindowsCredentialManager


INVALID = "灾难恢复参数或目录条件不满足。请核对 --help；所有输出目录须事先创建且为空。"
FAILED = "灾难恢复或校验未完成。现有恢复文件和可选月包产物已保留，尚未验收；未替换原系统，请勿直接使用。"

_PASS = "PASS"
_FAIL = "FAIL"
_NOT_RUN = "NOT_RUN"
_NOT_REQUESTED = "NOT_REQUESTED"


def _stage_evidence(*, monthly_requested):
    return {
        "repository_check": _NOT_RUN,
        "core_restore": _NOT_RUN,
        "truth_verification": _NOT_RUN,
        "business_verification": _NOT_RUN,
        "monthly_canary": _NOT_RUN if monthly_requested else _NOT_REQUESTED,
        "overall": _FAIL,
        "cutover": False,
    }


def _print_stage_evidence(evidence, message, *, stream):
    payload = dict(evidence)
    # Preserve the existing human-facing outcome while keeping the command's
    # machine-readable evidence to one bounded, secret-free JSON line.
    payload["message"] = message
    print(
        json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
        file=stream,
        flush=True,
    )


class _Parser(argparse.ArgumentParser):
    def error(self, _message):
        raise ValueError("invalid command arguments")


class _Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            parser.error("duplicate command argument")
        setattr(namespace, self.dest, values)


def _parser():
    parser = _Parser(
        description="从明确的 A/B 仓精确快照恢复独立副本；不依赖原数据盘，不替换原系统。",
        epilog="不接受 latest 或任意仓库地址。月包输出与月份须同时提供或同时省略。",
        allow_abbrev=False,
    )
    for name, help_text in (
        ("config", "严格 JSON 备份配置文件的本地绝对路径"),
        ("repository", "明确选择 A 或 B，不接受任意仓库路径或 URL"),
        ("snapshot", "明确的 64 位小写十六进制快照编号，不接受 latest"),
        ("target", "已存在、独立且为空的本地恢复目录"),
    ):
        parser.add_argument("--" + name, required=True, action=_Once, help=help_text)
    parser.add_argument(
        "--monthly-output",
        action=_Once,
        help="可选：已存在、独立且为空的本地月包 canary 目录",
    )
    parser.add_argument(
        "--period",
        action="append",
        help="可选：YYYY-MM；可重复选择不同月份，最多 120 个月",
    )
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


def _path_syntax(value):
    strict_local_absolute_path(value)
    return value


def _path_text(value):
    value = _path_syntax(value)
    drive = value[:2].upper()
    if (
        _drive_type(drive) not in {2, 3}
        or re.fullmatch(
            r"\\Device\\HarddiskVolume[0-9]+",
            _drive_target(drive),
            re.IGNORECASE,
        )
        is None
    ):
        raise ValueError("a directly mounted local fixed or removable volume is required")
    return value


@dataclass(frozen=True, repr=False)
class _Inputs:
    config: object
    repository: str
    snapshot: str
    target: Path
    monthly: Path | None
    periods: tuple[str, ...]


@contextmanager
def _preflight(args):
    if os.name != "nt":
        raise ValueError("native Windows path locks are required")
    if args.repository not in {"A", "B"}:
        raise ValueError("repository must be A or B")
    snapshot = _canonical_snapshot_id(args.snapshot)
    monthly_requested = args.monthly_output is not None
    periods_requested = args.period is not None
    if monthly_requested != periods_requested:
        raise ValueError("monthly output and periods must be supplied together")
    periods = _periods(args.period or [])
    raw_config = _path_text(args.config)
    raw_target = _path_text(args.target)
    raw_monthly = _path_text(args.monthly_output) if monthly_requested else None
    config_path = Path(raw_config)
    validate_root(config_path.parent)
    target = validate_root(raw_target)
    monthly = validate_root(raw_monthly) if raw_monthly is not None else None

    with ExitStack() as stack:
        held = {}

        def hold_ancestry(path):
            for parent in (*reversed(path.parents), path):
                if parent not in held:
                    held[parent] = stack.enter_context(
                        lock_path(
                            parent,
                            label="disaster restore command directory",
                            directory=True,
                            allow_write_share=True,
                            read_content=True,
                        )
                    )
            return held[path]

        hold_ancestry(config_path.parent)
        stack.enter_context(
            lock_path(
                config_path,
                label="disaster restore command configuration",
                directory=False,
                allow_write_share=False,
                read_content=True,
            )
        )
        body = read_bounded_stable_file(
            config_path.parent,
            config_path,
            label="disaster restore command configuration",
            max_bytes=MAX_CONFIG_BYTES,
        )
        precheck = json.loads(body.decode("utf-8"))
        if type(precheck) is not dict:
            raise ValueError("invalid configuration")
        local_values = {}
        for key in ("A", "B"):
            value = precheck.get(key)
            if type(value) is str and value.startswith("rest:https://"):
                continue
            # Keep the unavailable repository useful as a protected lexical
            # path without querying its drive.  Only the selected repository is
            # allowed to perform physical validation below.
            local_values[key] = Path(_path_syntax(value))
        # Staging is unused, but remains part of the strict shared schema and is
        # protected lexically without requiring that its former drive exists.
        staging_path = Path(_path_syntax(precheck.get("staging")))
        config = load_disaster_config(config_path)
        selected_value = config.a if args.repository == "A" else config.b
        if args.repository in local_values:
            _path_text(selected_value)
            validate_root(selected_value)
        endpoint = _approved_repository_endpoint(selected_value)
        if endpoint.path is not None:
            selected_lock = hold_ancestry(endpoint.path)
            if (
                selected_lock.identity != endpoint.identity
                or selected_lock.native_final_path != endpoint.native_final_path
            ):
                raise ValueError("selected repository identity changed")
            stack.enter_context(
                lock_path(
                    endpoint.path / "config",
                    label="selected disaster repository configuration",
                    directory=False,
                    allow_write_share=False,
                    read_content=True,
                )
            )
        target_lock = hold_ancestry(target)
        unselected = "B" if args.repository == "A" else "A"
        extra_paths = (staging_path,)
        if unselected in local_values:
            extra_paths = (*extra_paths, local_values[unselected])
        validate_disaster_restore_target(
            target,
            endpoint,
            extra_protected_paths=extra_paths,
        )
        if monthly is not None:
            monthly_lock = hold_ancestry(monthly)
            if _overlaps(monthly, target):
                raise ValueError("monthly output overlaps restored truth")
            validate_disaster_restore_target(
                monthly,
                endpoint,
                extra_protected_paths=(*extra_paths, target),
                extra_protected_native_paths=(target_lock.native_final_path,),
            )
            monthly_lock.recheck()
        for item in held.values():
            item.recheck()
        yield _Inputs(
            config,
            args.repository,
            snapshot,
            target,
            monthly,
            periods,
        )
        for item in held.values():
            item.recheck()


def main(argv=None):
    started = False
    evidence = None
    success_message = None
    try:
        try:
            args = _parser().parse_args(argv)
        except SystemExit as exc:
            return int(exc.code)
        with _preflight(args) as selected:
            started = True
            evidence = _stage_evidence(monthly_requested=selected.monthly is not None)
            service = make_disaster_restore_service(
                selected.config,
                credentials=WindowsCredentialManager(),
            )
            with ExitStack() as reports:
                # If the service raises instead of returning a result, the
                # selected repository check is the attempted failing stage.
                evidence["repository_check"] = _FAIL
                restored = service.restore(
                    selected.repository,
                    selected.snapshot,
                    selected.target,
                )
                reports.callback(restored.report.close)
                repository_check_ok = bool(restored.repository_check_ok)
                core_restore_ok = bool(restored.restic_ok)
                truth_verification_ok = bool(restored.report.ok)
                evidence["repository_check"] = (
                    _PASS if repository_check_ok else _FAIL
                )
                evidence["core_restore"] = (
                    _PASS
                    if core_restore_ok
                    else (_FAIL if repository_check_ok else _NOT_RUN)
                )
                evidence["truth_verification"] = (
                    _PASS
                    if truth_verification_ok
                    else (_FAIL if core_restore_ok else _NOT_RUN)
                )
                if not (
                    repository_check_ok
                    and core_restore_ok
                    and truth_verification_ok
                ):
                    raise RuntimeError("disaster restore truth did not pass")
                evidence["business_verification"] = _FAIL
                if not verify_restored_business(selected.target).ok:
                    raise RuntimeError("disaster restore business checks did not pass")
                evidence["business_verification"] = _PASS
                if selected.monthly is not None:
                    evidence["monthly_canary"] = _FAIL
                    rebuilt = rebuild_restored_months(
                        selected.target,
                        selected.monthly,
                        selected.periods,
                    )
                    if not rebuilt.ok:
                        raise RuntimeError("optional monthly canary did not pass")
                    evidence["monthly_canary"] = _PASS
            success_message = (
                "灾难恢复副本已完成完整校验，未替换原系统。"
                if selected.monthly is None
                else "灾难恢复副本与所选月包均已校验，未替换原系统；月包尚未发布。"
            )
        evidence["overall"] = _PASS
        _print_stage_evidence(evidence, success_message, stream=sys.stdout)
        return 0
    except Exception:
        if started:
            if evidence is None:
                evidence = _stage_evidence(monthly_requested=False)
            evidence["overall"] = _FAIL
            try:
                _print_stage_evidence(evidence, FAILED, stream=sys.stderr)
            except Exception:
                # The exit status remains authoritative when the caller's
                # output stream itself is unavailable.
                pass
            return 1
        print(INVALID, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
