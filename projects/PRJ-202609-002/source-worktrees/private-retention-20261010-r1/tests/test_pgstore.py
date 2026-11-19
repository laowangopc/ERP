"""PostgreSQL store backend: SQL translation and SQLite/PostgreSQL parity.

The translation tests need no database. Parity tests run the same scenario on
both backends and compare results; they run when ERP_PG_TEST_URL points at a
disposable PostgreSQL database (CI provides one), and are skipped otherwise.
"""
import json
import os
import sqlite3
import threading
import uuid

import pytest

pytest.importorskip("psycopg")
from core import pgstore  # noqa: E402
from core.attached_store import AttachedStore  # noqa: E402
from core.store import Conflict, Store  # noqa: E402

PG_URL = os.environ.get("ERP_PG_TEST_URL", "").strip()
needs_pg = pytest.mark.skipif(not PG_URL, reason="set ERP_PG_TEST_URL to run PostgreSQL parity tests")


# ------------------------------------------------------------------ translation
@pytest.mark.parametrize("sql,expected", [
    ("SELECT * FROM records WHERE id=?", "SELECT * FROM records WHERE id=%s"),
    ("SELECT 'a?b%' FROM t WHERE x LIKE ?", "SELECT 'a?b%%' FROM t WHERE x ILIKE %s"),
    ("SELECT 1 WHERE (? IS NULL OR rowid<?)", "SELECT 1 WHERE (%s::text IS NULL OR rowid<%s)"),
    ("SELECT * FROM records WHERE json_extract(data,'$.a.b')=?",
     "SELECT * FROM records WHERE public.sq_txt(data_j #> '{\"a\",\"b\"}')=%s"),
    ("SELECT * FROM records WHERE json_extract(data,'$.flag')=1",
     "SELECT * FROM records WHERE public.sq_txt(data_j #> '{\"flag\"}')='1'"),
    ("SELECT json_extract(data,'$.n') AS n FROM records",
     "SELECT public.sq_val(data_j #> '{\"n\"}') AS n FROM records"),
    ("SELECT json_extract(data,'$.s'),COUNT(*) FROM records GROUP BY json_extract(data,'$.s')",
     "SELECT public.sq_val(data_j #> '{\"s\"}'),COUNT(*) FROM records GROUP BY public.sq_val(data_j #> '{\"s\"}')"),
    ("SELECT x FROM t WHERE id IN (SELECT json_extract(data,'$.c') FROM records)",
     "SELECT x FROM t WHERE id IN (SELECT public.sq_txt(data_j #> '{\"c\"}') FROM records)"),
    ("SELECT 1 FROM records WHERE json_type(data,'$.o')='object'",
     "SELECT 1 FROM records WHERE public.sq_type_of(data_j #> '{\"o\"}')='object'"),
    ("SELECT 1 FROM records r WHERE r.kind GLOB 'erp_*'", "SELECT 1 FROM records r WHERE public.sq_glob('erp_*', r.kind)"),
    ("SELECT sha256(CAST(data AS BLOB)) FROM records", "SELECT sha256(convert_to(data, 'UTF8')) FROM records"),
])
def test_translation(sql, expected):
    assert pgstore.translate(sql) == expected


def test_json_paths_compile_to_text_arrays():
    assert pgstore._pg_path("'$'") == "'{}'"
    assert pgstore._pg_path("'$.a.b[2]'") == "'{\"a\",\"b\",\"2\"}'"
    assert pgstore._pg_path("'$.\"x.y\"'") == "'{\"x.y\"}'"
    assert pgstore._pg_path("?") is None


def test_create_table_gains_hidden_order_column_and_indexes():
    ddl, extra = pgstore._ddl("CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, object_id TEXT NOT NULL)")
    assert "seq BIGINT PRIMARY KEY" in ddl and "rowid BIGSERIAL" in ddl
    assert extra[0] == "events" and extra[1] == "seq" and "events_rowid_idx" in extra[2][0]
    ddl, _ = pgstore._ddl("CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY, data TEXT NOT NULL)")
    assert "data_j JSONB GENERATED ALWAYS AS (data::jsonb) STORED" in ddl


# ------------------------------------------------------------------ parity helpers
def _root(tmp_path, name):
    root = tmp_path / name
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    return root


@pytest.fixture
def both(tmp_path, monkeypatch):
    """Run scenario(root) on SQLite, then on PostgreSQL; return both results."""
    def run(scenario):
        monkeypatch.delenv("ERP_DATABASE_URL", raising=False)
        monkeypatch.delenv("ERP_PG_NAMESPACE", raising=False)
        sqlite_result = scenario(_root(tmp_path, "sqlite-" + uuid.uuid4().hex[:6]))
        monkeypatch.setenv("ERP_DATABASE_URL", PG_URL)
        try:
            pg_result = scenario(_root(tmp_path, "pg-" + uuid.uuid4().hex[:6]))
        finally:
            monkeypatch.delenv("ERP_DATABASE_URL", raising=False)
        return sqlite_result, pg_result
    return run


