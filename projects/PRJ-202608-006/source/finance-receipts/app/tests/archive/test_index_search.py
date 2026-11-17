"""TC-SEARCH-001/003/004/005/006/007: disposable index is not business truth."""
from contextlib import closing
from datetime import datetime, timezone
import sqlite3
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_receipts.archive import index as index_module
from finance_receipts.archive.index import PrivateReceiptIndex
from finance_receipts.archive.ledger import LedgerService
from finance_receipts.archive.package import PackageService
from finance_receipts.persistence.database import create_engine_for_root
from finance_receipts.persistence.migrations import upgrade_database
from finance_receipts.persistence.models import Receipt, ReviewVersion, LedgerEntry
from conftest import seed_receipt


def assigned(engine, data_root, **fields):
    receipt = seed_receipt(engine, data_root, **fields)
    LedgerService(engine).assign(receipt.id, period="2026-08", document_kind="transport",
                                 actor="admin", correlation_id=str(uuid.uuid4()))
    return receipt


@pytest.fixture
def indexed(engine, data_root):
    receipt = assigned(engine, data_root)
    index = PrivateReceiptIndex(engine, data_root)
    index.rebuild()
    return index, receipt


@pytest.mark.parametrize("query", ["测试供应商", "2026-08-25", "2026-08", "transport", "travel"])
def test_tc_search_001_approved_fields(indexed, query):
    index, receipt = indexed
    result = index.search_page(query)
    assert [row.receipt_id for row in result.items] == [receipt.id]
    assert (result.page, result.page_size, result.has_next, result.status) == (1, 25, False, "ready")
    assert index.search_page(receipt.id).items == ()  # ID is UNINDEXED.
    assert index.search_page("synthetic").items == ()


def test_tc_search_003_pages_distinct_valid_records_only(engine, data_root):
    receipts = [assigned(engine, data_root) for _ in range(27)]
    index = PrivateReceiptIndex(engine, data_root)
    index.rebuild()
    with closing(sqlite3.connect(index.path)) as db:
        db.execute("INSERT INTO confirmed_receipts SELECT * FROM confirmed_receipts")
        db.execute("INSERT INTO confirmed_receipts VALUES (?, ?, ?, ?, ?, ?)",
                   (str(uuid.uuid4()), "2026-08-25", "测试供应商", "transport", "travel", "2026-08"))
        db.commit()
    first = index.search_page("测试供应商")
    second = index.search_page("测试供应商", page=2)
    assert first.has_next and not second.has_next
    assert len(first.items) == 25 and len(second.items) == 2
    assert [row.receipt_id for row in first.items + second.items] == sorted(r.id for r in receipts)
    assert first.status == second.status == "updating"
    assert index.search_page("测试供应商", page=3).items == ()


@pytest.mark.parametrize("change", ["state", "decision", "new_revision", "issuer", "date", "category", "period", "kind"])
def test_tc_search_004_stale_truth_is_not_returned(engine, indexed, change):
    index, receipt = indexed
    with Session(engine) as session:
        ledger = session.scalar(select(LedgerEntry).where(LedgerEntry.receipt_id == receipt.id))
        if change == "state":
            session.get(Receipt, receipt.id).state = "NEEDS_REVIEW"
        elif change == "decision":
            session.add(ReviewVersion(id=str(uuid.uuid4()), receipt_id=receipt.id, revision=2,
                fields_json=receipt.fields, decision="NEEDS_REVIEW", reviewed_at=datetime.now(timezone.utc), reviewer_id="admin"))
            session.flush()
            ledger.confirmed_revision = 2
        elif change == "new_revision":
            session.add(ReviewVersion(id=str(uuid.uuid4()), receipt_id=receipt.id, revision=2,
                fields_json=receipt.fields, decision="CONFIRMED", reviewed_at=datetime.now(timezone.utc), reviewer_id="admin"))
        elif change in {"period", "kind"}:
            setattr(ledger, "period" if change == "period" else "document_kind", "2026-09" if change == "period" else "bank_payment")
        else:
            key, value = {"issuer": ("issuer_name", "新供应商"), "date": ("issue_date", "2026-09-01"), "category": ("expense_category_candidate", "office")}[change]
            session.add(ReviewVersion(id=str(uuid.uuid4()), receipt_id=receipt.id, revision=2,
                fields_json={**receipt.fields, key: value}, decision="CONFIRMED", reviewed_at=datetime.now(timezone.utc), reviewer_id="admin"))
            session.flush()
            ledger.confirmed_revision = 2
        session.commit()
    result = index.search_page("测试供应商")
    assert result.items == () and result.status == "updating"
    assert index.search("测试供应商") == ()


