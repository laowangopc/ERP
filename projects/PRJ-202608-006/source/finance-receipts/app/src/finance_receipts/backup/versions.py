"""Version provenance for one immutable backup database snapshot."""
from importlib import metadata
import re
import sqlite3


_REVISION = re.compile(r"[A-Za-z0-9_]{1,128}\Z")
_VERSION = re.compile(r"[0-9][A-Za-z0-9.!+_-]{0,127}\Z")


def validate_application_version(value: object) -> str:
    if type(value) is not str or not _VERSION.fullmatch(value):
        raise ValueError("backup application version is invalid")
    return value


def application_version() -> str:
    # Installed distribution metadata is the version of this running application,
    # not the independently versioned manifest wire format.
    return validate_application_version(metadata.version("finance-receipts"))


def validate_database_migrations(value: object) -> list[str]:
    if (type(value) is not list or not 1 <= len(value) <= 16
            or any(type(item) is not str or not _REVISION.fullmatch(item) for item in value)
            or value != sorted(set(value))):
        raise ValueError("backup database migration revisions are invalid")
    return value


def database_migrations(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute("SELECT version_num FROM alembic_version ORDER BY version_num").fetchmany(17)
    return validate_database_migrations([row[0] for row in rows])
