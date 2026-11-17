from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any

from sqlalchemy import Engine, create_engine, event


DATABASE_FILENAME = "finance_receipts.sqlite3"
_ENGINE_CACHE_LOCK = Lock()


def create_engine_for_root(data_root: Path) -> Engine:
    root = _absolute_root(data_root)
    with _ENGINE_CACHE_LOCK:
        return _create_write_engine(root)


def database_url_for_root(data_root: Path) -> str:
    database_path = _absolute_root(data_root) / DATABASE_FILENAME
    return f"sqlite+pysqlite:///{database_path.as_posix()}"


def _absolute_root(data_root: Path) -> Path:
    root = Path(data_root)
    if not root.is_absolute():
        raise ValueError("data root must be absolute")
    return root.resolve()


@lru_cache(maxsize=None)
def _create_write_engine(data_root: Path) -> Engine:
    engine = create_engine(
        database_url_for_root(data_root),
        connect_args={"timeout": 5.0},
    )

    @event.listens_for(engine, "connect")
    def configure_sqlite_connection(
        dbapi_connection: Any, connection_record: Any
    ) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
        finally:
            cursor.close()

    return engine
