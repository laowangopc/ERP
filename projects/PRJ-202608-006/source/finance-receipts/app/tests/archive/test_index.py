from pathlib import Path
import sqlite3
import uuid

from sqlalchemy import Engine

from finance_receipts.archive.index import PrivateReceiptIndex
from finance_receipts.archive.ledger import LedgerService
from finance_receipts.archive.package import PackageService

from conftest import SeededReceipt


def _assign(engine: Engine, confirmed: SeededReceipt) -> None:
    LedgerService(engine).assign(
        confirmed.id,
        period="2026-08",
        document_kind="transport",
        actor="admin",
        correlation_id=str(uuid.uuid4()),
    )


def test_tc_idx_001_destroyed_index_is_rebuildable_and_never_blocks_preview(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    index = PrivateReceiptIndex(engine, data_root)
    index.rebuild()
    assert index.path == data_root / "private_index.sqlite"
    assert [row.receipt_id for row in index.search("测试供应商")] == [confirmed.id]

    index.path.write_bytes(b"corrupt")

    preview = PackageService(engine, data_root).preview("2026-08")
    assert preview.is_valid
    assert index.search("测试供应商") == ()
    index.rebuild()
    assert [row.receipt_id for row in index.search("测试供应商")] == [confirmed.id]


def test_index_schema_is_exactly_the_six_approved_fields_and_contains_no_ocr(
    engine: Engine, data_root: Path, confirmed: SeededReceipt
) -> None:
    _assign(engine, confirmed)
    index = PrivateReceiptIndex(engine, data_root)
    index.rebuild()

    with sqlite3.connect(index.path) as connection:
        columns = [
            row[1]
            for row in connection.execute("PRAGMA table_info(confirmed_receipts)")
        ]
        row = connection.execute(
            "SELECT receipt_id, issue_date, issuer_name, document_kind, "
            "expense_category_candidate, period FROM confirmed_receipts"
        ).fetchone()
        sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'confirmed_receipts'"
        ).fetchone()[0]

    assert columns == [
        "receipt_id",
        "issue_date",
        "issuer_name",
        "document_kind",
        "expense_category_candidate",
        "period",
    ]
    assert row == (
        confirmed.id,
        "2026-08-25",
        "测试供应商",
        "transport",
        "travel",
        "2026-08",
    )
    assert "receipt_id UNINDEXED" in sql
    assert "raw" not in sql.lower()
    assert "ocr" not in sql.lower()
    assert confirmed.evidence.decode() not in index.path.read_bytes().decode(
        "utf-8", errors="ignore"
    )


def test_rebuild_failure_leaves_business_preview_available(
    engine: Engine, data_root: Path, confirmed: SeededReceipt, monkeypatch
) -> None:
    _assign(engine, confirmed)
    index = PrivateReceiptIndex(engine, data_root)

    def fail_build(_target: Path) -> None:
        raise OSError("synthetic index failure")

    monkeypatch.setattr(index, "_build_database", fail_build)
    try:
        index.rebuild()
    except OSError as exc:
        assert str(exc) == "synthetic index failure"
    else:
        raise AssertionError("index rebuild unexpectedly succeeded")

    assert PackageService(engine, data_root).preview("2026-08").is_valid
