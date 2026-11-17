"""Explicit, read-only production safety gates.

Production is opt-in and fail-closed.  An absent or malformed configuration is
never treated as a successful check.  No secret values, configured paths, or
source data are returned in the snapshot.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat
from typing import Mapping

from production.model_gateway import ModelGateway, ProviderConfig, ProviderConfigError


SYNTHETIC_MARKER = "function-agents-integration/1\n"
PRODUCTION_MARKER = "function-agents-production/1\n"
CONFIG_SCHEMA = "function-agents-production/1"


@dataclass(frozen=True)
class Gate:
    id: str
    ok: bool
    status: str
    detail: str

    def as_dict(self) -> dict[str, object]:
        return {"id": self.id, "ok": self.ok, "status": self.status, "detail": self.detail}


def _safe_path(path: Path, *, directory: bool) -> Path | None:
    """Validate every ancestor before resolving; never trust a linked parent."""
    try:
        if not path.is_absolute() or ".." in path.parts:
            return None
        for entry in (path, *path.parents):
            metadata = entry.lstat()
            if stat.S_ISLNK(metadata.st_mode) or (
                getattr(metadata, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            ):
                return None
        metadata = path.lstat()
        if not (stat.S_ISDIR(metadata.st_mode) if directory else stat.S_ISREG(metadata.st_mode)):
            return None
        return path.resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        return None


def _marker_matches(path: Path, expected: str) -> bool:
    if _safe_path(path, directory=False) is None:
        return False
    try:
        # Bound the read so a malformed marker cannot consume arbitrary memory.
        with path.open("rb") as handle:
            raw = handle.read(128)
        return raw.decode("utf-8").replace("\r\n", "\n") == expected
    except (OSError, UnicodeError):
        return False


class ProductionReadiness:
    """Evaluate production gates without changing application state.

    ``FUNCTION_AGENTS_MODE`` is deliberately not interpreted as permission to
    start production.  It is only the requested mode shown in the report.  A
    configured production report additionally requires an exact marker and a
    validated ``production-config.json``.  This synthetic-only build always
    blocks the independent production-runtime gate; configuration cannot certify
    production acceptance or enable production behavior.
    """

    def __init__(self, root: Path | str, environ: Mapping[str, str] | None = None):
        self.root = Path(root)
        self.environ = dict(os.environ if environ is None else environ)

    @classmethod
    def from_env(cls, root: Path | str) -> "ProductionReadiness":
        return cls(root)

    def _config(self) -> tuple[dict[str, object] | None, str | None]:
        path = self.root / "production-config.json"
        if _safe_path(path, directory=False) is None:
            return None, "未找到生产配置文件。"
        try:
            with path.open("rb") as handle:
                raw = handle.read(16 * 1024 + 1)
            if len(raw) > 16 * 1024:
                return None, "生产配置文件超出允许大小。"
            value = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None, "生产配置文件无法读取。"
        if not isinstance(value, dict) or value.get("schema") != CONFIG_SCHEMA:
            return None, "生产配置版本不受支持。"
        return value, None

    def _configured_dir(self, value: object) -> Path | None:
        if not isinstance(value, str) or not value:
            return None
        return _safe_path(Path(value), directory=True)

    def snapshot(self) -> dict[str, object]:
        requested = self.environ.get("FUNCTION_AGENTS_MODE", "synthetic").strip().lower() or "synthetic"
        mode_ok = requested in {"synthetic", "production"}
        gates: list[Gate] = [
            Gate("explicit_mode", mode_ok, "pass" if mode_ok else "blocked",
                 "运行模式已明确。" if mode_ok else "运行模式必须是 synthetic 或 production。")
        ]

        synthetic = _marker_matches(self.root / "SYNTHETIC_ONLY", SYNTHETIC_MARKER)
        production = _marker_matches(self.root / "PRODUCTION_READY", PRODUCTION_MARKER) and not synthetic
        if requested == "synthetic":
            gates.append(Gate("synthetic_marker", synthetic, "pass" if synthetic else "blocked",
                              "合成测试标记有效。" if synthetic else "缺少明确的合成测试标记。"))
            gates.append(Gate("production_marker", False, "blocked", "当前是合成测试模式，生产标记未启用。"))
        else:
            gates.append(Gate("production_marker", production, "pass" if production else "blocked",
                              "生产就绪标记有效。" if production else "缺少明确的生产就绪标记。"))

        config, config_error = self._config()
        config_ok = config is not None
        gates.append(Gate("production_config", config_ok, "pass" if config_ok else "blocked",
                          "生产配置已通过基本校验。" if config_ok else (config_error or "生产配置无效。")))

        data_path = self._configured_dir(config.get("data_root")) if config else None
        backup_path = self._configured_dir(config.get("backup_root")) if config else None
        root_path = _safe_path(self.root, directory=True)
        data_ok, backup_ok = data_path is not None, backup_path is not None
        gates.append(Gate("data_root", data_ok, "pass" if data_ok else "blocked",
                          "业务数据目录可用。" if data_ok else "业务数据目录不存在或不是安全的普通目录。"))
        gates.append(Gate("backup_root", backup_ok, "pass" if backup_ok else "blocked",
                          "备份目录可用。" if backup_ok else "备份目录不存在或不是安全的普通目录。"))
        identity_ok = data_ok and root_path is not None and data_path == root_path
        gates.append(Gate("data_root_identity", identity_ok, "pass" if identity_ok else "blocked",
                          "配置与当前业务数据目录一致。" if identity_ok else "配置的数据目录与当前运行目录不一致。"))
        isolation_ok = bool(data_path and backup_path and not (
            data_path.is_relative_to(backup_path) or backup_path.is_relative_to(data_path)
        ))
        gates.append(Gate("backup_isolation", isolation_ok, "pass" if isolation_ok else "blocked",
                          "业务数据与备份目录相互独立。" if isolation_ok else "备份目录不能与业务数据目录相同或相互包含。"))

        provider = config.get("model_provider", "disabled") if config else "disabled"
        provider_ok = isinstance(provider, str) and provider in {"disabled", "siliconflow"}
        if provider == "siliconflow":
            # Only report presence; never expose the credential itself.
            provider_ok = provider_ok and bool(self.environ.get("FUNCTION_SILICONFLOW_API_KEY", "").strip())
            detail = "已配置云端模型提供方及凭据。" if provider_ok else "云端模型已声明但缺少运行时凭据。"
        else:
            detail = "默认不向云端发送数据。" if provider == "disabled" else "模型提供方不在允许列表。"
        gates.append(Gate("model_policy", provider_ok, "pass" if provider_ok else "blocked", detail))

        # Keep the production configuration and runtime gateway policy in
        # lockstep.  This is a read-only parse; it does not make a network
        # request, read business data, or enable the gateway.
        runtime_provider = self.environ.get("FUNCTION_MODEL_PROVIDER", "disabled").strip().lower() or "disabled"
        gateway_ok = provider_ok and runtime_provider == provider
        gateway_detail = "运行时模型网关配置已通过本地白名单校验。"
        if runtime_provider not in {"disabled", "siliconflow"}:
            gateway_ok = False
            gateway_detail = "运行时模型提供方不在允许列表。"
        elif runtime_provider != provider:
            gateway_ok = False
            gateway_detail = "生产配置与运行时模型提供方不一致。"
        else:
            try:
                runtime_config = ProviderConfig.from_env(self.environ)
                gateway_ok = gateway_ok and runtime_config.provider == provider
            except ProviderConfigError as error:
                gateway_ok = False
                gateway_detail = str(error)
        gates.append(Gate("model_gateway_config", gateway_ok,
                          "pass" if gateway_ok else "blocked", gateway_detail))

        controls_ok = True
        controls_detail = "模型服务未启用，台账和预算控制保持关闭。"
        if provider == "siliconflow" and runtime_provider == provider:
            try:
                # This uses the exact runtime constructor but performs no
                # network request; it only validates the ledger path and
                # explicit budget controls.
                ModelGateway.from_env(environ=self.environ)
                controls_detail = "模型台账与预算运行时控制已通过本地校验。"
            except ProviderConfigError:
                controls_ok = False
                controls_detail = "模型台账路径或预算控制配置无效。"
        gates.append(Gate("model_usage_controls", controls_ok,
                          "pass" if controls_ok else "blocked", controls_detail))

        configuration_ready = requested == "production" and all(g.ok for g in gates)
        gates.append(Gate("production_runtime", False, "blocked",
                          "当前程序仍仅支持合成测试资料，尚未完成真实业务上线验收。"))
        return {
            "mode": requested if mode_ok else "unknown",
            "requested_mode": requested,
            "ready": False,
            "configuration_ready": configuration_ready,
            "cloud_model_configured": provider == "siliconflow" and provider_ok and gateway_ok and controls_ok,
            "cloud_model_enabled": False,
            "gates": [gate.as_dict() for gate in gates],
            "source": "local-read-only",
        }