def test_tc_search_004_ledger_kind_can_differ_from_candidate(engine, data_root):
    receipt = assigned(engine, data_root, document_kind="bank_payment")
    index = PrivateReceiptIndex(engine, data_root)
    index.rebuild()
    assert index.search_page("测试供应商").items[0].document_kind == "transport"
    assert index.search_page("测试供应商").items[0].receipt_id == receipt.id


@pytest.mark.parametrize("column,value", [("receipt_id", str(uuid.uuid4())), ("issue_date", "2026-08-26"),
    ("issuer_name", "伪造供应商"), ("document_kind", "bank_payment"), ("expense_category_candidate", "office"), ("period", "2026-09")])
def test_tc_search_004_all_six_cached_fields_are_verified(indexed, column, value):
    index, _ = indexed
    with closing(sqlite3.connect(index.path)) as db:
        db.execute(f"UPDATE confirmed_receipts SET {column}=?", (value,))
        db.commit()
    result = index.search_page(value if column == "issuer_name" else "供应商")
    assert not result.items
    # Full Chinese issuer term is needed with unicode61.
    result = index.search_page(value if column == "issuer_name" else "测试供应商")
    assert result.status == "updating" and not result.items


@pytest.mark.parametrize("damage", ["missing", "corrupt", "table", "view", "wrong_fts"])
def test_tc_search_005_unavailable_without_business_effect(engine, data_root, damage):
    assigned(engine, data_root)
    index = PrivateReceiptIndex(engine, data_root)
    if damage == "corrupt":
        index.path.write_bytes(b"not sqlite")
    elif damage != "missing":
        with closing(sqlite3.connect(index.path)) as db:
            sql = {"table": "CREATE TABLE confirmed_receipts(receipt_id, issue_date, issuer_name, document_kind, expense_category_candidate, period)",
                   "view": "CREATE VIEW confirmed_receipts AS SELECT 1 AS receipt_id",
                   "wrong_fts": "CREATE VIRTUAL TABLE confirmed_receipts USING fts5(receipt_id, issuer_name)"}[damage]
            db.execute(sql)
    before = index.path.read_bytes() if index.path.exists() else None
    result = index.search_page("测试供应商")
    assert result.status == "unavailable" and not result.items and not result.has_next
    assert (index.path.read_bytes() if index.path.exists() else None) == before
    assert PackageService(engine, data_root).preview("2026-08").is_valid


def test_tc_search_005_special_path_uri_and_reparse_recheck(tmp_path, monkeypatch):
    root = tmp_path / "资料 # 档案"
    upgrade_database(root)
    engine = create_engine_for_root(root)
    receipt = assigned(engine, root)
    index = PrivateReceiptIndex(engine, root)
    index.rebuild()
    assert index.search_page("测试供应商").items[0].receipt_id == receipt.id
    real = index_module._is_reparse
    monkeypatch.setattr(index_module, "_is_reparse", lambda path: path == root or real(path))
    assert index.search_page("测试供应商").status == "unavailable"
    engine.dispose()


@pytest.mark.parametrize("kwargs", [{"query": ""}, {"query": " "}, {"query": "x" * 257}, {"query": "abc\x00"},
    {"query": "abc\n"}, {"query": None}, {"page": 0}, {"page": -1}, {"page": True}, {"page": 100001}, {"page": "1"},
    {"page_size": 0}, {"page_size": True}, {"page_size": 101}, {"page_size": 1.5}])
def test_tc_search_006_invalid_input_is_rejected(indexed, kwargs):
    index, _ = indexed
    with pytest.raises(ValueError):
        index.search_page(**{"query": "测试供应商", **kwargs})


@pytest.mark.parametrize("query", ['"', '测试供应商 OR transport', 'issuer_name:测试供应商', '<script>alert(1)</script>', '*', 'NOT'])
def test_tc_search_006_fts_operators_are_literal(indexed, query):
    index, _ = indexed
    result = index.search_page(query)
    assert result.status == "ready" and not result.items


