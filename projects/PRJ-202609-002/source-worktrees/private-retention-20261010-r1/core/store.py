"""Mode-separated local persistence for the single-owner workbench.

Domain databases are logical isolation, not separate OS security principals.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4


class Conflict(ValueError):
    pass


class Missing(ValueError):
    pass


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def postgres_enabled():
    """True when ERP_DATABASE_URL selects the PostgreSQL store backend."""
    import os
    return bool(os.environ.get("ERP_DATABASE_URL", "").strip())


def open_readonly(path, timeout=10):
    """Read-only connection to a store database; the caller closes it.

    Mirrors ``sqlite3.connect(path?mode=ro)`` for SQLite and maps the store
    path onto its PostgreSQL schema when that backend is enabled.
    """
    if is_postgres_store(path):
        from core import pgstore
        return pgstore.open_readonly(path)
    # Not a store (e.g. the separate finance-receipts application database).
    return sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True, timeout=timeout)


def is_postgres_store(path):
    """True when ``path`` names a store kept in PostgreSQL (no file on disk)."""
    if not postgres_enabled():
        return False
    from core import pgstore
    return pgstore.registered(path)


def store_exists(path):
    """Whether a store's database already exists (file or PostgreSQL schema)."""
    if postgres_enabled():
        from core import pgstore
        return pgstore.schema_exists(path)
    return Path(path).is_file()


def safe_root(path):
    path = Path(path).absolute()
    for part in (path, *path.parents):
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise ValueError("linked data directories are not supported")
    if str(path).startswith("\\\\"):
        raise ValueError("database requires a local disk")
    path.mkdir(parents=True, exist_ok=True)
    return path