DOCS = [
    {"name": "甲", "status": "active", "n": 3, "price": 1.5, "flag": True, "obj": {"k": 1}, "tags": ["a", "b"],
     "lines": [{"id": "L1", "qty": 2}, {"id": "L2", "qty": 5}], "owner": {"tenant": "t1"}},
    {"name": "乙", "status": "closed", "n": 10, "price": 2.0, "flag": False, "obj": None, "tags": [],
     "lines": [], "owner": {"tenant": "t2"}},
    {"name": "Alpha", "status": "active", "n": 7, "flag": True, "lines": [{"id": "L3", "qty": 1}], "owner": {"tenant": "t1"}},
]


def _seed(store):
    return [store.create("doc", doc, "seed-key-" + str(i)) for i, doc in enumerate(DOCS)]


# ------------------------------------------------------------------ parity tests
@needs_pg
def test_commands_versions_and_listing_match(both):
    def scenario(root):
        store = Store(root, "erp")
        rows = _seed(store)
        replay = store.create("doc", DOCS[0], "seed-key-0")
        with pytest.raises(Conflict):
            store.create("doc", {"name": "other"}, "seed-key-0")
        changed = store.change(rows[0]["id"], 1, "edited", "edit-key-0001", {"x": 1},
                               lambda current, db: {**current["data"], "name": "甲2"})
        with pytest.raises(Conflict):
            store.change(rows[0]["id"], 1, "edited", "edit-key-0002", {"x": 2}, lambda c, db: c["data"])
        listed = [(r["kind"], r["version"], r["data"]["name"]) for r in store.list("doc")]
        exported = store.export()["payload"]
        target = Store(root / "restored", "erp")
        target.restore_empty(store.export())
        return {"replay_same": replay["id"] == rows[0]["id"], "changed": changed["version"], "listed": listed,
                "events": [(e["action"], e["version"]) for e in exported["events"]],
                "record_keys": sorted(exported["records"][0]), "restored": len(target.list("doc"))}
    sqlite_result, pg_result = both(scenario)
    assert sqlite_result == pg_result
    assert pg_result["listed"][0][2] == "Alpha"  # newest first, like SQLite rowid order
    assert pg_result["record_keys"] == ["data", "dedupe", "id", "kind", "version"]  # hidden columns stay hidden


QUERIES = [
    ("SELECT json_extract(data,'$.name') AS name FROM records WHERE json_extract(data,'$.status')=? ORDER BY rowid", ("active",)),
    ("SELECT json_extract(data,'$.name') AS name FROM records WHERE json_extract(data,'$.flag')=1 ORDER BY rowid", ()),
    ("SELECT json_extract(data,'$.n') AS n, json_extract(data,'$.price') AS p, json_extract(data,'$.flag') AS f, "
     "json_extract(data,'$.obj') AS o, json_extract(data,'$.missing') AS m FROM records ORDER BY rowid", ()),
    ("SELECT json_type(data,'$.n') AS a, json_type(data,'$.price') AS b, json_type(data,'$.name') AS c, "
     "json_type(data,'$.tags') AS d, json_type(data,'$.flag') AS e FROM records ORDER BY rowid", ()),
    ("SELECT json_extract(line.value,'$.id') AS id FROM records, json_each(records.data,'$.lines') AS line "
     "WHERE kind='doc' ORDER BY id", ()),
    ("SELECT json_extract(data,'$.status') AS s, COUNT(*) AS c FROM records GROUP BY json_extract(data,'$.status') ORDER BY s", ()),
    ("SELECT json_extract(data,'$.name') AS n FROM records WHERE json_extract(data,'$.name') LIKE ? ORDER BY rowid", ("alp%",)),
    ("SELECT json_extract(data,'$.name') AS n FROM records WHERE kind GLOB 'do*' AND json_extract(data,'$.owner.tenant')=? ORDER BY rowid DESC LIMIT ?", ("t1", 1)),
    ("SELECT json_extract(data,'$.name') AS n FROM records WHERE (? IS NULL OR rowid<?) ORDER BY rowid DESC LIMIT 2", (None, None)),
    ("SELECT id FROM records WHERE json_extract(data,'$.name') IN (SELECT value FROM json_each(?)) ORDER BY rowid", (json.dumps(["甲", "乙"]),)),
    ("SELECT json_array_length(json_extract(data,'$.tags')) AS n FROM records ORDER BY rowid", ()),
]


