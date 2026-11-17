from __future__ import annotations

import os
from logging.config import fileConfig
from pathlib import Path

from alembic import context

from finance_receipts.persistence.database import (
    create_engine_for_root,
    database_url_for_root,
)
from finance_receipts.persistence.models import Base
from finance_receipts.persistence import handover_models  # register current metadata


config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def data_root() -> Path:
    configured = config.attributes.get("data_root")
    if configured is not None:
        root = Path(configured)
    elif value := os.environ.get("WZ_FINANCE_DATA_ROOT"):
        root = Path(value)
    else:
        root = Path(config.config_file_name or "alembic.ini").resolve().parent
        root = root / ".runtime" / "alembic"

    if not root.is_absolute():
        raise ValueError("WZ_FINANCE_DATA_ROOT must be absolute")
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def run_migrations_offline() -> None:
    context.configure(
        url=database_url_for_root(data_root()),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine_for_root(data_root())
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