class Store:
    def __init__(self, root, domain, *, mode="synthetic-only", namespace="records"):
        if namespace not in {"records", "workflow", "cashbook", "agent_conversation"}:
            raise ValueError("unknown store namespace")
        if domain not in ({"finance"} if namespace == "cashbook" else {"finance", "legal", "people", "admin"} if namespace in {"workflow", "agent_conversation"} else {"erp", "legal", "people", "admin"}):
            raise ValueError("unknown domain")
        self.domain = domain
        self.namespace = namespace
        if mode not in {"synthetic-only", "production"}:
            raise ValueError("unknown data mode")
        self.mode = mode
        self.export_format = "function-real-export/1" if mode == "production" else "function-lab-export/1"
        if namespace == "workflow":
            self.export_format = "function-workflow-" + ("real" if mode == "production" else "lab") + "/1"
        if namespace == "cashbook":
            self.export_format = "function-cashbook-" + ("real" if mode == "production" else "lab") + "/1"
        if namespace == "agent_conversation":
            self.export_format = "function-agent-conversation-" + ("real" if mode == "production" else "lab") + "/1"
        self.root = safe_root(root)
        production = mode == "production"
        self.path = self.root / ("records.sqlite3" if production else "test.sqlite3")
        # With PostgreSQL the path only names the store's schema; the identity
        # row below still refuses a mixed data mode or a different domain.
        if not postgres_enabled():
            if (self.root / ("test.sqlite3" if production else "records.sqlite3")).exists():
                raise ValueError("mixed database modes refused")
            if self.path.is_symlink() or (self.path.exists() and self.path.stat().st_nlink != 1):
                raise ValueError("linked database")
        identity = domain + (":production" if production else "") + (":" + namespace if namespace != "records" else "")
        with self.connect() as db:
            # executescript commits the pending BEGIN before running its DDL.
            # Keep schema and identity in this same serialized transaction so
            # a failed initialization leaves no partially committed schema.
            for statement in (
                "CREATE TABLE IF NOT EXISTS identity(domain TEXT NOT NULL)",
                """CREATE TABLE IF NOT EXISTS records(
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, version INTEGER NOT NULL,
                    data TEXT NOT NULL, dedupe TEXT UNIQUE)""",
                """CREATE TABLE IF NOT EXISTS events(
                    seq INTEGER PRIMARY KEY, object_id TEXT NOT NULL, action TEXT NOT NULL,
                    version INTEGER NOT NULL, at TEXT NOT NULL, previous TEXT NOT NULL,
                    digest TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS commands(
                    key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL)""",
            ):
                db.execute(statement)
            identities = db.execute("SELECT domain FROM identity").fetchall()
            if not identities:
                db.execute("INSERT INTO identity VALUES(?)", (identity,))
            elif len(identities) != 1 or identities[0][0] != identity:
                raise ValueError("domain mismatch")

    @contextmanager
    def connect(self):
        if postgres_enabled():
            from core import pgstore
            with pgstore.connect(self.path) as db:
                yield db
            return
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @contextmanager
    def readonly(self):
        """Observe committed rows without reserving a second writer.

        Native workflow transactions can already have this store attached.
        Another BEGIN IMMEDIATE reader would reserve a writer and then block
        its own commit on that attached read lock. This separate, read-only
        connection cannot create a missing DB or mutate any row. Mutations
        continue to use connect() and its original serialized transaction.
        """
        if postgres_enabled():
            from core import pgstore
            with pgstore.readonly(self.path) as db:
                yield db
            return
        db = sqlite3.connect(self.path.absolute().as_uri()+'?mode=ro', uri=True,
                             isolation_level=None, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA query_only=ON')
            yield db
        finally:
            db.close()

    @staticmethod
    def row(row):
        if row is None:
            raise Missing("记录不存在，请刷新列表。")
        return {"id": row["id"], "kind": row["kind"], "version": row["version"],
                "data": json.loads(row["data"])}

    def get(self, object_id, db=None):
        if db is not None:
            return self.row(db.execute("SELECT * FROM records WHERE id=?", (object_id,)).fetchone())
        # A standalone lookup is one SELECT: read committed rows without
        # reserving the writer lock, so reads no longer queue behind writes.
        with self.readonly() as conn:
            return self.get(object_id, conn)

    def list(self, kind=None):
        with self.readonly() as db:
            if kind:
                rows = db.execute("SELECT * FROM records WHERE kind=? ORDER BY rowid DESC", (kind,))
            else:
                rows = db.execute("SELECT * FROM records ORDER BY rowid DESC")
            return [self.row(row) for row in rows]

    def event(self, db, object_id, action, version):
        last = db.execute("SELECT digest FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        previous = last[0] if last else "0" * 64
        at = datetime.now(timezone.utc).isoformat()
        payload = [self.domain, object_id, action, version, at, previous]
        digest = sha256(encoded(payload).encode()).hexdigest()
        db.execute("INSERT INTO events(object_id,action,version,at,previous,digest) VALUES(?,?,?,?,?,?)",
                   (object_id, action, version, at, previous, digest))

    def command(self, key, payload, operation, *, guard=None):
        if not isinstance(key, str) or not 8 <= len(key) <= 128:
            raise ValueError("请刷新页面后重新操作。")
        fingerprint = sha256(encoded(payload).encode()).hexdigest()
        with self.connect() as db:
            if guard is not None:
                guard()
            prior = db.execute("SELECT * FROM commands WHERE key=?", (key,)).fetchone()
            if prior:
                if prior["fingerprint"] != fingerprint:
                    raise Conflict("这次操作的内容已改变，请刷新后重试。")
                result = json.loads(prior["result"])
                if guard is not None:
                    guard()
                return result
            result = operation(db)
            db.execute("INSERT INTO commands VALUES(?,?,?)", (key, fingerprint, encoded(result)))
            if guard is not None:
                guard()
            return result

    def create(self, kind, data, key, dedupe=None):
        def operation(db):
            if dedupe:
                existing = db.execute("SELECT * FROM records WHERE dedupe=?", (dedupe,)).fetchone()
                if existing:
                    return self.row(existing)
            object_id = str(uuid4())
            db.execute("INSERT INTO records VALUES(?,?,?,?,?)",
                       (object_id, kind, 1, encoded(data), dedupe))
            self.event(db, object_id, "created", 1)
            return self.get(object_id, db)
        return self.command(key, ["create", kind, data, dedupe], operation)

    def change(self, object_id, version, action, key, payload, change, *, guard=None):
        def operation(db):
            current = self.get(object_id, db)
            if current["version"] != version:
                raise Conflict("记录已被更新，请刷新后核对。")
            data = change(current, db)
            db.execute("UPDATE records SET version=?,data=? WHERE id=?",
                       (version + 1, encoded(data), object_id))
            self.event(db, object_id, action, version + 1)
            return self.get(object_id, db)
        return self.command(key, [object_id, version, action, payload], operation, guard=guard)

    def export(self):
        with self.connect() as db:
            payload = {"format": self.export_format, "domain": self.domain,
                       "records": [dict(r) for r in db.execute("SELECT * FROM records ORDER BY id")],
                       "events": [dict(r) for r in db.execute("SELECT * FROM events ORDER BY seq")],
                       "commands": [dict(r) for r in db.execute("SELECT * FROM commands ORDER BY key")]}
        return {"payload": payload, "sha256": sha256(encoded(payload).encode()).hexdigest()}

    def restore_empty(self, bundle):
        if not isinstance(bundle, dict) or set(bundle) != {"payload", "sha256"}:
            raise ValueError("invalid export envelope")
        payload = bundle["payload"]
        if not isinstance(payload, dict) or set(payload) != {"format", "domain", "records", "events", "commands"}:
            raise ValueError("invalid export payload")
        if sha256(encoded(payload).encode()).hexdigest() != bundle["sha256"]:
            raise ValueError("export hash mismatch")
        if payload["format"] != self.export_format or payload["domain"] != self.domain:
            raise ValueError("export domain mismatch")
        if not all(isinstance(payload[k], list) for k in ("records", "events", "commands")):
            raise ValueError("invalid export tables")
        records = {}
        for row in payload["records"]:
            if not isinstance(row, dict) or set(row) != {"id", "kind", "version", "data", "dedupe"}:
                raise ValueError("invalid record shape")
            if not isinstance(row["id"], str) or row["id"] in records or type(row["version"]) is not int or row["version"] < 1:
                raise ValueError("invalid record identity/version")
            if not isinstance(row["kind"], str) or not isinstance(row["data"], str) or not isinstance(json.loads(row["data"]), dict):
                raise ValueError("invalid record data")
            records[row["id"]] = row
        previous = "0" * 64
        versions = {}
        for seq, event in enumerate(payload["events"], 1):
            if not isinstance(event, dict) or set(event) != {"seq", "object_id", "action", "version", "at", "previous", "digest"}:
                raise ValueError("invalid event shape")
            object_id = event["object_id"]
            if event["seq"] != seq or object_id not in records or event["version"] != versions.get(object_id, 0) + 1:
                raise ValueError("audit record/version mismatch")
            if event["version"] == 1:
                creation_actions = {"created"}
                # ERP contract publication creates immutable releases and a
                # versioned grant with a native "published" first event.
                # Preserve that original audit chain on empty-target restore.
                schemas = {"erp_contract_grant": "office-contract-grant/1",
                           "erp_contract_release": "office-contract-release/1"}
                record = records[object_id]
                if (self.domain == "erp" and record["kind"] in schemas
                        and json.loads(record["data"]).get("schema") == schemas[record["kind"]]):
                    creation_actions.add("published")
                if event["action"] not in creation_actions:
                    raise ValueError("audit creation missing")
            versions[object_id] = event["version"]
            digest = sha256(encoded([self.domain, event["object_id"], event["action"], event["version"],
                                    event["at"], previous]).encode()).hexdigest()
            if event["previous"] != previous or event["digest"] != digest:
                raise ValueError("audit chain mismatch")
            previous = digest
        if versions != {key: row["version"] for key, row in records.items()}:
            raise ValueError("audit final version mismatch")
        for row in payload["commands"]:
            if not isinstance(row, dict) or set(row) != {"key", "fingerprint", "result"}:
                raise ValueError("invalid command shape")
            if not isinstance(row["key"], str) or not 8 <= len(row["key"]) <= 128:
                raise ValueError("invalid command key")
            result = json.loads(row["result"])
            if not isinstance(result, dict) or result.get("id") not in records:
                raise ValueError("invalid command result")
            record = records[result["id"]]
            result_kind, result_version = result.get("kind"), result.get("version")
            if self.domain == "erp":
                data = json.loads(record["data"])
                # These two native commands deliberately cache public results,
                # rather than the Store's full {id, kind, version, data} row.
                # Recognize their exact historic shapes without rewriting them.
                if (record["kind"] == "erp_contract_grant"
                        and data.get("schema") == "office-contract-grant/1"
                        and set(result) == {"id", "version", "status", "contract_id", "source",
                                           "share_level", "latest_release", "history"}):
                    result_kind = record["kind"]
                elif (record["kind"] == "erp_office_workflow_report"
                        and data.get("schema") == "office-workflow-report/1"
                        and set(result) == {"id"} and record["version"] == 1
                        and isinstance(data.get("meta"), dict) and data["meta"].get("id") == result["id"]):
                    result_kind, result_version = record["kind"], 1
            if result_kind != record["kind"] or type(result_version) is not int or not 1 <= result_version <= record["version"]:
                raise ValueError("invalid command result version")
        with self.connect() as db:
            if db.execute("SELECT 1 FROM records UNION ALL SELECT 1 FROM events UNION ALL SELECT 1 FROM commands").fetchone():
                raise ValueError("restore requires empty target")
            for row in payload["records"]:
                db.execute("INSERT INTO records VALUES(?,?,?,?,?)",
                           tuple(row[k] for k in ("id", "kind", "version", "data", "dedupe")))
            for row in payload["events"]:
                db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?)",
                           tuple(row[k] for k in ("seq", "object_id", "action", "version", "at", "previous", "digest")))
            for row in payload["commands"]:
                db.execute("INSERT INTO commands VALUES(?,?,?)", tuple(row[k] for k in ("key", "fingerprint", "result")))