@needs_pg
def test_sqlite_dialect_queries_return_identical_results(both):
    def scenario(root):
        store = Store(root, "erp")
        ids = [row["id"] for row in _seed(store)]
        results = []
        with store.connect() as db:
            for sql, params in QUERIES:
                rows = [tuple(row) for row in db.execute(sql, params).fetchall()]
                results.append([tuple(ids.index(v) if v in ids else v for v in row) for row in rows])
        return results
    sqlite_result, pg_result = both(scenario)
    for (sql, _), a, b in zip(QUERIES, sqlite_result, pg_result):
        assert a == b, sql


@needs_pg
def test_errors_map_to_sqlite_exceptions(both):
    def scenario(root):
        store = Store(root, "erp")
        row = store.create("doc", {"a": 1}, "seed-key-err", dedupe="same")
        outcomes = []
        with pytest.raises(sqlite3.IntegrityError):
            with store.connect() as db:
                db.execute("INSERT INTO records VALUES(?,?,?,?,?)", (row["id"], "doc", 1, "{}", None))
        outcomes.append("integrity")
        with pytest.raises(sqlite3.OperationalError):
            with store.readonly() as db:
                db.execute("UPDATE records SET version=9")
        outcomes.append("readonly")
        outcomes.append(store.create("doc", {"a": 2}, "seed-key-er2", dedupe="same")["id"] == row["id"])
        return outcomes
    sqlite_result, pg_result = both(scenario)
    assert sqlite_result == pg_result == ["integrity", "readonly", True]


@needs_pg
def test_cross_store_change_commits_or_rolls_back_atomically(both):
    def scenario(root):
        erp, admin = Store(root / "erp", "erp"), Store(root / "admin", "admin")
        target = admin.create("asset", {"state": "free"}, "seed-key-adm")
        with pytest.raises(RuntimeError):
            with erp.connect() as db:
                other = AttachedStore(db, admin)
                other.change(other.get(target["id"]), {"state": "taken"}, "taken")
                db.execute("INSERT INTO records VALUES(?,?,?,?,?)", (str(uuid.uuid4()), "link", 1, "{}", None))
                raise RuntimeError("fail after both writes")
        after_failure = (admin.get(target["id"])["data"]["state"], len(erp.list("link")))
        with erp.connect() as db:
            other = AttachedStore(db, admin)
            other.change(other.get(target["id"]), {"state": "taken"}, "taken")
            db.execute("INSERT INTO records VALUES(?,?,?,?,?)", (str(uuid.uuid4()), "link", 1, "{}", None))
        return after_failure, (admin.get(target["id"])["data"]["state"], len(erp.list("link")))
    sqlite_result, pg_result = both(scenario)
    assert sqlite_result == pg_result == (("free", 0), ("taken", 1))


# ------------------------------------------------------------------ PostgreSQL-only behavior
@pytest.fixture
def pg_root(tmp_path, monkeypatch):
    if not PG_URL:
        pytest.skip("set ERP_PG_TEST_URL to run PostgreSQL tests")
    monkeypatch.setenv("ERP_DATABASE_URL", PG_URL)
    monkeypatch.delenv("ERP_PG_NAMESPACE", raising=False)
    return _root(tmp_path, "pg")


def test_concurrent_writers_never_lose_an_update(pg_root):
    store = Store(pg_root, "erp")
    row = store.create("counter", {"n": 0}, "seed-key-cnt")
    errors = []

    def bump(worker):
        for i in range(10):
            while True:
                current = store.get(row["id"])
                try:
                    store.change(row["id"], current["version"], "bump", f"bump-{worker}-{i}-{uuid.uuid4().hex[:6]}", {},
                                 lambda cur, db: {"n": cur["data"]["n"] + 1})
                    break
                except Conflict:
                    continue
                except Exception as error:  # pragma: no cover - surfaced below
                    errors.append(error)
                    return

    threads = [threading.Thread(target=bump, args=(w,)) for w in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    final = store.get(row["id"])
    assert final["data"]["n"] == 40 and final["version"] == 41
    events = store.export()["payload"]["events"]
    assert [e["seq"] for e in events] == list(range(1, 42))  # gap-free audit chain


def test_request_snapshot_reads_one_instant_and_rejects_writes(pg_root):
    store = Store(pg_root, "erp")
    row = store.create("doc", {"v": 1}, "seed-key-snp")
    snapshot = pgstore._RequestSnapshot()
    token = pgstore.read_only_request.set(snapshot)
    try:
        assert store.get(row["id"])["data"]["v"] == 1
        done = threading.Thread(target=lambda: store.change(row["id"], 1, "edit", "edit-key-snp1", {},
                                                            lambda c, db: {"v": 2}))
        done.start()
        done.join()
        with store.connect() as db:  # same request: still the original instant
            assert store.get(row["id"], db)["data"]["v"] == 1
        with pytest.raises(sqlite3.OperationalError):
            with store.connect() as db:
                db.execute("UPDATE records SET version=99")
    finally:
        pgstore.read_only_request.reset(token)
        snapshot.close()
    assert store.get(row["id"])["data"]["v"] == 2