def test_tc_search_007_refresh_current_period(engine, indexed):
    index, receipt = indexed
    with Session(engine) as session:
        ledger = session.scalar(select(LedgerEntry).where(LedgerEntry.receipt_id == receipt.id))
        ledger.period = "2026-09"
        session.commit()
    assert not index.search_page("2026-08").items
    index.rebuild()
    assert index.search_page("2026-09").items[0].receipt_id == receipt.id


def test_tc_search_003_query_execution_budget_and_no_full_digest(indexed, monkeypatch):
    index, _ = indexed
    def forbidden(*args):
        pytest.fail("HTTP search must not materialize the whole index")
    monkeypatch.setattr(index, "content_digest", forbidden)
    monkeypatch.setattr(index, "matches", forbidden)
    monkeypatch.setattr(index, "_confirmed_rows", forbidden)
    assert index.search_page("测试供应商").status == "ready"
    monkeypatch.setattr(index_module, "_SEARCH_VM_BUDGET", 0)
    assert index.search_page("测试供应商").status == "unavailable"


def test_tc_search_003_actual_vm_interrupt_is_not_empty_success(indexed, monkeypatch):
    index, _ = indexed
    with closing(sqlite3.connect(index.path)) as db:
        db.executemany("INSERT INTO confirmed_receipts VALUES (?,?,?,?,?,?)", [
            (str(uuid.uuid4()), "2026-08-25", "测试供应商", "transport", "travel", "2026-08") for _ in range(400)])
        db.commit()
    monkeypatch.setattr(index_module, "_SEARCH_VM_BUDGET", 1000)
    result = index.search_page("测试供应商")
    assert result.status == "unavailable" and not result.items and not result.has_next


def test_tc_search_003_only_bounded_rows_materialized_and_one_truth_snapshot(engine, indexed, monkeypatch):
    index, receipt = indexed
    real_connect = sqlite3.connect
    fetched = []

    class CheckedCursor(sqlite3.Cursor):
        def fetchall(self):
            pytest.fail("search must not materialize an unbounded result")

        def fetchmany(self, size=None):
            fetched.append(size)
            return super().fetchmany(size)

    class CheckedConnection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if sql.startswith("SELECT EXISTS"):
                # Concurrent writer after result SELECT: the read transaction must
                # keep its earlier truth snapshot rather than mixing revisions.
                with Session(engine) as session:
                    ledger = session.scalar(select(LedgerEntry).where(LedgerEntry.receipt_id == receipt.id))
                    ledger.period = "2026-09"
                    session.commit()
            return self.cursor(factory=CheckedCursor).execute(sql, parameters)

    monkeypatch.setattr(index_module.sqlite3, "connect", lambda *a, **kw: real_connect(*a, **kw, factory=CheckedConnection))
    result = index.search_page("测试供应商", page_size=1)
    assert result.status == "ready" and result.items[0].period == "2026-08"
    assert fetched == [7, 2, 2]  # schema, bounded integrity result, then one result + sentinel.
    assert index.search_page("测试供应商").status == "updating"


def test_tc_search_005_index_replacement_during_query_is_unavailable(indexed, monkeypatch):
    index, _ = indexed
    real_identity = index._search_identity
    calls = 0

    def replacement(truth):
        nonlocal calls
        calls += 1
        return real_identity(truth) if calls == 1 else ("replaced",)

    monkeypatch.setattr(index, "_search_identity", replacement)
    assert index.search_page("测试供应商").status == "unavailable"


@pytest.mark.parametrize("query", ["forgedquerymarker", "测试供应商"])
def test_tc_search_005_corrupt_inverted_terms_are_not_trusted(indexed, query):
    index, _ = indexed
    with closing(sqlite3.connect(index.path)) as db:
        db.execute("UPDATE confirmed_receipts SET issuer_name='forgedquerymarker'")
        # Simulate damaged disposable FTS postings whose visible values still
        # agree with business truth: six-field equality alone cannot detect it.
        db.execute("UPDATE confirmed_receipts_content SET c2='测试供应商'")
        db.commit()
    result = index.search_page(query)
    assert result.status == "unavailable" and not result.items
