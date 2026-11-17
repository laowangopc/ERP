from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WZ_FINANCE_", extra="forbid")

    data_root: Path
    bind_host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1024, le=65535)
    critical_confidence: float = 0.90
    budget_warn_fen: int = 8_000
    budget_stop_fen: int = 10_000

    @field_validator("data_root")
    @classmethod
    def absolute_root(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("WZ_FINANCE_DATA_ROOT must be absolute")
        return value.resolve()
