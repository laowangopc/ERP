"""Copy an existing SQLite data root into PostgreSQL (one schema per store).

    ERP_DATABASE_URL=postgresql://erp@host/erp ERP_PG_NAMESPACE=main \
        python scripts/migrate_sqlite_to_postgres.py --data-root /data [--dry-run]

* Only store databases are migrated (files with the store ``identity`` table);
  the separate finance-receipts application keeps its own SQLite file.
* Each store is copied in one transaction; a non-empty target schema is refused.
* Rows keep their original order (``rowid``), so "newest first" lists and the
  audit hash chain are unchanged. Every table is verified by row count and a
  SHA-256 over its rows after the copy.
* Stop the application before migrating and keep the SQLite files as backup.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

STORE_TABLES = {"identity", "records", "events", "commands"}


def table_digest(rows):
    digest = sha256()
    for row in rows:
        digest.update(json.dumps([v.hex() if isinstance(v, (bytes, memoryview)) else v for v in row],
                                 ensure_ascii=False, default=str).encode())
    return digest.hexdigest()


def stores(root):
    for path in sorted(root.rglob("*.sqlite3")):
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if STORE_TABLES <= tables:
            yield path


def normalize(value):
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def migrate(path, dry_run):
    from core import pgstore
    source = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    tables = source.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    indexes = source.execute("SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL").fetchall()
    report = {"file": str(path), "schema": pgstore.schema_for(path), "tables": {}}
    target = pgstore.Connection(path, writer=True)
    target.row_factory = sqlite3.Row
    try:
        target.begin(immediate=True)
        for table in tables:
            name, ddl = table["name"], table["sql"]
            ddl = ddl.replace("CREATE TABLE " + name, "CREATE TABLE IF NOT EXISTS " + name, 1) if "IF NOT EXISTS" not in ddl.upper() else ddl
            target.execute(ddl)
            if target.execute(f"SELECT 1 FROM {name} LIMIT 1").fetchone():
                raise SystemExit(f"{report['schema']}.{name} is not empty; refusing to merge into existing data")
            columns = [r[1] for r in source.execute(f"PRAGMA table_info({name})")]
            rows = source.execute(f"SELECT {', '.join(columns)} FROM {name} ORDER BY rowid").fetchall()
            insert = f"INSERT INTO {name}({', '.join(columns)}) VALUES({', '.join('?' * len(columns))})"
            for row in rows:
                target.execute(insert, tuple(row))
            copied = target.execute(f"SELECT {', '.join(columns)} FROM {name} ORDER BY rowid").fetchall()
            expected = table_digest([tuple(normalize(v) for v in r) for r in rows])
            actual = table_digest([tuple(normalize(v) for v in r) for r in copied])
            if len(copied) != len(rows) or actual != expected:
                raise SystemExit(f"verification failed for {report['schema']}.{name}")
            report["tables"][name] = {"rows": len(rows), "sha256": actual}
        for index in indexes:
            target.execute(index["sql"].replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1)
                           if "IF NOT EXISTS" not in index["sql"].upper() else index["sql"])
        if dry_run:
            target.rollback()
        else:
            target.commit()
    finally:
        target.close()
        source.close()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true", help="copy and verify inside transactions, then roll back")
    args = parser.parse_args()
    if not os.environ.get("ERP_DATABASE_URL"):
        raise SystemExit("set ERP_DATABASE_URL to the target PostgreSQL database")
    root = args.data_root.absolute()
    if not any((root / marker).is_file() for marker in ("SYNTHETIC_ONLY", "REAL_DATA")):
        raise SystemExit(f"{root} has no data-mode marker")
    reports = [migrate(path, args.dry_run) for path in stores(root)]
    print(json.dumps({"dry_run": args.dry_run, "stores": reports}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
